"""Transparent value labels for the OpenDART valuation sheet.

Thresholds live here so they can be tuned without touching the data code.
"""

from __future__ import annotations


CHEAP_PER = 10.0  # PER at or below this counts as cheap
EXPENSIVE_PER = 25.0  # PER at or above this counts as expensive
MIN_ROE = 8.0  # ROE (%, TTM) needed for a cheap stock to count as undervalued
ONE_OFF_RATIO = 1.5  # net income above this multiple of operating income suggests one-off gains
MISMATCH_RATIO = 2.0  # price/EPS vs market-cap/net-income PER gap that suggests a share-count mismatch

REQUIRED_RETURN = 8.0  # %, S-RIM style required return on equity
GAP_RANGE = (-50.0, 100.0)  # clamp for 괴리율 (%) inside the value score
GROWTH_RANGE = (-50.0, 50.0)  # clamp for operating income growth (%) inside the value score

VALUE_SCORE_RULES = {
    "적정주가": f"현재가 × ROE ÷ ({REQUIRED_RETURN:g}% × PBR) = BPS × ROE ÷ {REQUIRED_RETURN:g}% (단순 S-RIM)",
    "괴리율": "적정주가 ÷ 현재가 − 1 (%) — 현재가가 적정주가보다 낮을수록 큼",
    "영업이익 증가율": "전년 같은 기간 대비 영업이익 증가율 (%), 전년 적자→올해 흑자는 상한값 적용",
    "가치점수": (
        f"(100 + 괴리율[{GAP_RANGE[0]:g}~{GAP_RANGE[1]:g}]) × (100 + 영업이익 증가율"
        f"[{GROWTH_RANGE[0]:g}~{GROWTH_RANGE[1]:g}]) ÷ 100 — 기준 100, 판단불가·주의 종목은 빈칸"
    ),
    "최종점수": "수급가격점수 × 가치점수 ÷ 100 — 가치점수가 100이면 수급가격점수와 같음",
}

LABEL_RULES = {
    "판단불가": "현재가·EPS가 없거나 적자(EPS ≤ 0), 또는 자본잠식",
    "주의(데이터 확인)": f"주가÷EPS PER과 시총÷지배주주순이익 PER이 {MISMATCH_RATIO:g}배 이상 차이 (액면분할·주식수 불일치 가능)",
    "주의(일회성 의심)": f"영업적자인데 순이익 흑자, 또는 순이익 > 영업이익 × {ONE_OFF_RATIO:g}",
    "저평가": f"PER ≤ {CHEAP_PER:g} 이고 ROE ≥ {MIN_ROE:g}%",
    "싸지만 저수익": f"PER ≤ {CHEAP_PER:g} 이지만 ROE < {MIN_ROE:g}% (또는 ROE 없음)",
    "고평가": f"PER ≥ {EXPENSIVE_PER:g}",
    "보통": "그 외",
}


def warning_signals(
    row: dict,
    *,
    negative_equity: bool = False,
    market_cap: float | None = None,
    parent_income: float | None = None,
) -> list[str]:
    """Signals that a low multiple may be a trap, or its inputs may not line up."""
    signals: list[str] = []
    eps = row.get("EPS_TTM(원)")
    per = row.get("PER(배)")
    net_income = row.get("순이익(TTM, 억원)")
    operating_income = row.get("영업이익(TTM, 억원)")
    if eps is not None and eps <= 0:
        signals.append("적자")
    if negative_equity:
        signals.append("자본잠식")
    if per and market_cap and parent_income and parent_income > 0:
        cap_per = market_cap / parent_income
        if max(per, cap_per) / min(per, cap_per) >= MISMATCH_RATIO:
            signals.append(f"시총 기준 PER {cap_per:.1f}배와 불일치")
    if net_income is not None and operating_income is not None and net_income > 0:
        if operating_income <= 0:
            signals.append("영업적자인데 순이익 흑자")
        elif net_income > operating_income * ONE_OFF_RATIO:
            signals.append(f"순이익이 영업이익의 {net_income / operating_income:.1f}배")
    return signals


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    return min(max(value, bounds[0]), bounds[1])


def operating_growth(current: float | None, prior: float | None) -> float | None:
    """Year-over-year operating income growth (%); a turnaround to profit gets the cap."""
    if current is None or prior is None:
        return None
    if prior > 0:
        return (current - prior) / prior * 100
    if current > 0:
        return GROWTH_RANGE[1]
    return None


def value_score(row: dict) -> dict:
    """Fair price, 괴리율 and the value score, mirroring 투입률 × (100 − 변동률)."""
    result = {"적정주가(원)": None, "괴리율(%)": None, "가치점수": None}
    roe = row.get("ROE(%)")
    pbr = row.get("PBR(배)")
    close = row.get("현재종가(원)")
    if roe is None or not pbr or not close or roe <= 0:
        return result
    upside = roe / (REQUIRED_RETURN * pbr)
    result["적정주가(원)"] = close * upside
    result["괴리율(%)"] = (upside - 1) * 100
    growth = row.get("영업이익 증가율(%)")
    if growth is None or row.get("가치 판단") in ("판단불가", "주의(일회성 의심)", "주의(데이터 확인)"):
        return result
    result["가치점수"] = (
        (100 + _clamp(result["괴리율(%)"], GAP_RANGE)) * (100 + _clamp(growth, GROWTH_RANGE)) / 100
    )
    return result


def value_label(row: dict, signals: list[str]) -> str:
    per = row.get("PER(배)")
    roe = row.get("ROE(%)")
    if per is None or "적자" in signals or "자본잠식" in signals:
        return "판단불가"
    if any("불일치" in signal for signal in signals):
        return "주의(데이터 확인)"
    if any(signal.startswith(("순이익", "영업적자")) for signal in signals):
        return "주의(일회성 의심)"
    if per <= CHEAP_PER:
        return "저평가" if roe is not None and roe >= MIN_ROE else "싸지만 저수익"
    if per >= EXPENSIVE_PER:
        return "고평가"
    return "보통"
