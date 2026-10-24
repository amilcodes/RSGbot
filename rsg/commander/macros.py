"""``commander.*`` skills: the DSL's macros and motor-primitive wrappers, registered in the run's
skill registry so gates, preconditions, budgets and ``run_skill_call`` apply to them like any skill.

* Macros: ``commander.look_verify`` (face a resolved target, verify the F3 targeted block),
  ``commander.survey`` (turn through 4 / 8 views, keeping the frames for a contact sheet),
  ``commander.wait`` (stand still, every guard active), ``commander.enter_portal`` (walk into the
  portal interior, hold up to 10 s, require the F3 dimension to change), ``commander.reread``
  (a full inventory read plus a fresh capture).
* Wrappers over ``motor.*`` primitives the DSL compiles to (``tunnel``, ``place``, ``pillar``,
  ``bucket``): same params model, gate tags and risk class as the primitive, so the gates judge
  them exactly as they would judge the primitive. Directive objectives cannot surface ``motor.*``
  skills (the option generator excludes that namespace), hence the wrappers.

Every macro reads the world back through a fresh capture and cites F3 / HUD evidence; nothing is
credited from the macro's own claim.
"""

from __future__ import annotations

import asyncio

import dataclasses
import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.outcome import Outcome, OutcomeStatus, register_reason_codes
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.core.version import TICKS_PER_SECOND

from .dsl import item_members

REASONS = {
    "target_mismatch": "the F3 targeted block is not the expected block after facing the target",
    "portal_not_entered": "the F3 dimension did not change within the portal hold time",
    "no_evidence": "no fresh perception reading to cite",
    "delegate_missing": "the primitive this macro wraps is not registered in this run",
    "glance_abort": "a glance aborted the step",
    "interrupted": "the Commander interrupted the step",
}
register_reason_codes("commander", REASONS)

EYE_HEIGHT = 1.62


class _P(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LookVerifyParams(_P):
    x: float
    z: float
    y: float | None = None
    yaw: float | None = Field(None, ge=-180.0, le=180.0)
    expect_block: str | None = None


class SurveyParams(_P):
    views: int = Field(4, ge=4, le=8)
    pitch: float = Field(10.0, ge=-30.0, le=60.0)


class WaitParams(_P):
    seconds: float = Field(10.0, ge=0.5, le=30.0)
    until: str | None = None


class EnterPortalParams(_P):
    x: float | None = None
    z: float | None = None
    hold_s: float = Field(10.0, ge=1.0, le=20.0)


class RereadParams(_P):
    fields: list[str] = Field(default_factory=lambda: ["inventory"])


def _snapshot(obs: Any) -> Any:
    from rsg.motor.sense import Snapshot

    return Snapshot(obs)


async def _evidence(ctx: SkillContext, summary: str) -> list[Any]:
    try:
        s = _snapshot(await ctx.body.capture())
    except Exception:  # noqa: BLE001
        return []
    ev = s.f3_evidence(summary) or s.hud_evidence(summary)
    return [ev] if ev is not None else []


async def delegate(ctx: SkillContext, registry: SkillRegistry, skill: str, params: dict[str, Any]) -> Outcome:
    """Run a registered skill inside this call (same call id, budget and abort polling)."""
    if skill not in registry:
        return Outcome.failed(ctx.call, "commander.delegate_missing", f"{skill} is not registered")
    sk = registry.get(skill)
    clean = sk.spec.validate_params(dict(params))
    sub = dataclasses.replace(ctx, call=ctx.call.model_copy(update={"skill": skill, "params": clean}))
    out = await sk.run(sub)
    return out.model_copy(update={"skill": ctx.call.skill}) if isinstance(out, Outcome) else Outcome.failed(ctx.call, "core.exception", f"{skill} returned no Outcome")


async def poll_aborts(ctx: SkillContext) -> Outcome | None:
    """Cooperative checkpoint: capture (which feeds the world model) and evaluate the call's abort
    conditions on the fresh view, exactly as ``run_skill_call`` does on its 50 ms wall poll. Needed
    where ticks run faster than wall time (the SimBody) and harmless live."""
    try:
        await ctx.body.capture()
        view = ctx.views.latest()
    except Exception:  # noqa: BLE001
        return None
    for spec in ctx.call.abort_conditions:
        try:
            if ctx.predicates.evaluate(spec, view).effective:
                return Outcome.cancelled(ctx.call, "core.aborted", f"abort condition {spec.name} {spec.args}")
        except KeyError:
            continue
    return None


def _ok(o: Outcome) -> bool:
    return o.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL)


class _Macro:
    spec: SkillSpec

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def safe_idle(self, ctx: SkillContext) -> None:
        await ctx.body.release_all()


class LookVerify(_Macro):
    spec = SkillSpec(name="commander.look_verify", summary="face a resolved target and verify the F3 targeted block", params_model=LookVerifyParams, default_tick_budget=200, max_tick_budget=1200)

    async def run(self, ctx: SkillContext) -> Outcome:
        p = LookVerifyParams(**ctx.call.params)
        s = _snapshot(await ctx.body.capture())
        pos = s.position
        yaw, pitch = p.yaw, 0.0
        if pos is not None:
            dx, dz = p.x - pos.x, p.z - pos.z
            yaw = math.degrees(math.atan2(-dx, dz))
            if p.y is not None:
                pitch = -math.degrees(math.atan2((p.y + 0.5) - (pos.y + EYE_HEIGHT), max(0.3, math.hypot(dx, dz))))
        if yaw is None:
            return Outcome.failed(ctx.call, "commander.no_evidence", "no F3 position and no bearing to face")
        out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": ((yaw + 180.0) % 360.0) - 180.0, "pitch": max(-89.0, min(89.0, pitch)), "tol_deg": 2.0})
        if not _ok(out):
            return out
        s2 = _snapshot(await ctx.body.capture())
        bid = s2.targeted_block_id
        if p.expect_block:
            want = set(item_members(p.expect_block))
            if bid is None or bid not in want:
                return Outcome.failed(ctx.call, "commander.target_mismatch", f"targeting {bid or 'nothing'}, wanted {p.expect_block}")
        ev = s2.f3_evidence(f"facing the target; targeting {bid or 'nothing'}")
        return Outcome.succeeded(ctx.call, [ev]) if ev is not None else Outcome.unverified(ctx.call, "no F3 reading after facing")


class Survey(_Macro):
    spec = SkillSpec(name="commander.survey", summary="turn through 4 or 8 views (information only); frames kept for a contact sheet", params_model=SurveyParams, default_tick_budget=200, max_tick_budget=600)

    async def run(self, ctx: SkillContext) -> Outcome:
        p = SurveyParams(**ctx.call.params)
        s = _snapshot(await ctx.body.capture())
        fac = s.facing
        base = fac.yaw if fac is not None else 0.0
        frames: list[Any] = []
        yaws: list[float] = []
        ev: list[Any] = []
        if fac is not None:
            # the instant sweep (practice mod input + frames): world frozen in TRAINING, one exact
            # turn and one frame per view, F3 read afterwards. Live S1 2026-10-07: the closed-loop
            # survey below took ~1 s per view and timed out its 8 s budget twice
            from rsg.motor.context import MotorContext
            from rsg.motor.sweep import quick_sweep, ring

            sw = await quick_sweep(MotorContext(ctx), ring(base, p.pitch, p.views), start=fac)
            if sw is not None:
                for v in sw.views:
                    frames.append(v.frame)
                    yaws.append(v.facing.yaw)
                    e = v.snap.f3_evidence(f"survey view yaw {v.facing.yaw:.0f}") if v.snap is not None else None
                    if e is not None:
                        ev.append(e)
                store = ctx.extras.get("commander.survey")
                if isinstance(store, dict):
                    store["frames"], store["yaws"] = frames, yaws
                return Outcome.succeeded(ctx.call, ev[:4]) if ev else Outcome.unverified(ctx.call, "no F3 reading during the survey")
        for k in range(p.views):
            yaw = ((base + k * 360.0 / p.views + 180.0) % 360.0) - 180.0
            out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": yaw, "pitch": p.pitch, "tol_deg": 3.0})
            if not _ok(out):
                break
            obs = await ctx.body.capture()
            frame = getattr(ctx.body, "last_frame", None)
            frames.append(frame)
            yaws.append(yaw)
            e = _snapshot(obs).f3_evidence(f"survey view yaw {yaw:.0f}")
            if e is not None:
                ev.append(e)
        store = ctx.extras.get("commander.survey")
        if isinstance(store, dict):
            store["frames"], store["yaws"] = frames, yaws
        return Outcome.succeeded(ctx.call, ev[:4]) if ev else Outcome.unverified(ctx.call, "no F3 reading during the survey")


class Wait(_Macro):
    spec = SkillSpec(name="commander.wait", summary="stand still for N seconds with every guard active", params_model=WaitParams, default_tick_budget=200, max_tick_budget=600, realtime_safe_idle=True)

    async def run(self, ctx: SkillContext) -> Outcome:
        p = WaitParams(**ctx.call.params)
        left = int(round(p.seconds * TICKS_PER_SECOND))
        while left > 0:
            step = min(10, left)
            await ctx.body.wait_ticks(step)
            left -= step
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
        ev = await _evidence(ctx, f"waited {p.seconds:.0f}s")
        return Outcome.succeeded(ctx.call, ev) if ev else Outcome.unverified(ctx.call, "no reading after the wait")


def _lit_portal(ctx: SkillContext, dim: Any, pos: Any) -> Any:
    """The nearest lit nether portal recorded in this dimension (``portal.light`` records the Overworld one at its
    bottom interior cell), or None."""
    from rsg.core.ledger import CoordKind
    from rsg.core.units import Dimension

    if dim is None:
        return None
    kind = CoordKind.OW_PORTAL if dim is Dimension.OVERWORLD else CoordKind.NETHER_PORTAL if dim is Dimension.NETHER else None
    if kind is None:
        return None
    try:
        es = [e for e in ctx.coords.snapshot().query(kind, dim, include_proposed=True) if e.attrs.get("lit", True)]
    except Exception:  # noqa: BLE001 - no book: no record
        return None
    if not es:
        return None
    return min(es, key=lambda e: e.pos.horizontal_distance(pos)) if pos is not None else es[-1]


class EnterPortal(_Macro):
    spec = SkillSpec(name="commander.enter_portal", summary="walk into the portal interior (the target, else the nearest lit portal recorded) and hold until the F3 dimension changes", params_model=EnterPortalParams, default_tick_budget=300, max_tick_budget=1200, risk=RiskClass.MEDIUM)

    async def run(self, ctx: SkillContext) -> Outcome:
        p = EnterPortalParams(**ctx.call.params)
        s0 = _snapshot(await ctx.body.capture())
        dim0 = s0.dimension
        x, z, where = p.x, p.z, "the target"
        if x is None or z is None:
            # no target (the ladder's "enter_portal"): the lit portal light_portal recorded, not a 10 s wait wherever
            # the player stands (2026-10-09 [portal-pure]: every untargeted enter_portal held outside the frame)
            rec = _lit_portal(ctx, dim0, s0.position)
            if rec is not None:
                x, z, where = rec.pos.x, rec.pos.z, f"the lit portal recorded at ({rec.pos.x:.1f}, {rec.pos.y:.0f}, {rec.pos.z:.1f})"
        walk = ""
        if x is not None and z is not None:
            out = await delegate(ctx, self.registry, "motor.walk_to", {"x": x, "z": z, "tol": 0.4})
            if out.status is OutcomeStatus.CANCELLED:
                return out
            if not _ok(out):
                walk = f"; the walk to {where} ended {out.reason} {out.detail[:100]}".rstrip()
        else:
            where = "no target and no lit portal recorded here"
        waited = 0
        hold = int(p.hold_s * TICKS_PER_SECOND)
        s = s0
        while waited < hold:
            await ctx.body.wait_ticks(10)
            waited += 10
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
            s = _snapshot(await ctx.body.capture())
            d = s.dimension
            if d is not None and dim0 is not None and d != dim0:
                ev = s.f3_evidence(f"dimension {getattr(dim0, 'value', dim0)} -> {getattr(d, 'value', d)}")
                text = f"entered {getattr(d, 'value', d)} through {where} after {waited / TICKS_PER_SECOND:.0f}s in the portal"
                return Outcome.succeeded(ctx.call, [ev], detail=text) if ev is not None else Outcome.unverified(ctx.call, "dimension changed without an F3 reading")
        at = s.position
        feet = f" at ({at.x:.1f}, {at.y:.0f}, {at.z:.1f})" if at is not None else ""
        return Outcome.failed(
            ctx.call,
            "commander.portal_not_entered",
            f"still in {getattr(dim0, 'value', dim0)}{feet} after {p.hold_s:.0f}s ({where}{walk}); the dimension changes after 4 s standing inside a lit frame: enter_portal target=xyz:X/Y/Z of the portal's inside (light_portal names it), or light_portal if it is not lit",
        )


class Reread(_Macro):
    spec = SkillSpec(name="commander.reread", summary="re-read suspect fields: full inventory and a fresh F3 / HUD capture", params_model=RereadParams, default_tick_budget=300, max_tick_budget=600)

    async def safe_idle(self, ctx: SkillContext) -> None:
        """A cut-short read can leave the inventory open (live 2026-10-15, three times: the next turns and looks were
        refused as not in game until the model closed it): close any screen, then release."""
        try:
            await ctx.body.close_screen()
        except Exception:  # noqa: BLE001 - nothing open, or the lease is gone
            pass
        await ctx.body.release_all()

    async def run(self, ctx: SkillContext) -> Outcome:
        p = RereadParams(**ctx.call.params)
        slots = ""
        if "inventory" in p.fields and "motor.read_full_inventory" in self.registry:
            try:
                out = await delegate(ctx, self.registry, "motor.read_full_inventory", {})
            finally:
                # also when the budget cancels the read: it must not leave the inventory open (the timeout path only
                # releases keys, it never runs safe_idle)
                try:
                    await asyncio.shield(ctx.body.close_screen())
                except BaseException:  # noqa: BLE001 - nothing open, or the lease is gone
                    pass
            if out.status is OutcomeStatus.CANCELLED:
                return out
            # a failed read says why (live 2026-10-24: every reread of two pilots failed 'inventory unknown' with no word
            # of which slots, for hours)
            slots = out.detail if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) else f"full inventory read failed ({out.reason}): {out.detail}"
        await ctx.body.wait_ticks(2)
        ev = await _evidence(ctx, f"re-read {', '.join(p.fields)}")
        return Outcome.succeeded(ctx.call, ev, detail=slots) if ev else Outcome.unverified(ctx.call, "no fresh reading" + (f"; {slots}" if slots else ""))


class Wrapper(_Macro):
    """``commander.<name>`` over one ``motor.*`` primitive: same params, tags and risk."""

    def __init__(self, registry: SkillRegistry, name: str, inner: str) -> None:
        super().__init__(registry)
        self.inner = inner
        ispec = registry.get(inner).spec
        # every field of the primitive's spec (params, budgets, capabilities, preconditions, gate
        # tags, risk, phases, milestones, realtime_safe_idle), only the name and summary differ
        self.spec = ispec.model_copy(update={"name": f"commander.{name}", "summary": f"{ispec.summary[:150]} (Commander step over {inner})"})

    async def run(self, ctx: SkillContext) -> Outcome:
        return await delegate(ctx, self.registry, self.inner, dict(ctx.call.params))

    async def safe_idle(self, ctx: SkillContext) -> None:
        inner = self.registry.get(self.inner) if self.inner in self.registry else None
        if inner is not None and hasattr(inner, "safe_idle"):
            await inner.safe_idle(ctx)  # e.g. release and sneak on a pillar / tunnel edge
        else:
            await ctx.body.release_all()


WRAPPERS = {"tunnel_1x2": "motor.tunnel_1x2", "tunnel": "motor.tunnel", "place": "motor.place_block", "pillar": "motor.pillar_up", "select": "motor.select_item", "use": "motor.use_item"}


def install_commander_skills(registry: SkillRegistry) -> list[str]:
    """Register the macros and wrappers (idempotent). Returns the names added."""
    added: list[str] = []
    for cls in (LookVerify, Survey, Wait, EnterPortal, Reread):
        sk = cls(registry)
        if sk.spec.name not in registry:
            registry.register(sk)
            added.append(sk.spec.name)
    for name, inner in WRAPPERS.items():
        if f"commander.{name}" in registry or inner not in registry:
            continue
        sk = Wrapper(registry, name, inner)
        registry.register(sk)
        added.append(sk.spec.name)
    return added


__all__ = ["REASONS", "WRAPPERS", "delegate", "install_commander_skills"]
