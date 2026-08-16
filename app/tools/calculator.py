"""calculator 工具：自研 tokenizer + 调车场算法，禁用 eval。"""

from __future__ import annotations

import re
from typing import ClassVar

from app.tools.base import Tool, ToolContext, ToolResult

_NUM_RE = re.compile(r"\d+(?:\.\d+)?|\.\d+")
_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2, "%": 2, "//": 2, "**": 3, "u-": 2.5}
_RIGHT_ASSOC = {"**", "u-"}


class _CalcError(ValueError):
    pass


def _tokenize(expr: str) -> list:
    tokens: list = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit() or ch == ".":
            m = _NUM_RE.match(expr, i)
            if not m:
                raise _CalcError(f"位置 {i} 存在非法数字")
            tokens.append(float(m.group()))
            i = m.end()
            continue
        two = expr[i : i + 2]
        if two in {"//", "**"}:
            tokens.append(two)
            i += 2
            continue
        if ch in "+-*/%()":
            tokens.append(ch)
            i += 1
            continue
        raise _CalcError(f"不支持的字符: {ch!r}")
    if not tokens:
        raise _CalcError("表达式为空")
    return tokens


def _shunting_yard(tokens: list) -> list:
    """中缀转后缀（RPN），支持右结合 **、一元负号 u-。"""
    output: list = []
    stack: list = []
    prev: object = None  # None / float / ')' 表示此处应出现二元运算符

    for tok in tokens:
        if isinstance(tok, float):
            output.append(tok)
            prev = "num"
            continue

        if tok == "(":
            stack.append(tok)
            prev = tok
            continue

        if tok == ")":
            while stack and stack[-1] != "(":
                output.append(stack.pop())
            if not stack:
                raise _CalcError("括号不匹配：多余的 )")
            stack.pop()
            prev = ")"
            continue

        # 一元负号：表达式开头、左括号后、运算符后
        if tok == "-" and (prev is None or prev == "(" or prev in _PRECEDENCE):
            tok = "u-"
            stack.append(tok)
            prev = tok  # u- 后应出现操作数，仍视为运算符位置
            continue

        if tok in _PRECEDENCE:
            if prev is None or prev == "(" or prev in _PRECEDENCE:
                raise _CalcError(f"运算符 {tok!r} 位置错误")
            while stack and stack[-1] != "(" and (
                _PRECEDENCE[stack[-1]] > _PRECEDENCE[tok]
                or (
                    _PRECEDENCE[stack[-1]] == _PRECEDENCE[tok]
                    and tok not in _RIGHT_ASSOC
                )
            ):
                output.append(stack.pop())
            stack.append(tok)
            prev = tok
            continue

        raise _CalcError(f"无法识别的 token: {tok!r}")

    while stack:
        top = stack.pop()
        if top == "(":
            raise _CalcError("括号不匹配：多余的 (")
        output.append(top)
    if not output:
        raise _CalcError("表达式为空")
    return output


def _eval_rpn(rpn: list):
    stack: list = []
    for tok in rpn:
        if isinstance(tok, float):
            stack.append(tok)
            continue
        if tok == "u-":
            if not stack:
                raise _CalcError("一元负号缺少操作数")
            stack.append(-stack.pop())
            continue
        if len(stack) < 2:
            raise _CalcError("运算符缺少操作数")
        b = stack.pop()
        a = stack.pop()
        if tok == "+":
            stack.append(a + b)
        elif tok == "-":
            stack.append(a - b)
        elif tok == "*":
            stack.append(a * b)
        elif tok == "/":
            if b == 0:
                raise _CalcError("除数为 0")
            stack.append(a / b)
        elif tok == "%":
            if b == 0:
                raise _CalcError("取模除数为 0")
            stack.append(a % b)
        elif tok == "//":
            if b == 0:
                raise _CalcError("整除除数为 0")
            stack.append(a // b)
        elif tok == "**":
            stack.append(a**b)
        else:
            raise _CalcError(f"不支持的运算符: {tok!r}")
    if len(stack) != 1:
        raise _CalcError("表达式不完整")
    value = stack[0]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def evaluate(expression: str):
    tokens = _tokenize(expression)
    rpn = _shunting_yard(tokens)
    return _eval_rpn(rpn)


class CalculatorTool(Tool):
    name = "calculator"
    description = (
        "计算数学表达式，支持 + - * / % // ** 与括号、小数、一元负号。"
        "例如：1+2*3、(1+2)*3、2**8、7//2。"
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "description": "数学表达式，如 1+2*3"}
        },
        "required": ["expression"],
    }

    def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        expression = str(args.get("expression", "")).strip()
        try:
            result = evaluate(expression)
        except _CalcError as exc:
            return ToolResult.failure(str(exc))
        except Exception as exc:  # noqa: BLE001 - 数值溢出等兜底为 ToolResult
            return ToolResult.failure(f"计算失败: {type(exc).__name__}: {exc}")
        return ToolResult.success({"expression": expression, "result": result})
