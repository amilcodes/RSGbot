"""Safe evaluation of the formula strings stored in facts.

Several core facts carry their number as a formula, not a constant:

    fall.damage_formula              "floor(d - 3)"
    dragon.perch_probability         "1/(3 + c)"
    difficulty.easy_mob_damage_rule  "min(D, D/2 + 1)"
    explosion.formula                "impact = (1 - d/(2P)) * exposure; damage = 7 * P * (impact^2 + impact) + 1"

The simulator evaluates the fact text itself (so a corrected fact changes the
simulation), never a re-typed copy. The grammar is deliberately tiny: numbers, names,
``+ - * / ^`` (``^`` is power), parentheses, implicit multiplication of a number and a
name (``2P``), the functions ``floor ceil min max abs sqrt``, and ``;``-separated
assignments whose last assigned (or bare) expression is the result. Anything else is
refused with :class:`FormulaError`, so a fact can never execute code.
"""

import ast
import math
import re
from functools import lru_cache
from typing import Callable, Mapping

__all__ = ["FormulaError", "compile_formula", "evaluate"]

_FUNCS: dict[str, Callable[..., float]] = {
    "floor": math.floor,
    "ceil": math.ceil,
    "min": min,
    "max": max,
    "abs": abs,
    "sqrt": math.sqrt,
}

_IMPLICIT_MUL = re.compile(r"(\d)\s*([A-Za-z_(])")
_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)


class FormulaError(ValueError):
    """The formula text is outside the supported grammar or misses a variable."""


def _normalise(text: str) -> str:
    out = text.replace("^", "**")
    # "2P" -> "2*P", "2(" -> "2*(" ; leaves "1e3" style floats alone because the
    # pattern requires a letter that starts a name and e-notation is not used in facts.
    return _IMPLICIT_MUL.sub(r"\1*\2", out)


def _check(node: ast.AST, names: set[str]) -> None:
    if isinstance(node, ast.Expression):
        _check(node.body, names)
    elif isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BINOPS):
            raise FormulaError(f"operator {type(node.op).__name__} not allowed")
        _check(node.left, names)
        _check(node.right, names)
    elif isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.UAdd, ast.USub)):
            raise FormulaError("only unary + and - are allowed")
        _check(node.operand, names)
    elif isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS or node.keywords:
            raise FormulaError("only floor/ceil/min/max/abs/sqrt calls are allowed")
        for a in node.args:
            _check(a, names)
    elif isinstance(node, ast.Name):
        names.add(node.id)
    elif isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise FormulaError("only numeric constants are allowed")
    else:
        raise FormulaError(f"syntax {type(node).__name__} not allowed")


class CompiledFormula:
    """A parsed formula: a list of ``(target, code)`` steps; the last target is the result."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.steps: list[tuple[str | None, object]] = []
        self.inputs: set[str] = set()
        assigned: set[str] = set()
        parts = [p.strip() for p in _normalise(text).split(";") if p.strip()]
        if not parts:
            raise FormulaError("empty formula")
        for part in parts:
            target: str | None = None
            expr = part
            m = re.match(r"^([A-Za-z_][A-Za-z_0-9]*)\s*=(?!=)\s*(.+)$", part)
            if m:
                target, expr = m.group(1), m.group(2)
                if target in _FUNCS:
                    raise FormulaError(f"cannot assign to function name {target!r}")
            try:
                tree = ast.parse(expr, mode="eval")
            except SyntaxError as exc:
                raise FormulaError(f"cannot parse {expr!r}: {exc.msg}") from exc
            used: set[str] = set()
            _check(tree, used)
            self.inputs |= {n for n in used if n not in assigned and n not in _FUNCS}
            code = compile(tree, f"<formula {text!r}>", "eval")
            self.steps.append((target, code))
            if target:
                assigned.add(target)

    def __call__(self, **variables: float) -> float:
        missing = self.inputs - variables.keys()
        if missing:
            raise FormulaError(f"formula {self.text!r} needs variables {sorted(missing)}")
        env: dict[str, object] = {"__builtins__": {}}
        env.update(_FUNCS)
        env.update({k: float(v) for k, v in variables.items()})
        result: object = None
        for target, code in self.steps:
            result = eval(code, env)  # noqa: S307 - AST whitelisted above; no builtins
            if target:
                env[target] = result
        if not isinstance(result, (int, float)):
            raise FormulaError(f"formula {self.text!r} did not produce a number")
        return float(result)


@lru_cache(maxsize=256)
def compile_formula(text: str) -> CompiledFormula:
    """Parse once (cached by text)."""
    return CompiledFormula(text)


def evaluate(text: str, variables: Mapping[str, float] | None = None, **kw: float) -> float:
    """Evaluate ``text`` with the given variables. Raises :class:`FormulaError` on bad input."""
    vals = dict(variables or {})
    vals.update(kw)
    return compile_formula(text)(**vals)
