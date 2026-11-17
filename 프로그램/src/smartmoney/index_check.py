"""Compare the public market-index history with KIS daily index closes (read-only)."""
from __future__ import annotations

import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.analysis.price import BASE_URL, _get_json
from smartmoney.analysis import kis

START, END = date(2020, 1, 2), date(2026, 11, 16)
INDEXES = {"코스피": "0001", "코스닥": "1001"}


def public_series() -> dict[str, pd.Series]:
    raw = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
    out = {}
    for name, item in raw.items():
        rows = [(pd.Timestamp(str(d)[:10]), float(c)) for d, c in item.get("rows", []) if d and c]
        out[name] = pd.Series(dict(rows)).sort_index()
    return out


def kis_series(name: str, code: str, key: str, secret: str, token: str) -> pd.Series:
    """KIS 업종기간별시세: maximum 10 cursor pages, oldest-first output."""
    from smartmoney.analysis.kis import _call, BASE_URL as KIS_URL
    cursor, start = END, START.strftime("%Y%m%d")
    rows = {}
    for _ in range(60):
        reply = _call("GET", "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", headers={
            "authorization": f"Bearer {token}", "appkey": key, "appsecret": secret,
            "tr_id": "FHKUP03500100", "custtype": "P",
        }, params={"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code,
                   "FID_INPUT_DATE_1": start, "FID_INPUT_DATE_2": cursor.strftime("%Y%m%d"),
                   "FID_PERIOD_DIV_CODE": "D"})
        if str(reply.get("rt_cd")) != "0":
            raise RuntimeError("KIS 지수 조회 오류: " + str(reply.get("msg1", "응답 오류")))
        data = reply.get("output2") or []
        for row in data:
            day, close = row.get("stck_bsop_date"), row.get("bstp_nmix_prpr")
            if day and close:
                rows[pd.Timestamp(datetime.strptime(day, "%Y%m%d"))] = float(close)
        last = (data[-1].get("stck_bsop_date") if data else "")
        if not last or last <= start:
            break
        cursor = datetime.strptime(last, "%Y%m%d").date() - timedelta(days=1)
        time.sleep(.08)
    return pd.Series(rows, name=name).sort_index()


def inspect(name: str, source: pd.Series, other: pd.Series) -> dict:
    source = source.loc[(source.index >= pd.Timestamp(START)) & (source.index <= pd.Timestamp(END))]
    other = other.loc[(other.index >= pd.Timestamp(START)) & (other.index <= pd.Timestamp(END))]
    missing_source, missing_other = sorted(set(source.index) - set(other.index)), sorted(set(other.index) - set(source.index))
    common = source.index.intersection(other.index)
    joined = pd.DataFrame({"public": source.loc[common], "kis": other.loc[common]})
    joined["차이%"] = (joined["public"] / joined["kis"] - 1) * 100
    odd = joined[joined["차이%"].abs() > .5]
    swings = {}
    for label, series in (("공개", source), ("KIS", other)):
        changes = series.pct_change() * 100
        swings[label] = [(idx.strftime("%Y-%m-%d"), float(v)) for idx, v in changes.items() if abs(v) > 8]
    return {"name": name, "missing_source": missing_source, "missing_other": missing_other,
            "odd": odd, "swings": swings, "n": len(common)}


def main() -> None:
    public = public_series()
    key, secret = kis.load_keys()
    if not key or not secret:
        raise RuntimeError("한국투자 API 키가 저장돼 있지 않습니다")
    token = kis.access_token(key, secret)
    outcomes = []
    for name, code in INDEXES.items():
        k = kis_series(name, code, key, secret, token)
        p = public[name]
        outcomes.append(inspect(name, p, k))
    print("독립 출처=한국투자증권 KIS Open API (업종기간별 일봉, 종가). 비교 출처=한국주식데이터")
    for result in outcomes:
        print(f"\n{result['name']}: 공통 {result['n']}일, 공개에만 {len(result['missing_source'])}일, KIS에만 {len(result['missing_other'])}일")
        if result["missing_source"]: print("  공개에만:", ", ".join(x.strftime("%Y-%m-%d") for x in result["missing_source"][:30]))
        if result["missing_other"]: print("  KIS에만:", ", ".join(x.strftime("%Y-%m-%d") for x in result["missing_other"][:30]))
        print(f"  차이 0.5% 초과 {len(result['odd'])}일 (최대 30):")
        for day, row in result["odd"].head(30).iterrows():
            print(f"  {day:%Y-%m-%d}: 공개 {row.public:g}, KIS {row.kis:g}, 차이 {row['차이%']:+.3f}%")
        for label, days in result["swings"].items():
            print(f"  {label} 일간 변동 ±8% 초과 {len(days)}일:", "; ".join(f"{d} {v:+.2f}%" for d,v in days))
        print("  판정:", "일치" if len(result["odd"]) <= 2 else "불일치")


if __name__ == "__main__": main()
