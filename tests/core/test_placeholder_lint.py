"""Placeholders may never fake success.

Every class decorated with ``@placeholder(...)`` anywhere in the ``rsg`` package must:
  * never ``return True`` and never produce a SUCCEEDED outcome / ``Outcome.succeeded``;
  * visibly fail closed: mention ``NotConfigured``, ``NotImplementedError`` or an
    UNAVAILABLE status somewhere in its body.
Also: heavyweight ML stacks (torch, onnxruntime, tensorflow, jax) are never imported at
module top level anywhere in the package (they are optional and lazily imported).
"""

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[2] / "rsg"
HEAVY = ("torch", "onnxruntime", "tensorflow", "jax", "transformers")


def _is_placeholder_decorator(dec: ast.expr) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    return (isinstance(target, ast.Name) and target.id == "placeholder") or (
        isinstance(target, ast.Attribute) and target.attr == "placeholder"
    )


def placeholder_violations(source: str, filename: str = "<src>") -> list[str]:
    tree = ast.parse(source, filename)
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or not any(_is_placeholder_decorator(d) for d in node.decorator_list):
            continue
        body_src = ast.get_source_segment(source, node) or ""
        for sub in ast.walk(node):
            if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Constant) and sub.value.value is True:
                problems.append(f"{filename}:{node.name}: returns True")
            if isinstance(sub, ast.Attribute) and sub.attr in ("SUCCEEDED", "succeeded"):
                problems.append(f"{filename}:{node.name}: produces a success ({sub.attr})")
            if isinstance(sub, ast.Constant) and sub.value == "succeeded":
                problems.append(f"{filename}:{node.name}: produces a success string")
        if not any(tok in body_src for tok in ("NotConfigured", "NotImplementedError", "UNAVAILABLE", "unavailable")):
            problems.append(f"{filename}:{node.name}: does not fail closed (no NotConfigured / UNAVAILABLE)")
    return problems


def test_linter_catches_fake_success():
    bad = (
        "from rsg.core.availability import placeholder\n"
        "@placeholder('x', 'set y')\n"
        "class Fake:\n"
        "    def ready(self):\n"
        "        return True\n"
        "    def run(self, call):\n"
        "        return Outcome.succeeded(call, [])\n"
    )
    probs = placeholder_violations(bad)
    assert any("returns True" in p for p in probs) and any("success" in p for p in probs)
    assert any("fail closed" in p for p in probs)
    good = (
        "@placeholder('arbiter.jev', 'set models.jev_endpoint')\n"
        "class JevArbiter:\n"
        "    def choose(self):\n"
        "        raise NotConfigured('arbiter.jev', 'set models.jev_endpoint')\n"
    )
    assert placeholder_violations(good) == []


def test_no_placeholder_in_package_fakes_success():
    problems: list[str] = []
    for path in PKG.rglob("*.py"):
        problems += placeholder_violations(path.read_text(encoding="utf-8"), str(path.relative_to(PKG.parent)))
    assert problems == []


def test_heavy_ml_imports_are_lazy():
    offenders = []
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:  # module top level only
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                if n.split(".")[0] in HEAVY:
                    offenders.append(f"{path.relative_to(PKG.parent)}: {n}")
    assert offenders == []
