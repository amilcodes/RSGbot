"""The objective-tree hook (flag ``commander.objective_tree``, OFF by default; docs/OBJECTIVE_TREE.md): the TREE
block in NEXT's slot, edit ops on both wire schemas, evidence files, supervisor events, and both policies on the
SimBody with the flag on and off (off: prompts, schemas and packets unchanged)."""

import json
from typing import Any

import pytest

from rsg.commander.config import CommanderConfig, load_config
from rsg.commander.direct_actions import DIRECT_SYSTEM, direct_wire_schema, parse_direct
from rsg.commander.dsl import parse_program, program_wire_schema
from rsg.commander.memory import CommanderMemory
from rsg.commander.packet import PacketBuilder, PacketContext
from rsg.commander.progression import ProgressionHook
from rsg.commander.prompts import COMMANDER_SYSTEM, lint_prefixes, with_tree_ops
from rsg.commander.tree_hook import TreeHook
from rsg.commander.tree_ops import TREE_OPS_PROMPT, parse_tree_ops
from rsg.core.events import DeadlineExpired, FallbackTriggered
from rsg.core.knowledge import estimate_tokens
from rsg.core.units import BlockPos, Vec3
from rsg.knowledge.objective_tree import TREE_MAX_TOKENS
from tests.commander.test_progression_context import BEST, _f3, _view

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

TABLE_F3 = _f3(BlockPos(-1984, 51, 123), "minecraft:crafting_table")


def test_flag_is_off_by_default_and_env_switchable():
    assert CommanderConfig().objective_tree is False
    assert load_config(env={"RSG__COMMANDER__OBJECTIVE_TREE": "1"}).objective_tree is True
    assert load_config(env={"RSG__COMMANDER__JSON": '{"objective_tree": true}'}).objective_tree is True


def test_flag_off_schemas_and_parsers_are_unchanged_and_on_only_adds_the_tree_field():
    for form in ("compact", "typed"):
        off = program_wire_schema(form)
        assert program_wire_schema(form, tree=False) == off and "tree" not in json.dumps(off["properties"].keys().__repr__())
        on = program_wire_schema(form, tree=True)
        assert on["required"] == [*off["required"], "tree"] and {k: v for k, v in on["properties"].items() if k != "tree"} == off["properties"]
    d_off, d_on = direct_wire_schema(), direct_wire_schema(tree=True)
    assert direct_wire_schema(tree=False) == d_off and d_on["required"] == [*d_off["required"], "tree"]
    prog = {"intent": "x", "confidence": 0.5, "escalate": False, "steps": [{"op": "wait", "args": "seconds=1", "budget_s": 3, "serves": "stone_pickaxe.s.open_table"}], "tree": [{"op": "note", "node": "stone_pickaxe", "text": "t"}]}
    off_r = parse_program(prog)
    assert not off_r.ok and any("unknown top-level fields: tree" in e for e in off_r.errors)
    on_r = parse_program(prog, tree=True)
    assert on_r.ok and on_r.program.tree[0].op == "note" and on_r.program.steps[0].serves == "stone_pickaxe.s.open_table"
    ans = {"observation": "o", "plan": "p", "actions": [{"do": "look", "args": "dyaw=5", "why": "w"}], "notes": None, "escalate": False, "tree": [{"op": "choose", "node": "lava_found", "alt": "cave_lava", "why": "w"}, {"op": "explode"}]}
    assert not parse_direct(ans).ok
    a = parse_direct(ans, tree=True)
    assert a.ok and len(a.tree) == 1 and any("unknown op" in w for w in a.warnings)  # a bad op is dropped, never an error
    assert with_tree_ops(COMMANDER_SYSTEM).startswith(COMMANDER_SYSTEM) and with_tree_ops(DIRECT_SYSTEM).endswith(TREE_OPS_PROMPT)
    assert estimate_tokens(TREE_OPS_PROMPT) <= 300  # ~3.5 chars per token (conservative): about 250 real tokens and lint_prefixes()["tree_ops"] == []


def test_parse_tree_ops_shapes():
    ops, w = parse_tree_ops([{"op": "order", "parent": "overworld_kit", "first": ["Flint", 3], "why": None}, {"op": "note", "node": "a b"}, "x", {"op": "split", "node": "stone_pickaxe", "template": "manual_grid"}])
    assert [o.op for o in ops] == ["order", "split"] and ops[0].first == ("flint",) and len(w) == 2
    assert parse_tree_ops(None) == ((), []) and parse_tree_ops({"op": "note"})[0] == ()


def test_packet_gets_tree_in_nexts_slot_and_flag_off_packet_is_unchanged():
    hook = TreeHook()
    ctx = PacketContext(segment="FULL", f3=lambda: TABLE_F3, next_text=hook.next_text, next_name="TREE")
    pk = PacketBuilder(ctx).build(_view(BEST), CommanderMemory(goal="to the Nether"), "next", include_image=False)
    names = [b.name for b in pk.blocks]
    assert names.index("TREE") == names.index("MEMORY") + 1 and "NEXT" not in names
    tree = next(b.text for b in pk.blocks if b.name == "TREE")
    assert tree.startswith("TREE (code-kept") and "path: run > overworld_kit 5/19" in tree and estimate_tokens(tree) <= TREE_MAX_TOKENS
    # the default context (flag off) builds exactly what it built before: NEXT from the progression hook, or nothing
    a = PacketBuilder(PacketContext(segment="FULL", f3=lambda: TABLE_F3)).build(_view(BEST), CommanderMemory(goal="g"), "next", include_image=False)
    assert [b.name for b in a.blocks if b.name in ("NEXT", "TREE")] == []
    ph = ProgressionHook()
    b = PacketBuilder(PacketContext(segment="FULL", f3=lambda: TABLE_F3, next_text=ph.next_text)).build(_view(BEST), CommanderMemory(goal="g"), "next", include_image=False)
    assert [x.name for x in b.blocks if x.name in ("NEXT", "TREE")] == ["NEXT"]


def test_unverified_landmarks_never_complete_a_tree_node():
    kit = dict(BEST, **{"minecraft:stone_pickaxe": 1, "minecraft:bucket": 1, "minecraft:iron_ingot": 5, "minecraft:flint_and_steel": 1})
    mem = CommanderMemory()
    mem.upsert_landmark("lava", -1990, 48, 120, "minecraft:overworld", verified=False, igt_s=800.0, source="auto")
    hook, ph = TreeHook(), ProgressionHook()
    hook.next_text(_view(kit, pos=Vec3(-1982.5, 50.0, 123.5)), TABLE_F3.value, mem)
    ph.next_text(_view(kit, pos=Vec3(-1982.5, 50.0, 123.5)), TABLE_F3.value, mem)
    assert "lava_found" in ph.achieved  # NEXT keeps its looser landmark rule
    assert "lava_found" not in hook.tree.done_milestones()
    mem.upsert_landmark("lava", -1990, 48, 120, "minecraft:overworld", verified=True, igt_s=810.0, source="auto")
    hook.next_text(_view(kit, pos=Vec3(-1982.5, 50.0, 123.5), tick=900 * 20), TABLE_F3.value, mem)
    assert "lava_found" in hook.tree.done_milestones() and hook.tree.node("lava_found").evidence_kind == "landmark"


def test_results_ops_events_and_evidence_files(tmp_path):
    rows: list[dict[str, Any]] = []
    lines: list[str] = []
    hook = TreeHook(out_dir=lambda: tmp_path, jsonl=rows.append, line=lambda tag, text: lines.append(f"{tag} {text}"))
    mem = CommanderMemory()
    hook.next_text(_view(BEST), TABLE_F3.value, mem)
    assert (tmp_path / "tree.json").exists()
    d = json.loads((tmp_path / "tree.json").read_text())
    assert d["active_leaf"] == "stone_pickaxe" and set(d["sources_sha256"]) >= {"progression.yaml", "phases.yaml"}
    # an OK aiming primitive does not spend the attempt budget; failures do
    for _ in range(5):
        hook.charge_actions(["look", "move"], "prims", "OK")
    assert "stuck" not in hook.tree.node("stone_pickaxe").flags and hook.tree.node("stone_pickaxe").ok == 5
    for i in range(3):
        hook.charge_actions(["craft_item"], "prims", "FAILED", "motor.screen_unreadable")
        hook.next_text(_view(BEST, tick=(900 + i) * 20), TABLE_F3.value, mem)
    assert "stuck" in hook.tree.node("stone_pickaxe").flags and hook.want_opus().startswith("tree node stone_pickaxe stuck")
    hook.charge_actions(["craft_item"], "skill", "FAILED", "interrupted (replan:death)")  # neutral
    assert hook.tree.node("stone_pickaxe").failed == 3
    res = hook.apply_ops(parse_tree_ops([{"op": "split", "node": "stone_pickaxe", "template": "manual_grid", "why": "grid"}, {"op": "note", "node": "stone_pickaxe", "text": "at 1 2 3"}])[0], role="commander")
    assert [r.accepted for r in res] == [True, False]
    t = hook.next_text(_view(BEST, tick=910 * 20), TABLE_F3.value, mem)
    assert "ops: split stone_pickaxe manual_grid ok; note stone_pickaxe rejected: landmarks are recorded by code from F3" in t
    assert "ops:" not in hook.next_text(_view(BEST, tick=915 * 20), TABLE_F3.value, mem)  # shown once
    assert any(r["kind"] == "tree_op" and r["op"] == "note" and not r["accepted"] for r in rows) and any(r["kind"] == "tree_status" for r in rows)
    hook.on_event(DeadlineExpired(deadline_id="ow.iron_deadline", phase="overworld_kit", threshold=8.0, fallback_id="ow.staircase_y40_50"))
    assert hook.tree.node("iron_ore").chosen.child == "iron_ore.strip_mine"
    hook.on_event(FallbackTriggered(fallback_id="portal.cave_lava_y10", deadline_id=None, reason="t"))
    assert hook.tree.node("lava_found").chosen.child == "lava_found.cave_lava" and any("route ->" in x for x in lines)
    # one death from the bus event and the death screen
    hook.on_death(920.0, "lava")
    hook.on_death(921.0, "lava")
    assert hook.tree.stats["deaths"] == 1
    s = hook.summary()
    assert (tmp_path / "tree.md").exists() and "tree" in s and s["tree"]["writes"]["tree.md"] >= 1
    assert "**stone_pickaxe**" in (tmp_path / "tree.md").read_text()


def test_phase_card_follows_the_tree_without_a_second_tick():
    from rsg.knowledge import load_cards

    card = load_cards().card("overworld_kit")
    hook = TreeHook()
    mem = CommanderMemory()
    hook.next_text(_view(BEST), TABLE_F3.value, mem)
    d = hook.tree.decision
    a = hook.phase_card(card, _view(BEST), TABLE_F3.value, mem)
    assert "trimmed to the current milestone: stone pickaxe" in a and hook.tree.decision == d


# --- both policies on the SimBody, flag on and off -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _run(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int, out_dir: Any = None) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=90, out_dir=out_dir)


def _rows(out: Any) -> list[dict[str, Any]]:
    rows = []
    for p in out.rglob("commander.jsonl"):
        rows += [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    return rows


async def test_direct_policy_with_the_tree_on_and_off(kb: Any, tmp_path: Any) -> None:
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander

    def ans(tree: Any, *acts: tuple[str, str]) -> dict[str, Any]:
        out = {"observation": "sim", "plan": "t", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}
        if tree is not False:
            out["tree"] = tree
        return out

    def clients(answers: list[Any]) -> tuple[Any, dict[str, Any]]:
        step = ScriptedCommander(answers)
        opus = ScriptedCommander(answers, model="scripted-opus")
        return (step, opus), {"commander": step, "escalation": opus, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}

    on_ans = [ans([{"op": "note", "node": "logs", "text": "trees east of spawn", "alt": None, "template": None, "parent": None, "first": None, "why": None}, {"op": "choose", "node": "logs", "alt": "x"}], ("look", "dyaw=10")), ans(None, ("wait_ticks", "ticks=5"))]
    (s1, o1), cl = clients(on_ans)
    r = await _run(kb, CommanderConfig(provider="scripted", granularity="step", objective_tree=True), cl, 4, out_dir=tmp_path / "on")
    reqs = o1.requests + s1.requests
    assert reqs and all(q.system == with_tree_ops(DIRECT_SYSTEM) for q in reqs)
    assert all(q.output_schema == direct_wire_schema(tree=True) for q in reqs)
    names = [b.name for b in reqs[0].blocks]
    assert "TREE" in names and "NEXT" not in names and names.index("TREE") == names.index("MEMORY") + 1
    trees = [next(b.text for b in q.blocks if b.name == "TREE") for q in reqs]
    assert all(estimate_tokens(t) <= TREE_MAX_TOKENS for t in trees)
    assert any("ops: note logs ok; choose logs x rejected: logs has no alternatives (not an OR node)" in t for t in trees[1:])
    assert "tree" in r.summary.get("progression", {})
    rows = _rows(tmp_path / "on")
    assert any(x.get("kind") == "tree_op" for x in rows) and list((tmp_path / "on").rglob("tree.json")) and list((tmp_path / "on").rglob("tree.md"))
    # flag off: the same system prompt, schema and no TREE / NEXT block
    (s2, o2), cl = clients([ans(False, ("look", "dyaw=10")), ans(False, ("wait_ticks", "ticks=5"))])
    await _run(kb, CommanderConfig(provider="scripted", granularity="step"), cl, 3)
    reqs = o2.requests + s2.requests
    assert reqs and all(q.system == DIRECT_SYSTEM and q.output_schema == direct_wire_schema() for q in reqs)
    assert not any(b.name in ("TREE", "NEXT") for q in reqs for b in q.blocks)


async def test_the_tree_expands_over_the_runs_goal_graph(kb: Any, monkeypatch: Any) -> None:
    """The tree reads the run's KnowledgeBase graph (the supervisor's facts), not GoalGraph.default() (cleanup B-8)."""
    import rsg.commander.tree_hook as th
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander, program
    from rsg.knowledge.goal_graph import GoalGraph

    made: list[Any] = []

    class Spy(th.TreeHook):
        def __init__(self, *a: Any, **k: Any) -> None:
            super().__init__(*a, **k)
            made.append(self)

    monkeypatch.setattr(th, "TreeHook", Spy)
    monkeypatch.setattr(GoalGraph, "default", classmethod(lambda cls: pytest.fail("GoalGraph.default() used")))
    cmd = ScriptedCommander([program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}, intent="idle")])
    cl = {"commander": cmd, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    await _run(kb, CommanderConfig(provider="scripted", escalation=None, objective_tree=True), cl, 2)
    assert made and all(h.graph is kb[1].graph for h in made)


async def test_commander_program_policy_with_the_tree_on_and_off(kb: Any, tmp_path: Any) -> None:
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander, program

    def mk(tree: bool) -> Any:
        p = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip", "serves": "logs" if tree else None}, intent="idle")
        if tree:
            p["tree"] = [{"op": "order", "parent": "overworld_kit", "first": ["flint"], "why": "gravel first"}]
        return ScriptedCommander([p])

    on, off, nxt = mk(True), mk(False), mk(False)
    base = dict(provider="scripted", escalation=None)
    cl = {"critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await _run(kb, CommanderConfig(**base, objective_tree=True), {"commander": on, **cl}, 3, out_dir=tmp_path / "on")
    await _run(kb, CommanderConfig(**base), {"commander": off, **cl}, 3)
    await _run(kb, CommanderConfig(**base, progression_context=True), {"commander": nxt, **cl}, 3)
    assert on.requests[0].system == with_tree_ops(COMMANDER_SYSTEM) and on.requests[0].output_schema == program_wire_schema("compact", tree=True)
    assert "TREE" in [b.name for b in on.requests[0].blocks]
    assert off.requests[0].system == nxt.requests[0].system == COMMANDER_SYSTEM
    assert off.requests[0].output_schema == nxt.requests[0].output_schema == program_wire_schema("compact")
    assert not any(b.name in ("TREE", "NEXT") for b in off.requests[0].blocks) and "NEXT" in [b.name for b in nxt.requests[0].blocks]
    rows = _rows(tmp_path / "on")
    assert any(x.get("kind") == "tree_op" and x.get("op") == "order" for x in rows)
    assert r.summary["progression"]["tree"]["ops_accepted"] + r.summary["progression"]["tree"]["ops_rejected"] >= 1
    assert r.summary.get("invalid_programs", 0) == 0  # the tree field and a node id in serves never cost a repair


def test_a_clockless_bus_death_and_the_death_screen_are_one_death():
    """Review 2026-10-07: the bus path reads IGT 0.0 when the clock is unknown, which defeated the 10 s dedupe."""
    hook = TreeHook()
    hook.next_text(_view(BEST), TABLE_F3.value, CommanderMemory())
    hook.on_death(0.0, "lava")
    hook.on_death(921.0, "lava")
    assert hook.tree.stats["deaths"] == 1 and hook.tree.node("stone_pickaxe").failed == 1
