"""텔레그램 봇 — 휴대폰에서 추천·종목 분석을 부름(2026-09-28, 사용자 요청). PC가 켜져 있어야 함.

usage: 폴더의 `텔레그램 봇.bat` (필요할 때 손으로 실행)
- 처음 실행: 창에 @BotFather에서 받은 봇 토큰을 붙여 넣음 → 설정/telegram/token.dpapi(윈도우 계정 암호화).
- 처음 "/start"를 보낸 텔레그램 대화 하나만 주인으로 저장(설정/telegram/owner.txt), 다른 사람에겐 답하지 않음.
- "추천" → v9 가치 추천 최대 10개(현재가·사는 선·1차 매도·2차 매도), 그 밖의 글 → 그 종목 분석의 '공유용 글'.
- 규칙·계산은 창과 같은 함수를 부름(gui_excel.App.analyze, diagnose.diagnose). 한 번에 하나씩 처리.
- 계산은 요청마다 새 프로세스(`--job`)에서 하고 끝나면 닫음 — 봇이 추천 자료를 붙잡고 2.6GB를 쓰던 문제(2026-09-28).
기록: output/수집/텔레그램봇_로그.txt
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import gui_excel as g
from smartmoney.analysis.opendart import REPORT_CODES, _dpapi_transform, load_api_key

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "설정" / "telegram"
TOKEN_PATH = SETTINGS / "token.dpapi"
OWNER_PATH = SETTINGS / "owner.txt"
LOG = ROOT / "output" / "수집" / "텔레그램봇_로그.txt"
HELP = ("스마트머니 봇\n"
        "• 추천 — v9 가치 추천 10개 (1~2분)\n"
        "• 종목 이름이나 코드 (예: 삼성전자, 005930) — 종목 분석 공유용 글")


def log(message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M} {message}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def load_token() -> str:
    if TOKEN_PATH.exists():
        return _dpapi_transform(TOKEN_PATH.read_bytes(), protect=False).decode("utf-8")
    token = input("텔레그램 @BotFather에서 받은 봇 토큰을 붙여 넣고 Enter: ").strip()
    if ":" not in token:
        raise SystemExit("토큰 모양이 아닙니다(숫자:영문 형태). 다시 실행해 주세요.")
    SETTINGS.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_bytes(_dpapi_transform(token.encode("utf-8"), protect=True))
    return token


class Bot:
    def __init__(self, token: str) -> None:
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, timeout: int = 70, **params) -> dict:
        data = urllib.parse.urlencode(params).encode("utf-8")
        with urllib.request.urlopen(self.base + method, data=data, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
        if not body.get("ok"):
            raise RuntimeError(body.get("description", "텔레그램 오류"))
        return body["result"]

    def send(self, chat: int, text: str) -> None:
        for start in range(0, len(text), 4000):  # 텔레그램 한 번에 4,096자
            self.call("sendMessage", chat_id=chat, text=text[start:start + 4000])


def recommend_text() -> str:
    class Headless:
        events: queue.Queue = queue.Queue()

    year, report = g.latest_report_default(datetime.now())
    g.App.analyze(Headless, None, 3, load_api_key(g.DART_KEY_PATH), year, REPORT_CODES[report], None, None)
    output = warnings = None
    while not Headless.events.empty():
        event = Headless.events.get_nowait()
        if event[0] == "error":
            raise RuntimeError(event[1])
        if event[0] == "done":
            output, warnings = Path(event[1]), event[5]
    if output is None:
        raise RuntimeError("추천 결과 파일이 만들어지지 않았습니다")
    day = g.result_day(output)
    lines = [f"v9 가치 추천 ({day[:4]}-{day[4:6]}-{day[6:]} 기준)", "현재가 / 사는 선(목표주가) / 1차 매도(절반) / 2차 매도(나머지 절반)", ""]
    try:
        frame = g.pd.read_excel(output, "v9 가치 추천", header=None)
        header = next(i for i, row in frame.iterrows() if "종목명" in set(row.astype(str)))
        frame = g.pd.read_excel(output, "v9 가치 추천", header=header).dropna(subset=["종목명"]).head(10)
    except (StopIteration, ValueError, KeyError):
        frame = None
    if frame is None or frame.empty:
        lines.append("조건을 만족하는 종목이 없습니다 — 사지 않고 기다립니다.")
    else:
        won = lambda value: "-" if g.pd.isna(value) else f"{value:,.0f}"
        for i, (_, data) in enumerate(frame.iterrows(), 1):
            lines.append(f"{i}. {data['종목명']}  {won(data.get('현재종가(원)'))} / {won(data.get('목표주가(원)'))} / "
                         f"{won(data.get('1차 매도가(원)'))} / {won(data.get('2차 매도가(원)'))}"
                         + (f"  ⚠ 올해 영업이익 {data.get('영업이익 증가율(%)'):+.0f}%"
                            if g.pd.notna(data.get("영업이익 증가율(%)")) and data.get("영업이익 증가율(%)") <= -20 else ""))
    if warnings:
        lines += ["", *[f"⚠️ {w}" for w in warnings]]
    return "\n".join(lines)


def diagnose_text(query: str) -> str:
    from smartmoney.diagnose import diagnose

    out, lines = diagnose(query)
    try:
        # 빈 줄을 버리지 않음(2026-10-03 사용자: 섹션 사이 빈 줄이 없어 읽기 어려움) — 엑셀의 빈 칸 = 빈 줄
        share = g.pd.read_excel(out, "공유용 글").iloc[:, 0].fillna("").astype(str).tolist()
    except Exception:
        share = []
    return "\n".join(share) or "\n".join(str(line) for line in lines if line)


def handle(bot: Bot, chat: int, text: str) -> None:
    text = text.strip()
    if text in ("/start", "/help", "도움말", "?"):
        bot.send(chat, HELP)
        return
    if text in ("추천", "/추천", "/recommend"):
        bot.send(chat, "추천 만드는 중... (1~2분)")
        bot.send(chat, run_job("recommend"))
        return
    bot.send(chat, f"{text} 분석 중... (처음이면 1분쯤)")
    bot.send(chat, run_job("diagnose", text))


def run_job(*args: str) -> str:
    """계산을 새 프로세스에서 — 끝나면 메모리를 돌려줌."""
    done = subprocess.run(
        [sys.executable, "-W", "ignore", __file__, "--job", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    out = done.stdout.split(JOB_MARK, 1)
    if len(out) == 2 and out[1].strip():
        return out[1].strip()
    lines = [line for line in done.stderr.splitlines() if line.strip() and "tkinter" not in line]
    raise RuntimeError(lines[-1] if lines else f"계산 실패(종료 코드 {done.returncode})")


JOB_MARK = "=====봇 답====="


def job(args: list[str]) -> None:
    try:
        text = recommend_text() if args[0] == "recommend" else diagnose_text(args[1])
    except Exception as exc:
        print(f"{JOB_MARK}\n실패: {exc}", flush=True)
    else:
        print(f"{JOB_MARK}\n{text}", flush=True)
    os._exit(0)  # 남은 스레드·tk 정리 없이 바로 닫음(check.py에서 본 Tcl 종료 오류 피함)


def main() -> None:
    bot = Bot(load_token())
    owner = int(OWNER_PATH.read_text().strip()) if OWNER_PATH.exists() else None
    log("봇 시작" + ("" if owner else " — 텔레그램에서 봇에게 /start를 보내면 그 대화가 주인으로 저장됨"))
    offset = 0
    while True:
        try:
            updates = bot.call("getUpdates", offset=offset, timeout=60)
        except Exception as exc:  # 인터넷 끊김 등: 잠깐 쉬고 다시
            log(f"연결 실패, 30초 뒤 다시: {exc}")
            time.sleep(30)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            chat, text = (message.get("chat") or {}).get("id"), message.get("text")
            if chat is None or not text:
                continue
            if owner is None and text.strip() == "/start":
                owner = chat
                SETTINGS.mkdir(parents=True, exist_ok=True)
                OWNER_PATH.write_text(str(chat))
                log("주인 대화 저장")
            if chat != owner:
                log("주인이 아닌 대화 무시")
                continue
            log(f"요청: {text[:30]}")
            try:
                handle(bot, chat, text)
            except Exception as exc:
                log(f"실패: {type(exc).__name__}: {exc}")
                try:
                    bot.send(chat, f"실패: {exc}")
                except Exception:
                    pass


if __name__ == "__main__":
    if sys.argv[1:2] == ["--job"]:
        job(sys.argv[2:])
    else:
        main()
