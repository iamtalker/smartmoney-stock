"""Fill the 한국투자 daily store year by year, newest first (user request 2026-09-26).

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python src/smartmoney/kis_backfill.py [연도 수]
Without a number, one year is done per run: this year first, then last year, and so on — each run
picks the newest year the store does not hold yet. Days already stored are never fetched again.
It stops at the first error that is not the per-second limit, so an unusual reply is looked at
before going on (KIS publishes no daily cap for quotations, but a run this size is kept in chunks).
Covers today's listed stocks only (delisted ones are not in the price list).
"""
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis import kis

FIRST_YEAR = 2018  # the API has days back to at least 2018 (checked 2026-09-26)
COVERED = 0.95


def year_done(stocks, year: int, today: date) -> bool:
    end = min(date(year, 12, 31), today)
    ok, _ = kis.covers(stocks, date(year, 1, 1), end)
    return ok


years_to_do = int(sys.argv[1]) if len(sys.argv) > 1 else 1
stocks, latest = g.kis_stocks_and_day()
last_day = datetime.strptime(latest, "%Y%m%d").date()
key, secret = kis.load_keys()
if not key:
    sys.exit("한국투자 키가 저장돼 있지 않습니다 — 창에서 키를 넣고 분석 실행을 한 번 하세요.")
done = 0
for year in range(last_day.year, FIRST_YEAR - 1, -1):
    if done >= years_to_do:
        break
    if year_done(stocks, year, last_day):
        print(f"{year}년: 이미 있음")
        continue
    start, end = date(year, 1, 1), min(date(year, 12, 31), last_day)
    print(f"{year}년 받는 중 ({len(stocks):,}종목)...", flush=True)
    errors = kis.collect(
        stocks, key, secret, start, end,
        progress=lambda current, total, name: print(f"  {current:,}/{total:,}", flush=True) if current % 250 == 0 else None,
    )
    odd = [e for e in errors if "초당" not in e["오류"]]
    ok, line = kis.covers(stocks, start, end)
    print(f"{year}년: {line}, 실패 {len(errors)}건")
    if odd:
        print("처음 보는 오류가 있어 멈춤:", odd[:5])
        break
    done += 1
