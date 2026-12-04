"""키움 REST API 키 보관만 한다. 아직 분석에는 안 씀."""

from __future__ import annotations

from pathlib import Path

from .opendart import _dpapi_transform

ROOT = Path("설정") / "kiwoom"
KEY_PATH = ROOT / "app_key.dpapi"


def save_keys(app_key: str, app_secret: str, path: Path = KEY_PATH) -> None:
    if not app_key.strip() or not app_secret.strip():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dpapi_transform(f"{app_key.strip()}\n{app_secret.strip()}".encode("utf-8"), protect=True))


def load_keys(path: Path = KEY_PATH) -> tuple[str, str]:
    if not path.exists():
        return "", ""
    key, _, secret = _dpapi_transform(path.read_bytes(), protect=False).decode("utf-8").partition("\n")
    return key, secret
