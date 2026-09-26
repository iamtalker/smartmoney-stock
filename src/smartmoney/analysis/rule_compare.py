"""Compare candidate ranking rules on every past run, without rerunning the program.

Each result workbook keeps the full supply ranking (수급 전체 분석) and every candidate's
financials (가치평가 전체), so any rule can be replayed on any 기준일 and judged by what its
picks did over a fixed 1 and 3 months afterwards. Run with:

    .venv\\Scripts\\python -m smartmoney.analysis.rule_compare   (PYTHONPATH=src)

It writes output/검증/비교도구/후보공식_비교_실행{시각}.xlsx (keeping only the last few) and changes nothing else.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook

from .price import BASE_URL, MAX_WORKERS, _get_json, _subtract_months
from .valuation import cyclical_industry
from .tracking import HORIZONS, INDEX_BY_MARKET, _at_horizon, _closes, _day, _last_close

PICK_COUNT = 10  # picks per supply-ranked rule, matching the 수급만 상위 10 comparison group
ROE_POOL = 30  # rule D takes the best ROE among this many top supply stocks
MIN_MARKET_CAP = 1_000 * 1e8
OUTPUT = Path("output")
# A working file for checking the rules, not for the user: kept apart from the result workbooks.
COMPARE_DIR = OUTPUT / "검증" / "비교도구"
KEEP_COMPARISONS = 3
# Added 2026-09-25 after HJ중공업 (조선, +36% in the three weeks before 04-24) fell ~50% in D's picks.
# Thresholds fixed before replaying; these are post-hoc diagnostics, not preregistered rules.
RUNUP_DAYS = 20  # trading days before 기준일
RUNUP_LIMIT = 20.0  # %, rise over RUNUP_DAYS above which a stock counts as just spiked
# Found 2026-09-25 by looking back over 16 기준일: candidates below their 120-day average (a half-year
# downtrend) trailed the rest by ~15%p over 6 months. Registered then, so only 기준일 after 2026-09-25
# can confirm it; the earlier dates are where it was found.
TREND_DAYS = 120
TREND_RULE_REGISTERED = "2026-09-25"

RULES = {
    "A 수급만 상위 10": "시총 1,000억 이상 수급 후보를 수급가격점수 순으로 10개 (재무 무관)",
    "B 수급 + 위험 제외": "A에서 최근 12개월 적자·자본잠식·5년 평균 오너어닝 마이너스·재무 자료 없음을 빼고 10개",
    "C 수급 + 최근 흑자만": "A에서 최근 12개월 적자·자본잠식·재무 자료 없음만 빼고 10개 (과거 적자 이력 허용 = 흑자 전환 허용)",
    "D 수급 상위 30 중 ROE 상위 10": "수급 상위 30개 중 ROE(TTM)가 높은 10개",
    "E 지금 방식 (본질 통과)": "버핏 게이트 + 상승여력 > 0 통과 종목 전부 (그날 실행 결과 그대로)",
    "F 코스닥 20일선 전환": "기준일 코스닥이 20일 이동평균 위면 A, 아래면 E",
    "G 코스피 20일선 전환": "기준일 코스피가 20일 이동평균 위면 A, 아래면 E",
    "H 코스닥 60일선 전환": "기준일 코스닥이 60일 이동평균 위면 A, 아래면 E",
    "I 시장별 균형 5+5": "코스피·코스닥 각각 수급가격점수 상위 5개씩 (한쪽 시장 쏠림 방지)",
    "J 시장별 균형 + 위험 제외 5+5": "B의 위험 제외 조건을 적용한 뒤 코스피·코스닥 각각 상위 5개씩",
    # Checks asked for by the external review: is it ROE, the narrower pool, or chance?
    "A2 수급 상위 10 (재무 있는 종목만)": "A에서 재무제표 없는 종목(우선주 등)을 빼고 10개 — 우선주 효과 제거",
    "D20 수급 상위 20 중 ROE 상위 10": "D의 후보 폭 민감도",
    "D50 수급 상위 50 중 ROE 상위 10": "D의 후보 폭 민감도",
    "K 수급 상위 30 중 ROE 하위 10": "ROE가 정말 효과인지 — 반대쪽",
    "L 수급 상위 30 중 ROE 중간 10": "ROE가 정말 효과인지 — 중간",
    "O 수급 상위 30 전체": "D의 효과가 30개로 좁힌 효과인지 확인",
    "D-C D에서 경기민감 업종 제외": "수급 상위 30개에서 경기민감 업종(조선·철강·건설 등, 버핏 게이트와 같은 목록)을 빼고 ROE 상위 10 (사후 진단)",
    "D-R D에서 최근 급등 제외": f"수급 상위 30개에서 기준일 전 {RUNUP_DAYS}거래일 {RUNUP_LIMIT:g}% 넘게 오른 종목을 빼고 ROE 상위 10 (사후 진단)",
    "D-CR D에서 경기민감·최근 급등 모두 제외": "D-C와 D-R 조건을 함께 적용 (사후 진단)",
    "D-T D에서 120일선 아래 제외": (
        f"수급 상위 30개에서 기준일 종가가 {TREND_DAYS}일 이동평균 아래(장기 하락 추세)인 종목을 빼고 ROE 상위 10 "
        f"({TREND_RULE_REGISTERED} 과거 결과를 보고 찾아 등록 — 그 이후 기준일로만 판단)"
    ),
    "D-M D 시장 균형 5+5": (
        "수급 상위 30개 중 코스피·코스닥 각각 ROE 상위 5개씩 — 한 시장이 5개 미만이면 빈자리 안 채움 "
        "(D가 코스닥 73%로 쏠리고 코스닥 종목의 큰 손실이 잦아 사용자 제안, 2026-09-25 등록 — 그 이후 기준일로만 판단)"
    ),
    "D-ROA 수급 상위 30 중 ROA 상위 10": "D에서 ROE 대신 총자산영업이익률(ROA 열)로 순위 (진단)",
    "D-RR 수급 상위 30 중 ROE·ROA 순위 합 상위 10": "상위 30개 안에서 ROE 순위와 ROA 순위를 더해 작은 순 10개 — 둘 다 좋은 종목 (진단)",
    "D-V 수급 상위 30 중 해자+저평가만": (
        "수급 상위 30개 중 버핏 게이트 통과(해자: 5년 흑자·오너어닝·비경기민감 + 선택 2개) 이고 상승여력 > 0(내재가치보다 쌈)인 "
        "종목만 ROE 순 최대 10개, 빈자리 안 채움 — 사용자 원칙 '사는 이유는 수급·ROE, 버티는 이유는 해자·저평가' (2026-09-25 등록)"
    ),
    "D-V전체 해자+저평가 먼저, 수급순 10": "외부 검토 제안: 시총 1,000억 이상 전 후보에 해자+저평가를 먼저 걸고 수급가격점수 순 10개 (진단)",
    "D-V근접 상위30 중 해자+상승여력>-20%": "외부 검토 제안: D-V의 저평가 조건을 상승여력 > -20%로 완화 (진단)",
    "D-V상승여력순 D-V를 상승여력 순으로": "외부 검토 제안: D-V 최종 정렬을 ROE 대신 상승여력 순 (진단)",
    "D-V수급순 D-V를 수급가격점수 순으로": "외부 검토 제안: D-V 최종 정렬을 ROE 대신 수급가격점수 순 (진단)",
    "D-V2 수급 상위 30 중 장기보유+현금·이익 감정사 모두>0": (
        "주 추천(2026-09-25 확정): 수급 상위 30개 중 장기보유 조건 통과이고 현금 감정사(보수적 오너어닝 가치+순현금)와 "
        "이익 감정사(RIM, 초과이익 지속계수 0.9)가 모두 > 0, ROE 순 최대 10 (그 이후 기준일로만 판단)"
    ),
    "D-V평균 수급 상위 30 중 장기보유+평균 상승여력>0": (
        "구버전(2026-09-25 하루 동안 주 추천): 다섯 감정사(기본·보수적·순현금 반영·RIM·그레이엄) 상승여력 평균 > 0, ROE 순 최대 10 "
        "(사용자 결정 2026-09-25 등록 — 그 이후 기준일로만 판단)"
    ),
    "D-Q 수급 상위 30 중 해자만": "D-V에서 저평가 조건을 뺌(버핏 게이트만) — 내재가치 모델이 성장주에 가혹한지 확인 (2026-09-25 등록)",
    "D-X 발견 5가지 모두 적용": (
        "흑자(ROE>0)·120일선 위 종목만 → 주가 감점 없이 투입률 순 상위 30 → 코스피·코스닥 각각 ROE 상위 5 "
        "(2026-09-25 상·하위 10% 종목 공통점에서 도출, 사용자 결정으로 등록 — 같은 데이터로 만든 규칙이라 과거 성과는 부풀려짐, 이후 기준일로만 판단)"
    ),
    "D-X−흑자": "D-X에서 흑자 조건만 뺌 (요소 기여 확인용)",
    "D-X−120일선": "D-X에서 120일선 조건만 뺌 (요소 기여 확인용)",
    "D-X−감점없음": "D-X에서 주가 감점을 되살림(수급가격점수 순) (요소 기여 확인용)",
    "D-X−시장균형": "D-X에서 5+5 대신 ROE 상위 10 (요소 기여 확인용)",
    "D-T0 D에서 120일선 아래만 빼기(빈자리 안 채움)": (
        f"D의 10종목 중 {TREND_DAYS}일 이동평균 아래 종목만 빼고 나머지만 보유 — 대체 종목 없음 "
        f"(사용자 제안, {TREND_RULE_REGISTERED} 등록 — 그 이후 기준일로만 판단)"
    ),
    "전체 후보 (기준선)": "시총 1,000억 이상 수급 후보 전부",
}
# Fixed before looking at any hold-out date (2025 and every future 기준일): only these are judged there.
PREREGISTERED = (
    "A 수급만 상위 10", "D 수급 상위 30 중 ROE 상위 10", "E 지금 방식 (본질 통과)", "D-T D에서 120일선 아래 제외",
    "D-T0 D에서 120일선 아래만 빼기(빈자리 안 채움)", "D-M D 시장 균형 5+5", "D-X 발견 5가지 모두 적용",
    "D-V 수급 상위 30 중 해자+저평가만", "D-Q 수급 상위 30 중 해자만", "D-V평균 수급 상위 30 중 장기보유+평균 상승여력>0",
    "D-V2 수급 상위 30 중 장기보유+현금·이익 감정사 모두>0",
)
COST = 0.5  # %, round-trip commission, tax and slippage assumed for small caps
PER_MARKET = 5  # picks per market for the balanced rules


def _runs() -> dict[date, Path]:
    """Latest result workbook for each 기준일, read from the file name (시작일~기준일_실행시각)."""
    runs: dict[date, tuple[str, Path]] = {}
    folders = (OUTPUT, OUTPUT / "검증용", OUTPUT / "추천", OUTPUT / "검증" / "기준일별")
    names = ("스마트머니_분석_*~*_실행*.xlsx", "추천종목_*기준*.xlsx")
    for path in [p for folder in folders for pattern in names for p in folder.glob(pattern)]:
        match = re.search(r"~(\d{8})_실행", path.name) or re.search(r"추천종목_(\d{4})-(\d{2})-(\d{2})기준", path.name)
        if not match or "_사용자조건" in path.name or path.name.startswith("~"):  # user-chosen rules are not the record being judged
            continue
        day = datetime.strptime("".join(match.groups()), "%Y%m%d").date()
        stamp = f"{path.stat().st_mtime:015.3f}"
        # A run without financials (no key, or the OpenDART daily limit) cannot be replayed here.
        if "가치평가 전체" not in load_workbook(path, read_only=True).sheetnames:
            continue
        if day not in runs or stamp > runs[day][0]:
            runs[day] = (stamp, path)
    return {day: path for day, (_, path) in sorted(runs.items())}


def _read_run(path: Path) -> tuple[pd.DataFrame, set[str]]:
    """Eligible supply candidates in supply order, joined with financials, and the E picks."""
    supply = pd.read_excel(path, "수급 전체 분석", dtype={"종목코드": str})
    supply["종목코드"] = supply["종목코드"].str.zfill(6)
    supply = supply.loc[supply["시가총액(원)"] >= MIN_MARKET_CAP].sort_values("수급가격점수", ascending=False)
    value = pd.read_excel(path, "가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
    value["종목코드"] = value["종목코드"].str.zfill(6)
    keep = ["종목코드", "순이익(TTM, 억원)", "주의 신호", "오너어닝(5년 평균, 억원)", "ROE(%)", "재무제표 기준", "업종코드", "ROA(총자산영업이익률, %)", "가치점수 근거", "상승여력(%)", "보수적 상승여력(%)", "순현금 반영 상승여력(%)", "PBR(배)", "5년 평균 ROE(%)"]
    frame = supply.merge(value[keep], on="종목코드", how="left")
    # Same five appraisers as the program's main list (gui_excel.UPSIDE_COLUMNS).
    pbr = pd.to_numeric(frame["PBR(배)"], errors="coerce").where(lambda value: value > 0)
    roe5 = pd.to_numeric(frame["5년 평균 ROE(%)"], errors="coerce")
    frame["RIM 상승여력(%)"] = (roe5 / 10 / pbr - 1) * 100
    frame["그레이엄 상승여력(%)"] = ((22.5 * (roe5 / 100).clip(lower=0)) ** 0.5 / pbr - 1) * 100
    frame["평균 상승여력"] = frame[
        ["상승여력(%)", "보수적 상승여력(%)", "순현금 반영 상승여력(%)", "RIM 상승여력(%)", "그레이엄 상승여력(%)"]
    ].mean(axis=1)
    # D-V2 (the program's main list since 2026-09-25): both strict appraisers must be positive.
    cash = frame["보수적 상승여력(%)"] + (frame["순현금 반영 상승여력(%)"] - frame["상승여력(%)"]).fillna(0)
    earnings = ((1 + (roe5 / 100 - 0.10) * 0.9 / (1.10 - 0.9)) / pbr - 1) * 100
    frame["저평가 여유"] = pd.concat([cash, earnings], axis=1).min(axis=1, skipna=False)
    picks = pd.read_excel(path, "본질 통과", header=1, dtype={"종목코드": str})
    picks = picks.loc[pd.to_numeric(picks["최종순위"], errors="coerce").notna()]
    return frame.reset_index(drop=True), set(picks["종목코드"].str.zfill(6))


def _above_average(rows: list[tuple[date, float]], day: date, length: int) -> bool | None:
    past = [close for when, close in rows if when <= day]
    if len(past) < length:
        return None
    return past[-1] > sum(past[-length:]) / length


def _picks(
    frame: pd.DataFrame, gated: set[str], regime: dict[str, bool | None], market_of: dict[str, str],
    runup: dict[str, float | None],
    downtrend: dict[str, bool],
) -> dict[str, list[str]]:
    has_statements = frame["재무제표 기준"].fillna("") != ""
    losing = frame["순이익(TTM, 억원)"].fillna(0) <= 0
    impaired = frame["주의 신호"].fillna("").str.contains("자본잠식")
    negative_owner = frame["오너어닝(5년 평균, 억원)"].fillna(0) <= 0
    top = lambda mask: frame.loc[mask, "종목코드"].head(PICK_COUNT).tolist()  # noqa: E731
    everyone = pd.Series(True, index=frame.index)
    a = top(everyone)
    e = [code for code in frame["종목코드"] if code in gated]
    pool = frame.head(ROE_POOL).dropna(subset=["ROE(%)"])
    by_roe = pool.sort_values("ROE(%)", ascending=False)["종목코드"].tolist()
    middle = max((len(by_roe) - PICK_COUNT) // 2, 0)

    def roe_top(size: int) -> list[str]:
        return frame.head(size).dropna(subset=["ROE(%)"]).nlargest(PICK_COUNT, "ROE(%)")["종목코드"].tolist()

    cyclical = frame["업종코드"].fillna("").map(lambda code: cyclical_industry(str(code)) is not None)
    spiked = frame["종목코드"].map(lambda code: (runup.get(code) or 0) > RUNUP_LIMIT)
    falling = frame["종목코드"].map(lambda code: downtrend.get(code, False))

    def combo(profitable=True, trend=True, no_penalty=True, balance=True) -> list[str]:
        keep = frame["ROE(%)"].notna()
        if profitable:
            keep &= frame["ROE(%)"] > 0
        if trend:
            keep &= ~frame["종목코드"].map(lambda code: downtrend.get(code, False))
        chosen = frame.loc[keep]
        if no_penalty:
            chosen = chosen.sort_values("투입률(%)", ascending=False)
        chosen = chosen.head(ROE_POOL)
        if not balance:
            return chosen.nlargest(PICK_COUNT, "ROE(%)")["종목코드"].tolist()
        place = chosen["종목코드"].map(market_of)
        return [
            code for name in ("KOSPI", "KOSDAQ")
            for code in chosen.loc[place == name].nlargest(PER_MARKET, "ROE(%)")["종목코드"]
        ]

    def moat_top(
        cheap: bool, floor: float = 0.0, pool_size: int | None = ROE_POOL, order: str = "ROE(%)", column: str = "상승여력(%)",
        recheck_cyclical: bool = False,
    ) -> list[str]:
        # Same gate as the program's 본질 통과 sheet: "버핏 상승여력…" means every Buffett check passed.
        top30 = frame.head(pool_size) if pool_size else frame
        keep = top30["가치점수 근거"].fillna("").str.startswith("버핏 상승여력")
        if recheck_cyclical:
            # Saved results predate the wider cyclical list (2026-09-25); apply it to replay D-V2 as frozen.
            keep &= top30["업종코드"].fillna("").map(lambda code: cyclical_industry(str(code)) is None)
        if cheap:
            keep &= top30[column] > floor
        chosen = top30.loc[keep].dropna(subset=["ROE(%)"])
        if order == "수급":  # frame is already in supply-score order
            return chosen["종목코드"].head(PICK_COUNT).tolist()
        return chosen.nlargest(PICK_COUNT, order)["종목코드"].tolist()

    def roe_top_without(mask: pd.Series) -> list[str]:
        kept = frame.head(ROE_POOL).loc[~mask.head(ROE_POOL)].dropna(subset=["ROE(%)"])
        return kept.nlargest(PICK_COUNT, "ROE(%)")["종목코드"].tolist()

    switch = lambda above: a if above else e  # noqa: E731
    market = frame["종목코드"].map(market_of)
    safe = has_statements & ~losing & ~impaired & ~negative_owner
    balanced = lambda mask: [  # noqa: E731
        code for name in ("KOSPI", "KOSDAQ") for code in frame.loc[mask & (market == name), "종목코드"].head(PER_MARKET)
    ]
    return {
        "A 수급만 상위 10": a,
        "B 수급 + 위험 제외": top(has_statements & ~losing & ~impaired & ~negative_owner),
        "C 수급 + 최근 흑자만": top(has_statements & ~losing & ~impaired),
        "D 수급 상위 30 중 ROE 상위 10": pool.nlargest(PICK_COUNT, "ROE(%)")["종목코드"].tolist(),
        "E 지금 방식 (본질 통과)": e,
        "F 코스닥 20일선 전환": switch(regime["코스닥20"]),
        "G 코스피 20일선 전환": switch(regime["코스피20"]),
        "H 코스닥 60일선 전환": switch(regime["코스닥60"]),
        "I 시장별 균형 5+5": balanced(everyone),
        "J 시장별 균형 + 위험 제외 5+5": balanced(safe),
        "A2 수급 상위 10 (재무 있는 종목만)": top(has_statements),
        "D20 수급 상위 20 중 ROE 상위 10": roe_top(20),
        "D50 수급 상위 50 중 ROE 상위 10": roe_top(50),
        "K 수급 상위 30 중 ROE 하위 10": by_roe[-PICK_COUNT:],
        "L 수급 상위 30 중 ROE 중간 10": by_roe[middle:middle + PICK_COUNT],
        "O 수급 상위 30 전체": frame["종목코드"].head(ROE_POOL).tolist(),
        "D-C D에서 경기민감 업종 제외": roe_top_without(cyclical),
        "D-R D에서 최근 급등 제외": roe_top_without(spiked),
        "D-CR D에서 경기민감·최근 급등 모두 제외": roe_top_without(cyclical | spiked),
        "D-T D에서 120일선 아래 제외": roe_top_without(falling),
        "D-M D 시장 균형 5+5": [
            code for name in ("KOSPI", "KOSDAQ")
            for code in pool.loc[pool["종목코드"].map(market_of) == name].nlargest(PER_MARKET, "ROE(%)")["종목코드"]
        ],
        "D-ROA 수급 상위 30 중 ROA 상위 10": frame.head(ROE_POOL).dropna(subset=["ROA(총자산영업이익률, %)"]).nlargest(PICK_COUNT, "ROA(총자산영업이익률, %)")["종목코드"].tolist(),
        "D-RR 수급 상위 30 중 ROE·ROA 순위 합 상위 10": (
            frame.head(ROE_POOL).dropna(subset=["ROE(%)", "ROA(총자산영업이익률, %)"])
            .assign(_rank=lambda f: f["ROE(%)"].rank(ascending=False) + f["ROA(총자산영업이익률, %)"].rank(ascending=False))
            .nsmallest(PICK_COUNT, "_rank")["종목코드"].tolist()
        ),
        "D-V 수급 상위 30 중 해자+저평가만": moat_top(cheap=True),
        "D-Q 수급 상위 30 중 해자만": moat_top(cheap=False),
        "D-V평균 수급 상위 30 중 장기보유+평균 상승여력>0": moat_top(cheap=True, column="평균 상승여력"),
        "D-V2 수급 상위 30 중 장기보유+현금·이익 감정사 모두>0": moat_top(cheap=True, column="저평가 여유", recheck_cyclical=True),
        "D-V전체 해자+저평가 먼저, 수급순 10": moat_top(cheap=True, pool_size=None, order="수급"),
        "D-V근접 상위30 중 해자+상승여력>-20%": moat_top(cheap=True, floor=-20.0),
        "D-V상승여력순 D-V를 상승여력 순으로": moat_top(cheap=True, order="상승여력(%)"),
        "D-V수급순 D-V를 수급가격점수 순으로": moat_top(cheap=True, order="수급"),
        "D-X 발견 5가지 모두 적용": combo(),
        "D-X−흑자": combo(profitable=False),
        "D-X−120일선": combo(trend=False),
        "D-X−감점없음": combo(no_penalty=False),
        "D-X−시장균형": combo(balance=False),
        "D-T0 D에서 120일선 아래만 빼기(빈자리 안 채움)": [
            code for code in pool.nlargest(PICK_COUNT, "ROE(%)")["종목코드"] if not downtrend.get(code, False)
        ],
        "전체 후보 (기준선)": frame["종목코드"].tolist(),
    }


def compare() -> Path:
    runs = _runs()
    if not runs:
        raise SystemExit("output 폴더에 '시작일~기준일_실행' 형식의 결과 파일이 없습니다.")
    quotes = _get_json(f"{BASE_URL}/quotes.json")
    items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    market_of = {str(item.get("종목코드") or item.get("code") or "").zfill(6): item.get("mrktCtg", "") for item in items}
    last_day = _day(quotes.get("as_of_iso") or quotes.get("as_of"))
    index_series = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
    index_rows = {
        name: sorted((when, float(close)) for day, close in series.get("rows", []) if (when := _day(day)))
        for name, series in index_series.items()
    }

    loaded = {day: _read_run(path) for day, path in runs.items()}
    codes = sorted({code for frame, _ in loaded.values() for code in frame["종목코드"]})
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        series = dict(zip(codes, executor.map(_closes, codes)))

    detail_rows, regime_rows = [], []
    for day, (frame, gated) in loaded.items():
        regime = {
            f"{name}{length}": _above_average(index_rows.get(name, []), day, length)
            for name in ("코스피", "코스닥") for length in (20, 60)
        }
        regime_rows.append({"기준일": day, **{f"{key[:3]} {key[3:]}일선 위": value for key, value in regime.items()}})
        names = dict(zip(frame["종목코드"], frame["종목명"]))
        caps = dict(zip(frame["종목코드"], frame["시가총액(원)"]))
        # Size terciles of this day's candidates, for a same-market, same-size benchmark.
        edges = frame["시가총액(원)"].quantile([1 / 3, 2 / 3]).tolist()
        runup, downtrend = {}, {}
        for code in frame["종목코드"]:
            past = [close for when, close in series.get(code, ([], []))[0] if when <= day]
            # Too short a history to have a 120-day average counts as no downtrend.
            downtrend[code] = len(past) >= TREND_DAYS and past[-1] < sum(past[-TREND_DAYS:]) / TREND_DAYS
            # A split inside the window would fake a move; those stocks were already dropped for past days.
            runup[code] = (past[-1] / past[-1 - RUNUP_DAYS] - 1) * 100 if len(past) > RUNUP_DAYS else None
        for rule, picked in _picks(frame, gated, regime, market_of, runup, downtrend).items():
            for code in picked:
                closes, breaks = series.get(code, ([], []))
                base = _last_close(closes, day)
                row = {
                    "기준일": day, "공식": rule, "종목코드": code, "종목명": names.get(code, ""),
                    "시장": market_of.get(code, ""), "시가총액(원)": caps.get(code),
                    "시총 구간": sum(caps.get(code, 0) > edge for edge in edges),
                }
                for months in HORIZONS:
                    value, peak = _at_horizon(closes, breaks, day, base, months, last_day)
                    index = index_rows.get(INDEX_BY_MARKET.get(str(market_of.get(code, ""))), [])
                    end = _subtract_months(day, -months)
                    first = _last_close(index, day)
                    last = _last_close(index, end) if last_day and end <= last_day else None
                    row[f"{months}개월 수익률(%)"] = value
                    row[f"{months}개월 초과수익률(%)"] = (
                        value - (last / first - 1) * 100 if value is not None and first and last else None
                    )
                    row[f"{months}개월 내 최대 상승률(%)"] = peak
                detail_rows.append(row)

    detail = pd.DataFrame(detail_rows)
    # Benchmarks from the candidates themselves (equal weight), since the KOSPI index was carried by a
    # few mega caps these mid caps could never match: same market, and same market and size tercile.
    pool = detail.loc[detail["공식"] == "전체 후보 (기준선)"]
    for months in HORIZONS:
        column = f"{months}개월 수익률(%)"
        same_market = pool.groupby(["기준일", "시장"])[column].mean()
        same_size = pool.groupby(["기준일", "시장", "시총 구간"])[column].mean()
        detail[f"{months}개월 동일가중 대비(%p)"] = detail[column] - pd.Series(
            [same_market.get((d, m)) for d, m in zip(detail["기준일"], detail["시장"])], index=detail.index, dtype=float
        )
        detail[f"{months}개월 시총유사 대비(%p)"] = detail[column] - pd.Series(
            [same_size.get((d, m, s)) for d, m, s in zip(detail["기준일"], detail["시장"], detail["시총 구간"])],
            index=detail.index, dtype=float,
        )
    by_day = (
        detail.groupby(["공식", "기준일"], sort=False)
        .agg(
            종목수=("종목코드", "count"),
            **{f"{m}개월 평균(%)": (f"{m}개월 수익률(%)", "mean") for m in HORIZONS},
            **{f"{m}개월 중앙값(%)": (f"{m}개월 수익률(%)", "median") for m in HORIZONS},
            **{f"{m}개월 초과(%)": (f"{m}개월 초과수익률(%)", "mean") for m in HORIZONS},
            **{f"{m}개월 동일가중 대비(%p)": (f"{m}개월 동일가중 대비(%p)", "mean") for m in HORIZONS},
            **{f"{m}개월 시총유사 대비(%p)": (f"{m}개월 시총유사 대비(%p)", "mean") for m in HORIZONS},
            코스피비중=("시장", lambda values: (values == "KOSPI").mean() * 100),
        )
        .reset_index()
    )
    # Market-neutral: average the two markets' equal-weight excess with equal say, so a rule is not
    # rewarded just for holding more of whichever market happened to do better.
    neutral = (
        detail.groupby(["공식", "기준일", "시장"])[[f"{m}개월 동일가중 대비(%p)" for m in HORIZONS]].mean()
        .groupby(["공식", "기준일"]).mean()
        .rename(columns=lambda name: name.replace("동일가중 대비", "시장중립"))
        .reset_index()
    )
    by_day = by_day.merge(neutral, on=["공식", "기준일"], how="left")
    baseline = by_day.loc[by_day["공식"] == "A 수급만 상위 10"].set_index("기준일")
    everyone = by_day.loc[by_day["공식"] == "전체 후보 (기준선)"].set_index("기준일")
    summary_rows = []
    for rule, group in by_day.groupby("공식", sort=False):
        group = group.set_index("기준일")
        row = {"공식": rule, "사전등록": "예" if rule in PREREGISTERED else "", "설명": RULES[rule]}
        for months in HORIZONS:
            column = f"{months}개월 평균(%)"
            values = group[column].dropna()
            row[f"{months}개월 기준일 수"] = len(values)
            row[f"{months}개월 평균(%)"] = values.mean()
            row[f"{months}개월 최악 기준일(%)"] = values.min()
            row[f"{months}개월 A보다 나은 기준일"] = int((values > baseline[column].reindex(values.index)).sum())
            row[f"{months}개월 전체후보보다 나은 기준일"] = int((values > everyone[column].reindex(values.index)).sum())
            # Each stock against its own market index, so a KOSPI-vs-KOSDAQ swing does not decide the ranking.
            excess = group[f"{months}개월 초과(%)"].reindex(values.index)
            row[f"{months}개월 시장 대비 초과 평균(%p)"] = excess.mean()
            row[f"{months}개월 시장 대비 최악(%p)"] = excess.min()
            for label in ("동일가중 대비", "시총유사 대비", "시장중립"):
                other = group[f"{months}개월 {label}(%p)"].reindex(values.index)
                row[f"{months}개월 {label} 평균(%p)"] = other.mean()
                row[f"{months}개월 {label} 최악(%p)"] = other.min()
            row[f"{months}개월 비용 {COST:g}% 반영 평균(%)"] = values.mean() - COST
        row["코스피 종목 비중(%)"] = group["코스피비중"].mean()
        summary_rows.append(row)
    summary = pd.DataFrame(summary_rows)

    COMPARE_DIR.mkdir(parents=True, exist_ok=True)
    output = COMPARE_DIR / f"후보공식_비교_실행{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        summary.to_excel(writer, "요약", index=False)
        for months in HORIZONS:
            by_day.pivot(index="공식", columns="기준일", values=f"{months}개월 평균(%)").reindex(list(RULES)).to_excel(
                writer, f"기준일별 {months}개월"
            )
            by_day.pivot(index="공식", columns="기준일", values=f"{months}개월 초과(%)").reindex(list(RULES)).to_excel(
                writer, f"기준일별 {months}개월 시장대비"
            )
            by_day.pivot(index="공식", columns="기준일", values=f"{months}개월 시장중립(%p)").reindex(list(RULES)).to_excel(
                writer, f"기준일별 {months}개월 시장중립"
            )
        pd.DataFrame(regime_rows).to_excel(writer, "시장 상태", index=False)
        detail.to_excel(writer, "종목별 상세", index=False)
        pd.DataFrame({
            "항목": ["사용한 결과 파일", "수익률 기준", "비교 기준", "사전등록", "주의"],
            "값": [
                ", ".join(path.name for path in runs.values()),
                "기준일 종가 대비 1·3·6·12개월 뒤 종가 (기간이 다 지나야 계산, 기간 안 액면분할이면 제외)",
                "시장 대비 = 코스피·코스닥 지수. 동일가중 대비 = 같은 날 같은 시장 수급 후보 전체 평균. "
                "시총유사 대비 = 같은 시장·같은 시총 3분위 후보 평균. 시장중립 = 코스피·코스닥 동일가중 대비를 반씩",
                f"{', '.join(PREREGISTERED[:3])} — 2025년·앞으로의 기준일은 이 셋만으로 판단 (결과를 보고 규칙을 고르지 않기 위함). "
                f"{', '.join(PREREGISTERED[3:])}는 {TREND_RULE_REGISTERED} 추가 등록 — 그 이후 기준일로만 판단",
                "기준일이 적고 기간이 겹침(3개월 창이 1개월씩 밀려 실질 독립 표본은 더 적음). 이후 상장폐지·이름 변경 종목은 빠짐(생존 편향)",
            ],
        }).to_excel(writer, "설명", index=False)
    # Every run is rebuilt from the result workbooks, so older comparisons are only clutter.
    for old in sorted(COMPARE_DIR.glob("후보공식_비교_실행*.xlsx"))[:-KEEP_COMPARISONS]:
        try:
            old.unlink()
        except OSError:  # open in Excel — leave it for next time
            pass
    return output


if __name__ == "__main__":
    path = compare()
    print(path)
    pd.set_option("display.width", 250)
    summary = pd.read_excel(path, "요약")
    for months in HORIZONS:
        columns = ["공식", f"{months}개월 기준일 수", f"{months}개월 평균(%)", f"{months}개월 시장 대비 초과 평균(%p)",
                   f"{months}개월 동일가중 대비 평균(%p)", f"{months}개월 시총유사 대비 평균(%p)",
                   f"{months}개월 시장중립 평균(%p)", f"{months}개월 시장중립 최악(%p)"]
        if not summary[f"{months}개월 기준일 수"].any():
            continue
        print(summary[columns + (["코스피 종목 비중(%)"] if months == HORIZONS[-1] else [])].round(1).to_string(index=False))
        print(pd.read_excel(path, f"기준일별 {months}개월", index_col=0).round(1).to_string())
        print(pd.read_excel(path, f"기준일별 {months}개월 시장중립", index_col=0).round(1).to_string())
