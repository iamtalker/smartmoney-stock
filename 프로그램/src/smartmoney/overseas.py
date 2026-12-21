"""해외(미국·일본·중국) 자료 내려받기. 국내 자료(`자료/`)와 섞지 않고 `자료_해외/`에 둔다.

- 종목 목록: 한국투자가 배포하는 거래소별 마스터 파일(주식만, ETF 제외).
- 일봉: 한국투자 해외주식 기간별시세(조회만). 수정주가이며 받은 날 기준이다.
- 미국 재무: SEC EDGAR 일괄 파일(companyfacts.zip). 일본·중국 재무는 아직 받지 않는다.

이미 받은 종목은 건너뛰므로 중간에 꺼도 다시 실행하면 이어받는다.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import os
import re
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

from smartmoney.analysis import kis
from smartmoney.paths import data_dir

MARKETS = {"us": ("NAS", "NYS", "AMS"), "jp": ("TSE",), "cn": ("SHS", "SZS")}
START = "20080101"
PER_SECOND = 15  # 계좌 한도는 초당 20회. 국내 수집과 겹치면 거절될 수 있고, 거절되면 다시 시도한다
COLUMNS = ("xymd", "open", "high", "low", "clos", "tvol", "tamt")
MASTER_URL = "https://new.real.download.dws.co.kr/common/master/{}mst.cod.zip"
SEC_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"


def overseas_dir() -> Path:
    return data_dir().parent / "자료_해외"


def parse_master(text: str) -> list[dict]:
    """마스터 파일에서 주식(종류 2)만 고른다."""
    rows = (line.split("\t") for line in text.splitlines())
    return [{"exchange": r[2], "symbol": r[4], "korean": r[6], "english": r[7], "currency": r[9]}
            for r in rows if len(r) > 9 and r[8] == "2"]


def symbols(country: str) -> list[dict]:
    found = []
    for exchange in MARKETS[country]:
        with urlopen(MASTER_URL.format(exchange.lower()), timeout=60) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        found += parse_master(archive.read(archive.namelist()[0]).decode("cp949", "replace"))
    return found


def price_path(folder: Path, exchange: str, symbol: str) -> Path:
    return folder / "일봉" / f"{exchange}_{re.sub(r'[^0-9A-Za-z._-]', '-', symbol)}.csv.gz"


def history(fetch, start: str = START) -> list[dict]:
    """`fetch(기준일)`(그날부터 과거로 최대 100일)을 `start`까지 거슬러 부른다."""
    days: dict[str, dict] = {}
    base = ""
    while True:
        rows = [row for row in fetch(base) if row.get("xymd")]
        new = [row for row in rows if row["xymd"] not in days]
        if not new:
            break
        days.update((row["xymd"], row) for row in new)
        oldest = min(row["xymd"] for row in new)
        if oldest <= start:
            break
        base = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    return [days[day] for day in sorted(days) if day >= start]


def save_prices(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    with gzip.open(part, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    part.replace(path)


class _Pace:
    def __init__(self, per_second: int) -> None:
        self.gap, self.next, self.lock = 1 / per_second, 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            at = max(self.next, time.monotonic())
            self.next = at + self.gap
        time.sleep(max(0.0, at - time.monotonic()))


def kis_get(path: str, tr_id: str, params: dict, keys: tuple[str, str], pace: _Pace) -> dict:
    """한국투자 조회 한 번. 거절·연결 오류는 잠시 뒤 다시 시도한다."""
    key, secret = keys
    for attempt in range(6):
        pace.wait()
        try:
            reply = kis._call("GET", path, headers={
                "authorization": f"Bearer {kis.access_token(key, secret)}", "appkey": key,
                "appsecret": secret, "tr_id": tr_id, "custtype": "P",
            }, params=params)
            if reply.get("rt_cd") != "0":
                raise RuntimeError(str(reply.get("msg1") or "한국투자 API 응답 오류").strip())
            return reply
        except (RuntimeError, OSError, ValueError):
            if attempt == 5:
                raise
            time.sleep(2 ** attempt)


def daily_prices(exchange: str, symbol: str, base: str, keys: tuple[str, str], pace: _Pace) -> list[dict]:
    """`base`일(비우면 오늘)부터 과거로 최대 100일. 최신 날짜가 먼저 온다."""
    reply = kis_get("/uapi/overseas-price/v1/quotations/dailyprice", "HHDFS76240000",
                    {"AUTH": "", "EXCD": exchange, "SYMB": symbol, "GUBN": "0", "BYMD": base, "MODP": "1"}, keys, pace)
    return reply.get("output2") or []


def download_prices(country: str, keys: tuple[str, str], limit: int | None = None, log=print) -> int:
    """받지 않은 종목의 일봉을 받는다. 실패한 종목 수를 돌려준다."""
    folder = overseas_dir() / country
    listed = symbols(country)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "종목목록.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, list(listed[0]))
        writer.writeheader()
        writer.writerows(listed)
    todo = [s for s in listed if not price_path(folder, s["exchange"], s["symbol"]).exists()][:limit]
    log(f"[{country}] 주식 {len(listed)}개 중 받을 것 {len(todo)}개")
    pace = _Pace(PER_SECOND)
    kis.access_token(*keys)  # 여러 작업자가 동시에 발급을 요청하지 않게 먼저 받는다

    def one(stock: dict) -> None:
        rows = history(lambda base: daily_prices(stock["exchange"], stock["symbol"], base, keys, pace))
        save_prices(price_path(folder, stock["exchange"], stock["symbol"]), rows)

    failed = 0
    with ThreadPoolExecutor(16) as executor:
        futures = {executor.submit(one, stock): stock for stock in todo}
        for count, future in enumerate(as_completed(futures), 1):
            try:
                future.result()
            except Exception as exc:  # 한 종목 실패로 전체를 멈추지 않는다
                failed += 1
                log(f"[{country}] 실패 {futures[future]['symbol']}: {exc}")
            if count % 100 == 0 or count == len(todo):
                log(f"[{country}] {count}/{len(todo)} (실패 {failed}) {datetime.now():%m-%d %H:%M}")
    return failed


def download_sec(contact: str, log=print) -> Path:
    """미국 전체 회사의 재무(상장폐지 포함). 압축을 풀지 않고 둔다."""
    path = overseas_dir() / "us" / "재무" / "companyfacts.zip"
    if path.exists():
        log(f"[us] 재무 파일 있음: {path}")
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    with urlopen(Request(SEC_URL, headers={"User-Agent": f"stock-research-client/1.0 {contact}"}), timeout=60) as response:
        expected = int(response.headers.get("Content-Length") or 0)
        with part.open("wb") as handle:
            while chunk := response.read(1 << 20):
                handle.write(chunk)
    if expected and part.stat().st_size != expected:
        raise RuntimeError(f"SEC 재무 파일이 덜 받아짐: {part.stat().st_size}/{expected}")
    with zipfile.ZipFile(part) as archive:
        count = len(archive.namelist())
    part.replace(path)
    log(f"[us] 재무 {count}개 회사, {path.stat().st_size / 1e9:.2f}GB ({date.today()})")
    return path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="해외 주식 자료 내려받기")
    parser.add_argument("--country", nargs="+", choices=list(MARKETS), default=list(MARKETS))
    parser.add_argument("--limit", type=int, help="나라마다 이 수만큼만 받는다(시험용)")
    parser.add_argument("--sec-contact", default=os.environ.get("SEC_CONTACT"),
                        help="SEC가 요구하는 연락처(이메일, 환경변수 SEC_CONTACT). 있어야 미국 재무를 받는다")
    args = parser.parse_args(argv)
    log = lambda text: print(text, flush=True)
    keys = kis.load_keys()
    if not keys[0]:
        raise SystemExit("한국투자 키가 없습니다. 프로그램 [설정]에서 입력하세요.")
    if "us" in args.country and not args.sec_contact:
        log("[us] 재무는 건너뜀: SEC는 연락처가 필요합니다(--sec-contact 이메일).")
    elif "us" in args.country:
        try:
            download_sec(args.sec_contact, log)
        except Exception as exc:
            log(f"[us] 재무 받기 실패(일봉은 계속): {exc}")
    failed = sum(download_prices(country, keys, args.limit, log) for country in args.country)
    log(f"끝. 실패 {failed}종목" + (" — 다시 실행하면 실패한 것만 받습니다." if failed else ""))


if __name__ == "__main__":
    main()
