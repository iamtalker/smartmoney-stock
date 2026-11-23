"""030 사전 등록: 종목 선택 효과와 현금 비중 효과를 분해한다."""
from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from smartmoney import bear_score
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
AS_OF = pd.Timestamp("2026-09-30")
HORIZONS = (3, 6, 12)
BOOTSTRAPS = 5000
SEED = 30112026


def rounded(value, digits=4):
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


def fixed_inputs():
    base = pd.read_csv(LOG / "030_추천_기준.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    experiment = pd.read_csv(LOG / "030_추천_실험.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    missing = pd.read_csv(LOG / "030_빠진종목.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    frames = [base, experiment, missing]
    for frame in frames:
        frame["기준일"] = frame["기준일"].astype(str).str[:10]
        frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
    indexes = bear_score.index_series()
    if "코스피" not in indexes:
        raise KeyError("bear_score.index_series()에 '코스피'가 없습니다")
    kospi = indexes["코스피"].loc[lambda s: s.index <= AS_OF].dropna().sort_index()
    codes = sorted(set().union(*(set(frame["종목코드"]) for frame in frames)))
    prices = {}
    for code in codes:
        closes, _breaks = _closes(code)
        prices[code] = pd.Series(
            {pd.Timestamp(day): float(close) for day, close in closes if pd.Timestamp(day) <= AS_OF},
            dtype="float64",
        ).sort_index()
    return base, experiment, missing, kospi, prices


def first_close(series, after):
    if series is None or series.empty:
        return None
    found = series.loc[series.index > after]
    return (found.index[0], float(found.iloc[0])) if len(found) else None


def at_or_after(series, day):
    found = series.loc[series.index >= day]
    return (found.index[0], float(found.iloc[0])) if len(found) else None


def make_observations(base, experiment, missing, kospi, prices):
    missing_keys = set(zip(missing["기준일"], missing["종목코드"]))
    # X10 비교군은 동일 기준일의 실험 추천으로 제한한다.
    x10_keys = set(zip(experiment["기준일"], experiment["종목코드"]))
    rows = []
    seen = set()
    for day, code in sorted(missing_keys):
        seen.add((day, code))
        rows.append((day, code, "빠진종목"))
    for day, code in sorted(x10_keys):
        if (day, code) not in missing_keys:
            rows.append((day, code, "X10_잔류"))

    observations = []
    for day, code, group in rows:
        signal = pd.Timestamp(day)
        stock_buy = first_close(prices.get(code), signal)
        if stock_buy is None:
            continue
        buy_day, buy_price = stock_buy
        index_buy = at_or_after(kospi, buy_day)
        if index_buy is None:
            continue
        buy_index_day, buy_index = index_buy
        for months in HORIZONS:
            target = buy_day + pd.DateOffset(months=months)
            if target > AS_OF:
                continue
            stock_end = at_or_after(prices.get(code), target)
            index_end = at_or_after(kospi, target)
            if stock_end is None or index_end is None:
                continue
            stock_return = (stock_end[1] / buy_price - 1) * 100
            index_return = (index_end[1] / buy_index - 1) * 100
            observations.append({"기준일": day, "종목코드": code, "집단": group, "개월": months,
                                 "매수일": str(buy_day.date()), "종료일": str(stock_end[0].date()),
                                 "수익률%": stock_return, "코스피_초과수익률%p": stock_return - index_return})
    return observations


def cluster_bootstrap(values, rng, iterations=BOOTSTRAPS):
    """Resample stock codes, retaining all date observations within each sampled code."""
    by_code = {}
    for row in values:
        by_code.setdefault(row["종목코드"], []).append(row)
    codes = sorted(by_code)
    if not codes:
        return None
    means = np.empty(iterations)
    for i in range(iterations):
        sampled = rng.choice(codes, size=len(codes), replace=True)
        vals = [row["값"] for code in sampled for row in by_code[code]]
        means[i] = np.mean(vals)
    return [float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))]


def paired_cluster_bootstrap(group_a, group_b, rng, iterations=BOOTSTRAPS):
    """Independent cluster resampling for the difference mean(A)-mean(B)."""
    a = {code: [r["값"] for r in group_a if r["종목코드"] == code]
         for code in sorted({r["종목코드"] for r in group_a})}
    b = {code: [r["값"] for r in group_b if r["종목코드"] == code]
         for code in sorted({r["종목코드"] for r in group_b})}
    if not a or not b:
        return None
    ac, bc = list(a), list(b)
    diffs = np.empty(iterations)
    for i in range(iterations):
        sa = rng.choice(ac, size=len(ac), replace=True)
        sb = rng.choice(bc, size=len(bc), replace=True)
        av = [v for code in sa for v in a[code]]
        bv = [v for code in sb for v in b[code]]
        diffs[i] = np.mean(av) - np.mean(bv)
    return [float(np.quantile(diffs, 0.025)), float(np.quantile(diffs, 0.975))]


def summarize_selections(observations):
    result = {}
    seed_offset = 0
    for months in HORIZONS:
        hrows = [r for r in observations if r["개월"] == months]
        for metric in ("수익률%", "코스피_초과수익률%p"):
            groups = {}
            for group in ("빠진종목", "X10_잔류"):
                vals = [{"종목코드": r["종목코드"], "값": r[metric]} for r in hrows if r["집단"] == group]
                groups[group] = vals
            rng_a = np.random.default_rng(SEED + seed_offset)
            rng_b = np.random.default_rng(SEED + seed_offset + 1)
            seed_offset += 2
            summary = {}
            for group, vals in groups.items():
                nums = [r["값"] for r in vals]
                summary[group] = {"평균": rounded(np.mean(nums)) if nums else None,
                                  "중앙값": rounded(np.median(nums)) if nums else None,
                                  "판정_가능_건수": len(nums), "종목_군집_수": len({r["종목코드"] for r in vals}),
                                  "평균_95%_CI": [rounded(x) for x in cluster_bootstrap(vals, rng_a)]
                                  if vals else None}
            a, b = groups["빠진종목"], groups["X10_잔류"]
            aa = float(np.mean([r["값"] for r in a])) if a else None
            bb = float(np.mean([r["값"] for r in b])) if b else None
            diff_ci = paired_cluster_bootstrap(a, b, rng_b) if a and b else None
            summary["평균_차이_빠진종목_마이너스_X10"] = rounded(aa - bb) if aa is not None and bb is not None else None
            summary["평균_차이_95%_CI"] = [rounded(x) for x in diff_ci] if diff_ci else None
            result.setdefault(f"{months}개월", {})[metric] = summary
    missing_12 = result["12개월"]["코스피_초과수익률%p"]["빠진종목"]["판정_가능_건수"]
    result["12개월_선별효과_판정"] = "판정 불가" if missing_12 < 30 else "판정 가능"
    result["부트스트랩"] = {"방법": "종목코드 군집 재표집, 집단별 평균과 독립집단 평균 차이", "반복": BOOTSTRAPS,
                           "기준_시드": SEED, "CI": "백분위 2.5%, 97.5%"}
    return result


def normalize_key(key):
    if not isinstance(key, tuple) or len(key) != 5:
        return None
    version, n, method, execution, start = key
    return (str(version), int(n), str(method), str(execution), str(start)[:10])


def nav_metrics(nav, elapsed_days=None):
    series = pd.Series(nav, dtype="float64").dropna().sort_index()
    series = series[series > 0]
    if len(series) < 2:
        return None
    elapsed = int(elapsed_days or (pd.Timestamp(series.index[-1]) - pd.Timestamp(series.index[0])).days)
    if elapsed <= 0:
        return None
    cagr = ((float(series.iloc[-1]) / float(series.iloc[0])) ** (365.2425 / elapsed) - 1) * 100
    mdd = ((series / series.cummax()) - 1).min() * 100
    return {"CAGR%": float(cagr), "MDD%": float(mdd)}


def diluted_metrics(nav, cash_share, elapsed_days=None):
    nav = pd.Series(nav, dtype="float64").dropna().sort_index()
    cash = pd.Series(cash_share, dtype="float64").dropna().sort_index()
    if nav.empty or cash.empty:
        return None, None
    # 계약 단위는 0~1 비중. 백분율로 저장된 원시 값도 범위로 감지해 환산한다.
    c = float(cash.mean())
    if c > 1:
        c /= 100.0
    c = min(1.0, max(0.0, c))
    returns = nav.pct_change().fillna(0.0)
    mixed = (1.0 + (1.0 - c) * returns).cumprod() * float(nav.iloc[0])
    return nav_metrics(mixed, elapsed_days), c


def dilution_analysis(path):
    if not path.exists():
        return {"상태": "건너뜀", "이유": f"원시 성과 pickle이 없습니다: {path.name}", "비교": []}
    try:
        with path.open("rb") as f:
            raw = pickle.load(f)
    except Exception as exc:
        return {"상태": "건너뜀", "이유": f"원시 성과 pickle을 읽지 못했습니다: {type(exc).__name__}: {exc}", "비교": []}
    normalized = {}
    for key, value in raw.items():
        nk = normalize_key(key)
        if nk:
            normalized[nk] = value
    comparisons = []
    for method in ("일시금", "적립식"):
        for execution in ("기본", "익일"):
            paired = []
            for key, x10 in normalized.items():
                version, n, way, fill, start = key
                if (version, n, way, fill) != ("X10", 10, method, execution):
                    continue
                v9 = normalized.get(("v9", 10, method, execution, start))
                if v9 is None:
                    continue
                try:
                    elapsed = x10.get("result", {}).get("경과일")
                    diluted, c = diluted_metrics(v9["nav"], x10["cash_share"], elapsed)
                    xmetrics = nav_metrics(x10["nav"], elapsed)
                    if diluted is None or xmetrics is None:
                        continue
                    paired.append({"시작일": start, "X10_평균현금비중": c,
                                   "X10_CAGR%": xmetrics["CAGR%"], "X10_MDD%": xmetrics["MDD%"],
                                   "희석_v9_CAGR%": diluted["CAGR%"], "희석_v9_MDD%": diluted["MDD%"],
                                   "X10_마이너스_희석v9_CAGR%p": xmetrics["CAGR%"] - diluted["CAGR%"],
                                   "X10_마이너스_희석v9_MDD%p": xmetrics["MDD%"] - diluted["MDD%"]})
                except (KeyError, TypeError, ValueError):
                    continue
            if paired:
                diffs = [r["X10_마이너스_희석v9_CAGR%p"] for r in paired]
                comparisons.append({"N": 10, "방식": method, "체결": execution, "시작점_비교수": len(paired),
                                    "X10_평균현금비중_시작점평균%": rounded(np.mean([r["X10_평균현금비중"] for r in paired]) * 100),
                                    "X10_CAGR_중앙값%": rounded(np.median([r["X10_CAGR%"] for r in paired])),
                                    "희석_v9_CAGR_중앙값%": rounded(np.median([r["희석_v9_CAGR%"] for r in paired])),
                                    "CAGR_중앙값_차이_X10_마이너스_희석v9_%p": rounded(np.median(diffs)),
                                    "X10이_희석v9를_이긴_시작점_비율%": rounded(np.mean(np.array(diffs) > 0) * 100),
                                    "X10_MDD_중앙값%": rounded(np.median([r["X10_MDD%"] for r in paired])),
                                    "희석_v9_MDD_중앙값%": rounded(np.median([r["희석_v9_MDD%"] for r in paired])),
                                    "시작점별": paired})
    if not comparisons:
        return {"상태": "건너뜀", "이유": "N=10 X10과 같은 키의 v9 성과 쌍이 없습니다", "비교": []}
    return {"상태": "완료", "방법": "각 시작점의 X10 cash_share 시계열 평균 c를 구하고, v9 NAV의 매일 수익률 r을 (1-c)*r로 바꿔 NAV를 재구성. 일시금·적립식 모두 같은 TWR 일일수익률 방식.",
            "비교": comparisons}


def main():
    base, experiment, missing, kospi, prices = fixed_inputs()
    observations = make_observations(base, experiment, missing, kospi, prices)
    selection = summarize_selections(observations)
    dilution = dilution_analysis(LOG / "030_성과_원시.pkl")
    h12 = selection["12개월"]["코스피_초과수익률%p"]
    left = h12["빠진종목"]["평균"]
    right = h12["X10_잔류"]["평균"]
    selection_direction = left is not None and right is not None and left < right
    dilution_wins = [r for r in dilution.get("비교", []) if r["방식"] in ("일시금", "적립식")]
    dilution_better = (dilution.get("상태") == "완료"
                       and {r["방식"] for r in dilution_wins} == {"일시금", "적립식"}
                       and all(r["CAGR_중앙값_차이_X10_마이너스_희석v9_%p"] > 0 for r in dilution_wins))
    verdict4 = "판정 불가" if selection["12개월_선별효과_판정"] == "판정 불가" else (
        "판정 불가" if dilution.get("상태") != "완료" else bool(dilution_better and selection_direction))
    payload = {
        "as_of": str(AS_OF.date()),
        "입력행수": {"기준추천": len(base), "실험추천": len(experiment), "빠진종목": len(missing)},
        "추천후성과": selection,
        "희석대조": dilution,
        "판정_기준4": {"상태": verdict4,
                       "조건": "희석 v9보다 X10의 CAGR 중앙값이 높고, 빠진 종목의 12개월 코스피 초과평균이 X10 잔류보다 낮음",
                       "희석_v9_대비_X10_우위": bool(dilution_better), "선별효과_방향_충족": bool(selection_direction),
                       "12개월_빠진종목_판정가능건수": h12["빠진종목"]["판정_가능_건수"]},
        "정의": {"매수일": "기준일보다 뒤인 첫 거래일의 종가", "기간종료": "매수일부터 3/6/12개월 뒤 날짜 이상인 첫 거래일 종가",
                 "초과수익": "종목 수익률(%) - 코스피 수익률(%) 단순 차이(%p)", "가격지수상한": str(AS_OF.date())},
    }
    (LOG / "030_분해_결과.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"추천후_관측수": len(observations), "12개월_빠진종목_판정가능건수": h12["빠진종목"]["판정_가능_건수"],
                      "희석대조": dilution["상태"], "판정_기준4": verdict4}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
