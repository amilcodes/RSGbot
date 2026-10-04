"""Static import-graph checks (grow automatically as modules are added).

1. Agent-side packages (rsg.core.guards.AGENT_SIDE_PACKAGES) must never import (at any
   nesting level) a module in AGENT_FORBIDDEN_MODULES: privileged bodies, evaluator,
   validation, training, fact importers, lesson promotion, NBT / RCON libraries.
2. rsg.core depends on no other rsg package and on no network/LLM/ML client.
3. Dependencies point one way: the strategist never imports the supervisor; skills never
   import the supervisor, arbiter, strategist or runner; perception never imports bodies.
"""

import ast
from pathlib import Path

from rsg.core.guards import AGENT_FORBIDDEN_MODULES, AGENT_SIDE_PACKAGES

ROOT = Path(__file__).resolve().parents[2]


def _module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path) -> list[str]:
    mod = _module_name(path)
    pkg_parts = mod.split(".") if path.name == "__init__.py" else mod.split(".")[:-1]
    out: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)] if node.level > 1 else pkg_parts
                prefix = ".".join(base)
                target = f"{prefix}.{node.module}" if node.module else prefix
                out.append(target)
                if not node.module:
                    out += [f"{prefix}.{a.name}" for a in node.names]
            elif node.module:
                out.append(node.module)
                out += [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "import_module":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                out.append(node.args[0].value)
    return out


def _matches(name: str, prefixes) -> str | None:
    for p in prefixes:
        if name == p or name.startswith(p + "."):
            return p
    return None


def _files_of(package: str):
    d = ROOT / Path(*package.split("."))
    if d.is_dir():
        yield from d.rglob("*.py")
    elif d.with_suffix(".py").exists():
        yield d.with_suffix(".py")


def test_agent_side_never_reaches_privileged_modules():
    offenders = []
    for pkg in AGENT_SIDE_PACKAGES:
        for f in _files_of(pkg):
            mod = _module_name(f)
            if _matches(mod, AGENT_FORBIDDEN_MODULES):
                continue  # e.g. rsg.knowledge.importers is itself offline-only
            for imp in _imports(f):
                hit = _matches(imp, AGENT_FORBIDDEN_MODULES)
                if hit:
                    offenders.append(f"{mod} imports {imp}")
    assert offenders == []


def test_core_is_self_contained():
    allowed_third_party = {"numpy", "pydantic", "yaml", "cv2", "annotated_types", "typing_extensions"}
    offenders = []
    for f in _files_of("rsg.core"):
        for imp in _imports(f):
            top = imp.split(".")[0]
            if top == "rsg":
                if not (imp == "rsg" or imp.startswith("rsg.core")):
                    offenders.append(f"{_module_name(f)} -> {imp}")
            elif top in {"anthropic", "openai", "httpx", "websockets", "nbtlib", "mss", "pynput", "torch", "onnxruntime"}:
                offenders.append(f"{_module_name(f)} -> {imp}")
            elif top not in allowed_third_party and not _is_stdlib(top):
                offenders.append(f"{_module_name(f)} -> {imp}")
    assert offenders == []


def _is_stdlib(name: str) -> bool:
    import sys

    return name in sys.stdlib_module_names or name == "__future__"


FORBIDDEN_EDGES = {
    "rsg.strategist": ("rsg.supervisor", "rsg.runner", "rsg.bodies", "rsg.worldmodel"),
    "rsg.llm": ("rsg.supervisor", "rsg.runner", "rsg.bodies"),
    "rsg.skills": ("rsg.supervisor", "rsg.arbiter", "rsg.strategist", "rsg.runner", "rsg.bodies"),
    "rsg.motor": ("rsg.supervisor", "rsg.arbiter", "rsg.strategist", "rsg.runner", "rsg.skills", "rsg.bodies"),
    "rsg.perception": ("rsg.bodies", "rsg.skills", "rsg.supervisor", "rsg.strategist", "rsg.worldmodel"),
    "rsg.worldmodel": ("rsg.bodies", "rsg.skills", "rsg.supervisor", "rsg.strategist", "rsg.arbiter"),
    "rsg.gates": ("rsg.supervisor", "rsg.arbiter", "rsg.strategist", "rsg.runner", "rsg.bodies"),
    "rsg.arbiter": ("rsg.supervisor", "rsg.strategist", "rsg.runner", "rsg.bodies"),
    "rsg.calculators": ("rsg.supervisor", "rsg.strategist", "rsg.bodies", "rsg.skills", "rsg.perception"),
    "rsg.knowledge": ("rsg.supervisor", "rsg.strategist", "rsg.bodies", "rsg.skills"),
    "rsg.eval": ("rsg.strategist", "rsg.supervisor", "rsg.skills", "rsg.motor"),
    "rsg.supervisor": ("rsg.strategist", "rsg.llm", "rsg.runner"),
    "rsg.bodies.pixel": ("rsg.skills", "rsg.supervisor", "rsg.strategist", "rsg.arbiter"),
    "rsg.shell": ("rsg.skills", "rsg.supervisor", "rsg.strategist", "rsg.arbiter", "rsg.worldmodel"),
}


def test_dependency_direction():
    offenders = []
    for pkg, banned in FORBIDDEN_EDGES.items():
        for f in _files_of(pkg):
            for imp in _imports(f):
                hit = _matches(imp, banned)
                if hit:
                    offenders.append(f"{_module_name(f)} imports {imp}")
    assert offenders == []
