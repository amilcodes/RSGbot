"""CommanderArbiter: the planned call with guards, gate-blocked steps, coded tiers (docs/COMMANDER.md 6.2)."""

from rsg.arbiter.base import CallBuilder
from rsg.arbiter.coded import CodedScheduler
from rsg.commander.arbiter import CommanderArbiter
from rsg.commander.compile import PlannedCall, StepPlan
from rsg.commander.dsl import Step
from rsg.commander.planner import Ticket
from rsg.core.arbiter import ArbiterStatus
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.predicates import PredicateSpec
from rsg.core.units import Dimension, Vec3
from rsg.supervisor.testing import sup_view


class StubPlanner:
    def __init__(self, want):
        self._want = want
        self.mode = "commander"
        self.replan = None
        self.coded_once = False
        self.issued = []
        self.blocked = []
        self.not_offered = []
        self.suspended = 0
        self.stats = {"coded_decisions": 0}
        self.outcomes = []

    def want(self):
        return self._want

    def on_issued(self, cid):
        self.issued.append(cid)

    def gate_blocked(self, skill, gates):
        self.blocked.append((skill, tuple(gates)))

    def not_offered_now(self, skill):
        self.not_offered.append(skill)

    def note_suspended(self, view):
        self.suspended += 1

    def on_outcome(self, outcome, view):
        self.outcomes.append(outcome)


def ticket():
    plan = StepPlan(uid="u1", step=Step(op="gather", args={}, budget_s=60), calls=[PlannedCall("overworld.gather", {"item": "minecraft:oak_log", "count": 3})], guards=(), expects=(), budget_ticks=1200, risky=False, critic_model=None, target=None, cell="-", stationary=True)
    aborts = (PredicateSpec(name="commander.interrupt", args={"step": "u1"}), PredicateSpec(name="commander.no_progress", args={"step": "u1", "seconds": 20, "blocks": 1, "mode": "count", "item": "minecraft:oak_log"}))
    return Ticket(plan, plan.calls[0], 900, aborts, "commander", "P1.1/1 gather")


def opts(offered=("overworld.gather", "overworld.walk_to"), removed=()):
    return OptionSet(view_seq=1, stage_epoch=0, phase="overworld_kit", offered=tuple(OfferedOption(skill=s, summary=s, score=1.0) for s in offered), removed=tuple(removed))


def view():
    return sup_view(100, phase="overworld_kit", position=Vec3(0, 64, 0), dimension=Dimension.OVERWORLD)


async def test_issues_the_planned_call_with_guards_first():
    p = StubPlanner(ticket())
    arb = CommanderArbiter(p, coded=CodedScheduler(calls=CallBuilder()))
    d = await arb.choose(view(), None, opts())
    assert d.status is ArbiterStatus.OK and d.call.skill == "overworld.gather"
    assert d.call.tick_budget == 900 and d.call.params["count"] == 3
    names = [a.name for a in d.call.abort_conditions]
    assert names[:2] == ["commander.interrupt", "commander.no_progress"] and "core.dead" in names
    assert p.issued == [d.call.call_id] and d.model_id == "commander:commander"
    assert d.rationale.startswith("tier=commander")


async def test_a_gate_removed_step_is_blocked_and_replanned():
    p = StubPlanner(ticket())
    arb = CommanderArbiter(p, coded=CodedScheduler(calls=CallBuilder()))
    d = await arb.choose(view(), None, opts(offered=("overworld.walk_to",), removed=(("overworld.gather", "gate.lava.margin"),)))
    assert d.status is ArbiterStatus.NO_OPTION and p.blocked == [("overworld.gather", ("gate.lava.margin",))]
    d2 = await arb.choose(view(), None, opts(offered=("overworld.walk_to",)))
    assert d2.status is ArbiterStatus.NO_OPTION and p.not_offered == ["overworld.gather"]


async def test_coded_tiers_when_the_planner_says_so():
    p = StubPlanner("coded_once")
    arb = CommanderArbiter(p, coded=CodedScheduler(calls=CallBuilder()))
    d = await arb.choose(view(), None, opts())
    assert d.status is ArbiterStatus.OK and "coded_fallback:coded_once" in (d.rationale or "")
    assert p.stats["coded_decisions"] == 1 and not p.issued
