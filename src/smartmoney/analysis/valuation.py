"""Transparent value labels for the OpenDART valuation sheet.

Thresholds live here so they can be tuned without touching the data code.
"""

from __future__ import annotations


CHEAP_PER = 10.0  # PER at or below this counts as cheap
EXPENSIVE_PER = 25.0  # PER at or above this counts as expensive
MIN_ROE = 8.0  # ROE (%, TTM) needed for a cheap stock to count as undervalued
# A good five-year record can hide a business already shrinking; two straight yearly drops in
# operating income fail the long-hold check (external review, 2026-09-25 — the 시큐브 case).
OP_DECLINE_YEARS = 2
CORPORATE_TAX = 0.22  # applied to interest income taken out of owner earnings
ONE_OFF_RATIO = 1.5  # net income above this multiple of operating income suggests one-off gains
MISMATCH_RATIO = 2.0  # price/EPS vs market-cap/net-income PER gap that suggests a share-count mismatch

DISCOUNT_RATE = 10.0  # %, Buffett-style hurdle rate for intrinsic value
LONG_TERM_GROWTH = 3.0  # %, conservative perpetual growth of owner earnings
# Stress case shown beside the base case: still positive here means cheap under harsher assumptions.
STRESS_DISCOUNT_RATE = 11.0
STRESS_GROWTH = 2.0
GAP_RANGE = (-50.0, 100.0)  # clamp for 상승여력 (%) inside the value score
# 상승여력 (%) applied when the Buffett bar is failed. These scores are shown for reference only:
# failed stocks go to the 본질 탈락 sheet and are never ranked against passing ones.
STRUCTURAL_PENALTY_GAP = -75.0  # losses, negative owner earnings, no usable PER → at most 25
CONDITIONAL_PENALTY_GAP = -60.0  # cyclical industry, weak checklist, one-off/data warnings → at most 40
# Clamp for operating income growth (%) inside the value score. Narrower than the 상승여력 clamp so
# one half-year comparison cannot move the value axis as much as the valuation itself.
GROWTH_RANGE = (-20.0, 20.0)
# Value score when the method cannot judge (financials, too little cash-flow history). "If in doubt,
# don't": a reference value below neutral 100; such stocks are listed on the 본질 탈락 sheet.
UNJUDGED_SCORE = 50.0

# Buffett checklist, adjusted to the Korean market (a 15% ROE bar would fail almost everyone).
CHECK_ROE = 10.0  # %, ROE bar that must hold in most years
CHECK_MAX_DEBT = 100.0  # %, 부채총계 ÷ 자본총계
CHECK_MARGIN = 7.0  # %, 5-year average operating margin (pricing power / moat); KOSDAQ averages 5–6%
REQUIRED_CHECKS = ("흑자", "현금", "업종")  # every one must pass
OPTIONAL_CHECKS = ("ROE", "저부채", "마진")
MIN_OPTIONAL_CHECKS = 2  # of OPTIONAL_CHECKS
# Owner earnings far above net income usually mean customer money or payables passing through
# operating cash flow (payment processors, working-capital swings); fall back to net income then.
OWNER_EARNINGS_CAP = 1.5
# Latest-year profit this many times the five-year average marks a fast grower whose five-year
# owner-earnings average (and so its 상승여력) likely understates today's earning power.
FAST_GROWTH_RATIO = 2.0

# KSIC prefixes Buffett would treat as commodity-like or highly cyclical businesses.
CYCLICAL_INDUSTRIES = {
    "05": "광업", "06": "광업", "07": "광업", "08": "광업",
    "19": "석유정제", "201": "기초화학", "24": "1차 금속(철강·비철)", "311": "조선",
    "41": "건설", "42": "건설", "50": "해운", "51": "항공",
    # Added 2026-09-25 (user: "원칙대로"): the IT hardware cycle is as sharp as steel or shipbuilding.
    "261": "반도체", "262": "전자부품·디스플레이", "282": "전지(2차전지)", "2927": "반도체·디스플레이 장비",
}
HOLDING_COMPANY = "64992"  # 지주회사 — sits under finance in KSIC but is valued like an operating company

VALUE_SCORE_RULES = {
    "오너어닝": (
        "영업활동현금흐름 − 유지 설비투자 − 리스부채 상환 − 이자지급(재무활동으로 분류한 회사만) "
        "(사업보고서 최근 5개 연도 평균). "
        "유지 설비투자 = 현금흐름표에 감가상각비가 있으면 min(유형·무형자산 취득, 감가상각비), 없으면 "
        "취득액 − 성장 투자(5년 평균 유형자산/매출 비율 × 매출 증가분) — 증설 투자는 비용으로 보지 않음. "
        f"5년 평균이 순이익 5년 평균의 {OWNER_EARNINGS_CAP:g}배를 넘으면 고객 예치금 등이 섞인 것으로 보고 순이익으로 대체, "
        f"그렇지 않으면 연도별로 그해 순이익의 {OWNER_EARNINGS_CAP:g}배를 상한으로 적용"
    ),
    "적정주가": (
        f"내재가치 = 5년 평균 오너어닝 × 지배주주 몫 × (1 + {LONG_TERM_GROWTH:g}%) ÷ ({DISCOUNT_RATE:g}% − "
        f"{LONG_TERM_GROWTH:g}%), 적정주가 = 현재가 × 내재가치 ÷ 시가총액"
    ),
    "상승여력": "내재가치 ÷ 시가총액 − 1 (%) — 현재가가 적정주가보다 낮을수록 큼",
    "보수적 상승여력": (
        f"할인율 {STRESS_DISCOUNT_RATE:g}%·성장률 {STRESS_GROWTH:g}%로 다시 계산한 상승여력(참고용, 점수에 안 씀). "
        "이 값도 양수면 가정을 바꿔도 싼 종목"
    ),
    "순현금 반영 상승여력": (
        "(내재가치 + 순현금 × 지배주주 몫) ÷ 시가총액 − 1 (%) — 참고용, 점수·통과 판정에 안 씀. "
        "순현금 = 보고서 기준일 현금및현금성자산 + 단기금융상품 − 차입금·사채(유동·비유동, 전환·교환·신주인수권부사채 포함). "
        "리스부채는 오너어닝에서 상환액을 이미 빼므로 제외, 장기금융상품·투자자산 등 비영업자산은 넣지 않음. "
        "오너어닝이 순이익 기준으로 대체된 회사(결제대행 등 고객 예치금이 현금에 섞이는 구조)는 계산하지 않음"
    ),
    "급성장주 표시": (
        f"최근 사업연도 순이익이 5년 평균의 {FAST_GROWTH_RATIO:g}배를 넘으면 `가치점수 근거`에 표시 — "
        "5년 평균 기반 상승여력이 현재 이익 수준을 과소평가할 수 있음 (점수에는 영향 없음)"
    ),
    "버핏 체크": (
        f"필수 3개(흑자: 5년 연속 흑자 · 현금: 오너어닝 양수 5년 중 4년↑ · 업종: 경기민감 아님) 모두 + "
        f"선택 3개(ROE {CHECK_ROE:g}% 이상인 해 5년 중 4년↑ · 저부채: 부채비율 {CHECK_MAX_DEBT:g}% 미만 · "
        f"마진: 5년 평균 영업이익률 {CHECK_MARGIN:g}%↑이고 영업적자 연도 없음=해자) 중 {MIN_OPTIONAL_CHECKS}개 이상"
    ),
    "경기민감 업종": ", ".join(f"{name}({code})" for code, name in CYCLICAL_INDUSTRIES.items()),
    "금융업": (
        f"업종코드 64·65·66(지주회사 64992 제외) — 현금흐름 구조가 달라 버핏식 평가 불가, 가치점수 {UNJUDGED_SCORE:g}. "
        f"상승여력 열은 적정 PBR = ROE ÷ {DISCOUNT_RATE:g}% 기준 참고값"
    ),
    "영업이익 증가율": "전년 같은 기간 대비 영업이익 증가율 (%), 전년 적자→올해 흑자는 상한값 적용",
    "가치점수": (
        f"(100 + 상승여력[{GAP_RANGE[0]:g}~{GAP_RANGE[1]:g}]) × (100 + 영업이익 증가율"
        f"[{GROWTH_RANGE[0]:g}~{GROWTH_RANGE[1]:g}]) ÷ 100 — 기준 100. 기준 미달은 증가율을 감점 방향만 반영하고 "
        f"구조적 문제(판단불가·적자 연도·오너어닝 마이너스)는 상승여력 {STRUCTURAL_PENALTY_GAP:g}%(최대 25), "
        f"조건부 미달(경기민감·주의·현금 체크 미달·선택 체크 부족)은 {CONDITIONAL_PENALTY_GAP:g}%(최대 40). "
        f"금융업·현금흐름 자료 부족은 {UNJUDGED_SCORE:g}(평가 불가). 감점·평가 불가 점수는 참고값이며 해당 종목은 "
        "`본질 탈락` 시트에 있음. 증가율이 없으면 0% — 근거는 `가치점수 근거` 열"
    ),
    "최종점수": (
        "본질 통과 종목만: min(수급백분위, 가치백분위) — 두 백분위는 본질 통과 종목 안에서 수급가격점수·가치점수의 "
        "순위 백분율(0~100, 100 = 1등). 둘 중 약한 쪽이 점수가 되므로 수급과 가치가 모두 강해야 상위권. "
        "동점이면 강한 쪽 백분위가 높은 종목이 먼저. 탈락 종목의 감점 가치점수는 순위에 쓰지 않음"
    ),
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


def owner_earnings(
    years: dict[int, dict[str, float | None]], year: int, ppe_to_sales: float | None
) -> float | None:
    """Operating cash flow − maintenance capex − lease repayments for one fiscal year.

    Only maintenance capex is a cost of staying in business. It is depreciation when the cash
    flow statement shows it; otherwise purchases minus the growth share (Greenwald): the
    PP&E needed per won of sales (averaged over the years) times the year's sales increase.
    """
    data = years[year]
    cfo, purchases = data.get("cfo"), data.get("purchases")
    if cfo is None or purchases is None:
        return None
    maintenance = purchases
    depreciation = data.get("depreciation")
    revenue, prior_revenue = data.get("revenue"), years.get(year - 1, {}).get("revenue")
    if depreciation is not None:
        maintenance = min(purchases, depreciation)
    elif ppe_to_sales is not None and revenue and prior_revenue and revenue > prior_revenue:
        maintenance = max(purchases - ppe_to_sales * (revenue - prior_revenue), 0.0)
    # K-IFRS lets a company report interest paid under financing; that leaves operating cash flow
    # too high by the interest bill, so take it off to match companies reporting it as operating.
    # Interest earned on the company's cash, when reported under operating activities, is already in
    # cash flow; the main list also adds that cash as net cash, so take the after-tax interest out
    # here to count the cash once (external review, 2026-09-25).
    interest_income = (data.get("interest_received_operating") or 0) * (1 - CORPORATE_TAX)
    return cfo - maintenance - (data.get("lease") or 0) - (data.get("interest_financing") or 0) - interest_income


def buffett_assessment(
    years: dict[int, dict[str, float | None]],
    *,
    industry_code: str,
    debt_ratio: float | None,
    parent_share: float,
    market_cap: float | None,
    close: float | None,
    net_cash: float | None = None,
) -> dict:
    """Owner-earnings intrinsic value and a six-point Buffett checklist.

    years maps fiscal year → {"net_income", "equity", "ppe", "cfo", "purchases", "depreciation",
    "lease", "revenue", "operating_income"}.
    """
    result: dict = {
        "버핏 체크": "",
        "적정주가(원)": None,
        "상승여력(%)": None,
        "보수적 상승여력(%)": None,
        "보수적 적정주가(원)": None,
        "순현금 반영 상승여력(%)": None,
        "순현금 반영 적정주가(원)": None,
        "순현금(억원)": net_cash / 1e8 if net_cash is not None else None,
        "오너어닝(5년 평균, 억원)": None,
        "5년 평균 ROE(%)": None,
        "5년 평균 영업이익률(%)": None,
        "부채비율(%)": debt_ratio,
        # Internal flags for value_score; the caller strips keys that start with "_".
        "_failed_required": [],
        "_optional_passed": 0,
        "_financial": is_financial(industry_code),
        "_cyclical": False,
        "_owner_earnings": None,
    }
    if result["_financial"]:
        result["버핏 체크"] = "적용불가(금융업)"
        return result
    recent_years = sorted(years, reverse=True)[:5]
    recent = [years[year] for year in recent_years]
    if len(recent) < 3:
        result["버핏 체크"] = "적용불가(연간 자료 3년 미만)"
        # Too little history is a data gap, not a verdict on the business.
        result["_insufficient"] = True
        return result

    def values(key: str) -> list[float]:
        return [year[key] for year in recent if year.get(key) is not None]

    roes = [y["net_income"] / y["equity"] * 100 for y in recent if y.get("net_income") is not None and y.get("equity")]
    net_incomes = values("net_income")
    ratios = [y["ppe"] / y["revenue"] for y in recent if y.get("ppe") is not None and y.get("revenue")]
    ppe_to_sales = sum(ratios) / len(ratios) if ratios else None
    yearly = {year: owner_earnings(years, year, ppe_to_sales) for year in recent_years}
    earnings = [value for value in yearly.values() if value is not None]
    margins = [
        y["operating_income"] / y["revenue"] * 100
        for y in recent
        if y.get("operating_income") is not None and y.get("revenue")
    ]
    latest_income = recent[0].get("net_income")
    if net_incomes and latest_income:
        income_mean = sum(net_incomes) / len(net_incomes)
        result["_fast_growth"] = income_mean > 0 and latest_income > income_mean * FAST_GROWTH_RATIO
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
    result["_failed_required"] = [name for name in REQUIRED_CHECKS if not checks[name]]
    result["_optional_passed"] = sum(checks[name] for name in OPTIONAL_CHECKS)
    result["_cyclical"] = cyclical is not None
    result["버핏 체크"] = f"{len(passed)}/6 ({'·'.join(passed) or '없음'})" + (f" — 경기민감: {cyclical}" if cyclical else "")
    operating = [year.get("operating_income") for year in recent[:OP_DECLINE_YEARS + 1]]
    if len(operating) == OP_DECLINE_YEARS + 1 and None not in operating:
        # recent is newest first, so each year below the one before it is a decline.
        result["_op_declining"] = all(operating[i] < operating[i + 1] for i in range(OP_DECLINE_YEARS))
        if result["_op_declining"]:
            result["버핏 체크"] += f" — 최근 {OP_DECLINE_YEARS}년 영업이익 연속 감소"

    if len(earnings) >= 3 and market_cap and close:
        average = sum(earnings) / len(earnings)
        income_average = sum(net_incomes) / len(net_incomes) if net_incomes else None
        if income_average and income_average > 0 and average > income_average * OWNER_EARNINGS_CAP:
            # Cash flow runs far above profit every year: customer money, not owner earnings.
            average = income_average
            result["_owner_earnings_capped"] = "평균"
        else:
            # A single year's cash-flow spike is held to the same multiple of that year's profit.
            capped = []
            for year, value in yearly.items():
                income = years[year].get("net_income")
                if value is not None and income and income > 0 and value > income * OWNER_EARNINGS_CAP:
                    value = income * OWNER_EARNINGS_CAP
                    result["_owner_earnings_capped"] = "연도"
                if value is not None:
                    capped.append(value)
            average = sum(capped) / len(capped)
        result["오너어닝(5년 평균, 억원)"] = average / 1e8
        result["_owner_earnings"] = average
        if average > 0:
            def intrinsic_value(rate: float, growth: float) -> float:
                return average * parent_share * (1 + growth / 100) / (rate / 100 - growth / 100)

            intrinsic = intrinsic_value(DISCOUNT_RATE, LONG_TERM_GROWTH)
            result["적정주가(원)"] = close * intrinsic / market_cap
            result["상승여력(%)"] = (intrinsic / market_cap - 1) * 100
            stressed = intrinsic_value(STRESS_DISCOUNT_RATE, STRESS_GROWTH)
            result["보수적 상승여력(%)"] = (stressed / market_cap - 1) * 100
            result["보수적 적정주가(원)"] = close * stressed / market_cap
            # Customer money parked as cash would be counted as the company's own.
            if net_cash is not None and result.get("_owner_earnings_capped") != "평균":
                with_cash = intrinsic + net_cash * parent_share
                result["순현금 반영 상승여력(%)"] = (with_cash / market_cap - 1) * 100
                result["순현금 반영 적정주가(원)"] = close * with_cash / market_cap
    return result


# Rule v3 (user decisions 2026-09-26): no industry is excluded; a business must instead come through
# a whole cycle — ten years (at least seven on file) without an operating loss — and it is valued on
# the lower of its latest year and its long average, so a business in decline prices itself out
# instead of being dropped by a trend rule.
LONG_YEARS = 10
LONG_MIN_YEARS = 7
LONG_SHARE = 0.8  # share of the years owner earnings / ROE must hold, as 4 of 5 did before


def long_assessment(
    years: dict[int, dict[str, float | None]],
    *,
    industry_code: str,
    debt_ratio: float | None,
    parent_share: float,
    market_cap: float | None,
    net_cash: float | None = None,
) -> dict:
    """The rule-v3 long-hold check over up to ten fiscal years, and its cash appraiser.

    The earnings appraiser needs PBR and is computed with the other appraisers in gui_excel.
    """
    result: dict = {
        "장기 체크(10년)": "",
        "장기 통과": False,
        "장기 연수": None,
        "오너어닝(10년 평균, 억원)": None,
        "오너어닝(최근 1년, 억원)": None,
        "10년 평균 ROE(%)": None,
        "최근 ROE(연간, %)": None,
        "10년 평균 영업이익률(%)": None,
        "현금 감정사 v3(%)": None,
    }
    if is_financial(industry_code):
        result["장기 체크(10년)"] = "적용불가(금융업)"
        return result
    long_years = sorted(years, reverse=True)[:LONG_YEARS]
    data = [years[year] for year in long_years]
    result["장기 연수"] = len(data)
    if len(data) < LONG_MIN_YEARS:
        result["장기 체크(10년)"] = f"탈락: 연간 자료 {len(data)}년(최소 {LONG_MIN_YEARS}년)"
        return result
    needed = -(-len(data) * LONG_SHARE // 1)  # ceil: 8 of 10, 6 of 7

    roes = [y["net_income"] / y["equity"] * 100 for y in data if y.get("net_income") is not None and y.get("equity")]
    operating = [y.get("operating_income") for y in data]
    margins = [y["operating_income"] / y["revenue"] * 100 for y in data if y.get("operating_income") is not None and y.get("revenue")]
    ratios = [y["ppe"] / y["revenue"] for y in data if y.get("ppe") is not None and y.get("revenue")]
    ppe_to_sales = sum(ratios) / len(ratios) if ratios else None
    yearly: dict[int, float] = {}
    for year in long_years:
        value = owner_earnings(years, year, ppe_to_sales)
        income = years[year].get("net_income")
        # The same cap as the five-year view: a cash spike counts at most 1.5× that year's profit.
        if value is not None and income and income > 0 and value > income * OWNER_EARNINGS_CAP:
            value = income * OWNER_EARNINGS_CAP
        if value is not None:
            yearly[year] = value
    if roes:
        result["10년 평균 ROE(%)"] = sum(roes) / len(roes)
    latest = data[0]
    if latest.get("net_income") is not None and latest.get("equity"):
        result["최근 ROE(연간, %)"] = latest["net_income"] / latest["equity"] * 100
    if margins:
        result["10년 평균 영업이익률(%)"] = sum(margins) / len(margins)

    checks = {
        "영업흑자": None not in operating and all(value > 0 for value in operating),
        "현금": len(yearly) == len(data) and sum(value > 0 for value in yearly.values()) >= needed,
        "ROE": len(roes) == len(data) and sum(roe >= CHECK_ROE for roe in roes) >= needed,
        "저부채": debt_ratio is not None and debt_ratio < CHECK_MAX_DEBT,
        "마진": len(margins) == len(data) and sum(margins) / len(margins) >= CHECK_MARGIN,
    }
    passed = [name for name, ok in checks.items() if ok]
    optional = sum(checks[name] for name in OPTIONAL_CHECKS)
    failed = [name for name in ("영업흑자", "현금") if not checks[name]]
    result["장기 통과"] = not failed and optional >= MIN_OPTIONAL_CHECKS
    result["장기 체크(10년)"] = (
        f"{'통과' if result['장기 통과'] else '탈락'} {len(data)}년 ({'·'.join(passed) or '없음'})"
        + (f" — 필수 미달: {'·'.join(failed)}" if failed else "")
        + (f" — 선택 {optional}개" if optional < MIN_OPTIONAL_CHECKS else "")
    )

    if len(yearly) >= LONG_MIN_YEARS:
        average = sum(yearly.values()) / len(yearly)
        recent = yearly.get(long_years[0])
        incomes = [y["net_income"] for y in data if y.get("net_income") is not None]
        raw = [owner_earnings(years, year, ppe_to_sales) for year in long_years]
        raw = [value for value in raw if value is not None]
        income_average = sum(incomes) / len(incomes) if incomes else None
        if income_average and income_average > 0 and sum(raw) / len(raw) > income_average * OWNER_EARNINGS_CAP:
            # Customer money in the cash flow (as in the five-year view): profit instead, and the
            # cash on hand is not the company's own.
            average, recent, net_cash = income_average, data[0].get("net_income"), None
        result["오너어닝(10년 평균, 억원)"] = average / 1e8
        result["오너어닝(최근 1년, 억원)"] = recent / 1e8 if recent is not None else None
        # Value on the worse of the latest year and the long average (decline prices itself out).
        base = min(average, recent) if recent is not None else average
        if market_cap and base > 0:
            value = base * parent_share * (1 + STRESS_GROWTH / 100) / (STRESS_DISCOUNT_RATE / 100 - STRESS_GROWTH / 100)
            value += (net_cash or 0) * parent_share
            result["현금 감정사 v3(%)"] = (value / market_cap - 1) * 100
        elif market_cap:
            result["현금 감정사 v3(%)"] = -100.0
    return result


def financial_fair_value(row: dict) -> dict:
    """Banks, insurers and brokers are valued on book value: fair PBR = ROE ÷ discount rate."""
    roe, pbr, close = row.get("ROE(%)"), row.get("PBR(배)"), row.get("현재종가(원)")
    if roe is None or not pbr or not close or roe <= 0:
        return {}
    upside = roe / (DISCOUNT_RATE * pbr)
    return {"적정주가(원)": close * upside, "상승여력(%)": (upside - 1) * 100}


def value_score(row: dict, flags: dict, *, has_statements: bool) -> tuple[float, str]:
    """(100 + 상승여력) × (100 + 영업이익 증가율) ÷ 100, mirroring 투입률 × (100 − 변동률).

    Every stock gets a score so every stock gets a final score: failing the Buffett bar
    means no margin of safety (상승여력 at the floor), and missing statements are neutral.
    """
    if not has_statements:
        return 100.0, "재무 자료 없음 — 중립(100)"
    growth = row.get("영업이익 증가율(%)")
    growth = 0.0 if growth is None else _clamp(growth, GROWTH_RANGE)
    structural: list[str] = []  # the business itself is failing
    conditional: list[str] = []  # a good business in the wrong place, or data to double-check
    label = row.get("가치 판단")
    if label == "판단불가":
        structural.append(label)
    elif label in ("주의(일회성 의심)", "주의(데이터 확인)"):
        conditional.append(label)
    if flags.get("_cyclical"):
        conditional.append("경기민감 업종")
    if not flags.get("_financial") and not flags.get("_insufficient"):
        failed = flags.get("_failed_required", [])
        if "흑자" in failed:
            structural.append("5년 중 적자 연도")
        owner = flags.get("_owner_earnings")
        if owner is not None and owner <= 0:
            structural.append("오너어닝 마이너스")
        elif "현금" in failed:
            conditional.append("오너어닝 마이너스 연도 2년↑")
        optional = flags.get("_optional_passed", 0)
        if optional < MIN_OPTIONAL_CHECKS:
            conditional.append(f"ROE·저부채·마진 중 {optional}개 통과")
        if flags.get("_op_declining"):
            conditional.append(f"최근 {OP_DECLINE_YEARS}년 영업이익 연속 감소")
    if structural or conditional:
        # Growth can only lower a failed stock's score, never lift it back up.
        gap = STRUCTURAL_PENALTY_GAP if structural else CONDITIONAL_PENALTY_GAP
        kind = "구조적 문제" if structural else "조건부 미달"
        basis = f"기준 미달 감점 — {kind}(상승여력 {gap:g}% 적용): " + ", ".join(structural + conditional)
        return (100 + gap) * (100 + min(growth, 0.0)) / 100, basis
    if flags.get("_financial"):
        # Korean financials trade far below book, so a PBR·ROE gap overstates them.
        return UNJUDGED_SCORE, (
            f"금융업 — 버핏식 평가 불가, 보수적 중립({UNJUDGED_SCORE:g}). 상승여력은 PBR·ROE 기준 참고값"
        )
    if row.get("상승여력(%)") is None:
        return UNJUDGED_SCORE, f"현금흐름 자료 부족으로 상승여력 계산 불가 — 보수적 중립({UNJUDGED_SCORE:g})"
    basis = "버핏 상승여력"
    if flags.get("_owner_earnings_capped") == "평균":
        basis += f" (현금흐름이 순이익의 {OWNER_EARNINGS_CAP:g}배 초과 → 순이익 기준)"
    elif flags.get("_owner_earnings_capped") == "연도":
        basis += f" (현금흐름이 튄 연도는 순이익의 {OWNER_EARNINGS_CAP:g}배로 제한)"
    if flags.get("_fast_growth"):
        basis += f" · 급성장주: 최근 순이익이 5년 평균의 {FAST_GROWTH_RATIO:g}배↑ — 상승여력이 낮게 나왔을 수 있음"
    return (100 + _clamp(row["상승여력(%)"], GAP_RANGE)) * (100 + growth) / 100, basis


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
