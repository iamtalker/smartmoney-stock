"""Transparent value labels for the OpenDART valuation sheet.

Thresholds live here so they can be tuned without touching the data code.
"""

from __future__ import annotations


CHEAP_PER = 10.0  # PER at or below this counts as cheap
EXPENSIVE_PER = 25.0  # PER at or above this counts as expensive
MIN_ROE = 8.0  # ROE (%, TTM) needed for a cheap stock to count as undervalued
ONE_OFF_RATIO = 1.5  # net income above this multiple of operating income suggests one-off gains
MISMATCH_RATIO = 2.0  # price/EPS vs market-cap/net-income PER gap that suggests a share-count mismatch

DISCOUNT_RATE = 10.0  # %, Buffett-style hurdle rate for intrinsic value
LONG_TERM_GROWTH = 3.0  # %, conservative perpetual growth of owner earnings
GAP_RANGE = (-50.0, 100.0)  # clamp for 괴리율 (%) inside the value score
GROWTH_RANGE = (-50.0, 50.0)  # clamp for operating income growth (%) inside the value score

# Buffett checklist, adjusted to the Korean market (a 15% ROE bar would fail almost everyone).
CHECK_ROE = 10.0  # %, ROE bar that must hold in most years
CHECK_MAX_DEBT = 100.0  # %, 부채총계 ÷ 자본총계
CHECK_MARGIN = 10.0  # %, 5-year average operating margin (pricing power / moat)
MIN_CHECKS = 3  # checks needed (of 6) before a value score is given

# KSIC prefixes Buffett would treat as commodity-like or highly cyclical businesses.
CYCLICAL_INDUSTRIES = {
    "05": "광업", "06": "광업", "07": "광업", "08": "광업",
    "19": "석유정제", "201": "기초화학", "24": "1차 금속(철강·비철)", "311": "조선",
    "41": "건설", "42": "건설", "50": "해운", "51": "항공",
}
HOLDING_COMPANY = "64992"  # 지주회사 — sits under finance in KSIC but is valued like an operating company

VALUE_SCORE_RULES = {
    "오너어닝": (
        "영업활동현금흐름 − 유지 설비투자 − 리스부채 상환 (사업보고서 최근 5개 연도 평균). "
        "유지 설비투자 = 현금흐름표에 감가상각비가 있으면 min(유형·무형자산 취득, 감가상각비), 없으면 "
        "취득액 − 성장 투자(유형자산 ÷ 매출 × 매출 증가분) — 증설 투자는 비용으로 보지 않음"
    ),
    "적정주가": (
        f"내재가치 = 5년 평균 오너어닝 × 지배주주 몫 × (1 + {LONG_TERM_GROWTH:g}%) ÷ ({DISCOUNT_RATE:g}% − "
        f"{LONG_TERM_GROWTH:g}%), 적정주가 = 현재가 × 내재가치 ÷ 시가총액"
    ),
    "괴리율": "내재가치 ÷ 시가총액 − 1 (%) — 현재가가 적정주가보다 낮을수록 큼",
    "버핏 체크": (
        f"6개 중 통과 수 — ROE {CHECK_ROE:g}% 이상인 해 5년 중 4년↑ · 5년 연속 흑자 · 부채비율 {CHECK_MAX_DEBT:g}% 미만 · "
        f"오너어닝 양수 5년 중 4년↑ · 5년 평균 영업이익률 {CHECK_MARGIN:g}%↑이고 적자 연도 없음(해자) · 경기민감 업종 아님"
    ),
    "경기민감 업종": ", ".join(f"{name}({code})" for code, name in CYCLICAL_INDUSTRIES.items()),
    "금융업": "업종코드 64·65·66(지주회사 64992 제외) — 현금흐름 구조가 달라 버핏식 평가 적용불가",
    "영업이익 증가율": "전년 같은 기간 대비 영업이익 증가율 (%), 전년 적자→올해 흑자는 상한값 적용",
    "가치점수": (
        f"(100 + 괴리율[{GAP_RANGE[0]:g}~{GAP_RANGE[1]:g}]) × (100 + 영업이익 증가율"
        f"[{GROWTH_RANGE[0]:g}~{GROWTH_RANGE[1]:g}]) ÷ 100 — 기준 100. 버핏 체크 {MIN_CHECKS}개 미만, 금융업, "
        "경기민감 업종, 판단불가·주의 종목은 빈칸"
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


def is_financial(industry_code: str) -> bool:
    return industry_code[:2] in ("64", "65", "66") and not industry_code.startswith(HOLDING_COMPANY)


def cyclical_industry(industry_code: str) -> str | None:
    for prefix, name in CYCLICAL_INDUSTRIES.items():
        if industry_code.startswith(prefix):
            return name
    return None


def owner_earnings(years: dict[int, dict[str, float | None]], year: int) -> float | None:
    """Operating cash flow − maintenance capex − lease repayments for one fiscal year.

    Only maintenance capex is a cost of staying in business. It is depreciation when the cash
    flow statement shows it; otherwise purchases minus the growth share (Greenwald): the
    PP&E needed per won of sales times the year's sales increase.
    """
    data = years[year]
    cfo, purchases = data.get("cfo"), data.get("purchases")
    if cfo is None or purchases is None:
        return None
    maintenance = purchases
    depreciation = data.get("depreciation")
    previous = years.get(year - 1, {})
    revenue, prior_revenue, ppe = data.get("revenue"), previous.get("revenue"), data.get("ppe")
    if depreciation is not None:
        maintenance = min(purchases, depreciation)
    elif revenue and prior_revenue and ppe is not None and revenue > prior_revenue:
        growth_capex = ppe / revenue * (revenue - prior_revenue)
        maintenance = max(purchases - growth_capex, 0.0)
    return cfo - maintenance - (data.get("lease") or 0)


def buffett_assessment(
    years: dict[int, dict[str, float | None]],
    *,
    industry_code: str,
    debt_ratio: float | None,
    parent_share: float,
    market_cap: float | None,
    close: float | None,
) -> dict:
    """Owner-earnings intrinsic value and a six-point Buffett checklist.

    years maps fiscal year → {"net_income", "equity", "ppe", "cfo", "purchases", "depreciation",
    "lease", "revenue", "operating_income"}.
    """
    result: dict = {
        "버핏 체크": "",
        "적정주가(원)": None,
        "괴리율(%)": None,
        "오너어닝(5년 평균, 억원)": None,
        "5년 평균 ROE(%)": None,
        "5년 평균 영업이익률(%)": None,
        "부채비율(%)": debt_ratio,
        "_checks": 0,
    }
    if is_financial(industry_code):
        result["버핏 체크"] = "적용불가(금융업)"
        return result
    recent_years = sorted(years, reverse=True)[:5]
    recent = [years[year] for year in recent_years]
    if len(recent) < 3:
        result["버핏 체크"] = "적용불가(연간 자료 3년 미만)"
        return result

    def values(key: str) -> list[float]:
        return [year[key] for year in recent if year.get(key) is not None]

    roes = [y["net_income"] / y["equity"] * 100 for y in recent if y.get("net_income") is not None and y.get("equity")]
    net_incomes = values("net_income")
    earnings = [value for value in (owner_earnings(years, year) for year in recent_years) if value is not None]
    margins = [
        y["operating_income"] / y["revenue"] * 100
        for y in recent
        if y.get("operating_income") is not None and y.get("revenue")
    ]
    if roes:
        result["5년 평균 ROE(%)"] = sum(roes) / len(roes)
    if margins:
        result["5년 평균 영업이익률(%)"] = sum(margins) / len(margins)

    # A year short on data counts against a check rather than being skipped.
    needed = len(recent) - 1
    cyclical = cyclical_industry(industry_code)
    checks = {
        "ROE": len(roes) == len(recent) and sum(roe >= CHECK_ROE for roe in roes) >= needed,
        "흑자": len(net_incomes) == len(recent) and all(value > 0 for value in net_incomes),
        "저부채": debt_ratio is not None and debt_ratio < CHECK_MAX_DEBT,
        "현금": len(earnings) == len(recent) and sum(value > 0 for value in earnings) >= needed,
        "마진": len(margins) == len(recent) and sum(margins) / len(margins) >= CHECK_MARGIN and min(margins) > 0,
        "업종": cyclical is None,
    }
    passed = [name for name, ok in checks.items() if ok]
    # Buffett avoids commodity-like businesses outright, so a cyclical industry gets no value score.
    result["_checks"] = 0 if cyclical else len(passed)
    result["버핏 체크"] = f"{len(passed)}/6 ({'·'.join(passed) or '없음'})" + (f" — 경기민감: {cyclical}" if cyclical else "")

    if len(earnings) >= 3 and market_cap and close:
        average = sum(earnings) / len(earnings)
        result["오너어닝(5년 평균, 억원)"] = average / 1e8
        if average > 0:
            growth = LONG_TERM_GROWTH / 100
            intrinsic = average * parent_share * (1 + growth) / (DISCOUNT_RATE / 100 - growth)
            result["적정주가(원)"] = close * intrinsic / market_cap
            result["괴리율(%)"] = (intrinsic / market_cap - 1) * 100
    return result


def value_score(row: dict, checks: int) -> float | None:
    """(100 + 괴리율) × (100 + 영업이익 증가율) ÷ 100, mirroring 투입률 × (100 − 변동률)."""
    gap = row.get("괴리율(%)")
    growth = row.get("영업이익 증가율(%)")
    if gap is None or growth is None or checks < MIN_CHECKS:
        return None
    if row.get("가치 판단") in ("판단불가", "주의(일회성 의심)", "주의(데이터 확인)"):
        return None
    return (100 + _clamp(gap, GAP_RANGE)) * (100 + _clamp(growth, GROWTH_RANGE)) / 100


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
