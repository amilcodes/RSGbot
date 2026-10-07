"""Block-box helpers shared by the bench (per-trial restore) and the spawn anchors (per-attempt site
restore): split a box into oracle listings, and turn a changed box back into its snapshot.

Pure functions over oracle block listings (``state.blocks``: non-air blocks only), unit-tested.
"""

from __future__ import annotations

from typing import Mapping

Pos = tuple[int, int, int]

BOX_CELLS = 4096


def box_tiles(lo: Pos, hi: Pos, *, max_cells: int = BOX_CELLS) -> list[tuple[Pos, Pos]]:
    """Split the inclusive box ``lo``..``hi`` into x-slabs of at most ``max_cells`` cells each."""
    ny, nz = hi[1] - lo[1] + 1, hi[2] - lo[2] + 1
    width = max(1, max_cells // max(1, ny * nz))
    out: list[tuple[Pos, Pos]] = []
    x = lo[0]
    while x <= hi[0]:
        x2 = min(hi[0], x + width - 1)
        out.append(((x, lo[1], lo[2]), (x2, hi[1], hi[2])))
        x = x2 + 1
    return out


def restore_commands(before: Mapping[Pos, str], before_states: Mapping[Pos, Mapping[str, str]], after: Mapping[Pos, str], after_states: Mapping[Pos, Mapping[str, str]]) -> list[str]:
    """/setblock commands that turn ``after`` back into ``before`` (missing = air). Bottom-up for
    placed blocks, so supported blocks (sand, plants) go back after their support."""
    cmds: list[tuple[int, str]] = []
    for p in set(before) | set(after):
        b, a = before.get(p), after.get(p)
        bs, as_ = dict(before_states.get(p, {})), dict(after_states.get(p, {}))
        if b == a and (b is None or bs == as_):
            continue
        if b is None:
            cmds.append((p[1], f"/setblock {p[0]} {p[1]} {p[2]} minecraft:air"))
        else:
            props = ",".join(f"{k}={v}" for k, v in sorted(bs.items()))
            cmds.append((p[1], f"/setblock {p[0]} {p[1]} {p[2]} {b}{'[' + props + ']' if props else ''}"))
    return [c for _, c in sorted(cmds, key=lambda t: t[0])]


__all__ = ["BOX_CELLS", "Pos", "box_tiles", "restore_commands"]
