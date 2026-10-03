"""3년 이익 추세 제외 방식 비교(2026-10-03, v7 후보 개선) — '바닥 찍고 회복 중인 회사'와 '연속으로 무너지는 회사'를 나눔.
같은 구간·포트폴리오 계산(v5 반반 매도), 추천 순서·고정·해외 법인 제외는 v7 그대로. 정의는 결과를 보기 전에 적음.

변형(연간 영업이익 OP, t = 최근 사업연도):
  v7 지금: OP[t] < OP[t−3]이면 제외(양 끝만 비교, OP[t−3] > 0일 때).
  T1 연속 약화만 제외: OP[t] < OP[t−3] AND OP[t] < OP[t−1]일 때만 제외(직전 해보다도 낮을 때). 회복 중이면(OP[t] ≥ OP[t−1]) 통과.
  T2 평균 비교: (OP[t]+OP[t−1])÷2 < (OP[t−2]+OP[t−3])÷2이면 제외(한 해의 흔들림을 줄임).
  (OP[t−3] ≤ 0 이거나 자료가 없으면 어느 변형도 판단하지 않고 남김.)
채택 기준(사전 등록, v7 대비): 세 구간(A 2020-04~2021-11 · B 2021-12~2023-12 · C 2024-01~2026-06) 중
  ① 누적이 늘고 낙폭이 0.5%p 넘게 깊어지지 않은 구간이 2개 이상, ② 어느 구간도 누적이 5%p 넘게 줄지 않음. 둘 다여야 채택. 아니면 v7 그대로.
보고용: v7과 달라지는 추천(골프존·금호석유화학·영원무역홀딩스 포함 여부).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/trend2_test.py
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

key = load_api_key(g.DART_KEY_PATH)
memo: dict = {}


def series(code: str, annual: int, basis: str) -> dict:
    """OP[t], OP[t-1], OP[t-2], OP[t-3] (억원, 없으면 None)."""
    if (code, annual) not in memo:
        out = {}
        try:
            table = _ten_years(key, code, annual, basis)
            ops = dict(zip(table["사업연도"].astype(int), pd.to_numeric(table["영업이익(억원)"], errors="coerce"))) if len(table) else {}
        except Exception:
            ops = {}
        for k in range(4):
            v = ops.get(annual - k)
            out[k] = None if v is None or pd.isna(v) else float(v)
        memo[(code, annual)] = out
    return memo[(code, annual)]


def excluded(s: dict, mode: str) -> bool:
    t, p, q, r = s[0], s[1], s[2], s[3]  # t, t-1, t-2, t-3
    if t is None or r is None or r <= 0:
        return False
    if mode == "v7":
        return t < r
    if mode == "T1":
        return t < r and p is not None and t < p
    if mode == "T2":
        if p is None or q is None:
            return False
        return (t + p) / 2 < (q + r) / 2
    return False


def order(fixed: pd.DataFrame, mode: str) -> pd.DataFrame:
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    drop = pd.Series([excluded(s, mode) for s in frame["시리즈"]], index=frame.index)
    frame = frame[~drop].copy()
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
        fixed = enrich(part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
        industry, info = {}, {}
        for day in days:
            value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            value["종목코드"] = value["종목코드"].str.zfill(6)
            industry.update({(day, c): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
            year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
            annual = year if REPORT_CODES[report] == "11011" else year - 1
            basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
            for code in fixed.loc[fixed["기준일"] == day, "종목코드"].astype(str).str.zfill(6):
                info[(day, code)] = series(code, annual, basis.get(code, ""))
        codes = fixed["종목코드"].astype(str).str.zfill(6)
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], codes)]
        fixed["시리즈"] = [info.get((d, c), {0: None, 1: None, 2: None, 3: None}) for d, c in zip(fixed["기준일"], codes)]
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        rows, base = [], None
        for label, mode in (("v7 지금", "v7"), ("T1 연속 약화만 제외", "T1"), ("T2 2년 평균 비교", "T2")):
            picks = order(fixed, mode)
            if mode == "v7":
                base = picks
            per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
            p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(per_day.mean(), 1)})
            if mode != "v7":
                was, now = set(zip(base["기준일"], base["종목코드"])), set(zip(picks["기준일"], picks["종목코드"]))
                inn = picks[[(d, c) in now - was for d, c in zip(picks["기준일"], picks["종목코드"])]]
                out = base[[(d, c) in was - now for d, c in zip(base["기준일"], base["종목코드"])]]
                print(f"  [{period}] {label}: v7에 없다가 들어온 추천 {len(inn)}건 {inn['종목명'].value_counts().head(8).to_dict()} / 빠진 추천 {len(out)}건")
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
