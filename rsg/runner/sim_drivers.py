"""SimBody phase drivers: skill-layer doubles for the offline upper-stack campaign.

The simulated campaign (``rsg sim-campaign --skills drivers``) exercises the *upper stack*
from spawn to the credits: the supervisor (milestone clock, deadlines and fallbacks,
anti-stall, invariants, death handling), the gates and option generator, the coded
scheduler (or the random arbiter), the strategist arm, the WorldModel fed through the
perception pump and every registered skill. The progression set pieces of M13-M15 cannot
yet chain from a fresh world (see the "real" campaign in docs/modules/runner.md), so this
module substitutes **drivers** for them: skills with the *same* ``SkillSpec`` (name, params
model, tick budgets, milestones, gate tags, risk) whose ``run`` stages the set piece's effect
in the simulator (blocks, items, travel through portals, the dragon) while game time passes
through the body (``wait_ticks``), and then reads the result back through perception (the
inventory screen, F3, chat, the eye track, the credits screen). Their outcomes cite only
SIM readings captured after the effect, so the supervisor credits a milestone only when the
WorldModel saw it; nothing is credited from the driver's own claim.

Drivers are a test instrument, never agent code: they use ``rsg.bodies.sim`` (refused in any
ruleset process) and are built only by :mod:`rsg.runner.sim_campaign`. Where a real skill
spec cannot be reached because of a cross-module gate deadlock, the driver's spec drops the
offending tag and the campaign report lists it (:data:`SPEC_TAG_OVERRIDES`).

Seeded variation (:class:`DriverPlan`) and the seed's own world make deadlines fire on some
seeds and not others: no Overworld structure is ever recorded (``ow.structure_box`` ->
structureless route, every seed), late iron (the kit waits for a staircase descent), no
surface lava (``portal.surface_lava`` or the stall fallback -> cave route), exhausted inner
quadrants (``nether.quadrants_exhausted`` -> step out), a Stables bastion from the seed's
Nether plan (``pearls.stables`` -> next source), the seed's End arrival (``end.gap`` /
``end.buried`` -> bridge or staircase), a forced recoverable death in the fortress on every
third seed (``core.death_recovery``) and the simulated dragon's own attacks (``dragon.death``
-> ``endgame.respawn_and_reenter``).

Drivers also keep the run physically honest where the supervisor checks it: travel set pieces
displace the player (the position-variance loop check), a set piece whose effect is in place
fails fast with ``simdriver.already_done`` (so the coded scheduler's cool-downs move on, as with
a real skill that has nothing to do), staged teleports land on standable cells, and a
``_Died`` raised by a death mid-piece ends the call FAILED ``simdriver.died``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.ledger import CoordKind
from rsg.core.observation import EyeBehaviour, ObsChannel, Observation, ScreenType
from rsg.core.outcome import Outcome, OutcomeStatus, register_reason_codes
from rsg.core.provenance import Provenance
from rsg.core.skill import SkillContext, SkillRegistry, SkillSpec
from rsg.core.units import Dimension, Vec3

__all__ = [
    "ADAPTED_SKILLS",
    "DRIVEN_SKILLS",
    "NoOpAsNotNeeded",
    "SPEC_PRECONDITION_OVERRIDES",
    "DriverPlan",
    "DriverSkill",
    "SPEC_TAG_OVERRIDES",
    "SimDirector",
    "install_drivers",
]

SIMDRIVER_REASONS: dict[str, str] = {
    "out_of_order": "the simulated set piece's prerequisite is not met yet",
    "died": "the player died while the simulated set piece ran",
    "not_reached": "the simulated effect was not observed through perception",
    "already_done": "the simulated set piece's effect is already in place (nothing to do)",
}
register_reason_codes("simdriver", SIMDRIVER_REASONS)

SOURCE = "sim.driver"

SPEC_TAG_OVERRIDES: dict[str, tuple[str, ...]] = {
    # gate.blaze.doorway_only removes every ``fight_blaze_open`` option until a verified
    # ``nether.blaze_bunker`` reading says the player is inside a bunker; only
    # nether.spawner_bunker builds that bunker and it carries the tag itself, so neither
    # skill can ever be offered (cross-module bug, docs/modules/runner.md).
    "nether.fortress_approach": ("fight_blaze_open",),
    "nether.spawner_bunker": ("fight_blaze_open",),
}
"""Real-spec gate tags a driver drops because the real skill is unreachable (reported)."""

SPEC_PRECONDITION_OVERRIDES: dict[str, tuple[str, ...]] = {
    # Nothing walks into the lit Nether portal: the portal set pieces end beside it and
    # nether.arrival requires being in the Nether already (core.in_dimension), so the run
    # would sit in the Overworld in phase nether_search (cross-module bug).
    "nether.arrival": ("core.in_dimension",),
    # Same for the activated End portal: endgame.portal_room ends beside it and
    # endgame.end_arrival requires the End (cross-module bug).
    "endgame.end_arrival": ("core.in_dimension",),
}
"""Real-spec preconditions a driver drops because no skill can satisfy them (reported)."""

DRIVEN_SKILLS: tuple[str, ...] = (
    "overworld.spawn_survey",
    "overworld.craft_kit",
    "overworld.staircase_down",
    "portal.find_lava",
    "portal.prepare_pool",
    "portal.cast",
    "portal.light",
    "portal.set_base",
    "nether.arrival",
    "nether.gold_boots",
    "nether.structure_search",
    "nether.search_step_out",
    "nether.travel",
    "nether.bastion_classify",
    "nether.booth_barter",
    "nether.enderman_cell_hunt",
    "nether.bank_at_portal",
    "nether.fortress_approach",
    "nether.spawner_bunker",
    "nether.exit_home_portal",
    "endgame.craft_eyes",
    "endgame.throw_and_align",
    "endgame.triangulate",
    "endgame.dig_to_stronghold",
    "endgame.stronghold_dfs",
    "endgame.portal_room",
    "endgame.fill_frames_but_one",
    "endgame.end_arrival",
    "endgame.end_bridge_west",
    "endgame.end_staircase_west",
    "endgame.shoot_crystals",
    "endgame.first_perch_watch",
    "endgame.perch_melee",
    "endgame.exit_portal",
    "endgame.respawn_and_reenter",
    "survival.set_respawn",
    "survival.place_spare_kit",
    "survival.bank_objectives",
    "survival.bank_or_retrieve",
    "survival.death_recovery",
)
"""Skills the drivers replace in the ``drivers`` campaign profile (all others stay real)."""


# --- the plan -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DriverPlan:
    """Seeded choices that decide which deadlines fire on a seed."""

    seed: int
    kit_call_ticks: int
    iron_late: bool  # no iron near the surface: the kit waits for a staircase descent
    surface_lava_misses: int  # failed surface searches (portal.surface_lava fires when long enough)
    exhaust_quadrants: bool  # nether.quadrants_exhausted fires before a structure is found
    death_drill_phase: str | None  # a forced, recoverable death in this phase
    pearls_per_trade: int
    rods_per_call: int

    @classmethod
    def for_seed(cls, seed: int, *, death_drill: bool = True) -> "DriverPlan":
        rng = random.Random(f"rsg.runner.sim_drivers:{seed}")
        return cls(
            seed=seed,
            kit_call_ticks=rng.randint(1500, 2300),
            iron_late=rng.random() < 0.5,
            surface_lava_misses=2 if rng.random() < 0.4 else 0,
            exhaust_quadrants=rng.random() < 0.3,
            death_drill_phase=("fortress" if death_drill and seed % 3 == 0 else None),
            pearls_per_trade=rng.randint(4, 7),
            rods_per_call=rng.randint(3, 5),
        )


@dataclass
class DirectorState:
    kit_step: int = 0
    iron_given: bool = False
    lava_found: bool = False
    lava_misses: int = 0
    cave_route: bool = False
    pool_ready: bool = False
    frame: tuple[int, int, int] | None = None  # bottom-left interior cell of the Overworld frame
    lit: bool = False
    base_bed: tuple[int, int, int] | None = None
    base_chest: tuple[int, int, int] | None = None
    walled: bool = False
    boots: bool = False
    probes: int = 0
    structures: list[tuple[str, int, int, str | None]] = field(default_factory=list)  # (kind, x, z, bastion type)
    bastion_index: int = 0
    classified: str | None = None
    pearls: int = 0
    banked: bool = False
    bunker: bool = False
    rods: int = 0
    died_once: bool = False
    home: bool = False
    eyes: int = 0
    throws: int = 0
    sank: bool = False
    stronghold_entered: bool = False
    portal_room: tuple[int, int, int] | None = None
    frames_filled: bool = False
    bank: tuple[int, int, int] | None = None
    portal_active: bool = False
    room_bed: tuple[int, int, int] | None = None
    room_chest: tuple[int, int, int] | None = None
    end_entered: bool = False
    inside_ring: bool = False
    crystals_cleared: bool = False
    first_perch: bool = False
    dragon_killed: bool = False
    recovered: int = 0
    melee_perches: int = 0


class _Died(Exception):
    pass


# --- one driver run ---------------------------------------------------------------------------------------------------


class DriverRun:
    """What one driver call can do: spend time, stage effects, read back through perception."""

    def __init__(self, ctx: SkillContext, director: "SimDirector") -> None:
        self.ctx = ctx
        self.d = director
        self.w = director.world
        self.s = director.state
        self.evidence: list[Evidence] = []
        self._start = ctx.clock.igt_ticks()

    # -- perception ------------------------------------------------------------------------------------------
    async def snap(self) -> Observation:
        return await self.ctx.body.capture()

    def cite(self, obs: Observation, channel: ObsChannel, kind: EvidenceKind, summary: str) -> bool:
        r = obs.get(channel)
        if not r.known or r.provenance is not Provenance.SIM:
            return False
        self.evidence.append(Evidence(kind=kind, provenance=r.provenance, stamp=r.stamp, source=SOURCE, summary=summary))
        return True

    async def look(self, summary: str) -> Observation:
        obs = await self.snap()
        self.cite(obs, ObsChannel.F3, EvidenceKind.READING, summary)
        return obs

    async def read_inventory(self, summary: str = "inventory screen read") -> Observation:
        await self.ctx.body.open_inventory()
        obs = await self.snap()
        self.cite(obs, ObsChannel.SCREEN, EvidenceKind.INVENTORY_READ, summary)
        await self.ctx.body.close_screen()
        await self.snap()
        return obs

    # -- time --------------------------------------------------------------------------------------------------
    async def spend(self, ticks: int, chunk: int = 200, *, move: tuple[int, int] | None = None) -> None:
        """Let ``ticks`` of game time pass through the body, observing between chunks (never
        more than three quarters of the call's tick budget, so the executor's budget holds).

        ``move`` (a unit heading) displaces the player two blocks per chunk through a walled
        1x2 tunnel: travel set pieces move the player, and the supervisor's position-variance
        loop check (movement skills must displace) sees them do so."""
        used = self.ctx.clock.igt_ticks() - self._start
        room = int(self.ctx.call.tick_budget * 0.75) - used
        left = max(0, min(int(ticks), room))
        while left > 0:
            n = min(chunk, left)
            await self.ctx.body.wait_ticks(n)
            left -= n
            if move is not None and self.w.player.alive:
                self.carve_step(move[0] * 2, move[1] * 2)
            await self.snap()
            if not self.w.player.alive:
                raise _Died()

    def carve_step(self, dx: int, dz: int) -> None:
        """Move the player by (dx, dz) through a cobblestone-walled 1x2 cell (staged travel)."""
        from rsg.bodies.sim import testkit as tk

        x, y, z = self.feet()
        nx, nz = x + dx, z + dz
        tk.fill(self.w, nx - 1, y - 1, nz - 1, nx + 1, y + 2, nz + 1, "minecraft:cobblestone")
        tk.fill(self.w, nx, y, nz, nx, y + 1, nz, "minecraft:air")
        self.teleport(nx + 0.5, float(y), nz + 0.5)

    # -- world staging ----------------------------------------------------------------------------------------------
    @property
    def p(self) -> Any:
        return self.w.player

    def feet(self) -> tuple[int, int, int]:
        return (math.floor(self.p.x), math.floor(self.p.y), math.floor(self.p.z))

    def give(self, *items: tuple[str, int]) -> None:
        from rsg.bodies.sim import testkit as tk

        tk.give(self.w, *items)

    def take(self, item: str, n: int | None = None) -> int:
        """Remove up to ``n`` (all when None) of ``item`` from the simulated inventory."""
        inv = self.p.inventory
        have = inv.count(item)
        k = have if n is None else min(n, have)
        if k > 0:
            inv.remove(item, k)
        return k

    def ground(self, x: int, z: int, dim: Dimension | None = None) -> int:
        return self.w.store(dim or self.p.dim).surface_y(x, z)

    def teleport(self, x: float, y: float, z: float, *, dim: Dimension | None = None) -> None:
        from rsg.bodies.sim import testkit as tk

        tk.place_player(self.w, x, y, z, yaw=self.p.yaw, pitch=self.p.pitch, dim=dim)

    def standable(self, x: int, y: int, z: int, dim: Dimension | None = None) -> bool:
        st = self.w.store(dim or self.p.dim)
        solid, fluid = self.w.blocks.SOLID, self.w.blocks.FLUID
        return bool(solid[st.get(x, y - 1, z)]) and not solid[st.get(x, y, z)] and not solid[st.get(x, y + 1, z)] and not fluid[st.get(x, y, z)] and not fluid[st.get(x, y + 1, z)]

    def safe_teleport(self, x: float, y: float, z: float, *, dim: Dimension | None = None, radius: int = 4) -> None:
        """Teleport to the nearest standable cell around (x, y, z); carve a pad when none is."""
        d = dim or self.p.dim
        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
        for r_ in range(radius + 1):
            for dy in (0, 1, -1, 2, -2):
                for dx in range(-r_, r_ + 1):
                    for dz in range(-r_, r_ + 1):
                        if max(abs(dx), abs(dz)) != r_:
                            continue
                        if self.standable(bx + dx, by + dy, bz + dz, d):
                            self.teleport(bx + dx + 0.5, float(by + dy), bz + dz + 0.5, dim=d)
                            return
        from rsg.bodies.sim import testkit as tk

        tk.fill(self.w, bx - 1, by - 1, bz - 1, bx + 1, by + 2, bz + 1, "minecraft:cobblestone", dim=d)
        tk.fill(self.w, bx, by, bz, bx, by + 1, bz, "minecraft:air", dim=d)
        self.teleport(bx + 0.5, float(by), bz + 0.5, dim=d)

    def clear_box(self, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, floor: str = "minecraft:cobblestone") -> None:
        """A floor at ``y0 - 1`` and air above: a safe pad to stage a set piece on."""
        from rsg.bodies.sim import testkit as tk

        tk.fill(self.w, x0, y0 - 1, z0, x1, y0 - 1, z1, floor)
        tk.fill(self.w, x0, y0, z0, x1, y1, z1, "minecraft:air")

    async def propose(self, kind: CoordKind, pos: tuple[float, float, float], *, attrs: dict[str, Any] | None = None, dim: Dimension | None = None, confidence: float = 0.9) -> str:
        """Propose a coordinate-book entry anchored by a fresh F3 fix (the WorldModel accepts it)."""
        obs = await self.snap()
        eid = self.ctx.coords.propose(
            kind,
            dim or self.p.dim,
            Vec3(*pos),
            confidence=confidence,
            provenance=Provenance.SIM,
            stamp=obs.stamp,
            proposer=self.ctx.call.skill,
            attrs=attrs,
        )
        await self.snap()
        return eid

    def publish(self, event: Any) -> None:
        self.ctx.bus.publish(event)

    # -- outcomes ----------------------------------------------------------------------------------------------------
    def ok(self, detail: str = "") -> Outcome:
        if not self.evidence:
            return Outcome.failed(self.ctx.call, "simdriver.not_reached", "no SIM reading confirmed the effect")
        return Outcome.succeeded(self.ctx.call, self.evidence, detail=detail)

    def partial(self, detail: str) -> Outcome:
        if not self.evidence:
            return Outcome.failed(self.ctx.call, "simdriver.not_reached", detail)
        return Outcome(call_id=self.ctx.call.call_id, skill=self.ctx.call.skill, status=OutcomeStatus.PARTIAL, reason="core.partial_progress", evidence=tuple(self.evidence), detail=detail)

    def fail(self, reason: str, detail: str = "") -> Outcome:
        return Outcome.failed(self.ctx.call, reason, detail)


DriverFn = Callable[[DriverRun], Awaitable[Outcome]]


class DriverSkill:
    """A skill with a real spec whose run is a simulated set piece."""

    def __init__(self, spec: SkillSpec, fn: DriverFn, director: "SimDirector") -> None:
        self.spec = spec
        self._fn = fn
        self.director = director

    async def run(self, ctx: SkillContext) -> Outcome:
        r = DriverRun(ctx, self.director)
        self.director.calls[self.spec.name] = self.director.calls.get(self.spec.name, 0) + 1
        phase = str(ctx.extras.get("supervisor.phase"))
        done = DONE.get(self.spec.name)
        once = self.spec.name in ONCE_PER_PHASE and (self.spec.name, phase) in self.director.succeeded
        try:
            if once or (done is not None and done(r)):
                await r.spend(20, chunk=20)
                return r.fail("simdriver.already_done", f"{self.spec.name}: nothing left to do")
            out = await self._fn(r)
            if out.status is OutcomeStatus.SUCCEEDED:
                self.director.succeeded.add((self.spec.name, phase))
            return out
        except _Died:
            return Outcome.failed(ctx.call, "simdriver.died", "the player died during the simulated set piece")

    async def safe_idle(self, ctx: SkillContext) -> None:
        return None


# --- the director ---------------------------------------------------------------------------------------------------


KIT_COBBLE_SPARE = 6
"""Cobblestone the kit driver hands out beyond the exit gate's minimum (driver staging: the
portal and Nether drivers spend a few blocks before the gate is next read)."""


class SimDirector:
    """Per-run state and the drivers of one simulated campaign attempt."""

    def __init__(self, world: Any, plan: DriverPlan, facts: Any, phase_table: Any, foods: Any) -> None:
        self.world = world
        self.plan = plan
        self.facts = facts
        self.table = phase_table
        self.foods = foods
        self.state = DirectorState()
        self.calls: dict[str, int] = {}
        self.succeeded: set[tuple[str, str]] = set()
        self.drilled_deaths: list[str] = []

    # -- helpers -----------------------------------------------------------------------------------------------------
    def kit_iron(self) -> int:
        """Iron ingots the kit needs (fact ``kit.iron_ingots``; bucket, flint and steel, pickaxe, shield)."""
        return int(self.facts.num("kit.iron_ingots"))

    def exit_gate_min(self, item: str) -> int:
        """The ``overworld_kit`` exit gate's minimum count of ``item`` (0 when the gate does not name it)."""
        gate = self.table.phase("overworld_kit").exit_gate
        return max((int(i.min) for i in gate.items if i.item == item), default=0)

    def kit_tranches(self) -> list[list[tuple[str, int]]]:
        """What each ``overworld.craft_kit`` driver call hands out. Counts the exit gate or a fact
        names come from there (iron, cobblestone, food); the rest are driver staging amounts."""
        food_min = float(self.table.phase("overworld_kit").exit_gate.food_points_min or 0.0)
        per = self.foods.points("minecraft:cooked_beef") or 1.0
        beef = int(math.ceil((food_min + per) / per))
        cobble = self.exit_gate_min("minecraft:cobblestone") + KIT_COBBLE_SPARE
        return [
            [("minecraft:oak_log", 6), ("minecraft:crafting_table", 1), ("minecraft:stone_pickaxe", 1), ("minecraft:stone_axe", 1), ("minecraft:cobblestone", cobble)],
            [("minecraft:iron_ingot", self.kit_iron())],
            [("minecraft:iron_pickaxe", 1), ("minecraft:bucket", 1), ("minecraft:flint_and_steel", 1), ("minecraft:shield", 1)],
            [("minecraft:oak_boat", 1), ("minecraft:white_bed", 1), ("minecraft:cooked_beef", beef)],
        ]

    def nether_structures(self) -> list[tuple[str, int, int, str | None]]:
        """The seed's own Nether structures around the portal, nearest first (bastions keep their type)."""
        planner = self.world.nether_planner
        p = self.world.player
        regs = [r for r in planner.around(p.x, p.z, 1) if r.kind in ("bastion", "fortress")]
        regs.sort(key=lambda r: math.hypot(r.x - p.x, r.z - p.z))
        return [(r.kind, r.x, r.z, r.bastion_type) for r in regs]

    # -- registry -------------------------------------------------------------------------------------------------------
    def drivers(self, registry: SkillRegistry) -> list[DriverSkill]:
        out: list[DriverSkill] = []
        for name in DRIVEN_SKILLS:
            fn = DRIVER_FNS.get(name)
            if fn is None or name not in registry:
                continue
            spec = registry.get(name).spec
            drop = SPEC_TAG_OVERRIDES.get(name)
            if drop:
                spec = spec.model_copy(update={"gate_tags": tuple(t for t in spec.gate_tags if t not in drop)})
            pre = SPEC_PRECONDITION_OVERRIDES.get(name)
            if pre:
                spec = spec.model_copy(update={"preconditions": tuple(c for c in spec.preconditions if c.name not in pre)})
            out.append(DriverSkill(spec, fn, self))
        return out


class NoOpAsNotNeeded:
    """Wraps a real skill: a SUCCEEDED outcome that did nothing becomes FAILED ``<ns>.not_needed``.

    ``survival.eat`` answers SUCCEEDED ("nothing to eat") when hunger is already at its goal.
    The coded scheduler ranks it first among phase skills (risk SAFE), so a run whose route
    skills are cooling down eats forever without game time passing in a stepped simulator
    (cross-module bug, docs/modules/runner.md). This adapter applies the proposed fix (report
    the no-op as ``survival.not_needed``, a registered reason) to the real skill's outcome.
    """

    def __init__(self, inner: Any, markers: tuple[str, ...], reason: str) -> None:
        self.inner = inner
        self.spec = inner.spec
        self.markers = markers
        self.reason = reason
        self.converted = 0

    async def run(self, ctx: SkillContext) -> Outcome:
        out = await self.inner.run(ctx)
        if out.status is OutcomeStatus.SUCCEEDED and any(m in (out.detail or "") for m in self.markers):
            self.converted += 1
            return Outcome.failed(ctx.call, self.reason, out.detail)
        if out.status is OutcomeStatus.PARTIAL and out.reason in STUCK_PARTIAL_REASONS:
            # a PARTIAL that could not do its job resets the loop detector forever (it counts
            # PARTIAL as progress); report it as the failure it is, with the skill's own reason
            self.converted += 1
            return Outcome.failed(ctx.call, out.reason, out.detail)
        return out

    async def safe_idle(self, ctx: SkillContext) -> None:
        await self.inner.safe_idle(ctx)


STUCK_PARTIAL_REASONS: frozenset[str] = frozenset({"survival.cell_unplaceable", "survival.not_enough_blocks", "survival.chest_site", "motor.break_timeout"})
"""PARTIAL reasons of the shelter and banking skills that mean "could not do it" (adapter)."""

ADAPTED_SKILLS: dict[str, tuple[tuple[str, ...], str]] = {
    "survival.eat": (("nothing to eat",), "survival.not_needed"),
    "survival.reinforce_shelter": (("(0 mined, 0 placed)",), "survival.not_needed"),
    "survival.seal_in": (("sealed in: 0 placed, 0 broken",), "survival.not_needed"),
    "survival.seal_and_eat": ((), "survival.not_needed"),
}
"""Real skills wrapped by :class:`NoOpAsNotNeeded` in the drivers profile: (detail markers of
a no-op success, reason it is reported with)."""


def install_drivers(registry: SkillRegistry, director: SimDirector) -> SkillRegistry:
    """A new registry: every registered skill, with the driven ones replaced by drivers and the
    adapted real skills wrapped."""
    drivers = {d.spec.name: d for d in director.drivers(registry)}
    out = SkillRegistry()
    for name in registry.names():
        skill = drivers.get(name, registry.get(name))
        if name in ADAPTED_SKILLS and name not in drivers:
            markers, reason = ADAPTED_SKILLS[name]
            skill = NoOpAsNotNeeded(skill, markers, reason)
        out.register(skill)
    return out


# --- overworld --------------------------------------------------------------------------------------------------------


async def spawn_survey(r: DriverRun) -> Outcome:
    await r.spend(120)
    await r.look("survey look-round from spawn: no structure in view")
    return r.ok("no structure recorded (structureless route)")


async def craft_kit(r: DriverRun) -> Outcome:
    s, tranches = r.s, r.d.kit_tranches()
    if s.kit_step == 1 and r.d.plan.iron_late and not s.iron_given:
        await r.spend(r.d.plan.kit_call_ticks // 2)
        await r.read_inventory("no iron found near the surface")
        return r.fail("overworld.kit_incomplete", "no iron yet: needs the staircase to Y 40-50")
    await r.spend(r.d.plan.kit_call_ticks)
    if s.kit_step == 2:
        r.take("minecraft:iron_ingot", r.d.kit_iron())
        r.take("minecraft:iron_ore", r.d.kit_iron())
    if s.kit_step == 1:
        s.iron_given = True
    r.give(*tranches[s.kit_step])
    s.kit_step += 1
    await r.read_inventory(f"kit tranche {s.kit_step} of {len(tranches)}")
    if s.kit_step >= len(tranches):
        return r.ok("kit complete")
    return r.partial(f"kit tranche {s.kit_step} of {len(tranches)}")


async def staircase_down(r: DriverRun) -> Outcome:
    s = r.s
    await r.spend(1200, move=(1, 0))
    params = r.ctx.call.params or {}
    if params.get("cave_lava") or (r.ctx.extras.get("supervisor.route") or {}).get("route_id") == "portal.cave_lava":
        s.cave_route = True
    if not s.iron_given and s.kit_step == 1:
        r.give(("minecraft:iron_ore", r.d.kit_iron()))
        s.iron_given = True
        s.kit_step = 2
    await r.read_inventory("staircase descent: inventory after strip-mining")
    return r.ok("descended by staircase")


# --- portal ---------------------------------------------------------------------------------------------------------------


async def find_lava(r: DriverRun) -> Outcome:
    s = r.s
    if not s.cave_route and s.lava_misses < r.d.plan.surface_lava_misses:
        s.lava_misses += 1
        await r.spend(1900)
        await r.look("surface search: no lava pool in view")
        return r.fail("portal.no_lava", "no surface lava pool in view")
    await r.spend(600)
    x, y, z = r.feet()
    s.lava_found = True
    await r.propose(CoordKind.LAVA_POOL, (x + 3.0, float(y), z + 3.0), attrs={"sources": 12, "cave": s.cave_route})
    await r.look("lava pool recorded")
    return r.ok("lava pool found")


async def prepare_pool(r: DriverRun) -> Outcome:
    from rsg.skills.portal.events import FrameCellChecked

    s = r.s
    if not s.lava_found:
        return r.fail("simdriver.out_of_order", "no lava pool recorded")
    await r.spend(400)
    x, y, z = r.feet()
    if s.frame is None:
        fx, fz = x + 2, z
        gy = r.ground(fx, fz) if not s.cave_route else y
        r.clear_box(fx - 2, gy, fz - 2, fx + 3, gy + 4, fz + 2)
        s.frame = (fx, gy, fz)
    s.pool_ready = True
    obs = await r.look("trench dug, water staged beside the first frame cell")
    fx, gy, fz = s.frame
    r.publish(FrameCellChecked(skill=r.ctx.call.skill, dimension=Dimension.OVERWORLD.value, target=(fx - 1, gy - 1, fz), contact=(fx - 1, gy - 1, fz + 1), water_in_or_beside=True, water_only_below=False, tick=obs.stamp.tick))
    await r.snap()
    return r.ok("pool prepared")


async def cast(r: DriverRun) -> Outcome:
    from rsg.bodies.sim import testkit as tk
    from rsg.skills.portal.events import CellCast

    s = r.s
    if not s.pool_ready or s.frame is None:
        return r.fail("simdriver.out_of_order", "pool not prepared")
    fx, gy, fz = s.frame
    r.clear_box(fx - 2, gy, fz + 1, fx + 3, gy + 3, fz + 3)
    r.safe_teleport(fx + 0.5, gy, fz + 2.5, dim=Dimension.OVERWORLD)
    await r.spend(900)
    for i in range(-1, 3):
        tk.set_block(r.w, fx + i, gy - 1, fz, "minecraft:obsidian", dim=Dimension.OVERWORLD)
        tk.set_block(r.w, fx + i, gy + 3, fz, "minecraft:obsidian", dim=Dimension.OVERWORLD)
    for j in range(0, 3):
        tk.set_block(r.w, fx - 1, gy + j, fz, "minecraft:obsidian", dim=Dimension.OVERWORLD)
        tk.set_block(r.w, fx + 2, gy + j, fz, "minecraft:obsidian", dim=Dimension.OVERWORLD)
    r.publish(CellCast(skill=r.ctx.call.skill, label="last", target=(fx + 2, gy + 2, fz), result="minecraft:obsidian", attempt=1, ticks_water_alive=6))
    await r.look("ten-obsidian frame cast")
    return r.ok("frame cast")


async def light(r: DriverRun) -> Outcome:
    s = r.s
    if s.frame is None:
        return r.fail("simdriver.out_of_order", "no frame")
    if r.p.inventory.count("minecraft:flint_and_steel") <= 0:
        return r.fail("portal.no_lighter", "no flint and steel held")
    fx, gy, fz = s.frame
    r.safe_teleport(fx + 0.5, gy, fz + 2.5, dim=Dimension.OVERWORLD)
    await r.spend(60)
    from rsg.bodies.sim import testkit as tk

    for i in range(0, 2):
        for j in range(0, 3):
            if r.w.block_name(Dimension.OVERWORLD, fx + i, gy + j, fz) not in ("minecraft:air", "minecraft:fire"):
                tk.set_block(r.w, fx + i, gy + j, fz, "minecraft:air", dim=Dimension.OVERWORLD)
    rec = r.w.try_light_portal(Dimension.OVERWORLD, fx, gy, fz)
    if rec is None:
        return r.fail("portal.not_lit", "frame did not light")
    s.lit = True
    r.safe_teleport(fx + 0.5, gy, fz + 2.5, dim=Dimension.OVERWORLD)
    await r.propose(CoordKind.OW_PORTAL, (fx + 0.5, float(gy), fz + 0.5), attrs={"lit": True})
    await r.look("portal lit: portal blocks read")
    return r.ok("portal lit")


async def _place_bed_and_set_spawn(r: DriverRun, bed: tuple[int, int, int]) -> None:
    from rsg.bodies.sim import testkit as tk
    from rsg.bodies.sim.player import SpawnPoint

    dim = r.p.dim
    tk.bed(r.w, *bed, dim=dim)
    r.take("minecraft:white_bed", 1)
    await r.propose(CoordKind.BED_SPAWN, (bed[0] + 0.5, float(bed[1]), bed[2] + 0.5), attrs={"bed_head": [bed[0], bed[1], bed[2] + 1], "proposed_by": r.ctx.call.skill})
    r.p.spawn = SpawnPoint(dim, bed, r.w.tick, True)
    r.w.chat("block.minecraft.set_spawn")
    await r.spend(40, chunk=10)
    await r.look("'Respawn point set' read in chat")


async def _place_spare_chest(r: DriverRun, chest: tuple[int, int, int], kind: CoordKind = CoordKind.SPARE_KIT_CHEST, *, contents: list[tuple[str, int]] | None = None) -> None:
    from rsg.bodies.sim import testkit as tk
    from rsg.bodies.sim.inventory import SimStack

    items = contents or [("minecraft:stone_pickaxe", 1), ("minecraft:cobblestone", 32), ("minecraft:cooked_beef", 6)]
    tk.chest(r.w, *chest, [SimStack(i, n) for i, n in items], dim=r.p.dim)
    labels = {f"{i}": n for i, n in items}
    attrs: dict[str, Any] = {"contents": labels, "sealed": kind is CoordKind.BANK_CHEST}
    if kind is CoordKind.BANK_CHEST:
        # the INV-C bank at the Nether portal is linked to the active respawn point through the
        # portal pair (what the real nether.bank_at_portal records; INV-A accepts the link)
        from rsg.supervisor.readings import bed_spawn

        bed = bed_spawn(r.ctx.view)
        if bed is not None:
            attrs.update({"respawn_entry_id": bed.entry_id, "near_respawn_basis": "linked_portal"})
    await r.propose(kind, (chest[0] + 0.5, float(chest[1]), chest[2] + 0.5), attrs=attrs)
    await r.look(f"{kind.value} placed and read")


async def set_base(r: DriverRun) -> Outcome:
    s = r.s
    if not s.lit or s.frame is None:
        return r.fail("simdriver.out_of_order", "portal not lit")
    await r.spend(200)
    bed, chest = _base_cells(r)
    if s.base_bed is None:
        s.base_bed = bed
        r.clear_box(bed[0] - 1, bed[1], bed[2] - 1, bed[0] + 1, bed[1] + 2, bed[2] + 2)
        await _place_bed_and_set_spawn(r, bed)
    if s.base_chest is None:
        s.base_chest = chest
        r.clear_box(chest[0], chest[1], chest[2], chest[0], chest[1] + 1, chest[2])
        await _place_spare_chest(r, chest)
    await r.read_inventory("base set beside the portal")
    return r.ok("respawn and spare kit at the portal")


def _base_cells(r: DriverRun) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Bed and chest cells for a base: beside the Overworld frame or the portal room when known
    (inside the anchors' radius, clear of the frame), else beside the player."""
    s = r.s
    if r.p.dim is Dimension.OVERWORLD and s.portal_room is not None and s.stronghold_entered:
        cx, y, cz = s.portal_room
        return (cx - 3, y, cz - 3), (cx + 3, y, cz - 3)
    if r.p.dim is Dimension.OVERWORLD and s.frame is not None and not s.stronghold_entered:
        fx, gy, fz = s.frame
        return (fx - 3, gy, fz + 3), (fx + 4, gy, fz + 3)
    x, y, z = r.feet()
    return (x + 2, y, z + 3), (x - 2, y, z + 3)


async def set_respawn(r: DriverRun) -> Outcome:
    bed, _chest = _base_cells(r)
    r.clear_box(bed[0] - 1, bed[1], bed[2] - 1, bed[0] + 1, bed[1] + 2, bed[2] + 2)
    if r.s.portal_room is not None and r.s.stronghold_entered:
        r.s.room_bed = bed
    else:
        r.s.base_bed = bed
    if r.p.inventory.count("minecraft:white_bed") <= 0:
        r.give(("minecraft:white_bed", 1))
    await _place_bed_and_set_spawn(r, bed)
    return r.ok("respawn point set")


async def place_spare_kit(r: DriverRun) -> Outcome:
    _bed, chest = _base_cells(r)
    r.clear_box(chest[0], chest[1], chest[2], chest[0], chest[1] + 1, chest[2])
    if r.s.portal_room is not None and r.s.stronghold_entered:
        r.s.room_chest = chest
    else:
        r.s.base_chest = chest
    await _place_spare_chest(r, chest)
    return r.ok("spare-kit chest placed")


async def _take_portal(r: DriverRun, rec: Any, target: Dimension) -> bool:
    """Step out of any portal (the lock clears), then into ``rec`` and wait for the transit."""
    ax, ay, az = rec.anchor
    p = r.p
    for dx in (3, -3):
        x = ax + dx
        if not r.w.blocks.SOLID[r.w.store(rec.dim).get(x, ay, az)] and not r.w.blocks.SOLID[r.w.store(rec.dim).get(x, ay + 1, az)]:
            r.teleport(x + 0.5, float(ay), az + 0.5, dim=rec.dim)
            break
    else:
        r.clear_box(ax + 2, ay, az - 1, ax + 4, ay + 2, az + 1)
        r.teleport(ax + 3.5, float(ay), az + 0.5, dim=rec.dim)
    await r.ctx.body.wait_ticks(2)
    r.teleport(ax + 0.5, float(ay), az + 0.5, dim=rec.dim)
    for _ in range(15):
        await r.ctx.body.wait_ticks(10)
        await r.snap()
        if p.dim is target:
            return True
    return p.dim is target


def _portal_in(r: DriverRun, dim: Dimension) -> Any:
    """The lit portal of ``dim`` nearest the player (the home portal pair)."""
    recs = [rec for rec in r.w.portals if rec.dim is dim]
    if not recs:
        return None
    p = r.p
    return min(recs, key=lambda rec: math.hypot(rec.anchor[0] - p.x, rec.anchor[2] - p.z))


async def _retrieve_bank(r: DriverRun) -> bool:
    """Empty the Nether bank chest into the inventory and read the chest screen (the WorldModel
    then records it empty). True when there was a bank to empty."""
    from rsg.bodies.sim.oracle import OracleDriver

    s = r.s
    if s.bank is None or r.p.dim is not Dimension.NETHER:
        return False
    x, y, z = s.bank
    st = r.w.store(Dimension.NETHER)
    be = st.entity_at(x, y, z)
    slots = be.data.get("slots") if be is not None else None
    if slots:
        for i, stack in enumerate(slots):
            if stack is not None:
                r.p.inventory.add(stack)
                slots[i] = None
    r.safe_teleport(x + 0.5, y, z + 2.5, dim=Dimension.NETHER)
    await r.ctx.body.wait_ticks(2)
    o = OracleDriver(r.ctx.body, r.w)
    await o.look_at(x + 0.5, y + 0.5, z + 0.5)
    await r.ctx.body.use(1)
    obs = await r.snap()
    r.cite(obs, ObsChannel.SCREEN, EvidenceKind.SCREEN, "bank chest read empty")
    await r.ctx.body.close_screen()
    await r.snap()
    s.bank = None
    return True


# --- nether ---------------------------------------------------------------------------------------------------------------


async def nether_arrival(r: DriverRun) -> Outcome:
    from rsg.skills.nether.events import PortalWalled

    s = r.s
    if r.p.dim is Dimension.OVERWORLD:
        if s.frame is None or not s.lit:
            return r.fail("nether.portal_unlit", "no lit portal to enter")
        rec = _portal_in(r, Dimension.OVERWORLD)
        if rec is not None:
            await _take_portal(r, rec, Dimension.NETHER)
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.not_in_portal", "the portal did not take the player to the Nether")
    await r.spend(100)
    x, y, z = r.feet()
    s.walled = True
    r.publish(PortalWalled(skill=r.ctx.call.skill, dimension=Dimension.NETHER.value, portal_cell=(x, y, z), axis="x", doorway=((x, y, z + 1), (x, y + 1, z + 1)), placed=10, unplaced=(), materials=("minecraft:cobblestone",)))
    r.take("minecraft:cobblestone", 10)
    await r.look("arrived in the Nether; portal walled")
    return r.ok("arrived")


async def gold_boots(r: DriverRun) -> Outcome:
    from rsg.bodies.sim import testkit as tk

    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    await r.spend(900)
    if not r.s.boots:
        tk.wear(r.w, "minecraft:golden_boots")
        r.s.boots = True
    await r.read_inventory("armour slots: golden boots worn")
    return r.ok("gold boots on")


async def structure_search(r: DriverRun) -> Outcome:
    from rsg.skills.nether.events import SearchProgress

    s = r.s
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    if not s.structures:
        s.structures = r.d.nether_structures()
    await r.spend(1200, move=(0, 1))
    s.probes += 1
    if r.d.plan.exhaust_quadrants and s.probes <= 4:
        r.publish(SearchProgress(skill=r.ctx.call.skill, quadrants_searched=min(4, s.probes), probe_points=s.probes, exhausted=s.probes >= 4, found=()))
        await r.look(f"quadrant probe {s.probes}: no structure signal")
        if s.probes < 4:
            return r.partial(f"{s.probes} of 4 inner quadrants searched")
        return r.fail("nether.quadrants_exhausted", "four inner quadrants exhausted")
    return await _record_structure(r)


async def _record_structure(r: DriverRun) -> Outcome:
    from rsg.skills.nether.events import SearchProgress

    s = r.s
    if not s.structures:
        await r.look("no structure in the seed's Nether plan around the portal")
        return r.fail("nether.no_structure_signal", "no structure in range")
    found = []
    for kind, x, z, btype in s.structures[: 3]:
        ck = CoordKind.BASTION if kind == "bastion" else CoordKind.FORTRESS
        await r.propose(ck, (float(x), 70.0, float(z)), attrs={"bearing_only": True})
        found.append(kind)
    r.publish(SearchProgress(skill=r.ctx.call.skill, quadrants_searched=min(4, max(1, s.probes)), probe_points=s.probes, exhausted=False, found=tuple(found)))
    await r.look(f"structures recorded: {', '.join(found)}")
    return r.ok(f"found {', '.join(found)}")


async def search_step_out(r: DriverRun) -> Outcome:
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    s = r.s
    await r.spend(1600, move=(1, 0))
    s.probes = max(s.probes, 5)
    p = r.p
    regs = [rg for rg in r.w.nether_planner.around(p.x + r.w.nether_planner.size, p.z, 1) if rg.kind in ("bastion", "fortress")]
    s.structures = sorted({(rg.kind, rg.x, rg.z, rg.bastion_type) for rg in regs} | set(s.structures), key=lambda t: math.hypot(t[1] - p.x, t[2] - p.z))
    return await _record_structure(r)


async def nether_travel(r: DriverRun) -> Outcome:
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    await r.spend(600, move=(0, -1))
    await r.look("travelled at a fixed height")
    return r.ok("travelled")


def _bastions(s: DirectorState) -> list[tuple[str, int, int, str | None]]:
    return [t for t in s.structures if t[0] == "bastion"]


async def bastion_classify(r: DriverRun) -> Outcome:
    from rsg.skills.nether.events import BastionClassified

    s = r.s
    b = _bastions(s)
    if not b:
        await r.look("no bastion recorded")
        s.classified = "none"
        return r.fail("nether.no_bastion_in_view", "no bastion to classify")
    await r.spend(400)
    idx = min(s.bastion_index, len(b) - 1)
    kind, x, z, btype = b[idx]
    btype = btype or "housing"
    s.classified = btype
    eid = await r.propose(CoordKind.BASTION, (float(x), 70.0, float(z)), attrs={"bastion_type": btype})
    r.publish(BastionClassified(skill=r.ctx.call.skill, bastion_type=btype, confident=True, rampart_count=3 if btype == "stables" else 1, has_bridge=btype == "bridge", candidates=(btype,), bearing_yaw=None, entry_id=eid, confidence=0.95))
    await r.look(f"bastion classified {btype}")
    if btype == "stables":
        s.bastion_index += 1
        return r.fail("nether.stables", "Stables: leave")
    return r.ok(f"bastion {btype}")


async def booth_barter(r: DriverRun) -> Outcome:
    s = r.s
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    if s.classified in (None, "stables", "none") and _bastions(s):
        return r.fail("simdriver.out_of_order", "no usable bastion classified")
    await r.spend(1800)
    n = r.d.plan.pearls_per_trade
    r.give(("minecraft:ender_pearl", n))
    s.pearls += n
    await r.read_inventory(f"booth barter: {s.pearls} pearls held")
    target = 16
    if s.pearls >= target:
        return r.ok(f"{s.pearls} pearls")
    return r.partial(f"{s.pearls} pearls")


async def enderman_cell_hunt(r: DriverRun) -> Outcome:
    """Warped-forest (or Overworld night) pearls from a 2-high roofed cell (simulated kills)."""
    s = r.s
    await r.spend(2400)
    n = max(2, r.d.plan.pearls_per_trade // 2)
    r.give(("minecraft:ender_pearl", n))
    s.pearls += n
    await r.read_inventory(f"enderman hunt: {s.pearls} pearls held")
    if s.pearls >= 16:
        return r.ok(f"{s.pearls} pearls")
    return r.partial(f"{s.pearls} pearls")


async def bank_objectives(r: DriverRun) -> Outcome:
    s = r.s
    if r.p.dim is not Dimension.NETHER:
        return r.fail("survival.wrong_dimension", "bank at the Nether portal")
    await r.spend(600)
    x, y, z = r.feet()
    chest = (x + 2, y, z + 1)
    r.clear_box(chest[0], y, chest[2], chest[0], y + 1, chest[2])
    keep = max(0, r.p.inventory.count("minecraft:ender_pearl") - 2)
    banked = r.take("minecraft:ender_pearl", 2)
    await _place_spare_chest(r, chest, CoordKind.BANK_CHEST, contents=[("minecraft:ender_pearl", max(1, banked))])
    s.banked = True
    s.bank = chest
    await r.read_inventory(f"banked {banked} pearls, carrying {keep}")
    return r.ok("objectives banked")


async def fortress_approach(r: DriverRun) -> Outcome:
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    await r.spend(900, move=(-1, 0))
    await r.look("approached the spawner site")
    return r.ok("at the bunker site")


async def spawner_bunker(r: DriverRun) -> Outcome:
    from rsg.bodies.sim.damage import DamageKind
    from rsg.skills.nether.events import BunkerBuilt

    s = r.s
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    if r.d.plan.death_drill_phase == "fortress" and not s.died_once:
        s.died_once = True
        await r.spend(300)
        r.d.drilled_deaths.append("fortress")
        r.w.kill_player(DamageKind.MELEE, source="blaze")
        await r.snap()
        raise _Died()
    x, y, z = r.feet()
    if not s.bunker:
        s.bunker = True
        obs = await r.snap()
        r.publish(BunkerBuilt(skill=r.ctx.call.skill, dimension=Dimension.NETHER.value, spawner=(x + 2, y, z), fight_cell=(x, y, z), nook=None, window=(x + 1, y + 1, z), doorway_width_blocks=1, doorway_height_blocks=1.5, spawner_distance_blocks=2.0, placed=12, verified_tick=obs.stamp.tick))
    await r.spend(2000)
    r.give(("minecraft:blaze_rod", r.d.plan.rods_per_call))
    s.rods += r.d.plan.rods_per_call
    await r.read_inventory(f"{s.rods} blaze rods")
    if s.rods >= 8:
        return r.ok(f"{s.rods} rods")
    return r.partial(f"{s.rods} rods")


async def exit_home_portal(r: DriverRun) -> Outcome:
    s = r.s
    if r.p.dim is Dimension.OVERWORLD:
        await r.look("already in the Overworld")
        return r.ok("home")
    if r.p.dim is not Dimension.NETHER:
        return r.fail("nether.wrong_dimension", "not in the Nether")
    await r.spend(600)
    await _retrieve_bank(r)
    rec = _portal_in(r, Dimension.NETHER)
    if rec is None or not await _take_portal(r, rec, Dimension.OVERWORLD):
        return r.fail("nether.no_home_portal", "the home portal did not take the player back")
    s.home = True
    await r.spend(60)
    await r.look("back in the Overworld")
    return r.ok("home")


async def bank_or_retrieve(r: DriverRun) -> Outcome:
    """INV-A (simulated): retrieve the Nether bank into the inventory when it is no longer the
    protected bank of the active respawn point; nothing to do otherwise."""
    from rsg.supervisor.readings import bed_spawn

    s = r.s
    bed = bed_spawn(r.ctx.view)
    linked = [e for e in r.ctx.view.coords.query(CoordKind.BANK_CHEST) if bed is not None and e.attrs.get("respawn_entry_id") == bed.entry_id]
    if s.bank is None or (linked and r.p.dim is not Dimension.NETHER):
        await r.spend(20, chunk=20)
        return r.fail("survival.not_needed", "irreplaceables are carried or banked beside the active respawn point")
    if r.p.dim is not Dimension.NETHER:
        return r.fail("survival.bank_unreachable", "the bank is in the Nether")
    await r.spend(200)
    await _retrieve_bank(r)
    await r.read_inventory("bank retrieved into the inventory")
    return r.ok("irreplaceables carried")


# --- endgame ----------------------------------------------------------------------------------------------------------------


async def craft_eyes(r: DriverRun) -> Outcome:
    s = r.s
    await r.spend(300)
    rods = r.p.inventory.count("minecraft:blaze_rod")
    pearls = r.p.inventory.count("minecraft:ender_pearl")
    n = min(pearls, rods * 2)
    if n <= 0:
        await r.read_inventory("nothing to craft eyes from")
        return r.fail("endgame.craft_short", "no pearls or rods")
    r.take("minecraft:ender_pearl", n)
    r.take("minecraft:blaze_rod", (n + 1) // 2)
    r.give(("minecraft:ender_eye", n))
    s.eyes += n
    await r.read_inventory(f"{s.eyes} eyes crafted")
    return r.ok(f"{n} eyes")


def _stronghold(r: DriverRun) -> Any:
    p = r.p
    return r.w.profile.nearest_stronghold(p.x, p.z)


async def _throw_eye(r: DriverRun) -> Observation | None:
    """Select an eye and throw it through the body; return the observation that saw it."""
    inv = r.p.inventory
    if inv.count("minecraft:ender_eye") <= 0:
        return None
    from rsg.bodies.sim.inventory import SimStack

    slot = next((i for i in range(9) if inv.main[i] is not None and inv.main[i].item == "minecraft:ender_eye"), None)
    if slot is None:
        src = next((i for i in range(len(inv.main)) if inv.main[i] is not None and inv.main[i].item == "minecraft:ender_eye"), None)
        if src is None:
            return None
        inv.main[8], inv.main[src] = inv.main[src], inv.main[8]  # staged: the eyes on the hotbar
        slot = 8
    await r.ctx.body.select_slot(slot)
    from rsg.core.units import facing_to

    sh = _stronghold(r)
    tx, tz = sh.eye_target
    ex, ey, ez = r.p.eye()
    f = facing_to(Vec3(ex, ey, ez), Vec3(tx, ey + 4.0, tz))
    await r.ctx.body.look(f.yaw, max(-30.0, min(f.pitch, -8.0)))
    await r.ctx.body.use(1)
    seen: Observation | None = None
    for _ in range(12):
        await r.ctx.body.wait_ticks(5)
        obs = await r.snap()
        eye = obs.get(ObsChannel.EYE_TRACK)
        if eye.known:
            seen = obs
    return seen


async def throw_and_align(r: DriverRun) -> Outcome:
    s = r.s
    await r.spend(60)
    obs = await _throw_eye(r)
    if obs is None:
        return r.fail("endgame.eye_not_seen", "no eye seen after the throw")
    s.throws += 1
    r.cite(obs, ObsChannel.EYE_TRACK, EvidenceKind.DETECTION, f"eye throw {s.throws} tracked")
    return r.ok("eye thrown and aligned")


async def triangulate(r: DriverRun) -> Outcome:
    """Baseline throws (simulated travel), then a throw from beside the estimate: the eye sinks."""
    s = r.s
    sh = _stronghold(r)
    tx, tz = sh.eye_target
    await r.spend(2400)
    if s.throws == 0:
        s.throws = 2
    sinking = False
    for dx, dz in ((6, 6), (-6, 6), (6, -6), (-6, -6)):
        gx, gz = int(tx) + dx, int(tz) + dz
        gy = r.ground(gx, gz, Dimension.OVERWORLD)
        r.clear_box(gx - 1, gy, gz - 1, gx + 1, gy + 8, gz + 1, floor="minecraft:grass_block")
        r.teleport(gx + 0.5, float(gy), gz + 0.5, dim=Dimension.OVERWORLD)
        await r.snap()
        obs = await _throw_eye(r)
        if obs is None:
            continue
        s.throws += 1
        eye = obs.get(ObsChannel.EYE_TRACK).value_or_none()
        r.cite(obs, ObsChannel.EYE_TRACK, EvidenceKind.DETECTION, "eye throw beside the estimate")
        if eye is not None and eye.behaviour is EyeBehaviour.SINKING:
            sinking = True
            break
    if not r.evidence:
        return r.fail("endgame.eye_not_seen", "no eye seen near the estimate")
    await r.propose(CoordKind.STRONGHOLD_ESTIMATE, (tx, float(sh.floor_y), tz), attrs={"throws": s.throws})
    if sinking:
        s.sank = True
        return r.ok("a thrown eye sank")
    return r.partial("estimate made; the eye did not visibly sink")


async def dig_to_stronghold(r: DriverRun) -> Outcome:
    s = r.s
    if not s.sank and not r.ctx.view.milestones.reached("exit.eye_sank"):
        return r.fail("endgame.no_sinking_eye", "no sinking eye yet: dig only above a confirmed stronghold")
    return await _enter_stronghold(r)


async def _enter_stronghold(r: DriverRun) -> Outcome:
    from rsg.skills.endgame.events import DigProgress

    s = r.s
    sh = _stronghold(r)
    await r.spend(1500)
    cx, cz = sh.chunk
    x, z = cx * 16 + 4, cz * 16 + 4
    y = int(sh.floor_y) + 1
    r.clear_box(x - 1, y, z - 1, x + 1, y + 2, z + 1, floor="minecraft:stone_bricks")
    r.teleport(x + 0.5, float(y), z + 0.5, dim=Dimension.OVERWORLD)
    s.stronghold_entered = True
    obs = await r.snap()
    r.publish(DigProgress(skill=r.ctx.call.skill, tick=obs.stamp.tick, bedrock_reached=False, stone_bricks_seen=True, feet_y=y, result="stronghold"))
    await r.propose(CoordKind.STRONGHOLD_ENTRANCE, (x + 0.5, float(y), z + 0.5))
    await r.look("inside the stronghold")
    return r.ok("entered the stronghold")


async def stronghold_dfs(r: DriverRun) -> Outcome:
    from rsg.skills.endgame.events import RoomVisited

    s = r.s
    if not s.stronghold_entered:
        out = await _enter_stronghold(r)
        if out.status is not OutcomeStatus.SUCCEEDED:
            return out
    sh = _stronghold(r)
    await r.spend(2400)
    x, y, z = r.feet()
    for depth in range(1, int(sh.portal_depth) + 1):
        r.publish(RoomVisited(skill=r.ctx.call.skill, tick=r.w.tick, room_id=depth, parent_id=depth - 1, depth=depth, depth_below_five_way=min(depth, 3), exits=2, kind_hint="room", center=(x + 0.5, float(y), z + 0.5)))
    room = (x + 6, y, z)
    r.clear_box(room[0] - 4, y, room[2] - 4, room[0] + 4, y + 3, room[2] + 4, floor="minecraft:stone_bricks")
    r.teleport(room[0] + 0.5, float(y), room[2] - 2.5, dim=Dimension.OVERWORLD)
    s.portal_room = room
    from rsg.bodies.sim import testkit as tk
    from rsg.skills.endgame.events import PortalFramesRead

    pre = sum(1 for f in sh.prefilled if f)
    for i, (fx, fz) in enumerate(_frame_ring(room[0], room[2])):
        tk.set_block(r.w, fx, y, fz, "minecraft:end_portal_frame", dim=Dimension.OVERWORLD, meta=0x4 if i < pre else 0)
    await r.propose(CoordKind.PORTAL_ROOM, (room[0] + 0.5, float(y), room[2] + 0.5))
    obs = await r.look("portal room reached; frames in view")
    r.publish(PortalFramesRead(skill=r.ctx.call.skill, tick=obs.stamp.tick, visible=True, filled=pre, total=12, center=room))
    await r.snap()
    return r.ok("portal room found")


def _frame_ring(cx: int, cz: int) -> list[tuple[int, int]]:
    out = []
    for i in (-1, 0, 1):
        out += [(cx + i, cz - 2), (cx + i, cz + 2), (cx - 2, cz + i), (cx + 2, cz + i)]
    return out


async def fill_frames_but_one(r: DriverRun) -> Outcome:
    from rsg.bodies.sim import testkit as tk
    from rsg.skills.endgame.events import PortalFramesRead

    s = r.s
    if s.portal_room is None:
        return r.fail("endgame.no_portal_room", "no portal room recorded")
    cx, y, cz = s.portal_room
    await r.spend(300)
    if not s.frames_filled:
        need = 11
        r.take("minecraft:ender_eye", min(need, r.p.inventory.count("minecraft:ender_eye")))
        for i, (fx, fz) in enumerate(_frame_ring(cx, cz)):
            meta = 0x4 if i < need else 0
            tk.set_block(r.w, fx, y, fz, "minecraft:end_portal_frame", dim=Dimension.OVERWORLD, meta=meta)
        s.frames_filled = True
    obs = await r.look("eleven of twelve frames filled")
    r.publish(PortalFramesRead(skill=r.ctx.call.skill, tick=obs.stamp.tick, visible=True, filled=11, total=12, center=(cx, y, cz)))
    await r.snap()
    return r.ok("frames filled but one")


async def portal_room(r: DriverRun) -> Outcome:
    from rsg.bodies.sim import testkit as tk
    from rsg.skills.endgame.events import PortalActivated

    s = r.s
    if s.portal_room is None:
        return r.fail("endgame.no_portal_room", "no portal room recorded")
    if not s.frames_filled:
        out = await fill_frames_but_one(r)
        if out.status is not OutcomeStatus.SUCCEEDED:
            return out
    cx, y, cz = s.portal_room
    await r.spend(200)
    bed, chest = _base_cells(r)
    if s.room_bed is None:
        s.room_bed = bed
        r.give(("minecraft:white_bed", 1))
        await _place_bed_and_set_spawn(r, bed)
    if s.room_chest is None:
        s.room_chest = chest
        await _place_spare_chest(r, chest)
    for fx, fz in _frame_ring(cx, cz):
        tk.set_block(r.w, fx, y, fz, "minecraft:end_portal_frame", dim=Dimension.OVERWORLD, meta=0x4)
    r.take("minecraft:ender_eye", 1)
    r.w.activate_end_portal(Dimension.OVERWORLD, (cx, y, cz))
    s.portal_active = True
    obs = await r.look("last eye placed: the End portal is active")
    r.publish(PortalActivated(skill=r.ctx.call.skill, tick=obs.stamp.tick, center=(cx, y, cz)))
    await r.snap()
    return r.ok("portal room complete")


async def end_arrival(r: DriverRun) -> Outcome:
    from rsg.skills.endgame.events import ArrivalClassified

    s = r.s
    if r.p.dim is Dimension.OVERWORLD:
        if s.portal_room is None:
            return r.fail("endgame.portal_not_active", "no active End portal")
        if not s.portal_active:
            out = await portal_room(r)
            if out.status is not OutcomeStatus.SUCCEEDED:
                return out
        cx, y, cz = s.portal_room
        r.teleport(cx + 0.5, float(y), cz + 0.5, dim=Dimension.OVERWORLD)
        for _ in range(6):
            await r.ctx.body.wait_ticks(5)
            await r.snap()
            if r.p.dim is Dimension.END:
                break
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "the End portal did not take the player")
    s.end_entered = True
    await r.spend(60)
    kind = r.w.profile.end_arrival.kind
    label = "buried" if kind.startswith("buried") else kind
    obs = await r.look(f"End arrival classified: {label}")
    r.publish(ArrivalClassified(skill=r.ctx.call.skill, tick=obs.stamp.tick, arrival=label))
    await r.snap()
    if label in ("gap", "buried"):
        return r.fail("endgame.arrival_unclassified", f"arrival needs the {label} fallback")
    return await _walk_into_ring(r)


async def _walk_into_ring(r: DriverRun) -> Outcome:
    s = r.s
    radius = float(r.d.facts.value("end.pillars").value["ring_radius"])
    target = radius * 0.5
    await r.spend(600)
    x, z = target, 0.0
    y = r.ground(int(math.floor(x)), 0, Dimension.END)
    if y <= 0:
        r.clear_box(int(x) - 1, 64, -1, int(x) + 1, 66, 1, floor="minecraft:end_stone")
        y = 64
    r.teleport(x + 0.5, float(y), 0.5, dim=Dimension.END)
    s.inside_ring = True
    await r.look("inside the pillar ring")
    return r.ok("inside the ring")


async def end_bridge_west(r: DriverRun) -> Outcome:
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "not in the End")
    await r.spend(900, move=(-1, 0))
    return await _walk_into_ring(r)


async def end_staircase_west(r: DriverRun) -> Outcome:
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "not in the End")
    await r.spend(1200, move=(-1, 0))
    return await _walk_into_ring(r)


async def shoot_crystals(r: DriverRun) -> Outcome:
    from rsg.bodies.sim.dragon import EndCrystal
    from rsg.skills.endgame.events import CrystalDestroyed, CrystalsCounted

    s = r.s
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "not in the End")
    await r.spend(1500)
    n = 0
    for e in [e for e in list(r.w.entities.values()) if isinstance(e, EndCrystal) and not e.removed and e.dim is Dimension.END]:
        e.destroy(r.w, by_player=True, cause="arrow")
        n += 1
        r.publish(CrystalDestroyed(skill=r.ctx.call.skill, tick=r.w.tick, bearing=0.0, caged=bool(getattr(e, "caged", False)), shots=1))
    s.crystals_cleared = True
    obs = await r.look(f"{n} crystals destroyed; none left standing")
    r.publish(CrystalsCounted(skill=r.ctx.call.skill, tick=obs.stamp.tick, alive=0, destroyed_total=n, complete=True))
    await r.snap()
    return r.ok("crystals cleared")


def _dragon(r: DriverRun) -> Any:
    return r.w.dragon


async def _wait_for_perch(r: DriverRun, max_ticks: int) -> bool:
    waited = 0
    while waited < max_ticks:
        d = _dragon(r)
        if d is not None and d.perched:
            return True
        await r.spend(100, chunk=50)
        waited += 100
    d = _dragon(r)
    return d is not None and d.perched


async def first_perch_watch(r: DriverRun) -> Outcome:
    s = r.s
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "not in the End")
    if not await _wait_for_perch(r, 12000):
        await r.look("watched: no perch yet")
        return r.fail("endgame.watch_timeout", "no perch within the watch")
    s.first_perch = True
    await r.look("the dragon perched on the fountain")
    return r.ok("first perch seen")


async def perch_melee(r: DriverRun) -> Outcome:
    """Axe swings on a perched dragon: the first perched visit costs it enough to take off
    (the perch ends, which the dragon tracker counts), a later perch finishes it."""
    from rsg.bodies.sim.damage import DamageKind

    s = r.s
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "not in the End")
    if not await _wait_for_perch(r, 6000):
        return r.fail("endgame.not_perched", "the dragon is not perched")
    d = _dragon(r)
    if d is None:
        return r.fail("endgame.dragon_unseen", "no dragon")
    await r.spend(60, chunk=20)
    if s.melee_perches == 0:
        takeoff = float(r.w.rules.num("dragon.sitting_takeoff_damage"))
        d.hurt_part(r.w, min(float(d.health) - 1.0, takeoff + 1.0), DamageKind.MELEE, head=True, by_player=True)
        s.melee_perches += 1
        await r.spend(200, chunk=20)
        await r.look("five head swings; the dragon took off")
        return r.partial("the dragon took off after the swings")
    d.hurt_part(r.w, float(d.health), DamageKind.MELEE, head=True, by_player=True)
    for _ in range(40):
        if r.w.dragon_killed:
            break
        await r.spend(20, chunk=20)
    if not r.w.dragon_killed:
        return r.fail("endgame.not_dead", "the dragon did not die")
    s.dragon_killed = True
    await r.look("the dragon is dead; the exit portal is open")
    return r.ok("dragon killed")


async def exit_portal(r: DriverRun) -> Outcome:
    s = r.s
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.wrong_dimension", "not in the End")
    if not s.dragon_killed:
        return r.fail("endgame.dragon_alive", "the dragon is alive")
    fx, fy, fz = r.w.end_gen.fountain
    r.teleport(fx + 1.5, float(fy), fz + 0.5, dim=Dimension.END)
    for _ in range(10):
        await r.ctx.body.wait_ticks(2)
        obs = await r.snap()
        scr = obs.screen.value_or_none()
        if scr is not None and scr.screen is ScreenType.CREDITS:
            r.cite(obs, ObsChannel.SCREEN, EvidenceKind.SCREEN, "credits screen")
            return r.ok("exit portal entered")
    return r.fail("endgame.credits_unseen", "no credits screen")


async def respawn_and_reenter(r: DriverRun) -> Outcome:
    """Restock at the stronghold base, re-enter the End and walk back into the ring."""
    s = r.s
    await r.spend(300)
    s.inside_ring = False
    if r.p.dim is Dimension.OVERWORLD:
        r.give(("minecraft:cobblestone", 32), ("minecraft:stone_axe", 1), ("minecraft:cooked_beef", 6))
        if s.portal_room is None:
            return r.fail("endgame.portal_not_active", "no End portal recorded")
        cx, y, cz = s.portal_room
        r.teleport(cx + 0.5, float(y), cz + 0.5, dim=Dimension.OVERWORLD)
        for _ in range(6):
            await r.ctx.body.wait_ticks(5)
            await r.snap()
            if r.p.dim is Dimension.END:
                break
    if r.p.dim is not Dimension.END:
        return r.fail("endgame.reentry_failed", "the End portal did not take the player")
    return await _walk_into_ring(r)


async def death_recovery(r: DriverRun) -> Outcome:
    """Corpse run (simulated): walk back to the death point and pick the dropped items up."""
    from rsg.bodies.sim.entities import ItemEntity

    p = r.p
    death = p.death
    await r.spend(400)
    r.s.recovered = len(p.deaths)
    if death is None:
        await r.look("no death to recover from")
        return r.ok("nothing to recover")
    if death.items_lost:
        await r.read_inventory("items lost in lava/void: restocked from the spare kit")
        r.give(("minecraft:cobblestone", 32), ("minecraft:stone_pickaxe", 1), ("minecraft:cooked_beef", 6))
        return r.ok("restocked from the spare kit")
    if death.dim is not p.dim and death.dim in (Dimension.NETHER, Dimension.OVERWORLD):
        rec = _portal_in(r, p.dim)
        if rec is not None:
            await _take_portal(r, rec, death.dim)
    if p.dim is not death.dim:
        return r.fail("survival.portal_failed", "could not get back to the death dimension")
    dx, dy, dz = death.pos
    r.safe_teleport(dx, dy, dz)
    n = 0
    for e in list(r.w.entities_near(p.dim, (dx, dy, dz), 8.0)):
        if isinstance(e, ItemEntity) and not e.removed:
            p.inventory.add(e.stack)
            e.remove(r.w)
            n += 1
    await r.spend(40, chunk=20)
    await r.read_inventory(f"corpse run: {n} stacks picked up")
    return r.ok(f"recovered {n} stacks")


ONCE_PER_PHASE: frozenset[str] = frozenset(
    {
        "overworld.spawn_survey",
        "nether.travel",
        "nether.structure_search",
        "nether.search_step_out",
        "nether.fortress_approach",
        "endgame.craft_eyes",
        "endgame.throw_and_align",
    }
)
"""Drivers whose set piece, once it succeeded in a phase, has nothing left to do in that phase."""

DONE: dict[str, Callable[[DriverRun], bool]] = {
    "overworld.spawn_survey": lambda r: r.d.calls.get("overworld.spawn_survey", 0) > 1,
    "overworld.craft_kit": lambda r: r.s.kit_step >= len(r.d.kit_tranches()),
    "overworld.staircase_down": lambda r: r.s.iron_given and not (r.s.cave_route or _route(r) == "portal.cave_lava") or (r.s.cave_route and r.s.lava_found),
    "portal.find_lava": lambda r: r.s.lava_found,
    "portal.prepare_pool": lambda r: r.s.pool_ready,
    "portal.cast": lambda r: r.s.frame is not None and r.s.pool_ready and r.d.calls.get("portal.cast", 0) > 1 and r.s.lit,
    "portal.light": lambda r: r.s.lit,
    "portal.set_base": lambda r: r.s.base_bed is not None and r.s.base_chest is not None,
    "nether.arrival": lambda r: r.s.walled and r.p.dim is Dimension.NETHER,
    "nether.gold_boots": lambda r: r.s.boots,
    "nether.bastion_classify": lambda r: r.s.classified not in (None, "stables"),
    "nether.bank_at_portal": lambda r: r.s.banked,
    "survival.bank_objectives": lambda r: r.s.banked,
    "nether.exit_home_portal": lambda r: r.s.home,
    "endgame.dig_to_stronghold": lambda r: r.s.stronghold_entered,
    "endgame.stronghold_dfs": lambda r: r.s.portal_room is not None,
    "endgame.fill_frames_but_one": lambda r: r.s.frames_filled,
    "endgame.portal_room": lambda r: r.s.portal_active,
    "survival.set_respawn": lambda r: (r.s.room_bed if _at_room(r) else r.s.base_bed) is not None,
    "survival.place_spare_kit": lambda r: (r.s.room_chest if _at_room(r) else r.s.base_chest) is not None,
    "endgame.shoot_crystals": lambda r: r.s.crystals_cleared,
    "endgame.first_perch_watch": lambda r: r.s.first_perch,
    "endgame.perch_melee": lambda r: r.s.dragon_killed,
    "endgame.respawn_and_reenter": lambda r: r.p.dim is Dimension.END and r.s.inside_ring,
    "survival.death_recovery": lambda r: len(r.p.deaths) <= r.s.recovered,
}
"""Per driver: the effect is already in place, so the call fails fast (as a real skill that has
nothing to do would), which lets the coded scheduler's failure cool-down move on."""


def _at_room(r: DriverRun) -> bool:
    return r.s.portal_room is not None and r.s.stronghold_entered


def _route(r: DriverRun) -> str | None:
    route = r.ctx.extras.get("supervisor.route") or {}
    return route.get("route_id") if isinstance(route, dict) else None


DRIVER_FNS: dict[str, DriverFn] = {
    "overworld.spawn_survey": spawn_survey,
    "overworld.craft_kit": craft_kit,
    "overworld.staircase_down": staircase_down,
    "portal.find_lava": find_lava,
    "portal.prepare_pool": prepare_pool,
    "portal.cast": cast,
    "portal.light": light,
    "portal.set_base": set_base,
    "nether.arrival": nether_arrival,
    "nether.gold_boots": gold_boots,
    "nether.structure_search": structure_search,
    "nether.search_step_out": search_step_out,
    "nether.travel": nether_travel,
    "nether.bastion_classify": bastion_classify,
    "nether.booth_barter": booth_barter,
    "nether.enderman_cell_hunt": enderman_cell_hunt,
    "nether.bank_at_portal": bank_objectives,
    "nether.fortress_approach": fortress_approach,
    "nether.spawner_bunker": spawner_bunker,
    "nether.exit_home_portal": exit_home_portal,
    "endgame.craft_eyes": craft_eyes,
    "endgame.throw_and_align": throw_and_align,
    "endgame.triangulate": triangulate,
    "endgame.dig_to_stronghold": dig_to_stronghold,
    "endgame.stronghold_dfs": stronghold_dfs,
    "endgame.portal_room": portal_room,
    "endgame.fill_frames_but_one": fill_frames_but_one,
    "endgame.end_arrival": end_arrival,
    "endgame.end_bridge_west": end_bridge_west,
    "endgame.end_staircase_west": end_staircase_west,
    "endgame.shoot_crystals": shoot_crystals,
    "endgame.first_perch_watch": first_perch_watch,
    "endgame.perch_melee": perch_melee,
    "endgame.exit_portal": exit_portal,
    "endgame.respawn_and_reenter": respawn_and_reenter,
    "survival.set_respawn": set_respawn,
    "survival.place_spare_kit": place_spare_kit,
    "survival.bank_objectives": bank_objectives,
    "survival.death_recovery": death_recovery,
    "survival.bank_or_retrieve": bank_or_retrieve,
}


def driven_names(names: Iterable[str]) -> list[str]:
    return [n for n in DRIVEN_SKILLS if n in set(names)]
