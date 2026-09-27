"""6년 반 최종 판정(README 2026-09-27 19:40 사전 등록): v4 vs v3 vs 고정 통과 전체 vs 시장, 파는 배수 10~15배.

구간(산 날): A 2020-04~2021-11 / B 2021-12~2023-12 / C 2024-01~2026-06, 매달 같은 금액, 2026-09까지.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/final_test.py
읽기만 함(결과 파일 + 재무 캐시 + 가격 출처).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.stability_test import enrich
from smartmoney.v4 import POLICY, TECH, _parent_share

PERIODS = {"A 2020-04~2021-11": ("2020-04-01", "2021-11-30"),
           "B 2021-12~2023-12": ("2021-12-01", "2023-12-31"),
           "C 2024-01~2026-06": ("2024-01-01", "2026-06-30")}
MULTIPLES = (10, 11, 12, 13, 14, 15)
SELL = "성장 감정사 가격에 전부 매도"  # 주어진 선(line)에 닿으면 전부 매도 — 선은 아래에서 만듦


def lines(days: list[str], multiple: float) -> dict[tuple[str, str], float]:
    """10년 평균 오너어닝 × 배수 × 지배주주 몫 + 순현금 × 지배주주 몫(주당), 목표가보다 낮으면 목표가."""
    out = {}
    for day in days:
        sheet = pd.read_excel(result_file(day), sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        for r in sheet.to_dict("records"):
            row = pd.Series(r)
            avg, cap, close = row.get("오너어닝(10년 평균, 억원)"), row.get("시가총액(원)"), row.get("현재종가(원)")
            if pd.isna(avg) or avg <= 0 or not cap or not close:
                continue
            share = _parent_share(row)
            net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
            price = close * (avg * multiple + net) * 1e8 * share / cap
            target = row.get("목표주가(원)")
            out[(day, str(r["종목코드"]).zfill(6))] = max(price, target) if pd.notna(target) else price
    return out


def v4_order(fixed: pd.DataFrame) -> pd.DataFrame:
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    frame["뒤로"] = (code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


def main() -> None:
    name, full = latest_detail()
    print(name)
    indexes, cache = index_series(), {}
    pd.set_option("display.width", 220)
    summary = []
    for period, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        part = full[(full["기준일"] >= first) & (full["기준일"] <= last)]
        days = sorted(part["기준일"].unique())
        fixed_raw = part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True)
        fixed = enrich(fixed_raw)
        industry = {}
        for day in days:
            value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            industry.update({(day, c.zfill(6)): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], fixed["종목코드"])]
        v4 = v4_order(fixed)
        v3 = part[part["그룹"] == GROUPS["v3 고정+촉매"]].reset_index(drop=True)
        rows = []

        def add(label, frame, method, line):
            result = portfolio(frame, indexes, cache, method, None, line)
            p = result["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(len(frame) / max(frame["기준일"].nunique(), 1), 1)})
            return result

        base = add("v3 (촉매 순, 목표가 매도)", v3, "목표가 매도(v3)", None)
        add("고정 통과 전체 (목표가 매도)", fixed_raw, "목표가 매도(v3)", None)
        for k in MULTIPLES:
            add(f"v4 · 파는 선 {k}배", v4, SELL, lines(days, k))
        add("v4 · 보통 적정가(14.7배)", v4, SELL, lines(days, 1.03 / 0.07))
        add("v4 · 목표가 매도(참고)", v4, "목표가 매도(v3)", None)
        add("v4 · 끝까지 보유(참고)", v4, "끝까지 보유(참고)", None)
        m = base["시장"]
        rows.append({"전략": "시장(같은 날 같은 금액)", "최대 낙폭%": m["최대 낙폭%(2023년 말까지)"], "누적%": m["누적 수익%(지금까지)"]})
        table = pd.DataFrame(rows)
        table.insert(0, "구간", f"{period} ({len(days)}개)")
        summary.append(table)
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(table.drop(columns="구간").to_string(index=False))
    out = Path(__file__).resolve().parents[2] / "output" / "검증" / "v4_최종판정.xlsx"
    pd.concat(summary).to_excel(out, index=False)
    print(f"\n저장: {out.name}")


if __name__ == "__main__":
    main()
