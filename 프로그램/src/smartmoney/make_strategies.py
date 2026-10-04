"""기본 전략 파일(전략/*.json)을 만든다 — v9와 옛 버전(v4·v5·v7·v3 등)을 '조건 선택' 방식(영웅문 조건검색처럼 A·B·C…)으로 적은 것.
이미 있으면 덮어씀(기본 전략은 이 파일이 원본). 조건 목록·순서·매도 선택지는 strategy_catalog.py.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/make_strategies.py
"""
import sys

sys.path.insert(0, "src")
from smartmoney.strategy import Strategy, save
from smartmoney.strategy_catalog import BEHIND_PRESETS, LETTERS, ORDER_PRESETS, SELL_KINDS, defaults

ORDER_VALUE = "PER 낮은 순위 + ROE 높은 순위의 합 (싸고 돈 잘 버는 순)"
ORDER_PER = "PER 낮은 순"
ORDER_CATALYST = [k for k in ORDER_PRESETS if k.startswith("촉매 점수")][0]
BEHIND = [k for k in BEHIND_PRESETS if k][0]


def rows(*specs) -> list:
    """(종류, 값 바꿀 것, 부정) 들을 A·B·C… 조건 행으로. 연결은 모두 and."""
    out = []
    for letter, spec in zip(LETTERS, specs):
        kind, *rest = spec
        values = {**defaults(kind), **(rest[0] if rest else {})}
        out.append({"기호": letter, "종류": kind, "값": values, "부정": bool(len(rest) > 1 and rest[1]), "연결": "and", "열기": "", "닫기": ""})
    return out


FIXED = [("시총이상", {"x": 1000}), ("장기통과",), ("재무주의", {}, True), ("거래대금", {"x": 5}), ("현금감정사", {"x": 0}), ("이익감정사", {"x": 0})]
TREND_V9 = [("해외법인", {}, True), ("중국기업", {}, True), ("PER양수",), ("계속줄어듦", {}, True)]
TREND_V7 = [("해외법인", {}, True), ("중국기업", {}, True), ("PER양수",), ("3년전보다낮음", {"x": 0}, True)]


def screen(order, behind=BEHIND, sell=SELL_KINDS[1], sell_values=None):
    return {"순서": order, "뒤로": behind, "매도": sell, "매도값": sell_values or {}}


SPECS = [
    Strategy(
        이름="v9 가치",
        설명="10년 안 망한 회사 중 해외 법인·중국 기업과 '계속 줄어드는 회사'를 빼고, 싸고(저PER) 돈 잘 버는(고ROE) 순으로 최대 10개. "
            "1차 매도가에서 절반, 2차 매도가(오너어닝 수익률 4%)에서 나머지 절반을 판다. 현재 기본 전략(2026-10-03~).",
        조건=rows(*FIXED, *TREND_V9), 화면=screen([ORDER_VALUE, ORDER_PER]), 최대=10,
        메모="6년 반 검증 누적 A 71.7 · B 51.7 · C 38.0. 사업 태그는 쓰지 않음(v6 불채택).",
    ),
    Strategy(
        이름="v7 가치",
        설명="v9와 같은데 이익 추세 제외가 '3년 전보다 낮기만 하면'(회복 중인 회사도 뺌).",
        조건=rows(*FIXED, *TREND_V7), 화면=screen([ORDER_VALUE, ORDER_PER]), 최대=10,
        메모="2026-10-03 전까지 기본 전략. 3년 전이 0 이하이거나 자료가 없으면 남김.",
    ),
    Strategy(
        이름="v5 가치",
        설명="v9에서 해외 법인·이익 추세 제외를 뺀 것(고정·순서·반반 매도).",
        조건=rows(*FIXED, ("PER양수",)), 화면=screen([ORDER_VALUE, ORDER_PER]), 최대=10,
    ),
    Strategy(
        이름="v4 가치",
        설명="v5와 같은 추천인데 매도선이 하나(보통 적정가에서 전부 판다).",
        조건=rows(*FIXED, ("PER양수",)), 화면=screen([ORDER_VALUE, ORDER_PER], sell=SELL_KINDS[2]), 최대=10,
    ),
    Strategy(
        이름="v3 고정+촉매",
        설명="v9와 같은 고정 조건을 통과한 종목을 촉매 점수(수급 상위 30 = 5점, 수급 후보 = 2점, 완전 정배열 = 1점) 순으로, 같으면 ROE 높은 순으로 최대 10개. "
            "목표주가(사는 선)에 닿으면 전부 판다. 수급·차트가 국면에 따라 효과가 달라 폐기됨(2026-09-27).",
        조건=rows(*FIXED), 화면=screen([ORDER_CATALYST, "ROE 높은 순"], behind="", sell=SELL_KINDS[0]), 최대=10,
        메모="수급 후보는 그날 '수급 전체 분석' 표(외국인·기관 순매수 > 0, 개인 순매도)에 든 종목. 옛 결과 파일(10년 열이 없는 16개 기준일)은 계산 못 함.",
    ),
    Strategy(
        이름="D 수급+ROE",
        설명="수급 후보 중 수급가격점수 상위 30개에서 ROE가 높은 10개(가치 조건 없음 — 옛 첫 전략의 근사).",
        조건=rows(("수급상위", {"x": 30}), ("ROE", {"x": 0})), 화면=screen(["ROE 높은 순"], behind="", sell=SELL_KINDS[3], sell_values={"n": 20}), 최대=10,
        메모="매도선은 임의로 +20%에 둠(원래 전략엔 매도선이 없었음). 성적 비교용이 아니라 예시.",
    ),
    Strategy(
        이름="A 수급만 상위 10",
        설명="수급가격점수 상위 10개 — 가장 단순한 비교 기준.",
        조건=rows(("수급상위", {"x": 10})), 화면=screen(["수급가격점수 높은 순"], behind="", sell=SELL_KINDS[3], sell_values={"n": 20}), 최대=10,
        메모="매도선은 임의(+20%).",
    ),
]

if __name__ == "__main__":
    for spec in SPECS:
        print(save(spec))
