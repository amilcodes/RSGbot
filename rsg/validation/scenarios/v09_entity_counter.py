"""V09 entity-counter threshold (``bastion.entity_counter_threshold``).

Procedure (needs an integrated world, the client's own F3 overlay, world rotation and ground
truth -- the rsg-practice driver, or any driver with those capabilities): for each seed, a fresh
world; the subject enters the Nether at the origin, waits for chunks to load, and the client's
F3 is read (``F3Readout.bastion_signal()`` = ``b - (M + C)``). Ground truth is the nearest
bastion from ``locate``; "present" means within ``present_radius`` blocks (loaded entities).
On a dedicated server the F3 spawn-cap line (M, C) does not exist, so the RCON driver cannot run
this scenario.

Samples: params ``seed`` (or ``world`` = ``site@x,z``); measured ``signal, bastion_distance, present``.

Without world rotation (the rsg-practice driver on one integrated world) the procedure probes
``count`` Nether *sites* of the current world instead, ``site_spacing`` blocks apart along a
spiral (well beyond the 160-block presence radius and the bastion region size, so the sites are
independent); each site counts as one world (``params.world``). The F3 entity counts depend on
the render distance and the entity distance (both keyed in the client profile), and the client
must stand still at each site for ``load_ticks``.

Pass criterion: a threshold with at least 90% true positives and at most 10% false positives
over 50 seeds; it is stored as a per-machine calibration as well as the fact value.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.observation import ObsChannel
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import select_threshold, threshold_rates
from . import _common as K
from .base import FactScenario, ScenarioContext

TPR_MIN = 0.90
FPR_MAX = 0.10
"""Pass criterion of validation_facts.yaml (true-positive floor, false-positive ceiling)."""


def site_spiral(n: int, spacing: int, origin: tuple[int, int] = (0, 0)) -> list[tuple[int, int]]:
    """``n`` distinct points ``spacing`` apart on a square spiral around ``origin`` (origin excluded:
    the world spawn's portal area is not a random site)."""
    out: list[tuple[int, int]] = []
    x = z = 0
    dx, dz = 1, 0
    leg, steps, turns = 1, 0, 0
    while len(out) < n:
        x, z = x + dx, z + dz
        out.append((origin[0] + x * spacing, origin[1] + z * spacing))
        steps += 1
        if steps == leg:
            steps = 0
            dx, dz = -dz, dx
            turns += 1
            if turns % 2 == 0:
                leg += 1
    return out


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V09"
    mode = "observe_only"
    # WORLD_ROTATION is optional: without it the sites of the current world are probed
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.CLIENT_OVERLAY, DriverCapability.INTEGRATED_WORLD, DriverCapability.GROUND_TRUTH})
    sample_target: ClassVar[int | None] = 50
    default_params: ClassVar[Mapping[str, Any]] = {"seeds": None, "count": 50, "present_radius": 160, "load_ticks": 200, "nether_y": 70, "site_spacing": 2048, "site_origin": [0, 0], "rotate": None}
    procedure_summary = "fresh world per seed (or one Nether site per sample in the current world); F3 b - (M + C) vs the located nearest bastion"

    async def _probe_at(self, ctx: ScenarioContext, x: int, z: int, params: dict[str, Any]) -> None:
        lab = ctx.lab
        nether = Dimension.NETHER
        y = int(ctx.p("nether_y"))
        await lab.platform(x, y - 1, z, 2, "netherrack", clear_height=3, dimension=nether)
        await lab.teleport(x + 0.5, y, z + 0.5, dimension=nether)
        await lab.wait_ticks(int(ctx.p("load_ticks")))
        obs = await ctx.driver.observe()
        f3 = obs.readings.get(ObsChannel.F3)
        signal = None
        if f3 is not None and f3.value_or_none() is not None:
            signal = f3.value_or_none().bastion_signal()
        loc = await lab.locate("bastion_remnant", at=(x + 0.5, float(y), z + 0.5), dimension=nether)
        dist = None if loc is None else C.horizontal_distance((x + 0.5, z + 0.5), (loc.x, loc.z))
        if signal is None or (loc is not None and dist is None):
            ctx.sample(params, {"reason": "F3 counter not readable"}, "invalid")
            return
        ctx.sample(params, {"signal": signal, "bastion_distance": dist, "present": dist is not None and dist <= float(ctx.p("present_radius"))})

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        rotate = ctx.p("rotate")
        if rotate is None:
            rotate = ctx.driver.has(DriverCapability.WORLD_ROTATION)
        if rotate:
            seeds = ctx.p("seeds") or [None] * int(ctx.p("count"))
            for seed in seeds:
                world = await ctx.driver.new_world(seed)
                await lab.prepare_subject()
                await self._probe_at(ctx, 0, 0, {"seed": world.seed if world.seed is not None else seed})
            return
        await lab.prepare_subject()
        ox, oz = (int(v) for v in ctx.p("site_origin"))
        for k, (x, z) in enumerate(site_spiral(int(ctx.p("count")), int(ctx.p("site_spacing")), (ox, oz))):
            await self._probe_at(ctx, x, z, {"world": f"site{k}@{x},{z}", "site": [x, z]})

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "bastion.entity_counter_threshold"
        rows = [s for s in K.ok(runs) if isinstance(s.measured.get("signal"), (int, float)) and isinstance(s.measured.get("present"), bool)]
        present = [float(s.measured["signal"]) for s in rows if s.measured["present"]]
        absent = [float(s.measured["signal"]) for s in rows if not s.measured["present"]]
        seeds = K.world_keys(runs, rows)
        need = self.sample_target or 0
        rec = facts.get(fid).value
        tpr_rec, fpr_rec = threshold_rates(present, absent, float(rec)) if isinstance(rec, (int, float)) else (None, None)
        details: dict[str, Any] = {"seeds": len(seeds), "positives": len(present), "negatives": len(absent), "recorded_threshold_rates": {"tpr": tpr_rec, "fpr": fpr_rec}}
        calibration = None
        if len(seeds) < need:
            v = self.inconclusive(fid, f"{len(seeds)} seeds < {need}", n=len(seeds))
            passed = None
        else:
            choice = select_threshold(present, absent, tpr_min=TPR_MIN, fpr_max=FPR_MAX)
            if choice is None:
                v = self.decide(fid, FactDecision.CONFLICTING, f"no threshold reaches TPR >= {TPR_MIN:.0%} with FPR <= {FPR_MAX:.0%}", value=None, n=len(seeds))
                passed = False
            else:
                t = int(choice.threshold)
                calibration = {"name": "bastion_entity_counter", "threshold": t, "tpr": choice.tpr, "fpr": choice.fpr, "seeds": len(seeds)}
                v = self.decide(fid, FactDecision.VALIDATED, f"threshold {t}: TPR {choice.tpr:.2f}, FPR {choice.fpr:.2f} over {len(seeds)} seeds", value=t, n=len(seeds), agrees=None if rec is None else t == rec)
                passed = True
        return self.verdict(runs, [v], passed=passed, details=details, calibration=calibration)
