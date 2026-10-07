"""Progression timeline of one live attempt, scored from its ``oracle.jsonl`` (privileged; judging only).

The stage scoreboard's one shared metric: the first IGT second at which the oracle shows each
route milestone, in route order, so attempts of any segment and any decision policy (Commander,
Direct, coded, ...) are compared on the same axis. Training / validation evidence only: the
oracle never reaches the agent, and nothing here is imported by the agent stack.

A milestone counts when the item's oracle count first rises ABOVE its count in the attempt's
first sample, so kit items a scenario hands out (S1b's stone pickaxe, cobblestone) are not
credited; ``nether`` / ``end`` count on the first sample in that dimension.

    .venv/bin/python -m rsg.live.timeline EVIDENCE_DIR [EVIDENCE_DIR ...] [--json]

This is the package home of the night's ``scratchpad/live/night/timeline.py`` (same milestones,
plus the later route), so the scoreboard and the reviewer read one definition.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

LOGS = ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak", "crimson_stem", "warped_stem")


def _any(*items: str) -> Callable[[dict[str, int]], int]:
    def count(inv: dict[str, int]) -> int:
        return sum(int(inv.get(f"minecraft:{i}") or 0) for i in items)

    return count


#: Route milestones in route order: (tag, count of the inventory that witnesses it).
MILESTONES: tuple[tuple[str, Callable[[dict[str, int]], int]], ...] = (
    ("log", _any(*(f"{w}_log" if not w.endswith("_stem") else w for w in LOGS))),
    ("table", _any("crafting_table")),
    ("wpick", _any("wooden_pickaxe")),
    ("cobble", _any("cobblestone")),
    ("spick", _any("stone_pickaxe")),
    ("saxe", _any("stone_axe")),
    ("coal", _any("coal")),
    ("iron_ore", _any("iron_ore")),
    ("furnace", _any("furnace")),
    ("ingot", _any("iron_ingot")),
    ("bucket", _any("bucket", "water_bucket", "lava_bucket")),
    ("gravel", _any("gravel")),
    ("flint", _any("flint")),
    ("fns", _any("flint_and_steel")),
    ("lava_bucket", _any("lava_bucket")),
    ("obsidian", _any("obsidian")),
    ("gold", _any("gold_ingot", "gold_nugget", "gold_block")),
    ("pearl", _any("ender_pearl")),
    ("blaze_rod", _any("blaze_rod")),
    ("eye", _any("ender_eye")),
)
DIMENSIONS = (("nether", "minecraft:the_nether"), ("end", "minecraft:the_end"))
ORDER = tuple(t for t, _ in MILESTONES) + tuple(t for t, _ in DIMENSIONS)


def _rows(path: Path) -> Iterable[dict[str, Any]]:
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def timeline(evidence_dir: Path) -> dict[str, Any]:
    """First IGT second per milestone, the y range, deaths and the final oracle state of one attempt."""
    path = Path(evidence_dir) / "oracle.jsonl"
    if not path.exists():
        return {"attempt": Path(evidence_dir).name, "milestones": {}, "igt": None, "error": "no oracle.jsonl"}
    ms: dict[str, float] = {}
    base: dict[str, int] | None = None
    t0: int | None = None
    igt: float | None = None
    ymin = ymax = None
    last: dict[str, Any] = {}
    for o in _rows(path):
        ticks = o.get("igt_ticks")
        if ticks is not None and t0 is None:
            t0 = int(ticks)
        igt_row = o.get("igt_used_s")
        if igt_row is None and ticks is not None and t0 is not None:
            igt_row = (int(ticks) - t0) / 20.0
        if igt_row is None:
            continue
        igt = float(igt_row)
        inv = o.get("inventory") or {}
        if base is None:
            base = {tag: f(inv) for tag, f in MILESTONES}
        for tag, f in MILESTONES:
            if tag not in ms and f(inv) > base[tag]:
                ms[tag] = round(igt)
        for tag, dim in DIMENSIONS:
            if tag not in ms and o.get("dimension") == dim:
                ms[tag] = round(igt)
        pos = o.get("pos") or [None, None, None]
        if len(pos) > 1 and pos[1] is not None:
            y = float(pos[1])
            ymin = y if ymin is None else min(ymin, y)
            ymax = y if ymax is None else max(ymax, y)
        last = o
    ordered = {t: ms[t] for t in ORDER if t in ms}
    furthest = next((t for t in reversed(ORDER) if t in ordered), None)
    return {
        "attempt": Path(evidence_dir).name,
        "milestones": ordered,
        "furthest": furthest,
        "igt": igt,
        "y_range": [ymin, ymax],
        "deaths": last.get("scenario_deaths"),
        "final": {k: last.get(k) for k in ("dimension", "pos", "health", "food", "screen")},
    }


def line(t: dict[str, Any]) -> str:
    """One scoreboard cell: ``log@30 table@107 ... (IGT 1107 s)``."""
    ms = " ".join(f"{k}@{v}" for k, v in t.get("milestones", {}).items()) or "-"
    igt = t.get("igt")
    return f"{ms} (IGT {round(igt) if igt is not None else '?'} s)"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.timeline", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("evidence", nargs="+", help="attempt evidence directories (each holds oracle.jsonl)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = [timeline(Path(p)) for p in a.evidence]
    if a.json:
        print(json.dumps(out, indent=1, default=str))
    else:
        for t in out:
            print(f"{t['attempt']}: {line(t)}")
    return 0


__all__ = ["DIMENSIONS", "MILESTONES", "ORDER", "line", "main", "timeline"]

if __name__ == "__main__":
    sys.exit(main())
