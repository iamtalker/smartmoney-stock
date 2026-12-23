"""미국 v9 과거 성적. 매달 마지막 거래일에 그때 공시돼 있던 SEC 재무로 v9를 돌려 사고, 1·2차 매도가에서 절반씩 판다.

계산은 오늘 목록(overseas_v9)의 감정·순위와 한국 검증(bear_score.portfolio)을 그대로 쓴다.
한계(결과를 실제보다 좋게 만들 수 있음):
- 지금 상장된 종목만 있다(상장폐지 종목의 일봉이 없음). 파산 뒤 새 주식으로 돌아온 회사의 옛 주식도 뺀다.
- 주식 종류가 나뉘어 공시 EPS가 없는 회사는 빠진다(오늘 목록도 같음).
- 업종(SIC)·설립지·본사는 지금 값이다.
- 회사 분할 뒤 다음 공시까지는 분할 전 이익을 분할 뒤 가격과 비교해 실제보다 싸 보일 수 있다.
- 수정주가에 배당이 반영돼 있어 배당 포함 수익률이다. 비교하는 SPY도 같다.
- 시총·거래대금 하한은 그달 환율(원달러_월별.csv, 미국 연준 자료)로 환산한다.
- 확인된 가격 자료 오류는 미국_가격보정.csv로 고친다(확인한 범위 밖의 오류는 남아 있을 수 있음).

usage: PYTHONPATH=src python -m smartmoney.overseas_backtest   (프로그램 폴더에서)
"""
from __future__ import annotations

import json
import math
import pickle
import re
import statistics
import zipfile
from bisect import bisect_left
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd

from smartmoney import bear_score as bs
from smartmoney import overseas, v4
from smartmoney import overseas_v9 as v9
from smartmoney.analysis import kis

RATES = Path(__file__).with_name("원달러_월별.csv")
FIXES = Path(__file__).with_name("미국_가격보정.csv")
FIRST_MONTH, LAST_MONTH = "2015-01", "2026-11"
PERIODS = {"전체 2015~2026": ("2015-01-01", "2026-11-30"), "2015~2019": ("2015-01-01", "2019-12-31"),
           "A 2020-04~2021-11": ("2020-04-01", "2021-11-30"), "B 2021-12~2023-12": ("2021-12-01", "2023-12-31"),
           "C 2024-01~2026-06": ("2024-01-01", "2026-06-30")}
GAP_DAYS = 45  # 거래가 이보다 오래 끊기면 앞은 다른 주식(코드를 물려받은 회사·파산 뒤 새 주식)으로 본다
RELISTED = "재상장"
LINE_SELL = "지정 선에 닿으면 전부 매도"
SPLIT = math.log(1.3)  # 배당 반영분의 느린 차이와 주식 분할을 가르는 선
OUT = Path("output") / "해외검증"
WEIGHTED = "WeightedAverageNumberOfSharesOutstandingBasic"
TAGS = {tag for group in (*v9.FLOWS.values(), *v9.BALANCES.values(), v9.CASH, v9.SHORT, v9.PRETAX, v9.INTEREST, v9.DEBT_TAGS)
        for tag in group} | {
    *v9.MINORITY_INCOME, *v9.EPS}


# ---- 그날 알 수 있었던 재무 -----------------------------------------------------------------------

def facts_as_of(gaap: dict, day: str) -> dict:
    """`day`까지 제출된 값만 남긴다(정정 공시도 그날 이후 것은 뺀다)."""
    return {tag: {"units": {unit: [i for i in items if i["filed"] <= day] for unit, items in body["units"].items()}}
            for tag, body in gaap.items()}


def share_entries(facts: dict) -> tuple[list, list]:
    """(표지의 발행주식수, 가중평균 주식수) — 각각 (제출일, 기준일, 주식수)를 제출일 순으로."""
    def rows(body: dict) -> list:
        return sorted((i["filed"], i["end"], i["val"]) for i in body.get("units", {}).get("shares", []) if i["val"] > 0)

    return (rows(facts.get("dei", {}).get("EntityCommonStockSharesOutstanding", {})),
            rows(facts.get("us-gaap", {}).get(WEIGHTED, {})))


def company_history(facts: dict, days: list[str]) -> dict | None:
    """기준일마다 v9 재무 입력. 10-K가 7년 모인 적이 없으면 None."""
    body = facts.get("facts", {})
    gaap = {tag: value for tag, value in body.get("us-gaap", {}).items() if tag in TAGS}
    filed = sorted({i["filed"] for value in gaap.values() for items in value["units"].values() for i in items})
    states, months, at = {}, {}, None
    for day in days:
        index = bisect_left(filed, day)  # 당일 공시는 장 마감 뒤일 수 있어 다음 기준일부터
        if not index:
            continue
        key = filed[index - 1]
        if key != at:
            at, known = key, facts_as_of(gaap, key)
            data = v9.fundamentals({"facts": {"us-gaap": known}}, date.fromisoformat(key))
            if data:
                ends = set(v9.annual_values(known, v9.FLOWS["net_income"])) | set(
                    v9.annual_values(v9.fill_operating_income(known), v9.FLOWS["operating_income"]))
                passed = bool(v9.long_assessment(data["years"], industry_code="", debt_ratio=data["debt_ratio"],
                                                 parent_share=data["parent_share"], market_cap=None)["장기 통과"]
                              and not v9.trend(data["years"])[0])
                states[key] = {"data": data, "end": max(ends), "passed": passed}
        state = states.get(key)
        if state and (date.fromisoformat(day) - date.fromisoformat(state["end"])).days <= v9.STALE_ANNUAL_DAYS:
            months[day] = key
    if not months:
        return None
    return {"name": facts.get("entityName", ""), "states": states, "months": months, "shares": share_entries(body)}


_ARCHIVE = None


def _read(job: tuple) -> tuple[int, dict | None]:
    global _ARCHIVE
    path, name, days = job
    _ARCHIVE = _ARCHIVE or zipfile.ZipFile(path)
    return int(name[3:13]), company_history(json.loads(_ARCHIVE.read(name)), days)


def histories(days: list[str], log=print) -> dict[int, dict]:
    archive_path = v9._finance_dir() / "companyfacts.zip"
    cache = OUT / "재무이력.pkl"
    stamp = (archive_path.stat().st_mtime_ns, days, sorted(TAGS), v9.CACHE_VERSION)
    if cache.exists():
        saved = pickle.loads(cache.read_bytes())
        if saved["stamp"] == stamp:
            return saved["companies"]
    with zipfile.ZipFile(archive_path) as archive:
        names = [n for n in archive.namelist() if re.fullmatch(r"CIK\d{10}\.json", n)]
    found = {}
    with ProcessPoolExecutor(6) as pool:
        for number, (cik, history) in enumerate(pool.map(_read, [(archive_path, n, days) for n in names], chunksize=20), 1):
            if history:
                found[cik] = history
            if number % 2000 == 0:
                log(f"재무 {number:,}/{len(names):,} (7년 이상 {len(found):,})")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(pickle.dumps({"stamp": stamp, "companies": found}))
    return found


# ---- 가격 -----------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _rates() -> pd.Series:
    return pd.read_csv(RATES, index_col="월", encoding="utf-8-sig")["원달러"]


def rate_at(day: str) -> float:
    """그달의 원/달러. 표보다 뒤면 마지막 값."""
    known = _rates().loc[:day[:7]]
    if known.empty:
        raise ValueError(f"{day}의 환율이 없습니다.")
    return float(known.iloc[-1])


@lru_cache(maxsize=1)
def _fixes() -> dict[str, list[dict]]:
    table = pd.read_csv(FIXES, dtype={"날짜": str}, encoding="utf-8-sig", keep_default_na=False)
    return {name: rows.to_dict("records") for name, rows in table.groupby("종목")}


def fix_prices(name: str, frame: pd.DataFrame, fixes: dict | None = None) -> tuple[pd.Series, pd.Series]:
    """(고친 종가, 주식수 비교에 쓸 종가). frame은 날짜순.

    보정표의 한 줄은 '그 날짜 전의 종가에 배수를 곱한다'. 원자료의 그날 등락이 표의 관측비율과 다르면(자료
    제공처가 나중에 고친 경우) 적용하지 않는다. 회사 분할('분사')은 주식수가 그대로라 둘째 값을 바꾸지 않는다.
    """
    close = frame["clos"].astype(float)
    shares = close.copy()
    days, raw = frame["xymd"], close.copy()
    for fix in (_fixes() if fixes is None else fixes).get(name, []):
        if fix["종류"] == RELISTED:
            continue
        earlier = days < fix["날짜"]
        before, on = raw[earlier], raw[days == fix["날짜"]]
        if before.empty or on.empty or abs(math.log(on.iloc[0] / before.iloc[-1] / float(fix["관측비율"]))) > 0.05:
            continue
        close[earlier] *= float(fix["배수"])
        if fix["종류"] != "분사":
            shares[earlier] *= float(fix["배수"])
    return close, shares


def same_stock(name: str, frame: pd.DataFrame, fixes: dict | None = None) -> pd.DataFrame:
    """지금 주식의 일봉만. 오래 끊긴 거래 앞과, 쉬지 않고 새 주식으로 바뀐 날('재상장') 앞을 버린다. frame은 날짜순."""
    traded = frame.loc[frame["tvol"] > 0, "xymd"]
    gaps = traded[pd.to_datetime(traded, format="%Y%m%d").diff().dt.days > GAP_DAYS]
    starts = [*gaps, *(fix["날짜"] for fix in (_fixes() if fixes is None else fixes).get(name, [])
                       if fix["종류"] == RELISTED)]
    return frame[frame["xymd"] >= max(starts)] if starts else frame


def load_prices(path: Path) -> pd.DataFrame | None:
    """수정종가(adj), 거래대금(달러), 그날의 실제가/수정가 비율(ratio = 평균 체결가 ÷ 수정종가).

    share_ratio는 주식수를 맞출 때 쓰는 같은 비율(회사 분할 보정은 뺀 것).
    """
    frame = pd.read_csv(path, dtype={"xymd": str})
    name = path.name.removesuffix(".csv.gz")
    frame = same_stock(name, frame[(frame["clos"] > 0)].sort_values("xymd"))
    if frame.empty:
        return None
    frame.index = pd.to_datetime(frame["xymd"], format="%Y%m%d")
    close, shares = fix_prices(name, frame)
    traded = frame["tamt"] / frame["tvol"].where(frame["tvol"] > 0)

    def smooth(ratio: pd.Series) -> pd.Series:
        return ratio.where(ratio > 0).rolling(5, min_periods=1).median().ffill().bfill()

    return pd.DataFrame({"adj": close, "amount": frame["tamt"], "ratio": smooth(traded / close),
                         "share_ratio": smooth(traded / shares)})


def split_factor(filed_ratio: float, now_ratio: float) -> float:
    """공시 뒤 주식 분할·병합이 있었으면 주식수에 곱할 값(없으면 1)."""
    if not (filed_ratio > 0 and now_ratio > 0):
        return 1.0
    factor = filed_ratio / now_ratio
    return factor if abs(math.log(factor)) > SPLIT else 1.0


def share_change(shares: tuple[list, list], prices: pd.DataFrame, filed: str, day: str) -> float:
    """`filed`에 공시된 주식수를 `day` 주식수로 바꿀 값.

    가격 비율은 회사 분할·특별배당에도 바뀐다(이베이 2015-07은 2.4배). 그래서 `day` 뒤 첫 공시의 주식수가
    실제로 그만큼 바뀐 쪽에 가까울 때만 주식 분할로 본다(분할이 있었는지 가리는 데만 쓴다). 뒤 공시가 없으면 가격 비율을 따른다.
    """
    factor = split_factor(prices["share_ratio"].asof(pd.Timestamp(filed)), prices["share_ratio"].asof(pd.Timestamp(day)))
    if factor == 1.0:
        return factor
    for rows in shares:
        before = [r for r in rows if r[0] <= filed]
        after = [r for r in rows if r[0] > day and r[1] > filed]
        if before and after:
            growth = min(after)[2] / max(before, key=lambda r: (r[1], r[0]))[2]
            return factor if abs(math.log(growth / factor)) < abs(math.log(growth)) else 1.0
    return factor


def eps_at(data: dict, shares: float, factor: float) -> float | None:
    """오늘 목록처럼 공시 EPS를 쓴다(공시 뒤 분할은 factor로 맞춘다).

    순이익÷주식수와 1.5배 넘게 다르면 분할 전후 분기가 섞였거나 주식 종류가 나뉜 것이라 버린다.
    """
    if not (data["eps"] and data["eps"] > 0 and data["income"] and data["income"] > 0):
        return None
    eps = data["eps"] / factor
    return eps if 1 / 1.5 < eps / (data["income"] / shares) < 1.5 else None


def _latest(rows: list, day: str) -> tuple | None:
    known = rows[:bisect_left(rows, (day,))]
    return max(known, key=lambda r: (r[1], r[0])) if known else None


def shares_at(shares: tuple[list, list], prices: pd.DataFrame, day: str) -> float | None:
    """그날의 발행주식수. 표지 값이 없거나 가중평균과 3배 넘게 다르면 가중평균, 둘 다 없으면 None."""
    values = []
    for rows in shares:
        found = _latest(rows, day)
        if not found or (date.fromisoformat(day) - date.fromisoformat(found[1])).days > v9.STALE_ANNUAL_DAYS:
            values.append(None)
            continue
        values.append(found[2] * share_change(shares, prices, found[0], day))
    cover, weighted = values
    if cover and weighted and not 1 / 3 < cover / weighted < 3:
        return None  # 단위 오류나 주식 종류가 나뉜 회사 — 어느 쪽이 맞는지 알 수 없다
    return cover or weighted


def quote_at(prices: pd.DataFrame, shares: tuple[list, list], day: str) -> dict | None:
    at = prices.loc[:pd.Timestamp(day)].tail(20)
    if at.empty or (pd.Timestamp(day) - at.index[-1]).days > v9.STALE_PRICE_DAYS:
        return None
    count = shares_at(shares, prices, day)
    if not count:
        return None
    last = at.iloc[-1]
    return {"price": float(last["adj"] * last["ratio"]), "adj": float(last["adj"]), "shares": count, "rate": rate_at(day),
            "trading_value": statistics.fmean(at["amount"]) * rate_at(day)}


# ---- 추천과 성적 ----------------------------------------------------------------------------------

def company_listing(ciks: list[int], log=print) -> dict[int, tuple[list[dict], str]]:
    """CIK → (지금 거래되는 미국 주식들, SIC). 해외 법인은 뺀다."""
    us = overseas.overseas_dir() / "us"
    listing = {v9._key(r["symbol"]): r for r in pd.read_csv(
        us / "종목목록.csv", dtype=str, encoding="utf-8-sig", keep_default_na=False).to_dict("records")}
    cache_path = v9._finance_dir() / "회사정보.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    out, gone, foreign, failed = {}, 0, 0, 0
    try:
        for number, cik in enumerate(ciks, 1):
            try:
                info = v9.company_info(cik, cache)
            except Exception as exc:
                failed += 1
                log(f"회사 정보 실패 CIK {cik}: {exc}")
                continue
            stocks = v9.listed_stocks(info["tickers"], listing)
            if v9.is_foreign(info):
                foreign += 1
            elif not stocks:
                gone += 1
            else:
                out[cik] = (stocks, info["sic"])
            if number % 500 == 0:
                log(f"회사 정보 {number:,}/{len(ciks):,}")
                cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    finally:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    log(f"회사 {len(ciks):,}개: 상장 {len(out):,}, 지금 거래 없음 {gone:,}, 해외 {foreign:,}, 실패 {failed}")
    return out


def monthly_picks(companies: dict, listing: dict, days: list[str], log=print):
    """(v9 통과 종목표, 같은 시총·거래대금·재무 연수 조건만 둔 비교군, 종목별 수정종가)."""
    folder = overseas.overseas_dir() / "us"
    passed, wide, closes = {d: [] for d in days}, [], {}
    mismatched = {}
    for number, (cik, (stocks, sic)) in enumerate(listing.items(), 1):
        frames = []
        for stock in stocks:
            path = overseas.price_path(folder, stock["exchange"], stock["symbol"])
            prices = load_prices(path) if path.exists() else None
            if prices is not None:
                frames.append((prices["amount"].tail(250).mean(), stock, prices))
        if not frames:
            continue
        _, stock, prices = max(frames, key=lambda item: item[0])  # 주식 종류가 여럿이면 거래가 많은 것
        history, code = companies[cik], stock["symbol"]
        financial = v9.industry_group(sic)[0]
        closes[code] = [(d.strftime("%Y-%m-%d"), float(v)) for d, v in prices["adj"].items()]
        for day, key in history["months"].items():
            state = history["states"][key]
            quote = quote_at(prices, history["shares"], day)
            if not quote or financial or quote["price"] * quote["shares"] * quote["rate"] < 1e11 \
                    or quote["trading_value"] < v9.MIN_TRADING_VALUE:
                continue
            wide.append({"기준일": day, "종목코드": code, "종목명": code, "시장": "KOSPI",
                         "기준가(원)": quote["adj"], "목표주가(원)": float("nan")})
            data = state["data"]
            factor = share_change(history["shares"], prices, key, day)
            eps = eps_at(data, quote["shares"], factor) if state["passed"] else None
            if not eps:
                continue
            if not v9.same_company(stock["english"], history["name"]):
                mismatched[code] = f"SEC {history['name']} / 한국투자 {stock['english']}"
                continue
            row = v9.appraise({**data, "eps": eps}, quote, sic)
            if row:
                passed[day].append({"국가": "미국", "종목명": code, "종목코드": code, **row, "수정종가": quote["adj"]})
        if number % 500 == 0:
            log(f"추천 계산 {number:,}/{len(listing):,}")
    for code, names in mismatched.items():
        log(f"회사명 불일치로 제외 {code}: {names}")
    ranked = []
    for day, rows in passed.items():
        if not rows:
            continue
        table = v9.combine(None, pd.DataFrame(rows))
        scale = table["수정종가"] / table["현재종가(원)"]  # 원화 가격선 → 수정주가 선
        ranked.append(pd.DataFrame({
            "기준일": day, "순위": table["순위"], "종목코드": table["종목코드"], "종목명": table["종목명"], "시장": "KOSPI",
            "기준가(원)": table["수정종가"], "목표주가(원)": table["목표주가(원)"] * scale,
            "매도1": table["1차 매도가(원)"] * scale, "매도2": table["2차 매도가(원)"] * scale,
            "PER(배)": table["PER(배)"], "ROE(%)": table["ROE(%)"]}))
    return pd.concat(ranked, ignore_index=True), pd.DataFrame(wide), closes


def spy_prices() -> pd.Series:
    path = overseas.price_path(overseas.overseas_dir() / "us", "AMS", "SPY")
    if not path.exists():
        keys, pace = kis.load_keys(), overseas._Pace(8)
        overseas.save_prices(path, overseas.history(lambda base: overseas.daily_prices("AMS", "SPY", base, keys, pace)))
    return load_prices(path)["adj"]


def score(picks: pd.DataFrame, spy: pd.Series, price_cache: dict, sell: bool = True) -> list[dict]:
    """구간마다: 매달 같은 금액으로 사서 (sell이면) 선에서 절반씩 판 누적·최대 낙폭, 같은 날 SPY."""
    indexes = {"코스피": spy, "코스닥": spy}
    rows = []
    for name, (first, last) in PERIODS.items():
        part = picks[(picks["기준일"] >= first) & (picks["기준일"] <= last)].reset_index(drop=True)
        if part.empty:
            continue
        bs.FIRST, bs.LAST = first, spy.index[-1].strftime("%Y-%m-%d")
        lines = [(0.5, {(r.기준일, r.종목코드): getattr(r, column) for r in part.itertuples()
                        if pd.notna(getattr(r, column))}) for column in ("매도1", "매도2")] if sell else [(1.0, {})]
        result = bs.portfolio(part, indexes, price_cache, LINE_SELL, weighted_lines=lines)
        mine, market = result["포트폴리오"], result["시장"]
        rows.append({"구간": name, "누적%": mine["누적 수익%(지금까지)"], "최대 낙폭%": mine["최대 낙폭%(지금까지)"],
                     "SPY 누적%": market["누적 수익%(지금까지)"], "SPY 낙폭%": market["최대 낙폭%(지금까지)"],
                     "매수한 달": int(part["기준일"].nunique()), "추천 건수": len(part)})
    return rows


def main() -> None:
    log = lambda text: print(text, flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    spy = spy_prices()
    calendar = spy.index.to_series()
    ends = calendar.groupby(calendar.dt.strftime("%Y-%m")).max()
    days = [d.strftime("%Y-%m-%d") for month, d in ends.items() if FIRST_MONTH <= month <= LAST_MONTH]
    companies = histories(days, log)
    listing = company_listing(sorted(companies), log)
    passed, wide, closes = monthly_picks(companies, listing, days, log)
    price_cache = {code: (rows, []) for code, rows in closes.items()}
    passed.to_csv(OUT / "통과종목.csv", index=False, encoding="utf-8-sig")
    groups = {"v9 상위 10": (passed[passed["순위"] <= v4.MAX_PICKS], True),
              "v9 통과 전체": (passed, True),
              "비교군(재무·감정 조건 없이 전부, 계속 보유)": (wide, False)}
    table = []
    for name, (picks, sell) in groups.items():
        log(f"채점: {name}")
        table += [{"묶음": name, **row} for row in score(picks, spy, price_cache, sell)]
    result = pd.DataFrame(table)
    result.to_csv(OUT / "성적.csv", index=False, encoding="utf-8-sig")
    per_month = passed.groupby("기준일").size().reindex(days, fill_value=0)
    log(result.to_string(index=False))
    log("연도별 평균 통과 수: " + str(per_month.groupby(per_month.index.str[:4]).mean().round(1).to_dict()))


if __name__ == "__main__":
    main()
