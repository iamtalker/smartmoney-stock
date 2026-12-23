"""버핏 노트: 회사 하나를 버핏의 순서(이해 → 해자 → 가치 → 안전마진 → 기록)로 따져 보는 화면.

종목을 추천하지 않는다. 판단은 사용자가 하고, 이 도구는 숫자 준비·계산·기록·지수 비교를 맡는다.
이 컴퓨터에서만 열린다(127.0.0.1). 실행: python -m smartmoney.buffett_note  (PYTHONPATH=src)
"""
from __future__ import annotations

import csv
import json
import math
import os
import secrets
import threading
import time
import webbrowser
import zipfile
from datetime import date, datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd

from smartmoney.overseas import _Pace
from smartmoney.analysis.valuation import OWNER_EARNINGS_CAP, owner_earnings

FOLDER = Path("기록") / "버핏노트"
PAGE = Path(__file__).with_name("buffett_note.html")
PORT = 8765
YEARS = 10  # 성장률을 적용하는 해
QUESTIONS = {
    "이해": "이 회사가 무엇을 팔아 어떻게 돈을 버는지 남에게 설명할 수 있나?",
    "해자": "경쟁사가 돈을 쏟아부어도 손님을 뺏기 어려운 이유가 있나?",
    "지속": "10년 뒤에도 같은 것을 같은 방식으로 팔고 있을까?",
    "경영진": "번 돈을 주주에게 이롭게 써 왔나? (무리한 인수, 주식 남발, 말 바꾸기)",
    "버틸힘": "매출이 크게 줄거나 돈 빌리기가 어려워져도 2~3년 버틸 수 있나?",
}
WRITINGS = {"성장근거": "성장률을 이렇게 잡은 이유", "망하는길": "이 투자가 크게 잘못된다면 무엇 때문일까",
            "철회조건": "무엇이 확인되면 내 판단이 틀렸다고 인정할까"}
MIN_REASON = 10  # 글자
ACTIONS = ("매수", "관찰", "패스", "매도")
_LOCK = threading.RLock()
PRICE_START = "20240101"  # 노트용 미국 가격의 시작(주식수의 분할 확인에 2년쯤 필요)
_RETRY_AT = 0.0
_PACE = _Pace(8)


# ---- 계산 -----------------------------------------------------------------------------------------

def present_value(cash: float, growth: float, discount: float, terminal: float) -> float:
    """올해 주주 몫 현금이 `growth`%로 10년, 그 뒤 `terminal`%로 늘 때 지금 가치(율은 %)."""
    if not discount - terminal >= 1:
        raise ValueError("할인율은 영구 성장률보다 1%p 이상 커야 합니다.")
    total, rate = 0.0, 1 + discount / 100
    for year in range(1, YEARS + 1):
        cash *= 1 + growth / 100
        total += cash / rate ** year
    return total + cash * (1 + terminal / 100) / (rate - 1 - terminal / 100) / rate ** YEARS


def implied_growth(cap: float, cash: float, discount: float, terminal: float) -> float | None:
    """지금 시가총액이 맞으려면 10년 동안 해마다 몇 % 늘어야 하나. −50~100% 밖이면 None."""
    low, high = -50.0, 100.0
    if cash <= 0 or cap <= 0 or not present_value(cash, low, discount, terminal) <= cap <= present_value(cash, high, discount, terminal):
        return None
    for _ in range(60):
        middle = (low + high) / 2
        if present_value(cash, middle, discount, terminal) < cap:
            low = middle
        else:
            high = middle
    return high


def _number(values: dict, name: str, low: float, high: float) -> float:
    try:
        number = float(values[name])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{name}에 숫자를 넣으세요.") from None
    if not (math.isfinite(number) and low <= number <= high):
        raise ValueError(f"{name}은(는) {low:g}~{high:g} 사이여야 합니다.")
    return number


def valuation(company: dict, inputs: dict) -> dict:
    """주당 가치(나쁨·보통·좋음), 안전마진을 뺀 사도 되는 가격, 지금 가격이 기대하는 성장률."""
    cash = _number(inputs, "현금", -1e18, 1e18)
    if cash <= 0:
        raise ValueError("주주 몫 현금이 0 이하라 이 방법으로는 가치를 잴 수 없습니다.")
    discount, terminal = _number(inputs, "할인율", 4, 30), _number(inputs, "영구성장", -5, 5)
    margin = _number(inputs, "안전마진", 0, 90)
    growths = [_number(inputs, name, -30, 40) for name in ("나쁨", "보통", "좋음")]
    if growths != sorted(growths):
        raise ValueError("성장률은 나쁨 ≤ 보통 ≤ 좋음 순서여야 합니다.")
    bad, base, good = (present_value(cash, g, discount, terminal) / company["주식수"] for g in growths)
    return {"나쁨": bad, "보통": base, "좋음": good, "사도되는가격": base * (1 - margin / 100),
            "기대성장": implied_growth(company["주가"] * company["주식수"], cash, discount, terminal)}


def unanswered(note: dict) -> list[str]:
    """아직 답이나 이유가 없는 항목."""
    answers, writings = note.get("답", {}), note.get("글", {})
    left = [name for name in QUESTIONS if answers.get(name, {}).get("값") not in ("예", "아니오")
            or len(str(answers[name].get("이유", "")).strip()) < MIN_REASON]
    return left + [name for name in WRITINGS if len(str(writings.get(name, "")).strip()) < MIN_REASON]


def verdict(company: dict, note: dict, value: dict | None) -> dict:
    """버핏의 순서대로: 사업을 먼저 통과해야 가격을 본다."""
    answers = note.get("답", {})
    failed = [n for n in QUESTIONS if answers.get(n, {}).get("값") == "아니오"]
    if failed:
        return {"상태": "패스", "설명": f"'{', '.join(failed)}'에 아니오라고 답했습니다. 싸 보여도 넘어갑니다."}
    unknown = [n for n in QUESTIONS if answers.get(n, {}).get("값") == "모름"]
    if unknown:
        return {"상태": "모름", "설명": f"'{', '.join(unknown)}'을(를) 아직 모릅니다. 더 알아보거나, 알 수 없으면 넘어갑니다."}
    left = unanswered(note)
    if left:
        return {"상태": "조사 중", "설명": f"답이나 이유가 부족합니다: {', '.join(left)}"}
    if value is None:
        return {"상태": "조사 중", "설명": "가치 계산이 아직 없습니다."}
    if company["주가"] <= value["사도되는가격"]:
        return {"상태": "내 기준 충족", "설명": "내가 적은 가정이 맞다면 안전마진이 있습니다. 가정이 틀릴 수 있다는 뜻이기도 합니다."}
    if company["주가"] <= value["보통"]:
        return {"상태": "기다림", "설명": "내 가정상 가치보다는 싸지만 안전마진이 부족합니다."}
    return {"상태": "비쌈", "설명": "내 가정상 가치보다 비쌉니다. 좋은 회사라도 기다립니다."}


def starting_inputs(rows: list[dict]) -> dict:
    """처음 채워 두는 값. 현금은 최근 5년 평균, 성장률은 과거 영업이익 증가율을 0~5%로 자른 값."""
    recent = [r["오너어닝"] for r in rows[-5:] if r["오너어닝"] is not None]
    profits = [(r["연도"], r["영업이익"]) for r in rows if r["영업이익"] is not None and r["영업이익"] > 0]
    past = 0.0
    if len(profits) >= 2 and profits[-1][0] > profits[0][0]:
        past = ((profits[-1][1] / profits[0][1]) ** (1 / (profits[-1][0] - profits[0][0])) - 1) * 100
    base = round(min(max(past, 0.0), 5.0), 1)
    return {"현금": sum(recent) / len(recent) if recent else None, "나쁨": round(base - 3, 1), "보통": base,
            "좋음": round(base + 3, 1), "할인율": 9.0, "영구성장": 2.0, "안전마진": 30.0, "과거성장": round(past, 1)}


# ---- 회사 자료 ------------------------------------------------------------------------------------

def _row(year: int, sales, operating, income, equity, cfo, cash, share: float) -> dict:
    if cash is not None and income and income > 0:
        cash = min(cash, income * OWNER_EARNINGS_CAP)  # 한 해만 튄 현금은 이익의 1.5배까지만(v9와 같음)
    return {"연도": year, "매출": sales, "영업이익": operating, "순이익": income, "영업현금": cfo,
            "오너어닝": cash * share if cash is not None else None,
            "이익률": operating / sales * 100 if operating is not None and sales else None,
            "ROE": income / equity * 100 if income is not None and equity and equity > 0 else None}


def yearly_rows(years: dict[int, dict], share: float) -> list[dict]:
    """연도별 재무(원·달러) → 화면의 최근 10년 줄."""
    years = dict(sorted(years.items())[-10:])
    ratios = [y["ppe"] / y["revenue"] for y in years.values() if y.get("ppe") and y.get("revenue")]
    ratio = sum(ratios) / len(ratios) if ratios else None
    return [_row(year, y.get("revenue"), y.get("operating_income"), y.get("net_income"), y.get("equity"), y.get("cfo"),
                 owner_earnings(years, year, ratio), share) for year, y in years.items()]


@lru_cache(maxsize=1)
def _us_index() -> tuple[dict, dict]:
    from smartmoney import overseas, overseas_v9 as v9

    info = json.loads((v9._finance_dir() / "회사정보.json").read_text(encoding="utf-8"))
    ciks = {v9._key(t): int(cik) for cik, item in info.items() for t in item["tickers"] or []}
    listing = pd.read_csv(overseas.overseas_dir() / "us" / "종목목록.csv", dtype=str, encoding="utf-8-sig", keep_default_na=False)
    return ciks, {v9._key(row["symbol"]): row for row in listing.to_dict("records")}


def _us_prices(code: str) -> pd.DataFrame | None:
    from smartmoney import overseas_v9 as v9

    row = {"exchange": "AMS", "symbol": "SPY"} if code == "SPY" else _us_index()[1].get(v9._key(code))
    return _latest_prices(row["exchange"], row["symbol"]) if row else None


def _closed_day(now: pd.Timestamp) -> str:
    """뉴욕 시각 기준으로 장이 끝난 가장 최근 날짜(YYYYMMDD). 장중 가격을 종가로 적지 않으려는 것."""
    return (now if now.hour >= 17 else now - pd.Timedelta(days=1)).strftime("%Y%m%d")


def _latest_prices(exchange: str, symbol: str) -> pd.DataFrame | None:
    """하루 한 번 새로 받은 가격. 못 받으면 전에 받은 것. 연구용 일봉(자료_해외/us/일봉)은 고치지 않는다."""
    global _RETRY_AT
    from smartmoney import overseas, overseas_backtest as b
    from smartmoney.analysis import kis

    folder = overseas.overseas_dir() / "us"
    path = overseas.price_path(folder / "버핏노트", exchange, symbol)
    with _LOCK:
        fresh = path.exists() and date.fromtimestamp(path.stat().st_mtime) == date.today()
        if not fresh and time.monotonic() >= _RETRY_AT:
            try:
                keys = kis.load_keys()
                if not keys[0]:
                    raise RuntimeError("한국투자 키 없음")
                rows = overseas.history(lambda base: overseas.daily_prices(exchange, symbol, base, keys, _PACE), PRICE_START)
                until = _closed_day(pd.Timestamp.now("America/New_York"))
                rows = [r for r in rows if r["xymd"] <= until]
                if rows:
                    overseas.save_prices(path, rows)
            except (OSError, RuntimeError, ValueError):
                _RETRY_AT = time.monotonic() + 600  # 연결이 안 되면 종목마다 기다리지 않게 10분 쉰다
    old = overseas.price_path(folder, exchange, symbol)
    found = next((p for p in (path, old) if p.exists()), None)
    return b.load_prices(found) if found else None


def _us_company(code: str) -> dict:
    from smartmoney import overseas_backtest as b, overseas_v9 as v9

    cik, prices = _us_index()[0].get(v9._key(code)), _us_prices(code)
    if cik is None or prices is None:
        raise ValueError(f"미국 {code}: 받아 둔 재무나 가격이 없습니다.")
    with zipfile.ZipFile(v9._finance_dir() / "companyfacts.zip") as archive:
        try:
            facts = json.loads(archive.read(f"CIK{cik:010d}.json"))
        except KeyError:
            raise ValueError(f"미국 {code}: SEC 재무가 없습니다.") from None
    data = v9.fundamentals(facts, date.today())
    if data is None:
        raise ValueError(f"미국 {code}: 받아 둔 SEC 자료에 최근까지 이어지는 연간 재무가 7년 이상 없습니다.")
    cover, weighted = b.share_entries(facts.get("facts", {}))
    weighted = [(*r[:2], r[2] * 1e6 if r[2] < 1e5 else r[2]) for r in weighted]  # 백만 주 단위로 낸 공시
    day = prices.index[-1].strftime("%Y-%m-%d")
    quote = b.quote_at(prices, (cover, weighted), day)
    if quote is None:
        raise ValueError(f"미국 {code}: 받아 둔 SEC 자료에 최근 주식수가 없습니다.")
    warning = ""
    if data["eps"] and data["income"] and not 0.8 < quote["shares"] * data["eps"] / data["income"] < 1.25:
        warning = "주식수가 순이익÷주당순이익과 20% 넘게 다릅니다. 분할 직후이거나 주식 종류가 여럿일 수 있으니 시가총액을 직접 확인하세요."
    rows = yearly_rows(data["years"], data["parent_share"])
    return {"주가": quote["adj"], "주식수": quote["shares"], "가격날짜": day, "통화": "달러", "연도별": rows,
            "순현금": data["net_cash"], "부채비율": data["debt_ratio"], "주의": warning}


@lru_cache(maxsize=1)
def _kr_names() -> dict[str, str]:
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import load_api_key, load_corp_codes

    return {code: item["corp_name"] for code, item in load_corp_codes(load_api_key(g.DART_KEY_PATH), g.CORP_CODE_PATH).items()}


def _kr_company(code: str) -> dict:
    from smartmoney import gui_excel as g, strategy as S
    from smartmoney.analysis import opendart as d
    from smartmoney.analysis.tracking import _closes
    from smartmoney.diagnose import _ten_years

    closes, _ = _closes(code)
    shares = S.listed_shares().get(code)
    if not closes or not shares:
        raise ValueError(f"한국 {code}: 가격이나 주식수가 없습니다.")
    key, today = d.load_api_key(g.DART_KEY_PATH), date.today()
    latest = max(y for y in (today.year - 1, today.year - 2) if d._deadline(y, "11011") < today)
    for label, basis in (("연결", "CFS"), ("별도", "OFS")):
        table = _ten_years(key, code, latest, label)
        if len(table):
            break
    else:
        raise ValueError(f"한국 {code}: OpenDART 연간 재무가 없습니다.")
    corp = d.load_corp_codes(key, g.CORP_CODE_PATH)[code]["corp_code"]
    try:
        report = d._fetch_statement_rows(key, corp, latest, "11011", basis)
    except d._NoStatement:
        report = []

    def amount(items: list[dict]) -> float | None:
        return d._number(items[0].get("thstrm_amount")) if items else None

    whole, parent = amount(d._net_income_items(report)), amount(d._parent_income_items(report))
    share = min(parent / whole, 1.0) if whole and parent and whole > 0 and parent > 0 else 1.0
    debt, equity = (d._balance_item(report, f"ifrs-full_{tag}", name) for tag, name in (("Liabilities", "부채총계"), ("Equity", "자본총계")))
    debt, equity = (d._number(item.get("thstrm_amount")) if item else None for item in (debt, equity))
    won = lambda value: None if value is None or value != value else float(value) * 1e8
    rows = []
    for r in table.to_dict("records"):
        sales, operating, income = (won(r[f"{name}(억원)"]) for name in ("매출", "영업이익", "순이익"))
        row = _row(int(r["사업연도"]), sales, operating, income, None, won(r["영업활동현금흐름(억원)"]), won(r["오너어닝(억원)"]), share)
        row["ROE"] = r["ROE(%)"] if r["ROE(%)"] == r["ROE(%)"] else None
        rows.append(row)
    return {"주가": closes[-1][1], "주식수": shares, "가격날짜": closes[-1][0].isoformat(), "통화": "원", "연도별": rows,
            "순현금": d._net_cash(report) if report else None, "부채비율": debt / equity * 100 if debt is not None and equity and equity > 0 else None}


def moat_list() -> list[dict]:
    rows = []
    for market in ("한국", "미국"):
        path = Path("기록") / f"해자목록_{market}.csv"
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as file:
                rows += [{"시장": market, "코드": r["종목코드"], "이름": r["종목명"], "근거": r["근거"]}
                         for r in csv.DictReader(file) if r["판정"] == "통과"]
    return rows


def search(text: str) -> list[dict]:
    """코드나 이름으로 찾기. 한국은 OpenDART 상장사, 미국은 받아 둔 종목목록."""
    word = "".join(text.split()).upper()
    if not word:
        return []
    found = []
    for r in moat_list():
        if word == r["코드"].upper() or word in "".join(r["이름"].split()).upper():
            found.append(r)
    seen = {(r["시장"], r["코드"]) for r in found}
    try:
        korean = _kr_names()
    except (OSError, RuntimeError, ValueError):  # 인증키가 없으면 미국만 찾는다
        korean = {}
    ciks, listing = _us_index() if _us_ready() else ({}, {})
    others = [("한국", code, name) for code, name in korean.items()]
    others += [("미국", row["symbol"], f"{row['korean']} {row['english']}".strip()) for key, row in listing.items() if key in ciks]
    hits = [(code.upper() != word, len(name), market, code, name) for market, code, name in others
            if (market, code) not in seen and (word == code.upper() or word in "".join(name.split()).upper())]
    return found + [{"시장": m, "코드": c, "이름": n, "근거": ""} for *_, m, c, n in sorted(hits)[:20]]


def _us_ready() -> bool:
    from smartmoney import overseas, overseas_v9 as v9

    return (v9._finance_dir() / "회사정보.json").exists() and (overseas.overseas_dir() / "us" / "종목목록.csv").exists()


def load_company(market: str, code: str) -> dict:
    return _load_company(market, code, date.today())


@lru_cache(maxsize=32)
def _load_company(market: str, code: str, today: date) -> dict:
    """하루 동안은 다시 읽지 않는다(값을 고칠 때마다 계산하므로)."""
    if market not in ("한국", "미국"):
        raise ValueError("시장은 한국이나 미국이어야 합니다.")
    company = _kr_company(code.zfill(6)) if market == "한국" else _us_company(code)
    return {"시장": market, "코드": code.zfill(6) if market == "한국" else code, **company, "처음값": starting_inputs(company["연도별"])}


# ---- 기록 -----------------------------------------------------------------------------------------

def load_notes() -> dict:
    path = FOLDER / "노트.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def clean_note(raw: dict) -> dict:
    """화면에서 온 값 중 아는 항목만."""
    answers, writings, inputs = (raw.get(k) if isinstance(raw.get(k), dict) else {} for k in ("답", "글", "가정"))
    return {"답": {n: {"값": a["값"], "이유": str(a.get("이유", ""))[:2000]} for n in QUESTIONS
                  if isinstance(a := answers.get(n), dict) and a.get("값") in ("예", "아니오", "모름")},
            "글": {n: str(writings.get(n, ""))[:2000] for n in WRITINGS},
            "가정": {n: inputs[n] for n in ("현금", "나쁨", "보통", "좋음", "할인율", "영구성장", "안전마진") if n in inputs}}


def save_note(market: str, code: str, name: str, note: dict) -> None:
    with _LOCK:
        notes = load_notes()
        notes[f"{market}:{code}"] = {"이름": name, "고친때": datetime.now().isoformat(timespec="seconds"), **note}
        FOLDER.mkdir(parents=True, exist_ok=True)
        temporary = FOLDER / "노트.json.tmp"
        temporary.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temporary, FOLDER / "노트.json")


def load_decisions() -> list[dict]:
    path = FOLDER / "결정.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def record_decision(company: dict, name: str, note: dict, action: str) -> dict:
    """그때의 가격·가정·이유를 통째로 덧붙인다. 지난 기록은 고치지 않는다."""
    if action not in ACTIONS:
        raise ValueError("매수·관찰·패스·매도 중 하나를 고르세요.")
    try:
        value = valuation(company, note["가정"])
    except ValueError:
        value = None
    state = verdict(company, note, value)
    row = {"적은때": datetime.now().isoformat(timespec="seconds"), "시장": company["시장"], "코드": company["코드"], "이름": name,
           "결정": action, "기준밖": action == "매수" and state["상태"] != "내 기준 충족", "상태": state["상태"],
           "주가": company["주가"], "가격날짜": company["가격날짜"], "통화": company["통화"], "가치": value, "노트": note}
    with _LOCK:
        FOLDER.mkdir(parents=True, exist_ok=True)
        with (FOLDER / "결정.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def change_since(prices: pd.Series, day: str) -> float | None:
    """그날(없으면 직전 거래일) 종가부터 마지막 종가까지 %."""
    start = prices.sort_index().asof(pd.Timestamp(day)) if len(prices) else float("nan")
    return (float(prices.sort_index().iloc[-1]) / float(start) - 1) * 100 if start == start and start > 0 else None


def _series(market: str, code: str, day: str) -> pd.Series | None:
    """지금까지의 가격. 한국은 그 뒤 분할·병합이 있으면 비교할 수 없어 None."""
    if market == "미국":
        prices = _us_prices(code)
        return prices["adj"] if prices is not None else None
    from smartmoney.analysis.tracking import _closes

    closes, breaks = _closes(code)
    if not closes or any(when > date.fromisoformat(day) for when in breaks):
        return None
    return pd.Series({pd.Timestamp(d): c for d, c in closes})


def _benchmark(market: str) -> pd.Series:
    if market == "미국":
        return _us_prices("SPY")["adj"]
    from smartmoney import strategy_backtest as sb

    return sb.index_series()["코스피"]


def scoreboard(decisions: list[dict], series=_series, benchmark=_benchmark) -> list[dict]:
    """결정마다 그 뒤 주가와 지수. 패스·관찰도 센다(안 산 판단도 판단이다)."""
    indexes, out = {}, []
    for row in reversed(decisions):
        mine = index = None
        try:
            if row["시장"] not in indexes:
                indexes[row["시장"]] = benchmark(row["시장"])
            prices = series(row["시장"], row["코드"], row["가격날짜"])
            if prices is not None:
                last = min(prices.index.max(), indexes[row["시장"]].index.max())  # 같은 날까지만 비교
                mine = change_since(prices[prices.index <= last], row["가격날짜"])
                index = change_since(indexes[row["시장"]][indexes[row["시장"]].index <= last], row["가격날짜"])
        except (OSError, RuntimeError, ValueError, TypeError):  # 가격을 못 읽은 줄은 빈칸으로 둔다
            pass
        out.append({**{k: row[k] for k in ("적은때", "시장", "코드", "이름", "결정", "기준밖", "상태", "주가", "통화", "가격날짜")},
                    "철회조건": row["노트"]["글"].get("철회조건", ""), "수익": mine, "지수": index})
    return out


# ---- 화면 -----------------------------------------------------------------------------------------

def _finite(value):
    """JSON에 NaN이 섞이지 않게."""
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_finite(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


class Handler(BaseHTTPRequestHandler):
    token = ""

    def log_message(self, *args) -> None:
        pass

    def _send(self, body: bytes, kind: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status: int = 200) -> None:
        self._send(json.dumps(_finite(value), ensure_ascii=False, allow_nan=False).encode("utf-8"), "application/json", status)

    def _local(self) -> bool:
        """다른 사이트가 이 주소를 부르지 못하게 주소 이름을 확인한다."""
        return self.headers.get("Host", "") in {f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost")}

    def do_GET(self) -> None:
        if not self._local():
            return self._json({"오류": "허용되지 않은 주소"}, 403)
        if self.path != "/":
            return self._json({"오류": "없는 주소"}, 404)
        start = {"표": self.token, "질문": QUESTIONS, "글": WRITINGS, "최소": MIN_REASON}
        text = json.dumps(start, ensure_ascii=False).replace("<", "\\u003c")
        self._send(PAGE.read_text(encoding="utf-8").replace("__START__", text).encode("utf-8"), "text/html")

    def do_POST(self) -> None:
        if not self._local() or not secrets.compare_digest(self.headers.get("X-Note", ""), self.token):
            return self._json({"오류": "허용되지 않은 요청"}, 403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if size > 200_000:
                raise ValueError("내용이 너무 깁니다.")
            self._json(answer(self.path, json.loads(self.rfile.read(size) or b"{}")))
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            self._json({"오류": str(exc) or type(exc).__name__}, 400)


def answer(path: str, body: dict):
    if path == "/list":
        notes = load_notes()
        rows = moat_list()
        known = {f"{r['시장']}:{r['코드']}" for r in rows}
        rows += [{"시장": k.split(":", 1)[0], "코드": k.split(":", 1)[1], "이름": n["이름"], "근거": ""} for k, n in notes.items() if k not in known]
        return [{**r, "노트": f"{r['시장']}:{r['코드']}" in notes} for r in rows]
    if path == "/search":
        return search(str(body.get("말", "")))
    if path == "/score":
        return scoreboard(load_decisions())
    company = load_company(str(body["시장"]), str(body["코드"]))
    if path == "/company":
        return {"회사": company, "노트": load_notes().get(f"{company['시장']}:{company['코드']}")}
    note, name = clean_note(body.get("노트") or {}), str(body.get("이름", ""))[:100]
    if path == "/value":
        try:
            value, problem = valuation(company, note["가정"]), ""
        except ValueError as exc:
            value, problem = None, str(exc)
        return {"가치": value, "문제": problem, "판정": verdict(company, note, value)}
    if path == "/note":
        save_note(company["시장"], company["코드"], name, note)
        return {"저장": True}
    if path == "/decide":
        save_note(company["시장"], company["코드"], name, note)
        return record_decision(company, name, note, str(body.get("결정", "")))
    raise ValueError("없는 주소")


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # 윈도우에서는 True면 같은 번호에 두 개가 떠 버린다


def make_server(port: int = PORT) -> ThreadingHTTPServer:
    handler = type("NoteHandler", (Handler,), {"token": secrets.token_urlsafe(24)})
    return Server(("127.0.0.1", port), handler)


def main() -> None:
    server = None
    for port in (PORT, 0):  # 쓰는 중이면 빈 번호
        try:
            server = make_server(port)
            break
        except OSError:
            continue
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"버핏 노트: {address}\n이 창을 닫으면 끝납니다.", flush=True)
    if not os.environ.get("BUFFETT_NOTE_NO_BROWSER"):
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
