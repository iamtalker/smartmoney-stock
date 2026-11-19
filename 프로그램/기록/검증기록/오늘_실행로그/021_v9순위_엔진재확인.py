"""75개 고정 기준일의 v9 순서를 캐시 없이 재계산하고 019와 비교한다."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd

from smartmoney import strategy
from smartmoney.bear_score import result_file


LOG = Path(__file__).resolve().parent
ROOT = LOG.parents[2]
KEYS = ["기준일", "종목코드"]
RANKS = LOG / "021_v9순위_전체생존.csv"
DAY_REPORT = LOG / "021_v9순위_기준일별.csv"


def inputs():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    frozen = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype=str)
    frozen["종목코드"] = frozen["종목코드"].str.zfill(6)
    frozen["순위"] = frozen.groupby("기준일", sort=False).cumcount() + 1
    cache_path = ROOT / "output" / "전략검증" / "캐시" / "v9_filter_by_day.json"
    survivors = json.loads(cache_path.read_text(encoding="utf-8"))
    return days, frozen, survivors


def engine_day(day):
    spec = strategy.load("v9 가치")
    path = result_file(day)
    if path is None:
        raise FileNotFoundError(f"{day}: 기준일 백테스트 원본 엑셀 없음")
    valuation, supply = strategy.read_result(path)
    ctx = strategy.make_context(valuation, pd.Timestamp(day).date(), supply=supply)
    frame = strategy.run(spec, ctx)
    columns = ["순위", "종목코드", "종목명", "뒤로", "순서1", "순서2", "매도1", "매도2"]
    if frame.empty:
        frame = pd.DataFrame(columns=columns)
    else:
        frame = frame[columns].copy()
        frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
    frame.insert(0, "기준일", day)
    frame["추천"] = frame["순위"] <= spec.최대
    return day, frame, path.name


def reconstruct(days, frozen, survivors, workers):
    ranked = {}
    sources = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(engine_day, day) for day in days]
        for i, future in enumerate(as_completed(futures), 1):
            day, ranked[day], sources[day] = future.result()
            print(f"엔진 {i}/{len(days)}: {day} ({len(ranked[day])}개)", flush=True)
    rows = []
    for day in days:
        engine = ranked[day].loc[ranked[day]["추천"], "종목코드"].tolist()
        original = frozen.loc[frozen["기준일"] == day, "종목코드"].tolist()
        engine_set, original_set = set(engine), set(original)
        engine_all = set(ranked[day]["종목코드"])
        cached = {str(code).zfill(6) for code in survivors[day]}
        only_original = [code for code in original if code not in engine_set]
        rows.append({"기준일": day, "원본파일": sources[day], "009 추천 수": len(original),
                     "엔진 추천 수": len(engine), "엔진 생존 수": len(engine_all),
                     "추천 순서·집합 일치": engine == original, "추천 집합 일치": engine_set == original_set,
                     "공통종목 상대 순서 일치": [c for c in engine if c in original_set] ==
                                                  [c for c in original if c in engine_set],
                     "거르기 캐시 일치": engine_all == cached,
                     "009만 추천": " ".join(only_original),
                     "엔진만 추천": " ".join(c for c in engine if c not in original_set),
                     "009 추천 중 엔진 탈락": " ".join(c for c in only_original if c not in engine_all),
                     "엔진 생존 순서": " ".join(ranked[day]["종목코드"]),
                     "009 추천 순서": " ".join(original)})
    pd.concat([ranked[d] for d in days if not ranked[d].empty], ignore_index=True).to_csv(
        RANKS, index=False, encoding="utf-8-sig")
    pd.DataFrame(rows).to_csv(DAY_REPORT, index=False, encoding="utf-8-sig")


def analyze(days, frozen, survivors):
    spec = importlib.util.spec_from_file_location("rank_019", LOG / "019_v9순위_계산.py")
    prev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prev)
    ranked = pd.read_csv(RANKS, dtype={key: str for key in KEYS})
    _, _, _, kospi, prices = prev.load()
    for code in set(ranked["종목코드"]) - prices.keys():
        closes, breaks = prev._closes(code)
        series = pd.Series({pd.Timestamp(d): float(c) for d, c in closes if pd.Timestamp(d) <= prev.AS_OF},
                           dtype=float).sort_index()
        prices[code] = (series, [pd.Timestamp(b) for b in breaks])
    engine = prev.add_returns(ranked.copy(), kospi, prices)
    picks = engine[engine["추천"]].copy()
    engine.loc[~engine["추천"], "순위"] = np.nan
    frozen = prev.add_returns(frozen, kospi, prices)
    full = prev.analyze("전체", days, picks, engine, days)
    late = prev.analyze("2021-04 이후", days, picks, engine, [d for d in days if d >= "2021-04-01"])
    full.pop("_pdf").to_csv(LOG / "021_v9순위_생존비교.csv", index=False, encoding="utf-8-sig")
    late.pop("_pdf")
    pd.DataFrame(full["순위별"]).to_csv(LOG / "021_v9순위_순위별표.csv", index=False, encoding="utf-8-sig")
    compared = pd.read_csv(DAY_REPORT, dtype={"기준일": str})
    counts = ["추천 순서·집합 일치", "추천 집합 일치", "공통종목 상대 순서 일치", "거르기 캐시 일치"]
    active = compared[compared["009 추천 수"].gt(0) | compared["엔진 추천 수"].gt(0)]
    original_rows = frozen.merge(picks[KEYS + ["순위"]], on=KEYS, how="left", suffixes=("(009)", "(엔진)"))
    original_rows.loc[original_rows["순위(엔진)"].ne(original_rows["순위(009)"],),
                      KEYS + ["종목명", "순위(009)", "순위(엔진)"]].to_csv(
        LOG / "021_v9순위_009와차이.csv", index=False, encoding="utf-8-sig")
    extra = picks.merge(frozen[KEYS], on=KEYS, how="left", indicator=True)
    summary = {"기준일 수": len(days), "추천일 수": len(active),
               "전체 기준일 일치": {key: int(compared[key].sum()) for key in counts},
               "추천 기준일 일치": {key: int(active[key].sum()) for key in counts},
               "엔진 추천 수": len(picks), "009 추천 수": len(frozen),
               "엔진만 추천 수": int(extra["_merge"].eq("left_only").sum()),
               "009만 추천 수": int(original_rows["순위(엔진)"].isna().sum()),
               "순위 다른 공통 종목 수": int((original_rows["순위(엔진)"].notna() &
                                           original_rows["순위(엔진)"].ne(original_rows["순위(009)"])).sum()),
               "엔진 수익 계산 가능 수": {f"{h}m": int(picks[f"r{h}"].count()) for h in prev.HORIZONS}}
    result = {"as_of": str(prev.AS_OF.date()), "비교": summary, "전체": full, "2021-04 이후": late,
              "전체 생존 IC": {f"{h}m": prev.rank_ic(ranked.merge(engine[KEYS + [f"r{h}"]], on=KEYS), f"r{h}")
                               for h in prev.HORIZONS}}
    (LOG / "021_v9순위_결과.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--analysis-only", action="store_true", help="이미 생성된 021 엔진 순위 CSV를 분석한다.")
    args = parser.parse_args()
    days, frozen, survivors = inputs()
    if not args.analysis_only:
        reconstruct(days, frozen, survivors, args.workers)
    analyze(days, frozen, survivors)


if __name__ == "__main__":
    main()
