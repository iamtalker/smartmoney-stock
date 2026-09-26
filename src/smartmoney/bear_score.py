"""하락장 검증 채점 — 2026-09-26 사전 등록 기준(README '하락장 검증 사전 등록')을 그대로 계산.

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/bear_score.py
읽기만 함: 가장 최근 결과 파일의 '성과 추적 상세'(추천·목표·기간 수익률)와 성과 추적과 같은 가격·지수 출처.
결과: 화면 요약 + output/검증/하락장_채점_실행….xlsx. 상장폐지 종목은 아직 없음(= '반영 전' 수치).
"""
from __future__ import annotations

import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.analysis.price import BASE_URL, _get_json
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[2]
RESULT_DIR = ROOT / "output" / "검증" / "기준일별"
FIRST, LAST = "2021-12-01", "2023-12-31"
GROUPS = {
    "v3 고정+촉매": "고정+촉매 추천 (3개월)",
    "고정 통과 전체": "비교군: 고정 통과 전체 (3개월)",
    "D 수급+ROE": "수급+ROE 추천 (3개월)",
    "A 수급만 상위10": "비교군: 수급만 상위 10 (3개월)",
}
PORTFOLIO_GROUPS = ("v3 고정+촉매", "고정 통과 전체")  # 목표주가가 있는 그룹만 '목표가 매도' 포트폴리오가 됨
HALF_COST = 0.25  # 왕복 0.5%: 살 때 0.25%, 팔 때 0.25%
DRAWS = 1000
INDEX_NAME = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}


def latest_detail() -> tuple[str, pd.DataFrame]:
    files = [p for p in RESULT_DIR.glob("스마트머니_분석_*~20*_실행*.xlsx")]
    path = max(files, key=lambda p: p.stat().st_mtime)
    detail = pd.read_excel(path, sheet_name="성과 추적 상세", dtype={"종목코드": str})
    detail["기준일"] = detail["기준일"].astype(str).str[:10]
    detail["종목코드"] = detail["종목코드"].str.zfill(6)
    detail = detail[(detail["기준일"] >= FIRST) & (detail["기준일"] <= LAST)]
    return path.name, detail


def period(day: str) -> str:
    return "2022 하락(2021-12~2022-12)" if day <= "2022-12-31" else "2023 반등(2023)"


def summary(frame: pd.DataFrame, days: list[str]) -> dict:
    """사전 등록 지표 — 기간 수익률은 성과 추적 값에서 비용 0.5% 차감."""
    if frame.empty:
        return {"추천 수": 0, "0종목 기준일": len(days)}
    has_target = frame["목표주가(원)"].notna()
    hit = frame["목표 도달일"].notna()
    hit12 = hit & (frame["도달까지 일수"] <= 365)
    missed = has_target & ~hit
    first = frame.sort_values("기준일").drop_duplicates("종목코드")
    first_target = first["목표주가(원)"].notna()
    return {
        "추천 수": len(frame),
        "종목 수(한 번만)": frame["종목코드"].nunique(),
        "0종목 기준일": len(set(days) - set(frame["기준일"])),
        "12개월 안 목표 도달률%": _pct(hit12[has_target]),
        "12개월 안 도달률%(종목 단위)": _pct((first["목표 도달일"].notna() & (first["도달까지 일수"] <= 365))[first_target]),
        "도달 일수 중앙": frame.loc[hit, "도달까지 일수"].median(),
        "1년 이상 미도달%": _pct((~hit12)[has_target]),
        "못 간 종목 결과 평균%": _mean(frame.loc[missed, "결과 수익률(%)"], cost=True),
        "3개월 −20% 이하%": _pct(frame["3개월 수익률(%)"].dropna() <= -20),
        "3개월 −20% 이하%(종목 단위)": _pct(first["3개월 수익률(%)"].dropna() <= -20),
        "3개월 평균%": _mean(frame["3개월 수익률(%)"], cost=True),
        "6개월 시장 대비 평균%p": _mean(frame["6개월 초과수익률(%)"], cost=True),
        "12개월 시장 대비 평균%p": _mean(frame["12개월 초과수익률(%)"], cost=True),
    }


def _pct(mask: pd.Series) -> float | None:
    return round(mask.mean() * 100, 1) if len(mask) else None


def _mean(values: pd.Series, cost: bool = False) -> float | None:
    values = values.dropna()
    return round(values.mean() - (2 * HALF_COST if cost else 0), 1) if len(values) else None


def random_ten(fixed_all: pd.DataFrame, seed: int = 20260926) -> float | None:
    """기준일마다 고정 통과 전체에서 10개(적으면 전부)를 뽑은 3개월 −20% 이하 비율, 1,000번 평균."""
    rng = random.Random(seed)
    by_day = [g["3개월 수익률(%)"].dropna().tolist() for _, g in fixed_all.groupby("기준일")]
    if not any(by_day):
        return None
    rates = []
    for _ in range(DRAWS):
        picked = [value for returns in by_day for value in rng.sample(returns, min(10, len(returns)))]
        rates.append(sum(value <= -20 for value in picked) / len(picked) * 100)
    return round(sum(rates) / len(rates), 1)


def index_series() -> dict[str, pd.Series]:
    raw = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
    out = {}
    for name, series in raw.items():
        rows = [(pd.Timestamp(str(day)[:10]), float(close)) for day, close in series.get("rows", []) if day and close]
        out[name] = pd.Series(dict(rows)).sort_index()
    return out


def portfolio(frame: pd.DataFrame, indexes: dict[str, pd.Series], price_cache: dict) -> dict:
    """매달 같은 금액(1)을 그달 추천에 나눠 사고, 목표주가 도달 종가에 팔아 현금(0%)으로 둠.
    시장 = 같은 날 같은 금액으로 종목의 시장 지수를 사서 계속 보유. 시간가중 수익률로 최대 낙폭·회복."""
    calendar = indexes["코스피"].loc[FIRST:].index
    value = pd.Series(0.0, index=calendar)
    market = pd.Series(0.0, index=calendar)
    flows = pd.Series(0.0, index=calendar)
    skipped = []
    for day, picks in frame.groupby("기준일"):
        start = pd.Timestamp(day)
        rows = []
        for row in picks.rename(columns={"기준가(원)": "base", "목표주가(원)": "target"}).itertuples():
            if row.종목코드 not in price_cache:
                price_cache[row.종목코드] = _closes(row.종목코드)
            closes, breaks = price_cache[row.종목코드]
            if not closes or any(pd.Timestamp(b) > start for b in breaks) or pd.isna(row.base):
                skipped.append(f"{day} {row.종목명}")
                continue
            rows.append((row, pd.Series({pd.Timestamp(d): c for d, c in closes}).sort_index()))
        if not rows:
            continue  # 0종목 달: 그달 돈은 현금으로 남음(시장 쪽도 같은 날 사지 않음 — 같은 금액 비교)
        share = 1 / len(rows)
        first_day = calendar[calendar >= start][0]
        flows.loc[first_day] += 1
        for row, closes in rows:
            path = closes.reindex(calendar, method="ffill").loc[first_day:] / row.base
            target = row.target / row.base if pd.notna(row.target) else None
            held = path * (1 - HALF_COST / 100)
            if target is not None:
                reached = path[path >= target]
                if len(reached):
                    sold_at = reached.index[0]
                    held.loc[sold_at:] = path.loc[sold_at] * (1 - HALF_COST / 100) ** 2
            value.loc[first_day:] += held * share
            index = indexes.get(INDEX_NAME.get(str(row.시장), "코스피"), indexes["코스피"])
            level = index.reindex(calendar, method="ffill").loc[first_day:]
            market.loc[first_day:] += level / level.iloc[0] * share
    return {"포트폴리오": _drawdown(value, flows), "시장": _drawdown(market, flows), "가격 없음·분할로 뺀 추천": skipped}


def _drawdown(value: pd.Series, flows: pd.Series) -> dict:
    """들어온 돈을 뺀 시간가중 지수로 최대 낙폭, 그 바닥에서 이전 고점 회복까지 걸린 날."""
    nav, level, previous = [], 1.0, None
    for day in value.index:
        if previous and previous > 0:
            level *= (value[day] - flows[day]) / previous
        if value[day] > 0:
            previous = value[day]
            nav.append((day, level))
    if not nav:
        return {}
    nav = pd.Series(dict(nav))
    # 사전 등록 기준은 하락장 기간의 낙폭: 2023년 말까지의 최대 낙폭, 회복은 그 뒤까지 따라가 셈
    within = nav.loc[:LAST]
    drawdown = within / within.cummax() - 1
    trough = drawdown.idxmin()
    peak_day = within.loc[:trough].idxmax()
    back = nav.loc[trough:][nav.loc[trough:] >= nav[peak_day]]
    return {
        "최대 낙폭%(2023년 말까지)": round(drawdown.min() * 100, 1),
        "고점일": peak_day.date(), "바닥일": trough.date(),
        "회복 일수(바닥→고점 회복)": (back.index[0] - trough).days if len(back) else "미회복",
        "누적 수익%(2023년 말)": round((within.iloc[-1] - 1) * 100, 1),
        "최대 낙폭%(지금까지)": round((nav / nav.cummax() - 1).min() * 100, 1),
        "누적 수익%(지금까지)": round((nav.iloc[-1] - 1) * 100, 1),
    }


def main() -> None:
    name, detail = latest_detail()
    days = sorted(detail["기준일"].unique())
    print(f"자료: {name} — 기준일 {len(days)}개 ({days[0]} ~ {days[-1]}), 상장폐지 반영 전")
    sheets = {}
    for label, frames in {
        "전체": {k: detail[detail["그룹"] == v] for k, v in GROUPS.items()},
        **{p: {k: detail[(detail["그룹"] == v) & (detail["기준일"].map(period) == p)] for k, v in GROUPS.items()}
           for p in sorted({period(d) for d in days})},
    }.items():
        period_days = [d for d in days if label == "전체" or period(d) == label]
        table = pd.DataFrame({k: summary(f, period_days) for k, f in frames.items()})
        table.loc["3개월 −20% 이하% 무작위10(1,000번)", "고정 통과 전체"] = random_ten(frames["고정 통과 전체"])
        sheets[f"지표 {label}"[:31]] = table
        print(f"\n== {label}\n{table.to_string()}")

    indexes, cache, rows = index_series(), {}, []
    for label in PORTFOLIO_GROUPS:
        result = portfolio(detail[detail["그룹"] == GROUPS[label]].reset_index(drop=True), indexes, cache)
        for side in ("포트폴리오", "시장"):
            rows.append({"그룹": label, "쪽": side, **result[side]})
        if result["가격 없음·분할로 뺀 추천"]:
            print(f"({label} 포트폴리오에서 뺀 추천: {', '.join(result['가격 없음·분할로 뺀 추천'])})")
    drawdowns = pd.DataFrame(rows)
    sheets["최대 낙폭·회복"] = drawdowns
    print(f"\n== 포트폴리오(매달 같은 금액, 목표가 매도, 현금 0%) vs 시장\n{drawdowns.to_string(index=False)}")

    out = ROOT / "output" / "검증" / f"하락장_채점_{days[0][:7]}~{days[-1][:7]}_실행{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(out) as writer:
        for sheet, table in sheets.items():
            table.to_excel(writer, sheet_name=sheet, index=sheet != "최대 낙폭·회복")
    print(f"\n저장: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
