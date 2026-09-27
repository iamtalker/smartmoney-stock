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


def main() -> None:
    name, detail = latest_detail()
    kospi = index_series()["코스피"]
    ma = kospi.rolling(120).mean()
    days = sorted(detail["기준일"].unique())
    below = {}
    for day in days:
        at = kospi.loc[:day]
        below[day] = bool(len(at) and at.iloc[-1] < ma.loc[:day].iloc[-1])
    print(f"자료: {name}")
    rows = []
    for period, (first, last) in PERIODS.items():
        span = [d for d in days if first <= d <= last]
        part = detail[detail["기준일"].isin(span)]
        v3 = part[part["그룹"] == GROUPS["v3 고정+촉매"]]
        alt = switched(part, below)
        off = sum(below[d] for d in span)
        base, other = summary(v3, span), summary(alt, span)
        for key in KEYS:
            rows.append({"국면": f"{period} (기준일 {len(span)}개, 120일선 아래 {off}개)", "지표": key,
                         "v3": base.get(key), "120일선 스위치": other.get(key)})
    table = pd.DataFrame(rows)
    table["차이"] = pd.to_numeric(table["120일선 스위치"], errors="coerce") - pd.to_numeric(table["v3"], errors="coerce")
    pd.set_option("display.width", 200)
    print(table.to_string(index=False))


if __name__ == "__main__":
    main()
