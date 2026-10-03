"""올해 영업이익 제외 기준을 '임의 숫자' 없이 정하면(2026-10-04, 사용자 "왜 하필 -20부터" → "돌려봐") — **검증만, 규칙은 안 바꿈**.
기준 포트폴리오: v9. 변형 ① 올해 누적 영업이익이 작년 같은 기간보다 줄었으면(증가율 < 0) 제외. 변형 ② 올해 누적이 작년 동기보다 낮고 AND 작년 연간 영업이익이 3년 전보다 낮을 때만 제외('계속 줄어드는' 논리의 올해판; 3년 전이 0 이하면 남김). 자료 없으면 남김.
사전 기준(결과 보기 전, 이전 시험과 같음): 세 구간(A·B·C) 중 ① 누적↑·낙폭 0.5%p 이내 구간 2개 이상 AND ② 어느 구간도 누적이 v9보다 5%p 넘게 줄지 않음. 두 변형 모두 따로 판정, 통과해도 채택은 사용자 결정.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/latest_growth_zero_test.py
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
        fixed["작년이3년전보다낮음"] = [bool(s[0] is not None and s[3] is not None and s[3] > 0 and s[0] < s[3]) for s in fixed["시리즈"]]
        for label, limit in [("v9 그대로", None), ("올해 줄었으면 제외(<0)", 0), ("올해 줄고 작년도 3년 전보다 낮으면 제외", 1)]:
            if limit is None:
                f = fixed
            elif limit == 0:
                f = fixed[~(fixed["최신증가율"] < 0)]
            else:
                f = fixed[~((fixed["최신증가율"] < 0) & fixed["작년이3년전보다낮음"])]
            picks = order(f, "T1")
            if limit is None:
                base = picks
            per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
            p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(per_day.mean(), 1)})
            if limit == 0:
                was, now = set(zip(base["기준일"], base["종목코드"])), set(zip(picks["기준일"], picks["종목코드"]))
                out = base[[(d, c) in was - now for d, c in zip(base["기준일"], base["종목코드"])]]
                inn = picks[[(d, c) in now - was for d, c in zip(picks["기준일"], picks["종목코드"])]]
                print(f"  [{period}] 올해 줄었으면 제외로 빠진 추천 {len(out)}건 {out['종목명'].value_counts().head(8).to_dict()} / 들어온 추천 {len(inn)}건 {inn['종목명'].value_counts().head(6).to_dict()}")
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
