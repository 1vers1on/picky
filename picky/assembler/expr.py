"""Bounded PIC assembler expressions, parsed without Python eval.

Precedence follows gpasm, including its single precedence group for &, |, ^.
"""

from __future__ import annotations

import re
from functools import lru_cache


class ExpressionError(ValueError):
    pass


class UndefinedSymbol(ExpressionError):
    def __init__(self, name):
        self.name = name
        super().__init__(f"undefined symbol {name!r}")


_TOKEN = re.compile(r"\s*(?:([bBoOdDhHaA]'(?:\\.|[^'\\])*')|('(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")|"
                    r"(\.[0-9]+|[0-9][0-9a-zA-Z]*)|"
                    r"([A-Za-z_?.][A-Za-z_0-9?.]*|\$)|"
                    r"(<<|>>|<=|>=|==|!=|&&|\|\||[()+\-*/%~!<>&^|]))")
_PREC = {"||": 1, "&&": 2, "&": 3, "|": 3, "^": 3,
         "==": 4, "!=": 4, "<": 5, ">": 5, "<=": 5, ">=": 5,
         "<<": 6, ">>": 6, "+": 7, "-": 7, "*": 8, "/": 8, "%": 8}


def string_value(text):
    if len(text) < 2 or text[0] not in "\"'" or text[-1] != text[0]:
        raise ExpressionError("expected a quoted string")
    s, out, i = text[1:-1], [], 0
    escapes = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\", "'": "'", '"': '"'}
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 1
            if i == len(s):
                raise ExpressionError("unterminated string escape")
            c = s[i]
            if c == "x":
                digits = s[i + 1:i + 3]
                if len(digits) != 2 or not all(d in "0123456789abcdefABCDEF" for d in digits):
                    raise ExpressionError("expected two hex digits after \\x")
                c = chr(int(digits, 16))
                i += 2
            elif c in escapes:
                c = escapes[c]
            else:
                raise ExpressionError(f"unsupported escape \\{c}")
        if ord(c) > 255:
            raise ExpressionError("strings must contain byte values (0..255)")
        out.append(c)
        i += 1
    return "".join(out)


def _number(token, radix):
    try:
        if len(token) > 256:
            raise ExpressionError("numeric literal is too large")
        if len(token) >= 3 and token[1] == "'":
            prefix = token[0].lower()
            if prefix == "a":
                value = string_value(token[1:])
                if len(value) != 1:
                    raise ExpressionError("character literal must contain one byte")
                return ord(value)
            return int(token[2:-1], {"b": 2, "o": 8, "d": 10, "h": 16}[prefix])
        if token[0] in "\"'":
            value = string_value(token)
            if len(value) != 1:
                raise ExpressionError("character expression must contain one byte")
            return ord(value)
        if token.startswith("."):
            return int(token[1:], 10)
        if token.lower().startswith(("0x", "0o")) or re.fullmatch(r"0[bB][01]+", token):
            return int(token, 0)
        return int(token, radix)
    except (ValueError, KeyError) as exc:
        if isinstance(exc, ExpressionError):
            raise
        raise ExpressionError(f"invalid base-{radix} literal {token!r}") from exc


@lru_cache(maxsize=4096)
def parse(text, radix=16):
    if len(text) > 4096:
        raise ExpressionError("expression exceeds 4096 characters")
    tokens, pos = [], 0
    text = text.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:
            raise ExpressionError(f"unexpected character at column {pos + 1}: {text[pos:pos + 16]!r}")
        group = next(i for i, value in enumerate(match.groups(), 1) if value is not None)
        value = match.group(group)
        tokens.append(("number", _number(value, radix)) if group <= 3 else
                      ("name", value) if group == 4 else ("op", value))
        pos = match.end()
    if not tokens:
        raise ExpressionError("missing expression")
    if len(tokens) > 512:
        raise ExpressionError("too many tokens in expression")
    cursor = 0

    def expression(minimum=0):
        nonlocal cursor
        if cursor >= len(tokens):
            raise ExpressionError("incomplete expression")
        kind, value = tokens[cursor]
        cursor += 1
        if value == "(":
            node = expression()
            if cursor >= len(tokens) or tokens[cursor][1] != ")":
                raise ExpressionError("missing closing parenthesis")
            cursor += 1
        elif value in ("+", "-", "~", "!") or (kind == "name" and value.upper() in ("LOW", "HIGH", "UPPER")):
            node = ("unary", value.upper(), expression(9))
        elif kind == "name" and value.upper() == "DEFINED":
            if cursor + 2 >= len(tokens) or tokens[cursor][1] != "(" or tokens[cursor + 2][1] != ")":
                raise ExpressionError("expected defined(symbol)")
            node = ("defined", tokens[cursor + 1][1])
            cursor += 3
        elif kind in ("number", "name"):
            node = (kind, value)
        else:
            raise ExpressionError(f"unexpected token {value!r}")
        while cursor < len(tokens):
            op = tokens[cursor][1]
            precedence = _PREC.get(op, -1)
            if precedence < minimum:
                break
            cursor += 1
            node = ("binary", op, node, expression(precedence + 1))
        return node

    try:
        result = expression()
    except RecursionError as exc:
        raise ExpressionError("expression nesting is too deep") from exc
    if cursor != len(tokens):
        raise ExpressionError(f"unexpected token {tokens[cursor][1]!r}")
    return result


def evaluate(text, lookup, *, pc=0, radix=16, defined=None):
    def visit(node):
        kind, value, *rest = node
        if kind == "number":
            return value
        if kind == "name":
            return pc if value == "$" else lookup(value)
        if kind == "defined":
            return int(bool(defined and defined(value)))
        left = visit(rest[0])
        if kind == "unary":
            if value == "+": result = left
            elif value == "-": result = -left
            elif value == "~": result = ~left
            elif value == "!": result = int(not left)
            else: result = (left >> {"LOW": 0, "HIGH": 8, "UPPER": 16}[value]) & 255
        else:
            if value == "&&" and not left: return 0
            if value == "||" and left: return 1
            right = visit(rest[1])
            if value in ("<<", ">>") and not 0 <= right <= 1024:
                raise ExpressionError("shift count must be in 0..1024")
            if value in ("/", "%"):
                if right == 0:
                    raise ExpressionError("division by zero")
                q = (abs(left) // abs(right)) * (-1 if (left < 0) != (right < 0) else 1)
                result = q if value == "/" else left - q * right
            elif value == "+": result = left + right
            elif value == "-": result = left - right
            elif value == "*": result = left * right
            elif value == "<<": result = left << right
            elif value == ">>": result = left >> right
            elif value == "&": result = left & right
            elif value == "|": result = left | right
            elif value == "^": result = left ^ right
            elif value == "==": result = int(left == right)
            elif value == "!=": result = int(left != right)
            elif value == "<": result = int(left < right)
            elif value == ">": result = int(left > right)
            elif value == "<=": result = int(left <= right)
            elif value == ">=": result = int(left >= right)
            elif value == "&&": result = int(bool(left and right))
            elif value == "||": result = int(bool(left or right))
            else: raise ExpressionError(f"unknown operator {value}")
        if abs(result).bit_length() > 1024:
            raise ExpressionError("expression exceeds 1024-bit arithmetic limit")
        return result

    try:
        return visit(parse(text, radix))
    except RecursionError as exc:
        raise ExpressionError("expression nesting is too deep") from exc
