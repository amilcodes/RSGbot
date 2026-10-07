"""The progression context (flag ``commander.progression_context``, OFF by default): the NEXT block in
the shared packet, auto-landmarks in CommanderMemory, the skill record, and the phase card trimmed to
the current milestone, for both the Commander (program) and the Direct (per-step) policy."""

from typing import Any

import pytest

from rsg.commander.config import CommanderConfig, load_config
from rsg.commander.direct_actions import DIRECT_SYSTEM
from rsg.commander.memory import CommanderMemory
from rsg.commander.packet import PacketBuilder, PacketContext
from rsg.commander.progression import ProgressionHook, block_kind, note_actions
from rsg.commander.prompts import COMMANDER_SYSTEM
from rsg.commander.memory import Spot
from rsg.core.knowledge import estimate_tokens
from rsg.core.observation import F3Readout, HudState, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.gates.testing import inventory
from rsg.knowledge.progression import NEXT_MAX_TOKENS
from rsg.supervisor.testing import sup_view

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _view(inv: dict[str, int], *, pos=Vec3(-1982.5, 50.0, 123.5), tick: int = 891 * 20, day_time: int | None = 17816, **kw: Any):
    base = dict(phase="overworld_kit", position=pos, dimension=Dimension.OVERWORLD, facing=Facing(90.0, 20.0), hud=HudState(health=20.0, hunger=20), inventory_snapshot=inventory(inv))
    base.update(kw)
    return sup_view(tick, day_time=day_time, **base)


def _f3(target: BlockPos | None, block_id: str | None, **kw: Any):
    return Reading.ok(F3Readout(targeted_block=target, targeted_block_id=block_id, biome="minecraft:tall_birch_forest", light_sky=0, **kw), provenance=Provenance.SIM, stamp=Stamp(tick=0, wall=0.0), source="t")


BEST = {"minecraft:birch_log": 3, "minecraft:birch_planks": 3, "minecraft:cobblestone": 22, "minecraft:stick": 2, "minecraft:wooden_pickaxe": 1}


def test_flag_is_off_by_default_and_env_switchable():
    assert CommanderConfig().progression_context is False
    assert load_config(env={"RSG__COMMANDER__PROGRESSION_CONTEXT": "1"}).progression_context is True
    assert load_config(env={"RSG__COMMANDER__JSON": '{"progression_context": true}'}).progression_context is True


def test_packet_gets_next_after_memory_and_the_table_becomes_a_landmark():
    """Best overnight run, decision #76: the crafting table's place lived only in the model's notes."""
    hook = ProgressionHook()
    f3 = _f3(BlockPos(-1984, 51, 123), "minecraft:crafting_table")
    ctx = PacketContext(segment="FULL", f3=lambda: f3, next_text=hook.next_text)
    mem = CommanderMemory(goal="to the Nether")
    pk = PacketBuilder(ctx).build(_view(BEST), mem, "next", include_image=False)
    names = [b.name for b in pk.blocks]
    assert names.index("NEXT") == names.index("MEMORY") + 1
    memory = next(b.text for b in pk.blocks if b.name == "MEMORY")
    assert 'crafting_table "crafting_table" (-1984, 51, 123) minecraft:overworld verified' in memory
    nxt = next(b.text for b in pk.blocks if b.name == "NEXT")
    assert "now: stone pickaxe" in nxt and "(-1984 51 123" in nxt
    assert estimate_tokens(nxt) <= NEXT_MAX_TOKENS
    # flag off: the same builder without the hook has no NEXT block
    off = PacketBuilder(PacketContext(segment="FULL", f3=lambda: f3)).build(_view(BEST), CommanderMemory(), "next", include_image=False)
    assert "NEXT" not in [b.name for b in off.blocks]


def test_station_landmark_is_retired_when_picked_up_or_gone():
    hook = ProgressionHook()
    mem = CommanderMemory()
    hook.observe(_view(BEST), _f3(BlockPos(-1984, 51, 123), "minecraft:crafting_table").value, mem)
    assert [l.kind for l in mem.landmarks.values()] == ["crafting_table"]
    hook.observe(_view(BEST), _f3(BlockPos(-1984, 51, 123), "minecraft:crafting_table").value, mem)
    assert len(mem.landmarks) == 1  # refreshed, not duplicated
    picked = dict(BEST, **{"minecraft:crafting_table": 1})
    hook.observe(_view(picked), _f3(None, None).value, mem)
    assert not mem.landmarks  # mined back next to it: retired
    hook.observe(_view(BEST), _f3(BlockPos(-1984, 51, 123), "minecraft:crafting_table").value, mem)
    hook.observe(_view(BEST), _f3(BlockPos(-1984, 51, 123), "minecraft:air").value, mem)
    assert not mem.landmarks  # the F3 reads that cell as something else now


def test_fluids_and_spotter_sightings_become_landmarks():
    hook = ProgressionHook()
    mem = CommanderMemory()
    hook.observe(_view(BEST), _f3(None, None, targeted_fluid=BlockPos(-1990, 48, 120), targeted_fluid_id="minecraft:lava").value, mem)
    lava = [l for l in mem.landmarks.values() if l.kind == "lava"]
    assert len(lava) == 1 and lava[0].verified and (lava[0].x, lava[0].z) == (-1990, 120)
    mem2 = CommanderMemory()
    mem2.spots["t0"] = Spot("t0", "water pool", 90.0, 0.0, 10.0, 0.9, 0.0)  # yaw 90 = west (-X)
    mem2.spots["t1"] = Spot("t1", "pig", 0.0, 0.0, 5.0, 0.9, 0.0)  # not a resource kind
    hook.observe(_view(BEST), None, mem2)
    (w,) = mem2.landmarks.values()
    assert w.kind == "water" and not w.verified and w.x == pytest.approx(-1992.5) and w.z == pytest.approx(123.5)


def test_upsert_caps_code_landmarks_per_kind():
    mem = CommanderMemory()
    for i in range(5):
        mem.upsert_landmark("gravel", 10.0 * i, 60, 0.0, "minecraft:overworld", verified=True, igt_s=float(i))
    gr = sorted(l.x for l in mem.landmarks.values())
    assert gr == [20.0, 30.0, 40.0]  # the three newest
    assert block_kind("minecraft:red_bed") == "bed" and block_kind("minecraft:stone") is None


def test_skill_record_counts_and_blames_the_named_primitive():
    mem = CommanderMemory()
    mem.note_skill("gather", "VERIFIED")
    mem.note_skill("gather", "FAILED", "overworld.no_source")
    mem.note_skill("gather", "DROPPED")
    assert (mem.skills["gather"].ok, mem.skills["gather"].failed, mem.skills["gather"].last_reason) == (1, 1, "overworld.no_source")
    note_actions(mem, ["use", "wait_ticks", "craft_item"], "FAILED", "motor.screen_unreadable", "craft_item item=minecraft:stone_pickaxe n=1 -> motor.screen_unreadable")
    note_actions(mem, ["inventory", "wait_ticks"], "FAILED", "direct.primitive_error", "something else")
    assert mem.skills["craft_item"].failed == 1 and "use" not in mem.skills
    assert mem.skills["wait_ticks"].failed == 1  # unnamed: the last action
    note_actions(mem, ["look", "move"], "OK")
    assert mem.skills["look"].ok == 1


def test_sticky_progress_clears_on_death():
    hook = ProgressionHook()
    mem = CommanderMemory()
    ore = {"minecraft:stone_pickaxe": 1, "minecraft:iron_ore": 8}
    hook.next_text(_view(ore, pos=Vec3(0, 40, 0)), None, mem)
    assert "iron_ore" in hook.achieved
    t = hook.next_text(_view({"minecraft:stone_pickaxe": 1}, pos=Vec3(0, 40, 0)), None, mem)  # ore in the furnace
    assert "now: 8 iron (ore" not in t
    from rsg.core.observation import DeathInfo

    hook.next_text(_view({}, pos=Vec3(0, 70, 0), death=DeathInfo(dead=True)), None, mem)
    assert not hook.achieved


# --- end to end on the SimBody --------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _run(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=90)


async def test_direct_policy_sees_next_and_a_trimmed_card_with_the_same_system_prompt(kb: Any) -> None:
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander

    def ans(*acts: tuple[str, str]) -> dict[str, Any]:
        return {"observation": "sim", "plan": "t", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}

    step = ScriptedCommander([ans(("look", "dyaw=10")), ans(("wait_ticks", "ticks=5"))])
    opus = ScriptedCommander([ans(("look", "dyaw=-10"))], model="scripted-opus")
    cl = {"commander": step, "escalation": opus, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await _run(kb, CommanderConfig(provider="scripted", granularity="step", progression_context=True), cl, 4)
    reqs = opus.requests + step.requests
    assert reqs and all(q.system == DIRECT_SYSTEM for q in reqs)  # the cached system prefix is unchanged
    q = reqs[0]
    names = [b.name for b in q.blocks]
    assert names[0] == "PHASE_CARD" and "NEXT" in names
    assert "trimmed to the current milestone" in q.blocks[0].text
    nxt = next(b.text for b in q.blocks if b.name == "NEXT")
    assert nxt.startswith("(code-computed") and "now: " in nxt and estimate_tokens(nxt) <= NEXT_MAX_TOKENS
    assert "progression" in r.summary
    # the trimmed card is stable while the milestone holds (the cache breakpoint stays warm)
    cards = {b.text for qq in reqs for b in qq.blocks if b.name == "PHASE_CARD"}
    assert len(cards) <= 2


async def test_commander_program_policy_gets_the_same_block_and_flag_off_does_not(kb: Any) -> None:
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander, program

    def mk() -> Any:
        return ScriptedCommander([program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}, intent="idle")])

    on, off = mk(), mk()
    base = dict(provider="scripted", escalation=None)
    await _run(kb, CommanderConfig(**base, progression_context=True), {"commander": on, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}, 3)
    await _run(kb, CommanderConfig(**base), {"commander": off, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}, 3)
    assert "NEXT" in [b.name for b in on.requests[0].blocks]
    assert "NEXT" not in [b.name for b in off.requests[0].blocks]
    assert "trimmed" not in off.requests[0].blocks[0].text
    assert on.requests[0].system == off.requests[0].system == COMMANDER_SYSTEM


# --- adversarial review 2026-10-07 ----------------------------------------------------------------------------------


def test_a_broken_stone_pickaxe_is_rebuilt_after_repeated_misses():
    hook = ProgressionHook()
    mem = CommanderMemory()
    kit = {"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1, "minecraft:cobblestone": 20, "minecraft:oak_planks": 6, "minecraft:stick": 4}
    hook.next_text(_view(kit, pos=Vec3(0, 40, 0)), None, mem)
    assert "stone_pickaxe" in hook.achieved
    broken = {k: v for k, v in kit.items() if k != "minecraft:stone_pickaxe"}
    for _ in range(2):  # one or two misreads are not a loss
        t = hook.next_text(_view(broken, pos=Vec3(0, 40, 0)), None, mem)
        assert "stone_pickaxe" in hook.achieved and "now: stone pickaxe" not in t
    t = hook.next_text(_view(broken, pos=Vec3(0, 40, 0)), None, mem)
    assert "stone_pickaxe" not in hook.achieved and "now: stone pickaxe" in t
    # a read with the pickaxe back resets the count
    hook.next_text(_view(kit, pos=Vec3(0, 40, 0)), None, mem)
    hook.next_text(_view(broken, pos=Vec3(0, 40, 0)), None, mem)
    assert "stone_pickaxe" in hook.achieved


def test_death_event_clears_progress_even_without_a_death_screen_packet():
    hook = ProgressionHook()
    mem = CommanderMemory()
    hook.next_text(_view({"minecraft:stone_pickaxe": 1, "minecraft:iron_ore": 8}, pos=Vec3(0, 40, 0)), None, mem)
    assert "iron_ore" in hook.achieved
    hook.on_death(891.0)  # the planner's Death handler: the respawn came before the next packet
    t = hook.next_text(_view({}, pos=Vec3(0, 70, 0)), None, mem)
    assert "now: 3+ logs" in t and "a death recovery goes first" in t


def test_auto_landmarks_never_lock_out_the_coordinate_book():
    from types import SimpleNamespace as NS

    mem = CommanderMemory()
    for i in range(32):
        mem.add_landmark("gravel", "gravel", float(i), 60.0, 0.0, "minecraft:overworld", verified=True, source="auto", igt_s=float(i))
    entry = NS(entry_id="e1", status=NS(value="active"), kind=NS(value="portal"), pos=NS(x=500.0, y=64.0, z=500.0), dimension=NS(value="minecraft:overworld"))
    assert mem.sync_coords([entry], 100.0)  # the oldest auto entry made room
    assert len(mem.landmarks) == 32 and any(l.source == "coordinate_book" for l in mem.landmarks.values())
    assert not any(l.x == 0.0 and l.kind == "gravel" for l in mem.landmarks.values())


def test_phase_card_keeps_its_milestone_while_the_inventory_is_unread():
    from rsg.knowledge import load_cards

    card = load_cards().card("overworld_kit")
    hook = ProgressionHook()
    mem = CommanderMemory()
    a = hook.phase_card(card, _view(BEST), None, mem)
    assert "trimmed to the current milestone: stone pickaxe" in a
    b = hook.phase_card(card, _view(BEST, inventory_snapshot=None), None, mem)
    assert b == a  # the cached block does not flap to the whole card for one unread inventory


def test_interrupted_actions_are_not_charged_to_the_skill_record():
    mem = CommanderMemory()
    mem.note_skill("craft_item", "FAILED", "interrupted (replan:supervisor_interrupt)")
    note_actions(mem, ["craft_item"], "FAILED", "interrupted (lan:supervisor_interrupt)", "craft_item -> x")
    assert "craft_item" not in mem.skills
    mem.note_skill("craft_item", "FAILED", "motor.screen_unreadable")
    assert mem.skills["craft_item"].failed == 1
