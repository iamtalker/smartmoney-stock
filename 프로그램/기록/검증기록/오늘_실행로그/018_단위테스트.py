"""018 단위 테스트: 가짜 가격으로 E·F·G의 사업 조건 탈락 매도 시점·금액을 확인한다.

가격: 000001은 01-31 100 → 02-29 115(매도1 110 돌파) → 03-29 125(매도2 120 돌파).
시나리오 1: 사업 조건이 03-29에 깨짐. 시나리오 2: 02-29에 깨짐.
"""
import math

import pandas as pd

from smartmoney.portfolio_reinvest import portfolio_reinvest

DATES = ["2024-01-31", "2024-02-29", "2024-03-29", "2024-04-30", "2024-05-31"]
PRICES = {"000001": [100, 115, 125, 130, 130],
          "000002": [100, 100, 100, 100, 100]}
UNITS_1 = 0.5 * (1 - 0.0025) / 100  # 01-31에 종목당 50 투입, 기준가 100
ALL = {"000001", "000002"}
SURVIVORS = {"2024-01-31": ALL, "2024-02-29": ALL, "2024-03-29": {"000002"}, "2024-04-30": {"000002"},
             "2024-05-31": {"000002"}}
BIZ_AT_0329 = {"2024-01-31": ALL, "2024-02-29": ALL, "2024-03-29": {"000002"}, "2024-04-30": {"000002"},
               "2024-05-31": {"000002"}}
BIZ_AT_0229 = {"2024-01-31": ALL, "2024-02-29": {"000002"}, "2024-03-29": {"000002"}, "2024-04-30": {"000002"},
               "2024-05-31": {"000002"}}
BIZ_ALL_ALIVE = {day: ALL for day in DATES}


def inputs():
    indexes = {"코스피": pd.Series([100.0] * len(DATES), index=pd.to_datetime(DATES))}
    picks = pd.DataFrame([
        {"기준일": "2024-01-31", "종목코드": "000001", "기준가(원)": 100, "매도1": 110, "매도2": 120},
        {"기준일": "2024-01-31", "종목코드": "000002", "기준가(원)": 100, "매도1": 150, "매도2": 200},
    ])
    cache = {code: (list(zip(DATES, closes)), []) for code, closes in PRICES.items()}
    return DATES, picks, indexes, cache


def run(mode, biz=None, surv=None):
    days, picks, indexes, cache = inputs()
    return portfolio_reinvest(days, picks, indexes, cache, "2024-01-31", 2, False, sell_mode=mode,
                              survivors=surv, business_survivors=biz)


def simple(events):
    return [(e["종류"], e["매도일"], e["종목코드"]) for e in events]


def check(cond, message):
    if not cond:
        raise AssertionError(message)


def main():
    # 시나리오 1: 사업 조건이 03-29에 깨짐.
    e1 = run("E", biz=BIZ_AT_0329)
    check(simple(e1["매도 기록"]) == [("탈락", "2024-03-29", "000001")],
          f"E(03-29) 매도 시점 오류: {simple(e1['매도 기록'])}")
    check(math.isclose(e1["매도 기록"][0]["매도금액"], UNITS_1 * 125), "E 탈락 금액이 전량이 아님")
    f1 = run("F", biz=BIZ_AT_0329)
    check(simple(f1["매도 기록"]) == [("매도1", "2024-02-29", "000001"), ("매도2", "2024-03-29", "000001")],
          f"F(03-29) 매도 시점 오류: {simple(f1['매도 기록'])}")
    g1 = run("G", biz=BIZ_AT_0329)
    check(simple(g1["매도 기록"]) == [("매도2", "2024-03-29", "000001"), ("탈락", "2024-03-29", "000001")],
          f"G(03-29) 매도 시점 오류: {simple(g1['매도 기록'])}")
    check(math.isclose(g1["매도 기록"][0]["매도금액"], UNITS_1 * 0.5 * 125), "G 매도2 금액이 절반이 아님")
    check(math.isclose(g1["매도 기록"][1]["매도금액"], UNITS_1 * 0.5 * 125), "G 탈락 금액이 남은 절반이 아님")
    check(e1["매도 기록"][0]["탈락 기준일"] == "2024-03-29", "탈락 기준일 기록 오류")

    # 시나리오 2: 사업 조건이 02-29에 깨짐. F는 02-29에 매도1 뒤 남은 절반을 바로 판다.
    e2 = run("E", biz=BIZ_AT_0229)
    check(simple(e2["매도 기록"]) == [("탈락", "2024-02-29", "000001")],
          f"E(02-29) 매도 시점 오류: {simple(e2['매도 기록'])}")
    f2 = run("F", biz=BIZ_AT_0229)
    check(simple(f2["매도 기록"]) == [("매도1", "2024-02-29", "000001"), ("탈락", "2024-02-29", "000001")],
          f"F(02-29) 매도 시점 오류: {simple(f2['매도 기록'])}")
    check(math.isclose(f2["매도 기록"][1]["매도금액"], UNITS_1 * 0.5 * 115), "F 탈락 금액이 남은 절반이 아님")
    g2 = run("G", biz=BIZ_AT_0229)
    check(simple(g2["매도 기록"]) == [("탈락", "2024-02-29", "000001")],
          f"G(02-29) 매도 시점 오류: {simple(g2['매도 기록'])}")

    # E·F·G는 거르기 명단(survivors)이 아니라 사업 조건 명단만 본다.
    e3 = run("E", biz=BIZ_ALL_ALIVE, surv=SURVIVORS)
    check(e3["매도 기록"] == [], f"E가 거르기 명단을 봤습니다: {simple(e3['매도 기록'])}")
    check("000001" in e3["최종 보유 코드"], "E에서 사업 조건이 살아 있는 종목을 팔았습니다.")

    # 생존 종목(000002)은 어떤 방식에서도 팔리지 않는다.
    for mode, result in (("E", e1), ("F", f1), ("G", g1), ("E", e2), ("F", f2), ("G", g2)):
        check(all(e["종목코드"] == "000001" for e in result["매도 기록"]),
              f"{mode}: 생존 종목 000002가 팔렸습니다.")

    # 잘못된 인자는 오류. B·C·D는 survivors, E·F·G는 business_survivors가 필요.
    days, picks, indexes, cache = inputs()
    for bad in (dict(sell_mode="Z", survivors=SURVIVORS),
                dict(sell_mode="B", survivors=None),
                dict(sell_mode="E", business_survivors=None, survivors=SURVIVORS),
                dict(sell_mode="G", business_survivors=None)):
        try:
            portfolio_reinvest(days, picks, indexes, cache, "2024-01-31", 2, False, **bad)
        except ValueError:
            continue
        raise AssertionError(f"잘못된 인자를 막지 못했습니다: {bad}")

    print("018 단위 테스트 통과: E/F/G 사업 조건 탈락 시점·금액·명단 출처 확인")


if __name__ == "__main__":
    main()
