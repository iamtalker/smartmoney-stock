"""하락장 재현 진행 창 — 읽기 전용(결과 폴더와 실행 중인 rerun.py만 봄, 아무것도 바꾸지 않음).

usage: .venv/Scripts/pythonw src/smartmoney/progress_window.py
"""
import re
import subprocess
import time
import tkinter as tk
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULT_DIR = ROOT / "output" / "검증" / "기준일별"
from smartmoney.paths import data_dir

KIS_DAILY_DIR = data_dir() / "한국투자_일별"
DATES = [
    "20211230", "20220128", "20220228", "20220331", "20220429", "20220531", "20220630",
    "20220729", "20220831", "20220930", "20221031", "20221130", "20221229", "20230131",
    "20230228", "20230331", "20230428", "20230531", "20230630", "20230731", "20230831",
    "20230927", "20231031", "20231130", "20231228",
    # 2026-09-27 사용자 "앞으로 더 하면": 빈틈(2024-01~09) 먼저, 그다음 v3가 재현 가능한 가장 이른 구간(2020-04~2021-11)
    "20240131", "20240229", "20240329", "20240430", "20240531", "20240628", "20240731", "20240830", "20240930",
    "20200429", "20200529", "20200630", "20200731", "20200831", "20200929", "20201030", "20201130", "20201230",
    "20210129", "20210226", "20210331", "20210430", "20210531", "20210630", "20210730", "20210831", "20210930",
    "20211029", "20211130",
]
REFRESH_MS = 30_000


def has_valuation(path):
    """가치평가까지 끝난 결과인가('가치평가 전체' 시트 유무). 한도로 수급만 저장된 파일은 False."""
    try:
        with zipfile.ZipFile(path) as book:
            return "가치평가 전체" in book.read("xl/workbook.xml").decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile):
        return False


def finished_dates():
    """{기준일: 파일 시각} — 결과 파일 이름의 '~기준일_'과 가치평가 시트로 판단."""
    done = {}
    for path in RESULT_DIR.glob("스마트머니_분석_*~*_실행*.xlsx"):
        match = re.search(r"~(\d{8})_실행", path.name)
        if match and match.group(1) in DATES and has_valuation(path):
            done[match.group(1)] = datetime.fromtimestamp(path.stat().st_mtime)
    return done


def running_date():
    """지금 돌고 있는 rerun.py의 기준일(없으면 None)."""
    command = (
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
        "Where-Object { $_.CommandLine -like '*rerun.py*' } | "
        "ForEach-Object { \"$($_.CommandLine)|$($_.CreationDate.ToString('HH:mm'))\" }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
    except Exception:
        return None, None
    for line in out.splitlines():
        match = re.search(r"rerun\.py\s+(\d{8}).*\|(\d\d:\d\d)", line)
        if match:
            return match.group(1), match.group(2)
    return None, None


def last_download():
    """한국투자 일별 자료가 마지막으로 저장된 시각(받는 중인지 보는 용도)."""
    try:
        newest = max((p.stat().st_mtime for p in KIS_DAILY_DIR.iterdir()), default=None)
    except OSError:
        return None
    return datetime.fromtimestamp(newest) if newest else None


class ProgressWindow:
    def __init__(self, root):
        self.root = root
        root.title("하락장 재현 진행")
        root.attributes("-topmost", True)
        root.resizable(False, False)
        self.head = tk.Label(root, font=("맑은 고딕", 13, "bold"), anchor="w", justify="left")
        self.head.pack(fill="x", padx=12, pady=(10, 2))
        self.bar = tk.Canvas(root, width=300, height=14, highlightthickness=0, bg="#e5e5e5")
        self.bar.pack(padx=12, pady=4)
        self.info = tk.Label(root, font=("맑은 고딕", 10), anchor="w", justify="left")
        self.info.pack(fill="x", padx=12)
        self.grid = tk.Frame(root)
        self.grid.pack(padx=12, pady=(6, 10))
        self.cells = {}
        for index, day in enumerate(DATES):
            cell = tk.Label(self.grid, text=f"{day[2:4]}.{day[4:6]}", width=6, font=("맑은 고딕", 9), relief="groove")
            cell.grid(row=index // 5, column=index % 5, padx=1, pady=1)
            self.cells[day] = cell
        self.refresh()

    def refresh(self):
        done = finished_dates()
        current, started = running_date()
        count = len(done)
        self.head.config(text=f"{count} / {len(DATES)} 날짜 완료")
        self.bar.delete("all")
        self.bar.create_rectangle(0, 0, 300 * count / len(DATES), 14, fill="#2e7d32", width=0)

        lines = []
        if current:
            lines.append(f"▶ 지금: {current[:4]}-{current[4:6]}-{current[6:]} (시작 {started})")
        elif count == len(DATES):
            lines.append("✅ 모두 끝남")
        else:
            lines.append("⏸ 돌고 있는 재현 없음 (멈춤 또는 하루 한도)")
        downloaded = last_download()
        if downloaded:
            minutes = (datetime.now() - downloaded).total_seconds() / 60
            lines.append(f"한국투자 자료 마지막 저장: {downloaded:%H:%M} ({minutes:.0f}분 전)")
        if count:
            last_day = max(done, key=done.get)
            lines.append(f"최근 완료: {last_day[:4]}-{last_day[4:6]}-{last_day[6:]} ({done[last_day]:%H:%M})")
        lines.append(f"확인 시각 {time.strftime('%H:%M:%S')} · 30초마다 새로 봄")
        self.info.config(text="\n".join(lines))

        for day, cell in self.cells.items():
            if day in done:
                cell.config(bg="#a5d6a7")
            elif day == current:
                cell.config(bg="#fff59d")
            else:
                cell.config(bg="SystemButtonFace")
        self.root.after(REFRESH_MS, self.refresh)


if __name__ == "__main__":
    window = tk.Tk()
    ProgressWindow(window)
    window.mainloop()
