"""성과 기록에서 두 그룹(전략)의 추천을 기준일별로 비교 — 한쪽에만 있던 종목(빠짐/들어옴)과 유지된 종목의 6·12개월 수익률.
2026-10-03: v5 vs v7(3년 이익 감소 제외) 비교에 썼음(`기록/검증기록/오늘_실행로그/`의 '감점으로_빠짐_들어옴' 기록과 같은 방식).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/compare_groups.py 기록/추천기록.csv "v5 가치 추천 (3개월)" "v7 가치 추천 (3개월)"
"""
import sys

import pandas as pd

sys.path.insert(0, "src")
from smartmoney.analysis import tracking as t


def main(path: str, group_a: str, group_b: str) -> None:
    rd = pd.read_csv(path, dtype={"종목코드": str, "기준일": str}, encoding="utf-8-sig")
    a, b = rd[rd["그룹"] == group_a], rd[rd["그룹"] == group_b]
    cache: dict = {}

    def ret(code: str, day: str, base: float, months: int):
        if code not in cache:
            cache[code] = t._closes(code)
        closes, breaks = cache[code]
        return t._at_horizon(closes, breaks, t._day(day), base, months, closes[-1][0] if closes else None)[0]

    rows = []
    for day in sorted(set(a["기준일"])):
        left = a[a["기준일"] == day].set_index("종목코드")
        right = b[b["기준일"] == day].set_index("종목코드") if day in set(b["기준일"]) else a.iloc[0:0].set_index("종목코드")
        for code in set(left.index) | set(right.index):
            kind = "유지" if code in left.index and code in right.index else ("빠짐" if code in left.index else "들어옴")
            row = (left if code in left.index else right).loc[code]
            rows.append({"기준일": day, "코드": code, "종목": row["종목명"], "구분": kind, "기준가": row["기준가(원)"]})
    df = pd.DataFrame(rows)
    for months in (6, 12):
        df[f"{months}m"] = [ret(c, d, p, months) for c, d, p in zip(df["코드"], df["기준일"], df["기준가"])]
    pd.set_option("display.width", 200)
    print(f"{group_a}: {len(a)}건 / {group_b}: {len(b)}건")
    print(df.groupby("구분")[["6m", "12m"]].agg(["count", "mean", "median"]).round(1))
    out = df[df["구분"] == "빠짐"]
    print(out.groupby("종목").agg(건=("기준일", "count"), 평균12m=("12m", "mean")).sort_values("건", ascending=False).round(1).head(25).to_string())


if __name__ == "__main__":
    main(*sys.argv[1:4])
