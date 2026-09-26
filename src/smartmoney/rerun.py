"""Rerun one past-date analysis without the window, exactly as the 분석 실행 button does.

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python src/smartmoney/rerun.py YYYYMMDD [개월]
수급 is taken from the 한국투자 store (missing days are fetched), for 기준일 − 개월(기본 3) ~ 기준일.
The KRX files once kept under krx_data/ are no longer needed (2026-09-26); they stay in git history.
"""
import queue
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES, load_api_key

as_of = datetime.strptime(sys.argv[1], "%Y%m%d").date()
months = int(sys.argv[2]) if len(sys.argv) > 2 else 3
print(f"수급: 한국투자 {g.period_label(months)} (기준일 {as_of:%Y%m%d})")
api_key = load_api_key(Path("output/opendart/api_key.dpapi"))
report_year, report_name = g.latest_report_default(datetime.combine(as_of, datetime.min.time()))


class Headless:
    events: queue.Queue = queue.Queue()


runner = Headless()
g.App.analyze(runner, None, months, api_key, report_year, REPORT_CODES[report_name], as_of, None, g.FROZEN_RULES, g.VALIDATION_DIR)
while not runner.events.empty():
    event = runner.events.get()
    if event[0] in ("done", "error"):
        print(event[:6] if event[0] == "done" else event)
        for warning in (event[6] if event[0] == "done" else []):
            print("⚠️ 데이터 누락 경고:", warning)
