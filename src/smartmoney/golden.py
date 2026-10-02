"""골든 테스트 — 고정 기준일의 v3 계산이 코드 수정 뒤에도 같은지 비교(설계: 옛 문서/설계_골든테스트.md).

기준일 2026-08-31의 결과 파일에서 종목 5개의 가격(종가·시가총액)을 읽고, 저장된 재무 캐시로
`fetch_per_batch` → `v3_appraisers`를 다시 계산해 기록/골든/v3_20260831.json과 비교한다.
usage:
  PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/golden.py          # 비교
  PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/golden.py --update # 정답 다시 저장(계산 변경을 사용자가 승인했을 때만)
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[2]
DAY = "2026-08-31"
CODES = {"005930": "삼성전자", "101160": "월덱스", "017670": "SK텔레콤", "013990": "아가방컴퍼니", "105560": "KB금융"}
GOLDEN = ROOT / "기록" / "골든" / "v3_20260831.json"
FIELDS = ("장기 연수", "장기 체크(10년)", "장기 통과", "오너어닝(10년 평균, 억원)", "오너어닝(최근 1년, 억원)",
          "10년 평균 ROE(%)", "최근 ROE(연간, %)", "10년 평균 영업이익률(%)", "현금 감정사 v3(%)", "PER(배)", "PBR(배)",
          "순현금(억원)", "현금 감정사(%)", "이익 감정사(%)")
TOLERANCE = 1e-4  # 상대 0.01%


def compute() -> dict[str, dict]:
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import CORP_CODE_PATH, REPORT_CODES, fetch_per_batch, load_api_key

    path = next(p for p in (ROOT / "output" / "검증" / "기준일별").glob(f"*~{DAY.replace('-', '')}_실행*.xlsx"))
    value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str})
    value["종목코드"] = value["종목코드"].str.zfill(6)
    # 과거 기준일 시가총액 = 기준일 종가 × 상장주식수(프로그램과 같은 방식). 주식수는 정답에 고정해 둔다.
    shares = json.loads(GOLDEN.read_text(encoding="utf-8")).get("_shares", {}) if GOLDEN.exists() else {}
    if not shares:
        from smartmoney.analysis.price import BASE_URL, _get_json
        quotes = _get_json(f"{BASE_URL}/quotes.json")
        items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
        shares = {str(i.get("종목코드")).zfill(6): float(i.get("lstgStCnt") or 0) for i in items if str(i.get("종목코드")).zfill(6) in CODES}
    caps = {}
    prices = {}
    for code in CODES:
        row = value[value["종목코드"] == code]
        if row.empty:
            continue
        close = float(row["현재종가(원)"].iloc[0])
        cap = close * shares[code] if shares.get(code) else None
        caps[code] = cap
        prices[code] = {"close": close, "market_cap": float(cap) if cap else None, "as_of": DAY}
    year, report = g.latest_report_default(datetime.strptime(DAY, "%Y-%m-%d"))
    stocks = [{"종목코드": c, "종목명": n} for c, n in CODES.items()]
    rows, _, _ = fetch_per_batch(stocks, load_api_key(g.DART_KEY_PATH), year, REPORT_CODES[report], CORP_CODE_PATH, prices=prices)
    frame = pd.DataFrame(rows)
    frame = frame.join(g.v3_appraisers(frame))
    out = {"_shares": shares}
    for r in frame.to_dict("records"):
        out[str(r["종목코드"]).zfill(6)] = {k: _plain(r.get(k)) for k in FIELDS}
    return out


def _plain(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if hasattr(value, "item"):
        value = value.item()
    return value


def differences(expected: dict, actual: dict) -> list[str]:
    lines = []
    for code, fields in expected.items():
        if code.startswith("_"):
            continue
        got = actual.get(code, {})
        for key, want in fields.items():
            have = got.get(key)
            if isinstance(want, (int, float)) and isinstance(have, (int, float)) and not isinstance(want, bool):
                if abs(have - want) > TOLERANCE * max(abs(want), 1e-9):
                    lines.append(f"{CODES.get(code, code)} · {key}: {want} → {have}")
            elif want != have:
                lines.append(f"{CODES.get(code, code)} · {key}: {want} → {have}")
    return lines


def check() -> str:
    """check.py가 부르는 한 단계: 같으면 설명 문자열, 다르면 예외."""
    if not GOLDEN.exists():
        return "골든 자료 없음(--update로 만들 것)"
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    lines = differences(expected, compute())
    if lines:
        raise AssertionError("v3 계산이 바뀜:\n  " + "\n  ".join(lines[:20]))
    return f"{len(expected) - 1}종목 v3 계산 같음(기준일 {DAY})"


if __name__ == "__main__":
    if "--update" in sys.argv:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        data = compute()
        GOLDEN.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"저장: {GOLDEN.relative_to(ROOT)} ({len(data)}종목)")
        for code, fields in data.items():
            if code.startswith("_"):
                continue
            print(CODES[code], fields["장기 체크(10년)"], "현금", fields["현금 감정사(%)"], "이익", fields["이익 감정사(%)"])
    else:
        print(check())
