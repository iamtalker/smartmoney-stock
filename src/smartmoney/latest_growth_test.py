"""최신 실적(올해 누적 영업이익 증가율)으로 거르면 어떻게 되나(2026-10-03, SOOP 사례, 사용자 "1 2 3 다 해봐" 중 2번) — **검증만, 규칙은 안 바꿈**.
배경: 규칙은 연간 재무를 써서 올해 꺾인 분기 실적(SOOP 올해 누적 −42%)을 늦게 반영함.
정의(결과를 보기 전에 적음): '영업이익 증가율(%)' = 그 기준일의 최근 보고서 누적 영업이익 ÷ 작년 같은 기간 − 1(결과 파일 '고정 통과 전체' 시트의 같은 열).
기준 포트폴리오: v9(T1 이익 추세 제외 + 해외 법인 제외 + 순서·반반 매도). 변형: 증가율이 −20%·−30%·−40% 이하이면 후보에서 제외(자료가 없으면 남김).
채택 후보 기준(참고용, 규칙 변경은 사용자 결정): 세 구간 중 ① 누적이 늘고 낙폭이 0.5%p 넘게 깊어지지 않은 구간이 2개 이상, ② 어느 구간도 누적이 5%p 넘게 줄지 않음.
보고용: 이 필터로 빠지는 추천(골프존·SOOP 등)과 들어오는 추천.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/latest_growth_test.py
"""
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.trend2_test import order, series

LIMITS = (-20, -30, -40)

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
        industry, info, growth = {}, {}, {}
        for day in days:
            path = result_file(day)
            value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            value["종목코드"] = value["종목코드"].str.zfill(6)
            industry.update({(day, c): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
            sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
            if "영업이익 증가율(%)" in sheet:
                for c, v in zip(sheet["종목코드"].str.zfill(6), pd.to_numeric(sheet["영업이익 증가율(%)"], errors="coerce")):
                    growth[(day, c)] = v
            year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
            annual = year if REPORT_CODES[report] == "11011" else year - 1
            basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
            for code in fixed.loc[fixed["기준일"] == day, "종목코드"].astype(str).str.zfill(6):
                info[(day, code)] = series(code, annual, basis.get(code, ""))
        codes = fixed["종목코드"].astype(str).str.zfill(6)
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], codes)]
        fixed["시리즈"] = [info.get((d, c), {0: None, 1: None, 2: None, 3: None}) for d, c in zip(fixed["기준일"], codes)]
        fixed["최신증가율"] = [growth.get((d, c)) for d, c in zip(fixed["기준일"], codes)]
        fixed["최신증가율"] = pd.to_numeric(fixed["최신증가율"], errors="coerce")
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        rows, base = [], None
        for label, limit in [("v9 그대로", None)] + [(f"올해 영업이익 {x}% 이하 제외", x) for x in LIMITS]:
            f = fixed if limit is None else fixed[~(fixed["최신증가율"] <= limit)]
            picks = order(f, "T1")
            if limit is None:
                base = picks
            per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
            p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(per_day.mean(), 1)})
            if limit == -30:
                was, now = set(zip(base["기준일"], base["종목코드"])), set(zip(picks["기준일"], picks["종목코드"]))
                out = base[[(d, c) in was - now for d, c in zip(base["기준일"], base["종목코드"])]]
                inn = picks[[(d, c) in now - was for d, c in zip(picks["기준일"], picks["종목코드"])]]
                print(f"  [{period}] -30% 이하 제외로 빠진 추천 {len(out)}건 {out['종목명'].value_counts().head(8).to_dict()} / 들어온 추천 {len(inn)}건 {inn['종목명'].value_counts().head(6).to_dict()}")
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
