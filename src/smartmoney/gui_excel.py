"""Offline GUI for combining the four user-downloaded KRX spreadsheets."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import queue
import re
import shutil
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from smartmoney.analysis import kis
from smartmoney.analysis.price import BASE_URL as PRICE_URL, _get_json, _subtract_months, analyze_prices, change_column, period_label
from smartmoney.analysis.tracking import GROUP_CUSTOM, record_picks, track_performance
from smartmoney.analysis.valuation import DISCOUNT_RATE, cyclical_industry
from smartmoney.analysis.opendart import (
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
CUSTOM_PERIOD = "커스텀"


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
    base = root / KRX_DATA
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
    base = root / KRX_DATA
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
    base = Path.cwd() / KRX_DATA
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
    "추세": ("상황", "120일선 위 (반년 하락 추세가 아님)"),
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
        "추세": frame["120일선 위"].astype("boolean").fillna(False).astype(bool),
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


def kis_flow_files(files: dict[str, Path], months: int | None, start, as_of, progress=None) -> tuple[dict[str, Path], str]:
    """With 한국투자 keys saved, bring the stored daily flows up to date and, when they cover the
    period, write the three KRX-layout files from them — otherwise keep the KRX files given.

    Stocks already stored up to the latest trading day are not fetched again. A past-date run
    cannot fetch (the API has only the recent month) and uses the store only if it reaches back.
    """
    try:
        key, secret = kis.load_keys()
    except RuntimeError:
        key = secret = ""
    if not key or not secret:
        return files, ""
    try:
        stocks, latest = kis_stocks_and_day()
        end = as_of or datetime.strptime(latest, "%Y%m%d").date()
        begin = start or _subtract_months(end, months)
        failed = kis.collect(stocks, key, secret, progress, last_day=latest) if as_of is None else []
        ok, line = kis.covers(stocks, begin, end)
        if failed:
            line += f", 이번 조회 실패 {len(failed)}건"
        if not ok:
            return files, line + " → 아직 기간이 모자라 KRX 파일로 분석"
        folder = Path.cwd() / "output" / "kis" / "파일" / f"{begin:%Y%m%d}~{end:%Y%m%d}"
        kis.write_krx_files(stocks, begin, end, folder)
        return {category: folder / f"{category}.xlsx" for category in CATEGORIES}, line + " → 한국투자 자료로 분석"
    except Exception as exc:  # the flows are a convenience; the KRX files still work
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
    "오너어닝(10년 평균, 억원)": "#,##0",
    "오너어닝(최근 1년, 억원)": "#,##0",
    "10년 평균 ROE(%)": "0.0",
    "최근 ROE(연간, %)": "0.0",
    "10년 평균 영업이익률(%)": "0.0",
    "현금 감정사 v3(%)": "0.0",
    "목표주가(원)": "#,##0",
    "52주 고가 대비(%)": "0.0",
}
# The 0–100 columns that decide the ranking: a yellow header and white→green shading by value.
HIGHLIGHT_COLUMNS = ("최종점수", "수급백분위", "가치백분위")
HIGHLIGHT_HEADER = "FFD966"
GROUP_COLORS = {"종합": "D9D9D9", "종목": "D9D9D9", "수급": "DDEBF7", "가치평가": "E2EFDA", "조회 정보": "F2F2F2",
                "촉매": "FFF2CC", "차트": "FCE4D6"}


def _style_sheet(sheet, groups: list[tuple[str, list[str]]] | None, formats: dict[str, str]) -> None:
    """Group-header row, frozen panes, filter, number formats and widths for one sheet."""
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
    for cells in sheet.iter_cols(min_row=header_row):
        number_format = formats.get(cells[0].value)
        if number_format:
            for cell in cells[1:]:
                cell.number_format = number_format
        width = max(len(str(cell.value or "")) for cell in cells)
        sheet.column_dimensions[cells[0].column_letter].width = min(max(width + 2, 10), 40)
        if cells[0].value in HIGHLIGHT_COLUMNS and sheet.max_row > header_row:
            cells[0].fill = PatternFill("solid", fgColor=HIGHLIGHT_HEADER)
            cells[0].font = Font(bold=True)
            letter = cells[0].column_letter
            sheet.conditional_formatting.add(
                f"{letter}{header_row + 1}:{letter}{sheet.max_row}",
                ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF",
                               end_type="num", end_value=100, end_color="63BE7B"),
            )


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
        if fixed_frame is not None:
            metadata = {
                **metadata,
                "고정+촉매 추천 시트": (
                    "2026-09-26 사용자 인식 전환(혼돈·고정·촉매)으로 추가한 목록. 수급 조건과 상관없이 KRX 파일의 모든 종목 중 "
                    f"시총 {MIN_MARKET_CAP / 1e8:,.0f}억 이상에서 고정(규칙 v3: 10년 장기보유 조건[업종 제외 없음, 10년 영업적자 0년(최소 7년 자료), 오너어닝 80% 연도 +, ROE 10%·부채 100% 미만·10년 평균 영업이익률 7% 중 2개, 주의 신호 없음] + 두 감정사 모두 + [각각 최근 1년과 10년 평균 중 낮은 이익으로 평가])을 통과한 종목만. "
                    "촉매는 필수가 아니라 가산점: " + " / ".join(f"{name}({group}) = {desc}" for name, (group, desc) in CATALYSTS.items())
                    + ". 가중치: 수급 상위 = 5점(제1촉매, 나머지를 다 합친 것보다 큼), 수급 = 2점, 추세·완전 정배열 = 1점씩(2026-09-26 사용자 결정)"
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
                        dx_picks, main_picks, fixed_all=fixed_frame, fixed_v2=fixed_v2,
                    )
                tracked = track_performance(history_path)
            except Exception as exc:  # tracking must never cost the user the main report
                tracked = None
                metadata = {**metadata, "성과 추적": f"이번 실행에서는 성과 추적을 만들지 못했습니다: {exc}"}
            if tracked is not None:
                summary_frame, detail_frame = tracked
                sheets["성과 요약"] = (summary_frame, None)
                sheets["성과 추적 상세"] = (detail_frame, None)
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

    formats = {**NUMBER_FORMATS, change: "0.00"}
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, (frame, groups) in sheets.items():
            frame.to_excel(writer, index=False, sheet_name=name, startrow=1 if groups else 0)
            if name == GUIDE_SHEET:
                _style_guide(writer.sheets[name])
                continue
            _style_sheet(writer.sheets[name], groups, formats)
        if excluded_list is not None:
            _append_excluded(writer.sheets["본질 통과"], excluded_list, small_caps)
    return output


def _fixed_sheets(fixed: pd.DataFrame, change: str) -> dict[str, tuple[pd.DataFrame, list | None]]:
    """The 고정+촉매 list (top picks) and every stock that passed the fixed point."""
    summary = [
        "순위", "종목명", "종목코드", "시장", "촉매 점수", *[catalyst_column(name) for name in CATALYSTS],
        "붙은 촉매", "현재종가(원)", "목표주가(원)", "저평가 여유(%)", "현금 감정사(%)", "이익 감정사(%)",
        "현금 적정주가(원)", "이익 적정주가(원)", "ROE(%)", "영업이익 증가율(%)",
    ]
    chart = ["120일선 위", "완전 정배열(10·20·60·120)", "정배열(20>60일선)", "1년 변동률(%)", "52주 고가 대비(%)", change]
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
        ("", "장기보유 조건(v3)", "업종으로는 빼지 않고(버핏처럼) 사이클을 견뎠는지 본다: 10년(자료 최소 7년) 동안 영업적자 0년, 오너어닝이 80% 연도 이상 플러스, ROE 10%·부채비율 100% 미만·10년 평균 영업이익률 7% 중 2개, 재무 주의 신호 없음"),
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
        ("", "고정+촉매 추천", "전 종목(시총 1,000억 이상) 중 고정을 통과한 종목을 촉매 점수(0~9: 수급 상위 30 5점·수급 2점·추세 1점·완전 정배열 1점) 높은 순, 같으면 ROE 순으로 최대 10개. 주 추천(규칙 v3, 2026-09-26 동결) — 이후 기준일로 판단. v2(5년·경기민감 제외·영업이익 2년 감소 탈락)는 성과 기록 '비교군: 고정+촉매 v2'로만"),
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
        ("", "촉매 점수 / 붙은 촉매", "수급(조건 통과) 2점·수급 상위 30 5점(제1촉매)·추세(120일선 위) 1점·완전 정배열(10≥20≥60≥120일선) 1점의 합, 0~9점. 수급 상위는 수급 조건 통과가 전제라 수급이 강하면 7점. 과거 재현(같은 종목·같은 여유끼리)에서 6개월 안 적정가 도달을 뚜렷이 높인 건 수급뿐(+10%p), 차트는 약한 플러스, 실적 개선은 효과 없어 뺌"),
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


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("스마트머니 주식 분석 — 엑셀 입력")
        root.geometry("1260x880")
        root.minsize(1100, 780)
        self.events: queue.Queue[tuple] = queue.Queue()

        base = Path.cwd()
        container = ttk.Frame(root)
        container.pack(fill="both", expand=True)
        body = ttk.Frame(container, padding=20)
        body.pack(side="left", fill="both", expand=True)
        self._build_rule_panel(container)
        ttk.Label(body, text="스마트머니 주식 분석", font=("맑은 고딕", 16, "bold")).pack(anchor="w")
        ttk.Label(
            body,
            text="직접 내려받은 투자자별 Excel 4개를 합친 뒤 시총·주가눌림을 분석하고, OpenDART 재무로 가치평가를 붙입니다. KRX에는 접속하지 않으며, 가격 데이터는 aikstockdata.com 공개 자료를 이용합니다.",
            wraplength=670,
        ).pack(anchor="w", pady=(5, 16))

        self.paths: dict[str, tk.StringVar] = {}
        for category in CATEGORIES:
            row = ttk.Frame(body)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=category, width=9).pack(side="left")
            value = tk.StringVar(value=str(base / f"{category}.xlsx"))
            self.paths[category] = value
            ttk.Entry(row, textvariable=value).pack(side="left", fill="x", expand=True, padx=8)
            ttk.Button(row, text="찾아보기", command=lambda c=category: self.choose_file(c)).pack(side="left")

        ttk.Label(
            body,
            text="기관 파일은 KRX '기관합계'(연기금 포함)로 받으세요. 외국인·기관합계 순매수, 개인 순매도 종목을 고릅니다. 3개 파일의 조회 기간과 아래 주가 변동 기준을 같게 맞추세요. 실행하면 입력 파일이 krx_data\\시작일~기준일 폴더에 자동 보관됩니다.",
            wraplength=670,
        ).pack(anchor="w", pady=(14, 10))
        period_row = ttk.Frame(body)
        period_row.pack(anchor="w", pady=(0, 10))
        ttk.Label(period_row, text="주가 변동 기준:").pack(side="left")
        # Picking N개월 fills 시작일 = 기준일 − N개월; typing a 시작일 of one's own switches to 커스텀
        # (2026-09-25 user request). Either way 시작일~기준일 is also the KRX query period.
        self.period = tk.StringVar(value="3개월")
        period_box = ttk.Combobox(
            period_row,
            textvariable=self.period,
            values=(*(f"{month}개월" for month in range(1, 13)), CUSTOM_PERIOD),
            state="readonly",
            width=7,
        )
        period_box.pack(side="left", padx=8)
        period_box.bind("<<ComboboxSelected>>", lambda _event: self.sync_start())
        ttk.Label(period_row, text="   시작일:").pack(side="left")
        self.start = tk.StringVar(value="")
        start_entry = ttk.Entry(period_row, textvariable=self.start, width=11)
        start_entry.pack(side="left", padx=6)
        start_entry.bind("<KeyRelease>", lambda _event: self.start_typed())
        ttk.Label(period_row, text="~  분석 기준일:").pack(side="left")
        self.as_of = tk.StringVar(value="")
        ttk.Entry(period_row, textvariable=self.as_of, width=11).pack(side="left", padx=6)
        ttk.Label(
            body,
            text="기준일을 비우면 최신 분석(시작일은 최신 가격일 − 선택한 개월). 과거 검증은 예: 20260825 — KRX 파일도 시작일~기준일로 받으세요.",
            wraplength=670,
        ).pack(anchor="w", pady=(0, 10))

        dart = ttk.LabelFrame(body, text="OpenDART 가치평가 — 인증키가 없으면 수급 분석만 저장", padding=10)
        dart.pack(fill="x", pady=(4, 12))
        ttk.Label(dart, text="인증키").grid(row=0, column=0, sticky="w")
        self.dart_key_path = Path.cwd() / "output" / "opendart" / "api_key.dpapi"
        try:
            saved_api_key = load_api_key(self.dart_key_path)
        except RuntimeError:
            saved_api_key = ""
        self.dart_key = tk.StringVar(value=saved_api_key)
        ttk.Entry(dart, textvariable=self.dart_key, show="*", width=44).grid(
            row=0, column=1, columnspan=5, sticky="ew", padx=6, pady=3
        )
        ttk.Label(dart, text="인증키는 이 Windows 계정에 암호화해 저장되며 다음 실행부터 자동 입력됩니다.", wraplength=660).grid(
            row=1, column=0, columnspan=6, sticky="w", padx=2, pady=(0, 3)
        )
        ttk.Label(dart, text="사업연도").grid(row=2, column=0, sticky="w")
        default_year, default_report = latest_report_default(datetime.now())
        self.dart_year = tk.StringVar(value=str(default_year))
        self.dart_year_entry = ttk.Entry(dart, textvariable=self.dart_year, width=7)
        self.dart_year_entry.grid(row=2, column=1, sticky="w", padx=6, pady=3)
        ttk.Label(dart, text="보고서").grid(row=2, column=2, sticky="e")
        self.dart_report_name = tk.StringVar(value=default_report)
        self.dart_report_box = ttk.Combobox(
            dart,
            textvariable=self.dart_report_name,
            values=tuple(REPORT_CODES),
            state="readonly",
            width=8,
        )
        self.dart_report_box.grid(row=2, column=3, sticky="w", padx=6, pady=3)
        self.dart_basis_note = tk.StringVar()
        ttk.Label(dart, textvariable=self.dart_basis_note, wraplength=660).grid(
            row=3, column=0, columnspan=6, sticky="w", padx=2, pady=(2, 0)
        )
        self.as_of.trace_add("write", lambda *_: self.sync_as_of())
        self.sync_as_of()
        dart.columnconfigure(1, weight=1)

        # 한국투자 Open API (2026-09-26): investor flows instead of downloading the KRX files by hand.
        # Read-only — the module has no order endpoint. Keys are kept encrypted like the OpenDART key.
        kis_box = ttk.LabelFrame(body, text="한국투자 수급 자동 수집(조회 전용) — 키가 없으면 KRX 파일을 그대로 씀", padding=10)
        kis_box.pack(fill="x", pady=(0, 12))
        try:
            saved_key, saved_secret = kis.load_keys()
        except RuntimeError:
            saved_key, saved_secret = "", ""
        self.kis_key, self.kis_secret = tk.StringVar(value=saved_key), tk.StringVar(value=saved_secret)
        ttk.Label(kis_box, text="App Key").grid(row=0, column=0, sticky="w")
        ttk.Entry(kis_box, textvariable=self.kis_key, show="*", width=30).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Label(kis_box, text="App Secret").grid(row=0, column=2, sticky="w")
        ttk.Entry(kis_box, textvariable=self.kis_secret, show="*", width=30).grid(row=0, column=3, sticky="ew", padx=6)
        self.kis_button = ttk.Button(kis_box, text="수급만 미리 받기", command=self.fetch_kis)
        self.kis_button.grid(row=0, column=4, padx=(6, 0))
        ttk.Label(
            kis_box,
            text="키를 한 번 넣어 두면 '분석 실행' 때 새 날짜만 알아서 받아 쌓고, 시작일~기준일이 다 쌓였으면 그 자료로 분석합니다(모자라면 위 KRX 파일로). "
                 "한 번에 최근 한 달 정도만 받을 수 있어 2~3주에 한 번 이상 실행해야 빈 날이 없습니다. 키는 이 Windows 계정에 암호화해 저장.",
            wraplength=660,
        ).grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))
        kis_box.columnconfigure(1, weight=1)
        kis_box.columnconfigure(3, weight=1)

        self.status = tk.StringVar(value="준비됨")
        ttk.Label(body, textvariable=self.status).pack(anchor="w", pady=(0, 8))
        self.bar = ttk.Progressbar(body, mode="determinate")
        self.bar.pack(fill="x", pady=(0, 10))
        self.run_button = ttk.Button(body, text="분석 실행", command=self.run)
        self.run_button.pack(fill="x")
        root.after(100, self.poll)

    def choose_file(self, category: str) -> None:
        selected = filedialog.askopenfilename(
            title=f"{category} Excel 선택",
            filetypes=(("Excel 파일", "*.xlsx"), ("모든 파일", "*.*")),
            initialdir=str(Path(self.paths[category].get()).parent),
        )
        if selected:
            self.paths[category].set(selected)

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

    def rule_start(self) -> str:
        """시작일 the chosen month count gives for the typed 기준일, blank when either is missing."""
        end = parse_day(self.as_of.get())
        if self.period.get() == CUSTOM_PERIOD or end is None:
            return ""
        return f"{_subtract_months(end, int(self.period.get().removesuffix('개월'))):%Y%m%d}"

    def sync_start(self) -> None:
        if self.period.get() != CUSTOM_PERIOD:
            self.start.set(self.rule_start())

    def sync_as_of(self) -> None:
        """Keep the displayed financial report aligned with the selected analysis date."""
        self.sync_start()
        raw_date = self.as_of.get().strip()
        as_of = parse_day(raw_date) if raw_date else None
        if raw_date and as_of is None:
            self.dart_basis_note.set("분석 기준일을 8자리 날짜로 입력하세요. 입력을 마치면 재무 기준이 자동으로 맞춰집니다.")
            return

        reference = datetime.combine(as_of, datetime.min.time()) if as_of else datetime.now()
        year, report_name = latest_report_default(reference)
        self.dart_year.set(str(year))
        self.dart_report_name.set(report_name)
        historical = as_of is not None
        self.dart_year_entry.configure(state="disabled" if historical else "normal")
        self.dart_report_box.configure(state="disabled" if historical else "readonly")
        if historical:
            self.dart_basis_note.set(
                f"과거 기준일 자동 적용: {year}년 {report_name} 보고서 (해당 날짜까지 제출기한 경과)"
            )
        else:
            self.dart_basis_note.set("최신 분석은 사업연도와 보고서를 직접 선택할 수 있습니다.")

    def start_typed(self) -> None:
        if self.period.get() != CUSTOM_PERIOD and self.start.get().strip() != self.rule_start():
            self.period.set(CUSTOM_PERIOD)

    def run(self) -> None:
        api_key = self.dart_key.get().strip()
        as_of = None
        if self.as_of.get().strip():
            as_of = parse_day(self.as_of.get())
            if as_of is None:
                messagebox.showerror("기준일 오류", "분석 기준일은 20260825처럼 8자리로 입력하거나 비워두세요.")
                return
            if as_of >= datetime.now().date():
                messagebox.showerror("기준일 오류", "과거 시점 분석은 오늘 이전 날짜만 가능합니다. 최신 분석은 비워두세요.")
                return
        start = None
        if self.period.get() == CUSTOM_PERIOD:
            start = parse_day(self.start.get())
            if start is None:
                messagebox.showerror("시작일 오류", "커스텀 기간은 시작일을 20260124처럼 8자리로 입력하세요.")
                return
            if start >= (as_of or datetime.now().date()):
                messagebox.showerror("시작일 오류", "시작일은 분석 기준일보다 앞선 날짜여야 합니다.")
                return
            # A typed day that is exactly N months back is just the N-month rule.
            months = next((m for m in range(1, 13) if as_of and _subtract_months(as_of, m) == start), None)
            if months:
                start = None
        else:
            months = int(self.period.get().removesuffix("개월"))
        year, report_code = 0, ""
        if api_key and as_of is not None:
            # A past-date run may only use statements already filed by then, whatever the screen shows.
            report_year, report_name = latest_report_default(datetime.combine(as_of, datetime.min.time()))
            year, report_code = report_year, REPORT_CODES[report_name]
        elif api_key:
            try:
                year = int(self.dart_year.get().strip())
                report_code = REPORT_CODES[self.dart_report_name.get()]
            except (ValueError, KeyError):
                messagebox.showerror("OpenDART 입력 오류", "사업연도와 보고서 종류를 확인하세요.")
                return
        files = {category: Path(self.paths[category].get().strip()) for category in CATEGORIES}
        if self.kis_key.get().strip() and self.kis_secret.get().strip():
            kis.save_keys(self.kis_key.get(), self.kis_secret.get())  # used by 분석 실행 from now on
        try:
            rules = self.read_rules()
        except ValueError as exc:
            messagebox.showerror("필터 조건 오류", str(exc))
            return
        if rules != FROZEN_RULES and not messagebox.askyesno(
            "사용자 조건으로 실행",
            "기본값과 다른 조건으로 돌립니다:\n\n" + "\n".join(f"• {c}" for c in rules.changes())
            + "\n\n결과 파일에 '_사용자조건'이 붙고 성과는 따로 기록됩니다. 계속할까요?",
        ):
            return
        if as_of is not None:
            warning = stale_input_warning(files, start or _subtract_months(as_of, months), as_of, Path.cwd())
            if warning and not messagebox.askyesno(
                "입력 파일 확인",
                f"{warning}\n새로 받은 파일로 바꾸지 않은 것 같습니다. 그래도 실행할까요?",
            ):
                return
        self.run_button.configure(state="disabled")
        self.status.set("파일을 읽고 합산하는 중...")
        threading.Thread(
            target=self.analyze,
            args=(files, months, api_key, year, report_code, as_of, start, rules),
            daemon=True,
        ).start()

    def analyze(
        self, files: dict[str, Path], months: int | None, api_key: str, year: int, report_code: str,
        as_of=None, start=None, rules: RuleParams = FROZEN_RULES,
    ) -> None:
        try:
            output_dir = Path.cwd() / "output"
            self.events.put(("status", "한국투자 수급 확인 중(새 날짜만 받음)..."))
            files, flow_note = kis_flow_files(
                files, months, start, as_of,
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
                        output_dir / "opendart" / "corpCode.zip",
                        progress=lambda current, total, name: self.events.put(
                            ("dart_progress", current, total, name)
                        ),
                        prices=past_prices(universe, as_of) if as_of is not None else None,
                    )
                    # OpenDART allows about 20,000 calls a day; once over it every later company comes back empty,
                    # and a list ranked on half the financials would look complete while it is not.
                    if any("020" in str(error.get("오류", "")) for error in dart_errors):
                        raise RuntimeError(
                            "OpenDART 하루 조회 한도를 넘었습니다(오류 020). 재무가 일부 빠진 추천은 믿을 수 없어 "
                            "수급 결과만 저장합니다. 한도가 풀리는 내일 다시 실행하세요"
                        )
                    save_api_key(api_key, output_dir / "opendart" / "api_key.dpapi")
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

            output = write_analysis_report(
                scores, valuation, errors, metadata, months, output_dir,
                history_path=output_dir / "history" / "추천기록.csv",
                as_of=as_of,
                start=start,
                rules=rules,
                universe=universe,
            )
            # KRX files carry no dates and get overwritten by the next download; file this run's inputs
            # under their period so it can be redone (a price-data fix needed exactly that).
            period = re.search(r"(\d{8})~(\d{8})", output.name)
            if period:
                start, end = (datetime.strptime(day, "%Y%m%d").date() for day in period.groups())
                if as_of is None:  # a past-date run was already checked before it started
                    warning = stale_input_warning(files, start, end, Path.cwd())
                    if warning:
                        skipped = (skipped + "\n" if skipped else "") + f"확인 필요: {warning}"
                archive_krx_inputs(files, start, end, Path.cwd())
            self.events.put(("done", str(output.resolve()), len(scores), per_count, len(errors), skipped, warnings))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def fetch_kis(self) -> None:
        key, secret = self.kis_key.get().strip(), self.kis_secret.get().strip()
        if not key or not secret:
            messagebox.showerror("한국투자 키", "App Key와 App Secret을 입력하세요 (KIS Developers에서 발급).")
            return
        end = parse_day(self.as_of.get()) if self.as_of.get().strip() else datetime.now().date() - timedelta(days=1)
        if end is None:
            messagebox.showerror("기준일 오류", "분석 기준일은 20260825처럼 8자리로 입력하거나 비워두세요.")
            return
        if self.period.get() == CUSTOM_PERIOD:
            start = parse_day(self.start.get())
            if start is None:
                messagebox.showerror("시작일 오류", "커스텀 기간은 시작일을 8자리로 입력하세요.")
                return
        else:
            start = _subtract_months(end, int(self.period.get().removesuffix("개월")))
        kis.save_keys(key, secret)
        self.kis_button.configure(state="disabled")
        self.status.set("한국투자에서 수급을 받는 중...")
        threading.Thread(target=self._fetch_kis, args=(key, secret, start, end), daemon=True).start()

    def _fetch_kis(self, key: str, secret: str, start, end) -> None:
        try:
            stocks, latest = kis_stocks_and_day()
            errors = kis.collect(
                stocks, key, secret,
                progress=lambda current, total, name: self.events.put(("kis_progress", current, total, name)),
                last_day=latest,
            )
            folder = Path.cwd() / "output" / "kis" / "파일" / f"{start:%Y%m%d}~{end:%Y%m%d}"
            report = kis.write_krx_files(stocks, start, end, folder)
            first, last = kis.coverage()
            self.events.put(("kis_done", folder, report, first, last, errors))
        except Exception as exc:
            self.events.put(("kis_error", str(exc)))

    def poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "status":
                    self.status.set(event[1])
                elif event[0] == "progress":
                    _, current, total, name = event
                    self.bar.configure(maximum=max(total, 1), value=current)
                    self.status.set(f"가격 조회 {current:,}/{total:,} — {name}")
                elif event[0] == "dart_progress":
                    _, current, total, name = event
                    self.bar.configure(maximum=max(total, 1), value=current)
                    self.status.set(f"OpenDART {current:,}/{total:,} 종목 — {name}")
                elif event[0] == "done":
                    _, output, scored, per_count, errors, skipped, warnings = event
                    self.run_button.configure(state="normal")
                    summary = f"수급 점수 {scored:,}개"
                    if per_count is not None:
                        summary += f", PER 산출 {per_count:,}개"
                    summary += f", 조회 오류 {errors:,}건"
                    self.status.set(f"완료: {summary}")
                    message = f"{summary}\n" + (f"\n{skipped}\n" if skipped else "") + f"\nExcel 저장 위치:\n{output}"
                    if warnings:
                        message = "⚠️ 데이터 누락 경고\n\n" + "\n\n".join(f"• {w}" for w in warnings) + "\n\n" + message
                        messagebox.showwarning("분석 완료 (데이터 누락 확인 필요)", message)
                    elif skipped and per_count is None and self.dart_key.get().strip():
                        messagebox.showwarning("분석 완료 (가치평가 실패)", message)
                    else:
                        messagebox.showinfo("분석 완료", message)
                elif event[0] == "kis_progress":
                    _, current, total, name = event
                    self.bar.configure(maximum=max(total, 1), value=current)
                    self.status.set(f"한국투자 수급 {current:,}/{total:,} — {name}")
                elif event[0] == "kis_done":
                    _, folder, report, first, last, errors = event
                    self.kis_button.configure(state="normal")
                    for category in CATEGORIES:
                        self.paths[category].set(str(folder / f"{category}.xlsx"))
                    short = report["시작일 못 미친 종목"]
                    message = (
                        f"{report['종목수']:,}개 종목의 수급 파일을 만들어 위 파일 칸에 넣었습니다.\n"
                        f"쌓인 자료: {first} ~ {last} (종목 대부분 기준), 조회 실패 {len(errors)}건\n폴더: {folder}"
                    )
                    self.status.set("한국투자 수급 파일 준비 완료")
                    if short:
                        messagebox.showwarning(
                            "수급 기간 부족",
                            message + f"\n\n⚠️ {short:,}개 종목은 쌓인 자료가 시작일까지 닿지 않아 기간 합계가 짧습니다. "
                            "매일 받아 쌓으면 채워집니다 — 그 전에는 분석 결과를 판단에 쓰지 마세요.",
                        )
                    else:
                        messagebox.showinfo("한국투자 수급", message)
                elif event[0] == "kis_error":
                    self.kis_button.configure(state="normal")
                    self.status.set("한국투자 수급 받기 실패")
                    messagebox.showerror("한국투자 수급 오류", event[1])
                elif event[0] == "error":
                    self.run_button.configure(state="normal")
                    self.status.set("처리 중 오류가 발생했습니다.")
                    messagebox.showerror("분석 오류", event[1])
        except queue.Empty:
            pass
        self.root.after(100, self.poll)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
