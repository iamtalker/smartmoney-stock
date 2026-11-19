"""Build frozen anonymous 027 packets from the verified 2026-11-16 snapshot."""
from __future__ import annotations
import csv, gzip, hashlib, json, math, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LOG = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from smartmoney.analysis.opendart import _load_corp_codes, _operating_income_items, _revenue_items, _sum_field

SNAP = ROOT / "기록" / "실전추적" / "2026-11-16_v9.csv"
LEDGER = ROOT / "기록" / "실전추적" / "장부.csv"
FIN = ROOT.parent / "자료" / "OpenDART_재무"
CORP_ZIP = ROOT.parent / "자료" / "OpenDART_회사정보" / "corpCode.zip"
CUTOFF = "2026-11-16"
REPORT_Q = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}

def sha(b): return hashlib.sha256(b).hexdigest()
def period(i):
    y, q0 = divmod(i, 4)
    return y, q0 + 1
def num(items, field="thstrm_amount"):
    x = _sum_field(items, field)
    return float(x) if x is not None and math.isfinite(float(x)) else None

def archived(corp):
    out = {}
    for p in FIN.glob(f"{corp}_*_*.json.gz"):
        m = re.fullmatch(r"(?P<corp>\d{8})_(?P<year>\d{4})_(?P<rc>11011|11012|11013|11014)_(?P<fs>CFS|OFS)\.json\.gz", p.name)
        if not m or m["corp"] != corp: continue
        try: payload = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError): continue
        if payload.get("status") != "000" or not isinstance(payload.get("list"), list): continue
        rows, receipts = [], []
        for row in payload["list"]:
            rcpt = str(row.get("rcept_no", ""))
            if re.fullmatch(r"\d{14}", rcpt):
                receipts.append(rcpt)
                if rcpt[:8] < CUTOFF.replace("-", ""): rows.append(row)
        # Match 026: reject mixed receipt/correction data and invalid/missing dates.
        if rows and len(receipts) == len(payload["list"]) and len(set(receipts)) == 1:
            out[(int(m["year"]), m["rc"], m["fs"])] = {"receipt": receipts[0], "rows": rows}
    return out

def metric(reports, key, getter, field="thstrm_amount"):
    x = reports.get(key)
    return num(getter(x["rows"]), field) if x else None

def quarter_metric(reports, key, getter):
    y, rc, fs = key
    annual = metric(reports, key, getter)
    if rc != "11011": return annual
    q3_ytd = metric(reports, (y, "11014", fs), getter, "thstrm_add_amount")
    return annual - q3_ytd if annual is not None and q3_ytd is not None else None

def main():
    raw = SNAP.read_bytes(); digest = sha(raw)
    with LEDGER.open(encoding="utf-8-sig", newline="") as f:
        book = next(x for x in csv.DictReader(f) if x["파일명"] == SNAP.name)
    if digest != book["SHA-256"]: raise SystemExit("snapshot SHA mismatch")
    with SNAP.open(encoding="utf-8-sig", newline="") as f: source = list(csv.DictReader(f))
    if len(source) != 10: raise SystemExit(f"expected ten snapshot rows, got {len(source)}")
    # Pseudonyms derive solely from ticker hash, never source rank/order.
    ordered = sorted(source, key=lambda r: hashlib.sha256(("027|" + r["종목코드"]).encode()).hexdigest())
    ids = {r["종목코드"]: f"P{i:02d}" for i, r in enumerate(ordered, 1)}
    corpmap = _load_corp_codes("", CORP_ZIP)
    lookup = {}
    for r in source:
        code = r["종목코드"]
        lookup[code] = {"corp": corpmap.get(code, {}).get("corp_code"), "row": r}

    financials, audit = {}, {}
    for code, x in lookup.items():
        corp = x["corp"]
        reports = archived(corp) if corp else {}
        qs = [(y, REPORT_Q[rc], rc, fs) for (y, rc, fs), v in reports.items()]
        if not qs:
            financials[code] = []; audit[ids[code]] = {"basis": None, "latest_period": None, "usable_quarters": 0}; continue
        latest_idx = max(y * 4 + q - 1 for y, q, _, _ in qs)
        latest_y, latest_q = period(latest_idx)
        latest_keys = [k for k in reports if k[0] == latest_y and REPORT_Q[k[1]] == latest_q]
        latest_key = next((k for k in latest_keys if k[2] == "CFS"), latest_keys[0])
        basis = latest_key[2]
        # Exactly one basis, eight consecutive calendar/fiscal quarters ending at latest eligible.
        series = []
        for idx in range(latest_idx - 7, latest_idx + 1):
            y, q = period(idx); rc = {v:k for k,v in REPORT_Q.items()}[q]; key = (y, rc, basis)
            rev = quarter_metric(reports, key, _revenue_items)
            op = quarter_metric(reports, key, _operating_income_items)
            prior_key = (y - 1, rc, basis)
            prior_rev = quarter_metric(reports, prior_key, _revenue_items)
            prior_op = quarter_metric(reports, prior_key, _operating_income_items)
            yoy_rev = ((rev / prior_rev - 1) * 100) if rev is not None and prior_rev not in (None, 0) else None
            margin = op / rev * 100 if op is not None and rev not in (None, 0) else None
            prior_margin = prior_op / prior_rev * 100 if prior_op is not None and prior_rev not in (None, 0) else None
            yoy_margin = margin - prior_margin if margin is not None and prior_margin is not None else None
            series.append({"period": f"{y}-Q{q}", "revenue_won": rev, "operating_income_won": op,
                           "operating_margin_pct": round(margin, 4) if margin is not None else None,
                           "revenue_yoy_pct": round(yoy_rev, 4) if yoy_rev is not None else None,
                           "operating_margin_yoy_pp": round(yoy_margin, 4) if yoy_margin is not None else None})
        financials[code] = series
        audit[ids[code]] = {"basis": basis, "latest_period": f"{latest_y}-Q{latest_q}",
                            "latest_receipt_date": reports[latest_key]["receipt"][:8],
                            "usable_quarters": sum(s["revenue_won"] is not None or s["operating_income_won"] is not None for s in series),
                            "eligible_filing_count": len(reports)}

    # 026 validated classification, reconstructed against same strict cutoff; source remains untouched.
    classification = {}
    p026 = LOG / "026_추천별_신호성과.csv"
    if p026.exists():
        with p026.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("기준일") == CUTOFF and r.get("종목코드") in lookup and r.get("status") == "known":
                    classification[ids[r["종목코드"]]] = r.get("signal")
    # IR evidence is preserved in context only; incomparable segment series is excluded from both arms.
    soop_context = {"issuer": "SOOP", "source": "https://corp.sooplive.com/download.php/?filename=SOOP_3Q26_Earnings_Release.pdf",
                    "published": "2026-10-30", "pages": "3, 6",
                    "platform_revenue_mn_krw": {"2025_Q2": 84540, "2026_Q2": 74128, "2025_Q3": 84067, "2026_Q3": 66125},
                    "platform_operating_margin_pct": {"2025_Q2": 25.7, "2026_Q2": 12.2, "2025_Q3": 28.8, "2026_Q3": 13.7},
                    "note": "Official dated platform-segment illustration; excluded from both model packets because peers lack comparable segment series."}

    business = [{"id": ids[c], "quarters": financials[c], "classification_026": classification.get(ids[c])}
                for c in sorted(lookup, key=lambda z: ids[z])]
    direct = []
    for c in sorted(lookup, key=lambda z: ids[z]):
        r = lookup[c]["row"]
        # Dated recommendation sheet lookup, exact ticker/date; accept PER/PBR/ROE only if all ten rows exist.
        direct.append({"id": ids[c], "quarters": financials[c], "classification_026": classification.get(ids[c]),
                       "price_krw_at_2026_11_16_close": float(r["추천 당시 종가"]), "archived_valuation": None})

    # Write compact ASCII-safe packets: numeric JSON stays numeric and no real identifiers enter.
    bp = json.dumps(business, ensure_ascii=True, indent=2).encode()
    dp = json.dumps(direct, ensure_ascii=True, indent=2).encode()
    (LOG / "027_business_packet.json").write_bytes(bp + b"\n")
    (LOG / "027_direct_packet.json").write_bytes(dp + b"\n")
    schema = '{"ranking":[{"id":"P01","rank":1},{"id":"P02","rank":2},{"id":"P03","rank":3},{"id":"P04","rank":4},{"id":"P05","rank":5},{"id":"P06","rank":6},{"id":"P07","rank":7},{"id":"P08","rank":8},{"id":"P09","rank":9},{"id":"P10","rank":10}],"factors":{"P01":"brief reason","P02":"brief reason","P03":"brief reason","P04":"brief reason","P05":"brief reason","P06":"brief reason","P07":"brief reason","P08":"brief reason","P09":"brief reason","P10":"brief reason"}}; use each ID once and ranks 1..10, no extra keys.'
    common = "Use only the supplied immutable JSON facts. No tools, browsing, external information, or prior context. Return JSON only using this fixed schema: " + schema + " Facts are cut off strictly before 2026-11-16. Missing values are null."
    prompts = {
        "027_business_prompt.txt": "Rank business durability. Trade off cash generation, revenue consistency, and operating-margin consistency against deterioration; use only available numbers and uncertainty. " + common + "\n\nINPUT JSON:\n" + bp.decode("ascii"),
        "027_direct_prompt.txt": "Rank direct investment preference using the same financial facts plus starting valuation, price, and risks visible in the packet. Do not use external information. " + common + "\n\nINPUT JSON:\n" + dp.decode("ascii"),
    }
    for name, content in prompts.items(): (LOG / name).write_bytes((content + "\n").encode("utf-8"))
    usable = {ids[c]: audit[ids[c]]["usable_quarters"] for c in lookup}
    combo = {"business": sha((LOG/"027_business_prompt.txt").read_bytes() + bp + digest.encode()),
             "direct": sha((LOG/"027_direct_prompt.txt").read_bytes() + dp + digest.encode())}
    manifest = {"snapshot": SNAP.name, "snapshot_sha256": digest, "ledger_sha256": book["SHA-256"], "rows": 10,
                "as_of": CUTOFF, "receipt_rule": "valid 14-digit receipt_no; every row in filing has one identical receipt; receipt date strictly before 2026-11-16",
                "period_rule": "latest eligible year-quarter; one CFS/OFS basis; eight consecutive periods via year*4+quarter-1; Q4 annual less same-basis Q3 cumulative",
                "ids": {ids[c]: hashlib.sha256(("027|"+c).encode()).hexdigest() for c in lookup},
                "input_order": list(sorted(ids.values())), "usable_quarters": usable,
                "enough_observations": {k: v >= 6 for k,v in usable.items()},
                "classification_source": "026_추천별_신호성과.csv; exact date/ticker known rows only; archive-backed 026 classification",
                "soop_illustration": soop_context, "pilot_scope": "numeric-only; comparable segment facts unavailable for peers",
                "valuation_coverage": "unavailable: archived recommendation sheet has no exact dated PER/PBR/ROE rows for all ten tickers; PBR snapshot columns are empty",
                "packet_sha256": {"business": sha(bp), "direct": sha(dp)}, "prompt_packet_snapshot_sha256": combo,
                "prompt_sha256": {k: sha((LOG/k).read_bytes()) for k in prompts}}
    (LOG / "027_manifest.json").write_text(json.dumps(manifest, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"rows": 10, "usable_quarters": usable, "enough_observations": all(v >= 6 for v in usable.values()), "packet_sha256": manifest["packet_sha256"]}, indent=2))
    if not all(v >= 6 for v in usable.values()): raise SystemExit("financial coverage gate failed; do not score")

if __name__ == "__main__": main()
