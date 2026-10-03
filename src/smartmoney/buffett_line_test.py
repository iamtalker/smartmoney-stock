"""파는 선 비교(2026-10-03) — 지금(보통 적정가 14.7배) vs 버핏 선(오너어닝 수익률 = 국채 수익률인 가격: 3%·4%·5% = 33.3·25·20배) vs 끝까지 보유.
판정용 아님(결과를 보기 전 기준을 적지 않음) — final_test와 같은 구간·포트폴리오 계산, 순서는 지금 v4 그대로.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/buffett_line_test.py
"""
import sys

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines, v4_order
from smartmoney.stability_test import enrich

YIELDS = (0.03, 0.04, 0.05)

name, full = latest_detail()
print(name)
indexes, cache = index_series(), {}
pd.set_option("display.width", 220)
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
    picks = v4_order(fixed)
    rows = []

    def add(label, method, line):
        p = portfolio(picks, indexes, cache, method, None, line)["포트폴리오"]
        rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"]})

    add("지금: 보통 적정가(14.7배)에 매도", SELL, lines(days, 1.03 / 0.07))
    for y in YIELDS:
        add(f"버핏 선: 오너어닝 수익률 {y * 100:.0f}% ({1 / y:.1f}배)에 매도", SELL, lines(days, 1 / y))
    add("끝까지 보유(참고)", "끝까지 보유(참고)", None)
    line_now = lines(days, 1.03 / 0.07)
    for y in YIELDS:  # 절반은 지금 선(보통 적정가), 절반은 버핏 선에서 팖
        p = portfolio(picks, indexes, cache, SELL, None, line_now, lines(days, 1 / y))["포트폴리오"]
        rows.append({"전략": f"반반: 보통 적정가 절반 + 버핏 선({y * 100:.0f}%) 절반",
                     "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"]})
    print(f"\n== {period} (기준일 {len(days)}개)")
    print(pd.DataFrame(rows).to_string(index=False))
