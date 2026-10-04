"""원자재·사이클형 사업을 버핏처럼 다루면(2026-10-03, 금호석유화학 사례) — v5(반반 매도) 순서·포트폴리오 그대로, 후보만 바꿈.

사전 등록(결과를 보기 전에 적음):
- 사이클 업종 = stability_test.CYCLE (KSIC 05~08 광업, 19 정유, 20 화학, 24 1차 금속, 31 조선 등 운송장비, 50 해운).
- 변형 A '피한다': 사이클 업종은 후보에서 뺌(빈 자리는 다음 순위가 채움).
- 변형 B '안전마진 2배': 사이클 업종은 주가가 목표주가의 절반 이하일 때만 후보(저평가 여유 ≥ 100%).
- 채택 기준: 세 구간(A 2020-04~2021-11 · B 2021-12~2023-12 · C 2024-01~2026-06) 중 ① 누적이 늘고 낙폭이 0.5%p 넘게
  깊어지지 않은 구간이 2개 이상, ② 어느 구간도 누적이 5%p 넘게 줄지 않음. 둘 다 만족해야 채택. 아니면 규칙은 그대로.
- 강세장(A·B 일부)에서 사이클주가 가장 많이 올라 손해일 수 있음 — 이미 2026-09-27 사이클 '감점'에서 본 현상(HISTORY).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/commodity_test.py
"""
import sys

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.v4 import POLICY, TECH


def order(fixed: pd.DataFrame, variant: str) -> pd.DataFrame:
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    if variant == "A 피한다":
        frame = frame[~frame["경기민감"].fillna(False)]
    elif variant == "B 안전마진 2배":
        frame = frame[~frame["경기민감"].fillna(False) | (frame["margin"] >= 100)]
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    frame["뒤로"] = ((code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)).astype(int)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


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
    first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)  # v5 반반
    rows, removed = [], {}
    base_picks = None
    for variant in ("지금 v5", "A 피한다", "B 안전마진 2배"):
        picks = order(fixed, variant)
        if variant == "지금 v5":
            base_picks = picks
        p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
        rows.append({"전략": variant, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                     "사이클 업종 추천%": round(picks["경기민감"].fillna(False).mean() * 100, 1)})
        if variant != "지금 v5":
            was = set(zip(base_picks["기준일"], base_picks["종목코드"]))
            now = set(zip(picks["기준일"], picks["종목코드"]))
            gone = base_picks[[(d, c) in was - now for d, c in zip(base_picks["기준일"], base_picks["종목코드"])]]
            removed[variant] = gone["종목명"].value_counts().head(8).to_dict() if "종목명" in gone else {}
    print(f"\n== {period} (기준일 {len(days)}개)")
    print(pd.DataFrame(rows).to_string(index=False))
    for variant, names in removed.items():
        print(f"  {variant}에서 빠진 추천(건수): {names}")
