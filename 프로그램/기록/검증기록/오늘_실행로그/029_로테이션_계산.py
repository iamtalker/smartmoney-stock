"""029: preregistered fixed one-year portfolio rotation evaluation."""
from __future__ import annotations

import json
import math
import sys
import argparse
import pickle
from pathlib import Path

import pandas as pd

from smartmoney import bear_score
from smartmoney.analysis.tracking import _closes
from smartmoney.portfolio_reinvest import _series, index_hold
from smartmoney.portfolio_rotation import portfolio_rotation

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
AS_OF = pd.Timestamp("2026-09-30")
BUNDLES = (("2020-04~2021-12", "2020-04", "2021-12"),
           ("2022-01~2023-06", "2022-01", "2023-06"),
           ("2023-07~2024-12", "2023-07", "2024-12"))


def fixed_inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str},
                        encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    indexes = {name: series.loc[series.index <= AS_OF] for name, series in bear_score.index_series().items()}
    cache = {}
    for code in sorted(picks["종목코드"].unique()):
        closes, breaks = _closes(code)
        cache[code] = ([(day, close) for day, close in closes if pd.Timestamp(day) <= AS_OF], breaks)
    return days, picks, indexes, cache


def load_reference():
    reference = pd.read_csv(LOG / "016_재투자_시작점별.csv",
                            dtype={"시작일": str, "방식": str, "매도방식": str}, encoding="utf-8-sig")
    return reference[(reference["N"].isin((3, 5))) & reference["매도방식"].eq("A")]


def rounded(value):
    return None if pd.isna(value) else round(float(value), 2)


def make_row(start, n, inst, mode, result, kospi):
    return {"시작일": start, "N": n, "방식": "적립식" if inst else "일시금", "모드": mode,
            "CAGR%": result["CAGR%"], "MDD%": result["MDD%"],
            "평균 보유 종목 수": result["평균 보유 종목 수"],
            "현금 비중 평균%": result["현금 비중 평균%"], "매수 건수": result["매수 건수"],
            "경과일": result["경과일"], "코스피 CAGR%": kospi["CAGR%"],
            "코스피 MDD%": kospi["MDD%"],
            "보유중_건너뜀_횟수": result.get("보유중_건너뜀_횟수", 0),
            "이전목록_채움_횟수": result.get("이전목록_채움_횟수", 0)}


def cell_summary(rows, mode, n, method):
    group = [r for r in rows if r["모드"] == mode and r["N"] == n and r["방식"] == method]
    return {"CAGR 중앙값%": rounded(pd.Series([r["CAGR%"] for r in group]).median()),
            "MDD 중앙값%": rounded(pd.Series([r["MDD%"] for r in group]).median()),
            "평균 보유 종목 수": rounded(pd.Series([r["평균 보유 종목 수"] for r in group]).mean()),
            "현금 비중 평균%": rounded(pd.Series([r["현금 비중 평균%"] for r in group]).mean()),
            "매수 건수 중앙값": rounded(pd.Series([r["매수 건수"] for r in group]).median())}


def judge(rows):
    output = []
    for n in (3, 5):
        for method in ("일시금", "적립식"):
            a = [r for r in rows if r["모드"] == "A" and r["N"] == n and r["방식"] == method]
            r_rows = [r for r in rows if r["모드"] == "R" and r["N"] == n and r["방식"] == method]
            ca = float(pd.Series([x["CAGR%"] for x in a]).median())
            cr = float(pd.Series([x["CAGR%"] for x in r_rows]).median())
            ma = float(pd.Series([x["MDD%"] for x in a]).median())
            mr = float(pd.Series([x["MDD%"] for x in r_rows]).median())
            bundle_results, wins = [], 0
            for label, lo, hi in BUNDLES:
                aa = [x["CAGR%"] for x in a if lo <= x["시작일"][:7] <= hi]
                rr = [x["CAGR%"] for x in r_rows if lo <= x["시작일"][:7] <= hi]
                median_a, median_r = float(pd.Series(aa).median()), float(pd.Series(rr).median())
                is_win = median_r > median_a
                wins += is_win
                bundle_results.append({"묶음": label, "A CAGR 중앙값%": rounded(median_a),
                                       "R CAGR 중앙값%": rounded(median_r), "R 우위": bool(is_win)})
            checks = {"기준1_CAGR_+1.0%p": cr - ca >= 1.0,
                      "기준2_MDD_허용범위": mr >= ma - 3 and mr >= -30,
                      "기준3_묶음_2개이상": wins >= 2}
            output.append({"N": n, "방식": method, "A CAGR 중앙값%": rounded(ca),
                           "R CAGR 중앙값%": rounded(cr), "R−A CAGR 차이(%p)": rounded(cr - ca),
                           "A MDD 중앙값%": rounded(ma), "R MDD 중앙값%": rounded(mr),
                           "기준": checks, "묶음별": bundle_results,
                           "통과": bool(all(checks.values()))})
    return output, bool(output) and all(x["통과"] for x in output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--aggregate-only", action="store_true", help="저장된 원시 결과로 집계만 다시 수행")
    args = parser.parse_args()
    raw_path = LOG / "029_로테이션_원시.pkl"
    if args.aggregate_only:
        with raw_path.open("rb") as f:
            raw = pickle.load(f)
        days, picks, indexes, cache = fixed_inputs()
        return aggregate(raw, days, picks, indexes, cache, load_reference())
    days, picks, indexes, cache = fixed_inputs()
    starts = days[:57]
    if len(starts) != 57:
        raise RuntimeError(f"시작점이 57개가 아닙니다: {len(starts)}")
    reference = load_reference()
    actual_a = {}
    rows = []
    rotation_results = {}
    kospi_results = {}
    print("029 A 재현 확인 시작", flush=True)
    for start_index, start in enumerate(starts, 1):
        for n in (3, 5):
            for inst in (False, True):
                result = bear_score.portfolio_reinvest(days, picks, indexes, cache, start, n, inst,
                                                       sell_mode="A")
                key = (start, n, "적립식" if inst else "일시금")
                actual_a[key] = result
                ref = reference[(reference["시작일"] == start) & (reference["N"] == n)
                                & (reference["방식"] == key[2])]
                if len(ref) != 1:
                    print(f"A 대조 행 누락/중복: {key}, 행수={len(ref)}")
                    sys.exit(1)
                for metric in ("CAGR%", "MDD%"):
                    expected, got = float(ref.iloc[0][metric]), float(result[metric])
                    if round(expected, 2) != round(got, 2):
                        print(f"A 재현 불일치 {key} {metric}: 016={expected:.8f}, 현재={got:.8f}, 차이={got-expected:.8f}")
                        sys.exit(1)
                kkey = (start, inst)
                if kkey not in kospi_results:
                    kospi_results[kkey] = index_hold(days, indexes, start, inst)
                rows.append(make_row(start, n, inst, "A", result, kospi_results[kkey]))
        print(f"A 대조 {start_index}/57: {start}", flush=True)
    print("A 재현 확인 PASS: 016 시작점별 CSV 228행, CAGR%·MDD% 소수 둘째 자리 일치", flush=True)

    for mode, fill_previous in (("R", True), ("R0", False)):
        for start_index, start in enumerate(starts, 1):
            for n in (3, 5):
                for inst in (False, True):
                    result = portfolio_rotation(days, picks, indexes, cache, start, n, inst, fill_previous)
                    key = (mode, start, n, "적립식" if inst else "일시금")
                    rotation_results[key] = result
                    rows.append(make_row(start, n, inst, mode, result, kospi_results[(start, inst)]))
            print(f"{mode} 계산 {start_index}/57: {start}", flush=True)

    raw = {"starts": starts, "rows": rows, "actual_a": actual_a,
           "rotation_results": rotation_results, "kospi_results": kospi_results,
           "days": days}
    with raw_path.open("wb") as f:
        pickle.dump(raw, f, protocol=pickle.HIGHEST_PROTOCOL)
    aggregate(raw, days, picks, indexes, cache, reference)


def aggregate(raw, days, picks, indexes, cache, reference):
    starts, rows, actual_a, rotation_results, kospi_results, days = (raw[k] for k in
        ("starts", "rows", "actual_a", "rotation_results", "kospi_results", "days"))
    table = pd.DataFrame(rows)
    judgments, candidate = judge(rows)
    summaries = []
    for n in (3, 5):
        for method in ("일시금", "적립식"):
            for mode in ("A", "R", "R0"):
                item = {"N": n, "방식": method, "모드": mode,
                        **cell_summary(rows, mode, n, method)}
                group = [x for x in rows if x["모드"] == mode and x["N"] == n and x["방식"] == method]
                recent = [x for x in group if x["시작일"] >= "2021-04-01"]
                item["2021-04_이후_CAGR_중앙값%"] = rounded(pd.Series([x["CAGR%"] for x in recent]).median())
                item["2021-04_이후_MDD_중앙값%"] = rounded(pd.Series([x["MDD%"] for x in recent]).median())
                kospi = [x["코스피 CAGR%"] for x in group]
                item["코스피_CAGR_중앙값%"] = rounded(pd.Series(kospi).median())
                item["코스피_MDD_중앙값%"] = rounded(pd.Series([x["코스피 MDD%"] for x in group]).median())
                a_summary = cell_summary(rows, "A", n, method)
                item["CAGR_A대비차이(%p)"] = rounded(item["CAGR 중앙값%"] - a_summary["CAGR 중앙값%"])
                item["MDD_A대비차이(%p)"] = rounded(item["MDD 중앙값%"] - a_summary["MDD 중앙값%"])
                summaries.append(item)

    bundle_summary = []
    for n in (3, 5):
        for method in ("일시금", "적립식"):
            for mode in ("A", "R", "R0"):
                group = [x for x in rows if x["N"] == n and x["방식"] == method and x["모드"] == mode]
                for label, lo, hi in BUNDLES:
                    vals = [x["CAGR%"] for x in group if lo <= x["시작일"][:7] <= hi]
                    bundle_summary.append({"N": n, "방식": method, "모드": mode,
                                           "묶음": label, "CAGR 중앙값%": rounded(pd.Series(vals).median())})

    diagnostics = {}
    for mode in ("R", "R0"):
        group_keys = [k for k in rotation_results if k[0] == mode]
        results = [rotation_results[k] for k in group_keys]
        fill_returns = [x["1년수익률%"] for res in results for x in res["이전목록_채움_매수"]
                        if x["1년수익률%"] is not None]
        sale_returns = [x for res in results for x in res["1년매도_수익률목록"]]
        diagnostics[mode] = {
            "보유중_건너뜀_횟수_합계": sum(x["보유중_건너뜀_횟수"] for x in results),
            "이전목록_채움_횟수_합계": sum(x["이전목록_채움_횟수"] for x in results),
            "이전목록_채움_매수_1년수익률_중앙값%": rounded(pd.Series(fill_returns).median()) if fill_returns else None,
            "이전목록_채움_매수_수익률_표본수": len(fill_returns),
            "1년매도_수익률_중앙값%": rounded(pd.Series(sale_returns).median()) if sale_returns else None,
            "1년매도_손실비율%": rounded(sum(x < 0 for x in sale_returns) / len(sale_returns) * 100) if sale_returns else None,
            "1년매도_건수": len(sale_returns),
            "평균_보유종목수": rounded(pd.Series([x["평균 보유 종목 수"] for x in results]).mean()),
            "현금_비중_평균%": rounded(pd.Series([x["현금 비중 평균%"] for x in results]).mean()),
        }

    examples = []
    # Pair rotation buys with A's first matching post-purchase "매도1" event.
    a_events = {(key[0], key[1], key[2]): result["매도 기록"] for key, result in actual_a.items()}
    a_buy_codes = {}
    for (start, n, method), ares in actual_a.items():
        for day in days:
            if not (start <= day <= str(AS_OF.date())):
                continue
            session_matches = indexes["코스피"].loc[pd.Timestamp(day):]
            if session_matches.empty:
                continue
            session = session_matches.index[0]
            candidates = picks[picks["기준일"] == day].head(n)
            codes = set()
            for _, row in candidates.iterrows():
                code = str(row["종목코드"]).zfill(6)
                if (code not in cache or pd.isna(row.get("기준가(원)"))
                        or any(pd.Timestamp(b) > pd.Timestamp(day) for b in cache[code][1])):
                    continue
                series = _series(cache[code][0]).loc[:AS_OF].reindex([session], method="ffill")
                price = float(series.iloc[0])
                if math.isfinite(price) and price > 0:
                    codes.add(code)
            a_buy_codes[(start, n, method, day)] = codes
    for key, result in rotation_results.items():
        if key[0] != "R":
            continue
        _, start, n, method = key
        inst = method == "적립식"
        for buy in result["매수 기록"]:
            ares = a_events[(start, n, method)]
            if buy["종목코드"] not in a_buy_codes.get((start, n, method, buy["기준일"]), set()):
                continue
            candidates = [e for e in ares if e["종목코드"] == buy["종목코드"]
                          and e["종류"] == "매도1" and e["매도일"] >= buy["매수일"]
                          and math.isclose(float(e["진입가"]), float(buy["진입가"]), rel_tol=0, abs_tol=1e-9)]
            if candidates:
                event = min(candidates, key=lambda x: x["매도일"])
                examples.append({"시작일": start, "N": n, "방식": method,
                                 "매수기준일": buy["기준일"], "종목코드": buy["종목코드"],
                                 "R_1년매도일": buy["매도일"], "R_1년수익률%": buy["1년수익률%"],
                                 "A_매도1일": event["매도일"], "A_매도1수익률%": event["수익률%"]})
            if len(examples) >= 5:
                break
        if len(examples) >= 5:
            break

    payload = {"as_of": str(AS_OF.date()), "starts": len(starts), "A_재현_확인": {
        "기준": "016 시작점별 CSV의 N=3·5, 일시금·적립식 228행에서 CAGR%·MDD% 소수 둘째 자리 일치",
        "결과": "PASS", "비교행수": len(reference)},
        "판정기준": "네 칸 모두 CAGR 중앙값 +1.0%p 이상, MDD는 A보다 3%p 넘게 나쁘지 않고 -30% 이상, 세 묶음 중 2개 이상 R 우위",
        "판정_칸별": judgments, "최종판정": "후보" if candidate else "불채택",
        "요약": summaries, "묶음별_CAGR_중앙값": bundle_summary,
        "진단": diagnostics, "A와_R_비교_사례_5건": examples}
    (LOG / "029_로테이션_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                                                     encoding="utf-8")
    table.to_csv(LOG / "029_로테이션_시작점별.csv", index=False, encoding="utf-8-sig")
    print("\n029 요약 (CAGR 중앙값 / MDD 중앙값)")
    print(pd.DataFrame(summaries)[["N", "방식", "모드", "CAGR 중앙값%", "MDD 중앙값%",
                                  "2021-04_이후_CAGR_중앙값%", "코스피_CAGR_중앙값%"]].to_string(index=False))
    print("\n판정")
    print(pd.DataFrame(judgments)[["N", "방식", "R CAGR 중앙값%", "R−A CAGR 차이(%p)",
                                   "기준", "통과"]].to_string(index=False))
    print(f"최종 판정: {'후보' if candidate else '불채택'}")


if __name__ == "__main__":
    main()
