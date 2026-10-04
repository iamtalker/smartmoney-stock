"""사용자 제안 검증(2026-09-27): 기술·게임 감점 / 계절·사이클 안 타는 회사 가점 — README 사전 등록.

① 업종별 성적: 고정 통과 중 기술·게임(KSIC 앞 2자리 26·58·62·63) vs 나머지, 국면별.
② 이익 안정성 순: 10년 영업이익 변동계수(표준편차 ÷ 평균) 작은 순 10개 vs 가장 싼 순·ROE 순, 포트폴리오.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/stability_test.py
읽기만 함(결과 파일 + 재무 캐시).
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney.bear_score import GROUPS, growth_prices, index_series, latest_detail, portfolio, result_file, summary

TECH = {"26", "58", "62", "63"}
POLICY = {"85", "21", "86", "41", "42", "68"}  # 정부가 가격·수요를 쥔 업종(2026-09-27 사용자 제안)
CYCLE = {"19", "20", "24", "31", "50", "05", "06", "07", "08"}  # 경기·원자재 사이클 업종(같은 날 사용자 제안)
PERIODS = {"하락장 기준일": ("2021-12-01", "2023-12-31", "2023-12-31"),
           "강세장 기준일": ("2024-10-01", "2026-06-30", "2026-09-30")}


def enrich(fixed: pd.DataFrame) -> pd.DataFrame:
    """기준일별 시트에서 업종·ROE·저평가 여유, 재무 캐시에서 10년 영업이익 변동계수."""
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import REPORT_CODES, load_api_key
    from smartmoney.diagnose import _ten_years

    api_key = load_api_key(g.DART_KEY_PATH)
    memo: dict[tuple[str, int], float | None] = {}
    extra = []
    for day in sorted(fixed["기준일"].unique()):
        path = result_file(day)
        sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
        value["종목코드"] = value["종목코드"].str.zfill(6)
        industry = dict(zip(value["종목코드"], value["업종코드"].fillna("")))
        basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
        year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
        annual = year if REPORT_CODES[report] == "11011" else year - 1
        for code, roe, margin, per in zip(sheet["종목코드"].str.zfill(6), pd.to_numeric(sheet["ROE(%)"], errors="coerce"),
                                          pd.to_numeric(sheet["저평가 여유(%)"], errors="coerce"),
                                          pd.to_numeric(sheet["PER(배)"], errors="coerce")):
            if (code, annual) not in memo:
                table = _ten_years(api_key, code, annual, basis.get(code, ""))
                ops = pd.to_numeric(table["영업이익(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
                memo[(code, annual)] = ops.std() / ops.mean() if len(ops) >= 3 and ops.mean() > 0 else None
            extra.append({"기준일": day, "종목코드": code, "roe": roe, "margin": margin, "per": per, "cv": memo[(code, annual)],
                          "기술·게임": str(industry.get(code, ""))[:2] in TECH,
                          "정책 의존": str(industry.get(code, ""))[:2] in POLICY,
                          "경기민감": str(industry.get(code, ""))[:2] in CYCLE})
    return fixed.merge(pd.DataFrame(extra), on=["기준일", "종목코드"], how="left")


def top(frame: pd.DataFrame, key: str, ascending: bool) -> pd.DataFrame:
    return frame.dropna(subset=[key]).sort_values(["기준일", key], ascending=[True, ascending]).groupby("기준일").head(10).reset_index(drop=True)


def main() -> None:
    name, full = latest_detail()
    print(name)
    indexes, cache = index_series(), {}
    pd.set_option("display.width", 220)
    for period, (first, buy_last, keep_to) in PERIODS.items():
        bs.FIRST, bs.LAST = first, keep_to
        span_frame = full[(full["기준일"] >= first) & (full["기준일"] <= buy_last)]
        span = sorted(span_frame["기준일"].unique())
        fixed = enrich(span_frame[span_frame["그룹"] == GROUPS["고정 통과 전체"]].reset_index(drop=True))
        tech, rest = fixed[fixed["기술·게임"] == True], fixed[fixed["기술·게임"] != True]  # noqa: E712
        table = pd.DataFrame({"기술·게임": summary(tech, span), "나머지": summary(rest, span)}).loc[
            ["추천 수", "종목 수(한 번만)", "12개월 안 목표 도달률%", "도달 일수 중앙", "못 간 종목 결과 평균%",
             "3개월 −20% 이하%", "6개월 시장 대비 평균%p", "12개월 시장 대비 평균%p"]]
        print(f"\n== {period} ({len(span)}개) — ① 업종별 성적 (고정 통과 안)")
        print(table.to_string())
        growth = growth_prices(span, "고정 통과 전체")
        rows = []
        # ③ 기술·게임이면서 이익이 그날 고정 통과 중앙값보다 출렁이면 뒤로(감점), 안정적이면 예외(감점 없음)
        median_cv = fixed.groupby("기준일")["cv"].transform("median")
        fixed["감점"] = (fixed["기술·게임"] == True) & (fixed["cv"] > median_cv)  # noqa: E712
        penalized = (fixed.dropna(subset=["margin"]).sort_values(["기준일", "감점", "margin"], ascending=[True, True, False])
                     .groupby("기준일").head(10).reset_index(drop=True))
        print(f"(③ 감점 대상: 고정 통과 {len(fixed)}건 중 {int(fixed['감점'].sum())}건, 기술·게임 {int((fixed['기술·게임'] == True).sum())}건)")  # noqa: E712
        # ④ 결합: 순위 합(그린블라트 방식) / 절반씩
        ranked = fixed.dropna(subset=["margin", "roe"]).copy()
        ranked["순위합"] = (ranked.groupby("기준일")["margin"].rank(ascending=False)
                          + ranked.groupby("기준일")["roe"].rank(ascending=False))
        by_sum = ranked.sort_values(["기준일", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        by_sum_pen = ranked.sort_values(["기준일", "감점", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        halves = []
        for day, day_rows in ranked.groupby("기준일"):
            cheap = day_rows.sort_values("margin", ascending=False).head(5)
            good = day_rows.drop(cheap.index).sort_values("roe", ascending=False).head(10 - len(cheap))
            halves.append(pd.concat([cheap, good]))
        halves = pd.concat(halves, ignore_index=True)
        magic = fixed.dropna(subset=["per", "roe"])
        magic = magic[magic["per"] > 0].copy()
        magic["순위합"] = magic.groupby("기준일")["per"].rank() + magic.groupby("기준일")["roe"].rank(ascending=False)
        magic_all = magic.copy()
        magic = magic.sort_values(["기준일", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        fixed["감점2"] = fixed["감점"] | ((fixed["정책 의존"] == True) & (fixed["cv"] > median_cv))  # noqa: E712
        pen2 = fixed.set_index(["기준일", "종목코드"])["감점2"]
        magic_all["감점2"] = [pen2.get((d, c), False) for d, c in zip(magic_all["기준일"], magic_all["종목코드"])]
        ranked["감점2"] = [pen2.get((d, c), False) for d, c in zip(ranked["기준일"], ranked["종목코드"])]
        magic_pen = magic_all.sort_values(["기준일", "감점2", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        magic_pen1 = magic_all.assign(감점=[fixed.set_index(["기준일", "종목코드"])["감점"].get((d, c), False)
                                           for d, c in zip(magic_all["기준일"], magic_all["종목코드"])])
        magic_pen1 = magic_pen1.sort_values(["기준일", "감점", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        by_sum_pen2 = ranked.sort_values(["기준일", "감점2", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        fixed["감점3"] = fixed["감점2"] | ((fixed["경기민감"] == True) & (fixed["cv"] > median_cv))  # noqa: E712
        pen3 = fixed.set_index(["기준일", "종목코드"])["감점3"]
        magic_all["감점3"] = [pen3.get((d, c), False) for d, c in zip(magic_all["기준일"], magic_all["종목코드"])]
        magic_pen3 = magic_all.sort_values(["기준일", "감점3", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)
        print(f"(⑥ 사이클 감점 추가 대상: {int((fixed['감점3'] & ~fixed['감점2']).sum())}건, 경기민감 업종 {int((fixed['경기민감'] == True).sum())}건)")  # noqa: E712
        print(f"(⑤ 정책 의존 감점 추가 대상: {int((fixed['감점2'] & ~fixed['감점']).sum())}건, 정책 업종 {int((fixed['정책 의존'] == True).sum())}건)")  # noqa: E712
        for label, frame in {"10개 · 가장 싼 순": top(fixed, "margin", False),
                             "10개 · 가장 싼 순 + 기술·게임 감점(안정적이면 예외)": penalized,
                             "10개 · ROE 순": top(fixed, "roe", False),
                             "10개 · 순위 합(싼+ROE)": by_sum,
                             "10개 · 순위 합 + 기술·게임 감점": by_sum_pen,
                             "10개 · 절반씩(싼 5 + ROE 5)": halves,
                             "10개 · 간편판 마법 공식(PER+ROE)": magic,
                             "10개 · 마법 공식 + 기술·게임 감점": magic_pen1,
                             "10개 · 마법 공식 + 기술·게임·정책 감점": magic_pen,
                             "10개 · 마법 공식 + 기술·게임·정책·사이클 감점": magic_pen3,
                             "10개 · 순위 합 + 기술·게임·정책 감점": by_sum_pen2,
                             "3개 · 가장 싼 순 + 기술·게임 감점": penalized.groupby("기준일").head(3).reset_index(drop=True)}.items():
            for method in ("성장 감정사 가격에 전부 매도", "목표가 매도(v3)"):
                p = portfolio(frame, indexes, cache, method, None, growth)["포트폴리오"]
                rows.append({"순서": label, "매도": "성장가" if "성장" in method else "목표가",
                             "구간 최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "지금까지 누적%": p["누적 수익%(지금까지)"],
                             "지금까지 최대 낙폭%": p["최대 낙폭%(지금까지)"]})
        print(f"\n== {period} — ② 순서 비교 (포트폴리오)")
        print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    main()
