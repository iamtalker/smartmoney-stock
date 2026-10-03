"""v4 지금 vs + ROE 평균 밑 vs + 분기 영업이익 편차 vs 둘 다(2026-10-03) — final_test와 같은 구간·포트폴리오 계산.
판정용 아님(결과를 보기 전 기준을 따로 적지 않았음) — 무엇이 달라지는지만 보고.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/penalty_test.py
"""
import sys

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney import gui_excel as g
from smartmoney import v4 as rule
from smartmoney.analysis.opendart import load_api_key
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.v4 import POLICY, TECH

VARIANTS = (("v4 지금", False, False), ("+ ROE 평균 밑", True, False), ("+ 계절 탄다", False, True), ("+ 둘 다", True, True))


def order(fixed: pd.DataFrame, roe_penalty: bool, season_penalty: bool) -> pd.DataFrame:
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    frame["뒤로"] = ((code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)).astype(int)
    if roe_penalty:
        frame["뒤로"] += (frame["roe"] < frame["roe10"]).astype(int)
    if season_penalty:
        season_median = frame.groupby("기준일")["계절"].transform("median")
        frame["뒤로"] += (frame["계절"] > season_median).astype(int)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


key = load_api_key(g.DART_KEY_PATH)
name, full = latest_detail()
indexes, cache = index_series(), {}
pd.set_option("display.width", 220)
out = []
for period, (first, last) in PERIODS.items():
    bs.FIRST, bs.LAST = first, "2026-09-30"
    part = full[(full["기준일"] >= first) & (full["기준일"] <= last)]
    days = sorted(part["기준일"].unique())
    fixed = enrich(part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
    industry, roe10, season = {}, {}, {}
    for day in days:
        value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
        value["종목코드"] = value["종목코드"].str.zfill(6)
        for c, i in zip(value["종목코드"], value["업종코드"].fillna("")):
            industry[(day, c)] = str(i)[:2]
        codes = fixed.loc[fixed["기준일"] == day, "종목코드"].astype(str).str.zfill(6).tolist()
        report = str(value["보고서코드"].dropna().iloc[0])
        fiscal = int(value["사업연도"].dropna().iloc[0])
        annual = fiscal if report == "11011" else fiscal - 1
        basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
        passed = pd.read_excel(result_file(day), sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        if "10년 평균 ROE(%)" in passed:
            for c, r in zip(passed["종목코드"].str.zfill(6), passed["10년 평균 ROE(%)"]):
                roe10[(day, c)] = r
        else:  # 2024-12~2026-03 옛 형식 파일 — 저장된 재무에서 같은 식으로
            for c, r in rule._roe_average(codes, key, annual, basis).items():
                roe10[(day, c)] = r
        for c, v in rule._seasonality(codes, key, annual, basis).items():
            season[(day, c)] = v
    codes_all = fixed["종목코드"].astype(str).str.zfill(6)
    fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], codes_all)]
    fixed["roe10"] = pd.to_numeric(pd.Series([roe10.get((d, c)) for d, c in zip(fixed["기준일"], codes_all)]), errors="coerce")
    fixed["계절"] = pd.to_numeric(pd.Series([season.get((d, c)) for d, c in zip(fixed["기준일"], codes_all)]), errors="coerce")
    line = lines(days, 1.03 / 0.07)
    for label, roe_pen, season_pen in VARIANTS:
        picks = order(fixed, roe_pen, season_pen)
        p = portfolio(picks, indexes, cache, SELL, None, line)["포트폴리오"]
        out.append({"구간": f"{period} ({len(days)}개)", "전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"],
                    "누적%": p["누적 수익%(지금까지)"],
                    "ROE 평균 밑%": round((picks["roe"] < picks["roe10"]).mean() * 100, 1),
                    "계절 탄다%": round((picks["계절"] > picks.groupby("기준일")["계절"].transform("median")).mean() * 100, 1)})
print(name)
print(pd.DataFrame(out).to_string(index=False))
