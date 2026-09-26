"""하락장 재현 이어 돌리기 — Claude 앱과 따로 도는 창에서 남은 날짜만 차례로 rerun.py.

- 결과 파일이 이미 있는 날짜는 건너뜀.
- 다른 rerun.py(또는 다른 이어 돌리기 창)가 돌고 있으면 끝날 때까지 기다림 → 겹치지 않음.
- 출력에 "한도"가 나오면(OpenDART 하루 한도) 멈춤 → 다음 날 다시 실행하면 이어짐.
기록: output/검증/하락장_재현_로그.txt
"""
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.progress_window import DATES, ROOT, finished_dates

PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
RERUN = ROOT / "src" / "smartmoney" / "rerun.py"
LOG = ROOT / "output" / "검증" / "하락장_재현_로그.txt"


def log(message):
    line = f"{datetime.now():%m-%d %H:%M} {message}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def python_processes():
    """(pid, 명령줄) — 나 자신과 나를 띄운 venv 실행기는 뺌."""
    command = (
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    ).stdout
    mine = {str(os.getpid()), str(os.getppid())}
    rows = []
    for line in out.splitlines():
        pid, _, cmdline = line.partition("|")
        if pid.strip() not in mine:
            rows.append((pid.strip(), cmdline))
    return rows


def others_running():
    """다른 rerun.py가 돌고 있는가."""
    return any("rerun.py" in cmdline for _, cmdline in python_processes())


def wait_until_free():
    """다른 재현이 없는 상태가 20초 이어질 때까지 기다림(예전 루프의 날짜 사이 틈을 넘기 위해)."""
    announced = False
    while True:
        if not others_running():
            time.sleep(20)
            if not others_running():
                return
        if not announced:
            log("다른 재현이 돌고 있음 — 끝날 때까지 기다림(1분마다 확인)")
            announced = True
        time.sleep(60)


def main():
    if any("resume_bear.py" in cmdline for _, cmdline in python_processes()):
        print("이어 돌리기 창이 이미 열려 있습니다. 이 창은 닫아도 됩니다.")
        return
    log("이어 돌리기 시작")
    while True:
        remaining = [day for day in DATES if day not in finished_dates()]
        if not remaining:
            log(f"✅ {len(DATES)}개 날짜 모두 끝남")
            return
        wait_until_free()
        remaining = [day for day in DATES if day not in finished_dates()]
        if not remaining:
            continue
        day = remaining[0]
        log(f"▶ {day} 시작 (남은 날짜 {len(remaining)}개)")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        result = subprocess.run(
            [str(PYTHON), "-W", "ignore", str(RERUN), day],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        output = (result.stdout or "") + (result.stderr or "")
        tail = [line for line in output.splitlines() if line.strip() and "Warning" not in line][-2:]
        for line in tail:
            log(f"   {line[:200]}")
        if day not in finished_dates():
            # 한도(오류 020)면 rerun이 '수급만' 파일을 남김 — 가치평가 시트가 없어 완료로 안 셈
            reason = "OpenDART 하루 한도로 보임 — 내일 다시 실행하면 이 날짜부터" if "한도" in output or "020" in output \
                else "가치평가까지 끝난 결과가 안 생김 — Claude에게 로그 확인 부탁"
            log(f"⏸ {day}: {reason}. 수급만 저장된 파일이 있으면 휴지통으로")
            return


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log(f"오류로 멈춤: {error!r}")
    try:
        input("\n엔터를 누르면 창이 닫힙니다.")
    except EOFError:
        pass
