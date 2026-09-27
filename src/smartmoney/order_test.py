"""순서 비교 — 고정 통과가 10개를 넘을 때 무엇으로 고르나(README 2026-09-27 사전 등록).

① v3 촉매 순 ② 저평가 여유 큰 순 ③ ROE 순 ④ 제한 없이 전부. 하락장·강세장 각각.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/order_test.py
읽기만 함(가장 최근 결과 파일의 성과 추적 상세 + 기준일별 '고정 통과 전체' 시트).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.bear_score import GROUPS, latest_detail, result_file, summary

PERIODS = {"하락장": ("2021-12-01", "2023-12-31"), "강세장": ("2024-10-01", "2026-06-30")}
KEYS = ("12개월 안 목표 도달률%", "도달 일수 중앙", "못 간 종목 결과 평균%", "3개월 −20% 이하%",
        "6개월 시장 대비 평균%p", "12개월 시장 대비 평균%p", "추천 수")


ALIGNED = "완전 정배열(10·20·60·120)"


def ordered(fixed: pd.DataFrame, *columns: str) -> pd.DataFrame:
    """기준일마다 columns 순서대로(모두 큰 값 먼저) 정렬해 최대 10개."""
    picks = []
    for day, rows in fixed.groupby("기준일"):
        path = result_file(day)
        if path is None:
            continue
        sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        codes = sheet["종목코드"].str.zfill(6)
        keys = []
        for i, column in enumerate(columns):
            values = sheet[column].map(lambda v: 1.0 if v is True or str(v) == "True" else (0.0 if v is False or str(v) == "False" else v))
            rows = rows.assign(**{f"_k{i}": rows["종목코드"].map(dict(zip(codes, pd.to_numeric(values, errors="coerce"))))})
            keys.append(f"_k{i}")
        picks.append(rows.sort_values(keys, ascending=False).head(10).drop(columns=keys))
    return pd.concat(picks, ignore_index=True)


def main() -> None:
    name, detail = latest_detail()
    print(f"자료: {name}")
    rows = []
    for period, (first, last) in PERIODS.items():
        part = detail[(detail["기준일"] >= first) & (detail["기준일"] <= last)]
        span = sorted(part["기준일"].unique())
        fixed = part[part["그룹"] == GROUPS["고정 통과 전체"]]
        groups = {
            "① v3 촉매 순": part[part["그룹"] == GROUPS["v3 고정+촉매"]],
            "② 저평가 여유 순": ordered(fixed, "저평가 여유(%)"),
            "③ ROE 순": ordered(fixed, "ROE(%)"),
            "④ 전부": fixed,
            "⑤ 정배열→ROE": ordered(fixed, ALIGNED, "ROE(%)"),
            "⑥ 정배열→투입률": ordered(fixed, ALIGNED, "투입률(%)"),
        }
        table = pd.DataFrame({label: summary(frame, span) for label, frame in groups.items()}).loc[list(KEYS)]
        table.columns = pd.MultiIndex.from_product([[f"{period}({len(span)}개)"], table.columns])
        rows.append(table)
    out = pd.concat(rows, axis=1)
    pd.set_option("display.width", 250)
    print(out.to_string())


if __name__ == "__main__":
    main()
