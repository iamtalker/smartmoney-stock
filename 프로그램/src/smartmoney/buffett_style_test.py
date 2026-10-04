"""버핏 스타일 규칙(v8 후보, 2026-10-03, 사용자 "일단 버핏스타일로 고쳐보고 성적 비교") — 지금 v7과 같은 구간·포트폴리오 계산.

기준: v7(= v5 순서·반반 매도 + 해외 법인·중국 기업 제외 + 최근 3년 영업이익 감소 제외)에 아래를 더함. 정의는 결과를 보기 전에 적음.
  질 문턱(해자의 대용): 연간 ROE가 15% 이상인 해가 80% 이상(연간 자료 7년 이상) AND 연간 영업이익률 평균 10% 이상.
  우상향: 연간 영업이익의 최근 3년 평균 > 가장 오래된 3년 평균(자료 7년 이상).
  보유: 고정 통과 명단에서 빠질 때까지 팔지 않음(`고정 깨질 때까지 보유(근사)`) — 버핏은 좋은 회사를 적정가에 닿았다고 팔지 않음.
변형: v7 지금 / Q1 질 문턱 / Q2 질 문턱 + 우상향 / Q1 + 보유 / Q2 + 보유.
채택 기준은 두지 않음(사용자 요청: 성적 비교 보고). 결과를 보고 사용자가 원칙 우선인지 성적 우선인지 정함.
한계: 태그와 같은 6년 반 표본에서 정의했음, 질 문턱의 15%·10%는 버핏이 흔히 쓰는 기준이지만 한국 표본에 맞춘 값은 아님.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/buffett_style_test.py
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
from smartmoney.v4 import POLICY, TECH, TREND_YEARS

key = load_api_key(g.DART_KEY_PATH)
memo: dict = {}
HOLD = "고정 깨질 때까지 보유(근사)"


def metrics(code: str, annual: int, basis: str) -> dict:
    if (code, annual) not in memo:
        out = {"추세": None, "roe80": False, "margin10": False, "grow": False}
        try:
            table = _ten_years(key, code, annual, basis)
            if len(table):
                years = table["사업연도"].astype(int)
                ops = pd.Series(pd.to_numeric(table["영업이익(억원)"], errors="coerce").values, index=years.values)
                now, then = ops.get(annual), ops.get(annual - TREND_YEARS)
                if pd.notna(now) and pd.notna(then) and then > 0:
                    out["추세"] = now / then - 1
                roe = pd.to_numeric(table["ROE(%)"], errors="coerce").dropna()
                margin = pd.to_numeric(table["영업이익률(%)"], errors="coerce").dropna()
                if len(roe) >= 7 and len(margin) >= 7:
                    out["roe80"] = bool((roe >= 15).mean() >= 0.8)
                    out["margin10"] = bool(margin.mean() >= 10)
                ordered = ops.dropna().sort_index()
                if len(ordered) >= 7:
                    out["grow"] = bool(ordered.iloc[-3:].mean() > ordered.iloc[:3].mean())
        except Exception:
            pass
        memo[(code, annual)] = out
    return memo[(code, annual)]


def order(fixed: pd.DataFrame, mode: str) -> pd.DataFrame:
    """mode: v7 · q1(질 문턱) · q2(질 문턱 + 우상향)."""
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    frame = frame[~(frame["추세"] < 0)]  # v7: 3년 이익 감소 제외
    if mode in ("q1", "q2"):
        frame = frame[frame["roe80"] & frame["margin10"]]
    if mode == "q2":
        frame = frame[frame["grow"]]
    frame = frame.copy()
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    frame["뒤로"] = ((code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)).astype(int)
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
        fixed_raw = part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True)
        fixed = enrich(fixed_raw)
        industry, info = {}, {}
        for day in days:
            value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            value["종목코드"] = value["종목코드"].str.zfill(6)
            industry.update({(day, c): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
            year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
            annual = year if REPORT_CODES[report] == "11011" else year - 1
            basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
            for code in fixed.loc[fixed["기준일"] == day, "종목코드"].astype(str).str.zfill(6):
                info[(day, code)] = metrics(code, annual, basis.get(code, ""))
        codes = fixed["종목코드"].astype(str).str.zfill(6)
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], codes)]
        for column in ("추세", "roe80", "margin10", "grow"):
            fixed[column] = [info.get((d, c), {}).get(column) for d, c in zip(fixed["기준일"], codes)]
        fixed["추세"] = pd.to_numeric(fixed["추세"], errors="coerce")
        for column in ("roe80", "margin10", "grow"):
            fixed[column] = fixed[column].fillna(False).astype(bool)
        fixed_by_day = {d: set(grp["종목코드"].astype(str).str.zfill(6)) for d, grp in fixed.groupby("기준일")}
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        rows, survivors = [], {}
        for label, mode, hold in (("v7 지금", "v7", False), ("Q1 질 문턱", "q1", False), ("Q2 질 문턱 + 우상향", "q2", False),
                                  ("Q1 + 보유", "q1", True), ("Q2 + 보유", "q2", True)):
            picks = order(fixed, mode)
            per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
            if hold:
                p = portfolio(picks, indexes, cache, HOLD, fixed_by_day, None)["포트폴리오"]
            else:
                p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(per_day.mean(), 1), "0종목 기준일": int((per_day == 0).sum())})
            if label in ("Q1 질 문턱", "Q2 질 문턱 + 우상향"):
                survivors[label] = picks["종목명"].value_counts().head(8).to_dict()
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
        for label, names in survivors.items():
            print(f"  {label} 추천 종목(건수): {names}")
