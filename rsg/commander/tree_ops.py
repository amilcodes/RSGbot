"""Objective-tree edit ops on the wire (docs/OBJECTIVE_TREE.md 4; flag ``commander.objective_tree``, OFF).

With the flag on, both answer schemas (the Commander program and the Direct answer) gain an optional
``tree`` field: up to 3 ops. Parsing here only checks the shape; an op with a bad shape is dropped with
a warning (never a repair round). :meth:`rsg.knowledge.objective_tree.ObjectiveTree.apply_ops` validates
each op against the tree and reports rejections on the next TREE block. With the flag off nothing here
is used: the schemas, the prompt prefix and the parsers are byte-identical to before.
"""

from __future__ import annotations

import re
from typing import Any

from rsg.knowledge.objective_tree import MAX_OPS, NOTE_CHARS, OPS, TreeOp

_ID = re.compile(r"^\.?[a-z0-9_.]{1,60}$")


def tree_op_schema() -> dict[str, Any]:
    s = {"type": ["string", "null"]}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["op", "node", "alt", "template", "parent", "first", "text", "why"],
        "properties": {
            "op": {"type": "string", "enum": list(OPS)},
            "node": {**s, "description": "a TREE node id (choose / abandon / split / note / expand)"},
            "alt": {**s, "description": "choose: the route id"},
            "template": {**s, "description": "split: a procedure the STUCK line offers"},
            "parent": {**s, "description": "order: the parent node id"},
            "first": {"type": ["array", "null"], "items": {"type": "string"}, "description": "order: ready child ids to do first"},
            "text": {**s, "description": f"note: cut at {NOTE_CHARS} chars, no coordinates"},
            "why": {**s, "description": "<= 120 chars (abandon: >= 10)"},
        },
    }


def tree_property() -> dict[str, Any]:
    return {"type": ["array", "null"], "items": tree_op_schema(), "description": f"<= {MAX_OPS} objective-tree edit ops, or null"}


def parse_tree_ops(raw: Any) -> tuple[tuple[TreeOp, ...], list[str]]:
    """Shape-check ``raw`` (a list of op objects or null). Returns the ops and warnings for dropped ones."""
    if raw is None:
        return (), []
    if not isinstance(raw, list):
        return (), ["tree: a list of ops or null; ignored"]
    ops: list[TreeOp] = []
    warns: list[str] = []
    for i, o in enumerate(raw):
        if not isinstance(o, dict):
            warns.append(f"tree[{i}]: not an object; dropped")
            continue
        name = o.get("op")
        if name not in OPS:
            warns.append(f"tree[{i}]: unknown op {name!r}; dropped")
            continue

        def txt(k: str, lim: int = 160) -> str:
            v = o.get(k)
            return " ".join(str(v).split())[:lim] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""

        first = o.get("first")
        fl = tuple(str(x).strip()[:60] for x in first if isinstance(x, str))[:6] if isinstance(first, list) else ()
        op = TreeOp(op=name, node=txt("node", 60).lower(), alt=txt("alt", 60).lower(), template=txt("template", 40).lower(), parent=txt("parent", 60).lower(), first=tuple(x.lower() for x in fl), text=txt("text", NOTE_CHARS + 40), why=txt("why", 160))
        bad = [k for k in ("node", "alt", "parent") if getattr(op, k) and not _ID.match(getattr(op, k))]
        if bad:
            warns.append(f"tree[{i}] {name}: bad id in {', '.join(bad)}; dropped")
            continue
        ops.append(op)
    return tuple(ops), warns


TREE_OPS_PROMPT = """\
TREE OPS: the TREE block is the objective tree, kept by code (done only from evidence, dependency order, tries and failure reasons, deadlines, reopening after a death or lost tool). Steer it with the optional "tree" field: up to 3 ops, applied before your actions; a rejected op shows on the next ops line. Unused fields null; ids as printed (".s.x" is under the active milestone).
- choose {node: OR node, alt: route, why}: switch route (not one a deadline locked)
- abandon {node: route or split step, why >= 10 chars}: needs a live alternative and 2+ tries (or Opus)
- split {node, template: a procedure the STUCK line offers, why}: sub-steps for a stuck step
- order {parent, first: [ready children], why}: ready siblings first (unblocks one code blocked)
- note {node, text}: what you learned, cut at 120 chars; no coordinates
- expand {node}: the next block lists that subtree once
You never set a status or change evidence, budgets, deadlines or safety rules. Steer a STUCK node or code will. Commander steps may name a node in serves.
"""


__all__ = ["TREE_OPS_PROMPT", "parse_tree_ops", "tree_op_schema", "tree_property"]
