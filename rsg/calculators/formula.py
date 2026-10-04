"""A tiny, safe evaluator for the formula strings stored in the fact base.

Several 1.16.1 facts carry a formula rather than a number, for example

* ``explosion.formula``: ``impact = (1 - d/(2P)) * exposure; damage = 7 * P * (impact^2 + impact) + 1``
* ``difficulty.easy_mob_damage_rule``: ``min(D, D/2 + 1)``
* ``fall.damage_formula``: ``floor(d - 3)``
* ``dragon.perch_probability``: ``1/(3 + c)``

The calculators evaluate these strings directly, so a validation overlay that corrects a
formula changes the calculator output without a code change. The grammar is deliberately
small: numbers, bound names, ``+ - * / ^`` (``^`` is power), unary minus, parentheses,
implicit multiplication of a number and a name or parenthesis (``2P`` is ``2*P``), the
functions in :data:`ALLOWED_FUNCTIONS`, and ``;``-separated assignments ``name = expr``.
Anything else (attribute access, subscripts, comparisons, lambdas, unknown names) is
refused with :class:`FormulaError`. Nothing is ever passed to ``eval``.
"""

import ast
import math
import re
from dataclasses import dataclass
from typing import Callable, Mapping

ALLOWED_FUNCTIONS: dict[str, Callable[..., float]] = {
    "min": min,
    "max": max,
    "floor": math.floor,
    "ceil": math.ceil,
    "abs": abs,
    "sqrt": math.sqrt,
}

_IMPLICIT_MUL = re.compile(r"(?<![A-Za-z_\d.])(\d+(?:\.\d+)?)\s*([A-Za-z_(])")
_CLOSE_OPEN = re.compile(r"\)\s*\(")
_ASSIGN = re.compile(r"^\s*([A-Za-z_][A-Za-z_0-9]*)\s*=(?!=)\s*(.+)$", re.S)


class FormulaError(ValueError):
    """A fact formula could not be parsed or evaluated safely."""


def _normalise(expr: str) -> str:
    expr = expr.replace("^", "**").replace("×", "*").replace("−", "-")
    expr = _IMPLICIT_MUL.sub(r"\1*\2", expr)
    expr = _CLOSE_OPEN.sub(")*(", expr)
    return expr.strip()


_BINOPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Pow: lambda a, b: a**b,
}


def _check(node: ast.AST, source: str) -> None:
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Expression, ast.Load)):
            continue
        if isinstance(sub, ast.BinOp):
            if type(sub.op) not in _BINOPS:
                raise FormulaError(f"operator {type(sub.op).__name__} not allowed in {source!r}")
        elif isinstance(sub, ast.UnaryOp):
            if not isinstance(sub.op, (ast.USub, ast.UAdd)):
                raise FormulaError(f"unary operator not allowed in {source!r}")
        elif isinstance(sub, ast.Constant):
            if isinstance(sub.value, bool) or not isinstance(sub.value, (int, float)):
                raise FormulaError(f"only numeric constants are allowed in {source!r}")
        elif isinstance(sub, ast.Call):
            if not isinstance(sub.func, ast.Name) or sub.func.id not in ALLOWED_FUNCTIONS or sub.keywords:
                raise FormulaError(f"only {sorted(ALLOWED_FUNCTIONS)} may be called in {source!r}")
        elif isinstance(sub, ast.Name):
            continue
        elif isinstance(sub, (ast.operator, ast.unaryop)):
            continue
        else:
            raise FormulaError(f"{type(sub).__name__} is not allowed in fact formula {source!r}")


def _eval(node: ast.AST, env: Mapping[str, float], funcs: Mapping[str, Callable[..., float]]) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body, env, funcs)
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise FormulaError(f"unbound name {node.id!r}")
        return float(env[node.id])
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env, funcs)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        return float(_BINOPS[type(node.op)](_eval(node.left, env, funcs), _eval(node.right, env, funcs)))
    if isinstance(node, ast.Call):
        assert isinstance(node.func, ast.Name)
        return float(funcs[node.func.id](*[_eval(a, env, funcs) for a in node.args]))
    raise FormulaError(f"cannot evaluate {type(node).__name__}")


@dataclass(frozen=True)
class Formula:
    """A compiled fact formula: zero or more assignments followed by a result."""

    source: str
    steps: tuple[tuple[str, ast.Expression], ...]  # (target name, expression); "" for a bare expression

    @property
    def free_names(self) -> frozenset[str]:
        """Names that must be supplied by the caller (not assigned inside the formula)."""
        assigned: set[str] = set()
        free: set[str] = set()
        for target, expr in self.steps:
            callee_ids = {id(c.func) for c in ast.walk(expr) if isinstance(c, ast.Call)}
            for sub in ast.walk(expr):
                if isinstance(sub, ast.Name) and id(sub) not in callee_ids and sub.id not in assigned:
                    free.add(sub.id)
            if target:
                assigned.add(target)
        return frozenset(free)

    def evaluate(self, env: Mapping[str, float], *, functions: Mapping[str, Callable[..., float]] | None = None) -> dict[str, float]:
        """Evaluate every step. Returns all assigned names plus ``"result"`` (the last value)."""
        funcs = dict(ALLOWED_FUNCTIONS)
        if functions:
            unknown = set(functions) - set(ALLOWED_FUNCTIONS)
            if unknown:
                raise FormulaError(f"cannot override unknown functions {sorted(unknown)}")
            funcs.update(functions)
        scope: dict[str, float] = {k: float(v) for k, v in env.items()}
        out: dict[str, float] = {}
        last = math.nan
        for target, expr in self.steps:
            try:
                last = _eval(expr, scope, funcs)
            except ZeroDivisionError as exc:
                raise FormulaError(f"division by zero evaluating {self.source!r} with {dict(env)}") from exc
            if target:
                scope[target] = last
                out[target] = last
        out["result"] = last
        return out

    def __call__(self, **env: float) -> float:
        return self.evaluate(env)["result"]


def compile_formula(text: str) -> Formula:
    """Parse a fact formula string. Raises :class:`FormulaError` on anything unsafe."""
    if not isinstance(text, str) or not text.strip():
        raise FormulaError("a fact formula must be a non-empty string")
    steps: list[tuple[str, ast.Expression]] = []
    for part in (p for p in text.split(";") if p.strip()):
        m = _ASSIGN.match(part)
        target, body = (m.group(1), m.group(2)) if m else ("", part)
        try:
            tree = ast.parse(_normalise(body), mode="eval")
        except SyntaxError as exc:
            raise FormulaError(f"cannot parse fact formula {text!r}: {exc.msg}") from exc
        _check(tree, text)
        steps.append((target, tree))
    return Formula(source=text, steps=tuple(steps))


def evaluate_formula(text: str, **env: float) -> float:
    """Compile and evaluate ``text`` with ``env``; returns the final value."""
    return compile_formula(text)(**env)
