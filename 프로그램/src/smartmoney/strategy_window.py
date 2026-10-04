"""전략 관리 창(2026-10-04) — 영웅문 조건검색(0150)처럼: 왼쪽에서 조건을 골라 값을 정하고 [추가]하면 A·B·C…로 붙고,
가운데 '검색조건 설정' 목록에서 and/or(더블클릭으로 전환)·NOT·괄호 ( ) { }를 정한다. 철자를 쓸 필요가 없다.
엔진은 strategy.py, 조건 목록·식 만들기는 strategy_catalog.py. 식을 직접 쓰고 싶으면 '식 직접 쓰기' 탭."""
from __future__ import annotations

import copy
import queue
import threading
from pathlib import Path
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, simpledialog, ttk

import pandas as pd

from smartmoney import strategy as S
from smartmoney import strategy_catalog as C

EXAMPLES = """\
식을 직접 쓸 때의 예 (식 직접 쓰기 탭, 또는 조건 목록의 '직접 쓰기 → 식 직접 입력')
  (PER < 8 and ROE > 12) or (PBR < 0.7 and 부채비율 < 80)      ← and·or·not 대신 & | ! 도 쓸 수 있음: (PER < 8 & ROE > 12) | !주의
  not (업종2 in ("41", "42")) and 시총 >= 3000
  RSI(14) < 35 and 이평(20) > 이평(60)
  연비율(ROE연, 10, 10) >= 0.8
  순위(PER) <= 50
순서 칸:   낮은순 | 순위(PER) + 높은순위(ROE)       높은순 | 저평가여유
매도 칸:   1차 매도가 | 50 | 큰값(주당가치((1 + 0.03) / (0.10 - 0.03)), 목표주가)
정의 칸:   싼회사 = PER < 8 and PBR < 1      (다른 칸에서 '싼회사'라고만 쓰면 됨)
"""


class StrategyManager:
    def __init__(self, root: tk.Tk, on_change=None, latest_valuation=None) -> None:
        """on_change(새로 활성화한 전략 이름 또는 None): 활성화된 전략이 바뀌거나 지워지면 부름(메인 창 드롭다운 갱신). latest_valuation(): (가치평가 표, 기준일) — 시험 실행용."""
        self.root, self.on_change, self.latest_valuation = root, on_change, latest_valuation
        self.window = tk.Toplevel(root)
        self.window.title("전략 관리 — 조건 검색")
        self.window.geometry("1300x780")
        self.window.minsize(1250, 720)
        self.current: str | None = None
        self.conditions: list[dict] = []
        self.text_mode = False
        self._editing: int | None = None
        self._param_vars: dict[str, tk.StringVar] = {}
        self._kind_keys: list[str] = []
        self._calls: queue.Queue = queue.Queue()  # 일꾼 스레드가 창에 할 일을 맡기는 줄(창 쪽에서만 실행 — tkinter는 스레드에서 직접 못 만짐)
        self._build()
        self.refresh()
        self._poll()

    def _poll(self) -> None:
        try:
            while True:
                self._calls.get_nowait()()
        except queue.Empty:
            pass
        if self.window.winfo_exists():
            self.window.after(150, self._poll)

    # ═════════════ 화면 ═════════════
    def _build(self) -> None:
        bar = ttk.Frame(self.window, padding=(10, 6))
        bar.pack(side="bottom", fill="x")
        for text, command, width in (("내 조건식 저장", self.save, 14), ("다른 이름으로 저장", self.save_as, 18), ("검색(시험 실행)", self.try_run, 16),
                                     ("식 검사", self.check, 9), ("도움말", self.show_help, 8)):
            ttk.Button(bar, text=text, command=command, width=width).pack(side="left", padx=2)
        self.note = tk.StringVar()
        ttk.Label(bar, textvariable=self.note, foreground="gray").pack(side="left", padx=10)

        left = ttk.Frame(self.window, padding=10)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="저장된 전략목록", font=("맑은 고딕", 11, "bold")).pack(anchor="w")
        crud = ttk.Frame(left)
        crud.pack(fill="x", pady=(4, 0))
        for column, (text, command) in enumerate((("새 전략", self.new), ("복사", self.copy), ("이름", self.rename), ("삭제", self.delete))):
            ttk.Button(crud, text=text, command=command, width=6).grid(row=0, column=column, padx=1)
        ttk.Button(left, text="기본 전략 되살리기", command=self.restore_defaults).pack(fill="x", pady=(4, 0))
        self.listbox = tk.Listbox(left, width=26, height=10, exportselection=False, selectmode="extended")
        self.listbox.pack(fill="both", expand=True, pady=6)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self.select())
        switch = ttk.Frame(left)
        switch.pack(fill="x", pady=(0, 6))
        ttk.Button(switch, text="▼ 액티브", command=self.load_active, width=11).pack(side="left", padx=2)
        ttk.Button(switch, text="▲ 디액티브", command=self.unload_active, width=11).pack(side="left", padx=2)
        ttk.Label(left, text="활성화된 전략목록", font=("맑은 고딕", 11, "bold")).pack(anchor="w")
        self.active_list = tk.Listbox(left, width=26, height=10, exportselection=False, selectmode="extended")
        self.active_list.pack(fill="both", expand=True, pady=6)
        ttk.Label(left, text="활성화 = 메인 창 드롭다운에 올라가\n[추천]·[검증]에 쓰이는 전략(개수 제한\n없음, v9는 항상). 삭제한 전략은 전략/\n삭제된 전략 폴더로 옮겨져 되살릴 수 있습니다.",
                  foreground="gray", justify="left").pack(pady=(4, 0), anchor="w")

        main = ttk.Frame(self.window, padding=(0, 10, 10, 0))
        main.pack(side="left", fill="both", expand=True)
        self.title_var = tk.StringVar(value="전략을 고르세요")
        ttk.Label(main, textvariable=self.title_var, font=("맑은 고딕", 12, "bold")).pack(anchor="w")
        self.tabs = ttk.Notebook(main)
        self.tabs.pack(fill="both", expand=True, pady=(6, 0))
        self._tab_conditions()
        self._tab_order_sell()
        self._tab_text()

    # ── 탭 1: 조건 선택(영웅문 방식) ──
    def _tab_conditions(self) -> None:
        tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(tab, text="조건 선택")
        self.cond_tab = tab
        pick = ttk.LabelFrame(tab, text="① 조건 고르기", padding=8)
        pick.pack(side="left", fill="y")
        self.category = tk.StringVar(value=C.CATEGORIES[0])
        box = ttk.Combobox(pick, textvariable=self.category, values=C.CATEGORIES, state="readonly", width=22)
        box.pack(anchor="w")
        box.bind("<<ComboboxSelected>>", lambda _e: self._fill_kinds())
        self.kind_list = tk.Listbox(pick, width=44, height=15, exportselection=False)
        self.kind_list.pack(pady=6)
        self.kind_list.bind("<<ListboxSelect>>", lambda _e: self._kind_chosen())
        self.param_frame = ttk.LabelFrame(pick, text="값 정하기", padding=6)
        self.param_frame.pack(fill="x")
        buttons = ttk.Frame(pick)
        buttons.pack(fill="x", pady=(8, 0))
        self.add_button = ttk.Button(buttons, text="추가 →", command=self.add_condition, width=12)
        self.add_button.pack(side="left")
        self.apply_button = ttk.Button(buttons, text="수정 적용", command=self.apply_condition, width=12, state="disabled")
        self.apply_button.pack(side="left", padx=6)
        self.explain = tk.StringVar()
        ttk.Label(pick, textvariable=self.explain, wraplength=350, foreground="gray", justify="left").pack(anchor="w", pady=(6, 0))

        setting = ttk.LabelFrame(tab, text="② 검색조건 설정", padding=8)
        setting.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.tree = ttk.Treeview(setting, columns=("sym", "text"), show="headings", height=11, selectmode="extended")
        self.tree.heading("sym", text="기호")
        self.tree.heading("text", text="조건")
        self.tree.column("sym", width=60, anchor="center", stretch=False)
        self.tree.column("text", width=560, anchor="w", stretch=True)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._row_chosen())
        row = ttk.Frame(setting)
        row.pack(fill="x", pady=(6, 0))
        for text, command in (("조건 삭제", self.remove), ("( ) 로 묶기", lambda: self.group("(")), ("{ } 로 묶기", lambda: self.group("{"))):
            ttk.Button(row, text=text, command=command).pack(side="left", padx=2)
        ttk.Label(row, text="묶을 조건들을 위에서 아래로 이어서 고른 뒤 누르세요(중첩 가능)", foreground="gray").pack(side="left", padx=8)
        head = ttk.Frame(setting)
        head.pack(fill="x", pady=(10, 0))
        ttk.Label(head, text="검색식 — 눌러서 바꾸세요", font=("맑은 고딕", 9, "bold")).pack(side="left")
        self.symbols = tk.BooleanVar(value=self._load_notation())
        ttk.Checkbutton(head, text="and·or 를 & | 기호로 보기 (not은 항상 !)", variable=self.symbols, command=self._notation_changed).pack(side="left", padx=14)
        self.search_text = tk.Text(setting, height=3, wrap="word", font=("Consolas", 14), state="disabled", cursor="arrow", background="#fbfbfb", relief="solid", borderwidth=1)
        self.search_text.pack(fill="x", pady=(2, 0))
        typed = ttk.Frame(setting)
        typed.pack(fill="x", pady=(6, 0))
        ttk.Label(typed, text="직접 입력").pack(side="left")
        self.typed_var = tk.StringVar()
        entry = ttk.Entry(typed, textvariable=self.typed_var, font=("Consolas", 12))
        entry.pack(side="left", fill="x", expand=True, padx=6)
        entry.bind("<Return>", lambda _e: self.apply_typed())
        ttk.Button(typed, text="적용", command=self.apply_typed, width=7).pack(side="left")
        for name, options in (("op", {"foreground": "#0b5cad", "underline": True}), ("sym", {"foreground": "#222222", "font": ("Consolas", 14, "bold")}),
                              ("not", {"foreground": "#c0392b", "underline": True}), ("br", {"foreground": "#7a7a7a", "font": ("Consolas", 14, "bold")}),
                              ("err", {"foreground": "#c0392b"})):
            self.search_text.tag_configure(name, **options)
        ttk.Label(setting, text="• and / or (기호로 보면 & / |)를 누르면 서로 바뀝니다.   • 조건 기호(A, B…)를 누르면 !(not)이 붙었다 빠집니다(빨간 !를 눌러도 빠짐).\n"
                                "• 괄호를 누르면 그 괄호와 짝이 함께 사라집니다. 괄호를 새로 만들려면 위에서 조건을 골라 [로 묶기].\n"
                                "• '직접 입력'에 검색식을 쳐도 됩니다: A & !B | (C & D) 또는 A and not B ... → Enter(또는 [적용]).",
                  foreground="gray", wraplength=640, justify="left").pack(anchor="w", pady=(6, 0))
        self._fill_kinds()

    # ── 탭 2: 순서·뒤로·매도 ──
    def _tab_order_sell(self) -> None:
        tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(tab, text="순서·매도")
        self.order_tab = tab
        order = ttk.LabelFrame(tab, text="추천 순서 (위가 먼저, 같으면 다음 줄)", padding=8)
        order.pack(fill="x")
        self.order_box = tk.Listbox(order, height=5, exportselection=False)
        self.order_box.pack(side="left", fill="x", expand=True)
        side = ttk.Frame(order)
        side.pack(side="left", padx=8)
        self.order_choice = tk.StringVar(value=next(iter(C.ORDER_PRESETS)))
        ttk.Combobox(side, textvariable=self.order_choice, values=list(C.ORDER_PRESETS), state="readonly", width=60).grid(row=0, column=0, columnspan=4)
        for column, (text, command) in enumerate((("추가", self.order_add), ("삭제", self.order_remove), ("위로", lambda: self.order_move(-1)), ("아래로", lambda: self.order_move(1)))):
            ttk.Button(side, text=text, command=command, width=8).grid(row=1, column=column, pady=4)
        self.behind = tk.StringVar()
        ttk.Label(tab, text="뒤로 보내기 (선택)").pack(anchor="w", pady=(12, 0))
        ttk.Combobox(tab, textvariable=self.behind, values=["(없음)"] + [k for k in C.BEHIND_PRESETS if k], state="readonly", width=100).pack(anchor="w")
        row = ttk.Frame(tab)
        row.pack(anchor="w", pady=(12, 0))
        ttk.Label(row, text="최대 추천 개수").pack(side="left")
        self.max_var = tk.StringVar(value="10")
        ttk.Entry(row, textvariable=self.max_var, width=6).pack(side="left", padx=6)
        sell = ttk.LabelFrame(tab, text="매도선", padding=8)
        sell.pack(fill="x", pady=(14, 0))
        self.sell_kind = tk.StringVar(value=C.SELL_KINDS[1])
        box = ttk.Combobox(sell, textvariable=self.sell_kind, values=list(C.SELL_KINDS), state="readonly", width=90)
        box.pack(anchor="w")
        box.bind("<<ComboboxSelected>>", lambda _e: self._sell_params())
        self.sell_frame = ttk.Frame(sell)
        self.sell_frame.pack(anchor="w", pady=(6, 0))
        self.sell_vars: dict[str, tk.StringVar] = {}
        ttk.Label(tab, text="매도선은 '파는 가격'입니다. 사는 선(목표주가)은 두 감정사 중 낮은 쪽 가격으로 자동 계산됩니다.", foreground="gray").pack(anchor="w", pady=(10, 0))
        exits = ttk.LabelFrame(tab, text="청산 규칙 (선택 — 가격선과 같이 쓰면 가장 먼저 걸리는 것으로 판다, 종가 기준)", padding=8)
        exits.pack(fill="x", pady=(14, 0))
        self.exit_vars: dict[str, tuple[tk.BooleanVar, tk.StringVar]] = {}
        for key, text, unit, default in (("보유일", "산 뒤", "거래일이 지나면 판다(N일 보유)", "20"), ("손절", "산 값보다", "% 내려가면 판다(손절)", "8"),
                                         ("추적손절", "산 뒤 최고 종가보다", "% 내려가면 판다(추적 손절)", "10")):
            row = ttk.Frame(exits)
            row.pack(anchor="w", pady=1)
            on, value = tk.BooleanVar(value=False), tk.StringVar(value=default)
            ttk.Checkbutton(row, text=text, variable=on, width=20).pack(side="left")
            ttk.Entry(row, textvariable=value, width=6).pack(side="left", padx=4)
            ttk.Label(row, text=unit).pack(side="left")
            self.exit_vars[key] = (on, value)
        ttk.Label(exits, text="차트(기술적 분석) 전략은 보통 이런 시간·손실 규칙으로 거래합니다. 매도선이 '팔지 않는다'여도 청산 규칙만으로 팔 수 있습니다.", foreground="gray").pack(anchor="w", pady=(4, 0))
        self.screen_order: list[str] = []

    # ── 탭 3: 설명·메모·식 직접 쓰기 ──
    def _tab_text(self) -> None:
        tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(tab, text="설명·식 직접 쓰기")
        self.fields: dict[str, tk.Text] = {}

        def box(label: str, key: str, height: int, hint: str = "") -> None:
            ttk.Label(tab, text=label, font=("맑은 고딕", 9, "bold")).pack(anchor="w", pady=(6, 0))
            if hint:
                ttk.Label(tab, text=hint, foreground="gray", wraplength=900, justify="left").pack(anchor="w")
            widget = tk.Text(tab, height=height, width=110, wrap="word", font=("맑은 고딕", 10))
            widget.pack(anchor="w", fill="x")
            self.fields[key] = widget

        box("설명", "설명", 3)
        box("메모", "메모", 2)
        self.text_check = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab, text="조건 선택 대신 아래 식을 직접 고쳐서 쓰기 (체크하면 조건 선택·순서·매도 화면은 무시됩니다)",
                        variable=self.text_check, command=self._text_mode_toggled).pack(anchor="w", pady=(10, 0))
        box("정의 (이름 = 식, 한 줄에 하나)", "정의", 3)
        box("거르기 (참인 종목만 남음)", "거르기", 3)
        box("뒤로 보내기", "뒤로", 2)
        box("순서 (낮은순 | 식  /  높은순 | 식)", "순서", 3)
        box("매도선 (이름 | 비중% | 가격 식)", "매도", 3)
        self._set_text_state(False)

    # ═════════════ 조건 고르기 ═════════════
    def _fill_kinds(self) -> None:
        self.kind_list.delete(0, "end")
        self._kind_keys = [k for k, spec in C.CONDITIONS.items() if spec[0] == self.category.get()]
        for key in self._kind_keys:
            self.kind_list.insert("end", C.describe(key, {}))
        if self._kind_keys:
            self.kind_list.selection_set(0)
            self._kind_chosen()

    def _chosen_kind(self) -> str | None:
        picked = self.kind_list.curselection()
        return self._kind_keys[picked[0]] if picked else None

    def _kind_chosen(self) -> None:
        kind = self._chosen_kind()
        if not kind:
            return
        self._editing = None
        self.apply_button.configure(state="disabled")
        self._build_params(kind, C.defaults(kind))

    def _build_params(self, kind: str, values: dict) -> None:
        for child in self.param_frame.winfo_children():
            child.destroy()
        self._param_vars = {}
        params = C.CONDITIONS[kind][3]
        if not params:
            ttk.Label(self.param_frame, text="정할 값이 없습니다.", foreground="gray").pack(anchor="w")
        for key, label, default, pkind in params:
            row = ttk.Frame(self.param_frame)
            row.pack(fill="x", pady=1)
            ttk.Label(row, text=label, width=20).pack(side="left")
            var = tk.StringVar(value=str(values.get(key, default)))
            ttk.Entry(row, textvariable=var, width=34 if pkind in ("text", "text_raw", "nums", "codes") else 12).pack(side="left")
            self._param_vars[key] = var
        self.explain.set(C.describe(kind, values))

    def _read_params(self, kind: str) -> dict:
        values = {}
        for key, label, default, pkind in C.CONDITIONS[kind][3]:
            raw = self._param_vars[key].get().strip()
            if pkind in ("text", "text_raw", "nums", "codes"):
                values[key] = raw
            elif not raw:
                values[key] = default
            else:
                try:
                    number = float(raw)
                except ValueError:
                    raise ValueError(f"'{label}' 칸에는 숫자를 넣어 주세요.") from None
                values[key] = int(number) if number == int(number) else number
        C.check_values(kind, values)
        return values

    def add_condition(self) -> None:
        if self.text_mode:
            return messagebox.showinfo("조건 추가", "식 직접 쓰기 모드입니다. 조건 선택을 쓰려면 '설명·식 직접 쓰기' 탭의 체크를 끄세요.", parent=self.window)
        kind = self._chosen_kind()
        if not kind:
            return
        try:
            values = self._read_params(kind)
            symbol = C.next_symbol(self.conditions)
        except (ValueError, KeyError) as exc:
            return messagebox.showerror("조건 추가", str(exc), parent=self.window)
        self.conditions.append({"기호": symbol, "종류": kind, "값": values, "부정": False, "연결": "and", "열기": "", "닫기": ""})
        self._refresh_tree()
        self.note.set(f"{symbol} 조건을 추가했습니다.")

    def apply_condition(self) -> None:
        if self._editing is None:
            return
        kind = self.conditions[self._editing]["종류"]
        try:
            self.conditions[self._editing]["값"] = self._read_params(kind)
        except ValueError as exc:
            return messagebox.showerror("수정", str(exc), parent=self.window)
        self._refresh_tree()
        self.note.set("수정했습니다.")

    # ═════════════ 검색조건 목록 ═════════════
    def _refresh_tree(self) -> None:
        selected = self._selected_rows()
        self.tree.delete(*self.tree.get_children())
        for i, c in enumerate(self.conditions):
            self.tree.insert("", "end", iid=str(i), values=(c["기호"], C.describe(c["종류"], c.get("값", {}))))
        for i in selected:
            if i < len(self.conditions):
                self.tree.selection_add(str(i))
        self._render_search()

    def apply_typed(self) -> None:
        """'직접 입력'에 친 검색식(A & !B | (C & D) 처럼)을 조건 목록에 반영한다."""
        if self.text_mode:
            return messagebox.showinfo("검색식", "식 직접 쓰기 모드입니다. 조건 선택을 쓰려면 '설명·식 직접 쓰기' 탭의 체크를 끄세요.", parent=self.window)
        try:
            new, dropped = C.parse_search(self.typed_var.get(), self.conditions)
        except ValueError as exc:
            self.note.set("검색식을 고치세요")
            return messagebox.showerror("검색식", str(exc), parent=self.window)
        if dropped and not messagebox.askyesno(
                "검색식", f"식에 쓰지 않은 조건 {', '.join(dropped)}은(는) 목록에서 삭제됩니다. 계속할까요?", parent=self.window):
            return
        self.conditions = new
        self._refresh_tree()
        self.note.set("검색식을 반영했습니다.")

    def _render_search(self) -> None:
        """검색식을 눌러 바꿀 수 있는 글로(영웅문 하단 검색식)."""
        text = self.search_text
        try:
            self.typed_var.set(C.build_search(self.conditions, display=True, symbols=self.symbols.get()))
        except ValueError:
            pass
        text.configure(state="normal")
        text.delete("1.0", "end")
        for n, tag in enumerate(text.tag_names()):
            if tag.startswith("tok"):
                text.tag_delete(tag)
        try:
            C.build_search(self.conditions)
        except ValueError as exc:
            text.insert("end", f"검색식 오류: {exc}", "err")
            text.configure(state="disabled")
            return
        if not self.conditions:
            text.insert("end", "조건을 추가하면 여기에 검색식이 나타납니다.")
        previous = None
        for n, tok in enumerate(C.tokens(self.conditions, self.symbols.get())):
            kind, name = tok["kind"], f"tok{n}"
            style = {"op": "op", "sym": "sym", "not": "not"}.get(kind, "br")
            if n and kind != "close" and previous not in ("open", "not"):
                text.insert("end", " ")
            previous = kind
            text.insert("end", tok["text"], (style, name))
            if kind in ("op", "not", "open", "close", "sym"):
                text.tag_bind(name, "<Button-1>", lambda _e, t=tok: self._token_clicked(t))
                text.tag_bind(name, "<Enter>", lambda _e: text.configure(cursor="hand2"))
                text.tag_bind(name, "<Leave>", lambda _e: text.configure(cursor="arrow"))
        text.configure(state="disabled")

    NOTATION_FILE = Path("설정") / "전략표기.txt"

    def _load_notation(self) -> bool:
        try:
            return self.NOTATION_FILE.read_text(encoding="utf-8").strip() == "symbols"
        except OSError:
            return False

    def _notation_changed(self) -> None:
        try:
            self.NOTATION_FILE.parent.mkdir(parents=True, exist_ok=True)
            self.NOTATION_FILE.write_text("symbols" if self.symbols.get() else "words", encoding="utf-8")
        except OSError:
            pass
        self._render_search()

    def _token_clicked(self, tok: dict) -> None:
        kind = tok["kind"]
        if kind == "op":
            C.toggle_op(self.conditions, tok["row"])
        elif kind in ("sym", "not"):
            C.toggle_not(self.conditions, tok["row"])
        elif kind in ("open", "close"):
            C.remove_pair(self.conditions, tok)
        self.window.after_idle(self._refresh_tree)

    def _selected_rows(self) -> list[int]:
        return sorted(int(i) for i in self.tree.selection())

    def _row_chosen(self) -> None:
        rows = self._selected_rows()
        if len(rows) == 1:
            c = self.conditions[rows[0]]
            self._editing = rows[0]
            self.apply_button.configure(state="normal")
            self._build_params(c["종류"], c.get("값", {}))
        else:
            self._editing = None
            self.apply_button.configure(state="disabled")

    def group(self, kind: str) -> None:
        rows = self._selected_rows()
        if not rows:
            return messagebox.showinfo("묶기", "묶을 조건들을 먼저 고르세요(Ctrl·Shift로 여러 개).", parent=self.window)
        if rows != list(range(rows[0], rows[-1] + 1)):
            return messagebox.showinfo("묶기", "위에서 아래로 이어진 조건들만 묶을 수 있습니다.", parent=self.window)
        try:
            C.group_rows(self.conditions, rows[0], rows[-1], kind)
        except ValueError as exc:
            return messagebox.showerror("묶기", str(exc), parent=self.window)
        self._refresh_tree()

    def remove(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for i in reversed(rows):
            del self.conditions[i]
        try:  # 지운 뒤 괄호 짝이 깨지면 괄호를 모두 정리
            C.build_search(self.conditions)
        except ValueError:
            for c in self.conditions:
                c["열기"] = c["닫기"] = ""
        self._refresh_tree()

    # ═════════════ 순서·매도 ═════════════
    def order_add(self) -> None:
        name = self.order_choice.get()
        if name and name not in self.screen_order:
            self.screen_order.append(name)
            self._refresh_order()

    def order_remove(self) -> None:
        picked = self.order_box.curselection()
        if picked:
            del self.screen_order[picked[0]]
            self._refresh_order()

    def order_move(self, step: int) -> None:
        picked = self.order_box.curselection()
        if not picked:
            return
        i, j = picked[0], picked[0] + step
        if 0 <= j < len(self.screen_order):
            self.screen_order[i], self.screen_order[j] = self.screen_order[j], self.screen_order[i]
            self._refresh_order()
            self.order_box.selection_set(j)

    def _refresh_order(self) -> None:
        self.order_box.delete(0, "end")
        for n, name in enumerate(self.screen_order, 1):
            self.order_box.insert("end", f"{n}. {name}")

    def _sell_params(self, values: dict | None = None) -> None:
        for child in self.sell_frame.winfo_children():
            child.destroy()
        self.sell_vars = {}
        for key, label, default in C.SELL_PARAMS.get(self.sell_kind.get(), []):
            ttk.Label(self.sell_frame, text=label).pack(side="left")
            var = tk.StringVar(value=str((values or {}).get(key, default)))
            ttk.Entry(self.sell_frame, textvariable=var, width=7).pack(side="left", padx=(4, 12))
            self.sell_vars[key] = var

    # ═════════════ 식 직접 쓰기 ═════════════
    def _set_text_state(self, editable: bool) -> None:
        for key in ("정의", "거르기", "뒤로", "순서", "매도"):
            self.fields[key].configure(state="normal" if editable else "disabled", background="white" if editable else "#f0f0f0")

    def _text_mode_toggled(self) -> None:
        if self.text_check.get():
            try:
                self._compile_screen_into_fields()
            except (ValueError, KeyError) as exc:
                self.text_check.set(False)
                return messagebox.showerror("식 직접 쓰기", f"지금 조건을 식으로 만들지 못했습니다: {exc}", parent=self.window)
            self.text_mode = True
            self._set_text_state(True)
            self.note.set("식 직접 쓰기 모드 — 저장하면 조건 선택 내용은 식으로 바뀌어 저장됩니다.")
        else:
            self.text_mode = False
            self._set_text_state(False)
            self.note.set("조건 선택 모드")

    def _compile_screen_into_fields(self) -> None:
        defs, search = C.compile_conditions(self.conditions)
        screen = self._read_screen()
        compiled = C.compile_screen(screen)
        values = {"정의": S.defs_to_text(defs), "거르기": search, "뒤로": compiled["뒤로"],
                  "순서": S.order_to_text(compiled["순서"]), "매도": S.sells_to_text(compiled["매도"])}
        self._set_text_state(True)
        for key, text in values.items():
            self.fields[key].delete("1.0", "end")
            self.fields[key].insert("1.0", text)
        self._set_text_state(self.text_mode)

    # ═════════════ 목록·읽기·쓰기 ═════════════
    def refresh(self, pick: str | None = None) -> None:
        names = S.list_strategies()
        self.listbox.delete(0, "end")
        actives = S.active_list()
        for name in names:
            self.listbox.insert("end", ("★ " if name in actives or name == S.DEFAULT_NAME else "   ") + name)
        self.active_list.delete(0, "end")
        self.active_list.insert("end", f"{S.DEFAULT_NAME}  (기본, 항상)")
        for name in actives:
            self.active_list.insert("end", name)
        target = pick or self.current
        if target in names:
            self.listbox.selection_set(names.index(target))
            self.select()
        elif names:
            self.listbox.selection_set(0)
            self.select()

    def _selected(self) -> str | None:
        picked = self.listbox.curselection()
        return self.listbox.get(picked[0])[2:].strip() if picked else None

    def select(self) -> None:
        name = self._selected()
        if not name:
            return
        strategy = S.load(name)
        self.current = name
        self.title_var.set(name + ("  (기본 전략 — 이름 바꾸기·삭제 불가, 수정은 가능)" if name in S.PROTECTED else ""))
        self.conditions = copy.deepcopy(strategy.조건)
        self.text_mode = not strategy.조건
        self.text_check.set(self.text_mode)
        screen = strategy.화면 or {}
        self.screen_order = [n for n in screen.get("순서", []) if n in C.ORDER_PRESETS]
        self._refresh_order()
        self.behind.set(screen.get("뒤로") or "(없음)")
        self.sell_kind.set(screen.get("매도") or C.SELL_KINDS[1])
        self._sell_params(screen.get("매도값"))
        for key, (on, value) in self.exit_vars.items():
            saved = (screen.get("청산") or {}).get(key)
            on.set(bool(saved))
            if saved:
                value.set(str(saved))
        self.max_var.set(str(strategy.최대))
        self._refresh_tree()
        values = {"설명": strategy.설명, "메모": strategy.메모, "정의": S.defs_to_text(strategy.정의), "거르기": strategy.거르기, "뒤로": strategy.뒤로,
                  "순서": S.order_to_text(strategy.순서), "매도": S.sells_to_text(strategy.매도)}
        self._set_text_state(True)
        for key, widget in self.fields.items():
            widget.delete("1.0", "end")
            widget.insert("1.0", values[key])
        self._set_text_state(self.text_mode)
        self.note.set("조건 선택 화면으로 볼 수 없는 전략이라 '식 직접 쓰기' 모드로 열었습니다." if self.text_mode else "")
        if self.text_mode:
            self.tabs.select(2)
        else:
            self.tabs.select(0)

    def _read_screen(self) -> dict:
        behind = self.behind.get()
        values = {key: float(var.get()) for key, var in self.sell_vars.items() if var.get().strip()}
        exits = {}
        for key, (on, value) in self.exit_vars.items():
            if on.get():
                try:
                    exits[key] = float(value.get())
                except ValueError:
                    raise ValueError(f"청산 규칙 '{key}' 칸에는 숫자를 넣어 주세요.") from None
        return {"순서": list(self.screen_order), "뒤로": "" if behind in ("", "(없음)") else behind, "매도": self.sell_kind.get(), "매도값": values, "청산": exits}

    def read(self) -> S.Strategy:
        if not self.current:
            raise S.StrategyError("전략을 먼저 고르세요.")
        try:
            count = int(self.max_var.get())
            if count < 1:
                raise ValueError
        except ValueError:
            raise S.StrategyError("최대 추천 개수는 1 이상의 정수여야 합니다.") from None
        text = {key: widget.get("1.0", "end").strip() for key, widget in self.fields.items()}
        base = dict(이름=self.current, 설명=text["설명"], 메모=text["메모"], 최대=count)
        if self.text_mode:
            return S.Strategy(**base, 정의=S.defs_from_text(text["정의"]), 거르기=text["거르기"] or "참", 뒤로=text["뒤로"],
                              순서=S.order_from_text(text["순서"]), 매도=S.sells_from_text(text["매도"]),
                              청산=C._clean_exit(self._read_screen().get("청산")))
        try:
            C.build_search(self.conditions)
            strategy = S.Strategy(**base, 조건=copy.deepcopy(self.conditions), 화면=self._read_screen())
            if not self.conditions:
                raise S.StrategyError("조건을 하나 이상 추가하세요.")
            return S.finish(strategy)
        except ValueError as exc:
            raise S.StrategyError(str(exc)) from None

    def check(self) -> bool:
        try:
            problems = S.check(self.read())
        except S.StrategyError as exc:
            problems = [str(exc)]
        if problems:
            messagebox.showerror("식 검사", "\n".join(problems), parent=self.window)
            return False
        self.note.set("문제 없음")
        return True

    def save(self) -> None:
        try:
            S.save(self.read())
        except S.StrategyError as exc:
            return messagebox.showerror("저장", str(exc), parent=self.window)
        self.note.set(f"저장됨 {datetime.now():%H:%M:%S}")

    def save_as(self) -> None:
        if not self.current:
            return
        name = self._ask_name("다른 이름으로 저장", f"{self.current} 복사")
        if not name:
            return
        try:
            strategy = self.read()
            strategy.이름 = name
            S.save(strategy, overwrite=False)
        except S.StrategyError as exc:
            return messagebox.showerror("다른 이름으로 저장", str(exc), parent=self.window)
        self.refresh(name)
        self.note.set(f"'{name}'으로 저장했습니다.")

    def restore_defaults(self) -> None:
        """기본 전략(v9·v7·v5·v4·v3·D·A·차트 시험)을 저장된 목록에 다시 넣는다 — 지운 것만 추가, 이미 있는 전략은 그대로."""
        try:
            added, kept = S.restore_defaults()
        except S.StrategyError as exc:
            return messagebox.showerror("기본 전략", str(exc), parent=self.window)
        self.refresh(added[0] if added else self.current)
        if added:
            self.note.set(f"기본 전략 {len(added)}개를 다시 넣었습니다: {', '.join(added)} (이미 있는 {len(kept)}개는 그대로)")
        else:
            self.note.set("빠진 기본 전략이 없습니다(모두 저장돼 있음).")

    # ═════════════ 만들기·복사·이름·삭제 ═════════════
    def _ask_name(self, title: str, initial: str = "") -> str | None:
        name = simpledialog.askstring(title, "전략 이름:", initialvalue=initial, parent=self.window)
        return name.strip() if name and name.strip() else None

    def new(self) -> None:
        name = self._ask_name("새 전략")
        if not name:
            return
        try:
            conditions = [{"기호": "A", "종류": "시총이상", "값": {"x": 1000}, "부정": False, "연결": "and", "열기": "", "닫기": ""},
                          {"기호": "B", "종류": "PER양수", "값": {}, "부정": False, "연결": "and", "열기": "", "닫기": ""}]
            screen = {"순서": ["PER 낮은 순"], "뒤로": "", "매도": C.SELL_KINDS[1], "매도값": {}}  # 매도 기본 = v9와 같은 1차·2차 반반(오너어닝 기준 가격) — 순서·매도 탭에서 바꾸세요
            S.save(S.Strategy(이름=name, 조건=conditions, 화면=screen, 최대=10), overwrite=False)
        except S.StrategyError as exc:
            return messagebox.showerror("새 전략", str(exc), parent=self.window)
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
            return messagebox.showerror("복사", str(exc), parent=self.window)
        self.refresh(name)

    def rename(self) -> None:
        old = self._selected()
        if not old:
            return
        if old in S.PROTECTED:
            return messagebox.showinfo("이름 바꾸기", f"'{old}'은(는) 기본 전략이라 이름을 바꿀 수 없습니다(복사해서 쓰세요).", parent=self.window)
        name = self._ask_name("이름 바꾸기", old)
        if not name or name == old:
            return
        try:
            S.rename(old, name)
        except S.StrategyError as exc:
            return messagebox.showerror("이름 바꾸기", str(exc), parent=self.window)
        self.current = name
        self.refresh(name)
        if self.on_change:
            self.on_change()

    def delete(self) -> None:
        name = self._selected()
        if not name:
            return
        if name in S.PROTECTED:
            return messagebox.showinfo("삭제", f"'{name}'은(는) 기본 전략이라 지울 수 없습니다.", parent=self.window)
        if not messagebox.askyesno("삭제", f"'{name}' 전략을 삭제할까요?\n(전략/삭제된 전략 폴더로 옮겨지며 되살릴 수 있습니다)", parent=self.window):
            return
        try:
            S.delete(name)
        except S.StrategyError as exc:
            return messagebox.showerror("삭제", str(exc), parent=self.window)
        self.current = None
        self.refresh()
        if self.on_change:
            self.on_change()

    def load_active(self) -> None:
        """▼ 액티브: 저장된 전략목록에서 고른 전략(여러 개 가능)을 활성화한다 — 메인 창 드롭다운에 올라간다. 개수 제한 없음."""
        picked = self.listbox.curselection()
        names = [self.listbox.get(i)[2:].strip() for i in picked]
        if not names:
            return messagebox.showinfo("액티브", "저장된 전략목록에서 활성화할 전략을 먼저 고르세요(Ctrl·Shift로 여러 개).", parent=self.window)
        added, skipped = [], []
        for name in names:
            try:
                (added if S.activate(name) else skipped).append(name)
            except S.StrategyError:
                skipped.append(name)
        self.refresh(self.current)
        parts = []
        if added:
            parts.append(f"활성화: {', '.join(added)}")
        if skipped:
            parts.append(f"이미 활성화돼 있거나 기본 전략이라 건너뜀: {', '.join(skipped)}")
        self.note.set(" / ".join(parts) + (" — 메인 창 드롭다운에서 고르고 [추천]·[검증]." if added else ""))
        if self.on_change:
            self.on_change(added[-1] if added else None)

    def unload_active(self) -> None:
        """▲ 디액티브: 활성화된 전략목록에서 고른 전략(여러 개 가능)을 내린다 — 전략은 저장된 전략목록에 그대로 있다. 기본 v9는 내릴 수 없다."""
        picked = self.active_list.curselection()
        if not picked:
            return messagebox.showinfo("디액티브", "활성화된 전략목록에서 내릴 전략을 먼저 고르세요.", parent=self.window)
        removed, kept = [], []
        for i in picked:
            name = self.active_list.get(i).split("  (")[0].strip()
            try:
                S.deactivate(name)
                removed.append(name)
            except S.StrategyError:
                kept.append(name)
        self.refresh(self.current)
        parts = []
        if removed:
            parts.append(f"내림: {', '.join(removed)}(전략은 저장된 목록에 그대로)")
        if kept:
            parts.append(f"기본 전략이라 못 내림: {', '.join(kept)}")
        self.note.set(" / ".join(parts))
        if self.on_change:
            self.on_change(None)

    # ═════════════ 도움말·시험 실행 ═════════════
    def show_help(self) -> None:
        window = tk.Toplevel(self.window)
        window.title("도움말")
        window.geometry("900x560")
        text = tk.Text(window, wrap="word", font=("맑은 고딕", 10))
        text.pack(fill="both", expand=True)
        text.insert("1.0", "사용법 (영웅문 조건검색과 같은 방식)\n"
                           "1. 왼쪽 ① 에서 분류를 고르고 조건을 눌러 값을 정한 뒤 [추가 →]. 조건에 A, B, C… 기호가 붙습니다.\n"
                           "2. 추가한 조건들은 기본으로 모두 and로 연결됩니다.\n"
                           "3. 아래 '검색식'에서 and/or(또는 & | 기호)를 누르면 서로 바뀌고, 조건 기호(A)를 누르면 !(not)이 붙었다 빠집니다. 괄호는 조건을 이어서 고르고 [( ) 로 묶기]·[{ } 로 묶기](중첩 가능), 괄호를 누르면 짝과 함께 사라집니다.\n"
                           "4. '순서·매도' 탭에서 추천 순서, 뒤로 보내기, 최대 개수, 매도선을 고릅니다.\n"
                           "5. [검색(시험 실행)]으로 최근 추천 자료에 돌려 보고(결과표의 열 제목을 누르면 정렬), [내 조건식 저장].\n"
                           "6. 저장된 전략목록에서 전략(여러 개 가능)을 고르고 [▼ 액티브]를 누르면 아래 '활성화된 전략목록'(메인 창 드롭다운)에 올라가고, 거기서 [추천]·[검증]에 쓰입니다. [▲ 디액티브]는 내립니다(전략은 저장된 목록에 그대로). 활성화 개수 제한은 없습니다. [전체 성과 검증]은 보관된 전략들을 골라 한 표로 비교합니다.\n\n"
                           "식을 직접 쓰고 싶으면 '설명·식 직접 쓰기' 탭 — 쓸 수 있는 이름·함수는 아래와 전략/도움말.txt에 있습니다.\n\n"
                           + S.FIELD_HELP + "\n\n" + EXAMPLES)
        text.configure(state="disabled")

    def try_run(self) -> None:
        if self.latest_valuation is None:
            return messagebox.showinfo("검색", "최근 추천 자료를 찾지 못했습니다. 메인 창에서 [추천]을 한 번 돌려 주세요.", parent=self.window)
        try:
            strategy = self.read()
            problems = S.check(strategy)
        except S.StrategyError as exc:
            problems = [str(exc)]
        if problems:
            return messagebox.showerror("검색", "\n".join(problems), parent=self.window)
        self.note.set("검색 중... (처음엔 몇 분 걸릴 수 있음)")

        def work() -> None:
            try:
                loaded = self.latest_valuation()
                valuation, day = loaded[0], loaded[1]
                supply = loaded[2] if len(loaded) > 2 else None
                ctx = S.make_context(valuation, day, supply=supply)
                result = S.run(strategy, ctx)
                counts = S.condition_counts(strategy, ctx)
                self._calls.put(lambda: self._show_result(strategy, result, day, counts))
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                self._calls.put(lambda: (self.note.set(""), messagebox.showerror("검색", message, parent=self.window)))
        threading.Thread(target=work, daemon=True).start()

    def _show_result(self, strategy: S.Strategy, result: pd.DataFrame, day, counts=None) -> None:
        self.note.set(f"검색 끝 — 후보 {len(result)}개")
        show_picks_window(self.window, strategy, result, f"{day:%Y-%m-%d}", counts)


def show_picks_window(parent, strategy: S.Strategy, result: pd.DataFrame, day_text: str, counts=None) -> None:
    """추천 결과표 — 열 제목을 누르면 그 열로 정렬(영웅문 검색결과처럼)."""
    window = tk.Toplevel(parent)
    window.title(f"{strategy.이름} — {day_text} 기준 검색 결과")
    window.geometry("1000x440")
    shown = result.head(strategy.최대) if len(result) else result
    ttk.Label(window, padding=8, text=f"{strategy.이름} · {day_text} 기준 · 조건을 통과한 후보 {len(result)}개 중 위 {len(shown)}개가 추천 (열 제목을 누르면 정렬)").pack(anchor="w")
    if counts:
        line = "조건별 통과 종목 수(각 조건 혼자): " + " · ".join(f"{sym} {n:,}" if n >= 0 else f"{sym} ?" for sym, _desc, n in counts)
        tip = ""
        if len(result) < 3 and any(n == 0 for _s, _d, n in counts) is False and len(counts) > 1:
            tip = "  → 조건 하나하나는 통과하는데 합치면 거의 없다면, 서로 반대 방향인 조건이 섞여 있을 수 있습니다."
        ttk.Label(window, padding=(8, 0), text=line + tip, foreground="#555555", wraplength=1100, justify="left").pack(anchor="w")
    if result.empty:
        ttk.Label(window, padding=8, text="조건을 만족하는 종목이 없습니다 — 사지 않고 기다립니다.").pack(anchor="w")
        return
    sells = [f"매도{i}" for i in range(1, len(strategy.매도) + 1)]
    columns = ["순위", "종목명", "현재가", "목표주가", *sells, "PER", "PBR", "ROE", "시총"]
    heads = {f"매도{i}": m.get("이름", f"매도{i}") for i, m in enumerate(strategy.매도, 1)}
    heads["목표주가"] = "사는 선"
    heads["시총"] = "시총(억)"
    tree = ttk.Treeview(window, columns=columns, show="headings", height=14)
    data = shown.reset_index(drop=True)
    state = {"column": None, "descending": False}

    def fmt(value, digits=0):
        return "-" if pd.isna(value) else f"{value:,.{digits}f}"

    def render(frame: pd.DataFrame) -> None:
        tree.delete(*tree.get_children())
        for _, row in frame.iterrows():
            tree.insert("", "end", values=[int(row["순위"]), row["종목명"], fmt(row["현재가"]), fmt(row["목표주가"]),
                                          *[fmt(row.get(s)) for s in sells], fmt(row["PER"], 1), fmt(row["PBR"], 2), fmt(row["ROE"], 1), fmt(row["시총"])])

    def sort_by(column: str) -> None:
        descending = state["descending"] = (not state["descending"]) if state["column"] == column else False
        state["column"] = column
        try:
            render(data.sort_values(column, ascending=not descending, na_position="last"))
        except (KeyError, TypeError):
            render(data)

    for column in columns:
        tree.heading(column, text=heads.get(column, column), command=lambda c=column: sort_by(c))
        tree.column(column, width=60 if column == "순위" else 105, anchor="w" if column == "종목명" else "e")
    render(data)
    tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))


def show_compare_window(parent, wide: pd.DataFrame, note: str) -> None:
    """전체 성과 검증 결과표 — 열 제목을 누르면 정렬."""
    window = tk.Toplevel(parent)
    window.title("전체 성과 검증 — 드롭다운 전략 비교")
    window.geometry("1180x420")
    ttk.Label(window, padding=8, text=note, wraplength=1140, justify="left").pack(anchor="w")
    columns = list(wide.columns)
    tree = ttk.Treeview(window, columns=columns, show="headings", height=12)
    state = {"column": None, "descending": False}

    def render(frame: pd.DataFrame) -> None:
        tree.delete(*tree.get_children())
        for _, row in frame.iterrows():
            tree.insert("", "end", values=["-" if pd.isna(v) else (f"{v:,.1f}" if isinstance(v, float) else v) for v in row])

    def sort_by(column: str) -> None:
        descending = state["descending"] = (not state["descending"]) if state["column"] == column else True
        state["column"] = column
        market = wide[wide["전략"].astype(str).str.startswith("시장")]
        rest = wide[~wide["전략"].astype(str).str.startswith("시장")]
        try:
            rest = rest.sort_values(column, ascending=not descending, na_position="last")
        except TypeError:
            pass
        render(pd.concat([rest, market]))

    for column in columns:
        tree.heading(column, text=column, command=lambda c=column: sort_by(c))
        tree.column(column, width=190 if column == "전략" else 105, anchor="w" if column == "전략" else "e")
    render(wide)
    tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))


def ask_strategies(parent, names: list[str], title: str, text: str) -> list[str] | None:
    """보관된 전략들 중 고르는 창(체크박스, 처음엔 모두 선택). 시작을 누르면 고른 이름들, 취소하면 None."""
    window = tk.Toplevel(parent)
    window.title(title)
    window.geometry("560x520")
    window.transient(parent)
    window.grab_set()
    ttk.Label(window, padding=10, text=text, wraplength=520, justify="left").pack(anchor="w")
    holder = ttk.Frame(window, padding=(14, 0))
    holder.pack(fill="both", expand=True)
    variables = {}
    for name in names:
        variables[name] = tk.BooleanVar(value=True)
        ttk.Checkbutton(holder, text=name, variable=variables[name]).pack(anchor="w", pady=1)
    result: dict = {"names": None}

    def start() -> None:
        chosen = [n for n in names if variables[n].get()]
        if not chosen:
            return messagebox.showinfo(title, "전략을 하나 이상 고르세요.", parent=window)
        result["names"] = chosen
        window.destroy()

    row = ttk.Frame(window, padding=10)
    row.pack(fill="x")
    ttk.Button(row, text="모두 선택", command=lambda: [v.set(True) for v in variables.values()]).pack(side="left")
    ttk.Button(row, text="모두 해제", command=lambda: [v.set(False) for v in variables.values()]).pack(side="left", padx=4)
    ttk.Button(row, text="시작", command=start, width=10).pack(side="right")
    ttk.Button(row, text="취소", command=window.destroy, width=10).pack(side="right", padx=4)
    parent.wait_window(window)
    return result["names"]
