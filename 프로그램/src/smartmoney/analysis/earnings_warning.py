"""Display-only consolidated earnings warning based on archived OpenDART rows.

The classification helpers mirror the preregistered 026 study. This module only
reads targeted local statement cache files and never makes network requests.
"""
from __future__ import annotations

import gzip
import json
import re
import zipfile
import xml.etree.ElementTree as ET
import pandas as pd

from .opendart import (
    CORP_CODE_PATH,
    _operating_income_items,
    _revenue_items,
    _statement_cache_path,
    _sum_field,
)

REPORT_ORDER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
QUARTER_NAME = {1: "1분기", 2: "2분기", 3: "3분기", 4: "4분기"}
_CACHE_NAME = re.compile(r"(\d{8})_(\d{4})_(11011|11012|11013|11014)_(CFS|OFS)\.json\.gz")


def read_corp_map(path=CORP_CODE_PATH) -> dict[str, dict[str, str]]:
    """Read the existing OpenDART ZIP locally without repairing or fetching it."""
    try:
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("CORPCODE.xml"))
        return {stock: {"corp_code": row.findtext("corp_code", "").strip()}
                for row in root.findall("list")
                if (stock := row.findtext("stock_code", "").strip())}
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError, ValueError):
        return {}


def archived_reports(corp: str, before: pd.Timestamp, years: set[int] | None = None) -> dict:
    """Load eligible archived filings; an unreadable cache record is simply absent."""
    reports = {}
    if years is None:
        years = set(range(before.year - 2, before.year + 1))
    for year in sorted(years):
        for report_code in REPORT_ORDER:
            for fs in ("CFS", "OFS"):
                path = _statement_cache_path(corp, year, report_code, fs)
                match = _CACHE_NAME.fullmatch(path.name)
                if not match:
                    continue
                _, fiscal, rc, basis = match.groups()
                if int(fiscal) != year:
                    continue
                try:
                    payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
                    rows = payload.get("list", [])
                except (OSError, ValueError, EOFError, gzip.BadGzipFile, AttributeError):
                    continue
                receipts = [str(row.get("rcept_no", "")) for row in rows
                            if re.fullmatch(r"\d{14}", str(row.get("rcept_no", "")))]
                if not rows or len(receipts) != len(rows) or len(set(receipts)) != 1:
                    continue
                receipt_date = pd.Timestamp(receipts[0][:8])
                if receipt_date < before:
                    reports[(year, rc, basis)] = (receipt_date, rows)
    return reports


def value(items: list[dict], field: str) -> float | None:
    return _sum_field(items, field)


def quarter_value(reports: dict, year: int, rc: str, fs: str, metric: str):
    current, prior = reports.get((year, rc, fs)), reports.get((year - 1, rc, fs))
    if current is None or prior is None:
        return None, None
    getter = _revenue_items if metric == "revenue" else _operating_income_items
    if rc in ("11013", "11012", "11014"):
        return (value(getter(current[1]), "thstrm_amount"),
                value(getter(prior[1]), "thstrm_amount"))
    c3, o3 = reports.get((year, "11014", fs)), reports.get((year - 1, "11014", fs))
    if not c3 or not o3 or c3[0] >= current[0] or o3[0] >= prior[0]:
        return None, None
    ca, oa = value(getter(current[1]), "thstrm_amount"), value(getter(prior[1]), "thstrm_amount")
    cq, oq = value(getter(c3[1]), "thstrm_add_amount"), value(getter(o3[1]), "thstrm_add_amount")
    return (ca - cq, oa - oq) if None not in (ca, oa, cq, oq) else (None, None)


def eligible_basis(reports: dict, before: pd.Timestamp):
    choices = [(y, REPORT_ORDER[rc], rc, fs, v[0]) for (y, rc, fs), v in reports.items()
               if fs == "CFS" and v[0] < before]
    if not choices:
        return None, []
    latest = max((y, q) for y, q, rc, fs, dt in choices)
    for fs in ("CFS",):
        eligible = {(y, rc, basis): v for (y, rc, basis), v in reports.items()
                    if basis == fs and v[0] < before}
        candidates = sorted((y, REPORT_ORDER[rc], rc) for y, rc, basis in eligible)
        if candidates and candidates[-1][:2] == latest:
            return fs, eligible
    return None, []


def classify(reports: dict, before: pd.Timestamp) -> dict:
    fs, eligible = eligible_basis(reports, before)
    if fs is None or not eligible:
        return {"status": "unknown", "signal": None}
    year, quarter = max((y, REPORT_ORDER[rc]) for y, rc, _ in eligible)
    prev = (year, quarter - 1) if quarter > 1 else (year - 1, 4)
    latest = (year, quarter)
    q_to_rc = {q: rc for rc, q in REPORT_ORDER.items()}
    pairs = []
    for y, q in (prev, latest):
        rc = q_to_rc[q]
        if (y, rc, fs) not in eligible:
            return {"status": "unknown", "signal": None}
        rev, old_rev = quarter_value(eligible, y, rc, fs, "revenue")
        op, old_op = quarter_value(eligible, y, rc, fs, "op")
        vals = (rev, old_rev, op, old_op)
        if any(x is None or not pd.notna(x) for x in vals) or rev <= 0 or old_rev <= 0:
            return {"status": "unknown", "signal": None}
        pairs.append(vals)
    signal = all(a < b and op / a < old_op / b for a, b, op, old_op in pairs)
    quarters = [f"{y}년 {QUARTER_NAME[q]}" for y, q in (prev, latest)]
    return {"status": "known", "signal": bool(signal), "quarters": quarters}


def warning_text(stock_code: str, before, corp_map: dict | None = None,
                 reports_cache: dict | None = None) -> str:
    """Return the friendly workbook cell value; failures degrade to 자료 부족."""
    try:
        cutoff = pd.Timestamp(before)
        if cutoff.tz is not None:
            cutoff = cutoff.tz_localize(None)
        if corp_map is None:
            corp_map = read_corp_map()
        corp = corp_map.get(str(stock_code).strip().zfill(6), {}).get("corp_code")
        if not corp:
            return "자료 부족"
        if reports_cache is not None and corp in reports_cache:
            reports = reports_cache[corp]
        else:
            reports = archived_reports(corp, cutoff)
            if reports_cache is not None:
                reports_cache[corp] = reports
        result = classify(reports, cutoff)
        if result["status"] != "known":
            return "자료 부족"
        if not result["signal"]:
            return ""
        return f"연결실적 악화(참고): {result['quarters'][0]}, {result['quarters'][1]}"
    except Exception:
        return "자료 부족"
