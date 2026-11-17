"""v9 매도 규칙 시험(2026-11-17, 사전 등록).

v9 추천 종목은 고정하고 파는 방식만 비교한다. 비교 변형은 S0 현행(1·2차 각 50%), S1 끝까지 보유,
S2 1차 50% 매도 후 나머지 보유, S3 1차 50% 매도 후 v9 거르기에서 처음 빠질 때 나머지 매도다.
각 변형은 매도 뒤 현금 보유와 해당 종목 시장 지수 재투자를 모두 계산한다. 후보 기준은 지수 재투자에서
세 구간 중 2개 이상 누적 증가·낙폭 악화 0.5%p 이하, 그리고 어떤 구간도 누적이 5%p 넘게 감소하지 않는 것.
두 기준을 모두 통과한 변형만 후보로 기록하며, v9 규칙을 자동 변경하지 않는다.

한계: 월말 기준일의 필터 통과 명단만으로 청산일을 근사한다. 지수 재투자 비용(ETF 비용·세금)은 0으로 둔다.
자료는 2026-09-30까지이며 구간 A·B 강세장이 길다. 기본 현금 결과는 기존 포트폴리오 계산과 같아야 한다.
"""
from __future__ import annotations

import sys
import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney import strategy as S
from smartmoney.bear_score import index_series, portfolio, result_file
from smartmoney.final_test import PERIODS
from smartmoney.strategy_backtest import score


NEVER = 1e12
AS_OF = pd.Timestamp("2026-09-30")


def _assert_after_sale_unit() -> None:
    dates = pd.date_range("2025-01-02", periods=4, freq="B")
    rising_index = pd.Series([100.0, 110.0, 120.0, 130.0], index=dates)
    no_hit = pd.Series([1.0, 1.02, 1.01, 1.03], index=dates)
    hit = pd.Series([1.0, 1.2, 1.3, 1.35], index=dates)
    cash_no_hit = bs.sell_path("지정 선에 닿으면 전부 매도", no_hit, 10.0, None)
    index_no_hit = bs.sell_path("지정 선에 닿으면 전부 매도", no_hit, 10.0, None,
                                after_sale="지수", index_path=rising_index)
    assert cash_no_hit.equals(index_no_hit), "미도달 경로는 지수 모드에서도 같아야 합니다."
    cash_exit_no_hit = bs.held_with_exit(no_hit, 10.0, 1.0, {})
    index_exit_no_hit = bs.held_with_exit(no_hit, 10.0, 1.0, {}, "지수", rising_index)
    assert cash_exit_no_hit.equals(index_exit_no_hit), "청산 없는 경로는 현금·지수 모드가 같아야 합니다."
    cash_hit = bs.sell_path("지정 선에 닿으면 전부 매도", hit, None, None, 1.1)
    index_hit = bs.sell_path("지정 선에 닿으면 전부 매도", hit, None, None, 1.1,
                             after_sale="지수", index_path=rising_index)
    assert index_hit.iloc[-1] > cash_hit.iloc[-1], "매도 후 지수 상승이 매도 가치에 반영되어야 합니다."
    cash_exit_hit = bs.held_with_exit(hit, 1.1, 1.0, {})
    index_exit_hit = bs.held_with_exit(hit, 1.1, 1.0, {}, "지수", rising_index)
    assert index_exit_hit.iloc[-1] > cash_exit_hit.iloc[-1], "청산 규칙 매도 뒤 지수 수익이 반영되어야 합니다."


def _filter_survivors(strategy: S.Strategy, days: list[str]) -> dict[str, set[str]]:
    filter_only = replace(strategy, 뒤로="", 순서=[], 최대=100000, 매도=[], 청산={})
    checkpoint = Path(__file__).resolve().parents[2] / "output" / "전략검증" / "캐시" / "v9_filter_by_day.json"
    try:
        survivors = {day: set(codes) for day, codes in json.loads(checkpoint.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        survivors = {}
    todo = [day for day in days if day not in survivors]
    for number, day in enumerate(todo, 1):
        valuation, supply = S.read_result(result_file(day))
        context = S.make_context(valuation, pd.Timestamp(day).date(), supply=supply)
        chosen = S.run(filter_only, context)
        survivors[day] = set(chosen["종목코드"].astype(str).str.zfill(6)) if len(chosen) else set()
        if number % 10 == 0 or number == len(todo):
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            checkpoint.write_text(json.dumps({day: sorted(codes) for day, codes in survivors.items()},
                                             ensure_ascii=False), encoding="utf-8")
            print(f"거르기 명단 {number}/{len(todo)}", flush=True)
    return survivors


def _simulate(strategy, picks, days, indexes, cache, variant, after_sale, survivors):
    if variant == "S1 끝까지 보유":
        return score(strategy, picks, days, indexes, cache, after_sale,
                     weighted_lines_override=[], method_override="끝까지 보유(참고)")[0]
    if variant == "S2 1차 절반 + 보유":
        first = {(r.기준일, str(r.종목코드).zfill(6)): getattr(r, "매도1")
                 for r in picks.itertuples() if pd.notna(getattr(r, "매도1"))}
        never = {(r.기준일, str(r.종목코드).zfill(6)): NEVER for r in picks.itertuples()}
        lines = [(0.5, first), (0.5, never)]
        return score(strategy, picks, days, indexes, cache, after_sale,
                     weighted_lines_override=lines)[0]
    if variant == "S3 1차 절반 + 거르기 이탈":
        first = {(r.기준일, str(r.종목코드).zfill(6)): getattr(r, "매도1")
                 for r in picks.itertuples() if pd.notna(getattr(r, "매도1"))}
        lines = [(0.5, first, "지정 선에 닿으면 전부 매도"),
                 (0.5, {}, "고정 깨질 때까지 보유(근사)")]
        return score(strategy, picks, days, indexes, cache, after_sale,
                     fixed_by_day=survivors, weighted_lines_override=lines)[0]
    return score(strategy, picks, days, indexes, cache, after_sale)[0]


def main() -> None:
    _assert_after_sale_unit()
    strategy = S.load("v9 가치")
    from smartmoney.strategy_backtest import available_days, picks_by_day

    days, skipped = available_days()
    if skipped:
        print(f"제외한 옛 형식 기준일 {len(skipped)}개: {skipped}")
    picks = picks_by_day(strategy, days)
    indexes = {name: series.loc[series.index <= AS_OF] for name, series in index_series().items()}
    cache = {}
    for code in picks["종목코드"].astype(str).str.zfill(6).unique():
        closes, breaks = bs._closes(code)
        cache[code] = ([(day, close) for day, close in closes if pd.Timestamp(day) <= AS_OF], breaks)
    survivors = _filter_survivors(strategy, days)
    variants = ["S0 지금(v9)", "S1 끝까지 보유", "S2 1차 절반 + 보유", "S3 1차 절반 + 거르기 이탈"]
    rows = []
    baseline = {}
    for variant in variants:
        for mode in ("현금", "지수"):
            print(f"계산: {variant} / 매도 뒤 {mode}", flush=True)
            table = _simulate(strategy, picks, days, indexes, cache, variant, mode, survivors)
            result = table[table["전략"] == strategy.이름].copy()
            for row in result.to_dict("records"):
                period = row["구간"].split()[0]
                rows.append({"변형": variant, "매도 뒤": mode, "구간": period,
                             "누적%": row["누적%"], "최대 낙폭%": row["최대 낙폭%"]})
                if variant == "S0 지금(v9)":
                    baseline[(mode, period)] = row
            if mode == "지수" and variant == variants[0]:
                market = table[table["전략"].str.startswith("시장(같은 날")]
                for row in market.to_dict("records"):
                    rows.append({"변형": "시장(같은 날)", "매도 뒤": "—",
                                 "구간": row["구간"].split()[0], "누적%": row["누적%"],
                                 "최대 낙폭%": row["최대 낙폭%"]})

    detail = pd.DataFrame(rows)
    output = []
    for variant in variants:
        for mode in ("현금", "지수"):
            part = detail[(detail["변형"] == variant) & (detail["매도 뒤"] == mode)]
            sums = round(part["누적%"].sum(), 1)
            dd = ", ".join(f"{r.구간} {r['최대 낙폭%']:.1f}" for _, r in part.iterrows())
            candidate = ""
            if mode == "지수" and variant != "S0 지금(v9)":
                improves = 0
                loses_too_much = False
                for _, row in part.iterrows():
                    old = baseline[("지수", row["구간"])]
                    if row["누적%"] > old["누적%"] and row["최대 낙폭%"] >= old["최대 낙폭%"] - 0.5:
                        improves += 1
                    if row["누적%"] < old["누적%"] - 5:
                        loses_too_much = True
                candidate = "후보" if improves >= 2 and not loses_too_much else "불채택"
            output.append({"변형": variant, "매도 뒤": mode, "A 누적%": part.iloc[0]["누적%"],
                           "A 낙폭%": part.iloc[0]["최대 낙폭%"], "B 누적%": part.iloc[1]["누적%"],
                           "B 낙폭%": part.iloc[1]["최대 낙폭%"], "C 누적%": part.iloc[2]["누적%"],
                           "C 낙폭%": part.iloc[2]["최대 낙폭%"], "세 구간 합": sums,
                           "판정": candidate})
    market = detail[detail["변형"] == "시장(같은 날)"].sort_values("구간")
    output.append({"변형": "시장(같은 날)", "매도 뒤": "—",
                   "A 누적%": market.iloc[0]["누적%"], "A 낙폭%": market.iloc[0]["최대 낙폭%"],
                   "B 누적%": market.iloc[1]["누적%"], "B 낙폭%": market.iloc[1]["최대 낙폭%"],
                   "C 누적%": market.iloc[2]["누적%"], "C 낙폭%": market.iloc[2]["최대 낙폭%"],
                   "세 구간 합": round(market["누적%"].sum(), 1), "판정": ""})
    result = pd.DataFrame(output)
    index_sum = float(result.loc[result["변형"] == "시장(같은 날)", "세 구간 합"].iloc[0])
    result["시장 대비 초과"] = result.apply(
        lambda r: round(r["세 구간 합"] - index_sum, 1) if r["매도 뒤"] == "지수" else None, axis=1)
    text = "v9 매도 규칙 시험 — 2026-11-17\n"
    text += "지수 매도 후 재투자는 ETF 비용·세금 0 가정. S3는 월말 거르기 통과 명단으로 청산일 근사.\n"
    text += "채택 기준: 지수 모드에서 3구간 중 2개 이상 수익 증가·낙폭 악화 ≤0.5%p, 어떤 구간도 수익 −5%p 초과 금지.\n\n"
    text += result.to_string(index=False, na_rep="") + "\n"
    text += "\n시장 대비 초과 = 지수 모드의 세 구간 합 − 시장 합.\n"
    destination = Path(__file__).resolve().parents[2] / "기록" / "검증기록" / "오늘_실행로그" / "v9_매도규칙_2026-11-17.txt"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    print(text)
    print(f"원본: {destination}")


if __name__ == "__main__":
    main()
