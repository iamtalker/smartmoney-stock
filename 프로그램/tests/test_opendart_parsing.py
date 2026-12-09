"""analysis/opendart.py 의 순수 파싱·계산 시험 (네트워크 없음)."""
import unittest
from datetime import date

from smartmoney.analysis import opendart as od


def bs(name, amount, account_id=""):
    return {"sj_div": "BS", "account_nm": name, "account_id": account_id, "thstrm_amount": amount}


class NumberTests(unittest.TestCase):
    def test_number(self):
        self.assertEqual(od._number("1,234"), 1234.0)
        self.assertEqual(od._number(" -5 "), -5.0)
        self.assertEqual(od._number(7), 7.0)
        for bad in (None, "", "-", "N/A", "nan", "abc"):
            self.assertIsNone(od._number(bad), bad)

    def test_sum_field(self):
        items = [{"a": "1,000", "b": "5"}, {"a": "2,000"}]
        self.assertEqual(od._sum_field(items, "a"), 3000.0)
        self.assertIsNone(od._sum_field(items, "b"))               # 한 줄이라도 없으면 합계 없음
        self.assertEqual(od._sum_field([{"a": "-", "b": "4"}], "a", "b"), 4.0)  # 대체 필드
        self.assertEqual(od._sum_field([], "a"), 0.0)


class NetCashTests(unittest.TestCase):
    def test_cash_minus_debt(self):
        rows = [bs("현금및현금성자산", "1,000"), bs("단기차입금", "300"), bs("사채", "100"), bs("자본총계", "9,999")]
        self.assertEqual(od._net_cash(rows), 600.0)

    def test_no_cash_line_means_unknown(self):
        self.assertIsNone(od._net_cash([bs("단기차입금", "300")]))

    def test_not_debt_words_excluded(self):
        rows = [bs("현금및현금성자산", "1,000"), bs("차입금 충당부채", "400"), bs("미지급이자", "50")]
        self.assertEqual(od._net_cash(rows), 1000.0)

    def test_breakdown_line_under_parent_counted_once(self):
        rows = [bs("현금및현금성자산", "1,000"), bs("단기차입금", "300"), bs("차입금 세부", "300")]
        self.assertEqual(od._net_cash(rows), 700.0)

    def test_only_balance_sheet_rows(self):
        rows = [bs("현금및현금성자산", "1,000"), {"sj_div": "IS", "account_nm": "차입금이자", "thstrm_amount": "9"}]
        self.assertEqual(od._net_cash(rows), 1000.0)

    def test_current_portion_by_id_and_name(self):
        rows = [bs("현금및현금성자산", "500"), bs("유동성장기부채", "100"),
                bs("기타", "50", account_id="ifrs-full_CurrentPortionOfLongtermBorrowings")]
        self.assertEqual(od._net_cash(rows), 350.0)


class DeadlineTests(unittest.TestCase):
    def test_deadlines(self):
        self.assertEqual(od._deadline(2023, "11011"), date(2024, 3, 31))   # 사업보고서는 다음 해 3월
        self.assertEqual(od._deadline(2023, "11013"), date(2023, 5, 15))
        self.assertEqual(od._deadline(2023, "11012"), date(2023, 8, 14))
        self.assertEqual(od._deadline(2023, "11014"), date(2023, 11, 14))


if __name__ == "__main__":
    unittest.main()
