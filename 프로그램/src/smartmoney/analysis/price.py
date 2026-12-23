"""Price and market-cap scoring ported from the existing HTML scanner."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from fractions import Fraction
from functools import lru_cache
import gzip
import json
import math
from pathlib import Path
import shutil
import threading
import time
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd


BASE_URL = "https://aikstockdata.com/data/public"
SOURCE_NAME = "한국주식데이터 (aikstockdata.com)"
SOURCE_CITATION = "자료: 한국주식데이터(aikstockdata.com) — 원천: 금융감독원 DART · 금융위원회 공공데이터포털"
MAX_WORKERS = 10
# Prices change once a day, so a file fetched earlier today is reused — within one run (the price
# analysis and the performance record ask for many of the same stocks) and across runs made the
# same day (user request 2026-09-26: a run spent 80 of its 87 seconds downloading prices).
from smartmoney.paths import data_dir

PRICE_CACHE = data_dir() / "가격캐시"
PRICE_CACHE_HOURS = 6  # a morning download is not reused after the evening update
_memory: dict[str, dict] = {}
_lock = threading.Lock()


def _download(url: str) -> dict:
    request = Request(url, headers={"User-Agent": "SmartMoneyLocalAnalyzer/1.0"})
    with urlopen(request, timeout=25) as response:
        return json.load(response)


def _get_json(url: str) -> dict:
    with _lock:
        if url in _memory:
            return _memory[url]
    folder = PRICE_CACHE / date.today().strftime("%Y%m%d")
    path = folder / (url.rsplit("/", 1)[-1] + ".gz")
    data = None
    try:
        if path.exists() and time.time() - path.stat().st_mtime < PRICE_CACHE_HOURS * 3600:
            data = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    except (OSError, ValueError):
        data = None
    if data is None:
        data = _download(url)
        try:
            if not folder.exists():
                folder.mkdir(parents=True, exist_ok=True)
                for old in PRICE_CACHE.iterdir():  # yesterday's prices are never used again
                    if old.is_dir() and old != folder:
                        shutil.rmtree(old, ignore_errors=True)
            path.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8")))
        except OSError:
            pass
    with _lock:
        _memory[url] = data
    return data


def _subtract_months(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 - months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    last_day = (next_month - date.resolution).day
    return date(year, month, min(day.day, last_day))


# Every price row carries a date string and the same few thousand strings repeat across stocks;
# parsing them once each took most of a run (2026-09-26 profiling), so the result is remembered.
@lru_cache(maxsize=None)
def _parse_text_day(text: str) -> date:
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    return datetime.fromisoformat(text).date()


def _parse_day(value: object) -> date:
    return _parse_text_day(str(value))


class Break(date):
    """분할·병합일. ratio = 그날 가격이 몇 배가 됐는지(3분할이면 1/3). 모르면 None."""

    ratio: float | None = None


def _break_ratio(entry: object) -> float | None:
    if not isinstance(entry, dict):
        return None
    try:  # "simple"("1/3")은 자료 제공처가 관측 가격비를 어림한 분수(첫날 등락이 섞일 수 있음), 없으면 가격비
        ratio = float(Fraction(str(entry["simple"])) if entry.get("simple") else entry["price_ratio"])
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    return ratio if ratio > 0 else None


def break_days(history: dict) -> list[Break]:
    """Split/merger days from a history file; each entry is {"date": "YYYYMMDD", ...}."""
    found = []
    for entry in history.get("breaks") or []:
        day = _parse_day(entry.get("date") if isinstance(entry, dict) else entry)
        item = Break(day.year, day.month, day.day)
        item.ratio = _break_ratio(entry)
        found.append(item)
    return found


def share_factor(breaks: list[Break], day: date) -> float | None:
    """day 뒤 분할·병합의 가격 비율을 곱한 값(없으면 1). 오늘 주식수에 곱하면 그날 주식수. 비율을 모르면 None."""
    ratios = [item.ratio for item in breaks if item > day]
    return None if None in ratios else math.prod(ratios)


def adjust_splits(days, close, volume, breaks: list[Break]) -> tuple[np.ndarray, np.ndarray]:
    """마지막 날의 주식 기준으로 맞춘 (종가, 거래량). days는 날짜 서수(오름차순). 비율을 모르는 분할은 그대로 둔다."""
    days, close, volume = np.asarray(days), np.array(close, float), np.array(volume, float)
    for item in breaks:
        if item.ratio and len(days) and item.toordinal() <= days[-1]:
            before = days < item.toordinal()
            close[before] *= item.ratio
            volume[before] /= item.ratio
    return close, volume


RECENT_BREAK_DAYS = 60  # 무상증자는 새 주식이 몇 주 뒤 상장돼 오늘 주식수에 아직 없을 수 있다
TREND_DAYS = 120
YEAR_DAYS = 250  # trading days in a year, for the chart catalysts
MARKET_NAMES = {"KOSPI": "코스피", "KOSDAQ": "코스닥", "KONEX": "코넥스"}


def period_label(months: int | None, start: date | None = None) -> str:
    """How the price period is named in columns and the record: 3개월, or a typed start day."""
    return f"{start:%Y%m%d}부터" if start else f"{months}개월"


def change_column(months: int | None, start: date | None = None) -> str:
    return "기간변동률(%)" if start else f"{months}개월변동률(%)"


def _analyze_one(
    name: str, smart_money: float, stock: dict, months: int | None, as_of: date | None = None,
    start: date | None = None,
) -> dict:
    code = str(stock["code"]).zfill(6)
    market_cap = float(stock["market_cap"])
    if market_cap <= 0:
        raise ValueError("시가총액 데이터가 없거나 0 이하입니다.")

    history = _get_json(f"{BASE_URL}/s/{code}_history.json")
    columns = history.get("columns", [])
    rows = history.get("rows", [])
    if not rows or "date" not in columns or "close" not in columns:
        raise ValueError("종가 이력 형식이 올바르지 않습니다.")
    date_index = columns.index("date")
    close_index = columns.index("close")
    rows = sorted(rows, key=lambda row: _parse_day(row[date_index]))

    breaks = break_days(history)
    if as_of is not None:
        # Past-date run: only prices known on 기준일. Share counts before that day are not
        # published, so market cap = that day's close × today's listed shares × the price ratio of
        # every split or merger ("break") since. Left out when the ratio is unknown or too recent.
        later = [day for day in breaks if day > as_of]
        factor = share_factor(breaks, as_of)
        newest = _parse_day(rows[-1][date_index])
        if factor is None or any((newest - day).days < RECENT_BREAK_DAYS for day in later):
            raise ValueError("기준일 이후 액면분할·병합의 비율을 모르거나 아직 최근이라 과거 시가총액을 계산할 수 없습니다.")
        rows = [row for row in rows if _parse_day(row[date_index]) <= as_of]
        if not rows:
            raise ValueError("기준일 이전 종가가 없습니다.")
        shares = float(stock.get("shares") or 0)
        if shares <= 0:
            raise ValueError("상장주식수 자료가 없어 과거 시가총액을 계산할 수 없습니다.")
        market_cap = float(rows[-1][close_index]) * shares * factor

    # The file holds unadjusted closes: a 3-for-1 split inside the window is not a 67% fall.
    volume_index = columns.index("volume") if "volume" in columns else None
    prices, volumes = adjust_splits(
        [_parse_day(row[date_index]).toordinal() for row in rows], [float(row[close_index]) for row in rows],
        [float(row[volume_index] or 0) if volume_index is not None else 0.0 for row in rows], breaks)
    prices, volumes = prices.tolist(), volumes.tolist()

    latest_row = rows[-1]
    latest_day = _parse_day(latest_row[date_index])
    # Half-year trend for the D-X reference list; too short a history counts as not falling.
    recent = prices[-TREND_DAYS:]
    above_trend = len(recent) < TREND_DAYS or recent[-1] >= sum(recent) / TREND_DAYS
    # Chart catalysts for the 고정+촉매 list (2026-09-26): short averages lined up (20 above 60),
    # the one-year move and how far the close sits below its 52-week high. None when too short.
    closes = prices[-YEAR_DAYS:]
    aligned = sum(closes[-20:]) / 20 >= sum(closes[-60:]) / 60 if len(closes) >= 60 else None
    averages = [sum(closes[-n:]) / n for n in (10, 20, 60, 120)] if len(closes) >= 120 else None
    fully_aligned = all(a >= b for a, b in zip(averages, averages[1:])) if averages else None
    # Tradability (rule v3, 2026-09-26): average daily trading value over the last 20 days.
    traded = [p * v for p, v in zip(prices[-20:], volumes[-20:])] if volume_index is not None else []
    year_change = (closes[-1] / closes[0] - 1) * 100 if len(closes) >= YEAR_DAYS and closes[0] > 0 else None
    from_high = (closes[-1] / max(closes) - 1) * 100 if len(closes) >= YEAR_DAYS else None
    # A typed 시작일 (the GUI's 커스텀) replaces the month rule; either way it is the KRX query start.
    target_day = start or _subtract_months(latest_day, months)
    old = next((i for i, row in enumerate(rows) if _parse_day(row[date_index]) >= target_day), None)
    if old is None:
        raise ValueError(f"{period_label(months, start)} 기준 가격이 없습니다.")

    latest_price = float(latest_row[close_index])
    old_row, old_price = rows[old], prices[old]
    if old_price <= 0:
        raise ValueError("기준일 종가가 0 이하입니다.")
    change = (latest_price - old_price) / old_price * 100
    rate = smart_money / market_cap * 100
    # Squared price factor (user decision 2026-09-25): a 20% rise keeps 0.64 of the score and a 20%
    # fall lifts it 1.44×, versus 0.8/1.2 before. Floored at zero so a 100%+ rise cannot flip the sign.
    score = rate * max(100 - change, 0) ** 2 / 100

    return {
        "종목명": name,
        "종목코드": code,
        "시장": stock.get("market", ""),
        "스마트머니우위(원)": smart_money,
        "시가총액(원)": market_cap,
        "투입률(%)": rate,
        "기준일": str(old_row[date_index]),
        "기준일종가(원)": old_price,
        "현재기준일": str(latest_row[date_index]),
        "현재종가(원)": latest_price,
        change_column(months, start): change,
        "수급가격점수": score,
        "120일선 위": above_trend,
        "정배열(20>60일선)": aligned,
        "완전 정배열(10·20·60·120)": fully_aligned,
        "20일 평균 거래대금(원)": sum(traded) / len(traded) if traded else None,
        "1년 변동률(%)": year_change,
        "52주 고가 대비(%)": from_high,
    }


def analyze_prices(
    merged: pd.DataFrame,
    months: int | None,
    progress=None,
    as_of: date | None = None,
    start: date | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, str]]:
    """Score every merged candidate; return valid scores, errors, and metadata.

    With as_of, prices, price change and market cap are all taken as of that past day.
    """
    if start is None and months not in range(1, 13):
        raise ValueError("가격 분석 기간은 1~12개월 중 선택해야 합니다.")

    quotes = _get_json(f"{BASE_URL}/quotes.json")
    quote_items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or quotes
    if not isinstance(quote_items, list):
        raise ValueError("시가총액 데이터 형식이 올바르지 않습니다.")

    by_name: dict[str, dict] = {}
    for item in quote_items:
        name = item.get("종목명") or item.get("name_ko") or item.get("name")
        code = item.get("종목코드") or item.get("code")
        market_cap = item.get("mrktTotAmt") or item.get("market_cap_krw")
        if name and code and market_cap is not None:
            by_name[str(name)] = {
                "code": str(code), "market_cap": market_cap, "shares": item.get("lstgStCnt"),
                "market": MARKET_NAMES.get(str(item.get("mrktCtg") or ""), str(item.get("mrktCtg") or "")),
            }

    # KRX files carry no dates, so the supply period is inferred from the rule the user follows:
    # download exactly the price period, ending on the analysis day. Listed first so it is seen.
    end_day = as_of
    if end_day is None:
        try:
            end_day = _parse_day(quotes.get("as_of_iso") or quotes.get("as_of"))
        except (TypeError, ValueError):
            end_day = None
    if start is not None and end_day:
        supply_period = (
            f"{start:%Y-%m-%d} ~ {end_day:%Y-%m-%d} "
            "(KRX 파일을 화면에 입력한 시작일부터 기준일까지 받았다는 전제. KRX 파일 안에는 날짜가 없음)"
        )
    elif end_day:
        supply_period = (
            f"{_subtract_months(end_day, months):%Y-%m-%d} ~ {end_day:%Y-%m-%d} "
            f"(추정 — 분석 기준일까지 {months}개월로 받았다는 전제. KRX 파일 안에는 날짜가 없음)"
        )
    else:
        supply_period = "확인 불가 (KRX 파일 안에는 날짜가 없음)"
    metadata = {
        "수급 입력 기간": supply_period,
        "시가총액 기준일": str(quotes.get("as_of_iso") or quotes.get("as_of") or "확인 불가"),
        "가격 데이터 기준일": str(quotes.get("as_of_iso") or quotes.get("as_of") or "확인 불가"),
        "데이터 출처": SOURCE_NAME,
        "시세 데이터 URL": f"{BASE_URL}/quotes.json 및 종목별 종가 이력",
        "출처 표시": SOURCE_CITATION,
        "이용 조건": "출처 표시 · 비영리 이용 · 상업적 재배포 금지",
        "가격 분석 기간": period_label(months, start),
        "투자자 구분": (
            "외국인·기관합계(연기금 포함, 사용자 확인 2026-09-25)·개인 3개 파일 — 스마트머니 = 외국인 + 기관합계 + 개인 매도분. "
            "필터: 외국인·기관합계 순매수 > 0, 개인 순매수 < 0 (별도 연기금 파일·조건은 2026-09-25 제거)"
        ),
        "계산식": "스마트머니 투입률 × max(100 − 기간 주가변동률, 0)² ÷ 100 (주가 반영 2배 강화, 2026-09-25)",
        "투입률 계산식": "스마트머니 우위 ÷ 시가총액 × 100",
        "생성 시각": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if as_of is not None:
        metadata.update({
            "시가총액 기준일": f"{as_of:%Y-%m-%d} (과거 시점 분석)",
            "가격 데이터 기준일": f"{as_of:%Y-%m-%d} 이전 종가만 사용",
            "과거 시가총액": (
                "기준일 종가 × 현재 상장주식수 (과거 주식수 자료 없음). 기준일 이후 액면분할·병합은 가격 비율로 맞춤(비율을 모르거나 60일 안이면 제외). "
                "그사이 유상증자·감자가 있었다면 오차가 있음. 이후 상장폐지된 종목은 현재 시세에 없어 빠짐(생존 편향)"
            ),
        })

    targets: list[tuple[str, float, dict | None]] = []
    for _, row in merged.iterrows():
        name = str(row["종목명"]).strip()
        amount = float(row["총합계(스마트머니우위)"])
        targets.append((name, amount, by_name.get(name)))

    scores: list[dict] = []
    errors: list[dict] = []
    jobs = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        for name, amount, stock in targets:
            if stock is None:
                errors.append({"종목명": name, "오류": "시가총액 데이터에서 종목을 찾을 수 없습니다."})
            else:
                jobs[executor.submit(_analyze_one, name, amount, stock, months, as_of, start)] = name

        complete = len(errors)
        total = len(targets)
        if progress and complete:
            progress(complete, total, "시가총액 데이터 매칭")
        for future in as_completed(jobs):
            name = jobs[future]
            complete += 1
            if progress:
                progress(complete, total, name)
            try:
                scores.append(future.result())
            except Exception as exc:
                errors.append({"종목명": name, "오류": str(exc)})

    scores.sort(key=lambda item: item["수급가격점수"], reverse=True)
    return pd.DataFrame(scores), pd.DataFrame(errors, columns=["종목명", "오류"]), metadata
