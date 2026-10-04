"""V08 daytime bed click and the dusk ticks (``bed.daytime_click_sets_spawn``,
``daycycle.sleep_window_start_tick``, ``daycycle.first_outdoor_spawn_tick``).

Procedure (RCON + bot), once per world (run it in 5 worlds; with world rotation the harness
rotates between runs):

1. ``daytime_click`` -- at day time ``click_day_time`` the bot clicks a bed; the spawn point
   before and after is read from the player's data (``SpawnX/Y/Z``).
2. ``respawn`` -- the subject is killed (immediate respawn on) and its respawn position is
   compared with the bed.
3. ``sleep_window`` -- a binary search over ``[sleep_probe_from, sleep_probe_to]`` for the first
   day time at which clicking the bed puts the subject to sleep (``SleepTimer`` > 0); daylight
   wakes it again between probes.
4. ``first_outdoor_spawn`` -- from ``observe_from`` with mob spawning on, the first hostile that
   appears in the open volume around the subject (above its feet, tagged-new mobs only).

Sample keys follow the rsg-practice ``bed_spawn_dusk`` experiment (``part`` in params).

Pass criterion: respawn at the bed after a daytime click, and the ticks recorded over 5 worlds.

The first outdoor spawn is a safety deadline, and a first spawn seen at tick ``t`` only proves
that the threshold is at or before ``t`` -- never that it is later than an earlier candidate.
So only watches that started at or before the earliest candidate count, and:

* earliest observation before every candidate -> validated at that observation;
* earliest observation within ``SPAWN_SNAP_TICKS`` after the earliest candidate -> validated at
  the earliest candidate (the conservative value; a later candidate is never chosen);
* otherwise inconclusive (the threshold is not identified; the conservative value stays).
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe
from . import _common as K
from .base import FactScenario, ScenarioContext

HOSTILES = ("zombie", "skeleton", "creeper", "spider", "enderman", "witch", "husk", "stray", "drowned", "slime")
"""Overworld monsters that can be the first natural spawn of the night."""

SPAWN_SNAP_TICKS = 200
"""A first spawn within this many ticks after a candidate tick supports that candidate."""

AT_BED_BLOCKS = 3.0


def first_spawn_tick(s: Any) -> int | None:
    fo = s.measured.get("first_outdoor")
    if isinstance(fo, dict) and isinstance(fo.get("day_time"), (int, float)):
        return int(fo["day_time"])
    v = s.measured.get("first_outdoor_day_time")
    return int(v) if isinstance(v, (int, float)) else None


def watch_start(s: Any) -> int | None:
    """Day time the first-spawn watch started (``params.from``; the mod's ``observe_from``)."""
    for k in ("from", "observe_from"):
        v = s.params.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
    return None


def sleep_tick(s: Any) -> int | None:
    for k in ("first_sleep_tick", "first_night_tick"):
        v = s.measured.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
    return None


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V08"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 5
    default_runs: ClassVar[int] = 5
    default_params: ClassVar[Mapping[str, Any]] = {
        "click_day_time": 6000, "sleep_probe_from": 12000, "sleep_probe_to": 13000,
        "observe_from": 12000, "observe_until": 14500, "respawn_wait_ticks": 60, "watch_radius": 96,
        "origin": [0, 0, 0],
    }
    procedure_summary = "daytime bed click, death and respawn, a binary search for the first sleepable tick, then the first outdoor monster spawn"

    async def _sleeping(self, ctx: ScenarioContext) -> bool:
        reply = await ctx.lab.text(C.data_get_entity(ctx.lab.player, "SleepTimer"))
        if "Found no elements matching" in reply:
            return False
        return C.parse_entity_number(reply) > 0

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        await lab.set_difficulty("easy")
        for rule, v in (("doDaylightCycle", False), ("doMobSpawning", False), ("doImmediateRespawn", True), ("doWeatherCycle", False)):
            await lab.set_gamerule(rule, v)
        await lab.cmd(C.weather_clear())
        await lab.prepare_subject()
        ox, _, oz = (int(v) for v in ctx.p("origin"))
        await lab.cmd(C.spreadplayers(ox, oz, lab.player))
        px, py, pz = await lab.position()
        x, y, z = int(px // 1), int(py // 1), int(pz // 1)
        await lab.fill(x - 3, y, z - 3, x + 3, y + 3, z + 3, "air")
        await lab.fill(x - 3, y - 1, z - 3, x + 3, y - 1, z + 3, "stone")
        foot, head = (x + 1, y, z), (x + 2, y, z)
        await lab.setblock(*foot, "red_bed[facing=east,part=foot]")
        await lab.setblock(*head, "red_bed[facing=east,part=head]")
        # 1. daytime click
        await lab.set_time(int(ctx.p("click_day_time")))
        await lab.teleport(x + 0.5, y, z + 0.5)
        before = await lab.spawn_point()
        await K.look_at(ctx, (foot[0] + 0.5, foot[1] + 0.3, foot[2] + 0.5))
        await lab.use(1)
        await lab.wait_ticks(5)
        after = await lab.spawn_point()
        at_bed = after is not None and K.distance3(after, head) <= 1.01
        ctx.sample({"part": "daytime_click", "day_time": int(ctx.p("click_day_time"))}, {"spawn_before": before, "spawn_after": after, "spawn_changed": after is not None and after != before, "spawn_at_bed": at_bed})
        # 2. death and respawn
        await lab.kill_subject()
        await lab.wait_ticks(int(ctx.p("respawn_wait_ticks")))
        probe = await lab.probe()
        if probe.pos is None:
            ctx.sample({"part": "respawn"}, {"reason": "the subject did not respawn"}, "invalid")
        else:
            dist = K.distance3(probe.pos, (head[0] + 0.5, head[1], head[2] + 0.5))
            ctx.sample({"part": "respawn"}, {"respawn_pos": list(probe.pos), "distance_to_bed": round(dist, 2), "respawned_at_bed": dist <= AT_BED_BLOCKS})
        # 3. first sleepable tick (binary search; monotone over the evening)
        lo, hi = int(ctx.p("sleep_probe_from")), int(ctx.p("sleep_probe_to"))
        probes: list[dict[str, Any]] = []

        async def can_sleep(t: int) -> bool:
            await lab.set_time(t)
            await lab.teleport(x + 0.5, y, z + 0.5)
            await K.look_at(ctx, (foot[0] + 0.5, foot[1] + 0.3, foot[2] + 0.5))
            await lab.use(1)
            await lab.wait_ticks(3)
            asleep = await self._sleeping(ctx)
            probes.append({"day_time": t, "slept": asleep})
            await lab.set_time(int(ctx.p("click_day_time")))  # daylight wakes the sleeper
            await lab.wait_ticks(3)
            return asleep

        first: int | None = None
        if await can_sleep(hi):
            if await can_sleep(lo):
                first = None  # already sleepable at the start of the window: widen it
            else:
                while hi - lo > 1:
                    mid = (lo + hi) // 2
                    if await can_sleep(mid):
                        hi = mid
                    else:
                        lo = mid
                first = hi
        ctx.sample({"part": "sleep_window", "from": int(ctx.p("sleep_probe_from")), "to": int(ctx.p("sleep_probe_to"))}, {"first_sleep_tick": first, "probes": probes}, "ok" if first is not None else "invalid")
        # 4. first outdoor monster spawn
        r = int(ctx.p("watch_radius"))
        for mob in HOSTILES:
            await lab.cmd(f"tag {C.selector('@e', type=mob)} add rsgv_old", check=False)
        await lab.set_gamerule("doMobSpawning", True)
        await lab.set_time(int(ctx.p("observe_from")))
        await lab.set_gamerule("doDaylightCycle", True)
        found: dict[str, Any] | None = None
        while found is None:
            t = await lab.daytime()
            for mob in HOSTILES:
                sel = C.selector("@e", type=mob, tag="!rsgv_old", x=x - r, y=y - 2, z=z - r, dx=2 * r, dy=80, dz=2 * r)
                if await lab.count(sel) > 0:
                    found = {"day_time": t % 24000, "type": f"minecraft:{mob}"}
                    break
            if found is None:
                if t % 24000 >= int(ctx.p("observe_until")):
                    break
                await lab.wait_ticks(2)
        await lab.set_gamerule("doDaylightCycle", False)
        await lab.set_gamerule("doMobSpawning", False)
        ctx.sample({"part": "first_outdoor_spawn", "from": int(ctx.p("observe_from"))}, {"first_outdoor": found}, "ok" if found else "invalid")

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        verdicts = []
        clicks = K.ok(runs, part="daytime_click")
        resp = K.ok(runs, part="respawn")
        worlds_click = K.world_keys([r for r in runs if r.ok_samples(part="daytime_click")])
        fid = "bed.daytime_click_sets_spawn"
        flags = K.bool_values(clicks, "spawn_at_bed") + K.bool_values(resp, "respawned_at_bed")
        if len(worlds_click) < need or not resp:
            verdicts.append(self.inconclusive(fid, f"{len(worlds_click)} worlds with a daytime click (need {need}) and {len(resp)} respawns", n=len(worlds_click)))
        elif all(flags):
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"spawn set by a daytime click and respawn at the bed in {len(worlds_click)} worlds", value=True, n=len(worlds_click), agrees=True))
        else:
            verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"daytime click / respawn at bed failed in {flags.count(False)} of {len(flags)} checks", value=False, n=len(worlds_click), agrees=False))
        sleeps = [t for t in (sleep_tick(s) for s in K.ok(runs, part="sleep_window")) if t is not None]
        fid = "daycycle.sleep_window_start_tick"
        if len(sleeps) < need:
            verdicts.append(self.inconclusive(fid, f"{len(sleeps)} worlds with a first sleepable tick < {need}", n=len(sleeps)))
        elif max(sleeps) - min(sleeps) <= 1:
            v = min(sleeps)
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"first sleepable day time {v} in {len(sleeps)} worlds", value=v, n=len(sleeps), agrees=v == facts.get(fid).value))
        else:
            verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"first sleepable tick varied {sorted(sleeps)}", value=min(sleeps), n=len(sleeps)))
        fid = "daycycle.first_outdoor_spawn_tick"
        cands = sorted(int(c) for c in K.candidates(facts, fid))
        first_cand = cands[0]
        watched = K.ok(runs, part="first_outdoor_spawn")
        usable = [s for s in watched if watch_start(s) is not None and int(watch_start(s) or 0) <= first_cand]
        late_watches = len(watched) - len(usable)
        spawns = [t for t in (first_spawn_tick(s) for s in usable) if t is not None]
        if len(spawns) < need:
            extra = f" ({late_watches} watches started after {first_cand} and cannot see it)" if late_watches else ""
            verdicts.append(self.inconclusive(fid, f"{len(spawns)} worlds with a usable first outdoor spawn < {need}{extra}", n=len(spawns)))
        else:
            earliest = min(spawns)
            if earliest < first_cand:
                verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"first outdoor spawn at {earliest}, earlier than every candidate {cands}", value=earliest, n=len(spawns), agrees=False))
            elif earliest <= first_cand + SPAWN_SNAP_TICKS:
                verdicts.append(self.decide(
                    fid, FactDecision.VALIDATED,
                    f"earliest first spawn {earliest} over {len(spawns)} worlds is consistent with the earliest candidate {first_cand}; a later candidate is never inferred",
                    value=first_cand, n=len(spawns), agrees=first_cand == facts.get(fid).value,
                ))
            else:
                verdicts.append(self.inconclusive(fid, f"earliest first spawn {earliest} is more than {SPAWN_SNAP_TICKS} ticks after {first_cand}: the threshold is not identified", n=len(spawns)))
        details = {"worlds": len(worlds_click), "sleep_ticks": sleeps, "first_spawn_ticks": describe(spawns)}
        passed = None if not runs else all(v.decision is FactDecision.VALIDATED for v in verdicts)
        return self.verdict(runs, verdicts, passed=passed, details=details)
