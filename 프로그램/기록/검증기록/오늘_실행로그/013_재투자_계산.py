"""013: fixed 009 inputs, v9 two-tranche sale proceeds reinvestment."""
import json
from pathlib import Path

import pandas as pd

from smartmoney import bear_score
from smartmoney.portfolio_reinvest import index_hold
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
AS_OF = pd.Timestamp("2026-09-30")


def fixed_inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    indexes = {name: series.loc[series.index <= AS_OF] for name, series in bear_score.index_series().items()}
    cache = {}
    for code in sorted(picks["종목코드"].unique()):
        closes, breaks = _closes(code)
        cache[code] = ([(day, close) for day, close in closes if pd.Timestamp(day) <= AS_OF], breaks)
    return days, picks, indexes, cache


def summarize(rows, key):
    values = pd.Series([row[key] for row in rows], dtype="float64")
    return {"중앙값": round(float(values.median()), 2), "최저": round(float(values.min()), 2),
            "최고": round(float(values.max()), 2)}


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


def fake_price_unit_test():
    dates = pd.to_datetime(["2024-01-31", "2024-02-29", "2024-03-29"])
    indexes = {"코스피": pd.Series([100, 100, 100], index=dates)}
    picks = pd.DataFrame([
        {"기준일": "2024-01-31", "종목코드": "000001", "기준가(원)": 100,
         "매도1": 110, "매도2": 120},
        {"기준일": "2024-03-29", "종목코드": "000002", "기준가(원)": 100,
         "매도1": 150, "매도2": 200},
    ])
    cache = {
        "000001": (list(zip([str(d.date()) for d in dates], [100, 110, 110])), []),
        "000002": (list(zip([str(d.date()) for d in dates], [100, 100, 100])), []),
    }
    result = bear_score.portfolio_reinvest([str(d.date()) for d in dates], picks, indexes,
                                           cache, "2024-01-31", 1, False)
    assert result["매수 건수"] == 2, result
    assert "000002" in result["최종 보유 코드"], result
    return {"매수 건수": result["매수 건수"], "최종 보유 코드": result["최종 보유 코드"]}


def main():
    unit = fake_price_unit_test()
    days, picks, indexes, cache = fixed_inputs()
    starts = days[:57]
    result_rows, by_key = [], {}
    for start in starts:
        for n in (1, 3, 5, 10):
            for installment in (False, True):
                stock = bear_score.portfolio_reinvest(days, picks, indexes, cache, start, n, installment)
                index = index_hold(days, indexes, start, installment)
                mode = "적립식" if installment else "일시금"
                result_rows.append({"시작일": start, "N": n, "방식": mode, **{k: stock[k] for k in
                                   ("CAGR%", "MDD%", "평균 보유 종목 수", "현금 비중 평균%")},
                                   "코스피 CAGR%": index["CAGR%"], "코스피 MDD%": index["MDD%"]})
                by_key[(start, n, installment)] = stock

    table = pd.DataFrame(result_rows)
    summary = []
    for n in (1, 3, 5, 10):
        for installment in (False, True):
            mode = "적립식" if installment else "일시금"
            group = table[(table["N"] == n) & (table["방식"] == mode)]
            summary.append({"N": n, "방식": mode,
                            "CAGR 중앙값%": summarize(group.to_dict("records"), "CAGR%"),
                            "MDD 중앙값%": summarize(group.to_dict("records"), "MDD%"),
                            "평균 보유 종목 수 중앙값": round(float(group["평균 보유 종목 수"].median()), 2),
                            "현금 비중 평균%": round(float(group["현금 비중 평균%"].mean()), 2),
                            "코스피 CAGR 중앙값%": summarize(group.to_dict("records"), "코스피 CAGR%"),
                            "코스피 MDD 중앙값%": summarize(group.to_dict("records"), "코스피 MDD%")})

    annual = []
    first = starts[0]
    year_list = list(range(2020, 2027))
    for n in (3, 10):
        for installment in (False, True):
            mode = "적립식" if installment else "일시금"
            r = by_key[(first, n, installment)]
            idx = index_hold(days, indexes, first, installment)
            annual.append({"N": n, "방식": mode,
                           **{f"{year}%": value for year, value in annual_returns(r, year_list).items()},
                           "코스피": annual_returns(idx, year_list)})

    payload = {"as_of": str(AS_OF.date()), "days": len(days), "recommendations": len(picks),
               "starts": len(starts), "unit_test": unit, "summary": summary,
               "annual_start_2020_04": annual}
    (LOG / "013_재투자_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    table.to_csv(LOG / "013_재투자_시작점별.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(annual).to_csv(LOG / "013_재투자_연도별.csv", index=False, encoding="utf-8-sig")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
