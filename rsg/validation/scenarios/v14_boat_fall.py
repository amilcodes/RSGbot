"""V14 boat fall immunity (``boat.fall_immunity_exceptions``).

Procedure (RCON + bot): a stone landing pad; for every height from ``height_min`` to
``height_max`` a boat is summoned floating (``NoGravity``) that many blocks above the pad, the
subject is stood beside it on a temporary block and the bot right-clicks to board, then the
boat's gravity is restored. Boarding is read from the **player's** data
(``RootVehicle.Entity.id``): 1.16.1 never writes a player into a vehicle's ``Passengers`` list
(players are not serialisable entities). Damage is the subject's health drop after landing; the
boat's survival is recorded. Heights next to the recorded exceptions are dropped
``repeats_near_exceptions`` times (default 2) so a lucky landing cannot decide them alone. A
drop that killed the subject counts as unsafe. Sample keys follow the rsg-practice
``boat_fall`` experiment: params ``height``; measured ``damage, boat_broke``.

Pass criterion: the full table of safe heights (one landed drop per height, 56 drops for 5-60).
Consumers treat every height outside the table as unsafe, so the value keeps the tested range
with the failing heights, in the shape the safety gate reads (``rsg.gates.predicates.
boat_drop_height_untested``): ``{"failing": [...], "tested": [lo, hi]}``.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from .. import commands as C
from ..driver import DriverCapability
from ..errors import ReplyParseError
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from . import _common as K
from .base import FactScenario, ScenarioContext

NO_DAMAGE_HP = 0.05

BOAT = "minecraft:boat"


def failing_heights(value: Any) -> list[int] | None:
    """The failing heights of a recorded value (a plain list or ``{"failing": [...]}``)."""
    if isinstance(value, Mapping):
        value = value.get("failing")
    if isinstance(value, (list, tuple)) and all(isinstance(h, (int, float)) and not isinstance(h, bool) for h in value):
        return sorted(int(h) for h in value)
    return None


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V14"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 56
    default_params: ClassVar[Mapping[str, Any]] = {
        "height_min": 5, "height_max": 60, "step": 1, "repeats": 1, "repeats_near_exceptions": 2,
        "landing_y": 100, "extra_hp": 80, "land_timeout_ticks": 400, "origin": [28_000, 100, 28_000],
    }
    procedure_summary = "the bot boards a floating boat at each height above a stone pad; gravity is restored and the landing damage read"

    async def _riding_boat(self, ctx: ScenarioContext) -> bool:
        reply = await ctx.lab.text(C.data_get_entity(ctx.lab.player, "RootVehicle.Entity.id"))
        try:
            return C.parse_entity_string(reply) == BOAT
        except ReplyParseError:
            return False

    def _repeats(self, ctx: ScenarioContext, h: int) -> int:
        base = int(ctx.p("repeats"))
        near: set[int] = set()
        if ctx.facts is not None and "boat.fall_immunity_exceptions" in ctx.facts:
            for e in failing_heights(ctx.facts.get("boat.fall_immunity_exceptions").value) or []:
                near.update({e - 1, e, e + 1})
        return max(base, int(ctx.p("repeats_near_exceptions"))) if h in near else base

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        ox, _, oz = (int(v) for v in ctx.p("origin"))
        ly = int(ctx.p("landing_y"))
        await K.damage_lab(ctx, origin=(ox, ly, oz), extra_hp=ctx.p("extra_hp"), radius=4)
        boat = C.selector("@e", type="boat", tag=C.HARNESS_TAG, limit=1)
        for h in range(int(ctx.p("height_min")), int(ctx.p("height_max")) + 1, int(ctx.p("step"))):
            for rep in range(self._repeats(ctx, h)):
                by = ly + h
                await lab.setblock(ox + 1, by - 1, oz, "stone")
                await lab.summon("boat", ox + 0.5, by, oz + 0.5, {"NoGravity": True})
                await lab.teleport(ox + 1.5, by, oz + 0.5, 90.0, 30.0)
                await lab.heal()
                await K.look_at(ctx, (ox + 0.5, by + 0.3, oz + 0.5))
                await lab.use(1)
                await lab.wait_ticks(4)
                if not await self._riding_boat(ctx):
                    ctx.sample({"height": h, "repeat": rep}, {"reason": "rider not seated"}, "invalid")
                    await lab.kill(boat)
                    await lab.setblock(ox + 1, by - 1, oz, "air")
                    continue
                await lab.setblock(ox + 1, by - 1, oz, "air")
                watch = await K.DeathWatch.start(lab)
                before = await lab.health()
                await lab.cmd(C.data_merge_entity(boat, {"NoGravity": False}))

                async def landed() -> bool:
                    if await lab.count(C.selector("@e", type="boat", tag=C.HARNESS_TAG)) == 0:
                        return True
                    return (await lab.position())[1] <= ly + 1.0

                waited = await lab.wait_until(landed, timeout_ticks=int(ctx.p("land_timeout_ticks")), poll_ticks=2)
                await lab.wait_ticks(4)
                after = await lab.health()
                died = await watch.died()
                broke = await lab.count(C.selector("@e", type="boat", tag=C.HARNESS_TAG)) == 0
                if waited is None and not died:
                    ctx.sample({"height": h, "repeat": rep}, {"reason": "boat did not land in time"}, "error")
                else:
                    # a death is the worst landing: unsafe, whatever the health reading after the respawn
                    ctx.sample({"height": h, "repeat": rep}, {"damage": None if died else round(before - after, 3), "died": died, "boat_broke": broke, "fall_distance": h})
                await lab.kill(boat)
                await lab.kill(C.selector("@e", type="item", distance="..8"))

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "boat.fall_immunity_exceptions"
        unsafe_flags: dict[int, list[bool]] = {}
        for s in K.ok(runs):
            h, d = s.params.get("height"), s.measured.get("damage")
            if not isinstance(h, (int, float)):
                continue
            if s.measured.get("died") is True:
                unsafe_flags.setdefault(int(h), []).append(True)
            elif isinstance(d, (int, float)) and not isinstance(d, bool):
                unsafe_flags.setdefault(int(h), []).append(float(d) > NO_DAMAGE_HP)
        lo = min((int(r.params.get("height_min", self.default_params["height_min"])) for r in runs), default=int(self.default_params["height_min"]))
        hi = max((int(r.params.get("height_max", self.default_params["height_max"])) for r in runs), default=int(self.default_params["height_max"]))
        missing = [h for h in range(lo, hi + 1) if h not in unsafe_flags]
        unsafe = sorted(h for h, v in unsafe_flags.items() if any(v))
        inconsistent = sorted(h for h, v in unsafe_flags.items() if any(v) and not all(v))
        repeated = sorted(h for h, v in unsafe_flags.items() if len(v) > 1)
        details = {"tested": [lo, hi], "missing": missing, "unsafe": unsafe, "inconsistent": inconsistent, "repeated_heights": repeated, "unsafe_flags": {str(h): v for h, v in sorted(unsafe_flags.items())}}
        n = sum(len(v) for v in unsafe_flags.values())
        value = {"failing": unsafe, "tested": [lo, hi]}
        if missing or n < (self.sample_target or 0):
            v = self.inconclusive(fid, f"heights without a landed drop: {missing}" if missing else f"{n} drops < {self.sample_target}", n=n)
            passed: bool | None = None if not unsafe_flags else False
        elif inconsistent:
            v = self.decide(fid, FactDecision.CONFLICTING, f"repeat drops disagree at heights {inconsistent}", value=value, n=n)
            passed = False
        else:
            rec = failing_heights(facts.get(fid).value)
            v = self.decide(fid, FactDecision.VALIDATED, f"damage at heights {unsafe} among {lo}-{hi} (only this range is trusted)", value=value, n=n, agrees=rec is not None and rec == unsafe)
            passed = True
        return self.verdict(runs, [v], passed=passed, details=details)
