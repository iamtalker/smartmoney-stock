"""선택 작업 2: 공시 촉매(회사에서 나온 사건)가 흔들어도 남는가 — README 2026-09-27 21:45 사전 등록.

사건(기준일 전 3개월, 접수일 ≤ 기준일): ① 임원·주요주주 장내 순매수 ② 자기주식 취득 결정.
같은 기준일 고정 통과 종목 안에서 사건 있음 vs 없음 — 6개월 시장 대비·결과 수익률, 구간 A·B·C.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/disclosure_test.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.bear_score import GROUPS, latest_detail
from smartmoney.final_test import PERIODS

ROOT = Path(__file__).resolve().parents[2]
from smartmoney.paths import data_dir

CACHE = data_dir() / "OpenDART_공시"
URL = "https://opendart.fss.or.kr/api/"
WINDOW = pd.Timedelta(days=92)


def fetch(kind: str, corp: str, key: str) -> list[dict]:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{corp}_{kind}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    params = {"crtfc_key": key, "corp_code": corp}
    if kind == "buyback":
        params |= {"bgn_de": "20190101", "end_de": "20260930"}
    endpoint = "elestock.json" if kind == "insider" else "tsstkAqDecsn.json"
    for attempt in range(3):
        try:
            data = json.load(urllib.request.urlopen(URL + endpoint + "?" + urllib.parse.urlencode(params), timeout=30))
            break
        except Exception:
            time.sleep(2)
    else:
        return []
    if data.get("status") == "020":
        raise RuntimeError("OpenDART 하루 한도")
    rows = data.get("list") or []
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


def number(text) -> float:
    try:
        return float(str(text).replace(",", "").replace("-", "0") or 0) if str(text).strip() not in ("", "-") else 0.0
    except ValueError:
        return 0.0


def main() -> None:
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import CORP_CODE_PATH, load_api_key, load_corp_codes

    key = load_api_key(g.DART_KEY_PATH)
    corps = load_corp_codes(key, CORP_CODE_PATH)
    name, full = latest_detail()
    fixed = full[(full["그룹"] == GROUPS["고정 통과 전체"]) & (full["기준일"] >= "2020-04-01") & (full["기준일"] <= "2026-06-30")].copy()
    codes = sorted(fixed["종목코드"].astype(str).str.zfill(6).unique())
    print(f"{name} | 고정 통과 {len(fixed)}건, 회사 {len(codes)}개 — 공시 받는 중")
    insider, buyback = {}, {}
    for code in codes:
        corp = corps.get(code, {}).get("corp_code")
        if not corp:
            continue
        insider[code] = [(pd.Timestamp(str(r.get("rcept_dt") or r.get("rcept_no", ""))[:10].replace(".", "-") if r.get("rcept_dt") else str(r.get("rcept_no"))[:8]),
                          number(r.get("sp_stock_lmp_irds_cnt"))) for r in fetch("insider", corp, key)]
        buyback[code] = [pd.Timestamp(str(r.get("rcept_no"))[:8]) for r in fetch("buyback", corp, key)]
    fixed["종목코드"] = fixed["종목코드"].astype(str).str.zfill(6)
    days = pd.to_datetime(fixed["기준일"])

    def flag_insider(code, day):
        net = sum(change for when, change in insider.get(code, []) if day - WINDOW < when <= day)
        return net > 0

    def flag_buyback(code, day):
        return any(day - WINDOW < when <= day for when in buyback.get(code, []))

    fixed["임원·대주주 순매수"] = [flag_insider(c, d) for c, d in zip(fixed["종목코드"], days)]
    fixed["자사주 취득 결정"] = [flag_buyback(c, d) for c, d in zip(fixed["종목코드"], days)]
    fixed["둘 중 하나"] = fixed["임원·대주주 순매수"] | fixed["자사주 취득 결정"]
    rows = []
    for event in ("임원·대주주 순매수", "자사주 취득 결정", "둘 중 하나"):
        total = 0.0
        for period, (first, last) in PERIODS.items():
            part = fixed[(fixed["기준일"] >= first) & (fixed["기준일"] <= last)]
            diffs, weights = {}, 0
            for metric in ("6개월 초과수익률(%)", "결과 수익률(%)"):
                num = den = 0.0
                for _, g_ in part.groupby("기준일"):
                    on, off = g_.loc[g_[event], metric].dropna(), g_.loc[~g_[event], metric].dropna()
                    if len(on) and len(off):
                        w = min(len(on), len(off))
                        num += (on.mean() - off.mean()) * w
                        den += w
                diffs[metric] = num / den if den else float("nan")
                weights = den
            rows.append({"사건": event, "구간": period, "사건 있는 건수": int(part[event].sum()), "비교 가중": int(weights),
                         "6개월 시장 대비 차이%p": round(diffs["6개월 초과수익률(%)"], 1), "결과 수익률 차이%p": round(diffs["결과 수익률(%)"], 1)})
            total += diffs["6개월 초과수익률(%)"] if diffs["6개월 초과수익률(%)"] == diffs["6개월 초과수익률(%)"] else 0
    table = pd.DataFrame(rows)
    pd.set_option("display.width", 200)
    print(table.to_string(index=False))


if __name__ == "__main__":
    main()
