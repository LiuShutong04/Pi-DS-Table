"""Bounded, public XLSX templates. No external Excel process or formula execution."""
import base64
import datetime as dt
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sys
from xml.etree import ElementTree
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I

from deliverables import (_box, _cell, _CONTROL, _json, _names, _need, _present, normalize)

MAX_BYTES = 4 * 1024 * 1024
MAX_CELLS = 100_000
MAX_RANGE = 512
# Deliberately exclude unsupported parts, e.g. drawings, external links, macros,
# embedded files and pivot caches. XLSX is not a general archive import format.
_PART = re.compile(r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(?:app|core)\.xml|"
                   r"xl/(?:workbook|styles|sharedStrings|calcChain|theme/theme1|worksheets/sheet[0-9]+)\.xml|"
                   r"xl/_rels/workbook\.xml\.rels)")
_BLOCK = {"externalReference", "definedName", "sheetProtection", "workbookProtection",
          "hyperlink", "dataValidation", "conditionalFormatting", "extLst", "oleObject",
          "drawing", "controls", "ignoredError", "webPublishItems", "legacyDrawing"}
_CALC_FEATURES = "{http://schemas.microsoft.com/office/spreadsheetml/2018/calcfeatures}"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_BOOK_EXT = {_CALC_FEATURES + "calcFeatures", _CALC_FEATURES + "feature",
             "{http://schemas.microsoft.com/office/spreadsheetml/2010/11/main}workbookPr",
             "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}ext"}


def _bounds(ref, limit=MAX_RANGE):
    _need(isinstance(ref, str) and 0 < len(ref) <= 25, "invalid_range")
    box = _box(ref) if ":" in ref else _cell(ref) * 2
    a, b, c, d = box
    _need((c-a+1)*(d-b+1) <= limit, f"range_exceeds_{limit}_cells")
    return box


def _coords(box):
    a, b, c, d = box
    return ((i, j) for i in range(a, c+1) for j in range(b, d+1))


def _screen(raw):
    """Check resource limits before openpyxl can expand merged cells and XML."""
    _need(isinstance(raw, bytes) and 0 < len(raw) <= MAX_BYTES, "invalid_xlsx_size")
    with ZipFile(io.BytesIO(raw)) as z:
        names = z.namelist()
        _need(len(names) == len(set(names)) <= 128 and
              {"[Content_Types].xml", "xl/workbook.xml", "xl/_rels/workbook.xml.rels"} <= set(names),
              "invalid_xlsx_parts")
        _need(sum(p.file_size for p in z.infolist()) <= 24 * 1024**2, "unpacked_xlsx_too_large")
        cells = merges = rows = sheets = nodes = 0
        shared_chars = 0
        sheet_ids, links = set(), {}
        for p in z.infolist():
            name = p.filename
            _need(_PART.fullmatch(name) and p.orig_filename == name and not p.flag_bits & 1
                  and p.compress_type in (ZIP_STORED, ZIP_DEFLATED), "unsupported_xlsx_part")
            xml = z.read(p)
            _need(b"\0" not in xml and b"<!DOCTYPE" not in xml and b"<!ENTITY" not in xml
                  and not re.search(br"""<\?xml[^>]*encoding\s*=\s*["'](?!utf-?8["'])""",
                                    xml[:512], re.I), "unsafe_or_non_utf8_xml")
            xml.decode("utf-8")
            if name == "[Content_Types].xml":
                _need(b"macroenabled" not in xml.lower() and b"vbaproject" not in xml.lower(),
                      "macros_not_supported")
            is_sheet = name.startswith("xl/worksheets/")
            shared = {}
            for _, el in ElementTree.iterparse(io.BytesIO(xml), events=("end",)):
                nodes += 1
                _need(nodes <= 600_000, "excessive_xml_nodes")
                tag = el.tag.rsplit("}", 1)[-1]
                if name == "[Content_Types].xml":
                    content_type = el.get("ContentType", "").lower()
                    _need("macroenabled" not in content_type and "vbaproject" not in content_type,
                          "macros_not_supported")
                    if content_type.endswith(".main+xml"):
                        _need(el.get("PartName") == "/xl/workbook.xml" and content_type.endswith(".sheet.main+xml"),
                              "invalid_workbook_content_type")
                if tag == "Relationship":
                    target = el.get("Target", "")
                    _need(el.get("TargetMode", "Internal") == "Internal"
                          and ".." not in target and re.fullmatch(r"/?[\w./-]+", target)
                          and not target.startswith("//"), "external_relationship")
                    if name == "xl/_rels/workbook.xml.rels":
                        rid = el.get("Id")
                        _need(rid and rid not in links, "duplicate_relationship_id")
                        links[rid] = (el.get("Type"), target[1:] if target.startswith("/") else "xl/"+target)
                if name == "xl/styles.xml" and tag == "numFmt":
                    _need(len(el.get("formatCode", "")) <= 1024, "excessive_number_format")
                if name == "xl/workbook.xml" or is_sheet:
                    if tag == "extLst" and not is_sheet:
                        # Inert Office version hints, not VBA or dynamic array data.
                        _need(all(child.tag in _BOOK_EXT for child in el.iter() if child is not el),
                              "unsupported_workbook_extension")
                    else:
                        _need(tag not in _BLOCK or (tag == "workbookProtection" and not el.attrib),
                              "unsupported_xlsx_feature_" + tag[:48])
                    if tag == "sheet":
                        sheets += 1
                        rid = el.get("{" + _REL + "}id")
                        _need(rid and rid not in sheet_ids, "duplicate_sheet_id")
                        sheet_ids.add(rid)
                        _need(sheets <= 64 and el.get("state", "visible") == "visible", "hidden_or_excess_sheets")
                    elif tag == "c":
                        cells += 1
                        _need(cells <= MAX_CELLS, "too_many_cells")
                    elif tag == "mergeCell":
                        a, b, c, d = _bounds(el.get("ref"), MAX_CELLS)
                        merges += (c-a+1)*(d-b+1)
                        _need(merges <= MAX_CELLS, "excessive_merges")
                    elif tag == "row":
                        rows += 1
                        _need(rows <= MAX_CELLS, "too_many_rows")
                    elif tag == "f":
                        _need(el.get("t", "normal") in ("normal", "shared"), "unsupported_formula_type")
                        _need(len(el.text or "") < 8192, "formula_too_long")
                        if el.get("t") == "shared":
                            size = shared.setdefault(el.get("si"), len(el.text or ""))
                            shared_chars += size
                            _need(size and shared_chars <= MAX_BYTES, "invalid_or_excessive_shared_formulas")
                    elif tag == "sheetFormatPr":
                        _need(el.get("zeroHeight", "0") in ("0", "false"), "hidden_rows")
                if is_sheet or name == "xl/sharedStrings.xml":
                    _need(tag != "r", "rich_text_not_supported")
                if name != "xl/workbook.xml":
                    el.clear()
        # Ensure the XML inspected as a worksheet is the XML openpyxl will actually expand.
        targets = set()
        for rid in sheet_ids:
            kind, target = links.get(rid, (None, ""))
            _need(kind == _REL + "/worksheet" and target in names and target not in targets
                  and target.startswith("xl/worksheets/"), "invalid_worksheet_relationship")
            targets.add(target)
        _need(targets == {n for n in names if n.startswith("xl/worksheets/")}, "unexpected_worksheet")


def _load(raw):
    import openpyxl
    from xlsx_calc import validate_formula
    try:
        _screen(raw)
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False, keep_links=False)
        _need(0 < len(wb.worksheets) == len(wb.sheetnames) <= 64, "invalid_sheet_count")
        _names(wb.sheetnames, sheet=True)
        remaining = MAX_CELLS
        chars = MAX_BYTES
        for ws in wb:
            _need(ws.sheet_state == "visible" and
                  not any(d.hidden or d.height == 0 for d in ws.row_dimensions.values()) and
                  not any(d.hidden or d.width == 0 for d in ws.column_dimensions.values()), "hidden_rows_or_columns")
            # Use sparse cells, not the untrusted bounding rectangle.
            remaining -= len(ws._cells)
            _need(remaining >= 0, "too_many_cells")
            for cell in ws._cells.values():
                value = cell.value
                _need(cell.column <= 16384, "invalid_cell")
                if isinstance(value, str):
                    chars -= len(value)
                    _need(chars >= 0 and len(value) <= 32767, "excessive_cell_text")
                if isinstance(value, float):
                    _need(math.isfinite(value), "nonfinite_cell")
                if cell.data_type == "f":
                    _need(isinstance(value, str), "unsupported_formula_type")
                    validate_formula(value, wb.sheetnames)
        return wb
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("invalid_or_unsupported_xlsx") from exc


def _permissions(wb, ranges):
    from openpyxl.cell.cell import MergedCell
    _need(isinstance(ranges, dict), "write_ranges_must_be_mapping")
    allowed = set()
    remaining = MAX_CELLS
    for name, refs in ranges.items():
        _need(name in wb.sheetnames and isinstance(refs, list) and 0 < len(refs) <= 2048, "invalid_write_ranges")
        for ref in refs:
            for i, j in _coords(_bounds(ref, MAX_CELLS)):
                remaining -= 1
                _need(remaining >= 0, "excessive_write_ranges")
                _need(not isinstance(wb[name]._cells.get((i, j)), MergedCell), "merged_non_anchor_not_writable")
                allowed.add((name, i, j))
    return allowed


def pack(raw_bytes, write_ranges):
    wb = _load(raw_bytes)
    _permissions(wb, write_ranges)
    return {"data": base64.b64encode(raw_bytes).decode("ascii"),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(), "sheets": wb.sheetnames,
            "write_ranges": {k: [v.upper() for v in refs] for k, refs in write_ranges.items()}}


def _open(book):
    _need(isinstance(book["data"], str) and len(book["data"]) <= 4*((MAX_BYTES+2)//3), "invalid_xlsx_size")
    raw = base64.b64decode(book["data"], validate=True)
    _need(hashlib.sha256(raw).hexdigest() == book["sha256"], "workbook_digest_mismatch")
    wb = _load(raw)
    _need(wb.sheetnames == book["sheets"], "workbook_sheet_mismatch")
    return wb, _permissions(wb, book["write_ranges"])


def _requirements(wb, spec, permitted=()):
    _need(set(spec["sheets"]) <= set(wb.sheetnames), "missing_sheet")
    missing = set()
    for key in ("required_cells", "required_ranges"):
        for name, refs in spec[key].items():
            for ref in refs:
                for i, j in _coords(_bounds(ref, MAX_CELLS)):
                    cell = wb[name].cell(i, j)
                    if not _present(cell.value):
                        _need((name, i, j) in permitted, "required_cell_empty_" + name + "!" + cell.coordinate)
                        missing.add((name, i, j))
                        _need(len(missing) <= 4096, "required_blanks_exceed_4096")
    return missing


def validate_spec(book, spec):
    """Do not freeze a task requiring blanks outside its writable area."""
    spec = normalize(spec)
    wb, allowed = _open(book)
    if spec and spec["type"] == "xlsx":
        _need(allowed, "xlsx_output_needs_write_ranges")
        _requirements(wb, spec, allowed)


def simulation_edits(book, spec):
    """Public structural smoke test only. Do not run a grader or derive answers."""
    from openpyxl.utils import get_column_letter
    wb, allowed = _open(book)
    _need(allowed, "no_writable_cells")
    spec = normalize(spec)
    targets = _requirements(wb, spec, allowed) or {min(allowed)}
    patches = []
    while targets:
        name, i, j = min(targets)
        r, c = i, j
        while c-j+1 < MAX_RANGE and (name, i, c+1) in targets:
            c += 1
        while (r-i+2)*(c-j+1) <= MAX_RANGE and all(
                (name, r+1, k) in targets for k in range(j, c+1)):
            r += 1
        targets.difference_update((name, x, y) for x, y in _coords((i, j, r, c)))
        ref = f"{get_column_letter(j)}{i}"
        if (r, c) != (i, j):
            ref += f":{get_column_letter(c)}{r}"
        patches.append({"sheet": name, "range": ref, "values": [[1]*(c-j+1) for _ in range(r-i+1)]})
        _need(len(patches) <= 128, "too_many_simulation_edits")
    return patches


def _edit(wb, allowed, edits):
    from xlsx_calc import validate_formula
    _need(isinstance(edits, list) and len(edits) <= 128, "too_many_edits")
    remaining = 4096
    for patch in edits:
        _need(isinstance(patch, dict) and set(patch) == {"sheet", "range", "values"}, "invalid_edit")
        name, values = patch["sheet"], patch["values"]
        _need(name in wb.sheetnames, "missing_sheet")
        a, b, c, d = _bounds(patch["range"])
        _need(isinstance(values, list) and len(values) == c-a+1 and
              all(isinstance(row, list) and len(row) == d-b+1 for row in values), "range_shape_mismatch")
        for i, j in _coords((a, b, c, d)):
            remaining -= 1
            _need(remaining >= 0, "edits_exceed_4096_cells")
            _need((name, i, j) in allowed, "cell_not_writable")
            value = values[i-a][j-b]
            _need(value is None or type(value) in (str, bool, int, float), "invalid_cell_value")
            if isinstance(value, str):
                _need(len(value) <= 32767 and not _CONTROL.search(value), "invalid_cell_text")
                if value.startswith("="):
                    validate_formula(value, wb.sheetnames)
                elif value == "":
                    value = None
            elif type(value) is int:
                _need(abs(value) < 10**16, "large_integer_use_text")
            elif type(value) is float:
                _need(math.isfinite(value), "nonfinite_cell")
            wb[name].cell(i, j).value = value


def _scalar(value):
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()/86400
    return value


def _expand(wb, op, request):
    """Expand into ordinary edits so replay and final delivery use the same validator."""
    from openpyxl.formula.translate import Translator, TranslatorError
    from openpyxl.utils import get_column_letter
    from xlsx_calc import validate_formula

    name = request["sheet"]
    _need(name in wb.sheetnames, "missing_sheet")
    a, b, c, d = _bounds(request["range"], 2048)
    if op == "fill_formula":
        formula = request["formula"]
        validate_formula(formula, wb.sheetnames)
        origin = wb[name].cell(a, b).coordinate
        translator = Translator(formula, origin=origin)
    else:
        source = request["source"]
        _need(source["sheet"] in wb.sheetnames, "missing_sheet")
        sheet = wb[source["sheet"]]
        top, left, bottom, right = _bounds(source["range"], 2048)
        _need((bottom-top, right-left) == (c-a, d-b), "range_shape_mismatch")

    def value(row, col):
        if op == "fill_formula":
            return translator.translate_formula(row_delta=row-a, col_delta=col-b)
        cell = sheet.cell(top+row-a, left+col-b)
        if cell.data_type == "f":
            return Translator(cell.value, origin=cell.coordinate).translate_formula(
                row_delta=a-top, col_delta=b-left)
        _need(cell.data_type != "e" and not str(cell.value).startswith("="), "unsupported_copy_value")
        _need(type(cell.value) in (int, float, str, bool, type(None)), "unsupported_copy_value")
        return cell.value

    # Take a snapshot before applying anything, including overlapping copies.
    patches = []
    width = min(d-b+1, MAX_RANGE)
    height = MAX_RANGE // width
    try:
        for r in range(a, c+1, height):
            for s in range(b, d+1, width):
                end_row, end_col = min(c, r+height-1), min(d, s+width-1)
                ref = f"{get_column_letter(s)}{r}:{get_column_letter(end_col)}{end_row}"
                values = [[value(i, j) for j in range(s, end_col+1)] for i in range(r, end_row+1)]
                patches.append(dict(sheet=name, range=ref, values=values))
    except TranslatorError as exc:
        raise ValueError("invalid_translated_reference") from exc
    return patches


def _check_errors(wb, allowed):
    from xlsx_calc import Calculator
    from openpyxl.utils import get_column_letter
    calc = Calculator(wb)
    issues = []
    count = 0
    for name, i, j in sorted(allowed):
        cell = wb[name]._cells.get((i, j))
        address = f"{get_column_letter(j)}{i}"
        if cell is None or not _present(cell.value):
            reason = "blank"
        else:
            try:
                calc.value(name, address)
                continue
            except ValueError as exc:
                if str(exc) == "calculation_limit":
                    raise
                reason = str(exc)
        count += 1
        if len(issues) < 10:
            issues.append(dict(sheet=name, cell=address, issue=reason))
    return dict(checked=len(allowed), issue_count=count, examples=issues)


def execute(request):
    from xlsx_calc import Calculator
    book, edits, op = request["book"], request["edits"], request["op"]
    wb, allowed = _open(book)
    _edit(wb, allowed, edits)
    if op in ("fill_formula", "copy_range"):
        _need(allowed, "read_only")
        patches = _expand(wb, op, request)
        _edit(wb, allowed, edits + patches)
        return {"patches": patches}
    if op == "inspect_workbook":
        return {"sheets": [dict(name=w.title, dimension=w.calculate_dimension(),
                                formulas=sum(c.data_type == "f" for c in w._cells.values()),
                                writable=book["write_ranges"].get(w.title, [])) for w in wb]}
    if op == "check_errors":
        return _check_errors(wb, allowed)
    if op in ("read_ranges", "recalculate_ranges"):
        ranges = request["ranges"]
        _need(isinstance(ranges, list) and 1 <= len(ranges) <= 16, "invalid_batch")
        calc = Calculator(wb) if op == "recalculate_ranges" else None
        return {"ranges": [_read(wb, item, calc) for item in ranges]}
    if op == "list_sheets":
        return {"sheets": [{"name": w.title, "dimension": w.calculate_dimension()} for w in wb],
                "write_ranges": book["write_ranges"]}
    if op == "write_range":
        _need(edits, "no_edits")
        return {"applied": len(edits)}
    _need(op in ("read_range", "recalculate"), "unknown_operation")
    return _read(wb, request, Calculator(wb) if op == "recalculate" else None)


def _read(wb, request, calc):
    name, ref = request["sheet"], request["range"]
    _need(name in wb.sheetnames, "missing_sheet")
    ws = wb[name]
    a, b, c, d = _bounds(ref)
    values, formats = [], {}
    for i in range(a, c+1):
        row = []
        for j in range(b, d+1):
            cell = ws.cell(i, j)
            row.append(_scalar(calc.value(name, cell.coordinate) if calc else cell.value))
            if not calc and cell.number_format != "General":
                formats[cell.coordinate] = cell.number_format
        values.append(row)
    result = {"sheet": name, "range": ref.upper(), "values": values}
    if not calc:
        result["formats"] = formats
        result["merged"] = sorted(str(r) for r in ws.merged_cells.ranges if
            r.min_row <= c and r.max_row >= a and r.min_col <= d and r.max_col >= b)
    return result


def _verify(wb, saved):
    _need(wb.sheetnames == saved.sheetnames, "roundtrip_sheet_mismatch")
    for ws in wb:
        other = saved[ws.title]
        _need(ws.merged_cells == other.merged_cells, "roundtrip_merge_mismatch")
        for pos, cell in ws._cells.items():
            new = other.cell(*pos)
            x, y = cell.value, new.value
            if type(x) is float and type(y) in (float, int):
                equal = math.isclose(x, y, rel_tol=1e-14)
            elif type(x) in (float, int) and isinstance(y, (dt.date, dt.time, dt.timedelta)):
                from openpyxl.utils.datetime import to_excel
                equal = math.isclose(x, to_excel(y, saved.epoch), abs_tol=1e-8)
            else:
                equal = x == y or (x == "" and y is None)
            _need(equal and (cell.data_type == "f") == (new.data_type == "f")
                  and cell.number_format == new.number_format, "xlsx_roundtrip_failed")


def save(book, edits, spec, folder):
    """Apply edits to a fresh copy, never to the shared input. Structural acceptance only."""
    from openpyxl.workbook.properties import CalcProperties
    spec = normalize(spec)
    _need(spec and spec["type"] == "xlsx", "expected_xlsx_delivery")
    wb, allowed = _open(book)
    _need(edits, "no_edits")
    _edit(wb, allowed, edits)
    _requirements(wb, spec)
    if wb.calculation is None:
        wb.calculation = CalcProperties()
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = wb.calculation.forceFullCalc = True
    stream = io.BytesIO()
    wb.save(stream)
    raw = stream.getvalue()
    roundtrip = _load(raw)
    _requirements(roundtrip, spec)
    _verify(wb, roundtrip)
    folder = Path(folder)
    if folder.is_symlink():
        raise OSError("unsafe_output_directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / spec["name"]
    handle = path.open("x+b")
    try:
        with handle:
            handle.write(raw)
            handle.flush()
            handle.seek(0)
            if handle.read() != raw:
                raise OSError("file_roundtrip_failed")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"name": path.name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


if __name__ == "__main__":
    try:
        payload = sys.stdin.buffer.read(8 * 1024**2 + 1)
        _need(len(payload) <= 8 * 1024**2, "request_too_large")
        data = execute(_json(payload.decode("utf-8")))
        out = json.dumps({"ok": True, "result": data}, ensure_ascii=False, allow_nan=False)
        _need(len(out.encode("utf-8")) <= 256 * 1024, "response_too_large_read_smaller_range")
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        out = json.dumps({"ok": False, "error": str(exc)[:180] or "invalid_xlsx_request"})
    sys.stdout.buffer.write((out + "\n").encode("utf-8"))
