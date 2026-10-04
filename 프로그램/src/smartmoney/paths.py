"""사용자가 열어 보는 결과(엑셀)를 두는 폴더(2026-10-04): 맨 위 폴더의 `export`.
프로그램 폴더(`프로그램/`)에서 실행하면 한 칸 위의 export, 아니면 현재 폴더 아래 export. 환경변수 SMARTMONEY_EXPORT로 바꿀 수 있음."""
import os
from pathlib import Path


def export_dir() -> Path:
    env = os.environ.get("SMARTMONEY_EXPORT")
    if env:
        return Path(env).resolve()
    cwd = Path.cwd().resolve()
    return (cwd.parent / "export") if cwd.name == "프로그램" else (cwd / "export")


def data_dir() -> Path:
    """내려받은 자료(한국투자 일별·OpenDART 재무·가격 캐시·KRX 파일)를 두는 폴더(2026-10-04): 맨 위 폴더의 `자료`.
    프로그램을 새로 받은 뒤 이 폴더만 넣으면 바로 돌아간다. 프로그램 폴더에서 실행하면 한 칸 위의 자료, 환경변수 SMARTMONEY_DATA로 바꿀 수 있음."""
    env = os.environ.get("SMARTMONEY_DATA")
    if env:
        return Path(env).resolve()
    cwd = Path.cwd().resolve()
    return (cwd.parent / "자료") if cwd.name == "프로그램" else (cwd / "자료")
