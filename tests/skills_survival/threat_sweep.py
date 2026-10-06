"""Threat-scenario runs driven the way the supervisor drives them after an alarm, and a seed sweep.

Not a test module (no ``test_`` prefix): the helpers of ``test_threat_scenarios.py`` and
``test_threat_sweep.py``, and a command line for pass-rate reports::

    .venv/bin/python -m tests.skills_survival.threat_sweep [scenario,...|all] [first_seed] [last_seed]
        [--realtime] [--blind] [--lag LO,HI] [--task-monitor | --step-monitor] [--workers N]

The whole stack runs as the runner wires it: the supervisor (alarm watchdog over the real
``alarms.yaml``, the executive, forced/advisory actions, the threat follow-ups), the real gates and
option generator, the coded arbiter, every ``survival.*`` skill and the motor reflexes. The only
stand-in is the task the player is busy with when the threat arrives (``overworld.work``: it stands
and works one tick at a time).

``monitor="frame"`` (the default) is the production path: ``Executive.run`` watches every frame of
EVERY running call (``Executive.monitor_once``): the stand-in task, the threat response, the fight,
the pillar, a realtime reflex. An alarm fires the frame after the hit or the hiss, pauses the world,
cancels the call (unless a running threat skill covers the hit) and queues the advisory; the next
decision is made with the world paused (the Esc menu occluding the capture). Here every actuator call
that advances the world while a call runs is followed by one ``monitor_once`` on a fresh view
(:func:`monitor_every_call`), so the sweep is deterministic (the executive's own monitor task polls on
wall time, and the simulator runs a tick in well under a poll). ``monitor="task"``: only the stand-in
task's frames are monitored (the earlier harness: alarms during the threat skills never ran).
``monitor="step"``: alarms are checked only between calls (every 20 ticks while the stand-in works).

``lag``: HUD health and subtitles reach the agent ``lo..hi`` ticks late, jittered per capture
(``SimConfig.perception_lag_ticks``), as pixel perception does; the counter-timing of the fights
must hold under it.

Invariants and phase deadlines are switched off: the scenarios score the threat response, not the
dusk fallback.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from rsg.bodies.sim import THREAT_SCENARIOS, SimHarness
from rsg.core.events import SkillStarted
from rsg.core.knowledge import FactBase, load_phase_table
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.gates.options import StaticPhaseGuide
from rsg.motor.reflexes import REFLEXES
from rsg.skills.survival import SURVIVAL_SKILLS
from rsg.supervisor import ExecutiveConfig, SupervisorConfig
from rsg.supervisor.testing import ScriptedSkill, evidence, make_spec, wire_executive

SCENARIO_IDS: tuple[str, ...] = tuple(THREAT_SCENARIOS)
FIGHT_SKILLS = ("survival.fight_threat", "survival.pillar_fight")
Monitor = Literal["frame", "task", "step"]
TICKING = ("look", "move", "attack", "use", "wait_ticks", "select_slot", "drop", "swap_offhand", "open_inventory", "close_screen", "gui_click", "recipe_book_craft", "press_chord")


def monitor_every_call(h: SimHarness, frame: Any, active: Any) -> None:
    """Follow every world-advancing actuator call with one monitor frame while ``active()`` (a call or a
    reflex runs), as the executive's frame-rate monitor does in production. Not re-entrant: a reflex
    started by the monitor gets its own frames later."""
    act = h.body._actuator  # noqa: SLF001 - the harness owns the sim body
    busy = {"in": False}
    for name in TICKING:
        orig = getattr(act, name, None)
        if orig is None:
            continue

        async def wrapped(*a: Any, _orig: Any = orig, **k: Any) -> Any:
            r = await _orig(*a, **k)
            if not busy["in"] and getattr(r, "ticks_elapsed", 0) and active():
                busy["in"] = True
                try:
                    await frame()
                finally:
                    busy["in"] = False
            return r

        setattr(act, name, wrapped)


def work_skill(frame: Any | None = None) -> ScriptedSkill:
    """The task the player is busy with: stands and works, 20 ticks a call; ``frame`` (async, no
    args) sees every frame, as the executive's monitor does while a call runs."""

    async def run(ctx):  # noqa: ANN001, ANN202
        for _ in range(20):
            if ctx.cancel.cancelled:
                break  # an alarm paused the world and cancelled the task
            await ctx.body.wait_ticks(1)
            if frame is not None:
                await frame()
            await asyncio.sleep(0)
        return Outcome.succeeded(ctx.call, [evidence(Provenance.SIM, "worked")])

    return ScriptedSkill(make_spec("overworld.work"), run)


def no_deadlines():  # noqa: ANN201
    t = load_phase_table()
    return t.model_copy(update={"phases": tuple(p.model_copy(update={"deadlines": ()}) for p in t.phases)})


async def run_threat(
    name: str,
    seed: int,
    facts: FactBase,
    *,
    tier: TimingTier = TimingTier.PAUSE,
    monitor: Monitor = "frame",
    executive: dict[str, Any] | None = None,
    **params: Any,
) -> tuple[bool, dict, SimHarness, list[Outcome]]:
    """One scenario run to its pass criterion or deadline: (passed, metrics, harness, outcomes)."""
    h = await SimHarness.create(name, seed=seed, inventory_mode="truth", tier=tier, **params)
    h.facts = facts
    phase = h.scenario.phase
    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.002, **(executive or {})))
    box: dict[str, Any] = {}

    async def frame() -> None:
        await box["ex"].monitor_once(await h.views.next_view(-1))

    sup, ex, _reg = wire_executive(
        *SURVIVAL_SKILLS,
        *REFLEXES,
        work_skill(frame if monitor == "task" else None),
        ruleset=h.ruleset,
        clock=h.clock,
        pause=h.pause,
        lock=h.lock,
        views=h.views,
        bus=h.bus,
        predicates=h.predicates,
        inventory=h.inventory,
        coords=h.coords,
        capabilities=h.body.capabilities,
        milestones=h.milestones,
        key=h.supervisor_key,
        config=cfg,
        guide=StaticPhaseGuide({phase: ["overworld.work"]}, {}),
        facts=facts,
        start_phase=phase,
        invariants=(),
        phase_table=no_deadlines(),
    )
    box["ex"] = ex
    if monitor == "frame":

        def active() -> bool:
            t = ex._reflex_task  # noqa: SLF001
            return ex._running is not None or ex._reflex_run is not None or (t is not None and not t.done())  # noqa: SLF001

        monitor_every_call(h, frame, active)
    outs: list[Outcome] = []
    ex.on_outcome = outs.append
    h.views.phase = sup.phase_for_views
    await h.views.refresh()
    w = h.world
    meta = w.scenario_meta
    end = meta["start_tick"] + int(meta["deadline_ticks"])
    ok = False
    try:
        for _ in range(600):
            if w.tick + 25 >= end or not w.player.alive:
                break
            await ex.step()
            if h.success():
                ok = True
                break
    finally:
        t = ex._reflex_task  # noqa: SLF001 - a realtime reflex still running when the run ends
        if t is not None and not t.done():
            t.cancel()
            try:
                await t
            except BaseException:  # noqa: BLE001
                pass
    ok = ok or h.success()
    return ok, h.metrics(), h, outs


# -- the sweep --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Job:
    name: str
    seed: int
    tier: str = "pause"
    monitor: str = "frame"
    blind: bool = False
    lag: tuple[int, int] | None = None


@dataclass
class JobResult:
    name: str
    seed: int
    ok: bool
    metrics: dict[str, Any]
    attacks: int = 0  # player attacks that hit a mob (truth)
    fights: int = 0  # fight skills started (a pillar without swings is not one)
    outcomes: list[str] = field(default_factory=list)
    error: str | None = None
    wall_s: float = 0.0


_FACTS: FactBase | None = None


def _facts() -> FactBase:
    global _FACTS
    if _FACTS is None:
        from rsg.knowledge.facts import load_fact_base

        _FACTS = load_fact_base()
    return _FACTS


async def run_job_async(job: Job, facts: FactBase | None = None) -> JobResult:
    t0 = time.monotonic()
    params: dict[str, Any] = {"blind": True} if job.blind else {}
    if job.lag:
        params["lag"] = tuple(job.lag)
    tier = TimingTier.REALTIME if job.tier == "realtime" else TimingTier.PAUSE
    try:
        ok, rep, h, outs = await run_threat(job.name, job.seed, facts or _facts(), tier=tier, monitor=job.monitor, **params)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 - reported, never hidden
        return JobResult(job.name, job.seed, False, {}, error=repr(exc)[:500], wall_s=time.monotonic() - t0)
    attacks = sum(1 for e in h.world.truth if e.kind == "player_attack")
    # a pillar handed on without swinging (a hoglin, the blind refuge) is a refuge, not a fight
    fights = sum(1 for e in h.sink.events if isinstance(e, SkillStarted) and e.skill in FIGHT_SKILLS and (e.skill != "survival.pillar_fight" or (e.params or {}).get("swing", True)))
    lines = [f"{o.skill} {o.status.value} {o.reason} {o.detail[:200]}" for o in outs if o.skill != "overworld.work"]
    return JobResult(job.name, job.seed, ok, dict(rep), attacks, fights, lines, wall_s=time.monotonic() - t0)


def run_job(job: Job) -> JobResult:
    """One job in a worker process (the fact base is loaded once per process)."""
    return asyncio.run(run_job_async(job))


def _init_worker(root: str, jar: str | None) -> None:
    if root not in sys.path:
        sys.path.insert(0, root)
    if jar:
        os.environ.setdefault("RSG__PATHS__CLIENT_JAR_PATH", jar)


def sweep(jobs: list[Job], *, workers: int | None = None) -> list[JobResult]:
    """Run the jobs, in worker processes when ``workers`` > 1 (spawned: no forked event loops)."""
    n = workers if workers is not None else default_workers()
    if n <= 1 or len(jobs) <= 1:
        return [run_job(j) for j in jobs]
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    root = str(Path(__file__).resolve().parents[2])
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=n, mp_context=ctx, initializer=_init_worker, initargs=(root, os.environ.get("RSG__PATHS__CLIENT_JAR_PATH"))) as pool:
        # longest scenarios first so the pool drains evenly
        order = sorted(range(len(jobs)), key=lambda i: -_COST.get(jobs[i].name, 1.0))
        futs = {i: pool.submit(run_job, jobs[i]) for i in order}
        return [futs[i].result() for i in range(len(jobs))]


_COST = {"piglin_aggro_corridor": 6.0, "magma_cube_lava": 3.5, "hoglin_crimson": 2.5, "two_zombies_night_open": 2.0}


def default_workers() -> int:
    env = os.environ.get("RSG_THREAT_WORKERS")
    if env:
        return max(1, int(env))
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def rates(results: list[JobResult]) -> dict[str, tuple[int, int, list[int]]]:
    """Per scenario: (passed, runs, failed seeds)."""
    out: dict[str, tuple[int, int, list[int]]] = {}
    for r in results:
        p, n, f = out.get(r.name, (0, 0, []))
        out[r.name] = (p + int(r.ok), n + 1, f + ([] if r.ok else [r.seed]))
    return out


def describe(r: JobResult) -> str:
    head = f"{r.name} seed {r.seed}: {'ok' if r.ok else 'FAIL'} {r.error or ''} {r.metrics}"
    return "\n".join([head, *(f"    {line}" for line in r.outcomes)])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("names", nargs="?", default="all")
    ap.add_argument("first", nargs="?", type=int, default=1)
    ap.add_argument("last", nargs="?", type=int, default=20)
    ap.add_argument("--realtime", action="store_true")
    ap.add_argument("--blind", action="store_true")
    ap.add_argument("--step-monitor", action="store_true")
    ap.add_argument("--task-monitor", action="store_true")
    ap.add_argument("--lag", default=None, help="lo,hi ticks of HUD/subtitle perception lag")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    names = SCENARIO_IDS if a.names == "all" else tuple(a.names.split(","))
    mon = "step" if a.step_monitor else ("task" if a.task_monitor else "frame")
    lag = tuple(int(v) for v in a.lag.split(",")) if a.lag else None
    jobs = [Job(n, s, "realtime" if a.realtime else "pause", mon, a.blind, lag) for n in names for s in range(a.first, a.last + 1)]  # type: ignore[arg-type]
    t0 = time.monotonic()
    res = sweep(jobs, workers=a.workers)
    for r in res:
        if not r.ok:
            print(describe(r))
    rt = rates(res)
    for n in names:
        p, k, f = rt[n]
        print(f"{n:28s} {p:3d}/{k:<3d} failed seeds {f}")
    print(f"total {sum(p for p, _, _ in rt.values())}/{len(res)} in {time.monotonic() - t0:.0f} s")
    if a.json:
        print(json.dumps({n: rt[n][:2] for n in names}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
