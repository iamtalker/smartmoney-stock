"""Investor flows (외국인·기관합계·개인 net buying) from the 한국투자증권 Open API (KIS Developers).

Read-only: this module only asks for an access token and calls quotation (시세) endpoints; there is
no order or account endpoint here. The app key and secret come from the user's own KIS Developers
application and are kept encrypted to this Windows account, like the OpenDART key.

The investor endpoint returns roughly the last month of trading days per stock, so each call's
days are stored under output/kis/일별 and merged; a three-month sum needs the store to cover it
(run daily, and the coverage grows). From the store the three files the analysis already reads
(외국인·기관·개인.xlsx, KRX layout) are written for any period the store covers.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import threading
import time
import urllib.error
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

from .opendart import _dpapi_transform

BASE_URL = "https://openapi.koreainvestment.com:9443"  # 실전 (the 모의투자 host has no full quotation data)
INVESTOR_PATH = "/uapi/domestic-stock/v1/quotations/inquire-investor"
INVESTOR_TR = "FHKST01010900"  # 주식현재가 투자자 — daily rows, most recent first
# 거래대금 fields come in 백만원 per the API documentation; to be confirmed against a KRX file on first use.
AMOUNT_UNIT = 1_000_000
PER_SECOND = 15  # the real-account limit is 20 calls a second; stay under it
FIELDS = {  # KRX file name → (net amount field, net quantity field)
    "외국인": ("frgn_ntby_tr_pbmn", "frgn_ntby_qty"),
    "기관": ("orgn_ntby_tr_pbmn", "orgn_ntby_qty"),
    "개인": ("prsn_ntby_tr_pbmn", "prsn_ntby_qty"),
}
ROOT = Path("output") / "kis"
KEY_PATH = ROOT / "app_key.dpapi"
TOKEN_PATH = ROOT / "token.dpapi"
DAILY_DIR = ROOT / "일별"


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


def investor_days(code: str, app_key: str, app_secret: str, token: str) -> pd.DataFrame:
    reply = _call("GET", INVESTOR_PATH, headers={
        "authorization": f"Bearer {token}", "appkey": app_key, "appsecret": app_secret,
        "tr_id": INVESTOR_TR, "custtype": "P",
    }, params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
    if str(reply.get("rt_cd")) != "0":
        raise RuntimeError(f"{reply.get('msg_cd', '')} {reply.get('msg1', '')}".strip())
    rows = reply.get("output") or []
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    keep = ["stck_bsop_date", *(field for pair in FIELDS.values() for field in pair)]
    frame = frame[[c for c in keep if c in frame]].rename(columns={"stck_bsop_date": "date"})
    # Today's row is still moving during market hours; only finished days are stored.
    frame = frame.loc[frame["date"].astype(str) < datetime.now().strftime("%Y%m%d")]
    for column in frame.columns[1:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.dropna(how="all", subset=frame.columns[1:])


def _merge(code: str, days: pd.DataFrame) -> None:
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    path = DAILY_DIR / f"{code}.csv"
    if path.exists():
        days = pd.concat([pd.read_csv(path, dtype={"date": str}), days.astype({"date": str})])
    days.drop_duplicates("date", keep="last").sort_values("date").to_csv(path, index=False)


def _last_stored(code: str) -> str | None:
    path = DAILY_DIR / f"{code}.csv"
    if not path.exists():
        return None
    dates = pd.read_csv(path, dtype={"date": str}, usecols=["date"])["date"]
    return dates.max() if len(dates) else None


def collect(
    stocks: list[tuple[str, str]], app_key: str, app_secret: str, progress=None, last_day: str | None = None,
) -> list[dict]:
    """Fetch and store the recent daily investor rows; returns the failures.

    With last_day (YYYYMMDD, the latest finished trading day), a stock whose store already reaches
    it is skipped — what was fetched once is not fetched again.
    """
    if last_day:
        stocks = [(code, name) for code, name in stocks if (_last_stored(code) or "") < last_day]
    if not stocks:
        return []
    token = access_token(app_key, app_secret)
    pace, errors = _Pace(), []

    def one(code: str) -> None:
        pace.wait()
        days = investor_days(code, app_key, app_secret, token)
        if not days.empty:
            _merge(code, days)

    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = {executor.submit(one, code): (code, name) for code, name in stocks}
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
        dates = pd.read_csv(path, dtype={"date": str}, usecols=["date"])["date"]
        if len(dates):
            firsts.append(dates.min()); lasts.append(dates.max())
    if not firsts:
        return None, None
    firsts.sort()
    return firsts[len(firsts) // 2], max(lasts)


# The first stored day may fall a few days after 시작일 (a weekend or holiday) and still cover it.
START_SLACK_DAYS = 5
COVERED_SHARE = 0.95  # use the API files only when this share of stocks reaches back to 시작일


def covers(stocks: list[tuple[str, str]], start: date, end: date) -> tuple[bool, str]:
    """Whether the store holds start~end for nearly every stock, and a line saying how far it goes."""
    first_needed = (start + timedelta(days=START_SLACK_DAYS)).strftime("%Y%m%d")
    reach, total = 0, 0
    for code, _ in stocks:
        path = DAILY_DIR / f"{code}.csv"
        if not path.exists():
            continue
        dates = pd.read_csv(path, dtype={"date": str}, usecols=["date"])["date"]
        if not len(dates):
            continue
        total += 1
        reach += dates.min() <= first_needed and dates.max() >= end.strftime("%Y%m%d")
    first, last = coverage()
    share = reach / total if total else 0.0
    return share >= COVERED_SHARE, f"한국투자 일별 수급 {first}~{last} 저장, 시작일~기준일을 채운 종목 {share:.0%}"


def write_krx_files(stocks: list[tuple[str, str]], start: date, end: date, folder: Path) -> dict:
    """Sum the stored days in start~end into 외국인·기관·개인.xlsx in the KRX layout.

    Only 거래량_순매수 and 거래대금_순매수 are real (the API gives net figures); 매수·매도 columns
    are left at 0 — the analysis reads the net amount only.
    """
    first, last = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    totals = {category: [] for category in FIELDS}
    short = 0
    for code, name in stocks:
        path = DAILY_DIR / f"{code}.csv"
        if not path.exists():
            continue
        days = pd.read_csv(path, dtype={"date": str})
        if days["date"].min() > first:
            short += 1  # the store does not reach back to the start for this stock
        window = days.loc[(days["date"] >= first) & (days["date"] <= last)]
        if window.empty:
            continue
        for category, (amount, quantity) in FIELDS.items():
            totals[category].append({
                "종목코드": code, "종목명": name,
                "거래량_매도": 0, "거래량_매수": 0, "거래량_순매수": window[quantity].sum(),
                "거래대금_매도": 0, "거래대금_매수": 0, "거래대금_순매수": window[amount].sum() * AMOUNT_UNIT,
            })
    folder.mkdir(parents=True, exist_ok=True)
    for category, rows in totals.items():
        pd.DataFrame(rows).to_excel(folder / f"{category}.xlsx", index=False)
    return {"종목수": len(totals["외국인"]), "시작일 못 미친 종목": short, "폴더": str(folder)}
