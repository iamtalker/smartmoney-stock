"""버핏식 보유 시험(v8 후보, 2026-10-03, 사용자 "2로 하지") — v7 추천 종목은 그대로, 파는 방법만 바꿈. 같은 구간·포트폴리오 계산.

v7 추천(질 문턱 없음): v5 순서 + 해외 법인·중국 기업 제외 + 최근 3년 영업이익 감소 제외.
변형(결과를 보기 전에 정의):
  v7 지금: 1차 매도가(보통 적정가)에서 절반 + 2차 매도가(오너어닝 수익률 4%)에서 나머지 절반.
  H1 보유: 가격에서는 팔지 않고 고정 통과 명단에서 빠질 때(회사가 나빠짐)만 전부 매도('고정 깨질 때까지 보유(근사)').
  H2 절반 보유: 1차 매도가에서 절반만 팔고, 나머지 절반은 끝까지 보유(2차 선을 닿을 수 없는 값으로).
  H3 끝까지 보유(참고): 팔지 않음.
채택 기준(사전 등록): 세 구간(A 2020-04~2021-11 · B 2021-12~2023-12 · C 2024-01~2026-06) 중 ① 누적이 늘고 낙폭이 0.5%p 넘게 깊어지지 않은 구간이 2개 이상,
  ② 어느 구간도 누적이 5%p 넘게 줄지 않음. 둘 다여야 채택(v8). 아니면 v7 그대로. H3는 참고만.
한계: 6년 반 중 A·B 강세장이 길어 오래 들고 간 쪽이 유리하게 나옴(앞선 15배·감쇠 성장을 뺀 이유와 같은 패턴).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/hold_test.py
"""
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.buffett_style_test import HOLD, metrics, order
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich

NEVER = 1e12  # 닿을 수 없는 2차 선 → 나머지 절반은 끝까지 보유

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
                info[(day, code)] = metrics(code, annual, basis.get(code, ""))
        codes = fixed["종목코드"].astype(str).str.zfill(6)
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], codes)]
        fixed["추세"] = pd.to_numeric(pd.Series([info.get((d, c), {}).get("추세") for d, c in zip(fixed["기준일"], codes)], index=fixed.index), errors="coerce")
        for column in ("roe80", "margin10", "grow"):
            fixed[column] = False
        fixed_by_day = {d: set(grp["종목코드"].astype(str).str.zfill(6)) for d, grp in fixed.groupby("기준일")}
        picks = order(fixed, "v7")
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        never = {k: NEVER for k in second_line}
        per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
        rows = []
        for label, call in (
            ("v7 지금 (반반 매도)", lambda: portfolio(picks, indexes, cache, SELL, None, first_line, second_line)),
            ("H1 보유(고정 깨질 때까지)", lambda: portfolio(picks, indexes, cache, HOLD, fixed_by_day, None)),
            ("H2 1차에서 절반만 팔고 나머지 보유", lambda: portfolio(picks, indexes, cache, SELL, None, first_line, never)),
            ("H3 끝까지 보유(참고)", lambda: portfolio(picks, indexes, cache, "끝까지 보유(참고)", None, None)),
        ):
            p = call()["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"]})
        print(f"\n== {period} (기준일 {len(days)}개, 기준일당 추천 {per_day.mean():.1f}개)")
        print(pd.DataFrame(rows).to_string(index=False))
