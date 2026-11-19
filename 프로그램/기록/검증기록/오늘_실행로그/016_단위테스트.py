"""016 단위 테스트: 가짜 가격 2종목으로 A·B·C·D 매도 시점을 확인한다."""
import math

import pandas as pd

from smartmoney.portfolio_reinvest import portfolio_reinvest

DATES = ["2024-01-31", "2024-02-29", "2024-03-29", "2024-04-30", "2024-05-31"]
PRICES = {"000001": [100, 115, 125, 130, 130],   # 매도1 110, 매도2 120. 03-29에 120 돌파.
          "000002": [100, 100, 100, 100, 100]}   # 선에 닿지 않음. 끝까지 보유.
SURVIVORS = {"2024-01-31": {"000001", "000002"}, "2024-02-29": {"000001", "000002"},
             "2024-03-29": {"000002"}, "2024-04-30": {"000002"}, "2024-05-31": {"000002"}}
COST = 0.0025
UNITS_1 = 0.5 * (1 - 0.0025) / 100  # 01-31에 종목당 50 투입, 기준가 100


def inputs():
    indexes = {"코스피": pd.Series([100.0] * len(DATES), index=pd.to_datetime(DATES))}
    picks = pd.DataFrame([
        {"기준일": "2024-01-31", "종목코드": "000001", "기준가(원)": 100, "매도1": 110, "매도2": 120},
        {"기준일": "2024-01-31", "종목코드": "000002", "기준가(원)": 100, "매도1": 150, "매도2": 200},
    ])
    cache = {code: (list(zip(DATES, closes)), []) for code, closes in PRICES.items()}
    return DATES, picks, indexes, cache


def events_of(mode):
    days, picks, indexes, cache = inputs()
    result = portfolio_reinvest(days, picks, indexes, cache, "2024-01-31", 2, False,
                                sell_mode=mode, survivors=SURVIVORS)
    return result


def simple(events):
    return [(e["종류"], e["매도일"], e["종목코드"]) for e in events]


def check(cond, message):
    if not cond:
        raise AssertionError(message)


def main():
    a = events_of("A")
    check(simple(a["매도 기록"]) == [("매도1", "2024-02-29", "000001"), ("매도2", "2024-03-29", "000001")],
          f"A 매도 시점 오류: {simple(a['매도 기록'])}")
    b = events_of("B")
    check(simple(b["매도 기록"]) == [("매도1", "2024-02-29", "000001"), ("탈락", "2024-03-29", "000001")],
          f"B 매도 시점 오류: {simple(b['매도 기록'])}")
    c = events_of("C")
    check(simple(c["매도 기록"]) == [("탈락", "2024-03-29", "000001")],
          f"C 매도 시점 오류: {simple(c['매도 기록'])}")
    d = events_of("D")
    check(simple(d["매도 기록"]) == [("매도2", "2024-03-29", "000001"), ("탈락", "2024-03-29", "000001")],
          f"D 매도 시점 오류: {simple(d['매도 기록'])}")

    # 매도 금액: B의 탈락은 남은 절반, C의 탈락은 전량, D의 매도2는 절반.
    check(math.isclose(b["매도 기록"][1]["매도금액"], UNITS_1 * 0.5 * 125), "B 탈락 금액이 남은 절반이 아님")
    check(math.isclose(c["매도 기록"][0]["매도금액"], UNITS_1 * 125), "C 탈락 금액이 전량이 아님")
    check(math.isclose(d["매도 기록"][0]["매도금액"], UNITS_1 * 0.5 * 125), "D 매도2 금액이 절반이 아님")
    check(math.isclose(d["매도 기록"][1]["매도금액"], UNITS_1 * 0.5 * 125), "D 탈락 금액이 남은 절반이 아님")

    # 탈락 뒤에도 생존 종목(000002)은 계속 보유한다.
    for mode, result in (("A", a), ("B", b), ("C", c), ("D", d)):
        check(result["최종 보유 코드"] == ["000002"], f"{mode} 최종 보유 코드 오류: {result['최종 보유 코드']}")
    check(all(e["종목코드"] == "000001" for r in (b, c, d) for e in r["매도 기록"]),
          "생존 종목 000002가 탈락 없이 팔렸습니다.")

    # 잘못된 인자는 오류.
    days, picks, indexes, cache = inputs()
    for bad in (dict(sell_mode="Z", survivors=SURVIVORS), dict(sell_mode="B", survivors=None)):
        try:
            portfolio_reinvest(days, picks, indexes, cache, "2024-01-31", 2, False, **bad)
        except ValueError:
            continue
        raise AssertionError(f"잘못된 인자를 막지 못했습니다: {bad}")

    print("016 단위 테스트 통과: A/B/C/D 매도 시점·금액·최종 보유 확인")


if __name__ == "__main__":
    main()
