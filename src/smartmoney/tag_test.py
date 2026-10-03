"""종목 태그 필터 비교(2026-10-03, 사용자 결정 — 버핏식 사업 성격 필터). 같은 구간·포트폴리오 계산(v5 반반 매도).
기준: 기록/종목태그_기준.md(태그를 붙이기 전에 적음).
  "전부 제외"(첫 시도): 시황형·계절경기형·기술게임형·정책형 중 하나라도 있으면 뺌.
  "v6"(사용자 결정 최종): 시황형·계절경기형은 뺌, 기술게임형·정책형은 순서 뒤로(감점), 태그 없는 종목은 남김.
이건 원칙으로 채택한 결정이라 판정 기준 없이 보고만 함(참고용).
한계: 태그를 붙인 Claude가 이 세션에서 일부 종목의 과거 성과를 봤음(기준 파일의 편향 고백) — 결과를 그대로 믿지 말 것.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/tag_test.py
"""
import sys

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL, lines
from smartmoney.stability_test import enrich
from smartmoney.v4 import POLICY, TECH

from smartmoney.v4 import EXCLUDE_TAGS, PENALTY_TAGS

FULL_EXCLUDE = ("시황형", "계절경기형", "기술게임형", "정책형")  # 첫 시도(전부 제외)


def load_tags(path: str = "기록/종목태그.csv") -> dict[str, str]:
    tags = pd.read_csv(path, dtype={"종목코드": str}, encoding="utf-8-sig")
    return dict(zip(tags["종목코드"].str.zfill(6), tags["태그"].fillna("")))


def has(tag: str, names: tuple[str, ...]) -> bool:
    return any(n in str(tag) for n in names)


def order(fixed: pd.DataFrame, tags: dict[str, str], mode: str) -> pd.DataFrame:
    """mode: 'now'(태그 없음) · 'full'(전부 제외) · 'v6'(시황·계절경기 제외, 기술게임·정책 감점)."""
    frame = fixed.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    tag_of = [tags.get(str(c).zfill(6), "") for c in frame["종목코드"]]
    if mode == "full":
        frame = frame[[not has(t, FULL_EXCLUDE) for t in tag_of]]
    elif mode == "v6":
        frame = frame[[not has(t, EXCLUDE_TAGS) for t in tag_of]]
    # 'penalty': 아무것도 빼지 않고 네 태그 모두 순서만 뒤로(제외 없는 안, 2026-10-03 비교용)
    tag_of = [tags.get(str(c).zfill(6), "") for c in frame["종목코드"]]
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    by_industry = (code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)
    by_tag = pd.Series([(mode == "v6" and has(t, PENALTY_TAGS)) or (mode == "penalty" and has(t, FULL_EXCLUDE)) for t in tag_of], index=frame.index)
    frame["뒤로"] = (by_industry | by_tag).astype(int)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


if __name__ == "__main__":
    tags = load_tags()
    name, full = latest_detail()
    print(name)
    indexes, cache = index_series(), {}
    pd.set_option("display.width", 220)
    for period, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        part = full[(full["기준일"] >= first) & (full["기준일"] <= last)]
        days = sorted(part["기준일"].unique())
        fixed = enrich(part[part["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
        industry = {}
        for day in days:
            value = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            industry.update({(day, c.zfill(6)): str(i)[:2] for c, i in zip(value["종목코드"], value["업종코드"].fillna(""))})
        fixed["업종2"] = [industry.get((d, c), "") for d, c in zip(fixed["기준일"], fixed["종목코드"])]
        first_line, second_line = lines(days, 1.03 / 0.07), lines(days, 1 / 0.04)
        rows = []
        for label, mode in (("지금 v5", "now"), ("전부 제외(첫 시도)", "full"), ("v6 (제외+감점)", "v6"), ("감점만(제외 없음)", "penalty")):
            picks = order(fixed, tags, mode)
            per_day = picks.groupby("기준일").size().reindex(days, fill_value=0)
            p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(per_day.mean(), 1), "0종목 기준일": int((per_day == 0).sum()),
                         "종목 5개 미만 기준일": int((per_day < 5).sum())})
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
