"""v4 vs v4 + 'ROE(최근 12개월) < 10년 평균 ROE → 뒤로' — final_test와 같은 구간·포트폴리오 계산."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.v4 import POLICY, TECH


def order(fixed: pd.DataFrame, roe_penalty: bool) -> pd.DataFrame:
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    frame["뒤로"] = ((code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)).astype(int)
    if roe_penalty:
        frame["뒤로"] += (frame["roe"] < frame["roe10"]).astype(int)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


name, full = latest_detail()
indexes, cache = index_series(), {}
pd.set_option("display.width", 220)
out = []
for period, (first, last) in PERIODS.items():
    bs.FIRST, bs.LAST = first, "2026-09-30"
    part = full[(full["기준일"] >= first) & (full["기준일"] <= last)]
    days = sorted(part["기준일"].unique())
    fixed = enrich(part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
    industry, roe10 = {}, {}
    for day in days:
        value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
        for c, i, r in zip(value["종목코드"], value["업종코드"].fillna(""), value["10년 평균 ROE(%)"]):
            industry[(day, c.zfill(6))] = str(i)[:2]
            roe10[(day, c.zfill(6))] = r
    fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], fixed["종목코드"])]
    fixed["roe10"] = pd.to_numeric(pd.Series([roe10.get((d, c)) for d, c in zip(fixed["기준일"], fixed["종목코드"])]), errors="coerce")
    line = lines(days, 1.03 / 0.07)
    for label, pen in (("v4 지금", False), ("v4 + ROE 평균 밑 뒤로", True)):
        picks = order(fixed, pen)
        p = portfolio(picks, indexes, cache, SELL, None, line)["포트폴리오"]
        out.append({"구간": f"{period} ({len(days)}개)", "전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"],
                    "누적%": p["누적 수익%(지금까지)"],
                    "ROE 평균 밑 비율%": round((picks["roe"] < picks["roe10"]).mean() * 100, 1)})
print(name)
print(pd.DataFrame(out).to_string(index=False))
