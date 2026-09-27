"""수급 독립 효과 검증 — 수급 효과가 규모·추세의 다른 얼굴인가(README 2026-09-27 사전 등록).

usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/flow_test.py
읽기만 함: 자료/한국투자_일별/*.csv + 현재 상장주식수(가격 출처 quotes, 오늘 캐시). v3 규칙과 무관한 비교.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.analysis.price import BASE_URL, _get_json
from smartmoney.indicator_test import DAILY, FIRST, JUMP, LAST, MIN_TRADING_VALUE, month_ends

LOOKBACK, AHEAD, TOP, DRAWS = 63, 126, 0.8, 2000
REGIMES = {"전체": (FIRST, LAST), "하락장(2023년 말까지)": (FIRST, "2023-12-31"), "강세장(2025년 이후)": ("2025-01-01", LAST)}


def shares() -> dict[str, float]:
    quotes = _get_json(f"{BASE_URL}/quotes.json")
    items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    return {str(i.get("종목코드")).zfill(6): float(i.get("lstgStCnt") or 0) for i in items if i.get("lstgStCnt")}


def load():
    frames = {}
    cols = ["date", "stck_clpr", "acml_tr_pbmn", "frgn_ntby_tr_pbmn", "orgn_ntby_tr_pbmn", "prsn_ntby_tr_pbmn"]
    for path in DAILY.glob("*.csv"):
        frame = pd.read_csv(path, usecols=cols, dtype={"date": str}).dropna(subset=["stck_clpr"])
        frame = frame[frame["stck_clpr"] > 0].drop_duplicates("date").set_index("date").sort_index()
        if len(frame) >= 200:
            frames[path.stem] = frame
    return frames


def main() -> None:
    frames, count = load(), shares()
    counts = pd.concat([f["stck_clpr"].rename(c) for c, f in frames.items()], axis=1).notna().sum(axis=1)
    calendar = counts[counts >= 500].index.sort_values()
    stamps = pd.to_datetime(calendar)
    dates = month_ends(calendar)
    rows = []
    for code, frame in frames.items():
        if not count.get(code):
            continue
        frame = frame.reindex(calendar)
        close = frame["stck_clpr"]
        flow = (frame["frgn_ntby_tr_pbmn"] + frame["orgn_ntby_tr_pbmn"]) * 1e6  # 백만원 → 원
        jumps = (close.pct_change().abs() > JUMP).astype(int)
        trade20 = frame["acml_tr_pbmn"].rolling(20, min_periods=15).mean()
        for day in dates:
            at = calendar.get_loc(day)
            end = at + AHEAD
            if at < LOOKBACK or end >= len(calendar):
                continue
            if (stamps[at] - stamps[at - LOOKBACK]).days > 100 or (stamps[end] - stamps[at]).days > AHEAD * 1.6:
                continue  # 창이 자료 빈 기간에 걸침
            start_close, now, later = close.iloc[at - LOOKBACK], close.iloc[at], close.iloc[end]
            window = flow.iloc[at - LOOKBACK + 1:at + 1]
            if pd.isna(start_close) or pd.isna(now) or pd.isna(later) or window.notna().sum() < 55:
                continue
            if not trade20.iloc[at] >= MIN_TRADING_VALUE or jumps.iloc[at - LOOKBACK:end + 1].sum():
                continue
            cap = now * count[code]
            span = slice(at - LOOKBACK + 1, at + 1)
            foreign, organ, person = (frame[c].iloc[span].sum() for c in ("frgn_ntby_tr_pbmn", "orgn_ntby_tr_pbmn", "prsn_ntby_tr_pbmn"))
            rows.append({"기준일": day, "종목코드": code, "시총": cap, "과거3개월": now / start_close - 1,
                         "수급": window.sum() / cap, "앞6개월": (later / now - 1) * 100,
                         "수급조건": bool(foreign > 0 and organ > 0 and person < 0),
                         # v3 수급가격점수(근사: 스마트머니우위 = 외국인 + 기관합계 순매수)
                         "수급가격점수": window.sum() / cap * 100 * max(100 - (now / start_close - 1) * 100, 0) ** 2 / 100})
    data = pd.DataFrame(rows)
    data["앞6개월"] -= data.groupby("기준일")["앞6개월"].transform("mean")
    data["시총칸"] = data.groupby("기준일")["시총"].transform(lambda s: pd.qcut(s.rank(method="first"), 5, labels=False))
    data["추세칸"] = data.groupby("기준일")["과거3개월"].transform(lambda s: pd.qcut(s.rank(method="first"), 5, labels=False))
    data["수급상위"] = data.groupby(["기준일", "시총칸", "추세칸"])["수급"].rank(pct=True) > TOP
    data["수급상위(칸 없이)"] = data.groupby("기준일")["수급"].rank(pct=True) > TOP
    pool = data[data["수급조건"] & (data["시총"] >= 1e11)]
    top30 = pool.sort_values("수급가격점수", ascending=False).groupby("기준일").head(30)
    data["수급상위30(v3)"] = data.index.isin(top30.index)
    print(f"표본: 기준일 {data['기준일'].nunique()}개, 종목-기준일 {len(data):,}개")

    def per_day(frame: pd.DataFrame, bucketed: bool, flag: str = "수급상위") -> tuple[float, float]:
        if not bucketed:
            flag = "수급상위(칸 없이)" if flag == "수급상위" else flag
            on, off = frame.loc[frame[flag], "앞6개월"], frame.loc[~frame[flag], "앞6개월"]
            return (on.mean() - off.mean(), 1.0) if len(on) and len(off) else (np.nan, 0.0)
        total = weight = 0.0
        for _, cell in frame.groupby(["시총칸", "추세칸"]):
            on, off = cell.loc[cell[flag], "앞6개월"], cell.loc[~cell[flag], "앞6개월"]
            if len(on) and len(off):
                total += (on.mean() - off.mean()) * len(cell)
                weight += len(cell)
        return (total / weight, weight) if weight else (np.nan, 0.0)

    rng = random.Random(20260927)
    table = []
    for regime, (first, last) in REGIMES.items():
        part = data[(data["기준일"] >= first.replace("-", "")) & (data["기준일"] <= last.replace("-", ""))]
        if part.empty:
            continue
        for flag, label, bucketed in (("수급상위", "수급 상위 20% · 칸 안", True), ("수급상위", "수급 상위 20% · 칸 없이", False),
                                      ("수급조건", "수급 조건(2점) · 칸 안", True), ("수급조건", "수급 조건(2점) · 칸 없이", False),
                                      ("수급상위30(v3)", "수급 상위 30(v3, 5점) · 칸 안", True),
                                      ("수급상위30(v3)", "수급 상위 30(v3, 5점) · 칸 없이", False)):
            days = {day: per_day(g, bucketed, flag) for day, g in part.groupby("기준일")}
            days = {d: v for d, v in days.items() if v[0] == v[0]}
            keys = list(days)

            def mean(sample):
                w = sum(days[d][1] for d in sample)
                return sum(days[d][0] * days[d][1] for d in sample) / w

            point = mean(keys)
            boots = sorted(mean([rng.choice(keys) for _ in keys]) for _ in range(DRAWS))
            low, high = boots[int(0.025 * DRAWS)], boots[int(0.975 * DRAWS) - 1]
            verdict = ""
            if bucketed and flag == "수급상위":
                verdict = "독립 효과 있음" if point > 3 and low > 0 else "규모·추세의 대리변수"
            elif bucketed:
                verdict = "마이너스" if high < 0 else ("0 이상" if point >= 0 else "불분명(음수 쪽)")
            table.append({"국면": f"{regime} (기준일 {len(keys)}개)", "비교": label, "6개월 차이%p": round(point, 2),
                          "95% 범위": f"{low:+.2f} ~ {high:+.2f}", "판정": verdict,
                          "켜진 비율%": round(part[flag if flag != "수급상위" else "수급상위"].mean() * 100, 1)})
            continue
            table.append({"국면": f"{regime} (기준일 {len(keys)}개)", "비교": label, "6개월 차이%p": round(point, 2),
                          "95% 범위": f"{low:+.2f} ~ {high:+.2f}", "판정": verdict})
    pd.set_option("display.width", 200)
    print(pd.DataFrame(table).to_string(index=False))


if __name__ == "__main__":
    main()
