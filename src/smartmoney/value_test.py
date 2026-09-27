"""가치만(촉매 폐기, 2026-09-27 사용자): 몇 개(전부 vs 10개 — ROE / 목표가 가까운 / 가장 싼) × 비중(같은 금액 vs 저평가 여유 비례),
성장가 매도·목표가 매도. 기간은 bear_score.FIRST~LAST(지금은 2021-12~2023-12 기준일, 6년 반 재현 뒤 넓힐 것).
최종 후보 둘(사용자 "둘 다 돌려보자"): 10개·ROE 순 / 전부·싼 만큼 더.

usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/value_test.py
"""
import sys

import pandas as pd

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.bear_score import FIRST, GROUPS, LAST, growth_prices, index_series, latest_detail, portfolio, result_file

name, full = latest_detail()
detail = full[(full["기준일"] >= FIRST) & (full["기준일"] <= LAST)]
fixed = detail[detail["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True)

# 기준일별 시트에서 ROE·저평가 여유
extra = []
for day in sorted(fixed["기준일"].unique()):
    sheet = pd.read_excel(result_file(day), sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
    for code, roe, margin in zip(sheet["종목코드"].str.zfill(6), pd.to_numeric(sheet["ROE(%)"], errors="coerce"),
                                 pd.to_numeric(sheet["저평가 여유(%)"], errors="coerce")):
        extra.append({"기준일": day, "종목코드": code, "roe": roe, "margin": margin})
fixed = fixed.merge(pd.DataFrame(extra), on=["기준일", "종목코드"], how="left")


def top(frame, key, ascending):
    return frame.sort_values(["기준일", key], ascending=[True, ascending]).groupby("기준일").head(10).reset_index(drop=True)


frames = {
    "전부 · 같은 금액": fixed,
    "전부 · 싼 만큼 더(저평가 여유 비례)": fixed.assign(weight=fixed["margin"].clip(lower=0)),
    "10개 · ROE 순": top(fixed, "roe", False),
    "10개 · 목표가 가까운 순": top(fixed, "margin", True),
    "10개 · 가장 싼 순": top(fixed, "margin", False),
}
growth = growth_prices(sorted(fixed["기준일"].unique()), "고정 통과 전체")
indexes, cache, rows = index_series(), {}, []
for label, frame in frames.items():
    for method in ("성장 감정사 가격에 전부 매도", "목표가 매도(v3)"):
        p = portfolio(frame, indexes, cache, method, None, growth)["포트폴리오"]
        rows.append({"가치 전략": label, "매도": "성장가" if "성장" in method else "목표가",
                     "하락장 최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "회복 일수": p["회복 일수(바닥→고점 회복)"],
                     "2023년 말 누적%": p["누적 수익%(2023년 말)"], "지금까지 누적%": p["누적 수익%(지금까지)"],
                     "지금까지 최대 낙폭%": p["최대 낙폭%(지금까지)"], "기준일당 종목": round(len(frame) / frame["기준일"].nunique(), 1)})
pd.set_option("display.width", 220)
print(name)
print(pd.DataFrame(rows).sort_values(["매도", "지금까지 누적%"], ascending=[False, False]).to_string(index=False))
