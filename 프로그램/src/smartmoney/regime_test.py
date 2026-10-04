"""비교군 '코스피 120일선 스위치'(README 2026-09-27 사전 등록): 기준일에 코스피가 120일선 아래면
촉매를 끄고 고정 통과를 ROE 순 최대 10개, 위면 v3 그대로. 하락장·강세장 각각 v3와 비교.

usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/regime_test.py
읽기만 함(가장 최근 결과 파일의 성과 추적 상세 + 기준일별 '고정 통과 전체' 시트의 ROE + 지수).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.bear_score import GROUPS, index_series, latest_detail, result_file, summary

PERIODS = {"하락장": ("2021-12-01", "2023-12-31"), "강세장": ("2024-10-01", "2026-06-30")}
KEYS = ("12개월 안 목표 도달률%", "도달 일수 중앙", "3개월 −20% 이하%", "3개월 평균%", "6개월 시장 대비 평균%p", "12개월 시장 대비 평균%p")


def switched(detail: pd.DataFrame, below: dict[str, bool]) -> pd.DataFrame:
    v3 = detail[detail["그룹"] == GROUPS["v3 고정+촉매"]]
    fixed = detail[detail["그룹"] == GROUPS["고정 통과 전체"]]
    picks = []
    for day in sorted(fixed["기준일"].unique()):
        if not below.get(day):
            picks.append(v3[v3["기준일"] == day])
            continue
        path = result_file(day)
        sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        roe = dict(zip(sheet["종목코드"].str.zfill(6), pd.to_numeric(sheet["ROE(%)"], errors="coerce")))
        rows = fixed[fixed["기준일"] == day].copy()
        rows["_roe"] = rows["종목코드"].map(roe)
        picks.append(rows.sort_values("_roe", ascending=False).head(10).drop(columns="_roe"))
    return pd.concat(picks, ignore_index=True)


def market_signals() -> dict[str, pd.Series]:
    """시장 국면 신호(그날까지의 지수만 씀). True = '하락 쪽'으로 보고 촉매를 끄는 날."""
    indexes = index_series()
    kospi, kosdaq = indexes["코스피"], indexes["코스닥"]
    macd = kospi.ewm(span=12, adjust=False).mean() - kospi.ewm(span=26, adjust=False).mean()
    change = kospi.diff()
    gain = change.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-change.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss)
    # 지수는 종가뿐이라 일목의 고가·저가 자리에 종가의 기간 최고·최저를 씀
    tenkan = (kospi.rolling(9).max() + kospi.rolling(9).min()) / 2
    kijun = (kospi.rolling(26).max() + kospi.rolling(26).min()) / 2
    span_a = ((tenkan + kijun) / 2).shift(26)
    span_b = ((kospi.rolling(52).max() + kospi.rolling(52).min()) / 2).shift(26)
    cloud_top = pd.concat([span_a, span_b], axis=1).max(axis=1)
    return {
        "코스피 < 60일선": kospi < kospi.rolling(60).mean(),
        "코스피 < 120일선": kospi < kospi.rolling(120).mean(),
        "코스피 < 200일선": kospi < kospi.rolling(200).mean(),
        "코스피 20일선 < 60일선": kospi.rolling(20).mean() < kospi.rolling(60).mean(),
        "코스피 52주 고점 대비 −20% 이하": kospi <= kospi.rolling(250, min_periods=120).max() * 0.8,
        "코스피 MACD < 시그널": macd < macd.ewm(span=9, adjust=False).mean(),
        "코스닥 < 120일선": kosdaq < kosdaq.rolling(120).mean(),
        "코스피 RSI ≤ 30": rsi <= 30,
        "코스피 RSI < 50": rsi < 50,
        "코스피 < 일목 구름대": kospi < cloud_top,
    }


def main() -> None:
    name, detail = latest_detail()
    days = sorted(detail["기준일"].unique())
    print(f"자료: {name}")
    rows = []
    for signal, series in market_signals().items():
        below = {day: bool(series.loc[:day].iloc[-1]) for day in days}
        verdict_parts = []
        for period, (first, last) in PERIODS.items():
            span = [d for d in days if first <= d <= last]
            part = detail[detail["기준일"].isin(span)]
            base = summary(part[part["그룹"] == GROUPS["v3 고정+촉매"]], span)
            other = summary(switched(part, below), span)
            gaps = {key: (other.get(key) or 0) - (base.get(key) or 0)
                    for key in ("6개월 시장 대비 평균%p", "12개월 안 목표 도달률%")}
            verdict_parts.append(gaps)
            rows.append({"신호": signal, "국면": period, "켜진 기준일": f"{sum(below[d] for d in span)}/{len(span)}",
                         "6개월 시장 대비 차이%p": round(gaps["6개월 시장 대비 평균%p"], 1),
                         "12개월 도달률 차이%p": round(gaps["12개월 안 목표 도달률%"], 1)})
        worse = any(v < -2 for g in verdict_parts for v in g.values())
        better = any(v > 2 for g in verdict_parts for v in g.values())
        rows[-1]["판정"] = rows[-2]["판정"] = "합격" if better and not worse else "불합격"
    table = pd.DataFrame(rows)
    pd.set_option("display.width", 200)
    print(table.to_string(index=False))


if __name__ == "__main__":
    main()
