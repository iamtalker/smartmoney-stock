"""선택 작업 1: 감쇠 성장 파는 선 vs 보통 적정가(14.7배) — README 2026-09-27 21:10 사전 등록.

감쇠 성장 가치 = 10년 평균 오너어닝이 1~5년 과거 성장률(0~15%)로, 6~10년 3%까지 직선 감쇠, 이후 3%, 할인율 10%.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/decay_test.py
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines, v4_order
from smartmoney.stability_test import enrich
from smartmoney.v4 import _parent_share

RATE, TERMINAL, CAP = 0.10, 0.03, 0.15


def decay_multiple(growth: float) -> float:
    """오너어닝 1원이 감쇠 성장을 거칠 때의 현재가치(배수)."""
    value, earnings = 0.0, 1.0
    for year in range(1, 11):
        rate = growth if year <= 5 else growth + (TERMINAL - growth) * (year - 5) / 5
        earnings *= 1 + rate
        value += earnings / (1 + RATE) ** year
    return value + earnings * (1 + TERMINAL) / (RATE - TERMINAL) / (1 + RATE) ** 10


def past_growth(api_key, code, annual, basis, memo):
    from smartmoney.diagnose import _ten_years

    if (code, annual) not in memo:
        rate = None
        try:
            table = _ten_years(api_key, code, annual, basis)
            oe = pd.to_numeric(table["오너어닝(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            years = table.loc[oe.index, "사업연도"].astype(float) if len(oe) else pd.Series(dtype=float)
            if len(oe) >= 6:
                first, last = oe.iloc[:3].mean(), oe.iloc[-3:].mean()
                span = years.iloc[-3:].mean() - years.iloc[:3].mean()
                if first > 0 and last > 0 and span > 0:
                    rate = min(max((last / first) ** (1 / span) - 1, 0.0), CAP)
        except Exception:
            rate = None
        memo[(code, annual)] = rate
    return memo[(code, annual)]


def decay_lines(days: list[str], api_key: str, memo: dict) -> dict[tuple[str, str], float]:
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import REPORT_CODES

    out = {}
    for day in days:
        path = result_file(day)
        sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str})
        basis = dict(zip(value["종목코드"].str.zfill(6), value["재무제표 기준"].astype(str)))
        year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
        annual = year if REPORT_CODES[report] == "11011" else year - 1
        for r in sheet.to_dict("records"):
            row = pd.Series(r)
            code = str(r["종목코드"]).zfill(6)
            avg, cap, close = row.get("오너어닝(10년 평균, 억원)"), row.get("시가총액(원)"), row.get("현재종가(원)")
            if pd.isna(avg) or avg <= 0 or not cap or not close:
                continue
            growth = past_growth(api_key, code, annual, basis.get(code, ""), memo)
            multiple = decay_multiple(growth if growth is not None else 0.0)
            share = _parent_share(row)
            net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
            price = close * (avg * multiple + net) * 1e8 * share / cap
            target = row.get("목표주가(원)")
            out[(day, code)] = max(price, target) if pd.notna(target) else price
    return out


def main() -> None:
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import load_api_key

    key = load_api_key(g.DART_KEY_PATH)
    name, full = latest_detail()
    print(name, "| 감쇠 배수 예: 성장 0% →", round(decay_multiple(0), 1), "5% →", round(decay_multiple(0.05), 1),
          "10% →", round(decay_multiple(0.10), 1), "15% →", round(decay_multiple(0.15), 1))
    indexes, cache, memo = index_series(), {}, {}
    rows = []
    for period, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        part = full[(full["기준일"] >= first) & (full["기준일"] <= last)]
        days = sorted(part["기준일"].unique())
        fixed = enrich(part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
        industry = {}
        for day in days:
            value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            industry.update({(day, c.zfill(6)): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], fixed["종목코드"])]
        v4 = v4_order(fixed)
        for label, line in (("보통 적정가(14.7배)", lines(days, 1.03 / 0.07)), ("감쇠 성장", decay_lines(days, key, memo))):
            p = portfolio(v4, indexes, cache, SELL, None, line)["포트폴리오"]
            rows.append({"구간": period, "파는 선": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"]})
    table = pd.DataFrame(rows)
    growths = pd.Series([v for v in memo.values() if v is not None])
    print(f"과거 성장률(0~15%): 중앙 {growths.median() * 100:.1f}%, 15% 상한에 걸린 비율 {(growths >= CAP).mean() * 100:.0f}%")
    print(table.to_string(index=False))


if __name__ == "__main__":
    main()
