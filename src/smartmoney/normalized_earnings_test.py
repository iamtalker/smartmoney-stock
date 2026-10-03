"""정상 오너어닝(2026-10-03, 금호석유화학 사례) — 10년 평균 대신 '정상화' 값을 쓰면 어떻게 달라지나. v5(반반 매도) 순서·포트폴리오 그대로.

정의: 정상 오너어닝 = 10년 평균 × min(1, 10년 중앙값 ÷ 10년 평균)  (정점 한 해가 평균을 부풀린 만큼만 깎음. 중앙값 ≥ 평균이면 그대로.
  중앙값·평균은 diagnose._ten_years의 '오너어닝(억원)' 연도별 표에서, 평균이 0 이하면 그대로).
적용: ① 현금 감정사 = min(정상 오너어닝, 최근 1년) × 배수 + 순현금(지배주주 몫 반영) → 두 감정사 > 0 통과와 목표주가(두 감정사 중 낮은 쪽) 다시 계산
      ② 1차·2차 매도가의 오너어닝을 정상 오너어닝으로. 이익 감정사·고정의 다른 조건·순서는 그대로.
사전 등록(결과를 보기 전에 적음): 채택 기준 = 세 구간(A 2020-04~2021-11 · B 2021-12~2023-12 · C 2024-01~2026-06) 중
  ① 누적이 늘고 낙폭이 0.5%p 넘게 깊어지지 않은 구간이 2개 이상, ② 어느 구간도 누적이 5%p 넘게 줄지 않음. 둘 다여야 채택. 아니면 규칙은 그대로.
  보고용: 바뀐 추천 종목(금호석유화학 포함), 몇 건이 빠지거나 들어오는지.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/normalized_earnings_test.py
"""
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, "src")
import smartmoney.bear_score as bs
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES, load_api_key
from smartmoney.bear_score import GROUPS, index_series, latest_detail, portfolio, result_file
from smartmoney.diagnose import _ten_years
from smartmoney.final_test import PERIODS, SELL
from smartmoney.stability_test import enrich
from smartmoney.v4 import NORMAL_GROWTH, NORMAL_RATE, POLICY, SECOND_YIELD, STRESS_MULTIPLE, TECH, _parent_share

FIRST_MULTIPLE = (1 + NORMAL_GROWTH) / (NORMAL_RATE - NORMAL_GROWTH)
SECOND_MULTIPLE = 1 / SECOND_YIELD
key = load_api_key(g.DART_KEY_PATH)
memo: dict = {}


def factor(code: str, annual: int, basis: str) -> float:
    if (code, annual) not in memo:
        try:
            table = _ten_years(key, code, annual, basis)
            oe = pd.to_numeric(table["오너어닝(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            memo[(code, annual)] = min(1.0, oe.median() / oe.mean()) if len(oe) >= 3 and oe.mean() > 0 else 1.0
        except Exception:
            memo[(code, annual)] = 1.0
    return memo[(code, annual)]


def normalized_rows(days: list[str]) -> pd.DataFrame:
    """기준일·종목별 정상화한 목표주가·통과 여부·1차/2차 매도가."""
    out = []
    for day in days:
        path = result_file(day)
        sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str})
        value["종목코드"] = value["종목코드"].str.zfill(6)
        basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
        year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
        annual = year if REPORT_CODES[report] == "11011" else year - 1
        for r in sheet.to_dict("records"):
            row = pd.Series(r)
            code = str(r["종목코드"]).zfill(6)
            avg, recent = row.get("오너어닝(10년 평균, 억원)"), row.get("오너어닝(최근 1년, 억원)")
            cap, close = row.get("시가총액(원)"), row.get("현재종가(원)")
            net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
            if pd.isna(avg) or not cap or not close:
                continue
            f = factor(code, annual, basis.get(code, ""))
            avg2 = avg * f
            share = _parent_share(row)
            base = min(avg2, recent) if pd.notna(recent) else avg2
            cash_price = close * ((base * STRESS_MULTIPLE + net) * 1e8 * share / cap)
            earn_price = row.get("이익 적정주가(원)")
            target2 = min(cash_price, earn_price) if pd.notna(earn_price) else cash_price
            if avg2 > 0:
                p1 = max(close * (avg2 * FIRST_MULTIPLE + net) * 1e8 * share / cap, target2)
                p2 = max(close * (avg2 * SECOND_MULTIPLE + net) * 1e8 * share / cap, p1)
            else:
                p1 = p2 = float("nan")
            out.append({"기준일": day, "종목코드": code, "정상화 계수": f, "목표2": target2, "통과2": target2 > close and avg2 > 0,
                        "1차2": p1, "2차2": p2})
    return pd.DataFrame(out)


def order(frame: pd.DataFrame, normalized: bool) -> pd.DataFrame:
    frame = frame.dropna(subset=["per", "roe"])
    frame = frame[frame["per"] > 0].copy()
    if normalized:
        frame = frame[frame["통과2"].fillna(False)].copy()
        frame["목표주가(원)"] = frame["목표2"]
    frame["순위합"] = frame.groupby("기준일")["per"].rank() + frame.groupby("기준일")["roe"].rank(ascending=False)
    median = frame.groupby("기준일")["cv"].transform("median")
    code2 = frame["업종2"]
    frame["뒤로"] = ((code2.isin(TECH) | code2.isin(POLICY)) & (frame["cv"] > median)).astype(int)
    return frame.sort_values(["기준일", "뒤로", "순위합"]).groupby("기준일").head(10).reset_index(drop=True)


def lines_from(frame: pd.DataFrame, column: str) -> dict[tuple[str, str], float]:
    return {(d, c): v for d, c, v in zip(frame["기준일"], frame["종목코드"], frame[column]) if pd.notna(v)}


if __name__ == "__main__":
    from smartmoney.final_test import lines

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
        norm = normalized_rows(days)
        fixed = fixed.merge(norm, on=["기준일", "종목코드"], how="left")
        rows = []
        base_picks = order(fixed, False)
        new_picks = order(fixed, True)
        for label, picks, first_line, second_line in (
            ("지금 v5", base_picks, lines(days, FIRST_MULTIPLE), lines(days, SECOND_MULTIPLE)),
            ("정상 오너어닝", new_picks, lines_from(fixed, "1차2"), lines_from(fixed, "2차2")),
        ):
            p = portfolio(picks, indexes, cache, SELL, None, first_line, second_line)["포트폴리오"]
            rows.append({"전략": label, "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "누적%": p["누적 수익%(지금까지)"],
                         "기준일당 종목": round(len(picks) / max(picks["기준일"].nunique(), 1), 1)})
        print(f"\n== {period} (기준일 {len(days)}개)")
        print(pd.DataFrame(rows).to_string(index=False))
        was = set(zip(base_picks["기준일"], base_picks["종목코드"]))
        now = set(zip(new_picks["기준일"], new_picks["종목코드"]))
        gone = base_picks[[(d, c) in was - now for d, c in zip(base_picks["기준일"], base_picks["종목코드"])]]
        came = new_picks[[(d, c) in now - was for d, c in zip(new_picks["기준일"], new_picks["종목코드"])]]
        print(f"  빠진 추천 {len(gone)}건: {gone['종목명'].value_counts().head(10).to_dict() if '종목명' in gone else ''}")
        print(f"  들어온 추천 {len(came)}건: {came['종목명'].value_counts().head(10).to_dict() if '종목명' in came else ''}")
