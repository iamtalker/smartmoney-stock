"""데이터 수집 — 한국투자 일별 수급·가격을 최근 거래일까지 채움(이미 있는 날은 안 받음).

usage: 프로그램을 열면 gui_excel이 자동으로 돌린다(2026-10-04 — 예전 `데이터 수집.bat`·시작폴더 바로가기는 지움). 손으로 돌리려면 `프로그램/`에서 `.venv\Scripts\python.exe src\smartmoney\collect_data.py`
- 기간: 최근 거래일 기준 6개월(빠진 날만 받으므로 평소엔 하루치).
- OpenDART 재무는 받지 않음(하루 한도 — 분석 실행 때 필요한 만큼만).
- 다른 분석·재현(rerun.py)이 돌고 있으면 끝날 때까지 기다림(한국투자 초당 한도를 나눠 쓰지 않게).
기록: output/수집/데이터수집_로그.txt
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis import kis
from smartmoney.analysis.price import _subtract_months

ROOT = Path(__file__).resolve().parents[2]
LOG = ROOT / "output" / "수집" / "데이터수집_로그.txt"
MONTHS = 6
TRIES = 10  # 켜자마자 인터넷이 아직 없을 때: 1분 간격으로 다시


def log(message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M} {message}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def busy() -> bool:
    """분석 창의 재현·다른 수집이 돌고 있는가(나 자신과 venv 실행기는 뺌)."""
    command = (
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ).stdout or ""
    import os
    mine = {str(os.getpid()), str(os.getppid())}
    for line in out.splitlines():
        pid, _, cmdline = line.partition("|")
        if pid.strip() not in mine and ("rerun.py" in cmdline or "resume_bear.py" in cmdline or "collect_data.py" in cmdline):
            return True
    return False


def main() -> None:
    key, secret = kis.load_keys()
    if not key or not secret:
        log("한국투자 키가 저장돼 있지 않아 멈춤 — 분석 창에서 키를 넣어 주세요")
        return
    announced = False
    while busy():
        if not announced:
            log("다른 재현·수집이 돌고 있음 — 끝날 때까지 기다림(1분마다 확인)")
            announced = True
        time.sleep(60)
    for attempt in range(1, TRIES + 1):
        try:
            stocks, latest = g.kis_stocks_and_day()
            break
        except Exception as exc:
            if attempt == TRIES:
                log(f"종목 목록을 못 받아 멈춤(인터넷 확인): {exc}")
                return
            time.sleep(60)
    end = datetime.strptime(latest, "%Y%m%d").date()
    begin = _subtract_months(end, MONTHS)
    log(f"수집 시작: {len(stocks):,}종목, {begin:%Y-%m-%d} ~ {end:%Y-%m-%d} (빠진 날만)")
    started = time.time()

    def progress(done, total, name):
        if done == total or done % 200 == 0:
            print(f"  {done:,}/{total:,} {name}", flush=True)

    errors = kis.collect(stocks, key, secret, begin, end, progress)
    _, line = kis.covers(stocks, begin, end)
    log(f"수급·가격 끝({(time.time() - started) / 60:.0f}분): {line}, 실패 {len(errors)}건")
    for error in errors[:5]:
        log(f"  실패 예: {error['종목명']} — {str(error['오류'])[:120]}")
    collect_statements()


def collect_statements() -> None:
    """시총 1,000억 이상 종목의 최신 보고서(분석 실행과 같은 보고서)를 미리 받음.
    그 보고서가 이미 받아져 있는 종목은 건너뜀(사용자 요청 2026-09-27 — 재무는 자주 안 바뀜)."""
    from smartmoney.analysis.opendart import (
        CORP_CODE_PATH, REPORT_CODES, _statement_cache_path, fetch_per_batch, load_api_key, load_corp_codes,
    )

    api_key = load_api_key(g.DART_KEY_PATH)
    if not api_key:
        log("OpenDART 인증키가 없어 재무는 건너뜀")
        return
    quotes = g._get_json(f"{g.PRICE_URL}/quotes.json")
    items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    wide = [
        {"종목코드": str(item["종목코드"]).zfill(6), "종목명": str(item.get("종목명"))}
        for item in items
        if str(item.get("mrktCtg") or "") in ("KOSPI", "KOSDAQ") and (item.get("mrktTotAmt") or 0) >= g.MIN_MARKET_CAP
    ]
    year, report_name = g.latest_report_default(datetime.now())
    report_code = REPORT_CODES[report_name]
    corps = load_corp_codes(api_key, CORP_CODE_PATH)

    def cached(code: str) -> bool:
        corp = corps.get(code)
        return corp is None or any(
            _statement_cache_path(corp["corp_code"], year, report_code, fs).exists() for fs in ("CFS", "OFS")
        )

    missing = [stock for stock in wide if not cached(stock["종목코드"])]
    log(f"재무({year}년 {report_name}보고서): 시총 1,000억↑ {len(wide):,}종목 중 이미 있음 {len(wide) - len(missing):,}, 받을 것 {len(missing):,}")
    if not missing:
        return
    started = time.time()
    _, dart_errors, _ = fetch_per_batch(missing, api_key, year, report_code, CORP_CODE_PATH)
    limit = any("오류 020" in str(error.get("오류", "")) for error in dart_errors)
    still = sum(not cached(stock["종목코드"]) for stock in missing)
    log(f"재무 끝({(time.time() - started) / 60:.0f}분): 아직 없음 {still:,}종목(미제출 포함)"
        + (" — OpenDART 하루 한도에 걸림, 다음 실행 때 이어서" if limit else ""))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log(f"오류로 멈춤: {error!r}")
