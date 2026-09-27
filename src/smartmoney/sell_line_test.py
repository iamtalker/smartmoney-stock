"""파는 선 비교(README 2026-09-27 사전 등록): 보통 적정가 / 목표가 × 1.5 / × 2 / 끝까지 보유, + 참고로 목표가·성장가.

보통 적정가 = 10년 평균 오너어닝 × (1 + 3%) ÷ (10% − 3%) + 순현금 (추가 성장 가정 없음, 지배주주 몫은 1로 근사).
보통 적정가가 목표가보다 낮으면 목표가를 씀(파는 선이 사는 선보다 낮을 수 없음).
대상: 가장 싼 순 + 기술·게임 감점(사전 등록 대상) 10개, 참고로 마법 공식(PER+ROE) 10개. 두 국면 포트폴리오.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/sell_line_test.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, growth_prices, index_series, latest_detail, portfolio, result_file
from smartmoney.stability_test import PERIODS, enrich

NORMAL_RATE, NORMAL_GROWTH = 0.10, 0.03


def normal_prices(days: list[str]) -> dict[tuple[str, str], float]:
    prices = {}
    for day in days:
        sheet = pd.read_excel(result_file(day), sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        for r in sheet.to_dict("records"):
            oe, cap, close = r.get("오너어닝(10년 평균, 억원)"), r.get("시가총액(원)"), r.get("현재종가(원)")
            if pd.isna(oe) or not cap or not close or oe <= 0:
                continue
            cash = r.get("순현금(억원)") if pd.notna(r.get("순현금(억원)")) else 0
            worth = oe * 1e8 * (1 + NORMAL_GROWTH) / (NORMAL_RATE - NORMAL_GROWTH) + cash * 1e8
            prices[(day, str(r["종목코드"]).zfill(6))] = close * worth / cap
    return prices


def main() -> None:
    name, full = latest_detail()
    print(name)
    indexes, cache = index_series(), {}
    pd.set_option("display.width", 220)
    for period, (first, buy_last, keep_to) in PERIODS.items():
        bs.FIRST, bs.LAST = first, keep_to
        span_frame = full[(full["기준일"] >= first) & (full["기준일"] <= buy_last)]
        span = sorted(span_frame["기준일"].unique())
        fixed = enrich(span_frame[span_frame["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
        median_cv = fixed.groupby("기준일")["cv"].transform("median")
        fixed["감점"] = (fixed["기술·게임"] == True) & (fixed["cv"] > median_cv)  # noqa: E712
        cheap = (fixed.dropna(subset=["margin"]).sort_values(["기준일", "감점", "margin"], ascending=[True, True, False])
                 .groupby("기준일").head(10).reset_index(drop=True))
        magic = fixed.dropna(subset=["per", "roe"])
        magic = magic[magic["per"] > 0].copy()
        magic["순위합"] = magic.groupby("기준일")["per"].rank() + magic.groupby("기준일")["roe"].rank(ascending=False)
        magic = magic.sort_values(["기준일", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        normal = normal_prices(span)
        growth = growth_prices(span, "고정 통과 전체")
        rows = []
        for label, frame in (("가장 싼 순 + 기술·게임 감점", cheap), ("마법 공식(PER+ROE)", magic)):
            targets = dict(zip(zip(frame["기준일"], frame["종목코드"]), frame["목표주가(원)"]))
            lines = {
                "목표가 매도": ("목표가 매도(v3)", None),
                "보통 적정가 매도": ("성장 감정사 가격에 전부 매도", normal),
                "목표가 × 1.5 매도": ("성장 감정사 가격에 전부 매도", {k: v * 1.5 for k, v in targets.items() if pd.notna(v)}),
                "목표가 × 2 매도": ("성장 감정사 가격에 전부 매도", {k: v * 2 for k, v in targets.items() if pd.notna(v)}),
                "성장가 매도(참고)": ("성장 감정사 가격에 전부 매도", growth),
                "끝까지 보유": ("끝까지 보유(참고)", None),
            }
            for line, (method, prices) in lines.items():
                p = portfolio(frame, indexes, cache, method, None, prices)["포트폴리오"]
                rows.append({"종목 고르기": label, "파는 선": line, "구간 최대 낙폭%": p["최대 낙폭%(2023년 말까지)"],
                             "지금까지 누적%": p["누적 수익%(지금까지)"], "지금까지 최대 낙폭%": p["최대 낙폭%(지금까지)"]})
        ratio = pd.Series([normal[k] / v for k, v in dict(zip(zip(cheap["기준일"], cheap["종목코드"]), cheap["목표주가(원)"])).items()
                           if k in normal and pd.notna(v) and v > 0])
        print(f"\n== {period} ({len(span)}개) — 보통 적정가 ÷ 목표가: 중앙 {ratio.median():.2f}, 25~75% {ratio.quantile(.25):.2f}~{ratio.quantile(.75):.2f}")
        print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    main()
