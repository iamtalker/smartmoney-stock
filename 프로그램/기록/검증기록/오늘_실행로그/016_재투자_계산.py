"""016: 오래 보유 매도 규칙 4안(A/B/C/D)을 013 재투자 계산으로 비교.

입력은 013과 같은 009 고정 기준선(기준일 75개, 추천 537건, 2026-09-30 상한).
거르기 탈락 명단은 output/전략검증/캐시/v9_filter_by_day.json.
먼저 A(기존 방식)가 013 결과와 소수 둘째 자리까지 같은지 확인하고, 다르면 중단한다.
"""
import json
import math
from pathlib import Path

import pandas as pd

from smartmoney import bear_score
from smartmoney.portfolio_reinvest import index_hold
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
CHECKPOINT = ROOT / "output" / "전략검증" / "캐시" / "v9_filter_by_day.json"
AS_OF = pd.Timestamp("2026-09-30")
MODES = ("A", "B", "C", "D")
BUNDLES = (("2020-04~2021-12", "2020-04", "2021-12"),
           ("2022-01~2023-06", "2022-01", "2023-06"),
           ("2023-07~2024-12", "2023-07", "2024-12"))
METRICS = ("CAGR%", "MDD%", "평균 보유 종목 수", "현금 비중 평균%", "코스피 CAGR%", "코스피 MDD%")


def fixed_inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    indexes = {name: series.loc[series.index <= AS_OF] for name, series in bear_score.index_series().items()}
    cache = {}
    for code in sorted(picks["종목코드"].unique()):
        closes, breaks = _closes(code)
        cache[code] = ([(day, close) for day, close in closes if pd.Timestamp(day) <= AS_OF], breaks)
    raw = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
    survivors = {day: set(str(c).zfill(6) for c in codes) for day, codes in raw.items()}
    return days, picks, indexes, cache, survivors


def run_cell(inputs, start, n, installment, mode):
    days, picks, indexes, cache, survivors = inputs
    return bear_score.portfolio_reinvest(days, picks, indexes, cache, start, n, installment,
                                         sell_mode=mode, survivors=survivors)


def annual_returns(result, years):
    nav = result["nav"]
    output = {}
    for year in years:
        series = nav.loc[(nav.index.year == year)]
        prior = nav.loc[nav.index < pd.Timestamp(f"{year}-01-01")]
        if len(series):
            base = float(prior.iloc[-1]) if len(prior) else float(series.iloc[0])
            output[str(year)] = round((float(series.iloc[-1]) / base - 1) * 100, 2) if base else None
    return output


def event_stats(stock):
    events = stock["매도 기록"]
    price = [e for e in events if e["종류"] in ("매도1", "매도2")]
    drop = [e for e in events if e["종류"] == "탈락"]
    proceeds = sum(e["매도금액"] for e in events)
    years = stock["경과일"] / 365.2425
    avg_value = stock["평균 평가액"]
    return {
        "평균 보유일수": sum(e["매도금액"] * e["보유일수"] for e in events) / proceeds if proceeds else float("nan"),
        "연 회전율%": proceeds / years / avg_value * 100 if years > 0 and avg_value > 0 else float("nan"),
        "매도 횟수": len(price),
        "탈락 횟수": len(drop),
        "탈락 손실 횟수": sum(1 for e in drop if e["수익률%"] < 0),
        "가격매도 몫": sum(e["매도금액"] for e in price),
        "가격매도 몫×수익률": sum(e["매도금액"] * e["수익률%"] for e in price),
        "탈락 몫": sum(e["매도금액"] for e in drop),
        "탈락 몫×수익률": sum(e["매도금액"] * e["수익률%"] for e in drop),
    }


def make_row(start, n, installment, mode, stock, index):
    mode_name = "적립식" if installment else "일시금"
    return {"시작일": start, "N": n, "방식": mode_name, "매도방식": mode,
            "CAGR%": stock["CAGR%"], "MDD%": stock["MDD%"],
            "평균 보유 종목 수": stock["평균 보유 종목 수"], "현금 비중 평균%": stock["현금 비중 평균%"],
            **event_stats(stock),
            "코스피 CAGR%": index["CAGR%"], "코스피 MDD%": index["MDD%"]}


def median_stats(values):
    series = pd.Series(list(values), dtype="float64")
    return {"중앙값": round(float(series.median()), 2), "최저": round(float(series.min()), 2),
            "최고": round(float(series.max()), 2)}


def check_against_013(rows, first_stock_default, first_stock_explicit):
    """A(명시 호출)가 013 시작점별 표와 소수 둘째 자리까지 같은지, 기본 호출과도 같은지 확인."""
    mine = pd.DataFrame([r for r in rows if r["매도방식"] == "A"])
    ref = pd.read_csv(LOG / "013_재투자_시작점별.csv", dtype={"시작일": str, "방식": str}, encoding="utf-8-sig")
    merged = ref.merge(mine, on=["시작일", "N", "방식"], suffixes=("_013", "_016"))
    report = {"행 수(013/016 매칭)": [len(ref), len(merged)], "항목별 최대 차이": {}}
    failed = len(merged) != len(ref) or len(merged) != len(mine)
    for col in METRICS:
        a, b = merged[f"{col}_013"], merged[f"{col}_016"]
        diff = (a - b).abs()
        same = (diff < 0.005) | (a.isna() & b.isna())
        report["항목별 최대 차이"][col] = None if diff.dropna().empty else round(float(diff.max()), 6)
        if not same.all():
            failed = True
    # 기본 호출(sell_mode 생략)과 명시 A가 같아야 함.
    for key in ("CAGR%", "MDD%", "평균 보유 종목 수", "현금 비중 평균%"):
        if not math.isclose(first_stock_default[key], first_stock_explicit[key], rel_tol=0, abs_tol=1e-9):
            failed = True
            report.setdefault("기본 호출 불일치", []).append(key)
    # 013 요약 중앙값 대조
    ref_json = json.loads((LOG / "013_재투자_결과.json").read_text(encoding="utf-8"))
    summary_ok = True
    for item in ref_json["summary"]:
        group = mine[(mine["N"] == item["N"]) & (mine["방식"] == item["방식"])]
        got = median_stats(group["CAGR%"])
        if got != item["CAGR 중앙값%"]:
            summary_ok = False
    report["013 요약 CAGR 중앙값 일치"] = summary_ok
    if not summary_ok:
        failed = True
    report["결과"] = "PASS" if not failed else "FAIL"
    return report, failed


def pooled(group):
    price_p, price_w = group["가격매도 몫"].sum(), group["가격매도 몫×수익률"].sum()
    drop_p, drop_w = group["탈락 몫"].sum(), group["탈락 몫×수익률"].sum()
    return {
        "가격매도 몫 수익률%": round(float(price_w / price_p), 2) if price_p else None,
        "탈락 몫 수익률%": round(float(drop_w / drop_p), 2) if drop_p else None,
        "탈락 횟수 평균(시작점당)": round(float(group["탈락 횟수"].mean()), 2),
        "탈락 손실 비율%": round(float(group["탈락 손실 횟수"].sum() / group["탈락 횟수"].sum() * 100), 1)
        if group["탈락 횟수"].sum() else None,
    }


def judge(table):
    results = []
    for n in (3, 5):
        for mode_name in ("일시금", "적립식"):
            base = table[(table["N"] == n) & (table["방식"] == mode_name)]
            a = base[base["매도방식"] == "A"]
            for mode in ("B", "C", "D"):
                x = base[base["매도방식"] == mode]
                ca, cx = float(a["CAGR%"].median()), float(x["CAGR%"].median())
                ma, mx = float(a["MDD%"].median()), float(x["MDD%"].median())
                bundles, wins = [], 0
                for label, lo, hi in BUNDLES:
                    months = a["시작일"].str[:7]
                    sa = float(a[(months >= lo) & (months <= hi)]["CAGR%"].median())
                    sx = float(x[(x["시작일"].str[:7] >= lo) & (x["시작일"].str[:7] <= hi)]["CAGR%"].median())
                    bundles.append({"묶음": label, "A": round(sa, 2), mode: round(sx, 2), "B-A 방향 우위": sx > sa})
                    wins += sx > sa
                c1 = cx - ca >= 1.0
                c2 = (mx >= ma - 3) and (mx >= -30)
                c3 = wins >= 2
                results.append({"N": n, "방식": mode_name, "매도방식": mode,
                                "CAGR 중앙값 A": round(ca, 2), "CAGR 중앙값": round(cx, 2),
                                "차이(%p)": round(cx - ca, 2), "기준1 통과": bool(c1),
                                "MDD 중앙값 A": round(ma, 2), "MDD 중앙값": round(mx, 2),
                                "기준2 통과": bool(c2), "묶음": bundles, "묶음 우위 수": wins,
                                "기준3 통과": bool(c3), "통과": bool(c1 and c2 and c3)})
    candidates = {}
    for mode in ("B", "C", "D"):
        rows = [r for r in results if r["매도방식"] == mode]
        candidates[mode] = all(r["통과"] for r in rows)
    lead = None
    passing = [m for m in ("B", "C", "D") if candidates[m]]
    if passing:
        lead = max(passing, key=lambda m: float(table[(table["N"] == 3) & (table["방식"] == "일시금")
                                                      & (table["매도방식"] == m)]["CAGR%"].median()))
    return results, candidates, lead


def main():
    inputs = fixed_inputs()
    days, picks, indexes, cache, survivors = inputs
    starts = days[:57]
    assert len(starts) == 57, len(starts)
    cells = [(n, inst) for n in (1, 3, 5, 10) for inst in (False, True)]
    rows = []
    indexes_cache = {}

    # 1단계: A(기존 방식)를 013과 대조. 실패하면 B~D는 계산하지 않고 중단.
    for start in starts:
        for n, inst in cells:
            stock = run_cell(inputs, start, n, inst, "A")
            key = (start, inst)
            if key not in indexes_cache:
                indexes_cache[key] = index_hold(days, indexes, start, inst)
            rows.append(make_row(start, n, inst, "A", stock, indexes_cache[key]))
    first = starts[0]
    default_stock = bear_score.portfolio_reinvest(days, picks, indexes, cache, first, 3, False)
    explicit_stock = run_cell(inputs, first, 3, False, "A")
    check, failed = check_against_013(rows, default_stock, explicit_stock)
    print("013 대조:", json.dumps(check, ensure_ascii=False, indent=2), flush=True)
    if failed:
        raise SystemExit("A가 013과 다릅니다. B~D 계산을 중단합니다. 원인을 먼저 확인하세요.")

    # 2단계: B, C, D.
    for mode in ("B", "C", "D"):
        for start in starts:
            for n, inst in cells:
                stock = run_cell(inputs, start, n, inst, mode)
                key = (start, inst)
                if key not in indexes_cache:
                    indexes_cache[key] = index_hold(days, indexes, start, inst)
                rows.append(make_row(start, n, inst, mode, stock, indexes_cache[key]))
        print(f"{mode} 완료", flush=True)

    table = pd.DataFrame(rows)

    summary = []
    for n in (1, 3, 5, 10):
        for mode_name in ("일시금", "적립식"):
            for mode in MODES:
                group = table[(table["N"] == n) & (table["방식"] == mode_name) & (table["매도방식"] == mode)]
                summary.append({
                    "N": n, "방식": mode_name, "매도방식": mode,
                    "CAGR 중앙값%": median_stats(group["CAGR%"]),
                    "MDD 중앙값%": median_stats(group["MDD%"]),
                    "평균 보유일수 중앙값": round(float(group["평균 보유일수"].median()), 1),
                    "연 회전율 중앙값%": round(float(group["연 회전율%"].median()), 1),
                    "현금 비중 평균%": round(float(group["현금 비중 평균%"].mean()), 2),
                    "평균 보유 종목 수 중앙값": round(float(group["평균 보유 종목 수"].median()), 2),
                    "탈락 횟수 평균": round(float(group["탈락 횟수"].mean()), 2),
                    **pooled(group),
                })
            kospi = table[(table["N"] == n) & (table["방식"] == mode_name) & (table["매도방식"] == "A")]
            summary.append({"N": n, "방식": mode_name, "매도방식": "KOSPI 보유",
                            "CAGR 중앙값%": median_stats(kospi["코스피 CAGR%"]),
                            "MDD 중앙값%": median_stats(kospi["코스피 MDD%"])})

    judgment, candidates, lead = judge(table)

    bundle_rows = []
    for n in (3, 5):
        for mode_name in ("일시금", "적립식"):
            for mode in MODES:
                for label, lo, hi in BUNDLES:
                    months = table["시작일"].str[:7]
                    group = table[(table["N"] == n) & (table["방식"] == mode_name) & (table["매도방식"] == mode)
                                  & (months >= lo) & (months <= hi)]
                    bundle_rows.append({"N": n, "방식": mode_name, "매도방식": mode, "묶음": label,
                                        "CAGR 중앙값%": round(float(group["CAGR%"].median()), 2)})

    annual = []
    for mode in MODES:
        for mode_name, inst in (("일시금", False), ("적립식", True)):
            stock = run_cell(inputs, first, 3, inst, mode)
            annual.append({"N": 3, "방식": mode_name, "매도방식": mode,
                           **annual_returns(stock, range(2020, 2027))})
    for mode_name, inst in (("일시금", False), ("적립식", True)):
        idx = index_hold(days, indexes, first, inst)
        annual.append({"N": 3, "방식": mode_name, "매도방식": "KOSPI 보유",
                       **annual_returns(idx, range(2020, 2027))})

    payload = {"as_of": str(AS_OF.date()), "days": len(days), "starts": len(starts),
               "A 재현 확인(013)": check,
               "판정 기준": "N=3·N=5 일시금·적립식 네 칸 모두: 기준1(CAGR 중앙값 A보다 +1.0%p 이상), "
                          "기준2(MDD 중앙값 A보다 3%p 넘게 나쁘지 않고 -30%보다 나쁘지 않음), "
                          "기준3(세 묶음 중 2개 이상에서 묶음별 CAGR 중앙값이 A보다 높음)",
               "판정": judgment, "채택 후보(네 칸 모두 통과)": candidates,
               "1순위(N=3 일시금 CAGR 중앙값 최고)": lead,
               "summary": summary, "묶음별": bundle_rows,
               "annual_start_2020_04_N3": annual}
    (LOG / "016_재투자_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    table.to_csv(LOG / "016_재투자_시작점별.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(annual).to_csv(LOG / "016_재투자_연도별.csv", index=False, encoding="utf-8-sig")
    print(json.dumps({"판정": [(r["N"], r["방식"], r["매도방식"], r["통과"]) for r in judgment],
                      "후보": candidates, "1순위": lead}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
