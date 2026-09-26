"""NH투자증권 PLUG Open API (나무) — read-only, kept as a second source beside 한국투자.

Only the token and quotation endpoints are called; there is no order or account endpoint here. The
app key and secret come from the user's own NH PLUG application and are kept encrypted to this
Windows account, like the other keys.

Why it is here (2026-09-26): the user wanted it in the program. The 나무 app's holder count (NH데이터 —
멀티캠퍼스 588명, 삼성전자 100만 명+) is not in the public API (checked in the API guide). What it adds
over 한국투자: 외국인지분율 by day and 외국계 증권사 창구 순매수(`account`). Flows are share counts,
not amounts; older days come through the 연속거래키(cts). Not used by the analysis yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import urllib.error
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .opendart import _dpapi_transform

BASE_URL = "https://api.nhplug.com:8443"
INVESTOR_PATH = "/krstock/quote/v1/currentInvestor"
ROOT = Path("output") / "nh"
KEY_PATH = ROOT / "app_key.dpapi"
TOKEN_PATH = ROOT / "token.dpapi"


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


def _post(path: str, *, headers: dict, body: bytes, content_type: str) -> dict:
    request = Request(BASE_URL + path, data=body, method="POST", headers={"Content-Type": content_type, **headers})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8")[:200]
        except Exception:
            detail = ""
        raise RuntimeError(f"NH API HTTP {exc.code} {detail}".strip()) from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("NH API 연결 오류 또는 응답 시간 초과") from None


def access_token(app_key: str, app_secret: str) -> str:
    """A cached token while it is valid (a day)."""
    if TOKEN_PATH.exists():
        try:
            saved = json.loads(_dpapi_transform(TOKEN_PATH.read_bytes(), protect=False).decode("utf-8"))
            if saved.get("key") == app_key[:6] and datetime.fromisoformat(saved["expires"]) > datetime.now() + timedelta(minutes=10):
                return saved["token"]
        except Exception:
            pass
    reply = _post("/oauth2/token", headers={}, content_type="application/x-www-form-urlencoded", body=urlencode({
        "appkey": app_key, "appsecretkey": app_secret, "grant_type": "client_credentials", "scope": "oob",
    }).encode("utf-8"))
    token = reply.get("access_token")
    if not token:
        raise RuntimeError("NH 접근 토큰을 받지 못했습니다")
    expires = datetime.now() + timedelta(seconds=int(reply.get("expires_in") or 86400))
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_bytes(_dpapi_transform(json.dumps(
        {"key": app_key[:6], "token": token, "expires": expires.isoformat()}
    ).encode("utf-8"), protect=True))
    return token


def investor(code: str, app_key: str, app_secret: str, token: str, count: int = 10) -> dict:
    """국내_주식_시세_투자자 for one stock, as the API returns it (Output_0: newest day first —
    bsop_date1, stck_prpr 종가, acml_vol, for_rate 외국인지분율, frgn_ntby_qty·person·gigwan·invest
    순매수량(주), account 외국계증권 순매수량, program)."""
    return _post(INVESTOR_PATH, headers={"Authorization": f"Bearer {token}"},
                 content_type="application/json; charset=utf-8",
                 body=json.dumps({"Input_0": {"market_cd": "KRX", "iem_cd": code, "array_cnt": str(count)}}).encode("utf-8"))


def probe(codes: list[str]) -> dict[str, dict]:
    """Raw replies for a few stocks, to check the connection and the fields."""
    key, secret = load_keys()
    if not key:
        raise RuntimeError("NH 키가 저장돼 있지 않습니다")
    token = access_token(key, secret)
    return {code: investor(code, key, secret, token) for code in codes}
