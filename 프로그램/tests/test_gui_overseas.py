"""실제 창을 만들어 [설정]의 추천 국가 체크와 [추천] 연결을 누른다. 키 저장·시세 조회는 가짜로 바꾼다."""
import os
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest import mock

import pandas as pd

from smartmoney import gui_excel, telegram_bot
from smartmoney import overseas_v9 as v9


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


class GuiOverseasTest(unittest.TestCase):
    def setUp(self):
        previous = os.getcwd()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        os.chdir(temp.name)  # 설정 파일은 상대 경로라 임시 폴더에 쓰인다
        self.addCleanup(os.chdir, previous)
        self.folder = Path(temp.name) / "추천"
        app = gui_excel.App
        patches = [
            mock.patch.object(gui_excel, "RECOMMEND_DIR", self.folder),
            mock.patch.object(app, "_data_status"),
            mock.patch.object(app, "auto_collect_enabled", return_value=False),
            mock.patch.object(app, "set_auto_collect"),
            mock.patch.object(telegram_bot, "is_enabled", return_value=False),
            mock.patch.object(telegram_bot, "set_enabled"),
            mock.patch.object(telegram_bot, "load_token", return_value=""),
            mock.patch.object(gui_excel, "load_api_key", return_value=""),
            mock.patch.object(gui_excel, "save_api_key"),
            *(mock.patch.object(module, "load_keys", return_value=("", ""))
              for module in (gui_excel.kis, gui_excel.nh, gui_excel.kiwoom)),
            *(mock.patch.object(module, "save_keys") for module in (gui_excel.kis, gui_excel.nh, gui_excel.kiwoom)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"화면 없음: {exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.app = app(self.root)

    def settings(self):
        self.app.open_settings()
        window = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)][-1]
        boxes = {w.cget("text"): w for w in widgets(window) if isinstance(w, ttk.Checkbutton)}
        save = next(w for w in widgets(window) if isinstance(w, ttk.Button) and w.cget("text") == "저장")
        return window, boxes, save

    def test_only_korea_is_checked_by_default(self):
        self.assertEqual(v9.load_countries(), ["kr"])
        window, boxes, _ = self.settings()
        self.assertEqual([name for name in ("한국", "미국") if boxes[name].instate(["selected"])], ["한국"])
        window.destroy()

    def test_country_boxes_are_saved_and_restored(self):
        window, boxes, save = self.settings()
        self.assertTrue(boxes["일본(준비 중)"].instate(["disabled"]))
        self.assertTrue(boxes["중국(준비 중)"].instate(["disabled"]))
        self.assertTrue(boxes["한국"].instate(["selected"]))
        boxes["미국"].invoke()
        save.invoke()
        self.assertEqual(v9.load_countries(), ["kr", "us"])
        window, boxes, save = self.settings()
        self.assertTrue(boxes["미국"].instate(["selected"]))
        window.destroy()

    def test_recommend_button_with_us_only_writes_combined_list(self):
        v9.save_countries(["us"])
        row = {"국가": "미국", "종목명": "시험회사", "종목코드": "TEST", "시장": "NYS", "PER(배)": 10.0,
               "ROE(%)": 15.0, "영업이익 변동계수": 0.2, "외부 영향 업종": "", "환율": 1400.0,
               "현재종가(원)": 14000.0, "목표주가(원)": 21000.0, "1차 매도가(원)": 28000.0,
               "2차 매도가(원)": 35000.0}
        with mock.patch.object(v9, "us_candidates", return_value=(pd.DataFrame([row]), [])), \
                mock.patch.object(gui_excel.messagebox, "showinfo") as shown, \
                mock.patch.object(gui_excel.messagebox, "showerror") as failed, \
                mock.patch.object(gui_excel, "_open") as opened:
            self.app.recommend_button.invoke()
            until = time.monotonic() + 30
            while not opened.called and not failed.called and time.monotonic() < until:
                self.root.update()
                time.sleep(0.05)
        failed.assert_not_called()
        path = opened.call_args[0][0]
        self.assertEqual(path.parent, self.folder)
        self.assertEqual(pd.read_excel(path, v9.SHEET)["종목명"].tolist(), ["시험회사"])
        self.assertIn("[미국] 시험회사", shown.call_args[0][1])
        self.assertFalse(self.app.recommend_button.instate(["disabled"]))


if __name__ == "__main__":
    unittest.main()
