"""026 preregistered alert study; local archived data only."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from smartmoney import bear_score
from smartmoney.analysis.tracking import _closes
from smartmoney.analysis.opendart import (
    _load_corp_codes, _operating_income_items, _revenue_items, _sum_field,
)

LOG = Path(__file__).resolve().parent
FIN = ROOT.parent / "자료" / "OpenDART_재무"
CORP_ZIP = ROOT.parent / "자료" / "OpenDART_회사정보" / "corpCode.zip"
AS_OF = pd.Timestamp("2026-09-30")
SEED = 2601120
BOOTSTRAPS = 5000
REPORT_ORDER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}


def load_inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype=str, encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    assert len(picks) == 537 and picks["기준일"].nunique() == 63 and len(days) == 75
    prices = {}
    for code in sorted(picks["종목코드"].unique()):
        closes, breaks = _closes(code)
        series = pd.Series({pd.Timestamp(d): float(c) for d, c in closes
                            if pd.Timestamp(d) <= AS_OF}).sort_index()
        prices[code] = (series, [pd.Timestamp(b) for b in breaks])
    kospi = {name: s.loc[s.index <= AS_OF] for name, s in bear_score.index_series().items()}["코스피"]
    return days, picks, prices, kospi


def archived_reports(corp, before):
    """Only archived filing rows with receipt strictly before recommendation date."""
    reports = {}
    for path in FIN.glob(f"{corp}_*_*.json.gz"):
        match = re.fullmatch(r"(\d{8})_(\d{4})_(11011|11012|11013|11014)_(CFS|OFS)\.json\.gz", path.name)
        if not match:
            continue
        _, ys, rc, fs = match.groups()
        year = int(ys)
        try:
            payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError, gzip.BadGzipFile):
            continue
        rows = []
        receipts = []
        for row in payload.get("list", []):
            receipt = str(row.get("rcept_no", ""))
            if re.fullmatch(r"\d{14}", receipt):
                receipt_date = pd.Timestamp(receipt[:8])
                receipts.append(receipt_date)
                if receipt_date < before:
                    rows.append(row)
        # Files are a single report receipt. Reject mixed-receipt/correction aggregates.
        if rows and len(set(receipts)) == 1:
            reports[(year, rc, fs)] = (min(receipts), rows)
    return reports


def value(items, field):
    return _sum_field(items, field)


def quarter_value(reports, year, rc, fs, metric):
    current = reports.get((year, rc, fs))
    prior = reports.get((year - 1, rc, fs))
    if current is None or prior is None:
        return None, None
    getter = _revenue_items if metric == "revenue" else _operating_income_items
    cur_rows, old_rows = current[1], prior[1]
    if rc == "11013":  # Q1 is a standalone quarter in quarterly reports.
        a = value(getter(cur_rows), "thstrm_amount")
        b = value(getter(old_rows), "thstrm_amount")
    elif rc in ("11012", "11014"):
        # OpenDART thstrm_amount is the standalone Q2/Q3 value; add_amount is YTD.
        a, b = value(getter(cur_rows), "thstrm_amount"), value(getter(old_rows), "thstrm_amount")
    else:  # Q4 = annual total less 3Q YTD, on both fiscal years.
        c3, o3 = reports.get((year, "11014", fs)), reports.get((year - 1, "11014", fs))
        if not c3 or not o3:
            return None, None
        annual_dt = current[0]
        if c3[0] >= annual_dt or o3[0] >= prior[0]:
            return None, None
        ca, oa = value(getter(cur_rows), "thstrm_amount"), value(getter(old_rows), "thstrm_amount")
        cq, oq = value(getter(c3[1]), "thstrm_add_amount"), value(getter(o3[1]), "thstrm_add_amount")
        a, b = (ca - cq, oa - oq) if None not in (ca, oa, cq, oq) else (None, None)
    return a, b


def eligible_basis(reports, before):
    choices = [(y, REPORT_ORDER[rc], rc, fs, v[0]) for (y, rc, fs), v in reports.items() if v[0] < before]
    if not choices:
        return None, []
    latest = max((y, q) for y, q, rc, fs, dt in choices)
    for fs in ("CFS", "OFS"):
        eligible = {(y, rc, basis): v for (y, rc, basis), v in reports.items()
                    if basis == fs and v[0] < before}
        candidates = sorted((y, REPORT_ORDER[rc], rc) for y, rc, basis in eligible)
        if candidates and candidates[-1][:2] == latest:
            return fs, eligible
    return None, []


def classify(reports, before):
    fs, eligible = eligible_basis(reports, before)
    if fs is None or not eligible:
        return {"status": "unknown", "reason": "no eligible statements", "signal": None}
    latest = max((y, REPORT_ORDER[rc]) for y, rc, basis in eligible)
    prev_year, latest_q = latest
    if latest_q == 4:
        prev_q = 3
    elif latest_q == 3:
        prev_q = 2
    elif latest_q == 2:
        prev_q = 1
    else:
        prev_year, prev_q = prev_year - 1, 4
    q_to_rc = {q: rc for rc, q in REPORT_ORDER.items()}
    last_two = [(prev_year, prev_q), latest]
    if (prev_year, q_to_rc[prev_q], fs) not in eligible:
        return {"status": "unknown", "reason": "missing immediate prior fiscal quarter", "signal": None, "fs": fs}
    pairs = []
    for year, quarter in last_two:
        rc = q_to_rc[quarter]
        rev, prev_rev = quarter_value(eligible, year, rc, fs, "revenue")
        op, prev_op = quarter_value(eligible, year, rc, fs, "op")
        vals = (rev, prev_rev, op, prev_op)
        if any(x is None or not math.isfinite(x) for x in vals) or rev <= 0 or prev_rev <= 0:
            return {"status": "unknown", "reason": f"missing/nonpositive comparable metric {year}-{rc}",
                    "fs": fs, "quarters": [f"{y}-{q_to_rc[q]}" for y, q in last_two], "signal": None}
        pairs.append(vals)
    rev_down = all(a < b for a, b, _, _ in pairs)
    margin_down = all(op / rev < oldop / oldrev for rev, oldrev, op, oldop in pairs)
    return {"status": "known", "reason": "", "fs": fs,
            "quarters": [f"{y}-{q_to_rc[q]}" for y, q in last_two],
            "signal": bool(rev_down and margin_down),
            "revenue_yoy_down": [bool(a < b) for a, b, _, _ in pairs],
            "margin_yoy_down": [bool(op / rev < oldop / oldrev) for rev, oldrev, op, oldop in pairs]}


def fwd(code, base, months, kospi, prices):
    target = base + pd.DateOffset(months=months)
    if target > AS_OF:
        return None, None, None
    series, breaks = prices.get(code, (pd.Series(dtype=float), []))
    if series.empty or any(base < b <= target for b in breaks):
        return None, None, None
    pb, pt = series[series.index <= base], series[series.index <= target]
    kb, kt = kospi[kospi.index <= base], kospi[kospi.index <= target]
    if any(x.empty for x in (pb, pt, kb, kt)):
        return None, None, None
    if any((a - b.index[-1]).days > 7 for a, b in ((base, pb), (target, pt), (base, kb), (target, kt))):
        return None, None, None
    ret = (pt.iloc[-1] / pb.iloc[-1] - 1) * 100
    idx = (kt.iloc[-1] / kb.iloc[-1] - 1) * 100
    return float(ret), float(idx), float(ret - idx)


def boot_diff(g, col="x12", mode="ticker", reps=BOOTSTRAPS):
    rng = np.random.default_rng(SEED)
    diff = float(g.loc[g.signal, col].mean() - g.loc[~g.signal, col].mean())
    vals = []
    if mode == "ticker":
        grouped = g.groupby(["signal", "종목코드"])[col].agg(["sum", "count"])
        sides = {}
        for side in (True, False):
            z = grouped.loc[side]
            sides[side] = (z["sum"].to_numpy(float), z["count"].to_numpy(float))
        fs, us = sides[True]; fu, uu = sides[False]
        sample_f = rng.integers(0, len(fs), size=(reps, len(fs)))
        sample_u = rng.integers(0, len(fu), size=(reps, len(fu)))
        a = fs[sample_f].sum(axis=1) / us[sample_f].sum(axis=1)
        b = fu[sample_u].sum(axis=1) / uu[sample_u].sum(axis=1)
        vals = a-b
    else:
        blocks = {key: sub for key, sub in g.groupby("기준월")}
        keys = sorted(blocks)
        for _ in range(reps):
            sample = pd.concat([blocks[x] for x in rng.choice(keys, len(keys), replace=True)])
            a, b = sample[sample.signal], sample[~sample.signal]
            if len(a) and len(b):
                vals.append(a[col].mean() - b[col].mean())
    lo, hi = np.quantile(vals, [0.025, 0.975]) if len(vals) else (np.nan, np.nan)
    return {"차이_경고-비경고_pp": round(diff, 4), "95%CI": [round(float(lo), 4), round(float(hi), 4)],
            "reps": len(vals), "seed": SEED, "block": mode}


def summarize(frame, signal_col):
    matured = frame[frame["x12"].notna()].copy()
    known = matured[matured[signal_col].notna()].copy()
    if known.empty:
        return {"matured": len(matured), "known": 0, "coverage_pct": 0}
    known["signal"] = known[signal_col].astype(bool)
    out = {"matured": len(matured), "known": len(known),
           "coverage_pct": round(100 * len(known) / len(matured), 2),
           "flagged_rows": int(known.signal.sum()), "unflagged_rows": int((~known.signal).sum()),
           "flagged_tickers": int(known.loc[known.signal, "종목코드"].nunique()),
           "unflagged_tickers": int(known.loc[~known.signal, "종목코드"].nunique()),
           "flagged_mean_x12": round(float(known.loc[known.signal, "x12"].mean()), 4) if known.signal.any() else None,
           "unflagged_mean_x12": round(float(known.loc[~known.signal, "x12"].mean()), 4) if (~known.signal).any() else None,
           "flagged_median_x12": round(float(known.loc[known.signal, "x12"].median()), 4) if known.signal.any() else None,
           "unflagged_median_x12": round(float(known.loc[~known.signal, "x12"].median()), 4) if (~known.signal).any() else None,
           "flagged_hit_pct": round(100 * float((known.loc[known.signal, "x12"] < 0).mean()), 2) if known.signal.any() else None,
           "unflagged_hit_pct": round(100 * float((known.loc[~known.signal, "x12"] < 0).mean()), 2) if (~known.signal).any() else None}
    if known.signal.any() and (~known.signal).any():
        out["ticker_bootstrap"] = boot_diff(known)
        out["calendar_month_block_sensitivity"] = boot_diff(known, mode="month")
        out["gate"] = bool(out["coverage_pct"] >= 70 and out["flagged_rows"] >= 20 and
                           out["unflagged_rows"] >= 20 and out["flagged_tickers"] >= 8 and
                           out["unflagged_tickers"] >= 8 and
                           out["flagged_mean_x12"] - out["unflagged_mean_x12"] <= -5 and
                           (out["ticker_bootstrap"]["95%CI"][1] < 0))
    else:
        out["gate"] = False
    return out


def synthetic_check():
    def put(d, y, q, rev, op, ytd_rev=None, ytd_op=None, day="20250515"):
        rc = {1:"11013",2:"11012",3:"11014",4:"11011"}[q]
        rows = [{"account_nm":"매출액", "account_id":"ifrs-full_Revenue", "sj_div":"IS", "thstrm_amount":str(rev), "thstrm_add_amount":str(ytd_rev if ytd_rev is not None else rev)},
                {"account_nm":"영업이익", "account_id":"dart_OperatingIncomeLoss", "sj_div":"IS", "thstrm_amount":str(op), "thstrm_add_amount":str(ytd_op if ytd_op is not None else op)}]
        d[(y,rc,"CFS")] = (pd.Timestamp(day), rows)

    def make(single=False):
        d={}
        for y,q,r,o in [(2023,3,100,20),(2023,4,100,20),(2024,1,100,20),(2024,2,110,22),(2025,1,90,9),(2025,2,100 if single else 90,21 if single else 8)]: put(d,y,q,r,o)
        put(d,2024,4,500,50,day="20250516")
        return d
    assert classify(make(),pd.Timestamp("2025-06-01"))["signal"] is True
    assert classify(make(True),pd.Timestamp("2025-06-01"))["signal"] is False
    missing=make(); del missing[(2025,"11012","CFS")]
    assert classify(missing,pd.Timestamp("2025-06-01"))["status"] == "unknown"
    q4future={}; put(q4future,2025,4,500,50,day="20260515"); put(q4future,2025,3,390,39,390,39,day="20260601")
    q4future[(2024,"11011","CFS")]=q4future.get((2024,"11011","CFS"),(pd.Timestamp("2025-05-15"),[]))
    q4future[(2024,"11014","CFS")]=(pd.Timestamp("2025-06-02"),q4future[(2025,"11014","CFS")][1])
    assert quarter_value(q4future,2025,"11011","CFS","revenue")[0] is None
    same=make(); same[(2025,"11012","CFS")]=(pd.Timestamp("2025-06-01"),same[(2025,"11012","CFS")][1])
    assert classify(same,pd.Timestamp("2025-06-01"))["status"] == "unknown"
    fs, keys=eligible_basis(make(),pd.Timestamp("2025-06-01"))
    assert fs=="CFS" and max((y,REPORT_ORDER[rc]) for y,rc,basis in keys)==(2025,2)
    qdata={}; put(qdata,2025,2,50,5,150,15); put(qdata,2024,2,55,8,165,20)
    assert quarter_value(qdata,2025,"11012","CFS","revenue")== (50.0,55.0)
    qdata={}; put(qdata,2025,3,60,6,210,21); put(qdata,2024,3,65,9,230,29)
    assert quarter_value(qdata,2025,"11014","CFS","revenue")== (60.0,65.0)
    qdata={}; put(qdata,2025,4,500,50,day="20250515"); put(qdata,2024,4,440,44,day="20240515"); put(qdata,2025,3,390,39,390,39,day="20250415"); put(qdata,2024,3,350,35,350,35,day="20240415")
    assert quarter_value(qdata,2025,"11011","CFS","revenue")== (110.0,90.0)
    return {"known_flagged_case":"pass","single_decline_unflagged":"pass","missing_immediate_prior_unknown":"pass",
            "older_period_later_receipt":"pass","same_day_excluded":"pass","actual_q2_q3_values":"pass","q4_annual_less_q3_ytd":"pass"}


def main():
    days, picks, prices, kospi = load_inputs()
    corp_map = _load_corp_codes("", CORP_ZIP)
    rows = []
    cache = {}
    report_cache = {}
    for i, rec in enumerate(picks.to_dict("records"), 1):
        code, date = rec["종목코드"], pd.Timestamp(rec["기준일"])
        corp = corp_map.get(code, {}).get("corp_code")
        if corp and corp not in report_cache:
            report_cache[corp] = archived_reports(corp, date)
        if corp and (corp, date) not in cache:
            cache[(corp, date)] = classify(report_cache[corp], date)
        else:
            reports = {}
        sig = cache.get((corp, date), {"status":"unknown", "reason":"no corp mapping", "signal":None})
        ret, idx, excess = fwd(code, date, 12, kospi, prices)
        rows.append({**rec, **sig, "ticker": code, "return12": ret, "kospi12": idx, "x12": excess,
                     "soop": code == "067160"})
        if i % 50 == 0:
            print(f"rows {i}/{len(picks)}", flush=True)
    frame = pd.DataFrame(rows)
    frame["기준월"] = frame["기준일"].str.slice(0, 7)
    # Merge strictly on fixed recommendation identity; preserve all source rows.
    assert len(frame) == len(picks) and not frame.duplicated(["기준일", "종목코드"]).any()
    frame.to_csv(LOG / "026_추천별_신호성과.csv", index=False, encoding="utf-8-sig")
    frame["signal_proxy"] = frame["signal"]
    matured = frame[frame.x12.notna()].copy()
    no_soop = matured[~matured.soop].copy()
    result = {"as_of":"2026-09-30", "rows":len(frame), "tickers":int(frame.종목코드.nunique()),
              "recommendation_dates":int(frame.기준일.nunique()), "synthetic":synthetic_check(),
              "archive": {"path":str(FIN), "files":sum(1 for _ in FIN.glob("*.json.gz")),
                          "read_mechanism":"local gzip OpenDART JSON; rcept_no strictly earlier than pick date",
                          "segment_data":"core segment metric availability not separately exposed in OpenDART statement cache; segment alert not tested"},
              "status_counts":frame.status.value_counts(dropna=False).to_dict(),
              "unknown_reasons":frame.loc[frame.status.eq("unknown"),"reason"].value_counts().to_dict(),
              "all_rows_known":int(frame.status.eq("known").sum()),
              "all_rows_flagged":int(frame.loc[frame.status.eq("known"),"signal"].eq(True).sum()),
              "all_rows_unflagged":int(frame.loc[frame.status.eq("known"),"signal"].eq(False).sum()),
              "matured_all_in":len(matured), "matured_ex_soop":len(no_soop),
              "proxy_discovery_2022_and_earlier": summarize(frame[(frame.기준일 <= "2022-12-31") & ~frame.soop], "signal"),
              "proxy_2023_separate": summarize(frame[frame.기준일.str.startswith("2023") & ~frame.soop], "signal"),
              "proxy_holdout_ex_soop":summarize(no_soop[(no_soop.기준일 >= "2024-01-01")], "signal"),
              "proxy_holdout_all_in_sensitivity":summarize(matured[matured.기준일 >= "2024-01-01"], "signal"),
              "proxy_all_rows_ex_soop":summarize(frame[~frame.soop],"signal"),
              "proxy_all_rows_including_soop":summarize(frame,"signal"),
              "data_limitations":["Current local archive retains one response per company/year/report/basis; receipt-time eligibility does not recover overwritten prior versions.",
                                   "The core-segment series is not independently available as a comparable historical company-specific quarterly archive.",
                                   "Return and market calculations reuse the vetted 019 forward-return definition and 2026-09-30 cap."]}
    # The written signal is explicitly consolidated proxy; expose named field for summary code.
    frame["signal"] = frame["signal"].where(frame.status.eq("known"), None)
    frame.to_csv(LOG / "026_추천별_신호성과.csv", index=False, encoding="utf-8-sig")
    (LOG / "026_결과.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k not in ("data_limitations",)}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
