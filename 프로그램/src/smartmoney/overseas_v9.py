"""미국 종목에 v9 조건을 적용하고 한국 후보와 원화 기준으로 함께 줄 세운다.

재무 판정·두 감정사·주의 신호·매도가는 한국용 함수를 그대로 쓰고, 여기서는 SEC 재무를 같은 입력 모양으로 바꾼다.
한국과 다른 점:
- 해외 법인 제외 = 설립지나 본사가 미국 밖인 회사(10-K를 내지 않는 회사는 재무가 없어 애초에 빠짐).
- 업종은 SIC 코드로 판정한다(금융 제외, 기술·게임/정책 업종 뒤로).
- 원화 환산은 오늘 환율 하나를 과거 재무에도 똑같이 쓴다(비율은 달러 기준과 같다).
- 오늘 기준만 만든다. 과거 성적은 overseas_backtest(시장에 크게 못 미쳤음).
"""
from __future__ import annotations

import json
import re
import statistics
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

import pandas as pd

from smartmoney import overseas, v4
from smartmoney.analysis import kis
from smartmoney.analysis.valuation import LONG_MIN_YEARS, long_assessment, value_label, warning_signals

SETTINGS = Path("설정") / "국가.txt"
COUNTRIES = {"kr": "한국", "us": "미국", "jp": "일본", "cn": "중국"}
READY = ("kr", "us")  # 일본·중국은 재무 자료가 아직 없다
MIN_TRADING_VALUE = 5e8  # 원, 20일 평균 — 한국과 같은 값
STALE_ANNUAL_DAYS = 460
STALE_PRICE_DAYS = 10
CACHE_VERSION = 8
SHEET = "통합 v9 추천"

PARENT_INCOME = ("NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")  # 지배주주 순이익
EPS = ("EarningsPerShareBasic", "EarningsPerShareBasicAndDiluted",
       "IncomeLossFromContinuingOperationsPerBasicShare")  # 마지막은 앞의 둘을 끊은 회사(몬스터 등)용
MINORITY_INCOME = ("NetIncomeLossAttributableToNoncontrollingInterest",)
FLOWS = {
    "net_income": (*PARENT_INCOME, "ProfitLoss"),
    "operating_income": ("OperatingIncomeLoss",),
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
    "purchases": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "depreciation": ("Depreciation", "DepreciationDepletionAndAmortization", "DepreciationAndAmortization"),
    "lease": ("FinanceLeasePrincipalPayments", "RepaymentsOfLongTermCapitalLeaseObligations"),
    "interest_received_operating": ("InvestmentIncomeInterest",),
}
BALANCES = {
    "equity": ("StockholdersEquity",),
    "total_equity": ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity"),
    "ppe": ("PropertyPlantAndEquipmentNet",),
    "assets": ("Assets",),
    "liabilities": ("Liabilities",),
}
PRETAX = ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
          "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments")
INTEREST = ("InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense")
CASH = ("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents")
SHORT = ("ShortTermInvestments", "MarketableSecuritiesCurrent")


def load_countries() -> list[str]:
    try:
        saved = SETTINGS.read_text(encoding="utf-8").split()
    except OSError:
        return ["kr"]
    return [c for c in READY if c in saved] or ["kr"]


def save_countries(countries: list[str]) -> None:
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(" ".join(countries), encoding="utf-8")


# ---- SEC 재무 → v9 입력 ---------------------------------------------------------------------------

def _entries(gaap: dict, tag: str, unit: str = "USD") -> list[dict]:
    return gaap.get(tag, {}).get("units", {}).get(unit, [])


def _day(text: str) -> date:
    return date.fromisoformat(text)


def _days(item: dict) -> int:
    return (_day(item["end"]) - _day(item["start"])).days


def _latest_filed(items) -> dict[str, float]:
    """끝나는 날 → 가장 나중에 낸 값(정정 반영)."""
    out: dict[str, tuple[str, float]] = {}
    for item in items:
        if item["end"] not in out or item["filed"] >= out[item["end"]][0]:
            out[item["end"]] = (item["filed"], item["val"])
    return {end: value for end, (_, value) in out.items()}


def annual_values(gaap: dict, tags: tuple[str, ...], unit: str = "USD") -> dict[str, float]:
    """10-K의 1년치 값(끝나는 날 → 값). 앞 태그에 없는 해만 뒤 태그로 채운다."""
    out: dict[str, float] = {}
    for tag in tags:
        found = _latest_filed(i for i in _entries(gaap, tag, unit)
                              if i.get("form", "").startswith("10-K") and "start" in i and 340 <= _days(i) <= 380)
        for end, value in found.items():
            out.setdefault(end, value)
    return out


def balance_values(gaap: dict, tags: tuple[str, ...]) -> dict[str, float]:
    out: dict[str, float] = {}
    for tag in tags:
        found = _latest_filed(i for i in _entries(gaap, tag)
                              if "start" not in i and i.get("form", "").startswith(("10-K", "10-Q")))
        for end, value in found.items():
            out.setdefault(end, value)
    return out


def trailing(gaap: dict, tags: tuple[str, ...], unit: str = "USD", since: str = "") -> float | None:
    """최근 12개월 = 최근 연간 + 올해 누적 − 작년 같은 기간 누적. 올해 누적이 없으면 최근 연간.

    since(회사의 최근 결산일)를 주면 연간 값이 그보다 오래된, 즉 공시를 끊은 항목은 쓰지 않는다."""
    # 더는 안 쓰는 항목의 옛 값을 최신처럼 읽지 않도록, 연간 값이 가장 최근인 항목부터 본다
    for tag in sorted(tags, key=lambda t: max(annual_values(gaap, (t,), unit), default=""), reverse=True):
        annual = annual_values(gaap, (tag,), unit)
        if not annual:
            continue
        year_end = max(annual)
        if since and (_day(since) - _day(year_end)).days > 20:
            continue
        partial = [i for i in _entries(gaap, tag, unit)
                   if i.get("form", "").startswith("10-Q") and "start" in i
                   and abs((_day(i["start"]) - _day(year_end)).days - 1) <= 10 and i["end"] > year_end]
        if not partial:
            return annual[year_end]
        current = max(partial, key=lambda i: (i["end"], i["filed"]))
        prior = [i for i in _entries(gaap, tag, unit)
                 if "start" in i and abs((_day(current["end"]) - _day(i["end"])).days - 365) <= 15
                 and abs(_days(i) - _days(current)) <= 15]
        if not prior:
            return None
        return annual[year_end] + current["val"] - max(prior, key=lambda i: i["filed"])["val"]
    return None


def _newest(gaap: dict, tags: tuple[str, ...]) -> float | None:
    values = balance_values(gaap, tags)
    return values[max(values)] if values else None


DEBT_LONG = ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations")
DEBT_WHOLE = ("LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")  # 유동분 포함
DEBT_CURRENT = ("LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent")
DEBT_SHORT = ("ShortTermBorrowings", "CommercialPaper")
DEBT_TAGS = (*DEBT_LONG, *DEBT_WHOLE, *DEBT_CURRENT, *DEBT_SHORT, "DebtCurrent", "DebtAndCapitalLeaseObligations")


def total_debt(gaap: dict, day: str) -> float | None:
    """그날 말의 차입금. 회사마다 쓰는 항목이 달라 가능한 합산 중 가장 큰 값을 쓴다.

    차입금을 공시해 온 회사인데 그날 장기 항목이 없으면 0이 아니라 None(모름).
    """
    values = {tag: balance_values(gaap, (tag,)) for tag in DEBT_TAGS}

    def first(tags: tuple[str, ...]) -> float | None:
        return next((values[t][day] for t in tags if day in values[t]), None)

    short = sum(values[t].get(day, 0) for t in DEBT_SHORT)
    current = values["DebtCurrent"].get(day)
    if current is None:
        current = (first(DEBT_CURRENT) or 0) + short
    totals = []
    if first(DEBT_WHOLE) is not None:
        totals.append(first(DEBT_WHOLE) + short)
    if first(DEBT_LONG) is not None:
        totals.append(first(DEBT_LONG) + current)
    if day in values["DebtAndCapitalLeaseObligations"]:
        totals.append(values["DebtAndCapitalLeaseObligations"][day])
    if totals:
        return max(totals)
    if any(values[t] for t in (*DEBT_LONG, *DEBT_WHOLE, "DebtAndCapitalLeaseObligations")):
        return None
    return current


def net_cash(gaap: dict) -> float | None:
    """최근 결산·분기 말의 현금 + 단기투자 − 차입금. 현금이나 차입금을 알 수 없으면 None."""
    cash = balance_values(gaap, CASH)
    if not cash:
        return None
    day = max(cash)
    debt = total_debt(gaap, day)
    if debt is None:
        return None
    return cash[day] + (balance_values(gaap, SHORT).get(day) or 0) - debt


def fill_operating_income(gaap: dict) -> dict:
    """영업이익을 공시하지 않는 회사(제약·주택건설 등)는 세전이익+이자비용으로 채운다. 공시한 기간은 그대로 둔다.

    두 값이 다 있는 1,500개 회사에서 흑자·적자 일치 95%, 금액 차이 중앙값 7%(2026-12-22 확인).
    """
    reported = _entries(gaap, "OperatingIncomeLoss")
    done = {(i.get("start"), i["end"]) for i in reported}
    interest: dict[tuple, list] = {}
    for tag in INTEREST:
        for i in _entries(gaap, tag):
            interest.setdefault((i.get("start"), i["end"]), []).append((i["filed"], INTEREST.index(tag), i["val"]))
    added = []
    for tag in PRETAX:
        found = [i for i in _entries(gaap, tag) if "start" in i and (i["start"], i["end"]) not in done]
        for i in found:
            known = [r for r in interest.get((i["start"], i["end"]), []) if r[0] <= i["filed"]]
            cost = max(known, key=lambda r: (r[0], -r[1]))[2] if known else 0
            added.append({**i, "val": i["val"] + cost})
        done |= {(i["start"], i["end"]) for i in found}
    if not added:
        return gaap
    return {**gaap, "OperatingIncomeLoss": {"units": {"USD": reported + added}}}


def fundamentals(facts: dict, today: date) -> dict | None:
    """v9 계산에 필요한 값(달러). 10-K 연간 자료가 7년 미만이거나 오래됐으면 None."""
    gaap = fill_operating_income(facts.get("facts", {}).get("us-gaap", {}))
    flows = {key: annual_values(gaap, tags) for key, tags in FLOWS.items()}
    ends = sorted(set(flows["net_income"]) | set(flows["operating_income"]), reverse=True)[:11]
    if len(ends) < LONG_MIN_YEARS or (today - _day(ends[0])).days > STALE_ANNUAL_DAYS:
        return None
    balances = {key: balance_values(gaap, tags) for key, tags in BALANCES.items()}
    years: dict[int, dict] = {}
    latest = _day(ends[0])
    for end in ends:
        # 회계연도 번호는 최근 결산에서 거꾸로 센다(52·53주 결산은 한 해에 두 번 끝날 수 있음)
        year = (latest - timedelta(180)).year - round((latest - _day(end)).days / 365.25)
        if year in years:
            continue
        values = {key: flows[key].get(end) for key in FLOWS}
        for key in ("equity", "ppe"):
            values[key] = balances[key].get(end)
        for key in ("purchases", "depreciation", "lease", "interest_received_operating"):
            values[key] = abs(values[key]) if values[key] is not None else None
        values["interest_financing"] = 0.0  # US GAAP은 지급이자가 영업현금흐름에 들어 있다
        years[year] = values

    parent_income = trailing(gaap, PARENT_INCOME, since=ends[0])
    income = trailing(gaap, ("ProfitLoss", *PARENT_INCOME), since=ends[0])
    if parent_income is None and income is not None:  # 10-K에 지배주주 순이익 항목이 없는 회사(폭스 등)
        parent_income = income - (trailing(gaap, MINORITY_INCOME, since=ends[0]) or 0)
    equity_now = _newest(gaap, BALANCES["equity"])
    total_equity = _newest(gaap, BALANCES["total_equity"])
    equity_day = max(balance_values(gaap, BALANCES["total_equity"]), default="")  # 부채와 자본은 같은 날 값끼리
    liabilities = balance_values(gaap, BALANCES["liabilities"]).get(equity_day)
    assets = balance_values(gaap, BALANCES["assets"]).get(equity_day)
    if liabilities is None and assets is not None and total_equity is not None:
        liabilities = assets - total_equity
    previous = balances["equity"].get(ends[0])
    average = (equity_now + previous) / 2 if equity_now is not None and previous is not None else None
    share = 1.0
    if parent_income and income and parent_income > 0 and income > 0:
        share = min(parent_income / income, 1.0)
    return {
        "years": years,
        "eps": trailing(gaap, EPS, "USD/shares", ends[0]),
        "income": parent_income,
        "operating": trailing(gaap, FLOWS["operating_income"], since=ends[0]),
        "roe": parent_income / average * 100 if parent_income is not None and average and average > 0 else None,
        "book": equity_now,
        "debt_ratio": liabilities / total_equity * 100 if liabilities is not None and total_equity and total_equity > 0 else None,
        "parent_share": share,
        "assets": assets,
        "net_cash": net_cash(gaap),
    }


def variation(years: dict[int, dict]) -> float | None:
    values = [years[y]["operating_income"] for y in sorted(years, reverse=True)[:10]
              if years[y].get("operating_income") is not None]
    mean = statistics.fmean(values) if values else 0
    return statistics.stdev(values) / mean if len(values) >= 3 and mean > 0 else None


def trend(years: dict[int, dict]) -> tuple[bool, float | None, float | None]:
    """(계속 줄어드는가, 3년 변화 %, 직전 해 변화 %)."""
    latest = max(years)
    now, then, prev = (years.get(latest - back, {}).get("operating_income") for back in (0, v4.TREND_YEARS, 1))
    change = (now / then - 1) * 100 if now is not None and then is not None and then > 0 else None
    recent = (now / prev - 1) * 100 if now is not None and prev else None
    return v4.keeps_shrinking(now, change, prev), change, recent


def screen_statements(data: dict) -> bool:
    """가격 없이 판정할 수 있는 조건: 장기 통과, 흑자(PER > 0), 계속 줄지 않음."""
    long = long_assessment(data["years"], industry_code="", debt_ratio=data["debt_ratio"],
                           parent_share=data["parent_share"], market_cap=None)
    return bool(long["장기 통과"] and data["eps"] and data["eps"] > 0 and not trend(data["years"])[0])


def industry_group(sic: str) -> tuple[bool, str]:
    """SIC → (금융업인가, "기술·게임" / "정책" / "")."""
    code = int(sic) if str(sic).isdigit() else 0
    real_estate = 6500 <= code < 6600 or code == 6798
    if 6000 <= code < 6800 and not real_estate:
        return True, ""
    if 3570 <= code < 3580 or 3600 <= code < 3700 or 7370 <= code < 7380:
        return False, "기술·게임"
    policy = (1500 <= code < 1800, 2830 <= code < 2840, 8000 <= code < 8100, 8200 <= code < 8300, real_estate)
    return False, "정책" if any(policy) else ""


def is_foreign(info: dict) -> bool:
    """SEC의 지역 코드에 숫자가 있으면 미국 밖이다(미국 주는 영문 두 글자)."""
    places = (info.get("stateOfIncorporation"), (info.get("addresses", {}).get("business") or {}).get("stateOrCountry"))
    return any(any(ch.isdigit() for ch in place or "") for place in places)


def appraise(data: dict, quote: dict, sic: str) -> dict | None:
    """원화로 바꾼 뒤 v9의 가격 조건을 적용한다. 통과하면 후보 한 줄."""
    from smartmoney.gui_excel import MIN_MARKET_CAP, v3_appraisers

    rate, price, shares = quote["rate"], quote["price"], quote["shares"]
    close, cap = price * rate, price * shares * rate
    financial, group = industry_group(sic)
    if financial or cap < MIN_MARKET_CAP or quote["trading_value"] < MIN_TRADING_VALUE:
        return None
    years = {year: {k: v * rate if v is not None else None for k, v in values.items()}
             for year, values in data["years"].items()}
    cash = data["net_cash"] * rate if data["net_cash"] is not None else None
    long = long_assessment(years, industry_code="", debt_ratio=data["debt_ratio"],
                           parent_share=data["parent_share"], market_cap=cap, net_cash=cash)
    per = price / data["eps"]
    row = {
        **long,
        "PER(배)": per,
        "PBR(배)": cap / (data["book"] * rate) if data["book"] and data["book"] > 0 else None,
        "ROE(%)": data["roe"],
        "EPS_TTM(원)": data["eps"] * rate,
        "순이익(TTM, 억원)": data["income"] * rate / 1e8 if data["income"] is not None else None,
        "영업이익(TTM, 억원)": data["operating"] * rate / 1e8 if data["operating"] is not None else None,
        "현재종가(원)": close,
        "시가총액(원)": cap,
        "순현금(억원)": cash / 1e8 if cash is not None else None,
    }
    signals = warning_signals(row, negative_equity=data["book"] is not None and data["book"] <= 0, market_cap=cap,
                              parent_income=data["income"] * rate if data["income"] is not None else None)
    if value_label(row, signals) in ("판단불가", "주의(일회성 의심)", "주의(데이터 확인)"):
        return None
    values = v3_appraisers(pd.DataFrame([row])).iloc[0]
    if not (values["현금 감정사(%)"] > 0 and values["이익 감정사(%)"] > 0):
        return None
    row["저평가 여유(%)"] = min(values["현금 감정사(%)"], values["이익 감정사(%)"])
    row["목표주가(원)"] = close * (1 + row["저평가 여유(%)"] / 100)
    _, change, recent = trend(data["years"])
    row.update({"외부 영향 업종": group, "영업이익 변동계수": variation(data["years"]),
                "영업이익 3년 변화(%)": change, "영업이익 직전해 변화(%)": recent, "환율": rate})
    row["1차 매도가(원)"] = v4.normal_fair_price(pd.Series(row))
    row["2차 매도가(원)"] = v4.second_sell_price(pd.Series(row))
    return row


# ---- 자료 읽기·시세 -------------------------------------------------------------------------------

def _finance_dir() -> Path:
    return overseas.overseas_dir() / "us" / "재무"


def _key(symbol: str) -> str:
    """종목코드 비교용. SEC의 BRK-B와 한국투자의 BRK/B는 같고, META와 MET/A(우선주)는 다르다."""
    return re.sub(r"[./]", "-", symbol.upper())


def statement_candidates(progress=lambda text: None) -> list[dict]:
    """재무 조건을 통과한 회사(상장 여부는 아직 모름). 재무 파일이 그대로면 저장해 둔 결과를 쓴다."""
    archive_path = _finance_dir() / "companyfacts.zip"
    if not archive_path.exists():
        raise RuntimeError(f"미국 자료가 없습니다: {archive_path.name}")
    stamp = [CACHE_VERSION, archive_path.stat().st_mtime_ns, date.today().isoformat()]
    cache = _finance_dir() / "v9_1차통과.json"
    if cache.exists():
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved["stamp"] == stamp:
            for company in saved["companies"]:
                company["data"]["years"] = {int(y): v for y, v in company["data"]["years"].items()}
            return saved["companies"]
    found = []
    with zipfile.ZipFile(archive_path) as archive:
        names = [name for name in archive.namelist() if re.fullmatch(r"CIK\d{10}\.json", name)]
        for number, name in enumerate(names, 1):
            if number % 500 == 0:
                progress(f"미국 재무 판정 {number:,}/{len(names):,}")
            facts = json.loads(archive.read(name))
            data = fundamentals(facts, date.today())
            if data and screen_statements(data):
                found.append({"cik": int(name[3:13]), "name": facts.get("entityName", ""), "data": data})
    cache.write_text(json.dumps({"stamp": stamp, "companies": found}, ensure_ascii=False), encoding="utf-8")
    return found


NAME_FILLER = {"THE", "INC", "INCORPORATED", "CORP", "CORPORATION", "COMPANY", "LTD", "PLC", "GROUP", "HOLDINGS",
               "HOLDING", "INTERNATIONAL", "AND"}


def same_company(kis_name: str, sec_name: str) -> bool:
    """종목코드가 같아도 한국투자와 SEC가 다른 회사를 가리키는 경우가 있어 회사명을 대조한다.

    앞 4글자가 같거나 뜻 있는 낱말이 하나라도 겹치면 같은 회사("SMITH A O" = "A. O. Smith").
    """
    names = [re.sub(r"[^0-9A-Z ]", " ", name.upper()).split() for name in (kis_name, sec_name)]
    if not all(names):
        return True
    first, second = ("".join(w for w in words if w != "THE")[:4] for words in names)
    shared = set(names[0]) & set(names[1]) - NAME_FILLER
    return first == second or any(len(word) >= 3 for word in shared)


def listed_stocks(tickers: list[str], listing: dict[str, dict]) -> list[dict]:
    """SEC 회사의 종목코드 중 한국투자에서 거래되는 주식."""
    return [listing[_key(t)] for t in tickers or [] if _key(t) in listing]


def company_info(cik: int, cache: dict) -> dict:
    """종목코드·업종(SIC)·설립지. SEC에는 일반 클라이언트 이름만 보낸다."""
    key = str(cik)
    if key not in cache:
        time.sleep(0.15)  # SEC 허용 속도(초당 10회) 아래
        request = Request(f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
                          headers={"User-Agent": "stock-research-client/1.0"})
        with urlopen(request, timeout=30) as response:
            info = json.load(response)
        cache[key] = {name: info.get(name) for name in ("tickers", "sic", "stateOfIncorporation", "addresses")}
    return cache[key]


def quote(stock: dict, keys: tuple[str, str], pace) -> dict | None:
    """현재가·발행주식수·원환율·20일 평균 거래대금(원). 거래가 멈춘 종목은 None."""
    detail = overseas.kis_get("/uapi/overseas-price/v1/quotations/price-detail", "HHDFS76200200",
                              {"AUTH": "", "EXCD": stock["exchange"], "SYMB": stock["symbol"]}, keys, pace)["output"]
    price, shares, rate = (float(detail.get(name) or 0) for name in ("last", "shar", "t_rate"))
    if not (price > 0 and shares > 0 and rate > 0):
        return None
    rows = overseas.daily_prices(stock["exchange"], stock["symbol"], "", keys, pace)[:20]
    if not rows or datetime.strptime(rows[0]["xymd"], "%Y%m%d").date() < date.today() - timedelta(STALE_PRICE_DAYS):
        return None
    return {"price": price, "shares": shares, "rate": rate,
            "trading_value": statistics.fmean(float(r.get("tamt") or 0) for r in rows) * rate}


def us_candidates(progress=lambda text: None) -> tuple[pd.DataFrame, list[str]]:
    """v9 조건을 모두 통과한 미국 종목과, 조회하지 못한 종목 안내."""
    keys = kis.load_keys()
    if not keys[0]:
        raise RuntimeError("한국투자 키가 없습니다. [설정]에서 넣어 주세요.")
    listing_path = overseas.overseas_dir() / "us" / "종목목록.csv"
    if not listing_path.exists():
        raise RuntimeError(f"미국 자료가 없습니다: {listing_path.name}")
    listing = {_key(row["symbol"]): row for row in pd.read_csv(
        listing_path, dtype=str, encoding="utf-8-sig", keep_default_na=False).to_dict("records")}
    companies = statement_candidates(progress)
    cache_path = _finance_dir() / "회사정보.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    pace = overseas._Pace(8)
    rows, failed = [], []
    try:
        for number, company in enumerate(companies, 1):
            progress(f"미국 시세 확인 {number:,}/{len(companies):,}")
            label = f"CIK {company['cik']}"
            try:
                info = company_info(company["cik"], cache)
                if is_foreign(info):
                    continue
                for stock in listed_stocks(info["tickers"], listing):  # 주식 종류가 여럿이면 각각 확인
                    label = stock["symbol"]
                    current = quote(stock, keys, pace)
                    row = appraise(company["data"], current, info["sic"]) if current else None
                    if row and not same_company(stock["english"], company["name"]):
                        failed.append(f"{label}: 회사명 불일치로 제외 (SEC {company['name']} / 한국투자 {stock['english']})")
                    elif row:
                        rows.append({"국가": "미국", "종목명": stock["korean"] or stock["english"],
                                     "종목코드": stock["symbol"], "시장": stock["exchange"], "cik": company["cik"],
                                     **row, "거래대금(원)": current["trading_value"]})
            except Exception as exc:  # 한 종목 실패로 전체를 멈추지 않는다
                failed.append(f"{label}: {exc}")
    finally:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    table = pd.DataFrame(rows)
    if len(table):  # 주식 종류가 여러 개인 회사는 거래가 많은 것 하나만
        table = table.sort_values("거래대금(원)", ascending=False).drop_duplicates("cik").drop(columns="cik")
    return table.reset_index(drop=True), failed


# ---- 통합 순위 ------------------------------------------------------------------------------------

def combine(korea: pd.DataFrame | None, usa: pd.DataFrame | None, tags: dict | None = None) -> pd.DataFrame:
    """v9 순서를 두 나라 후보 전체에 다시 적용한다. 한국만이면 한국 v9 순서와 같다."""
    parts = []
    if korea is not None and len(korea):
        tags = v4.load_tags() if tags is None else tags
        kr = korea.drop(columns=[c for c in ("순위",) if c in korea]).assign(국가="한국", 환율=1.0)
        kr["태그 감점"] = kr["종목코드"].map(lambda code: bool(v4.penalty_tags(code, tags)))
        parts.append(kr)
    if usa is not None and len(usa):
        parts.append(usa.assign(**{"태그 감점": False}))
    if not parts:
        return pd.DataFrame()
    table = pd.concat(parts, ignore_index=True)
    per = pd.to_numeric(table["PER(배)"], errors="coerce")
    table["PER 순위"] = per.rank()
    table["ROE 순위"] = pd.to_numeric(table["ROE(%)"], errors="coerce").rank(ascending=False)
    table["순위 합"] = table["PER 순위"] + table["ROE 순위"]
    cv = pd.to_numeric(table["영업이익 변동계수"], errors="coerce")
    unstable = (table["외부 영향 업종"].fillna("") != "") & (cv > cv.median())
    table["뒤로 보냄"] = unstable | table["태그 감점"].astype(bool)
    table = table.sort_values(["뒤로 보냄", "순위 합", "PER 순위"]).reset_index(drop=True)
    table["순위"] = range(1, len(table) + 1)
    for name in ("현재종가", "목표주가", "1차 매도가", "2차 매도가"):
        table[f"{name}(현지)"] = table[f"{name}(원)"] / table["환율"]
    return table


COLUMNS = ["순위", "국가", "종목명", "종목코드", "시장", "현재종가(원)", "목표주가(원)", "1차 매도가(원)", "2차 매도가(원)",
           "현재종가(현지)", "목표주가(현지)", "1차 매도가(현지)", "2차 매도가(현지)", "환율", "저평가 여유(%)", "PER(배)",
           "ROE(%)", "순위 합", "외부 영향 업종", "영업이익 변동계수", "뒤로 보냄"]


def write_combined(korea: pd.DataFrame | None, folder: Path, progress=lambda text: None) -> tuple[Path, str]:
    """통합 목록 엑셀을 만들고 (파일, 화면에 보일 글)을 돌려준다."""
    usa, failed = us_candidates(progress)
    table = combine(korea, usa)
    top = table.head(v4.MAX_PICKS)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"통합추천_{date.today():%Y-%m-%d}.xlsx"
    guide = [
        f"만든 날: {datetime.now():%Y-%m-%d %H:%M}",
        f"통과 종목: 한국 {0 if korea is None else len(korea)}개, 미국 {len(usa)}개 — 합쳐서 v9 순서로 최대 {v4.MAX_PICKS}개",
        "'현지' 가격은 한국은 원, 미국은 달러. 원화 값은 만든 날 환율 기준.",
        "미국 v9 과거 성적(2015~2026, 상장 종목만)은 −13%·최대 낙폭 −69%로, 같은 날 S&P500(SPY) +329%에 크게 못 미쳤습니다.",
        f"조회하지 못했거나 제외한 미국 종목 {len(failed)}개 (아래)",
    ]
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        top[[c for c in COLUMNS if c in top]].to_excel(writer, sheet_name=SHEET, index=False)
        table[[c for c in COLUMNS if c in table]].to_excel(writer, sheet_name="통과 전체", index=False)
        pd.DataFrame({"안내": guide + failed}).to_excel(writer, sheet_name="안내", index=False)
        for sheet in (writer.sheets[SHEET], writer.sheets["통과 전체"]):
            for cells in sheet.iter_cols():
                header = str(cells[0].value)
                sheet.column_dimensions[cells[0].column_letter].width = 24 if header == "종목명" else 14
                for cell in cells[1:]:
                    if header.endswith("(원)"):
                        cell.number_format = "#,##0"
                    elif header.endswith("(현지)") or header == "환율":
                        cell.number_format = "#,##0.00"
                    elif isinstance(cell.value, float):
                        cell.number_format = "0.00"
        writer.sheets["안내"].column_dimensions["A"].width = 100
    lines = [f"{r['순위']}. [{r['국가']}] {r['종목명']}" for r in top.to_dict("records")]
    message = "통합 v9 목록\n" + ("\n".join(lines) or "조건을 만족하는 종목이 없습니다.")
    if failed:
        message += f"\n(미국 {len(failed)}종목 조회 실패)"
    return path, message
