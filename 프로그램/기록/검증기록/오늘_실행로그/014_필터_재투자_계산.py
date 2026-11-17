"""Re-evaluate 007/012 filters with the 013 N=10 lump-sum reinvestment model."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
sys.path.insert(0, str(ROOT / "src"))
from smartmoney import bear_score
from smartmoney.analysis.tracking import _closes
from smartmoney.portfolio_reinvest import index_hold

END = pd.Timestamp("2026-09-30")


def fixed_inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    indexes = {name: series.loc[series.index <= END] for name, series in bear_score.index_series().items()}
    cache = {}
    for code in sorted(picks["종목코드"].unique()):
        closes, breaks = _closes(code)
        cache[code] = ([(day, close) for day, close in closes if pd.Timestamp(day) <= END], breaks)
    return days, picks, indexes, cache


def filter_frames(picks):
    key = ["기준일", "종목코드"]
    feat = pd.read_csv(LOG / "012_품질필터_지표.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    feat["종목코드"] = feat["종목코드"].str.zfill(6)
    quality = picks[key].merge(feat, on=key, how="left", validate="one_to_one")
    qdata = json.loads((LOG / "012_품질필터_결과.json").read_text(encoding="utf-8"))
    cuts = {d: v["boundary"] for d, v in qdata["F3_population"]["coverage"].items()}
    quality["F1"] = quality["F점수"].isna() | (quality["F점수_항목수"] < 7) | (quality["F점수"] >= 5)
    quality["F2"] = quality["1원테스트"].isna() | (quality["1원테스트"] >= 1)
    quality["F3"] = quality["발생액비율(%)"].isna() | (quality["발생액비율(%)"] < quality["기준일"].map(cuts))
    quality["F4"] = quality["일회성의심"].isna() | ~quality["일회성의심"].fillna(False)

    flow_data = json.loads((LOG / "007_수급필터_분석.json").read_text(encoding="utf-8"))
    flow = pd.DataFrame(flow_data["추천별"])
    flow["종목코드"] = flow["종목코드"].astype(str).str.zfill(6)
    flow = picks[key].merge(flow[key + ["3개월_기관외국인_순매수", "수급가용", "하위20경계"]], on=key,
                            how="left", validate="one_to_one")
    flow["B1"] = ~flow["수급가용"].fillna(False) | (flow["3개월_기관외국인_순매수"] > 0)
    flow["B2"] = ~flow["수급가용"].fillna(False) | (flow["3개월_기관외국인_순매수"] > flow["하위20경계"])
    result = {"v9": picks.copy()}
    for name in ("F1", "F2", "F3", "F4"):
        result[name] = picks.loc[quality[name].to_numpy()].copy()
    for name in ("B1", "B2"):
        result[name] = picks.loc[flow[name].to_numpy()].copy()
    return result, {name: int(len(frame)) for name, frame in result.items()}


def return_12m(row, cache):
    """V9 50/50 target sales; mark unsold portions at the last close on/before 12 months."""
    day = pd.Timestamp(row["기준일"])
    cutoff = day + pd.DateOffset(months=12)
    if cutoff > END:
        return None
    code = str(row["종목코드"]).zfill(6)
    closes, breaks = cache.get(code, ([], []))
    if not closes or any(pd.Timestamp(b) > day for b in breaks):
        return None
    series = pd.Series({pd.Timestamp(d): float(c) for d, c in closes}).sort_index()
    segment = series.loc[(series.index >= day) & (series.index <= cutoff)]
    if segment.empty or segment.index[-1] < cutoff - pd.Timedelta(days=7):
        return None
    base = row.get("기준가(원)")
    if pd.isna(base) or float(base) <= 0:
        return None
    line1, line2 = float(row["매도1"]), float(row["매도2"])
    sold_returns, sold = 0.0, [False, False]
    for price in segment:
        for idx, line in enumerate((line1, line2)):
            if not sold[idx] and price >= line:
                sold_returns += 0.5 * (float(price) / float(base)) * (1 - 0.0025)
                sold[idx] = True
    end_price = float(segment.iloc[-1])
    remaining = 0.5 * sum(not x for x in sold)
    gross_multiple = sold_returns + remaining * end_price / float(base)
    return gross_multiple * (1 - 0.0025) - 1


def median_range(frame, key):
    s = pd.Series([r[key] for r in frame], dtype="float64")
    return {"중앙값": round(float(s.median()), 2), "최저": round(float(s.min()), 2), "최고": round(float(s.max()), 2)}


def main():
    days, picks, indexes, cache = fixed_inputs()
    frames, counts = filter_frames(picks)
    starts = days[:57]
    per_filter, daily_rows = {}, []
    for name, frame in frames.items():
        rows = []
        for start in starts:
            stock = bear_score.portfolio_reinvest(days, frame, indexes, cache, start, 10, False)
            idx = index_hold(days, indexes, start, False)
            row = {"시작일": start, "CAGR%": stock["CAGR%"], "MDD%": stock["MDD%"],
                   "평균 보유 종목 수": stock["평균 보유 종목 수"], "코스피 CAGR%": idx["CAGR%"], "코스피 MDD%": idx["MDD%"]}
            rows.append(row)
            daily_rows.append({"필터": name, **row})
        per_filter[name] = rows

    baseline = per_filter["v9"]
    base_cagr = np.array([r["CAGR%"] for r in baseline])
    base_mdd = np.array([r["MDD%"] for r in baseline])
    base_hold = np.array([r["평균 보유 종목 수"] for r in baseline])
    summaries = {}
    for name, rows in per_filter.items():
        cagr = np.array([r["CAGR%"] for r in rows])
        mdd = np.array([r["MDD%"] for r in rows])
        hold = np.array([r["평균 보유 종목数"] if "平均保有" in r else r["평균 보유 종목 수"] for r in rows])
        idx_cagr = np.array([r["코스피 CAGR%"] for r in rows])
        idx_mdd = np.array([r["코스피 MDD%"] for r in rows])
        better_pct = float((cagr > base_cagr).mean() * 100)
        summary = {"추천건": counts[name], "잔존율%": round(counts[name] / len(picks) * 100, 1),
                   "CAGR%": median_range(rows, "CAGR%"), "MDD%": median_range(rows, "MDD%"),
                   "평균보유종목수": round(float(np.median(hold)), 2),
                   "CAGR_시작점_v9초과%": round(better_pct, 1),
                   "CAGR중앙값_대_v9_p": round(float(np.median(cagr) - np.median(base_cagr)), 2),
                   "MDD중앙값_대_v9_p": round(float(np.median(mdd) - np.median(base_mdd)), 2),
                   "평균보유_대_v9": round(float(np.median(hold) - np.median(base_hold)), 2),
                   "동일기간_코스피_CAGR%": median_range(rows, "코스피 CAGR%"),
                   "동일기간_코스피_MDD%": median_range(rows, "코스피 MDD%")}
        if name == "v9":
            summary.update({"기준①": "기준", "기준②": "기준", "기준③": "기준", "기준④": "기준"})
        else:
            c1 = better_pct >= 60
            c2 = float(np.median(mdd)) >= float(np.median(base_mdd)) - 2
            c3 = counts[name] / len(picks) >= 0.70
            pick_returns = []
            for _, r in picks.iterrows():
                value = return_12m(r, cache)
                pick_returns.append(value)
            outcome = picks[["기준일", "종목코드"]].copy()
            outcome["수익12m"] = pick_returns
            kept_keys = set(zip(frames[name]["기준일"], frames[name]["종목코드"]))
            kept = outcome[outcome.apply(lambda x: (x["기준일"], x["종목코드"]) in kept_keys, axis=1)]["수익12m"].dropna()
            dropped = outcome[~outcome.apply(lambda x: (x["기준일"], x["종목코드"]) in kept_keys, axis=1)]["수익12m"].dropna()
            c4 = bool(len(kept) and len(dropped) and dropped.mean() < kept.mean())
            summary.update({"기준①": "통과" if c1 else "실패", "기준②": "통과" if c2 else "실패",
                            "기준③": "통과" if c3 else "실패", "기준④": "통과" if c4 else ("미판정(유효표본 없음)" if not len(kept) or not len(dropped) else "실패"),
                            "12개월_잔존평균%": round(float(kept.mean() * 100), 2) if len(kept) else None,
                            "12개월_제외평균%": round(float(dropped.mean() * 100), 2) if len(dropped) else None,
                            "12개월_잔존표본": int(len(kept)), "12개월_제외표본": int(len(dropped))})
        summaries[name] = summary

    out = {"as_of": str(END.date()), "days": len(days), "picks": len(picks), "starts": len(starts),
           "method": "013 portfolio_reinvest N=10 lump sum; 12-month pick returns use 50/50 v9 targets and mark unsold shares at last close at/before 12 months; fees 0.25% per side",
           "summary": summaries}
    (LOG / "014_필터_재투자_결과.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    pd.DataFrame(daily_rows).to_csv(LOG / "014_필터_재투자_시작점별.csv", index=False, encoding="utf-8-sig")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
