"""``commander.survey`` (the DSL's look_around) through the instant sweep.

Live S1 2026-10-07 (attempt 162022, 832.8 s): "commander.survey failed 2x (core.timeout tick budget
160 exceeded)": each of the 8 views was a closed-loop look plus a capture, ~1 s each. With a quick-view
port (practice mod input + frames) the survey turns and grabs all views first and reads F3 afterwards,
in a fraction of a second and almost no game ticks; the frames are kept for the contact sheet.
"""

from __future__ import annotations

from typing import Any

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import flat_world
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.knowledge.facts import load_fact_base
from rsg.motor.sweep import QUICK_VIEWS_EXTRA


class Port:
    def __init__(self, h: SimHarness) -> None:
        self.h = h
        self.views: list[tuple[float, float]] = []
        self.reads = 0

    async def view(self, dyaw: float, dpitch: float) -> Any:
        self.views.append((round(dyaw, 1), round(dpitch, 1)))
        return f"frame{len(self.views)}"

    async def read(self, frame: Any, channels: Any) -> Any:
        self.reads += 1
        return await self.h.body.capture()


async def test_an_eight_view_survey_is_one_sweep_and_keeps_its_frames():
    from rsg.commander.macros import install_commander_skills
    from rsg.runner.registry import build_skill_registry

    reg = build_skill_registry()
    install_commander_skills(reg)
    h = await SimHarness.create(flat_world(seed=2), tier=TimingTier.PAUSE)
    h.facts = load_fact_base()
    port = Port(h)
    store: dict[str, Any] = {}
    t0 = h.world.tick
    out = await h.run_skill(reg.get("commander.survey"), {"views": 8, "pitch": 10.0}, tick_budget=160, **{QUICK_VIEWS_EXTRA: port, "commander.survey": store})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert len(port.views) == 8 and port.reads == 8
    assert port.views[1:] == [(45.0, 0.0)] * 7
    assert store["frames"] == [f"frame{i}" for i in range(1, 9)] and len(store["yaws"]) == 8
    assert h.world.tick - t0 < 20  # no closed-loop look per view
