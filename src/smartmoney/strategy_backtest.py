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


def _signature(strategy: S.Strategy) -> str:
    return hashlib.sha1(json.dumps(strategy.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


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
    for number, day in enumerate(days, 1):
        if progress:
            progress(number, len(days), day)
        if day in finished:
            continue
        valuation = pd.read_excel(result_file(day), sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
        try:
            supply = pd.read_excel(result_file(day), sheet_name="수급 전체 분석", header=0, dtype={"종목코드": str})
        except (ValueError, OSError):
            supply = None
        ctx = S.make_context(valuation, datetime.strptime(day, "%Y-%m-%d").date(), supply=supply)
        result = S.run(strategy, ctx)
        result = result.head(strategy.최대) if len(result) else result
        if not len(result):
            empty.add(day)
            continue
        frame = pd.DataFrame({
            "기준일": day, "종목코드": result["종목코드"], "종목명": result["종목명"], "시장": result["시장"],
            "기준가(원)": result["현재가"], "목표주가(원)": result["목표주가"],
        })
        for i in range(1, len(strategy.매도) + 1):
            frame[f"매도{i}"] = result[f"매도{i}"].values
        rows.append(frame)
    out = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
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


def score(strategy: S.Strategy, picks: pd.DataFrame, days: list[str], indexes: dict, cache: dict) -> tuple[pd.DataFrame, dict]:
    """구간별 누적%·최대 낙폭%·기준일당 종목 수와 시장 비교표."""
    weights = [float(m.get("비중", 0)) for m in strategy.매도] or [100.0]
    total = sum(weights) or 100.0
    rows, market_rows = [], []
    for period, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        part_days = [d for d in days if first <= d <= last]
        frame = picks[(picks["기준일"] >= first) & (picks["기준일"] <= last)] if len(picks) else picks
        if frame.empty:
            rows.append({"구간": f"{period} (기준일 {len(part_days)}개)", "전략": strategy.이름, "누적%": None, "최대 낙폭%": None, "기준일당 종목": 0.0})
            continue
        lines = [(w / total, {(r.기준일, r.종목코드): getattr(r, f"매도{i}") for r in frame.itertuples() if pd.notna(getattr(r, f"매도{i}"))})
                 for i, w in enumerate(weights, 1)] if strategy.매도 else None
        result = portfolio(frame.reset_index(drop=True), indexes, cache, SELL, None, None, None, lines)
        p, m = result["포트폴리오"], result["시장"]
        rows.append({"구간": f"{period} (기준일 {len(part_days)}개)", "전략": strategy.이름, "누적%": p["누적 수익%(지금까지)"],
                     "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "기준일당 종목": round(len(frame) / max(len(part_days), 1), 1)})
        market_rows.append({"구간": f"{period} (기준일 {len(part_days)}개)", "전략": "시장(같은 날 같은 금액)",
                            "누적%": m["누적 수익%(지금까지)"], "최대 낙폭%": m["최대 낙폭%(2023년 말까지)"], "기준일당 종목": None})
    return pd.DataFrame(rows + market_rows), {}


def backtest(strategy: S.Strategy, progress=None, use_cache: bool = True, baseline: str | None = "v9 가치") -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """(구간별 성적표, 날짜별 추천표, 뺀 기준일). baseline(기본 v9 가치) 전략을 같은 날들로 함께 채점해 비교한다."""
    problems = S.check(strategy)
    if problems:
        raise S.StrategyError("식에 문제가 있습니다:\n" + "\n".join(problems))
    days, skipped = available_days()
    picks = picks_by_day(strategy, days, progress, use_cache)
    indexes, cache = index_series(), {}
    table, _ = score(strategy, picks, days, indexes, cache)
    if baseline and baseline != strategy.이름 and baseline in S.list_strategies():
        base = S.load(baseline)
        base_table, _ = score(base, picks_by_day(base, days, progress, use_cache), days, indexes, cache)
        ours = table[table["전략"] == strategy.이름]
        market = table[table["전략"].str.startswith("시장")]
        base_rows = base_table[base_table["전략"] == base.이름]
        table = pd.concat([ours, base_rows, market], ignore_index=True)
    return table, picks, skipped


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "v9 가치"
    strategy = S.load(name)
    pd.set_option("display.width", 200)
    table, picks, skipped = backtest(strategy, progress=lambda i, n, d: print(f"\r{i}/{n} {d}", end="", flush=True) if i % 5 == 0 else None)
    print()
    print(table.to_string(index=False))
    print(f"옛 형식이라 뺀 기준일 {len(skipped)}개: {skipped}")
