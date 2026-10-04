"""Investor flows (외국인·기관합계·개인 net buying) from the 한국투자증권 Open API (KIS Developers).

Read-only: this module only asks for an access token and calls quotation (시세) endpoints; there is
no order or account endpoint here. The app key and secret come from the user's own KIS Developers
application and are kept encrypted to this Windows account, like the OpenDART key.

종목별 투자자매매동향(일별) gives the 30 trading days up to any date asked for — back to 2018 at
least (checked 2026-09-26) — so a period is filled by walking back 30 days at a time. The days are
stored under 자료/한국투자_일별 and never fetched again; from the store the three files the analysis
already reads (외국인·기관·개인.xlsx, KRX layout) are written for any period it covers. Besides the
three investor groups the rows keep 연기금·투신·금융투자 and the day's open·high·low·close·volume.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import threading
import time
import urllib.error
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

from .opendart import _dpapi_transform

BASE_URL = "https://openapi.koreainvestment.com:9443"  # 실전 (the 모의투자 host has no full quotation data)
DAILY_PATH = "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily"
DAILY_TR = "FHPTJ04160001"  # 종목별 투자자매매동향(일별): 30 trading days up to FID_INPUT_DATE_1
# 거래대금 fields are in 백만원 (삼성전자 2022-06-15 외국인 −262,690 = −2,627억).
AMOUNT_UNIT = 1_000_000
PER_SECOND = 15  # the real-account limit is 20 calls a second; stay under it
FIELDS = {  # KRX file name → field prefix in the API rows
    "외국인": "frgn",
    "기관": "orgn",
    "개인": "prsn",
}
KEEP = [
    "stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol", "acml_tr_pbmn",
    *(f"{who}_{kind}" for who in FIELDS.values() for kind in (
        "ntby_qty", "ntby_tr_pbmn", "seln_vol", "shnu_vol", "seln_tr_pbmn", "shnu_tr_pbmn")),
    # 기관 detail, kept for later study: 연기금, 투신, 금융투자, 보험, 사모, 은행, 기타법인
    "fund_ntby_tr_pbmn", "ivtr_ntby_tr_pbmn", "scrt_ntby_tr_pbmn", "insu_ntby_tr_pbmn",
    "pe_fund_ntby_tr_pbmn", "bank_ntby_tr_pbmn", "etc_corp_ntby_tr_pbmn",
]
# Keys and the token are kept apart from results and data (2026-09-26, user request).
ROOT = Path("설정") / "kis"
KEY_PATH = ROOT / "app_key.dpapi"
TOKEN_PATH = ROOT / "token.dpapi"
# Raw data lives under 자료/ (2026-09-26, user request).
from smartmoney.paths import data_dir

DATA = data_dir()
DAILY_DIR = DATA / "한국투자_일별"


def save_keys(app_key: str, app_secret: str, path: Path = KEY_PATH) -> None:
    if not app_key.strip() or not app_secret.strip():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dpapi_transform(f"{app_key.strip()}\n{app_secret.strip()}".encode("utf-8"), protect=True))


def load_keys(path: Path = KEY_PATH) -> tuple[str, str]:
    if not path.exists():
        return "", ""
    key, _, secret = _dpapi_transform(path.read_bytes(), protect=False).decode("utf-8").partition("\n")
    return key, secret


def _call(method: str, path: str, *, headers: dict, params: dict | None = None, body: dict | None = None) -> dict:
    url = BASE_URL + path + (f"?{urlencode(params)}" if params else "")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(url, data=data, method=method, headers={"Content-Type": "application/json; charset=utf-8", **headers})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # The body names the problem (wrong key, limit reached) and never echoes the secret.
        try:
            detail = json.loads(exc.read().decode("utf-8"))
            message = detail.get("msg1") or detail.get("error_description") or ""
        except Exception:
            message = ""
        raise RuntimeError(f"한국투자 API HTTP {exc.code} {message}".strip()) from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("한국투자 API 연결 오류 또는 응답 시간 초과") from None


def access_token(app_key: str, app_secret: str) -> str:
    """A cached token while it is valid (they last a day, and KIS limits how often one is issued)."""
    if TOKEN_PATH.exists():
        try:
            saved = json.loads(_dpapi_transform(TOKEN_PATH.read_bytes(), protect=False).decode("utf-8"))
            if saved.get("key") == app_key[:6] and datetime.fromisoformat(saved["expires"]) > datetime.now() + timedelta(minutes=10):
                return saved["token"]
        except Exception:
            pass
    reply = _call("POST", "/oauth2/tokenP", headers={}, body={
        "grant_type": "client_credentials", "appkey": app_key, "appsecret": app_secret,
    })
    token = reply.get("access_token")
    if not token:
        raise RuntimeError("한국투자 접근 토큰을 받지 못했습니다: " + str(reply.get("error_description") or reply.get("msg1") or ""))
    expires = datetime.now() + timedelta(seconds=int(reply.get("expires_in") or 86400))
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_bytes(_dpapi_transform(json.dumps(
        {"key": app_key[:6], "token": token, "expires": expires.isoformat()}
    ).encode("utf-8"), protect=True))
    return token


class _Pace:
    """At most PER_SECOND calls in any second, shared by the worker threads."""

    def __init__(self) -> None:
        self.lock, self.times = threading.Lock(), []

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.times = [t for t in self.times if now - t < 1]
            if len(self.times) >= PER_SECOND:
                time.sleep(1 - (now - self.times[0]))
            self.times.append(time.monotonic())


def investor_days(code: str, until: str, app_key: str, app_secret: str, token: str) -> pd.DataFrame:
    """The 30 trading days up to `until` (YYYYMMDD) for one stock, oldest first."""
    for attempt in range(6):
        try:
            reply = _call("GET", DAILY_PATH, headers={
                "authorization": f"Bearer {token}", "appkey": app_key, "appsecret": app_secret,
                "tr_id": DAILY_TR, "custtype": "P",
            }, params={
                "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": until,
                "FID_ORG_ADJ_PRC": "", "FID_ETC_CLS_CODE": "",
            })
            break
        except RuntimeError as exc:
            # Another run (or the window) sharing the key can push past the per-second limit.
            if "초당" not in str(exc) or attempt == 5:
                raise
            time.sleep(1 + attempt)
    if str(reply.get("rt_cd")) != "0":
        raise RuntimeError(f"{reply.get('msg_cd', '')} {reply.get('msg1', '')}".strip())
    frame = pd.DataFrame(reply.get("output2") or [])
    if frame.empty or "stck_bsop_date" not in frame:
        return pd.DataFrame(columns=["date"])
    frame = frame.rename(columns={"stck_bsop_date": "date"})
    frame = frame[["date", *(c for c in KEEP if c in frame)]]
    frame = frame.loc[frame["date"].astype(str).str.len() == 8]
    # Today's row is still moving during market hours; only finished days are stored.
    frame = frame.loc[frame["date"].astype(str) < datetime.now().strftime("%Y%m%d")]
    for column in frame.columns[1:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.sort_values("date")


def _valid(frame: pd.DataFrame) -> pd.DataFrame:
    """Only rows whose date is a real YYYYMMDD (a line torn by two writers is dropped; its day is
    simply missing and fetched again next time)."""
    dates = frame["date"].astype(str)
    return frame.loc[dates.str.fullmatch(r"(19|20)\d{6}")]


_read_cache: dict[str, tuple[int, int, pd.DataFrame]] = {}
_read_lock = threading.Lock()


def _read(path: Path) -> pd.DataFrame:
    """One stock's stored days. Kept in memory by file size and time, so the several checks of one
    run (missing days, coverage, KRX files) read each file once (2026-09-27: 111 of 254 seconds)."""
    try:
        stat = path.stat()
    except OSError:
        return pd.DataFrame(columns=["date"])
    key = str(path)
    with _read_lock:
        hit = _read_cache.get(key)
    if hit and hit[0] == stat.st_mtime_ns and hit[1] == stat.st_size:
        return hit[2].copy()  # 사본 — 호출한 쪽이 고쳐도 기억해 둔 표는 그대로
    try:
        frame = _valid(pd.read_csv(path, dtype={"date": str}))
    except (OSError, ValueError, pd.errors.ParserError):
        return pd.DataFrame(columns=["date"])
    with _read_lock:
        _read_cache[key] = (stat.st_mtime_ns, stat.st_size, frame)
    return frame.copy()


def _merge(code: str, days: pd.DataFrame) -> None:
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    path = DAILY_DIR / f"{code}.csv"
    if path.exists():
        days = pd.concat([_read(path), days.astype({"date": str})])
    # Written to a side file and swapped in whole, so a stopped or overlapping run never leaves
    # half a file behind (2026-09-26: nine files had a torn last line from two runs at once).
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    _valid(days).drop_duplicates("date", keep="last").sort_values("date").to_csv(temp, index=False)
    os.replace(temp, path)


def _stored_dates(code: str) -> pd.Series:
    path = DAILY_DIR / f"{code}.csv"
    if not path.exists():
        return pd.Series(dtype=str)
    return _read(path)["date"]


def _day_before(day: str) -> str:
    return (datetime.strptime(day, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")


FLOORS_PATH = DATA / "한국투자_첫거래일.json"  # stock → first day the API has (listed later), so it is not asked again
_floors_lock = threading.Lock()


def _floors() -> dict[str, str]:
    try:
        return json.loads(FLOORS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _set_floor(code: str, day: str) -> None:
    with _floors_lock:
        floors = _floors()
        floors[code] = max(day, floors.get(code, ""))
        FLOORS_PATH.parent.mkdir(parents=True, exist_ok=True)
        FLOORS_PATH.write_text(json.dumps(floors, ensure_ascii=False), encoding="utf-8")


def trading_days(start: str, end: str) -> list[str]:
    """Market days in start~end (YYYYMMDD), from 삼성전자's daily price history."""
    from .price import BASE_URL as PRICE_URL, _get_json

    history = _get_json(f"{PRICE_URL}/s/005930_history.json")
    at = history["columns"].index("date")
    days = sorted({str(row[at]).replace("-", "")[:8] for row in history["rows"]})
    return [day for day in days if start <= day <= end]


def missing_days(code: str, needed: list[str], floors: dict[str, str] | None = None) -> list[str]:
    stored = set(_stored_dates(code))
    floor = (floors if floors is not None else _floors()).get(code, "")
    return [day for day in needed if day not in stored and day >= floor]


def fill(code: str, needed: list[str], app_key: str, app_secret: str, token: str, pace) -> int:
    """Fetch only the market days of `needed` the store lacks, 30 trading days a call from the
    latest missing one back — a gap in the middle is found too, and nothing outside is fetched.

    Days a call covered but did not return (a trading halt, or before listing) count as settled,
    so a stock never loops; before-listing is remembered so it is not asked again next time.
    """
    missing = missing_days(code, needed)
    calls = 0
    while missing:
        until = missing[-1]
        pace.wait()
        days = investor_days(code, until, app_key, app_secret, token)
        calls += 1
        if days.empty:
            _set_floor(code, _next_day(until))
            missing = [day for day in missing if day > until]
            continue
        _merge(code, days)
        first = days["date"].min()
        if len(days) < 30 and first > missing[0]:
            _set_floor(code, first)  # the API has nothing earlier: listed on or after `first`
        missing = [day for day in missing if day < first and day not in set(days["date"])]
        if len(days) < 30:
            missing = []
    return calls


def _next_day(day: str) -> str:
    return (datetime.strptime(day, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")


def collect(
    stocks: list[tuple[str, str]], app_key: str, app_secret: str, start: date, end: date, progress=None,
) -> list[dict]:
    """Bring the store up to start~end for every stock; what is already stored is not fetched again.
    Returns the failures."""
    needed = trading_days(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
    floors = _floors()
    stocks = [(code, name) for code, name in stocks if missing_days(code, needed, floors)]
    if not stocks:
        return []
    token = access_token(app_key, app_secret)
    pace, errors = _Pace(), []
    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = {
            executor.submit(fill, code, needed, app_key, app_secret, token, pace): (code, name)
            for code, name in stocks
        }
        for done, future in enumerate(as_completed(jobs), 1):
            code, name = jobs[future]
            try:
                future.result()
            except Exception as exc:
                errors.append({"종목코드": code, "종목명": name, "오류": str(exc)})
            if progress:
                progress(done, len(jobs), name)
    return errors


def coverage() -> tuple[str | None, str | None]:
    """First and last stored day over all stocks (the last day of the widest-reaching stock)."""
    firsts, lasts = [], []
    for path in DAILY_DIR.glob("*.csv"):
        dates = _read(path)["date"]
        if len(dates):
            firsts.append(dates.min()); lasts.append(dates.max())
    if not firsts:
        return None, None
    firsts.sort()
    return firsts[len(firsts) // 2], max(lasts)


COVERED_SHARE = 0.95  # use the API files only when this share of stocks holds every day of the period
MISSING_ALLOWED = 2  # days a stock may lack inside the period (a trading halt) and still count as full


def covers(stocks: list[tuple[str, str]], start: date, end: date) -> tuple[bool, str]:
    """Whether nearly every stock holds every market day of start~end (checked day by day against
    the calendar, so a gap in the middle counts), and a line saying how far the store goes."""
    needed = trading_days(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
    floors = _floors()
    full = total = 0
    for code, _ in stocks:
        if not (DAILY_DIR / f"{code}.csv").exists():
            continue
        total += 1
        full += len(missing_days(code, needed, floors)) <= MISSING_ALLOWED
    first, last = coverage()
    share = full / total if total else 0.0
    return share >= COVERED_SHARE, f"한국투자 일별 수급 {first}~{last} 저장, 시작일~기준일 거래일을 다 가진 종목 {share:.0%}"


def write_krx_files(stocks: list[tuple[str, str]], start: date, end: date, folder: Path) -> dict:
    """Sum the stored days in start~end into 외국인·기관·개인.xlsx in the KRX layout.

    Days stored from the older endpoint (net figures only) count 0 in the 매수·매도 columns; the
    analysis reads the net amount only.
    """
    first, last = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    totals = {category: [] for category in FIELDS}
    short = 0
    for code, name in stocks:
        path = DAILY_DIR / f"{code}.csv"
        if not path.exists():
            continue
        days = _read(path)
        if days["date"].min() > first:
            short += 1  # the store does not reach back to the start for this stock
        window = days.loc[(days["date"] >= first) & (days["date"] <= last)]
        if window.empty:
            continue
        def total(column: str, unit: float = 1) -> float:
            return window[column].sum() * unit if column in window else 0

        for category, who in FIELDS.items():
            totals[category].append({
                "종목코드": code, "종목명": name,
                "거래량_매도": total(f"{who}_seln_vol"), "거래량_매수": total(f"{who}_shnu_vol"),
                "거래량_순매수": total(f"{who}_ntby_qty"),
                "거래대금_매도": total(f"{who}_seln_tr_pbmn", AMOUNT_UNIT),
                "거래대금_매수": total(f"{who}_shnu_tr_pbmn", AMOUNT_UNIT),
                "거래대금_순매수": total(f"{who}_ntby_tr_pbmn", AMOUNT_UNIT),
            })
    folder.mkdir(parents=True, exist_ok=True)
    for category, rows in totals.items():
        pd.DataFrame(rows).to_excel(folder / f"{category}.xlsx", index=False)
    return {"종목수": len(totals["외국인"]), "시작일 못 미친 종목": short, "폴더": str(folder)}


FIRST_YEAR = 2018  # the API has days back to at least 2018 (checked 2026-09-26)


def backfill(stocks: list[tuple[str, str]], last_day: date, years: int = 1, progress=None, log=print) -> None:
    """Fill the store a year at a time, newest year first (user request 2026-09-26); a year the store
    already holds is skipped. Stops at the first error that is not the per-second limit, so an
    unusual reply is looked at before going on. Today's listed stocks only."""
    key, secret = load_keys()
    if not key:
        raise RuntimeError("한국투자 키가 저장돼 있지 않습니다 — 설정에서 넣어 주세요.")
    done = 0
    for year in range(last_day.year, FIRST_YEAR - 1, -1):
        if done >= years:
            break
        start, end = date(year, 1, 1), min(date(year, 12, 31), last_day)
        if covers(stocks, start, end)[0]:
            log(f"{year}년: 이미 있음")
            continue
        log(f"{year}년 받는 중 ({len(stocks):,}종목)...")
        errors = collect(stocks, key, secret, start, end, progress)
        _, line = covers(stocks, start, end)
        log(f"{year}년: {line}, 실패 {len(errors)}건")
        odd = [e for e in errors if "초당" not in e["오류"]]
        if odd:
            raise RuntimeError(f"{year}년 받는 중 처음 보는 오류가 있어 멈춤: {odd[:3]}")
        done += 1
