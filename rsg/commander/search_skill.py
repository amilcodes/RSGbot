"""``search.target``: the coded long-horizon search as one skill (flag ``CommanderConfig.search_policy``, default OFF).

The LLM (program Commander or the per-step hybrid policy) chooses WHAT and WHEN::

    use_skill skill=search.target target=warped_forest            # Nether: bastion | fortress | nether_structure | warped_forest
    use_skill skill=search.target target=village max_legs=4       # Overworld: village | lava | surface_iron
    use_skill skill=search.target target=fortress bearing=-90     # favour a bearing it has a reason for (a signal, a glimpse)

and the code chooses WHERE: :func:`rsg.worldmodel.search_policy.decide` picks each leg from the
spatial memory (region-aware sweep, never re-searching covered ground, avoiding unsafe bearings and
failed legs), this skill walks it with the existing travel skill and probes with the existing probe
skill, both through :func:`rsg.commander.macros.delegate` (same call, budget and abort polling):

=============  ====================================  ==========================================
dimension      travel                                 probe (recorded with ``record_probe``)
=============  ====================================  ==========================================
the Nether     ``nether.travel {x, z, stop_blocks}``  ``nether.structure_search {max_points: 1}``
the Overworld  ``overworld.walk_to {x, z, tol}``      ``commander.survey {views: 8}``
=============  ====================================  ==========================================

One call walks at most ``max_legs`` legs, then returns PARTIAL (searched, not found yet; the
coverage is kept in the memory, so calling again continues where it stopped). SUCCEEDED when the
target is known (CoordinateBook / sightings, perception only); FAILED ``search.*`` when the policy
gives up (``exhausted`` / ``budget_spent`` / ``legs_failing`` / ``wrong_dimension``) with the switch
hint in the detail. Needs the spatial memory (``commander.spatial_memory``): without it the skill is
not registered (wiring) and, if called anyway, fails ``search.no_memory``.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.outcome import Outcome, OutcomeStatus, register_reason_codes
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.worldmodel.search_policy import NETHER, NETHER_PROBE, SURVEY, TARGET_NAMES, TARGETS, Decision, RegionGrid, SearchState, decide, nether_grid, state_for, summary_line, target_spec
from rsg.worldmodel.spatial import SpatialMemory, dim_key, from_extras

from .macros import delegate

SKILL = "search.target"

REASONS = {
    "exhausted": "every slot of the search area within the radius was searched (or the remaining probability is negligible)",
    "budget_spent": "the search's leg / distance limits are spent",
    "legs_failing": "three legs in a row could not be walked",
    "wrong_dimension": "the target is not searched in this dimension",
    "no_memory": "the coded search needs the spatial memory (commander.spatial_memory)",
    "no_position": "no F3 position to search from",
    "no_probe": "the probe skill for this dimension is not registered in this run",
}
register_reason_codes("search", REASONS)

TRAVEL = {NETHER: "nether.travel", "overworld": "overworld.walk_to"}
PROBE = {NETHER_PROBE: "nether.structure_search", SURVEY: "commander.survey"}
WANT = {"bastion": "bastion", "fortress": "fortress"}  # nether.structure_search's ``want`` (else "any")
STOP_REASONS = ("core.death", "motor.fell", "motor.took_damage")  # a leg / probe that ended like this ends the search call

TargetName = Literal["bastion", "fortress", "nether_structure", "warped_forest", "village", "lava", "surface_iron"]
assert set(TargetName.__args__) == set(TARGET_NAMES)  # type: ignore[attr-defined]


class SearchParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target: TargetName
    max_legs: int = Field(6, ge=1, le=20)  # legs in this call (the search continues in the next call)
    bearing: float | None = Field(None, ge=-180.0, le=180.0)  # favour this F3 yaw from here (x3 value in a +-25 deg wedge)
    new_only: bool = False  # ignore instances already known when the search started (e.g. a pool that proved unusable)
    max_radius: float | None = Field(None, ge=64.0, le=3000.0)  # override the target's search radius from the origin


def grid_from_facts(target: str, facts: Any) -> RegionGrid | None:
    """The Nether placement grid from the run's fact base (None: keep the module defaults)."""
    if target not in ("bastion", "fortress", "nether_structure") or facts is None:
        return None
    try:
        from rsg.calculators.base import FactReader

        r = FactReader(facts)
        size = float(r.num("nether.region_size"))
        span = float(r.pending_num("nether.structure_placement_range_chunks")) * 16.0
        p_fort = float(r.num("nether.fortress_probability"))
        fail = float(r.pending_num("nether.bastion_basalt_fail_fraction")) if bool(r.value("nether.bastion_fails_in_basalt_deltas")) else 0.0
        return nether_grid({"bastion": "bastion", "fortress": "fortress"}.get(target, "any"), size=size, span=span, p_fortress=p_fort, p_bastion=(1.0 - p_fort) * (1.0 - fail), source="facts")
    except Exception:  # noqa: BLE001 - facts missing in a test / reduced run: the defaults are the same 1.16.1 numbers
        return None


def _non_derived(out: Outcome) -> list[Any]:
    return [e for e in out.evidence if not e.is_derived]


async def _fresh_evidence(ctx: SkillContext, summary: str) -> list[Any]:
    try:
        from rsg.motor.sense import Snapshot

        s = Snapshot(await ctx.body.capture())
    except Exception:  # noqa: BLE001
        return []
    ev = s.f3_evidence(summary) or s.hud_evidence(summary)
    return [ev] if ev is not None else []


def _here(ctx: SkillContext, mem: SpatialMemory) -> tuple[float, float] | None:
    try:
        view = ctx.views.latest()
        mem.observe_view(view)
        coords = getattr(view, "coords", None)
        if coords is not None:
            mem.sync_landmarks(getattr(coords, "entries", ()) or ())
    except Exception:  # noqa: BLE001 - the memory is advice; a bad view must not break the search
        pass
    return None if mem.pos is None else (mem.pos[0], mem.pos[2])


class SearchTarget:
    spec = SkillSpec(
        name=SKILL,
        summary="Coded long-horizon search for a bastion / fortress / warped forest / village / lava / surface iron: region-aware sweep that never re-searches covered ground",
        params_model=SearchParams,
        default_tick_budget=6000,
        max_tick_budget=36_000,
        gate_tags=("lava_adjacent",),
        risk=RiskClass.MEDIUM,
    )

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def safe_idle(self, ctx: SkillContext) -> None:
        await ctx.body.release_all()

    async def run(self, ctx: SkillContext) -> Outcome:
        p = SearchParams(**ctx.call.params)
        mem = from_extras(ctx.extras)
        if mem is None:
            return Outcome.failed(ctx.call, "search.no_memory", "set commander.spatial_memory (and commander.search_policy)")
        spec = target_spec(p.target, grid=grid_from_facts(p.target, ctx.facts), max_radius=p.max_radius)
        here = _here(ctx, mem)
        if here is None:
            return Outcome.failed(ctx.call, "search.no_position", "no F3 position in the spatial memory")
        st = state_for(mem, p.target, here=here, new_only=p.new_only)
        st.calls += 1
        st.done = None
        if p.bearing is not None:
            st.hints.append((here[0], here[1], float(p.bearing)))
            del st.hints[:-3]
        evidence: list[Any] = []
        legs = steps = 0
        d: Decision | None = None
        while True:
            steps += 1
            here = _here(ctx, mem) or here
            d = decide(mem, st, spec, here=here)
            ctx.log.info("search %s: %s %s %s", p.target, d.kind, d.reason, d.detail)
            if d.kind == "found":
                st.done, st.last = "found", d.detail
                ev = await _fresh_evidence(ctx, f"search {p.target}: {d.detail}")
                return Outcome.succeeded(ctx.call, ev + evidence[-2:], detail=f"{d.detail}; {summary_line(st, d)}") if ev or evidence else Outcome.unverified(ctx.call, d.detail)
            if d.kind == "give_up":
                st.done, st.last = d.reason, d.detail
                return Outcome.failed(ctx.call, f"search.{d.reason}", f"{d.detail}; {summary_line(st, d)}"[:400])
            if legs >= p.max_legs or steps > 3 * p.max_legs:  # steps: a probe that keeps not running must not spin
                break
            assert d.waypoint is not None
            dim = dim_key(mem.dim)
            if math.hypot(d.waypoint[0] - here[0], d.waypoint[1] - here[1]) > 3.0:
                travel = TRAVEL.get(dim)
                if travel is None or travel not in self.registry:
                    return Outcome.failed(ctx.call, "search.wrong_dimension", f"no travel skill for {dim}")
                params = {"x": round(d.waypoint[0], 1), "z": round(d.waypoint[1], 1)}
                params.update({"stop_blocks": 4.0} if dim == NETHER else {"tol": 2.0})
                out = await delegate(ctx, self.registry, travel, params)
                legs += 1
                evidence += _non_derived(out)
                reached = _here(ctx, mem) or here
                if out.status is OutcomeStatus.CANCELLED or out.reason in STOP_REASONS:
                    st.leg_failed(here, d.waypoint, reached, t=mem.t)
                    return out
                if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                    st.leg_done(here, reached)
                    st.last = f"leg to ({d.waypoint[0]:.0f},{d.waypoint[1]:.0f}) ok"
                else:
                    mem.on_outcome(out.reason)  # the blocked / lava / drop cell ahead (the hook sees only this skill's outcome)
                    st.leg_failed(here, d.waypoint, reached, t=mem.t)
                    st.last = f"leg to ({d.waypoint[0]:.0f},{d.waypoint[1]:.0f}) failed: {out.reason}"
                    continue
            if d.probe:
                stop = await self._probe(ctx, mem, st, spec.probe, p.target, evidence)
                if stop is not None:
                    return stop
        st.last = f"{legs} legs this call, not found yet"
        detail = f"not found yet (call again to continue: coverage is kept); {summary_line(st, d)}"[:400]
        if evidence:
            return Outcome(call_id=ctx.call.call_id, skill=ctx.call.skill, status=OutcomeStatus.PARTIAL, reason="core.ok", evidence=tuple(evidence[-4:]), detail=detail)
        return Outcome.unverified(ctx.call, detail)

    async def _probe(self, ctx: SkillContext, mem: SpatialMemory, st: SearchState, kind: str, target: str, evidence: list[Any]) -> Outcome | None:
        skill = PROBE.get(kind)
        if skill is None or skill not in self.registry:
            # never pretend a probe ran: without one the slot stays open and the policy would pick it again
            return Outcome.failed(ctx.call, "search.no_probe", f"{skill or kind} is not registered in this run")
        params: dict[str, Any] = {"want": WANT.get(target, "any"), "max_points": 1} if kind == NETHER_PROBE else {"views": 8, "pitch": 0.0}
        out = await delegate(ctx, self.registry, skill, params)
        evidence += _non_derived(out)
        if out.status is OutcomeStatus.CANCELLED or out.reason in STOP_REASONS:
            return out
        if out.status is not OutcomeStatus.UNAVAILABLE:
            # a probe that ran (found something or not) covers its sight radius; recorded where it stood
            _here(ctx, mem)
            if mem.record_probe(kind):
                st.probes += 1
        return None


def install_search_skills(registry: SkillRegistry) -> list[str]:
    """Register ``search.target`` (idempotent). Returns the names added."""
    if SKILL in registry:
        return []
    registry.register(SearchTarget(registry))
    return [SKILL]


def search_note(mem: SpatialMemory | None, *, max_n: int = 1) -> list[str]:
    """MAP-block lines while the flag is on: how to call the search, and the latest ``max_n`` searches in this dimension."""
    lines = ["SEARCH (coded, never re-searches): use_skill skill=search.target target=" + "|".join(t for t in TARGET_NAMES if mem is None or TARGETS[t].dim == dim_key(mem.dim or "overworld"))]
    if mem is not None:
        from rsg.worldmodel.search_policy import summary_lines

        lines += summary_lines(mem, max_n=max_n)
    return lines


__all__ = ["REASONS", "SKILL", "SearchParams", "SearchTarget", "grid_from_facts", "install_search_skills", "search_note"]
