"""The ``search.target`` skill (rsg/commander/search_skill.py; flag commander.search_policy): delegation to the
existing travel / probe skills, outcomes (found / partial / give-up / cancel), continuation across calls,
the config flag, the MAP note, and the SimBody end to end."""

import json
import logging
import math
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from rsg.commander.config import CommanderConfig, load_config
from rsg.commander.search_skill import SKILL, SearchParams, SearchTarget, install_search_skills, search_note
from rsg.commander.spatial_hook import SpatialHook
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.core.provenance import Provenance
from rsg.core.skill import SkillRegistry, SkillSpec
from rsg.core.stamp import Stamp
from rsg.core.testing import test_call
from rsg.worldmodel.search_policy import NETHER, NETHER_PROBE, OVERWORLD, TARGETS
from rsg.worldmodel.spatial import EXTRAS_KEY, SpatialConfig, SpatialLandmark, SpatialMemory, approx_tokens


class _Any(BaseModel):
    model_config = ConfigDict(extra="allow")


def _ev(text: str) -> Evidence:
    return Evidence(kind=EvidenceKind.READING, provenance=Provenance.SIM, stamp=Stamp(tick=1), source="f3", summary=text)


@dataclass
class FakeWorld:
    mem: SpatialMemory
    dim: str
    pos: tuple[float, float]
    things: list[tuple[str, float, float]] = field(default_factory=list)
    sight: float = 64.0
    fail_travel: int = 0  # the next N travels fail motor.blocked
    cancel_travel: bool = False
    t: float = 0.0
    calls: list[tuple[str, dict]] = field(default_factory=list)

    def move(self, to: tuple[float, float]) -> None:
        d = math.hypot(to[0] - self.pos[0], to[1] - self.pos[1])
        n = max(1, int(d / 2))
        x0, z0 = self.pos
        for i in range(1, n + 1):
            self.t += 0.5
            self.mem.observe_position(self.t, x0 + (to[0] - x0) * i / n, 70.0, z0 + (to[1] - z0) * i / n, self.dim, yaw=0.0)
        self.pos = to


class FakeSkill:
    def __init__(self, name: str, world: FakeWorld) -> None:
        self.spec = SkillSpec(name=name, summary=name, params_model=_Any, default_tick_budget=100, max_tick_budget=1000)
        self.w = world

    async def run(self, ctx: Any) -> Outcome:
        p = dict(ctx.call.params)
        w = self.w
        w.calls.append((self.spec.name, p))
        if self.spec.name in ("nether.travel", "overworld.walk_to"):
            if w.cancel_travel:
                return Outcome.cancelled(ctx.call, "core.aborted", "guard")
            if w.fail_travel > 0:
                w.fail_travel -= 1
                w.move((w.pos[0] + (p["x"] - w.pos[0]) * 0.2, w.pos[1] + (p["z"] - w.pos[1]) * 0.2))
                return Outcome.failed(ctx.call, "motor.blocked", "wall")
            w.move((p["x"], p["z"]))
            return Outcome.succeeded(ctx.call, [_ev(f"at {p['x']},{p['z']}")])
        for kind, x, z in w.things:  # a probe: reveal what is in sight
            if math.hypot(x - w.pos[0], z - w.pos[1]) <= w.sight:
                w.mem.sight(w.dim, x, z, kind, t=w.t, approx=True, source="probe")
        return Outcome.succeeded(ctx.call, [_ev("probed")])


@dataclass
class FakeCtx:
    call: Any
    extras: dict
    views: Any = field(default_factory=lambda: SimpleNamespace(latest=lambda: None))
    body: Any = None
    facts: Any = None
    log: Any = field(default_factory=lambda: logging.getLogger("test.search"))


def _setup(dim=NETHER, things=(), pos=(10.0, 10.0), with_memory=True, probe=True):
    mem = SpatialMemory()
    mem.observe_position(0.0, pos[0], 70.0, pos[1], dim, yaw=0.0)
    if dim == NETHER:
        mem.landmarks.append(SpatialLandmark("nether_portal", pos[0], 70.0, pos[1], dim, "coords", 0.0, "p0"))
    w = FakeWorld(mem, dim, pos, list(things))
    reg = SkillRegistry()
    names = ["nether.travel", "nether.structure_search"] if dim == NETHER else ["overworld.walk_to", "commander.survey"]
    for n in names if probe else names[:1]:
        reg.register(FakeSkill(n, w))
    install_search_skills(reg)

    async def body_capture():
        raise RuntimeError("no frame in this test")

    body = SimpleNamespace(capture=body_capture, release_all=None)
    extras = {EXTRAS_KEY: mem} if with_memory else {}
    return w, reg, extras, body


async def _call(reg, extras, body, **params):
    sk = reg.get(SKILL)
    call = test_call(SKILL, tick_budget=36000, **sk.spec.validate_params(params))
    return await sk.run(FakeCtx(call=call, extras=extras, body=body))


async def test_needs_the_spatial_memory():
    _w, reg, extras, body = _setup(with_memory=False)
    out = await _call(reg, extras, body, target="bastion")
    assert out.status is OutcomeStatus.FAILED and out.reason == "search.no_memory"


async def test_finds_a_bastion_with_the_existing_travel_and_probe_skills():
    w, reg, extras, body = _setup(things=[("structure:bastion", 260.0, 120.0)])
    out = await _call(reg, extras, body, target="bastion", max_legs=12)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "structure:bastion at (260,120)" in out.detail
    used = {n for n, _p in w.calls}
    assert used == {"nether.travel", "nether.structure_search"}
    probe_params = [p for n, p in w.calls if n == "nether.structure_search"]
    assert all(p == {"want": "bastion", "max_points": 1} for p in probe_params)
    assert len(w.mem.probes_in(NETHER, (NETHER_PROBE,))) == len(probe_params)
    assert w.mem.searches["bastion@the_nether"].done == "found"


async def test_a_capped_call_is_partial_and_the_next_call_continues_without_re_searching():
    w, reg, extras, body = _setup(dim=OVERWORLD, things=[])
    out1 = await _call(reg, extras, body, target="lava", max_legs=3)
    assert out1.status is OutcomeStatus.PARTIAL and "not found yet" in out1.detail and "search lava" in out1.detail
    p1 = [(p[1], p[2]) for p in w.mem.probes_in(OVERWORLD)]
    w.move((w.pos[0] + 30.0, w.pos[1]))  # the agent did something else in between
    out2 = await _call(reg, extras, body, target="lava", max_legs=3)
    assert out2.status is OutcomeStatus.PARTIAL
    p2 = [(p[1], p[2]) for p in w.mem.probes_in(OVERWORLD)][len(p1):]
    assert p2 and all(math.hypot(a[0] - b[0], a[1] - b[1]) >= 0.5 * TARGETS["lava"].reach for a in p2 for b in p1)
    st = w.mem.searches["lava@overworld"]
    assert st.calls == 2 and st.legs >= 5


async def test_failing_legs_mark_the_map_and_give_up_with_a_switch_hint():
    w, reg, extras, body = _setup(dim=OVERWORLD)
    w.fail_travel = 99
    out = await _call(reg, extras, body, target="village", max_legs=10)
    assert out.status is OutcomeStatus.FAILED and out.reason == "search.legs_failing", (out.reason, out.detail)
    assert "structureless" in out.detail
    assert any(c.flag("blocked") for c in w.mem.grid(OVERWORLD).cells.values())


async def test_a_cancelled_leg_ends_the_call_with_that_outcome():
    w, reg, extras, body = _setup(dim=OVERWORLD)
    w.mem.record_probe("survey", 10.0, 10.0)  # the start slot is searched: the first decision is a leg
    w.cancel_travel = True
    out = await _call(reg, extras, body, target="lava")
    assert out.status is OutcomeStatus.CANCELLED and out.reason == "core.aborted"


async def test_wrong_dimension_and_missing_probe_fail_cleanly():
    _w, reg, extras, body = _setup(dim=OVERWORLD)
    out = await _call(reg, extras, body, target="fortress")
    assert out.status is OutcomeStatus.FAILED and out.reason == "search.wrong_dimension"
    _w2, reg2, extras2, body2 = _setup(dim=OVERWORLD, probe=False)
    out2 = await _call(reg2, extras2, body2, target="lava")
    assert out2.status is OutcomeStatus.FAILED and out2.reason == "search.no_probe"


def test_params_install_and_flag():
    with pytest.raises(ValueError):
        SearchTarget.spec.validate_params({"target": "diamonds"})
    assert SearchParams(target="village").max_legs == 6
    reg = SkillRegistry()
    assert install_search_skills(reg) == [SKILL] and install_search_skills(reg) == []
    assert CommanderConfig().search_policy is False
    assert load_config(path=None, env={}).search_policy is False
    assert load_config(path=None, env={"RSG__COMMANDER__SEARCH_POLICY": "1"}).search_policy is True
    assert load_config(path=None, env={"RSG__COMMANDER__JSON": json.dumps({"search_policy": True, "spatial_memory": True})}).search_policy is True


def test_map_note_only_when_enabled_and_stays_small():
    hook = SpatialHook(SpatialConfig())
    hook.mem.observe_position(0.0, 5.0, 70.0, 5.0, NETHER, yaw=0.0)
    view = SimpleNamespace(phase=None, clock=SimpleNamespace(igt_ticks=20))
    assert "SEARCH" not in hook.map_text(view, "cycle")
    hook.search_enabled = True
    txt = hook.map_text(view, "cycle")
    assert "use_skill skill=search.target target=bastion|fortress|nether_structure|warped_forest" in txt and "village" not in txt
    note = "\n".join(search_note(hook.mem))
    assert approx_tokens(note) <= 45


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def test_sim_run_registers_and_runs_the_search_only_with_both_flags(kb, tmp_path):
    from rsg.commander.caller import CommanderLine
    from rsg.commander.config import BudgetConfig
    from rsg.commander.simrun import run_sim_commander
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander, program

    s, k = kb
    prog = program({"op": "use_skill", "args": "skill=search.target target=lava max_legs=2", "budget_s": 300, "on_fail": "skip"}, intent="coded search for lava")
    idle = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}, intent="idle")
    sc = ScriptedCommander([prog, idle, idle, idle])
    budget = BudgetConfig(usd_per_hour=1000.0, calls_per_hour={"commander": 1000, "escalation": 1000, "glance": 1000, "critic": 1000})
    cfg = CommanderConfig(provider="scripted", escalation=None, spatial_memory=True, search_policy=True, budget=budget)
    cl = {"commander": sc, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run_sim_commander(1, cfg, cl, settings=s, knowledge=k, max_steps=25, wall_timeout_s=120, out_dir=tmp_path)
    lines = [e.text for e in r.events if isinstance(e, CommanderLine)]
    assert any("use_skill -> search.target" in x for x in lines), lines[-15:]
    maps = [b.text for req in sc.requests for b in req.volatile_blocks() if b.name == "MAP"]
    assert maps and all("use_skill skill=search.target" in m for m in maps)
    sp = r.summary.get("spatial") or {}
    st = (sp.get("searches") or {}).get("lava@overworld")
    assert st is not None and st["calls"] >= 1, sp
    # without the search flag the skill is not registered and the MAP note is absent
    sc2 = ScriptedCommander([idle, idle])
    cfg2 = CommanderConfig(provider="scripted", escalation=None, spatial_memory=True, budget=budget)
    r2 = await run_sim_commander(1, cfg2, {**cl, "commander": sc2}, settings=s, knowledge=k, max_steps=6, wall_timeout_s=60, out_dir=tmp_path / "off")
    assert SKILL not in r2.handle.planner.d.registry
    assert all("search.target" not in b.text for req in sc2.requests for b in req.volatile_blocks() if b.name == "MAP")
