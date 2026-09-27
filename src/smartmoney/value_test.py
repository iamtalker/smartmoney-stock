"""가치만(촉매 폐기, 2026-09-27 사용자): 몇 개(전부 vs 10개 — ROE / 목표가 가까운 / 가장 싼) × 비중(같은 금액 vs 저평가 여유 비례),
성장가 매도·목표가 매도. 기간은 bear_score.FIRST~LAST(지금은 2021-12~2023-12 기준일, 6년 반 재현 뒤 넓힐 것).
최종 후보 둘(사용자 "둘 다 돌려보자"): 10개·ROE 순 / 전부·싼 만큼 더.

usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/value_test.py
"""
import sys

import pandas as pd

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, growth_prices, index_series, latest_detail, portfolio, result_file

PERIODS = {"하락장 기준일(2021-12~2023-12)": ("2021-12-01", "2023-12-31"),
           "강세장 기준일(2024-10~2026-06)": ("2024-10-01", "2026-09-30")}
KEEP_TO = {"하락장 기준일(2021-12~2023-12)": "2023-12-31", "강세장 기준일(2024-10~2026-06)": "2026-09-30"}


def top(frame, key, ascending):
    return frame.sort_values(["기준일", key], ascending=[True, ascending]).groupby("기준일").head(10).reset_index(drop=True)


name, full = latest_detail()
print(name)
indexes, cache = index_series(), {}
for period, (first, last) in PERIODS.items():
    # portfolio()는 bear_score.FIRST부터 달력을 만들고 LAST까지 낙폭을 잼 → 구간마다 바꿔 씀
    bs.FIRST, bs.LAST = first, KEEP_TO[period]
    buy_last = "2026-06-30" if "강세장" in period else last
    detail = full[(full["기준일"] >= first) & (full["기준일"] <= buy_last)]
    fixed = detail[detail["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True)
    extra = []
    for day in sorted(fixed["기준일"].unique()):
        sheet = pd.read_excel(result_file(day), sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        for code, roe, margin in zip(sheet["종목코드"].str.zfill(6), pd.to_numeric(sheet["ROE(%)"], errors="coerce"),
                                     pd.to_numeric(sheet["저평가 여유(%)"], errors="coerce")):
            extra.append({"기준일": day, "종목코드": code, "roe": roe, "margin": margin})
    fixed = fixed.merge(pd.DataFrame(extra), on=["기준일", "종목코드"], how="left")
    frames = {
        "전부 · 같은 금액": fixed,
        "전부 · 싼 만큼 더": fixed.assign(weight=fixed["margin"].clip(lower=0)),
        "10개 · ROE 순": top(fixed, "roe", False),
        "10개 · 가장 싼 순": top(fixed, "margin", False),
    }
    growth = growth_prices(sorted(fixed["기준일"].unique()), "고정 통과 전체")
    rows = []
    for label, frame in frames.items():
        for method in ("성장 감정사 가격에 전부 매도", "목표가 매도(v3)"):
            result = portfolio(frame, indexes, cache, method, None, growth)
            p = result["포트폴리오"]
            rows.append({"가치 전략": label, "매도": "성장가" if "성장" in method else "목표가",
                         "구간 최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "회복 일수": p["회복 일수(바닥→고점 회복)"],
                         "지금까지 누적%": p["누적 수익%(지금까지)"], "기준일당 종목": round(len(frame) / frame["기준일"].nunique(), 1)})
        if label == "전부 · 같은 금액":
            m = result["시장"]
            rows.append({"가치 전략": "시장(같은 날 같은 금액)", "매도": "보유", "구간 최대 낙폭%": m["최대 낙폭%(2023년 말까지)"],
                         "회복 일수": m["회복 일수(바닥→고점 회복)"], "지금까지 누적%": m["누적 수익%(지금까지)"]})
    pd.set_option("display.width", 200)
    print()
    print(f"== {period}, 기준일 {fixed['기준일'].nunique()}개")
    print(pd.DataFrame(rows).to_string(index=False))
