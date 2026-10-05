"""Cell-by-cell movement for tight spots next to enclosed lava (the portal room).

The motor's ``walk_to`` refuses to move within the risk policy's lava margin of any visible
lava cell, which is right for open lava and would make a stronghold portal room (lava one
level below the frames, behind them) unwalkable. :func:`careful_step` is the narrow exception
the portal-room skill uses (it declares ``lava_adjacent``), and it checks more than the walk
does, cell by cell, before each step:

* the destination is a horizontal neighbour of the feet cell, at the same level, one up (a
  jump onto a frame) or ``max_down`` lower;
* its feet and head cells probe EMPTY from F3 and its floor probes SOLID (never lava or air:
  a step can never end over lava or an unknown cell);
* no forbidden cell (the frame ring's interior) is entered;
* the move is sneaking (the edge guard holds the player on the floor; a step up jumps once and
  sneaks from the moment the feet reach the new level), in short chunks, with
  the F3 position read after every chunk: a drop below the destination level, damage or death
  stops it.

:func:`walk_cells` chains such steps along a Manhattan path that avoids forbidden cells.
"""

from __future__ import annotations

import math
from typing import Iterable

from rsg.core.body import KeyState
from rsg.core.units import BlockPos, Facing, Vec3, yaw_to
from rsg.motor.primitives.blocks import CellState

from .base import EndgameRun, SkillFailure
from .common import position


def standing_cell(pos: Vec3) -> BlockPos:
    """The feet cell, counting a player on a short block (an End portal frame is 13/16 high) as
    standing in the cell above it."""
    return BlockPos(math.floor(pos.x), math.floor(pos.y + 0.2), math.floor(pos.z))


async def careful_step(run: EndgameRun, dest: BlockPos, *, max_down: int = 1, forbidden: Iterable[tuple[int, int]] = (), max_ticks: int = 40) -> bool:
    """Step into the neighbouring cell ``dest`` (feet cell); see the module docstring.
    Returns False (with a note) when a check refuses the step or the step did not arrive."""
    s, pos = await position(run)
    here = standing_cell(pos)
    dxz = (dest.x - here.x, dest.z - here.z)
    if abs(dxz[0]) + abs(dxz[1]) != 1 or (dest.x, dest.z) in set(forbidden):
        return False
    dy = dest.y - here.y
    if dy > 1 or dy < -max_down:
        run.note(f"step to {dest}: {dy:+d} levels from {here}")
        return False
    for cell in (dest, dest.offset(0, 1, 0)):
        pr = await run.m.blocks.probe(cell)
        if pr.state is not CellState.EMPTY:
            run.note(f"step to {dest}: {cell} is {pr.state.value}")
            return False
    if dy == 1:
        head = await run.m.blocks.probe(here.offset(0, 2, 0))
        if head.state is CellState.SOLID:
            run.note(f"step to {dest}: no headroom to jump")
            return False
    floor = await run.m.blocks.probe(dest.offset(0, -1, 0))
    if floor.state is not CellState.SOLID or (floor.block_id is not None and "lava" in floor.block_id):
        run.note(f"step to {dest}: floor {floor.state.value} {floor.block_id}")
        return False
    goal = Vec3(dest.x + 0.5, float(dest.y), dest.z + 0.5)
    s, pos = await position(run)
    start_health = s.health
    yaw = yaw_to(pos, goal)
    await run.m.aim.look_to(Facing(yaw, 35.0), tol_deg=2.0, stepping=False)
    waited = 0
    while waited < max_ticks:
        # sneak on the level; on a step up, jump once and sneak as soon as the feet are at the
        # new level, so the walk cannot carry over the step into the next cell
        risen = dy == 1 and waited >= 2 and math.floor(pos.x) == dest.x and math.floor(pos.z) == dest.z and pos.y >= dest.y - 0.25
        keys = KeyState(forward=True, sneak=dy == 0 or risen, jump=dy == 1 and waited < 6 and pos.y < here.y + 0.5)
        await run.mc.move(keys, 2)
        waited += 2
        s, pos = await position(run)
        if s.dead:
            raise SkillFailure("core.death", "died stepping")
        if start_health is not None and s.health is not None and start_health - s.health >= run.risk.alarm_health_drop_hp:
            raise SkillFailure("motor.took_damage", f"health {start_health:g} -> {s.health:g}", partial=bool(run.evidence))
        if pos.y < min(dest.y, here.y) - 0.6:
            raise SkillFailure("motor.fell", f"fell to y {pos.y:.1f} stepping to {dest}", partial=bool(run.evidence))
        if math.floor(pos.x) == dest.x and math.floor(pos.z) == dest.z and math.hypot(pos.x - goal.x, pos.z - goal.z) < 0.3:
            break  # over the cell's middle: stop pressing forward (a jump lands where it is)
        if math.hypot(pos.x - goal.x, pos.z - goal.z) > 1e-3:
            nyaw = yaw_to(pos, goal)
            if abs(((nyaw - yaw + 180.0) % 360.0) - 180.0) > 8.0:
                yaw = nyaw
                await run.m.aim.look_to(Facing(yaw, 35.0), tol_deg=2.0, stepping=False)
    await run.mc.release()
    s = await run.mc.settle(6)
    for _ in range(4):  # a jump may still be in the air: let it land before reading the cell
        if s.position is None or abs(s.position.y - round(s.position.y * 16) / 16) < 1e-3 and standing_cell(s.position).y <= dest.y:
            break
        s = await run.mc.settle(4)
    ok = s.position is not None and standing_cell(s.position) == dest
    if ok:
        run.add_evidence([s.f3_evidence(f"stepped to {dest.x},{dest.y},{dest.z}")])
    else:
        run.note(f"step to {dest}: ended at {s.position}")
    return ok


def plan_cells(start: tuple[int, int], target: tuple[int, int], *, blocked: set[tuple[int, int]], bounds: tuple[int, int, int, int] | None = None) -> list[tuple[int, int]] | None:
    """Breadth-first 4-neighbour path from ``start`` to ``target`` avoiding ``blocked`` (inside
    ``bounds`` = (x0, z0, x1, z1) when given; start and target are always allowed)."""
    from collections import deque

    if start == target:
        return []
    if bounds is None:
        x0, z0 = min(start[0], target[0]) - 4, min(start[1], target[1]) - 4
        x1, z1 = max(start[0], target[0]) + 4, max(start[1], target[1]) + 4
    else:
        x0, z0, x1, z1 = bounds
        x0, z0 = min(x0, start[0], target[0]), min(z0, start[1], target[1])
        x1, z1 = max(x1, start[0], target[0]), max(z1, start[1], target[1])
    prev: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    q = deque([start])
    while q:
        c = q.popleft()
        if c == target:
            break
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            n = (c[0] + dx, c[1] + dz)
            if n in prev or not (x0 <= n[0] <= x1 and z0 <= n[1] <= z1):
                continue
            if n in blocked and n != target:
                continue
            prev[n] = c
            q.append(n)
    if target not in prev:
        return None
    path = []
    c: tuple[int, int] | None = target
    while c is not None and c != start:
        path.append(c)
        c = prev[c]
    return list(reversed(path))


async def walk_cells(run: EndgameRun, target: tuple[int, int], *, forbidden: Iterable[tuple[int, int]] = (), max_steps: int = 24, bounds: tuple[int, int, int, int] | None = None) -> bool:
    """Careful steps along a planned path to the column ``target`` (x, z), avoiding ``forbidden``;
    a cell a step refuses (a wall, a hole) is marked blocked and the path re-planned. At most
    ``max_steps`` steps are taken and ``2 * max_steps`` cells refused."""
    blocked = set(forbidden)
    steps = refused = 0
    while steps < max_steps and refused < 2 * max_steps:
        s, pos = await position(run)
        here = standing_cell(pos)
        if (here.x, here.z) == target:
            return True
        path = plan_cells((here.x, here.z), target, blocked=blocked, bounds=bounds)
        if not path:
            return False
        nxt = path[0]
        moved = False
        for dy in (0, 1, -1):
            if await careful_step(run, BlockPos(nxt[0], here.y + dy, nxt[1]), forbidden=blocked):
                moved = True
                break
        if moved:
            steps += 1
        else:
            refused += 1
            blocked.add(nxt)
    s, pos = await position(run)
    return (standing_cell(pos).x, standing_cell(pos).z) == target


__all__ = ["careful_step", "plan_cells", "standing_cell", "walk_cells"]
