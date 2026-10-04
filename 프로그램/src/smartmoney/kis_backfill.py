"""Fill the 한국투자 daily store year by year, newest first (the window's 과거 자료 채우기 does the same).

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python src/smartmoney/kis_backfill.py [연도 수]
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis import kis

stocks, latest = g.kis_stocks_and_day()
kis.backfill(
    stocks, datetime.strptime(latest, "%Y%m%d").date(), int(sys.argv[1]) if len(sys.argv) > 1 else 1,
    progress=lambda current, total, name: print(f"  {current:,}/{total:,}", flush=True) if current % 250 == 0 else None,
    log=lambda line: print(line, flush=True),
)
