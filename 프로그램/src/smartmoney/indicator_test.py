"""보조지표 검증 — MACD·일목균형표·RSI가 앞으로의 수익률을 가르는가(README 2026-09-27 사전 등록).

usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/indicator_test.py
읽기만 함: 자료/한국투자_일별/*.csv (API 호출 없음). 결과: 화면 + output/검증/보조지표_검증_실행….xlsx
v3 규칙과 무관한 비교 — 결과가 좋아도 규칙은 바꾸지 않음(동결).
"""
from __future__ import annotations

import random
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
from smartmoney.paths import data_dir

DAILY = data_dir() / "한국투자_일별"
FIRST, LAST = "2022-02-01", "2026-03-31"
HORIZONS = {"1개월": 21, "3개월": 63, "6개월": 126}  # 거래일
MIN_TRADING_VALUE = 5e8
JUMP = 0.30  # 한국 가격제한폭 ±30% — 넘으면 분할·병합 등으로 보고 그 구간 제외
DRAWS = 2000


def load() -> tuple[pd.DataFrame, pd.DataFrame]:
    closes, values = {}, {}
    for path in DAILY.glob("*.csv"):
        frame = pd.read_csv(path, usecols=["date", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_tr_pbmn"], dtype={"date": str})
        frame = frame.dropna(subset=["stck_clpr"]).drop_duplicates("date").set_index("date").sort_index()
        frame = frame[frame["stck_clpr"] > 0]
        if len(frame) < 200:
            continue
        closes[path.stem] = frame[["stck_hgpr", "stck_lwpr", "stck_clpr"]]
        values[path.stem] = frame["acml_tr_pbmn"]
    return closes, values


def signals(frame: pd.DataFrame) -> pd.DataFrame:
    close, high, low = frame["stck_clpr"], frame["stck_hgpr"], frame["stck_lwpr"]
    ma = {n: close.rolling(n).mean() for n in (10, 20, 60, 120)}
    aligned = (ma[10] >= ma[20]) & (ma[20] >= ma[60]) & (ma[60] >= ma[120]) & ma[120].notna()
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_on = macd > macd.ewm(span=9, adjust=False).mean()
    tenkan = (high.rolling(9).max() + low.rolling(9).min()) / 2
    kijun = (high.rolling(26).max() + low.rolling(26).min()) / 2
    span_a = ((tenkan + kijun) / 2).shift(26)  # 26일 앞에 그려지는 선행스팬 → 오늘의 구름은 26일 전에 계산된 값
    span_b = ((high.rolling(52).max() + low.rolling(52).min()) / 2).shift(26)
    above_cloud = (close > pd.concat([span_a, span_b], axis=1).max(axis=1)) & span_b.notna()
    change = close.diff()
    gain = change.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-change.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss)
    reversed_ = (ma[10] <= ma[20]) & (ma[20] <= ma[60]) & (ma[60] <= ma[120]) & ma[120].notna()
    return pd.DataFrame({
        "완전 정배열(기준)": aligned,
        "완전 역배열": reversed_,
        "MACD > 시그널": macd_on,
        "일목 구름대 위": above_cloud,
        "RSI ≤ 30(과매도)": rsi <= 30,
        "RSI ≥ 70(과매수)": rsi >= 70,
    })


def month_ends(index: pd.Index) -> list[str]:
    days = pd.Series(index, index=pd.to_datetime(index))
    days = days[(days.index >= FIRST) & (days.index <= LAST)]
    return list(days.groupby([days.index.year, days.index.month]).max())


def main() -> None:
    closes, values = load()
    # 달력 = 500종목 이상 종가가 있는 날(삼성전자 한 종목은 빈 날이 있음). 자료가 빈 기간(재현이 아직 안 채운 달)은
    # 달력에서 빠지므로, 앞뒤 창이 실제 날짜로 너무 길면(빈 기간에 걸침) 그 기준일은 버린다.
    counts = pd.concat([f["stck_clpr"].rename(c) for c, f in closes.items()], axis=1).notna().sum(axis=1)
    calendar = counts[counts >= 500].index.sort_values()
    stamps = pd.to_datetime(calendar)
    dates = month_ends(calendar)
    position = {day: i for i, day in enumerate(calendar)}
    rows = []
    for code, frame in closes.items():
        frame = frame.reindex(calendar)
        close = frame["stck_clpr"]
        if close.notna().sum() < 200:
            continue
        flags = signals(frame.ffill())
        jumps = (close.pct_change().abs() > JUMP).astype(int)
        trade20 = values[code].reindex(calendar).rolling(20).mean()
        for day in dates:
            at = position[day]
            if pd.isna(close.iloc[at]) or not trade20.iloc[at] >= MIN_TRADING_VALUE or pd.isna(flags["완전 정배열(기준)"].iloc[at]):
                continue
            if at < 130 or (stamps[at] - stamps[at - 130]).days > 200:
                continue  # 신호 계산 창(130거래일)이 빈 기간에 걸침
            row = {"기준일": day, "종목코드": code, **{k: bool(v) for k, v in flags.iloc[at].items()}}
            for label, ahead in HORIZONS.items():
                end = at + ahead
                if end >= len(calendar) or (stamps[end] - stamps[at]).days > ahead * 1.6 or pd.isna(close.iloc[end]) or jumps.iloc[at + 1:end + 1].sum():
                    row[label] = np.nan
                else:
                    row[label] = (close.iloc[end] / close.iloc[at] - 1) * 100
            rows.append(row)
    data = pd.DataFrame(rows)
    for label in HORIZONS:  # 같은 날 전 종목 평균을 빼서 시장 효과 제거
        data[label] = data[label] - data.groupby("기준일")[label].transform("mean")
    print(f"표본: 기준일 {data['기준일'].nunique()}개, 종목-기준일 {len(data):,}개, 종목 {data['종목코드'].nunique():,}개")

    tables = []
    for regime, part in (("전체", data), ("하락장(2023년 말까지)", data[data["기준일"] <= "20231231"]),
                         ("강세장(2025년 이후)", data[data["기준일"] >= "20250101"])):
        if part.empty:
            continue
        table = judge(part)
        table.insert(0, "구간", f"{regime} — 기준일 {part['기준일'].nunique()}개")
        tables.append(table)
    table = pd.concat(tables, ignore_index=True)
    pd.set_option("display.width", 250)
    print(table.to_string(index=False))
    out = ROOT / "output" / "검증" / f"보조지표_검증_실행{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    table.to_excel(out, index=False)
    print(f"저장: {out.relative_to(ROOT)}")


def judge(data: pd.DataFrame) -> pd.DataFrame:
    rng = random.Random(20260927)
    by_day = {day: g for day, g in data.groupby("기준일")}
    days = list(by_day)
    table = []
    for signal in [c for c in data.columns if c not in ("기준일", "종목코드", *HORIZONS)]:
        record = {"신호": signal, "켜진 비율%": round(data[signal].mean() * 100, 1)}
        for label in HORIZONS:
            def gap(frame):
                valid = frame.dropna(subset=[label])
                on, off = valid.loc[valid[signal], label], valid.loc[~valid[signal], label]
                return (on.sum(), len(on), off.sum(), len(off))
            parts = {day: gap(g) for day, g in by_day.items()}

            def diff(sample):
                s_on = sum(parts[d][0] for d in sample); n_on = sum(parts[d][1] for d in sample)
                s_off = sum(parts[d][2] for d in sample); n_off = sum(parts[d][3] for d in sample)
                return s_on / n_on - s_off / n_off if n_on and n_off else np.nan

            point = diff(days)
            boots = sorted(x for x in (diff([rng.choice(days) for _ in days]) for _ in range(DRAWS)) if x == x)
            low, high = boots[int(0.025 * len(boots))], boots[int(0.975 * len(boots)) - 1]
            record[f"{label} 차이%p"] = round(point, 2)
            record[f"{label} 95% 범위"] = f"{low:+.2f} ~ {high:+.2f}"
            if label == "6개월":
                meaningful = (low > 0 and point > 2) or (high < 0 and point < -2)
                record["판정(6개월)"] = "의미 있음" if meaningful else "의미 없음"
        table.append(record)
    return pd.DataFrame(table)


if __name__ == "__main__":
    main()
