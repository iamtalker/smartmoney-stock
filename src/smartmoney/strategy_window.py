"""전략 관리 창(2026-10-04): 전략 만들기·복사·이름 바꾸기·삭제·편집·식 검사·시험 실행. 엔진은 strategy.py."""
from __future__ import annotations

import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

import pandas as pd

from smartmoney import strategy as S

EXAMPLES = """\
예시 (거르기 칸에 그대로 써 보세요)
  고정통과 and not 해외법인 and PER > 0                       ← and·or·not 으로 조건을 묶음
  (PER < 8 and ROE > 12) or (PBR < 0.7 and 부채비율 < 80)      ← 괄호로 묶어 or
  not (업종2 in ("41", "42")) and 시총 >= 3000                 ← 건설업 제외, 시총 3천억 이상
  RSI(14) < 35 and 이평(20) > 이평(60)                          ← 기술적 분석 조건
  정배열(5, 20, 60) and 신고가비율(250) > -20                   ← 이평선 정배열이면서 1년 고점 근처
  연비율(ROE연, 10, 10) >= 0.8                                 ← 10년 중 ROE 10% 이상인 해가 80% 이상
  순위(PER) <= 50                                              ← PER 낮은 쪽 50위 안(그 시점 후보들 사이에서)
순서 칸 예시:   낮은순 | 순위(PER) + 높은순위(ROE)       높은순 | 저평가여유
매도 칸 예시:   1차 매도가 | 50 | 큰값(주당가치((1 + 0.03) / (0.10 - 0.03)), 목표주가)
정의 칸 예시:   싼회사 = PER < 8 and PBR < 1      (다른 칸에서 '싼회사'라고만 쓰면 됨)
"""


class StrategyManager:
    def __init__(self, root: tk.Tk, on_choose=None, latest_valuation=None) -> None:
        """on_choose(이름): '이 전략 쓰기'를 누르면 부름. latest_valuation(): (가치평가 표, 기준일) — 시험 실행용."""
        self.root, self.on_choose, self.latest_valuation = root, on_choose, latest_valuation
        self.window = tk.Toplevel(root)
        self.window.title("전략 관리")
        self.window.geometry("1000x720")
        self.window.minsize(900, 640)
        self.current: str | None = None
        self._build()
        self.refresh()

    # ── 화면 ──
    def _build(self) -> None:
        bar = ttk.Frame(self.window, padding=(10, 6))
        bar.pack(side="bottom", fill="x")
        ttk.Button(bar, text="저장", command=self.save, width=10).pack(side="left")
        ttk.Button(bar, text="식 검사", command=self.check, width=10).pack(side="left", padx=4)
        ttk.Button(bar, text="시험 실행(최근 추천 자료)", command=self.try_run, width=24).pack(side="left", padx=4)
        ttk.Button(bar, text="쓸 수 있는 이름·함수·예시", command=self.show_help, width=24).pack(side="left", padx=4)
        self.note = tk.StringVar()
        ttk.Label(bar, textvariable=self.note, foreground="gray").pack(side="left", padx=8)

        left = ttk.Frame(self.window, padding=10)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="전략 목록", font=("맑은 고딕", 11, "bold")).pack(anchor="w")
        self.listbox = tk.Listbox(left, width=24, height=26, exportselection=False)
        self.listbox.pack(fill="y", expand=True, pady=6)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self.select())
        for text, command in (("새 전략", self.new), ("복사해서 새로", self.copy), ("이름 바꾸기", self.rename),
                              ("삭제", self.delete), ("이 전략 쓰기", self.choose)):
            ttk.Button(left, text=text, command=command, width=20).pack(pady=2)
        ttk.Label(left, text="삭제한 전략은 전략/삭제된 전략 폴더로\n옮겨져 되살릴 수 있습니다.", foreground="gray", justify="left").pack(pady=(8, 0))

        right = ttk.Frame(self.window, padding=(0, 10, 10, 10))
        right.pack(side="left", fill="both", expand=True)
        self.title_var = tk.StringVar(value="전략을 고르세요")
        ttk.Label(right, textvariable=self.title_var, font=("맑은 고딕", 12, "bold")).pack(anchor="w")
        canvas = tk.Canvas(right, highlightthickness=0)
        scroll = ttk.Scrollbar(right, orient="vertical", command=canvas.yview)
        form = ttk.Frame(canvas)
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=form, anchor="nw", width=720)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True, pady=(6, 0))
        self.fields: dict[str, tk.Text] = {}

        def box(label: str, key: str, height: int, hint: str = "") -> None:
            ttk.Label(form, text=label, font=("맑은 고딕", 9, "bold")).pack(anchor="w", pady=(8, 0))
            if hint:
                ttk.Label(form, text=hint, foreground="gray", wraplength=700, justify="left").pack(anchor="w")
            widget = tk.Text(form, height=height, width=92, wrap="word", font=("맑은 고딕", 10))
            widget.pack(anchor="w", fill="x")
            self.fields[key] = widget

        box("설명", "설명", 3)
        box("정의 (자주 쓰는 조건에 이름 붙이기)", "정의", 4, "한 줄에 하나: 이름 = 식  — 다른 칸에서 그 이름만 쓰면 됩니다.")
        box("거르기 (이 식이 참인 종목만 남음)", "거르기", 5, "and · or · not · 괄호 · 비교(< <= > >= == !=) · in · 함수. 값이 없는 종목은 비교가 거짓입니다.")
        box("뒤로 보내기 (선택)", "뒤로", 2, "이 식이 참인 종목은 순서에서 뒤로 갑니다. 필요 없으면 비워 두세요.")
        box("순서", "순서", 3, "한 줄에 하나: 낮은순 | 식  또는  높은순 | 식 — 위의 줄이 같으면 다음 줄로 정합니다.")
        row = ttk.Frame(form)
        row.pack(anchor="w", pady=(8, 0))
        ttk.Label(row, text="최대 개수", font=("맑은 고딕", 9, "bold")).pack(side="left")
        self.max_var = tk.StringVar(value="10")
        ttk.Entry(row, textvariable=self.max_var, width=6).pack(side="left", padx=6)
        box("매도선", "매도", 3, "한 줄에 하나: 이름 | 비중(%) | 가격 식 — 비중의 합은 100. 앞의 선은 식에서 매도1·매도2…로 부를 수 있습니다.")
        box("메모", "메모", 3)

    # ── 목록 ──
    def refresh(self, pick: str | None = None) -> None:
        names = S.list_strategies()
        self.listbox.delete(0, "end")
        for name in names:
            self.listbox.insert("end", name)
        target = pick or self.current
        if target in names:
            self.listbox.selection_set(names.index(target))
            self.select()
        elif names:
            self.listbox.selection_set(0)
            self.select()

    def _selected(self) -> str | None:
        picked = self.listbox.curselection()
        return self.listbox.get(picked[0]) if picked else None

    def select(self) -> None:
        name = self._selected()
        if not name:
            return
        strategy = S.load(name)
        self.current = name
        self.title_var.set(name + ("  (기본 전략 — 이름 바꾸기·삭제 불가, 수정은 가능)" if name in S.PROTECTED else ""))
        values = {"설명": strategy.설명, "정의": S.defs_to_text(strategy.정의), "거르기": strategy.거르기, "뒤로": strategy.뒤로,
                  "순서": S.order_to_text(strategy.순서), "매도": S.sells_to_text(strategy.매도), "메모": strategy.메모}
        for key, widget in self.fields.items():
            widget.delete("1.0", "end")
            widget.insert("1.0", values[key])
        self.max_var.set(str(strategy.최대))
        self.note.set("")

    # ── 편집 내용 읽기 ──
    def read(self) -> S.Strategy:
        if not self.current:
            raise S.StrategyError("전략을 먼저 고르세요.")
        text = {key: widget.get("1.0", "end").strip() for key, widget in self.fields.items()}
        try:
            count = int(self.max_var.get())
            if count < 1:
                raise ValueError
        except ValueError:
            raise S.StrategyError("최대 개수는 1 이상의 정수여야 합니다.") from None
        return S.Strategy(
            이름=self.current, 설명=text["설명"], 정의=S.defs_from_text(text["정의"]), 거르기=text["거르기"] or "참",
            뒤로=text["뒤로"], 순서=S.order_from_text(text["순서"]), 최대=count, 매도=S.sells_from_text(text["매도"]), 메모=text["메모"])

    def check(self) -> bool:
        try:
            problems = S.check(self.read())
        except S.StrategyError as exc:
            problems = [str(exc)]
        if problems:
            messagebox.showerror("식 검사", "\n".join(problems), parent=self.window)
            return False
        self.note.set("식에 문제 없음")
        return True

    def save(self) -> None:
        try:
            S.save(self.read())
        except S.StrategyError as exc:
            messagebox.showerror("저장", str(exc), parent=self.window)
            return
        self.note.set(f"저장됨 {datetime.now():%H:%M:%S}")

    # ── 만들기·복사·이름·삭제 ──
    def _ask_name(self, title: str, initial: str = "") -> str | None:
        name = simpledialog.askstring(title, "전략 이름:", initialvalue=initial, parent=self.window)
        return name.strip() if name and name.strip() else None

    def new(self) -> None:
        name = self._ask_name("새 전략")
        if not name:
            return
        try:
            S.create(name)
            S.save(S.Strategy(이름=name, 설명="", 거르기="시총 >= 1000 and PER > 0", 순서=[{"값": "순위(PER)", "방향": "낮은순"}], 최대=10), overwrite=True)
        except S.StrategyError as exc:
            messagebox.showerror("새 전략", str(exc), parent=self.window)
            return
        self.refresh(name)

    def copy(self) -> None:
        base = self._selected()
        if not base:
            return
        name = self._ask_name("복사해서 새 전략", f"{base} 복사")
        if not name:
            return
        try:
            S.create(name, base=base)
        except S.StrategyError as exc:
            messagebox.showerror("복사", str(exc), parent=self.window)
            return
        self.refresh(name)

    def rename(self) -> None:
        old = self._selected()
        if not old:
            return
        name = self._ask_name("이름 바꾸기", old)
        if not name or name == old:
            return
        try:
            S.rename(old, name)
        except S.StrategyError as exc:
            messagebox.showerror("이름 바꾸기", str(exc), parent=self.window)
            return
        self.current = name
        self.refresh(name)

    def delete(self) -> None:
        name = self._selected()
        if not name:
            return
        if not messagebox.askyesno("삭제", f"'{name}' 전략을 삭제할까요?\n(전략/삭제된 전략 폴더로 옮겨지며 되살릴 수 있습니다)", parent=self.window):
            return
        try:
            S.delete(name)
        except S.StrategyError as exc:
            messagebox.showerror("삭제", str(exc), parent=self.window)
            return
        self.current = None
        self.refresh()

    def choose(self) -> None:
        name = self._selected()
        if not name:
            return
        if self.on_choose:
            self.on_choose(name)
        self.note.set(f"'{name}' 을(를) 커스텀 전략으로 골랐습니다 — 메인 창에서 [추천]")

    # ── 도움말·시험 실행 ──
    def show_help(self) -> None:
        window = tk.Toplevel(self.window)
        window.title("쓸 수 있는 이름·함수·예시")
        window.geometry("900x620")
        text = tk.Text(window, wrap="word", font=("맑은 고딕", 10))
        text.pack(fill="both", expand=True)
        text.insert("1.0", S.FIELD_HELP + "\n\n" + EXAMPLES)
        text.configure(state="disabled")

    def try_run(self) -> None:
        if self.latest_valuation is None:
            messagebox.showinfo("시험 실행", "최근 추천 자료를 찾지 못했습니다. 메인 창에서 [추천]을 한 번 돌려 주세요.", parent=self.window)
            return
        try:
            strategy = self.read()
            problems = S.check(strategy)
        except S.StrategyError as exc:
            problems = [str(exc)]
        if problems:
            messagebox.showerror("시험 실행", "\n".join(problems), parent=self.window)
            return
        self.note.set("시험 실행 중... (처음엔 몇 분 걸릴 수 있음)")

        def work() -> None:
            try:
                valuation, day = self.latest_valuation()
                ctx = S.make_context(valuation, day)
                result = S.run(strategy, ctx)
                self.window.after(0, lambda: self._show_result(strategy, result, day))
            except Exception as exc:
                self.window.after(0, lambda: (self.note.set(""), messagebox.showerror("시험 실행", f"{type(exc).__name__}: {exc}", parent=self.window)))
        threading.Thread(target=work, daemon=True).start()

    def _show_result(self, strategy: S.Strategy, result: pd.DataFrame, day) -> None:
        self.note.set(f"시험 실행 끝 — 후보 {len(result)}개")
        show_picks_window(self.window, strategy, result, f"{day:%Y-%m-%d}")


def show_picks_window(parent, strategy: S.Strategy, result: pd.DataFrame, day_text: str) -> None:
    window = tk.Toplevel(parent)
    window.title(f"{strategy.이름} — {day_text} 기준 추천")
    window.geometry("960x420")
    shown = result.head(strategy.최대) if len(result) else result
    ttk.Label(window, padding=8, text=f"{strategy.이름} · {day_text} 기준 · 후보 {len(result)}개 중 위 {len(shown)}개가 추천").pack(anchor="w")
    if result.empty:
        ttk.Label(window, padding=8, text="조건을 만족하는 종목이 없습니다 — 사지 않고 기다립니다.").pack(anchor="w")
        return
    sells = [f"매도{i}" for i in range(1, len(strategy.매도) + 1)]
    columns = ["순위", "종목명", "현재가", "목표주가", *sells, "PER", "ROE"]
    tree = ttk.Treeview(window, columns=columns, show="headings", height=14)
    heads = {f"매도{i}": m.get("이름", f"매도{i}") for i, m in enumerate(strategy.매도, 1)}
    heads["목표주가"] = "사는 선"
    for column in columns:
        tree.heading(column, text=heads.get(column, column))
        tree.column(column, width=60 if column == "순위" else 110, anchor="e" if column not in ("종목명",) else "w")
    for _, row in shown.iterrows():
        def fmt(value, digits=0):
            return "-" if pd.isna(value) else f"{value:,.{digits}f}"
        tree.insert("", "end", values=[int(row["순위"]), row["종목명"], fmt(row["현재가"]), fmt(row["목표주가"]),
                                      *[fmt(row.get(s)) for s in sells], fmt(row["PER"], 1), fmt(row["ROE"], 1)])
    tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))
