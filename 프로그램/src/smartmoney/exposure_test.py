"""하락장 초입 리스크 관리 검증(2026-10-03, 사용자 "해봐 — 규칙은 안 바꾸고 검증하는 용도로만") — 시장 신호로 '비중'만 줄이면 낙폭이 줄어드나.
배경: "하락장인지 맞추는 게 아니라, 지금 내 포지션이 하락장 초입에 걸리면 얼마나 다치는지 관리하는 용도로는 차트가 유용하다"는 주장. 앞선 국면 신호 시험은
종목을 바꾸는 스위치였고 비중 조절은 시험한 적이 없음. **프로그램·규칙은 바꾸지 않음(검증 기록만).**

기준 포트폴리오: v9(= T1 이익 추세 제외, 해외 법인 제외, 순서·반반 매도 그대로) — 같은 구간 A·B·C, 시간가중 지수.
오버레이(결과를 보기 전에 정의): 코스피 종가가 N일 이동평균 아래이면(전날 종가 기준, 하루 늦춰 미래를 안 봄) 그날 포트폴리오 수익에 비중 w만 곱하고 나머지는 현금(수익 0%).
  변형: N = 120·200 × w = 0.5(절반 줄임)·0(전부 현금). 기준선 = 오버레이 없음.
보는 것: 누적 수익, 최대 낙폭(전 기간), 하락장 구간(2021-12-01~2022-12-31) 최대 낙폭, 현금이던 날 비율, 현금 → 재진입 횟수(신호가 바뀐 횟수).
채택 후보 기준(사전 등록, 규칙 변경이 아니라 참고용 판정): 세 구간 중 ① 최대 낙폭이 줄고 누적이 5%p 넘게 줄지 않은 구간이 2개 이상, ② 어느 구간도 누적이 15%p 넘게 줄지 않음.
한계: 시장 신호가 주식 전체(종목 포트폴리오)를 대신한다고 가정, 거래 비용·세금 미반영(신호가 바뀔 때마다 드는 비용은 별도), 6년 반 중 하락장이 2021-12~2022 한 번뿐.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/exposure_test.py
"""
import sys
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.trend2_test import order, series

BEAR = ("2021-12-01", "2022-12-31")
captured: dict = {}
_orig = bs._drawdown


def _spy(value, flows):
    # portfolio()는 _drawdown을 두 번 부름: 첫 번째 = 우리 포트폴리오, 두 번째 = 시장 지수. 첫 번째만 잡음.
    if "value" not in captured:
        captured["value"], captured["flows"] = value.copy(), flows.copy()
    return _orig(value, flows)


bs._drawdown = _spy


def nav_series(value: pd.Series, flows: pd.Series) -> pd.Series:
    """bear_score._drawdown과 같은 시간가중 지수(들어온 돈 제외)."""
    nav, level, previous = {}, 1.0, None
    for day in value.index:
        if previous and previous > 0:
            level *= (value[day] - flows[day]) / previous
        if value[day] > 0:
            previous = value[day]
            nav[day] = level
    return pd.Series(nav)


def stats(nav: pd.Series) -> dict:
    drawdown = nav / nav.cummax() - 1
    bear = nav.loc[BEAR[0]:BEAR[1]]
    bear_dd = (bear / bear.cummax() - 1).min() if len(bear) > 1 else float("nan")
    return {"누적%": round((nav.iloc[-1] - 1) * 100, 1), "최대 낙폭%": round(drawdown.min() * 100, 1),
            "하락장 낙폭%": round(bear_dd * 100, 1)}


def overlay(nav: pd.Series, kospi: pd.Series, n: int, w: float) -> tuple[pd.Series, float, int]:
    ma = kospi.rolling(n).mean()
    below = (kospi < ma).shift(1).reindex(nav.index, method="ffill").fillna(False).astype(bool)
    exposure = pd.Series(np.where(below, w, 1.0), index=nav.index)
    daily = nav.pct_change().fillna(0.0) * exposure
    out = (1 + daily).cumprod()
    switches = int((below != below.shift(1)).sum() - 1) if len(below) else 0
    return out, float(below.mean()), max(switches, 0)


if __name__ == "__main__":
    name, full = latest_detail()
    print(name)
    indexes, cache = index_series(), {}
    kospi = indexes["코스피"]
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
        picks = order(fixed, "T1")
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        captured.clear()
        portfolio(picks, indexes, cache, SELL, None, first_line, second_line)
        nav = nav_series(captured["value"], captured["flows"])
        rows = [{"전략": "v9 그대로", **stats(nav), "현금 일수%": 0.0, "신호 전환": 0}]
        for n in (120, 200):
            for w in (0.5, 0.0):
                over, share, switches = overlay(nav, kospi, n, w)
                rows.append({"전략": f"코스피 {n}일선 아래면 비중 {int(w * 100)}%", **stats(over),
                             "현금 일수%": round(share * 100, 1), "신호 전환": switches})
        print(f"\n== {period} (기준일 {len(days)}개, 지수 기간 {nav.index[0].date()} ~ {nav.index[-1].date()})")
        print(pd.DataFrame(rows).to_string(index=False))
