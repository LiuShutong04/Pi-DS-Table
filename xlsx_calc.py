"""Bounded scalar recalculation for a deliberately small Excel formula subset.

A1 / $A$1, optional sheet qualifier, rectangular aggregate arguments, numbers,
quoted strings, booleans, arithmetic, comparisons and the functions in ARITY.
No dynamic references, named ranges, array semantics, files or external engines.
A new Calculator must be created after edits. Use normal openpyxl worksheets.
Dates return serials in the workbook epoch. Python floats, decimal ROUND and
case-insensitive text equality are a preview, not full Excel compatibility.
"""
from datetime import date, time, timedelta
from decimal import Decimal, ROUND_HALF_UP, ROUND_UP, ROUND_DOWN, localcontext
import math
import operator
import re

from openpyxl.utils.cell import column_index_from_string
from openpyxl.utils.datetime import to_excel

AGG = {"SUM", "COUNT", "MIN", "MAX", "AVERAGE", "AND", "OR"}
ROUNDING = {"ROUND": ROUND_HALF_UP, "ROUNDUP": ROUND_UP, "ROUNDDOWN": ROUND_DOWN}
LOOKUPS = {"INDEX": (2, 3), "MATCH": (3, 3), "VLOOKUP": (4, 4)}
CONDITIONAL = {"COUNTIF": (2, 2), "SUMIF": (2, 3), "COUNTIFS": (2, 254), "SUMIFS": (3, 255)}
ARITY = {**dict.fromkeys(AGG, (1, 255)), "IF": (2, 3), **dict.fromkeys(ROUNDING, (2, 2)),
         **LOOKUPS, **CONDITIONAL, "IFERROR": (2, 2),
         "ABS": (1, 1), "NOT": (1, 1), "TRUE": (0, 0), "FALSE": (0, 0)}
COMPARE = {"=": operator.eq, "<>": operator.ne, "<": operator.lt, "<=": operator.le,
           ">": operator.gt, ">=": operator.ge}
MATH = {"+": operator.add, "-": operator.sub, "*": operator.mul,
        "/": operator.truediv, "^": math.pow}
PREC = {**dict.fromkeys(COMPARE, 1), "+": 2, "-": 2, "*": 3, "/": 3, "^": 4, "%": 5}
NUM = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
ADDR = r"\$?([a-zA-Z]{1,3})\$?([1-9][0-9]{0,6})"
TOKEN = re.compile(
    rf"(?P<ref>(?:(?:'(?:[^']|'')+'|[\w.]+)!)?{ADDR})"
    rf'|(?P<num>{NUM})|(?P<str>"(?:[^"]|"")*")'
    r"|(?P<word>[a-zA-Z]+)|(?P<op><>|<=|>=|[-+*/^%()<>=,:])"
)


def _check(ok, reason="invalid_formula"):
    if not ok:
        raise ValueError(reason)


def _pos(addr):
    m = re.fullmatch(ADDR, addr)
    _check(m, "invalid_cell")
    row, col = int(m[2]), column_index_from_string(m[1])
    _check(row <= 1048576 and col <= 16384, "invalid_cell")
    return row, col


def _finite(n):
    _check(math.isfinite(n), "nonfinite_number")
    return n


def _parse(text, names):
    _check(isinstance(text, str) and text.startswith("=") and len(text) <= 8192)
    _check(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text))
    tokens, pos = [], 1
    while pos < len(text):
        if text[pos] in " \t\r\n":
            pos += 1
            continue
        m = TOKEN.match(text, pos)
        _check(m, "unsupported_token")
        tokens.append((m.lastgroup, m[0]))
        _check(len(tokens) <= 512, "formula_token_limit")
        pos = m.end()
    tokens.append(("end", ""))
    i = 0

    def take(expected=None):
        nonlocal i
        kind, token = tokens[i]
        _check(token and (expected is None or token == expected))
        i += 1
        return kind, token

    def expression(depth=0, precedence=1):
        _check(depth <= 40, "formula_depth")
        kind, token = take()
        if kind == "num":
            left = ("const", _finite(float(token)))
        elif kind == "str":
            left = ("const", token[1:-1].replace('""', '"'))
        elif kind == "ref":
            sheet, _, addr = token.rpartition("!")
            if sheet.startswith("'"):
                sheet = sheet[1:-1].replace("''", "'")
            if sheet:
                _check(len(sheet) <= 31 and not re.search(r"[\[\]:\\/*?\r\n]", sheet),
                       "invalid_sheet_reference")
                _check(names is None or sheet.casefold() in names, "unknown_sheet")
            a, b = _pos(addr)
            left = ("ref", sheet, a, b)
            if tokens[i][1] == ":":
                take(":")
                c, d = _pos(take()[1])
                _check(a <= c and b <= d, "reversed_range")
                _check((c-a+1)*(d-b+1) <= 10000, "range_too_large")
                left = ("range", sheet, a, b, c, d)
        elif token == "(":
            left = expression(depth+1)
            take(")")
        elif token in ("+", "-"):
            arg = expression(depth+1, 6)
            _check(arg[0] != "range", "unsupported_array")
            left = ("unary", token, arg)
        elif kind == "word":
            name = token.upper()
            _check(name in ARITY, "unsupported_function_or_name")
            args = []
            if tokens[i][1] == "(":
                take("(")
                if tokens[i][1] != ")":
                    while True:
                        arg = expression(depth+1)
                        _check(arg[0] != "range" or name in AGG or name in LOOKUPS or
                               name in CONDITIONAL, "unsupported_array")
                        args.append(arg)
                        if tokens[i][1] != ",":
                            break
                        take(",")
                take(")")
            lo, hi = ARITY[name]
            _check(lo <= len(args) <= hi, "function_arity")
            if name in ("COUNTIFS", "SUMIFS"):
                _check(len(args) % 2 == lo % 2, "function_arity")
            left = ("call", name, args)
        else:
            raise ValueError("invalid_formula")
        while PREC.get(tokens[i][1], 0) >= precedence:
            op = take()[1]
            _check(left[0] != "range", "unsupported_array")
            if op == "%":
                left = ("unary", op, left)
            else:
                # Excel exponentiation associates left-to-right.
                right = expression(depth+1, PREC[op]+1)
                _check(right[0] != "range", "unsupported_array")
                left = ("binary", op, left, right)
        return left

    tree = expression()
    _check(not tokens[i][1] and tree[0] != "range", "unsupported_formula")
    return tree


def validate_formula(text, sheet_names=None):
    """Check the complete grammar, including untaken IF branches, without executing."""
    _parse(text, None if sheet_names is None else {s.casefold() for s in sheet_names})


def _number(v):
    if v is None:
        return 0.0
    if isinstance(v, str):
        _check(re.fullmatch(rf"[+-]?{NUM}", v.strip()), "expected_number")
    return _finite(float(v))


def _logical(v):
    if isinstance(v, str):
        _check(v.upper() in ("TRUE", "FALSE"), "expected_boolean")
        return v.upper() == "TRUE"
    return bool(v)


def _compare(op, a, b):
    if a is None:
        a = "" if isinstance(b, str) else False if isinstance(b, bool) else 0
    if b is None:
        b = "" if isinstance(a, str) else False if isinstance(a, bool) else 0
    # Excel's type order is number < text < logical. No locale collation here.
    def rank(v):
        return 2 if isinstance(v, bool) else 1 if isinstance(v, str) else 0
    if rank(a) != rank(b):
        return COMPARE[op](rank(a), rank(b))
    if isinstance(a, str):
        _check(op in ("=", "<>"), "text_order_unsupported")
        a, b = a.casefold(), b.casefold()
    return COMPARE[op](a, b)


def _area(arg):
    if arg[0] == "ref":
        return (*arg[1:], *arg[2:])
    _check(arg[0] == "range", "expected_range")
    return arg[1:]


def _criterion(value):
    op = "="
    if isinstance(value, str):
        _check(not any(c in value for c in "*?~"), "wildcards_unsupported")
        match = re.match(r"<=|>=|<>|<|>|=", value)
        if match:
            op = match[0]
            value = value[len(op):]
        if re.fullmatch(rf"[+-]?{NUM}", value):
            value = _finite(float(value))

    def matches(cell):
        if isinstance(value, (float, int)) and type(cell) not in (int, float, bool):
            return op == "<>"
        return _compare(op, cell, value)
    return matches


class Calculator:
    def __init__(self, workbook):
        self.book = workbook
        self.names = {s.casefold(): s for s in workbook.sheetnames}
        _check(len(self.names) == len(workbook.sheetnames), "ambiguous_sheet")
        self.cache, self.active = {}, set()
        self.remaining = 200000

    def value(self, sheet_name, coordinate):
        """Return bool, number, str or None. Invalid and unsupported cases raise ValueError."""
        _check(isinstance(sheet_name, str) and isinstance(coordinate, str), "invalid_cell")
        try:
            return self._cell(sheet_name, *_pos(coordinate), 0)
        except ZeroDivisionError:
            raise ValueError("division_by_zero") from None
        except (ArithmeticError, RecursionError, TypeError):
            raise ValueError("calculation_error") from None

    def _charge(self, depth, amount=1):
        self.remaining -= amount
        _check(self.remaining >= 0 and depth <= 120, "calculation_limit")

    def _cell(self, sheet, row, col, depth):
        self._charge(depth)
        sheet = self.names.get(sheet.casefold())
        _check(sheet is not None, "unknown_sheet")
        key = (sheet, row, col)
        if key in self.cache:
            return self.cache[key]
        _check(key not in self.active, "circular_reference")
        # A normal ws.cell() call would insert missing cells, changing the template.
        cell = self.book[sheet]._cells.get((row, col))
        if cell is None:
            return None
        v = cell.value
        _check(cell.data_type != "e", "excel_error_cell")
        if cell.data_type == "f":
            _check(isinstance(v, str), "unsupported_formula")
            self._charge(depth, len(v)//8)
            self.active.add(key)
            try:
                v = self._compute(_parse(v, self.names), sheet, depth+1)
                if v is None:
                    v = 0
            finally:
                self.active.remove(key)
        elif isinstance(v, (date, time, timedelta)):
            v = to_excel(v, self.book.epoch)
        _check(v is None or type(v) in (str, int, float, bool), "unsupported_cell_type")
        if type(v) in (float, int):
            v = _finite(float(v))
        self.cache[key] = v
        return v

    def _lookup(self, name, args, sheet, depth, get):
        tab, top, left, bottom, right = _area(args[0 if name == "INDEX" else 1])
        height, width = bottom-top+1, right-left+1

        def at(row, col):
            _check(1 <= row <= height and 1 <= col <= width and
                   row == int(row) and col == int(col), "lookup_out_of_bounds")
            return self._cell(tab or sheet, top+int(row)-1, left+int(col)-1, depth+1)

        if name == "INDEX":
            row = _number(get(args[1]))
            if len(args) == 2 and height == 1:
                return at(1, row)
            _check(len(args) == 3 or width == 1, "expected_column_index")
            return at(row, _number(get(args[2])) if len(args) == 3 else 1)
        _check(get(args[-1]) == 0, "exact_match_only")
        key = get(args[0])
        if isinstance(key, str):
            _check(not any(c in key for c in "*?~"), "wildcards_unsupported")
        if name == "MATCH":
            _check(min(width, height) == 1, "expected_vector")
            for i in range(1, max(height, width)+1):
                if _compare("=", key, at(i, 1) if width == 1 else at(1, i)):
                    return i
        else:
            column = _number(get(args[2]))
            for i in range(1, height+1):
                if _compare("=", key, at(i, 1)):
                    return at(i, column)
        raise ValueError("lookup_not_found")

    def _conditional(self, name, args, sheet, depth, get):
        if name == "SUMIF":
            args = [args[-1] if len(args) == 3 else args[0], *args[:2]]
        offset = int(name.startswith("SUM"))
        areas = [_area(a) for a in args[offset::2]]
        tests = [_criterion(get(a)) for a in args[offset+1::2]]
        total = _area(args[0]) if offset else None
        sizes = {(b-t+1, r-l+1) for _, t, l, b, r in areas + ([total] if total else [])}
        _check(len(sizes) == 1, "range_shape_mismatch")
        height, width = sizes.pop()

        def read(area, i, j):
            tab, top, left, _, _ = area
            return self._cell(tab or sheet, top+i, left+j, depth+1)

        values = []
        for i in range(height):
            for j in range(width):
                if all(test(read(area, i, j)) for test, area in zip(tests, areas)):
                    value = read(total, i, j) if total else 1
                    if type(value) in (int, float):
                        values.append(value)
        return _finite(math.fsum(values))

    def _compute(self, node, sheet, depth):
        self._charge(depth)
        def get(x):
            return self._compute(x, sheet, depth+1)

        kind, name, *args = node
        if kind == "const":
            return name
        if kind == "ref":
            return self._cell(name or sheet, *args, depth+1)
        if kind == "unary":
            v = _number(get(args[0]))
            return -v if name == "-" else v/100 if name == "%" else v
        if kind == "binary":
            a, b = map(get, args)
            if name in COMPARE:
                return _compare(name, a, b)
            a, b = _number(a), _number(b)
            _check(name != "^" or a or b, "zero_to_zero")
            return _finite(MATH[name](a, b))
        _check(kind == "call", "unsupported_array")
        args = args[0]
        if name in LOOKUPS:
            return self._lookup(name, args, sheet, depth, get)
        if name in CONDITIONAL:
            return self._conditional(name, args, sheet, depth, get)
        if name == "IFERROR":
            try:
                return get(args[0])
            except ZeroDivisionError:
                return get(args[1])
            except ValueError as exc:
                if str(exc) not in ("lookup_not_found", "lookup_out_of_bounds", "excel_error_cell",
                                    "expected_number", "division_by_zero"):
                    raise
                return get(args[1])
        if name in ("TRUE", "FALSE"):
            return name == "TRUE"
        if name == "IF":
            if _logical(get(args[0])):
                return get(args[1])
            return get(args[2]) if len(args) == 3 else False
        if name == "NOT":
            return not _logical(get(args[0]))
        if name == "ABS":
            return abs(_number(get(args[0])))
        if name in ROUNDING:
            v, digits = map(lambda x: _number(get(x)), args)
            _check(abs(digits) <= 100, "round_digits_limit")
            with localcontext() as ctx:
                ctx.prec = 420
                return _finite(float(Decimal(str(v)).quantize(
                    Decimal(1).scaleb(-int(digits)), rounding=ROUNDING[name])))

        def items(arg):
            if arg[0] == "range":
                _, tab, a, b, c, d = arg
                for row in range(a, c+1):
                    for col in range(b, d+1):
                        yield self._cell(tab or sheet, row, col, depth+1)
            else:
                yield get(arg)

        nums = []
        logical = name in ("AND", "OR")
        for arg in args:
            for v in items(arg):
                if arg[0] in ("range", "ref") and (
                    v is None or isinstance(v, str) or (isinstance(v, bool) and not logical)
                ):
                    continue
                if name == "COUNT" and isinstance(v, str) and not re.fullmatch(rf"[+-]?{NUM}", v.strip()):
                    continue
                nums.append(_logical(v) if logical else _number(v))
        if name == "COUNT":
            return len(nums)
        if name in ("MIN", "MAX"):
            return (min if name == "MIN" else max)(nums, default=0)
        if logical:
            _check(nums, "empty_logical_range")
            return (all if name == "AND" else any)(nums)
        if name == "AVERAGE":
            return _finite(math.fsum(nums)/len(nums))
        _check(name == "SUM", "unsupported_function")
        return _finite(math.fsum(nums))
