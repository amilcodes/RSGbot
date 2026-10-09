"""2026-10-09 [portal-pure]: the Nether-portal path through Direct v2 under the pure arm (control advisory, no
interlocks: MotorConfig.safety minimal), on the SimBody, the way the live model calls it: find_lava -> build_portal ->
light_portal -> enter_portal, each action read back from the next turn's EFFECTS.

On main (eee7357) every portal step that worked read FAILED (verify) to the model: the outcome's view predated the
milestone the supervisor credited for it, the kit phase never ended (no shield / boat / bed) so no portal milestone was
credited at all, a cave pool was expected as ``lava_pool``; a retried build_portal ran into the water gate; an untargeted
enter_portal held 10 s outside the frame, a targeted one was re-issued in the Nether after the dimension change cut it.
With a live-like hazard reading (pixels, confidence 0.5, a third of the frame verified) find_lava saw no lava at all.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from rsg.commander.config import CommanderConfig
from rsg.commander.testing import FakeSessionScript, FakeTurn, FixedCritic, FixedGlance, ScriptedCommander, content_text, fake_session_provider
from rsg.core.units import Dimension

pytestmark = [pytest.mark.slow, pytest.mark.filterwarnings("ignore::DeprecationWarning")]


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def _ans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "reasoning": "portal", "plan": "portal", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "summary": None}


def _effects(text: str) -> str:
    return text.split("EFFECTS of your last actions", 1)[-1].split("PACKET", 1)[0] if "EFFECTS of your last actions" in text else ""


def cave_world(seed: int) -> Any:
    """A cave room at Y 11-17 over a 5x3 lava lake at Y 10 (the band just above the flooded layer), stone all round."""
    from rsg.bodies.sim.scenarios import _place
    from rsg.bodies.sim.testkit import fill, give
    from rsg.bodies.sim.world import SimConfig, SimWorld

    w = SimWorld(SimConfig(seed=seed, natural_spawning=False, passive_mobs=False))
    fill(w, -22, 2, -18, 22, 26, 18, "minecraft:stone")
    fill(w, -12, 11, -8, 12, 17, 8, "minecraft:air")
    fill(w, 4, 10, -3, 8, 10, -1, "minecraft:lava")
    w.day_time = 6000
    _place(w, Dimension.OVERWORLD, 0.5, 11.0, 0.5, -90.0, 20.0)
    give(w, ("minecraft:water_bucket", 1), ("minecraft:flint_and_steel", 1), ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 64), ("minecraft:dirt", 16))
    return w


def live_like_hazards(body: Any) -> None:
    """The live pixel hazard reading (tests/skills_overworld/test_portal_pixel_hazards.py): about a third of the frame
    verified, confidence 0.5, positions on the raised plane until an F3-verified cell measures the pool."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills_overworld"))
    from test_portal_pixel_hazards import pixel_hazards

    pixel_hazards(body, raised=True)


async def run_chain(kb: Any, monkeypatch: pytest.MonkeyPatch, world: Any, stages: list[list[tuple[str, str]]], *, pixel_hazards: bool = False) -> tuple[Any, list[str], Any]:
    """The pure arm's Direct v2 on ``world``, answering each packet with the next stage (one decision each); returns
    (the run, the EFFECTS block of every turn, the world)."""
    import rsg.bodies.sim as sim
    from rsg.commander import direct2 as d2
    from rsg.commander.simrun import run_sim_commander

    monkeypatch.setattr(sim, "build_scenario", lambda *a, **k: world)
    if pixel_hazards:
        build = sim.build_sim_body

        def body(*a: Any, **k: Any) -> Any:
            b = build(*a, **k)
            live_like_hazards(b)
            return b

        monkeypatch.setattr(sim, "build_sim_body", body)
    px = np.random.default_rng(0).integers(0, 255, size=(720, 1280, 3), dtype=np.uint8)
    init = d2.Direct2Planner.__init__

    def init2(self: Any, *a: Any, **k: Any) -> None:
        init(self, *a, **k)
        self.builder.ctx.frame = lambda: (px, 0.0)

    monkeypatch.setattr(d2.Direct2Planner, "__init__", init2)
    effects: list[str] = []
    todo = list(stages)

    def answer(script: Any, sess: Any, content: list[dict[str, Any]]) -> Any:
        text = content_text(content)
        if "SUMMARY REQUEST" in text:
            return {"observation": "s", "reasoning": "r", "plan": "p", "actions": [], "notes": None, "summary": "portal"}
        effects.append(_effects(text))
        if world.player.dim is Dimension.NETHER or not todo:
            return FakeTurn("usage_limit")
        return _ans(*todo.pop(0))

    script = FakeSessionScript([answer])
    v1 = ScriptedCommander([{"observation": "v1", "plan": "v1", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    clients = {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    cfg = CommanderConfig(provider="scripted", granularity="direct2", control="advisory", advisory={"interlocks": False}, direct2={"api_retry_delay_s": 0.0})
    s, k = kb
    r = await run_sim_commander(1, cfg, clients, settings=s, knowledge=k, max_steps=4000, wall_timeout_s=600, skills="real")
    return r, effects, world


CHAIN = [[("reread", "fields=inventory")], [("find_lava", "")], [("build_portal", "")], [("light_portal", "")], [("enter_portal", "")]]


async def test_surface_pool_chain_reaches_the_nether_with_every_step_ok(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from rsg.bodies.sim import build_scenario

    r, eff, w = await run_chain(kb, monkeypatch, build_scenario("lava_pool_portal_site", 1), CHAIN)
    assert r.handle.planner.d.executive.context_extras["motor_config"].safety == "minimal"  # the pure arm's motor
    assert w.player.dim is Dimension.NETHER and w.player.alive, eff
    results = [e.strip() for e in eff[1:]]
    for op, line in zip(("reread", "find_lava", "build_portal", "light_portal", "enter_portal"), results):
        assert f"{op}" in line and "-> OK" in line, (op, line)
    assert "lava cells recorded around" in results[1] and "build_portal next" in results[1]  # an OK skill says what it did
    assert "frame cast: 10 obsidian" in results[2] and "milestone(portal.frame_cast): VERIFIED" in results[2]
    assert "portal lit at" in results[3]
    assert "dimension(minecraft:the_nether): VERIFIED" in results[4] and "reissued" not in " ".join(results)
    assert {"portal.lava_found", "portal.frame_cast", "portal.lit"} <= set(r.milestones)


async def test_cave_lava_with_a_pixel_hazard_reading_reaches_the_nether(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    r, eff, w = await run_chain(kb, monkeypatch, cave_world(2), [s if s[0][0] != "find_lava" else [("find_lava", "cave=true")] for s in CHAIN], pixel_hazards=True)
    assert w.player.dim is Dimension.NETHER and w.player.alive, eff
    results = [e.strip() for e in eff[1:]]
    assert "-> OK" in results[1] and "landmark_recorded(cave_lava): VERIFIED" in results[1], results[1]
    assert all("-> OK" in x for x in results[2:5]), results


async def test_a_repeated_build_portal_after_the_cast_is_already_done(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The model's retry of a cast frame is ALREADY (milestone credited), never the water gate's REFUSED."""
    from rsg.bodies.sim import build_scenario

    stages = [[("find_lava", "")], [("build_portal", "")], [("build_portal", "")]]
    r, eff, w = await run_chain(kb, monkeypatch, build_scenario("lava_pool_portal_site", 3), stages)
    assert "build_portal -> OK" in eff[2], eff[2]
    assert "build_portal -> ALREADY" in eff[3] and "REFUSED" not in eff[3], eff[3]


async def test_live_s2_bank_pool_in_the_models_order(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live S2_portal 044242 as the model played it: goto the lava (tol=3) from the bank 3 blocks above the pool, then
    build_portal with no find_lava, light, enter; the kit has two buckets; the hazard reading is the live pixel one.
    On main: goto / walk_bearing stopped at once (motor.lava_ahead), build_portal found no lava."""
    from rsg.bodies.sim.testkit import give

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "motor"))
    from test_walk_toward_pool_below import bank_world

    w = bank_world(81)
    give(w, ("minecraft:bucket", 1), ("minecraft:water_bucket", 1), ("minecraft:dirt", 32), ("minecraft:iron_pickaxe", 1), ("minecraft:flint_and_steel", 1), ("minecraft:cobblestone", 64))
    stages = [[("reread", "fields=inventory")], [("goto", "target=xyz:0.5/68/-9.5 tol=3")], [("build_portal", "")], [("light_portal", "")], [("enter_portal", "")]]
    r, eff, w = await run_chain(kb, monkeypatch, w, stages, pixel_hazards=True)
    assert w.player.dim is Dimension.NETHER and w.player.alive, eff
    results = [e.strip() for e in eff[1:]]
    assert all("-> OK" in x for x in results[:5]), results
