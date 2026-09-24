"""Offline GUI for combining the four user-downloaded KRX spreadsheets."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import pandas as pd

from smartmoney.analysis.price import analyze_prices
from smartmoney.analysis.opendart import (
    REPORT_CODES,
    fetch_per_batch,
    load_api_key,
    save_api_key,
)


CATEGORIES = ("외국인", "기관", "연기금", "개인")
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


def combine_files(files: dict[str, Path]) -> pd.DataFrame:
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

    selected = pivot.loc[
        (pivot["외국인"] > 0)
        & (pivot["기관"] > 0)
        & (pivot["연기금"] > 0)
        & (pivot["개인"] < 0)
    ].copy()
    selected["개인(부호반전)"] = -selected["개인"]
    selected["총합계(스마트머니우위)"] = (
        selected["외국인"]
        + selected["기관"]
        + selected["연기금"]
        + selected["개인(부호반전)"]
    )
    selected = selected.rename(columns={"개인": "개인(순매수원금)"})
    result = selected[
        [
            "종목명",
            "외국인",
            "기관",
            "연기금",
            "개인(순매수원금)",
            "개인(부호반전)",
            "총합계(스마트머니우위)",
        ]
    ].sort_values("총합계(스마트머니우위)", ascending=False)
    return result.reset_index(drop=True)


def filtered_stocks_with_codes(files: dict[str, Path]) -> list[dict[str, str]]:
    """Return the current EXE-equivalent candidates with their input stock codes."""
    candidates = combine_files(files)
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


def write_report(
    scores: pd.DataFrame,
    errors: pd.DataFrame,
    metadata: dict[str, str],
    output_dir: Path,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"스마트머니우위_분석_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        scores.head(80).to_excel(writer, index=False, sheet_name="상위 80")
        scores.to_excel(writer, index=False, sheet_name="전체 분석")
        errors.to_excel(writer, index=False, sheet_name="조회 오류")
        pd.DataFrame(metadata.items(), columns=["항목", "값"]).to_excel(
            writer, index=False, sheet_name="데이터 기준"
        )
        for sheet in writer.sheets.values():
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column in sheet.columns:
                letter = column[0].column_letter
                width = max(len(str(cell.value or "")) for cell in column)
                sheet.column_dimensions[letter].width = min(max(width + 2, 12), 45)
            if sheet.title in {"상위 80", "전체 분석"}:
                for row in sheet.iter_rows(min_row=2, min_col=3):
                    for cell in row:
                        cell.number_format = "#,##0.00" if cell.column in (5, 10, 11) else "#,##0"
    return output


VALUE_COLUMNS = [
    "가치 판단",
    "주의 신호",
    "가치점수",
    "괴리율(%)",
    "영업이익 증가율(%)",
    "적정주가(원)",
    "PER(배)",
    "PBR(배)",
    "ROE(%)",
    "ROA(총자산영업이익률, %)",
    "EPS_TTM(원)",
    "순이익(TTM, 억원)",
    "영업이익(TTM, 억원)",
]
VALUATION_SHEET_COLUMNS = [
    "종목코드",
    "종목명",
    *VALUE_COLUMNS,
    "현재종가(원)",
    "현재가 기준일",
    "EPS 기준",
    "사업연도",
    "보고서코드",
    "재무제표 기준",
    "상태",
]
NUMBER_FORMATS = {
    "최종점수": "#,##0.00",
    "가치점수": "0.00",
    "괴리율(%)": "0.0",
    "영업이익 증가율(%)": "0.0",
    "적정주가(원)": "#,##0",
    "수급가격점수": "#,##0.00",
    "투입률(%)": "0.000",
    "스마트머니우위(원)": "#,##0",
    "시가총액(원)": "#,##0",
    "현재종가(원)": "#,##0",
    "PER(배)": "0.00",
    "PBR(배)": "0.00",
    "ROE(%)": "0.00",
    "ROA(총자산영업이익률, %)": "0.00",
    "EPS_TTM(원)": "#,##0",
    "순이익(TTM, 억원)": "#,##0",
    "영업이익(TTM, 억원)": "#,##0",
}


def write_valuation_report(
    scores: pd.DataFrame,
    valuation: pd.DataFrame,
    errors: list[dict],
    metadata: dict[str, str],
    months: int,
    year: int,
    report_code: str,
    output_dir: Path,
) -> Path:
    """Write the smart-money top 80 joined with value metrics, plus the full valuation sheet."""
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"스마트머니_가치평가_{year}_{report_code}_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    change = f"{months}개월변동률(%)"
    valuation = valuation.reindex(columns=VALUATION_SHEET_COLUMNS)

    top = scores.head(80).copy()
    top.insert(0, "수급순위", range(1, len(top) + 1))
    combined = top[["수급순위", "종목명", "종목코드", "수급가격점수", "투입률(%)", change, "스마트머니우위(원)", "시가총액(원)"]].merge(
        valuation[["종목코드", *VALUE_COLUMNS]], on="종목코드", how="left"
    )
    combined["최종점수"] = combined["수급가격점수"] * combined["가치점수"] / 100
    combined = combined[
        ["최종점수", "수급순위", "종목명", "종목코드", "가치 판단", "주의 신호", "수급가격점수", "투입률(%)", change,
         *VALUE_COLUMNS[2:], "스마트머니우위(원)", "시가총액(원)"]
    ]
    combined["가치 판단"] = combined["가치 판단"].fillna("판단불가")
    # Stocks without a value score keep their smart-money order below the scored ones.
    combined = combined.sort_values(["최종점수", "수급순위"], ascending=[False, True], na_position="last")

    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        combined.to_excel(writer, index=False, sheet_name="수급+가치")
        valuation.to_excel(writer, index=False, sheet_name="가치평가 전체")
        pd.DataFrame(errors, columns=["종목코드", "종목명", "분류", "오류"]).to_excel(
            writer, index=False, sheet_name="조회 오류"
        )
        pd.DataFrame(metadata.items(), columns=["항목", "값"]).to_excel(writer, index=False, sheet_name="조회 기준")
        formats = {**NUMBER_FORMATS, change: "0.00"}
        for sheet in writer.sheets.values():
            sheet.freeze_panes = "D2" if sheet.title == "수급+가치" else "C2" if sheet.title == "가치평가 전체" else "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for cells in sheet.columns:
                number_format = formats.get(cells[0].value)
                if number_format:
                    for cell in cells[1:]:
                        cell.number_format = number_format
                letter = cells[0].column_letter
                width = max(len(str(cell.value or "")) for cell in cells)
                sheet.column_dimensions[letter].width = min(max(width + 2, 12), 45)
    return output


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("스마트머니 주식 분석 — 엑셀 입력")
        root.geometry("760x640")
        root.minsize(690, 600)
        self.events: queue.Queue[tuple] = queue.Queue()

        base = Path.cwd()
        body = ttk.Frame(root, padding=20)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="스마트머니 주식 분석", font=("맑은 고딕", 16, "bold")).pack(anchor="w")
        ttk.Label(
            body,
            text="직접 내려받은 투자자별 Excel 4개를 합친 뒤 시총·주가눌림을 분석합니다. KRX에는 접속하지 않으며, 가격 데이터는 aikstockdata.com 공개 자료를 이용합니다.",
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
            text="합산 조건은 기존 EXE와 동일합니다. 기관·연기금 중복 여부와 수급 파일의 조회 기간은 아직 확인되지 않았으므로 결과 보고서에 표시합니다.",
            wraplength=670,
        ).pack(anchor="w", pady=(14, 10))
        period_row = ttk.Frame(body)
        period_row.pack(anchor="w", pady=(0, 10))
        ttk.Label(period_row, text="주가 변동 기준:").pack(side="left")
        self.period = tk.StringVar(value="1")
        ttk.Combobox(
            period_row,
            textvariable=self.period,
            values=("1", "3", "6"),
            state="readonly",
            width=6,
        ).pack(side="left", padx=8)
        ttk.Label(period_row, text="개월").pack(side="left")
        self.status = tk.StringVar(value="준비됨")
        ttk.Label(body, textvariable=self.status).pack(anchor="w", pady=(0, 8))
        self.bar = ttk.Progressbar(body, mode="determinate")
        self.bar.pack(fill="x", pady=(0, 10))
        self.run_button = ttk.Button(body, text="합치기 + 가격 분석", command=self.run)
        self.run_button.pack(fill="x")

        dart = ttk.LabelFrame(body, text="수급 + OpenDART 가치평가 — 현재 필터 통과 종목", padding=10)
        dart.pack(fill="x", pady=(14, 0))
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
        ttk.Entry(dart, textvariable=self.dart_year, width=7).grid(
            row=2, column=1, sticky="w", padx=6, pady=3
        )
        ttk.Label(dart, text="보고서").grid(row=2, column=2, sticky="e")
        self.dart_report_name = tk.StringVar(value=default_report)
        ttk.Combobox(
            dart,
            textvariable=self.dart_report_name,
            values=tuple(REPORT_CODES),
            state="readonly",
            width=8,
        ).grid(row=2, column=3, sticky="w", padx=6, pady=3)
        self.dart_button = ttk.Button(
            dart,
            text="수급 + 가치평가 통합 Excel 저장",
            command=self.run_dart_lookup,
        )
        self.dart_button.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        dart.columnconfigure(1, weight=1)
        ttk.Label(
            dart,
            text="스마트머니 필터 통과 종목의 수급가격점수(위 기간 기준)와 PER·PBR·ROE·가치 판단을 한 파일에 저장합니다. 기존 분석 Excel은 수정하지 않습니다.",
            wraplength=660,
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(5, 0))
        root.after(100, self.poll)

    def choose_file(self, category: str) -> None:
        selected = filedialog.askopenfilename(
            title=f"{category} Excel 선택",
            filetypes=(("Excel 파일", "*.xlsx"), ("모든 파일", "*.*")),
            initialdir=str(Path(self.paths[category].get()).parent),
        )
        if selected:
            self.paths[category].set(selected)

    def run(self) -> None:
        months = int(self.period.get())
        self.run_button.configure(state="disabled")
        self.dart_button.configure(state="disabled")
        self.status.set("파일을 읽고 합산하는 중...")
        threading.Thread(target=self.analyze, args=(months,), daemon=True).start()

    def analyze(self, months: int) -> None:
        try:
            files = {category: Path(self.paths[category].get().strip()) for category in CATEGORIES}
            merged = combine_files(files)
            if merged.empty:
                raise ValueError("기존 EXE의 매수·매도 조건을 만족하는 종목이 없습니다.")
            self.events.put(("status", f"시가총액과 {months}개월 가격 이력을 읽는 중..."))
            scores, errors, metadata = analyze_prices(
                merged,
                months,
                progress=lambda current, total, name: self.events.put(
                    ("progress", current, total, name)
                ),
            )
            output = write_report(scores, errors, metadata, Path.cwd() / "output")
            self.events.put(("done", str(output.resolve()), len(scores), len(errors)))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def run_dart_lookup(self) -> None:
        try:
            year = int(self.dart_year.get().strip())
            report_code = REPORT_CODES[self.dart_report_name.get()]
        except (ValueError, KeyError):
            messagebox.showerror("OpenDART 입력 오류", "사업연도와 보고서 종류를 확인하세요.")
            return
        files = {category: Path(self.paths[category].get().strip()) for category in CATEGORIES}
        api_key = self.dart_key.get().strip()
        if not api_key:
            messagebox.showerror("OpenDART 입력 오류", "인증키를 입력하세요.")
            return
        args = (
            files,
            api_key,
            year,
            report_code,
            int(self.period.get()),
        )
        self.dart_button.configure(state="disabled")
        self.run_button.configure(state="disabled")
        self.status.set("수급 점수와 OpenDART 재무를 조회하는 중...")
        threading.Thread(target=self.fetch_dart, args=args, daemon=True).start()

    def fetch_dart(
        self,
        files: dict[str, Path],
        api_key: str,
        year: int,
        report_code: str,
        months: int,
    ) -> None:
        try:
            output_dir = Path.cwd() / "output"
            stocks = filtered_stocks_with_codes(files)
            self.events.put(("dart_status", f"수급 필터 종목 {len(stocks):,}개의 수급가격점수를 계산합니다..."))
            scores, price_errors, price_metadata = analyze_prices(
                combine_files(files),
                months,
                progress=lambda current, total, name: self.events.put(("progress", current, total, name)),
            )
            self.events.put(("dart_status", f"수급 필터 종목 {len(stocks):,}개의 재무를 조회합니다..."))
            rows, errors, metadata = fetch_per_batch(
                stocks,
                api_key,
                year,
                report_code,
                output_dir / "opendart" / "corpCode.zip",
                progress=lambda current, total, group: self.events.put(
                    ("dart_progress", current, total, group)
                ),
            )
            save_api_key(api_key, output_dir / "opendart" / "api_key.dpapi")
            metadata.update(
                {
                    "자료 출처": "OpenDART 전체 재무제표 API + 한국주식데이터 공개 현재가",
                    "조회 시각": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "수급가격점수": f"{price_metadata['계산식']} — 가격 기간 {months}개월, 기존 분석과 같은 함수로 계산",
                    "수급+가치 시트": "수급가격점수 상위 80개에 같은 종목코드의 가치 지표를 붙이고 최종점수 순으로 정렬 (가치점수 없는 종목은 아래쪽에 수급순위 순)",
                }
            )
            all_errors = [{**error, "분류": "OpenDART"} for error in errors] + [
                {"종목코드": "", "종목명": error["종목명"], "분류": "가격", "오류": error["오류"]}
                for error in price_errors.to_dict("records")
            ]
            output = write_valuation_report(
                scores, pd.DataFrame(rows), all_errors, metadata, months, year, report_code, output_dir
            )
            valid_count = sum(row.get("PER(배)") is not None for row in rows)
            self.events.put(("dart_done", str(output.resolve()), len(stocks), valid_count, len(all_errors)))
        except Exception as exc:
            self.events.put(("dart_error", str(exc)))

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
                elif event[0] == "done":
                    _, output, scored, errors = event
                    self.run_button.configure(state="normal")
                    self.dart_button.configure(state="normal")
                    self.status.set(f"완료: 점수 계산 {scored:,}개, 조회 오류 {errors:,}개")
                    messagebox.showinfo(
                        "분석 완료",
                        f"점수 계산 {scored:,}개, 조회 오류 {errors:,}개\nExcel 저장 위치:\n{output}",
                    )
                elif event[0] == "error":
                    self.run_button.configure(state="normal")
                    self.dart_button.configure(state="normal")
                    self.status.set("처리 중 오류가 발생했습니다.")
                    messagebox.showerror("분석 오류", event[1])
                elif event[0] == "dart_status":
                    self.status.set(event[1])
                elif event[0] == "dart_progress":
                    _, current, total, group = event
                    self.bar.configure(maximum=max(total, 1), value=current)
                    self.status.set(f"OpenDART {current:,}/{total:,} 종목 — {group}")
                elif event[0] == "dart_done":
                    _, output, candidates, per_count, error_count = event
                    self.dart_button.configure(state="normal")
                    self.run_button.configure(state="normal")
                    self.status.set(
                        f"OpenDART 조회 완료: 후보 {candidates:,}개, PER 산출 {per_count:,}개, 오류 {error_count:,}개"
                    )
                    messagebox.showinfo(
                        "OpenDART 조회 완료",
                        f"필터 통과 종목 {candidates:,}개를 조회했습니다.\n"
                        f"PER 산출 {per_count:,}개, 조회 오류 {error_count:,}건\n"
                        f"기존 분석 결과 파일은 변경하지 않았습니다.\n{output}",
                    )
                elif event[0] == "dart_error":
                    self.dart_button.configure(state="normal")
                    self.run_button.configure(state="normal")
                    self.status.set("OpenDART 조회 중 오류가 발생했습니다.")
                    messagebox.showerror("OpenDART 조회 오류", event[1])
        except queue.Empty:
            pass
        self.root.after(100, self.poll)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
