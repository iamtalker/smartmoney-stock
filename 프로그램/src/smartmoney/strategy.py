"""전략 엔진(2026-10-04): 전략 = 조건식(and·or·not) + 순서 + 매도선을 글로 적은 것. 코드를 고치지 않고 거의 모든 전략을 만든다.

전략 파일(전략/<이름>.json)의 칸
- 이름, 설명
- 정의  : {이름: 식} — 자주 쓰는 조건에 이름을 붙임(다른 식에서 그 이름으로 씀)
- 거르기: 참인 종목만 남는 식(and / or / not, 비교, 사칙, 함수). 값이 없는(NaN) 종목은 비교가 거짓이 됨
- 뒤로  : (선택) 참이면 순서에서 뒤로 보내는 식
- 순서  : [{"값": 식, "방향": "낮은순"|"높은순"}, ...] — 앞의 것이 같으면 다음 것으로
- 최대  : 추천 개수
- 매도  : [{"이름": "1차 매도가", "가격": 식, "비중": 50}, ...] — 식에서 앞의 선은 매도1·매도2…로 부름
식에 쓸 수 있는 이름과 함수는 FIELD_HELP(전략 도움말)에 있다. 식은 ast로 해석하며 정해진 이름·함수·연산만 허용한다(코드 실행 불가).
"""
from __future__ import annotations

import ast
import difflib
import json
import math
import operator
import re
import shutil
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

STRATEGY_DIR = Path("전략")
TRASH_DIR = STRATEGY_DIR / "삭제된 전략"
PROTECTED = ("v9 가치",)  # 지우거나 이름을 바꾸지 못하는 기본 전략


# ───────────────────────── 이름(필드) 목록 ─────────────────────────
# 별명 → (가치평가 전체의 열 이름, 설명)
COLUMN_FIELDS = {
    "현재가": ("현재종가(원)", "기준일 종가(원)"),
    "PER": ("PER(배)", "주가수익비율(최근 12개월 순이익)"),
    "PBR": ("PBR(배)", "주가순자산비율"),
    "ROE": ("ROE(%)", "최근 12개월 ROE(%)"),
    "ROE5": ("5년 평균 ROE(%)", "5년 평균 ROE(%)"),
    "ROE10": ("10년 평균 ROE(%)", "10년 평균 ROE(%)"),
    "ROE최근": ("최근 ROE(연간, %)", "최근 사업연도 ROE(%)"),
    "영업이익률5": ("5년 평균 영업이익률(%)", "5년 평균 영업이익률(%)"),
    "영업이익률10": ("10년 평균 영업이익률(%)", "10년 평균 영업이익률(%)"),
    "부채비율": ("부채비율(%)", "부채비율(%)"),
    "순현금": ("순현금(억원)", "순현금(억원, 없으면 0으로 계산)"),
    "오너어닝5": ("오너어닝(5년 평균, 억원)", "5년 평균 오너어닝(억원)"),
    "오너어닝10": ("오너어닝(10년 평균, 억원)", "10년 평균 오너어닝(억원)"),
    "오너어닝1": ("오너어닝(최근 1년, 억원)", "최근 1년 오너어닝(억원)"),
    "순이익TTM": ("순이익(TTM, 억원)", "최근 12개월 순이익(억원)"),
    "영업이익TTM": ("영업이익(TTM, 억원)", "최근 12개월 영업이익(억원)"),
    "EPS": ("EPS_TTM(원)", "주당순이익(원)"),
    "ROA": ("ROA(총자산영업이익률, %)", "총자산영업이익률(%)"),
    "올해영업이익증가율": ("영업이익 증가율(%)", "올해 누적 영업이익 ÷ 작년 같은 기간 − 1 (%)"),
    "재무연수": ("장기 연수", "연간 재무 자료 연수"),
    "업종코드": ("업종코드", "한국표준산업분류 코드"),
    "시장": ("시장", "코스피 / 코스닥"),
    "종목명": ("종목명", ""),
    "종목코드": ("종목코드", ""),
}
NUMERIC_FIELDS = {k for k in COLUMN_FIELDS if k not in ("업종코드", "시장", "종목명", "종목코드")}
STATEMENT_METRICS = {  # 연간 재무표(최대 10년)의 지표 — 연값·연평균·연비율 등 함수의 첫 인자
    "매출": "매출(억원)", "영업이익": "영업이익(억원)", "순이익": "순이익(억원)", "영업이익률": "영업이익률(%)",
    "ROE연": "ROE(%)", "영업현금흐름": "영업활동현금흐름(억원)", "오너어닝연": "오너어닝(억원)",
}
TECH_CODES = ("26", "58", "62", "63")
POLICY_CODES = ("85", "21", "86", "41", "42", "68")
CONSTANTS = {"참": True, "거짓": False, "True": True, "False": False, "기술업종코드": TECH_CODES, "정책업종코드": POLICY_CODES}

FIELD_HELP = """\
[기본 숫자] 현재가 PER PBR ROE ROE5 ROE10 ROE최근 영업이익률5 영업이익률10 부채비율 순현금 오너어닝1 오너어닝5 오너어닝10 순이익TTM 영업이익TTM EPS ROA 올해영업이익증가율 재무연수
[계산 숫자] 시총(억원) 거래대금20(억원, 20일 평균) 현금감정사(%) 이익감정사(%) 저평가여유(%, 둘 중 낮은 쪽) 목표주가(원, 사는 선) 지배주주몫(0~1)
[예/아니오] 장기통과(10년 고정 조건) 금융업 영업흑자OK 오너어닝OK ROE통과 저부채통과 마진통과 선택충족수(0~3) 주의(재무 주의 신호) 해외법인 중국기업(기록/종목태그.csv) 기술업종 정책업종
[수급] 수급후보(외국인·기관 순매수 > 0이고 개인 순매도인 종목) 스마트머니우위(억원) 투입률(%) 수급가격점수 수급순위(시총 1,000억 이상 수급 후보들 사이에서 수급가격점수 높은 순, 1위부터)
[글] 업종코드 업종2(업종코드 앞 두 자리) 시장 종목명 종목코드 사업태그
[최근 실적 추세] 영업이익최근(억원) 영업이익직전(억원) 영업이익3년전(억원) 영업이익3년변화(%) 영업이익직전변화(%) 영업이익변동계수 계속줄어듦(3년 전보다 낮고 직전 해보다도 낮음)
[재무표 지표] 매출 영업이익 순이익 영업이익률 ROE연 영업현금흐름 오너어닝연 → 연값(지표,k) 연평균(지표,n) 연비율(지표,기준,n) 연수(지표,기준,n) 연최소(지표,n) 연성장(지표,n) 연변동(지표,n)
[기술적 분석] 이평(n) 이격도(n) 수익률(n) 신고가비율(n) 신저가비율(n) 변동성(n) RSI(n) MACD() MACD시그널() MACD차이() 볼린저위치(n) 거래량비(짧게,길게) 연속상승일() 연속하락일() 정배열(a,b,c..) 골든크로스(짧게,길게,n일안) 데드크로스(짧게,길게,n일안) 이평기울기(n,k) 가격전(n)
[순위·통계] 순위(x: 작은 값이 1위) 높은순위(x: 큰 값이 1위) 중앙값(x) 평균(x) 백분위(x: 0~100, 큰 값이 높음) 최대(x) 최소(x)
[계산] 큰값(a,b) 작은값(a,b)(한쪽이 없으면 있는 쪽) 절대값(x) 로그(x) 제곱근(x) 비었음(x) 값있음(x) 주당가치(오너어닝 배수) + - * / ** %  and or not  in  비교(< <= > >= == !=)
[매도] 앞에서 정한 선은 매도1 매도2 …로 부름"""


# ───────────────────────── 평가 환경 ─────────────────────────
class StrategyError(ValueError):
    pass


_STRING = re.compile(r"(\"[^\"]*\"|'[^']*')")


def normalize(text: str) -> str:
    """식 안의 & | ! 를 and or not 으로(따옴표 안은 그대로). 'A and !B', 'A & B | C' 처럼 써도 됨. != 와 && 는 건드리지 않음."""
    out = []
    for part in _STRING.split(str(text)):
        if part[:1] in ("'", '"') and part[-1:] == part[:1] and len(part) >= 2:
            out.append(part)
            continue
        part = part.replace("&&", " and ").replace("||", " or ")
        part = re.sub(r"&", " and ", part)
        part = re.sub(r"\|", " or ", part)
        part = re.sub(r"!(?!=)", " not ", part)
        out.append(part)
    return "".join(out)


def _to_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def _bool(x):
    """Series/스칼라를 참·거짓으로(없는 값은 거짓)."""
    if isinstance(x, pd.Series):
        return x.fillna(False).astype(bool)
    return bool(x) if not (isinstance(x, float) and math.isnan(x)) else False


class History:
    """한 종목의 종가·거래량(기준일까지)."""

    def __init__(self, dates, close, volume, share_factor: float = 1.0):
        self.dates, self.close, self.volume = dates, np.asarray(close, float), np.asarray(volume, float)
        self.share_factor = share_factor  # 오늘 주식수에 곱하면 기준일 주식수(뒤에 분할·병합이 있을 때)

    def shifted(self, back: int) -> "History":
        return History(self.dates[:len(self.dates) - back], self.close[:len(self.close) - back], self.volume[:len(self.volume) - back])


def past_share_factor(factor: float, cap: float, stated_cap: float) -> float:
    """기준일 뒤 분할·병합이 있을 때 오늘 주식수에 곱할 값.

    무상증자는 가격이 먼저 떨어지고 새 주식은 몇 주 뒤에 상장돼, 오늘 주식수에 아직 반영이 안 됐을 수 있다.
    cap(오늘 주식수로 낸 시가총액)에 곱했을 때와 안 곱했을 때 중 결과 파일의 PER×순이익(stated_cap)에 가까운 쪽.
    """
    if factor == 1 or not (stated_cap > 0 and cap > 0):
        return factor
    return factor if abs(math.log(cap * factor / stated_cap)) <= abs(math.log(cap / stated_cap)) else 1.0


def _ma(close: np.ndarray, n: int):
    return close[-n:].mean() if len(close) >= n else float("nan")


def _ema(values: np.ndarray, n: int) -> np.ndarray:
    alpha = 2 / (n + 1)
    out = np.empty(len(values))
    out[0] = values[0]
    for i in range(1, len(values)):
        out[i] = alpha * values[i] + (1 - alpha) * out[i - 1]
    return out


def _rsi(close: np.ndarray, n: int):
    if len(close) <= n:
        return float("nan")
    diff = np.diff(close)
    gain, loss = np.where(diff > 0, diff, 0.0), np.where(diff < 0, -diff, 0.0)
    avg_gain, avg_loss = gain[:n].mean(), loss[:n].mean()
    for g, l in zip(gain[n:], loss[n:]):  # Wilder 평활
        avg_gain = (avg_gain * (n - 1) + g) / n
        avg_loss = (avg_loss * (n - 1) + l) / n
    return 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)


def _macd_parts(close: np.ndarray):
    if len(close) < 35:
        return float("nan"), float("nan")
    line = _ema(close, 12) - _ema(close, 26)
    signal = _ema(line, 9)
    return line[-1], signal[-1]


class Context:
    """한 기준일의 전략 계산에 필요한 자료(가치평가 표 + 가격 이력 + 재무 캐시)."""

    def __init__(self, valuation: pd.DataFrame, as_of: date | None = None, api_key: str = "", annual_year: int | None = None,
                 history_loader=None, shares: dict[str, float] | None = None, tags: dict | None = None,
                 supply: pd.DataFrame | None = None):
        self.as_of = as_of
        self.api_key = api_key
        self.annual_year = annual_year
        self._load_history = history_loader
        self.shares = shares or {}
        self.tags = tags if tags is not None else {}
        self.supply = supply  # 그날의 '수급 전체 분석' 표(수급 조건을 통과한 종목들) — 없으면 수급 이름은 비어 있음
        self.raw = valuation.copy()
        self.raw["종목코드"] = self.raw["종목코드"].astype(str).str.zfill(6)
        self.raw = self.raw.reset_index(drop=True)
        self._hist: dict[str, History | None] = {}
        self._statements: dict[str, pd.DataFrame] = {}
        self._trend: dict[str, tuple] = {}
        self._cv: dict[str, float] = {}
        self.base = self._build_base()
        self.by_code = self.base.drop_duplicates("종목코드").set_index("종목코드", drop=False)

    # ── 가격 이력 ──
    def history(self, code: str) -> History | None:
        if code not in self._hist:
            h = None
            if self._load_history is not None:
                try:
                    h = self._load_history(code, self.as_of)
                except Exception:
                    h = None
            self._hist[code] = h
        return self._hist[code]

    def _supply_scores(self, sup: pd.DataFrame) -> pd.Series:
        """수급가격점수. 옛 결과 파일은 기간 안의 분할을 주가 폭락으로 세어 점수가 부풀어 있으므로, 시작일 종가가
        분할을 반영한 이력과 다른 종목만 같은 식(투입률 × (100 − 변동률)² ÷ 100)으로 다시 센다. sup은 종목코드 색인."""
        score = pd.to_numeric(sup.get("수급가격점수"), errors="coerce").astype(float)
        need = ("투입률(%)", "기준일", "기준일종가(원)", "현재종가(원)")
        if not set(need) <= set(sup):
            return score
        for code, rate, start, old, now in sup[list(need)].itertuples(name=None):
            hist = self.history(code)
            if hist is None:
                continue
            at = np.flatnonzero(hist.dates == pd.Timestamp(str(start)).toordinal())
            if len(at) and old > 0 and abs(hist.close[at[0]] / old - 1) > 0.01:
                change = (now / hist.close[at[0]] - 1) * 100
                score[code] = rate * max(100 - change, 0) ** 2 / 100
        return score

    # ── 재무표(10년) ──
    def statements(self, code: str) -> pd.DataFrame:
        if code not in self._statements:
            table = pd.DataFrame()
            if self.api_key and self.annual_year:
                from smartmoney.diagnose import _ten_years

                basis = self._basis().get(code, "")
                try:
                    table = _ten_years(self.api_key, code, self.annual_year, basis)
                except Exception:
                    table = pd.DataFrame()
            self._statements[code] = table
        return self._statements[code]

    def _basis(self) -> dict[str, str]:
        if "재무제표 기준" in self.raw:
            return dict(zip(self.raw["종목코드"], self.raw["재무제표 기준"].astype(str)))
        return {}

    # ── 기본 표(별명 열 + 계산 열) ──
    def _build_base(self) -> pd.DataFrame:
        raw = self.raw
        out = pd.DataFrame(index=raw.index)
        for alias, (column, _) in COLUMN_FIELDS.items():
            if column not in raw:
                out[alias] = np.nan if alias in NUMERIC_FIELDS else ""
            elif alias in NUMERIC_FIELDS:
                out[alias] = pd.to_numeric(raw[column], errors="coerce")
            else:
                out[alias] = raw[column].fillna("").astype(str)
        codes = out["종목코드"]
        out["업종2"] = out["업종코드"].str[:2]
        close = out["현재가"]
        # 가격 이력에서: 시총·거래대금
        cap, trading = [], []
        stated = [pd.to_numeric(raw[name], errors="coerce") if name in raw else pd.Series(np.nan, index=raw.index)
                  for name in ("PER(배)", "순이익(TTM, 억원)")]
        for code, price, stated_cap in zip(codes, close, stated[0] * stated[1]):
            hist = self.history(code)
            shares = self.shares.get(code)
            if hist is None or not shares or pd.isna(price):
                cap.append(float("nan"))
                trading.append(float("nan"))
                continue
            cap.append(price * shares / 1e8 * past_share_factor(hist.share_factor, price * shares / 1e8, stated_cap))
            tail = hist.close[-20:] * hist.volume[-20:]
            trading.append(tail.mean() / 1e8 if len(tail) else float("nan"))
        out["시총"] = cap
        out["거래대금20"] = trading
        # 장기 체크(10년) 풀이
        text = raw["장기 체크(10년)"].fillna("").astype(str) if "장기 체크(10년)" in raw else pd.Series("", index=raw.index)
        passed = text.str.extract(r"\(([^)]*)\)")[0].fillna("").str.split("·")
        has = lambda name: passed.map(lambda items: name in items)  # noqa: E731
        out["장기통과"] = raw["장기 통과"].astype("boolean").fillna(False).astype(bool) if "장기 통과" in raw else False
        out["금융업"] = text.str.contains("금융업")
        out["영업흑자OK"], out["오너어닝OK"] = has("영업흑자"), has("현금")
        out["ROE통과"], out["저부채통과"], out["마진통과"] = has("ROE"), has("저부채"), has("마진")
        out["선택충족수"] = out["ROE통과"].astype(int) + out["저부채통과"].astype(int) + out["마진통과"].astype(int)
        label = raw["가치 판단"].fillna("").astype(str) if "가치 판단" in raw else pd.Series("", index=raw.index)
        out["주의"] = label.isin(["판단불가", "주의(일회성 의심)", "주의(데이터 확인)"])
        # 감정사(v3)
        from smartmoney import gui_excel as g

        try:
            appraisers = g.v3_appraisers(raw)
            out["현금감정사"], out["이익감정사"] = appraisers["현금 감정사(%)"].values, appraisers["이익 감정사(%)"].values
        except Exception:
            out["현금감정사"], out["이익감정사"] = np.nan, np.nan
        out["저평가여유"] = out[["현금감정사", "이익감정사"]].min(axis=1, skipna=False)
        out["목표주가"] = close * (1 + out["저평가여유"] / 100)
        # 지배주주 몫
        from smartmoney import v4

        rowframe = raw.copy()
        rowframe["시가총액(원)"] = out["시총"] * 1e8
        out["지배주주몫"] = [v4._parent_share(row) for _, row in rowframe.iterrows()]
        # 해외법인·중국기업·태그
        tags = self.tags
        out["해외법인"] = [c.startswith("9") and c not in tags for c in codes]
        out["중국기업"] = [tags.get(c, {}).get("중국기업", "") == "Y" for c in codes]
        out["사업태그"] = [tags[c].get("태그", "") if c in tags else "" for c in codes]
        # 수급(그날 '수급 전체 분석' 표: 외국인·기관 순매수 > 0, 개인 순매도 조건을 통과한 종목)
        out["수급후보"], out["스마트머니우위"], out["투입률"], out["수급가격점수"], out["수급순위"] = False, np.nan, np.nan, np.nan, np.nan
        if self.supply is not None and len(self.supply):
            sup = self.supply.copy()
            sup["종목코드"] = sup["종목코드"].astype(str).str.zfill(6)
            sup = sup.drop_duplicates("종목코드").set_index("종목코드")
            score = self._supply_scores(sup)
            member = out["종목코드"].isin(sup.index)
            out["수급후보"] = member
            out["스마트머니우위"] = out["종목코드"].map(pd.to_numeric(sup.get("스마트머니우위(원)"), errors="coerce") / 1e8)
            out["투입률"] = out["종목코드"].map(pd.to_numeric(sup.get("투입률(%)"), errors="coerce"))
            out["수급가격점수"] = out["종목코드"].map(score)
            big = set(out.loc[out["시총"] >= 1000, "종목코드"])  # 동결 규칙의 수급 상위 N도 시총 하한(1,000억)을 넘는 종목들 사이에서 셈
            out["수급순위"] = out["종목코드"].map(score[score.index.isin(big)].rank(ascending=False, method="first"))
        out["기술업종"] = out["업종2"].isin(TECH_CODES)
        out["정책업종"] = out["업종2"].isin(POLICY_CODES)
        return out


# ───────────────────────── 지연 계산(필요할 때만) ─────────────────────────
def _per_code(ctx: Context, frame: pd.DataFrame, fn) -> pd.Series:
    return pd.Series([fn(code) for code in frame["종목코드"]], index=frame.index, dtype=float)


def _trend(ctx: Context, code: str):
    if code not in ctx._trend:
        from smartmoney import v4

        basis = ctx._basis().get(code, "")
        if ctx.api_key and ctx.annual_year:
            ctx._trend[code] = v4.operating_trend(ctx.api_key, code, ctx.annual_year, basis)
        else:
            ctx._trend[code] = (None, None, None, None)
    return ctx._trend[code]


def _num(x):
    return float("nan") if x is None else float(x)


LAZY_FIELDS = {
    "영업이익최근": lambda ctx, f: _per_code(ctx, f, lambda c: _num(_trend(ctx, c)[0])),
    "영업이익3년전": lambda ctx, f: _per_code(ctx, f, lambda c: _num(_trend(ctx, c)[1])),
    "영업이익3년변화": lambda ctx, f: _per_code(ctx, f, lambda c: _num(_trend(ctx, c)[2])),
    "영업이익직전": lambda ctx, f: _per_code(ctx, f, lambda c: _num(_trend(ctx, c)[3])),
    "영업이익직전변화": lambda ctx, f: _per_code(
        ctx, f, lambda c: (_trend(ctx, c)[0] / _trend(ctx, c)[3] - 1) * 100
        if _trend(ctx, c)[0] is not None and _trend(ctx, c)[3] else float("nan")),
}


def _cv(ctx: Context, code: str) -> float:
    if code not in ctx._cv:
        table = ctx.statements(code)
        ops = pd.to_numeric(table["영업이익(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
        ctx._cv[code] = ops.std() / ops.mean() if len(ops) >= 3 and ops.mean() > 0 else float("nan")
    return ctx._cv[code]


LAZY_FIELDS["영업이익변동계수"] = lambda ctx, f: _per_code(ctx, f, lambda c: _cv(ctx, c))
LAZY_FIELDS["계속줄어듦"] = lambda ctx, f: pd.Series([
    bool(_trend(ctx, c)[2] is not None and _trend(ctx, c)[2] < 0 and _trend(ctx, c)[3] is not None
         and _trend(ctx, c)[0] is not None and _trend(ctx, c)[0] < _trend(ctx, c)[3]) for c in f["종목코드"]], index=f.index)


class Metric(str):
    """재무표 지표의 이름표."""


class Evaluator:
    """식을 ast로 풀어 pandas Series로 계산. frame은 지금 대상인 종목들(거르기 뒤에는 남은 종목만)."""

    BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
           ast.Pow: operator.pow, ast.Mod: operator.mod}
    CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
           ast.Eq: operator.eq, ast.NotEq: operator.ne}

    def __init__(self, ctx: Context, frame: pd.DataFrame, defs: dict[str, str] | None = None, extra: dict | None = None):
        self.ctx, self.frame = ctx, frame
        self.defs = defs or {}
        self.extra = extra or {}      # 매도1 같은 이미 계산한 열
        self._lazy: dict[str, pd.Series] = {}
        self._depth = 0
        self.alive: pd.Series | None = None  # and·or 안에서 아직 결과를 바꿀 수 있는 종목(느린 계산을 줄이려고)
        self.functions = self._functions()

    # ── 공개 ──
    def eval(self, text: str):
        try:
            tree = ast.parse(normalize(text).strip(), mode="eval")
        except SyntaxError as exc:
            raise StrategyError(f"식을 읽지 못했습니다: {text!r} ({exc.msg})") from None
        return self._eval(tree.body)

    # ── 이름 ──
    def _name(self, name: str):
        if name in self.extra:
            return self.extra[name].reindex(self.frame.index)
        if name in self.defs:
            self._depth += 1
            if self._depth > 20:
                raise StrategyError(f"정의가 서로를 부르고 있습니다: {name}")
            try:
                return self.eval(self.defs[name])
            finally:
                self._depth -= 1
        if name in CONSTANTS:
            return CONSTANTS[name]
        if name in STATEMENT_METRICS:
            return Metric(name)
        if name in LAZY_FIELDS:
            if self.alive is None:
                if name not in self._lazy:
                    self._lazy[name] = LAZY_FIELDS[name](self.ctx, self.frame)
                return self._lazy[name]
            sub = self.frame[self.alive.values]
            result = LAZY_FIELDS[name](self.ctx, sub).reindex(self.frame.index)
            return result.fillna(False).astype(bool) if result.dtype == object or name == "계속줄어듦" else result
        if name in self.frame.columns:
            return self.frame[name]
        known = list(self.frame.columns) + list(LAZY_FIELDS) + list(self.defs) + list(STATEMENT_METRICS) + list(CONSTANTS)
        close = difflib.get_close_matches(name, known, n=3)
        raise StrategyError(f"알 수 없는 이름 '{name}'" + (f" — 혹시 {', '.join(close)}?" if close else " (전략 도움말에서 이름을 확인하세요)"))

    # ── 식 풀이 ──
    def _eval(self, node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self._name(node.id)
        if isinstance(node, (ast.Tuple, ast.List)):
            return tuple(self._eval(e) for e in node.elts)
        if isinstance(node, ast.BoolOp):
            is_and, saved = isinstance(node.op, ast.And), self.alive
            result = _bool(self._eval(node.values[0]))
            for v in node.values[1:]:
                if isinstance(result, pd.Series):
                    gate = result if is_and else ~result
                    self.alive = gate if saved is None else (gate & saved)
                value = _bool(self._eval(v))
                result = (result & value) if is_and else (result | value)
            self.alive = saved
            return result
        if isinstance(node, ast.UnaryOp):
            value = self._eval(node.operand)
            if isinstance(node.op, ast.Not):
                return ~_bool(value) if isinstance(value, pd.Series) else (not _bool(value))
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return value
        if isinstance(node, ast.BinOp) and type(node.op) in self.BIN:
            left, right = self._eval(node.left), self._eval(node.right)
            with np.errstate(all="ignore"):
                return self.BIN[type(node.op)](left, right)
        if isinstance(node, ast.IfExp):
            test, a, b = _bool(self._eval(node.test)), self._eval(node.body), self._eval(node.orelse)
            return pd.Series(np.where(test, a, b), index=self.frame.index) if isinstance(test, pd.Series) else (a if test else b)
        if isinstance(node, ast.Compare):
            left, result = self._eval(node.left), None
            for op, comp in zip(node.ops, node.comparators):
                right = self._eval(comp)
                if isinstance(op, (ast.In, ast.NotIn)):
                    items = list(right) if isinstance(right, (tuple, list)) else [right]
                    r = left.isin(items) if isinstance(left, pd.Series) else (left in items)
                    r = ~r if isinstance(op, ast.NotIn) and isinstance(r, pd.Series) else (not r if isinstance(op, ast.NotIn) else r)
                elif type(op) in self.CMP:
                    with np.errstate(all="ignore"):
                        r = self.CMP[type(op)](left, right)
                else:
                    raise StrategyError("지원하지 않는 비교입니다.")
                result = r if result is None else (_bool(result) & _bool(r))
                left = right
            return result
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = self.functions.get(node.func.id)
            if fn is None:
                close = difflib.get_close_matches(node.func.id, list(self.functions), n=3)
                raise StrategyError(f"알 수 없는 함수 '{node.func.id}'" + (f" — 혹시 {', '.join(close)}?" if close else ""))
            args = [self._eval(a) for a in node.args]
            try:
                return fn(*args)
            except TypeError as exc:
                raise StrategyError(f"함수 {node.func.id}의 인자가 맞지 않습니다: {exc}") from None
        raise StrategyError("허용되지 않는 표현입니다(이름·숫자·연산·함수만 쓸 수 있습니다).")

    # ── 함수 ──
    def _each(self, fn) -> pd.Series:
        alive = self.alive.values if self.alive is not None else None
        return pd.Series([fn(code) if alive is None or alive[i] else float("nan") for i, code in enumerate(self.frame["종목코드"])],
                         index=self.frame.index, dtype=float)

    def _tech(self, fn):
        """fn(history, *args) → 숫자. 인자는 상수."""
        def call(*args):
            def run(code):
                h = self.ctx.history(code)
                if h is None or not len(h.close):
                    return float("nan")
                try:
                    return _to_float(fn(h, *args))
                except (ValueError, ZeroDivisionError, IndexError):
                    return float("nan")
            return self._each(run)
        return call

    def _statement(self, fn):
        def call(metric, *args):
            if not isinstance(metric, Metric):
                raise StrategyError("첫 번째 인자는 재무표 지표(영업이익·ROE연 등)여야 합니다.")
            column = STATEMENT_METRICS[str(metric)]

            def run(code):
                table = self.ctx.statements(code)
                if not len(table) or column not in table:
                    return float("nan")
                values = pd.to_numeric(table.sort_values("사업연도")[column], errors="coerce")
                try:
                    return _to_float(fn(values.reset_index(drop=True), *args))
                except (ValueError, ZeroDivisionError, IndexError):
                    return float("nan")
            return self._each(run)
        return call

    def _functions(self) -> dict:
        def last(v, n):
            return v.iloc[-int(n):].dropna()

        tech = {
            "이평": lambda h, n: _ma(h.close, int(n)),
            "이격도": lambda h, n: (h.close[-1] / _ma(h.close, int(n)) - 1) * 100,
            "수익률": lambda h, n: (h.close[-1] / h.close[-int(n) - 1] - 1) * 100 if len(h.close) > int(n) else float("nan"),
            "신고가비율": lambda h, n: (h.close[-1] / h.close[-int(n):].max() - 1) * 100 if len(h.close) >= int(n) else float("nan"),
            "신저가비율": lambda h, n: (h.close[-1] / h.close[-int(n):].min() - 1) * 100 if len(h.close) >= int(n) else float("nan"),
            "변동성": lambda h, n: float(np.std(np.diff(np.log(h.close[-int(n) - 1:]))) * math.sqrt(250) * 100) if len(h.close) > int(n) else float("nan"),
            "RSI": lambda h, n=14: _rsi(h.close, int(n)),
            "MACD": lambda h: _macd_parts(h.close)[0],
            "MACD시그널": lambda h: _macd_parts(h.close)[1],
            "MACD차이": lambda h: _macd_parts(h.close)[0] - _macd_parts(h.close)[1],
            "볼린저위치": lambda h, n=20: ((h.close[-1] - _ma(h.close, int(n))) / (2 * h.close[-int(n):].std()) * 50 + 50) if len(h.close) >= int(n) and h.close[-int(n):].std() > 0 else float("nan"),
            "거래량비": lambda h, a, b: h.volume[-int(a):].mean() / h.volume[-int(b):].mean() if len(h.volume) >= int(b) and h.volume[-int(b):].mean() > 0 else float("nan"),
            "연속상승일": lambda h: _streak(h.close, up=True),
            "연속하락일": lambda h: _streak(h.close, up=False),
            "정배열": lambda h, *ns: float(all(a >= b for a, b in zip([_ma(h.close, int(n)) for n in ns], [_ma(h.close, int(n)) for n in ns][1:])) and not any(math.isnan(_ma(h.close, int(n))) for n in ns)),
            "이평기울기": lambda h, n, k: (_ma(h.close, int(n)) / _ma(h.shifted(int(k)).close, int(n)) - 1) * 100,
            "가격전": lambda h, n: h.close[-int(n) - 1] if len(h.close) > int(n) else float("nan"),
            "골든크로스": lambda h, a, b, n: _cross(h, int(a), int(b), int(n), golden=True),
            "데드크로스": lambda h, a, b, n: _cross(h, int(a), int(b), int(n), golden=False),
        }
        out = {name: self._tech(fn) for name, fn in tech.items()}
        # 불리언을 돌려주는 기술 함수는 참·거짓으로
        for name in ("정배열", "골든크로스", "데드크로스"):
            inner = out[name]
            out[name] = (lambda inner: lambda *a: inner(*a) == 1.0)(inner)
        stmt = {
            "연값": lambda v, k=0: v.iloc[-1 - int(k)],
            "연평균": lambda v, n: last(v, n).mean(),
            "연최소": lambda v, n: last(v, n).min(),
            "연비율": lambda v, x, n: (last(v, n) >= x).mean(),
            "연수": lambda v, x, n: (last(v, n) >= x).sum(),
            "연성장": lambda v, n: (v.iloc[-1] / v.iloc[-1 - int(n)] - 1) * 100 if v.iloc[-1 - int(n)] > 0 else float("nan"),
            "연변동": lambda v, n: last(v, n).std() / last(v, n).mean() if last(v, n).mean() > 0 else float("nan"),
        }
        out.update({name: self._statement(fn) for name, fn in stmt.items()})

        def need_series(x):
            if not isinstance(x, pd.Series):
                raise StrategyError("순위·통계 함수는 숫자 칸에만 쓸 수 있습니다.")
            return pd.to_numeric(x, errors="coerce")

        out.update({
            "순위": lambda x: need_series(x).rank(method="average"),
            "높은순위": lambda x: need_series(x).rank(ascending=False, method="average"),
            "백분위": lambda x: need_series(x).rank(pct=True) * 100,
            "중앙값": lambda x: float(need_series(x).median()),
            "평균": lambda x: float(need_series(x).mean()),
            "최대": lambda x: float(need_series(x).max()),
            "최소": lambda x: float(need_series(x).min()),
            "큰값": lambda a, b: np.fmax(a, b),   # 한쪽 값이 없으면 있는 쪽(옛 v4 _line_price와 같음 — 사는 선이 없어도 매도 가격은 남음)
            "작은값": lambda a, b: np.fmin(a, b),
            "절대값": lambda x: abs(x),
            "로그": lambda x: np.log(x),
            "제곱근": lambda x: np.sqrt(x),
            "비었음": lambda x: x.isna() if isinstance(x, pd.Series) else x is None,
            "값있음": lambda x: x.notna() if isinstance(x, pd.Series) else x is not None,
            "주당가치": self._share_value,
        })
        return out

    def _share_value(self, multiple):
        """10년 평균 오너어닝 × 배수 + 순현금, 지배주주 몫 반영한 주당 값(원). 오너어닝이 0 이하면 없음."""
        f = self.ctx.by_code.reindex(self.frame["종목코드"].values)
        f.index = self.frame.index
        avg, cap, close = f["오너어닝10"], f["시총"] * 1e8, f["현재가"]
        net = f["순현금"].fillna(0.0)
        worth = (avg * multiple + net) * 1e8 * f["지배주주몫"]
        price = close * worth / cap
        return price.where((avg > 0) & (cap > 0) & close.notna())


def _streak(close: np.ndarray, up: bool) -> float:
    n = 0
    for a, b in zip(close[-2::-1], close[:0:-1]):
        if (b > a) if up else (b < a):
            n += 1
        else:
            break
    return float(n)


def _cross(h: History, a: int, b: int, within: int, golden: bool) -> float:
    for back in range(within + 1):
        now, before = h.shifted(back), h.shifted(back + 1)
        x1, y1, x0, y0 = _ma(now.close, a), _ma(now.close, b), _ma(before.close, a), _ma(before.close, b)
        if any(math.isnan(v) for v in (x1, y1, x0, y0)):
            return 0.0
        if (x0 <= y0 and x1 > y1) if golden else (x0 >= y0 and x1 < y1):
            return 1.0
    return 0.0


# ───────────────────────── 전략 ─────────────────────────
@dataclass
class Strategy:
    이름: str
    설명: str = ""
    정의: dict = field(default_factory=dict)
    거르기: str = "참"
    뒤로: str = ""
    순서: list = field(default_factory=list)
    최대: int = 10
    매도: list = field(default_factory=list)
    메모: str = ""
    청산: dict = field(default_factory=dict)   # 시간·손실로 파는 규칙 {보유일, 손절, 추적손절} — strategy_exit.py
    조건: list = field(default_factory=list)   # 조건 선택 화면용(영웅문 조건검색 방식) — 있으면 정의·거르기는 여기서 만들어짐
    화면: dict = field(default_factory=dict)   # 순서·뒤로·매도의 선택지(화면에서 고른 것)

    def to_dict(self) -> dict:
        data = {"이름": self.이름, "설명": self.설명, "정의": self.정의, "거르기": self.거르기, "뒤로": self.뒤로,
                "순서": self.순서, "최대": self.최대, "매도": self.매도, "메모": self.메모}
        if self.청산:
            data["청산"] = self.청산
        if self.조건:
            data["조건"] = self.조건
        if self.화면:
            data["화면"] = self.화면
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Strategy":
        known = {k: data[k] for k in ("이름", "설명", "정의", "거르기", "뒤로", "순서", "최대", "매도", "메모", "청산", "조건", "화면") if k in data}
        if "이름" not in known:
            raise StrategyError("전략에 이름이 없습니다.")
        return cls(**known)


def check(strategy: Strategy, ctx: Context | None = None) -> list[str]:
    """식 문법·이름 검사(자료 없이도 가능). 문제 목록(없으면 빈 목록)."""
    problems = []
    dummy = ctx or _EMPTY_CONTEXT
    ev = Evaluator(dummy, dummy.base.iloc[0:0], strategy.정의)
    texts = [("거르기", strategy.거르기)] + ([("뒤로", strategy.뒤로)] if strategy.뒤로 else []) + \
            [(f"순서{i + 1}", o.get("값", "")) for i, o in enumerate(strategy.순서)] + \
            [(f"정의 {k}", v) for k, v in strategy.정의.items()]
    for i, line in enumerate(strategy.매도):
        texts.append((f"매도{i + 1}", line.get("가격", "")))
        ev.extra[f"매도{i + 1}"] = pd.Series(dtype=float)
    for where, text in texts:
        try:
            ev.eval(text)
        except StrategyError as exc:
            problems.append(f"{where}: {exc}")
        except Exception as exc:  # 빈 표에서의 계산 오류는 무시
            if isinstance(exc, (SyntaxError, NameError)):
                problems.append(f"{where}: {exc}")
    return problems


def run(strategy: Strategy, ctx: Context) -> pd.DataFrame:
    """전략을 돌려 추천 표(순위, 종목, 가격들)를 만든다. 전체 후보 순서표를 돌려주고 위에서 최대 N개가 추천."""
    base = ctx.base
    ev = Evaluator(ctx, base, strategy.정의)
    keep = _bool(ev.eval(strategy.거르기))
    if not isinstance(keep, pd.Series):
        keep = pd.Series(bool(keep), index=base.index)
    frame = base.loc[keep.values].copy()
    if frame.empty:
        return pd.DataFrame()
    ev = Evaluator(ctx, frame, strategy.정의)
    keys, ascending = [], []
    if strategy.뒤로:
        frame["뒤로"] = _bool(ev.eval(strategy.뒤로)).values
        keys.append("뒤로")
        ascending.append(True)
    for i, order in enumerate(strategy.순서):
        value = ev.eval(order["값"])
        column = f"순서{i + 1}"
        frame[column] = value.values if isinstance(value, pd.Series) else value
        keys.append(column)
        ascending.append(order.get("방향", "낮은순") != "높은순")
    if keys:
        frame = frame.sort_values(keys, ascending=ascending, kind="mergesort", na_position="last")
    frame = frame.reset_index(drop=True)
    ev = Evaluator(ctx, frame, strategy.정의)
    for i, line in enumerate(strategy.매도):
        price = ev.eval(line["가격"])
        price = price if isinstance(price, pd.Series) else pd.Series(price, index=frame.index)
        frame[f"매도{i + 1}"] = price.values
        ev.extra[f"매도{i + 1}"] = frame[f"매도{i + 1}"]
        frame[f"매도{i + 1}까지(%)"] = (frame[f"매도{i + 1}"] / frame["현재가"] - 1) * 100
    frame.insert(0, "순위", range(1, len(frame) + 1))
    return frame


def condition_counts(strategy: Strategy, ctx: Context) -> list[tuple[str, str, int]]:
    """조건 선택 방식 전략의 조건별 통과 종목 수 [(기호, 설명, 개수)] — 조건끼리 부딪혀 결과가 거의 없을 때 어디서 막히는지 보려고.
    각 조건을 혼자 돌린 개수이고(not은 뒤집은 개수), 조건 목록이 없는 전략은 빈 목록."""
    if not strategy.조건:
        return []
    from smartmoney import strategy_catalog as catalog

    ev = Evaluator(ctx, ctx.base, {})
    out = []
    for c in strategy.조건:
        try:
            mask = _bool(ev.eval(catalog.expression(c["종류"], c.get("값", {}))))
            if c.get("부정"):
                mask = ~mask
            out.append((c["기호"], catalog.describe(c["종류"], c.get("값", {})), int(mask.sum())))
        except Exception:
            out.append((c["기호"], catalog.describe(c["종류"], c.get("값", {})), -1))
    return out


class _Empty(Context):
    def __init__(self):
        self.as_of, self.api_key, self.annual_year = None, "", None
        self.shares, self.tags, self._hist, self._statements, self._trend, self._cv = {}, {}, {}, {}, {}, {}
        self._load_history = None
        self.raw = pd.DataFrame(columns=["종목코드"])
        cols = list(COLUMN_FIELDS) + ["업종2", "시총", "거래대금20", "장기통과", "금융업", "영업흑자OK", "오너어닝OK", "ROE통과", "저부채통과",
                                       "마진통과", "선택충족수", "주의", "현금감정사", "이익감정사", "저평가여유", "목표주가", "지배주주몫",
                                       "해외법인", "중국기업", "사업태그", "기술업종", "정책업종", "수급후보", "스마트머니우위", "투입률", "수급가격점수", "수급순위"]
        self.supply = None
        self.base = pd.DataFrame({c: pd.Series(dtype=object) for c in cols})
        self.by_code = self.base


_EMPTY_CONTEXT = _Empty()


# ───────────────────────── 저장·관리 ─────────────────────────
def _slug(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', "_", name.strip())
    if not cleaned:
        raise StrategyError("전략 이름이 비어 있습니다.")
    return cleaned


def _path(name: str, folder: Path = STRATEGY_DIR) -> Path:
    return folder / f"{_slug(name)}.json"


def list_strategies(folder: Path = STRATEGY_DIR) -> list[str]:
    if not folder.exists():
        return []
    names = []
    for path in sorted(folder.glob("*.json")):
        try:
            names.append(json.loads(path.read_text(encoding="utf-8"))["이름"])
        except (OSError, ValueError, KeyError):
            continue
    return names


def load(name: str, folder: Path = STRATEGY_DIR) -> Strategy:
    path = _path(name, folder)
    if not path.exists():
        raise StrategyError(f"'{name}' 전략이 없습니다.")
    return Strategy.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save(strategy: Strategy, folder: Path = STRATEGY_DIR, overwrite: bool = True) -> Path:
    try:
        finish(strategy)
    except (ValueError, KeyError) as exc:
        raise StrategyError(f"조건을 식으로 만들지 못했습니다: {exc}") from None
    problems = check(strategy)
    if problems:
        raise StrategyError("식에 문제가 있습니다:\n" + "\n".join(problems))
    folder.mkdir(parents=True, exist_ok=True)
    path = _path(strategy.이름, folder)
    if path.exists() and not overwrite:
        raise StrategyError(f"'{strategy.이름}' 전략이 이미 있습니다.")
    path.write_text(json.dumps(strategy.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    write_catalog(folder)
    return path


def create(name: str, base: str | None = None, folder: Path = STRATEGY_DIR) -> Strategy:
    """새 전략(base가 있으면 그 전략을 복사해서)을 만든다."""
    if _path(name, folder).exists():
        raise StrategyError(f"'{name}' 전략이 이미 있습니다.")
    strategy = load(base, folder) if base else Strategy(이름=name)
    strategy = Strategy.from_dict({**strategy.to_dict(), "이름": name})
    save(strategy, folder, overwrite=False)
    return strategy


def rename(old: str, new: str, folder: Path = STRATEGY_DIR) -> None:
    if old in PROTECTED:
        raise StrategyError(f"'{old}'은(는) 기본 전략이라 이름을 바꿀 수 없습니다(복사해서 쓰세요).")
    if _path(new, folder).exists():
        raise StrategyError(f"'{new}' 전략이 이미 있습니다.")
    strategy = load(old, folder)
    before = active_list()
    strategy.이름 = new
    save(strategy, folder, overwrite=False)
    _path(old, folder).unlink()
    if old in before:
        _write_active([new if n == old else n for n in before])
    write_catalog(folder)


def delete(name: str, folder: Path = STRATEGY_DIR) -> Path:
    """삭제 = 휴지통 폴더(전략/삭제된 전략)로 옮김(되돌릴 수 있음)."""
    if name in PROTECTED:
        raise StrategyError(f"'{name}'은(는) 기본 전략이라 지울 수 없습니다.")
    source = _path(name, folder)
    if not source.exists():
        raise StrategyError(f"'{name}' 전략이 없습니다.")
    trash = folder / "삭제된 전략"
    trash.mkdir(parents=True, exist_ok=True)
    target = trash / source.name
    if target.exists():
        target = trash / f"{source.stem}_{date.today():%Y%m%d}{source.suffix}"
    shutil.move(str(source), str(target))
    write_catalog(folder)
    return target


def default_strategies() -> list["Strategy"]:
    """기본 전략들(v9·v7·v5·v4·v3·D·A·차트 시험 4개) — 원본은 make_strategies.py."""
    from smartmoney.make_strategies import SPECS

    return [Strategy.from_dict(spec.to_dict()) for spec in SPECS]


def restore_defaults(folder: Path = STRATEGY_DIR) -> tuple[list[str], list[str]]:
    """빠진 기본 전략을 저장된 목록에 다시 넣는다. 이미 있는 전략(고쳤거나 같은 이름으로 따로 만든 것 포함)은 건드리지 않는다.
    (새로 넣은 이름들, 이미 있어서 그대로 둔 이름들)."""
    added, kept = [], []
    existing = set(list_strategies(folder))
    for spec in default_strategies():
        if spec.이름 in existing:
            kept.append(spec.이름)
        else:
            save(spec, folder, overwrite=False)
            added.append(spec.이름)
    return added, kept


def describe(strategy: Strategy) -> str:
    lines = [f"## {strategy.이름}", ""]
    if strategy.설명:
        lines += [strategy.설명, ""]
    if strategy.조건:
        from smartmoney import strategy_catalog as catalog

        lines.append("조건(영웅문 조건검색 방식):")
        lines += [f"- {x}" for x in catalog.describe_strategy_conditions(strategy.조건)]
    elif strategy.정의:
        lines.append("정의:")
        lines += [f"- {k} = {v}" for k, v in strategy.정의.items()]
    if not strategy.조건:
        lines += [f"- 거르기: {strategy.거르기}"]
    if strategy.뒤로:
        lines.append(f"- 뒤로 보냄: {strategy.뒤로}")
    for i, o in enumerate(strategy.순서, 1):
        lines.append(f"- 순서 {i}: {o.get('값')} ({o.get('방향', '낮은순')})")
    lines.append(f"- 최대 {strategy.최대}개")
    if strategy.청산:
        lines.append("- 청산: " + ", ".join(f"{k} {v}{'일' if k == '보유일' else '%'}" for k, v in strategy.청산.items()))
    for i, m in enumerate(strategy.매도, 1):
        lines.append(f"- 매도{i} {m.get('이름', '')}: {m.get('가격')} (비중 {m.get('비중', '')}%)")
    if strategy.메모:
        lines += ["", f"메모: {strategy.메모}"]
    return "\n".join(lines)


def write_catalog(folder: Path = STRATEGY_DIR) -> Path:
    """전략/전략목록.md — 모든 전략을 사람이 읽는 글로 적은 파일(자동 갱신)."""
    parts = ["# 전략 목록 (자동으로 만들어지는 파일 — 고치지 마세요)", "", "식에 쓸 수 있는 이름·함수는 전략/도움말.txt 참고.", ""]
    for name in list_strategies(folder):
        parts += [describe(load(name, folder)), ""]
    path = folder / "전략목록.md"
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts), encoding="utf-8")
    (folder / "도움말.txt").write_text(FIELD_HELP + "\n", encoding="utf-8")
    return path


# ───────────────────────── 자료 연결(가격 이력·주식 수·재무) ─────────────────────────
_RAW_HISTORY: dict[str, tuple | None] = {}


def history_loader():
    """종목코드, 기준일 → History. 기준일 이후 액면분할·병합은 주식수 비율로 알려 줌(비율을 모르면 None).
    내려받은 이력은 프로세스 안에서 한 번만 풀어 두고 기준일마다 잘라 씀(여러 기준일을 이어 돌릴 때 빠르게)."""
    from smartmoney.analysis import price

    def raw(code: str):
        if code not in _RAW_HISTORY:
            data = price._get_json(f"{price.BASE_URL}/s/{code}_history.json")
            columns, rows = data.get("columns", []), data.get("rows", [])
            if not rows or "date" not in columns or "close" not in columns:
                _RAW_HISTORY[code] = None
            else:
                di, ci = columns.index("date"), columns.index("close")
                vi = columns.index("volume") if "volume" in columns else None
                rows = sorted(rows, key=lambda r: price._parse_day(r[di]))
                days = np.array([price._parse_day(r[di]).toordinal() for r in rows])
                close = np.array([float(r[ci]) for r in rows])
                volume = np.array([float(r[vi] or 0) if vi is not None else 0.0 for r in rows])
                _RAW_HISTORY[code] = (days, close, volume, price.break_days(data))
        return _RAW_HISTORY[code]

    def load_one(code: str, as_of: date | None):
        item = raw(code)
        if item is None:
            return None
        days, close, volume, breaks = item
        factor = 1.0
        if as_of is not None:
            factor = price.share_factor(breaks, as_of)
            if factor is None:
                return None
            end = int(np.searchsorted(days, as_of.toordinal(), side="right"))
            days, close, volume = days[:end], close[:end], volume[:end]
        if not len(days):
            return None
        # 이력은 수정되지 않은 종가라, 분할 전 가격을 기준일 주식으로 맞춰야 이동평균·등락률이 맞다
        close, volume = price.adjust_splits(days, close, volume, breaks)
        return History(days, close, volume, factor)
    return load_one


def listed_shares() -> dict[str, float]:
    """종목코드 → 상장주식수(오늘 기준 — 앱도 과거 시총을 '그날 종가 × 오늘 주식수'로 계산)."""
    from smartmoney import gui_excel as g

    quotes = g._get_json(f"{g.PRICE_URL}/quotes.json")
    rows = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    return {str(r.get("종목코드")).zfill(6): float(r.get("lstgStCnt") or 0) for r in rows if r.get("종목코드")}


def read_result(path) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """추천 결과 엑셀에서 (가치평가 전체, 수급 전체 분석) — 수급 시트가 없으면 None. 가치평가 시트를 못 열면 ValueError·OSError."""
    valuation = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
    try:
        supply = pd.read_excel(path, sheet_name="수급 전체 분석", header=0, dtype={"종목코드": str})
    except (ValueError, OSError):
        supply = None
    return valuation, supply


def make_context(valuation: pd.DataFrame, as_of: date | None = None, with_statements: bool = True,
                 supply: pd.DataFrame | None = None) -> Context:
    """가치평가 전체 표(그날의 종목별 재무 계산)로 그날의 계산 환경을 만든다."""
    from smartmoney import gui_excel as g
    from smartmoney import v4
    from smartmoney.analysis.opendart import REPORT_CODES, load_api_key
    from datetime import datetime

    api_key, annual_year = "", None
    if with_statements:
        api_key = load_api_key(g.DART_KEY_PATH)
        when = datetime.combine(as_of, datetime.min.time()) if as_of else datetime.now()
        year, report = g.latest_report_default(when)
        annual_year = year if REPORT_CODES[report] == "11011" else year - 1
    return Context(valuation, as_of, api_key, annual_year, history_loader(), listed_shares(), v4.load_tags(), supply)


# ───────────────────────── 편집 창용: 칸 ↔ 글 ─────────────────────────
def defs_to_text(defs: dict) -> str:
    return "\n".join(f"{k} = {v}" for k, v in defs.items())


def defs_from_text(text: str) -> dict:
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if "=" not in line:
            raise StrategyError(f"정의 {n}번째 줄: '이름 = 식' 모양이어야 합니다.")
        name, expr = line.split("=", 1)
        name = name.strip()
        if not name.isidentifier():
            raise StrategyError(f"정의 {n}번째 줄: 이름 '{name}'은(는) 글자·숫자·밑줄만 쓸 수 있고 숫자로 시작할 수 없습니다.")
        out[name] = expr.strip()
    return out


def order_to_text(order: list) -> str:
    return "\n".join(f"{o.get('방향', '낮은순')} | {o.get('값', '')}" for o in order)


def order_from_text(text: str) -> list:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        direction, sep, expr = line.partition("|")
        if not sep or direction.strip() not in ("낮은순", "높은순"):
            raise StrategyError(f"순서 {n}번째 줄: '낮은순 | 식' 또는 '높은순 | 식' 모양이어야 합니다.")
        out.append({"값": expr.strip(), "방향": direction.strip()})
    return out


def sells_to_text(sells: list) -> str:
    return "\n".join(f"{m.get('이름', '')} | {m.get('비중', '')} | {m.get('가격', '')}" for m in sells)


def sells_from_text(text: str) -> list:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|", 2)]
        if len(parts) != 3:
            raise StrategyError(f"매도 {n}번째 줄: '이름 | 비중(%) | 가격 식' 모양이어야 합니다.")
        try:
            share = float(parts[1])
        except ValueError:
            raise StrategyError(f"매도 {n}번째 줄: 비중은 숫자(%)여야 합니다.") from None
        out.append({"이름": parts[0], "비중": int(share) if share == int(share) else share, "가격": parts[2]})
    if out and abs(sum(float(m["비중"]) for m in out) - 100) > 1e-6:
        raise StrategyError("매도 비중의 합이 100%가 아닙니다.")
    return out


def finish(strategy: Strategy) -> Strategy:
    """조건·화면 선택에서 정의·거르기·뒤로·순서·매도 칸을 만든다(조건이 있는 전략만). 없으면 그대로."""
    from smartmoney import strategy_catalog as catalog

    if strategy.조건:
        strategy.정의, strategy.거르기 = catalog.compile_conditions(strategy.조건)
    if strategy.화면:
        compiled = catalog.compile_screen(strategy.화면)
        strategy.순서, strategy.뒤로, strategy.매도 = compiled["순서"], compiled["뒤로"], compiled["매도"]
        strategy.청산 = compiled.get("청산", {})
    return strategy

# ───────────────────────── 활성화(액티브)된 전략: 메인 창 드롭다운(2026-10-04) ─────────────────────────
ACTIVE_FILE = Path("설정") / "활성전략.json"
OLD_ACTIVE_FILE = Path("설정") / "커스텀전략.txt"  # 옛 방식(전략 하나) — 처음 한 번만 옮겨 읽음
DEFAULT_NAME = "v9 가치"  # 항상 활성화(맨 위, 내릴 수 없음) — 전략 파일 이름


def active_list() -> list[str]:
    """활성화된 전략들(저장된 것 중 아직 있는 것만, 활성화한 순서, v9 가치는 항상 맨 위라 넣지 않음). 개수 제한 없음."""
    names: list = []
    try:
        names = json.loads(ACTIVE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        try:  # 옛 파일에 이름 하나가 있었으면 이어받음
            old = OLD_ACTIVE_FILE.read_text(encoding="utf-8").strip()
            names = [old] if old else []
        except OSError:
            names = []
    existing = set(list_strategies())
    out: list[str] = []
    for n in names:
        if isinstance(n, str) and n in existing and n != DEFAULT_NAME and n not in out:
            out.append(n)
    return out


def _write_active(names: list[str]) -> None:
    ACTIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACTIVE_FILE.write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")


def activate(name: str) -> bool:
    """저장된 전략을 활성화한다(드롭다운에 올림). 새로 올렸으면 True, 이미 있었으면 False."""
    if name == DEFAULT_NAME:
        raise StrategyError(f"'{name}'은(는) 기본 전략이라 항상 활성화돼 있습니다.")
    if name not in list_strategies():
        raise StrategyError(f"'{name}' 전략이 없습니다.")
    names = active_list()
    if name in names:
        return False
    _write_active(names + [name])
    return True


def deactivate(name: str) -> None:
    """활성화된 전략을 내린다(전략은 저장된 목록에 그대로). 기본 v9는 내릴 수 없다."""
    if name == DEFAULT_NAME:
        raise StrategyError(f"'{name}'은(는) 기본 전략이라 내릴 수 없습니다.")
    _write_active([n for n in active_list() if n != name])
