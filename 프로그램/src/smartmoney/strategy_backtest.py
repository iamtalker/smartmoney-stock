"""전략 엔진 전략의 과거 성적(2026-10-04): 저장된 기준일별 결과 파일(가치평가 전체)로 전략을 그날그날 돌려 추천을 만들고,
매달 같은 금액으로 사서 매도선에 닿을 때(비중대로) 팔았을 때의 누적 수익·최대 낙폭을 시장과 비교한다.
계산 방식은 지금까지의 6년 반 검증(final_test·trend2_test)과 같음 — v9 전략을 돌리면 같은 숫자(A 71.7 · B 51.7 · C 38.0)가 나와야 함.
구간: A 2020-04~2021-11, B 2021-12~2023-12, C 2024-01~2026-06.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/strategy_backtest.py "v9 가치"
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney import strategy as S
from smartmoney.bear_score import index_series, latest_detail, portfolio, result_file
from smartmoney.final_test import PERIODS, SELL

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "output" / "전략검증" / "캐시"


ENGINE_VERSION = "e5"  # 엔진 계산 방식(함수 의미 등)이 바뀌면 올려서 저장된 추천·성적을 버림(e2: 큰값·작은값이 없는 값을 무시, e3: 청산 규칙 추가, e4: 분할·병합 종목을 빼지 않고 비율로 계산, e5: 분할 전 가격·거래량을 기준일 주식으로 맞춤)


def _signature(strategy: S.Strategy) -> str:
    raw = ENGINE_VERSION + json.dumps(strategy.to_dict(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def available_days() -> tuple[list[str], list[str]]:
    """(채점할 수 있는 기준일, 옛 형식이라 뺀 기준일). 6년 반 검증과 같은 날들 중 결과 파일에 10년 장기 체크 열이 있는 날만 계산할 수 있음 —
    2024-12~2026-03의 16개는 v3 이전 형식 파일이라 새로 만들어야 함(앱의 [검증]이 만듦)."""
    _, full = latest_detail()
    first = min(a for a, _ in PERIODS.values())
    last = max(b for _, b in PERIODS.values())
    days = sorted(d for d in full["기준일"].unique() if first <= d <= last)
    usable, skipped = [], []
    for day in days:
        path = result_file(day)
        ok = False
        if path is not None:
            try:
                ok = "장기 통과" in pd.read_excel(path, sheet_name="가치평가 전체", header=1, nrows=1).columns
            except (ValueError, OSError):
                ok = False
        (usable if ok else skipped).append(day)
    return usable, skipped


PARALLEL_MIN_DAYS = 6   # 새로 계산할 기준일이 이보다 적으면 프로세스를 띄우는 비용이 더 큼
PARALLEL_WORKERS = 4    # 재 본 값(2026-10-23, 12코어): 1개 44초·4개 24.7초·8개 27.8초·12개 43.4초 — 프로세스마다 캐시를 따로 적재해 많으면 경합


def _day_picks(strategy: S.Strategy, day: str) -> pd.DataFrame | None:
    """한 기준일의 추천(없으면 None)."""
    valuation, supply = S.read_result(result_file(day))
    ctx = S.make_context(valuation, datetime.strptime(day, "%Y-%m-%d").date(), supply=supply)
    result = S.run(strategy, ctx)
    result = result.head(strategy.최대) if len(result) else result
    if not len(result):
        return None
    frame = pd.DataFrame({
        "기준일": day, "종목코드": result["종목코드"], "종목명": result["종목명"], "시장": result["시장"],
        "기준가(원)": result["현재가"], "목표주가(원)": result["목표주가"],
    })
    for i in range(1, len(strategy.매도) + 1):
        frame[f"매도{i}"] = result[f"매도{i}"].values
    return frame


def _day_picks_from_dict(data: dict, day: str) -> tuple[str, pd.DataFrame | None]:
    return day, _day_picks(S.Strategy.from_dict(data), day)


def _compute_days(strategy: S.Strategy, todo: list[str], progress, offset: int):
    """(기준일, 추천 또는 None)을 기준일마다. 많으면 프로세스 여러 개로 나눠 계산하고, 풀을 못 만들면 차례로 계산한다."""
    total = offset + len(todo)
    if len(todo) >= PARALLEL_MIN_DAYS and PARALLEL_WORKERS > 1:
        results: dict[str, pd.DataFrame | None] = {}
        try:
            from concurrent.futures import ProcessPoolExecutor, as_completed
            from concurrent.futures.process import BrokenProcessPool

            data = strategy.to_dict()
            with ProcessPoolExecutor(max_workers=min(PARALLEL_WORKERS, len(todo))) as pool:
                futures = [pool.submit(_day_picks_from_dict, data, day) for day in todo]
                for number, future in enumerate(as_completed(futures), 1):
                    day, frame = future.result()
                    results[day] = frame
                    if progress:
                        progress(offset + number, total, day)
            return [(day, results[day]) for day in todo]
        except (BrokenProcessPool, OSError, ImportError, PermissionError):
            pass  # 병렬을 못 쓰는 환경 — 아래에서 차례로
    out = []
    for number, day in enumerate(todo, 1):
        if progress:
            progress(offset + number, total, day)
        out.append((day, _day_picks(strategy, day)))
    return out


def picks_by_day(strategy: S.Strategy, days: list[str], progress=None, use_cache: bool = True) -> pd.DataFrame:
    """날마다 전략을 돌린 추천(기준일, 종목코드, 종목명, 시장, 기준가, 목표주가, 매도선들). 같은 전략 내용이면 저장해 둔 결과를 씀."""
    key = _signature(strategy)
    path = CACHE_DIR / f"{key}.csv"
    done = pd.DataFrame()
    if use_cache and path.exists():
        done = pd.read_csv(path, dtype={"종목코드": str, "기준일": str}, encoding="utf-8-sig")
    empty = set(_empty_days(path)) if use_cache else set()
    finished = (set(done["기준일"].unique()) if len(done) else set()) | empty
    rows = [done] if len(done) else []
    todo = [d for d in days if d not in finished]
    for day, frame in _compute_days(strategy, todo, progress, len(days) - len(todo)):
        if frame is None:
            empty.add(day)
        else:
            rows.append(frame)
    out = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    if len(out):
        out = out.sort_values("기준일", kind="stable").reset_index(drop=True)  # 병렬로 받아도 날짜 순 유지
    if use_cache and (len(out) or empty):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        out.to_csv(path, index=False, encoding="utf-8-sig")
        (CACHE_DIR / f"{key}.empty.json").write_text(json.dumps(sorted(empty)), encoding="utf-8")
    return out


def _empty_days(path: Path) -> list[str]:
    side = path.with_suffix(".empty.json")
    try:
        return json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def score(strategy: S.Strategy, picks: pd.DataFrame, days: list[str], indexes: dict, cache: dict,
          after_sale: str = "현금", fixed_by_day: dict[str, set[str]] | None = None,
          weighted_lines_override: list | None = None,
          method_override: str | None = None) -> tuple[pd.DataFrame, dict]:
    """구간별 누적%·최대 낙폭%·기준일당 종목 수와 시장 비교표."""
    weights = [float(m.get("비중", 0)) for m in strategy.매도] or [100.0]
    total = sum(weights) or 100.0
    rows, market_rows = [], []
    for period, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        part_days = [d for d in days if first <= d <= last]
        frame = picks[(picks["기준일"] >= first) & (picks["기준일"] <= last)] if len(picks) else picks
        if frame.empty:
            rows.append({"구간": f"{period} (기준일 {len(part_days)}개)", "전략": strategy.이름, "누적%": None, "최대 낙폭%": None, "기준일당 종목": 0.0,
                         "추천 건수": 0, "매수 기준일": 0})
            continue
        lines = weighted_lines_override if weighted_lines_override is not None else ([(w / total, {(r.기준일, r.종목코드): getattr(r, f"매도{i}") for r in frame.itertuples() if pd.notna(getattr(r, f"매도{i}"))})
                 for i, w in enumerate(weights, 1)] if strategy.매도 else None)
        result = portfolio(frame.reset_index(drop=True), indexes, cache, method_override or LINE_SELL,
                           fixed_by_day, None, None,
                           lines, strategy.청산 or None, after_sale)
        p, m = result["포트폴리오"], result["시장"]
        rows.append({"구간": f"{period} (기준일 {len(part_days)}개)", "전략": strategy.이름, "누적%": p["누적 수익%(지금까지)"],
                     "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "기준일당 종목": round(len(frame) / max(len(part_days), 1), 1),
                     "추천 건수": int(len(frame)), "매수 기준일": int(frame["기준일"].nunique())})
        # 시장 = '이 전략이 산 그 날들에, 종목 대신 그 시장 지수를 같은 금액으로' — 전략마다 산 날이 달라서 전략별로 따로 둔다
        market_rows.append({"구간": f"{period} (기준일 {len(part_days)}개)", "전략": market_label(strategy.이름),
                            "누적%": m["누적 수익%(지금까지)"], "최대 낙폭%": m["최대 낙폭%(2023년 말까지)"], "기준일당 종목": None})
    return pd.DataFrame(rows + market_rows), {}


SCORE_FILE = CACHE_DIR.parent / "성과.json"
LINE_SELL = "지정 선에 닿으면 전부 매도"  # 매도선마다 그 선에 처음 닿는 날 비중만큼 판다(사는 선과 무관)
SCORE_VERSION = ":v4"  # 성적표 열이나 시장 비교 방식이 바뀌면 올려서 옛 저장본을 버림(v2: 추천 건수·매수 기준일, 시장을 전략별로, v4: 코스닥 종목을 코스닥과 비교)
LOW_SAMPLE = 30        # 추천 건수가 이보다 적으면 성적을 믿기 어렵다는 표시


def market_label(name: str) -> str:
    return f"시장(같은 날: {name})"


def _days_signature(days: list[str]) -> str:
    return hashlib.sha1(",".join(days).encode("utf-8")).hexdigest()[:12]


def _load_scores() -> dict:
    try:
        return json.loads(SCORE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scored_table(strategy: S.Strategy, days: list[str], progress=None, indexes=None, cache=None) -> tuple[pd.DataFrame, bool]:
    """(그 전략의 구간별 성적표, 저장된 결과를 썼는가). 전략 내용과 채점 기준일이 같으면 저장해 둔 성적을 그대로 씀(다시 계산하지 않음)."""
    key, day_key = _signature(strategy) + SCORE_VERSION, _days_signature(days)
    store = _load_scores()
    saved = store.get(key)
    if saved and saved.get("days") == day_key:
        return pd.DataFrame(saved["rows"]), True
    picks = picks_by_day(strategy, days, progress)
    table, _ = score(strategy, picks, days, indexes if indexes is not None else index_series(), cache if cache is not None else {})
    store[key] = {"name": strategy.이름, "days": day_key, "rows": json.loads(table.to_json(orient="records", force_ascii=False))}
    SCORE_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCORE_FILE.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    return table, False


def backtest(strategy: S.Strategy, progress=None, use_cache: bool = True, baseline: str | None = "v9 가치") -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """(구간별 성적표, 날짜별 추천표, 뺀 기준일). baseline(기본 v9 가치) 전략을 같은 날들로 함께 채점해 비교한다."""
    problems = S.check(strategy)
    if problems:
        raise S.StrategyError("식에 문제가 있습니다:\n" + "\n".join(problems))
    days, skipped = available_days()
    picks = picks_by_day(strategy, days, progress, use_cache)
    indexes, cache = index_series(), {}
    table, _ = scored_table(strategy, days, progress, indexes, cache) if use_cache else score(strategy, picks, days, indexes, cache)
    if baseline and baseline != strategy.이름 and baseline in S.list_strategies():
        base = S.load(baseline)
        base_table, _ = scored_table(base, days, progress, indexes, cache)
        table = pd.concat([table[table["전략"] == strategy.이름], base_table[base_table["전략"] == base.이름],
                           table[table["전략"] == market_label(strategy.이름)], base_table[base_table["전략"] == market_label(base.이름)]],
                          ignore_index=True)
    return table, picks, skipped


def compare(names: list[str], progress=None) -> tuple[pd.DataFrame, list[str], list[str]]:
    """저장된 전략들(이름)의 성과를 한 표로(전체 성과 검증). 이미 계산한 전략은 저장된 성적을 그대로 씀.
    (한눈에 비교표, 새로 계산한 전략들, 뺀 기준일)."""
    days, skipped = available_days()
    indexes, cache = index_series(), {}
    rows, computed = [], []
    for number, name in enumerate(names, 1):
        strategy = S.load(name)
        problems = S.check(strategy)
        if problems:
            raise S.StrategyError(f"'{name}': " + "; ".join(problems))
        if progress:
            progress(number, len(names), name, "확인")
        table, reused = scored_table(strategy, days, (lambda i, n, d, _nm=name: progress(number, len(names), f"{_nm} — {d} 기준 추천 계산", "계산")) if progress else None, indexes, cache)
        if not reused:
            computed.append(name)
        ours = table[table["전략"] == strategy.이름]
        mine_market = table[table["전략"] == market_label(strategy.이름)]
        row = {"전략": name}
        for _, r in ours.iterrows():
            tag = r["구간"].split()[0]
            row[f"{tag} 누적%"], row[f"{tag} 낙폭%"] = r["누적%"], r["최대 낙폭%"]
        # 시장 = 이 전략이 산 날들에 같은 금액으로 시장 지수를 샀을 때(전략마다 산 날이 달라 전략별로 계산)
        market_sum = float(mine_market["누적%"].dropna().sum()) if len(mine_market) else float("nan")
        row["시장 합(같은 날)"] = round(market_sum, 1) if market_sum == market_sum else None
        row["기준일당 종목"] = round(float(ours["기준일당 종목"].mean()), 1) if len(ours) else None
        row["추천 건수"] = int(ours["추천 건수"].sum()) if "추천 건수" in ours else None
        row["매수 기준일"] = int(ours["매수 기준일"].sum()) if "매수 기준일" in ours else None
        # 무작위 대조(전체): 추천이 우연보다 나은가 — 같은 매도 규칙의 무작위 / 무작위 종목을 끝까지 보유(더 엄격)
        if progress:
            progress(number, len(names), f"{name} — 무작위 대조", "무작위")
        try:
            from smartmoney import strategy_random as random_test

            check = random_test.random_check(strategy, picks_by_day(strategy, days), days)
            total = check[check["구간"] == "전체"].iloc[0]
            row["무작위 대비 %"] = total["무작위보다 나은 비율%"]
            row["무작위(보유) 대비 %"] = total["보유 무작위보다 나은 비율%"]
        except Exception:
            row["무작위 대비 %"], row["무작위(보유) 대비 %"] = None, None
        rows.append(row)
    wide = pd.DataFrame(rows)
    cumulative = [c for c in wide.columns if c.endswith("누적%")]
    wide.insert(1, "세 구간 누적 합", wide[cumulative].sum(axis=1, skipna=True).round(1))
    wide.insert(2, "시장 대비 초과", (wide["세 구간 누적 합"] - wide["시장 합(같은 날)"]).round(1))
    wide["표본"] = ["⚠ 추천 적음" if (n is not None and n < LOW_SAMPLE) else "" for n in wide["추천 건수"]]
    # 추천이 너무 적은 전략은 우연이 크므로 순위 맨 아래로(표본 경고가 붙은 채로 보여 줌)
    wide["_적음"] = wide["표본"] != ""
    wide = wide.sort_values(["_적음", "세 구간 누적 합"], ascending=[True, False]).drop(columns="_적음").reset_index(drop=True)
    return wide, computed, skipped


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "v9 가치"
    strategy = S.load(name)
    pd.set_option("display.width", 200)
    table, picks, skipped = backtest(strategy, progress=lambda i, n, d: print(f"\r{i}/{n} {d}", end="", flush=True) if i % 5 == 0 else None)
    print()
    print(table.to_string(index=False))
    print(f"옛 형식이라 뺀 기준일 {len(skipped)}개: {skipped}")
