"""Offline GUI for combining the four user-downloaded KRX spreadsheets."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import os
import queue
import re
import shutil
import sys
import threading
import tkinter as tk
import unicodedata
from tkinter import messagebox, ttk

from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from smartmoney.analysis import kis, nh, kiwoom
from smartmoney import strategy_record
from smartmoney.analysis.price import BASE_URL as PRICE_URL, _get_json, _subtract_months, analyze_prices, change_column, period_label
from smartmoney.analysis.tracking import (
    GROUP_CUSTOM, GROUP_DX, GROUP_FIXED, GROUP_FIXED_ALL, GROUP_FIXED_V2, GROUP_MAIN, GROUP_PICKS, GROUP_ROE, GROUP_V4, GROUP_V5, GROUP_V7, GROUP_V9,
    GROUP_SUPPLY_ONLY, record_picks, track_performance,
)
from smartmoney.analysis.valuation import DISCOUNT_RATE, cyclical_industry
from smartmoney.analysis.opendart import (
    CORP_CODE_PATH,
    STATEMENT_CACHE,
    REPORT_CODES,
    fetch_per_batch,
    load_api_key,
    save_api_key,
)


# The KRX 기관 file is 기관합계, which already includes 연기금 (user confirmed 2026-09-25), so no
# separate 연기금 file is read.
CATEGORIES = ("외국인", "기관", "개인")
# KRX files carry no dates and the user renames every download to the same three names, so each
# run files its inputs away as krx_data/{시작일~기준일}/ (made automatically; 2026-09-25 user request).
KRX_DATA = "krx_data"


def parse_day(text: str):
    """20260825, 2026-08-25 and 2026.08.25 all work: only the digits count. None if not a day."""
    digits = re.sub(r"\D", "", text)
    if len(digits) != 8:  # strptime would read 2026910 as some date; demand all eight digits
        return None
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


def _file_digest(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def archive_krx_inputs(files: dict[str, Path], start, end, root: Path) -> Path:
    """Copy the three inputs to krx_data/{start~end}/ unless that exact data is already there."""
    base = data_dir() / KRX_DATA
    name = f"{start:%Y%m%d}~{end:%Y%m%d}"
    target = base / name
    if target.exists():
        stored = {category: target / f"{category}.xlsx" for category in files}
        if all(p.exists() and _file_digest(p) == _file_digest(files[c]) for c, p in stored.items()):
            return target
        # Same period downloaded again with different contents: keep both rather than overwrite.
        target = base / f"{name}_{datetime.now():%Y%m%d_%H%M%S}"
    target.mkdir(parents=True, exist_ok=True)
    for category, path in files.items():
        shutil.copy2(path, target / f"{category}.xlsx")
    return target


def stale_input_warning(files: dict[str, Path], start, end, root: Path) -> str:
    """Name an archived folder of another period holding these same files (a forgotten download)."""
    base = data_dir() / KRX_DATA
    if not base.is_dir():
        return ""
    try:
        digests = {category: _file_digest(path) for category, path in files.items()}
    except OSError:
        return ""
    this_period = f"{start:%Y%m%d}~{end:%Y%m%d}"
    for folder in sorted(base.iterdir()):
        if not folder.is_dir() or folder.name.startswith(this_period):
            continue
        for category, digest in digests.items():
            stored = folder / f"{category}.xlsx"
            if stored.exists() and _file_digest(stored) == digest:
                return f"{category} 파일이 이미 보관된 다른 기간({folder.name})의 파일과 똑같습니다."
    return ""


def find_krx_folder(end) -> Path | None:
    """The newest archived input folder whose period ends on this 기준일."""
    base = data_dir() / KRX_DATA
    if not base.is_dir():
        return None
    matches = sorted(p for p in base.iterdir() if p.is_dir() and p.name[9:17] == f"{end:%Y%m%d}")
    return matches[-1] if matches else None


def folder_months(folder: Path) -> int | None:
    """The price period a krx_data folder was stored for, read back from its 시작일~기준일 name."""
    try:
        start = datetime.strptime(folder.name[:8], "%Y%m%d").date()
        end = datetime.strptime(folder.name[9:17], "%Y%m%d").date()
    except ValueError:
        return None
    return next((m for m in range(1, 13) if _subtract_months(end, m) == start), None)


def folder_start(folder: Path):
    try:
        return datetime.strptime(folder.name[:8], "%Y%m%d").date()
    except ValueError:
        return None


# Micro caps reach a high 투입률 on small amounts and are hard to trade; the user set the floor at
# 1,000억 (2026-09-25). Every stock above the floor that passes the supply filter is evaluated
# (the old top-80 cut from the original EXE was dropped the same day at the user's request).
MIN_MARKET_CAP = 1_000 * 1e8
# The main pick list since 2026-09-25 (user decision): of the ROE_POOL strongest supply scores, the
# ROE_PICKS with the highest ROE. In replays over nine 기준일 (rule_compare.py) it beat the Buffett-gate
# list against the market in both rising and falling markets; that list stays as a reference sheet.
ROE_POOL = 30
ROE_PICKS = 10
NEAR_FLOOR = -20.0  # %, 근접 후보: long-hold check passed, the weaker appraiser between this and 0
# Five appraisers, averaged (a missing one is skipped): three cash-flow views plus two asset views
# (user decision 2026-09-25). The asset views use the 5-year average ROE so a boom year cannot lift them.
GRAHAM_MULTIPLE = 22.5  # PER 15 × PBR 1.5 (reference column only)
# 이익 감정사: excess return (ROE − discount rate) keeps this share each year. Chosen on 2026-09-25
# from the common 1 / 0.9 / 0.8 scenarios after seeing 0.8 and 0.9 on 월덱스; frozen from then on.
RIM_PERSISTENCE = 0.9
DX_PER_MARKET = 5  # D-X reference list: best ROE per market (코스피 5 + 코스닥 5)
IT_CYCLICAL = ("261", "262", "282", "2927")  # 반도체·전자부품·2차전지·반도체 장비, added 2026-09-25
PRICE_PENALTIES = ("제곱", "선형", "없음")
VALUE_MODES = ("모두", "하나", "끔")
SORT_CHOICES = ("ROE", "수급 순")


@dataclass(frozen=True)
class RuleParams:
    """The main list's rules. The defaults are the rules frozen on 2026-09-25; the window lets the
    user change them (2026-09-26), and a run with other values is kept apart from the frozen record."""

    foreign_buy: bool = True
    institution_buy: bool = True
    individual_sell: bool = True
    min_market_cap: float = 1_000.0  # 억 원
    pool: int = 30
    price_penalty: str = "제곱"
    require_profit: bool = True
    require_owner_earnings: bool = True
    exclude_cyclical: bool = True
    exclude_it_cyclical: bool = True
    min_optional: int = 2
    exclude_warnings: bool = True
    exclude_op_decline: bool = True
    value_mode: str = "모두"
    margin: float = 0.0
    rim_persistence: float = 0.9
    max_picks: int = 10
    near_floor: float = -20.0
    sort_by: str = "ROE"
    supply_months: int = 3

    def changes(self) -> list[str]:
        """Plain-language list of every value that differs from the frozen rules."""
        return [
            f"{PARAM_LABELS[f.name]}: {_show(getattr(FROZEN_RULES, f.name))} → {_show(getattr(self, f.name))}"
            for f in fields(self) if getattr(self, f.name) != getattr(FROZEN_RULES, f.name)
        ]

    def listing(self) -> list[tuple[str, str]]:
        return [(PARAM_LABELS[f.name], _show(getattr(self, f.name))) for f in fields(self)]


PARAM_LABELS = {
    "foreign_buy": "외국인 순매수 > 0",
    "institution_buy": "기관합계 순매수 > 0",
    "individual_sell": "개인 순매도(순매수 < 0)",
    "min_market_cap": "시가총액 하한(억 원)",
    "pool": "수급 상위 몇 개에서 고를지",
    "price_penalty": "주가 상승 감점 방식",
    "require_profit": "5년 연속 흑자",
    "require_owner_earnings": "오너어닝 5년 중 4년 플러스",
    "exclude_cyclical": "경기민감 업종 제외(조선·철강·건설 등)",
    "exclude_it_cyclical": "반도체·전자부품·2차전지·장비 제외",
    "min_optional": "선택 조건(ROE·저부채·이익률) 최소 개수",
    "exclude_warnings": "재무 주의 신호 있으면 탈락",
    "exclude_op_decline": "최근 2년 영업이익 연속 감소면 탈락",
    "value_mode": "저평가 판정(두 감정사 모두 / 하나만 / 끔)",
    "margin": "저평가 여유 기준(%, 이보다 커야 삼)",
    "rim_persistence": "이익 감정사 감쇠(0~1)",
    "max_picks": "최대 추천 수",
    "near_floor": "근접 후보·재판단 하한(%)",
    "sort_by": "최종 정렬(ROE / 수급 순)",
    "supply_months": "스마트머니 수급 기간(개월)",
}


def _show(value) -> str:
    if isinstance(value, bool):
        return "켬" if value else "끔"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


FROZEN_RULES = RuleParams()


def long_hold_mask(frame: pd.DataFrame, rules: RuleParams) -> pd.Series:
    """장기보유 조건, judged again from the saved check results so switches work without refetching.

    With the frozen rules it matches the gate written when the statements were fetched
    (가치점수 근거 starting with "버핏 상승여력").
    """
    check = frame["버핏 체크"].fillna("").astype(str)
    passed = check.str.extract(r"\(([^)]*)\)")[0].fillna("")
    has = lambda name: passed.str.split("·").map(lambda items: name in items)  # noqa: E731
    label = frame["가치 판단"].fillna("").astype(str)
    owner = pd.to_numeric(frame["오너어닝(5년 평균, 억원)"], errors="coerce")
    code = frame["업종코드"].fillna("").astype(str)
    it_cycle = code.str.startswith(IT_CYCLICAL)
    base_cycle = code.map(lambda c: cyclical_industry(c) is not None) & ~it_cycle
    optional = has("ROE").astype(int) + has("저부채").astype(int) + has("마진").astype(int)
    judged = (
        rules.require_profit or rules.require_owner_earnings or rules.exclude_cyclical or rules.exclude_it_cyclical
        or rules.min_optional > 0 or rules.exclude_warnings or rules.exclude_op_decline or rules.value_mode != "끔"
    )
    if judged:
        ok = check.str.contains("/6") & (label != "판단불가") & frame["상승여력(%)"].notna()
    else:
        ok = pd.Series(True, index=frame.index)
    if rules.require_profit:
        ok &= has("흑자")
    if rules.require_owner_earnings:
        ok &= has("현금") & (owner > 0)
    if rules.exclude_cyclical:
        ok &= ~base_cycle
    if rules.exclude_it_cyclical:
        ok &= ~it_cycle
    ok &= optional >= rules.min_optional
    if rules.exclude_warnings:
        ok &= ~label.isin(["주의(일회성 의심)", "주의(데이터 확인)"])
    if rules.exclude_op_decline:
        ok &= ~check.str.contains("영업이익 연속 감소")
    return ok.fillna(False)


# 혼돈·고정·촉매 (user reframing 2026-09-26): the fixed point is the business and its price —
# the frozen long-hold check and both frozen appraisers positive — and is required. Supply is no
# longer a fixed point but one catalyst among several that may speed the move up; a catalyst only
# adds points among the stocks that already passed, it can never let a stock in.
FIXED_SHEET = "고정+촉매 추천"
# Weights (user decisions 2026-09-26, from the 22-day replay judged by reaching the fair value within
# 6 months, same stock and same distance to it): supply was the one catalyst that clearly sped the move
# up (+10%p), so 수급 counts 2 and 수급 상위 5 (more than all the rest together); the chart ones only
# leaned positive and 실적 개선 did nothing, so it was dropped. To be judged on later 기준일 only.
CATALYST_WEIGHTS = {"수급": 2, "수급 상위": 5}  # frozen 2026-09-26 with the list (rule v2) — do not tune
CATALYSTS = {
    # name: (group shown to the user, what it means)
    "수급": ("노력", "외국인·기관합계 순매수 > 0, 개인 순매도 (큰돈이 사는 중)"),
    "수급 상위": ("노력", f"수급가격점수 상위 {ROE_POOL} (큰돈 유입이 시총 대비 크고 주가는 덜 오름)"),
    "완전 정배열": ("상황", "10일선 ≥ 20일선 ≥ 60일선 ≥ 120일선 (짧은 흐름부터 긴 흐름까지 모두 위쪽)"),
}


def catalyst_column(name: str) -> str:
    return f"{name}({CATALYST_WEIGHTS.get(name, 1)}점)"


def frozen_appraisers(frame: pd.DataFrame) -> pd.DataFrame:
    """The two frozen appraisers (%) — cash and earnings — as in the main list under the frozen rules."""
    pbr = pd.to_numeric(frame["PBR(배)"], errors="coerce").where(lambda value: value > 0)
    roe5 = pd.to_numeric(frame["5년 평균 ROE(%)"], errors="coerce")
    net_cash = (frame["순현금 반영 상승여력(%)"] - frame["상승여력(%)"]).fillna(0)
    cash = frame["보수적 상승여력(%)"] + net_cash
    rate, keep = DISCOUNT_RATE / 100, FROZEN_RULES.rim_persistence
    earnings = ((1 + (roe5 / 100 - rate) * keep / (1 + rate - keep)) / pbr - 1) * 100
    return pd.DataFrame({"현금 감정사(%)": cash, "이익 감정사(%)": earnings}, index=frame.index)


def frozen_value_margin(frame: pd.DataFrame) -> pd.Series:
    """The weaker of the two frozen appraisers (%), the same numbers as 저평가 여유 under the frozen rules."""
    return frozen_appraisers(frame).min(axis=1, skipna=False)


def v3_appraisers(frame: pd.DataFrame) -> pd.DataFrame:
    """Rule v3's two appraisers (%): each on the worse of the latest year and the ten-year average."""
    pbr = pd.to_numeric(frame["PBR(배)"], errors="coerce").where(lambda value: value > 0)
    roe = pd.concat([
        pd.to_numeric(frame["최근 ROE(연간, %)"], errors="coerce"),
        pd.to_numeric(frame["10년 평균 ROE(%)"], errors="coerce"),
    ], axis=1).min(axis=1, skipna=False)
    rate, keep = DISCOUNT_RATE / 100, FROZEN_RULES.rim_persistence
    earnings = ((1 + (roe / 100 - rate) * keep / (1 + rate - keep)) / pbr - 1) * 100
    cash = pd.to_numeric(frame["현금 감정사 v3(%)"], errors="coerce")
    return pd.DataFrame({"현금 감정사(%)": cash, "이익 감정사(%)": earnings}, index=frame.index)


# A stock that trades less than this a day cannot be bought or sold near its price (rule v3,
# user decision 2026-09-26 — a tradability floor, not a catalyst).
MIN_TRADING_VALUE = 5e8  # 원, 20-day average daily trading value
RULE_VERSION = "v3"  # the main list's rules, frozen 2026-09-26 (v2 is kept as a comparison group)


def fixed_catalyst_frame(
    universe: pd.DataFrame, valuation: pd.DataFrame, supply_top: set[str], version: str = RULE_VERSION,
) -> pd.DataFrame:
    """Every stock above the cap floor that passes the fixed point, with the catalysts attached to it.

    universe: price analysis of every stock in the KRX files (supply condition or not) with a
    `수급 조건` column; supply_top: codes of the frozen rules' top supply pool.
    v3: the ten-year long-hold check (no industry excluded, no operating loss in ten years) and
    appraisers on the worse of the latest year and the long average; v2: the five-year frozen check.
    """
    wide = universe.loc[universe["시가총액(원)"] >= MIN_MARKET_CAP]
    frame = wide.drop(columns=[c for c in VALUE_COLUMNS if c in wide]).merge(
        valuation[["종목코드", *VALUE_COLUMNS, "업종코드"]], on="종목코드", how="inner"
    )
    if version == "v2":
        fixed = long_hold_mask(frame, FROZEN_RULES)
        frame = frame.join(frozen_appraisers(frame))
    else:
        label = frame["가치 판단"].fillna("").astype(str)
        fixed = (
            frame["장기 통과"].astype("boolean").fillna(False).astype(bool)
            & ~label.isin(["판단불가", "주의(일회성 의심)", "주의(데이터 확인)"])
            & (pd.to_numeric(frame["20일 평균 거래대금(원)"], errors="coerce") >= MIN_TRADING_VALUE)
        )
        frame = frame.join(v3_appraisers(frame))
    frame["저평가 여유(%)"] = frame[["현금 감정사(%)", "이익 감정사(%)"]].min(axis=1, skipna=False)
    # How cheap, in won: the price both appraisers agree on (the weaker one) is the target.
    close = frame["현재종가(원)"]
    frame["목표주가(원)"] = close * (1 + frame["저평가 여유(%)"] / 100)
    frame["현금 적정주가(원)"] = close * (1 + frame["현금 감정사(%)"] / 100)
    frame["이익 적정주가(원)"] = close * (1 + frame["이익 감정사(%)"] / 100)
    frame = frame.loc[fixed & (frame["저평가 여유(%)"] > 0)].copy()
    flags = {
        "수급": frame["수급 조건"].astype("boolean").fillna(False).astype(bool),
        "수급 상위": frame["종목코드"].isin(supply_top),
        "완전 정배열": frame["완전 정배열(10·20·60·120)"].astype("boolean").fillna(False).astype(bool),
    }
    # Each catalyst's points in its own column beside the total, so the score reads at a glance.
    for name, flag in flags.items():
        frame[catalyst_column(name)] = flag.astype(int) * CATALYST_WEIGHTS.get(name, 1)
    frame["촉매 점수"] = sum(frame[catalyst_column(name)] for name in flags)
    frame["붙은 촉매"] = [
        ", ".join(name for name in CATALYSTS if row[catalyst_column(name)]) or "없음"
        for _, row in frame.iterrows()
    ]
    # More catalysts first; among equals the better business (ROE), as in the frozen list.
    frame = frame.sort_values(["촉매 점수", "ROE(%)"], ascending=[False, False])
    frame.insert(0, "순위", range(1, len(frame) + 1))
    return frame


# Price errors that are part of the method, not missing data: a split after a past 기준일, or a
# stock no longer listed (delisted or renamed) — see 과거 시가총액 in 조회 기준.
EXPECTED_PRICE_ERRORS = ("액면분할", "시가총액 데이터에서 종목을 찾을 수 없습니다")
PREFERRED_SHARE = r"우[A-C]?$|\(\d우\)|우선주"
DART_ERROR_LIMIT = 0.10  # share of requested companies whose statements failed before we warn


def missing_data_warnings(
    scores: pd.DataFrame, valuation: pd.DataFrame | None, errors: list[dict], requested: int,
    rules: RuleParams = FROZEN_RULES,
) -> list[str]:
    """Plain-language warnings when data the picks depend on did not arrive (user request 2026-09-26).

    The top supply pool matters most — a stock missing there silently drops out of the picks —
    then an unusually high OpenDART failure rate, then price lookups that failed for no known reason.
    """
    warnings: list[str] = []
    pool = eligible_scores(scores, rules).sort_values("수급가격점수", ascending=False).head(rules.pool)
    if valuation is not None:
        usable = valuation.loc[
            valuation["재무제표 기준"].fillna("").ne("") & valuation["ROE(%)"].notna(), "종목코드"
        ].astype(str).str.zfill(6)
        lacking = pool.loc[~pool["종목코드"].astype(str).str.zfill(6).isin(set(usable)), "종목명"].astype(str)
        preferred = lacking[lacking.str.contains(PREFERRED_SHARE, regex=True)]
        real = lacking[~lacking.index.isin(preferred.index)]
        if len(real):
            warnings.append(
                f"수급 상위 {rules.pool}개 중 {len(real)}개 종목의 재무를 가져오지 못해 추천 판단에서 빠졌습니다: "
                + ", ".join(real) + " — '조회 오류' 시트에서 이유를 확인하세요"
            )
    dart = [e for e in errors if e.get("분류") == "OpenDART"]
    if requested and len(dart) / requested > DART_ERROR_LIMIT:
        kinds = pd.Series([str(e.get("오류", ""))[:30] for e in dart]).value_counts().head(3)
        warnings.append(
            f"OpenDART 재무 조회 실패가 {len(dart)}/{requested}개({len(dart) / requested:.0%})로 평소보다 많습니다. "
            "주요 원인: " + "; ".join(f"{k}({v}건)" for k, v in kinds.items())
        )
    odd = [e for e in errors if e.get("분류") == "가격" and not any(k in str(e.get("오류", "")) for k in EXPECTED_PRICE_ERRORS)]
    if odd:
        names = ", ".join(str(e.get("종목명", "")) for e in odd[:10]) + (" 등" if len(odd) > 10 else "")
        warnings.append(f"가격 자료를 가져오지 못한 종목이 {len(odd)}개 있습니다(인터넷 연결이나 자료 문제일 수 있음): {names}")
    return warnings


def eligible_scores(scores: pd.DataFrame, rules: RuleParams = FROZEN_RULES) -> pd.DataFrame:
    """Supply scores for stocks at or above the market-cap floor, still in supply order."""
    return scores.loc[scores["시가총액(원)"] >= rules.min_market_cap * 1e8]


def past_prices(scores: pd.DataFrame, as_of) -> dict[str, dict]:
    """The 기준일 close and market cap from the price analysis, for valuing stocks on that day."""
    return {
        str(row["종목코드"]).zfill(6): {
            "close": float(row["현재종가(원)"]),
            "market_cap": float(row["시가총액(원)"]),
            "as_of": f"{as_of:%Y-%m-%d}",
        }
        for _, row in scores.iterrows()
    }
REQUIRED_COLUMNS = (
    "종목코드",
    "종목명",
    "거래량_매도",
    "거래량_매수",
    "거래량_순매수",
    "거래대금_매도",
    "거래대금_매수",
    "거래대금_순매수",
)


def read_category_file(path: Path, category: str) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f"{category} 파일을 찾을 수 없습니다.\n{path}")

    frame = pd.read_excel(path, dtype={"종목코드": str})
    frame.columns = [str(column).strip() for column in frame.columns]
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"{path.name}에 필요한 열이 없습니다: {', '.join(missing)}")

    if frame["종목코드"].isna().any() or frame["종목명"].isna().any():
        raise ValueError(f"{path.name}에 종목코드 또는 종목명이 비어 있는 행이 있습니다.")

    frame["종목코드"] = frame["종목코드"].astype(str).str.strip().str.zfill(6)
    frame["종목명"] = frame["종목명"].astype(str).str.strip()
    if frame["종목코드"].duplicated().any():
        raise ValueError(f"{path.name}에 중복 종목코드가 있습니다.")

    for column in REQUIRED_COLUMNS[2:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0)
    return frame


def combine_files(files: dict[str, Path], rules: RuleParams = FROZEN_RULES) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    for category in CATEGORIES:
        frame = read_category_file(files[category], category)
        parts.append(
            frame[["종목코드", "종목명", "거래대금_순매수"]]
            .rename(columns={"거래대금_순매수": "금액"})
            .assign(category=category)
        )

    raw = pd.concat(parts, ignore_index=True)
    # Match the existing EXE behavior: combine by stock name and fill an
    # absent investor category with zero.
    pivot = raw.pivot_table(
        index="종목명", columns="category", values="금액", fill_value=0
    ).reset_index()
    for category in CATEGORIES:
        if category not in pivot:
            pivot[category] = 0

    keep = pd.Series(True, index=pivot.index)
    if rules.foreign_buy:
        keep &= pivot["외국인"] > 0
    if rules.institution_buy:
        keep &= pivot["기관"] > 0
    if rules.individual_sell:
        keep &= pivot["개인"] < 0
    selected = pivot.loc[keep].copy()
    selected["개인(부호반전)"] = -selected["개인"]
    selected["총합계(스마트머니우위)"] = (
        selected["외국인"]
        + selected["기관"]
        + selected["개인(부호반전)"]
    )
    selected = selected.rename(columns={"개인": "개인(순매수원금)"})
    result = selected[
        [
            "종목명",
            "외국인",
            "기관",
            "개인(순매수원금)",
            "개인(부호반전)",
            "총합계(스마트머니우위)",
        ]
    ].sort_values("총합계(스마트머니우위)", ascending=False)
    return result.reset_index(drop=True)


def filtered_stocks_with_codes(files: dict[str, Path], rules: RuleParams = FROZEN_RULES) -> list[dict[str, str]]:
    """Return the current EXE-equivalent candidates with their input stock codes."""
    candidates = combine_files(files, rules)
    if candidates.empty:
        raise ValueError("현재 스마트머니 필터를 통과한 종목이 없습니다.")

    candidate_names = set(candidates["종목명"].astype(str))
    codes_by_name: dict[str, set[str]] = {name: set() for name in candidate_names}
    for category in CATEGORIES:
        frame = read_category_file(files[category], category)
        for code, name in zip(frame["종목코드"], frame["종목명"]):
            if name in candidate_names:
                codes_by_name[name].add(code)

    ambiguous = [name for name, codes in codes_by_name.items() if len(codes) > 1]
    if ambiguous:
        raise ValueError(
            "동일 종목명에 여러 종목코드가 연결되어 있습니다. 재무 조회를 중단합니다: "
            + ", ".join(sorted(ambiguous))
        )
    missing = [name for name, codes in codes_by_name.items() if not codes]
    if missing:
        raise ValueError("다음 후보의 종목코드를 입력 파일에서 찾지 못했습니다: " + ", ".join(missing))

    return [
        {"종목명": str(row["종목명"]), "종목코드": next(iter(codes_by_name[str(row["종목명"])]))}
        for _, row in candidates.iterrows()
    ]


UNIVERSE_RULES = RuleParams(foreign_buy=False, institution_buy=False, individual_sell=False)


def universe_with_codes(files: dict[str, Path]) -> tuple[pd.DataFrame, dict[str, str], list[str]]:
    """Every stock in the KRX files with its supply sums and a `수급 조건` flag (the frozen filter),
    the KRX code of each unambiguous name, and the names left out because one name had two codes."""
    merged = combine_files(files, UNIVERSE_RULES)
    merged["수급 조건"] = (merged["외국인"] > 0) & (merged["기관"] > 0) & (merged["개인(순매수원금)"] < 0)
    codes: dict[str, set[str]] = {}
    for category in CATEGORIES:
        frame = read_category_file(files[category], category)
        for code, name in zip(frame["종목코드"], frame["종목명"]):
            codes.setdefault(name, set()).add(code)
    ambiguous = sorted(name for name, found in codes.items() if len(found) > 1)
    return merged, {name: next(iter(found)) for name, found in codes.items() if len(found) == 1}, ambiguous


def kis_stocks_and_day() -> tuple[list[tuple[str, str]], str]:
    """Every KOSPI·KOSDAQ stock (code, name) and the latest finished trading day (YYYYMMDD)."""
    quotes = _get_json(f"{PRICE_URL}/quotes.json")
    items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    stocks = [
        (str(item.get("종목코드") or item.get("code")).zfill(6), str(item.get("종목명") or item.get("name_ko") or item.get("name")))
        for item in items
        if str(item.get("mrktCtg") or "") in ("KOSPI", "KOSDAQ") and (item.get("종목코드") or item.get("code"))
    ]
    return stocks, str(quotes.get("as_of_iso") or quotes.get("as_of") or "").replace("-", "")[:8]


def kis_flow_files(
    files: dict[str, Path] | None, months: int | None, start, as_of, progress=None, required: bool = False,
) -> tuple[dict[str, Path], str]:
    """With 한국투자 keys saved, bring the stored daily flows up to date and, when they cover the
    period, write the three KRX-layout files from them — otherwise keep the KRX files given.

    Days already stored are not fetched again; missing ones are fetched for any period, past
    dates included (the API walks back 30 trading days a call).
    """
    try:
        key, secret = kis.load_keys()
    except RuntimeError:
        key = secret = ""
    if not key or not secret:
        if required:
            raise RuntimeError("한국투자 키가 저장돼 있지 않습니다. 창에 App Key와 App Secret을 넣고 다시 실행하세요.")
        return files, ""
    try:
        stocks, latest = kis_stocks_and_day()
        end = as_of or datetime.strptime(latest, "%Y%m%d").date()
        begin = start or _subtract_months(end, months)
        # Any period can be fetched (the API walks back by date), past-date runs included.
        failed = kis.collect(stocks, key, secret, begin, end, progress)
        ok, line = kis.covers(stocks, begin, end)
        if failed:
            line += f", 이번 조회 실패 {len(failed)}건"
        if not ok:
            if required:
                raise RuntimeError(line + " — 기간을 다 채우지 못해 분석하지 않았습니다. 다시 실행하면 빠진 날만 이어서 받습니다.")
            return files, line + " → 아직 기간이 모자라 KRX 파일로 분석"
        folder = data_dir() / "한국투자_기간합계" / f"{begin:%Y%m%d}~{end:%Y%m%d}"
        kis.write_krx_files(stocks, begin, end, folder)
        return {category: folder / f"{category}.xlsx" for category in CATEGORIES}, line + " → 한국투자 자료로 분석"
    except Exception as exc:
        if required:
            raise RuntimeError(f"한국투자 수급 받기 실패: {exc}") from None
        return files, f"한국투자 수급 받기 실패({exc}) → KRX 파일로 분석"


def latest_report_default(today: datetime) -> tuple[int, str]:
    """Most recent periodic report whose statutory filing deadline has passed."""
    md = (today.month, today.day)
    if md >= (11, 15):
        return today.year, "3분기"
    if md >= (8, 15):
        return today.year, "반기"
    if md >= (5, 16):
        return today.year, "1분기"
    if md >= (4, 1):
        return today.year - 1, "사업"
    return today.year - 1, "3분기"


VALUE_COLUMNS = [
    "가치점수",
    "가치점수 근거",
    "가치 판단",
    "주의 신호",
    "현재종가(원)",
    "상승여력(%)",
    "적정주가(원)",
    "보수적 상승여력(%)",
    "보수적 적정주가(원)",
    "순현금 반영 상승여력(%)",
    "순현금 반영 적정주가(원)",
    "순현금(억원)",
    "영업이익 증가율(%)",
    "버핏 체크",
    "PER(배)",
    "PBR(배)",
    "ROE(%)",
    "5년 평균 ROE(%)",
    "5년 평균 영업이익률(%)",
    "부채비율(%)",
    "오너어닝(5년 평균, 억원)",
    "ROA(총자산영업이익률, %)",
    "EPS_TTM(원)",
    "순이익(TTM, 억원)",
    "영업이익(TTM, 억원)",
    # Rule v3 (2026-09-26): ten-year view
    "장기 체크(10년)",
    "장기 통과",
    "장기 연수",
    "오너어닝(10년 평균, 억원)",
    "오너어닝(최근 1년, 억원)",
    "10년 평균 ROE(%)",
    "최근 ROE(연간, %)",
    "10년 평균 영업이익률(%)",
    "현금 감정사 v3(%)",
]
LOOKUP_COLUMNS = ["현재가 기준일", "EPS 기준", "사업연도", "보고서코드", "재무제표 기준", "업종코드", "상태"]
NUMBER_FORMATS = {
    "최종점수": "0.0",
    "수급백분위": "0.0",
    "수급 백분위(전체)": "0.0",
    "가치 백분위(전체)": "0.0",
    "저평가 여유(%)": "0.0",
    "현금 감정사(%)": "0.0",
    "이익 감정사(%)": "0.0",
    "현금 적정주가(원)": "#,##0",
    "이익 적정주가(원)": "#,##0",
    "RIM 상승여력(%)": "0.0",
    "그레이엄 상승여력(%)": "0.0",
    "가치백분위": "0.0",
    "가치점수": "0.00",
    "상승여력(%)": "0.0",
    "보수적 상승여력(%)": "0.0",
    "순현금 반영 상승여력(%)": "0.0",
    "순현금(억원)": "#,##0",
    "영업이익 증가율(%)": "0.0",
    "적정주가(원)": "#,##0",
    "보수적 적정주가(원)": "#,##0",
    "순현금 반영 적정주가(원)": "#,##0",
    "오너어닝(5년 평균, 억원)": "#,##0",
    "5년 평균 ROE(%)": "0.0",
    "5년 평균 영업이익률(%)": "0.0",
    "부채비율(%)": "0",
    "수급가격점수": "#,##0.00",
    "투입률(%)": "0.000",
    "스마트머니우위(원)": "#,##0",
    "시가총액(원)": "#,##0",
    "기준일종가(원)": "#,##0",
    "현재종가(원)": "#,##0",
    "PER(배)": "0.00",
    "PBR(배)": "0.00",
    "ROE(%)": "0.00",
    "ROA(총자산영업이익률, %)": "0.00",
    "EPS_TTM(원)": "#,##0",
    "순이익(TTM, 억원)": "#,##0",
    "영업이익(TTM, 억원)": "#,##0",
    "1년 변동률(%)": "0.0",
    "20일 평균 거래대금(원)": "#,##0",
    "오너어닝(10년 평균, 억원)": "#,##0",
    "오너어닝(최근 1년, 억원)": "#,##0",
    "10년 평균 ROE(%)": "0.0",
    "최근 ROE(연간, %)": "0.0",
    "10년 평균 영업이익률(%)": "0.0",
    "현금 감정사 v3(%)": "0.0",
    "목표주가(원)": "#,##0",
    "1차 매도가(원)": "#,##0",
    "2차 매도가(원)": "#,##0",
    "52주 고가 대비(%)": "0.0",
}
# The 0–100 columns that decide the ranking: a yellow header and white→green shading by value.
HIGHLIGHT_COLUMNS = ("최종점수", "수급백분위", "가치백분위")
GROUP_COLORS = {"종합": "D9D9D9", "종목": "D9D9D9", "수급": "DDEBF7", "가치평가": "E2EFDA", "조회 정보": "F2F2F2",
                "촉매": "FFF2CC", "차트": "FCE4D6"}


def _style_sheet(sheet, groups: list[tuple[str, list[str]]] | None, formats: dict[str, str]) -> None:
    """Apply readable headers, number formats, widths and one-line data rows."""
    header_row = 2 if groups else 1
    if groups:
        column = 1
        for name, columns in groups:
            fill = PatternFill("solid", fgColor=GROUP_COLORS[name])
            last = column + len(columns) - 1
            sheet.merge_cells(start_row=1, start_column=column, end_row=1, end_column=last)
            label = sheet.cell(row=1, column=column, value=name)
            label.font = Font(bold=True)
            label.alignment = Alignment(horizontal="center")
            for index in range(column, last + 1):
                sheet.cell(row=1, column=index).fill = fill
                sheet.cell(row=2, column=index).fill = fill
            column = last + 1
        # Keep the first group (stock identity and total) visible while scrolling.
        sheet.freeze_panes = sheet.cell(row=3, column=len(groups[0][1]) + 1)
    else:
        sheet.freeze_panes = "C2" if sheet.max_column > 4 else "A2"
    sheet.auto_filter.ref = f"A{header_row}:{sheet.cell(row=sheet.max_row, column=sheet.max_column).coordinate}"

    def display_width(value) -> int:
        return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
                   for char in str(value or ""))

    def inferred_format(header) -> str | None:
        name = str(header or "")
        if name.endswith("(%)") or name.endswith(", %)"):
            return "0.0"
        if name.endswith("(배)") or name == "PER" or name.startswith("PER("):
            return "0.00"
        if name.endswith("(원)") or name.endswith("(억원)"):
            return "#,##0"
        if "변동계수" in name:
            return "0.00"
        if any(token in name for token in ("순위", "합계", "합계금액")) or name in {"순위", "합"}:
            return "0"
        return None

    for cells in sheet.iter_cols(min_row=header_row):
        header = cells[0]
        number_format = formats.get(header.value) or inferred_format(header.value)
        if number_format:
            for cell in cells[1:]:
                if cell.number_format in {"General", ""}:
                    cell.number_format = number_format
                cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=False)
        elif header.value:
            for cell in cells[1:]:
                if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
                    cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=False)
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
        width = max(display_width(cell.value) for cell in cells)
        sheet.column_dimensions[header.column_letter].width = min(max(width + 3, 8), 40)
        header.font = Font(bold=True)
        header.fill = PatternFill("solid", fgColor="E7E6E6")
        header.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if str(header.value) == "실적 경고":
            sheet.column_dimensions[header.column_letter].width = 40
            for cell in cells[1:]:
                cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
        if str(header.value) == "AI 한줄":
            sheet.column_dimensions[header.column_letter].width = 50
            for cell in cells[1:]:
                cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
        if cells[0].value in HIGHLIGHT_COLUMNS and sheet.max_row > header_row:
            cells[0].font = Font(bold=True)
            letter = cells[0].column_letter
            sheet.conditional_formatting.add(
                f"{letter}{header_row + 1}:{letter}{sheet.max_row}",
                ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF",
                               end_type="num", end_value=100, end_color="63BE7B"),
            )
    sheet.row_dimensions[header_row].height = 32
    for row in range(header_row + 1, sheet.max_row + 1):
        sheet.row_dimensions[row].height = 18


def write_analysis_report(
    scores: pd.DataFrame,
    valuation: pd.DataFrame | None,
    errors: list[dict],
    metadata: dict[str, str],
    months: int | None,
    output_dir: Path,
    history_path: Path | None = None,
    as_of=None,
    start=None,
    rules: RuleParams = FROZEN_RULES,
    universe: pd.DataFrame | None = None,
    friendly: bool = False,
    collect: dict | None = None,
) -> Path:
    """Write the smart-money scores, joined with value metrics when a valuation ran.

    With universe (every stock in the KRX files, priced, with a `수급 조건` column) the 고정+촉매
    list comes first: the fixed point judged over all of them, catalysts as extra points.

    With history_path, this run's picks (and a supply-only comparison group) are appended to the
    record and every past record is priced against the market in the 성과 sheets.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    # The name reads in time order: supply period (start~기준일), then when it was run. 기준일 is the
    # chosen past day, or the latest price date; the start is the rule the KRX files are downloaded by.
    end = as_of
    if end is None:
        try:
            end = datetime.strptime(str(metadata.get("가격 데이터 기준일", ""))[:10], "%Y-%m-%d").date()
        except ValueError:
            end = None
    period = f"{start or _subtract_months(end, months):%Y%m%d}~{end:%Y%m%d}_" if end else ""
    custom = rules != FROZEN_RULES
    suffix = "_사용자조건" if custom else ""
    output = output_dir / f"스마트머니_분석_{period}실행{datetime.now():%Y%m%d_%H%M%S}{suffix}.xlsx"
    if friendly and end:
        # What the user asked for: one file per 기준일, replaced on a rerun (2026-09-26 user request).
        months_note = f"_{period_label(months, start)}" if custom and months != 3 else ""
        output = output_dir / f"추천종목_{end:%Y-%m-%d}기준{suffix}{months_note}.xlsx"
    change = change_column(months, start)
    if rules.price_penalty != "제곱" and change in scores:
        # The same 투입률, with the price move counted linearly or not at all (user-chosen rule).
        factor = (100 - scores[change]).clip(lower=0) if rules.price_penalty == "선형" else 100.0
        scores = scores.assign(수급가격점수=scores["투입률(%)"] * factor).sort_values("수급가격점수", ascending=False)
    flow_columns = ["수급가격점수", "투입률(%)", change, "스마트머니우위(원)", "시가총액(원)"]

    all_ranked = scores.copy()
    ranked = eligible_scores(scores, rules).copy()
    # Kept for sorting and the performance record only; the sheets show 수급가격점수 itself,
    # since a rank beside the score it was taken from only confused the reader.
    ranked.insert(0, "수급순위", range(1, len(ranked) + 1))
    small_caps = len(scores) - len(ranked)
    metadata = {
        **metadata,
        "적용 조건": (
            "기본값(2026-09-25 동결 규칙)" if not custom else "사용자 조건 — 기본값과 다른 항목: " + " / ".join(rules.changes())
        ),
        "시가총액 하한": (
            f"{rules.min_market_cap:,.0f}억 원 미만 {small_caps}개를 평가 전에 제외 "
            "(수급 전체 분석 시트에는 전 종목 유지)"
        ),
    }
    sheets: dict[str, tuple[pd.DataFrame, list[tuple[str, list[str]]] | None]] = {}
    excluded_list: pd.DataFrame | None = None  # shown under the picks so every exclusion is explained
    if valuation is not None:
        valuation = valuation.reindex(columns=["종목코드", "종목명", *VALUE_COLUMNS, *LOOKUP_COLUMNS])
        # Preferred shares and fresh listings have no statements of their own; leave them out.
        no_statements = valuation["재무제표 기준"].fillna("") == ""
        excluded = valuation.loc[no_statements, ["종목코드", "종목명"]]
        valuation = valuation.loc[~no_statements]
        metadata = {
            **metadata,
            "제외 종목(재무 자료 없음)": ", ".join(excluded["종목명"]) or "없음",
            "제외 기준": "우선주·신규상장 등 OpenDART 재무제표가 없는 종목은 본질 통과·탈락·가치평가 시트에서 제외 (수급 전체 분석 시트에는 남김)",
            "본질 통과 시트": (
                "장기·방어형 참고 목록(3개월 재현 비교에서는 상승장에 크게 뒤처졌고 가치점수 순위는 수익률과 무관, "
                "하락장 방어와 6~12개월 보유에서의 효과는 계속 기록 중). 버핏 체크(필수 3개 + 선택 2개)를 통과하고 판단불가·주의·오너어닝 마이너스가 아니며 "
                "상승여력 > 0(내재가치보다 싸게 거래)인 종목만 최종점수로 순위. "
                "원리: 좋은 회사가 싸게 거래되는 것이 먼저이고, 스마트머니 매수는 그것을 확인하는 신호"
            ),
            "장기보유+저평가 추천 시트": (
                "주 추천 목록(2026-09-25 사용자 결정). 원칙: 스마트머니와 ROE로 후보와 진입 타이밍을 찾되, 주가는 예측할 수 없으므로 "
                "장기보유 조건과 저평가를 모두 갖춘 종목만 산다 — 떨어져도 오래 버틸 근거. 조건을 만족하는 종목이 없으면 사지 않고 기다린다. "
                "장기보유 조건 = 버핏 체크(필수: 5년 흑자·오너어닝·비경기민감, 선택 2개: ROE·저부채·마진) 통과 + 주의 신호 없음 + "
                "최근 2년 영업이익 연속 감소 아님. 해자를 직접 재는 게 아니라 해자의 간접 흔적이라 '장기보유 조건'이라 부름. "
                f"규칙: 시총 {rules.min_market_cap:,.0f}억 이상 수급 후보 중 수급가격점수 상위 {rules.pool}개에서 장기보유 조건 통과이고 "
                "두 감정사가 모두 싸다고 한 종목만 — 현금 감정사 = 보수적 오너어닝 가치(할인율 11%·성장률 2%) + 순현금, "
                f"이익 감정사 = RIM(적정 PBR = 1 + (5년 평균 ROE − 10%) × {rules.rim_persistence:g} ÷ (1.1 − {rules.rim_persistence:g}), 높은 ROE가 매년 조금씩 평범해진다고 봄). "
                "둘은 서로 다른 숫자(현금흐름표·재무상태표 vs 손익계산서·순자산)를 씀. 평균 대신 AND(2026-09-25 사용자 결정, 외부 검토 4건 반영) — "
                f"ROE 순 최대 {rules.max_picks}개(빈자리 안 채움). 과거 재현(rule_compare D-V2, 과거를 본 뒤 정한 규칙이라 참고치): "
                "3개월 −20% 이하 하락 0/25(수급+ROE 31/170), 12개월 개별 종목 중앙값 +36.0%. 기준일당 평균 1.3개, 22개 중 10개 기준일은 0개 — "
                "매달 조금씩 사 모으는 방식에 맞음. 수익은 수급+ROE보다 덜 날 수 있음(원칙에 따른 선택). "
                "다시 판단할 때(2026-09-25 사용자 결정): 주가가 아니라 ① 버틸 근거가 ❌로 바뀌었을 때(장기보유 조건 탈락) "
                f"② 저평가 여유가 {rules.near_floor:g}% 아래로 떨어졌을 때만. 0 ~ {rules.near_floor:g}%는 계속 보유(사는 기준과 간격)"
            ),
            "근접 후보(참고) 시트": (
                f"수급 상위 {rules.pool}개 중 장기보유 조건은 통과했지만 저평가 여유가 {rules.near_floor:g}% ~ {rules.margin:g}%로 조금 비싼 종목(높은 순). "
                "주 추천이 0개인 달의 관찰 목록 — 가격이 내려와 두 감정사가 모두 플러스가 되면 주 추천에 들어옴. 외부 검토 제안(2026-09-25)"
            ),
            "수급+ROE (참고) 시트": (
                f"이전 주 추천(2026-09-25까지). 시총 {MIN_MARKET_CAP / 1e8:,.0f}억 이상 수급 후보 중 수급가격점수 "
                f"상위 {ROE_POOL}개에서 ROE(최근 12개월)가 높은 {ROE_PICKS}개를 ROE 순으로. "
                "`버틸 근거` 열: ✅ 장기보유+저평가(장기보유 조건 통과·상승여력>0 — 떨어져도 들고 갈 근거), ⚠️ 장기보유만(좋은 회사지만 비쌈), "
                "❌ 해당 없음(수급·ROE만으로 산 종목). 과거 재현에서 ✅ 조건 종목이 3개월 −20% 이하로 빠진 비율 3%, D 전체는 18%. 재무제표 없는 종목(우선주 등)은 "
                "ROE가 없어 빠짐. 근거: 과거 기준일 재현 비교에서 버핏 게이트 방식보다 시장 대비 성과가 상승장·하락장 모두 나았음"
            ),
            "D-X 참고 시트": (
                "참고 목록(주 추천 아님, 2026-09-25 사용자 요청). 과거 수급 후보 중 6개월 성과 상·하위 10% 종목의 공통점 5가지를 적용: "
                f"흑자(ROE>0)·120일선 위 종목만 → 주가 감점 없이 투입률 순 상위 {ROE_POOL}개 → 코스피·코스닥 각각 ROE 상위 {DX_PER_MARKET}개 "
                "(한 시장이 모자라면 빈자리 안 채움). 과거 재현에서 3~6개월 손실 폭은 D보다 작았고 12개월 성과는 D가 나았음. "
                "같은 데이터로 만든 규칙이라 앞으로의 기록으로 판단"
            ),
            "본질 탈락(참고) 시트": (
                "나머지 종목(우량하지만 비쌈·적자·경기민감·체크 미달·금융업·자료 부족)을 수급가격점수 높은 순으로, "
                "탈락 이유와 함께 표시. 최종점수 없음"
            ),
        }
        combined = ranked[["종목명", "종목코드", "시장", "수급순위", "120일선 위", *flow_columns]]
        combined = combined.loc[~combined["종목코드"].isin(excluded["종목코드"])].merge(
            valuation[["종목코드", *VALUE_COLUMNS, "업종코드"]], on="종목코드", how="left"
        )
        combined["가치점수 근거"] = combined["가치점수 근거"].fillna("가치평가 결과 없음")
        # The business comes first: only good companies trading below intrinsic value are ranked at
        # all. Smart-money buying confirms such a stock; it cannot make up for a failing or dear one.
        quality = long_hold_mask(combined, rules)
        # 본질 통과/탈락 (rule E) and 버틸 근거 are fixed reference judgments: always the frozen check.
        frozen_quality = long_hold_mask(combined, FROZEN_RULES)
        cheap = combined["상승여력(%)"] > 0
        passed = frozen_quality & cheap
        # "Cheap" for the main list = two strict appraisers that use different numbers must BOTH say so
        # (user decision 2026-09-25 after four reviews): cash (conservative owner-earnings value plus
        # net cash, from the cash-flow statement and balance sheet) and earnings (RIM with the excess
        # return fading, from ROE and book value). An average let the generous views outvote a warning.
        # The five older views stay as reference columns; 본질 통과 keeps its own single-value rule.
        # Price = PBR × BPS, so each asset view's fair value ÷ price needs only PBR and the ROE.
        pbr = pd.to_numeric(combined["PBR(배)"], errors="coerce").where(lambda value: value > 0)
        roe5 = pd.to_numeric(combined["5년 평균 ROE(%)"], errors="coerce")
        # RIM: equity earning the average ROE forever, discounted at the same 10% → BPS × ROE ÷ 10%.
        combined["RIM 상승여력(%)"] = (roe5 / DISCOUNT_RATE / pbr - 1) * 100
        # Graham number √(22.5 × EPS × BPS), with EPS normalised to BPS × average ROE.
        combined["그레이엄 상승여력(%)"] = ((GRAHAM_MULTIPLE * (roe5 / 100).clip(lower=0)) ** 0.5 / pbr - 1) * 100
        # Net cash ÷ market cap is what ③ adds to ①; none where customer money is mixed into the cash.
        net_cash = (combined["순현금 반영 상승여력(%)"] - combined["상승여력(%)"]).fillna(0)
        combined["현금 감정사(%)"] = combined["보수적 상승여력(%)"] + net_cash
        rate = DISCOUNT_RATE / 100
        fair_pbr = 1 + (roe5 / 100 - rate) * rules.rim_persistence / (1 + rate - rules.rim_persistence)
        combined["이익 감정사(%)"] = (fair_pbr / pbr - 1) * 100
        close = combined["현재종가(원)"]
        combined["현금 적정주가(원)"] = close * (1 + combined["현금 감정사(%)"] / 100)
        combined["이익 적정주가(원)"] = close * (1 + combined["이익 감정사(%)"] / 100)
        # The weaker of the two decides — the margin both agree on.
        appraisers = combined[["현금 감정사(%)", "이익 감정사(%)"]]
        # "모두": the weaker of the two decides (frozen rule); "하나": the stronger one is enough;
        # "끔": price is not judged at all (rules D and A).
        combined["저평가 여유(%)"] = (
            appraisers.max(axis=1) if rules.value_mode == "하나" else appraisers.min(axis=1, skipna=False)
        )
        value_ok = quality if rules.value_mode == "끔" else quality & (combined["저평가 여유(%)"] > rules.margin)
        # 버틸 근거 keeps one meaning whatever the window says: the frozen long-hold check and both
        # frozen appraisers (감쇠 0.9) positive.
        frozen_pbr = 1 + (roe5 / 100 - rate) * FROZEN_RULES.rim_persistence / (1 + rate - FROZEN_RULES.rim_persistence)
        frozen_margin = pd.concat(
            [combined["현금 감정사(%)"], (frozen_pbr / pbr - 1) * 100], axis=1
        ).min(axis=1, skipna=False)
        frozen_value = frozen_quality & (frozen_margin > 0)
        # Where each stock stands among all of the day's candidates, shown beside the raw numbers
        # (the scores themselves stay as they are — user request 2026-09-25).
        combined["수급 백분위(전체)"] = combined["수급가격점수"].rank(pct=True) * 100
        combined["가치 백분위(전체)"] = combined["저평가 여유(%)"].rank(pct=True) * 100
        # The user's rule (2026-09-25): supply and ROE are reasons to buy; a moat and a price below
        # intrinsic value are the reasons to keep holding when it falls. Shown on the pick lists.
        combined["버틸 근거"] = "❌ 해당 없음"
        combined.loc[frozen_quality, "버틸 근거"] = "⚠️ 장기보유만(비쌈)"
        combined.loc[frozen_value, "버틸 근거"] = "✅ 장기보유+저평가"
        survivors = combined.loc[passed].copy()
        # Both sides must be strong: each becomes a percentile among the passing stocks and the
        # weaker one is the final score, so a top supply score cannot carry a weak value score or
        # the reverse. Ties go to the stock whose stronger side is stronger.
        survivors["수급백분위"] = survivors["수급가격점수"].rank(pct=True) * 100
        survivors["가치백분위"] = survivors["가치점수"].rank(pct=True) * 100
        percentiles = survivors[["수급백분위", "가치백분위"]]
        survivors["최종점수"] = percentiles.min(axis=1)
        survivors["_stronger"] = percentiles.max(axis=1)
        survivors = survivors.sort_values(
            ["최종점수", "_stronger", "수급순위"], ascending=[False, False, True]
        )
        survivors.insert(0, "최종순위", range(1, len(survivors) + 1))
        summary = ["최종순위", "종목명", "종목코드", "시장", "최종점수", "수급백분위", "가치백분위"]
        groups = [("종합", summary), ("수급", flow_columns), ("가치평가", VALUE_COLUMNS)]
        sheets["본질 통과"] = (survivors[summary + flow_columns + VALUE_COLUMNS], groups)

        # Everything else stays visible for reference, in smart-money order, with the reason it failed.
        dropped = combined.loc[~passed].sort_values("수급순위").copy()
        dropped["탈락 이유"] = (
            dropped["가치점수 근거"]
            .str.replace(r"^기준 미달 감점 — ", "", regex=True)
            .str.replace(r"\(상승여력 [-\d.]+% 적용\)", "", regex=True)
            .str.replace(r",? ?[—-]? ?보수적 중립\([\d.]+\)\.?", "", regex=True)
        )
        dear = frozen_quality.loc[dropped.index]
        dropped.loc[dear, "탈락 이유"] = (
            "우량하지만 비쌈 — 상승여력 "
            + dropped.loc[dear, "상승여력(%)"].round(0).astype(int).astype(str)
            + "%"
            + dropped.loc[dear, "가치점수 근거"].str.extract(r"( · 급성장주.*)$")[0].fillna("")
        )
        dropped_value = [c for c in VALUE_COLUMNS if c not in ("가치점수", "가치점수 근거")]
        groups = [("종목", ["종목명", "종목코드", "시장", "탈락 이유"]), ("수급", flow_columns), ("가치평가", dropped_value)]
        sheets["본질 탈락(참고)"] = (dropped[["종목명", "종목코드", "시장", "탈락 이유", *flow_columns, *dropped_value]], groups)
        excluded_list = dropped[["종목명", "종목코드", "시장", "수급가격점수", "상승여력(%)", "탈락 이유"]].rename(
            columns={"탈락 이유": "제외 이유"}
        )

        # Main list: strong supply first, then ROE as the one quality filter that held up in the replays.
        # 수급+ROE and D-X are fixed reference rules and keep their own 30; the main list uses the rules.
        pool = set(ranked["종목코드"].head(ROE_POOL))
        main_pool = set(ranked["종목코드"].head(rules.pool))
        roe_picks = (
            combined.loc[combined["종목코드"].isin(pool)].dropna(subset=["ROE(%)"]).nlargest(ROE_PICKS, "ROE(%)")
        )
        roe_picks.insert(0, "추천순위", range(1, len(roe_picks) + 1))
        roe_summary = [
            "추천순위", "종목명", "종목코드", "시장", "버틸 근거", "수급 백분위(전체)", "가치 백분위(전체)", "저평가 여유(%)",
            "현금 감정사(%)", "이익 감정사(%)", "현금 적정주가(원)", "이익 적정주가(원)", "ROE(%)", "RIM 상승여력(%)", "그레이엄 상승여력(%)",
        ]
        roe_value = [column for column in VALUE_COLUMNS if column != "ROE(%)"]
        groups = [("종합", roe_summary), ("수급", flow_columns), ("가치평가", roe_value)]
        # Reference list from the 2026-09-25 study of the best and worst candidates (rule D-X in
        # rule_compare.py): profitable and above the 120-day average only, ranked by 투입률 with no
        # price penalty, then the best ROE per market. Shown beside D, not replacing it.
        eligible = combined.loc[(combined["ROE(%)"] > 0) & combined["120일선 위"].fillna(True).astype(bool)]
        dx_pool = eligible.sort_values("투입률(%)", ascending=False).head(ROE_POOL)
        dx_picks = pd.concat([
            dx_pool.loc[dx_pool["시장"] == market].nlargest(DX_PER_MARKET, "ROE(%)") for market in ("코스피", "코스닥")
        ])
        dx_picks.insert(0, "추천순위", range(1, len(dx_picks) + 1))
        dx_summary = [
            "추천순위", "종목명", "종목코드", "시장", "버틸 근거", "수급 백분위(전체)", "가치 백분위(전체)", "저평가 여유(%)",
            "현금 감정사(%)", "이익 감정사(%)", "현금 적정주가(원)", "이익 적정주가(원)", "ROE(%)", "120일선 위",
        ]
        # Main list since 2026-09-25 (user decision, rule D-V in rule_compare.py): the same top-supply
        # pool, but only stocks with both a moat and a price below intrinsic value — the reason to
        # hold through a fall. No filling empty places: on a day without one, nothing is bought.
        chosen = combined.loc[combined["종목코드"].isin(main_pool) & value_ok]
        main_picks = (
            chosen.dropna(subset=["ROE(%)"]).nlargest(rules.max_picks, "ROE(%)") if rules.sort_by == "ROE"
            else chosen.sort_values("수급순위").head(rules.max_picks)
        )
        main_picks.insert(0, "추천순위", range(1, len(main_picks) + 1))
        main_sheet = (main_picks[roe_summary + flow_columns + roe_value], groups) if len(main_picks) else (
            pd.DataFrame({"안내": [
                f"오늘은 수급 상위 {rules.pool}개 중 장기보유 조건과 저평가를 모두 갖춘 종목이 없습니다 — 사지 않고 기다립니다. "
                "조금 비싼 관찰 대상은 '근접 후보(참고)', 수급 후보는 '수급+ROE (참고)' 시트에서 볼 수 있습니다."
            ]}),
            None,
        )
        near_picks = combined.loc[
            combined["종목코드"].isin(main_pool) & quality & (combined["저평가 여유(%)"] > rules.near_floor) & ~value_ok
        ].sort_values("저평가 여유(%)", ascending=False)
        near_picks.insert(0, "순위", range(1, len(near_picks) + 1))
        near_summary = [
            "순위", "종목명", "종목코드", "시장", "버틸 근거", "수급 백분위(전체)", "가치 백분위(전체)", "저평가 여유(%)",
            "현금 감정사(%)", "이익 감정사(%)", "현금 적정주가(원)", "이익 적정주가(원)", "ROE(%)", "RIM 상승여력(%)", "그레이엄 상승여력(%)",
        ]
        pool_mask = combined["종목코드"].isin(main_pool)
        guide = _guide_frame(
            output.stem.removeprefix("스마트머니_분석_").split("_실행")[0],
            {
                "수급": len(scores), "시총": len(ranked), "상위": min(rules.pool, len(ranked)),
                "장기보유": int((pool_mask & quality).sum()), "저평가": int((pool_mask & value_ok).sum()),
            },
            main_picks["종목명"].tolist(),
            rules,
        )
        fixed_frame = fixed_v2 = None
        if universe is not None:
            frozen_top = set(eligible_scores(scores).head(FROZEN_RULES.pool)["종목코드"])
            fixed_frame = fixed_catalyst_frame(universe, valuation, frozen_top)
            fixed_v2 = fixed_catalyst_frame(universe, valuation, frozen_top, version="v2")
        fixed_sheets = _fixed_sheets(fixed_frame, change) if fixed_frame is not None else {}
        fixed_v4 = None
        if fixed_frame is not None and len(fixed_frame):
            # v4 가치(후보, 2026-09-27): v3 고정 통과에서 순서·사고파는 선만 바꿈 — 실패해도 v3 결과는 그대로 저장
            try:
                from smartmoney import v4 as v4rule
                report = str(valuation["보고서코드"].dropna().iloc[0]) if "보고서코드" in valuation else "11011"
                fiscal = int(valuation["사업연도"].dropna().iloc[0])
                annual = fiscal if report == "11011" else fiscal - 1
                basis = dict(zip(valuation["종목코드"].astype(str).str.zfill(6), valuation["재무제표 기준"].astype(str)))
                v4_all = v4rule.v4_frame(fixed_frame, load_api_key(DART_KEY_PATH), annual, basis)
                if collect is not None:
                    collect["v9"] = v4_all  # 해외 통합 목록이 이 후보 전체를 다시 줄 세운다
                # 성과 기록의 매도 기준은 v9의 1차 매도가(보통 적정가) — 목표주가는 추가 매수 중단 선일 뿐
                fixed_v4 = (v4_all.head(v4rule.MAX_PICKS).assign(**{"목표주가(원)": v4_all.head(v4rule.MAX_PICKS)["1차 매도가(원)"]})
                            if len(v4_all) else None)
                columns = [c for c in v4rule.SUMMARY if c in v4_all.columns]
                # v9이 주 추천(v4는 2026-09-27, v5·v7은 2026-10-03 주 추천이었음) → 결과 엑셀 맨 앞 시트
                fixed_sheets = {v4rule.SHEET: (
                    (v4_all.head(v4rule.MAX_PICKS)[columns], None) if len(v4_all)
                    else (pd.DataFrame({"안내": ["v9: 고정 통과 중 PER이 양수이고, 해외 법인·중국 기업이 아니며, 영업이익이 계속 줄어들지 않는 종목이 없습니다 — 사지 않고 기다립니다."]}), None)
                ), **fixed_sheets}
                # Display-only warning: evaluate only the selected picks in the friendly workbook.
                if friendly and len(v4_all):
                    try:
                        from smartmoney.analysis.earnings_warning import read_corp_map, warning_text

                        v9_picks = fixed_sheets[v4rule.SHEET][0].copy()
                        corp_map = read_corp_map()
                        reports_cache: dict = {}
                        v9_picks["실적 경고"] = [
                            warning_text(code, end, corp_map=corp_map, reports_cache=reports_cache)
                            for code in v9_picks["종목코드"].astype(str)
                        ]
                        fixed_sheets[v4rule.SHEET] = (v9_picks, None)
                    except Exception:
                        # The informational display must never block workbook generation.
                        pass
                metadata = {**metadata, "v9 가치 추천 시트": v4rule.GUIDE}
            except Exception as exc:  # v9 is a candidate; never cost the user the v3 report
                metadata = {**metadata, "v9 가치 추천 시트": f"이번 실행에서는 만들지 못했습니다: {exc}"}
        if fixed_frame is not None:
            metadata = {
                **metadata,
                "고정+촉매 추천 시트": (
                    "2026-09-26 사용자 인식 전환(혼돈·고정·촉매)으로 추가한 목록. 수급 조건과 상관없이 KRX 파일의 모든 종목 중 "
                    f"시총 {MIN_MARKET_CAP / 1e8:,.0f}억 이상에서 고정(규칙 v3: 10년 장기보유 조건[업종 제외 없음, 10년 영업적자 0년(최소 7년 자료), 오너어닝 80% 연도 +, ROE 10%·부채 100% 미만·10년 평균 영업이익률 7% 중 2개, 주의 신호 없음, 20일 평균 거래대금 5억 원 이상] + 두 감정사 모두 + [각각 최근 1년과 10년 평균 중 낮은 이익으로 평가])을 통과한 종목만. "
                    "촉매는 필수가 아니라 가산점: " + " / ".join(f"{name}({group}) = {desc}" for name, (group, desc) in CATALYSTS.items())
                    + ". 가중치: 수급 상위 = 5점(제1촉매, 나머지를 다 합친 것보다 큼), 수급 = 2점, 완전 정배열 = 1점(추세[120일선]는 정배열과 겹쳐 뺌, 2026-09-26 사용자 결정)"
                    + f". 촉매 점수 높은 순, 같으면 ROE 순으로 최대 {FROZEN_RULES.max_picks}개. 동결 규칙(장기보유+저평가 추천)은 그대로 따로 기록"
                ),
            }
        sheets = {
            **fixed_sheets,
            "장기보유+저평가 추천": main_sheet,
            GUIDE_SHEET: (guide, None),
            "근접 후보(참고)": (
                near_picks[near_summary + flow_columns + roe_value],
                [("종합", near_summary), ("수급", flow_columns), ("가치평가", roe_value)],
            ),
            "수급+ROE (참고)": (roe_picks[roe_summary + flow_columns + roe_value], groups),
            "D-X 참고": (
                dx_picks[dx_summary + flow_columns + roe_value],
                [("종합", dx_summary), ("수급", flow_columns), ("가치평가", roe_value)],
            ),
            **sheets,
        }

        if history_path is not None:
            as_of = next((day for day in valuation["현재가 기준일"].dropna().astype(str) if day), "")
            supply_only = combined.sort_values("수급순위")
            try:
                if as_of and custom:
                    # A user-chosen rule is kept apart so the frozen rules' record stays clean.
                    record_picks(
                        history_path, survivors, dropped, supply_only, as_of, period_label(months, start),
                        main_picks=main_picks, only_main=GROUP_CUSTOM,
                    )
                elif as_of:
                    record_picks(
                        history_path, survivors, dropped, supply_only, as_of, period_label(months, start), roe_picks,
                        dx_picks, main_picks, fixed_all=fixed_frame, fixed_v2=fixed_v2, fixed_v4=fixed_v4,
                    )
                tracked = track_performance(history_path)
            except Exception as exc:  # tracking must never cost the user the main report
                tracked = None
                metadata = {**metadata, "성과 추적": f"이번 실행에서는 성과 추적을 만들지 못했습니다: {exc}"}
            if tracked is not None:
                summary_frame, detail_frame = tracked
                sheets["성과 요약"] = (summary_frame, None)
                # 기록이 3만 건 가까이 되어 엑셀 쓰기가 느려짐(2026-09-27) → 엑셀엔 주요 전략의 최근 1년만,
                # 전체는 빠른 CSV로(output/성과추적상세.csv — 검증 도구들이 읽음). 검증 버튼은 기록을 직접 읽어 영향 없음.
                try:
                    detail_frame.to_csv(Path("output") / "성과추적상세.csv", index=False, encoding="utf-8-sig")
                except OSError:
                    pass
                main_groups = tuple(STRATEGIES[name][0] for name in (DEFAULT_STRATEGY, "v7 가치 (이전 주 추천, 3년 전보다 낮으면 제외)",
                                                                     "v5 가치 (이전 주 추천, 반반 매도)",
                                                                     "v4 가치 (이전 주 추천, 1차에서 전부 매도)",
                                                                     "v3 고정+촉매 (이전 주 추천)", "고정 통과 전체 (촉매 무시)"))
                recent = pd.to_datetime(detail_frame["기준일"].astype(str), errors="coerce") >= pd.Timestamp.now() - pd.DateOffset(months=13)
                keep = detail_frame["그룹"].astype(str).str.startswith(main_groups) & recent
                sheets["성과 추적 상세"] = (detail_frame.loc[keep], None)
                metadata = {
                    **metadata,
                    "성과 추적": (
                        f"매 실행의 추천 목록(고정+촉매·장기보유+저평가·수급+ROE·D-X·본질 통과)과 비교군을 {history_path.name}에 기록. "
                        "채점은 사용자 원칙(2026-09-26: 목표주가까지 들고 가고, 도달하면 판다)대로 목표 도달 기준 — 목표주가는 기준일에 "
                        "두 감정사 중 낮은 쪽 적정가로 고정, 종가가 처음 목표 이상인 날 매도로 봄. 결과 수익률 = 도달했으면 그 종가, "
                        "아직이면 현재 종가 기준. 1·3·6·12개월 수익률과 시장 대비는 보조. 액면분할·병합이 있으면 판단 불가"
                    ),
                }
    else:
        sheets["수급 후보"] = (ranked.drop(columns="수급순위"), None)
    sheets["수급 전체 분석"] = (all_ranked, None)
    if valuation is not None:
        markets = universe if universe is not None else scores
        valuation.insert(2, "시장", valuation["종목코드"].map(dict(zip(markets["종목코드"], markets["시장"]))))
        groups = [("종목", ["종목코드", "종목명", "시장"]), ("가치평가", VALUE_COLUMNS), ("조회 정보", LOOKUP_COLUMNS)]
        sheets["가치평가 전체"] = (valuation, groups)
    sheets["조회 오류"] = (pd.DataFrame(errors, columns=["종목코드", "종목명", "분류", "오류"]), None)
    sheets["조회 기준"] = (pd.DataFrame(metadata.items(), columns=["항목", "값"]), None)

    if friendly:  # 2026-10-04 사용자: 지금 전략(v9)만 — 옛 전략 시트는 빼고 v9 시트와 원자료만 남김(검증용 파일은 그대로 전부)
        from smartmoney import v4 as v4rule

        keep = (v4rule.SHEET, GUIDE_SHEET, "수급 전체 분석", "가치평가 전체", "조회 오류", "조회 기준")
        sheets = {name: sheets[name] for name in keep if name in sheets}
        if GUIDE_SHEET in sheets:
            sheets[GUIDE_SHEET] = (_v9_guide(), None)

    formats = {**NUMBER_FORMATS, change: "0.00"}
    final, output = output, output.with_name(f"~저장중_{output.name}")
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, (frame, groups) in sheets.items():
            frame.to_excel(writer, index=False, sheet_name=name, startrow=1 if groups else 0)
            if name == GUIDE_SHEET:
                _style_guide(writer.sheets[name])
                continue
            _style_sheet(writer.sheets[name], groups, formats)
            if friendly and name == "v9 가치 추천" and "실적 경고" in frame.columns:
                warning_column = frame.columns.get_loc("실적 경고") + 1
                warning_letter = writer.sheets[name].cell(row=1, column=warning_column).column_letter
                writer.sheets[name].column_dimensions[warning_letter].width = 40
                for row in writer.sheets[name].iter_rows(min_row=2 if groups else 1, min_col=warning_column,
                                                         max_col=warning_column):
                    row[0].alignment = Alignment(horizontal="left", wrap_text=False, vertical="center")
        if excluded_list is not None and "본질 통과" in writer.sheets:  # 추천 엑셀은 v9 시트만 남기므로(2026-10-04) 없을 수 있음
            _append_excluded(writer.sheets["본질 통과"], excluded_list, small_caps)
    try:
        output.replace(final)
    except PermissionError:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"'{final.name}' 파일이 엑셀에서 열려 있어 새 결과로 바꾸지 못했습니다. 엑셀에서 닫고 다시 눌러 주세요.") from None
    return final


def _fixed_sheets(fixed: pd.DataFrame, change: str) -> dict[str, tuple[pd.DataFrame, list | None]]:
    """The 고정+촉매 list (top picks) and every stock that passed the fixed point."""
    summary = [
        "순위", "종목명", "종목코드", "시장", "촉매 점수", *[catalyst_column(name) for name in CATALYSTS],
        "붙은 촉매", "현재종가(원)", "목표주가(원)", "1차 매도가(원)", "2차 매도가(원)", "저평가 여유(%)", "현금 감정사(%)",
        "이익 감정사(%)", "현금 적정주가(원)", "이익 적정주가(원)", "ROE(%)", "영업이익 증가율(%)",
    ]
    # v5의 파는 선(2026-09-27 사용자 요청: 추천에 우리 적정주가도) — 표시만, v3 판정·순서는 그대로
    from smartmoney.v4 import normal_fair_price, second_sell_price
    fixed = fixed.assign(**{"1차 매도가(원)": fixed.apply(normal_fair_price, axis=1) if len(fixed) else [],
                            "2차 매도가(원)": fixed.apply(second_sell_price, axis=1) if len(fixed) else []})
    chart = ["20일 평균 거래대금(원)", "120일선 위", "완전 정배열(10·20·60·120)", "정배열(20>60일선)", "1년 변동률(%)", "52주 고가 대비(%)", change]
    flow = ["수급 조건", "수급가격점수", "투입률(%)", "스마트머니우위(원)", "시가총액(원)"]
    value = [c for c in VALUE_COLUMNS if c not in ("ROE(%)", "현재종가(원)", "영업이익 증가율(%)", "가치점수", "가치점수 근거")]
    columns = summary + chart + flow + value
    groups = [("종합", summary), ("차트", chart), ("수급", flow), ("가치평가", value)]
    picks = fixed.head(FROZEN_RULES.max_picks)
    main = (picks[columns], groups) if len(picks) else (
        pd.DataFrame({"안내": ["오늘은 고정(장기보유 조건 + 두 감정사 모두 +)을 통과한 종목이 없습니다 — 사지 않고 기다립니다."]}),
        None,
    )
    return {FIXED_SHEET: main, "고정 통과 전체": (fixed[columns], groups)}


GUIDE_SHEET = "읽는 법"


def _guide_frame(period: str, counts: dict[str, int], picks: list[str], rules: RuleParams = FROZEN_RULES) -> pd.DataFrame:
    """A plain-language guide to this workbook: the rule, the funnel with today's numbers, sheets and columns."""
    rows = [
        ("이 파일", "", ""),
        ("", "기간", f"수급(KRX) {period} — 파일 이름의 시작일~기준일"),
        ("", "오늘의 주 추천", ", ".join(picks) if picks else "없음 — 조건을 만족하는 종목이 없어 사지 않고 기다리는 달"),
        ("뼈대", "", ""),
        ("", "혼돈·고정·촉매", "체에 쌀을 담아 흔들면(혼돈) 돌은 남고 쌀은 빠진다(고정). 더 빨리 흔들면 더 빨리 갈린다(촉매). 흔들림은 늘 있다 — 주가는 늘 움직인다"),
        ("", "고정 = 필수", "내재가치(재무): 10년 장기보유 조건 + 두 감정사 모두 +. 이것만 통과 여부를 가른다(규칙 v3)"),
        ("", "장기보유 조건(v3)", "업종으로는 빼지 않고(버핏처럼) 사이클을 견뎠는지 본다: 10년(자료 최소 7년) 동안 영업적자 0년, 오너어닝이 80% 연도 이상 플러스, ROE 10%·부채비율 100% 미만·10년 평균 영업이익률 7% 중 2개, 재무 주의 신호 없음. 그리고 사고팔 수 있어야 함: 최근 20일 평균 거래대금 5억 원 이상"),
        ("", "저평가(v3)", "두 감정사가 모두 플러스. 각 감정사는 최근 1년과 10년 평균 중 낮은 이익(현금: 오너어닝, 이익: ROE)으로 가치를 매김 — 이익이 줄면 추세 규칙 없이도 저절로 비싸져 빠짐"),
        ("", "촉매 = 가산점", "제값을 찾는 속도를 높일 수 있는 것. 필수가 아니고, 고정을 통과한 종목 안에서 순서만 바꾼다. 노력(수급: 큰돈이 사는 중) / 상황(차트: 추세가 위쪽) / 실적(영업이익 증가)"),
        ("", "고친 점(2026-09-26)", "예전에는 수급을 두 번째 고정점으로 보고 첫 관문(필수)으로 썼음. 수급은 바뀔 수 있어 고정이 아니라 촉매 — 동결 규칙은 비교를 위해 그대로 따로 기록"),
        ("적용 조건", "", ""),
        ("", "이번 실행", "기본값(2026-09-25 동결 규칙)" if rules == FROZEN_RULES else "★ 사용자 조건 — 성과는 동결 규칙과 따로 기록"),
        *[("", ("★ " if value != _show(getattr(FROZEN_RULES, name)) else "") + label, value)
          for (label, value), name in zip(rules.listing(), [f.name for f in fields(rules)])],
        ("원칙", "", ""),
        ("", "한 줄 요약", "스마트머니로 후보를 찾고, 떨어져도 버틸 수 있는(장기보유 조건) + 싼(현금으로 봐도, 이익으로 봐도) 종목만 산다. 없으면 기다린다."),
        ("", "왜 이렇게", "주가는 예측할 수 없다. 스마트머니는 오를 계기(촉매), 장기보유 조건은 버틸 이유, 저평가는 안전마진."),
        ("", "팔 때(고정+촉매)", "목표주가(두 감정사 중 낮은 쪽 적정가)에 닿으면 판다(2026-09-26 사용자 결정). 그 전에 고정이 깨지면(장기보유 조건 탈락) 다시 판단. 주가가 빠진 것만으로는 팔지 않는다"),
        ("", "다시 판단할 때(동결 규칙)", "주가만 보고 팔지 않는다. ① 장기보유 조건이 깨졌을 때(버틸 근거가 ❌로 바뀜) ② 저평가 여유가 −20% 아래로 떨어졌을 때(많이 비싸짐)만 다시 판단한다. 조금 비싸진 것(0 ~ −20%)은 그대로 들고 간다 — 사는 기준(> 0)과 간격을 둬서 잘 오르는 종목을 일찍 팔지 않기 위함"),
        ("오늘 고른 과정", "", ""),
        ("", "① 수급 조건", f"{counts['수급']}종목 — 켜진 조건만: 외국인 순매수 > 0({_show(rules.foreign_buy)}), 기관합계 순매수 > 0({_show(rules.institution_buy)}), 개인 순매수 < 0({_show(rules.individual_sell)})"),
        ("", "② 시가총액", f"{counts['시총']}종목 — {rules.min_market_cap:,.0f}억 원 이상"),
        ("", "③ 수급 상위", f"{counts['상위']}종목 — 수급가격점수 순. 시총 대비 큰손 유입이 크고 주가는 덜 오른 종목이 위"),
        ("", "④ 장기보유 조건", f"{counts['장기보유']}종목 — 5년 흑자·현금 창출·비경기민감(광업·정유·기초화학·철강·조선·건설·해운·항공·반도체·전자부품·디스플레이·2차전지·반도체 장비 제외) + (ROE·저부채·이익률 중 2개) + 주의 신호 없음 + 최근 2년 영업이익 연속 감소 아님"),
        ("", "⑤ 저평가", f"{counts['저평가']}종목 — " + {
            "모두": "현금 감정사와 이익 감정사가 모두 플러스(둘 다 지금 주가보다 가치가 높다고 봄)",
            "하나": "현금 감정사나 이익 감정사 중 하나 이상이 플러스",
            "끔": "저평가 판정 안 함(가격은 보지 않음)",
        }[rules.value_mode]),
        ("", "⑥ 주 추천", f"{len(picks)}종목 — {rules.sort_by} 순, 최대 {rules.max_picks}개. 모자라도 채우지 않음"),
        ("시트", "", ""),
        ("", "고정+촉매 추천", "전 종목(시총 1,000억 이상) 중 고정을 통과한 종목을 촉매 점수(0~8: 수급 상위 30 5점·수급 2점·완전 정배열 1점) 높은 순, 같으면 ROE 순으로 최대 10개. 주 추천(규칙 v3, 2026-09-26 동결) — 이후 기준일로 판단. v2(5년·경기민감 제외·영업이익 2년 감소 탈락)는 성과 기록 '비교군: 고정+촉매 v2'로만"),
        ("", "고정 통과 전체", "고정을 통과한 모든 종목과 붙은 촉매. 촉매 없는 종목도 있음(느리지만 싼 좋은 회사)"),
        ("", "장기보유+저평가 추천", "비교용 동결 규칙(D-V2, 2026-09-25). 위 ①~⑥을 모두 통과한 종목 — 수급을 필수로 쓰는 옛 틀, 비교를 위해 계속 기록"),
        ("", "근접 후보(참고)", "④는 통과했지만 조금 비싼 종목(저평가 여유 −20~0%). 가격이 내려오면 주 추천으로 올라옴 — 대기 명단"),
        ("", "수급+ROE (참고)", "③의 30개 중 ROE 상위 10. 예전 주 추천. 수익은 더 났지만 크게 빠지는 종목도 많았음(비교용)"),
        ("", "D-X 참고", "크게 오른·떨어진 종목의 공통점 5가지(흑자, 120일선 위, 주가 감점 없이 투입률 순, 코스피·코스닥 5개씩)를 적용한 공격형 목록(비교용)"),
        ("", "본질 통과 / 본질 탈락(참고)", "예전 버핏 방식. 수급 순위와 상관없이 장기보유 조건+저평가 종목을 백분위 점수로 줄 세움. 시장을 못 이겨 참고용. 탈락 시트에서 종목별 탈락 이유를 볼 수 있음"),
        ("", "성과 요약 / 성과 추적 상세", "지금까지 모든 실행의 추천 종목이 목표주가에 닿았는지, 며칠 걸렸는지, 닿기 전 얼마나 빠졌는지(주 채점). 1·3·6·12개월 수익률은 보조"),
        ("", "수급 전체 분석 / 가치평가 전체", "모든 후보의 원자료"),
        ("", "조회 오류 / 조회 기준", "가격·재무를 못 가져온 종목, 계산 기준과 자료 출처(자세한 설명)"),
        ("열", "", ""),
        ("", "촉매 점수 / 붙은 촉매", "수급(조건 통과) 2점·수급 상위 30 5점(제1촉매)·완전 정배열(10≥20≥60≥120일선) 1점의 합, 0~8점. 수급 상위는 수급 조건 통과가 전제라 수급이 강하면 7점. 과거 재현(같은 종목·같은 여유끼리)에서 6개월 안 적정가 도달을 뚜렷이 높인 건 수급뿐(+10%p), 차트는 약한 플러스, 실적 개선은 효과 없어 뺌"),
        ("", "버틸 근거", "✅ 장기보유+저평가: 떨어져도 들고 갈 근거 있음 / ⚠️ 장기보유만(비쌈): 좋은 회사지만 비쌈 / ❌ 해당 없음: 장기보유 조건 미달"),
        ("", "수급 백분위(전체)", "그날 후보 전체 중 스마트머니 강도 위치. 100에 가까울수록 강함"),
        ("", "가치 백분위(전체)", "그날 후보 전체 중 싼 정도 위치(저평가 여유 기준). 100에 가까울수록 쌈"),
        ("", "저평가 여유(%)", "현금 감정사와 이익 감정사 중 낮은 쪽. 플러스면 둘 다 싸다고 본 것 → 주 추천 조건"),
        ("", "현금 감정사(%)", "보수적 오너어닝 가치(할인율 11%·성장률 2%) + 회사가 가진 순현금. 오너어닝에서는 현금 이자수익을 빼서 현금을 두 번 세지 않음. 순현금이 없으면 약 30% 안전마진이 들어 있는 셈"),
        ("", "이익 감정사(%)", "RIM: 5년 평균 ROE로 번 이익이 매년 10%씩 평범해진다고 보고 매긴 적정 PBR ÷ 현재 PBR"),
        ("", "현금·이익 적정주가(원)", "현재 주가 × (1 + 각 감정사 상승여력). 두 값 사이가 대략적인 적정주가 범위"),
        ("", "아래 ①~⑤", "참고용(판정에는 안 씀). 2026-09-25 한때 다섯 개 평균을 썼지만 비슷한 식이 여러 표를 가져 후하게 쏠려서 바꿈"),
        ("", "  ① 상승여력", "기본: 5년 평균 오너어닝(실제로 남는 현금)을 할인율 10%·성장률 3%로 할인"),
        ("", "  ② 보수적 상승여력", "①을 할인율 11%·성장률 2%로 더 깐깐하게"),
        ("", "  ③ 순현금 반영", "① + 회사가 가진 순현금(현금 − 차입금). 결제대행처럼 고객 돈이 섞이는 회사는 계산 안 함"),
        ("", "  ④ RIM", "잔여이익모델(감쇠 없음): 주당순자산 × 5년 평균 ROE ÷ 10%. 높은 ROE가 영원히 간다고 봐서 후함"),
        ("", "  ⑤ 그레이엄", "그레이엄 넘버: √(22.5 × 정상 EPS × 주당순자산), 정상 EPS = 주당순자산 × 5년 평균 ROE. 대체로 후한 편"),
        ("", "ROE(%)", "최근 12개월 순이익 ÷ 평균 자본. 돈을 얼마나 잘 버는지"),
        ("", "120일선 위", "기준일 종가가 최근 120거래일 평균 이상인지(반년 추세). D-X에서만 조건으로 씀"),
        ("", "수급가격점수", "투입률 × (100 − 기간 주가변동률)² ÷ 100. 큰손은 샀는데 주가는 덜 오를수록 높음"),
        ("", "투입률(%)", "(외국인 + 기관합계 + 개인 매도분) ÷ 시가총액 × 100"),
        ("규칙 이름", "", ""),
        ("", "읽는 법", "README·비교 도구(후보공식_비교 파일)에서 쓰는 이름. 시트와 연결된 것은 [ ]로 표시. 결과는 2026-09-25 과거 재현 기준"),
        ("", "A 수급만 상위 10", "[성과 기록 '수급만 상위 10'] 수급가격점수 상위 10개. 가끔 크게 벌지만 절반 이상 시장에 짐 — 사전 등록"),
        ("", "D 수급 상위 30 → ROE 상위 10", "[수급+ROE (참고)] 수익은 가장 좋았고 표본 외(2025년)에서도 확인 — 사전 등록. 대신 3개월 −20% 이하 종목 18%"),
        ("", "E 본질 통과", "[본질 통과] 버핏 방식. 장기보유 조건+저평가를 전 후보에 걸고 백분위로 순위. 손실은 작지만 시장을 못 이김 — 사전 등록"),
        ("", "필터로 만드는 법", "A = 장기보유 전부 끔·선택 조건 0·저평가 끔·정렬 수급 순 / D = 같은 설정에 정렬 ROE / "
                               "D-Q = 기본값에서 저평가만 끔 / 가치 먼저 = 수급 상위를 999로·정렬 수급 순 / D-V2 = 기본값"),
        ("", "D-V2 (지금 주 추천)", "[장기보유+저평가 추천] 수급 상위 30 → 장기보유 조건 → 현금·이익 감정사 모두 > 0 → ROE 순. 과거 재현 표본(25개)에서는 크게 빠진 종목이 없었음, 수익은 D보다 덜할 수 있음 — 2026-09-25 등록"),
        ("", "D-V평균 / D-V", "D-V2의 전 버전: 다섯 감정사 평균 > 0 / 기본 상승여력 하나 > 0. 평균이 후한 식에 끌리고 하나로는 안전마진이 없어서 바꿈"),
        ("", "D-X", "[D-X 참고] 상·하위 종목 공통점 5가지 조합. 3~6개월 손실은 D보다 작고 12개월은 D가 나음 — 2026-09-25 등록"),
        ("", "D-T0 / D-M", "D에서 120일선 아래만 빼기(빈자리 안 채움) / 코스피·코스닥 5개씩. 큰 손실은 줄지만 보통 성과는 비슷 — 2026-09-25 등록"),
        ("", "D-Q", "D-V에서 저평가 조건을 뺀 것(장기보유 조건만). D보다 크게 못함 → 좋은 회사도 비싸게 사면 안 된다는 근거"),
        ("", "D-V전체", "장기보유+저평가를 전 후보에 먼저 걸고 수급 순. 크게 못함 → 수급이 첫 관문이어야 한다는 근거(가치 함정)"),
        ("", "B / C / A2", "A에서 위험 종목 제외 / 최근 흑자만 / 재무 있는 종목만. 참고용 진단"),
        ("", "F / G / H", "시장이 20·60일선 위면 A, 아래면 E로 바꾸는 규칙. 효과 없어 폐기"),
        ("", "I / J", "A를 코스피·코스닥 5개씩 / 위험 제외 후 5개씩. 효과 없음"),
        ("", "D20 / D50 / K / L / O", "D의 후보 폭 20·50개 / ROE 하위·중간 10 / 상위 30 전체. ROE 상위가 실제로 효과가 있는지 확인용"),
        ("", "D-C / D-R / D-CR / D-T", "D에서 경기민감 제외 / 최근 급등 제외 / 둘 다 / 120일선 아래 제외 후 채움. 효과 불분명"),
        ("", "D-ROA / D-RR", "ROE 대신 ROA / ROE·ROA 순위 합. D보다 못함 → ROE 단독 유지"),
        ("", "D-V근접 / D-V상승여력순 / D-V수급순", "저평가 기준 −20%로 완화 / 최종 정렬만 바꿈. 결과 거의 같음"),
        ("주의", "", ""),
        ("", "추정치", "적정주가·상승여력은 과거 5년 현금흐름에 가정을 얹은 추정. 반도체처럼 경기를 타는 회사는 호황기 숫자가 섞일 수 있음"),
        ("", "검증 상태", "주 추천 규칙은 2026-09-25에 정함. 과거 재현에서는 크게 빠지는 종목이 드물었지만, 진짜 성적은 그 뒤 기준일로 판단"),
    ]
    return pd.DataFrame(rows, columns=["구분", "항목", "설명"])


def _v9_guide() -> pd.DataFrame:
    """추천 결과 파일의 '읽는 법' — 지금 기본 전략(v9)만 설명(옛 전략 설명은 HISTORY.md·기록/검증기록)."""
    rows = [
        ("이 파일", "", ""),
        ("", "v9 가치 추천", "지금 기본 전략의 추천. 위에서부터 최대 10개. 현재가 / 사는 선(목표주가) / 1차 매도가(절반) / 2차 매도가(나머지 절반)"),
        ("", "가치평가 전체 · 수급 전체 분석", "그날 종목별 계산 원자료(전략 관리 창의 시험 실행·불러온 전략이 이 표를 씀). 조회 오류·조회 기준은 자료 출처와 못 가져온 종목"),
        ("v9 규칙", "", ""),
        ("", "고정 조건", "시총 1,000억↑ · 금융업 제외 · 10년(최소 7년) 영업적자 0년 · 오너어닝 80% 연도 이상 플러스 · ROE 10%(80% 연도)·부채 100% 미만·10년 평균 영업이익률 7% 중 2개 · 재무 주의 신호 없음 · 20일 평균 거래대금 5억↑ · 현금·이익 감정사 모두 +"),
        ("", "제외", "해외 법인·중국 기업, 영업이익이 계속 줄어드는 회사(최근이 3년 전보다 낮고 직전 해보다도 낮을 때만)"),
        ("", "순서", "저PER 순위 + 고ROE 순위의 합이 작은 순. 기술·게임·정책 업종이면서 이익이 크게 출렁이면 뒤로. 최대 10개"),
        ("", "사는 선 · 파는 선", "사는 선 = 두 감정사 중 낮은 쪽 적정가(목표주가, 넘으면 추가 매수 중단). 1차 매도가 = 10년 평균 오너어닝 × 14.7 + 순현금(절반 매도), 2차 매도가 = 오너어닝 수익률 4%(25배) 가격(나머지 절반 매도). 고정 조건이 깨지면 남은 것도 판다"),
        ("열", "", ""),
        ("", "영업이익 증가율(%)", "올해 누적 영업이익 ÷ 작년 같은 기간 − 1. −20% 이하면 텔레그램 추천에 경고(⚠)가 붙음 — 연간 재무에는 아직 반영되지 않은 최근 실적 급감 확인용"),
        ("", "실적 경고", "추천일 이전 공개된 연결재무 기준 최근 두 분기 연속 매출과 영업이익률이 전년 동기보다 모두 낮으면 참고 표시. 자료 부족이면 그렇게 표시하며 매수·순위 판단에는 쓰지 않음."),
        ("", "1차·2차 매도가까지(%)", "현재가에서 그 가격까지 오르거나 내려야 하는 비율"),
        ("주의", "", ""),
        ("", "추정치", "적정가는 과거 10년 현금흐름에 가정을 얹은 추정. 자세한 사용법은 사용법.md, 규칙·검증 기록은 README.md·HISTORY.md"),
    ]
    return pd.DataFrame(rows, columns=["구분", "항목", "설명"])


def _style_guide(sheet) -> None:
    section = PatternFill("solid", fgColor=GROUP_COLORS["종합"])
    for column, width in (("A", 16), ("B", 26), ("C", 110)):
        sheet.column_dimensions[column].width = width
    for row in sheet.iter_rows(min_row=1):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if row[0].row == 1 or row[0].value:
            for cell in row:
                cell.font = Font(bold=True)
                cell.fill = section


def _append_excluded(sheet, excluded: pd.DataFrame, small_caps: int) -> None:
    """List the excluded candidates under the picks, a few rows down, with the reason for each."""
    start = sheet.max_row + 3
    title = sheet.cell(
        row=start,
        column=1,
        value=(
            f"제외된 종목 {len(excluded)}개 — 수급가격점수 높은 순 (자세한 지표는 '본질 탈락(참고)' 시트). "
            f"이와 별도로 시가총액 {MIN_MARKET_CAP / 1e8:,.0f}억 원 미만 {small_caps}개는 후보 선정 전에 제외"
        ),
    )
    title.font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor=GROUP_COLORS["조회 정보"])
    for offset, column in enumerate(excluded.columns, start=1):
        cell = sheet.cell(row=start + 1, column=offset, value=column)
        cell.font = Font(bold=True)
        cell.fill = header_fill
    for row_offset, values in enumerate(excluded.itertuples(index=False), start=2):
        for offset, value in enumerate(values, start=1):
            cell = sheet.cell(row=start + row_offset, column=offset, value=None if pd.isna(value) else value)
            if excluded.columns[offset - 1] == "상승여력(%)":
                cell.number_format = "0.0"
            elif excluded.columns[offset - 1] == "수급가격점수":
                cell.number_format = NUMBER_FORMATS["수급가격점수"]


# The one window (2026-09-26, user design): a strategy is chosen once and shared by the two buttons —
# 추천 (its picks on a day) and 검증 (how its picks did over past months) — plus 종목 분석 for one stock.
# Data is fetched by whichever button needs it; keys live in the 설정 window.
STRATEGIES = {
    # shown name: (performance-record group, result sheet or None, what it is)
    "v3 고정+촉매 (이전 주 추천)": (GROUP_FIXED, FIXED_SHEET,
        "전 종목 중 고정(10년 영업적자 0년·오너어닝·선택 2개·주의 신호 없음·거래대금 5억 원↑ + 두 감정사 모두 +)을 통과한 종목을 "
        "촉매 점수(수급 상위 30 5점·수급 2점·완전 정배열 1점) 순으로 최대 10개. 목표주가에 닿으면 판다."),
    "v9 가치 (주 추천)": (GROUP_V9, "v9 가치 추천",
        "v3 고정을 통과한 종목에서 해외 법인·중국 기업과 영업이익이 계속 줄어드는 종목(3년 전보다 낮고 직전 해보다도 낮음, 회복 중이면 통과)을 빼고, "
        "저PER 순위 + 고ROE 순위 합으로 최대 10개(촉매 없음). 기술·게임·정책 업종이면서 이익이 출렁이면 뒤로. 사업 태그(기록/종목태그.csv)는 참고 표시만. "
        "목표주가 = 추가 매수 중단 선. 1차 매도가(보통 적정가, 10년 평균 오너어닝 × 약 14.7 + 순현금, 지배주주 몫)에서 절반, "
        "2차 매도가(오너어닝 수익률 4% = 25배 + 순현금)에서 나머지 절반을 판다. 성과 기록의 목표 = 1차 매도가."),
    "v7 가치 (이전 주 추천, 3년 전보다 낮으면 제외)": (GROUP_V7, "v9 가치 추천",
        "v9과 같은 규칙인데 이익 추세 제외를 '3년 전보다 낮기만 하면'으로 한 버전(회복 중인 회사도 뺌). 2026-10-03 전까지 기록만 남아 있음."),
    "v5 가치 (이전 주 추천, 반반 매도)": (GROUP_V5, "v9 가치 추천",
        "v9에서 해외 법인·이익 추세 제외를 뺀 규칙(고정·순서·반반 매도). 2026-10-03 전까지 기록만 남아 있음."),
    "v4 가치 (이전 주 추천, 1차에서 전부 매도)": (GROUP_V4, "v9 가치 추천",
        "v5와 같은 추천(순서·고정 같음), 파는 선만 보통 적정가에 전부 매도. 2026-10-03 전까지 기록만 남아 있음."),
    "사용자 조건 (D-V2 변형)": (GROUP_CUSTOM, "장기보유+저평가 추천", "D-V2의 조건을 '조건 보기·수정'에서 바꿔 돌림. 성과는 따로 기록."),
    "고정 통과 전체 (촉매 무시)": (GROUP_FIXED_ALL, "고정 통과 전체", "v3 고정을 통과한 모든 종목 — 촉매 순서가 도움이 되는지 비교하는 기준."),
    "v2 고정+촉매 (5년·업종 제외)": (GROUP_FIXED_V2, None, "v3 직전 규칙: 5년 판정, 경기민감 업종 제외, 영업이익 2년 감소 탈락."),
    "D-V2 장기보유+저평가 (수급 필수)": (GROUP_MAIN, "장기보유+저평가 추천", "2026-09-25 동결 규칙: 수급 상위 30 안에서만 장기보유 조건 + 두 감정사."),
    "D 수급+ROE (수급 상위 30 중 ROE 상위 10)": (GROUP_ROE, "수급+ROE (참고)", "수급가격점수 상위 30 → ROE 상위 10."),
    "D-X 공격형 (흑자·상승 추세 종목을 수급 순으로, 시장별 ROE 상위)": (GROUP_DX, "D-X 참고", "흑자·120일선 위 → 투입률 상위 30 → 코스피·코스닥 ROE 상위 5씩."),
    "E 본질 통과 (수급 후보 중 버핏식 우량·저평가, 수급·가치 균형 순)": (GROUP_PICKS, "본질 통과", "수급 후보 중 버핏 게이트 + 상승여력 > 0, 최종점수 순."),
    "A 수급만 상위 10": (GROUP_SUPPLY_ONLY, None, "수급가격점수 상위 10 — 가장 단순한 비교 기준."),
}
DEFAULT_STRATEGY = "v9 가치 (주 추천)"  # 2026-10-03 v7에서 이익 추세 제외를 '계속 줄어드는 회사만'으로 → v9 (v6 태그는 불채택)
RULE_TAG = "v3 (2026-09-26: 10년 고정·거래대금 5억·촉매 5/2/1)"  # frozen 2026-09-26; written into 조회 기준 and results are reused only when it matches — keep the text
DART_KEY_PATH = Path("설정") / "opendart" / "api_key.dpapi"  # keys under 설정/ (2026-09-26)
# The performance record — the one thing that cannot be rebuilt — under 기록/ (2026-09-26).
HISTORY_PATH = Path("기록") / "추천기록.csv"


class _Relay:
    """Stands in for the window while 검증 runs 추천 day by day: progress goes to the window, each
    day's done/error is kept for the loop."""

    def __init__(self, window: "App") -> None:
        self.window, self.results = window, []
        self.events = self

    def put(self, event: tuple) -> None:
        if event[0] in ("done", "error"):
            self.results.append(event)
        else:
            self.window.events.put(event)


# Results made from this run time on already follow the current rules (v3 final), even those made
# before 규칙 버전 was written into 조회 기준.
RULES_SINCE = "20260926_183000"
# output/ by kind (2026-09-26, user request): 추천 results, 종목분석, and 검증 reports with the past-date
# results made for them (and by rerun.py) under 검증/기준일별.
# 2026-10-04: 사용자가 열어 보는 엑셀(추천·종목분석·검증 보고서)은 맨 위 폴더의 export 로, 검증용 날짜별 파일(백테스트 원자료)은 프로그램 안 output 에 둔다.
from smartmoney.paths import data_dir, export_dir

EXPORT_DIR = export_dir()
RECOMMEND_DIR = EXPORT_DIR / "추천"
DIAGNOSE_DIR = EXPORT_DIR / "종목분석"
REPORT_DIR = EXPORT_DIR / "검증"
VALIDATION_DIR = Path("output") / "검증" / "기준일별"
_OLD_RESULT_DIRS = (Path("output"), Path("output") / "검증용")  # where results were kept before


def result_files() -> list[Path]:
    """Every 추천 result wherever it is kept (older runs first)."""
    folders = (RECOMMEND_DIR, VALIDATION_DIR, *_OLD_RESULT_DIRS)
    found = [path for folder in folders for pattern in ("스마트머니_분석_*~*_실행*.xlsx", "추천종목_*기준*.xlsx")
             for path in folder.glob(pattern)]
    return sorted(found, key=lambda path: path.stat().st_mtime)


def result_day(path: Path) -> str | None:
    """기준일 (YYYYMMDD) of a result, from either name: 추천종목_2026-09-22기준 or …~20260922_실행…."""
    match = re.search(r"추천종목_(\d{4})-(\d{2})-(\d{2})기준", path.name) or re.search(r"~(\d{4})(\d{2})(\d{2})_실행", path.name)
    return "".join(match.groups()) if match else None


def save_replacing(write, path: Path) -> Path:
    """Write through a side file and swap it in, so one name per day is kept (user request 2026-09-26);
    a file open in Excel cannot be replaced, which is said plainly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"~저장중_{path.name}")
    write(temp)
    try:
        temp.replace(path)
    except PermissionError:
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"'{path.name}' 파일이 엑셀에서 열려 있어 새 결과로 바꾸지 못했습니다. 엑셀에서 닫고 다시 눌러 주세요.") from None
    return path


def current_results() -> dict[str, Path]:
    """기준일 (YYYYMMDD) → the newest result made under the current rules (user-rule files aside)."""
    found: dict[str, Path] = {}
    for path in result_files():
        day = result_day(path)
        if not day or "사용자조건" in path.name or path.name.startswith("~"):
            continue
        stamp = re.search(r"_실행(\d{8}_\d{6})", path.name)
        current = bool(stamp) and stamp.group(1) >= RULES_SINCE
        if not current:
            try:
                current = bool((pd.read_excel(path, "조회 기준")["값"].astype(str) == RULE_TAG).any())
            except Exception:
                current = False
        if current:
            try:  # a run cut short by the OpenDART limit has no valuation — not reusable
                from openpyxl import load_workbook

                workbook = load_workbook(path, read_only=True)
                try:
                    current = "가치평가 전체" in workbook.sheetnames
                finally:
                    workbook.close()
            except Exception:  # still being written, or damaged
                current = False
        if current:
            found[day] = path
    return found


def month_days(first: str, last: str) -> tuple[list, int]:
    """One 기준일 per month from `first` to `last` (YYYYMM), up to yesterday: a day that already has a
    result under the current rules if the month has one (so it is reused), else the month's last
    market day. Returns the days and how many of them are reused."""
    start, end = first[:6] + "01", last[:6] + "31"
    days = kis.trading_days(start, min(end, (datetime.now().date() - timedelta(days=1)).strftime("%Y%m%d")))
    made = current_results()
    by_month: dict[str, str] = {}
    for day in days:
        by_month[day[:6]] = day
    reused = 0
    for month in by_month:
        existing = sorted(day for day in made if day[:6] == month)
        if existing:
            by_month[month], reused = existing[-1], reused + 1
    return [datetime.strptime(day, "%Y%m%d").date() for day in sorted(by_month.values())], reused


def validation_report(strategy: str, days: list, detail: pd.DataFrame) -> Path:
    """The 검증 workbook: the strategy beside 고정 통과 전체 and the market, overall and by 기준일."""
    group = STRATEGIES[strategy][0]
    wanted = {f"{day:%Y-%m-%d}" for day in days}
    detail = detail.assign(전략=detail["그룹"].str.replace(r" \(.*\)$", "", regex=True))
    detail = detail.loc[detail["기준일"].astype(str).isin(wanted)]

    def summary(rows: pd.DataFrame) -> dict:
        scored = rows.loc[rows["상태"].isin(["도달(매도)", "보유 중"])]
        reached = scored["상태"] == "도달(매도)"
        out = {
            "추천 건수": len(rows), "기준일 수": rows["기준일"].nunique(),
            "목표 있는 건수": len(scored), "목표까지 평균(%)": scored["목표까지(%)"].mean(),
            "목표 도달률(%)": reached.mean() * 100 if len(scored) else None,
            "도달까지 일수 중앙값": scored.loc[reached, "도달까지 일수"].median(),
            "결과 수익률 평균(%)": scored["결과 수익률(%)"].mean(),
            "결과 수익률 중앙값(%)": scored["결과 수익률(%)"].median(),
            "못 간 종목 평균(%)": scored.loc[~reached, "결과 수익률(%)"].mean(),
            "도달 전 최저 중앙값(%)": scored["도달 전 최저(%)"].median(),
        }
        for months in (3, 6, 12):
            column = f"{months}개월 수익률(%)"
            if column in rows:
                out[f"{months}개월 수익률 평균(%)"] = rows[column].mean()
                out[f"{months}개월 시장 대비(%p)"] = rows[f"{months}개월 초과수익률(%)"].mean()
                out[f"{months}개월 −20% 이하 비율(%)"] = (rows[column] <= -20).mean() * 100 if rows[column].notna().any() else None
        return out

    compare = [strategy] + [name for name in (DEFAULT_STRATEGY, "v7 가치 (이전 주 추천, 3년 전보다 낮으면 제외)",
                                              "v5 가치 (이전 주 추천, 반반 매도)",
                                              "v4 가치 (이전 주 추천, 1차에서 전부 매도)",
                                              "v3 고정+촉매 (이전 주 추천)", "고정 통과 전체 (촉매 무시)") if name != strategy]
    table = pd.DataFrame(
        [{"전략": name, **summary(detail.loc[detail["전략"] == STRATEGIES[name][0]])} for name in compare]
    )
    mine = detail.loc[detail["전략"] == group]
    by_day = pd.DataFrame([{"기준일": day, **summary(rows)} for day, rows in mine.groupby("기준일")])
    guide = pd.DataFrame({"안내": [
        f"전략: {strategy} — {STRATEGIES[strategy][2]}",
        f"기간: {min(days):%Y-%m-%d} ~ {max(days):%Y-%m-%d}, 매달 마지막 거래일 {len(days)}개. 각 기준일은 그날 알 수 있던 자료만으로 다시 만든 추천.",
        "채점: 목표주가(살 때 두 감정사 중 낮은 쪽 적정가)에 닿으면 판 것으로 봄. 결과 수익률 = 도달했으면 그 종가, 아니면 현재가.",
        "주의: 결과를 보고 규칙을 고치면 과거에만 맞는 규칙이 된다. 상장폐지 종목이 빠져 있어 과거가 조금 좋게 나올 수 있다.",
    ]})
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / f"전략검증_{strategy.split(' ')[0]}_{min(days):%Y%m}~{max(days):%Y%m}_실행{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        # 한눈에(2026-09-27 사용자: 20개 넘는 열에서 수익률·못 간 종목을 찾기 어려움) — 핵심 5개만, 맨 앞 시트
        easy = pd.DataFrame({
            "전략": table["전략"],
            "결과 수익률 평균(%)": table.get("결과 수익률 평균(%)"),
            "목표에 못 간 종목 평균(%)": table.get("못 간 종목 평균(%)"),
            "목표 도달률(%)": table.get("목표 도달률(%)"),
            "도달까지 걸린 날(중앙값)": table.get("도달까지 일수 중앙값"),
            "3개월 −20% 이하 비율(%)": table.get("3개월 −20% 이하 비율(%)"),
            "추천 건수": table.get("추천 건수"),
            "기준일 수": table.get("기준일 수"),
        })
        easy.round(1).to_excel(writer, "한눈에", index=False)
        pd.DataFrame({"읽는 법": [
            "결과 수익률 = 목표(파는 선)에 닿은 종목은 판 가격, 못 간 종목은 지금 가격으로 계산한 수익률의 평균.",
            "목표에 못 간 종목 평균 = 아직 파는 선에 못 간 종목들의 지금 수익률 평균(마이너스면 물려 있는 것).",
            "목표 도달률 = 파는 선에 닿은 비율. v4~v9은 파는 선이 멀어(보통 적정가) 낮게 나오는 게 정상. "
            "v5·v7·v9은 기록상 목표가 1차 매도가라, 2차 매도가(나머지 절반)는 기록에 안 들어가 v4와 숫자가 같음.",
            "3개월 −20% 이하 비율 = 산 뒤 3개월 안에 20% 넘게 빠진 추천의 비율(크게 깨진 정도).",
            "기준일이 적거나(예: 3개) 산 지 몇 달 안 됐으면 판단하지 말 것 — 주가는 짧게 보면 혼돈.",
        ]}).to_excel(writer, "한눈에", index=False, startrow=len(easy) + 3)
        writer.sheets["한눈에"].column_dimensions["A"].width = 34
        table.round(2).to_excel(writer, "요약", index=False)
        guide.to_excel(writer, "요약", index=False, startrow=len(table) + 3)
        by_day.round(2).to_excel(writer, "기준일별", index=False)
        mine.to_excel(writer, "종목별", index=False)
        for sheet in writer.sheets.values():
            for column in sheet.columns:
                sheet.column_dimensions[column[0].column_letter].width = 16
    return out


def post_save_ai_review(output: Path, ai_options: tuple[str, str], end, valuation, progress=None) -> tuple[str, Path]:
    """Append detailed, evidence-backed financial checks to the friendly v9 workbook."""
    source = None
    provider = model_label = model = None

    def renamed_path() -> Path:
        from smartmoney.ai_review import ai_file_suffix
        target = output.with_name(f"{output.stem}{ai_file_suffix(provider, model)}{output.suffix}")
        if target != output:
            os.replace(output, target)
        return target

    def rename_failure(note: str, exc: BaseException) -> tuple[str, Path]:
        message = "파일 이름에 AI 모델을 붙이지 못했습니다. 엑셀 파일을 닫고 다시 실행하세요."
        log_error("AI 파일 이름 변경", RuntimeError(f"{message}: {exc}"))
        return f"{note} {message}: {exc}", output

    try:
        from smartmoney.ai_review import MODELS, append_review_sheet
        provider, model_label = ai_options
        models = MODELS[provider]
        model = models.get(model_label, next(iter(models.values())))
        with pd.ExcelFile(output) as workbook:
            source = pd.read_excel(workbook, sheet_name="v9 가치 추천", dtype={"종목코드": str})
        source["기준일"] = f"{end:%Y-%m-%d}" if end else "자료 없음"
        if valuation is not None and {"종목코드", "재무제표 기준"}.issubset(valuation.columns):
            valuation = valuation.copy()
            valuation["종목코드"] = valuation["종목코드"].astype(str).str.zfill(6)
            source["종목코드"] = source["종목코드"].astype(str).str.zfill(6)
            by_code = valuation.drop_duplicates("종목코드").set_index("종목코드")
            review_fields = (
                "재무제표 기준", "사업연도", "보고서코드", "시장", "현재종가(원)", "PER(배)", "PBR(배)",
                "ROE(%)", "5년 평균 ROE(%)", "5년 평균 영업이익률(%)", "부채비율(%)", "순현금(억원)",
                "오너어닝(5년 평균, 억원)", "오너어닝(10년 평균, 억원)", "오너어닝(최근 1년, 억원)",
                "10년 평균 ROE(%)", "최근 ROE(연간, %)", "10년 평균 영업이익률(%)", "영업이익 증가율(%)",
                "현금 감정사 v3(%)", "주의 신호", "장기 연수", "장기 체크(10년)", "가치 판단",
            )
            for column in review_fields:
                if column in by_code.columns:
                    mapped = source["종목코드"].map(by_code[column])
                    if column in source:
                        source[column] = source[column].where(source[column].notna(), mapped)
                    else:
                        source[column] = mapped
            source["재무제표 기준"] = source.get("재무제표 기준", pd.Series(index=source.index, dtype=object)).fillna("자료 없음")

            # v9's ranking run has already read and cached these annual statements for its
            # trend checks. Include the latest six available years as dated review evidence.
            try:
                from smartmoney.diagnose import _ten_years
                review_key = load_api_key(DART_KEY_PATH)
                annual_history = {}
                fields = ("매출(억원)", "영업이익(억원)", "순이익(억원)", "영업이익률(%)", "ROE(%)",
                          "영업활동현금흐름(억원)", "오너어닝(억원)")
                for code in source["종목코드"]:
                    if code not in by_code.index:
                        continue
                    meta = by_code.loc[code]
                    if isinstance(meta, pd.DataFrame):
                        meta = meta.iloc[0]
                    try:
                        fiscal_year = int(meta.get("사업연도"))
                        report_value = meta.get("보고서코드")
                        report_code = str(int(report_value)) if pd.notna(report_value) else "11011"
                        annual_year = fiscal_year if report_code == "11011" else fiscal_year - 1
                        basis = str(meta.get("재무제표 기준") or "")
                        history = _ten_years(review_key, code, annual_year, basis)
                        year_rows = []
                        if len(history):
                            for _, annual_row in history.sort_values("사업연도").tail(6).iterrows():
                                year = int(annual_row["사업연도"])
                                item = {"사업연도": year}
                                for field in fields:
                                    value = annual_row.get(field)
                                    if pd.notna(value):
                                        item[f"{year} {field}"] = round(float(value), 3)
                                year_rows.append(item)
                        annual_history[code] = year_rows
                    except (KeyError, TypeError, ValueError, OSError):
                        annual_history[code] = []
                source["검토용 연도별 재무"] = source["종목코드"].map(annual_history).apply(lambda value: value if isinstance(value, list) else [])
            except Exception:
                source["검토용 연도별 재무"] = [[] for _ in range(len(source))]
        failures = append_review_sheet(output, source, provider, model, progress=progress)
        if failures:
            note = f"AI 검토 일부 실패: {len(failures)}개 종목을 자료 부족으로 표시했습니다."
            log_error("AI 검토 일부 묶음", RuntimeError(note + "\n" + "\n".join(failures)))
        else:
            note = "AI 검토 시트를 추가했습니다."
        try:
            return note, renamed_path()
        except OSError as exc:
            return rename_failure(note, exc)
    except Exception as exc:
        log_error("AI 검토", exc)
        if isinstance(exc, PermissionError):
            message = "엑셀 파일을 닫고 다시 실행하세요. AI 검토 시트를 저장하지 못했습니다."
            return f"{message} ({exc})", output
        if source is not None and provider and model:
            try:
                from smartmoney.ai_review import append_review_sheet
                append_review_sheet(output, source, provider, model,
                                    failure_reason=f"{type(exc).__name__}: {exc}")
                note = ("AI 검토 호출 또는 응답 검증에 실패했습니다. 원인은 AI 검토 시트에 표시했습니다. "
                        f"({type(exc).__name__}: {exc})")
                try:
                    return note, renamed_path()
                except OSError as rename_exc:
                    return rename_failure(note, rename_exc)
            except Exception as sheet_exc:
                log_error("AI 검토 실패 안내 시트", sheet_exc)
                return (f"AI 검토 실패: {type(exc).__name__}: {exc} / 상태 시트 기록 실패: {type(sheet_exc).__name__}: {sheet_exc}", output)
        return f"AI 검토 실패: {type(exc).__name__}: {exc}", output


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("스마트머니 분석")
        root.geometry("720x510")
        root.minsize(680, 490)
        self.events: queue.Queue[tuple] = queue.Queue()
        self.custom_window = None
        self.rule_vars: dict[str, tk.Variable] = {}
        body = ttk.Frame(root, padding=18)
        body.pack(fill="both", expand=True)

        top = ttk.Frame(body)
        top.pack(fill="x")
        ttk.Label(top, text="스마트머니 분석", font=("맑은 고딕", 16, "bold")).pack(side="left")
        ttk.Button(top, text="설정", command=self.open_settings).pack(side="right")
        ttk.Button(top, text="전략 기록", command=self.open_strategy_record).pack(side="right")
        ttk.Label(
            body, text="v9 가치 — 10년 안 망한 튼튼한 회사 중 싼 순으로 사고, 1차·2차 매도가에서 반반 판다. 수급·차트·시장 국면은 규칙에 쓰지 않는다.",
            wraplength=700,
        ).pack(anchor="w", pady=(4, 12))

        strategy = ttk.LabelFrame(body, text="전략", padding=10)
        strategy.pack(fill="x")
        self.strategy = tk.StringVar(value=DEFAULT_STRATEGY)
        pick_row = ttk.Frame(strategy)
        pick_row.grid(row=0, column=0, columnspan=2, sticky="w")
        self.strategy_box = ttk.Combobox(pick_row, textvariable=self.strategy, values=self._dropdown_values(), state="readonly", width=46)
        self.strategy_box.pack(side="left")
        self.strategy_box.bind("<<ComboboxSelected>>", self._update_ai_controls)
        ttk.Label(pick_row, text="← v9 + 전략 관리에서 활성화한 전략들", foreground="gray").pack(side="left", padx=8)
        ttk.Button(strategy, text="전략 관리", command=self.manage_strategies).grid(row=0, column=2)
        ttk.Label(strategy, text="기준일", width=9).grid(row=1, column=0, sticky="w", pady=(10, 0))
        self.as_of = tk.StringVar(value=f"{datetime.now():%Y%m%d}")
        day_row = ttk.Frame(strategy)
        day_row.grid(row=1, column=1, sticky="w", pady=(10, 0))
        ttk.Entry(day_row, textvariable=self.as_of, width=11).pack(side="left")
        ttk.Label(day_row, text="이 날 기준으로 추천 (오늘이면 가장 최근 거래일)").pack(side="left", padx=6)
        from smartmoney.ai_review import MODELS
        self.ai_review = tk.BooleanVar(value=False)
        self.ai_provider = tk.StringVar(value="Codex")
        self.ai_model = tk.StringVar(value="GPT-6 Luna")
        self.ai_review_check = ttk.Checkbutton(strategy, text="AI 검토 (v9 추천·종목 분석)", variable=self.ai_review,
            command=self._update_ai_controls)
        self.ai_review_check.grid(row=3, column=0, sticky="w", pady=(8, 0))
        ai_controls = ttk.Frame(strategy)
        ai_controls.grid(row=3, column=1, sticky="w", pady=(8, 0))
        self.ai_provider_box = ttk.Combobox(ai_controls, textvariable=self.ai_provider, values=tuple(MODELS), state="readonly", width=14)
        self.ai_provider_box.pack(side="left")
        self.ai_model_box = ttk.Combobox(ai_controls, textvariable=self.ai_model, values=tuple(MODELS[self.ai_provider.get()]), state="readonly", width=16)
        self.ai_model_box.pack(side="left", padx=(8, 0))
        self.ai_provider_box.bind("<<ComboboxSelected>>", self._ai_provider_changed)
        self.ai_provider_confirmed: set[str] = set()
        self._update_ai_controls()
        self.recommend_button = ttk.Button(strategy, text="추천", command=self.recommend, width=12)
        self.recommend_button.grid(row=1, column=2, pady=(10, 0))
        ttk.Label(strategy, text="검증 기간", width=9).grid(row=2, column=0, sticky="w", pady=(8, 0))
        period = ttk.Frame(strategy)
        period.grid(row=2, column=1, sticky="w", pady=(8, 0))
        self.from_month = tk.StringVar(value=f"{_subtract_months(datetime.now().date(), 12):%Y%m}")
        self.to_month = tk.StringVar(value=f"{datetime.now():%Y%m}")
        ttk.Entry(period, textvariable=self.from_month, width=8).pack(side="left")
        ttk.Label(period, text="~").pack(side="left", padx=4)
        ttk.Entry(period, textvariable=self.to_month, width=8).pack(side="left")
        ttk.Label(period, text="이 기간의 과거 성적 (연월)").pack(side="left", padx=6)
        verify_row = ttk.Frame(strategy)
        verify_row.grid(row=2, column=2, pady=(8, 0))
        self.validate_button = ttk.Button(verify_row, text="검증", command=self.validate, width=12)
        self.validate_button.pack(side="top")
        self.compare_button = ttk.Button(verify_row, text="전체 성과 검증", command=self.compare_all, width=12)
        self.compare_button.pack(side="top", pady=(3, 0))
        strategy.columnconfigure(1, weight=1)

        stock = ttk.LabelFrame(body, text="종목 분석", padding=10)
        stock.pack(fill="x", pady=(12, 0))
        self.query = tk.StringVar()
        ttk.Entry(stock, textvariable=self.query, width=24).pack(side="left")
        ttk.Label(stock, text="종목명 또는 코드 — 위 기준일 사용").pack(side="left", padx=8)
        self.diagnose_button = ttk.Button(stock, text="종목 분석", command=self.diagnose, width=12)
        self.diagnose_button.pack(side="right")

        self.status = tk.StringVar(value="준비됨")
        ttk.Label(body, textvariable=self.status).pack(anchor="w", pady=(14, 4))
        self.bar = ttk.Progressbar(body, mode="determinate")
        self.bar.pack(fill="x")
        data = ttk.Frame(body)
        data.pack(fill="x", pady=(12, 0))
        self.data_line = tk.StringVar(value="자료 확인 중...")
        ttk.Label(data, textvariable=self.data_line, wraplength=560).pack(side="left")
        self.buttons = (self.recommend_button, self.validate_button, self.compare_button, self.diagnose_button)

        # 텔레그램 봇(2026-10-04: 프로그램에 합침, 설정에서 켬/끔 — 기본 켬)
        from smartmoney import telegram_bot as tb

        self.tb = tb
        self.bot_status = tk.StringVar(value="텔레그램 봇: 확인 중...")
        self.bot = tb.BotRunner(on_status=lambda text: self.events.put(("bot_status", text)))
        if tb.is_enabled():
            self.bot.start()
        else:
            self.bot_status.set("텔레그램 봇: 꺼짐 (설정에서 켤 수 있음)")
        root.protocol("WM_DELETE_WINDOW", self._close)
        threading.Thread(target=self._data_status, daemon=True).start()
        if self.auto_collect_enabled():
            threading.Thread(target=self._auto_collect, daemon=True).start()
        root.after(100, self.poll)

    # ---- 전략 엔진(2026-10-04) --------------------------------------------------------------
    def _dropdown_values(self) -> tuple:
        """메인 창 드롭다운 = 맨 위 v9(기본) + 전략 관리에서 활성화한 전략들(개수 제한 없음)."""
        from smartmoney import strategy as engine

        return (DEFAULT_STRATEGY, *engine.active_list())

    def _refresh_dropdown(self, select: str | None = None) -> None:
        """활성화된 전략이 바뀌면 드롭다운을 새로 채운다. 새로 활성화한 전략이 있으면 그걸 고르고, 고른 전략이 내려졌으면 v9로."""
        values = self._dropdown_values()
        self.strategy_box.configure(values=values)
        if select in values:
            self.strategy.set(select)
        elif self.strategy.get() not in values:
            self.strategy.set(DEFAULT_STRATEGY)

    def _engine_name(self, label: str) -> str | None:
        """드롭다운 글 → 엔진 전략 이름. 기본 v9는 옛 추천 파이프라인이라 None, 나머지는 활성화한 전략 이름 그대로."""
        return None if label == DEFAULT_STRATEGY else label

    def _latest_valuation(self):
        """가장 최근 추천 결과 파일의 '가치평가 전체'와 그 기준일 — 전략 시험 실행용."""
        from smartmoney import strategy as engine

        files = sorted(RECOMMEND_DIR.glob("추천종목_*기준*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True) if RECOMMEND_DIR.exists() else []
        for path in files:
            match = re.search(r"(\d{4})-(\d{2})-(\d{2})기준", path.name)
            if not match:
                continue
            try:
                frame, supply = engine.read_result(path)
            except (ValueError, OSError):
                continue
            return frame, datetime(*(int(x) for x in match.groups())).date(), supply
        raise ValueError("최근 추천 결과 파일이 없습니다 — 메인 창에서 [추천]을 먼저 돌려 주세요.")

    def manage_strategies(self) -> None:
        from smartmoney.strategy_window import StrategyManager

        if getattr(self, "manager", None) is not None and self.manager.window.winfo_exists():
            self.manager.window.lift()
            return
        self.manager = StrategyManager(self.root, on_change=self._refresh_dropdown, latest_valuation=self._latest_valuation)

    def _custom_picks(self, output: Path, day) -> None:
        """불러온 전략으로 방금 만든 추천 결과의 가치평가 표를 돌려 추천을 보여 줌(스레드에서)."""
        from smartmoney import strategy as engine

        name = self._engine_name(getattr(self, "mode", ("", ""))[1]) or "v9 가치"
        try:
            strategy = engine.load(name)
            valuation, supply = engine.read_result(output)
            problems = engine.check(strategy)
            if problems:
                raise engine.StrategyError("\n".join(problems))
            self.events.put(("status", f"전략 '{name}' 계산 중..."))
            ctx = engine.make_context(valuation, day, supply=supply)
            result = engine.run(strategy, ctx)
            saved = output.with_name(f"{output.stem}_전략_{name}.xlsx")
            with pd.ExcelWriter(saved, engine="openpyxl") as writer:
                result.head(strategy.최대).drop(columns=[c for c in result.columns if c.startswith("순서")], errors="ignore").to_excel(
                    writer, sheet_name="추천", index=False)
                pd.DataFrame({"전략 내용": engine.describe(strategy).splitlines()}).to_excel(writer, sheet_name="전략 내용", index=False)
            self.events.put(("custom_done", strategy, result, f"{day:%Y-%m-%d}" if day else f"{datetime.now():%Y-%m-%d}", str(saved)))
        except Exception as exc:
            log_error("전략 추천", exc)
            self.events.put(("fail", "전략 오류", f"{type(exc).__name__}: {exc}"))

    # ---- 프로그램을 열면 신규 데이터 자동 수집(2026-10-04: 윈도우 시작 때 받던 방식을 바꿈) ----------
    AUTO_COLLECT_FILE = Path("설정") / "자동수집.txt"

    @classmethod
    def auto_collect_enabled(cls) -> bool:
        try:
            return cls.AUTO_COLLECT_FILE.read_text(encoding="utf-8").strip() != "0"
        except OSError:
            return True

    @classmethod
    def set_auto_collect(cls, value: bool) -> None:
        cls.AUTO_COLLECT_FILE.parent.mkdir(parents=True, exist_ok=True)
        cls.AUTO_COLLECT_FILE.write_text("1" if value else "0", encoding="utf-8")

    def _auto_collect(self) -> None:
        """collect_data.py(한국투자 일별 수급·가격을 최근 거래일까지 — 있는 날은 안 받음)를 따로 돌려 자료를 새로 채운다."""
        import subprocess

        self.events.put(("data_line", "신규 데이터 확인 중(자동)..."))
        try:
            done = subprocess.run(
                [sys.executable, "-W", "ignore", str(Path(__file__).with_name("collect_data.py"))],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3 * 3600, cwd=Path.cwd(),
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            lines = [line.strip() for line in (done.stdout or "").splitlines() if line.strip()]
            note = lines[-1] if lines else "신규 데이터 확인 끝"
            self.events.put(("status", f"자동 수집: {note[:80]}"))
        except Exception as exc:
            self.events.put(("status", f"자동 수집 실패: {exc}"))
        self._data_status()

    def open_bot_help(self) -> None:
        """텔레그램 봇 사용법(HTML)을 브라우저로 연다 — 설명이 길어서 설정 창에 다 쓰지 않고 파일로 둠."""
        page = Path(__file__).resolve().parents[2] / "도움말" / "텔레그램봇.html"
        if not page.exists():
            return messagebox.showinfo("도움말", f"도움말 파일을 찾지 못했습니다:\n{page}")
        _open(page)

    def _restart_bot(self, tries: int = 0) -> None:
        """끄는 중이면(긴 대기 중) 멈출 때까지 기다렸다가 켬."""
        if self.bot.running:
            if self.bot._stop.is_set() and tries < 70:
                self.root.after(1000, lambda: self._restart_bot(tries + 1))
            return
        self.bot.start()

    def _close(self) -> None:
        try:
            self.bot.stop()
        finally:
            self.root.destroy()

    # ---- small helpers -------------------------------------------------------------------------
    def _busy(self, busy: bool) -> None:
        for button in self.buttons:
            button.configure(state="disabled" if busy else "normal")

    def _day(self):
        """The 기준일 box: None for today (the latest trading day), a past date, or False after an error."""
        text = self.as_of.get().strip()
        if not text:
            return None
        day = parse_day(text)
        if day is None or day > datetime.now().date():
            messagebox.showerror("기준일", "기준일은 20260825처럼 8자리 날짜로 넣어 주세요(오늘 또는 과거).")
            return False
        return None if day == datetime.now().date() else day

    def _keys_ready(self) -> bool:
        try:
            dart_key, (kis_key, _) = load_api_key(DART_KEY_PATH), kis.load_keys()
        except RuntimeError:
            dart_key = kis_key = ""
        if dart_key and kis_key:
            return True
        messagebox.showinfo("설정", "OpenDART 인증키와 한국투자 키를 먼저 설정에 넣어 주세요.")
        self.open_settings()
        return False

    def _rules(self):
        """Rules for the chosen strategy: the frozen ones, or the edited ones for 사용자 조건."""
        if self.strategy.get() != "사용자 조건 (D-V2 변형)":
            return FROZEN_RULES
        if not self.rule_vars:
            self.show_strategy()
            raise ValueError("사용자 조건 창에서 조건을 고른 뒤 다시 누르세요.")
        rules = self.read_rules()
        if rules == FROZEN_RULES:
            raise ValueError("사용자 조건이 기본값(D-V2)과 같습니다 — 조건을 바꾸거나 D-V2 전략을 고르세요.")
        return rules

    def _data_status(self) -> None:
        try:
            first, last = kis.coverage()
            reports = len(list(STATEMENT_CACHE.glob("*.json.gz")))
            line = f"자료: 한국투자 일별 {first or '-'}~{last or '-'} · 재무 보고서 {reports:,}개 저장됨"
        except Exception as exc:
            line = f"자료 확인 실패: {exc}"
        self.events.put(("data_line", line))

    # ---- settings and strategy ------------------------------------------------------------------
    def open_strategy_record(self) -> None:
        try:
            output = strategy_record.build()
            os.startfile(output)
        except Exception as exc:
            log_error("전략 기록 열기", exc)
            messagebox.showerror("전략 기록", f"전략 기록을 열지 못했습니다.\n{exc}")

    def open_settings(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("설정 — API 키")
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=16)
        frame.pack()

        def load(loader, default=("", "")):
            try:
                return loader()
            except RuntimeError:
                return default

        dart = tk.StringVar(value=load(lambda: load_api_key(DART_KEY_PATH), ""))
        kis_key, kis_secret = (tk.StringVar(value=v) for v in load(kis.load_keys))
        nh_key, nh_secret = (tk.StringVar(value=v) for v in load(nh.load_keys))
        kiwoom_key, kiwoom_secret = (tk.StringVar(value=v) for v in load(kiwoom.load_keys))
        rows = [
            ("OpenDART 인증키", dart, "재무제표 (opendart.fss.or.kr)"),
            ("한국투자 App Key", kis_key, "수급·시세 (KIS Developers)"),
            ("한국투자 App Secret", kis_secret, ""),
            ("NH App Key", nh_key, "예비 — 아직 분석에 안 씀"),
            ("NH App Secret", nh_secret, ""),
            ("키움 App Key", kiwoom_key, "예비 — 아직 분석에 안 씀"),
            ("키움 Secret Key", kiwoom_secret, ""),
        ]
        for row, (label, var, note) in enumerate(rows):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(frame, textvariable=var, show="*", width=44).grid(row=row, column=1, padx=8)
            ttk.Label(frame, text=note, foreground="gray").grid(row=row, column=2, sticky="w")
        ttk.Label(frame, text="키는 이 Windows 계정에 암호화해 저장됩니다. 조회만 하고 주문 기능은 없습니다.", wraplength=520).grid(
            row=len(rows), column=0, columnspan=3, sticky="w", pady=(10, 6))

        # 텔레그램 봇 켬/끔·토큰(2026-10-04, 기본 켬)
        tb = self.tb
        bot_on = tk.BooleanVar(value=tb.is_enabled())
        saved_token = tb.saved_token()
        bot_token = tk.StringVar(value=saved_token)
        bot_row = len(rows) + 1
        ttk.Separator(frame).grid(row=bot_row, column=0, columnspan=3, sticky="ew", pady=6)
        auto_on = tk.BooleanVar(value=self.auto_collect_enabled())
        ttk.Checkbutton(frame, text="프로그램을 열면 신규 데이터 자동으로 받기 (기본 켬 — 이미 받은 날은 건너뜀)", variable=auto_on).grid(
            row=bot_row + 5, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(frame, text="텔레그램 봇 켜기 (프로그램을 열면 같이 켜짐 — 기본 켬)", variable=bot_on).grid(
            row=bot_row + 1, column=0, columnspan=3, sticky="w")
        ttk.Label(frame, text="봇 토큰").grid(row=bot_row + 2, column=0, sticky="w", pady=3)
        ttk.Entry(frame, textvariable=bot_token, show="*", width=44).grid(row=bot_row + 2, column=1, padx=8)
        ttk.Label(frame, text="저장돼 있음(가려서 보임) — 바꿀 때만 고치세요" if saved_token else "아직 없음 — 아래 방법으로 받아 넣기",
                  foreground="gray").grid(row=bot_row + 2, column=2, sticky="w")
        ttk.Label(frame, textvariable=self.bot_status, font=("맑은 고딕", 9, "bold")).grid(
            row=bot_row + 3, column=0, columnspan=3, sticky="w", pady=(2, 0))
        link = ttk.Label(frame, text="▶ 텔레그램 봇 사용법 열기 (만드는 법 · 쓰는 법 · 문제 해결)", foreground="#0b5cad", cursor="hand2",
                         font=("맑은 고딕", 9, "underline"))
        link.grid(row=bot_row + 4, column=0, columnspan=3, sticky="w", pady=(2, 4))
        link.bind("<Button-1>", lambda _e: self.open_bot_help())

        from smartmoney import overseas_v9

        chosen = overseas_v9.load_countries()
        country_vars = {code: tk.BooleanVar(value=code in chosen) for code in overseas_v9.COUNTRIES}
        country_row = ttk.Frame(frame)
        country_row.grid(row=bot_row + 6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(country_row, text="v9 추천 국가").pack(side="left", padx=(0, 8))
        for code, label in overseas_v9.COUNTRIES.items():
            ready = code in overseas_v9.READY
            ttk.Checkbutton(country_row, text=label if ready else f"{label}(준비 중)", variable=country_vars[code],
                            state="normal" if ready else "disabled").pack(side="left", padx=(0, 10))

        def save() -> None:
            countries = [code for code, var in country_vars.items() if var.get()]
            if not countries:
                messagebox.showerror("추천 국가", "국가를 하나 이상 골라 주세요.")
                return
            overseas_v9.save_countries(countries)
            if dart.get().strip():
                save_api_key(dart.get().strip(), DART_KEY_PATH)
            kis.save_keys(kis_key.get(), kis_secret.get())
            nh.save_keys(nh_key.get(), nh_secret.get())
            kiwoom.save_keys(kiwoom_key.get(), kiwoom_secret.get())
            if bot_token.get().strip() and bot_token.get().strip() != saved_token:
                try:
                    tb.save_token(bot_token.get())
                except ValueError as exc:
                    messagebox.showerror("봇 토큰", str(exc))
                    return
                self.bot.stop()  # 새 토큰으로 다시 켜기 위해 먼저 끔
            self.set_auto_collect(auto_on.get())
            tb.set_enabled(bot_on.get())
            if bot_on.get():
                self._restart_bot()
            else:
                self.bot.stop()
            window.destroy()
            self.status.set("설정 저장됨")

        ttk.Button(frame, text="저장", command=save).grid(row=bot_row + 7, column=2, sticky="e")

    def show_strategy(self) -> None:
        # Editing always means the user's own rules (2026-09-26, user request): switch to 사용자 조건.
        self.strategy.set("사용자 조건 (D-V2 변형)")
        if self.custom_window is not None and self.custom_window.winfo_exists():
            self.custom_window.deiconify()
            self.custom_window.lift()
            return
        self.custom_window = tk.Toplevel(self.root)
        self.custom_window.title("사용자 조건 (D-V2 변형)")
        self.custom_window.protocol("WM_DELETE_WINDOW", self.custom_window.withdraw)
        ttk.Label(
            self.custom_window, padding=(16, 12, 16, 0), wraplength=360,
            text="사용자 조건은 D-V2(수급 상위 N 안에서 장기보유 조건 + 저평가)를 바탕으로 조건을 바꿔 보는 곳입니다. "
                 "여기서 바꾼 조건으로 [추천]·[검증]이 돌고, 성과는 동결 규칙과 따로 기록됩니다.",
        ).pack(side="top", anchor="w")
        self._build_rule_panel(self.custom_window)

    def _build_rule_panel(self, parent) -> None:
        panel = ttk.LabelFrame(parent, text="필터 조건 — 기본값 = 2026-09-25 동결 규칙", padding=12)
        panel.pack(side="right", fill="y", padx=(0, 16), pady=16)
        self.rule_vars: dict[str, tk.Variable] = {}
        row = [0]

        def place(widget, **grid) -> None:
            widget.grid(row=row[0], sticky="w", **grid)

        def section(title: str) -> None:
            place(ttk.Label(panel, text=title, font=("맑은 고딕", 10, "bold")), column=0, columnspan=2, pady=(8, 2))
            row[0] += 1

        def check(name: str) -> None:
            var = tk.BooleanVar(value=getattr(FROZEN_RULES, name))
            place(ttk.Checkbutton(panel, text=PARAM_LABELS[name], variable=var), column=0, columnspan=2)
            self.rule_vars[name] = var
            row[0] += 1

        def entry(name: str, choices: tuple[str, ...] | None = None) -> None:
            var = tk.StringVar(value=_show(getattr(FROZEN_RULES, name)))
            place(ttk.Label(panel, text=PARAM_LABELS[name]), column=0, padx=(0, 8))
            widget = (
                ttk.Combobox(panel, textvariable=var, values=choices, state="readonly", width=7)
                if choices else ttk.Entry(panel, textvariable=var, width=8)
            )
            widget.grid(row=row[0], column=1, sticky="w")
            self.rule_vars[name] = var
            row[0] += 1

        section("① 수급 조건")
        entry("supply_months", tuple(str(m) for m in range(1, 13)))
        for name in ("foreign_buy", "institution_buy", "individual_sell"):
            check(name)
        section("② 규모 · ③ 수급 순위")
        entry("min_market_cap")
        entry("pool")
        entry("price_penalty", PRICE_PENALTIES)
        section("④ 장기보유 조건")
        for name in ("require_profit", "require_owner_earnings", "exclude_cyclical", "exclude_it_cyclical"):
            check(name)
        entry("min_optional", ("0", "1", "2", "3"))
        check("exclude_warnings")
        check("exclude_op_decline")
        section("⑤ 저평가 · ⑥ 선정")
        entry("value_mode", VALUE_MODES)
        entry("margin")
        entry("rim_persistence")
        entry("max_picks")
        entry("sort_by", SORT_CHOICES)
        entry("near_floor")
        ttk.Button(panel, text="기본값(동결 규칙)으로", command=self.reset_rules).grid(
            row=row[0], column=0, columnspan=2, sticky="ew", pady=(12, 4)
        )
        row[0] += 1
        ttk.Label(
            panel,
            text="기본값과 다르게 돌리면 결과 파일 이름에 '_사용자조건'이 붙고, 성과는 동결 규칙과 따로 기록됩니다. "
                 "ROE 10%·부채 100%·이익률 7% 같은 버핏 체크 기준값과 현금 감정사의 할인율은 재무를 받을 때 계산돼 여기서 바꿀 수 없습니다.",
            wraplength=330,
        ).grid(row=row[0], column=0, columnspan=2, sticky="w")

    def reset_rules(self) -> None:
        for name, var in self.rule_vars.items():
            default = getattr(FROZEN_RULES, name)
            var.set(default if isinstance(default, bool) else _show(default))

    def read_rules(self) -> RuleParams:
        values = {}
        for f in fields(RuleParams):
            raw = self.rule_vars[f.name].get()
            default = getattr(FROZEN_RULES, f.name)
            try:
                values[f.name] = bool(raw) if isinstance(default, bool) else type(default)(str(raw).strip())
            except ValueError:
                raise ValueError(f"'{PARAM_LABELS[f.name]}'에 숫자를 입력하세요.") from None
        rules = RuleParams(**values)
        if rules.pool < 1 or rules.max_picks < 1:
            raise ValueError("수급 상위 개수와 최대 추천 수는 1 이상이어야 합니다.")
        if not 0 <= rules.rim_persistence < 1.1:
            raise ValueError("이익 감정사 감쇠는 0 이상 1.1 미만이어야 합니다(보통 0.8~0.9).")
        if rules.near_floor >= rules.margin:
            raise ValueError("근접 후보 하한은 저평가 여유 기준보다 작아야 합니다.")
        return rules

    # ---- the four actions -----------------------------------------------------------------------
    def _ai_provider_changed(self, _event=None) -> None:
        from smartmoney.ai_review import MODELS
        provider = self.ai_provider.get()
        labels = tuple(MODELS[provider])
        self.ai_model_box.configure(values=labels)
        self.ai_model.set(labels[0])

    def _update_ai_controls(self, _event=None) -> None:
        enabled = self.ai_review.get()
        state = "readonly" if enabled else "disabled"
        self.ai_provider_box.configure(state=state)
        self.ai_model_box.configure(state=state)
        self.ai_review_check.configure(state="normal")

    def _ai_options_for_action(self, action: str) -> tuple[str, str] | None:
        if not self.ai_review.get():
            return None
        provider = self.ai_provider.get()
        if provider not in self.ai_provider_confirmed:
            accepted = messagebox.askyesno(
                "AI 사용량 확인",
                ("Codex 계정 설정에서 구독에 포함되지 않은 추가 사용 크레딧과 자동 충전을 모두 껐습니까?\n"
                 if provider == "Codex" else "Claude 계정 설정에서 사용량 크레딧을 껐습니까?\n")
                + "CLI는 계정 설정을 확인할 수 없어, 이 프로그램 실행 세션에서 제공자별로 직접 확인해야 합니다.\n\n"
                + f"아니요를 누르면 이번 {action}에서 AI만 건너뛰고 계속합니다.",
            )
            if not accepted:
                return ("skip", "")
            self.ai_provider_confirmed.add(provider)
        from smartmoney.ai_review import MODELS
        label = self.ai_model.get()
        if label not in MODELS[provider]:
            label = next(iter(MODELS[provider]))
            self.ai_model.set(label)
        return provider, label

    def _recommend_overseas(self) -> None:
        from smartmoney import overseas_v9

        try:
            path, message = overseas_v9.write_combined(
                None, RECOMMEND_DIR, progress=lambda text: self.events.put(("status", text)))
            self.events.put(("file_done", "추천", message, path))
        except Exception as exc:
            log_error("해외 추천", exc)
            self.events.put(("fail", "해외 추천 오류", str(exc)))

    def recommend(self) -> None:
        from smartmoney import overseas_v9

        day = self._day()
        if day is False:
            return
        if self.strategy.get() == DEFAULT_STRATEGY and overseas_v9.load_countries() == ["us"]:
            if day:
                messagebox.showinfo("추천", "미국 추천은 오늘 기준만 됩니다. 기준일을 비워 주세요.")
                return
            self._busy(True)
            threading.Thread(target=self._recommend_overseas, daemon=True).start()
            return
        if not self._keys_ready():
            return
        try:
            rules = self._rules()
        except ValueError as exc:
            messagebox.showerror("사용자 조건", str(exc))
            return
        ai_options = None
        if self.ai_review.get() and self.strategy.get() != DEFAULT_STRATEGY:
            ai_options = ("unsupported", "")
        elif self.ai_review.get():
            provider = self.ai_provider.get()
            if provider not in self.ai_provider_confirmed:
                accepted = messagebox.askyesno("AI 사용량 확인",
                    ("Codex 계정 설정에서 구독에 포함되지 않은 추가 사용 크레딧과 자동 충전을 모두 껐습니까?\n"
                     if provider == "Codex" else
                     "Claude 계정 설정에서 사용량 크레딧 사용을 껐습니까?\n")
                    + "CLI는 계정 설정을 확인할 수 없어, 이 프로그램 실행 세션에서 제공자별로 직접 확인해야 합니다.\n\n"
                    "아니요를 누르면 AI 검토만 건너뛰고 v9 추천은 계속합니다.")
                if not accepted:
                    self.status.set("AI 검토 건너뜀 — v9 추천 계속")
                    ai_options = ("skip", "")
                else:
                    self.ai_provider_confirmed.add(provider)
                    ai_options = (provider, self.ai_model.get())
            else:
                ai_options = (provider, self.ai_model.get())
        self._busy(True)
        self.status.set("추천 준비 중...")
        year, report_name = latest_report_default(datetime.combine(day or datetime.now().date(), datetime.min.time()))
        self.mode = ("recommend", self.strategy.get())
        self.run_day = day
        threading.Thread(
            target=self.analyze,
            args=(None, rules.supply_months, load_api_key(DART_KEY_PATH), year, REPORT_CODES[report_name], day, None, rules, None, ai_options),
            daemon=True,
        ).start()

    def validate(self) -> None:
        if self._engine_name(self.strategy.get()):
            name = self._engine_name(self.strategy.get())
            if not messagebox.askyesno(
                "전략 검증",
                f"'{name}' 전략을 저장된 기준일별 결과(2020-04~2026-06, 약 75개 기준일)에 돌려 구간별 성적을 v9·시장과 비교합니다.\n"
                "• 새로 내려받는 자료는 없고 가격 이력과 저장된 재무만 씁니다.\n"
                "• 처음 한 번은 수십 분 걸릴 수 있고, 같은 내용으로 다시 하면 저장된 결과를 써서 빠릅니다.\n"
                "• 2024-12~2026-03의 16개 기준일은 옛 형식 파일이라 빠집니다(v9 검증 버튼으로 새로 만들면 포함됨).\n\n시작할까요?"):
                return
            self._busy(True)
            threading.Thread(target=self._validate_custom, args=(name,), daemon=True).start()
            return
        try:
            days, reused = month_days(self.from_month.get().strip(), self.to_month.get().strip())
        except Exception:
            days, reused = [], 0
        if not days:
            messagebox.showerror("검증 기간", "검증 기간을 202501 ~ 202603처럼 연월로 넣어 주세요(오늘 이전).")
            return
        if not self._keys_ready():
            return
        try:
            rules = self._rules()
        except ValueError as exc:
            messagebox.showerror("사용자 조건", str(exc))
            return
        strategy = self.strategy.get()
        if not messagebox.askyesno(
            "검증",
            f"{strategy}\n{days[0]:%Y-%m-%d} ~ {days[-1]:%Y-%m-%d}, 기준일 {len(days)}개(매달 하나)\n"
            f"• 이미 만든 결과 재사용: {reused}개\n• 새로 만들 기준일: {len(days) - reused}개\n\n"
            "새로 만드는 날은 그날의 수급·재무·가격 중 아직 없는 것만 받습니다(처음 보는 기간이면 오래 걸림). "
            "OpenDART 하루 한도에 걸리면 거기까지 하고 멈추고, 다음에 누르면 이어서 합니다. 시작할까요?",
        ):
            return
        self._busy(True)
        threading.Thread(target=self._validate, args=(strategy, days, rules), daemon=True).start()

    def compare_all(self) -> None:
        """전체 성과 검증: 드롭다운에 올린 전략(맨 위 v9 포함)의 과거 성적을 한 표로. 이미 계산한 전략은 저장된 성적을 그대로 쓴다."""
        from smartmoney import strategy as engine
        from smartmoney.strategy_window import ask_strategies

        saved = engine.list_strategies()
        if engine.DEFAULT_NAME in saved:  # v9가 맨 위
            saved = [engine.DEFAULT_NAME] + [n for n in saved if n != engine.DEFAULT_NAME]
        names = ask_strategies(
            self.root, saved, "전체 성과 검증",
            "보관된 전략 중 비교할 전략을 고르세요(처음엔 모두 선택).\n"
            "• 전략 내용이 그대로고 채점할 기준일이 같으면 저장된 성적을 그대로 씁니다(다시 계산하지 않음).\n"
            "• 새 전략이나 고친 전략만 계산하며, 처음 한 번은 수십 분 걸릴 수 있습니다.\n"
            "• 2024-12~2026-03의 16개 기준일은 옛 형식 파일이라 모든 전략에서 같이 빠집니다.")
        if not names:
            return
        self._busy(True)
        threading.Thread(target=self._compare_all, args=(names,), daemon=True).start()

    def _compare_all(self, names: list[str]) -> None:
        from smartmoney import strategy_backtest as backtest

        try:
            wide, computed, skipped = backtest.compare(
                names, progress=lambda i, n, label, phase: self.events.put(("status", f"전체 성과 검증 {i}/{n} — {label}")))
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            out = EXPORT_DIR / f"전체성과검증_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
            with pd.ExcelWriter(out, engine="openpyxl") as writer:
                wide.to_excel(writer, sheet_name="한눈에 비교", index=False)
                pd.DataFrame({"옛 형식이라 뺀 기준일": skipped}).to_excel(writer, sheet_name="뺀 기준일", index=False)
            reused = [n for n in names if n not in computed]
            note = (f"전략 {len(names)}개 비교 — 새로 계산 {len(computed)}개({', '.join(computed) or '없음'}), 저장된 성적 사용 {len(reused)}개. "
                    f"누적%·최대 낙폭%는 구간별(A 2020-04~2021-11 · B 2021-12~2023-12 · C 2024-01~2026-06), 옛 형식 {len(skipped)}개 기준일 제외. 열 제목을 누르면 정렬. 파일: {out}")
            self.events.put(("compare_done", wide, note, str(out)))
        except Exception as exc:
            log_error("전체 성과 검증", exc)
            self.events.put(("fail", "전체 성과 검증 오류", f"{type(exc).__name__}: {exc}"))

    def _validate_custom(self, name: str) -> None:
        from smartmoney import strategy as engine
        from smartmoney import strategy_backtest as backtest

        try:
            strategy = engine.load(name)
            table, picks, skipped = backtest.backtest(
                strategy, progress=lambda i, n, day: self.events.put(("status", f"전략 검증 {i}/{n} — {day} 기준 추천 계산 중...")))
            REPORT_DIR.mkdir(parents=True, exist_ok=True)
            out = REPORT_DIR / f"전략검증_{name}_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
            with pd.ExcelWriter(out, engine="openpyxl") as writer:
                table.to_excel(writer, sheet_name="구간별 성적", index=False)
                picks.to_excel(writer, sheet_name="날짜별 추천", index=False)
                pd.DataFrame({"전략 내용": engine.describe(strategy).splitlines()}).to_excel(writer, sheet_name="전략 내용", index=False)
                pd.DataFrame({"옛 형식이라 뺀 기준일": skipped}).to_excel(writer, sheet_name="뺀 기준일", index=False)
                try:
                    from smartmoney import strategy_random as random_test

                    days_used, _ = backtest.available_days()
                    self.events.put(("status", f"무작위 대조 계산 중(처음엔 1~2분)..."))
                    random_test.random_check(strategy, picks, days_used).to_excel(writer, sheet_name="무작위 대조", index=False)
                except Exception as exc:
                    log_error("무작위 대조", exc)
            ours = table[table["전략"] == strategy.이름]
            lines = [f"{r.구간}: 누적 {r.누적}% · 낙폭 {r.낙폭}%"
                     for r in ours.rename(columns={"누적%": "누적", "최대 낙폭%": "낙폭"}).itertuples()]
            self.events.put(("file_done", "전략 검증 완료", f"{name}\n" + "\n".join(lines) + "\n(v9·시장과의 비교는 파일에)", out))
        except Exception as exc:
            log_error("전략 검증", exc)
            self.events.put(("fail", "전략 검증 오류", f"{type(exc).__name__}: {exc}"))

    def _validate(self, strategy: str, days: list, rules: RuleParams) -> None:
        try:
            api_key = load_api_key(DART_KEY_PATH)
            done = []
            for number, day in enumerate(days, 1):
                if rules == FROZEN_RULES and f"{day:%Y%m%d}" in current_results():
                    done.append(day)
                    continue
                self.events.put(("status", f"검증 {number}/{len(days)} — {day:%Y-%m-%d} 기준 추천 만드는 중..."))
                year, report_name = latest_report_default(datetime.combine(day, datetime.min.time()))
                relay = _Relay(self)
                App.analyze(relay, None, rules.supply_months, api_key, year, REPORT_CODES[report_name], day, None, rules, VALIDATION_DIR)
                result = relay.results[-1] if relay.results else ("error", "결과 없음")
                if result[0] == "error":
                    raise RuntimeError(f"{day:%Y-%m-%d}: {result[1]}")
                if "한도" in str(result[5]):
                    self.events.put(("status", f"OpenDART 하루 한도 — {day:%Y-%m-%d} 전까지만 검증"))
                    break
                done.append(day)
            if not done:
                raise RuntimeError("검증할 기준일을 하나도 만들지 못했습니다.")
            self.events.put(("status", "성과 채점 중(목표 도달)..."))
            tracked = track_performance(HISTORY_PATH)
            if tracked is None:
                raise RuntimeError("성과 기록이 없습니다.")
            report = validation_report(strategy, done, tracked[1])
            note = "" if len(done) == len(days) else f"\n(한도 때문에 {len(done)}/{len(days)}개 기준일까지만 — 내일 다시 누르면 이어서)"
            self.events.put(("file_done", "검증 완료", f"{strategy}\n{done[0]:%Y-%m-%d} ~ {done[-1]:%Y-%m-%d}{note}", report))
        except Exception as exc:
            self.events.put(("fail", "검증 오류", str(exc)))

    def diagnose(self) -> None:
        day = self._day()
        if day is False or not self.query.get().strip() or not self._keys_ready():
            if not self.query.get().strip():
                messagebox.showinfo("종목 분석", "종목명이나 코드를 넣어 주세요.")
            return
        self._busy(True)
        ai_options = self._ai_options_for_action("종목 분석")
        threading.Thread(target=self._diagnose, args=(self.query.get().strip(), day, ai_options), daemon=True).start()

    def _diagnose(self, query: str, day, ai_options: tuple[str, str] | None = None) -> None:
        from smartmoney.diagnose import diagnose

        try:
            out, lines = diagnose(query, day, progress=lambda message: self.events.put(("status", message)),
                                  ai_options=ai_options)
            self.events.put(("file_done", "종목 분석", "\n".join(lines), out))
        except Exception as exc:
            self.events.put(("fail", "종목 분석 오류", str(exc)))

    def analyze(
        self, files: dict[str, Path] | None, months: int | None, api_key: str, year: int, report_code: str,
        as_of=None, start=None, rules: RuleParams = FROZEN_RULES, result_dir: Path | None = None,
        ai_options: tuple[str, str] | None = None,
    ) -> None:
        try:
            self.events.put(("status", "한국투자 수급 확인 중(새 날짜만 받음)..."))
            files, flow_note = kis_flow_files(
                files, months, start, as_of, required=files is None,
                progress=lambda current, total, name: self.events.put(("kis_progress", current, total, name)),
            )
            merged = combine_files(files, rules)
            if merged.empty:
                raise ValueError("기존 EXE의 매수·매도 조건을 만족하는 종목이 없습니다.")
            # The fixed point is judged over every stock, not only the supply candidates (혼돈·고정·촉매,
            # 2026-09-26), so all of them are priced; the supply sheets still hold the candidates only.
            universe_merged, universe_codes, ambiguous = universe_with_codes(files)
            self.events.put(("status", f"시가총액과 {period_label(months, start)} 가격 이력을 읽는 중(전 종목)..."))
            universe, price_errors, metadata = analyze_prices(
                universe_merged,
                months,
                progress=lambda current, total, name: self.events.put(("progress", current, total, name)),
                as_of=as_of,
                start=start,
            )
            universe["수급 조건"] = universe["종목명"].map(dict(zip(universe_merged["종목명"], universe_merged["수급 조건"])))
            candidates = set(merged["종목명"])
            scores = universe.loc[universe["종목명"].isin(candidates)].drop(columns="수급 조건").reset_index(drop=True)
            price_errors = price_errors.loc[price_errors["종목명"].isin(candidates)]
            if ambiguous:
                metadata["고정+촉매 제외(종목명 중복)"] = ", ".join(ambiguous)
            if flow_note:
                metadata = {"수급 출처": flow_note, **metadata}
            if as_of is not None:
                metadata["분석 기준일"] = (
                    f"{as_of:%Y-%m-%d} 과거 시점 분석 — 가격·시가총액·주가변동률은 그날 종가, 재무는 그날 이미 제출 기한이 지난 "
                    f"보고서({year}년 {report_code})만 사용. 수급 파일도 그날까지의 기간으로 받아야 함"
                )
            errors = [
                {"종목코드": "", "종목명": error["종목명"], "분류": "가격", "오류": error["오류"]}
                for error in price_errors.to_dict("records")
            ]

            valuation = None
            per_count = None
            skipped = ""
            if not api_key:
                skipped = "OpenDART 인증키가 없어 가치평가를 생략했습니다."
            else:
                try:
                    # Only candidates above the market-cap floor reach the result sheets, so only they need statements.
                    top_codes = set(eligible_scores(scores, rules)["종목코드"].astype(str).str.zfill(6))
                    stocks = [
                        stock for stock in filtered_stocks_with_codes(files, rules)
                        if str(stock["종목코드"]).zfill(6) in top_codes
                    ]
                    # Plus every other stock above the floor, for the fixed point over the whole market.
                    wide = universe.loc[universe["시가총액(원)"] >= MIN_MARKET_CAP, "종목명"]
                    known = {stock["종목명"] for stock in stocks}
                    stocks += [
                        {"종목명": name, "종목코드": universe_codes[name]}
                        for name in wide if name not in known and name in universe_codes
                    ]
                    self.events.put(("status", f"시총 {MIN_MARKET_CAP / 1e8:,.0f}억 이상 {len(stocks):,}개 종목의 재무를 조회하는 중..."))
                    rows, dart_errors, dart_metadata = fetch_per_batch(
                        stocks,
                        api_key,
                        year,
                        report_code,
                        CORP_CODE_PATH,
                        progress=lambda current, total, name: self.events.put(
                            ("dart_progress", current, total, name)
                        ),
                        prices=past_prices(universe, as_of) if as_of is not None else None,
                    )
                    # OpenDART allows about 20,000 calls a day; once over it every later company comes back empty,
                    # and a list ranked on half the financials would look complete while it is not.
                    # match the status itself ("OpenDART 오류 020: …"), not any "020" — "2020년 사업보고서 …" is no limit
                    if any("오류 020" in str(error.get("오류", "")) for error in dart_errors):
                        raise RuntimeError(
                            "OpenDART 하루 조회 한도를 넘었습니다(오류 020). 재무가 일부 빠진 추천은 믿을 수 없어 "
                            "수급 결과만 저장합니다. 한도가 풀리는 내일 다시 실행하세요"
                        )
                    save_api_key(api_key, DART_KEY_PATH)
                    valuation = pd.DataFrame(rows)
                    per_count = sum(row.get("PER(배)") is not None for row in rows)
                    errors += [{**error, "분류": "OpenDART"} for error in dart_errors]
                    metadata.update(dart_metadata)
                    metadata["재무 자료 출처"] = "OpenDART 전체 재무제표 API + 한국주식데이터 공개 현재가"
                    metadata["대상 종목"] = (
                        "KRX 파일의 시가총액 1,000억 이상 전 종목(수급 조건과 무관 — 고정+촉매 목록용, 2026-09-26부터). "
                        "수급 시트·동결 규칙 목록은 그중 수급 조건 통과 종목만 씀 (우선주·신규상장 제외)"
                    )
                except Exception as exc:
                    skipped = f"가치평가 실패 — 수급 분석만 저장했습니다: {exc}"
            if skipped:
                metadata["가치평가"] = skipped
            # Judge the failure rate on the supply candidates as before; the wider market adds many
            # SPACs, REITs and funds without statements, which would set the warning off every time.
            requested = sum(stock["종목명"] in candidates for stock in stocks) if api_key and not skipped else 0
            checked = [e for e in errors if e.get("분류") != "OpenDART" or e.get("종목명") in candidates]
            warnings = missing_data_warnings(scores, valuation, checked, requested, rules)
            metadata = {"데이터 누락 점검": " / ".join(warnings) or "이상 없음", **metadata}
            metadata["규칙 버전"] = RULE_TAG

            collected: dict = {}
            output = write_analysis_report(
                scores, valuation, errors, metadata, months, result_dir or RECOMMEND_DIR,
                friendly=result_dir is None,
                history_path=HISTORY_PATH,
                as_of=as_of,
                start=start,
                rules=rules,
                universe=universe,
                collect=collected,
            )
            ai_note = ""
            review_day = as_of
            if not review_day:
                match = re.search(r"추천종목_(\d{4}-\d{2}-\d{2})기준", output.name)
                if match:
                    try:
                        review_day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
                    except ValueError:
                        pass
            # 실전 추적: 기준일을 비워(=오늘) 실행해도 결과 파일 이름의 날짜(review_day)를 쓴다
            if result_dir is None and getattr(self, "mode", (None, DEFAULT_STRATEGY))[1] == DEFAULT_STRATEGY and review_day:
                try:
                    from smartmoney.live_check import auto_snapshot

                    auto_snapshot(review_day.strftime("%Y-%m-%d"))
                except Exception as exc:  # live tracking must never fail a recommendation
                    log_error("실전 저PBR 자동 추적", exc)
            if ai_options and result_dir is None:
                if ai_options[0] == "unsupported":
                    ai_note = "AI 검토는 v9 추천에서만 됩니다. 선택한 전략의 추천은 저장했습니다."
                elif getattr(self, "mode", (None, DEFAULT_STRATEGY))[1] == DEFAULT_STRATEGY:
                    if ai_options[0] == "skip":
                        ai_note = "AI 검토 건너뜀: 사용량 확인을 승인하지 않았습니다. v9 추천은 저장했습니다."
                    else:
                        self.events.put(("status", "추천 저장 완료 — AI 검토 묶음을 준비하고 있습니다..."))
                        ai_note, output = post_save_ai_review(
                            output, ai_options, review_day, valuation,
                            progress=lambda message: self.events.put(("status", message)),
                        )
            if result_dir is None and getattr(self, "mode", None) == ("recommend", DEFAULT_STRATEGY):
                from smartmoney import overseas_v9

                if "us" in overseas_v9.load_countries():
                    if as_of is not None:
                        skipped = (skipped + "\n" if skipped else "") + "미국 통합 목록은 오늘 기준만 됩니다."
                    else:
                        try:
                            if "v9" not in collected:
                                raise RuntimeError("국내 v9 계산 결과가 없습니다.")
                            path, message = overseas_v9.write_combined(
                                collected["v9"], RECOMMEND_DIR,
                                progress=lambda text: self.events.put(("status", text)))
                            skipped = (skipped + "\n\n" if skipped else "") + f"{message}\n{path}"
                            _open(path)
                        except Exception as exc:  # 해외 실패가 국내 추천을 막지 않는다
                            log_error("해외 통합 추천", exc)
                            warnings = [*warnings, f"미국 통합 목록 실패: {exc}"]
            # KRX files carry no dates and get overwritten by the next download; file this run's inputs
            # under their period so it can be redone (a price-data fix needed exactly that).
            period = re.search(r"(\d{8})~(\d{8})", output.name)
            if period:
                start, end = (datetime.strptime(day, "%Y%m%d").date() for day in period.groups())
                # Files made from the 한국투자 store can be made again; only KRX downloads are filed.
                if "kis" not in files["외국인"].parts:
                    if as_of is None:  # a past-date run was already checked before it started
                        warning = stale_input_warning(files, start, end, Path.cwd())
                        if warning:
                            skipped = (skipped + "\n" if skipped else "") + f"확인 필요: {warning}"
                    archive_krx_inputs(files, start, end, Path.cwd())
            self.events.put(("done", str(output.resolve()), len(scores), per_count, len(errors), skipped, warnings, ai_note))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def poll(self) -> None:
        # Progress arrives thousands of times a run; drawing each one made the window stutter, so a
        # tick shows only the latest progress and handles every other event in order.
        pending: list[tuple] = []
        try:
            while len(pending) < 5000:
                pending.append(self.events.get_nowait())
        except queue.Empty:
            pass
        progress_kinds = ("progress", "dart_progress", "kis_progress", "status")
        last_progress = max((i for i, e in enumerate(pending) if e[0] in progress_kinds), default=-1)
        pending = [e for i, e in enumerate(pending) if e[0] not in progress_kinds or i == last_progress]
        try:
            for event in pending:
                kind = event[0]
                if kind == "status":
                    self.status.set(event[1])
                elif kind in ("progress", "dart_progress", "kis_progress"):
                    _, current, total, name = event
                    self.bar.configure(maximum=max(total, 1), value=current)
                    what = {"progress": "가격", "dart_progress": "재무", "kis_progress": "수급"}[kind]
                    self.status.set(f"{what} {current:,}/{total:,} — {name}")
                elif kind == "data_line":
                    self.data_line.set(event[1])
                elif kind == "bot_status":
                    self.bot_status.set(f"텔레그램 봇: {event[1]}")
                elif kind == "done" and self._engine_name(getattr(self, "mode", ("", DEFAULT_STRATEGY))[1]):  # 드롭다운에 올린 전략 추천
                    output = Path(event[1])
                    self.status.set("재무 계산 끝 — 전략 적용 중...")
                    day = getattr(self, "run_day", None)
                    threading.Thread(target=self._custom_picks, args=(output, day), daemon=True).start()
                elif kind == "compare_done":
                    _, wide, note, saved = event
                    self._busy(False)
                    self.status.set("전체 성과 검증 완료")
                    from smartmoney.strategy_window import show_compare_window

                    show_compare_window(self.root, wide, note)
                    _open(saved)
                elif kind == "custom_done":
                    _, strategy, result, day_text, saved = event
                    self._busy(False)
                    self.status.set("추천 완료")
                    from smartmoney.strategy_window import show_picks_window

                    show_picks_window(self.root, strategy, result, day_text)
                    _open(saved)
                    threading.Thread(target=self._data_status, daemon=True).start()
                elif kind == "done":  # 추천
                    _, output, scored, per_count, errors, skipped, warnings, *ai_status = event
                    self._busy(False)
                    ai_note = ai_status[0] if ai_status else ""
                    self.status.set(ai_note if ai_note and ("실패" in ai_note or "닫고 다시" in ai_note or "v9 추천에서만" in ai_note) else "추천 완료")
                    if ai_status and ai_status[0]:
                        skipped = (skipped + "\n" if skipped else "") + ai_status[0]
                    self._show_picks(Path(output), skipped, warnings)
                    threading.Thread(target=self._data_status, daemon=True).start()
                elif kind == "file_done":
                    _, title, message, path = event
                    self._busy(False)
                    self.status.set(f"{title} 완료")
                    messagebox.showinfo(title, f"{message}\n\n{path}")
                    _open(path)
                    threading.Thread(target=self._data_status, daemon=True).start()
                elif kind == "idle":
                    self._busy(False)
                    self.status.set(event[1])
                elif kind in ("fail", "error"):
                    self._busy(False)
                    title, message = (event[1], event[2]) if kind == "fail" else ("추천 오류", event[1])
                    self.status.set(title)
                    messagebox.showerror(title, message)
        finally:
            self.root.after(150, self.poll)

    def _show_picks(self, output: Path, skipped: str, warnings: list[str]) -> None:
        """The chosen strategy's picks from the result workbook, then open it."""
        strategy = getattr(self, "mode", ("recommend", DEFAULT_STRATEGY))[1]
        sheet = STRATEGIES[strategy][1]
        lines = []
        if sheet:
            try:
                frame = pd.read_excel(output, sheet, header=None)
                header = next(i for i, row in frame.iterrows() if "종목명" in set(row.astype(str)))
                frame = pd.read_excel(output, sheet, header=header)
                names = frame["종목명"].dropna().astype(str).tolist()[:10]
                lines = [f"{i}. {name}" for i, name in enumerate(names, 1)]
            except (StopIteration, ValueError, KeyError):
                lines = ["오늘은 조건을 만족하는 종목이 없습니다 — 사지 않고 기다립니다."]
        else:
            # No sheet of its own (v2, 수급만 상위 10): the picks as recorded for that 기준일.
            try:
                day = result_day(output)
                record = pd.read_csv(HISTORY_PATH, dtype={"기준일": str}, encoding="utf-8-sig")
                rows = record.loc[
                    (record["기준일"] == f"{day[:4]}-{day[4:6]}-{day[6:]}")
                    & record["그룹"].str.startswith(STRATEGIES[strategy][0] + " (")
                ].sort_values("순위")
                lines = [f"{i}. {name}" for i, name in enumerate(rows["종목명"].astype(str).head(10), 1)]
            except (AttributeError, OSError, KeyError):
                lines = []
        message = f"{strategy}\n\n" + ("\n".join(lines) or "이 전략은 결과 파일의 성과 기록에서 확인하세요.")
        if skipped:
            message += f"\n\n{skipped}"
        if warnings:
            message += "\n\n⚠️ " + "\n⚠️ ".join(warnings)
        (messagebox.showwarning if warnings else messagebox.showinfo)("추천", message + f"\n\n{output}")
        _open(output)


def log_error(where: str, exc: BaseException) -> None:
    """창에서 일어난 오류를 output/수집/프로그램_오류로그.txt에 남긴다(2026-10-04: 검증이 멈췄다는 보고 때 원인을 못 봐서) — 전체 추적 포함."""
    import traceback

    try:
        path = Path("output") / "수집" / "프로그램_오류로그.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{where}] {type(exc).__name__}: {exc}\n")
            file.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) + "\n")
    except OSError:
        pass


def _open(path) -> None:
    try:
        import os

        os.startfile(str(path))  # opens in Excel on Windows
    except (AttributeError, OSError):
        pass


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
