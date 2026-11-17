"""v9 추천의 12개월 성과와 하락 추적용 원자료 생성기 (보고용, 규칙 변경 없음)."""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import strategy as S
from smartmoney.analysis.tracking import _closes
from smartmoney.strategy_backtest import available_days, picks_by_day

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "output" / "전략검증" / "하락종목"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    # SPECS contains generation templates, not the persisted executable strategy.
    # Using its template signature loaded a stale 750-row cache (10 picks on all 75 days).
    strategy = S.load("v9 가치")
    days, skipped = available_days()
    picks = picks_by_day(strategy, days)
    picks = picks[picks["기준일"].isin(days)].copy()
    prices = {}
    rows = []
    for _, row in picks.iterrows():
        code, start = str(row["종목코드"]).zfill(6), pd.Timestamp(row["기준일"])
        if code not in prices:
            prices[code] = _closes(code)
        closes, breaks = prices[code]
        series = pd.Series({pd.Timestamp(d): p for d, p in closes}).sort_index()
        base = float(row["기준가(원)"])
        future = series.loc[start + pd.Timedelta(days=1):]
        at12 = series.loc[start + pd.Timedelta(days=365):]
        if len(at12) == 0:
            continue
        p12 = float(at12.iloc[0])
        trough = future.idxmin() if len(future) else start
        minp = float(future.min()) if len(future) else base
        lastp = float(series.iloc[-1]) if len(series) else base
        target = row.get("매도1")
        rows.append({"기준일": row["기준일"], "종목코드": code, "종목명": row["종목명"], "시장": row["시장"],
                     "기준가": base, "12개월 종가": p12, "12개월 수익률%": (p12/base-1)*100,
                     "바닥일": trough.strftime("%Y-%m-%d"), "바닥 수익률%": (minp/base-1)*100,
                     "현재 수익률%": (lastp/base-1)*100, "기준가 회복": bool(lastp >= base),
                     "1차 매도가": target, "1차 매도 도달": bool(pd.notna(target) and (future >= float(target)).any()),
                     "자료 단절일": ",".join(str(x) for x in breaks if x > start.date())})
    result = pd.DataFrame(rows)
    result.to_csv(OUT / "추천건_가격성과.csv", index=False, encoding="utf-8-sig")
    if len(result):
        # Market-relative ranking is intentionally left for the full analysis; this file is raw price output.
        result["12개월 수익률 순위 구간(시장 조정 전)"] = "중간"
        low, high = result["12개월 수익률%"].quantile(.25), result["12개월 수익률%"].quantile(.75)
        result.loc[result["12개월 수익률%"] <= low, "12개월 수익률 순위 구간(시장 조정 전)"] = "하위25%"
        result.loc[result["12개월 수익률%"] >= high, "12개월 수익률 순위 구간(시장 조정 전)"] = "상위25%"
        result.to_csv(OUT / "분위표.csv", index=False, encoding="utf-8-sig")
    print(f"추천 {len(picks)}, 12개월 계산 {len(result)}, 자료없음 기준일 {len(skipped)}")


if __name__ == "__main__":
    main()
