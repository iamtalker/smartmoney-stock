"""무작위 대조(2026-10-04): 전략의 성적이 우연보다 나은지 가린다.
방법: 같은 기준일마다 전략이 고른 수와 같은 수의 종목을 '거래 가능한 전 종목(시총 1,000억↑·20일 평균 거래대금 5억↑)'에서 무작위로 고르고,
같은 매도 규칙(전략의 매도선 식을 그 종목들에 그대로 적용, 없으면 끝까지 보유)으로 종목당 평균 수익을 구해 수천 번 되풀이한다.
추천 종목의 종목당 평균 수익이 그 분포에서 몇 % 위치인지(무작위보다 나은 비율)가 결과. 종목 단위 비교라 포트폴리오 누적%와는 다른 잣대이고,
시장 전체가 오르던 기간의 효과(아무 종목이나 들고 있어도 오름)를 무작위 쪽에도 똑같이 주기 때문에 '운과 시장 덕'을 걷어 내는 용도다.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

import smartmoney.bear_score as bs
from smartmoney import strategy as S
from smartmoney.bear_score import result_file
from smartmoney.final_test import PERIODS
from smartmoney.strategy_exit import sale_index

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "output" / "전략검증" / "무작위"
KEEP = 1 - bs.HALF_COST / 100
TRIALS = 2000
SEED = 20261004
VERSION = "r4"  # r2: 청산 규칙(보유일·손절·추적손절) 포함, r3: 분할·병합 종목을 비율로 계산, r4: 분할 전 가격을 기준일 주식으로 맞춤


def _used_definitions(strategy: S.Strategy) -> dict:
    """매도 식이 (직접 또는 다른 정의를 거쳐) 쓰는 정의만 — 거르기 조건만 다른 전략은 같은 무작위 대조 캐시를 쓰도록."""
    names = lambda text: set(re.findall(r"[A-Za-z_0-9가-힣]+", text))
    need = set().union(*(names(str(m.get("가격", ""))) for m in strategy.매도)) if strategy.매도 else set()
    used: dict = {}
    while True:
        new = {k: v for k, v in strategy.정의.items() if k in need and k not in used}
        if not new:
            return used
        used.update(new)
        for v in new.values():
            need |= names(str(v))


def _sell_signature(strategy: S.Strategy) -> str:
    raw = VERSION + json.dumps(strategy.매도, ensure_ascii=False, sort_keys=True) + json.dumps(_used_definitions(strategy), ensure_ascii=False, sort_keys=True) + json.dumps(strategy.청산, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


class Prices:
    """종목별 종가 배열(날짜 순) — bear_score._closes(가격 이력, 분할 정보) 재사용."""

    def __init__(self) -> None:
        self.cache: dict[str, tuple | None] = {}

    def get(self, code: str):
        if code not in self.cache:
            try:
                closes, breaks = bs._closes(code)
            except Exception:
                closes, breaks = [], []
            if not closes:
                self.cache[code] = None
            else:
                days = np.array([pd.Timestamp(d).toordinal() for d, _ in closes])
                values = np.array([float(c) for _, c in closes])
                order = np.argsort(days)
                self.cache[code] = (days[order], values[order], [(pd.Timestamp(b).toordinal(), getattr(b, "ratio", None)) for b in breaks])
        return self.cache[code]


def pick_return(prices: Prices, code: str, day: str, base: float, lines: list[tuple[float, float]], rules: dict | None = None) -> float:
    """한 종목을 그날 종가(base)에 사서 매도선(비중, 가격)들에 닿는 날 팔고 못 닿으면 끝까지 보유했을 때의 수익(비용 0.25%×2 반영). 가격 자료가 없으면 NaN."""
    item = prices.get(code)
    if item is None or not base or base != base or base <= 0:
        return float("nan")
    dates, values, breaks = item
    start = pd.Timestamp(day).toordinal()
    later = [(b, ratio) for b, ratio in breaks if b > start]
    if any(ratio is None for _, ratio in later):
        return float("nan")
    if later:  # 분할·병합 뒤 가격을 산 날의 단위로(bear_score.portfolio와 같게)
        values = values.copy()
        for b, ratio in later:
            values[dates >= b] /= ratio
    i = int(np.searchsorted(dates, start, side="left"))
    if i >= len(dates):
        return float("nan")
    segment = values[i:]
    final_held = segment[-1] / base * KEEP
    if not lines and not rules:
        return final_held - 1
    total = 0.0
    for weight, line in (lines or [(1.0, float("nan"))]):
        idx = sale_index(segment, base, line, rules)
        held = segment[idx] / base * KEEP * KEEP if idx is not None else final_held
        total += weight * held
    return total - 1


def _lines_for(strategy: S.Strategy, ctx: S.Context, frame: pd.DataFrame) -> list[tuple[float, pd.Series]]:
    """frame의 종목마다 매도선 가격(비중 포함) — 엔진과 같은 식으로."""
    ev = S.Evaluator(ctx, frame, strategy.정의)
    total = sum(float(m.get("비중", 0)) for m in strategy.매도) or 100.0
    out = []
    for i, line in enumerate(strategy.매도, 1):
        price = ev.eval(line["가격"])
        series = price if isinstance(price, pd.Series) else pd.Series(price, index=frame.index)
        ev.extra[f"매도{i}"] = series
        out.append((float(line.get("비중", 0)) / total, series))
    return out


def universe_outcomes(strategy: S.Strategy, days: list[str], prices: Prices, progress=None) -> dict[str, np.ndarray]:
    """기준일 → 그날 거래 가능한 전 종목의 종목별 수익(이 전략의 매도 규칙 적용). 같은 매도 규칙이면 저장해 둔 것을 씀."""
    path = CACHE_DIR / f"{_sell_signature(strategy)}.npz"
    if path.exists():
        with np.load(path) as data:
            saved = {k: data[k] for k in data.files}
        if all(d in saved for d in days):
            return {d: saved[d] for d in days}
    out: dict[str, np.ndarray] = {}
    for number, day in enumerate(days, 1):
        if progress:
            progress(number, len(days), day)
        valuation, supply = S.read_result(result_file(day))
        ctx = S.make_context(valuation, datetime.strptime(day, "%Y-%m-%d").date(), supply=supply)
        base = ctx.base
        frame = base[(base["시총"] >= 1000) & (base["거래대금20"] >= 5) & base["현재가"].notna()].copy()
        lines = _lines_for(strategy, ctx, frame) if strategy.매도 else []
        values = []
        for row_number, (code, price) in enumerate(zip(frame["종목코드"], frame["현재가"])):
            values.append(pick_return(prices, code, day, float(price), [(w, float(s.iloc[row_number])) for w, s in lines], strategy.청산 or None))
        arr = np.array(values, dtype=float)
        out[day] = arr[~np.isnan(arr)]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    np.savez(path, **out)
    return out


def strategy_returns(strategy: S.Strategy, picks: pd.DataFrame, prices: Prices) -> pd.DataFrame:
    """전략이 실제로 고른 종목들의 종목별 수익(같은 계산식) — 열: 기준일, 수익."""
    total = sum(float(m.get("비중", 0)) for m in strategy.매도) or 100.0
    rows = []
    for r in picks.itertuples():
        lines = [(float(m.get("비중", 0)) / total, float(getattr(r, f"매도{i}"))) for i, m in enumerate(strategy.매도, 1)]
        rows.append({"기준일": r.기준일, "수익": pick_return(prices, r.종목코드, r.기준일, float(r[5]), lines, strategy.청산 or None)})  # r[5] = 기준가(원)
    return pd.DataFrame(rows).dropna()


def _null_means(universe: dict, part: pd.DataFrame, trials: int, rng) -> np.ndarray | None:
    """추천이 있던 날마다 같은 수를 universe에서 무작위로(복원 추출) 뽑은 종목당 평균 수익의 분포(%)."""
    sums = np.zeros(trials)
    used = 0
    for day, n in part.groupby("기준일").size().items():
        pool = universe.get(day)
        if pool is None or len(pool) == 0:
            continue
        sums += pool[rng.integers(0, len(pool), size=(trials, int(n)))].sum(axis=1)
        used += int(n)
    return sums / used * 100 if used else None


def random_check(strategy: S.Strategy, picks: pd.DataFrame, days: list[str], progress=None, trials: int = TRIALS) -> pd.DataFrame:
    """구간별(A·B·C)과 전체의 추천 평균 수익을 두 가지 무작위와 비교한다.
    ① 같은 매도 규칙을 무작위 종목에 적용한 분포(무작위보다 나은 비율%) — 전략의 매도선이 가치 조건에 기대는 경우 무작위 쪽이 불리해질 수 있음.
    ② 무작위 종목을 끝까지 보유한 분포(보유 무작위보다 나은 비율%) — 더 엄격한 기준: 매도 규칙 없이 아무 종목이나 들고 있는 것보다 나은가."""
    prices = Prices()
    universe = universe_outcomes(strategy, days, prices, progress)
    hold_strategy = S.Strategy(이름="보유", 매도=[], 정의={})
    hold = universe if (not strategy.매도 and not strategy.청산) else universe_outcomes(hold_strategy, days, prices, progress)
    mine = strategy_returns(strategy, picks, prices) if len(picks) else pd.DataFrame(columns=["기준일", "수익"])
    rng = np.random.default_rng(SEED)
    rows = []
    groups = dict(PERIODS)
    groups["전체"] = (min(a for a, _ in PERIODS.values()), max(b for _, b in PERIODS.values()))
    for label, (first, last) in groups.items():
        part = mine[(mine["기준일"] >= first) & (mine["기준일"] <= last)]
        row = {"구간": label.split()[0], "추천 건수": len(part)}
        if len(part) == 0:
            rows.append({**row, "추천 평균%": None, "무작위 중앙%": None, "무작위보다 나은 비율%": None, "무작위(보유) 중앙%": None, "보유 무작위보다 나은 비율%": None})
            continue
        mean = float(part["수익"].mean() * 100)
        same = _null_means(universe, part, trials, rng)
        held = same if hold is universe else _null_means(hold, part, trials, rng)
        rows.append({**row, "추천 평균%": round(mean, 1),
                     "무작위 중앙%": round(float(np.median(same)), 1), "무작위보다 나은 비율%": round(float((same < mean).mean() * 100), 1),
                     "무작위(보유) 중앙%": round(float(np.median(held)), 1), "보유 무작위보다 나은 비율%": round(float((held < mean).mean() * 100), 1)})
    return pd.DataFrame(rows)
