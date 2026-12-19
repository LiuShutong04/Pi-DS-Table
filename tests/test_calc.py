"""Offline tests for the workbook preview calculator. No model or filesystem needed."""
from datetime import date
from pathlib import Path
import sys
import unittest

from openpyxl import Workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xlsx_calc import Calculator, validate_formula


class CalcTests(unittest.TestCase):
    def setUp(self):
        self.wb = Workbook()
        self.ws = self.wb.active
        self.ws.title = "汇总"
        self.ws["A1"] = 1
        self.ws["A2"] = 2
        self.ws["A3"] = "3"
        self.ws["A4"] = True
        self.wb.create_sheet("东区")["B2"] = 2
        self.wb.create_sheet("Q1 O'Brien")["D9"] = "=东区!B2*4"

    def result(self, formula):
        self.ws["C2"] = formula
        validate_formula(formula, self.wb.sheetnames)
        return Calculator(self.wb).value("汇总", "c2")

    def test_refs(self):
        self.assertEqual(self.result("=SUM('Q1 O''Brien'!$D$8:D9, 东区!$B2)+A$2"), 12)
        self.assertEqual(self.result("='东区'!B2+A1"), 3)
        self.assertEqual(self.result("=A1+A1+XFD1048576"), 2)
        self.assertEqual(self.ws.max_row, 4)
        self.assertIsNone(Calculator(self.wb).value("汇总", "C4"))

    def test_aggregates(self):
        for f, result in (("SUM", 3), ("COUNT", 2), ("MIN", 1), ("MAX", 2), ("AVERAGE", 1.5)):
            self.assertEqual(self.result(f"={f}(A1:A6)"), result)
        self.assertEqual(self.result('=SUM(A1:A6,TRUE,"6")'), 10)
        self.assertEqual(self.result("=SUM(A3,A4)"), 0)
        self.assertEqual(self.result("=MAX(B1:B2)"), 0)
        self.assertEqual(self.result("=COUNT(A1:B5)"), 2)
        self.assertTrue(self.result('=AND(A1:A4, TRUE, OR(FALSE,A1<=A2),NOT(A2<1))'))

    def test_if_strings_and_unselected_paths(self):
        self.assertEqual(self.result('=IF(AND(A1<>A2,A2>=2),"可""用",1/0)'), '可"用')
        self.assertEqual(self.result('=IF("a"="A",2,0)'), 2)
        self.assertFalse(self.result('=IF(FALSE,1/0)'))
        self.assertEqual(self.result('=IF(FALSE,C2,1)'), 1)
        self.assertEqual(self.result('=IF(A3=3,0,1)'), 1)

    def test_arithmetic(self):
        self.assertEqual(self.result('=ROUND(-1.235,2)'), -1.24)
        self.assertEqual(self.result('=ROUND(1250,-2)'), 1300)
        self.assertAlmostEqual(self.result('=ABS(-1)+1e-2+50%'), 1.51)
        self.assertEqual(self.result('=-2^2+2^3^2'), 68)
        self.assertEqual(self.result('=10-4-1+6/2*2'), 11)

    def test_exact_lookup_and_conditions(self):
        self.ws["B1"], self.ws["B2"] = 10, 20
        self.assertEqual(self.result("=INDEX(B1:B2,MATCH(东区!B2,A1:A2,0))"), 20)
        self.assertEqual(self.result("=VLOOKUP(2,A1:B2,2,FALSE)"), 20)
        self.assertEqual(self.result("=IFERROR(MATCH(5,A1:A2,0),-1)"), -1)
        self.assertEqual(self.result('=SUMIF(A1:A2,">1",B1:B2)'), 20)
        self.assertEqual(self.result('=COUNTIF(A1:A2,"<=2")'), 2)
        self.assertEqual(self.result('=COUNTIFS(A1:A2,">0",B1:B2,10)'), 1)
        self.assertEqual(self.result('=SUMIFS(B1:B2,A1:A2,2,B1:B2,">0")'), 20)
        self.assertEqual(self.result("=ROUNDUP(-1.01,1)"), -1.1)
        self.assertEqual(self.result("=ROUNDDOWN(-123,-1)"), -120)
        for f in ("=MATCH(1,A1:A2,1)", "=SUMIF(A1:A2,1,B1:B3)", "=IFERROR(C2,0)"):
            with self.assertRaises(ValueError):
                self.result(f)

    def test_dates(self):
        self.wb.epoch = CALENDAR_MAC_1904
        self.ws["B1"] = date(1904, 1, 2)
        self.assertEqual(self.result("=B1+1"), 2)

    def test_cycle_error_and_cache(self):
        self.ws["C2"] = "=东区!A1"
        self.wb["东区"]["A1"] = "=汇总!C2"
        calc = Calculator(self.wb)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "circular_reference"):
                calc.value("汇总", "C2")
        self.assertEqual(calc.value("汇总", "A1"), 1)
        self.ws["A1"] = 4
        self.assertEqual(Calculator(self.wb).value("汇总", "A1"), 4)

    def test_non_numeric_and_guardrails(self):
        self.ws["B1"] = "#REF!"
        for formula in ('=1/0', '=1e309', '=2^1000000', '="x"+1', '=1/B2',
                        '=AVERAGE(B2:B4)', '=B1', '=ROUND(1,123)', '=0^0'):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                self.result(formula)
        calc = Calculator(self.wb)
        calc.remaining = 8
        self.ws["B9"] = '=SUM(A1:A100)'
        with self.assertRaisesRegex(ValueError, "calculation_limit"):
            calc.value("汇总", "B9")

    def test_reject_unsafe_and_bad_syntax(self):
        for text in ["=", "=SUM(A1:)", "=SUM(A5:A1)", "=SUM(A1:B10000)",
                     "=1+2+@a", "=IF(TRUE,3,WEBSERVICE(A1))", "=Sheet1!A1",
                     "='[external.xlsx]汇总'!C1", "=SUM(1:2)", "=SUM()", "=XFE1",
                     "=A1048577", "=A1:B1+1", "=IF(TRUE,2,+A1:B2)", "=A1 B2",
                     '=cmd|"/c whoami"!A1', '=__import__("os")', "=INDIRECT(A1)",
                     "=NOW()", "=" + "("*46 + "1" + ")"*46, "=" + "1+"*300 + "3"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_formula(text, self.wb.sheetnames)
        validate_formula("=IF(A1>0,1/A1,0)")


if __name__ == '__main__':
    unittest.main()
