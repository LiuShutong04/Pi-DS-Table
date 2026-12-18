"""Offline adapter checks. No credentials, provider or personal data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from datetime import datetime
import hashlib
import io
import json
import subprocess
import sys
import unittest

import openpyxl
from openpyxl.styles import Font, PatternFill

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from xlsx_io import pack, validate_spec, simulation_edits, execute, save


def fixture(change=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "材料 A"
    ws["A1"] = "季度收入"
    ws.merge_cells("A1:B1")
    ws["A2"], ws["B2"] = 5, 0.6
    ws["B2"].number_format = "0.0%"
    ws["C2"] = datetime(2026, 1, 1)
    ws["D2"] = '=SUM(A2:B2)'
    ws = wb.create_sheet("模型")
    ws.freeze_panes = "B2"
    ws["C2"].number_format = "0.00"
    ws["C2"].font = Font(bold=True)
    ws["C2"].fill = PatternFill(patternType='solid', fgColor="00FF00")
    ws["B2"] = "历史"
    ws["B3"] = "=C2+3"
    if change:
        change(wb)
    raw = io.BytesIO()
    wb.save(raw)
    return raw.getvalue()


def rewrite(raw, part, transform):
    new = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as src, ZipFile(new, "w") as dst:
        for name in src.namelist():
            b = src.read(name)
            dst.writestr(name, transform(b) if name == part else b)
    return new.getvalue()


def edit(ref, data, sheet="模型"):
    return {"sheet": sheet, "range": ref, "values": data}


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.raw = fixture()
        self.book = pack(self.raw, {"模型": ["C2:C3","B2"]})
        self.formula = "=ROUND('材料 A'!A2*'材料 A'!B2,2)"
        self.edits = [edit("C2:C3", [[self.formula], [True]])]
        self.spec = {"type":"xlsx", "name":"交付.xlsx", "sheets":["材料 A", "模型"],
                     "required_ranges":{"模型":["C2:C3"]}, "required_cells":{"模型":["B2"]}}

    def op(self, op, edits=(), sheet="模型", ref="C2"):
        return execute(dict(op=op, book=self.book, edits=list(edits), sheet=sheet, range=ref))

    def test_inspect(self):
        self.assertEqual(self.op("list_sheets")["sheets"][0], {"name":"材料 A","dimension":"A1:D2"})
        r = self.op("read_range", sheet="材料 A", ref="A1:D2")
        self.assertEqual(r["values"][1], [5,0.6,"2026-01-01T00:00:00","=SUM(A2:B2)"])
        self.assertEqual(r["merged"], ["A1:B1"])
        self.assertEqual(r["formats"]["B2"], "0.0%")
        self.assertEqual(self.op("write_range", self.edits), {"applied":1})
        self.assertEqual(self.op("read_range", self.edits)["values"], [[self.formula]])
        self.assertEqual(self.op("recalculate", self.edits, ref="B3")["values"], [[6]])
        self.assertEqual(self.op("read_range")["values"], [[None]])
        self.assertEqual(self.op("read_range", [edit("B2",[[None]])], ref="B2")["values"], [[None]])
        self.assertEqual(self.op("read_range", [edit("B2",[["012"]])], ref="B2")["values"], [["012"]])

    def test_artifact(self):
        validate_spec(self.book, self.spec)
        with TemporaryDirectory() as root:
            meta = save(self.book, self.edits, self.spec, root)
            path = Path(root) / meta["name"]
            self.assertEqual(meta["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(meta["bytes"], path.stat().st_size)
            wb = openpyxl.load_workbook(path)
            self.assertEqual(wb.sheetnames, ["材料 A","模型"])
            self.assertTrue(wb.calculation.fullCalcOnLoad)
            self.assertTrue(wb.calculation.forceFullCalc)
            self.assertEqual(wb["材料 A"]["C2"].value, datetime(2026,1,1))
            self.assertEqual(wb["材料 A"]["D2"].value, "=SUM(A2:B2)")
            self.assertIn("A1:B1", wb["材料 A"].merged_cells)
            self.assertEqual(wb["模型"].freeze_panes, "B2")
            self.assertEqual(wb["模型"]["C2"].value, self.formula)
            self.assertTrue(wb["模型"]["C2"].font.bold)
            self.assertEqual(wb["模型"]["C2"].number_format, "0.00")
            self.assertEqual(wb["模型"]["C2"].fill.patternType, "solid")
            self.assertIs(wb["模型"]["C3"].value, True)
            with self.assertRaises(FileExistsError):
                save(self.book, self.edits, self.spec, root)
            wb.close()

    def test_simulate_and_contract(self):
        with TemporaryDirectory() as root:
            save(self.book, simulation_edits(self.book,self.spec), self.spec, root)
        with self.assertRaises(ValueError):
            validate_spec(self.book, {**self.spec, "required_cells":{"模型":["A9"]}})
        with self.assertRaises(ValueError):
            validate_spec(self.book, {**self.spec, "sheets":["missing"]})
        many = pack(self.raw, {"模型":["D1:D4097"]})
        with self.assertRaisesRegex(ValueError, "required_blanks_exceed_4096"):
            validate_spec(many, {"type":"xlsx", "name":"big.xlsx", "required_ranges":{"模型":["D1:D4097"]}})
        for edits in ([], [edit("C2", [[4]])], self.edits + [edit("B2", [[None]])]):
            with TemporaryDirectory() as root:
                with self.assertRaises(ValueError):
                    save(self.book, edits, self.spec, root)
                self.assertFalse(list(Path(root).iterdir()))

    def test_office_shared_strings_and_recalc_metadata(self):
        # Office-style parts inserted into a synthetic fixture. No local Excel installation.
        ns = b"http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rel = b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
        feature = (b'<extLst><ext uri="{00000000-0000-0000-0000-000000000000}" '
                   b'xmlns:xcalcf="http://schemas.microsoft.com/office/spreadsheetml/2018/calcfeatures">'
                   b'<xcalcf:calcFeatures><xcalcf:feature name="microsoft.com:RD"/>'
                   b'</xcalcf:calcFeatures></ext></extLst>')
        data = rewrite(self.raw, "xl/workbook.xml", lambda b:b.replace(b'</workbook>',feature+b'</workbook>'))
        import re
        data = rewrite(data, "xl/worksheets/sheet1.xml", lambda b: re.sub(
            br'<c r="A1" t="inlineStr">.*?</c>', b'<c r="A1" t="s"><v>0</v></c>', b))
        for name in (b"sharedStrings", b"calcChain"):
            data = rewrite(data, "[Content_Types].xml", lambda b: b.replace(
                b"</Types>", b'<Override PartName="/xl/'+name+b'.xml" ContentType="application/vnd.'
                b'openxmlformats-officedocument.spreadsheetml.'+name+b'+xml"/></Types>'))
            data = rewrite(data, "xl/_rels/workbook.xml.rels", lambda b:b.replace(
                b'</Relationships>', b'<Relationship Type="'+rel+name+b'" Target="'+name+
                b'.xml" Id="rid'+name+b'"/></Relationships>'))
        raw = io.BytesIO(data)
        with ZipFile(raw, "a") as z:
            z.writestr("xl/sharedStrings.xml", b'<sst xmlns="'+ns+b'"><si><t>shared</t></si></sst>')
            z.writestr("xl/calcChain.xml", b'<calcChain xmlns="'+ns+b'"><c r="D2" i="1"/></calcChain>')
        self.book = pack(raw.getvalue(), self.book["write_ranges"])
        self.assertEqual(self.op("read_range",sheet="材料 A",ref="A1")["values"], [["shared"]])
        with TemporaryDirectory() as root:
            save(self.book, self.edits, self.spec, root)
        bad = rewrite(data, "xl/workbook.xml", lambda b:b.replace(b'xcalcf:feature ', b'xcalcf:unknown '))
        with self.assertRaisesRegex(ValueError, "unsupported_workbook_extension"):
            pack(bad, {})

    def test_refuse_unsafe_edits(self):
        for patch in (edit("A2", [[1]], "材料 A"), edit("C2", [[1,2]]), edit("C2", [["="]]),
                      edit("C2", [["=IF(1,0,WEBSERVICE(A1))"]]),
                      edit("C2", [["='[Bad.xlsx]Sheet'!A1"]]), edit("C2", [["=MISSING!A1"]]),
                      edit("C2", [[float('inf')]]), edit("C2", [[["x"]]]), edit("C2", [["\x01"]])):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.op("write_range", [patch])
        for ref in ("A0", "B3:A1", "A1:XFD1048576", "C:C", "XFE1"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.op("read_range", ref=ref)
        with self.assertRaises(ValueError):
            self.op("recalculate", [edit("C2", [["=B3"]])])
        with self.assertRaises(ValueError):
            pack(self.raw, {"材料 A":["B1"]})
        self.book["sha256"] = "x"
        with self.assertRaises(ValueError):
            self.op("list_sheets")

    def test_reject_unsupported_input(self):
        for bad in (b"not a workbook", fixture(lambda wb: setattr(wb["模型"],"sheet_state","hidden")),
                    fixture(lambda wb: setattr(wb["模型"].column_dimensions["A"],"hidden",True)),
                    fixture(lambda wb: setattr(wb["模型"].row_dimensions[2],"hidden",True)),
                    fixture(lambda wb: setattr(wb["模型"]["B2"],"hyperlink","https://example.org")),
                    fixture(lambda wb: setattr(wb["模型"]["B2"],"value",'=HYPERLINK("bad")')),
                    rewrite(self.raw, "xl/workbook.xml", lambda b:b'<!DOCTYPE workbook>'+b),
                    rewrite(self.raw, "xl/worksheets/sheet1.xml", lambda b:b.replace(b'A1:B1',b'A1:XFD1048576')),
                    rewrite(self.raw, "xl/_rels/workbook.xml.rels", lambda b:b.replace(b"Target=",b'TargetMode="External" Target='))):
            with self.assertRaises(ValueError):
                pack(bad, {})

    def test_isolated_cli(self):
        for ref in ("B3","B0"):
            proc = subprocess.run([sys.executable,"-I","-B",str(ROOT / "xlsx_io.py")],
                                  input=json.dumps(dict(op="recalculate", book=self.book, edits=self.edits,
                                                        sheet="模型", range=ref)), text=True,
                                  capture_output=True, env={}, timeout=10, check=True)
            payload = json.loads(proc.stdout)
            self.assertIs(payload["ok"],ref=="B3")
            if ref=="B3":
                self.assertEqual(payload["result"]["values"], [[6]])


if __name__ == "__main__":
    unittest.main()
