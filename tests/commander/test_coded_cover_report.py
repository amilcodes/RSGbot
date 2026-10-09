"""A coded pick in the model's place is bounded to its goal and reported with its result (2026-10-08 [early-fixes] FIX-3).

Pre-existing gap (flags off): in guarded control the coded scheduler's picks (a provider error's one-off pick, the
backoff, a takeover, the rest of an attempt) ran silently; the sim eval's Direct v2 run never heard that a 500 s
exit-gate kit had mined 80+ cobblestone and worn out its only pickaxe. Now:

* the CommanderArbiter's coded branch picks through ``CodedScheduler.decide_covering`` (bounded params and budget);
* the outcome comes back to the model as a ``CODED in your place (...)`` line: in Direct v2's EFFECTS, Direct v1's
  action history and the Commander's MEMORY step log.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.arbiter.base import CallBuilder
from rsg.arbiter.coded import CodedScheduler
from rsg.arbiter.testing import registry
from rsg.commander.arbiter import CommanderArbiter
from rsg.commander.memory import CommanderMemory
from rsg.commander.planner import CommanderPlanner
from rsg.commander.testing import FakeSessionScript, content_text
from rsg.core.directive import ObjectiveSpec
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.ledger import InventoryItem, InventorySnapshot
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.arbiter.testing import directive
from rsg.skills.overworld.kit import CRAFT_KIT, GATHER
from rsg.supervisor.testing import sup_view

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

COBBLE = "minecraft:cobblestone"


def _inv(*items: tuple[str, int]) -> InventorySnapshot:
    return InventorySnapshot(items=tuple(InventoryItem(item=i, count=n, verified_at=Stamp(tick=0, wall=0.0), provenance=Provenance.SIM) for i, n in items), known=True)


def _view(tick: int, *items: tuple[str, int]) -> Any:
    return sup_view(tick, phase="overworld_kit", position=Vec3(0, 64, 0), dimension=Dimension.OVERWORLD).evolve(inventory=_inv(*items))


class _Planner:
    """The planner side the CommanderArbiter talks to, with the real coded-report methods of CommanderPlanner."""

    note_coded_issued = CommanderPlanner.note_coded_issued
    note_coded_outcome = CommanderPlanner.note_coded_outcome
    _report_coded = CommanderPlanner._report_coded
    _coded_state = CommanderPlanner._coded_state
    _coded_effects = staticmethod(CommanderPlanner._coded_effects)

    def __init__(self) -> None:
        self.mode, self.replan, self.coded_once = "commander", None, False
        self.stats: dict[str, Any] = {"coded_decisions": 0}
        self.coded_calls: dict[str, Any] = {}
        self.memory = CommanderMemory()
        self.program_no, self.idx = 3, 0
        self.lines: list[tuple[str, str]] = []
        self.outcomes: list[Any] = []

    def want(self) -> str:
        return "coded_takeover"

    def line(self, tag: str, text: str) -> None:
        self.lines.append((tag, text))

    def on_outcome(self, outcome: Any, view: Any) -> None:
        self.outcomes.append(outcome)


async def test_the_takeover_pick_is_bounded_and_its_result_lands_in_the_memory_step_log() -> None:
    p = _Planner()
    coded = CodedScheduler(calls=CallBuilder(registry=registry(CRAFT_KIT.spec, GATHER.spec)))
    arb = CommanderArbiter(p, coded=coded)
    goal = directive(objectives=[ObjectiveSpec(kind="skill", target="overworld.gather", params={"item": COBBLE, "count": 6}, priority=10)])
    opts = OptionSet(view_seq=1, stage_epoch=0, phase="overworld_kit", offered=(OfferedOption(skill="overworld.craft_kit", summary="kit", score=1.5),))
    v0 = _view(2000, ("minecraft:wooden_pickaxe", 1), (COBBLE, 2))
    d = await arb.choose(v0, goal, opts)
    # old: {items: None} (the whole exit-gate kit, 64 cobblestone) on a 12000-tick budget
    assert d.call.skill == "overworld.craft_kit" and d.call.params["items"] == {COBBLE: 8} and d.call.tick_budget == 2400
    assert "coded_fallback:coded_takeover" in (d.rationale or "") and d.call.call_id in p.coded_calls
    v1 = _view(4400, ("minecraft:wooden_pickaxe", 1), (COBBLE, 8))
    arb.record_outcome(Outcome.failed(d.call, "core.timeout", "tick budget 2400 exceeded"), v1)
    assert not p.coded_calls and p.outcomes  # reported once; the planner still sees the outcome as before
    step = p.memory.steps[-1].line()
    assert step.startswith("P3.1 CODED overworld.craft_kit items=cobblestone:8") and "-> FAILED (core.timeout)" in step, step
    assert "inventory cobblestone +6" in step and "120.0s IGT" in step, step
    tag, text = p.lines[-1]
    assert tag == "CODED" and text.startswith("CODED in your place (coded_takeover): overworld.craft_kit") and "bounded: targets = the covered goal" in text


async def test_a_coded_pick_in_direct_v2_shows_in_the_next_effects(frames_v2: None) -> None:
    """Two invalid answers (the repair turn too): the coded scheduler picks this cycle; the next step's EFFECTS say
    what it ran, how it ended and how it was bounded."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    from test_direct2 import ans2, cfg2, clients2, run2  # noqa: E402

    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    kb = (s, KnowledgeBase.load(s))
    bad = ("move", "keys=forward,back ticks=5")
    script = FakeSessionScript([ans2(bad), ans2(bad), ans2(("wait_ticks", "ticks=2")), ans2(("wait_ticks", "ticks=2"))])
    r = await run2(kb, cfg2(), clients2(script), 6)
    turns = [content_text(t) for t in script.sessions[0].turns]
    assert turns[1].startswith("REPAIR")
    eff = turns[2].split("EFFECTS of your last actions (measured by code):", 1)[1].split("\n\n", 1)[0]
    assert "CODED in your place (coded_once): overworld.craft_kit items=wooden_pickaxe:1" in eff, eff
    assert "bounded: targets = the next tool wooden_pickaxe" in eff and "budget 12000 -> 2400 ticks" in eff, eff
    assert r.summary.get("coded_reports") == 1


@pytest.fixture
def frames_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    import numpy as np

    from rsg.commander import direct2 as mod

    px = np.random.default_rng(0).integers(0, 255, size=(720, 1280, 3), dtype=np.uint8)
    orig = mod.Direct2Planner.__init__

    def init(self: Any, *a: Any, **k: Any) -> None:
        orig(self, *a, **k)
        self.builder.ctx.frame = lambda: (px, 0.0)

    monkeypatch.setattr(mod.Direct2Planner, "__init__", init)
