"""030: X10 versus v9 portfolio evaluation using the preregistered inputs."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import pickle
from pathlib import Path

import pandas as pd

from smartmoney import bear_score
from smartmoney.analysis.tracking import _closes
from smartmoney.portfolio_reinvest import BUY_COST, SELL_COST, portfolio_reinvest

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
AS_OF = pd.Timestamp("2026-09-30")
BUNDLES = (("2020-04~2021-12", "2020-04", "2021-12"),
           ("2022-01~2023-06", "2022-01", "2023-06"),
           ("2023-07~2024-12", "2023-07", "2024-12"))
_WORKER_INPUTS = None


def load_inputs(base_path: Path, exp_path: Path, force_fallback: bool = False):
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    fallback = LOG / "009_기준선_추천_537건.csv"
    # v9 is the preregistered 009 reference.  The engine recommendation is
    # retained separately for context and must never replace that baseline.
    engine_path = fallback if force_fallback or not base_path.exists() else base_path
    exp_path = fallback if force_fallback or not exp_path.exists() else exp_path
    picks = {}
    all_codes = set()
    counts = {}
    for version, path in (("v9", fallback), ("v9엔진", engine_path), ("X10", exp_path)):
        frame = pd.read_csv(path, dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
        frame["종목코드"] = frame["종목코드"].str.zfill(6)
        if "순위" not in frame:
            frame["순위"] = frame.groupby("기준일", sort=False).cumcount() + 1
        frame = frame.sort_values(["기준일", "순위"], kind="stable")
        picks[version] = frame
        all_codes.update(frame["종목코드"].dropna().unique())
        day_counts = frame.groupby("기준일").size()
        counts[version] = {
            "추천 있는 날 평균 종목 수": float(day_counts.mean()) if len(day_counts) else 0.0,
            "전체 기준일 평균 종목 수": float(day_counts.reindex(days, fill_value=0).mean()),
            "추천 있는 기준일 수": int(len(day_counts)),
            "추천 종목 수": int(len(frame)),
        }
    indexes = {name: series.loc[series.index <= AS_OF]
               for name, series in bear_score.index_series().items()}
    cache = {}
    for code in sorted(all_codes):
        closes, breaks = _closes(code)
        cache[code] = ([(day, close) for day, close in closes if pd.Timestamp(day) <= AS_OF], breaks)
    return days, picks, indexes, cache, counts, str(fallback), str(engine_path), str(exp_path)


def _init_worker(inputs):
    global _WORKER_INPUTS
    _WORKER_INPUTS = inputs


def _run_cell(task):
    version, start, n, method, lag = task
    days, picks, indexes, cache, _, _, _, _ = _WORKER_INPUTS
    result = portfolio_reinvest(days, picks[version], indexes, cache, start, n,
                                 installment=(method == "적립식"), sell_mode="A", exec_lag=lag)
    return task, result


def _tasks(starts, versions, ns, methods, lags):
    return [(version, start, n, method, lag)
            for version in versions for start in starts for n in ns
            for method in methods for lag in lags]


def run_tasks(inputs, tasks, workers):
    results = {}
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker, initargs=(inputs,)) as pool:
        futures = [pool.submit(_run_cell, task) for task in tasks]
        for i, future in enumerate(as_completed(futures), 1):
            task, result = future.result()
            results[task] = result
            if i % 50 == 0 or i == len(futures):
                print(f"성과 계산 {i}/{len(futures)}", flush=True)
    return results


def check_016(rows, reference):
    expected = reference[(reference["N"] == 5) & reference["매도방식"].eq("A")]
    actual = pd.DataFrame(rows)
    actual = actual[(actual["버전"] == "v9") & (actual["N"] == 5)
                    & (actual["체결"] == "기본")]
    merged = expected.merge(actual, on=["시작일", "N", "방식"], suffixes=("_016", "_030"))
    failed = len(expected) != 114 or len(merged) != len(expected) or len(actual) != len(expected)
    diffs = {}
    for col in ("CAGR%", "MDD%"):
        a, b = merged[f"{col}_016"], merged[f"{col}_030"]
        delta = (a - b).abs()
        diffs[col] = None if delta.dropna().empty else float(delta.max())
        if not (((a.round(2) == b.round(2)) | (a.isna() & b.isna())).all()):
            failed = True
    return {"결과": "FAIL" if failed else "PASS", "대조 행 수": len(merged),
            "기대 행 수": 114, "016 대비 최대 절대 차이": diffs}, failed


def _row(version, start, n, method, lag, result):
    days = max(1, int(result["경과일"]))
    years = days / 365.2425
    avg_value = float(result["평균 계좌 가치"])
    turnover = float(result["매수금액 합"]) / years / avg_value * 100 if avg_value > 0 else None
    return {"버전": version, "시작일": start, "N": n, "방식": method,
            "체결": "익일" if lag else "기본", "CAGR%": result["CAGR%"],
            "MDD%": result["MDD%"], "평균 주식 편입률%": result["평균 주식 편입률%"],
            "추천당 평균 종목 수(추천일)": None, "추천당 평균 종목 수(전체 기준일)": None,
            "연 회전율%": turnover, "매수금액 합": result["매수금액 합"],
            "평균 계좌 가치": avg_value, "경과일": days}


def _summary(group):
    def med(col):
        s = pd.to_numeric(group[col], errors="coerce").dropna()
        return float(s.median()) if len(s) else None
    return {"시작점 수": int(len(group)), "CAGR 중앙값%": med("CAGR%"),
            "MDD 중앙값%": med("MDD%"), "평균 주식 편입률%": med("평균 주식 편입률%"),
            "연 회전율%": med("연 회전율%"),
            "추천당 평균 종목 수(추천 있는 날 기준)": med("추천당 평균 종목 수(추천일)"),
            "추천당 평균 종목 수(전체 기준일 기준)": med("추천당 평균 종목 수(전체 기준일)"),
            "검증 기간": f"{group['시작일'].min()}~2026-09-30" if len(group) else None}


def aggregate(table, counts):
    summary = []
    for version in ("v9", "v9엔진", "X10"):
        for n in (10, 5):
            for method in ("일시금", "적립식"):
                for fill in ("기본", "익일"):
                    group = table[(table["버전"] == version) & (table["N"] == n)
                                  & (table["방식"] == method) & (table["체결"] == fill)]
                    item = {"버전": version, "N": n, "방식": method, "체결": fill, **_summary(group)}
                    item.update({k: v for k, v in counts[version].items()
                                 if k in ("추천 있는 날 평균 종목 수", "전체 기준일 평균 종목 수")})
                    summary.append(item)
                    for label, lo, hi in BUNDLES:
                        part = group[group["시작일"].str[:7].between(lo, hi)]
                        summary.append({"버전": version, "N": n, "방식": method,
                                        "체결": fill, "구간": label, **_summary(part)})
                    late = group[group["시작일"] >= "2021-04-01"]
                    summary.append({"버전": version, "N": n, "방식": method,
                                    "체결": fill, "구간": "2021-04 이후", **_summary(late)})

    # Add explicit comparison blocks alongside the per-version rows.  These
    # rows keep the existing summary schema and expose both requested deltas.
    for label, baseline in (("X10−v9", "v9"), ("X10−v9엔진", "v9엔진")):
        for n in (10, 5):
            for method in ("일시금", "적립식"):
                for fill in ("기본", "익일"):
                    target = table[(table["버전"] == "X10") & (table["N"] == n)
                                   & (table["방식"] == method) & (table["체결"] == fill)]
                    base = table[(table["버전"] == baseline) & (table["N"] == n)
                                 & (table["방식"] == method) & (table["체결"] == fill)]
                    scopes = [(None, target, base)]
                    for bundle, lo, hi in BUNDLES:
                        scopes.append((bundle,
                                       target[target["시작일"].str[:7].between(lo, hi)],
                                       base[base["시작일"].str[:7].between(lo, hi)]))
                    for period, tpart, bpart in scopes:
                        row = {"비교": label, "기준 버전": baseline, "대상 버전": "X10",
                               "N": n, "방식": method, "체결": fill}
                        if period is not None:
                            row["구간"] = period
                        row.update(_summary(tpart))
                        row["CAGR 차이(%p)"] = _summary(tpart)["CAGR 중앙값%"] - _summary(bpart)["CAGR 중앙값%"] if _summary(tpart)["CAGR 중앙값%"] is not None and _summary(bpart)["CAGR 중앙값%"] is not None else None
                        row["MDD 차이(%p)"] = _summary(tpart)["MDD 중앙값%"] - _summary(bpart)["MDD 중앙값%"] if _summary(tpart)["MDD 중앙값%"] is not None and _summary(bpart)["MDD 중앙값%"] is not None else None
                        row["주식 편입률 차이(%p)"] = _summary(tpart)["평균 주식 편입률%"] - _summary(bpart)["평균 주식 편입률%"] if _summary(tpart)["평균 주식 편입률%"] is not None and _summary(bpart)["평균 주식 편입률%"] is not None else None
                        summary.append(row)

    judgements = []
    for method in ("일시금", "적립식"):
        a = table[(table["버전"] == "v9") & (table["N"] == 10)
                  & (table["방식"] == method) & (table["체결"] == "기본")]
        x = table[(table["버전"] == "X10") & (table["N"] == 10)
                  & (table["방식"] == method) & (table["체결"] == "기본")]
        ca, cx = float(a["CAGR%"].median()), float(x["CAGR%"].median())
        ma, mx = float(a["MDD%"].median()), float(x["MDD%"].median())
        ea, ex = float(a["평균 주식 편입률%"].median()), float(x["평균 주식 편입률%"].median())
        bundle_checks = []
        wins = 0
        for label, lo, hi in BUNDLES:
            aa = a[a["시작일"].str[:7].between(lo, hi)]["CAGR%"].median()
            xx = x[x["시작일"].str[:7].between(lo, hi)]["CAGR%"].median()
            win = bool(pd.notna(aa) and pd.notna(xx) and xx > aa)
            wins += int(win)
            bundle_checks.append({"구간": label, "v9 CAGR 중앙값%": float(aa) if pd.notna(aa) else None,
                                  "X10 CAGR 중앙값%": float(xx) if pd.notna(xx) else None,
                                  "X10 우위": win})
        judgements.append({"N": 10, "방식": method, "기준1_CAGR_차이_+1.0%p": cx - ca >= 1.0,
                           "CAGR 차이(%p)": cx - ca,
                           "기준2_MDD_3%p_및_편입률_15%p_허용": mx >= ma - 3 and ex >= ea - 15,
                           "MDD 차이(%p)": mx - ma, "주식 편입률 차이(%p)": ex - ea,
                           "기준3_묶음_2개이상": wins >= 2, "묶음 우위 수": wins,
                           "묶음": bundle_checks})
    criterion1 = all(x["기준1_CAGR_차이_+1.0%p"] for x in judgements)
    criterion2 = all(x["기준2_MDD_3%p_및_편입률_15%p_허용"] for x in judgements)
    criterion3 = all(x["기준3_묶음_2개이상"] for x in judgements)
    checks = {"1_N10_두방식_CAGR_+1.0%p": criterion1, "2_MDD_편입률_허용": criterion2,
              "3_세묶음_중_2개이상": criterion3}
    if all(checks.values()):
        judgment = "10% 기준 채택 제안"
    elif any(float(x["CAGR 차이(%p)"]) <= -1.0 for x in judgements) or any(
            x["묶음 우위 수"] <= 1 for x in judgements):
        judgment = "기존 v9 유지"
    else:
        judgment = "판단 보류"
    return summary, {"비교 기준": "X10 − v9 (009 기준선)", "사전 등록 판정 기준 충족": checks,
                     "판정": judgment, "세부": judgements}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=LOG / "030_추천_기준.csv",
                        help="참고용 v9엔진 추천 파일")
    parser.add_argument("--exp", type=Path, default=LOG / "030_추천_실험.csv")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--smoke", action="store_true", help="추천 파일 누락 시 009 기준선으로 대체")
    args = parser.parse_args()
    inputs = load_inputs(args.base, args.exp, force_fallback=args.smoke)
    days, picks, indexes, cache, counts, v9_used, engine_used, exp_used = inputs
    starts = days[:57]
    if len(days) != 75 or len(starts) != 57:
        raise RuntimeError(f"고정 입력 기준일/시작점 수 불일치: {len(days)}/{len(starts)}")
    print(f"입력: v9={v9_used}, v9엔진={engine_used}, X10={exp_used}" + (" (smoke)" if args.smoke else ""), flush=True)
    ref = pd.read_csv(LOG / "016_재투자_시작점별.csv",
                      dtype={"시작일": str, "방식": str, "매도방식": str}, encoding="utf-8-sig")
    ref = ref[(ref["N"] == 5) & ref["매도방식"].eq("A")]
    baseline_tasks = [("v9", start, 5, method, 0) for start in starts
                      for method in ("일시금", "적립식")]
    baseline_results = run_tasks(inputs, baseline_tasks, args.workers)
    rows = []
    for task, result in baseline_results.items():
        version, start, n, method, lag = task
        row = _row(version, start, n, method, lag, result)
        row["추천당 평균 종목 수(추천일)"] = counts[version]["추천 있는 날 평균 종목 수"]
        row["추천당 평균 종목 수(전체 기준일)"] = counts[version]["전체 기준일 평균 종목 수"]
        rows.append(row)
    check, failed = check_016(rows, ref)
    print("016 N=5 대조:", json.dumps(check, ensure_ascii=False), flush=True)
    if failed:
        raise SystemExit("v9 기본체결 N=5 결과가 016 A와 다릅니다. 전체 계산을 중단합니다.")

    remaining = [task for task in _tasks(starts, ("v9", "v9엔진", "X10"), (10, 5),
                                          ("일시금", "적립식"), (0, 1))
                 if task not in baseline_results]
    full_results = dict(baseline_results)
    full_results.update(run_tasks(inputs, remaining, args.workers))
    raw = {}
    for task, result in full_results.items():
        version, start, n, method, lag = task
        key = (version, n, method, "익일" if lag else "기본", start)
        raw[key] = {"nav": result["nav"], "cash_share": result["cash_share"], "result": result}
        row = _row(version, start, n, method, lag, result)
        row["추천당 평균 종목 수(추천일)"] = counts[version]["추천 있는 날 평균 종목 수"]
        row["추천당 평균 종목 수(전체 기준일)"] = counts[version]["전체 기준일 평균 종목 수"]
        rows.append(row)
    table = pd.DataFrame(rows).drop_duplicates(["버전", "시작일", "N", "방식", "체결"])
    summary, judgement = aggregate(table, counts)
    v9_rows = set(zip(picks["v9"]["기준일"], picks["v9"]["종목코드"]))
    engine_rows = set(zip(picks["v9엔진"]["기준일"], picks["v9엔진"]["종목코드"]))
    engine_impact = {}
    for method in ("일시금", "적립식"):
        base = table[(table["버전"] == "v9") & (table["N"] == 10)
                     & (table["방식"] == method) & (table["체결"] == "기본")]
        engine = table[(table["버전"] == "v9엔진") & (table["N"] == 10)
                       & (table["방식"] == method) & (table["체결"] == "기본")]
        engine_impact[method] = {
            "v9 CAGR 중앙값%": float(base["CAGR%"].median()),
            "v9엔진 CAGR 중앙값%": float(engine["CAGR%"].median()),
            "CAGR 차이(%p, 엔진−v9)": float(engine["CAGR%"].median() - base["CAGR%"].median()),
            "v9 MDD 중앙값%": float(base["MDD%"].median()),
            "v9엔진 MDD 중앙값%": float(engine["MDD%"].median()),
            "MDD 차이(%p, 엔진−v9)": float(engine["MDD%"].median() - base["MDD%"].median()),
        }
    payload = {"as_of": str(AS_OF.date()), "기준일 수": len(days), "시작점 수": len(starts),
               "비용": {"매수%": BUY_COST * 100, "매도%": SELL_COST * 100},
               "입력 파일": {"v9": v9_used, "v9엔진": engine_used, "X10": exp_used}, "추천 종목 수 요약": counts,
               "016 N=5 기본체결 재현 확인": check, "집계 기준": "시작점 57개 중앙값; CAGR/MDD/주식 편입률/연 회전율",
               "v9엔진_vs_v9_추천 차이": {
                   "v9 추천 CSV 행 수": len(picks["v9"]), "v9엔진 추천 CSV 행 수": len(picks["v9엔진"]),
                   "추천 CSV 행 수 차이(엔진−v9)": len(picks["v9엔진"]) - len(picks["v9"]),
                   "v9 고유 기준일·종목 조합 수": len(v9_rows), "v9엔진 고유 기준일·종목 조합 수": len(engine_rows),
                   "공통 기준일·종목 조합 수": len(v9_rows & engine_rows),
                   "v9에만 있는 조합 수": len(v9_rows - engine_rows),
                   "v9엔진에만 있는 조합 수": len(engine_rows - v9_rows),
                   "성과 영향_N10_기본체결": engine_impact},
               "비교 표": summary, "사전 등록 판정": judgement}
    (LOG / "030_성과_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    table.to_csv(LOG / "030_성과_시작점별.csv", index=False, encoding="utf-8-sig")
    with (LOG / "030_성과_원시.pkl").open("wb") as f:
        pickle.dump(raw, f, protocol=pickle.HIGHEST_PROTOCOL)
    print(json.dumps({"판정": judgement["판정"], "016": check}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
