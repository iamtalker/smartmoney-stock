"""Quick self-check after a code change (2026-09-26, after a day of edits broke things quietly).

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python src/smartmoney/check.py [--full]
Default (seconds, no downloads): every module compiles and imports, the window builds with all its
buttons, result files are found and dated, saved results are reusable for 검증, the 종목 분석 reuse
path opens an existing file. --full (a few minutes, may fetch a day of new data): also a real 추천
run for the latest day and a 검증 report over the last three reusable months.
"""
from __future__ import annotations

import compileall
import gc
import queue
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FAILED: list[str] = []


def step(name: str, action) -> None:
    started = time.time()
    try:
        detail = action()
        print(f"✅ {name}" + (f" — {detail}" if detail else "") + f" ({time.time() - started:.1f}초)")
    except Exception as exc:  # report every failure, then keep checking the rest
        FAILED.append(name)
        print(f"❌ {name} — {type(exc).__name__}: {exc}")


def compiles():
    if not compileall.compile_dir(str(ROOT / "smartmoney"), quiet=1, force=True):
        raise RuntimeError("문법 오류가 있는 파일이 있음")


def window():
    import tkinter as tk
    from smartmoney import gui_excel as g

    methods = ["recommend", "validate", "_validate", "diagnose", "_diagnose", "analyze", "poll", "_show_picks",
               "open_settings", "show_strategy", "read_rules", "reset_rules"]
    missing = [m for m in methods if not hasattr(g.App, m)]
    if missing:
        raise RuntimeError(f"창 기능이 빠짐: {missing}")
    root = tk.Tk()
    root.withdraw()
    app = g.App(root)
    app.show_strategy()
    root.update()
    rules = app.read_rules()
    detail = f"전략 {len(g.STRATEGIES)}개, 사용자 조건 항목 {len(app.rule_vars)}개, 기본 수급 {rules.supply_months}개월"
    # the window's 자료 현황 thread holds the App; if it drops the last reference, tk variables are freed
    # off the main thread and Tcl aborts the process (killed --full silently, 2026-09-28) → wait, then free here
    for thread in threading.enumerate():
        if thread is not threading.main_thread():
            thread.join(timeout=60)
    root.destroy()
    del app, root
    gc.collect()
    return detail


def results():
    from smartmoney import gui_excel as g

    files = g.result_files()
    undated = [p.name for p in files if not g.result_day(p)]
    if undated:
        raise RuntimeError(f"기준일을 못 읽는 결과: {undated[:3]}")
    made = g.current_results()
    days, reused = g.month_days(f"{datetime.now():%Y}01", f"{datetime.now():%Y%m}")
    return f"결과 {len(files)}개, 검증 재사용 {len(made)}개, 올해 검증 기준일 {len(days)}개 중 재사용 {reused}개"


def diagnose_reuse():
    from smartmoney.diagnose import diagnose
    from smartmoney import gui_excel as g

    import smartmoney.diagnose as d
    code_time = max(Path(d.__file__).stat().st_mtime, (Path(d.__file__).parent / "v4.py").stat().st_mtime)
    # 분석 코드보다 오래된 파일은 다시 만들어지므로(2026-09-27) 재사용 확인에는 코드보다 새 파일만 씀
    made = sorted((p for p in g.DIAGNOSE_DIR.glob("*기준*.xlsx") if p.stat().st_mtime >= code_time), key=lambda p: p.stat().st_mtime)
    if not made:
        return "코드를 고친 뒤 만든 종목분석 파일이 없어 건너뜀"
    name = re.sub(r"_\d{4}-\d{2}-\d{2}기준(?:_AI-.+)?\.xlsx$", "", made[-1].name)
    started = time.time()
    day = re.search(r"_(\d{4}-\d{2}-\d{2})기준", made[-1].name).group(1)
    out, lines = diagnose(name, datetime.strptime(day, "%Y-%m-%d").date())
    if out != made[-1] or time.time() - started > 10:
        raise RuntimeError("같은 날 종목 분석이 기존 파일을 열지 않음")
    return f"{name} 기존 파일을 바로 엶"


def recommend():
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import REPORT_CODES, load_api_key

    class Headless:
        events: queue.Queue = queue.Queue()

    year, report = g.latest_report_default(datetime.now())
    g.App.analyze(Headless, None, 3, load_api_key(g.DART_KEY_PATH), year, REPORT_CODES[report], None, None)
    while True:
        event = Headless.events.get_nowait()
        if event[0] == "error":
            raise RuntimeError(event[1])
        if event[0] == "done":
            out = Path(event[1])
            if not out.exists() or not out.name.startswith("추천종목_"):
                raise RuntimeError(f"추천 파일 이상: {out}")
            return out.name


def validation():
    from smartmoney import gui_excel as g
    from smartmoney.analysis.tracking import track_performance

    days = sorted(datetime.strptime(day, "%Y%m%d").date() for day in g.current_results())[-4:-1]
    tracked = track_performance(g.HISTORY_PATH)
    out = g.validation_report(g.DEFAULT_STRATEGY, days, tracked[1])
    out.unlink()  # a check, not a result to keep
    return f"{days[0]}~{days[-1]} 보고서 생성 확인"


step("모든 파일 문법", compiles)
step("창과 기능", window)
step("결과 파일 찾기·기준일·검증 재사용", results)
step("종목 분석 같은 날 재사용", diagnose_reuse)


def golden():
    from smartmoney import golden as gold
    return gold.check()


step("골든 테스트(v3 계산 그대로인지)", golden)
if "--full" in sys.argv:
    step("추천 실제 실행", recommend)
    step("검증 보고서 만들기", validation)
print("\n" + ("모두 정상" if not FAILED else f"문제 {len(FAILED)}개: {', '.join(FAILED)}"))
sys.exit(1 if FAILED else 0)
