"""전략 조건 카탈로그(2026-10-04): 영웅문 조건검색처럼 '조건을 골라 A·B·C로 붙이는' 화면의 재료.
조건 = 종류(CONDITIONS의 키) + 값(숫자 칸). 식은 여기서 만들어 strategy.py 엔진에 넘긴다 — 사용자는 철자를 쓰지 않는다.
전략 JSON에는 조건: [{기호, 종류, 값, 부정}], 조합(비우면 자동 = 모두 and), 화면(순서·뒤로·매도 선택)이 들어간다.
"""
from __future__ import annotations

import re

LETTERS = [chr(c) for c in range(ord("A"), ord("Z") + 1)]


def _p(key: str, label: str, default, kind: str = "num") -> tuple:
    return (key, label, default, kind)


# 종류: (분류, 이름 틀 — {키}에 값이 들어감, 식 틀, 인자들)
CONDITIONS: dict[str, tuple] = {
    # ── 규모·종류 ──
    "시총이상": ("규모·종류", "시가총액 {x}억 원 이상", "시총 >= {x}", [_p("x", "억 원", 1000)]),
    "시총이하": ("규모·종류", "시가총액 {x}억 원 이하", "시총 <= {x}", [_p("x", "억 원", 5000)]),
    "거래대금": ("규모·종류", "20일 평균 거래대금 {x}억 원 이상", "거래대금20 >= {x}", [_p("x", "억 원", 5)]),
    "금융업": ("규모·종류", "금융업", "금융업", []),
    "해외법인": ("규모·종류", "해외 법인(종목코드가 9로 시작)", "해외법인", []),
    "중국기업": ("규모·종류", "중국 기업(기록/종목태그.csv에 표시된 종목)", "중국기업", []),
    "업종": ("규모·종류", "업종코드 앞 두 자리가 {c} 중 하나", "업종2 in ({c})", [_p("c", "예: 26, 58", "26, 58", "codes")]),
    "기술정책업종": ("규모·종류", "기술·게임·정책 업종(전자부품·출판·소프트웨어·교육·의약·보건·건설·부동산)", "업종2 in 기술업종코드 or 업종2 in 정책업종코드", []),
    "시장": ("규모·종류", "시장이 {t}", "시장 == {t}", [_p("t", "코스피 또는 코스닥", "코스피", "text")]),
    # ── 재무 건전성(10년) ──
    "장기통과": ("재무 건전성", "10년 고정 조건 통과(영업적자 0·오너어닝·선택 2개·금융업 제외)", "장기통과", []),
    "영업흑자": ("재무 건전성", "10년 동안 영업적자가 없음", "영업흑자OK", []),
    "오너어닝OK": ("재무 건전성", "오너어닝이 80% 이상의 해에 플러스", "오너어닝OK", []),
    "선택충족": ("재무 건전성", "ROE·부채·이익률 3개 중 {x}개 이상 충족", "선택충족수 >= {x}", [_p("x", "개", 2, "int")]),
    "재무주의": ("재무 건전성", "재무제표에 주의 신호가 있음(판단불가 포함)", "주의", []),
    "ROE해비율": ("재무 건전성", "ROE {x}% 이상인 해가 10년 중 {y}% 이상", "연비율(ROE연, 10, {x}) >= {y} / 100", [_p("x", "ROE %", 10), _p("y", "해 비율 %", 80)]),
    "부채비율": ("재무 건전성", "부채비율 {x}% 미만", "부채비율 < {x}", [_p("x", "%", 100)]),
    "영업이익률10": ("재무 건전성", "10년 평균 영업이익률 {x}% 이상", "영업이익률10 >= {x}", [_p("x", "%", 7)]),
    "ROE10": ("재무 건전성", "10년 평균 ROE {x}% 이상", "ROE10 >= {x}", [_p("x", "%", 10)]),
    "순현금": ("재무 건전성", "순현금 {x}억 원 이상(음수면 빚이 더 많은 회사도 허용)", "순현금 >= {x}", [_p("x", "억 원", 0)]),
    "오너어닝10": ("재무 건전성", "10년 평균 오너어닝 {x}억 원 이상", "오너어닝10 >= {x}", [_p("x", "억 원", 100)]),
    # ── 이익 추세 ──
    "계속줄어듦": ("이익 추세", "영업이익이 계속 줄어드는 회사(3년 전보다 낮고 직전 해보다도 낮음)", "계속줄어듦", []),
    "3년전보다낮음": ("이익 추세", "영업이익이 3년 전보다 {x}% 보다 낮음", "영업이익3년변화 < {x}", [_p("x", "%", 0)]),
    "3년증가": ("이익 추세", "영업이익이 3년 전보다 {x}% 이상 증가", "영업이익3년변화 >= {x}", [_p("x", "%", 0)]),
    "올해증가율": ("이익 추세", "올해 누적 영업이익이 작년 같은 기간보다 {x}% 이상", "올해영업이익증가율 >= {x}", [_p("x", "%", -20)]),
    "영업이익성장": ("이익 추세", "영업이익이 {n}년 전보다 {x}% 이상 증가(재무표)", "연성장(영업이익, {n}) >= {x}", [_p("n", "년", 3, "int"), _p("x", "%", 0)]),
    # ── 가치 ──
    "PER": ("가치", "PER {x} 이하(적자 제외)", "PER > 0 and PER <= {x}", [_p("x", "배", 10)]),
    "PER양수": ("가치", "PER 0 초과(흑자)", "PER > 0", []),
    "PBR": ("가치", "PBR {x} 이하", "PBR > 0 and PBR <= {x}", [_p("x", "배", 1)]),
    "ROE": ("가치", "최근 12개월 ROE {x}% 이상", "ROE >= {x}", [_p("x", "%", 10)]),
    "현금감정사": ("가치", "현금 감정사 여유가 {x}% 초과", "현금감정사 > {x}", [_p("x", "%", 0)]),
    "이익감정사": ("가치", "이익 감정사 여유가 {x}% 초과", "이익감정사 > {x}", [_p("x", "%", 0)]),
    "저평가": ("가치", "두 감정사 중 낮은 쪽 여유가 {x}% 초과", "저평가여유 > {x}", [_p("x", "%", 0)]),
    # ── 기술적 분석 ──
    "이평위": ("기술적 분석", "주가가 {n}일 이동평균선 위", "현재가 > 이평({n})", [_p("n", "일", 20, "int")]),
    "이평아래": ("기술적 분석", "주가가 {n}일 이동평균선 아래", "현재가 < 이평({n})", [_p("n", "일", 20, "int")]),
    "이평우위": ("기술적 분석", "{a}일선이 {b}일선 위", "이평({a}) > 이평({b})", [_p("a", "짧은 일", 20, "int"), _p("b", "긴 일", 60, "int")]),
    "정배열": ("기술적 분석", "이동평균 {ns}일선 정배열(짧은 선이 위)", "정배열({ns})", [_p("ns", "예: 5, 20, 60, 120", "5, 20, 60, 120", "nums")]),
    "골든크로스": ("기술적 분석", "{a}일선이 {b}일선을 최근 {n}일 안에 상향 돌파(골든크로스)", "골든크로스({a}, {b}, {n})", [_p("a", "짧은 일", 20, "int"), _p("b", "긴 일", 60, "int"), _p("n", "최근 일", 5, "int")]),
    "데드크로스": ("기술적 분석", "{a}일선이 {b}일선을 최근 {n}일 안에 하향 돌파(데드크로스)", "데드크로스({a}, {b}, {n})", [_p("a", "짧은 일", 20, "int"), _p("b", "긴 일", 60, "int"), _p("n", "최근 일", 5, "int")]),
    "고가돌파": ("기술적 분석", "종가가 {n}일 최고가를 돌파(신고가)", "신고가비율({n}) >= 0", [_p("n", "일", 20, "int")]),
    "고점근처": ("기술적 분석", "{n}일 고점 대비 {x}% 이내", "신고가비율({n}) >= -{x}", [_p("n", "일", 250, "int"), _p("x", "%", 10)]),
    "저점근처": ("기술적 분석", "{n}일 저점에서 {x}% 이내", "신저가비율({n}) <= {x}", [_p("n", "일", 250, "int"), _p("x", "%", 10)]),
    "수익률이상": ("기술적 분석", "최근 {n}일 수익률 {x}% 이상", "수익률({n}) >= {x}", [_p("n", "일", 20, "int"), _p("x", "%", 10)]),
    "수익률이하": ("기술적 분석", "최근 {n}일 수익률 {x}% 이하", "수익률({n}) <= {x}", [_p("n", "일", 20, "int"), _p("x", "%", -10)]),
    "RSI이하": ("기술적 분석", "RSI({n}) {x} 이하(과매도)", "RSI({n}) <= {x}", [_p("n", "일", 14, "int"), _p("x", "값", 30)]),
    "RSI이상": ("기술적 분석", "RSI({n}) {x} 이상(과매수)", "RSI({n}) >= {x}", [_p("n", "일", 14, "int"), _p("x", "값", 70)]),
    "MACD위": ("기술적 분석", "MACD가 시그널선 위", "MACD차이() > 0", []),
    "볼린저하단": ("기술적 분석", "볼린저밴드({n}일) 위치 {x} 이하(0 = 하단, 100 = 상단)", "볼린저위치({n}) <= {x}", [_p("n", "일", 20, "int"), _p("x", "값", 10)]),
    "이격도이하": ("기술적 분석", "{n}일선 대비 이격도 {x}% 이하", "이격도({n}) <= {x}", [_p("n", "일", 20, "int"), _p("x", "%", -5)]),
    "이격도이상": ("기술적 분석", "{n}일선 대비 이격도 {x}% 이상", "이격도({n}) >= {x}", [_p("n", "일", 20, "int"), _p("x", "%", 5)]),
    "변동성이하": ("기술적 분석", "{n}일 변동성(연율) {x}% 이하", "변동성({n}) <= {x}", [_p("n", "일", 60, "int"), _p("x", "%", 30)]),
    "거래량급증": ("기술적 분석", "최근 {a}일 평균 거래량이 {b}일 평균의 {x}배 이상", "거래량비({a}, {b}) >= {x}", [_p("a", "짧은 일", 5, "int"), _p("b", "긴 일", 60, "int"), _p("x", "배", 2)]),
    "연속상승": ("기술적 분석", "{x}일 이상 연속 상승", "연속상승일() >= {x}", [_p("x", "일", 3, "int")]),
    "연속하락": ("기술적 분석", "{x}일 이상 연속 하락", "연속하락일() >= {x}", [_p("x", "일", 3, "int")]),
    "이평상승": ("기술적 분석", "{n}일선이 {k}일 전보다 올랐음(우상향)", "이평기울기({n}, {k}) > 0", [_p("n", "일", 60, "int"), _p("k", "며칠 전", 5, "int")]),
    # ── 수급 ──
    "수급후보": ("수급", "스마트머니 수급 후보(외국인·기관 순매수, 개인 순매도)", "수급후보", []),
    "수급상위": ("수급", "수급가격점수 상위 {x}위 안(시총 1,000억 이상 수급 후보 중)", "수급순위 <= {x}", [_p("x", "위", 30, "int")]),
    "투입률": ("수급", "스마트머니 투입률(시총 대비) {x}% 이상", "투입률 >= {x}", [_p("x", "%", 1)]),
    # ── 직접 쓰기 ──
    "직접식": ("직접 쓰기", "식 직접 입력: {e}", "({e})", [_p("e", "예: PER < 8 and ROE > 12", "PER > 0", "text_raw")]),
}
CATEGORIES = list(dict.fromkeys(spec[0] for spec in CONDITIONS.values()))


# ───────────────────────── 값 → 글·식 ─────────────────────────
def _number(value) -> str:
    v = float(value)
    return str(int(v)) if v == int(v) else f"{v:g}"


def _expr_value(kind: str, raw) -> str:
    if kind in ("num", "int"):
        try:
            return _number(raw)
        except (TypeError, ValueError):
            raise ValueError(f"'{raw}'은(는) 숫자가 아닙니다.") from None
    if kind == "codes":
        items = [x.strip() for x in str(raw).replace("，", ",").split(",") if x.strip()]
        if not items:
            raise ValueError("값을 하나 이상 넣어 주세요.")
        return ", ".join('"' + re.sub(r'[^0-9A-Za-z가-힣]', "", x) + '"' for x in items)
    if kind == "nums":
        items = [x.strip() for x in str(raw).replace("，", ",").split(",") if x.strip()]
        if len(items) < 2:
            raise ValueError("두 개 이상의 숫자를 쉼표로 넣어 주세요.")
        return ", ".join(_number(x) for x in items)
    if kind == "text":
        return '"' + str(raw).strip().replace('"', "") + '"'
    return str(raw).strip()  # text_raw


def _show_value(kind: str, raw) -> str:
    if kind in ("num", "int"):
        return _number(raw)
    return str(raw).strip()


def defaults(kind: str) -> dict:
    return {key: default for key, _, default, _ in CONDITIONS[kind][3]}


def expression(kind: str, values: dict) -> str:
    """종류와 값 → 식(엔진에 넘김)."""
    _, _, template, params = CONDITIONS[kind]
    fill = {key: _expr_value(pkind, values.get(key, default)) for key, _, default, pkind in params}
    return template.format(**fill)


def describe(kind: str, values: dict | None = None) -> str:
    """종류와 값 → 사람이 읽는 글."""
    _, name, _, params = CONDITIONS[kind]
    values = values or {}
    return name.format(**{key: _show_value(pkind, values.get(key, default)) for key, _, default, pkind in params})


def check_values(kind: str, values: dict) -> None:
    """값이 맞는지 확인(틀리면 ValueError)."""
    for key, label, default, pkind in CONDITIONS[kind][3]:
        _expr_value(pkind, values.get(key, default))


# ───────────────────────── 조합식(영웅문 조건검색 방식) ─────────────────────────
# 조건 행 = {기호, 종류, 값, 연결("and"|"or" — 앞 행과의 연결, 첫 행은 무시), 부정(NOT), 열기(앞 괄호 수), 닫기(뒤 괄호 수)}
PAIR = {")": "(", "}": "{"}


def _marks(value) -> str:
    """열기·닫기 칸을 글자(예: '({')로. 옛 형식(숫자)은 소괄호로 읽음."""
    if isinstance(value, int):
        return "(" * value
    return str(value or "")


def build_search(conditions: list, display: bool = False, symbols: bool = False) -> str:
    """조건 행들을 검색식 글로(예: A and {B or (C and D)} and not E). 소괄호 ( )와 중괄호 { }를 함께 쓸 수 있고,
    짝(종류·순서)이 맞지 않으면 ValueError. display=False면 엔진이 읽도록 중괄호도 소괄호로 바꿔서 돌려줌."""
    stack, parts = [], []
    for i, c in enumerate(conditions):
        opens, closes = _marks(c.get("열기")), _marks(c.get("닫기"))
        stack.extend(opens)
        for ch in closes:
            if not stack:
                raise ValueError("닫는 괄호가 여는 괄호보다 먼저 나왔습니다.")
            if stack.pop() != PAIR[ch]:
                raise ValueError("( )와 { }의 짝이 맞지 않습니다.")
        piece = opens + (("!" if display else "not ") if c.get("부정") else "") + c["기호"] + closes
        link = c.get("연결", "and")
        if display and symbols:
            link = "&" if link == "and" else "|"
        parts.append(piece if i == 0 else f"{link} {piece}")
    if stack:
        raise ValueError("괄호가 닫히지 않았습니다.")
    text = " ".join(parts) or "참"
    return text if display else text.replace("{", "(").replace("}", ")")


def compile_conditions(conditions: list) -> tuple[dict, str]:
    """(정의, 거르기) — 정의에 A·B·C… = 식을 넣고 거르기는 검색식."""
    defs = {c["기호"]: expression(c["종류"], c.get("값", {})) for c in conditions}
    return defs, build_search(conditions)


def next_symbol(conditions: list) -> str:
    used = {c["기호"] for c in conditions}
    for letter in LETTERS:
        if letter not in used:
            return letter
    raise ValueError("조건은 최대 26개(A~Z)까지 쓸 수 있습니다.")


def tokens(conditions: list, symbols: bool = False) -> list[dict]:
    """검색식을 눌러 바꿀 수 있는 조각들로(영웅문 하단 검색식처럼). 종류: op(and/or) · open · close · not · sym(조건 기호).
    괄호 조각에는 짝(partner)이 들어 있다(짝이 없으면 없음)."""
    out, stack = [], []
    for i, c in enumerate(conditions):
        if i > 0:
            link = c.get("연결", "and")
            out.append({"kind": "op", "text": ("&" if link == "and" else "|") if symbols else link, "row": i})
        for k, ch in enumerate(_marks(c.get("열기"))):
            tok = {"kind": "open", "text": ch, "row": i, "idx": k}
            out.append(tok)
            stack.append(tok)
        if c.get("부정"):
            out.append({"kind": "not", "text": "!", "row": i})
        out.append({"kind": "sym", "text": c["기호"], "row": i})
        for k, ch in enumerate(_marks(c.get("닫기"))):
            tok = {"kind": "close", "text": ch, "row": i, "idx": k}
            if stack:
                partner = stack.pop()
                tok["partner"], partner["partner"] = partner, tok
            out.append(tok)
    return out


def toggle_op(conditions: list, row: int) -> None:
    conditions[row]["연결"] = "or" if conditions[row].get("연결", "and") == "and" else "and"


def toggle_not(conditions: list, row: int) -> None:
    conditions[row]["부정"] = not conditions[row].get("부정")


def remove_pair(conditions: list, token: dict) -> None:
    """눌린 괄호와 그 짝을 함께 지운다. 짝이 없으면 모든 괄호를 지워 식이 맞게 둔다."""
    partner = token.get("partner")
    if partner is None:
        for c in conditions:
            c["열기"] = c["닫기"] = ""
        return
    for t in sorted((token, partner), key=lambda x: -x["idx"]):
        key = "열기" if t["kind"] == "open" else "닫기"
        text = _marks(conditions[t["row"]].get(key))
        conditions[t["row"]][key] = text[:t["idx"]] + text[t["idx"] + 1:]


def group_rows(conditions: list, first: int, last: int, kind: str = "(") -> None:
    """first~last번째 행(포함)을 괄호로 묶는다. kind는 '(' 또는 '{'. 이미 있는 괄호가 있으면 그 바깥을 감싼다(짝이 안 맞게 걸치면 ValueError)."""
    closing = ")" if kind == "(" else "}"
    before = [dict(c) for c in conditions]
    conditions[first]["열기"] = kind + _marks(conditions[first].get("열기"))
    conditions[last]["닫기"] = _marks(conditions[last].get("닫기")) + closing
    try:
        build_search(conditions)
    except ValueError:
        for c, old in zip(conditions, before):
            c.update(old)
        raise ValueError("이 범위는 이미 있는 괄호와 서로 걸쳐서 묶을 수 없습니다. 먼저 [괄호·NOT 해제]로 정리해 주세요.") from None


def clear_rows(conditions: list, first: int, last: int) -> None:
    """선택한 행의 괄호와 NOT을 지운다(영웅문의 [X] 버튼). 짝이 깨지면 모든 괄호를 지워 식이 항상 맞게 둔다."""
    for i in range(first, last + 1):
        conditions[i]["열기"], conditions[i]["닫기"], conditions[i]["부정"] = "", "", False
    try:
        build_search(conditions)
    except ValueError:
        for c in conditions:
            c["열기"] = c["닫기"] = ""


def describe_strategy_conditions(conditions: list) -> list[str]:
    lines = []
    for i, c in enumerate(conditions):
        link = "" if i == 0 else f"{c.get('연결', 'and')} "
        lines.append(f"{c['기호']}. {link}{'(NOT) ' if c.get('부정') else ''}{describe(c['종류'], c.get('값', {}))}")
    try:
        lines.append(f"검색식: {build_search(conditions, display=True)}")
    except ValueError as exc:
        lines.append(f"검색식 오류: {exc}")
    return lines


# ───────────────────────── 순서·뒤로·매도 선택지 ─────────────────────────
ORDER_PRESETS: dict[str, tuple[str, str]] = {  # 이름: (식, 방향)
    "PER 낮은 순위 + ROE 높은 순위의 합 (싸고 돈 잘 버는 순)": ("순위(PER) + 높은순위(ROE)", "낮은순"),
    "PER 낮은 순": ("순위(PER)", "낮은순"),
    "PBR 낮은 순": ("PBR", "낮은순"),
    "ROE 높은 순": ("ROE", "높은순"),
    "10년 평균 ROE 높은 순": ("ROE10", "높은순"),
    "10년 평균 영업이익률 높은 순": ("영업이익률10", "높은순"),
    "저평가 여유(두 감정사 중 낮은 쪽) 큰 순": ("저평가여유", "높은순"),
    "부채비율 낮은 순": ("부채비율", "낮은순"),
    "시가총액 큰 순": ("시총", "높은순"),
    "시가총액 작은 순": ("시총", "낮은순"),
    "거래대금 큰 순": ("거래대금20", "높은순"),
    "수급가격점수 높은 순": ("수급가격점수", "높은순"),
    "촉매 점수 높은 순 (수급 상위 30 = 5점, 수급 후보 = 2점, 완전 정배열 = 1점)": ("5 * (수급순위 <= 30) + 2 * 수급후보 + 1 * 정배열(10, 20, 60, 120)", "높은순"),
    "RSI(14) 낮은 순": ("RSI(14)", "낮은순"),
    "최근 20일 수익률 낮은 순": ("수익률(20)", "낮은순"),
    "최근 20일 수익률 높은 순": ("수익률(20)", "높은순"),
    "52주 고점에 가까운 순": ("신고가비율(250)", "높은순"),
    "52주 고점에서 먼 순": ("신고가비율(250)", "낮은순"),
}
BEHIND_PRESETS: dict[str, str] = {
    "": "",
    "기술·게임·정책 업종이면서 영업이익이 크게 출렁이는 종목은 뒤로": "(업종2 in 기술업종코드 or 업종2 in 정책업종코드) and 영업이익변동계수 > 중앙값(영업이익변동계수)",
}
NORMAL = "큰값(주당가치((1 + 0.03) / (0.10 - 0.03)), 목표주가)"
SECOND = "큰값(주당가치(1 / 0.04), 매도1)"
SELL_KINDS = (
    "목표주가(사는 선)에 닿으면 전부 판다",
    "1차 매도가(보통 적정가)에서 절반, 2차 매도가(오너어닝 수익률 4%)에서 절반",
    "1차 매도가(보통 적정가)에서 전부 판다",
    "현재가 +N%에서 전부 판다",
    "현재가 +N%에서 절반, +M%에서 나머지 절반",
    "팔지 않는다(끝까지 보유)",
)
SELL_PARAMS = {SELL_KINDS[3]: [("n", "N(%)", 20)], SELL_KINDS[4]: [("n", "N(%)", 20), ("m", "M(%)", 50)]}


def sell_lines(kind: str, values: dict | None = None) -> list:
    values = values or {}
    n, m = float(values.get("n", 20)), float(values.get("m", 50))
    if kind == SELL_KINDS[0]:
        return [{"이름": "목표주가", "가격": "목표주가", "비중": 100}]
    if kind == SELL_KINDS[1]:
        return [{"이름": "1차 매도가(보통 적정가)", "가격": NORMAL, "비중": 50}, {"이름": "2차 매도가(오너어닝 수익률 4%)", "가격": SECOND, "비중": 50}]
    if kind == SELL_KINDS[2]:
        return [{"이름": "매도가(보통 적정가)", "가격": NORMAL, "비중": 100}]
    if kind == SELL_KINDS[5]:
        return []  # 매도선 없음 — 가격으로는 팔지 않는다(옛 D-V2·수급 전략의 방식, 백테스트는 끝까지 보유로 계산)
    if kind == SELL_KINDS[3]:
        return [{"이름": f"+{_number(n)}%", "가격": f"현재가 * {_number(1 + n / 100)}", "비중": 100}]
    return [{"이름": f"+{_number(n)}%", "가격": f"현재가 * {_number(1 + n / 100)}", "비중": 50},
            {"이름": f"+{_number(m)}%", "가격": f"현재가 * {_number(1 + m / 100)}", "비중": 50}]


def _clean_exit(rules) -> dict:
    from smartmoney.strategy_exit import clean

    return clean(rules)


def compile_screen(screen: dict) -> dict:
    """화면 선택(순서 목록·뒤로·매도 종류) → 엔진 칸들."""
    orders = [{"값": ORDER_PRESETS[name][0], "방향": ORDER_PRESETS[name][1]} for name in screen.get("순서", []) if name in ORDER_PRESETS]
    return {"순서": orders, "뒤로": BEHIND_PRESETS.get(screen.get("뒤로", ""), ""),
            "매도": sell_lines(screen.get("매도", SELL_KINDS[1]), screen.get("매도값", {})),
            "청산": _clean_exit(screen.get("청산"))}


# ───────────────────────── 검색식 직접 입력(타이핑) ─────────────────────────
_TOKEN = re.compile(r"\s*(&&|\|\||\band\b|\bor\b|\bnot\b|[&|!(){}]|[A-Za-z]\b|\S)", re.IGNORECASE)


def _tokenize(text: str) -> list[str]:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            break
        out.append(m.group(1))
        pos = m.end()
    return out


class _Parser:
    """and·or·not(& | !)과 ( ) { }로 쓴 검색식을 트리로(not > and > or 순서로 묶음, 파이썬과 같음)."""

    def __init__(self, tokens: list[str]):
        self.tokens, self.pos = tokens, 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self):
        tok = self.peek()
        self.pos += 1
        return tok

    @staticmethod
    def _is(tok, *names):
        return tok is not None and tok.lower() in names

    def parse(self):
        node = self.or_expr()
        if self.peek() is not None:
            raise ValueError(f"'{self.peek()}' 앞에서 식이 끝났거나 연산자(and·or·&·|)가 빠졌습니다.")
        return node

    def or_expr(self):
        items = [self.and_expr()]
        while self._is(self.peek(), "or", "|", "||"):
            self.take()
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else ("or", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self._is(self.peek(), "and", "&", "&&"):
            self.take()
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else ("and", items)

    def not_expr(self):
        if self._is(self.peek(), "not", "!"):
            self.take()
            return ("not", self.not_expr())
        return self.atom()

    def atom(self):
        tok = self.take()
        if tok is None:
            raise ValueError("식이 중간에 끝났습니다(조건 기호가 더 필요합니다).")
        if tok in ("(", "{"):
            inner = self.or_expr()
            close = self.take()
            if close != (")" if tok == "(" else "}"):
                raise ValueError("괄호의 짝이 맞지 않습니다( )는 ( )끼리, { }는 { }끼리.")
            return ("group", tok, inner)
        if len(tok) == 1 and tok.isalpha() and tok.isascii():
            return ("leaf", tok.upper())
        raise ValueError(f"'{tok}'은(는) 쓸 수 없습니다 — 조건 기호(A, B…)와 and·or·not(& | !), 괄호만 쓰세요.")


def _nnf(node, negate: bool):
    """not을 조건 기호 앞까지 내린다(!(A | B) → !A & !B)."""
    kind = node[0]
    if kind == "leaf":
        return ("leaf", node[1], negate)
    if kind == "not":
        return _nnf(node[1], not negate)
    if kind == "group":
        return ("group", node[1], _nnf(node[2], negate))
    op = node[0] if not negate else ("or" if node[0] == "and" else "and")
    return (op, [_nnf(child, negate) for child in node[1]])


def _rows(node) -> list[dict]:
    kind = node[0]
    if kind == "leaf":
        return [{"기호": node[1], "부정": node[2], "연결": "and", "열기": "", "닫기": ""}]
    if kind == "group":
        rows = _rows(node[2])
        rows[0]["열기"] = node[1] + rows[0]["열기"]
        rows[-1]["닫기"] = rows[-1]["닫기"] + (")" if node[1] == "(" else "}")
        return rows
    rows = []
    for j, child in enumerate(node[1]):
        part = _rows(child)
        if child[0] in ("and", "or") and child[0] != node[0] and not (node[0] == "or" and child[0] == "and"):
            part[0]["열기"] = "(" + part[0]["열기"]  # 높은 우선순위(and) 아래의 or는 괄호가 있어야 뜻이 그대로
            part[-1]["닫기"] = part[-1]["닫기"] + ")"
        if j:
            part[0]["연결"] = node[0]
        rows += part
    return rows


def parse_search(text: str, conditions: list) -> tuple[list, list[str]]:
    """직접 친 검색식 → (새 조건 목록, 식에 안 쓰여서 빠지는 조건 기호들). 틀리면 ValueError(사람이 읽을 이유).
    조건은 식에 나온 순서대로 다시 늘어서고 and/or·!·괄호가 그에 맞게 정해진다. 같은 기호는 한 번만 쓸 수 있다."""
    tree = _Parser(_tokenize(text)).parse() if text.strip() else None
    if tree is None:
        raise ValueError("검색식이 비어 있습니다.")
    rows = _rows(_nnf(tree, False))
    by_symbol = {c["기호"]: c for c in conditions}
    seen = [r["기호"] for r in rows]
    for symbol in seen:
        if symbol not in by_symbol:
            raise ValueError(f"조건 {symbol}이(가) 없습니다. 먼저 왼쪽에서 조건을 추가하면 기호가 붙습니다(지금 있는 기호: {', '.join(by_symbol) or '없음'}).")
    duplicated = sorted({s for s in seen if seen.count(s) > 1})
    if duplicated:
        raise ValueError(f"조건 {', '.join(duplicated)}을(를) 두 번 이상 썼습니다. 한 번만 쓸 수 있습니다.")
    updated = []
    for row in rows:
        cond = dict(by_symbol[row["기호"]])
        cond.update({"부정": row["부정"], "연결": row["연결"], "열기": row["열기"], "닫기": row["닫기"]})
        updated.append(cond)
    build_search(updated)  # 괄호 짝 검증
    return updated, [c["기호"] for c in conditions if c["기호"] not in seen]
