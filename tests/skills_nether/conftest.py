"""Fixtures for the Nether skill tests: SimBody harnesses with the full fact base, and hand-built
Nether worlds.

Tests may import the simulator (rsg.bodies.sim); the nether package itself may not, so the
world builders live here as fixtures. The WorldModel's coordinate-book records a world built
before the body started could not have produced (the home portal pair, the respawn bed, a
structure found earlier) are stood in with ``record`` helpers that write the WorldModel's own
attrs, exactly as the survival tests do.

``nether_box`` builds an enclosed Nether arena (netherrack floor, walls and ceiling all round), so
nothing of the generated terrain around it (lava falls from the ceiling, ghasts, open drops) can
reach a test that is about one set piece.
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from rsg.bodies.sim import SimHarness, SimWorld, build_scenario
from rsg.bodies.sim import testkit as tk
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.knowledge.facts import load_fact_base
from rsg.skills.nether import NetherSkill

FLOOR_Y = 60


@pytest.fixture(scope="session")
def full_facts() -> FactBase:
    """Core facts + the knowledge module's data/facts (recipes, foods, player maxima, tags)."""
    return load_fact_base()


@pytest.fixture
def make_harness(full_facts):
    async def make(scenario: str | SimWorld, seed: int = 0, *, tier: TimingTier = TimingTier.PAUSE, inventory_mode: str = "observed", **params: Any) -> SimHarness:
        world = scenario if isinstance(scenario, SimWorld) else build_scenario(scenario, seed, **params)
        h = await SimHarness.create(world, tier=tier, inventory_mode=inventory_mode)
        h.facts = full_facts
        return h

    return make


@pytest.fixture
def run_skill():
    """``await run_skill(h, skill, params, budget=..., **extras)`` through run_skill_call (the one executor)."""

    async def run(h: SimHarness, skill: NetherSkill, params: dict[str, Any] | None = None, *, budget: int | None = None, **extras: Any) -> Outcome:
        await h.views.refresh()
        return await h.run_skill(skill, params or {}, tick_budget=budget or skill.spec.max_tick_budget, **extras)

    return run


def _nether_box(seed: int = 0, *, half: int = 20, floor: str = "minecraft:netherrack", height: int = 8) -> SimWorld:
    w = tk.flat_world(seed, dim=Dimension.NETHER, floor_y=FLOOR_Y, floor=floor, half=half, clear=height)
    lo, hi, top = -half - 1, half + 1, FLOOR_Y + height
    for x0, z0, x1, z1 in ((lo, lo, hi, lo), (lo, hi, hi, hi), (lo, lo, lo, hi), (hi, lo, hi, hi)):
        tk.fill(w, x0, FLOOR_Y - 10, z0, x1, top + 1, z1, "minecraft:netherrack")
    tk.fill(w, lo, top, lo, hi, top + 1, hi, "minecraft:netherrack")
    tk.fill(w, -half, FLOOR_Y - 10, -half, half, FLOOR_Y - 4, half, "minecraft:netherrack")
    return w


@pytest.fixture
def nether_box() -> Callable[..., SimWorld]:
    """``nether_box(seed, half=20, floor=..., height=8)``: an enclosed flat Nether arena around (0, 0)."""
    return _nether_box


def _portal_frame(w: SimWorld, x: int, y: int, z: int, *, lit: bool = True) -> None:
    """An obsidian frame in the x/y plane at ``z`` with its 2x3 interior from (x, y) up."""
    for i in range(x - 1, x + 3):
        tk.set_block(w, i, y - 1, z, "minecraft:obsidian")
        tk.set_block(w, i, y + 3, z, "minecraft:obsidian")
    for j in range(y, y + 3):
        tk.set_block(w, x - 1, j, z, "minecraft:obsidian")
        tk.set_block(w, x + 2, j, z, "minecraft:obsidian")
    if lit:
        assert w.try_light_portal(Dimension.NETHER, x, y, z) is not None


@pytest.fixture
def portal_frame() -> Callable[..., None]:
    return _portal_frame


def _record(h: SimHarness, kind: CoordKind, dimension: Dimension, pos: tuple[float, float, float], **attrs: Any) -> str:
    """Propose and accept a coordinate-book entry as the WorldModel would (SIM provenance)."""
    eid = h.coords.propose(kind, dimension, Vec3(*pos), confidence=0.95, provenance=Provenance.SIM, stamp=Stamp(tick=0, wall=0.0), proposer="test", attrs=dict(attrs))
    h.coords.accept(eid, key=h.writer)
    return eid


@pytest.fixture
def record() -> Callable[..., str]:
    """``record(h, kind, dimension, pos, **attrs)``: an accepted coordinate-book entry."""
    return _record


@pytest.fixture
def attempts():
    """``await attempts(h, run_skill, skill, params, n=2)``: the supervisor re-issues a failed
    set piece; stops at the first attempt after which the scenario's ground truth holds (or
    after any death: nothing is re-issued to a dead player)."""

    async def run(h: SimHarness, run_skill, skill: NetherSkill, params: dict[str, Any] | None = None, *, n: int = 2) -> list[Outcome]:
        outs = []
        for _ in range(n):
            outs.append(await run_skill(h, skill, params))
            if h.success() or not h.world.player.alive:
                break
        return outs

    return run
