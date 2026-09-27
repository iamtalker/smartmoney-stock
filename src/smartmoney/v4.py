"""규칙 v4 가치(후보, 2026-09-27 사용자와 정함) — v3 고정 통과 종목에서 순서와 사고파는 선만 바꿈.

- 고정: v3 그대로(고정 통과 = gui_excel.fixed_catalyst_frame의 결과).
- 촉매(수급·차트): 폐기.
- 순서: 저PER 순위 + 고ROE 순위의 합이 작은 순(PER ≤ 0 제외). 기술·게임·정책 업종이면서 10년 영업이익
  변동계수가 그날 고정 통과 중앙값보다 크면 뒤로(안정적이면 예외) → 최대 10개.
- 사는 선: 목표주가(두 감정사 중 낮은 쪽) — 넘으면 추가 매수 중단.
- 파는 선: 보통 적정가 = 10년 평균 오너어닝 × 지배주주 몫 × 1.03 ÷ 0.07 + 순현금 × 지배주주 몫(목표가보다 낮으면 목표가).
근거·검증: README '★★ v4 현황', 도구 order_test·stability_test·sell_line_test.
"""
from __future__ import annotations

import pandas as pd

TECH = {"26", "58", "62", "63"}          # 전자부품·컴퓨터, 출판(게임·소프트웨어), 프로그래밍, 정보서비스
POLICY = {"85", "21", "86", "41", "42", "68"}  # 교육, 의약품, 보건, 건설, 부동산 — 정부가 가격·수요를 쥔 업종
MAX_PICKS = 10
NORMAL_RATE, NORMAL_GROWTH = 0.10, 0.03
STRESS_MULTIPLE = 1.02 / (0.11 - 0.02)   # 현금 감정사 v3의 배수(valuation.STRESS_*)
SHEET = "v4 가치 추천"
GROUP = "v4 가치 추천"


def _parent_share(row: pd.Series) -> float:
    """현금 감정사 v3 = (보수적 이익 × 배수 + 순현금) × 지배주주 몫 ÷ 시총 − 1 에서 지배주주 몫을 되풀어 냄."""
    avg, recent = row.get("오너어닝(10년 평균, 억원)"), row.get("오너어닝(최근 1년, 억원)")
    cash_pct, cap = row.get("현금 감정사 v3(%)"), row.get("시가총액(원)")
    net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
    if pd.isna(avg) or pd.isna(cash_pct) or not cap:
        return 1.0
    base = min(avg, recent) if pd.notna(recent) else avg
    whole = (base * STRESS_MULTIPLE + net) * 1e8
    share = (1 + cash_pct / 100) * cap / whole if whole > 0 else 1.0
    return min(max(share, 0.0), 1.0)


def normal_fair_price(row: pd.Series) -> float | None:
    avg, cap, close = row.get("오너어닝(10년 평균, 억원)"), row.get("시가총액(원)"), row.get("현재종가(원)")
    if pd.isna(avg) or avg <= 0 or not cap or not close:
        return None
    share = _parent_share(row)
    net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
    worth = (avg * (1 + NORMAL_GROWTH) / (NORMAL_RATE - NORMAL_GROWTH) + net) * 1e8 * share
    price = close * worth / cap
    target = row.get("목표주가(원)")
    return max(price, target) if pd.notna(target) else price


def _variation(codes: list[str], api_key: str, annual_year: int, basis: dict[str, str]) -> dict[str, float | None]:
    """10년 영업이익 변동계수(표준편차 ÷ 평균), 저장된 재무에서."""
    from smartmoney.diagnose import _ten_years

    out = {}
    for code in codes:
        try:
            table = _ten_years(api_key, code, annual_year, basis.get(code, ""))
            ops = pd.to_numeric(table["영업이익(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            out[code] = ops.std() / ops.mean() if len(ops) >= 3 and ops.mean() > 0 else None
        except Exception:
            out[code] = None
    return out


def v4_frame(fixed: pd.DataFrame, api_key: str, annual_year: int, basis: dict[str, str]) -> pd.DataFrame:
    """고정 통과 전체(fixed_catalyst_frame 결과) → v4 순서·선을 붙인 전체 표(위에서 MAX_PICKS개가 추천)."""
    if fixed is None or fixed.empty:
        return pd.DataFrame()
    frame = fixed.copy()
    frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
    per = pd.to_numeric(frame.get("PER(배)"), errors="coerce")
    roe = pd.to_numeric(frame.get("ROE(%)"), errors="coerce")
    frame = frame.loc[per > 0].copy()
    frame["PER 순위"] = per.loc[frame.index].rank()
    frame["ROE 순위"] = roe.loc[frame.index].rank(ascending=False)
    frame["순위 합"] = frame["PER 순위"] + frame["ROE 순위"]
    industry = frame.get("업종코드", pd.Series("", index=frame.index)).astype(str).str[:2]
    frame["외부 영향 업종"] = industry.map(lambda c: "기술·게임" if c in TECH else ("정책" if c in POLICY else ""))
    cv = _variation(frame["종목코드"].tolist(), api_key, annual_year, basis)
    frame["영업이익 변동계수"] = frame["종목코드"].map(cv)
    median = frame["영업이익 변동계수"].median()
    frame["뒤로 보냄"] = (frame["외부 영향 업종"] != "") & (frame["영업이익 변동계수"] > median)
    frame["보통 적정가(원)"] = frame.apply(normal_fair_price, axis=1)
    frame["보통 적정가까지(%)"] = (frame["보통 적정가(원)"] / frame["현재종가(원)"] - 1) * 100
    frame = frame.sort_values(["뒤로 보냄", "순위 합", "PER 순위"]).reset_index(drop=True)
    frame["순위"] = range(1, len(frame) + 1)
    return frame


SUMMARY = ["순위", "종목명", "종목코드", "시장", "현재종가(원)", "목표주가(원)", "저평가 여유(%)", "보통 적정가(원)",
           "보통 적정가까지(%)", "PER(배)", "ROE(%)", "PER 순위", "ROE 순위", "순위 합", "외부 영향 업종",
           "영업이익 변동계수", "뒤로 보냄"]
GUIDE = ("v4 가치(후보): v3 고정 통과 종목을 저PER 순위 + 고ROE 순위 합으로 줄 세움(촉매 없음). 기술·게임·정책 업종이면서 "
         "이익이 출렁이면 뒤로. 목표주가 = 추가 매수 중단 선, 보통 적정가 = 파는 선(10년 평균 오너어닝의 약 14.7배 + 순현금, "
         "지배주주 몫 반영). 주가 하락·시장 국면은 파는 이유가 아님 — 장기 조건 탈락(회사가 나빠짐)만.")
