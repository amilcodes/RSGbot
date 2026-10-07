"""Motor restart smoke: one measured live check per motor complaint, on audited test sites.

The user, watching two live games on 2026-10-07 16:48: it crouches for no reason, the look-around
takes ~10 s to spin, it walks at a tree whose leaves sit at head height and loops, it cannot get
off a snowy peak, and the lava detector fires on snow. Each check here runs ONE of those on the
real client (background mode: practice-mod input and frames, TRAINING with tick-freeze think
pauses, video on) and measures it from ground truth, so a fix is judged by numbers, not by eye:

* ``scan``    at ``s1_clean[v]``: three 4-view and three 8-view instant sweeps
  (:func:`rsg.motor.sweep.quick_sweep`): wall time (turn + read), the turn time the player sees,
  IGT ticks spent (oracle), frozen or not, and how far each view's F3 facing is from the
  commanded one.
* ``leaves``  at ``s1_clean[4]`` (wooded hills, nearest trunks fully ringed by leaves at head
  height): ``overworld.gather`` one log through the executive (supervisor monitor on): logs
  gained (oracle), wall / IGT, loop events, every crosshair scan's wall / IGT.
* ``descent`` at ``s1_stress[0]`` (the old v1 snowy peak, y 120): ``overworld.walk_to`` a dry
  standing spot below it (planned offline from the saved region files) with the danger sentinel
  ON: refusals (``motor.drop_ahead`` ...), sentinel firings / freezes, falls and damage (oracle).
* ``walk``    at ``s1_clean[v]``: ``overworld.walk_to`` 30 blocks along a line planned offline as
  level ground: sneak toggles and sneak ticks from the motor's gait report, from the body's key
  stream and from the oracle's ``sneaking`` flag, with the gait's sneak reasons.
* ``snow``    at ``s1_stress[0]``: 8-view sweeps at four pitches reading the HAZARDS channel on
  snow, counting lava reported (offline truth: the lava blocks within 24 of the peak).

Every check runs as a normal segment attempt (``rsg.live.director``: setup at the anchor with the
golden-snapshot restore, operator pause respected, oracle samples, video, a results.json row
under ``smoke.motor_<check>``); only the stack's decision loop is replaced by the check. The
summary goes to ``<attempt>/smoke.json`` and one line to ``<live>/night/restart_smoke.jsonl``.

    python -m rsg.live.motor_smoke run scan|leaves|descent|walk|snow --instance N [--variant K]
                                       [--anchor-set S] [--operator-log FILE] [--no-video]
    python -m rsg.live.motor_smoke plan walk|descent --instance N [--variant K]   (offline only)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Sequence

from rsg.core.knowledge import PhaseId

from .director import DirectorOptions, SegmentDirector
from .spec import ExitGate, GatePredicate, ScenarioSetup, SegmentSpec

Pos = tuple[int, int, int]

NEVER = ExitGate(all_of=(GatePredicate(kind="near", pos=(29_000_000.0, 0.0, 29_000_000.0), radius=1.0),))
"""A gate no sample passes: the check, not the gate, ends the attempt."""

SWEEP_VIEWS = (4, 8)
SWEEP_REPS = 3
SNOW_PITCHES = (5.0, 25.0, 45.0, 70.0)
WALK_BLOCKS = 30
POLL_S = 0.1


@dataclass(frozen=True)
class SmokeCheck:
    id: str
    title: str
    anchor_set: str
    variant: int
    igt_budget_s: float
    wall_budget_s: float
    sentinel: bool = False


CHECKS: dict[str, SmokeCheck] = {
    c.id: c
    for c in (
        SmokeCheck("scan", "instant 4- and 8-view sweeps: wall time, IGT, facing accuracy", "s1_clean", 0, 120.0, 300.0),
        SmokeCheck("leaves", "one log where the nearest trunks are ringed by head-height leaves", "s1_clean", 4, 240.0, 600.0),
        SmokeCheck("descent", "walk off the snowy peak to dry ground below (sentinel on)", "s1_stress", 0, 300.0, 720.0, sentinel=True),
        SmokeCheck("walk", "30 blocks over level ground: sneak toggles and ticks", "s1_clean", 0, 120.0, 360.0),
        SmokeCheck("snow", "lava readings on snow (HAZARDS at four pitches)", "s1_stress", 0, 90.0, 300.0),
    )
}


def check_spec(check: SmokeCheck, *, variant: int | None = None, anchor_set: str | None = None) -> SegmentSpec:
    return SegmentSpec(
        id=f"smoke.motor_{check.id}",
        title=f"Motor smoke: {check.title}",
        setup=ScenarioSetup(
            scenario="spawn.structureless",
            variant=check.variant if variant is None else variant,
            post_commands=("/time set 1000", "/weather clear"),
            settle_s=4.0,
            anchor_set=anchor_set or check.anchor_set,
        ),
        start_phase=PhaseId.OVERWORLD_KIT,
        exit_gate=NEVER,
        igt_budget_s=check.igt_budget_s,
        wall_budget_s=check.wall_budget_s,
        notes="rsg.live.motor_smoke: the check replaces the decision loop; the gate never passes",
    )


# --- offline plans (saved region files only) ---------------------------------------------------------------------


def _reader(game_dir: Path) -> Any:
    from .world_files import WorldReader

    return WorldReader(Path(game_dir))


def blocks_box(reader: Any, lo: Pos, hi: Pos) -> dict[Pos, str]:
    out: dict[Pos, str] = {}
    for x in range(lo[0], hi[0] + 1):
        for z in range(lo[2], hi[2] + 1):
            for y in range(lo[1], hi[1] + 1):
                b = reader.block(x, y, z)
                if b is not None:
                    out[(x, y, z)] = b[0]
    return out


def plan_level_walk(blocks: Mapping[Pos, str], start: Pos, *, blocks_n: int = WALK_BLOCKS, step_deg: float = 7.5) -> dict[str, Any] | None:
    """The straight ``blocks_n``-block walk from ``start`` (feet block) over level ground: no step up or
    down on the line (:func:`rsg.live.bench.walk_line`), and no drop deeper than one block, fluid or
    hurting block within two columns of it. Headings every ``step_deg``; the one with the fewest
    plants on the line wins. None when no heading is level."""
    from .bench import FLUID_IDS, HURTS_IDS, standing_y, walk_line

    best: tuple[int, dict[str, Any]] | None = None
    sx, sy, sz = start
    for k in range(int(round(360.0 / step_deg))):
        yaw = k * step_deg
        tx = round(sx - math.sin(math.radians(yaw)) * blocks_n)
        tz = round(sz + math.cos(math.radians(yaw)) * blocks_n)
        line = walk_line(blocks, start, (tx, tz))
        if line is None or line["step_ups"] or line["step_downs"]:
            continue
        ok = True
        n = int(math.ceil(blocks_n / 0.5))
        for i in range(n + 1):
            f = i / n
            cx, cz = math.floor(sx + 0.5 + (tx - sx) * f), math.floor(sz + 0.5 + (tz - sz) * f)
            for dx in range(-2, 3):
                for dz in range(-2, 3):
                    y = standing_y(blocks, cx + dx, cz + dz, sy + 2, sy - 6)
                    if y is None or y < sy - 1:
                        ok = False
                    for dy in (-2, -1, 0):
                        b = blocks.get((cx + dx, sy + dy, cz + dz))
                        if b in FLUID_IDS or b in HURTS_IDS:
                            ok = False
                if not ok:
                    break
            if not ok:
                break
        if not ok:
            continue
        line = {**line, "yaw": yaw}
        if best is None or line["plants"] < best[0]:
            best = (line["plants"], line)
    return None if best is None else best[1]


SURFACE_SKIP = ("minecraft:snow", "minecraft:grass", "minecraft:tall_grass", "minecraft:fern", "minecraft:large_fern", "minecraft:dead_bush")


def line_profile(reader: Any, start: Pos, target_xz: tuple[int, int], *, top: int) -> list[tuple[int, int, int, str]] | None:
    """Standing columns along the straight line from ``start`` to ``target_xz``: ``(x, feet y, z, ground id)``
    per crossed column (None when a chunk is not saved)."""
    sx, _, sz = start
    tx, tz = target_xz
    d = math.hypot(tx - sx, tz - sz)
    n = max(1, int(math.ceil(d / 0.5)))
    cols: list[tuple[int, int, int, str]] = []
    for i in range(1, n + 1):
        f = i / n
        c = (math.floor(sx + 0.5 + (tx - sx) * f), math.floor(sz + 0.5 + (tz - sz) * f))
        if cols and (cols[-1][0], cols[-1][2]) == c:
            continue
        y = reader.surface_y(c[0], c[1], top=top, skip=SURFACE_SKIP)
        if y is None:
            return None
        b = reader.block(c[0], y, c[1])
        cols.append((c[0], y + 1, c[1], b[0] if b else "?"))
    return cols


def plan_descent(reader: Any, start: Pos, *, rmin: int = 26, rmax: int = 56, max_y: int = 86, max_drop: int = 3) -> dict[str, Any] | None:
    """A dry standing spot ``rmin``-``rmax`` blocks from ``start`` at or below ``max_y`` (the ground under a
    peak) reachable on the straight line by steps of at most one block up and ``max_drop`` down per
    column (1.16 fall damage is distance - 3: every step is free), no fluid on the line or within 3 of
    the target. Nearest first; None when no such line exists."""
    from .bench import FLUID_IDS, spot_problem

    sx, sy, sz = start
    top = min(255, sy + 10)
    cands: list[tuple[float, Pos]] = []
    for dx in range(-rmax, rmax + 1, 2):
        for dz in range(-rmax, rmax + 1, 2):
            d = math.hypot(dx, dz)
            if not rmin <= d <= rmax:
                continue
            x, z = sx + dx, sz + dz
            y = reader.surface_y(x, z, top=top, skip=SURFACE_SKIP)
            if y is None or y + 1 > max_y:
                continue
            cands.append((d, (x, y + 1, z)))
    cands.sort()
    for d, (x, y, z) in cands:
        prof = line_profile(reader, start, (x, z), top=top)
        if not prof:
            continue
        prev, ok, worst = sy, True, 0
        for cx, cy, cz, gid in prof:
            if gid in FLUID_IDS or cy - prev > 1 or prev - cy > max_drop:
                ok = False
                break
            worst = max(worst, prev - cy)
            prev = cy
        if not ok:
            continue
        local = blocks_box(reader, (x - 3, y - 3, z - 3), (x + 3, y + 3, z + 3))
        if spot_problem(local, x, y, z, fluid_r=3) is not None:
            continue
        return {"target": (x, y, z), "distance": round(d, 1), "drop": sy - y, "max_step_down": worst, "columns": len(prof)}
    return None


def lava_truth(reader: Any, center: Pos, radius: int = 24) -> list[Pos]:
    x, y, z = center
    return [p for p, _ in reader.find((x - radius, y - 40, z - radius), (x + radius, y + 8, z + radius), {"minecraft:lava"})]


# --- live measurement helpers ------------------------------------------------------------------------------------


@dataclass
class SneakMeter:
    """Counts crouches at the body: every key state the motor sends (set_keys / move), plus the
    oracle's ``sneaking`` flag polled at ~10 Hz (ground truth: a toggle the body never sent would
    show here)."""

    body_toggles: int = 0
    body_sneak_ticks: int = 0
    body_move_ticks: int = 0
    oracle_samples: int = 0
    oracle_sneak_samples: int = 0
    oracle_toggles: int = 0
    _held: bool = False
    _oracle_prev: bool | None = None
    _orig: dict[str, Any] = field(default_factory=dict)

    def note_keys(self, keys: Any, ticks: int = 0) -> None:
        s = bool(getattr(keys, "sneak", False))
        if s and not self._held:
            self.body_toggles += 1
        self._held = s
        if ticks:
            self.body_move_ticks += int(ticks)
            if s:
                self.body_sneak_ticks += int(ticks)

    def install(self, body: Any) -> None:
        set_keys, move, release_all = body.set_keys, body.move, body.release_all

        async def _set_keys(keys: Any) -> Any:
            self.note_keys(keys)
            return await set_keys(keys)

        async def _move(keys: Any, ticks: int) -> Any:
            self.note_keys(keys, ticks)
            r = await move(keys, ticks)
            self._held = False  # move releases every key at the end
            return r

        async def _release_all() -> Any:
            self._held = False
            return await release_all()

        self._orig = {"set_keys": set_keys, "move": move, "release_all": release_all}
        body.set_keys, body.move, body.release_all = _set_keys, _move, _release_all

    def uninstall(self, body: Any) -> None:
        for k in self._orig:
            try:
                delattr(body, k)
            except AttributeError:
                pass

    def note_oracle(self, sneaking: Any) -> None:
        if sneaking is None:
            return
        s = bool(sneaking)
        self.oracle_samples += 1
        self.oracle_sneak_samples += s
        if s and self._oracle_prev is False:
            self.oracle_toggles += 1
        self._oracle_prev = s

    def as_dict(self) -> dict[str, Any]:
        return {
            "body_toggles": self.body_toggles,
            "body_sneak_ticks": self.body_sneak_ticks,
            "body_move_ticks": self.body_move_ticks,
            "oracle_toggles": self.oracle_toggles,
            "oracle_sneak_share": round(self.oracle_sneak_samples / self.oracle_samples, 3) if self.oracle_samples else None,
            "oracle_samples": self.oracle_samples,
        }


@dataclass
class FallMeter:
    """Falls from the oracle poll: the drop between the last on-ground y and the next on-ground y."""

    ground_y: float | None = None
    falls: list[float] = field(default_factory=list)
    min_health: float | None = None
    start_health: float | None = None
    y0: float | None = None
    y_last: float | None = None
    in_fluid: Counter = field(default_factory=Counter)

    def note(self, p: Mapping[str, Any]) -> None:
        pos = p.get("pos")
        hp = p.get("health")
        if isinstance(hp, (int, float)):
            self.start_health = hp if self.start_health is None else self.start_health
            self.min_health = hp if self.min_health is None else min(self.min_health, hp)
        if not pos:
            return
        y = float(pos[1])
        self.y0 = y if self.y0 is None else self.y0
        self.y_last = y
        for k in ("in_water", "in_lava", "touching_water", "touching_lava"):
            if p.get(k):
                self.in_fluid[k] += 1
        if p.get("on_ground"):
            if self.ground_y is not None and self.ground_y - y > 1.25:
                self.falls.append(round(self.ground_y - y, 2))
            self.ground_y = y

    def as_dict(self) -> dict[str, Any]:
        return {
            "falls_over_1": self.falls,
            "max_fall": max(self.falls) if self.falls else 0.0,
            "falls_over_3": sum(1 for f in self.falls if f > 3.0),
            "start_health": self.start_health,
            "min_health": self.min_health,
            "y_start": self.y0,
            "y_end": self.y_last,
            "fluid_samples": dict(self.in_fluid),
        }


def _instrument(prefix: str, attr: str, wrap: Callable[[Any], Any]) -> list[tuple[Any, str, Any]]:
    """Replace ``attr`` in every loaded module under ``prefix`` that has it; returns the undo list."""
    undo: list[tuple[Any, str, Any]] = []
    for name, mod in list(sys.modules.items()):
        if mod is None or not name.startswith(prefix):
            continue
        fn = getattr(mod, attr, None)
        if fn is None or getattr(fn, "__smoke_wrapped__", False):
            continue
        w = wrap(fn)
        w.__smoke_wrapped__ = True  # type: ignore[attr-defined]
        setattr(mod, attr, w)
        undo.append((mod, attr, fn))
    return undo


# --- the director --------------------------------------------------------------------------------------------------


class SmokeDirector(SegmentDirector):
    """A segment attempt whose decision loop is one motor check (see the module docstring)."""

    def __init__(self, spec: SegmentSpec, settings: Any, ruleset: Any, *, check: SmokeCheck, plan: Mapping[str, Any] | None = None, **kw: Any) -> None:
        super().__init__(spec, settings, ruleset, **kw)
        self.check = check
        self.plan = dict(plan or {})
        self.result: dict[str, Any] | None = None
        self.kinds: Counter = Counter()
        self.sentinel: list[dict[str, Any]] = []
        self.gaits: list[dict[str, Any]] = []
        self.skills: list[dict[str, Any]] = []
        self.loops: list[dict[str, Any]] = []
        self.scans: list[dict[str, Any]] = []
        self.sweeps: list[dict[str, Any]] = []
        self.sneak = SneakMeter()
        self.fall = FallMeter()
        self.anchor_pos: tuple[float, float, float] | None = None

    # -- hooks into the attempt ---------------------------------------------------------------------------------
    def after_setup(self, spec: SegmentSpec, setup: Mapping[str, Any]) -> SegmentSpec:
        anc = setup.get("anchor") or {}
        pos = anc.get("pos")
        if isinstance(pos, (list, tuple)) and len(pos) == 3:
            self.anchor_pos = (float(pos[0]), float(pos[1]), float(pos[2]))
        return spec

    def _start_video(self, agent: Any) -> None:
        super()._start_video(agent)

        async def run(max_steps: int | None = None, monitor: bool = True) -> Any:  # noqa: ARG001
            return await self._probe(agent)

        agent.stack.run = run  # the decision loop is the check

    async def _watch(self, agent: Any, stack_task: "asyncio.Task[Any]") -> tuple[str, str]:
        out, cause = await super()._watch(agent, stack_task)
        if self.result is not None and out == "failed" and cause.startswith("the stack ended"):
            return ("passed" if self.result.get("ok") else "failed"), f"smoke {self.check.id}: {self.result.get('verdict', '')}"[:400]
        return out, cause

    async def run(self) -> dict[str, Any]:
        attempt = await super().run()
        res = {
            "check": self.check.id,
            "attempt_id": self.attempt_id,
            "instance": self.options.instance,
            "anchor": f"{self.spec.setup.anchor_set}[{self.spec.setup.variant}]",
            "outcome": attempt.get("outcome"),
            "cause": attempt.get("failure_cause") or attempt.get("cause"),
            "evidence_dir": str(self.ev.dir),
            "video": (attempt.get("video") or {}).get("path") if isinstance(attempt.get("video"), Mapping) else None,
            "t": time.strftime("%Y-%m-%dT%H:%M:%S"),
            **(self.result or {"ok": False, "verdict": "the check did not run"}),
        }
        self.ev.write_json("smoke.json", res)
        try:
            from .paths import live_paths

            out = live_paths(self.settings).root / "night" / "restart_smoke.jsonl"
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(res, default=str) + "\n")
        except Exception:  # noqa: BLE001 - the attempt folder still holds it
            pass
        attempt["smoke"] = res
        return attempt

    # -- plumbing ---------------------------------------------------------------------------------------------------
    def _on_bus(self, ev: Any) -> None:
        kind = getattr(ev, "kind", type(ev).__name__)
        self.kinds[kind] += 1
        try:
            if kind == "supervisor.sentinel_fired":
                self.sentinel.append({k: v for k, v in ev.model_dump(mode="json").items() if k not in ("stamp", "seq", "run_id")})
            elif kind == "gait_report":
                self.gaits.append({"ok": ev.ok, "reason": ev.reason, "start": ev.start, "end": ev.end, "metrics": dict(ev.metrics)})
            elif kind == "skill_finished":
                self.skills.append({"skill": ev.skill, "status": str(ev.status), "reason": ev.reason, "ticks": ev.ticks_used})
            elif kind == "loop_detected":
                self.loops.append({k: v for k, v in ev.model_dump(mode="json").items() if k not in ("stamp", "seq", "run_id")})
        except Exception:  # noqa: BLE001 - counting must never break the run
            pass

    async def _ticks(self) -> int | None:
        try:
            w = await self.arena.client.state_world()
            v = w.get("igt_ticks")
            return None if v is None else int(v)
        except Exception:  # noqa: BLE001
            return None

    async def _poll(self) -> None:
        while True:
            try:
                p = await self.arena.client.state_player(inventory=False)
                if p:
                    self.sneak.note_oracle(p.get("sneaking"))
                    self.fall.note(p)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(POLL_S)

    async def _logs(self) -> int:
        from .spec import expand_items

        try:
            s = await self.arena.sample(with_scenario=False)
            want = expand_items(("#logs",))
            return sum(n for k, n in s.inventory_counts().items() if k in want)
        except Exception:  # noqa: BLE001
            return -1

    async def _probe(self, agent: Any) -> Any:
        st = agent.stack
        st.pump.install()
        st.pump.start()
        await st.pump.refresh()
        agent.bus.subscribe(self._on_bus)
        self.sneak.install(agent.body)
        undo = self._instrument_scans()
        poller = asyncio.create_task(self._poll(), name="smoke.poll")
        try:
            fn = getattr(self, f"_check_{self.check.id}")
            self.result = await fn(agent)
        except Exception as exc:  # noqa: BLE001 - recorded as the check's result
            import traceback

            self.result = {"ok": False, "verdict": f"check crashed: {type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-2000:]}
        finally:
            poller.cancel()
            try:
                await poller
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self.sneak.uninstall(agent.body)
            for mod, attr, fn0 in undo:
                setattr(mod, attr, fn0)
            await st.pump.stop()
        self.result.update(
            sneak=self.sneak.as_dict(),
            fall=self.fall.as_dict(),
            events={k: v for k, v in self.kinds.items() if k in ("supervisor.sentinel_fired", "supervisor.sentinel_responded", "alarm_raised", "loop_detected", "replan_forced", "gait_report", "pause_started", "skill_finished")},
            sentinel=self.sentinel[:20],
            gaits=self.gaits,
            skills=self.skills[:40],
            loops=self.loops[:10],
            crosshair_scans=self.scans,
        )
        return SimpleNamespace(outcome="smoke_done", detail=self.result.get("verdict", ""))

    def _instrument_scans(self) -> list[tuple[Any, str, Any]]:
        """Time every ``crosshair_scan`` (the skills' 360-degree log search) and every ``quick_sweep``."""
        director = self

        def timed(kind: str, sink: list[dict[str, Any]]) -> Callable[[Any], Any]:
            def wrap(fn: Any) -> Any:
                async def inner(*a: Any, **kw: Any) -> Any:
                    i0 = await director._ticks()
                    t0 = time.perf_counter()
                    try:
                        return await fn(*a, **kw)
                    finally:
                        t1 = time.perf_counter()
                        i1 = await director._ticks()
                        sink.append({"kind": kind, "wall_s": round(t1 - t0, 3), "igt_ticks": None if i0 is None or i1 is None else i1 - i0})

                return inner

            return wrap

        undo = _instrument("rsg.skills.overworld", "crosshair_scan", timed("crosshair_scan", self.scans))
        undo += _instrument("rsg.", "quick_sweep", timed("quick_sweep", self.sweeps)) if self.check.id != "scan" else []
        return undo

    async def _motor(self, agent: Any) -> tuple[Any, Any]:
        """A MotorContext on a SKILL lease (released by the caller)."""
        from rsg.core.bodylock import Priority
        from rsg.core.skill import CancellationToken
        from rsg.core.outcome import Issuer, SkillCall
        from rsg.motor.context import MotorContext

        ex = agent.executive
        call = SkillCall(skill=f"smoke.{self.check.id}", params={}, tick_budget=20 * 600, issued_by=Issuer.TEST, stage_epoch=agent.supervisor.stage_epoch)
        lease = await agent.lock.acquire(f"smoke:{self.check.id}", Priority.SKILL)
        ctx = ex._context(call, lease, CancellationToken())
        return MotorContext(ctx), lease

    async def _execute(self, agent: Any, skill: str, params: Mapping[str, Any], *, ticks: int, retries: int = 0) -> list[dict[str, Any]]:
        """Run ``skill`` through the executive's own path with its frame-rate monitor (alarms, the
        sentinel) on. A freeze the alarm path leaves is resumed and the call re-issued up to ``retries``
        times (what a planner would do), each counted."""
        from rsg.core.bodylock import Priority
        from rsg.core.outcome import Issuer, SkillCall

        ex = agent.executive
        out: list[dict[str, Any]] = []
        ex._stopped = False
        mon = asyncio.create_task(ex._monitor_loop(), name="smoke.monitor")
        try:
            for attempt in range(retries + 1):
                await ex._ensure_running("smoke")
                call = SkillCall(skill=skill, params=dict(params), tick_budget=int(ticks), issued_by=Issuer.TEST, stage_epoch=agent.supervisor.stage_epoch)
                i0 = await self._ticks()
                t0 = time.perf_counter()
                o, _ = await ex._execute(call, Priority.SKILL, ex.views.latest(), None)
                t1 = time.perf_counter()
                i1 = await self._ticks()
                row = {
                    "try": attempt,
                    "skill": skill,
                    "status": str(o.status),
                    "reason": o.reason,
                    "detail": str(getattr(o, "detail", "") or "")[:300],
                    "wall_s": round(t1 - t0, 2),
                    "igt_s": None if i0 is None or i1 is None else round((i1 - i0) / 20.0, 2),
                    "world_paused_after": bool(agent.clock.paused),
                }
                out.append(row)
                if str(o.status).lower().endswith("succeeded"):
                    break
        finally:
            ex._stopped = True
            mon.cancel()
            try:
                await mon
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            try:
                await ex._ensure_running("smoke.end")
            except Exception:  # noqa: BLE001
                pass
        return out

    # -- the checks --------------------------------------------------------------------------------------------------
    async def _sweeps(self, agent: Any, views: Sequence[int], pitches: Sequence[float], reps: int, channels: Sequence[Any]) -> list[dict[str, Any]]:
        from rsg.core.observation import HazardKind
        from rsg.core.units import wrap_degrees
        from rsg.motor.context import F3
        from rsg.motor.sweep import quick_port, quick_sweep, ring

        mc, lease = await self._motor(agent)
        rows: list[dict[str, Any]] = []
        try:
            if quick_port(mc) is None:
                return [{"error": "no quick-view port installed (needs mod input + mod frames)"}]
            for pitch in pitches:
                for n in views:
                    for rep in range(reps):
                        s0 = await mc.snap(F3)
                        if s0.facing is None:
                            rows.append({"views": n, "pitch": pitch, "rep": rep, "error": "no F3 facing"})
                            continue
                        i0 = await self._ticks()
                        t0 = time.perf_counter()
                        sw = await quick_sweep(mc, ring(s0.facing.yaw, pitch, n), channels=tuple(channels), start=s0.facing)
                        t1 = time.perf_counter()
                        i1 = await self._ticks()
                        if sw is None:
                            rows.append({"views": n, "pitch": pitch, "rep": rep, "error": "quick_sweep returned None"})
                            continue
                        errs = []
                        lava: list[dict[str, Any]] = []
                        for v in sw.views:
                            f = v.snap.facing if v.snap is not None else None
                            if f is not None:
                                errs.append(abs(wrap_degrees(f.yaw - v.commanded.yaw)) + abs(f.pitch - v.commanded.pitch))
                            if v.snap is not None and v.snap.hazards is not None:
                                for h in v.snap.hazard_items(HazardKind.LAVA):
                                    lava.append({"view_yaw": round(v.commanded.yaw), "pitch": pitch, "dist": getattr(h, "distance_est", None), "conf": getattr(h, "confidence", None)})
                        rows.append({
                            "views": n,
                            "pitch": pitch,
                            "rep": rep,
                            "wall_s": round(t1 - t0, 3),
                            "turn_s": round(sw.turn_s, 3),
                            "analyse_s": round(sw.analyse_s, 3),
                            "frozen": sw.frozen,
                            "igt_ticks": None if i0 is None or i1 is None else i1 - i0,
                            "facing_err_max_deg": round(max(errs), 2) if errs else None,
                            "f3_read": len(errs),
                            "hazards_read": sum(1 for v in sw.views if v.snap is not None and v.snap.hazards is not None),
                            "lava": lava,
                        })
                        await asyncio.sleep(0.4)
        finally:
            if lease.active:
                lease.release()
        return rows

    async def _check_scan(self, agent: Any) -> dict[str, Any]:
        from rsg.motor.context import F3

        rows = await self._sweeps(agent, SWEEP_VIEWS, (0.0,), SWEEP_REPS, (F3,))
        summ: dict[str, Any] = {}
        ok = True
        for n in SWEEP_VIEWS:
            rs = [r for r in rows if r.get("views") == n and "wall_s" in r]
            if not rs:
                ok = False
                continue
            walls = sorted(r["wall_s"] for r in rs)
            igt = [r["igt_ticks"] for r in rs if r["igt_ticks"] is not None]
            summ[f"{n}v"] = {
                "wall_s_median": walls[len(walls) // 2],
                "wall_s_max": walls[-1],
                "turn_s_median": sorted(r["turn_s"] for r in rs)[len(rs) // 2],
                "igt_ticks_max": max(igt) if igt else None,
                "frozen": all(r["frozen"] for r in rs),
                "facing_err_max_deg": max((r["facing_err_max_deg"] or 0.0) for r in rs),
            }
            ok = ok and walls[-1] < 0.5 and (max(igt) if igt else 99) <= 2
        verdict = "; ".join(f"{k}: wall {v['wall_s_median']}s (max {v['wall_s_max']}), turn {v['turn_s_median']}s, IGT <= {v['igt_ticks_max']} ticks, frozen {v['frozen']}, facing err <= {v['facing_err_max_deg']} deg" for k, v in summ.items())
        return {"ok": ok, "verdict": verdict or "no sweep measured", "sweeps": rows, "summary": summ}

    async def _check_snow(self, agent: Any) -> dict[str, Any]:
        from rsg.core.observation import ObsChannel
        from rsg.motor.context import F3

        rows = await self._sweeps(agent, (8,), SNOW_PITCHES, 1, (F3, ObsChannel.HAZARDS))
        lava = [lv for r in rows for lv in r.get("lava", [])]
        near = [lv for lv in lava if isinstance(lv.get("dist"), (int, float)) and lv["dist"] < 2.0]
        truth = self.plan.get("lava_truth")
        verdict = f"{len(lava)} lava readings in {sum(r.get('hazards_read', 0) for r in rows)} hazard reads ({len(near)} under 2 blocks); lava blocks within 24 (offline): {len(truth) if truth is not None else 'unknown'}"
        ok = not lava if truth == [] else not near
        return {"ok": ok, "verdict": verdict, "sweeps": rows, "lava": lava[:40], "lava_truth": truth}

    async def _check_walk(self, agent: Any) -> dict[str, Any]:
        tgt = self.plan.get("target")
        if not tgt:
            return {"ok": False, "verdict": "no level line planned"}
        calls = await self._execute(agent, "overworld.walk_to", {"x": tgt[0] + 0.5, "z": tgt[2] + 0.5, "tol": 0.6}, ticks=1200)
        g = self.gaits
        toggles = sum(int((w["metrics"] or {}).get("sneak_toggles") or 0) for w in g)
        sticks = sum(int((w["metrics"] or {}).get("sneak_ticks") or 0) for w in g)
        reasons: Counter = Counter()
        for w in g:
            for k, v in ((w["metrics"] or {}).get("counts") or (w["metrics"] or {}).get("reasons") or {}).items():
                if str(k).startswith("sneak"):
                    reasons[k] += int(v)
        reached = bool(calls) and str(calls[-1]["status"]).lower().endswith("succeeded")
        ok = reached and toggles == 0 and self.sneak.body_toggles == 0 and self.sneak.oracle_toggles == 0
        verdict = (f"{'reached' if reached else 'NOT reached'} {self.plan.get('distance')} b level line; gait sneak toggles {toggles}, sneak ticks {sticks}; "
                   f"body toggles {self.sneak.body_toggles} ({self.sneak.body_sneak_ticks} of {self.sneak.body_move_ticks} move ticks); oracle toggles {self.sneak.oracle_toggles}; reasons {dict(reasons)}")
        return {"ok": ok, "verdict": verdict, "calls": calls, "plan": self.plan, "sneak_reasons": dict(reasons)}

    async def _check_descent(self, agent: Any) -> dict[str, Any]:
        tgt = self.plan.get("target")
        if not tgt:
            return {"ok": False, "verdict": "no descent target planned"}
        calls = await self._execute(agent, "overworld.walk_to", {"x": tgt[0] + 0.5, "z": tgt[2] + 0.5, "tol": 1.0}, ticks=2400, retries=2)
        refusals = [c for c in calls if any(w in (c["reason"] or "") for w in ("drop", "lava", "edge", "blocked", "no_progress"))]
        gait_reasons = sorted({w["reason"] for w in self.gaits if not w["ok"]})
        fired = self.sentinel
        harmless = [f for f in fired if "fall" in json.dumps(f).lower()]
        reached = bool(calls) and str(calls[-1]["status"]).lower().endswith("succeeded")
        ok = reached and not refusals and not harmless and (self.fall.min_health or 20) >= (self.fall.start_health or 20) - 4
        verdict = (f"{'reached' if reached else 'NOT reached'} target {tgt} from y {self.fall.y0} (end y {self.fall.y_last}) in {len(calls)} call(s); "
                   f"refusals {[(c['reason']) for c in refusals]}; gait stops {gait_reasons}; sentinel fired {len(fired)} (fall-related {len(harmless)}); "
                   f"falls > 1 b {self.fall.falls}; health {self.fall.start_health} -> min {self.fall.min_health}")
        return {"ok": ok, "verdict": verdict, "calls": calls, "plan": self.plan}

    async def _check_leaves(self, agent: Any) -> dict[str, Any]:
        logs0 = await self._logs()
        calls = await self._execute(agent, "overworld.gather", {"item": "minecraft:oak_log", "count": 1}, ticks=20 * 180, retries=1)
        logs1 = await self._logs()
        got = logs1 - logs0 if logs0 >= 0 and logs1 >= 0 else None
        cs = self.scans
        verdict = (f"logs +{got} in {len(calls)} call(s) ({[(c['status'], c['reason'], c['wall_s'], c['igt_s']) for c in calls]}); loop events {len(self.loops)}; "
                   f"crosshair scans {len(cs)} (wall {[c['wall_s'] for c in cs]}, IGT ticks {[c['igt_ticks'] for c in cs]})")
        return {"ok": bool(got and got > 0) and not self.loops, "verdict": verdict, "calls": calls, "logs_gained": got, "quick_sweeps": self.sweeps}


# --- running one check ---------------------------------------------------------------------------------------------


def make_plan(check: SmokeCheck, spec: SegmentSpec, game_dir: Path) -> dict[str, Any]:
    """Offline plan for the check from the instance's saved region files (no game input)."""
    from .anchors import get_set

    anchor = get_set(spec.setup.anchor_set or check.anchor_set).anchor(spec.setup.variant)
    start = tuple(int(v) for v in anchor.pos)
    from rsg.practice.instances import game_dir_for

    dirs = [Path(game_dir)] + [d for d in (game_dir_for(1), game_dir_for(2)) if d != Path(game_dir) and d.exists()]
    for gd in dirs:
        plan = _plan_from(check, start, _reader(gd))
        if plan.get("target") or check.id not in ("walk", "descent"):
            plan.update(anchor=anchor.id, start=start, world_files=str(gd))
            return plan
    return {"anchor": anchor.id, "start": start, "world_files": None}


def _plan_from(check: SmokeCheck, start: tuple[int, ...], reader: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {}
    if check.id == "walk":
        sx, sy, sz = start
        r = WALK_BLOCKS + 4
        blocks = blocks_box(reader, (sx - r, sy - 8, sz - r), (sx + r, sy + 4, sz + r))
        line = plan_level_walk(blocks, start)  # type: ignore[arg-type]
        if line is not None:
            plan.update(line)
    elif check.id == "descent":
        d = plan_descent(reader, start)  # type: ignore[arg-type]
        if d is not None:
            plan.update(d)
    elif check.id == "snow":
        plan["lava_truth"] = lava_truth(reader, start)  # type: ignore[arg-type]
    return plan


async def world_refusal(arena: Any) -> str | None:
    """Why the check must not start (None: a world is loaded). A game at the title screen (the
    operator quit the world) is never reloaded from here: the attempt is refused before any
    setup, so no results row is written."""
    try:
        await arena.connect()
        st = await arena.client.status()
    except Exception as exc:  # noqa: BLE001
        return f"oracle unreachable: {type(exc).__name__}: {exc}"
    if not st.get("world_loaded"):
        return "no world is loaded (the game is at the title screen); not reloading it over the operator"
    return None


async def run_check(a: argparse.Namespace) -> dict[str, Any]:
    import os

    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset

    from .__main__ import apply_model_flags, instance_memory_guard, select_instance
    from .arena import PracticeArena
    from .background import BackgroundInput
    from .paths import live_paths
    from .profile import live_settings

    check = CHECKS[a.check]
    spec = check_spec(check, variant=a.variant, anchor_set=a.anchor_set)
    a.background = True
    inst, profile, refusal = select_instance(a)
    if refusal is not None or inst is None:
        return {"outcome": "refused", "detail": refusal or "--instance is required"}
    if check.sentinel:
        os.environ["RSG_SENTINEL"] = "1"
    settings = live_settings(a.config, profile=profile)
    settings = apply_model_flags(settings, argparse.Namespace(vision="off"))
    lp = live_paths(settings)
    guard = instance_memory_guard(inst, Path(a.operator_log) if a.operator_log else None)
    if guard is not None:
        return {"outcome": "refused", "detail": guard}
    plan = make_plan(check, spec, inst.game_dir)
    ruleset = install_ruleset(Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id=f"segment-{spec.id}"))
    pre = PracticeArena.from_ruleset(ruleset, config=inst.client_config())
    try:
        why = await world_refusal(pre)
    finally:
        try:
            await pre.close()
        except Exception:  # noqa: BLE001
            pass
    if why is not None:
        return {"check": check.id, "outcome": "refused", "ok": False, "verdict": f"instance {inst.n}: {why}"}
    arena = PracticeArena.from_ruleset(ruleset, config=inst.client_config())
    opts = DirectorOptions(
        out_root=lp.attempts_for(inst.n),
        arbiter="coded",
        knowledge_mode="none",
        operator_log=Path(a.operator_log) if a.operator_log else None,
        fix_note=f"motor smoke {check.id}",
        input_path="mod",
        verify_fov=True,
        check_screen_lock=True,
        think_pause="tick_freeze",
        video=False if a.no_video else None,
        results_path=lp.results,
        instance=inst.n,
        profile=profile,
    )
    bg = BackgroundInput(ruleset, instance=inst)
    d = SmokeDirector(spec, settings, ruleset, check=check, plan=plan, arena=arena, options=opts, body_factory=bg.body_factory, activate=bg.activate)
    attempt = await d.run()
    return attempt.get("smoke") or {"outcome": attempt.get("outcome"), "cause": attempt.get("failure_cause")}


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.motor_smoke", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "plan"):
        r = sub.add_parser(name)
        r.add_argument("check", choices=sorted(CHECKS))
        r.add_argument("--instance", type=int, required=True)
        r.add_argument("--variant", type=int, default=None)
        r.add_argument("--anchor-set", default=None)
        r.add_argument("--operator-log", default=None)
        r.add_argument("--config", default=None)
        r.add_argument("--no-video", action="store_true")
        r.add_argument("--game-dir", default=None)
        r.add_argument("--profile", default=None)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.cmd == "plan":
        from rsg.practice.instances import resolve_instance

        inst = resolve_instance(a.instance, None)
        check = CHECKS[a.check]
        print(json.dumps(make_plan(check, check_spec(check, variant=a.variant, anchor_set=a.anchor_set), inst.game_dir), default=str))
        return 0
    res = asyncio.run(run_check(a))
    print(json.dumps(res, default=str))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
