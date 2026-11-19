"""018: v9 거르기 조건 A~J를 기준일별로 풀어 캐시 저장 (output/전략검증/캐시/v9_cond_by_day.json).

v9_filter_by_day.json을 만든 방식(sell_rule_test.py의 _filter_survivors)과 같은 전략 엔진·같은 자료를 쓴다.
기준일마다 조건별로 다음을 저장한다.
  fail    : 거르기에서 통과해야 하는 쪽(부정 조건이면 뒤집은 쪽)이 거짓인 종목코드 (값이 있고 거짓)
  unknown : 조건의 왼쪽 값이 비어 있는(NaN) 종목코드 — 엔진은 이를 거짓으로 세지만 여기서는 따로 표시
universe : 그날 전략 계산 대상 전체 종목코드
검증: A~J 전부 통과(universe - 모든 fail - 모든 unknown)가 v9_filter_by_day.json과 같아야 한다.
"""
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd

from smartmoney import strategy as S
from smartmoney.bear_score import result_file

CACHE_DIR = ROOT / "output" / "전략검증" / "캐시"
COND_CACHE = CACHE_DIR / "v9_cond_by_day.json"
FILTER_CACHE = CACHE_DIR / "v9_filter_by_day.json"
DAYS_FILE = ROOT / "기록" / "검증기록" / "오늘_실행로그" / "009_기준선_기준일_75개.json"
LETTERS = "ABCDEFGHIJ"


def day_conditions(strategy: S.Strategy, day: str) -> dict:
    valuation, supply = S.read_result(result_file(day))
    ctx = S.make_context(valuation, pd.Timestamp(day).date(), supply=supply)
    base = ctx.base
    codes = base["종목코드"].astype(str).str.zfill(6)
    ev = S.Evaluator(ctx, base, strategy.정의)
    negated = {c["기호"]: bool(c.get("부정")) for c in strategy.조건}
    out = {"universe": sorted(set(codes)), "cond": {}}
    for letter in LETTERS:
        raw = S._bool(ev.eval(letter))
        value = raw if isinstance(raw, pd.Series) else pd.Series(bool(raw), index=base.index)
        unknown = pd.Series(False, index=base.index)
        tree = ast.parse(S.normalize(strategy.정의[letter]).strip(), mode="eval").body
        if isinstance(tree, ast.Compare):
            left = ev.eval(ast.unparse(tree.left))
            if isinstance(left, pd.Series):
                unknown = left.isna()
        passed = ~value if negated[letter] else value
        out["cond"][letter] = {"fail": sorted(set(codes[~passed & ~unknown])),
                               "unknown": sorted(set(codes[unknown]))}
    return out


def load_cache() -> dict:
    try:
        return json.loads(COND_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cache(cache: dict) -> None:
    COND_CACHE.parent.mkdir(parents=True, exist_ok=True)
    COND_CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def build(days: list[str]) -> dict:
    strategy = S.load("v9 가치")
    cache = load_cache()
    todo = [day for day in days if day not in cache]
    for number, day in enumerate(todo, 1):
        cache[day] = day_conditions(strategy, day)
        if number % 5 == 0 or number == len(todo):
            save_cache(cache)
            print(f"조건 캐시 {number}/{len(todo)}", flush=True)
    save_cache(cache)
    return cache


def verify(cache: dict, days: list[str]) -> dict:
    """전부 통과 명단이 v9_filter_by_day.json과 같은지 확인."""
    filter_cache = {d: set(c) for d, c in json.loads(FILTER_CACHE.read_text(encoding="utf-8")).items()}
    mismatched = []
    for day in days:
        item = cache[day]
        bad = set()
        for letter in LETTERS:
            bad |= set(item["cond"][letter]["fail"]) | set(item["cond"][letter]["unknown"])
        alive = set(item["universe"]) - bad
        if alive != filter_cache.get(day, set()):
            mismatched.append((day, len(alive), len(filter_cache.get(day, set()))))
    return {"기준일 수": len(days), "거르기 명단 불일치 기준일": mismatched}


def main() -> None:
    days = json.loads(DAYS_FILE.read_text(encoding="utf-8"))
    cache = build(days)
    report = verify(cache, days)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
