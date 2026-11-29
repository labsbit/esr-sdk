"""Pure rules of docs/contracts.md §8: variable names (§8.1), the .env format
(§8.3) and type coercion (§8.4). No I/O. The fixtures in sdk/conformance decide
what is right; the other libraries implement exactly the same rules.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

# ---------------------------------------------------------------- names (§8.1)

_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LOWER = "abcdefghijklmnopqrstuvwxyz"
_DIGIT = "0123456789"
_TO_UPPER = str.maketrans(_LOWER, _UPPER)


def variable_name(field: str) -> str:
    """`database_url`, `databaseUrl` and `DatabaseURL` are all `DATABASE_URL`.

    Only ASCII letters take part in word splitting and upper-casing; anything
    else is kept as it is (give such fields an explicit variable name).
    """
    words: list[str] = []
    cur = ""
    for i, c in enumerate(field):
        if c in "_-":
            if cur:
                words.append(cur)
                cur = ""
            continue
        if cur and c in _UPPER:
            prev = field[i - 1]
            nxt = field[i + 1] if i + 1 < len(field) else ""
            if prev in _LOWER or prev in _DIGIT or (prev in _UPPER and nxt != "" and nxt in _LOWER):
                words.append(cur)
                cur = ""
        cur += c
    if cur:
        words.append(cur)
    return "_".join(words).translate(_TO_UPPER)


# ---------------------------------------------------------------- .env (§8.3)

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EXPORT = re.compile(r"export[ \t]+")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
_BLANK = " \t"


def parse_dotenv(text: str) -> tuple[dict[str, str], list[int]]:
    """Returns the values and the 1-based numbers of the invalid lines."""
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    starts: list[int] = []
    pos = 0
    for line in lines:
        starts.append(pos)
        pos += len(line) + 1

    values: dict[str, str] = {}
    invalid: list[int] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        lineno = i + 1
        s = line.lstrip(_BLANK)
        if s == "" or s.startswith("#"):
            i += 1
            continue
        m = _EXPORT.match(s)
        if m:
            s = s[m.end():]
        m = _KEY.match(s)
        if not m:
            invalid.append(lineno)
            i += 1
            continue
        key = m.group(0)
        rest = s[m.end():].lstrip(_BLANK)
        if not rest.startswith("="):
            invalid.append(lineno)
            i += 1
            continue
        rest = rest[1:]
        stripped = rest.lstrip(_BLANK)
        if stripped[:1] in ('"', "'"):
            quote = stripped[0]
            # Offset in `text` of the character behind the opening quote.
            j = starts[i] + (len(line) - len(stripped)) + 1
            out: list[str] = []
            closed = False
            while j < len(text):
                c = text[j]
                if quote == '"' and c == "\\" and j + 1 < len(text):
                    n = text[j + 1]
                    out.append(_ESCAPES[n] if n in _ESCAPES else "\\" + n)
                    j += 2
                    continue
                if c == quote:
                    closed = True
                    break
                out.append(c)
                j += 1
            if not closed:
                invalid.append(lineno)
                i += 1
                continue
            eol = text.find("\n", j)
            if eol == -1:
                eol = len(text)
            tail = text[j + 1:eol].lstrip(_BLANK)
            if tail != "" and not tail.startswith("#"):
                invalid.append(lineno)
                i += 1
                continue
            values[key] = "".join(out)
            i = text.count("\n", 0, j) + 1  # the line after the closing quote
            continue
        cut = len(rest)
        for k, c in enumerate(rest):
            if c == "#" and k > 0 and rest[k - 1] in _BLANK:
                cut = k
                break
        values[key] = rest[:cut].strip(_BLANK)
        i += 1
    return values, invalid


# ---------------------------------------------------------------- coercion (§8.4)

TYPES = ("str", "int", "float", "bool", "list[str]", "list[int]", "list[float]", "list[bool]", "json")

_WS = " \t\n\r"
_INT = re.compile(r"[+-]?[0-9]+\Z")
_FLOAT = re.compile(r"[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?\Z")
_TRUE = frozenset(("1", "true", "t", "yes", "y", "on"))
_FALSE = frozenset(("0", "false", "f", "no", "n", "off"))
_INT_MIN, _INT_MAX = -(2**63), 2**63 - 1


class Invalid(Exception):
    """The string cannot be coerced to the type. Carries nothing: values are
    never put into messages."""


def _json_constant(_: str) -> Any:
    raise Invalid()


def _json_float(text: str) -> float:
    v = float(text)
    if math.isinf(v):
        raise Invalid()
    return v


def _json_int(text: str) -> int:
    v = int(text)
    try:
        float(v)
    except OverflowError:
        raise Invalid() from None
    return v


def _parse_json(text: str) -> Any:
    """Strict JSON; numbers that do not fit a double are invalid."""
    try:
        return json.loads(text, parse_constant=_json_constant, parse_float=_json_float, parse_int=_json_int)
    except Invalid:
        raise
    except (ValueError, RecursionError):
        raise Invalid() from None


def _lower_ascii(s: str) -> str:
    return s.translate(str.maketrans(_UPPER, _LOWER))


def coerce(typ: str, s: str) -> Any:
    """Coerce the string `s` to `typ` (one of TYPES) or raise Invalid."""
    if typ == "str":
        return s
    if typ == "int":
        t = s.strip(_WS)
        if not _INT.match(t):
            raise Invalid()
        v = int(t)
        if not _INT_MIN <= v <= _INT_MAX:
            raise Invalid()
        return v
    if typ == "float":
        t = s.strip(_WS)
        if not _FLOAT.match(t):
            raise Invalid()
        f = float(t)
        if math.isinf(f) or math.isnan(f):
            raise Invalid()
        return f
    if typ == "bool":
        t = _lower_ascii(s.strip(_WS))
        if t in _TRUE:
            return True
        if t in _FALSE:
            return False
        raise Invalid()
    if typ == "json":
        return _parse_json(s.strip(_WS))
    if typ.startswith("list[") and typ in TYPES:
        el = typ[5:-1]
        t = s.strip(_WS)
        if t == "":
            return []
        if not t.startswith("["):
            return [coerce(el, part.strip(_WS)) for part in t.split(",")]
        arr = _parse_json(t)
        if not isinstance(arr, list):
            raise Invalid()
        return [_coerce_json_element(el, x) for x in arr]
    raise ValueError(f"unknown type {typ!r}")


def _coerce_json_element(el: str, x: Any) -> Any:
    if isinstance(x, str):
        return coerce(el, x)
    if isinstance(x, bool):
        if el != "bool":
            raise Invalid()
        return x
    if isinstance(x, int):
        if el == "int":
            if not _INT_MIN <= x <= _INT_MAX:
                raise Invalid()
            return x
        if el == "float":
            return float(x)  # cannot overflow: _json_int checked
        raise Invalid()
    if isinstance(x, float):
        if el == "float":
            return x
        if el == "int" and x == math.floor(x) and abs(x) < 2**53:
            return int(x)
        raise Invalid()
    raise Invalid()
