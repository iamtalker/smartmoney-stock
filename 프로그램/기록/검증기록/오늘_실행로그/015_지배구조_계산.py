"""015 follow-up: fetch four OpenDART periodic-report indicators and compare them."""
from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from smartmoney.analysis.opendart import _load_corp_codes, _request, load_api_key
from smartmoney.gui_excel import DART_KEY_PATH

DATA = ROOT.parent / "자료"
CORP_PATH = DATA / "OpenDART_회사정보" / "corpCode.zip"
CACHE = DATA / "OpenDART_정기보고서"
OUT = ROOT / "output" / "전략검증" / "하락종목"
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
INPUT = OUT / "추천건_초과수익.csv"
ENDPOINTS = {
    "배당": "alotMatter",
    "최대주주": "hyslrSttus",
    "자기주식": "tesstkAcqsDspsSttus",
    "타법인출자": "otrCprInvstmntSttus",
}


def report_context(day: str) -> tuple[int, str]:
    """Latest period available by 010's conservative statutory-deadline proxy."""
    d = pd.Timestamp(day)
    candidates = [
        (pd.Timestamp(d.year, 3, 31), d.year - 1, "11011"),
        (pd.Timestamp(d.year, 5, 15), d.year, "11013"),
        (pd.Timestamp(d.year, 8, 14), d.year, "11012"),
        (pd.Timestamp(d.year, 11, 14), d.year, "11014"),
    ]
    available = [x for x in candidates if x[0] <= d]
    if available:
        _, year, code = available[-1]
        return year, code
    return d.year - 1, "11014"


def fetch(cache_key: str, corp_code: str, year: int, report_code: str, api_key: str) -> dict:
    path = CACHE / f"{cache_key}_{corp_code}_{year}_{report_code}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    params = urlencode({"crtfc_key": api_key, "corp_code": corp_code,
                        "bsns_year": str(year), "reprt_code": report_code})
    data = _request(f"https://opendart.fss.or.kr/api/{ENDPOINTS[cache_key]}.json?{params}")
    assert isinstance(data, dict)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # Stay well below the per-minute service limit while keeping the whole run practical.
    time.sleep(0.08)
    return data


def number(value) -> float:
    if value is None:
        return np.nan
    s = str(value).strip().replace(",", "").replace("%", "")
    if s in {"", "-", "–", "－", "N/A"}:
        return np.nan
    try:
        return float(s)
    except ValueError:
        return np.nan


def pct_from_rows(rows: list[dict], names: tuple[str, ...]) -> float:
    for row in rows:
        label = re.sub(r"\s+", "", str(row.get("se", "")))
        if any(name in label for name in names):
            val = number(row.get("thstrm"))
            if pd.notna(val):
                return val
    return np.nan


def metrics_for(record: dict, payloads: dict[str, dict]) -> dict:
    div = payloads["배당"].get("list", [])
    owners = payloads["최대주주"].get("list", [])
    treasury = payloads["자기주식"].get("list", [])
    investments = payloads["타법인출자"].get("list", [])

    payout = pct_from_rows(div, ("현금배당성향", "배당성향"))
    dividend_yield = pct_from_rows(div, ("현금배당수익률", "시가배당률"))

    owner_sum = 0.0
    owner_found = False
    for row in owners:
        relation = str(row.get("relate", ""))
        if any(token in relation for token in ("최대주주", "특수관계인", "친인척")):
            val = number(row.get("trmend_posesn_stock_qota_rt"))
            if pd.notna(val):
                owner_sum += val
                owner_found = True

    total_treasury = np.nan
    if treasury:
        totals = [r for r in treasury if "총계" in str(r.get("acqs_mth3", ""))]
        chosen = totals if totals else treasury
        amounts = [number(r.get("trmend_qy")) for r in chosen if str(r.get("stock_knd", "")) in {"보통주", "우선주"}]
        amounts = [x for x in amounts if pd.notna(x)]
        if amounts:
            total_treasury = float(sum(amounts))
    cap = number(record.get("추천일 시총(억원)"))
    price = number(record.get("기준가"))
    issued_implied = cap * 100_000_000 / price if cap > 0 and price > 0 else np.nan
    treasury_pct = total_treasury / issued_implied * 100 if pd.notna(total_treasury) and issued_implied > 0 else np.nan

    inv_rows = [r for r in investments if str(r.get("inv_prm", "")).strip() not in {"", "총계", "합계"}]
    inv_count = len(inv_rows) if investments else np.nan
    book_value = sum(x for x in (number(r.get("trmend_blce_acntbk_amount")) for r in inv_rows) if pd.notna(x)) if investments else np.nan
    pbr = number(record.get("추천일 PBR"))
    equity_won = cap / pbr * 100_000_000 if cap > 0 and pbr > 0 else np.nan
    inv_equity_pct = book_value / equity_won * 100 if pd.notna(book_value) and equity_won > 0 else np.nan

    return {
        "배당성향%": payout,
        "시가배당률%": dividend_yield,
        "최대주주·특수관계인 지분율%": owner_sum if owner_found else np.nan,
        "자기주식 비율%": treasury_pct,
        "타법인 출자 건수": inv_count,
        "타법인 출자 장부가/자기자본%": inv_equity_pct,
    }


def mann_whitney_p(a, b) -> float:
    a = pd.Series(a).dropna().astype(float)
    b = pd.Series(b).dropna().astype(float)
    n1, n2 = len(a), len(b)
    n = n1 + n2
    if not n1 or not n2:
        return np.nan
    joined = pd.concat([a, b], ignore_index=True)
    rank_sum = float(joined.rank(method="average").iloc[:n1].sum())
    u = rank_sum - n1 * (n1 + 1) / 2
    ties = joined.value_counts().to_numpy(dtype=float)
    tie_sum = float(((ties ** 3) - ties).sum())
    variance = n1 * n2 / 12 * ((n + 1) - tie_sum / (n * (n - 1))) if n > 1 else 0
    if variance <= 0:
        return 1.0
    z = max(abs(u - n1 * n2 / 2) - 0.5, 0) / math.sqrt(variance)
    return math.erfc(z / math.sqrt(2))


def compare(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    candidates = [
        "추천일 순현금/시총%", "추천일 PBR", "추천일 log10시총", "추천일 지주회사", "시장(코스닥=1)",
        "배당성향%", "시가배당률%", "최대주주·특수관계인 지분율%", "자기주식 비율%",
        "타법인 출자 건수", "타법인 출자 장부가/자기자본%",
    ]
    ab = df[(df["구간"] == "A+B") & df["분위"].isin(["승자", "패자"])]
    rows = []
    for metric in candidates:
        win = ab.loc[ab["분위"] == "승자", metric].dropna()
        lose = ab.loc[ab["분위"] == "패자", metric].dropna()
        if min(len(win), len(lose)) < 5:
            continue
        q75, q25 = pd.concat([win, lose]).quantile([.75, .25])
        scale = float(q75 - q25)
        delta = float(win.median() - lose.median())
        rows.append({"지표": metric, "승자 n": len(win), "승자 중앙값": float(win.median()),
                     "패자 n": len(lose), "패자 중앙값": float(lose.median()),
                     "중앙값 차이(승자-패자)": delta,
                     "A+B 맨-휘트니 p": mann_whitney_p(win, lose),
                     "표준화 차이": abs(delta) / scale if scale else 0.0})
    comparison = pd.DataFrame(rows).sort_values("표준화 차이", ascending=False).reset_index(drop=True)
    checks = []
    for _, picked in comparison.head(2).iterrows():
        metric = picked["지표"]
        c = df[(df["구간"] == "C") & df[metric].notna()]
        wm, lm = picked["승자 중앙값"], picked["패자 중앙값"]
        threshold = (wm + lm) / 2
        signal = c[metric] >= threshold if wm >= lm else c[metric] <= threshold
        high = c.loc[signal, "12개월 초과수익%"].dropna()
        low = c.loc[~signal, "12개월 초과수익%"].dropna()
        p = mann_whitney_p(high, low) if len(high) and len(low) else np.nan
        checks.append({"지표": metric, "방향": "승자 중앙값 쪽", "분할 기준": threshold,
                       "C 신호군 n": len(high), "C 반대군 n": len(low),
                       "C 신호군 초과수익 중앙값": float(high.median()) if len(high) else np.nan,
                       "C 반대군 초과수익 중앙값": float(low.median()) if len(low) else np.nan,
                       "중앙값 차이": float(high.median() - low.median()) if len(high) and len(low) else np.nan,
                       "C 맨-휘트니 p": p,
                       "판정": "확인" if len(high) >= 10 and len(low) >= 10 and high.median() > low.median() and p < .05 else "불통과"})
    return comparison, pd.DataFrame(checks)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    df = pd.read_csv(INPUT, encoding="utf-8-sig", dtype={"종목코드": str})
    corp_map = _load_corp_codes("", CORP_PATH)
    api_key = load_api_key(DART_KEY_PATH)
    if not api_key:
        raise RuntimeError(f"OpenDART 키가 비었습니다 (현재 폴더 기준 경로: {DART_KEY_PATH.resolve()}).")

    # One response per unique company/report tuple; cache content contains no key.
    contexts = {}
    for row in df.to_dict("records"):
        code = str(row["종목코드"]).zfill(6)
        corp = corp_map.get(code, {}).get("corp_code")
        year, report_code = report_context(row["기준일"])
        contexts[(code, year, report_code)] = corp

    payloads_by_context = {}
    api_stats = {name: {"요청": 0, "status_000": 0, "status_013": 0, "기타": 0, "캐시": 0} for name in ENDPOINTS}
    for (code, year, report_code), corp in sorted(contexts.items()):
        payloads = {}
        for name in ENDPOINTS:
            path = CACHE / f"{name}_{corp}_{year}_{report_code}.json" if corp else None
            cached = bool(path and path.exists())
            if not corp:
                data = {"status": "LOCAL_NO_CORP_CODE", "message": "로컬 회사코드 없음", "list": []}
            else:
                data = fetch(name, corp, year, report_code, api_key)
            stat = api_stats[name]
            stat["요청"] += 1
            if cached:
                stat["캐시"] += 1
            status = data.get("status")
            if status == "000":
                stat["status_000"] += 1
            elif status == "013":
                stat["status_013"] += 1
            else:
                stat["기타"] += 1
            payloads[name] = data
        payloads_by_context[(code, year, report_code)] = payloads

    new_metrics = []
    for row in df.to_dict("records"):
        code = str(row["종목코드"]).zfill(6)
        year, report_code = report_context(row["기준일"])
        new_metrics.append(metrics_for(row, payloads_by_context[(code, year, report_code)]))
    metrics = pd.DataFrame(new_metrics)
    for col in metrics:
        df[col] = metrics[col]

    comparison, checks = compare(df)
    df.to_csv(OUT / "추천건_초과수익_지배구조.csv", index=False, encoding="utf-8-sig")
    comparison.to_csv(OUT / "A_B_지배구조_선택지표.csv", index=False, encoding="utf-8-sig")
    checks.to_csv(OUT / "C_지배구조_선택지표_검증.csv", index=False, encoding="utf-8-sig")
    (OUT / "지배구조_API_성공률.json").write_text(json.dumps(api_stats, ensure_ascii=False, indent=2), encoding="utf-8")

    coverage = []
    for metric in metrics.columns:
        coverage.append({"지표": metric, "값 있음": int(df[metric].notna().sum()), "대상": len(df),
                         "성공률%": df[metric].notna().mean() * 100})
    pd.DataFrame(coverage).to_csv(OUT / "지배구조_지표_성공률.csv", index=False, encoding="utf-8-sig")
    print("API stats:")
    print(pd.DataFrame(api_stats).T.to_string())
    print("\nMetric coverage:")
    print(pd.DataFrame(coverage).to_string(index=False))
    print("\nA+B comparison:")
    print(comparison.to_string(index=False))
    print("\nC validation:")
    print(checks.to_string(index=False))


if __name__ == "__main__":
    main()
