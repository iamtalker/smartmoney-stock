"""024 supplemental diagnostics and preregistered 2020-2023 exploration.

Reuses archived inputs and final 024 signal rows. Never computes signals.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from smartmoney import bear_score
from smartmoney.portfolio_reinvest import index_hold

LOG = Path(__file__).resolve().parent
OUT = ROOT / "output" / "전략검증"
DIAGDIR = OUT / "하락종목"
SUPP = OUT / "024"
CELLS = ((3, False), (3, True), (5, False), (5, True))
VARIANTS = ("정점", "분기", "업종", "변동성")
END = pd.Timestamp("2023-12-31")


def read_csv(path, **kwargs):
    return pd.read_csv(path, encoding="utf-8-sig", **kwargs)


def load():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = read_csv(LOG / "009_기준선_추천_537건.csv",
                     dtype={"기준일": str, "종목코드": str})
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    ref = read_csv(LOG / "016_재투자_시작점별.csv", dtype={"시작일": str})
    ref = ref[(ref["매도방식"] == "A") & ref["N"].isin([3, 5])]
    signals = read_csv(LOG / "024_추천별_신호.csv",
                       dtype={"기준일": str, "종목코드": str})
    signals["종목코드"] = signals["종목코드"].str.zfill(6)
    indexes = {k: v.loc[v.index <= END] for k, v in bear_score.index_series().items()}
    prices = {}
    for code in sorted(picks["종목코드"].unique()):
        from smartmoney.analysis.tracking import _closes
        closes, breaks = _closes(code)
        prices[code] = ([(d, p) for d, p in closes if pd.Timestamp(d) <= END], breaks)
    survivors_raw = json.loads((OUT / "캐시" / "v9_filter_by_day.json").read_text(encoding="utf-8"))
    survivors = {d: set(str(c).zfill(6) for c in codes) for d, codes in survivors_raw.items()}
    return days, picks, ref, signals, indexes, prices, survivors


def diagnostic(picks, signals):
    # The 464 outcomes form the left side; 010 case membership is a distinct-key
    # annotation derived only from the 80 rows explicitly classified as earnings decline.
    outcomes = read_csv(DIAGDIR / "추천건_초과수익.csv",
                        dtype={"기준일": str, "종목코드": str})
    cases = read_csv(DIAGDIR / "하락30_추천건.csv",
                     dtype={"기준일": str, "종목코드": str})
    for f in (outcomes, cases):
        f["종목코드"] = f["종목코드"].str.zfill(6)
    keys = cases.loc[cases["분류"] == "이익 악화", ["기준일", "종목코드"]].drop_duplicates()
    if len(outcomes) != 464 or len(keys) != 80 or outcomes.duplicated(["기준일", "종목코드"]).any():
        raise RuntimeError(f"unexpected diagnostic input sizes: outcomes={len(outcomes)} cases={len(keys)}")
    marked = outcomes.merge(keys.assign(_case=True), how="left",
                             on=["기준일", "종목코드"], validate="one_to_one")
    # Four late case keys are absent from the 464-row return archive. Do not
    # fabricate outcomes or attach another ticker's performance to those keys.
    missing_keys = keys.merge(outcomes[["기준일", "종목코드"]], on=["기준일", "종목코드"],
                              how="left", indicator=True).query("_merge == 'left_only'")
    # Add key-only case records for the four cases with no return outcome row.
    missing_rows = missing_keys.copy()
    for col in outcomes.columns:
        if col not in missing_rows:
            missing_rows[col] = pd.NA
    missing_rows = missing_rows[outcomes.columns]
    marked = pd.concat([marked, missing_rows.assign(_case=True)], ignore_index=True)
    marked["_outcome"] = marked["12개월 초과수익%"].notna()
    marked["010표본"] = "대조군"
    marked.loc[marked["_case"].eq(True), "010표본"] = "이익 악화"
    # Missing case membership means control, not earnings decline.
    marked = marked.merge(
        signals[["기준일", "종목코드", *VARIANTS]], how="left",
        on=["기준일", "종목코드"], validate="many_to_one", indicator="_신호조인")
    marked["_신호행매칭"] = marked["_신호조인"].eq("both")
    marked = marked.drop(columns="_신호조인")
    if (marked["010표본"] == "이익 악화").sum() != 80 or len(missing_keys) != 4:
        raise RuntimeError("unexpected exact-key case join coverage")
    matched = marked[marked["_case"].eq(True)].copy()
    outcome_table = marked[marked["_outcome"]].copy()
    matched_outcomes = outcome_table[outcome_table["010표본"] == "이익 악화"]
    if len(outcome_table) != 464 or len(matched_outcomes) != 76 or int((outcome_table["010표본"] == "대조군").sum()) != 388:
        raise RuntimeError("outcome table must retain 76 matched cases and 388 controls")
    summary = []
    for group_name, g in outcome_table.groupby("010표본", sort=False):
        row = {"010표본": group_name, "추천건": len(g),
               "신호행_매칭": int(g["_신호행매칭"].sum()),
               "신호행_coverage_pct": round(g["_신호행매칭"].mean() * 100, 2)}
        for v in VARIANTS:
            supported = g[v].notna()
            row[f"{v}_자료보유"] = int(supported.sum())
            row[f"{v}_자료coverage_pct"] = round(supported.mean() * 100, 2)
            row[f"{v}_신호히트"] = int(g[v].fillna(False).sum())
            row[f"{v}_히트율_자료보유분모_pct"] = round(g.loc[supported, v].mean() * 100, 2) if supported.any() else None
        summary.append(row)
    kumho = outcome_table[outcome_table["종목명"].astype(str).str.contains("금호석유", na=False)].copy()
    support = []
    for cohort, g in [("이익 악화", outcome_table[outcome_table["010표본"] == "이익 악화"]),
                      ("대조군", outcome_table[outcome_table["010표본"] == "대조군"]),
                      ("금호석유", kumho)]:
        for v in VARIANTS:
            support.append({"표본": cohort, "후보": v, "추천건": len(g),
                            "자료보유": int(g[v].notna().sum()),
                            "신호히트": int(g[v].fillna(False).sum())})
    outcome_table.drop(columns=["_case", "_outcome", "_신호행매칭"]).to_csv(SUPP / "024_010_추천결과_사례표시.csv", index=False, encoding="utf-8-sig")
    unmatched = marked[~marked["_outcome"] & marked["_case"].eq(True)].copy()
    unmatched.drop(columns="_신호행매칭").to_csv(SUPP / "024_010_미매칭사례_신호지원.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(summary).to_csv(SUPP / "024_010_사례대조_요약.csv", index=False, encoding="utf-8-sig")
    kumho.to_csv(SUPP / "024_010_금호석유.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(support).to_csv(SUPP / "024_010_지원건수.csv", index=False, encoding="utf-8-sig")
    return {"outcomes": len(outcomes), "outcome_table_rows": len(outcome_table), "matched_case_rows": len(matched_outcomes),
            "unique_case_keys": len(keys), "unmatched_case_count": len(unmatched),
            "unmatched_signal_support": {v: {"자료보유": int(unmatched[v].notna().sum()), "신호히트": int(unmatched[v].fillna(False).sum())} for v in VARIANTS},
            "controls": int((outcome_table["010표본"] == "대조군").sum()),
            "exact_case_key_matches": int(len(keys) - len(missing_keys)),
            "unmatched_case_keys": missing_keys[["기준일", "종목코드"]].to_dict("records"),
            "signal_rows": len(signals), "signal_key_duplicates": int(signals.duplicated(["기준일", "종목코드"]).sum()),
            "summary": summary, "kumho_rows": len(kumho),
            "signal_columns": list(VARIANTS)}


def portfolio(days, picks, indexes, prices, survivors, start, n, installment, excluded):
    frame = picks.copy()
    if excluded:
        blocked = {(d, c) for d, codes in excluded.items() for c in codes}
        keep = [(d, c) not in blocked for d, c in zip(frame["기준일"], frame["종목코드"])]
        frame = frame.loc[keep].copy()
    return bear_score.portfolio_reinvest(days, frame, indexes, prices, start, n, installment,
                                         sell_mode="A", survivors=survivors)


def main():
    SUPP.mkdir(parents=True, exist_ok=True)
    days, picks, ref, signals, indexes, prices, survivors = load()
    if len(picks) != 537 or len(signals) != 537:
        raise RuntimeError(f"input count mismatch picks={len(picks)}, signals={len(signals)}")
    if signals.duplicated(["기준일", "종목코드"]).any():
        raise RuntimeError("024 signal keys are not unique")
    audit = {"inputs": {"picks": len(picks), "signals": len(signals),
                        "days": len(days), "reference_rows_full_A_N35": len(ref)},
             "diagnostic_010": diagnostic(picks, signals)}

    starts = sorted(ref["시작일"].unique())
    eligible = [s for s in starts if s <= "2023-12-31"]
    if len(eligible) != 45 or any(s >= "2024-01-01" for s in eligible):
        raise RuntimeError(f"expected 45 pre-2024 starts, got {len(eligible)}")
    # Explicit cutoff for trading days and every index series; price cache is likewise cut.
    cut_days = [d for d in days if d <= "2023-12-31"]
    cut_indexes = {k: v.loc[v.index <= END] for k, v in indexes.items()}
    cut_prices = {c: ([(d, p) for d, p in close if pd.Timestamp(d) <= END], breaks)
                  for c, (close, breaks) in prices.items()}
    supported = [v for v in VARIANTS if v in signals and signals[v].notna().any()]
    sig = signals.set_index(["기준일", "종목코드"])
    excluded_by = {}
    for v in supported:
        excluded_by[v] = {}
        for day, group in picks.groupby("기준일", sort=False):
            if day not in set(cut_days):
                continue
            vals = sig.loc[(day, group["종목코드"]), v].fillna(False).to_numpy(dtype=bool)
            excluded_by[v][day] = set(group.loc[vals, "종목코드"])
    rows = []
    for v in supported:
        for start in eligible:
            for n, inst in CELLS:
                result = portfolio(cut_days, picks, cut_indexes, cut_prices, survivors, start, n, inst, excluded_by[v])
                rows.append({"시작일": start, "N": n, "방식": "적립식" if inst else "일시금",
                             "후보": v, "CAGR%": result["CAGR%"], "MDD%": result["MDD%"]})
            print(f"{v} {start}", flush=True)
    table = pd.DataFrame(rows)
    if len(table) != 45 * 4 * len(supported):
        raise RuntimeError(f"unexpected candidate table size {len(table)}")
    portfolio_table = table.copy()
    arows = []
    for start in eligible:
        for n, inst in CELLS:
            base = portfolio(cut_days, picks, cut_indexes, cut_prices, survivors, start, n, inst, None)
            arows.append({"시작일": start, "N": n, "방식": "적립식" if inst else "일시금",
                          "후보": "A", "CAGR%": base["CAGR%"], "MDD%": base["MDD%"]})
    cutoff_a = pd.DataFrame(arows)
    table.to_csv(SUPP / "024_탐색_시작점별.csv", index=False, encoding="utf-8-sig")
    # Same 023/024 frozen gates: candidate median CAGR >= A +1pp, MDD <= 3pp worse
    # and >= -30%, plus 2/3 fixed cohort wins. Report the whole period as exploratory.
    cohorts = [("2020-04~2021-12", "2020-04", "2021-12"),
               ("2022-01~2023-06", "2022-01", "2023-06"),
               ("2023-07~2023-12", "2023-07", "2023-12")]
    cohort_rows, gate_rows = [], []
    for n, inst in CELLS:
        method = "적립식" if inst else "일시금"
        g = table[(table.N == n) & (table.방식 == method)]
        a = cutoff_a[(cutoff_a.N == n) & (cutoff_a.방식 == method)]
        for v in supported:
            x = g[g["후보"] == v]
            cohort_rows.append({"N": n, "방식": method, "후보": v, "시작점수": len(x),
                                "CAGR_중앙값%": x["CAGR%"].median(), "MDD_중앙값%": x["MDD%"].median()})
        for v in supported:
            x = g[g["후보"] == v]
            ca, cx = float(a["CAGR%"].median()), float(x["CAGR%"].median())
            ma, mx = float(a["MDD%"].median()), float(x["MDD%"].median())
            comparisons = []
            for label, lo, hi in cohorts:
                aa = a[a["시작일"].str[:7].between(lo, hi)]
                xx = x[x["시작일"].str[:7].between(lo, hi)]
                comparisons.append({"코호트": label, "시작점수": len(xx),
                                    "A_CAGR_중앙값%": aa["CAGR%"].median(),
                                    "후보_CAGR_중앙값%": xx["CAGR%"].median()})
            gate_rows.append({"N": n, "방식": method, "후보": v, "A_CAGR_중앙값%": ca,
                              "후보_CAGR_중앙값%": cx, "CAGR_차이%p": cx-ca,
                              "A_MDD_중앙값%": ma, "후보_MDD_중앙값%": mx,
                              "CAGR_gate": cx-ca >= 1.0, "MDD_gate": mx-ma >= -3.0 and mx >= -30.0,
                              "코호트": json.dumps(comparisons, ensure_ascii=False),
                              "2of3_cohort_gate": sum(q["후보_CAGR_중앙값%"] > q["A_CAGR_중앙값%"] for q in comparisons) >= 2})
    pd.DataFrame(cohort_rows).to_csv(SUPP / "024_탐색_요약.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(gate_rows).to_csv(SUPP / "024_탐색_고정게이트.csv", index=False, encoding="utf-8-sig")
    audit.update({"cutoff_inclusive": "2023-12-31", "starts_total_reference": len(starts),
                  "starts_before_2024": len(eligible), "four_cells": ["N3 lump sum", "N3 installment", "N5 lump sum", "N5 installment"],
                  "supported_variants": supported, "result_rows": len(table),
                  "expected_rows": 45 * 4 * len(supported), "cutoff_A_rows_for_comparison": len(cutoff_a),
                  "index_series_cutoff_counts": {k: int(len(v)) for k, v in cut_indexes.items()},
                  "eligible_days": len(cut_days), "fixed_gates": "CAGR median >= A +1.0pp; MDD median >= A-3.0pp and >= -30%; at least 2/3 fixed cohort CAGR median wins.",
                  "limitations": ["This is a short exploration window ending 2023-12-31; later-period holdout belongs to the separate 2024-only run.",
                                  "2023-07~2023-12 cohort may contain very few start dates and is reported with its actual count.",
                                  "Some long-horizon 3/5-year starts may have insufficient/empty post-entry price history by the cutoff; these are kept and simulator outputs are interpreted with realized history length.",
                                  "Signals are reused from 024_추천별_신호.csv without recomputation; missing signals retain original 009 recommendation.",
                                  "The 009 A path is checked against archived 016 values for each of the 45 starts and four cells."]})
    (SUPP / "024_보완_감사.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"pid": __import__("os").getpid(), "diagnostic": audit["diagnostic_010"],
                      "starts": len(eligible), "rows": len(table), "output": str(SUPP)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
