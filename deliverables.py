"""Single-file structural acceptance for submit.answer. No model code is run."""
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re

_FIELDS = {"text": set(), "json": {"required_keys"}, "csv": {"columns", "min_rows"},
           "xlsx": {"sheets", "required_cells", "required_ranges"}}
_FUNCS = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
_ADDR = re.compile(r"([A-Za-z]{1,3})([1-9][0-9]{0,6})")
_MAX_BYTES = 4 * 1024 * 1024
_MAX_CELLS = 100_000


def _need(ok, reason="invalid_delivery"):
    if not ok:
        raise ValueError(reason)


def _label(x):
    return isinstance(x, str) and x.strip() and not _CONTROL.search(x)


def _names(values, *, sheet=False):
    _need(isinstance(values, list) and all(_label(x) for x in values), "invalid_names")
    if sheet:
        _need(all(len(x.encode("utf-16-le")) <= 62 and not re.search(r"[\\/*?:\[\]\r\n\t]", x)
                  and not x.startswith("'") and not x.endswith("'") for x in values),
              "invalid_sheet_name")
    _need(len({v.casefold() if sheet else v for v in values}) == len(values), "duplicate_names")
    return list(values)


def _cell(s):
    m = _ADDR.fullmatch(s)
    _need(m, "invalid_cell")
    col = 0
    for c in m[1].upper():
        col = 26 * col + ord(c) - 64
    row = int(m[2])
    _need(col <= 16384 and row <= 1048576, "invalid_cell")
    return row, col


def _box(s):
    parts = s.split(":")
    _need(len(parts) == 2, "invalid_range")
    (a, b), (c, d) = map(_cell, parts)
    _need(a <= c and b <= d, "reversed_range")
    return a, b, c, d


def normalize(spec):
    """Normalize public requirements. None means no file contract."""
    if spec is None:
        return None
    _need(isinstance(spec, dict), "invalid_file_spec")
    kind, name = spec.get("type"), spec.get("name")
    _need(isinstance(kind, str) and kind in _FIELDS, "invalid_file_type")
    _need(set(spec) <= {"type", "name"} | _FIELDS[kind], "unknown_file_field")
    exts = {"txt", "md", "text"} if kind == "text" else {kind}
    _need(isinstance(name, str) and re.fullmatch(r"[\w][\w .()（）-]*\.[a-zA-Z]+", name)
          and ".." not in name and len(name.encode("utf-8")) <= 240
          and name.rsplit(".", 1)[1].lower() in exts
          and not re.fullmatch(r"CON|AUX|NUL|PRN|(?:COM|LPT)[0-9¹²³]", name.split(".")[0].rstrip().upper()),
          "unsafe_filename")
    out = {"type": kind, "name": name}
    if kind == "csv":
        out["columns"] = _names(spec.get("columns", []))
        n = spec.get("min_rows", 1)
        _need(type(n) is int and n >= 0, "invalid_min_rows")
        out["min_rows"] = n
    if kind == "json":
        out["required_keys"] = _names(spec.get("required_keys", []))
    if kind == "xlsx":
        sheets = _names(spec.get("sheets", []), sheet=True)
        out["sheets"] = sheets
        budget = _MAX_CELLS
        for key in ("required_cells", "required_ranges"):
            mapping = spec.get(key, {})
            _need(isinstance(mapping, dict), "invalid_sheet_requirements")
            out[key] = {}
            for sheet in _names(list(mapping), sheet=True):
                if sheet not in sheets:
                    sheets.append(sheet)
                refs = _names(mapping[sheet])
                for ref in refs:
                    if key == "required_cells":
                        _cell(ref)
                        budget -= 1
                    else:
                        a, b, c, d = _box(ref)
                        budget -= (c-a+1) * (d-b+1)
                    _need(budget >= 0, "too_many_required_cells")
                out[key][sheet] = [x.upper() for x in refs]
                _names(out[key][sheet])
        _names(sheets, sheet=True)
    return out


def require_runtime(spec):
    if spec and spec["type"] == "xlsx":
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            raise RuntimeError("XLSX requires requirements-xlsx.txt") from None


def instruction(spec):
    spec = normalize(spec)
    if spec is None:
        return ""
    fmt = {
        "text": "提交文件正文。",
        "json": "提交非空 JSON 对象或数组的原始序列化文本。指定 required_keys 时须为含这些顶层键的对象。",
        "csv": "提交含表头的逗号分隔原文，表头按 columns 指定顺序，min_rows 不含表头。只用静态值。",
        "xlsx": ('提交 JSON 文本 {"sheets":{"表名":[[单元格值,...],...]}}，每个二维数组从 A1 开始。'
                 '允许字符串、数字、布尔值和 null。指定单元格及范围内每格须非空。'
                 '公式只允许同表 A1 引用、四则、括号和 SUM/AVERAGE/MIN/MAX/COUNT，可在函数内引用范围。')
    }
    return ("\n文件交付要求。用 submit 的 answer 字符串字段交付完整内容，系统按清单生成文件。"
            "不要提供代码围栏、下载地址、路径或 Base64。"
            + fmt[spec["type"]] + "\n" + json.dumps(spec, ensure_ascii=False, separators=(",", ":")))


def _json(s):
    def unique(items):
        result = dict(items)
        _need(len(result) == len(items))
        return result

    try:
        obj = json.loads(s, object_pairs_hook=unique)
        json.dumps(obj, allow_nan=False, ensure_ascii=False).encode("utf-8")
        return obj
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("invalid_json") from None


def _csv(s, spec):
    try:
        it = csv.reader(io.StringIO(s, newline=""), strict=True)
        header = next(it, [])
        _need(header and _names(header) and (not spec["columns"] or header == spec["columns"]),
              "invalid_csv_header")
        n = 0
        for row in _prepend(header, it):
            _need(len(row) == len(header) and any(x.strip() for x in row), "invalid_csv_row")
            for value in row:
                v = value.strip().lstrip("\ufeff").lstrip()
                if v.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
                    _need(re.fullmatch(r"[+-](?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?", v),
                          "unsafe_csv_cell")
            n += 1
        _need(n - 1 >= spec["min_rows"], "missing_csv_rows")
    except csv.Error:
        raise ValueError("invalid_csv") from None


def _prepend(x, it):
    yield x
    yield from it


# A small grammar rather than an expression evaluator. No links, sheet qualifiers,
# strings, names, DDE, macros or functions other than the five aggregates.
_TOKEN = re.compile(r"\s*(\$?[A-Za-z]{1,3}\$?[1-9][0-9]*|[A-Za-z]+|[0-9]+(?:\.[0-9]+)?|[()+*/:,-])")


def _formula(s):
    _need(len(s) <= 8192, "formula_too_long")
    tokens, pos, idx = [], 1, 0
    while pos < len(s):
        m = _TOKEN.match(s, pos)
        _need(m, "unsafe_formula")
        tokens.append(m[1].replace("$", "").upper())
        pos = m.end()
    tokens.extend(["", "", ""])

    def take(expected=None):
        nonlocal idx
        token = tokens[idx]
        _need(token and (expected is None or token == expected), "invalid_formula")
        idx += 1
        return token

    def atom(depth):
        _need(depth <= 64, "formula_depth")
        if tokens[idx] in ("+", "-"):
            take()
        t = take()
        if t == "(":
            expr(depth+1)
            take(")")
        elif t in _FUNCS:
            take("(")
            while True:
                if tokens[idx+1] == ":":
                    _box(take() + take(":") + take())
                else:
                    expr(depth+1)
                if tokens[idx] != ",":
                    break
                take(",")
            take(")")
        elif not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", t):
            _cell(t)

    def expr(depth):
        atom(depth)
        while tokens[idx] in ("+", "-", "*", "/"):
            take()
            atom(depth)

    expr(0)
    _need(not tokens[idx], "invalid_formula")


def _present(v):
    return v is not None and (not isinstance(v, str) or bool(v.strip()))


def _xlsx(obj, spec):
    import openpyxl
    _need(isinstance(obj, dict) and set(obj) == {"sheets"}, "invalid_workbook")
    tables = obj["sheets"]
    _need(isinstance(tables, dict) and 0 < len(tables) <= 256, "invalid_workbook")
    names = _names(list(tables), sheet=True)
    _need(set(spec["sheets"]) <= set(names), "missing_sheet")
    book = openpyxl.Workbook()
    book.remove(book.active)
    cells = 0
    for name, rows in tables.items():
        _need(isinstance(rows, list) and 0 < len(rows) <= _MAX_CELLS, "invalid_sheet_rows")
        sheet = book.create_sheet(name)
        populated = False
        for i, row in enumerate(rows, 1):
            _need(isinstance(row, list) and len(row) <= 16384, "invalid_sheet_row")
            cells += len(row)
            _need(cells <= _MAX_CELLS, "too_many_cells")
            for j, val in enumerate(row, 1):
                if not _present(val):
                    continue
                _need(type(val) in (str, int, float, bool), "invalid_cell_value")
                if isinstance(val, str):
                    _need(len(val) <= 32767 and not _CONTROL.search(val), "invalid_cell_text")
                    if val.startswith("="):
                        _formula(val)
                elif type(val) is int:
                    _need(abs(val) < 10**16, "large_integer_use_text")
                elif type(val) is float:
                    _need(math.isfinite(val), "nonfinite_cell")
                sheet.cell(i, j, val)
                populated = True
        _need(populated, "empty_sheet")
        for ref in spec["required_cells"].get(name, []):
            _need(_present(sheet.cell(*_cell(ref)).value), "missing_cell")
        for ref in spec["required_ranges"].get(name, []):
            a, b, c, d = _box(ref)
            _need(all(_present(sheet.cell(i, j).value) for i in range(a, c+1)
                      for j in range(b, d+1)), "incomplete_range")
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


def _verify_xlsx(raw, obj):
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(raw), data_only=False, keep_links=False)
    try:
        if book.sheetnames != list(obj["sheets"]):
            raise RuntimeError("xlsx_roundtrip_failed")
        for name, rows in obj["sheets"].items():
            sheet = book[name]
            for i, row in enumerate(rows, 1):
                for j, v in enumerate(row, 1):
                    if _present(v):
                        saved = sheet.cell(i, j)
                        if (saved.value != v and not (type(v) is float and
                                isinstance(saved.value, (float, int)) and math.isclose(saved.value, v,
                                rel_tol=1e-14))) or (saved.data_type == "f") != (
                                isinstance(v, str) and v.startswith("=")):
                            raise RuntimeError("xlsx_roundtrip_failed")
    finally:
        book.close()


def _validate_text(spec, text):
    if spec["type"] == "csv":
        _csv(text, spec)
    elif spec["type"] == "json":
        obj = _json(text)
        _need(isinstance(obj, (dict, list)) and obj, "invalid_json_root")
        keys = spec["required_keys"]
        _need(not keys or (isinstance(obj, dict) and set(keys) <= set(obj)), "missing_json_keys")


def validate_and_save(spec, answer, folder):
    """Validate before creation, create exclusively, verify readback, return metadata."""
    spec = normalize(spec)
    _need(spec is not None, "missing_file_spec")
    require_runtime(spec)
    _need(_label(answer), "empty_or_invalid_answer")
    answer = answer.removeprefix("\ufeff")
    _need(answer.strip() and not answer.lstrip().startswith(("```", "~~~")), "invalid_file_content")
    data = answer.encode("utf-8")
    _need(len(data) <= _MAX_BYTES, "file_too_large")
    if spec["type"] == "xlsx":
        obj = _json(answer)
        data = _xlsx(obj, spec)
    else:
        _validate_text(spec, answer)
    folder = Path(folder)
    if folder.is_symlink():
        raise OSError("unsafe_output_directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / spec["name"]
    handle = path.open("x+b")
    try:
        with handle:
            handle.write(data)
            handle.flush()
            handle.seek(0)
            saved = handle.read()
        if data != saved:
            raise OSError("file_roundtrip_failed")
        if spec["type"] == "xlsx":
            _verify_xlsx(saved, obj)
        else:
            _validate_text(spec, saved.decode("utf-8"))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"name": path.name, "bytes": len(saved), "sha256": hashlib.sha256(saved).hexdigest()}
