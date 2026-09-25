"""Rerun one past-date analysis without the window, exactly as the 분석 실행 button does.

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python src/smartmoney/rerun.py YYYYMMDD [folder with 외국인/기관/개인.xlsx, default: project folder]
"""
import queue
import sys
from pathlib import Path
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES, load_api_key

as_of = datetime.strptime(sys.argv[1], "%Y%m%d").date()
folder = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(".")
files = {category: folder / f"{category}.xlsx" for category in g.CATEGORIES}
api_key = load_api_key(Path("output/opendart/api_key.dpapi"))
report_year, report_name = g.latest_report_default(datetime.combine(as_of, datetime.min.time()))


class Headless:
    events: queue.Queue = queue.Queue()


runner = Headless()
g.App.analyze(runner, files, 3, api_key, report_year, REPORT_CODES[report_name], as_of)
while not runner.events.empty():
    event = runner.events.get()
    if event[0] in ("done", "error"):
        print(event)
