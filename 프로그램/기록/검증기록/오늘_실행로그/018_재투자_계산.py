"""018: 탈락 원인 분해(B·C 탈락 매도마다 거짓이었던 v9 조건) + 사업 악화 매도 방식 E·F·G 재투자 계산.

입력은 016과 같은 009 고정 기준선. 거르기 명단은 v9_filter_by_day.json, 조건별 값은 v9_cond_by_day.json(018_조건별_캐시.py).
사업 조건 명단 = universe - (B·C·E·F·I·J 중 거짓). 값이 없는 종목(unknown)은 보유로 본다.
먼저 A를 013·016과 대조하고, 다르면 중단한다. B·C(N=3)는 016 결과와 같은지도 확인한다.
"""
import importlib.util
import json
from pathlib import Path

import pandas as pd

from smartmoney import bear_score
from smartmoney.portfolio_reinvest import index_hold

HERE = Path(__file__).resolve().parent
LOG = HERE
ROOT = HERE.parents[2]
COND_CACHE = ROOT / "output" / "전략검증" / "캐시" / "v9_cond_by_day.json"
LETTERS = "ABCDEFGHIJ"
BUSINESS = ("B", "C", "E", "F", "I", "J")   # 사업 조건(A·D 시총·거래대금 제외, G·H 고정 속성 제외)
PERIOD_BUNDLES = (("2020-04~2021-12", "2020-04", "2021-12"),
                  ("2022-01~2023-06", "2022-01", "2023-06"),
                  ("2023-07~2024-12", "2023-07", "2024-12"))
STARTS_FROM_2021_04 = "2021-04"
GAP_DAYS = ("2020-04-29", "2021-03-31")


def load_016():
    spec = importlib.util.spec_from_file_location("r016", LOG / "016_재투자_계산.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def business_survivors(cond: dict, candidates: set) -> dict:
    out = {}
    for day, item in cond.items():
        if not item["universe"]:
            continue   # 자료가 없는 날은 빼서, 전부 탈락으로 팔리는 일을 막는다.
        bad = set()
        for letter in BUSINESS:
            # 값이 있는 거짓만 매도 신호. 결측(unknown)은 보유한다.
            bad |= set(item["cond"][letter]["fail"])
        out[day] = candidates - bad
    return out


def run_cell(m, inputs, business, start, n, installment, mode):
    days, picks, indexes, cache, survivors = inputs
    return bear_score.portfolio_reinvest(days, picks, indexes, cache, start, n, installment,
                                         sell_mode=mode, survivors=survivors, business_survivors=business)


def compare_a_016(m, rows, ref):
    current = pd.DataFrame(rows)
    keys = ["시작일", "N", "방식", "매도방식"]
    previous = ref.loc[ref["매도방식"] == "A"]
    merged = current.merge(previous, on=keys, suffixes=("", "_016"), validate="one_to_one")
    failures = {}
    for col in current.columns.difference(keys):
        actual, expected = merged[col], merged[f"{col}_016"]
        diff = (actual - expected).abs()
        count = int((~(diff.le(1e-6) | (actual.isna() & expected.isna()))).sum())
        if count:
            failures[col] = {"건수": count, "최대 차이": float(diff.max()) if diff.notna().any() else None}
    result = json.loads((LOG / "016_재투자_결과.json").read_text(encoding="utf-8"))
    mismatched = []
    for entry in result["summary"]:
        if entry["매도방식"] != "A":
            continue
        group = current[(current["N"] == entry["N"]) & (current["방식"] == entry["방식"])]
        if (m.median_stats(group["CAGR%"]) != entry["CAGR 중앙값%"]
                or m.median_stats(group["MDD%"]) != entry["MDD 중앙값%"]):
            mismatched.append([entry["N"], entry["방식"]])
    info = {"현재/기준/일치 행수": [len(current), len(previous), len(merged)],
            "불일치 항목": failures, "요약 CAGR/MDD 불일치": mismatched}
    return info, len(current) != len(merged) or len(previous) != len(merged) or bool(failures or mismatched)


def business_unknown_counts(cond, days, picks):
    first_seen = picks.groupby("종목코드")["기준일"].min().to_dict()
    counts = {"자료 없음 기준일": 0, "판정 불가 종목이 있는 기준일": 0, "판정 불가 종목·기준일 조합": 0}
    for day in days:
        eligible = {code for code, first in first_seen.items() if first < day}
        if not eligible:
            continue
        item = cond.get(day)
        if not item or not item["universe"]:
            counts["자료 없음 기준일"] += 1
            undetermined = eligible
        else:
            unknown = eligible - set(item["universe"])
            failed = set()
            for letter in BUSINESS:
                unknown.update(item["cond"][letter]["unknown"])
                failed.update(item["cond"][letter]["fail"])
            undetermined = (unknown & eligible) - failed
        counts["판정 불가 종목이 있는 기준일"] += bool(undetermined)
        counts["판정 불가 종목·기준일 조합"] += len(undetermined)
    return counts


def judge18(table):
    """016과 같은 기준. N=3·N=5 × 일시금·적립식 네 칸 모두 통과해야 채택 후보."""
    results = []
    for n in (3, 5):
        for mode_name in ("일시금", "적립식"):
            base = table[(table["N"] == n) & (table["방식"] == mode_name)]
            a = base[base["매도방식"] == "A"]
            ca, ma = float(a["CAGR%"].median()), float(a["MDD%"].median())
            for mode in ("E", "F", "G"):
                x = base[base["매도방식"] == mode]
                cx, mx = float(x["CAGR%"].median()), float(x["MDD%"].median())
                wins, bundles = 0, []
                months = a["시작일"].str[:7]
                for label, lo, hi in PERIOD_BUNDLES:
                    sa = float(a[(months >= lo) & (months <= hi)]["CAGR%"].median())
                    sx = float(x[(x["시작일"].str[:7] >= lo) & (x["시작일"].str[:7] <= hi)]["CAGR%"].median())
                    bundles.append({"묶음": label, "A": round(sa, 2), mode: round(sx, 2)})
                    wins += sx > sa
                c1 = cx - ca >= 1.0
                c2 = (mx >= ma - 3) and (mx >= -30)
                c3 = wins >= 2
                results.append({"N": n, "방식": mode_name, "매도방식": mode,
                                "CAGR 중앙값 A": round(ca, 2), "CAGR 중앙값": round(cx, 2),
                                "차이(%p)": round(cx - ca, 2), "기준1": bool(c1),
                                "MDD 중앙값 A": round(ma, 2), "MDD 중앙값": round(mx, 2), "기준2": bool(c2),
                                "묶음": bundles, "묶음 우위 수": wins, "기준3": bool(c3),
                                "통과": bool(c1 and c2 and c3)})
    passing = {mode: all(r["통과"] for r in results if r["매도방식"] == mode) for mode in ("E", "F", "G")}
    return results, passing


def attribution(rows: list, cond: dict) -> pd.DataFrame:
    """탈락 매도마다 그 기준일에 거짓(또는 값 없음)이었던 조건을 셈. 여러 조건이면 각각 센다."""
    total = len(rows)
    buckets = {k: {"건수": 0, "몫": 0.0, "몫×수익률": 0.0} for k in list(LETTERS) + ["값 없음(어느 조건이든)", "자료 밖(universe 밖)", "사유 없음"]}
    for row in rows:
        item = cond.get(row["기준일"])
        amount, ret = row["매도금액"], row["수익률%"]
        if item is None or row["종목코드"] not in item["universe"]:
            keys = ["자료 밖(universe 밖)"]
        else:
            keys = [L for L in LETTERS if row["종목코드"] in item["cond"][L]["fail"]]
            unknown = [L for L in LETTERS if row["종목코드"] in item["cond"][L]["unknown"]]
            if unknown:
                keys.append("값 없음(어느 조건이든)")
            if not keys:
                keys = ["사유 없음"]
        for key in keys:
            bucket = buckets[key]
            bucket["건수"] += 1
            bucket["몫"] += amount
            bucket["몫×수익률"] += amount * ret
    out = []
    for key, bucket in buckets.items():
        out.append({"조건": key, "건수": bucket["건수"],
                    "비율%(탈락 총건수 대비, 중복 셈)": round(bucket["건수"] / total * 100, 1) if total else None,
                    "몫 수익률%": round(bucket["몫×수익률"] / bucket["몫"], 2) if bucket["몫"] else None})
    return pd.DataFrame(out)


def main():
    m = load_016()
    days, picks, indexes, cache, survivors = m.fixed_inputs()
    cond = json.loads(COND_CACHE.read_text(encoding="utf-8"))
    business = business_survivors(cond, set(picks["종목코드"]))
    inputs = (days, picks, indexes, cache, survivors)
    starts = days[:57]
    assert len(starts) == 57
    cells = [(n, inst) for n in (1, 3, 5, 10) for inst in (False, True)]
    rows, indexes_cache, drop_rows = [], {}, []

    def index_for(start, inst):
        if (start, inst) not in indexes_cache:
            indexes_cache[(start, inst)] = index_hold(days, indexes, start, inst)
        return indexes_cache[(start, inst)]

    # 1단계: A를 013과 대조.
    for start in starts:
        for n, inst in cells:
            stock = run_cell(m, inputs, business, start, n, inst, "A")
            rows.append(m.make_row(start, n, inst, "A", stock, index_for(start, inst)))
    first = starts[0]
    default_stock = bear_score.portfolio_reinvest(days, picks, indexes, cache, first, 3, False, survivors=survivors)
    explicit_stock = run_cell(m, inputs, business, first, 3, False, "A")
    check, failed = m.check_against_013(rows, default_stock, explicit_stock)
    print("013 대조(A):", json.dumps(check, ensure_ascii=False, indent=2), flush=True)
    if failed:
        raise SystemExit("A가 013과 다릅니다. 계산을 중단합니다.")

    ref016 = pd.read_csv(LOG / "016_재투자_시작점별.csv", dtype={"시작일": str, "방식": str}, encoding="utf-8-sig")
    check016, failed = compare_a_016(m, rows, ref016)
    print("016 대조(A):", json.dumps(check016, ensure_ascii=False, indent=2), flush=True)
    if failed:
        raise SystemExit("A가 016과 다릅니다. 계산을 중단합니다.")

    # 2단계: B·C(N=3)는 016 결과와 같은지, 탈락 원인 분해용 매도 기록을 모은다.
    b_c_rows = []
    for mode in ("B", "C"):
        for start in starts:
            for inst in (False, True):
                stock = run_cell(m, inputs, business, start, 3, inst, mode)
                row = m.make_row(start, 3, inst, mode, stock, index_for(start, inst))
                rows.append(row)
                b_c_rows.append(row)
                for e in stock["매도 기록"]:
                    if e["종류"] == "탈락":
                        drop_rows.append({"방식": "일시금" if not inst else "적립식", "매도방식": mode,
                                          "시작일": start, "기준일": e["탈락 기준일"], "종목코드": e["종목코드"],
                                          "수익률%": e["수익률%"], "매도금액": e["매도금액"]})
        print(f"{mode} 완료", flush=True)
    b_c = pd.DataFrame(b_c_rows)
    prev = ref016[ref016["매도방식"].isin(["B", "C"]) & (ref016["N"] == 3)]
    merged = b_c.merge(prev, on=["시작일", "N", "방식", "매도방식"], suffixes=("", "_016"),
                       validate="one_to_one")
    same_b_c = {col: round(float((merged[col] - merged[f"{col}_016"]).abs().max()), 9)
                for col in ("CAGR%", "MDD%", "평균 보유 종목 수", "현금 비중 평균%")}
    print("B·C(N=3) 016 대조 최대 차이:", same_b_c, flush=True)
    if len(merged) != len(b_c) or len(merged) != len(prev) or any(not v <= 1e-6 for v in same_b_c.values()):
        raise SystemExit("B·C 결과가 016과 다릅니다. 계산을 중단합니다.")

    # 3단계: E·F·G (N=3, N=5).
    for mode in ("E", "F", "G"):
        for start in starts:
            for n in (3, 5):
                for inst in (False, True):
                    stock = run_cell(m, inputs, business, start, n, inst, mode)
                    rows.append(m.make_row(start, n, inst, mode, stock, index_for(start, inst)))
        print(f"{mode} 완료", flush=True)

    table = pd.DataFrame(rows)
    table.to_csv(LOG / "018_재투자_시작점별.csv", index=False, encoding="utf-8-sig")

    # 요약(N=3·5, A·E·F·G·KOSPI)
    summary = []
    for n in (3, 5):
        for mode_name in ("일시금", "적립식"):
            for mode in ("A", "E", "F", "G"):
                group = table[(table["N"] == n) & (table["방식"] == mode_name) & (table["매도방식"] == mode)]
                summary.append({"N": n, "방식": mode_name, "매도방식": mode,
                                "CAGR 중앙값%": m.median_stats(group["CAGR%"]),
                                "MDD 중앙값%": m.median_stats(group["MDD%"]),
                                "평균 보유일수 중앙값": round(float(group["평균 보유일수"].median()), 1),
                                "연 회전율 중앙값%": round(float(group["연 회전율%"].median()), 1),
                                "현금 비중 평균%": round(float(group["현금 비중 평균%"].mean()), 2),
                                "탈락 횟수 평균": round(float(group["탈락 횟수"].mean()), 2),
                                **m.pooled(group)})
            kospi = table[(table["N"] == n) & (table["방식"] == mode_name) & (table["매도방식"] == "A")]
            summary.append({"N": n, "방식": mode_name, "매도방식": "KOSPI 보유",
                            "CAGR 중앙값%": m.median_stats(kospi["코스피 CAGR%"]),
                            "MDD 중앙값%": m.median_stats(kospi["코스피 MDD%"])})

    judgment, passing = judge18(table[table["매도방식"].isin(["A", "E", "F", "G"])])

    # 2021-04 이후 시작점(45개) 공정 비교
    late = table[table["시작일"].str[:7] >= STARTS_FROM_2021_04]
    fair = []
    for n in (3, 5):
        for mode_name in ("일시금", "적립식"):
            for mode in ("A", "E", "F", "G", "KOSPI"):
                if mode == "KOSPI":
                    grp = late[(late["N"] == n) & (late["방식"] == mode_name) & (late["매도방식"] == "A")]
                    cagr = grp["코스피 CAGR%"]
                    beat = None
                else:
                    grp = late[(late["N"] == n) & (late["방식"] == mode_name) & (late["매도방식"] == mode)]
                    cagr = grp["CAGR%"]
                    beat = round(float((grp["CAGR%"].values > grp["코스피 CAGR%"].values).mean() * 100), 1)
                fair.append({"N": n, "방식": mode_name, "안": mode, "시작점 수": int(len(grp)),
                             "CAGR 중앙값%": round(float(cagr.median()), 2),
                             "코스피를 이긴 시작점 비율%": beat})

    # 탈락 원인 분해
    attr_frames = []
    for mode_name in ("일시금", "적립식"):
        for mode in ("B", "C"):
            part = attribution([r for r in drop_rows if r["방식"] == mode_name and r["매도방식"] == mode], cond)
            part.insert(0, "매도방식", mode)
            part.insert(0, "방식", mode_name)
            attr_frames.append(part)
    attr = pd.concat(attr_frames, ignore_index=True)
    attr.to_csv(LOG / "018_탈락원인.csv", index=False, encoding="utf-8-sig")

    # 2020-04~2021-03 공백 원인: 12개 기준일의 조건별 통과 수
    gap_days = [d for d in days if GAP_DAYS[0] <= d <= GAP_DAYS[1]]
    gap = []
    for day in gap_days + [days[12]]:
        item = cond[day]
        universe = len(item["universe"])
        row = {"기준일": day, "종목 수": universe}
        bad_any = set()
        for letter in LETTERS:
            fail = set(item["cond"][letter]["fail"])
            unknown = set(item["cond"][letter]["unknown"])
            row[f"{letter} 통과"] = universe - len(fail | unknown)
            row[f"{letter} 값없음"] = len(unknown)
            bad_any |= fail | unknown
        row["전부 통과(거르기)"] = universe - len(bad_any)
        gap.append(row)
    gap_df = pd.DataFrame(gap)
    gap_df.to_csv(LOG / "018_공백_조건별.csv", index=False, encoding="utf-8-sig")

    payload = {"A 재현(013 대조)": check, "A 재현(016 대조)": check016,
               "B·C(N=3) 016 대조 최대 차이": same_b_c,
               "판정 기준": "N=3·N=5 일시금·적립식 네 칸 모두: 기준1(CAGR 중앙값 A보다 +1.0%p 이상), "
                          "기준2(MDD 중앙값 A보다 3%p 넘게 나쁘지 않고 -30%보다 나쁘지 않음), "
                          "기준3(세 묶음 중 2개 이상에서 묶음별 CAGR 중앙값이 A보다 높음)",
               "판정": judgment, "통과(네 칸 모두)": passing,
               "summary": summary, "2021-04 이후 시작점 공정 비교": fair,
               "기준일 수": len(days), "시작점 수": len(starts), "사업 조건 명단 기준일 수": len(business),
               "사업 조건 자료 부족": business_unknown_counts(cond, days, picks)}
    (LOG / "018_재투자_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                                              encoding="utf-8")
    print(json.dumps({"판정": [(r["N"], r["방식"], r["매도방식"], r["CAGR 중앙값"], r["기준1"], r["기준2"], r["기준3"],
                              r["통과"]) for r in judgment], "통과": passing}, ensure_ascii=False, indent=2))
    print(attr.to_string(index=False))
    print(gap_df.to_string(index=False))


if __name__ == "__main__":
    main()
