"""Small, opt-in OpenDART lookup for inspecting one listed company."""

from __future__ import annotations

from datetime import date, timedelta
import gzip
from io import BytesIO
import json
import ctypes
import os
import re
from pathlib import Path
import urllib.error
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile, is_zipfile
import xml.etree.ElementTree as ET

from .price import BASE_URL as PRICE_BASE_URL, _get_json as _get_price_json
from .valuation import (
    LABEL_RULES,
    VALUE_SCORE_RULES,
    buffett_assessment,
    financial_fair_value,
    is_financial,
    long_assessment,
    operating_growth,
    value_label,
    value_score,
    warning_signals,
)


BASE_URL = "https://opendart.fss.or.kr/api"
REPORT_CODES = {
    "1분기": "11013",
    "반기": "11012",
    "3분기": "11014",
    "사업": "11011",
}
INDICATOR_GROUPS = {
    "M210000": "수익성",
    "M220000": "안정성",
    "M230000": "성장성",
    "M240000": "활동성",
}


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_transform(data: bytes, *, protect: bool) -> bytes:
    """Encrypt/decrypt local secrets with Windows DPAPI for the current user."""
    if os.name != "nt":
        raise RuntimeError("인증키 로컬 저장은 Windows에서만 지원합니다.")
    crypt32 = ctypes.WinDLL("Crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32", use_last_error=True)
    blob_pointer = ctypes.POINTER(_DataBlob)
    if protect:
        crypt32.CryptProtectData.argtypes = [
            blob_pointer, ctypes.c_wchar_p, blob_pointer, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32, blob_pointer,
        ]
        crypt32.CryptProtectData.restype = ctypes.c_int
    else:
        crypt32.CryptUnprotectData.argtypes = [
            blob_pointer, ctypes.POINTER(ctypes.c_wchar_p), blob_pointer,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, blob_pointer,
        ]
        crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    source_buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _DataBlob()
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), "SmartMoney OpenDART key", None, None, None, 1, ctypes.byref(target)
        )
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)
        )
    if not ok:
        raise RuntimeError("저장된 OpenDART 인증키를 처리하지 못했습니다. 키를 다시 입력해 주세요.")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def save_api_key(api_key: str, path: Path) -> None:
    """Persist an API key encrypted to this Windows user account."""
    key = api_key.strip()
    if not key:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dpapi_transform(key.encode("utf-8"), protect=True))


def load_api_key(path: Path) -> str:
    """Load the current user's encrypted API key, if it exists."""
    if not path.exists():
        return ""
    try:
        return _dpapi_transform(path.read_bytes(), protect=False).decode("utf-8")
    except UnicodeDecodeError:
        raise RuntimeError("저장된 OpenDART 인증키가 올바르지 않습니다. 다시 입력해 주세요.") from None


def _request(url: str, *, binary: bool = False) -> bytes | dict:
    request = Request(url, headers={"User-Agent": "SmartMoneyLocalAnalyzer/1.0"})
    try:
        with urlopen(request, timeout=30) as response:
            data = response.read()
    except urllib.error.HTTPError as exc:
        # Never surface a URL that contains the API key.
        raise RuntimeError(f"OpenDART 서버가 HTTP {exc.code} 오류를 반환했습니다.") from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("OpenDART 연결 오류 또는 응답 시간 초과입니다.") from None
    if binary:
        return data
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("OpenDART 응답을 JSON으로 읽을 수 없습니다.") from None


_CORP_MEMO: dict[tuple, dict] = {}


def load_corp_codes(api_key: str, cache_path: Path) -> dict[str, dict[str, str]]:
    """Return stock-code to company metadata, caching only the public ZIP.
    2026-10-04: 같은 파일(수정 시각 같음)이면 풀어 둔 결과를 프로세스 안에서 다시 씀 — 한 번에 0.5초라 종목마다 부르면 몇 분이 걸렸음.
    돌려주는 사전은 읽기만 한다(고치지 말 것)."""
    stamp = (str(cache_path), cache_path.stat().st_mtime_ns if cache_path.exists() else None)
    if stamp[1] is not None and stamp in _CORP_MEMO:
        return _CORP_MEMO[stamp]
    result = _load_corp_codes(api_key, cache_path)
    stamp = (str(cache_path), cache_path.stat().st_mtime_ns if cache_path.exists() else None)
    _CORP_MEMO[stamp] = result
    return result


def _load_corp_codes(api_key: str, cache_path: Path) -> dict[str, dict[str, str]]:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    if cache_path.exists():
        payload = cache_path.read_bytes()
    else:
        url = f"{BASE_URL}/corpCode.xml?{urlencode({'crtfc_key': api_key})}"
        payload = _request(url, binary=True)
        assert isinstance(payload, bytes)
        cache_path.write_bytes(payload)

    try:
        if is_zipfile(BytesIO(payload)):
            with ZipFile(BytesIO(payload)) as archive:
                xml_data = archive.read("CORPCODE.xml")
        else:
            # Some OpenDART/browser delivery paths provide the XML body
            # directly instead of wrapping it in a ZIP archive.
            xml_data = payload
        root = ET.fromstring(xml_data)
    except (KeyError, ET.ParseError, OSError):
        # A JSON error response may be returned instead of a ZIP (for example,
        # when the key is invalid); avoid storing credentials or raw payloads.
        if cache_path.exists():
            cache_path.unlink()
        try:
            result = json.loads(payload.decode("utf-8"))
            raise RuntimeError(f"OpenDART 회사코드 조회 실패 ({result.get('status', '?')}): {result.get('message', '응답 오류')}") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError("OpenDART 회사코드 파일 형식이 올바르지 않습니다.") from None

    status = root.findtext("status")
    if status and status != "000":
        if cache_path.exists():
            cache_path.unlink()
        message = root.findtext("message") or "응답 오류"
        raise RuntimeError(f"OpenDART 회사코드 조회 실패 ({status}): {message}")

    mapping: dict[str, dict[str, str]] = {}
    for company in root.findall("list"):
        stock_code = (company.findtext("stock_code") or "").strip()
        corp_code = (company.findtext("corp_code") or "").strip()
        if len(stock_code) == 6 and stock_code.isdigit() and len(corp_code) == 8:
            mapping[stock_code] = {
                "corp_code": corp_code,
                "corp_name": (company.findtext("corp_name") or "").strip(),
            }
    if not mapping:
        if cache_path.exists():
            cache_path.unlink()
        raise RuntimeError("OpenDART 회사코드 파일에서 상장 종목을 찾지 못했습니다.")
    return mapping


def fetch_indicators(
    stock_code: str,
    api_key: str,
    year: int,
    report_code: str,
    cache_path: Path,
) -> tuple[str, list[dict[str, str]]]:
    """Fetch four published indicator groups for a single listed company."""
    code = str(stock_code).strip().zfill(6)
    if len(code) != 6 or not code.isdigit():
        raise ValueError("종목코드는 숫자 6자리로 입력하세요.")
    if not api_key.strip():
        raise ValueError("OpenDART 인증키를 입력하세요.")
    if report_code not in REPORT_CODES.values():
        raise ValueError("보고서 종류를 선택하세요.")

    corp = load_corp_codes(api_key.strip(), cache_path).get(code)
    if corp is None:
        raise ValueError(f"OpenDART 회사코드에서 {code} 종목을 찾지 못했습니다.")

    rows: list[dict[str, str]] = []
    for group_code, group_name in INDICATOR_GROUPS.items():
        params = {
            "crtfc_key": api_key.strip(),
            "corp_code": corp["corp_code"],
            "bsns_year": str(year),
            "reprt_code": report_code,
            "idx_cl_code": group_code,
        }
        url = f"{BASE_URL}/fnlttSinglIndx.json?{urlencode(params)}"
        result = _request(url)
        assert isinstance(result, dict)
        if result.get("status") != "000":
            if result.get("status") == "013":
                continue
            raise RuntimeError(
                f"{group_name} 지표 조회 실패 ({result.get('status', '?')}): {result.get('message', '응답 오류')}"
            )
        for item in result.get("list", []):
            rows.append(
                {
                    "종목코드": code,
                    "회사명": corp["corp_name"],
                    "사업연도": str(item.get("bsns_year", year)),
                    "보고서코드": str(item.get("reprt_code", report_code)),
                    "결산기준일": str(item.get("stlm_dt", "")),
                    "지표분류": str(item.get("idx_cl_nm", group_name)),
                    "지표코드": str(item.get("idx_code", "")),
                    "지표명": str(item.get("idx_nm", "")),
                    "지표값": str(item.get("idx_val", "")),
                    "OpenDART 고유번호": corp["corp_code"],
                }
            )
    if not rows:
        raise ValueError("선택한 연도와 보고서에 공개된 주요 재무지표가 없습니다.")
    return corp["corp_name"], rows


def fetch_indicators_batch(
    stocks: list[dict[str, str]],
    api_key: str,
    year: int,
    report_code: str,
    cache_path: Path,
    progress=None,
) -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, str]]:
    """Fetch all four indicator groups in batches of at most 100 companies."""
    if not api_key.strip():
        raise ValueError("OpenDART 인증키를 입력하세요.")
    if report_code not in REPORT_CODES.values():
        raise ValueError("보고서 종류를 선택하세요.")

    corp_by_stock = load_corp_codes(api_key.strip(), cache_path)
    mapped: list[tuple[dict[str, str], dict[str, str]]] = []
    errors: list[dict[str, str]] = []
    for stock in stocks:
        code = str(stock["종목코드"]).strip().zfill(6)
        corp = corp_by_stock.get(code)
        if corp is None:
            errors.append(
                {"종목코드": code, "종목명": stock["종목명"], "분류": "회사코드", "오류": "OpenDART 상장회사 코드가 없습니다."}
            )
        else:
            mapped.append(({"종목코드": code, "종목명": stock["종목명"]}, corp))

    batches = [mapped[i : i + 100] for i in range(0, len(mapped), 100)]
    total_requests = len(batches) * len(INDICATOR_GROUPS)
    completed = 0
    rows: list[dict[str, str]] = []
    for batch_number, batch in enumerate(batches, start=1):
        name_by_code = {stock["종목코드"]: stock["종목명"] for stock, _ in batch}
        corp_codes = [corp["corp_code"] for _, corp in batch]
        stock_by_corp = {corp["corp_code"]: stock for stock, corp in batch}
        for group_code, group_name in INDICATOR_GROUPS.items():
            params = {
                "crtfc_key": api_key.strip(),
                "corp_code": ",".join(corp_codes),
                "bsns_year": str(year),
                "reprt_code": report_code,
                "idx_cl_code": group_code,
            }
            url = f"{BASE_URL}/fnlttCmpnyIndx.json?{urlencode(params)}"
            result = _request(url)
            assert isinstance(result, dict)
            completed += 1
            if progress:
                progress(completed, total_requests, group_name)

            status = str(result.get("status", "?"))
            if status == "013":
                for stock, _ in batch:
                    errors.append(
                        {
                            "종목코드": stock["종목코드"],
                            "종목명": stock["종목명"],
                            "분류": group_name,
                            "오류": "해당 보고서의 지표 분류 자료가 없습니다.",
                        }
                    )
                continue
            if status != "000":
                message = f"OpenDART 오류 {status}: {result.get('message', '응답 오류')}"
                for stock, _ in batch:
                    errors.append(
                        {
                            "종목코드": stock["종목코드"],
                            "종목명": stock["종목명"],
                            "분류": group_name,
                            "오류": message,
                        }
                    )
                continue

            returned_codes: set[str] = set()
            for item in result.get("list", []):
                corp = str(item.get("corp_code", ""))
                stock = stock_by_corp.get(corp)
                if stock is None:
                    continue
                code = stock["종목코드"]
                returned_codes.add(code)
                rows.append(
                    {
                        "종목코드": code,
                        "종목명": name_by_code[code],
                        "OpenDART 회사명": str(item.get("corp_name", "")),
                        "사업연도": str(item.get("bsns_year", year)),
                        "보고서코드": str(item.get("reprt_code", report_code)),
                        "결산기준일": str(item.get("stlm_dt", "")),
                        "지표분류": str(item.get("idx_cl_nm", group_name)),
                        "지표코드": str(item.get("idx_code", "")),
                        "지표명": str(item.get("idx_nm", "")),
                        "지표값": str(item.get("idx_val", "")),
                        "OpenDART 고유번호": corp,
                    }
                )
            for stock, corp in batch:
                if stock["종목코드"] not in returned_codes:
                    errors.append(
                        {
                            "종목코드": stock["종목코드"],
                            "종목명": stock["종목명"],
                            "분류": group_name,
                            "오류": "응답에 이 종목의 지표가 없습니다.",
                        }
                    )

    metadata = {
        "조회 대상 종목 수": str(len(stocks)),
        "OpenDART 회사코드 매칭 종목 수": str(len(mapped)),
        "지표 행 수": str(len(rows)),
        "사업연도": str(year),
        "보고서코드": report_code,
        "조회 API": "OpenDART 다중회사 주요 재무지표 API",
    }
    return rows, errors, metadata


def _number(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "N/A", "nan"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


REPORT_NAMES = {code: f"{name}보고서" for name, code in REPORT_CODES.items()}
FS_NAMES = {"CFS": "연결", "OFS": "별도"}
NET_INCOME_NAMES = {
    f"{period}{suffix}"
    for period in ("당기", "반기", "분기")
    for suffix in ("순이익", "순이익(손실)", "순손익", "순손실")
}
OPERATING_INCOME_NAMES = {"영업이익", "영업이익(손실)", "영업손익", "영업손실"}
# Financial companies number their lines, e.g. "III. 영업이익(손실)".
LINE_NUMBER = re.compile(r"^(?:[IVXⅠ-Ⅻ]+\.|\d+\.|\(\d+\))")


class _NoStatement(RuntimeError):
    """OpenDART has no statement for the requested report and basis (status 013)."""


def _account_name(item: dict) -> str:
    return LINE_NUMBER.sub("", "".join(str(item.get("account_nm", "")).split()))


def _basic_eps_items(rows: list[dict]) -> list[dict]:
    """Return the common-share basic EPS line, or the continuing-operations line plus any discontinued one."""
    total: list[dict] = []
    continuing: list[dict] = []
    discontinued: list[dict] = []
    for item in rows:
        if item.get("sj_div") not in ("IS", "CIS"):
            continue
        name = _account_name(item)
        account_id = str(item.get("account_id", "")).lower()
        # "기본및희석주당이익" is a combined basic line; only diluted-only lines are skipped.
        standard_basic = "basicearnings" in account_id and "pershare" in account_id
        named_basic = "주당" in name and any(word in name for word in ("이익", "손익", "손실")) and (
            "기본" in name or "희석" not in name
        )
        if not (standard_basic or (named_basic and "diluted" not in account_id)):
            continue
        if "preferred" in account_id or "우선주" in name:
            continue
        if "discontinued" in account_id or "중단" in name:
            discontinued.append(item)
        elif "continuing" in account_id or "계속" in name:
            continuing.append(item)
        else:
            total.append(item)
    if total:
        total.sort(key=lambda item: not str(item.get("account_id", "")).lower().startswith("ifrs"))
        return total[:1]
    if continuing:
        return continuing[:1] + discontinued[:1]
    return []


def _flow_items(rows: list[dict], account_ids: set[str], names: set[str]) -> list[dict]:
    """Return the first income-statement line matching a standard id or account name."""
    for statement in ("IS", "CIS"):
        for item in rows:
            if item.get("sj_div") != statement:
                continue
            if str(item.get("account_id", "")) in account_ids or _account_name(item) in names:
                return [item]
    return []


def _net_income_items(rows: list[dict]) -> list[dict]:
    return _flow_items(rows, {"ifrs-full_ProfitLoss"}, NET_INCOME_NAMES)


def _parent_income_items(rows: list[dict]) -> list[dict]:
    return _flow_items(rows, {"ifrs-full_ProfitLossAttributableToOwnersOfParent"}, set())


def _operating_income_items(rows: list[dict]) -> list[dict]:
    return _flow_items(
        rows, {"dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities"}, OPERATING_INCOME_NAMES
    )


def _revenue_items(rows: list[dict]) -> list[dict]:
    return _flow_items(rows, {"ifrs-full_Revenue"}, {"매출액", "수익(매출액)", "영업수익", "매출"})


def _cash_flow_item(rows: list[dict], account_ids: set[str], names: set[str]) -> dict | None:
    for item in rows:
        if item.get("sj_div") == "CF" and (
            str(item.get("account_id", "")) in account_ids or _account_name(item) in names
        ):
            return item
    return None


CFO_ACCOUNT = (
    {"ifrs-full_CashFlowsFromUsedInOperatingActivities"},
    {"영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동순현금흐름"},
)
PPE_PURCHASE = (
    {"ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
     "ifrs-full_PurchaseOfPropertyPlantAndEquipment"},
    {"유형자산의취득", "유형자산취득"},
)
INTANGIBLE_PURCHASE = (
    {"ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
     "ifrs-full_PurchaseOfIntangibleAssets"},
    {"무형자산의취득", "무형자산취득"},
)
DEPRECIATION = (
    {"ifrs-full_AdjustmentsForDepreciationExpense", "ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",
     "dart_AdjustmentsForDepreciationExpense", "ifrs-full_DepreciationExpense"},
    # 2026-09-27: names seen in the cache besides the first four (조사: 2025 사업보고서 1,588개 중 감가상각 줄 323개)
    {"감가상각비", "유형자산감가상각비", "감가상각비및무형자산상각비", "감가상각비와무형자산상각비",
     "감가상각비에대한조정", "감가상각비와상각비의조정", "감가상각비및상각비", "감가상각비(유형자산)"},
)
AMORTISATION = (
    {"ifrs-full_AdjustmentsForAmortisationExpense", "dart_AdjustmentsForAmortisationExpense"},
    {"무형자산상각비"},
)
LEASE_REPAYMENT = (
    {"ifrs-full_PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities",
     "ifrs-full_PaymentsOfLeaseLiabilities"},
    {"리스부채의상환", "리스부채상환", "리스부채의감소", "리스료의지급"},
)
INTEREST_PAID_FINANCING = ({"ifrs-full_InterestPaidClassifiedAsFinancingActivities"}, set())
INTEREST_RECEIVED_OPERATING = ({"ifrs-full_InterestReceivedClassifiedAsOperatingActivities"}, set())
ANNUAL_FIELDS = ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")


def _annual_series(rows: list[dict], fiscal_year: int) -> dict[int, dict[str, float | None]]:
    """The three fiscal years an annual report carries, keyed by year."""
    def first(items: list[dict]) -> dict | None:
        return items[0] if items else None

    lines = {
        "net_income": first(_net_income_items(rows)),
        "operating_income": first(_operating_income_items(rows)),
        "revenue": first(_revenue_items(rows)),
        "equity": _balance_item(rows, "ifrs-full_Equity", "자본총계"),
        "ppe": _balance_item(rows, "ifrs-full_PropertyPlantAndEquipment", "유형자산"),
        "cfo": _cash_flow_item(rows, *CFO_ACCOUNT),
    }
    purchase_lines = [_cash_flow_item(rows, *PPE_PURCHASE), _cash_flow_item(rows, *INTANGIBLE_PURCHASE)]
    depreciation_lines = [_cash_flow_item(rows, *DEPRECIATION), _cash_flow_item(rows, *AMORTISATION)]
    lease = _cash_flow_item(rows, *LEASE_REPAYMENT)
    interest = _cash_flow_item(rows, *INTEREST_PAID_FINANCING)
    interest_received = _cash_flow_item(rows, *INTEREST_RECEIVED_OPERATING)

    def magnitude(items: list[dict | None], field: str) -> float | None:
        # Outflows and add-backs are signed inconsistently across filers, so use magnitudes.
        found = [_number(item.get(field)) for item in items if item]
        found = [abs(value) for value in found if value is not None]
        return sum(found) if found else None

    series: dict[int, dict[str, float | None]] = {}
    for offset, field in enumerate(ANNUAL_FIELDS):
        values = {key: _number(item.get(field)) if item else None for key, item in lines.items()}
        values["purchases"] = magnitude(purchase_lines, field)
        values["depreciation"] = magnitude(depreciation_lines, field)
        values["lease"] = magnitude([lease], field)
        values["interest_financing"] = magnitude([interest], field)
        values["interest_received_operating"] = magnitude([interest_received], field)
        if any(value is not None for value in values.values()):
            series[fiscal_year - offset] = values
    return series


def _industry_code(api_key: str, corp_code: str, cache: dict[str, str]) -> str:
    """KSIC industry code from OpenDART company info, cached across runs."""
    if corp_code not in cache:
        result = _request(f"{BASE_URL}/company.json?{urlencode({'crtfc_key': api_key, 'corp_code': corp_code})}")
        assert isinstance(result, dict)
        if result.get("status") != "000":
            return ""
        cache[corp_code] = str(result.get("induty_code", ""))
    return cache[corp_code]


def _balance_item(rows: list[dict], account_id: str, name: str) -> dict | None:
    for item in rows:
        if item.get("sj_div") == "BS" and (
            str(item.get("account_id", "")) == account_id or _account_name(item) == name
        ):
            return item
    return None


CASH_ACCOUNTS = ({"ifrs-full_CashAndCashEquivalents", "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"},
                 {"현금및현금성자산", "단기금융상품"})
# Borrowing line names vary by company (단기차입금, 유동 차입금(사채 포함), 전환사채, 차입부채 …), so
# match on the words; guarantees, provisions, accrued interest, derivatives and totals are not debt.
DEBT_WORDS = ("차입", "사채")
NOT_DEBT_WORDS = ("충당", "보증", "이자", "파생", "합계", "총계", "리스")
# Current portions named without either word; 차입금및리스부채 counts whole since the loans dominate.
DEBT_IDS = {"ifrs-full_CurrentPortionOfLongtermBorrowings"}
DEBT_NAMES = {"유동성장기부채", "차입금및리스부채"}


def _net_cash(rows: list[dict]) -> float | None:
    """Cash and short-term deposits minus borrowings and bonds at the report date."""
    cash_ids, cash_names = CASH_ACCOUNTS
    cash = debt = 0.0
    found_cash = False
    previous_debt: float | None = None
    for item in rows:
        if item.get("sj_div") != "BS":
            continue
        name = _account_name(item)
        amount = _number(item.get("thstrm_amount"))
        if str(item.get("account_id", "")) in cash_ids or name in cash_names:
            if amount is not None:
                cash += amount
                found_cash = True
            previous_debt = None
        elif str(item.get("account_id", "")) in DEBT_IDS or name in DEBT_NAMES or (
            any(word in name for word in DEBT_WORDS) and not any(word in name for word in NOT_DEBT_WORDS)
        ):
            # A breakdown line right under its parent repeats the parent's amount; count it once.
            if amount is not None and amount != previous_debt:
                debt += amount
            previous_debt = amount
        else:
            previous_debt = None
    return cash - debt if found_cash else None


def _sum_field(items: list[dict], field: str, fallback: str | None = None) -> float | None:
    total = 0.0
    for item in items:
        value = _number(item.get(field))
        if value is None and fallback:
            value = _number(item.get(fallback))
        if value is None:
            return None
        total += value
    return total


def _flow_ttm(
    statements: dict[str, list[dict]], report_code: str, pick, what: str, labels: dict[str, str], prior_rows=None
) -> float:
    """Annual amount, or prior annual + current YTD − prior-year YTD.

    The prior-year YTD comes from the current report; when that report leaves it blank,
    prior_rows() supplies last year's same report instead.
    """
    annual_items = pick(statements["annual"])
    if not annual_items:
        raise ValueError(f"{labels['annual']}에서 {what}을(를) 찾지 못했습니다.")
    annual = _sum_field(annual_items, "thstrm_amount")
    if annual is None:
        raise ValueError(f"{labels['annual']}의 {what} 값이 비어 있습니다.")
    if report_code == "11011":
        return annual

    current_items = pick(statements["current"])
    if not current_items:
        raise ValueError(f"{labels['current']}에서 {what}을(를) 찾지 못했습니다.")
    # A first-quarter report's 3-month amount is also its cumulative amount.
    first_quarter = report_code == "11013"
    current_ytd = _sum_field(current_items, "thstrm_add_amount", "thstrm_amount" if first_quarter else None)
    prior_ytd = _sum_field(current_items, "frmtrm_add_amount", "frmtrm_q_amount" if first_quarter else None)
    if current_ytd is None:
        raise ValueError(f"{labels['current']}의 {what} 누적 금액이 비어 있습니다.")
    if prior_ytd is None and prior_rows is not None:
        prior_items = pick(prior_rows())
        if prior_items:
            prior_ytd = _sum_field(prior_items, "thstrm_add_amount", "thstrm_amount" if first_quarter else None)
    if prior_ytd is None:
        raise ValueError(f"{labels['prior']}의 {what} 누적 금액을 찾지 못했습니다.")
    return annual + current_ytd - prior_ytd


def _flow_same_period(
    statements: dict[str, list[dict]], report_code: str, pick, prior_rows=None
) -> tuple[float | None, float | None]:
    """This period's cumulative amount and last year's same-period amount."""
    if report_code == "11011":
        items = pick(statements["annual"])
        if not items:
            return None, None
        return _sum_field(items, "thstrm_amount"), _sum_field(items, "frmtrm_amount")
    items = pick(statements["current"])
    if not items:
        return None, None
    first_quarter = report_code == "11013"
    current = _sum_field(items, "thstrm_add_amount", "thstrm_amount" if first_quarter else None)
    prior = _sum_field(items, "frmtrm_add_amount", "frmtrm_q_amount" if first_quarter else None)
    if prior is None and prior_rows is not None:
        prior_items = pick(prior_rows())
        if prior_items:
            prior = _sum_field(prior_items, "thstrm_add_amount", "thstrm_amount" if first_quarter else None)
    return current, prior


def _average_balance(
    rows: list[dict], account_id: str, name: str, label: str, year_end_rows: list[dict] | None = None
) -> float:
    """Average of the report-date balance and the prior fiscal year-end balance.

    For an interim report, year_end_rows is last year's annual report, whose closing balance
    fills in a prior year-end amount the interim report left blank.
    """
    item = _balance_item(rows, account_id, name)
    end = _number(item.get("thstrm_amount")) if item else None
    start = _number(item.get("frmtrm_amount")) if item else None
    if start is None and year_end_rows is not None:
        year_end = _balance_item(year_end_rows, account_id, name)
        start = _number(year_end.get("thstrm_amount")) if year_end else None
    if end is None or start is None:
        raise ValueError(f"{label}에서 {name} 기초·기말 금액을 찾지 못했습니다.")
    return (end + start) / 2


# A filed report does not change, so every statement fetched is kept and reused (user request
# 2026-09-26: re-running past 기준일 hit the ~20,000-call daily limit). Only "no statement" answers
# for reports whose filing deadline is still recent are fetched again, since a late filing can appear.
from smartmoney.paths import data_dir

STATEMENT_CACHE = data_dir() / "OpenDART_재무"
# Company code list and industry codes (company_industry.json sits beside it).
CORP_CODE_PATH = data_dir() / "OpenDART_회사정보" / "corpCode.zip"
FILING_DEADLINE = {"11013": (5, 15), "11012": (8, 14), "11014": (11, 14)}  # 사업보고서: next March 31
NO_STATEMENT_SETTLED = timedelta(days=60)


def _statement_cache_path(corp_code: str, year: int, report_code: str, fs_div: str) -> Path:
    return STATEMENT_CACHE / f"{corp_code}_{year}_{report_code}_{fs_div}.json.gz"


def _deadline(year: int, report_code: str) -> date:
    if report_code == "11011":
        return date(year + 1, 3, 31)
    month, day = FILING_DEADLINE[report_code]
    return date(year, month, day)


def _fetch_statement_rows(api_key: str, corp_code: str, year: int, report_code: str, fs_div: str) -> list[dict]:
    cached = _statement_cache_path(corp_code, year, report_code, fs_div)
    if cached.exists():
        try:
            saved = json.loads(gzip.decompress(cached.read_bytes()).decode("utf-8"))
            if saved.get("status") == "013":
                raise _NoStatement()
            return saved.get("list", [])
        except (OSError, ValueError):
            pass  # a damaged cache file is simply fetched again
    rows = _fetch_statement_rows_online(api_key, corp_code, year, report_code, fs_div)
    return rows


def _save_statement(corp_code: str, year: int, report_code: str, fs_div: str, result: dict) -> None:
    try:
        STATEMENT_CACHE.mkdir(parents=True, exist_ok=True)
        payload = {"status": result.get("status"), "list": result.get("list", [])}
        _statement_cache_path(corp_code, year, report_code, fs_div).write_bytes(
            gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        )
    except OSError:
        pass  # caching is a convenience; the run goes on without it


def _fetch_statement_rows_online(api_key: str, corp_code: str, year: int, report_code: str, fs_div: str) -> list[dict]:
    params = {
        "crtfc_key": api_key,
        "corp_code": corp_code,
        "bsns_year": str(year),
        "reprt_code": report_code,
        "fs_div": fs_div,
    }
    result = _request(f"{BASE_URL}/fnlttSinglAcntAll.json?{urlencode(params)}")
    assert isinstance(result, dict)
    status = result.get("status")
    if status == "013":
        if date.today() - _deadline(year, report_code) > NO_STATEMENT_SETTLED:
            _save_statement(corp_code, year, report_code, fs_div, result)
        raise _NoStatement()
    if status != "000":
        raise RuntimeError(f"OpenDART 오류 {status or '?'}: {result.get('message', '응답 오류')}")
    _save_statement(corp_code, year, report_code, fs_div, result)
    return result.get("list", [])


def _fetch_statement_set(
    api_key: str, corp_code: str, contexts: list[tuple[int, str, str]], labels: dict[str, str]
) -> tuple[str, dict[str, list[dict]]]:
    """Fetch every needed report on one basis, preferring consolidated over separate statements."""
    missing = ""
    for fs_div in ("CFS", "OFS"):
        fetched: dict[str, list[dict]] = {}
        try:
            for year, report_code, key in contexts:
                missing = labels[key]
                fetched[key] = _fetch_statement_rows(api_key, corp_code, year, report_code, fs_div)
        except _NoStatement:
            continue
        return fs_div, fetched
    raise ValueError(f"{missing} 재무제표가 연결·별도 모두 조회되지 않았습니다.")


def fetch_per_batch(
    stocks: list[dict[str, str]],
    api_key: str,
    year: int,
    report_code: str,
    cache_path: Path,
    progress=None,
    prices: dict[str, dict] | None = None,
) -> tuple[list[dict], list[dict[str, str]], dict[str, str]]:
    """Return a compact one-row-per-stock EPS TTM, PER, ROE and ROA workbook dataset.

    prices (code → {"close", "market_cap", "as_of"}) replaces the latest quotes, so a past-date
    run values every stock at that day's price.
    """
    if not api_key.strip():
        raise ValueError("OpenDART 인증키를 입력하세요.")
    if report_code not in REPORT_CODES.values():
        raise ValueError("보고서 종류를 선택하세요.")

    corp_by_stock = load_corp_codes(api_key.strip(), cache_path)
    quotes = _get_price_json(f"{PRICE_BASE_URL}/quotes.json")
    quote_items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or quotes
    if not isinstance(quote_items, list):
        raise ValueError("현재가 데이터 형식이 올바르지 않습니다.")
    quote_by_code: dict[str, dict] = {}
    for item in quote_items:
        code = str(item.get("종목코드") or item.get("code") or "").zfill(6)
        close = _number(item.get("clpr", item.get("close")))
        market_cap = _number(item.get("mrktTotAmt", item.get("market_cap_krw")))
        if code != "000000" and close is not None and close > 0:
            quote_by_code[code] = {
                "close": close,
                "market_cap": market_cap,
                "as_of": str(quotes.get("as_of_iso") or quotes.get("as_of") or ""),
            }
    if prices is not None:
        quote_by_code = {str(code).zfill(6): quote for code, quote in prices.items()}

    if report_code == "11011":
        contexts = [(year, report_code, "annual")]
        ttm_formula = "사업연도 연간 금액"
    else:
        # The current interim report also carries the prior-year cumulative amounts.
        contexts = [(year - 1, "11011", "annual"), (year, report_code, "current")]
        ttm_formula = "전년도 사업보고서 금액 + 당기 누적 금액 − 전년 동기 누적 금액"
    labels = {key: f"{context_year}년 {REPORT_NAMES[code]}" for context_year, code, key in contexts}
    labels["prior"] = f"{year - 1}년 {REPORT_NAMES[report_code]}"
    latest_key = contexts[-1][2]
    annual_year = contexts[0][0]
    industry_path = cache_path.parent / "company_industry.json"
    try:
        industry_cache: dict[str, str] = json.loads(industry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        industry_cache = {}

    output_rows: list[dict] = []
    errors: list[dict[str, str]] = []

    for index, stock in enumerate(stocks, start=1):
        code = str(stock["종목코드"]).zfill(6)
        corp = corp_by_stock.get(code)
        quote = quote_by_code.get(code)
        row = {
            "종목코드": code,
            "종목명": stock["종목명"],
            "현재종가(원)": quote["close"] if quote else None,
            "현재가 기준일": quote["as_of"] if quote else "",
            "가치 판단": "판단불가",
            "주의 신호": "",
            "EPS_TTM(원)": None,
            "PER(배)": None,
            "PBR(배)": None,
            "ROE(%)": None,
            "ROA(총자산영업이익률, %)": None,
            "순이익(TTM, 억원)": None,
            "영업이익(TTM, 억원)": None,
            "영업이익 증가율(%)": None,
            "가치점수": None,
            "가치점수 근거": "",
            "적정주가(원)": None,
            "상승여력(%)": None,
            "보수적 상승여력(%)": None,
            "보수적 적정주가(원)": None,
            "순현금 반영 상승여력(%)": None,
            "순현금 반영 적정주가(원)": None,
            "순현금(억원)": None,
            "버핏 체크": "",
            "오너어닝(5년 평균, 억원)": None,
            "5년 평균 ROE(%)": None,
            "5년 평균 영업이익률(%)": None,
            "부채비율(%)": None,
            "업종코드": "",
            "EPS 기준": ttm_formula,
            "사업연도": year,
            "보고서코드": report_code,
            "재무제표 기준": "",
            "상태": "정상",
        }
        notes: list[str] = []
        negative_equity = False
        parent_income: float | None = None
        net_income_ttm: float | None = None
        flags: dict = {}

        def note(message: str) -> None:
            notes.append(message)
            errors.append({"종목코드": code, "종목명": stock["종목명"], "오류": message})

        if quote is None:
            note("현재가 데이터를 찾지 못했습니다.")
        if corp is None:
            note("OpenDART 상장회사 코드가 없습니다.")
        else:
            try:
                fs_div, statements = _fetch_statement_set(api_key.strip(), corp["corp_code"], contexts, labels)
                row["재무제표 기준"] = FS_NAMES[fs_div]
                latest = statements[latest_key]
                label = labels[latest_key]
                year_end = statements["annual"] if latest_key == "current" else None
                prior_cache: list[list[dict]] = []

                def prior_rows() -> list[dict]:
                    # Fetched only when the current report omits prior-year cumulative amounts.
                    if not prior_cache:
                        try:
                            prior_cache.append(
                                _fetch_statement_rows(api_key.strip(), corp["corp_code"], year - 1, report_code, fs_div)
                            )
                        except _NoStatement:
                            prior_cache.append([])
                    return prior_cache[0]

                def ttm(pick, what: str) -> float:
                    return _flow_ttm(statements, report_code, pick, what, labels, prior_rows)

                try:
                    eps_ttm = ttm(_basic_eps_items, "기본 EPS")
                    row["EPS_TTM(원)"] = eps_ttm
                    if eps_ttm <= 0:
                        notes.append("적자/무이익 EPS — PER 산출 제외")
                    elif quote:
                        row["PER(배)"] = quote["close"] / eps_ttm
                except ValueError as exc:
                    note(str(exc))

                try:
                    net_income = net_income_ttm = ttm(_net_income_items, "당기순이익")
                    row["순이익(TTM, 억원)"] = net_income / 1e8
                    # Market-cap PER cross-check needs the controlling shareholders' share.
                    try:
                        parent_income = ttm(_parent_income_items, "지배주주 순이익")
                    except ValueError:
                        parent_income = net_income if fs_div == "OFS" else None
                    equity = _average_balance(latest, "ifrs-full_Equity", "자본총계", label, year_end)
                    if equity > 0:
                        row["ROE(%)"] = net_income / equity * 100
                    else:
                        note("평균 자본총계가 0 이하라 ROE를 산출하지 않았습니다.")
                except ValueError as exc:
                    note(f"ROE 산출 불가: {exc}")

                try:
                    operating_income = ttm(_operating_income_items, "영업이익")
                    row["영업이익(TTM, 억원)"] = operating_income / 1e8
                    assets = _average_balance(latest, "ifrs-full_Assets", "자산총계", label, year_end)
                    row["ROA(총자산영업이익률, %)"] = operating_income / assets * 100
                except ValueError as exc:
                    note(f"ROA 산출 불가: {exc}")

                row["영업이익 증가율(%)"] = operating_growth(
                    *_flow_same_period(statements, report_code, _operating_income_items, prior_rows)
                )

                # PBR: market cap over controlling-interest equity at the report date.
                parent = _balance_item(latest, "ifrs-full_EquityAttributableToOwnersOfParent", "지배기업소유주지분")
                book = _number(parent.get("thstrm_amount")) if parent else None
                if book is None:
                    total_equity = _balance_item(latest, "ifrs-full_Equity", "자본총계")
                    book = _number(total_equity.get("thstrm_amount")) if total_equity else None
                    if book is not None and fs_div == "CFS":
                        notes.append("PBR: 지배주주지분이 없어 자본총계 사용")
                market_cap = quote["market_cap"] if quote else None
                if book is not None and book <= 0:
                    negative_equity = True
                elif book is not None and market_cap:
                    row["PBR(배)"] = market_cap / book

                # Buffett view: five fiscal years from this and the two-years-earlier annual report.
                industry = _industry_code(api_key.strip(), corp["corp_code"], industry_cache)
                row["업종코드"] = industry
                years: dict[int, dict[str, float | None]] = {}
                if not is_financial(industry):
                    try:
                        older = _fetch_statement_rows(
                            api_key.strip(), corp["corp_code"], annual_year - 2, "11011", fs_div
                        )
                        years.update(_annual_series(older, annual_year - 2))
                    except _NoStatement:
                        pass
                    years.update(_annual_series(statements["annual"], annual_year))
                # Rule v3: up to ten years from two more, older annual reports. Kept apart so the
                # five-year view (and the rules frozen on it) sees exactly the years it always did.
                long_years = dict(years)
                if years:
                    for back in (5, 8):
                        try:
                            older = _fetch_statement_rows(
                                api_key.strip(), corp["corp_code"], annual_year - back, "11011", fs_div
                            )
                            long_years.update({
                                year: values for year, values in _annual_series(older, annual_year - back).items()
                                if year not in long_years
                            })
                        except _NoStatement:
                            pass
                liabilities = _balance_item(latest, "ifrs-full_Liabilities", "부채총계")
                debt = _number(liabilities.get("thstrm_amount")) if liabilities else None
                total_equity = _balance_item(latest, "ifrs-full_Equity", "자본총계")
                equity_now = _number(total_equity.get("thstrm_amount")) if total_equity else None
                parent_share = 1.0
                if parent_income and net_income_ttm and parent_income > 0 and net_income_ttm > 0:
                    parent_share = min(parent_income / net_income_ttm, 1.0)
                buffett = buffett_assessment(
                    years,
                    industry_code=industry,
                    debt_ratio=debt / equity_now * 100 if debt is not None and equity_now and equity_now > 0 else None,
                    parent_share=parent_share,
                    market_cap=market_cap,
                    close=quote["close"] if quote else None,
                    net_cash=_net_cash(latest),
                )
                flags = {key: buffett.pop(key) for key in [key for key in buffett if key.startswith("_")]}
                row.update(buffett)
                row.update(long_assessment(
                    long_years,
                    industry_code=industry,
                    debt_ratio=debt / equity_now * 100 if debt is not None and equity_now and equity_now > 0 else None,
                    parent_share=parent_share,
                    market_cap=market_cap,
                    net_cash=_net_cash(latest),
                ))
            except Exception as exc:
                note(str(exc))

        signals = warning_signals(
            row,
            negative_equity=negative_equity,
            market_cap=quote["market_cap"] if quote else None,
            parent_income=parent_income,
        )
        row["주의 신호"] = ", ".join(signals)
        row["가치 판단"] = value_label(row, signals)
        if flags.get("_financial"):
            row.update(financial_fair_value(row))
        row["가치점수"], row["가치점수 근거"] = value_score(
            row, flags, has_statements=bool(row["재무제표 기준"])
        )
        if notes:
            row["상태"] = "; ".join(notes)
        output_rows.append(row)
        if progress:
            progress(index, len(stocks), stock["종목명"])

    industry_path.write_text(json.dumps(industry_cache, ensure_ascii=False), encoding="utf-8")
    metadata = {
        "조회 대상 종목 수": str(len(stocks)),
        "사업연도": str(year),
        "보고서코드": report_code,
        "재무 기준": "OpenDART 전체 재무제표 API (연결 우선, 연결이 없으면 별도)",
        "주가 출처": "한국주식데이터 공개 자료",
        "주가 기준일": (
            next(iter(quote_by_code.values()), {}).get("as_of", "확인 불가") if prices is not None
            else str(quotes.get("as_of_iso") or quotes.get("as_of") or "확인 불가")
        ),
        "EPS 계산식": ttm_formula,
        "PER 계산식": "현재 종가 ÷ EPS_TTM (EPS_TTM > 0인 경우)",
        "ROE 계산식": "당기순이익(TTM) ÷ 평균 자본총계 × 100 — OpenDART M211550과 같은 정의, 기간만 최근 12개월",
        "ROA 계산식": "영업이익(TTM) ÷ 평균 자산총계 × 100 — OpenDART M212000 총자산영업이익률 정의 (순이익 기준 ROA 아님)",
        "평균 잔액": "보고서 기준일 잔액과 직전 사업연도말 잔액의 평균",
        "PBR 계산식": "현재 시가총액 ÷ 보고서 기준일 지배주주지분 (우선주가 따로 상장된 회사는 보통주 시총만 반영돼 낮게 나올 수 있음)",
        "결측 처리": "값이 없으면 빈칸, 0으로 대체하지 않음",
        **{f"가치 판단: {name}": rule for name, rule in LABEL_RULES.items()},
        **VALUE_SCORE_RULES,
        "가치 판단 참고": "업종 구분 없이 같은 기준 적용 — 은행·보험·지주사는 원래 PER이 낮으므로 PBR·ROE와 함께 판단",
    }
    return output_rows, errors, metadata


def fetch_financial_statements(
    stock_code: str,
    api_key: str,
    year: int,
    report_code: str,
    fs_div: str,
    cache_path: Path,
) -> tuple[str, list[dict[str, str]]]:
    """Fetch all reported statement rows for one company and reporting basis."""
    code = str(stock_code).strip().zfill(6)
    if fs_div not in {"CFS", "OFS"}:
        raise ValueError("연결 또는 별도 재무제표를 선택하세요.")
    corp = load_corp_codes(api_key.strip(), cache_path).get(code)
    if corp is None:
        raise ValueError(f"OpenDART 회사코드에서 {code} 종목을 찾지 못했습니다.")

    params = {
        "crtfc_key": api_key.strip(),
        "corp_code": corp["corp_code"],
        "bsns_year": str(year),
        "reprt_code": report_code,
        "fs_div": fs_div,
    }
    url = f"{BASE_URL}/fnlttSinglAcntAll.json?{urlencode(params)}"
    result = _request(url)
    assert isinstance(result, dict)
    if result.get("status") != "000":
        raise RuntimeError(
            f"재무제표 조회 실패 ({result.get('status', '?')}): {result.get('message', '응답 오류')}"
        )

    rows = []
    for item in result.get("list", []):
        rows.append(
            {
                "종목코드": code,
                "회사명": corp["corp_name"],
                "재무제표기준": fs_div,
                "재무제표구분코드": str(item.get("sj_div", "")),
                "재무제표구분": str(item.get("sj_nm", "")),
                "계정코드": str(item.get("account_id", "")),
                "계정명": str(item.get("account_nm", "")),
                "계정상세": str(item.get("account_detail", "")),
                "당기명": str(item.get("thstrm_nm", "")),
                "당기금액": str(item.get("thstrm_amount", "")),
                "당기누적금액": str(item.get("thstrm_add_amount", "")),
                "전기명": str(item.get("frmtrm_nm", "")),
                "전기금액": str(item.get("frmtrm_amount", "")),
                "전기분기명": str(item.get("frmtrm_q_nm", "")),
                "전기분기금액": str(item.get("frmtrm_q_amount", "")),
                "전기누적금액": str(item.get("frmtrm_add_amount", "")),
                "전전기명": str(item.get("bfefrmtrm_nm", "")),
                "전전기금액": str(item.get("bfefrmtrm_amount", "")),
                "통화": str(item.get("currency", "")),
                "접수번호": str(item.get("rcept_no", "")),
            }
        )
    if not rows:
        raise ValueError("선택한 연도와 보고서의 전체 재무제표가 없습니다.")
    return corp["corp_name"], rows
