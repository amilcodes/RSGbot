"""The user 2026-10-10: "this should just be written advice for the whole progression of the game and let the model go
from there". commander.route_guide appends the ROUTE GUIDE to the system prompt; commander.tree_deadlines False keeps the
supervisor's deadlines from switching (and locking) the objective tree's route."""

from __future__ import annotations

from types import SimpleNamespace

from rsg.commander.planner import CommanderPlanner
from rsg.commander.tree_hook import TreeHook
from rsg.core.events import DeadlineExpired
from rsg.knowledge.progression import route_guide_text


def test_the_guide_covers_the_whole_route():
    text = route_guide_text()
    for part in ("WOOD", "IRON", "FLINT", "NIGHT AND SHELTER", "LAVA AND THE PORTAL", "THE NETHER", "STRONGHOLD", "THE END"):
        assert part in text, part


def test_the_guide_is_appended_once_when_on():
    p = SimpleNamespace(cfg=SimpleNamespace(route_guide=True), system="SYSTEM", prefix_sha="")
    CommanderPlanner._route_guide_prompt(p)
    CommanderPlanner._route_guide_prompt(p)
    assert p.system.count("ROUTE GUIDE") == 1 and p.system.startswith("SYSTEM")
    off = SimpleNamespace(cfg=SimpleNamespace(route_guide=False), system="SYSTEM", prefix_sha="")
    CommanderPlanner._route_guide_prompt(off)
    assert off.system == "SYSTEM"


def test_deadlines_switch_nothing_when_off():
    lines: list[str] = []
    hook = TreeHook(root_title="t", line=lambda kind, text: lines.append(text))
    hook.deadlines = False
    calls: list[tuple] = []
    hook.tree.on_fallback = lambda *a, **kw: calls.append(a)  # type: ignore[method-assign]
    hook.on_event(DeadlineExpired(deadline_id="portal.surface_lava", phase="portal", threshold=180.0, fallback_id="portal.cave_lava_y10"))
    assert calls == [] and any("advice only" in x for x in lines)
