"""Safety cuts 2026-10-09, item 1: milestone deadlines never force what cannot run, nor anything in the early game.

Live evidence (24 S1 attempts, 2026-10-07..09): the iron deadline forced ``overworld.staircase_down`` with no
pickaxe 8 times (25 ``overworld.no_tool`` failures, 8 loop replans), the structure box switched the route 13
times and dusk forced ``survival.sleep_or_seal_in`` twice, all before a stone pickaxe existed.
"""

from rsg.core.events import DeadlineExpired, FallbackTriggered
from rsg.core.knowledge import FallbackKind
from rsg.core.units import Dimension
from rsg.supervisor import ClockConfig, DeadlineNotForced, DeadlineState, SupervisorConfig
from rsg.supervisor.clock import TICKS_PER_MINUTE
from rsg.supervisor.testing import inventory, make_supervisor, sup_view

M = TICKS_PER_MINUTE
ROUTES = {"overworld_kit": ["overworld.structure_start", "overworld.structureless"]}


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def test_early_game_holds_the_structure_iron_and_dusk_deadlines():
    sup, _bus, sink = make_supervisor(phase_routes=ROUTES)

    def surface(logs):  # S1: a wooden pickaxe, no stone pickaxe yet; one more log per tick keeps the anti-stall quiet
        return dict(dimension=Dimension.OVERWORLD, inventory_snapshot=inventory({"minecraft:oak_log": logs, "minecraft:wooden_pickaxe": 1}))

    sup.tick(sup_view(0, day_time=1000, **surface(1)))
    r2 = sup.tick(sup_view(2 * M, day_time=1000 + 2 * M, **surface(2)))
    r8 = sup.tick(sup_view(8 * M, day_time=1000 + 8 * M, **surface(3)))
    rd = sup.tick(sup_view(8 * M + 20, day_time=12_600, **surface(4)))
    assert not of(sink, DeadlineExpired) and not of(sink, FallbackTriggered)
    assert not (r2.actions or r8.actions or rd.actions) and not sup.actions.pending()
    assert sup.clock.active_routes() == ("overworld.structure_start",)  # no route switch either
    held = of(sink, DeadlineNotForced)
    assert sorted(e.deadline_id for e in held) == ["ow.dusk", "ow.iron_deadline", "ow.structure_box"]
    assert {e.reason for e in held} == {"early_game"}
    states = sup.clock.deadline_states()
    assert states["ow.iron_deadline"] is DeadlineState.ARMED and states["ow.structure_box"] is DeadlineState.ARMED
    sup.tick(sup_view(9 * M, day_time=12_700, **surface(5)))
    assert len(of(sink, DeadlineNotForced)) == 3  # reported once per deadline, not every tick


def test_a_held_deadline_fires_once_a_stone_pickaxe_is_verified():
    sup, _bus, sink = make_supervisor()
    sup.tick(sup_view(8 * M, inventory_snapshot=inventory({"minecraft:oak_log": 3})))
    assert not of(sink, DeadlineExpired)
    r = sup.tick(sup_view(9 * M, inventory_snapshot=inventory({"minecraft:stone_pickaxe": 1, "minecraft:cobblestone": 3})))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.iron_deadline"]
    assert [a.skill for a in r.actions] == ["overworld.staircase_down"]  # feasible now: guarded control may force it


def test_iron_obtained_while_held_satisfies_the_deadline():
    sup, _bus, sink = make_supervisor()
    sup.tick(sup_view(8 * M, inventory_snapshot=inventory({"minecraft:oak_log": 3})))
    sup.tick(sup_view(9 * M, inventory_snapshot=inventory({"minecraft:iron_ore": 1})))
    assert not of(sink, DeadlineExpired)
    assert sup.clock.deadline_states()["ow.iron_deadline"] is DeadlineState.SATISFIED


def test_an_unknown_inventory_is_not_a_verified_pickaxe():
    sup, _bus, sink = make_supervisor()
    sup.tick(sup_view(8 * M))
    assert not of(sink, DeadlineExpired)
    assert [e.deadline_id for e in of(sink, DeadlineNotForced)] == ["ow.iron_deadline"]


def test_a_fallback_skill_whose_needs_fail_is_reported_not_forced():
    # past the early game by the milestone, but the pickaxe is gone: the staircase cannot run
    sup, _bus, sink = make_supervisor()
    r = sup.tick(sup_view(8 * M, inventory_snapshot=inventory({"minecraft:dirt": 3}), reached=["ow.stone_pickaxe"]))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.iron_deadline"]
    assert not r.actions and not sup.actions.pending()
    nf = of(sink, DeadlineNotForced)
    assert len(nf) == 1 and nf[0].reason == "infeasible" and nf[0].skill == "overworld.staircase_down"
    assert "pickaxe" in nf[0].detail


def test_the_cuts_are_config_not_code_paths():
    old = SupervisorConfig(clock=ClockConfig(early_game_deadlines=(), fallback_needs={}))
    sup, _bus, sink = make_supervisor(config=old)
    r = sup.tick(sup_view(8 * M, inventory_snapshot=inventory({"minecraft:oak_log": 3})))
    assert [a.skill for a in r.actions] == ["overworld.staircase_down"]  # the pre-2026-10-09 behaviour
    assert not of(sink, DeadlineNotForced)


def test_every_needs_entry_names_a_skill_fallback():
    sup, _bus, _sink = make_supervisor()
    skills = {f.target for f in sup.table.fallbacks if f.kind is FallbackKind.SKILL}
    assert set(sup.config.clock.fallback_needs) <= skills
    deadlines = {d.id for p in sup.table.phases for d in p.deadlines}
    assert set(sup.config.clock.early_game_deadlines) <= deadlines
