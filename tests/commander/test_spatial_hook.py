"""The spatial memory inside the Commander loop (rsg/commander/spatial_hook.py; flag commander.spatial_memory):
the MAP block, ASCII-map triggers, dead-end refusals, outcome / failure feeding, the config flag,
and the SimBody end to end (MAP in requests, loop warning -> escalation replan, spatial.json evidence)."""

import json
from types import SimpleNamespace

import pytest

from rsg.commander.config import CommanderConfig, load_config
from rsg.commander.memory import CommanderMemory
from rsg.commander.packet import PacketBuilder, PacketContext
from rsg.commander.spatial_hook import SpatialHook
from rsg.core.units import Dimension, Facing, Vec3
from rsg.supervisor.testing import sup_view
from rsg.worldmodel.spatial import LoopWarning, SpatialConfig, SpatialMemory, approx_tokens


def _view(tick, x=0.5, z=0.5, seq=1, **kw):
    return sup_view(tick, seq=seq, phase="overworld_kit", position=Vec3(x, 64.0, z), dimension=Dimension.OVERWORLD, facing=Facing(0.0, 0.0), **kw)


def test_flag_is_off_by_default_and_settable():
    assert CommanderConfig().spatial_memory is False
    assert load_config(path=None, env={}).spatial_memory is False
    assert load_config(path=None, env={"RSG__COMMANDER__SPATIAL_MEMORY": "1"}).spatial_memory is True
    c = load_config(path=None, env={"RSG__COMMANDER__JSON": json.dumps({"spatial_memory": True, "spatial": {"cell_blocks": 8}})})
    assert c.spatial_memory and c.spatial.cell_blocks == 8


def test_packet_has_no_map_block_unless_the_hook_is_set():
    b = PacketBuilder(PacketContext(segment="S1"))
    v = _view(100)
    names = [x.name for x in b.build(v, CommanderMemory(), "start", include_image=False).blocks]
    assert "MAP" not in names
    hook = SpatialHook(SpatialConfig())
    b.ctx.map_text = hook.map_text
    pk = b.build(v, CommanderMemory(), "start", include_image=False)
    names = [x.name for x in pk.blocks]
    assert names.index("MAP") == names.index("MEMORY") + 1  # volatile tail, after MEMORY
    m = next(x for x in pk.blocks if x.name == "MAP").text
    assert m.startswith("@ overworld") and "top-down map" not in m and approx_tokens(m) <= 120  # start: compact only
    pk2 = b.build(_view(120, seq=2, x=4.5), CommanderMemory(), "program_done{P1 verified}", include_image=False)
    m2 = next(x for x in pk2.blocks if x.name == "MAP").text
    assert "top-down map" not in m2 and approx_tokens(m2) <= 120
    pk3 = b.build(_view(140, seq=3, x=8.5), CommanderMemory(), "loop_detected{oscillating}\nmodel choice: escalation", include_image=False)
    assert "top-down map" in next(x for x in pk3.blocks if x.name == "MAP").text
    assert hook.ascii_shown == 1


@pytest.mark.parametrize(
    "trigger,ascii_",
    [
        ("start", False), ("phase_change{overworld_kit -> portal}", False), ("death{lava}", False), ("respawn", False), ("step_failed{walk}", False),
        ("loop_detected{oscillating}", True), ("no_progress_global{...}", True), ("map_request", True),
        ("supervisor_interrupt{stall_detected: }", True), ("supervisor_interrupt{loop_detected: overworld.walk_to}", True),
        ("supervisor_interrupt{moved > 8 blocks}", False),
    ],
)
def test_ascii_map_only_on_loop_stall_or_request(trigger, ascii_):
    assert SpatialHook.wants_ascii(trigger) is ascii_


def test_request_map_is_one_shot():
    hook = SpatialHook(SpatialConfig())
    v = _view(100)
    assert "top-down map" not in hook.map_text(v, "program_done")
    hook.request_map()
    assert "top-down map" in hook.map_text(_view(110, seq=2), "program_done")
    assert "top-down map" not in hook.map_text(_view(120, seq=3), "program_done")
    assert hook.summary()["ascii_shown"] == 1


def test_outcomes_failures_and_deaths_feed_the_map():
    hook = SpatialHook(SpatialConfig())
    v = _view(100)
    hook.on_outcome(SimpleNamespace(status=SimpleNamespace(value="failed"), reason="motor.blocked"), v)
    assert hook.mem.grid().cells[hook.mem.cell_of(0.5, 4.5)].flag("blocked") == 1  # the cell ahead (facing south)
    hook.on_outcome(SimpleNamespace(status=SimpleNamespace(value="succeeded"), reason="core.ok"), v)
    hook.on_failure(v, ("overworld.walk_to", "blocked", "0,0"))
    hook.on_failure(v, ("overworld.gather", "perception", "-"))  # perception is not a property of the place
    assert hook.mem.grid().cells[hook.mem.cell_of(0.5, 0.5)].failures == ["walk_to:blocked"]
    hook.on_death("lava")
    assert hook.mem.deaths and hook.mem.grid().cells[hook.mem.cell_of(0.5, 0.5)].flag("died") == 1


def test_dead_end_targets_become_validator_errors():
    hook = SpatialHook(SpatialConfig())
    hook.observe(_view(100))
    hook.mem.mark("overworld", 20.5, 20.5, "blocked", n=2, t=5.0)
    hook.mem.mark("overworld", 40.5, 40.5, "died", t=5.0)

    def plan(op, x, z):
        return SimpleNamespace(step=SimpleNamespace(op=op), target=SimpleNamespace(x=x, z=z))

    errs = hook.dead_end_errors([plan("goto", 21.0, 21.0), plan("gather", 21.0, 21.0), plan("walk_bearing", 41.0, 41.0), plan("goto", 0.5, 30.0)])
    assert len(errs) == 1 and "plan[0] goto: avoid" in errs[0] and "blocked x2" in errs[0]
    assert hook.dead_end_rejections == 1


def test_save_and_summary_write_the_evidence(tmp_path):
    hook = SpatialHook(SpatialConfig(save_every_s=0.0), out_dir=lambda: tmp_path)
    for i in range(10):
        hook.on_cycle(_view(100 + 20 * i, x=0.5 + 2 * i, seq=i + 1))
    out = hook.finish()
    assert out["path"].endswith("spatial.json") and (tmp_path / "spatial.png").exists()
    assert out["dims"]["overworld"]["cells"] >= 5
    m = SpatialMemory.load(tmp_path / "spatial.json")
    assert m.pos is not None and m.pos[0] == pytest.approx(18.5)


# -- SimBody end to end ------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def test_sim_run_with_spatial_memory_sends_map_and_writes_evidence(kb, tmp_path, monkeypatch):
    from rsg.commander.simrun import run_sim_commander
    from rsg.commander.testing import FixedCritic, FixedGlance, PolicyCommander

    calls = {"n": 0}
    real = SpatialMemory.check_loop

    def fake_check(self, *, since_progress_s=None, now=None):
        calls["n"] += 1
        if calls["n"] == 25 and self.pos is not None:  # one synthetic loop warning mid-run
            w = LoopWarning("oscillating", "oscillating: test", (self.pos[0], self.pos[2]), 4.0, 3, 30.0, self.t, self.dim or "overworld")
            self._last_warning = w
            self.warnings.append(w)
            return w
        return real(self, since_progress_s=since_progress_s, now=now)

    monkeypatch.setattr(SpatialMemory, "check_loop", fake_check)
    s, k = kb
    pc, esc = PolicyCommander(), PolicyCommander(model="policy-escalation")
    from rsg.commander.config import BudgetConfig

    budget = BudgetConfig(usd_per_hour=1000.0, calls_per_hour={"commander": 1000, "escalation": 1000, "glance": 1000, "critic": 1000})
    cfg = CommanderConfig(provider="scripted", spatial_memory=True, budget=budget)
    cl = {"commander": pc, "escalation": esc, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run_sim_commander(1, cfg, cl, settings=s, knowledge=k, max_steps=40, wall_timeout_s=90, out_dir=tmp_path)
    reqs = pc.requests + esc.requests
    maps = [b for req in reqs for b in req.volatile_blocks() if b.name == "MAP"]
    assert maps, "every packet carries the MAP block when the flag is on"
    assert any(b.text.startswith("@ overworld") for b in maps)
    assert all(approx_tokens(b.text) <= 120 or "top-down map" in b.text for b in maps), "compact unless a loop / stall asked for the map"
    assert calls["n"] >= 25, "the loop check runs every cycle"
    trig = [b.text for req in esc.requests for b in req.volatile_blocks() if b.name == "TRIGGER"]
    loop = [t for t in trig if t.startswith("loop_detected")]
    assert loop, "a loop warning replans through the Opus escalation path"
    assert "no_progress_global" in loop[0] and "LOOP: the MAP shows you going round" in loop[0]
    assert r.summary["spatial"]["loop_replans"] == 1
    sp = r.summary.get("spatial")
    assert sp is not None and sp["dims"].get("overworld", {}).get("cells", 0) >= 1
    assert (tmp_path / "spatial.json").exists()
    data = json.loads((tmp_path / "spatial.json").read_text())
    assert data["version"] == 1 and data["dims"]


async def test_sim_run_without_the_flag_is_unchanged(kb, tmp_path):
    from rsg.commander.simrun import run_sim_commander
    from rsg.commander.testing import FixedCritic, FixedGlance, PolicyCommander

    s, k = kb
    pc = PolicyCommander()
    cfg = CommanderConfig(provider="scripted", escalation=None)
    r = await run_sim_commander(1, cfg, {"commander": pc, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}, settings=s, knowledge=k, max_steps=12, wall_timeout_s=60, out_dir=tmp_path)
    assert all(b.name != "MAP" for req in pc.requests for b in req.volatile_blocks())
    assert "spatial" not in r.summary and not (tmp_path / "spatial.json").exists()
