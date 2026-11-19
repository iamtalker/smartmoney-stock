"""024 preregistered earnings-turn avoidance experiment; local archives only."""
from __future__ import annotations

import gzip
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from smartmoney import bear_score
from smartmoney.portfolio_reinvest import index_hold
from smartmoney.analysis.tracking import _closes
from smartmoney.analysis.opendart import (
    REPORT_NAMES, _annual_series, _flow_ttm, _net_income_items, _operating_income_items, _sum_field,
)
from smartmoney.analysis.valuation import CYCLICAL_INDUSTRIES

LOG = Path(__file__).resolve().parent
OUT = ROOT / "output" / "전략검증" / "하락종목"
FIN = ROOT.parent / "자료" / "OpenDART_재무"
CORP_ZIP = ROOT.parent / "자료" / "OpenDART_회사정보" / "corpCode.zip"
AS_OF = pd.Timestamp("2026-09-30")
VARIANTS = ("정점", "분기", "업종", "변동성")
CELLS = ((3, False), (3, True), (5, False), (5, True))
STARTS = (("2020~2023 탐색기", "2020-01", "2023-12"), ("2024 확인기", "2024-01", "2024-12"))


def load_inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    ref = pd.read_csv(LOG / "016_재투자_시작점별.csv", dtype={"시작일": str}, encoding="utf-8-sig")
    ref = ref[ref["매도방식"] == "A"].copy()
    indexes = {k: v.loc[v.index <= AS_OF] for k, v in bear_score.index_series().items()}
    prices = {}
    for code in sorted(picks["종목코드"].unique()):
        closes, breaks = _closes(code)
        prices[code] = ([(d, p) for d, p in closes if pd.Timestamp(d) <= AS_OF], breaks)
    # Corp mapping comes only from the already archived public ZIP.
    from smartmoney.analysis.opendart import _load_corp_codes
    corp = _load_corp_codes("", CORP_ZIP)
    raw = json.loads((ROOT / "output" / "전략검증" / "캐시" / "v9_filter_by_day.json").read_text(encoding="utf-8"))
    survivors = {d: set(str(c).zfill(6) for c in codes) for d, codes in raw.items()}
    return days, picks, ref, indexes, prices, corp, survivors


def read_report(corp, year, report, fs):
    path = FIN / f"{corp}_{year}_{report}_{fs}.json.gz"
    if not path.exists():
        return None
    try:
        data = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
        if data.get("status") != "000" or not isinstance(data.get("list"), list):
            return None
        # OpenDART receipt number starts with YYYYMMDD. Never let a later-filed correction
        # stand in for information available at the recommendation close.
        rows = []
        dates = []
        for row in data["list"]:
            receipt = str(row.get("rcept_no", data.get("rcept_no", "")))
            if re.match(r"^\d{8}", receipt):
                receipt_date = pd.Timestamp(receipt[:8])
                dates.append(receipt_date)
                if receipt_date < pd.Timestamp.max:
                    rows.append(row)
        if not dates:
            return None
        return min(dates), rows
    except (OSError, ValueError, json.JSONDecodeError, gzip.BadGzipFile):
        return None


def report_deadline(when):
    choices = []
    for year in range(2011, when.year + 1):
        for deadline, code in ((pd.Timestamp(year, 5, 15), "11013"),
                              (pd.Timestamp(year, 8, 14), "11012"),
                              (pd.Timestamp(year, 11, 14), "11014"),
                              (pd.Timestamp(year + 1, 3, 31), "11011")):
            if deadline <= when:
                choices.append((deadline, year, code))
    return max(choices)[1:] if choices else (None, None)


def get_signal(code, when, corp_map, memo):
    key = (code, when.strftime("%Y-%m-%d"))
    if key in memo:
        return memo[key]
    corp = corp_map.get(code, {}).get("corp_code")
    year, rc = report_deadline(when)
    result = {"정점": None, "분기": None, "업종": None, "변동성": None,
              "자료기준": "", "공시수": 0}
    if not corp or year is None:
        memo[key] = result
        return result

    for fs in ("CFS", "OFS"):
        reports = {}
        # Load archive files only when the receipt date precedes recommendation date.
        for y in range(max(2011, when.year - 12), when.year + 1):
            for report in ("11011", "11013", "11012", "11014"):
                item = read_report(corp, y, report, fs)
                if item:
                    eligible = [row for row in item[1]
                                if pd.Timestamp(str(row.get("rcept_no", "00000000"))[:8]) < when]
                    if eligible:
                        reports[(y, report)] = eligible
        if not reports:
            continue
        annual = {}
        annual_sources = sorted(y for y, report in reports if report == "11011" and y < when.year)
        latest_fiscal = max(annual_sources) if annual_sources else None
        for y, report in reports:
            if report == "11011" and latest_fiscal is not None and latest_fiscal - 9 <= y <= latest_fiscal:
                own_year = _annual_series(reports[(y, report)], y).get(y)
                if own_year is not None:
                    annual[y] = own_year
        # Do not use comparatives printed inside a later receipt: every yearly observation
        # must come from a report whose own receipt date was already public.
        ni = {y: v.get("net_income") for y, v in annual.items() if v.get("net_income") is not None}
        op = {y: v.get("operating_income") for y, v in annual.items() if v.get("operating_income") is not None}
        if len(ni) >= 7 and sum(ni.values()) / len(ni) > 0:
            # The latest TTM is calculated from the latest eligible periodic report using
            # the established OpenDART flow helper; unresolved period gaps remain missing.
            period_order = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
            candidates = [(y, r, rows) for (y, r), rows in reports.items()]
            candidates.sort(key=lambda x: (x[0], period_order[x[1]]))
            ttm = None
            if candidates:
                y, r, rows = candidates[-1]
                ann = reports.get((y if r == "11011" else y - 1, "11011"))
                if ann:
                    flow_labels = {"annual": "사업보고서", "current": "당기/최근 분기보고서",
                                   "prior": "전년 동기 보고서"}
                    ttm = _flow_ttm({"annual": ann, "current": rows}, r,
                                    _net_income_items, "당기순이익", flow_labels,
                                    lambda: reports.get((y - 1, r), []))
            if ttm is not None:
                result["정점"] = bool(ttm >= 2 * (sum(ni.values()) / len(ni)))
        if len(op) >= 7:
            vals = np.array(list(op.values()), dtype=float)
            mean = float(vals.mean())
            if mean > 0:
                result["변동성"] = bool(float(vals.std(ddof=1) / mean) >= 0.50)

        # Quarter signal: compare the latest fiscal quarter with the matching prior-year quarter.
        periodic = [(y, r, rows) for (y, r), rows in reports.items()]
        periodic.sort(key=lambda x: (x[0], {"11013": 1, "11012": 2, "11014": 3, "11011": 4}[x[1]]))
        if periodic:
            y, r, rows = periodic[-1]
            prior_rows = reports.get((y - 1, r))
            if r == "11011":
                # Q4 is the annual total less that year's 3Q YTD, on both sides.
                current_ytd_rows = reports.get((y, "11014"))
                prior_ytd_rows = reports.get((y - 1, "11014"))
                current_annual = _sum_field(_operating_income_items(rows), "thstrm_amount")
                prior_annual = (_sum_field(_operating_income_items(prior_rows), "thstrm_amount")
                                if prior_rows else None)
                current_q3 = (_sum_field(_operating_income_items(current_ytd_rows), "thstrm_add_amount")
                              if current_ytd_rows else None)
                prior_q3 = (_sum_field(_operating_income_items(prior_ytd_rows), "thstrm_add_amount")
                            if prior_ytd_rows else None)
                cur_q = current_annual - current_q3 if current_annual is not None and current_q3 is not None else None
                prev_q = prior_annual - prior_q3 if prior_annual is not None and prior_q3 is not None else None
            else:
                field = "thstrm_amount" if r == "11013" else "thstrm_q_amount"
                fallback = "frmtrm_q_amount"
                current_items = _operating_income_items(rows)
                prior_items = _operating_income_items(prior_rows or [])
                cur_q = _sum_field(current_items, field)
                prev_q = _sum_field(current_items, fallback)
                if prev_q is None and prior_items:
                    prev_q = _sum_field(prior_items, field)
            if (cur_q is not None and prev_q is not None and prev_q > 0
                    and math.isfinite(cur_q) and math.isfinite(prev_q)):
                result["분기"] = bool((cur_q / prev_q - 1) <= -0.20)
        result["공시수"] = len(reports)
        result["자료기준"] = fs
        break
    memo[key] = result
    return result


def archived_industry(picks):
    from smartmoney import strategy as S
    from smartmoney.strategy_backtest import result_file
    out = {}
    for day in picks["기준일"].unique():
        valuation, supply = S.read_result(result_file(day))
        ctx = S.make_context(valuation, pd.Timestamp(day).date(), supply=supply)
        for _, rec in picks[picks["기준일"] == day].iterrows():
            found = ctx.base[ctx.base["종목코드"].astype(str).str.zfill(6) == rec["종목코드"]]
            industry = str(found.iloc[0].get("업종코드", "")) if len(found) else ""
            out[(day, rec["종목코드"])] = bool(any(industry.startswith(p) for p in CYCLICAL_INDUSTRIES)) if industry else None
    return out


def make_signals(picks, corp_map):
    memo = {}
    industry = archived_industry(picks)
    rows = []
    for rec in picks.itertuples(index=False):
        base = rec._asdict()
        code, day = base["종목코드"], base["기준일"]
        sig = get_signal(code, pd.Timestamp(day), corp_map, memo)
        sig["업종"] = industry.get((day, code))
        rows.append({"기준일": day, "종목코드": code, **sig})
    frame = pd.DataFrame(rows)
    counts = {v: int(frame[v].notna().sum()) for v in VARIANTS}
    return frame, {"recommendations": len(frame), "signal_coverage": counts,
                   "coverage_pct": {k: round(v / len(frame) * 100, 2) for k, v in counts.items()},
                   "distinct_codes": int(frame["종목코드"].nunique()),
                   "cached_corp_codes": len(corp_map), "receipt_date_rule": "rcept_no YYYYMMDD < recommendation date"}


def main(smoke=False):
    days, picks, ref, indexes, prices, corp_map, survivors = load_inputs()
    starts = sorted(ref["시작일"].unique())
    assert len(starts) == 57
    # 228 is the N=3/5 A reference rows after the start-date universe is applied first.
    ref35 = ref[ref["N"].isin([3, 5]) & ref["시작일"].isin(starts)]
    assert len(ref35) == 57 * 2 * 2
    assert ref["시작일"].nunique() == 57
    assert len(ref[(ref["N"].isin([3, 5])) & (ref["매도방식"] == "A")]) == 228
    subset = picks.head(8).copy() if smoke else picks
    signals, coverage = make_signals(subset, corp_map)
    if smoke:
        print(json.dumps({"smoke": True, "picks": len(subset), "signal_coverage": coverage,
                          "signals": signals.to_dict("records")}, ensure_ascii=False, default=str), flush=True)
        return
    # Full signal availability is calculated before candidates are evaluated; only a candidate
    # with no supported signal anywhere is removed. Missing per-row signals retain the pick.
    supported = [v for v in VARIANTS if signals[v].notna().any()]
    excluded = [v for v in VARIANTS if v not in supported]
    signals.to_csv(LOG / "024_추천별_신호.csv", index=False, encoding="utf-8-sig")
    (LOG / "024_자료가용성.json").write_text(json.dumps({**coverage, "supported_variants": supported,
        "excluded_variants": excluded, "cyclical_prefixes": CYCLICAL_INDUSTRIES,
        "limitations": ["업종 코드는 기준일별 저장 평가에서 가져왔으며 평가 생성 당시 회사정보가 소급 반영됐을 수 있음",
                        "접수번호 날짜로 제한한 로컬 캐시만 사용; 늦은 정정본만 남은 기간은 결측",
                        "TTM 및 재무제표 항목은 OpenDART 기존 파서에 의존"]}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("자료범위 및 가용률", json.dumps({"supported": supported, "excluded": excluded,
          "coverage": coverage, "A_rows_228": len(ref35)}, ensure_ascii=False), flush=True)
    if len(signals) != len(picks):
        raise RuntimeError("full recommendation signal set incomplete")

    # 010 is a diagnostic case/control sample; it never chooses or changes candidates.
    diag = pd.read_csv(OUT / "하락30_추천건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    diag["종목코드"] = diag["종목코드"].str.zfill(6)
    diag = diag.merge(signals, on=["기준일", "종목코드"], how="left", validate="many_to_one")
    diag["010분류"] = diag["분류"].fillna("010 만기 표본의 나머지")
    diagnostic = []
    for variant in supported:
        case = diag[diag["010분류"] == "이익 악화"]
        control = diag[diag["010분류"] != "이익 악화"]
        row = {"후보": variant, "이익악화_추천건": len(case), "이익악화_종목수": int(case["종목코드"].nunique()),
               "이익악화_신호건": int(case[variant].fillna(False).sum()),
               "이익악화_신호종목수": int(case.loc[case[variant].fillna(False), "종목코드"].nunique()),
               "나머지_추천건": len(control), "나머지_신호건": int(control[variant].fillna(False).sum()),
               "이익악화_자료보유율%": round(case[variant].notna().mean()*100, 2) if len(case) else None,
               "나머지_자료보유율%": round(control[variant].notna().mean()*100, 2) if len(control) else None}
        diagnostic.append(row)
    diag.to_csv(LOG / "024_010_사례대조.csv", index=False, encoding="utf-8-sig")

    # Fixed signal exclusions per date; retain every 009 row with missing signal.
    sig_by_key = signals.set_index(["기준일", "종목코드"])
    picks_by_day = {d: g.copy() for d, g in picks.groupby("기준일", sort=False)}
    excluded_by_variant = {}
    for v in supported:
        excluded_by_variant[v] = {}
        for day, group in picks_by_day.items():
            mask = sig_by_key.loc[(day, group["종목코드"]), v].fillna(False).to_numpy(dtype=bool)
            excluded_by_variant[v][day] = set(group.loc[mask, "종목코드"])

    outcomes = {}
    def portfolio(start, n, installment, excluded):
        filtered = picks.copy()
        if excluded:
            pairs = {(day, code) for day, codes in excluded.items() for code in codes}
            keep = [(d, c) not in pairs for d, c in zip(filtered["기준일"], filtered["종목코드"])]
            filtered = filtered.loc[keep].copy()
        # Preserve each original 009 sequence; only advance to the next surviving row.
        return bear_score.portfolio_reinvest(days, filtered, indexes, prices, start, n, installment,
                                             sell_mode="A", survivors=survivors)

    starts_by_label = {}
    for label, lo, hi in STARTS:
        starts_by_label[label] = [s for s in starts if lo <= s[:7] <= hi]
    assert len(starts_by_label["2020~2023 탐색기"]) == 45
    assert len(starts_by_label["2024 확인기"]) == 12
    # Verify the saved 016 anchor over all 57 starts and four fixed N3/N5 cells before variants.
    ref_by_key = {(r["시작일"], int(r["N"]), r["방식"]): r for _, r in ref35.iterrows()}
    base_rows = []
    for start in starts:
        for n, inst in CELLS:
            got = portfolio(start, n, inst, None)
            method = "적립식" if inst else "일시금"
            saved = ref_by_key[(start, n, method)]
            for metric in ("CAGR%", "MDD%", "평균 보유 종목 수", "현금 비중 평균%"):
                if not math.isclose(float(got[metric]), float(saved[metric]), abs_tol=0.005, rel_tol=0):
                    raise RuntimeError(f"016 A anchor mismatch {start} N{n} {method} {metric}")
            base_rows.append({"시작일": start, "N": n, "방식": method, "후보": "A", "CAGR%": got["CAGR%"], "MDD%": got["MDD%"]})
        print(f"baseline {start} 완료", flush=True)
    # Candidate portfolios use the same anchored calls and 009 row order.
    rows = list(base_rows)
    for v in supported:
        for start in starts:
            for n, inst in CELLS:
                got = portfolio(start, n, inst, excluded_by_variant[v])
                rows.append({"시작일": start, "N": n, "방식": "적립식" if inst else "일시금",
                             "후보": v, "CAGR%": got["CAGR%"], "MDD%": got["MDD%"]})
            print(f"{v} {start} 완료", flush=True)
    result = pd.DataFrame(rows)
    result.to_csv(LOG / "024_시작점별.csv", index=False, encoding="utf-8-sig")

    # Cohort summaries: three preregistered exploration bundles and separate 2024 holdout.
    cohort_rows = []
    cohorts = list(STARTS) + [("전체 57개", "2020-01", "2024-12")]
    for label, lo, hi in cohorts:
        selected = [s for s in starts if lo <= s[:7] <= hi]
        for v in ["A"] + supported:
            for n, inst in CELLS:
                g = result[(result["후보"] == v) & (result["N"] == n) &
                           (result["방식"] == ("적립식" if inst else "일시금")) & result["시작일"].isin(selected)]
                cohort_rows.append({"코호트": label, "후보": v, "N": n, "방식": "적립식" if inst else "일시금",
                                    "시작점수": len(g), "CAGR_중앙값%": g["CAGR%"].median(),
                                    "MDD_중앙값%": g["MDD%"].median()})
    cohort = pd.DataFrame(cohort_rows)
    cohort.to_csv(LOG / "024_코호트요약.csv", index=False, encoding="utf-8-sig")
    holdout = cohort[cohort["코호트"] == "2024 확인기"]
    gates = []
    for v in supported:
        diffs = []
        for n, inst in CELLS:
            method = "적립식" if inst else "일시금"
            a = holdout[(holdout["후보"] == "A") & (holdout["N"] == n) & (holdout["방식"] == method)]["CAGR_중앙값%"].iloc[0]
            x = holdout[(holdout["후보"] == v) & (holdout["N"] == n) & (holdout["방식"] == method)]["CAGR_중앙값%"].iloc[0]
            diffs.append(float(x - a))
        gates.append({"후보": v, "2024_네칸_CAGR_차이%p": diffs, "확인기_통과": all(x > 0 for x in diffs)})

    # Per-start signal availability for audit and Kumho Petrochemical focal case.
    avail = signals.groupby(signals["기준일"].str[:4])[supported].agg(lambda s: round(s.notna().mean()*100, 2)).reset_index(names="연도")
    avail.to_csv(LOG / "024_연도별_신호가용률.csv", index=False, encoding="utf-8-sig")
    kumho = diag[diag["종목명"].astype(str).str.contains("금호석유", na=False)]
    payload = {"as_of": str(AS_OF.date()), "recommendations": len(picks), "starts": len(starts),
               "N3_N5_A_rows": len(ref35), "anchor": "016 A CAGR/MDD/보유/현금 matched to 0.005 across 228 rows",
               "exploration_starts": len(starts_by_label["2020~2023 탐색기"]),
               "holdout_starts_2024": len(starts_by_label["2024 확인기"]),
               "signal_coverage": coverage, "supported": supported, "excluded_unsupported": excluded,
               "010_diagnostic": diagnostic, "kumho_case": kumho.to_dict("records"),
               "holdout_gates": gates, "cyclical_prefixes": CYCLICAL_INDUSTRIES,
               "limitations": ["업종은 기준일별 저장 평가의 코드이며 생성 시점 회사정보가 반영됐을 수 있음",
                               "접수일을 확인할 수 없는 행 및 늦은 정정본만 존재하는 기간은 결측 처리",
                               "결측 신호는 009 추천 유지", "010 표본은 반복 종목·결측이 있는 진단 표본"]}
    (LOG / "024_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"coverage": coverage, "diagnostic": diagnostic, "holdout_gates": gates},
                     ensure_ascii=False, indent=2, default=str), flush=True)


if __name__ == "__main__":
    main("--smoke" in sys.argv)
