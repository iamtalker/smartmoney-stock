"""Rerun one past-date analysis without the window, exactly as the 분석 실행 button does.

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python src/smartmoney/rerun.py YYYYMMDD [folder]
Without a folder, the inputs stored for that 기준일 under krx_data/ are used (and their period's
months, or its own 시작일 if it was a 커스텀 period); with one, its 외국인/기관/개인.xlsx are read for a 3-month period.
"""
import queue
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES, load_api_key

as_of = datetime.strptime(sys.argv[1], "%Y%m%d").date()
if len(sys.argv) > 2:
    folder, months, start = Path(sys.argv[2]), 3, None
else:
    folder = g.find_krx_folder(as_of)
    if folder is None:
        sys.exit(f"{g.KRX_DATA}에 기준일 {as_of:%Y%m%d}로 끝나는 폴더가 없습니다.")
    months = g.folder_months(folder)
    start = None if months else g.folder_start(folder)  # a 커스텀 period keeps its own 시작일
print(f"입력: {folder} ({g.period_label(months, start)})")
files = {category: folder / f"{category}.xlsx" for category in g.CATEGORIES}
api_key = load_api_key(Path("output/opendart/api_key.dpapi"))
report_year, report_name = g.latest_report_default(datetime.combine(as_of, datetime.min.time()))


class Headless:
    events: queue.Queue = queue.Queue()


runner = Headless()
g.App.analyze(runner, files, months, api_key, report_year, REPORT_CODES[report_name], as_of, start)
while not runner.events.empty():
    event = runner.events.get()
    if event[0] in ("done", "error"):
        print(event[:6] if event[0] == "done" else event)
        for warning in (event[6] if event[0] == "done" else []):
            print("⚠️ 데이터 누락 경고:", warning)
