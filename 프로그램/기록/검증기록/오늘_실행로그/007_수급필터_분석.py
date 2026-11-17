from __future__ import annotations

import json
import random
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from smartmoney import strategy as S
from smartmoney import strategy_backtest as bt
from smartmoney.bear_score import index_series

ROOT = Path(__file__).resolve().parents[3]
DAILY = ROOT.parent / "자료" / "한국투자_일별"
OUT = Path(__file__).with_suffix(".json")


def load_flows():
    result = {}
    for p in DAILY.glob("*.csv"):
        try:
            d = pd.read_csv(p, usecols=["date", "frgn_ntby_tr_pbmn", "orgn_ntby_tr_pbmn"], dtype={"date": str})
            d["date"] = pd.to_datetime(d["date"], format="%Y%m%d", errors="coerce")
            d = d.dropna(subset=["date"]).drop_duplicates("date").set_index("date").sort_index()
            d["합계"] = d["frgn_ntby_tr_pbmn"].fillna(0) + d["orgn_ntby_tr_pbmn"].fillna(0)
            result[p.stem.zfill(6)] = d["합계"]
        except (ValueError, OSError):
            continue
    return result


def signal(flow, day):
    cutoff = pd.Timestamp(day)
    start = cutoff - pd.DateOffset(months=3)
    window = flow.loc[(flow.index > start) & (flow.index <= cutoff)]
    # Require at least 50 observed sessions; otherwise mark unavailable and pass through.
    if len(window) < 50:
        return np.nan
    return float(window.sum())


def main():
    days, skipped = bt.available_days()
    baseline = bt.picks_by_day(S.load("v9 가치"), days, use_cache=True)
    flows = load_flows()
    all_signals = {d: {c: signal(f, d) for c, f in flows.items()} for d in days}
    # B2 ranks only securities with valid three-month observations in that day's historical result population.
    thresholds = {}
    for d in days:
        vals = pd.Series(all_signals[d], dtype=float).dropna()
        thresholds[d] = float(vals.quantile(.20)) if len(vals) else np.nan

    codes = baseline["종목코드"].astype(str).str.zfill(6)
    sums, valid, t20 = [], [], []
    for day, code in zip(baseline["기준일"], codes):
        v = all_signals.get(day, {}).get(code, np.nan)
        sums.append(v)
        valid.append(pd.notna(v))
        t20.append(thresholds.get(day, np.nan))
    baseline = baseline.copy()
    baseline["3개월_기관외국인_순매수"] = sums
    baseline["수급가용"] = valid
    baseline["하위20경계"] = t20
    b1_drop = baseline["수급가용"] & (baseline["3개월_기관외국인_순매수"] <= 0)
    b2_drop = baseline["수급가용"] & (baseline["3개월_기관외국인_순매수"] <= baseline["하위20경계"])
    days0 = days
    indexes, cache = index_series(), {}
    strategy = S.load("v9 가치")
    records = {"기준일": len(days), "제외_옛형식": skipped, "v9추천건": len(baseline),
               "수급가용_추천건": int(sum(valid)), "수급자료가용률": float(np.mean(valid)) if valid else 0,
               "B1제외": int(b1_drop.sum()), "B2제외": int(b2_drop.sum()),
               "B1잔존": int((~b1_drop).sum()), "B2잔존": int((~b2_drop).sum()),
               "경계일별": {d: {"유효모집단": int(pd.Series(all_signals[d], dtype=float).notna().sum()), "하위20경계": thresholds[d]} for d in days}}
    for label, drop in [("v9", pd.Series(False, index=baseline.index)), ("B1", b1_drop), ("B2", b2_drop), ("B1제외분", ~b1_drop), ("B2제외분", ~b2_drop)]:
        frame = baseline.loc[~drop].copy() if label in ("v9", "B1", "B2") else baseline.loc[drop].copy()
        records[label] = {}
        for mode in ("현금", "지수"):
            table, _ = bt.score(strategy, frame, days0, indexes, cache, after_sale=mode)
            records[label][mode] = table.to_dict(orient="records")
    # Random filtering control, matched to each day and filter's observed removal count.
    rng = random.Random(20261117)
    random_scores = {k: [] for k in ("B1", "B2")}
    for label, drop in [("B1", b1_drop), ("B2", b2_drop)]:
        target_counts = baseline.assign(_drop=drop).groupby("기준일")["_drop"].sum().to_dict()
        for rep in range(10):
            chosen = []
            for d, group in baseline.groupby("기준일", sort=False):
                n = int(target_counts.get(d, 0))
                chosen.extend(rng.sample(list(group.index), min(n, len(group))))
            kept = baseline.drop(index=chosen)
            table, _ = bt.score(strategy, kept, days0, indexes, cache, after_sale="지수")
            random_scores[label].append(table.to_dict(orient="records"))
    records["무작위대조_지수_10회"] = random_scores
    records["추천별"] = baseline[["기준일", "종목코드", "종목명", "3개월_기관외국인_순매수", "수급가용", "하위20경계"]].to_dict(orient="records")
    OUT.write_text(json.dumps(records, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in records.items() if k != "추천별" and k != "무작위대조_지수_100회"}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
