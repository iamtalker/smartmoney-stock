"""3년 이익 추세 감점(2026-10-03, v7 후보) — 기준은 v5(사용자 결정). v5(반반 매도)와 같은 구간·포트폴리오 계산.

정의(결과를 보기 전에 적음): 3년 추세 = 최근 사업연도 영업이익 ÷ 3년 전 영업이익 − 1 (diagnose._ten_years의 연간 표, 3년 전 영업이익이 0 이하면 판단 안 함).
  변형 '감점': 추세 < 0이면 순서를 뒤로(기존 '뒤로 보냄'과 같은 자리). 변형 '제외(참고)': 추세 < 0이면 후보에서 뺌.
채택 기준: 세 구간(A 2020-04~2021-11 · B 2021-12~2023-12 · C 2024-01~2026-06) 중 ① 누적이 늘고 낙폭이 0.5%p 넘게 깊어지지 않은 구간이 2개 이상,
  ② 어느 구간도 누적이 5%p 넘게 줄지 않음. 둘 다여야 '감점'을 v7로 채택. 아니면 v5 그대로(v7 안 만듦). '제외'는 참고만.
보고용: 빠지거나 뒤로 간 추천(골프존·금호석유화학 포함), 기준일당 종목 수.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/trend_test.py
"""
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES, load_api_key
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.diagnose import _ten_years
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.v4 import POLICY, TECH

YEARS = 3
key = load_api_key(g.DART_KEY_PATH)
memo: dict = {}


def trend(code: str, annual: int, basis: str) -> float | None:
    if (code, annual) not in memo:
        try:
            table = _ten_years(key, code, annual, basis)
            ops = dict(zip(table["사업연도"].astype(int), pd.to_numeric(table["영업이익(억원)"], errors="coerce"))) if len(table) else {}
            now, then = ops.get(annual), ops.get(annual - YEARS)
            memo[(code, annual)] = now / then - 1 if pd.notna(now) and pd.notna(then) and then > 0 else None
        except Exception:
            memo[(code, annual)] = None
    return memo[(code, annual)]


def order(fixed: pd.DataFrame, mode: str) -> pd.DataFrame:
    """mode: 'now'(v5) · 'penalty'(추세 < 0 뒤로) · 'drop'(추세 < 0 제외, 참고)."""
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    down = frame["추세"] < 0
    if mode == "drop":
        frame = frame[~down.reindex(frame.index).fillna(False)]
        down = frame["추세"] < 0
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    by_industry = (code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)
    by_trend = (frame["추세"] < 0) if mode == "penalty" else pd.Series(False, index=frame.index)
    frame["뒤로"] = (by_industry | by_trend.fillna(False)).astype(int)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


if __name__ == "__main__":
    name, full = latest_detail()
    print(name)
    indexes, cache = index_series(), {}
    pd.set_option("display.width", 220)
    for period, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        part = full[(full["기준일"] >= first) & (full["기준일"] <= last)]
        days = sorted(part["기준일"].unique())
        fixed = enrich(part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
        industry, slope = {}, {}
        for day in days:
            value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            value["종목코드"] = value["종목코드"].str.zfill(6)
            industry.update({(day, c): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
            year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
            annual = year if REPORT_CODES[report] == "11011" else year - 1
            basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
            for code in fixed.loc[fixed["기준일"] == day, "종목코드"].astype(str).str.zfill(6):
                slope[(day, code)] = trend(code, annual, basis.get(code, ""))
        codes = fixed["종목코드"].astype(str).str.zfill(6)
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], codes)]
        fixed["추세"] = pd.to_numeric(pd.Series([slope.get((d, c)) for d, c in zip(fixed["기준일"], codes)], index=fixed.index), errors="coerce")
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        rows, base = [], None
        for label, mode in (("지금 v5", "now"), ("v5 + 3년 추세 감점", "penalty"), ("제외(참고)", "drop")):
            picks = order(fixed, mode)
            base = picks if mode == "now" else base
            per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
            p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(per_day.mean(), 1), "추세<0 추천 비율%": round((picks["추세"] < 0).mean() * 100, 1)})
            if mode == "penalty":
                was, now = set(zip(base["기준일"], base["종목코드"])), set(zip(picks["기준일"], picks["종목코드"]))
                out = base[[(d, c) in was - now for d, c in zip(base["기준일"], base["종목코드"])]]
                inn = picks[[(d, c) in now - was for d, c in zip(picks["기준일"], picks["종목코드"])]]
                print(f"  [{period}] 감점으로 빠진 추천 {len(out)}건: {out['종목명'].value_counts().head(8).to_dict()}")
                print(f"  [{period}] 감점으로 들어온 추천 {len(inn)}건: {inn['종목명'].value_counts().head(8).to_dict()}")
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
