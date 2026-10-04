"""기본 전략 파일(전략/*.json)을 만든다 — v9와 옛 버전(v4·v5·v7)을 조건식으로 적은 것. 이미 있으면 덮어씀(기본 전략은 이 파일이 원본).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/make_strategies.py
"""
import sys

sys.path.insert(0, "src")
from smartmoney.strategy import Strategy, save

FIXED = "시총 >= 1000 and 장기통과 and not 주의 and 거래대금20 >= 5 and 현금감정사 > 0 and 이익감정사 > 0"
OUTER = "업종2 in 기술업종코드 or 업종2 in 정책업종코드"
ORDER = [{"값": "순위(PER) + 높은순위(ROE)", "방향": "낮은순"}, {"값": "순위(PER)", "방향": "낮은순"}]
BEHIND = "외부영향업종 and 영업이익변동계수 > 중앙값(영업이익변동계수)"
NORMAL = "큰값(주당가치((1 + 0.03) / (0.10 - 0.03)), 목표주가)"
SECOND = "큰값(주당가치(1 / 0.04), 매도1)"


def sells(first_only=False):
    if first_only:
        return [{"이름": "매도가(보통 적정가)", "가격": NORMAL, "비중": 100}]
    return [{"이름": "1차 매도가(보통 적정가)", "가격": NORMAL, "비중": 50}, {"이름": "2차 매도가(오너어닝 수익률 4%)", "가격": SECOND, "비중": 50}]


SPECS = [
    Strategy(
        이름="v9 가치",
        설명="10년 안 망한 회사 중 해외 법인·중국 기업과 '계속 줄어드는 회사'를 빼고, 싸고(저PER) 돈 잘 버는(고ROE) 순으로 최대 10개. "
            "1차 매도가에서 절반, 2차 매도가(오너어닝 수익률 4%)에서 나머지 절반을 판다. 현재 기본 전략(2026-10-03~).",
        정의={"고정통과": FIXED, "외부영향업종": OUTER},
        거르기="고정통과 and not 해외법인 and not 중국기업 and PER > 0 and not 계속줄어듦",
        뒤로=BEHIND, 순서=ORDER, 최대=10, 매도=sells(),
        메모="6년 반 검증 누적 A 71.7 · B 51.7 · C 38.0. 사업 태그는 쓰지 않음(v6 불채택).",
    ),
    Strategy(
        이름="v7 가치",
        설명="v9와 같은데 이익 추세 제외가 '3년 전보다 낮기만 하면'(회복 중인 회사도 뺌).",
        정의={"고정통과": FIXED, "외부영향업종": OUTER},
        거르기="고정통과 and not 해외법인 and not 중국기업 and PER > 0 and not (영업이익3년변화 < 0)",
        뒤로=BEHIND, 순서=ORDER, 최대=10, 매도=sells(),
        메모="2026-10-03 전까지 기본 전략. 3년 전이 0 이하이거나 자료가 없으면 남김(변화율이 없으므로 비교가 거짓).",
    ),
    Strategy(
        이름="v5 가치",
        설명="v9에서 해외 법인·이익 추세 제외를 뺀 것(고정·순서·반반 매도).",
        정의={"고정통과": FIXED, "외부영향업종": OUTER},
        거르기="고정통과 and PER > 0",
        뒤로=BEHIND, 순서=ORDER, 최대=10, 매도=sells(),
    ),
    Strategy(
        이름="v4 가치",
        설명="v5와 같은 추천인데 매도선이 하나(보통 적정가에서 전부 판다).",
        정의={"고정통과": FIXED, "외부영향업종": OUTER},
        거르기="고정통과 and PER > 0",
        뒤로=BEHIND, 순서=ORDER, 최대=10, 매도=sells(first_only=True),
    ),
]

if __name__ == "__main__":
    for spec in SPECS:
        print(save(spec))
