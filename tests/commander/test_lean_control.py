"""The user 2026-10-11: "strip the skills ... lean pure model control". Direct2Config.lean: the action menu is the basic
actions only (no skill routine is offered, parsed or described), the prompt says nothing protects the player, and the
arbiter never picks a coded skill in the model's place."""

from __future__ import annotations

import math

from rsg.commander.direct2_actions import DIRECT2_LEAN_SYSTEM, LEAN_ACTIONS, direct2_wire_schema, parse_direct2


def _answer(do: str, args: str = "") -> dict:
    return {"observation": "", "reasoning": "", "plan": "", "actions": [{"do": do, "args": args, "why": ""}], "notes": None, "summary": None}


def test_the_lean_menu_has_no_skill_routines():
    # tunnel joined the menu 2026-10-16 as a checked compound action like bridge and pillar (Fable run 6 dug by hand at ~2
    # blocks per decision); the routines below plan for the model and stay out
    for skill in ("build_portal", "find_lava", "mine_down", "goto", "walk_bearing", "craft", "gather", "clear_path_to"):
        assert skill not in LEAN_ACTIONS
        assert parse_direct2(_answer(skill), actions=LEAN_ACTIONS).errors
    assert direct2_wire_schema(actions=LEAN_ACTIONS)["properties"]["actions"]["items"]["properties"]["do"]["enum"] == list(LEAN_ACTIONS)
    ok = parse_direct2(_answer("move", "keys=forward ticks=20"), actions=LEAN_ACTIONS)
    assert not ok.errors and ok.actions[0].do == "move"


def test_the_lean_prompt_promises_no_protection():
    actions = DIRECT2_LEAN_SYSTEM.split("ACTIONS (")[1].split("Targets:")[0]
    assert "Code owns safety" not in DIRECT2_LEAN_SYSTEM and "Nothing protects you" in DIRECT2_LEAN_SYSTEM
    assert "refuses" not in actions and "build_portal(" not in DIRECT2_LEAN_SYSTEM


async def test_a_crouched_move_brakes_before_sneak_lets_go_and_the_mode_persists():
    """Live 2026-10-11: sneak released together with forward let the slide carry the player off a Nether ledge."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import SNEAK_BRAKE_TICKS, DirectPrims, PrimAction, PrimsParams

    sets: list = []
    waits: list[int] = []

    class MC:
        no_safety = True

        def __init__(self):
            self.keys = None

        async def set_keys(self, k):
            sets.append(k)

        async def wait(self, n):
            waits.append(n)

        async def snap_motor(self):
            return SimpleNamespace(health=20.0)

        class _Hold:
            def __init__(self, outer, k):
                self.outer, self.k = outer, k

            async def __aenter__(self):
                sets.append(self.k)

            async def __aexit__(self, *a):
                return False

        def holding(self, k):
            return MC._Hold(self, k)

    clock = SimpleNamespace(igt_ticks=lambda: 0)
    ctx = SimpleNamespace(clock=clock, body=None, call=SimpleNamespace(skill="direct.prims"), cancel_requested=lambda: False)
    skill = DirectPrims.__new__(DirectPrims)
    hp = {"sneak": True, "ref": 20.0}
    p = PrimsParams(actions=[PrimAction(do="move", keys=("forward",), ticks=5)], sneak_mode=True)
    import rsg.commander.direct_skill as ds

    async def no_abort(_ctx):
        return None

    ds_poll, ds.poll_aborts = ds.poll_aborts, no_abort
    try:
        await skill._one(ctx, MC(), PrimAction(do="move", keys=("forward",), ticks=5), p, hp)
    finally:
        ds.poll_aborts = ds_poll
    assert sets[0].forward and sets[0].sneak  # the mode crouched a plain move
    assert sets[-1].sneak and not sets[-1].forward and waits[-1] == SNEAK_BRAKE_TICKS
    # the brake leaves no drift: crouched walking speed decayed by ground friction is under vanilla's zeroing cutoff (live
    # 2026-10-22: 3 ticks left ~0.01 a tick, and a screen opening, which lets go of the crouch, slid the player off an edge)
    assert 0.065 * 0.546 ** SNEAK_BRAKE_TICKS < 0.003
    await skill._one(ctx, MC(), PrimAction(do="sneak", on=False), p, hp)
    assert hp["sneak"] is False


async def test_pillar_climbs_one_block_per_jump_in_the_sim():
    """Live 2026-10-11: jump + use batches placed about half the time; pillar places on the tick the feet clear a block."""
    from rsg.bodies.sim import SimHarness
    from rsg.bodies.sim.testkit import flat_world, give
    from rsg.commander.direct_skill import install_direct_skills
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.ruleset import TimingTier
    from rsg.core.skill import SkillRegistry
    from rsg.knowledge.facts import load_fact_base
    from rsg.motor import register_motor_skills

    w = flat_world(seed=3)
    give(w, ("minecraft:cobblestone", 16))
    h = await SimHarness.create(w, tier=TimingTier.PAUSE)
    h.facts = load_fact_base()
    reg = SkillRegistry()
    register_motor_skills(reg)
    install_direct_skills(reg)
    y0 = w.player.y
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "pillar", "n": 3}], "hazard_gate": False})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - (y0 + 3.0)) < 0.05, (y0, w.player.y)


async def _sim_direct(w):
    from rsg.bodies.sim import SimHarness
    from rsg.commander.direct_skill import install_direct_skills
    from rsg.core.ruleset import TimingTier
    from rsg.core.skill import SkillRegistry
    from rsg.knowledge.facts import load_fact_base
    from rsg.motor import register_motor_skills

    h = await SimHarness.create(w, tier=TimingTier.PAUSE)
    h.facts = load_fact_base()
    reg = SkillRegistry()
    register_motor_skills(reg)
    install_direct_skills(reg)
    return h, reg


async def test_bridge_builds_a_straight_crouched_bridge_over_a_pit_in_the_sim():
    """The user 2026-10-15 ("it could just bridge for a while fairly safely"): one bridge action replaces ~5 decisions per
    block. Facing a pit, bridge n=4 places 4 blocks in a line at floor height and the player never drops."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=3)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")  # a pit from z=3 on; the floor top is y=70
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)  # facing the pit (south, +Z), a block and a half from the edge
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 4}], "hazard_gate": False})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    row = [w.block_name(w.player.dim, 0, 69, z) for z in range(2, 8)]
    assert row[1:5] == ["minecraft:cobblestone"] * 4 and row[5] == "minecraft:air", row
    assert abs(w.player.y - 70.0) < 0.01 and 6.0 < w.player.z < 6.4  # at the new edge (the sim body has no pinned crouch)
    assert "bridge: 4 blocks placed" in (out.detail or "")


async def test_a_hit_that_knocks_the_player_up_on_a_bridge_says_get_off_it_in_the_sim():
    """Live 2026-10-27 EC2 i1: an arrow lifted the feet 42.0 -> 42.6 mid-bridge over the lava sea; the bridge said 'feet
    went down', the pilot stood on it to turn and block, and the next hit knocked it into the lava (its second such death
    that night). A knock-up now says UNDER FIRE and the way off."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=3)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    lifted = [0]
    real_step = w.step

    def step() -> None:
        real_step()
        if w.block_name(w.player.dim, 0, 69, 4) == "minecraft:cobblestone" and lifted[0] < 40:  # after the second block
            lifted[0] += 1
            w.player.y, w.player.vy = 70.6, 0.0  # an arrow's knock-up, held in the air through the next read

    w.step = step  # type: ignore[method-assign]
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 6}], "hazard_gate": False})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.bridge_knocked", (out.reason, out.detail)
    assert "UNDER FIRE ON AN OPEN BRIDGE" in (out.detail or "") and "walk forward at yaw" in (out.detail or ""), out.detail


async def test_a_bridge_is_refused_while_a_ghast_is_heard_and_stops_when_one_starts_in_the_sim(monkeypatch):
    """Live 2026-10-27 EC2 i1: three deaths in four hours knocked off bridges over the lava sea, two by ghast fireballs."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.commander import direct_skill
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=3)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    heard: list[str | None] = ["Ghast cries (right)"]

    async def fake(mc, last=None):
        return heard[0]

    monkeypatch.setattr(direct_skill, "ghast_heard", fake)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 4}], "hazard_gate": False})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.bridge_ghast", (out.reason, out.detail)
    assert "bridge refused" in (out.detail or "") and w.block_name(w.player.dim, 0, 69, 3) == "minecraft:air"

    calls = [0]

    async def later(mc, last=None):
        calls[0] += 1
        return "Ghast shoots (left)" if calls[0] > 2 else None

    monkeypatch.setattr(direct_skill, "ghast_heard", later)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 6}], "hazard_gate": False})
    assert out.reason == "direct.bridge_ghast" and "UNDER FIRE ON AN OPEN BRIDGE" in (out.detail or ""), (out.reason, out.detail)
    assert w.block_name(w.player.dim, 0, 69, 4) == "minecraft:cobblestone"  # two placed before the ghast


async def test_ghast_heard_reads_nether_subtitles_only():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import ghast_heard
    from rsg.core.observation import Subtitle, SubtitleDirection
    from rsg.core.units import Dimension

    line = Subtitle(text="Ghast cries", key="subtitles.entity.ghast.ambient", direction=SubtitleDirection.RIGHT)

    class Mc:
        def __init__(self, dim):
            self.dim = dim
            self.snaps = 0

        async def snap(self):
            self.snaps += 1
            return SimpleNamespace(dimension=self.dim, subtitles=(line,))

    assert await ghast_heard(Mc(Dimension.NETHER)) == "Ghast cries (right)"
    ow = Mc(Dimension.OVERWORLD)
    assert await ghast_heard(ow, SimpleNamespace(dimension=Dimension.OVERWORLD)) is None and ow.snaps == 0


async def test_a_bridge_whose_back_up_a_block_overhead_stops_says_so_in_the_sim():
    """Live 2026-10-23 RSG-9-r13: basalt at head height over the next cell stopped the crouched back-up short of the edge,
    the crosshair met the top of the block underfoot, and five bridge calls said "is a block held?" with 27 netherrack
    in hand."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=3)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")  # a pit from z=3 on; the floor top is y=70
    fill(w, -3, 71, 4, 3, 71, 4, "minecraft:basalt")  # head height over the second cell out
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 4}], "hazard_gate": False})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.bridge_blocked", (out.reason, out.detail)
    assert "head height" in (out.detail or "") and "is a block held" not in (out.detail or ""), out.detail
    assert abs(w.player.y - 70.0) < 0.01


async def test_a_bridge_over_a_nether_fortress_is_refused_before_any_block_in_the_sim():
    """The user 2026-10-22: "approach from under and mine from under"; live attempt 193017 bridged 20 blocks above a
    fortress courtyard and pillared up into skeleton fire, then died. Nether bricks below the gap refuse the bridge."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=3)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")  # a pit from z=3 on
    fill(w, -3, 60, 3, 3, 60, 14, "minecraft:nether_bricks")  # a fortress floor 9 blocks below the bridge
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 4}], "hazard_gate": False})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.over_fortress", (out.reason, out.detail)
    assert "from UNDER" in (out.detail or "") and w.block_name(w.player.dim, 0, 69, 3) == "minecraft:air"


async def test_a_nether_bridge_stops_at_its_limit_out_from_land_across_calls_in_the_sim(monkeypatch):
    """Live 2026-10-27/28 EC2 i1: four deaths knocked off long bridges over the lava sea, the last 23 blocks out in legs
    of 8. The count runs along the bridge's own blocks, so a call from the end of one knows how far out it stands; an
    Overworld bridge has no limit. (The limit is lowered here: the sim's bridges are short.)"""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.commander import direct_skill
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    monkeypatch.setattr(direct_skill, "NETHER_BRIDGE_MAX", 4)
    w = flat_world(seed=3, dim=Dimension.NETHER)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")  # a pit from z=3 on; the floor top is y=70
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 6}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.bridge_too_long", (out.reason, out.detail)
    assert "stopped at 5/6 (4 placed)" in (out.detail or "") and "Walk back" in (out.detail or ""), out.detail
    row = [w.block_name(w.player.dim, 0, 69, z) for z in range(3, 8)]
    assert row == ["minecraft:cobblestone"] * 4 + ["minecraft:air"], row
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "look_abs", "yaw": 0.0}, {"do": "bridge", "n": 2}], "hazard_gate": False}, tick_budget=2400)
    assert out.reason == "direct.bridge_too_long" and "bridge refused" in (out.detail or ""), (out.reason, out.detail)
    assert w.block_name(w.player.dim, 0, 69, 7) == "minecraft:air"

    w = flat_world(seed=3)
    fill(w, -3, 55, 3, 3, 69, 14, "minecraft:air")
    give(w, ("minecraft:cobblestone", 32))
    place_player(w, 0.5, 70.0, 1.5, yaw=2.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 6}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED and "bridge: 6 blocks placed" in (out.detail or ""), (out.reason, out.detail)


import pytest


@pytest.mark.parametrize("yaw,ux,uz", [(0.0, 0, 1), (90.0, -1, 0), (180.0, 0, -1), (-90.0, 1, 0)])
async def test_bridge_runs_along_each_axis(yaw, ux, uz):
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=5)
    # a pit starting 2 blocks from the player's block in the facing direction
    a, b = sorted((2 * ux, 12 * ux)) if ux else (-3, 3)
    c, d = sorted((2 * uz, 12 * uz)) if uz else (-3, 3)
    fill(w, a, 55, c, b, 69, d, "minecraft:air")
    give(w, ("minecraft:netherrack", 16))
    place_player(w, 0.5, 70.0, 0.5, yaw=yaw + 3.0, pitch=20.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bridge", "n": 3}], "hazard_gate": False})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    got = [w.block_name(w.player.dim, k * ux, 69, k * uz) for k in range(2, 6)]
    assert got == ["minecraft:netherrack"] * 3 + ["minecraft:air"], got
    assert abs(w.player.y - 70.0) < 0.01


async def test_a_move_lets_go_of_its_keys_before_the_read_that_follows_its_last_chunk():
    """Live 2026-10-15: 105 crouched moves ran a median 9 ticks long, then ~30 after the first fix: the keys were held
    through ~0.6 s perception reads."""
    from types import SimpleNamespace

    import rsg.commander.direct_skill as ds
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    log: list = []

    class MC:
        no_safety = True

        async def set_keys(self, k):
            log.append(("keys", bool(k.forward)))

        async def wait(self, n):
            log.append(("wait", n))

        async def snap_motor(self):
            log.append(("read", None))
            return SimpleNamespace(health=20.0, position=None, facing=None)

        class _Hold:
            async def __aenter__(self):
                log.append(("keys", True))

            async def __aexit__(self, *a):
                return False

        def holding(self, k):
            return MC._Hold()

    async def no_abort(_ctx):
        return None

    ctx = SimpleNamespace(clock=SimpleNamespace(igt_ticks=lambda: 0), body=None, call=SimpleNamespace(skill="direct.prims"), cancel_requested=lambda: False)
    skill = DirectPrims.__new__(DirectPrims)
    p = PrimsParams(actions=[PrimAction(do="move", keys=("forward",), ticks=8)], chunk_ticks=5)
    saved, ds.poll_aborts = ds.poll_aborts, no_abort
    try:
        await skill._one(ctx, MC(), PrimAction(do="move", keys=("forward",), ticks=8), p, {"ref": 20.0})
    finally:
        ds.poll_aborts = saved
    # one exact press, let go before the read (the look-ahead's reads come first: every uncrouched forward move has one)
    assert log[-4:] == [("keys", True), ("wait", 8), ("keys", False), ("read", None)] and log.count(("keys", True)) == 1, log


def test_scan_views_stitch_into_labelled_grids():
    import numpy as np

    from rsg.llm.images import compass, stitch_views

    assert [compass(y) for y in (0, 90, 180, -90, 44, -170)] == ["S", "W", "N", "E", "SW", "N"]
    views = [(np.full((540, 960, 3), 30 * i, np.uint8), y, 10.0, "") for i, y in enumerate((0, 45, 90, 135, 180, -135, -90, -45))]
    out = stitch_views(views, tile_px=720, current_yaw=88.0)
    assert len(out) == 2 and all(px.shape == (810, 1440, 3) for px, _ in out)
    labels = out[0][1] + out[1][1]
    assert labels[2].startswith("3: W yaw 90") and "YOU FACE THIS WAY" in labels[2] and sum("YOU FACE" in x for x in labels) == 1


async def test_safety_none_drops_the_low_health_abort_from_model_calls(kb_settings=None):
    """Live 2026-10-13 06:07: in lava at 12 HP the escape move was cut at 10 HP by core.health_below."""
    from rsg.commander.config import CommanderConfig
    from rsg.commander.simrun import run_sim_commander
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    k = KnowledgeBase.load(s)
    step = ScriptedCommander([{"observation": "sim", "plan": "t", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    cl = {"commander": step, "escalation": step, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    pure = {"provider": "scripted", "granularity": "step", "control": "advisory", "advisory": {"interlocks": False, "motor_safety": "none"}}
    r = await run_sim_commander(1, CommanderConfig(**pure), cl, settings=s, knowledge=k, max_steps=2, wall_timeout_s=120)
    assert r.handle.arbiter.calls.policy.abort_on_low_health is False
    r2 = await run_sim_commander(1, CommanderConfig(provider="scripted", granularity="step"), cl, settings=s, knowledge=k, max_steps=2, wall_timeout_s=120)
    assert r2.handle.arbiter.calls.policy.abort_on_low_health is True


async def test_sneak_mode_keeps_the_player_crouched_through_looks_and_uses(monkeypatch):
    """Live 2026-10-13: a look + place right after a crouched walk stood the player up, and the leftover slide dropped it
    off the end of its walkway into lava. In sneak mode every action runs crouched, and the call ends crouched."""
    from types import SimpleNamespace

    import rsg.motor.context as motor_context
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams
    from rsg.core.skill import Issuer, SkillCall

    log: list[tuple[str, object]] = []

    class MC:
        no_safety = True

        def __init__(self, _ctx):
            pass

        async def snap_motor(self):
            return SimpleNamespace(health=20.0, f3_evidence=lambda _d: None, hud_evidence=lambda _d: None)

        async def set_keys(self, k):
            log.append(("keys", k.sneak))

        async def release(self):
            log.append(("release", None))

        def warnings_text(self):
            return ""

    async def one(_ctx, _mc, a, _p, _hp):
        log.append(("do", a.do))

    monkeypatch.setattr(motor_context, "MotorContext", MC)
    skill = DirectPrims.__new__(DirectPrims)
    monkeypatch.setattr(skill, "_one", one)
    params = PrimsParams(actions=[PrimAction(do="look", dyaw=0.0, dpitch=10.0), PrimAction(do="use", ticks=1)], sneak_mode=True)
    call = SkillCall(skill="direct.prims", params=params.model_dump(), tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=0)
    await skill.run(SimpleNamespace(call=call, body=SimpleNamespace(lease_active=True), clock=SimpleNamespace(paused=False)))
    assert log[:4] == [("keys", True), ("do", "look"), ("keys", True), ("do", "use")]
    assert log[-2:] == [("release", None), ("keys", True)]


async def test_sneak_mode_pins_the_crouch_on_the_body_and_a_walking_speed_move_is_reported(monkeypatch):
    """With a body that pins the crouch (the pixel body), sneak mode holds it from the start of the call; `sneak on=false`
    releases it; a crouched move that covers walking distance is reported and the crouch pressed again."""
    from types import SimpleNamespace

    import rsg.commander.direct_skill as ds

    calls: list[bool] = []

    class Body:
        lease_active = True

        async def hold_sneak(self, on):
            calls.append(on)
            return SimpleNamespace(ok=True)

    ctx = SimpleNamespace(body=Body())
    assert await ds.hold_sneak(ctx, True) is True and calls == [True]
    hp = {"notes": []}

    class MC:
        async def snap_motor(self):
            return SimpleNamespace(position=SimpleNamespace(x=3.0, y=64.0, z=0.0))

    await ds.crouch_check(ctx, MC(), SimpleNamespace(x=0.0, y=64.0, z=0.0), 10, hp)  # 3 blocks in 10 ticks: walking
    assert hp["notes"] and "walking speed" in hp["notes"][0] and calls == [True, True]
    hp2 = {"notes": []}

    class Slow(MC):
        async def snap_motor(self):
            return SimpleNamespace(position=SimpleNamespace(x=0.7, y=64.0, z=0.0))

    await ds.crouch_check(ctx, Slow(), SimpleNamespace(x=0.0, y=64.0, z=0.0), 10, hp2)  # 0.7 in 10 ticks: crouched
    assert hp2["notes"] == []
    assert await ds.hold_sneak(SimpleNamespace(body=SimpleNamespace(lease_active=True)), True) is False  # no pinned crouch: fallback


async def test_pie_scan_steps_into_the_tick_block_entities_and_lists_a_spawner_in_the_sim():
    """The user 2026-10-15 ("pie ray ... discover where fortress and bastions are"): pie_scan opens the profiler chart,
    steps root > tick > level > entities > blockEntities and reports the ticking block entities; F3 and the hotbar slot
    are left as they were."""
    from rsg.bodies.sim.scenarios import _set
    from rsg.bodies.sim.chunks import BlockEntity
    from rsg.bodies.sim.testkit import flat_world
    from rsg.commander.direct2_skill import install_direct2_skills
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    st = w.store(w.player.dim)
    _set(w, w.player.dim, 20, 70, 30, "minecraft:spawner", 0)
    st.put_entity(BlockEntity("spawner", (20, 70, 30), {"mob": "blaze", "delay": 40}))
    h, reg = await _sim_direct(w)
    install_direct2_skills(reg)
    slot0 = w.player.inventory.selected
    out = await h.run_skill(reg.get("direct.pie_scan"), {})
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.UNVERIFIED), (out.reason, out.detail)
    assert "mob_spawner" in (out.detail or "") and "fortress" in (out.detail or ""), out.detail
    assert w.player.inventory.selected == slot0
    assert w.client.pie_path == ("root",)  # left at the root: the next scan starts there
    out = await h.run_skill(reg.get("direct.pie_scan"), {})
    assert "mob_spawner" in (out.detail or ""), out.detail


async def test_a_pie_scan_out_of_free_game_time_stops_cleanly_with_the_world_frozen_for_its_cleanup_in_the_sim(monkeypatch):
    """Live 2026-10-22 (attempt 104028): the scan's free-run cap stopped it, then the cleanup's own chart read hit the cap
    again and escaped as an unregistered reason (core.exception, 41 s of game time for nothing). The world is frozen
    before the cleanup, and the stop is an ordinary failure that says how much game time ran."""
    import contextlib
    from types import SimpleNamespace

    import rsg.commander.direct2_skill as d2s
    from rsg.bodies.sim.testkit import flat_world
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    h, reg = await _sim_direct(w)
    d2s.install_direct2_skills(reg)
    monkeypatch.setattr(d2s, "PIE_FREE_MAX_TICKS", 1)
    runs: list[str] = []

    @contextlib.asynccontextmanager
    async def running(max_s=None):
        assert max_s is not None and max_s <= d2s.PIE_FREE_MAX_TICKS / 20.0 + 1e-9  # the ticker freezes it even if a read hangs
        runs.append("run")
        try:
            yield True
        finally:
            runs.append("frozen")

    async def pass_ticks(n: int) -> None:
        return None

    ticker = SimpleNamespace(running=running, turned=False, ticks=0, pass_ticks=pass_ticks)
    monkeypatch.setattr(d2s, "client_fps", lambda body: 60.0)  # fast enough for the render-distance boost
    rd0 = w.client.render_distance
    rds: list[int] = []
    press = h.body.press_chord

    async def press_and_note(chord, *a, **k):
        r = await press(chord, *a, **k)
        rds.append(w.client.render_distance)
        return r

    monkeypatch.setattr(h.body, "press_chord", press_and_note)
    out = await h.run_skill(reg.get("direct.pie_scan"), {"boost_rd": rd0 + 4}, lockstep=ticker)
    assert out.status is OutcomeStatus.FAILED and out.reason != "core.exception", (out.reason, out.detail)
    assert "game time" in (out.detail or ""), out.detail
    assert runs == ["run", "frozen"]
    assert w.client.render_distance == rd0  # the boost undone although the scan stopped (live: left at 16)
    assert max(rds) == rd0 + 4, rds  # it was boosted


async def test_an_uncrouched_walk_stops_before_a_drop_it_sees_along_the_path_in_the_sim():
    """Live 2026-10-16: Fable's first two runs ended in falls (28 and 36 blocks) from uncrouched walks on ground judged
    from thumbnails. The walk looks along the path every ~6 blocks and stops before a drop."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=11)
    fill(w, -4, 40, 8, 4, 69, 20, "minecraft:air")  # a 30-block pit from z=8 on
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)  # facing south (+Z), 7.5 blocks from the edge
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint"], "ticks": 60}], "hazard_gate": False})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01 and w.player.z < 8.3, (w.player.y, w.player.z)
    assert "GAP AHEAD" in (out.detail or "") or "DROP AHEAD" in (out.detail or ""), out.detail


@pytest.mark.parametrize("deep", [True, False])
async def test_a_short_uncrouched_step_looks_before_it_and_stops_only_above_a_deep_drop_in_the_sim(deep):
    """Live 2026-10-22 (attempt 115946): an 8-tick step into a 1x1 hole the model took for a 3-block drop went down a
    25-block shaft; moves under 10 ticks were not looked along. A step down within 3 blocks onto ground the looks can see
    (a terrace; a 1x1 hole's floor is hidden behind its far wall from the rim, so it stops) still goes."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=11)
    if deep:
        fill(w, 0, 44, 1, 0, 69, 1, "minecraft:air")  # a 1x1 shaft right ahead
    else:
        fill(w, -4, 67, 1, 4, 69, 20, "minecraft:air")  # a terrace 3 blocks down from the next cell on
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)  # facing south (+Z), the hole is the next cell
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 8}], "hazard_gate": False})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    if deep:
        assert abs(w.player.y - 70.0) < 0.01, (w.player.y, out.detail)
        assert "DROP AHEAD" in (out.detail or ""), out.detail
    else:
        assert "DROP AHEAD" not in (out.detail or ""), out.detail


@pytest.mark.parametrize("keys", ["back", "left"])
async def test_a_backward_or_sideways_walk_looks_the_way_it_goes_and_stops_before_a_drop_in_the_sim(keys):
    """Live 2026-10-29 EC2 i2: the forward look stopped at a Nether ledge, the pilot backed off it with keys=back
    (backward moves were not looked along) and fell from y 110 into the lava sea. Now a backward or sideways walk looks
    the way the keys go, stops before the drop, and leaves the player facing as asked."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=11)
    if keys == "back":
        fill(w, -4, 40, 8, 4, 69, 20, "minecraft:air")  # a 30-block pit from z=8 on
        yaw = 180.0  # facing north: back goes south (+Z)
    else:
        fill(w, 8, 40, -4, 20, 69, 4, "minecraft:air")  # a 30-block pit from x=8 on
        yaw = 0.0  # facing south: the left hand points east (+X)
    place_player(w, 0.5, 70.0, 0.5, yaw=yaw, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": [keys], "ticks": 60}], "hazard_gate": False}, tick_budget=900)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01, (w.player.y, out.detail)
    assert (w.player.z if keys == "back" else w.player.x) < 8.3, (w.player.x, w.player.z)
    assert (w.player.z if keys == "back" else w.player.x) > 3.0, (w.player.x, w.player.z, out.detail)  # it did walk
    assert "DROP AHEAD" in (out.detail or "") and f"keys={keys}" in (out.detail or ""), out.detail
    assert abs(((w.player.yaw - yaw + 180.0) % 360.0) - 180.0) < 3.0, w.player.yaw


async def test_a_standing_move_from_an_edge_with_nothing_under_the_middle_is_refused_in_the_sim():
    """Live 2026-10-30 EC2 i2: crouched to its bridge's edge (its middle over air, held by the crouch), it stood up and
    walked diagonally; a head-height block stopped half the motion, the body slid into an air cell beside the path the
    looks had checked, and it fell 27 blocks, dead. A standing move first looks straight down and refuses to set off over
    a drop, even toward land (crouched, the move back is safe)."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=11)
    fill(w, -4, 40, 1, 4, 69, 20, "minecraft:air")  # a 30-block pit from z=1 on
    place_player(w, 0.5, 70.0, 1.25, yaw=180.0, pitch=0.0)  # on the rim of z=0, the middle over the pit, facing land
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 20}], "hazard_gate": False}, tick_budget=900)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "DROP UNDER YOU" in (out.detail or ""), out.detail
    assert abs(w.player.y - 70.0) < 0.01 and abs(w.player.z - 1.25) < 0.05, (w.player.y, w.player.z)


def test_own_floor_and_water_far_below():
    """Live 2026-10-30 EC2 i2: atop a netherrack column it mined the block it stood on and fell 10 blocks (19 -> 11). And
    water more than 3 blocks below the feet is past a drop, not a way on."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import on_water, own_floor

    snap = lambda x, y, z, tb: SimpleNamespace(position=SimpleNamespace(x=x, y=y, z=z), targeted_block=SimpleNamespace(x=tb[0], y=tb[1], z=tb[2]))  # noqa: E731
    assert own_floor(snap(-218.5, 67.0, -15.6, (-219, 66, -16))) is not None
    assert "stairs dy=-N" in own_floor(snap(-218.5, 67.0, -15.6, (-219, 66, -16)))
    assert own_floor(snap(-218.5, 67.0, -15.6, (-219, 66, -15))) is None  # the next cell's floor
    assert own_floor(snap(-218.5, 67.0, -15.6, (-219, 67, -16))) is None  # a block at the feet
    assert own_floor(SimpleNamespace(position=None, targeted_block=None)) is None
    water = lambda y: (SimpleNamespace(x=0, y=y, z=5), "minecraft:water")  # noqa: E731
    assert on_water(water(70), 69) and on_water(water(66), 69) and not on_water(water(65), 69) and not on_water(water(59), 69)


def test_in_the_end_no_look_rests_level():
    """The user 2026-10-30: in the End, never look at an enderman. Vanilla counts a stare within ~2-4 degrees of an
    enderman's eyes, about a block above the player's: a level crosshair over the island is the risk. Looks into the
    level band go down to its edge; up-looks at the dragon and steep down-looks are untouched; other dimensions too."""
    from rsg.commander.direct_skill import END_LOOK_BAND, end_pitch
    from rsg.core.units import Dimension

    assert end_pitch(0.0, Dimension.END) == END_LOOK_BAND
    assert end_pitch(-15.0, Dimension.END) == END_LOOK_BAND and end_pitch(12.0, Dimension.END) == END_LOOK_BAND
    assert end_pitch(-25.0, Dimension.END) == -25.0 and end_pitch(35.0, Dimension.END) == 35.0
    assert end_pitch(0.0, Dimension.NETHER) == 0.0 and end_pitch(0.0, None) == 0.0


def test_lava_contact_backs_out() -> None:
    """Damage with the lava / fire overlay up: back + jump at once, once per call, and say so."""
    import asyncio
    from types import SimpleNamespace

    from rsg.commander.direct_skill import LAVA_ESCAPE_TICKS, hurt

    calls: list = []

    class MC:
        async def release(self) -> None:
            calls.append("release")

        async def set_keys(self, k) -> None:
            calls.append(("keys", k.back, k.jump))

        async def wait(self, n: int) -> None:
            calls.append(("wait", n))

    hud = SimpleNamespace(in_lava_overlay=True, on_fire=True)
    snap = SimpleNamespace(health=14.0, hud=hud)  # a property on the motor Snapshot, not a method
    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.move", call_id="t", params={}))
    hp = {"ref": 20.0}
    out = asyncio.run(hurt(ctx, MC(), snap, hp, "move"))
    assert out is not None and "LAVA" in (out.detail or "")
    assert ("keys", True, True) in calls and ("wait", LAVA_ESCAPE_TICKS) in calls
    calls.clear()
    out2 = asyncio.run(hurt(ctx, MC(), SimpleNamespace(health=10.0, hud=hud), hp, "move"))
    assert out2 is not None and ("keys", True, True) not in calls  # once per call


async def test_tunnel_digs_through_a_wall_standing_in_the_sim():
    """Live 2026-10-16 Fable run 6: walled in by netherrack, it dug by hand at ~2 blocks per decision. tunnel n=6 cuts
    and walks 6 blocks toward the facing cardinal at the feet level and leaves the crouch off."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -4, 70, 2, 4, 73, 14, "minecraft:netherrack")  # a wall from z=2 on
    give(w, ("minecraft:iron_pickaxe", 1))
    place_player(w, 0.5, 70.0, 0.5, yaw=4.0, pitch=0.0)  # facing south (+Z)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "tunnel", "n": 6}], "hazard_gate": False, "sneak_mode": True}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01 and 6.0 < w.player.z < 7.2, (w.player.y, w.player.z)
    assert "tunnel: 6 blocks south" in (out.detail or ""), out.detail


async def test_tunnel_with_no_pickaxe_digs_by_hand_and_spares_the_sword_in_the_sim():
    """Live 2026-10-26 i2: with its last pickaxe gone, tunnel stopped on the missing pickaxe and the pilot cut ~140 blocks
    of netherrack one mine_target per block. By hand netherrack takes 2 s a block; the sword (2 wear a block) is put away."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -4, 70, 2, 4, 73, 14, "minecraft:netherrack")
    give(w, ("minecraft:stone_sword", 1), ("minecraft:netherrack", 32))  # the sword held, slot 1
    place_player(w, 0.5, 70.0, 0.5, yaw=4.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "tunnel", "n": 4}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.z > 4.0, w.player.z
    sword = next(st for st in w.player.inventory.main if st is not None and st.item == "minecraft:stone_sword")
    assert sword.damage == 0, sword.damage


async def test_a_pickaxe_breaking_mid_tunnel_goes_on_by_hand_in_the_sim():
    """The same with a pickaxe that wears out after a few blocks: the cut goes on by hand and says so."""
    from rsg.bodies.sim.inventory import SimStack
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -4, 70, 2, 4, 73, 14, "minecraft:netherrack")
    w.player.inventory.main[0] = SimStack("minecraft:wooden_pickaxe", 1, damage=w.items.get("minecraft:wooden_pickaxe").durability - 3)
    place_player(w, 0.5, 70.0, 0.5, yaw=4.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "tunnel", "n": 6}], "hazard_gate": False}, tick_budget=4000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.z > 6.0, w.player.z
    assert "wooden_pickaxe broke; went on with the hand" in (out.detail or ""), out.detail


async def test_tunnel_fills_a_one_deep_floor_hole_and_cuts_on_in_the_sim():
    """Live 2026-10-16 run 7: two cuts stopped on 1-deep holes in the floor and the model gave up on tunnelling."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -4, 70, 2, 4, 73, 14, "minecraft:netherrack")
    fill(w, 0, 69, 5, 0, 69, 5, "minecraft:air")  # a 1-deep hole in the floor of the cut at z=5
    give(w, ("minecraft:dirt", 16), ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 16))  # dirt held: the cut must still use the pickaxe
    place_player(w, 0.5, 70.0, 0.5, yaw=4.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "tunnel", "n": 8}], "hazard_gate": False}, tick_budget=2400)
    assert (out.ticks_used or 0) < 700, out.ticks_used
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01 and w.player.z > 8.0, (w.player.y, w.player.z)
    assert w.block_name(w.player.dim, 0, 69, 5) != "minecraft:air"
    assert "1 floor hole filled" in (out.detail or ""), out.detail


async def test_a_sprint_into_a_wall_stops_as_blocked_in_the_sim():
    """Live 2026-10-16 run 7: a sprint-jump into a wall went on in 3-tick stretches until the call ran out of ticks."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -4, 70, 2, 4, 75, 6, "minecraft:netherrack")  # a 6-high wall 1.5 blocks ahead
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint", "jump"], "ticks": 100}], "hazard_gate": False}, tick_budget=660)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "BLOCKED" in (out.detail or ""), out.detail
    assert (out.ticks_used or 0) < 200, out.ticks_used


async def test_a_walk_steps_down_a_three_block_ledge_but_stops_at_a_deep_one_in_the_sim():
    """Live 2026-10-16 run 7b: a 3-block step down (no fall damage) stopped every standing move as a GAP."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=13)
    fill(w, -6, 67, 4, 6, 69, 40, "minecraft:air")  # from z=4 on the ground is 3 blocks lower (top y=67)
    fill(w, -6, 64, 4, 6, 66, 40, "minecraft:stone")  # (flat_world has an air layer at y 64-66 under its stone)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 60}], "hazard_gate": False}, tick_budget=660)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 67.0) < 0.01 and w.player.z > 6.0, (w.player.y, w.player.z, out.detail)

    w = flat_world(seed=13)
    fill(w, -6, 60, 4, 6, 69, 40, "minecraft:air")  # 10 blocks lower from z=4 on
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 60}], "hazard_gate": False}, tick_budget=660)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01 and w.player.z < 4.3, (w.player.y, w.player.z)
    assert "DROP AHEAD" in (out.detail or ""), out.detail


async def test_tunnel_from_a_bridge_edge_does_not_walk_into_the_void_in_the_sim():
    """Live 2026-10-16 Fable run 7c: at the end of a bridge (the player's centre over the void, held by the rim), tunnel
    centred the player in its own floorless cell: a 45-block fall. Now it checks the floor under its own cell first,
    starts from the cell behind, and stops at the slot (the sim's sneaked centring did not fall even before; this
    pins the early check)."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -4, 40, 3, 4, 69, 3, "minecraft:air")  # a 1-wide, 30-deep slot at z=3
    fill(w, -4, 70, 4, 4, 73, 14, "minecraft:netherrack")  # a wall beyond it
    give(w, ("minecraft:iron_pickaxe", 1))
    place_player(w, 0.5, 70.0, 3.25, yaw=0.0, pitch=0.0)  # centre over the slot, held by the rim of z=2
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "tunnel", "n": 6}], "hazard_gate": False}, tick_budget=2400)
    assert abs(w.player.y - 70.0) < 0.01, (w.player.y, w.player.z, out.detail)
    assert out.status is OutcomeStatus.FAILED and out.reason == "motor.no_support", (out.reason, out.detail)


def test_stairs_parses_a_signed_dy():
    ok = parse_direct2(_answer("stairs", "dy=-8"), actions=LEAN_ACTIONS)
    assert not ok.errors and ok.actions[0].do == "stairs" and ok.actions[0].args.get("dy") == -8, (ok.errors, ok.actions)


@pytest.mark.parametrize("dy", [5, -4])
async def test_stairs_digs_up_out_of_a_mass_and_down_into_ground_in_the_sim(dy):
    """Live 2026-10-16 runs 6-8: walled into netherrack, Fable climbed out by hand at ~2 blocks per decision."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=7)
    fill(w, -6, 64, -6, 6, 66, 20, "minecraft:stone")  # close flat_world's air layer under the stone
    if dy > 0:
        fill(w, -6, 70, -1, 6, 80, 20, "minecraft:netherrack")  # a mass all around, the player in a 1x2 pocket
        fill(w, 0, 70, 0, 0, 71, 0, "minecraft:air")
    give(w, ("minecraft:dirt", 8), ("minecraft:iron_pickaxe", 1))
    place_player(w, 0.5, 70.0, 0.5, yaw=2.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "stairs", "dy": dy}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - (70.0 + dy)) < 0.01, (w.player.y, out.detail)
    assert "stairs:" in (out.detail or ""), out.detail


def test_axis_actions_refuse_a_facing_near_a_diagonal():
    """Live 2026-10-16 run 9: stairs from yaw -135 (meant as north-east) rounded to north, toward a lava lake."""
    from rsg.commander.direct_skill import cardinal

    assert cardinal(-135.0) is None and cardinal(44.0) is None and cardinal(130.0) is None
    assert cardinal(-100.0) == -90.0 and cardinal(179.0) == 180.0 and cardinal(-179.0) == 180.0 and cardinal(3.0) == 0.0 and cardinal(80.0) == 90.0


async def test_a_sprint_stops_before_fire_on_the_path_in_the_sim():
    """Live 2026-10-16 run 9: a sprint went into a netherrack fire cluster (F3 cannot target fire), 20 -> 4, then died."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=17)
    fill(w, -3, 69, 6, 3, 69, 9, "minecraft:netherrack")
    fill(w, -3, 70, 6, 3, 70, 9, "minecraft:fire")  # a fire patch from z=6
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint"], "ticks": 60}], "hazard_gate": False}, tick_budget=660)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.z < 5.7, (w.player.z, out.detail)
    assert "FIRE / LAVA AHEAD" in (out.detail or "") or "LAVA AHEAD" in (out.detail or ""), out.detail


def test_cuts_dig_with_the_cheapest_pickaxe():
    """The iron pickaxe is the kit's only tool for bastion gold blocks; run 9's tunnels wore it out."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import dig_pickaxe

    row = lambda item: SimpleNamespace(stack=SimpleNamespace(item=item))  # noqa: E731
    assert dig_pickaxe([row("minecraft:iron_pickaxe"), row("minecraft:stone_pickaxe"), row("minecraft:dirt")]) == "minecraft:stone_pickaxe"
    assert dig_pickaxe([row("minecraft:golden_pickaxe"), row("minecraft:iron_pickaxe")]) == "minecraft:iron_pickaxe"
    assert dig_pickaxe([row("minecraft:dirt")]) is None


async def test_reread_lists_where_each_stack_is_in_the_sim():
    """Live 2026-10-16 barter practice: told only counts (and no frame while the inventory is open), Fable spent ~60
    decisions moving main slots into the hotbar blind to find its gold blocks."""
    from rsg.bodies.sim.testkit import flat_world, give
    from rsg.core.outcome import OutcomeStatus
    from rsg.commander.macros import install_commander_skills

    w = flat_world(seed=3)
    give(w, ("minecraft:iron_pickaxe", 1), *([("minecraft:cobblestone", 64)] * 9), ("minecraft:gold_block", 4))
    h, reg = await _sim_direct(w)
    install_commander_skills(reg)
    out = await h.run_skill(reg.get("commander.reread"), {"fields": ["inventory"]}, tick_budget=600)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "gold_block 4" in out.detail and "slots (inventory screen ids" in out.detail, out.detail


async def test_a_failed_reread_says_which_slots_it_could_not_read(monkeypatch):
    """Live 2026-10-24: two pilots' rereads failed 'inventory unknown' for hours with no word of which slots (an offhand
    shield, among others): the motor read's failure now reaches the step's detail."""
    from rsg.bodies.sim.testkit import flat_world, give
    from rsg.commander.macros import install_commander_skills
    from rsg.motor.primitives import gui

    w = flat_world(seed=3)
    give(w, ("minecraft:iron_pickaxe", 1))
    h, reg = await _sim_direct(w)
    install_commander_skills(reg)
    real = gui.player_counts
    monkeypatch.setattr(gui, "player_counts", lambda *a, **k: (real(*a, **k)[0], [45]))
    out = await h.run_skill(reg.get("commander.reread"), {"fields": ["inventory"]}, tick_budget=600)
    assert "full inventory read failed (motor.screen_unreadable): 1 slots unreadable: 45" in out.detail, out.detail


async def test_a_dig_stops_and_backs_out_on_lava_contact():
    """Live 2026-10-16 run 13: a tunnel walked out of its cut into a lava flow and went on, 20 -> 3, dead."""
    import asyncio
    from types import SimpleNamespace

    from rsg.commander.direct_skill import LAVA_ESCAPE_TICKS, DirectPrims

    state = {"hud": SimpleNamespace(health=20.0, on_fire=False, in_lava_overlay=False)}
    view = lambda: SimpleNamespace(hud=SimpleNamespace(known=True, value_or_none=lambda: state["hud"]))  # noqa: E731
    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), views=SimpleNamespace(latest=view))
    calls: list = []

    class MC:
        async def release(self) -> None:
            calls.append("release")

        async def set_keys(self, k) -> None:
            calls.append(("keys", k.back, k.jump))

        async def wait(self, n: int) -> None:
            calls.append(("wait", n))

    cancelled = {"v": False}

    async def dig():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled["v"] = True
            raise

    async def burn():
        await asyncio.sleep(0.4)
        state["hud"] = SimpleNamespace(health=14.0, on_fire=True, in_lava_overlay=True)

    asyncio.ensure_future(burn())
    out = await DirectPrims(None)._guarded(ctx, MC(), dig(), {"damage_stop": True}, "tunnel")
    assert out.reason == "direct.damaged" and "LAVA" in out.detail, out
    assert cancelled["v"] and ("keys", True, True) in calls and ("wait", LAVA_ESCAPE_TICKS) in calls

    # live 2026-10-22 (attempt 173758): the overlays unread on this client, a hit from lava the first cut let out stopped
    # the tunnel with no retreat; a hit whose cause cannot be told backs out too, one known not to be lava does not
    for unread, backs in ((True, True), (False, False)):
        calls.clear()
        cancelled["v"] = False
        state["hud"] = SimpleNamespace(health=20.0, on_fire=None if unread else False, in_lava_overlay=None if unread else False)

        async def hit(unread=unread):
            await asyncio.sleep(0.4)
            state["hud"] = SimpleNamespace(health=17.0, on_fire=None if unread else False, in_lava_overlay=None if unread else False)

        asyncio.ensure_future(hit())
        out = await DirectPrims(None)._guarded(ctx, MC(), dig(), {"damage_stop": True}, "tunnel")
        assert out.reason == "direct.damaged" and cancelled["v"], out
        assert (("keys", True, True) in calls) is backs and ("backed out" in out.detail) is backs, (unread, out.detail, calls)

    # live 2026-11-07 i2: a skeleton's arrow stopped a tunnel and the blind back-out stepped into the open, 8 -> 1. With
    # the overlays unread, an arrow or a mob heard and no lava or fire: no back-out; lava heard: back out
    for line, backs in (("Arrow hits", False), ("Lava pops", True), ("Skeleton rattles", False)):
        calls.clear()
        cancelled["v"] = False
        state["hud"] = SimpleNamespace(health=20.0, on_fire=None, in_lava_overlay=None)
        key = {"Arrow hits": "subtitles.entity.arrow.hit_player", "Lava pops": "subtitles.block.lava.pop", "Skeleton rattles": "subtitles.entity.skeleton.ambient"}[line]

        class HeardMC(MC):
            async def snap(self, key=key, line=line):
                return SimpleNamespace(subtitles=[SimpleNamespace(key=key, stem=None, text=line)])

        async def shot():
            await asyncio.sleep(0.4)
            state["hud"] = SimpleNamespace(health=13.0, on_fire=None, in_lava_overlay=None)

        asyncio.ensure_future(shot())
        out = await DirectPrims(None)._guarded(ctx, HeardMC(), dig(), {"damage_stop": True}, "tunnel")
        assert out.reason == "direct.damaged" and (("keys", True, True) in calls) is backs, (line, out.detail, calls)

    # live 2026-11-16 END-472/473: stairs up from the End's arrival platform, the dragon's breath 20 -> 14, and the back-out
    # walked down the stairs inside the cloud, dead within 30 s. The End has no lava: an unread hit there does not back out,
    # and the note names the dragon
    from rsg.core.units import Dimension

    calls.clear()
    cancelled["v"] = False
    state["hud"] = SimpleNamespace(health=20.0, on_fire=None, in_lava_overlay=None)

    class EndMC(MC):
        async def snap(self):
            return SimpleNamespace(subtitles=[SimpleNamespace(key="subtitles.block.lava.pop", stem=None, text="Lava pops")], dimension=Dimension.END)

    async def breath():
        await asyncio.sleep(0.4)
        state["hud"] = SimpleNamespace(health=14.0, on_fire=None, in_lava_overlay=None)

    asyncio.ensure_future(breath())
    out = await DirectPrims(None)._guarded(ctx, EndMC(), dig(), {"damage_stop": True}, "stairs")
    assert out.reason == "direct.damaged" and ("keys", True, True) not in calls, (out.detail, calls)
    assert "dragon" in out.detail and "backed out" not in out.detail, out.detail

    # a mine_at's break (live 2026-10-22 attempt 230246: a zombie took 20 -> 0 during one break): a hit stops it and hands
    # back, with no blind back-out (there is no cut behind it)
    from rsg.commander.direct_skill import guarded

    calls.clear()
    cancelled["v"] = False
    state["hud"] = SimpleNamespace(health=20.0, on_fire=None, in_lava_overlay=None)

    async def zombie():
        await asyncio.sleep(0.4)
        state["hud"] = SimpleNamespace(health=17.0, on_fire=None, in_lava_overlay=None)

    asyncio.ensure_future(zombie())
    out = await guarded(ctx, MC(), dig(), {"damage_stop": True}, "mine_at", back_out=False)
    assert out.reason == "direct.damaged" and cancelled["v"] and ("keys", True, True) not in calls, (out.detail, calls)


async def test_a_walk_stops_at_a_cut_whose_far_wall_meets_the_look_ahead_in_the_sim():
    """Live 2026-10-16 run 15: the 15-degree look hit the far wall of a 10-deep cut at a safe-looking height and the walk
    fell in (20 -> 17), then died at the bottom."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=21)
    fill(w, -6, 50, 3, 6, 69, 5, "minecraft:air")  # a 3-wide, 20-deep cut from z=3
    fill(w, -6, 70, 6, 6, 74, 12, "minecraft:netherrack")  # its far side rises into a wall
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 40}], "hazard_gate": False}, tick_budget=900)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01 and w.player.z < 3.3, (w.player.y, w.player.z, out.detail)


async def test_hit_clicks_n_times_with_the_gap_between():
    """In 1.16 a held attack button hits a mob once; `hit` clicks n times, gap ticks apart, and stops when hurt."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    log: list = []
    health = {"h": 20.0}

    class MC:
        async def set_keys(self, k) -> None:
            log.append(("keys", bool(k.attack)))

        async def wait(self, n: int) -> None:
            log.append(("wait", n))

        async def release(self) -> None:
            log.append("release")

        async def snap_motor(self):
            return SimpleNamespace(health=health["h"], hud=None)

    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), views=SimpleNamespace(latest=lambda: None), body=None, call_abort=None)
    a = PrimAction(do="hit", n=3, gap=25)
    p = PrimsParams(actions=[a], hazard_gate=False)
    hp = {"ref": 20.0, "notes": []}
    import rsg.commander.direct_skill as ds

    async def no_abort(_ctx):
        return None

    orig = ds.poll_aborts
    ds.poll_aborts = no_abort
    try:
        out = await DirectPrims(None)._one(ctx, MC(), a, p, hp)
        assert out is None and [x for x in log if x == ("keys", True)] == [("keys", True)] * 3
        assert ("wait", 24) in log and "hit: 3 clicks" in hp["notes"][-1]
        log.clear(); health["h"] = 14.0
        out = await DirectPrims(None)._one(ctx, MC(), a, p, {"ref": 20.0, "notes": []})
        assert out is not None and out.reason == "direct.damaged" and "after 1 of 3 hits" in out.detail
    finally:
        ds.poll_aborts = orig


@pytest.mark.parametrize("window,px,pz", [(True, 0.5, 0.5), (False, 0.5, 0.5), (True, 0.85, 0.2), (False, 0.12, 0.9)])
async def test_shelter_walls_the_player_in_in_the_sim(window, px, pz):
    """Live 2026-10-17 rods runs 1-2: cover built one block per decision came too late under blaze fire; run 3: built with
    motor.place_block it took 227 ticks. Off the cell centre, the body would block the near side."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=9)
    fill(w, -6, 64, -6, 6, 66, 6, "minecraft:stone")
    give(w, ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 32))
    place_player(w, px, 70.0, pz, yaw=0.0, pitch=0.0)  # facing south (+Z)
    h, reg = await _sim_direct(w)
    t0 = w.tick
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "shelter", "window": window}], "hazard_gate": False}, tick_budget=1300)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.tick - t0 < 140, w.tick - t0
    assert f"{7 if window else 8} blocks placed, 0 already solid" in str(out.detail), out.detail
    assert "roof built" in str(out.detail), out.detail
    b = lambda x, y, z: w.block_name(w.player.dim, x, y, z)  # noqa: E731
    assert b(math.floor(w.player.x), 72, math.floor(w.player.z)) != "minecraft:air", out.detail  # over the head

    for (x, z) in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        assert b(x, 70, z) != "minecraft:air", (x, z, out.detail)
    assert (b(0, 71, 1) == "minecraft:air") == window, out.detail  # the window, on the facing side
    for (x, z) in ((0, -1), (1, 0), (-1, 0)):
        assert b(x, 71, z) != "minecraft:air", (x, z, out.detail)
    assert abs(w.player.x - 0.5) < 0.4 and abs(w.player.z - 0.5) < 0.4 and abs(w.player.y - 70.0) < 0.01


async def test_a_move_with_the_shield_up_keeps_it_up_through_the_reads():
    """Live 2026-10-17 rods runs 2-3: a shield blocks only after 5 ticks held, and a move that let go of use before each
    read never blocked a fire charge. The brake keeps use down; the move lets go of it at the end."""
    from types import SimpleNamespace

    import rsg.commander.direct_skill as ds
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    log: list = []

    class MC:
        no_safety = True

        async def set_keys(self, k):
            log.append(("keys", bool(k.forward), bool(k.use)))

        async def wait(self, n):
            log.append(("wait", n))

        async def snap_motor(self):
            return SimpleNamespace(health=20.0, position=None, facing=None)

    async def no_abort(_ctx):
        return None

    ctx = SimpleNamespace(clock=SimpleNamespace(igt_ticks=lambda: 0), body=None, call=SimpleNamespace(skill="direct.prims"), cancel_requested=lambda: False)
    a = PrimAction(do="move", keys=("forward", "use"), ticks=8)
    saved, ds.poll_aborts = ds.poll_aborts, no_abort
    try:
        await DirectPrims.__new__(DirectPrims)._one(ctx, MC(), a, PrimsParams(actions=[a], chunk_ticks=5), {"ref": 20.0})
    finally:
        ds.poll_aborts = saved
    assert log == [("keys", True, True), ("wait", 8), ("keys", False, True), ("keys", False, False)]


async def test_hit_raises_an_offhand_shield_between_clicks():
    from types import SimpleNamespace

    import rsg.commander.direct_skill as ds
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    log: list = []

    class MC:
        async def set_keys(self, k) -> None:
            log.append(("attack" if k.attack else "use" if k.use else "none"))

        async def wait(self, n: int) -> None:
            log.append(n)

        async def snap_motor(self):
            return SimpleNamespace(health=20.0, hud=None, offhand=SimpleNamespace(stack=SimpleNamespace(item="minecraft:shield")))

    async def no_abort(_ctx):
        return None

    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), views=SimpleNamespace(latest=lambda: None), body=None, call_abort=None)
    a = PrimAction(do="hit", n=2, gap=25)
    hp = {"ref": 20.0, "notes": []}
    saved, ds.poll_aborts = ds.poll_aborts, no_abort
    try:
        out = await DirectPrims(None)._one(ctx, MC(), a, PrimsParams(actions=[a], hazard_gate=False), hp)
    finally:
        ds.poll_aborts = saved
    assert out is None
    assert log == ["attack", 1, "none", "use", 22, "none", 2, "attack", 1, "none"]  # 25 ticks click to click
    assert "shield up between them" in hp["notes"][-1]


async def test_use_with_an_axe_and_an_offhand_shield_is_a_plain_hold():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    log: list = []

    class MC:
        async def set_keys(self, k) -> None:
            log.append("use" if k.use else "none")

        async def wait(self, n: int) -> None:
            log.append(n)

        async def snap_motor(self):
            return SimpleNamespace(health=20.0, hud=None, targeted_block_id="minecraft:nether_bricks", held_item=lambda: "minecraft:stone_axe",
                                   offhand=SimpleNamespace(stack=SimpleNamespace(item="minecraft:shield")))

    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), body=None)
    a = PrimAction(do="use", ticks=40)
    hp = {"ref": 20.0, "notes": []}
    out = await DirectPrims(None)._one(ctx, MC(), a, PrimsParams(actions=[a], hazard_gate=False), hp)
    assert out is None and log == ["use", 40, "none"] and hp["notes"] == ["shield raised 40 ticks"]


def test_frame_lava_on_ground_the_rays_verified_is_dropped_but_fire_and_lava_off_the_line_are_kept():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import burning_ahead
    from rsg.motor.hazards import HazardKind

    pos = SimpleNamespace(x=0.5, y=64.0, z=0.5)

    def snap(kind, x, z):
        o = SimpleNamespace(kind=kind, position=SimpleNamespace(x=x, y=64.0, z=z))
        return SimpleNamespace(position=pos, hazards_of=lambda *k: [o])

    # facing south (+z): lava 3 blocks ahead on the line
    assert burning_ahead(snap("lava", 0.5, 3.5), None, 0.0, 6.0) is not None
    assert burning_ahead(snap("lava", 0.5, 3.5), None, 0.0, 6.0, verified=4.0) is None
    assert burning_ahead(snap("lava", 0.5, 3.5), None, 0.0, 6.0, verified=2.0) is not None  # beyond what the rays saw
    assert burning_ahead(snap("lava", 1.6, 3.5), None, 0.0, 6.0, verified=4.0) is not None  # off the line
    assert burning_ahead(snap("fire", 0.5, 3.5), None, 0.0, 6.0, verified=4.0) is not None  # fire has no outline
    assert HazardKind.FIRE is not None
    # an escape while burning (live 2026-10-22: moves away from a lava breach refused for lava 0.9 blocks to the side):
    # lava beside or behind the feet does not stop it, lava on the walking line ahead still does
    assert burning_ahead(snap("lava", 1.3, 0.9), None, 0.0, 6.0) is not None
    assert burning_ahead(snap("lava", 1.3, 0.9), None, 0.0, 6.0, ahead_only=True) is None
    assert burning_ahead(snap("lava", 0.5, 0.2), None, 0.0, 6.0, ahead_only=True) is None
    assert burning_ahead(snap("lava", 0.5, 2.5), None, 0.0, 6.0, ahead_only=True) is not None


async def test_a_boat_aimed_beyond_its_reach_is_not_used():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    def snap(z):
        return SimpleNamespace(health=20.0, hud=None, offhand=None, held_item=lambda: "minecraft:oak_boat", targeted_block_id="minecraft:warped_nylium",
                               targeted_block=SimpleNamespace(x=0, y=63, z=z), position=SimpleNamespace(x=0.5, y=64.0, z=0.5))

    class MC:
        z = 7

        async def snap_motor(self):
            return snap(MC.z)

    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), body=None)
    a = PrimAction(do="use", ticks=1)
    out = await DirectPrims(None)._one(ctx, MC(), a, PrimsParams(actions=[a], hazard_gate=False), {"ref": 20.0, "notes": []})
    assert out is not None and out.reason == "direct.primitive_error" and "7.2 blocks" in out.detail


async def test_a_walk_over_forest_plants_is_not_stopped_as_a_wall_in_the_sim():
    """Live 2026-10-17 pearls run 6: roots and sprouts on forest floor read as walls to the look-ahead."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.commander.direct_skill import ground_plant

    assert ground_plant("minecraft:warped_roots") and ground_plant("minecraft:nether_sprouts") and not ground_plant("minecraft:weeping_vines")
    assert not ground_plant("minecraft:netherrack") and not ground_plant(None)
    w = flat_world(seed=11)
    fill(w, -12, 40, -12, 12, 69, 40, "minecraft:stone")
    for z in (2, 4, 7):
        fill(w, -1, 70, z, 1, 70, z, "minecraft:grass")
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 40}], "hazard_gate": False}, tick_budget=900)
    assert w.player.z > 6.0, (w.player.z, out.detail)


def test_the_move_gate_skips_lava_readings_an_f3_look_found_not_lava():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import hazard_block

    q = SimpleNamespace(x=0.5, y=64.2, z=1.6)
    snap = SimpleNamespace(position=SimpleNamespace(x=0.5, y=64.0, z=0.5), facing=SimpleNamespace(yaw=0.0, pitch=0.0), hazards_of=lambda *k: [])
    import rsg.motor.hazards as hz

    saved = hz.lava_evidence
    hz.lava_evidence = lambda mc, s: ([q], False)
    try:
        assert hazard_block(snap, None, ("forward",), 10, 3)[0] == "direct.lava_ahead"
        assert hazard_block(snap, None, ("forward",), 10, 3, not_lava={(0, 64, 1)}) is None
    finally:
        hz.lava_evidence = saved


async def test_a_walk_jumps_up_a_one_block_step_in_the_sim():
    """Live 2026-10-17 wastes runs: plain forward moves stopped at every one-block step."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player

    w = flat_world(seed=12)
    fill(w, -12, 40, -12, 12, 69, 40, "minecraft:stone")
    fill(w, -12, 70, 3, 12, 70, 40, "minecraft:stone")  # one block up from z=3 on
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 40}], "hazard_gate": False}, tick_budget=900)
    assert abs(w.player.y - 71.0) < 0.01 and w.player.z > 4.0, (w.player.y, w.player.z, out.detail)


async def test_lava_a_coarse_look_names_stops_the_walk_even_when_the_full_profile_ends_at_a_step_down_first():
    """Live 2026-10-23 RSG-9-r12: a coarse look's F3 named flowing_lava 5 blocks ahead in a one-block dip; the full
    profile stopped at the dip's edge (a step down) before its own look reached the lava, so the sprint went on into it."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims

    def look(pitch: float, block: tuple[int, int, int], fluid: Any = None) -> Any:
        return SimpleNamespace(position=SimpleNamespace(x=0.5, y=70.0, z=0.5), facing=SimpleNamespace(yaw=0.0, pitch=pitch),
                               targeted_block=SimpleNamespace(x=block[0], y=block[1], z=block[2]), targeted_block_id="minecraft:warped_nylium",
                               targeted_fluid=lambda: fluid)

    lava = (SimpleNamespace(x=0, y=69, z=6), "minecraft:flowing_lava")
    # level ground (top y 70 - 1 = 69) to z 3, a one-block dip from z 4 with lava in it from z 6
    views = {69.7: look(69.7, (0, 69, 1)), 49.2: look(49.2, (0, 69, 1)), 35.2: look(35.2, (0, 69, 2)), 26.8: look(26.8, (0, 68, 5)),
             21.6: look(21.6, (0, 68, 6), lava), 17.9: look(17.9, (0, 68, 7), lava), 15.4: look(15.4, (0, 68, 8), lava)}
    prims = DirectPrims(None)

    async def probe_look(ctx: Any, mc: Any, yaw: float, pitch: float, s: Any = None) -> Any:
        return views[pitch]

    prims._probe_look = probe_look  # type: ignore[method-assign]
    near, lava_at, wall = await prims._near_ground(SimpleNamespace(), SimpleNamespace(sneak_held=False, facts=None), 0.0, 70.0, None)
    assert lava_at == "0,69,6", (near, lava_at, wall)


async def test_closing_the_profiler_chart_while_crouched_keeps_the_debug_screen():
    """Live 2026-10-23 RSG-9-r13: bridging crouched, every close of the profiler chart hid F3. In 1.16 letting go of F3
    toggles the debug screen and shows the chart if Shift (the crouch key) is down; Shift+F3 with the screen on turns it
    off. The close lifts the crouch for F3 off / on and pins it again."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import close_profiler_chart

    game = SimpleNamespace(debug=True, chart=True)
    pinned = {"key.keyboard.left.shift"}

    class Body:
        controller = SimpleNamespace(pinned=pinned)
        keymap = SimpleNamespace(physical=lambda name: "key.keyboard.left.shift")
        lease_active = True

        async def press_chord(self, chord: Any) -> None:
            shift = "SHIFT" in getattr(chord, "name", str(chord)) or "key.keyboard.left.shift" in pinned
            game.debug = not game.debug
            game.chart = game.debug and shift

        async def hold_sneak(self, on: bool) -> Any:
            (pinned.add if on else pinned.discard)("key.keyboard.left.shift")
            return SimpleNamespace(ok=True)

    class Mc:
        async def ensure_running(self) -> None:
            return None

        async def wait(self, n: int) -> None:
            return None

        async def snap_motor(self) -> Any:
            return SimpleNamespace(profiler_chart=game.chart if game.debug else None, position=(0.5, 70.0, 0.5) if game.debug else None)

    chart = await close_profiler_chart(SimpleNamespace(body=Body()), Mc())
    assert chart is False and game.debug and not game.chart, (chart, game)
    assert "key.keyboard.left.shift" in pinned  # crouched again after


async def test_closing_the_profiler_chart_brings_f3_back_when_a_press_is_missed():
    """Live 2026-10-27 EC2 i1: after crouched bridges, each close of the chart left open lost F3 (f3_unreadable) until a
    pie_scan brought it back. A press the client misses leaves the debug screen off; the close presses F3 once more."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import close_profiler_chart

    game = SimpleNamespace(debug=True, chart=True, presses=0)

    class Body:
        controller = SimpleNamespace(pinned=set())
        keymap = SimpleNamespace(physical=lambda name: "key.keyboard.left.shift")
        lease_active = True

        async def press_chord(self, chord: Any) -> None:
            game.presses += 1
            if game.presses == 1:
                return  # the first press lost on a slow frame
            game.debug = not game.debug
            game.chart = False

        async def hold_sneak(self, on: bool) -> Any:
            return SimpleNamespace(ok=True)

    class Mc:
        async def ensure_running(self) -> None:
            return None

        async def wait(self, n: int) -> None:
            return None

        async def snap_motor(self) -> Any:
            return SimpleNamespace(profiler_chart=game.chart if game.debug else None, position=(0.5, 70.0, 0.5) if game.debug else None)

    chart = await close_profiler_chart(SimpleNamespace(body=Body()), Mc())
    assert game.debug and not game.chart and chart is False, (chart, game)


def _corridor_to_a_crevice():
    """A stone mass on the floor (top y 70), a 1x2 corridor south along x=0 (z 0..4), and a crevice across it from z=5
    down to y=50 (a void: nothing to place a block against); the player in the corridor's last cell, facing the crevice."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player

    w = flat_world(seed=21)
    fill(w, -3, 70, -3, 3, 74, 10, "minecraft:stone")
    fill(w, 0, 70, 0, 0, 71, 4, "minecraft:air")
    fill(w, -3, 50, 5, 3, 74, 8, "minecraft:air")
    give(w, ("minecraft:netherrack", 16))
    place_player(w, 0.5, 70.0, 4.5, yaw=0.0, pitch=10.0)
    return w


async def test_seal_steps_back_and_plugs_the_tunnel_toward_an_opening_in_the_sim():
    """Live 2026-10-23 RSG-9-r14: a tunnel broke into a fortress crevice with blazes and a wither skeleton; shelter could
    not fill the opening over the void and put its blocks into the tunnel behind the player instead; dead."""
    from rsg.core.outcome import OutcomeStatus

    w = _corridor_to_a_crevice()
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "seal"}], "hazard_gate": False}, tick_budget=600)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert 3.0 <= w.player.z < 4.0 and abs(w.player.y - 70.0) < 0.01, (w.player.x, w.player.y, w.player.z)
    assert [w.block_name(w.player.dim, 0, y, 4) for y in (70, 71)] == ["minecraft:netherrack"] * 2
    assert "seal: stepped back" in (out.detail or ""), out.detail


async def test_seal_says_so_when_the_way_back_is_blocked_in_the_sim():
    from rsg.bodies.sim.testkit import fill
    from rsg.core.outcome import OutcomeStatus

    w = _corridor_to_a_crevice()
    fill(w, 0, 71, 3, 0, 71, 3, "minecraft:dirt")  # a block at head height in the cell behind
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "seal"}], "hazard_gate": False}, tick_budget=600)
    assert out.status is OutcomeStatus.FAILED and "not open" in (out.detail or ""), (out.reason, out.detail)
    assert 4.0 <= w.player.z, w.player.z


async def test_a_tunnel_stops_at_a_fortress_wall_instead_of_cutting_into_a_corridor_in_the_sim():
    """Live 2026-10-23 RSG-9-r14: a tunnel at fortress level cut 4 nether bricks into a corridor beside a wither skeleton
    (20 -> 0). A tunnel never cuts a fortress wall; the stop says to go under the fortress."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=23)
    fill(w, -3, 70, -2, 3, 74, 12, "minecraft:netherrack")
    fill(w, 0, 70, 0, 0, 71, 0, "minecraft:air")  # the player's own cell
    fill(w, -3, 70, 4, 3, 74, 4, "minecraft:nether_bricks")  # a fortress wall 4 blocks south
    fill(w, -3, 70, 5, 3, 73, 7, "minecraft:air")  # the corridor behind it
    give(w, ("minecraft:iron_pickaxe", 1))
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "tunnel", "n": 8}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.FAILED and out.reason == "motor.fortress_ahead", (out.reason, out.detail)
    assert "UNDER" in (out.detail or ""), out.detail
    assert [w.block_name(w.player.dim, 0, y, 4) for y in (70, 71)] == ["minecraft:nether_bricks"] * 2
    assert w.player.z < 4.0, w.player.z


async def test_a_dig_underwater_stops_when_the_air_runs_low():
    """Live 2026-10-23 FULL_rsg_village: mine_target on gravel underwater ran 26 s through the low-air alarm and the
    drowning, 20 -> 0. The dig watcher stops a dig when the air bar falls under LOW_AIR_STOP."""
    import asyncio
    from types import SimpleNamespace

    from rsg.commander.direct_skill import LOW_AIR_STOP, guarded

    state = {"hud": SimpleNamespace(health=20.0, on_fire=False, in_lava_overlay=False, air=10)}
    view = lambda: SimpleNamespace(hud=SimpleNamespace(known=True, value_or_none=lambda: state["hud"]))  # noqa: E731
    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), views=SimpleNamespace(latest=view))

    class MC:
        released = 0

        async def release(self) -> None:
            MC.released += 1

    cancelled = {"v": False}

    async def dig():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled["v"] = True
            raise

    async def breathe_out():
        await asyncio.sleep(0.4)
        state["hud"] = SimpleNamespace(health=20.0, on_fire=False, in_lava_overlay=False, air=LOW_AIR_STOP - 1)

    asyncio.ensure_future(breathe_out())
    out = await guarded(ctx, MC(), dig(), {"damage_stop": True}, "mine_target", back_out=False)
    assert out.reason == "direct.low_air" and "swim up" in out.detail, out
    assert cancelled["v"] and MC.released >= 1


async def test_a_dig_decided_while_hurt_still_stops_when_it_keeps_losing_health():
    """Live 2026-10-23 FULL_rsg_village: a mine_target started at 8 HP (the response, damage_stop off) went on while a cave
    spider bit, 8 -> 0. A response stops once it has lost RESPONSE_LOSS_LIMIT more, like the moves."""
    import asyncio
    from types import SimpleNamespace

    from rsg.commander.direct_skill import RESPONSE_LOSS_LIMIT, guarded

    state = {"hud": SimpleNamespace(health=8.0, on_fire=False, in_lava_overlay=False, air=10)}
    view = lambda: SimpleNamespace(hud=SimpleNamespace(known=True, value_or_none=lambda: state["hud"]))  # noqa: E731
    ctx = SimpleNamespace(call=SimpleNamespace(skill="direct.prims", call_id="t", params={}), views=SimpleNamespace(latest=view))

    class MC:
        async def release(self) -> None:
            return None

    async def dig():
        await asyncio.sleep(5)

    async def bitten():
        await asyncio.sleep(0.3)
        state["hud"] = SimpleNamespace(health=7.0, on_fire=False, in_lava_overlay=False, air=10)  # a small loss: runs on
        await asyncio.sleep(0.4)
        state["hud"] = SimpleNamespace(health=8.0 - RESPONSE_LOSS_LIMIT, on_fire=False, in_lava_overlay=False, air=10)

    asyncio.ensure_future(bitten())
    out = await guarded(ctx, MC(), dig(), {"damage_stop": False}, "mine_target", back_out=False)
    assert out.reason == "direct.damaged", out


async def test_a_sprint_jump_on_flat_ground_is_not_stopped_as_a_drop_in_the_sim():
    """Live 2026-10-23 FULL_rsg_village: sprint-jumps over gently rising desert stopped 'the ground falls away' (the
    look-ahead ran from the top of a jump); the pilot then strafed blind to get around the check."""
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=31)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint", "jump"], "ticks": 120}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "DROP AHEAD" not in (out.detail or ""), out.detail
    assert w.player.z > 20.0, w.player.z


def test_a_call_stopped_after_a_fight_keeps_the_fight_summary():
    """Live 2026-10-23 FULL_rsg_village i2: a zombie fight stopped by the damage check (12 -> 4) dropped the fight's own
    summary, so neither the pilot nor the operator saw the swings, the hits or how the fight ended."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import stopped_detail

    fight = "fight: 9 swings (2 with a hurt flash on the mob), 200 ticks; ended: cap; health 12 -> 4"
    out = SimpleNamespace(reason="direct.damaged", detail="health 12 -> 4 during fight: still losing health")
    d = stopped_detail("fight box=720/0/1280/520", out, ["look_abs"], [fight], None)
    assert d.startswith("fight box=720/0/1280/520 -> direct.damaged (health 12 -> 4") and "done before: look_abs" in d
    assert fight in d

    # a note the stop already carries (fight's own "no frame" failure) is not repeated; a warning still leads
    out = SimpleNamespace(reason="direct.primitive_error", detail=fight)
    d = stopped_detail("fight", out, [], [fight], "warn: x")
    assert d.startswith("warn: x; fight -> direct.primitive_error") and d.count("9 swings") == 1


@pytest.mark.parametrize("plant", ["minecraft:twisting_vines_plant", "minecraft:twisting_vines", "minecraft:warped_roots"])
async def test_twisting_vines_on_the_path_are_not_verified_ground(plant):
    """Live 2026-10-29 EC2 i2: a forward walk in the warped forest read twisting vines over a gap as floor (the ground
    plant rule takes the block under a plant for its ground) and fell 7 blocks, 19 -> 15; a ghast's third fireball then
    killed it at 3. Twisting vines grow up out of holes, so the walk stops before them and says so; roots still count."""
    import math as m
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims

    feet = 70.0  # standing on y 69; every look meets a plant one block up (its ground would be y 69)

    def look(pitch: float) -> Any:
        d = (1.62 - 0.5) / m.tan(m.radians(pitch))  # where the ray meets the plant's middle
        return SimpleNamespace(position=SimpleNamespace(x=0.5, y=feet, z=0.5), facing=SimpleNamespace(yaw=0.0, pitch=pitch),
                               targeted_block=SimpleNamespace(x=0, y=70, z=int(0.5 + d)), targeted_block_id=plant,
                               targeted_fluid=lambda: None)

    prims = DirectPrims(None)

    async def probe_look(ctx: Any, mc: Any, yaw: float, pitch: float, s: Any = None) -> Any:
        return look(pitch)

    prims._probe_look = probe_look  # type: ignore[method-assign]
    mc = SimpleNamespace(sneak_held=False, facts=None, snap_motor=None)
    near, lava_at, wall = await prims._near_ground(SimpleNamespace(), mc, 0.0, feet, None)
    if "twisting" in plant:
        assert near is None and lava_at is None and not wall and prims._vines_at is not None, (near, wall, prims._vines_at)

        async def snap() -> Any:
            return look(10.0)

        mc.snap_motor = snap
        stop, _pitch, seen, _step = await prims._ground_ahead_checked(SimpleNamespace(), mc, None)
        assert stop is not None and stop.startswith("VINES AHEAD at 0,70,") and seen is None, stop
    else:
        assert near is not None and near >= 3.0 and prims._vines_at is None, (near, wall)


async def test_water_on_the_path_is_not_a_drop():
    """Live 2026-10-23 RSGW-56: rowing a boat along the coast, every forward move stopped 'DROP AHEAD': the look-ahead's
    rays pass through water (F3's targeted block is the sea floor 4+ below) while F3's targeted fluid is the water itself."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import PROBE_COARSE, PROBE_PITCHES, DirectPrims

    feet = 62.1  # seated in a boat on the sea (water blocks at y 62, the floor at 57)

    def look(pitch: float) -> Any:
        import math as m

        d = (1.6 + 0.9) / m.tan(m.radians(pitch))  # where the ray meets the water's surface
        z = int(0.5 + d)
        return SimpleNamespace(position=SimpleNamespace(x=0.5, y=feet, z=0.5), facing=SimpleNamespace(yaw=0.0, pitch=pitch),
                               targeted_block=SimpleNamespace(x=0, y=57, z=z + 4), targeted_block_id="minecraft:sand",
                               targeted_fluid=lambda: (SimpleNamespace(x=0, y=62, z=z), "minecraft:water"))

    prims = DirectPrims(None)

    async def probe_look(ctx: Any, mc: Any, yaw: float, pitch: float, s: Any = None) -> Any:
        return look(pitch)

    prims._probe_look = probe_look  # type: ignore[method-assign]
    near, lava_at, wall = await prims._near_ground(SimpleNamespace(), SimpleNamespace(sneak_held=False, facts=None), 0.0, feet, None)
    assert lava_at is None and not wall and near is not None and near >= 3.0, (near, lava_at, wall)
    assert PROBE_COARSE and PROBE_PITCHES

    # swimming at the surface (live 2026-10-24 RSGX-23): the feet at 61.9 are below the y 62 surface block
    feet = 61.9
    near, lava_at, wall = await prims._near_ground(SimpleNamespace(), SimpleNamespace(sneak_held=False, facts=None), 0.0, feet, None)
    assert lava_at is None and not wall and near is not None and near >= 3.0, (near, lava_at, wall)


async def test_the_look_ahead_reads_the_real_snapshots_fluid_property():
    """Live 2026-10-24: the motor Snapshot's targeted_fluid is a property; the look-ahead read it as a method behind
    callable(...), so all 4419 traced looks read no fluid (the coarse lava stop and the water rules never ran live).
    Real Snapshots here, not fakes with a lambda."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import PROBE_COARSE, PROBE_PITCHES, DirectPrims, fluid_of
    from rsg.core.observation import F3Readout, Observation, ObsChannel, Reading
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp
    from rsg.core.units import BlockPos, Facing, Vec3
    from rsg.motor.sense import Snapshot

    st = Stamp(tick=1, wall=1.0)

    def snap(pitch: float, feet: float, block: tuple[int, int, int], fluid: tuple[tuple[int, int, int], str] | None) -> Snapshot:
        f3 = F3Readout(xyz=Vec3(0.5, feet, 0.5), facing=Facing(0.0, pitch), targeted_block=BlockPos(*block), targeted_block_id="minecraft:sand",
                       targeted_fluid=None if fluid is None else BlockPos(*fluid[0]), targeted_fluid_id=None if fluid is None else fluid[1])
        obs = Observation(frame_id=None, stamp=st, body_kind="pixel", readings={ObsChannel.F3: Reading.ok(f3, provenance=Provenance.PIXEL_OVERLAY, stamp=st, source="f3")})
        return Snapshot(obs)

    assert fluid_of(snap(30.0, 70.0, (0, 69, 2), ((0, 62, 3), "minecraft:water")))[1] == "minecraft:water"
    assert fluid_of(snap(30.0, 70.0, (0, 69, 2), ((0, 69, 2), "minecraft:empty"))) is None

    import math as m

    def run(feet: float, fluid_for) -> Any:
        prims = DirectPrims(None)

        async def probe_look(ctx: Any, mc: Any, yaw: float, pitch: float, s: Any = None) -> Any:
            d = (1.6 + 0.9) / m.tan(m.radians(pitch))
            z = int(0.5 + d)
            return snap(pitch, feet, (0, 55, z + 4), fluid_for(z))

        prims._probe_look = probe_look  # type: ignore[method-assign]
        return prims._near_ground(SimpleNamespace(), SimpleNamespace(sneak_held=False, facts=None), 0.0, feet, None)

    near, lava_at, wall = await run(61.9, lambda z: ((0, 62, z), "minecraft:water"))  # swimming at the surface
    assert lava_at is None and near is not None and near >= 3.0, (near, lava_at, wall)
    near, lava_at, wall = await run(70.0, lambda z: ((0, 69, z), "minecraft:lava"))  # lava on the path
    assert lava_at is not None, (near, lava_at, wall)
    assert PROBE_COARSE and PROBE_PITCHES


def test_in_lava_now_reads_the_overlay_or_burning_with_lava_in_the_feet_cell():
    """Live 2026-10-29 EC2 i1: burning in a lava flow on its own stairs, the escape move up them was refused "LAVA AHEAD"
    for the lava in its own cell (598,70,148), feet at 598.4 70.9 148.5 (7 -> dead)."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import in_lava_now

    pos = SimpleNamespace(x=598.4, y=70.9, z=148.5)
    feet = SimpleNamespace(x=598.5, y=70.5, z=148.5)
    ahead = SimpleNamespace(x=597.5, y=70.5, z=148.5)
    snap = lambda **hud: SimpleNamespace(position=pos, hud=SimpleNamespace(in_lava_overlay=False, on_fire=False, **{**{}, **hud}))  # noqa: E731
    assert in_lava_now(SimpleNamespace(position=pos, hud=SimpleNamespace(in_lava_overlay=True, on_fire=False)), [])
    assert in_lava_now(SimpleNamespace(position=pos, hud=SimpleNamespace(in_lava_overlay=False, on_fire=True)), [feet])
    assert not in_lava_now(SimpleNamespace(position=pos, hud=SimpleNamespace(in_lava_overlay=False, on_fire=True)), [ahead])
    assert not in_lava_now(SimpleNamespace(position=pos, hud=SimpleNamespace(in_lava_overlay=False, on_fire=False)), [feet])
    del snap


async def test_an_escape_from_inside_lava_walks_on_through_lava_ahead_in_the_sim():
    """Live 2026-10-29 EC2 i1: burning in a lava flow on its own stairs, the escape move up them was refused "LAVA AHEAD"
    for the flowing lava around its feet (7 -> dead). Decided while hurt (damage_stop False) from a lava cell, the move
    goes on; from dry ground, lava ahead still stops it."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player

    def world(feet_in_lava: bool):
        w = flat_world(seed=7)
        fill(w, -2, 70, 1 if feet_in_lava else 2, 2, 71 if feet_in_lava else 70, 3, "minecraft:lava")  # deep enough to reach the eyes when stood in
        place_player(w, 0.5, 70.0, 1.5, yaw=0.0, pitch=10.0)  # facing south (+Z) through it
        return w

    for damage_stop in (False, True):  # (live 2026-10-30 EC2 i2: also a move decided at full health, fallen into the lava sea)
        w = world(True)
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 30}], "damage_stop": damage_stop}, tick_budget=2400)
        assert "already standing in lava" in (out.detail or ""), (damage_stop, out.reason, out.detail)
        assert w.player.z > 2.2, (damage_stop, w.player.z, out.detail)  # forward through the lava, not refused, not backed out (z 1.5)

    w = world(False)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 30}], "damage_stop": False}, tick_budget=2400)
    assert (out.reason == "direct.lava_ahead" or "LAVA AHEAD" in (out.detail or "")) and "already standing in lava" not in (out.detail or ""), (out.reason, out.detail)
    assert w.player.z < 2.0, (w.player.z, out.detail)


def _end_fountain(seed: int = 21, half: int = 24):
    """A sim End with the exit fountain's geometry at Y0 = 68 (the pit floor), the ground's top block at 69 (feet 70):
    the pit (inside the bedrock ring, one block deep), the ring level with the ground, the pillar at x 0, z 0."""
    from rsg.bodies.sim.testkit import fill, flat_world, set_block
    from rsg.core.units import Dimension

    w = flat_world(seed=seed, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70, half=half)
    fill(w, -12, 60, -12, 12, 69, 12, "minecraft:end_stone")
    ring = {(3, -1), (3, 0), (3, 1), (-3, -1), (-3, 0), (-3, 1), (-1, 3), (0, 3), (1, 3), (-1, -3), (0, -3), (1, -3), (2, 2), (2, -2), (-2, 2), (-2, -2)}
    for x in range(-2, 3):
        for z in range(-2, 3):
            if abs(x) + abs(z) <= 3:
                set_block(w, x, 68, z, "minecraft:bedrock")
                set_block(w, x, 69, z, "minecraft:air")
    for x, z in ring:
        set_block(w, x, 69, z, "minecraft:bedrock")
    for y in range(69, 73):
        set_block(w, 0, y, 0, "minecraft:bedrock")
    return w


async def _route_world(seed: int, gap: bool):
    from rsg.bodies.sim.testkit import fill, give, place_player

    w = _end_fountain(seed=seed, half=64)
    if gap:
        fill(w, 34, 55, 6, 37, 69, 18, "minecraft:air")  # a chasm across the route's z 12 line, 15 deep
    place_player(w, 55.5, 70.0, 0.5, yaw=90.0, pitch=10.0)
    give(w, ("minecraft:cobblestone", 64), ("minecraft:iron_pickaxe", 1), ("minecraft:cooked_beef", 8))
    h, reg = await _sim_direct(w)
    return w, h, reg


async def test_end_route_goes_off_the_tower_line_then_west_in_one_call_in_the_sim():
    """The user 2026-11-15: "it deadass has to essentially traverse straight from where it spawns" (live 11-12: 38
    actions and ~12 minutes from the platform to the ring). end_route: south off the z 0 line (a tower stands on it 42
    east of the pillar) to z 12, then west along it to 22 east, in one action."""
    from rsg.core.outcome import OutcomeStatus

    w, h, reg = await _route_world(52, gap=False)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "end_route"}], "hazard_gate": False}, tick_budget=4000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    p = w.player
    assert abs(p.x - 22.5) <= 2.0 and abs(p.z - 12.5) <= 2.0 and p.y >= 69.9, ((p.x, p.y, p.z), out.detail)
    assert "end_route: from" in (out.detail or ""), out.detail


async def test_end_route_bridges_a_chasm_at_its_height_in_the_sim():
    """A chasm across the route: the walk's look-ahead stops at the drop, and end_route bridges it at the current height
    (cobblestone, crouched) and walks on."""
    from rsg.core.outcome import OutcomeStatus

    w, h, reg = await _route_world(53, gap=True)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "end_route"}], "hazard_gate": False}, tick_budget=6000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    p = w.player
    assert abs(p.x - 22.5) <= 2.0 and abs(p.z - 12.5) <= 2.0 and p.y >= 69.9, ((p.x, p.y, p.z), out.detail)
    assert "1 bridges" in (out.detail or "") or "2 bridges" in (out.detail or ""), out.detail


async def test_bed_setup_builds_the_one_cycle_cover_in_the_sim():
    """The user 2026-10-30: at the fountain, place the obsidian for a one-cycle, then back off and wait. bed_setup, from
    the ground cell 4 east 2 south of the pillar, stands a two-high obsidian column on the ground at 5 east 1 south (the
    floating bed S is clicked on its top's north face) and a shield obsidian on the ground at 4 east 0 south
    (live/end/layout_check.py: 1 HP to the player in the pit stance per bed). A second call keeps what is built."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain()
    place_player(w, 4.5, 70.0, 2.5, yaw=-90.0, pitch=20.0)  # the build cell, on the ground west of the column
    give(w, ("minecraft:diamond_pickaxe", 1), ("minecraft:obsidian", 4))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_setup"}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    got = {c: w.block_name(Dimension.END, *c) for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0))}
    assert all(v.endswith("obsidian") for v in got.values()), (got, out.detail)
    assert "bed_setup: ready" in (out.detail or ""), out.detail
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_setup"}], "hazard_gate": False}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED and "already built" in (out.detail or ""), (out.reason, out.detail)


async def test_bed_setup_stands_up_from_the_sneak_mode_in_the_sim():
    """Live 2026-11-07 END-51: bed_setup ran in the sneak mode the pilot had turned on two decisions before, its aims
    solved for the standing eye; the column's top obsidian met the bottom's south side 0.35 lower and went onto bed W's
    foot (5,62,2). There it hid the ground under W ("no ground for bed W"), so every bed went to S, where the low-sitting
    dragon's head broke all 7. Now bed_setup stands up first, as bed_bomb does."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=27)
    place_player(w, 4.57, 70.0, 2.52, yaw=105.5, pitch=71.7)  # where and how it stood, live
    give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:obsidian", 4), ("minecraft:cobblestone", 16))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_setup"}], "hazard_gate": False, "sneak_mode": True}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    got = {c: w.block_name(Dimension.END, *c) for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0), (5, 70, 2))}
    assert [got[c].endswith("obsidian") for c in got] == [True, True, True, False], (got, out.detail)
    assert "no ground for bed W" not in (out.detail or ""), out.detail


async def test_bed_setup_mines_bed_ws_cell_or_says_why_not_in_the_sim():
    """A block left in bed W's cell (5 east 2 south, one above the ground) covers the ground's top under it, which then
    reads missing: bed_setup mines it; an obsidian there (the kit's iron pickaxe cannot) is named, and the setup still
    completes with bed_bomb starting on S."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for stray in ("minecraft:cobblestone", "minecraft:obsidian"):
        w = _end_fountain(seed=27)
        for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0)):
            w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
        w.store(Dimension.END).set(5, 70, 2, w.blocks.id(stray), 0)
        place_player(w, 4.5, 70.0, 2.5, yaw=-90.0, pitch=20.0)
        give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:obsidian", 1), ("minecraft:cobblestone", 16))
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_setup"}], "hazard_gate": False}, tick_budget=2400)
        assert out.status is OutcomeStatus.SUCCEEDED, (stray, out.reason, out.detail)
        if stray.endswith("cobblestone"):
            assert w.block_name(Dimension.END, 5, 70, 2) == "minecraft:air" and "mined 5,70,2" in (out.detail or ""), (w.block_name(Dimension.END, 5, 70, 2), out.detail)
            assert "no ground for bed W" not in (out.detail or ""), out.detail
        else:
            assert "obsidian stands in bed W's cell 5,70,2" in (out.detail or ""), out.detail


async def test_bed_bomb_fires_the_ground_bed_then_the_floating_bed_in_the_sim():
    """From the pit stance (2 east, 0 south): the first bed on the ground spot W (foot 5 east 2 south), the next ones
    floating one block up beside the column (foot 5 east 0 south, clicked on the column top's north face), each pillow one
    cell east, each clicked END_BED_GAP_TICKS after the last blast; the obsidian keeps the player's loss small."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=24)
    for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 2.5, 69.0, 0.5, yaw=-90.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 3), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_bomb", "n": 3}], "hazard_gate": False, "damage_stop": False}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    heads = [tuple(e.data["head"]) for e in w.events("bed_exploded")]
    assert heads == [(6, 70, 2), (6, 71, 0), (6, 71, 0)], (heads, out.detail)
    assert "bed 1 (W) exploded" in (out.detail or "") and "bed 3 (S) exploded" in (out.detail or ""), out.detail
    assert w.player.health >= 14.0, (w.player.health, out.detail)


async def test_bed_bomb_sees_its_bed_from_anywhere_in_the_stance_cell_in_the_sim():
    """Live 2026-11-08 END-52: a bed placed on S stood there, but the check aimed at its west face 0.3 up, and from the
    stance cell's east edge (x 2.8) that ray grazes the shield's top and stops on it: "no bed left in the hotbar" with
    the bed standing, and the pilot clicked it by hand (then died). The check now aims higher on the bed first."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for px in (2.22, 2.78):
        w = _end_fountain(seed=24)
        for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0), (5, 70, 2)):  # W blocked: every bed on S
            w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
        place_player(w, px, 69.0, 0.5, yaw=-90.0, pitch=-15.0)
        give(w, ("minecraft:ender_pearl", 4), ("minecraft:white_bed", 1), ("minecraft:cobblestone", 64), ("minecraft:white_bed", 1), ("minecraft:white_bed", 1))
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_bomb", "n": 3, "slots": [1, 3, 4]}], "hazard_gate": False, "damage_stop": False}, tick_budget=1200)
        assert out.status is OutcomeStatus.SUCCEEDED, (px, out.reason, out.detail)
        assert len(w.events("bed_exploded")) == 3 and "IN that spot" not in (out.detail or ""), (px, out.detail)


async def test_bed_bomb_keeps_the_beds_when_the_dragons_head_eats_the_first_in_the_sim():
    """Live 2026-11-07 END-51: the W foot held a stray obsidian (S first) and the dragon sat low, its head in the S spot.
    Each bed placed there was broken the next tick, unexploded (1.16.1 EnderDragon.checkWalls), and bed_bomb took each
    for a slot that held no bed: 7 beds gone over two perched bombs, the dragon at 200. Now the first eaten bed stops it:
    the other beds are kept, and the note says why and what W needs."""
    from rsg.bodies.sim.dragon import Dragon
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for slots in (None, [0, 1, 2]):  # live, the pilot named the bed slots
        w = _end_fountain(seed=26)
        for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0), (5, 70, 2)):  # column, shield, and the stray obsidian on the W foot
            w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
        place_player(w, 2.5, 69.0, 0.5, yaw=-90.0, pitch=0.0)
        give(w, ("minecraft:white_bed", 3), ("minecraft:cooked_beef", 4))
        d = Dragon(w, (0, 68, 0))
        w.dragon = d
        w.spawn(d)
        d.phase, d.phase_ticks, d.perch_len, d.next_breath = "perched", 0, 100000, 100000
        d.x, d.y, d.z, d.facing = -0.4, 69.9, 0.5, (1.0, 0.0)  # its head at 5.6, 71.4, 0.5: in the S foot cell (5, 71, 0)
        h, reg = await _sim_direct(w)
        act = {"do": "bed_bomb", "n": 3, **({"slots": slots} if slots else {})}
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [act], "hazard_gate": False, "damage_stop": False}, tick_budget=1200)
        assert out.status is OutcomeStatus.SUCCEEDED, (slots, out.reason, out.detail)
        eaten = [e for e in w.events("block_removed") if e.data.get("cause") == "dragon"]
        assert len(eaten) == 1 and not w.events("bed_exploded"), (slots, [e.data for e in eaten], out.detail)
        assert "IN that spot" in (out.detail or "") and "no bed left" not in (out.detail or ""), (slots, out.detail)
        assert "aimed at minecraft:obsidian (5, 70, 2)" in (out.detail or ""), (slots, out.detail)
        assert w.player.inventory.count("minecraft:white_bed") == 2, (slots, w.player.inventory.count("minecraft:white_bed"), out.detail)


async def test_landing_setup_builds_the_wall_and_landing_bomb_fires_beside_the_pillars_top_in_the_sim():
    """Research loop 2026-11-08 (docs/END_RESEARCH.md): beds going off beside the pillar's top bedrock while the dragon
    is LANDING killed it in 6-7 in every bench landing; from the pit cell 1 east, 2 south behind a 2-high obsidian wall
    each costs the player 2-3. landing_setup builds the wall; landing_bomb places each bed on the top block's east face
    facing north (its head half 1 east, 1 north of the pillar at the top's height) and clicks it."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=41)  # Y0 68: the pillar's top bedrock at 72
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)  # the pit cell 1,2
    give(w, ("minecraft:white_bed", 3), ("minecraft:obsidian", 2), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_setup"}], "hazard_gate": False}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert [w.block_name(Dimension.END, 1, y, 1) for y in (69, 70)] == ["minecraft:obsidian"] * 2, out.detail
    assert "landing_setup: ready" in (out.detail or ""), out.detail
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_bomb", "n": 2}], "hazard_gate": False, "damage_stop": False}, tick_budget=600)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    heads = [tuple(e.data["head"]) for e in w.events("bed_exploded")]
    assert heads == [(1, 72, -1), (1, 72, -1)], (heads, out.detail)
    assert "bed 2 exploded" in (out.detail or ""), out.detail
    assert w.player.health >= 14.0, (w.player.health, out.detail)


async def test_landing_bomb_loads_the_next_bed_by_pick_block_in_the_sim():
    """The user 2026-11-08: pick block for the beds. landing_bomb places a bed, pick-blocks it (1.16 survival: the bed
    item from the main inventory into the emptied hand) and clicks it (a bed block's use goes first, whatever is held),
    so beds kept in the main inventory fire one after another without the inventory screen."""
    from rsg.bodies.sim.inventory import SimStack
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=43)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 1), ("minecraft:cooked_beef", 4))  # one bed in the hotbar ...
    inv = w.player.inventory
    inv.main[12], inv.main[20] = SimStack("minecraft:white_bed", 1), SimStack("minecraft:white_bed", 1)  # ... two in the main inventory
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_bomb", "n": 3}], "hazard_gate": False, "damage_stop": False}, tick_budget=600)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert len(w.events("bed_exploded")) == 3, (len(w.events("bed_exploded")), out.detail)
    assert len(w.events("pick_block")) == 2 and "2 bed(s) loaded from the inventory by pick block" in (out.detail or ""), out.detail
    assert inv.count("minecraft:white_bed") == 0, inv.count("minecraft:white_bed")


async def test_run_in_to_the_landing_strike_cell_goes_round_its_wall_in_the_sim():
    """run_in x=1 z=2: the usual way into the pit, then round the landing_setup wall (pit cell 1,1) into the landing
    strike's cell 1,2."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=44, half=34)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 26.5, 70.0, 0.5, yaw=90.0, pitch=20.0)
    h, reg = await _sim_direct(w)
    trail: list[tuple[float, float, float]] = []
    step = w.step

    def traced() -> None:
        step()
        trail.append((w.player.x, w.player.y, w.player.z))

    w.step = traced  # type: ignore[method-assign]
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "run_in", "x": 1, "z": 2}], "hazard_gate": True}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert (math.floor(w.player.x), math.floor(w.player.z)) == (1, 2) and abs(w.player.y - 69.0) < 0.01, (w.player.x, w.player.y, w.player.z, out.detail)
    # END-58: the diagonal from (2,1) caught on the wall's corner (2,2) (the sim's step-up climbed it instead). Now
    # centred on the rim cell (2,2) first, west of it only with the body clear of the wall (z >= 2.3)
    assert any(max(abs(x - 2.5), abs(z - 2.5)) <= 0.12 and y >= 69.9 for x, y, z in trail), "never centred on the rim cell 2,2"
    assert all(z >= 2.29 for x, y, z in trail if x < 2.3 and 1.0 <= z <= 3.0 and y < 71.5), [p for p in trail if p[0] < 2.3 and 1.0 <= p[2] <= 3.0][:5]


async def test_landing_bomb_arms_a_bed_and_fires_it_at_once_in_the_sim():
    """Armed beds: placing first cost 4-6 ticks between the decision and the blast (the head moves 0.5-1 block a tick).
    landing_bomb arm=true leaves a bed waiting beside the pillar's top; the next landing_bomb clicks it at once, then
    puts the next one in place."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=45)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 3), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_bomb", "on": True}], "hazard_gate": False, "damage_stop": False}, tick_budget=300)
    assert out.status is OutcomeStatus.SUCCEEDED and "armed" in (out.detail or ""), (out.reason, out.detail)
    assert not w.events("bed_exploded") and w.block_name(Dimension.END, 1, 72, 0) == "minecraft:white_bed", out.detail
    t0 = w.tick
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_bomb"}], "hazard_gate": False, "damage_stop": False}, tick_budget=300)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    ex = w.events("bed_exploded")
    assert len(ex) == 1 and ex[0].tick - t0 <= 6, ([e.tick - t0 for e in ex], out.detail)  # the waiting bed, at once
    assert w.block_name(Dimension.END, 1, 72, 0) == "minecraft:white_bed" and "the next bed waits" in (out.detail or ""), out.detail


async def test_landing_bomb_steps_back_to_see_over_the_wall_in_the_sim():
    """Live 2026-11-08 END-54: from 0.25 nearer the wall than the cell's middle every ray to the pillar's top block's east
    face meets the wall's top ("not in view (aimed at obsidian 1,62,1)"). landing_bomb steps to the back of the cell
    first, and aims high on the face."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=46)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.25, yaw=180.0, pitch=0.0)  # near the wall, still in the cell
    give(w, ("minecraft:white_bed", 2), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_bomb", "on": True}], "hazard_gate": False, "damage_stop": False}, tick_budget=300)
    assert out.status is OutcomeStatus.SUCCEEDED and "armed" in (out.detail or ""), (out.reason, out.detail)
    assert w.block_name(Dimension.END, 1, 72, 0) == "minecraft:white_bed" and w.player.z >= 2.55, (w.player.z, out.detail)


async def test_landing_strike_fires_the_waiting_bed_when_the_detector_says_near_in_the_sim():
    """landing_strike: arms a bed, then a tick at a time asks the head detector and fires the waiting bed (re-arming the
    next) each time it says near, half a second apart at least. The sim has no frames: a stand-in detector says near
    every 15 ticks."""
    import numpy as np

    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=47)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 4), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)

    class Det:
        threshold = 0.5
        n = 0

        def reset(self):
            pass

        def p_near(self, img):
            self.n += 1
            return 1.0 if self.n % 15 == 0 else 0.0

    skill = reg.get("direct.prims")
    skill._landing_det = Det()
    skill._landing_heard = 0  # wait_perch heard it land (landing_strike's go-ahead)
    h.body.last_pixels = lambda: np.zeros((90, 160, 3), np.uint8)
    out = await h.run_skill(skill, {"actions": [{"do": "landing_strike", "ticks": 60}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    n = len(w.events("bed_exploded"))
    assert n >= 3 and "strike(s) in 60 ticks" in (out.detail or ""), (n, out.detail)
    assert all(tuple(e.data["head"]) == (1, 72, -1) for e in w.events("bed_exploded")), out.detail


async def _strike_rearm_gaps(tmp_path, monkeypatch, fast: bool) -> tuple[list[int], str, int]:
    import json

    import numpy as np

    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.units import Dimension
    from rsg.motor.context import MotorContext

    path = tmp_path / f"trace_{int(fast)}.jsonl"
    monkeypatch.setenv("RSG_LANDING_TRACE", str(path))
    monkeypatch.setenv("RSG_LANDING_FRAMES", str(tmp_path / f"frames_{int(fast)}"))
    monkeypatch.setenv("RSG_FAST_REARM", "1" if fast else "0")
    w = _end_fountain(seed=47)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 5), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)

    class Ticker:
        @property
        def ticks(self):
            return w.tick

    monkeypatch.setattr(MotorContext, "lockstep", property(lambda self: Ticker()))

    class Det:
        threshold = 0.5
        n = 0

        def reset(self):
            pass

        def p_near(self, img):
            self.n += 1
            return 1.0 if self.n % 15 == 0 else 0.0

    skill = reg.get("direct.prims")
    skill._landing_det = Det()
    skill._landing_heard = 0  # wait_perch heard it land (landing_strike's go-ahead)
    h.body.last_pixels = lambda: np.zeros((90, 160, 3), np.uint8)
    out = await h.run_skill(skill, {"actions": [{"do": "landing_strike", "ticks": 50}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    gaps = [b["lt"] - a["lt"] for a, b in zip(rows, rows[1:]) if b["fired"] > a["fired"]]
    return gaps, out.detail or "", len(w.events("bed_exploded"))


async def test_landing_strike_re_arms_without_turning_in_the_sim(tmp_path, monkeypatch):
    """2026-11-15: a fire and re-arm took 13-15 ticks (lockstep, exact): turns to check the bed and the face, each a
    tick, and waits for the bar. From the watch view the crosshair's ray meets the waiting bed and, with it gone, the
    pillar top's east face where the next goes: fire, place and pick block a tick each. The bench re-armed in 4, and a
    close hit's head is often still within 4.5 ten ticks later (live: 9 of 31)."""
    fast_gaps, fast_detail, fast_n = await _strike_rearm_gaps(tmp_path, monkeypatch, True)
    slow_gaps, _slow_detail, slow_n = await _strike_rearm_gaps(tmp_path, monkeypatch, False)
    assert fast_n >= 3 and slow_n >= 3, (fast_n, slow_n, fast_detail)
    # the sim's use advances its own tick before the wait (live lockstep: the click lands in the next pass, so ~4 there)
    assert fast_gaps and max(fast_gaps) <= 7, (fast_gaps, slow_gaps, fast_detail)
    assert slow_gaps and min(slow_gaps) >= max(fast_gaps) + 6, (fast_gaps, slow_gaps)
    assert "fast re-arm" in fast_detail, fast_detail


async def test_landing_strike_refuses_without_a_landing_heard_in_the_sim():
    """Live 2026-11-15: wait_perch said "no perch", the pilot saw the dragon pass low over the pillar and called
    landing_strike in its holding pattern; three beds went off with the head 13-30 away and the player fell 20 -> 2.
    landing_strike now fires only after wait_perch has heard LANDING or PERCHED (or a hit) lately."""
    import numpy as np

    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=54)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 3))
    h, reg = await _sim_direct(w)

    class Det:
        threshold = 0.5

        def reset(self):
            pass

        def p_near(self, img):
            return 1.0

    skill = reg.get("direct.prims")
    skill._landing_det = Det()
    h.body.last_pixels = lambda: np.zeros((90, 160, 3), np.uint8)
    out = await h.run_skill(skill, {"actions": [{"do": "landing_strike", "ticks": 40}], "hazard_gate": False, "damage_stop": False}, tick_budget=1200)
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.no_landing", (out.reason, out.detail)
    assert not w.events("bed_exploded")


async def test_landing_strike_hands_back_when_hurt_in_the_sim():
    """Live 2026-11-08 END-56: landing_strike called while the dragon strafed stood 15 health away in its cell before the
    damage stop. Hurt by something other than its own strike, it stops at once for the pilot to dodge."""
    import numpy as np

    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=48)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 2), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)

    class Det:
        threshold = 0.5
        n = 0

        def reset(self):
            pass

        def p_near(self, img):
            self.n += 1
            if self.n == 20:
                w.player.health -= 6.0  # a cloud's bite, not a strike
            return 0.0

    skill = reg.get("direct.prims")
    skill._landing_det = Det()
    skill._landing_heard = 0  # wait_perch heard it land (landing_strike's go-ahead)
    h.body.last_pixels = lambda: np.zeros((90, 160, 3), np.uint8)
    out = await h.run_skill(skill, {"actions": [{"do": "landing_strike", "ticks": 200}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    # (the runner marks any call that lost health direct.damaged: the point is that it stopped at once, with the reason)
    assert out.status is OutcomeStatus.SUCCEEDED or out.reason == "direct.damaged", (out.reason, out.detail)
    assert "ended: HURT" in (out.detail or "") and "0 strike(s) in 20 ticks" in (out.detail or ""), out.detail


def test_landing_head_detector_loads_a_model_ungated_and_gates_in_640x360_pixels(tmp_path):
    """E12 (2026-11-08): no magenta gate by default (it shut the detector after each blast's smoke); a gate, when set,
    counts 640x360 pixels whatever the frame's size."""
    import numpy as np
    import torch

    from rsg.perception import landing_head

    net = landing_head._net(6)
    path = tmp_path / "det.pt"
    torch.save({"state": net.state_dict(), "pairs": True, "threshold": 0.7}, path)
    det = landing_head.LandingHeadDetector(str(path))
    assert det.pairs and det.threshold == 0.7 and det.gate_px == 0.0
    dark = np.zeros((720, 1280, 3), np.uint8)
    pink = dark.copy()
    pink[200:240, 600:640] = (230, 40, 220)  # BGR magenta: 1600 px at 1280x720, 400 at 640x360
    assert det.p_near(dark) == 0.0  # the first frame: no motion to read (2026-11-11: zero motion read as 'near')
    assert 0.0 < det.p_near(pink) < 1.0  # ungated: the net's own answer on a real pair, even with no breath in view
    assert det.p_near(pink) == 0.0  # a repeat of the previous frame (no new render): no reading
    assert 0.0 < det.p_near(dark) < 1.0
    det.reset()
    assert det.p_near(pink) == 0.0
    assert abs(landing_head.magenta_area(pink, normalized=True) - 400.0) < 1.0
    gated = landing_head.LandingHeadDetector(str(path), gate_px=500.0)
    gated.p_near(dark)
    assert gated.p_near(pink) == 0.0
    passed = landing_head.LandingHeadDetector(str(path), gate_px=300.0)
    passed.p_near(dark)
    assert 0.0 < passed.p_near(pink) < 1.0 and passed.p_near(dark) == 0.0


def test_landing_head_detector_crops_the_centre_when_trained_so(tmp_path):
    """2026-11-15: a model trained on the frame's centre (train_head_detector.py --crop 0.5) sees the same centre live:
    the crop is read from the model and applied before the resize, at any frame size."""
    import numpy as np
    import torch

    from rsg.perception import landing_head

    path = tmp_path / "det_crop.pt"
    torch.save({"state": landing_head._net(6).state_dict(), "pairs": True, "threshold": 0.8, "crop": 0.5}, path)
    det = landing_head.LandingHeadDetector(str(path))
    assert det.crop == 0.5
    edge = np.zeros((720, 1280, 3), np.uint8)
    edge[:, :200] = 255  # only the frame's edge changes: outside the centre the model sees
    det.p_near(np.zeros((720, 1280, 3), np.uint8))
    assert det.p_near(edge) == 0.0  # the centre is the same frame again: no motion, no reading
    old = landing_head.LandingHeadDetector(str(tmp_path / "det_crop.pt"))
    old.crop = 1.0
    old.p_near(np.zeros((720, 1280, 3), np.uint8))
    assert 0.0 < old.p_near(edge) < 1.0  # the whole frame: the edge is motion


async def test_landing_actions_refuse_outside_their_cell_in_the_sim():
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = _end_fountain(seed=42)
    place_player(w, 2.5, 69.0, 0.5, yaw=-90.0, pitch=0.0)  # bed_bomb's cell, not the landing strike's
    give(w, ("minecraft:white_bed", 1), ("minecraft:obsidian", 2))
    h, reg = await _sim_direct(w)
    for act in ("landing_setup", "landing_bomb"):
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": act}], "hazard_gate": False}, tick_budget=300)
        assert out.status is OutcomeStatus.FAILED and "stand in the cell x 1, z 2" in (out.detail or ""), (act, out.reason, out.detail)


async def test_bed_actions_refuse_outside_the_stance_in_the_sim():
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = _end_fountain(seed=22)
    place_player(w, 7.5, 70.0, 0.5, yaw=90.0, pitch=20.0)  # on the ground east of the ring, in neither cell
    give(w, ("minecraft:obsidian", 4), ("minecraft:white_bed", 1))
    h, reg = await _sim_direct(w)
    for act in ("bed_setup", "bed_bomb"):
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": act}], "hazard_gate": False}, tick_budget=400)
        assert out.status is OutcomeStatus.FAILED and "stand in the cell x" in (out.detail or ""), (act, out.reason, out.detail)


async def test_an_escape_in_the_end_steps_down_a_short_drop_a_calm_move_stops_in_the_sim():
    """Live 2026-10-30 END-2: out of a buried platform's staircase into a dragon fireball's cloud (~6 a second), the
    sideways sprint stopped at a 4-block drop after 1.9 blocks and the player died in the cloud. In the End a move decided
    while being hurt steps down onto ground up to END_ESCAPE_DROP below; a calm move still stops at PROBE_DROP."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for escape in (True, False):
        w = flat_world(seed=31, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
        fill(w, -12, 60, -12, 12, 69, 30, "minecraft:end_stone")
        fill(w, -12, 65, 4, 12, 69, 30, "minecraft:air")  # 5 lower from z=4 on (top at 64)
        place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 40}], "hazard_gate": False, "damage_stop": not escape}, tick_budget=900)
        assert out.status is OutcomeStatus.SUCCEEDED, (escape, out.reason, out.detail)
        if escape:
            assert w.player.y < 66.0 and w.player.z > 4.5, (w.player.y, w.player.z, out.detail)
        else:
            assert abs(w.player.y - 70.0) < 0.01 and w.player.z < 4.3, (w.player.y, w.player.z, out.detail)


async def test_wait_perch_comes_back_on_the_growl_a_fireball_or_a_hit():
    """The user 2026-10-30: be ready for the perch by observation. wait_perch runs the world in short steps and comes
    back when the dragon sits on the fountain (its wingbeat or its roar replayed at three polls in a row), shoots, or the
    player is hurt; one growl or the slow wingbeat of a flying dragon is not a perch (live END-8, END-11)."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.units import Dimension

    def line(key, text, age=None):
        return SimpleNamespace(key=key, text=text, direction=SimpleNamespace(value="left"), age_s=age)

    def frame(*lines, health=20.0):
        return SimpleNamespace(subtitles=list(lines), health=health)

    last: dict = {}

    async def run(frames, ticks=200):
        seq = list(frames)
        waited = []
        clock = [0.0]

        async def wait(n):
            waited.append(n)
            clock[0] += 0.5  # half a second of wall time a poll

        async def snap():
            return seq.pop(0) if len(seq) > 1 else seq[0]

        async def snap_motor():
            return SimpleNamespace(dimension=Dimension.END, health=20.0)

        async def noop():
            return None

        mc = SimpleNamespace(wait=wait, snap=snap, snap_motor=snap_motor, ensure_running=noop)
        ctx = SimpleNamespace(body=SimpleNamespace(capture=noop), views=SimpleNamespace(latest=lambda: None), call=SimpleNamespace(abort_conditions=()),
                              clock=SimpleNamespace(igt_ticks=lambda: 555))
        hp = {"notes": []}
        prims = DirectPrims(None)
        prims._clock = lambda: clock[0]
        out = await prims._wait_perch(ctx, mc, ticks, hp)
        last["fired"] = prims.__dict__.get("_fireball_tick")
        return out, hp["notes"][0], sum(waited)

    G, F, S = "subtitles.entity.ender_dragon.growl", "subtitles.entity.ender_dragon.flap", "subtitles.entity.ender_dragon.shoot"
    quiet = frame()
    # the perched roar: the growl replayed every tick, so always young
    out, note, t = await run([quiet, quiet] + [frame(line(G, "Dragon growls", 0.05))] * 4)
    assert out is None and note.startswith("wait_perch: PERCHED") and "growls" in note and t == 50, (note, t)
    out, note, t = await run([quiet] + [frame(line(G, "Dragon growls"))] * 5)
    assert note.startswith("wait_perch: PERCHED") and t == 50, (note, t)
    # one growl of a flying dragon: it ages half a second a poll
    out, note, t = await run([quiet, frame(line(G, "Dragon growls", 0.1)), frame(line(G, "Dragon growls", 0.6)), frame(line(G, "Dragon growls", 1.1)), quiet], ticks=100)
    assert "no perch in 100 ticks" in note and "Dragon growls" in note, (note, t)
    # a sitting dragon's wings beat every 10 ticks: the flap young at every poll, heard from far beyond 20 blocks
    out, note, t = await run([quiet] + [frame(line(F, "Dragon flaps", 0.1))] * 5)
    assert note.startswith("wait_perch: PERCHED") and "beats every half second" in note and t == 40, (note, t)
    # a flying dragon flaps every 30-55 ticks: young at one poll in three
    flying = [frame(line(F, "Dragon flaps", a)) for a in (0.1, 0.6, 1.1, 0.1, 0.6, 1.1, 0.1, 0.6, 1.1, 0.1)]
    out, note, t = await run(flying, ticks=100)
    assert "no perch in 100 ticks" in note, (note, t)
    out, note, t = await run([quiet, frame(line(S, "Dragon shoots"))])
    assert note.startswith("wait_perch: FIREBALL") and t == 20, note
    # a fireball's burst nearby: 1.16.1's shared "Explosion" (no unique sound event, only the stem): its cloud may form
    # at your feet and hurts a second later, so it comes back at once; an old one does not
    burst = SimpleNamespace(key=None, stem="entity.generic.explode", text="Explosion", direction=SimpleNamespace(value="none"), age_s=0.2)
    out, note, t = await run([quiet, frame(burst)])
    assert note.startswith("wait_perch: FIREBALL BURST") and "sprint 6+" in note and "not pillar" in note and t == 20, note
    out, note, t = await run([quiet, frame(SimpleNamespace(**{**burst.__dict__, "age_s": 2.0}))], ticks=40)
    assert "no perch in 40 ticks" in note, note
    out, note, t = await run([frame(health=14.0)])
    assert note.startswith("wait_perch: HURT") and t == 10, note
    assert last["fired"] == 555, last  # 2026-11-07: a hurt while waiting makes the next move an escape, as a shot does
    out, note, t = await run([quiet], ticks=50)
    assert last["fired"] is None, last
    out, note, t = await run([quiet], ticks=50)
    assert "no perch in 50 ticks" in note and t == 50, note


async def test_goto_cell_walks_onto_the_build_cell_and_down_into_the_pit_stance_in_the_sim():
    """bed_setup and bed_bomb need the player inside exact cells (x.2-x.8): goto_cell walks there from nearby and settles
    with one-tick taps; the bed_bomb stance is one block down, in the fountain's pit."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.core.outcome import OutcomeStatus

    w = _end_fountain(seed=23)
    place_player(w, 9.5, 70.0, 0.5, yaw=90.0, pitch=20.0)  # on the ground east of the ring, facing west
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 4, "z": 2}], "hazard_gate": False}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert (int(w.player.x // 1), int(w.player.z // 1)) == (4, 2) and abs(w.player.x - 4.5) <= 0.3 and abs(w.player.z - 2.5) <= 0.3, (w.player.x, w.player.z, out.detail)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 2, "z": 0}], "hazard_gate": False}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert (int(w.player.x // 1), int(w.player.z // 1)) == (2, 0) and abs(w.player.y - 69.0) < 0.01, (w.player.x, w.player.y, w.player.z, out.detail)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 40, "z": 1}], "hazard_gate": False}, tick_budget=200)
    assert out.status is OutcomeStatus.FAILED and "at most 16" in (out.detail or ""), out.detail


async def test_a_wait_in_the_end_comes_back_on_a_fireball_in_the_sim():
    """Live 2026-10-30 END-5: after dodging one fireball, a wait_ticks 400 near the fountain sat through the next (20 ->
    14, then dead). In the End a wait runs as wait_perch: it comes back on the dragon's shot, its perch growl or a hit."""
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=33, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=30.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "wait_ticks", "ticks": 60}], "hazard_gate": False}, tick_budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "wait_perch: no perch in 60 ticks" in (out.detail or ""), out.detail


async def test_mine_target_breaks_the_block_the_eye_is_inside_in_the_sim():
    """Live 2026-10-30 i2: gravel fell into the head cell on a staircase up; mine_target refused it ("no face of it faces
    the eye") and the player suffocated 12 -> 7 before a raw attack broke it. Vanilla's crosshair targets the block the
    eye is inside wherever the player looks (a ray starting inside a shape hits it): mine_target breaks it."""
    from rsg.bodies.sim.testkit import flat_world, give, place_player, set_block
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=41, dim=Dimension.OVERWORLD, floor="minecraft:stone", floor_y=70)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    set_block(w, 0, 71, 0, "minecraft:gravel")  # the head cell
    give(w, ("minecraft:iron_shovel", 1))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "mine_target", "expect": "minecraft:gravel"}], "hazard_gate": False, "damage_stop": False}, tick_budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.block_name(Dimension.OVERWORLD, 0, 71, 0).endswith(":air"), (w.block_name(Dimension.OVERWORLD, 0, 71, 0), out.detail)


async def test_bed_setup_fills_a_lower_ground_then_bed_bomb_runs_in_the_sim():
    """Live 2026-10-30 END-8: the island's ground east of the ring was one block lower than north and south (its top
    at Y0, not Y0+1): the column's and the shield's supports and bed W's ground were air. bed_setup reads Y0 off the
    bedrock ring, puts one cobblestone into each missing support, then builds as usual; bed_bomb then fires W and S."""
    from rsg.bodies.sim.testkit import give, place_player, set_block
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=25)
    for x in range(4, 10):
        for z in range(-2, 3):
            if (x, z) != (4, 2):
                set_block(w, x, 69, z, "minecraft:air")  # east of the ring the ground's top is at Y0 = 68
    place_player(w, 4.5, 70.0, 2.5, yaw=-90.0, pitch=20.0)
    give(w, ("minecraft:diamond_pickaxe", 1), ("minecraft:obsidian", 4), ("minecraft:cobblestone", 16), ("minecraft:white_bed", 3))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_setup"}], "hazard_gate": False}, tick_budget=3000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    got = {c: w.block_name(Dimension.END, *c) for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0), (5, 69, 1), (4, 69, 0), (5, 69, 2))}
    assert [v.removeprefix("minecraft:") for v in got.values()] == ["obsidian"] * 3 + ["cobblestone"] * 3, (got, out.detail)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 2, "z": 0}, {"do": "bed_bomb", "n": 2}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert [tuple(e.data["head"]) for e in w.events("bed_exploded")] == [(6, 70, 2), (6, 71, 0)], out.detail


async def test_bed_setup_stands_up_and_fills_two_deep_on_a_ground_two_under_the_ring_in_the_sim():
    """Live 2026-10-30 END-14: east of the ring the ground's top was two under the ring's (at Y0, not Y0+2). bed_setup's
    one cobblestone could not go on the missing block below it, and from the low build cell the column bottom's top face
    was above the eye, so its top block could not go on. It now stands up on cobblestone to the ring's height and fills
    missing supports up to 3 deep; bed_bomb then fires W and S as usual."""
    from rsg.bodies.sim.testkit import fill, give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=28)
    fill(w, 4, 68, -2, 9, 69, 3, "minecraft:air")  # the ground east of the ring: its top at Y0 = 68, two under the ring's
    place_player(w, 4.5, 68.0, 2.5, yaw=-90.0, pitch=20.0)
    give(w, ("minecraft:diamond_pickaxe", 1), ("minecraft:obsidian", 4), ("minecraft:cobblestone", 16), ("minecraft:white_bed", 3))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_setup"}], "hazard_gate": False}, tick_budget=4000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "stood up 2 on cobblestone" in (out.detail or "") and abs(w.player.y - 70.0) < 0.01, (w.player.y, out.detail)
    got = {c: w.block_name(Dimension.END, *c).removeprefix("minecraft:") for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0), (5, 69, 1), (5, 68, 1), (4, 69, 0), (4, 68, 0), (5, 69, 2), (5, 68, 2))}
    assert list(got.values()) == ["obsidian"] * 3 + ["cobblestone"] * 6, (got, out.detail)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 2, "z": 0}, {"do": "bed_bomb", "n": 2}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert [tuple(e.data["head"]) for e in w.events("bed_exploded")] == [(6, 70, 2), (6, 71, 0)], out.detail


async def test_goto_cell_steps_off_the_ring_into_the_pit_toward_the_pillar_in_the_sim():
    """Live 2026-10-30 END-14: on the ring at x 3.2 z 0.5, facing the pillar, goto_cell x=2 z=0 and run_in both stopped
    with DROP AHEAD (the look-ahead read the pillar's side past the one-block step down as the far wall of a drop); the
    pilot got in with stairs dy=-1. The last 1.5 blocks go by one-tick taps, without the look-ahead."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.core.outcome import OutcomeStatus

    for do in ({"do": "goto_cell", "x": 2, "z": 0}, {"do": "run_in"}):
        w = _end_fountain(seed=29)
        place_player(w, 3.2, 70.0, 0.5, yaw=90.0, pitch=20.0)  # on the ring, facing west toward the pillar
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [do], "hazard_gate": False}, tick_budget=600)
        assert out.status is OutcomeStatus.SUCCEEDED, (do, out.reason, out.detail)
        assert (int(w.player.x // 1), int(w.player.z // 1)) == (2, 0) and abs(w.player.y - 69.0) < 0.01, (do, w.player.x, w.player.y, out.detail)


async def test_the_run_in_goes_round_the_column_into_the_pit_in_the_sim():
    """Live 2026-10-30 END-8: from the east, goto_cell x=2 z=0 ran into the column and the shield (they stand on the
    straight way in). The goal's route: goto_cell x=5 z=-2, then goto_cell x=2 z=0 over the rim into the pit."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=26)
    for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 12.5, 70.0, 0.5, yaw=90.0, pitch=20.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 5, "z": -2}, {"do": "goto_cell", "x": 2, "z": 0}], "hazard_gate": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert (int(w.player.x // 1), int(w.player.z // 1)) == (2, 0) and abs(w.player.y - 69.0) < 0.01, (w.player.x, w.player.y, w.player.z, out.detail)


async def test_the_run_in_goes_north_of_the_bed_craters_into_the_pit_in_the_sim():
    """Live 2026-10-30 END-13 (END-11 too): two bursts cratered the end stone east of the ring 2-3 blocks down (bedrock
    never craters): the old way in, goto_cell x=5 z=-2, ended in the crater under a ring 3 blocks up, and the pilot
    backed off from a perch at the rim. run_in keeps out of the blasts: from the east watch spot it sprints to 6,-6 and
    1,-5, over the ring at x 1 z -3 and down into the bowl at 1,-1, then into the pit 2,0, crouched. From the north it
    skips the first leg; from the top of a 2- or 4-high watch pillar it steps off first (a run-in moves as an End escape:
    drops up to 6, hits do not stop it)."""
    from rsg.bodies.sim.testkit import fill, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=27, half=34)
    for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    fill(w, 4, 67, -3, 9, 69, 3, "minecraft:air")  # the bed craters east of the ring: floor top 67, 3 under the ring's top
    place_player(w, 26.5, 70.0, 0.5, yaw=90.0, pitch=20.0)
    h, reg = await _sim_direct(w)
    old = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 5, "z": -2}, {"do": "goto_cell", "x": 2, "z": 0}], "hazard_gate": False}, tick_budget=2400)
    assert old.status is OutcomeStatus.FAILED, (old.reason, old.detail)
    fill(w, 22, 70, 0, 22, 71, 0, "minecraft:cobblestone")  # a 2-high watch pillar (out of the clouds on the ground)
    fill(w, 20, 70, 4, 20, 73, 4, "minecraft:cobblestone")  # a 4-high one (live END-15: run_in refused its 4-block step off)
    tops = {(22.5, 0.5): 72.0, (20.5, 4.5): 74.0}
    for start in ((26.5, 0.5), (4.5, -12.5), (22.5, 0.5), (20.5, 4.5)):
        place_player(w, start[0], tops.get(start, 70.0), start[1], yaw=90.0, pitch=20.0)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "run_in"}], "hazard_gate": False}, tick_budget=3600)
        assert out.status is OutcomeStatus.SUCCEEDED, (start, out.reason, out.detail)
        assert (int(w.player.x // 1), int(w.player.z // 1)) == (2, 0) and abs(w.player.y - 69.0) < 0.01, (w.player.x, w.player.y, w.player.z, out.detail)
        assert "run_in: in the pit, crouched" in (out.detail or ""), out.detail  # (the sim has no pinned crouch key)


async def test_a_dodge_soon_after_a_fireball_steps_down_a_short_drop_in_the_sim():
    """Live 2026-10-30 END-12: wait_perch heard the dragon shoot, the sideways sprint stopped at a 4-block drop (a calm
    move), the cloud took 20 -> 14 -> 6, dead. A move within FIREBALL_DODGE_TICKS of a heard fireball is an escape: it
    steps down onto ground up to END_ESCAPE_DROP below."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for heard in (True, False):
        w = flat_world(seed=32, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
        fill(w, -12, 60, -12, 12, 69, 30, "minecraft:end_stone")
        fill(w, -12, 65, 4, 12, 69, 30, "minecraft:air")  # 5 lower from z=4 on (top at 64)
        place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
        h, reg = await _sim_direct(w)
        prims = reg.get("direct.prims")
        if heard:
            prims._fireball_tick = w.tick
        out = await h.run_skill(prims, {"actions": [{"do": "move", "keys": ["forward"], "ticks": 40}], "hazard_gate": False}, tick_budget=900)
        if heard:  # down and out; the short fall's damage may end the move afterwards (a calm call stops on damage)
            assert out.status is OutcomeStatus.SUCCEEDED or out.reason == "direct.damaged", (out.reason, out.detail)
            assert w.player.y < 66.0 and w.player.z > 4.5, (w.player.y, w.player.z, out.detail)
        else:
            assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
            assert abs(w.player.y - 70.0) < 0.01 and w.player.z < 4.3, (w.player.y, w.player.z, out.detail)


def test_breath_fraction_counts_the_breath_magenta_in_the_world_view_only():
    """breath_check's measure: the share of the world view in the dragon's breath magenta (live END-12 death frame:
    particles BGR ~(184-233, 0-109, 193-206)); end stone and the boss bar's band at the top do not count."""
    import numpy as np

    from rsg.commander.direct_skill import BREATH_MIN, breath_fraction

    frame = np.zeros((360, 640, 3), np.uint8)
    frame[:] = (150, 215, 220)  # end stone, BGR
    assert breath_fraction(frame) == 0.0
    frame[5:20, 150:500] = (205, 55, 201)  # the boss bar's magenta, at the top: not world view
    assert breath_fraction(frame) == 0.0
    frame[180:220, 280:360] = (209, 55, 203)  # a breath cloud's particles in the middle of the view
    f = breath_fraction(frame)
    assert f >= BREATH_MIN and abs(f - (40 * 80) / (int(360 * 0.86) - int(360 * 0.08)) / 640) < 1e-6, f


async def test_breath_under_you_makes_the_next_move_an_escape():
    """Live 2026-10-30 END-14: breath_check said PURPLE UNDER YOU at 20 health, the sprint out was a calm move, stopped
    at a 4-block drop, and the cloud took 20 -> 14. Purple straight down marks the next move an escape, as a heard
    fireball does (the dodge may step down END_ESCAPE_DROP); purple only around does not."""
    from types import SimpleNamespace

    import numpy as np

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.units import Dimension

    async def run(purple_below: bool, pos=None):
        look = {"pitch": 25.0}
        prims = DirectPrims(None)
        prims._end_y0 = 62

        async def probe_look(ctx, mc, yaw, pitch, s=None):
            look["pitch"] = pitch

        prims._probe_look = probe_look
        body = SimpleNamespace(last_frame=None)
        reads = []

        async def capture():
            px = np.full((100, 160, 3), 90, np.uint8)
            if look["pitch"] > 80 and purple_below:
                px[30:60, 40:120] = (200, 40, 200)  # BGR: the breath's magenta
            body.last_frame = SimpleNamespace(pixels=px)

        async def turn(dyaw, dpitch, mode=None):
            look["pitch"] += dpitch

        body.capture = capture
        body.look = turn

        async def snap_motor():
            reads.append(1)
            return SimpleNamespace(dimension=Dimension.END, facing=SimpleNamespace(yaw=30.0, pitch=25.0), position=pos)

        ctx = SimpleNamespace(body=body, clock=SimpleNamespace(igt_ticks=lambda: 777), call=SimpleNamespace(call_id="t", skill="direct.prims"))
        hp = {"notes": []}
        out = await prims._breath_check(ctx, SimpleNamespace(snap_motor=snap_motor), hp)
        # END-37: one read and plain turns (a read after each turn passes a lockstep tick: ~13 ticks in a cloud)
        assert len(reads) == 1 and abs(look["pitch"] - 25.0) < 1e-6, (reads, look)
        # END-97 (2026-11-11): purple under the player stops the queued actions (a failure), none stops nothing
        assert (out is not None and out.reason == "direct.breath_under") is purple_below, (purple_below, out)
        return prims.__dict__.get("_fireball_tick"), hp["notes"][-1]

    tick, note = await run(True)
    assert tick == 777 and note.startswith("breath_check: PURPLE UNDER YOU"), (tick, note)
    assert "sprint out" in note and "not pillar" in note, note  # END-19, END-20: pillar n=1 in a cloud was knocked off
    tick, note = await run(False)
    assert tick is None and "no breath around" in note, (tick, note)
    # in the pit (feet on its floor): no pillar advice, one block up the perched dragon's wings shove you out (bench data)
    tick, note = await run(True, SimpleNamespace(x=2.5, y=63.0, z=0.5))
    assert tick == 777 and "in the pit" in note and "pillar n=1" not in note, note


async def test_an_end_escape_runs_on_while_the_cloud_still_hurts():
    """Live 2026-10-30 END-14: an escape decided at 14 health (the call the response to being hurt) was stopped after
    1.3 blocks by the response-loss limit (14 -> 8: one breath tick is 6) and left the player in the cloud. An End
    escape runs on; elsewhere the limit still stops a response that is not working."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import RESPONSE_LOSS_LIMIT, hurt

    async def release():
        return None

    mc = SimpleNamespace(release=release)
    ctx = SimpleNamespace(call=SimpleNamespace(call_id="t", skill="direct.prims"))
    for escape in (True, False):
        hp = {"ref": 14.0, "start": 14.0, "end_escape": escape}
        out = await hurt(ctx, mc, SimpleNamespace(health=14.0 - RESPONSE_LOSS_LIMIT), hp, "move", stop=False)
        assert (out is None) is escape, (escape, out)


async def test_breath_check_looks_around_and_restores_the_facing_in_the_sim():
    """The user 2026-10-30: a quick top-down look for the dragon's breath. breath_check looks a few blocks out each way and
    straight down, notes the purple it read (or that no frame was there), and puts the facing back."""
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=34, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
    place_player(w, 0.5, 70.0, 0.5, yaw=30.0, pitch=25.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "breath_check"}], "hazard_gate": False}, tick_budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED and "breath_check:" in (out.detail or ""), (out.reason, out.detail)
    assert abs(((w.player.yaw - 30.0 + 180.0) % 360.0) - 180.0) < 3.0 and abs(w.player.pitch - 25.0) < 3.0, (w.player.yaw, w.player.pitch)


async def test_pillar_waits_out_a_knockback_before_it_jumps_in_the_sim():
    """Live 2026-10-30 END-14: hit by a cloud on its 1-wide pillar, the pilot pillared again at once: the jump carried the
    knockback, the player slid 1.5 blocks off the top onto the ground in the cloud, the block went nowhere, and it died.
    pillar lets the sideways motion die out first, crouched (the edge holds the feet), then jumps if the middle is still
    over the block, else refuses at once: the player is never carried off the top."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=35, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
    fill(w, 0, 70, 0, 0, 71, 0, "minecraft:cobblestone")  # a 2-high pillar, the player on top
    place_player(w, 0.5, 72.0, 0.5, yaw=0.0, pitch=90.0)
    give(w, ("minecraft:cobblestone", 16))
    for kb, placed in ((0.25, False), (0.08, True)):  # a big shove leaves the middle past the edge; a small one does not
        place_player(w, 0.5, 72.0, 0.5, yaw=0.0, pitch=90.0)
        w.player.vx = kb  # the hit's knockback, still in the player's motion
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "hotbar", "slot": 1}, {"do": "pillar", "n": 1}], "hazard_gate": False, "damage_stop": False}, tick_budget=200)
        assert w.player.y >= 71.99, (kb, w.player.x, w.player.y, out.detail)  # never off the top
        if placed:
            assert out.status is OutcomeStatus.SUCCEEDED and abs(w.player.y - 73.0) < 0.01, (kb, w.player.y, out.reason, out.detail)
            break
        assert out.status is OutcomeStatus.FAILED and "middle is not over the block" in (out.detail or ""), (kb, out.reason, out.detail)


async def test_bed_bomb_aims_again_when_the_first_aim_lands_on_the_shield_in_the_sim():
    """Live 2026-10-30 END-15: at a perched roar bed_bomb came back "the S spot is not in view (aimed at obsidian, the
    shield)" twice; the pilot's next try put two beds on the head (200 -> 104). The first long turn can settle on the
    shield's top edge just under the S ray: bed_bomb aims again, then a little higher on the same face."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = _end_fountain(seed=36)
    place_player(w, 4.5, 70.0, 2.5, yaw=-90.0, pitch=20.0)
    give(w, ("minecraft:diamond_pickaxe", 1), ("minecraft:obsidian", 4), ("minecraft:cobblestone", 16), ("minecraft:white_bed", 3))
    h, reg = await _sim_direct(w)
    prims = reg.get("direct.prims")
    out = await h.run_skill(prims, {"actions": [{"do": "bed_setup"}, {"do": "goto_cell", "x": 2, "z": 0}], "hazard_gate": False}, tick_budget=3000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    real = prims._aim_at
    misses = []

    async def aim(ctx, mc, point, s=None):
        if point[2] == 1.0 and not misses:  # the S click point (its z is the column top's north face): onto the shield
            misses.append(point)
            return await real(ctx, mc, (4.5, 70.95, 0.5), s)
        return await real(ctx, mc, point, s)

    prims._aim_at = aim
    out = await h.run_skill(prims, {"actions": [{"do": "bed_bomb", "n": 2}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED and misses, (out.reason, out.detail)
    assert any(tuple(e.data["head"]) == (6, 71, 0) for e in w.events("bed_exploded")), out.detail


async def test_pillar_refuses_on_a_crouched_edge_without_stepping_about_in_the_sim():
    """Live 2026-10-30 END-15: crouched at the edge of its 9-high pillar, the middle over air, pillar was let go at the
    brink for the jump and fell 9 blocks (10 -> 4). Stepping back onto a guessed support block was worse in a cloud (live
    2026-11-07 END-17: ~40 ticks of taps, walked 3.7 blocks, 20 -> 4). pillar refuses at once with the middle over air,
    and the player stays on the top."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=37, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
    fill(w, 0, 70, 0, 0, 78, 0, "minecraft:cobblestone")  # a 9-high pillar, the player crouched on its east edge
    place_player(w, 1.2, 79.0, 0.5, yaw=0.0, pitch=90.0)  # middle over the air at x 1, held by the crouch
    w.player.sneaking = True
    give(w, ("minecraft:cobblestone", 16))
    h, reg = await _sim_direct(w)
    t0 = w.tick
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "hotbar", "slot": 1}, {"do": "pillar", "n": 1}], "hazard_gate": False, "damage_stop": False, "sneak_mode": True}, tick_budget=300)
    assert w.player.y > 78.9, (w.player.x, w.player.y, out.reason, out.detail)  # never off the top
    assert out.status is OutcomeStatus.FAILED and "middle is not over the block" in (out.detail or ""), (out.reason, out.detail)
    assert w.tick - t0 <= 10, w.tick - t0  # refused at once (a cloud costs 6 a second)


async def test_standing_up_on_a_bridge_end_over_a_drop_is_refused_in_the_sim():
    """Live 2026-10-30 EC2 i2: crouched at the end of its bridge at y 74, the middle past the last block, the pilot turned
    the crouch off and tunnelled on: it slid off, fell 44 blocks into the Nether's lava sea and burned with its kit.
    sneak on=false and tunnel refuse to stand it up with its middle over a drop; on solid ground they go on."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for do in ({"do": "sneak", "on": False}, {"do": "tunnel", "n": 2}):
        w = flat_world(seed=38, dim=Dimension.OVERWORLD, floor="minecraft:stone", floor_y=50)
        fill(w, 0, 74, -6, 0, 74, 0, "minecraft:cobblestone")  # a bridge north, ending at z 0..1 (cell 0), 24 over the floor
        place_player(w, 0.5, 75.0, 1.2, yaw=180.0, pitch=20.0)  # the middle past the end (cell z 1), held on the rim
        w.player.sneaking = True
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "sneak", "on": True}, do], "hazard_gate": False, "sneak_mode": True}, tick_budget=300)
        assert out.status is OutcomeStatus.FAILED and "middle is over a drop" in (out.detail or ""), (do, out.reason, out.detail)
        assert w.player.y > 74.9, (do, w.player.y)
    w = flat_world(seed=38, dim=Dimension.OVERWORLD, floor="minecraft:stone", floor_y=70)
    place_player(w, 0.5, 70.0, 0.5, yaw=180.0, pitch=20.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "sneak", "on": True}, {"do": "sneak", "on": False}], "hazard_gate": False}, tick_budget=300)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)


def test_pearl_aim_lobs_steeply_into_the_pit_and_refuses_out_of_reach():
    """The user 2026-11-06: pearl in at the perch. pearl_aim solves vanilla 1.16.1 pearl flight (speed 1.5, drag 0.99,
    gravity 0.03 a tick, from eye - 0.1) for a steep lob (a flat throw crosses the perched head: an entity hit teleports
    you to it) landing within a few tenths of the pit's floor; far out it refuses."""
    from rsg.commander.direct_skill import PEARL_PITCHES, pearl_aim, pearl_landing

    y0 = 62
    for dist, dz in ((12, 0.0), (22, 0.0), (30, -14.0), (34, 6.0)):
        x, z = 2.5 + dist, 0.5 + dz
        aim = pearl_aim(x, y0 + 2 + 1.62, z, 2.5, y0 + 1.0, 0.5)
        assert aim is not None, dist
        yaw, pitch, miss, flight = aim
        assert PEARL_PITCHES[0] <= pitch <= PEARL_PITCHES[1] and miss < 0.3 and 60 <= flight <= 100, (dist, aim)
        land = pearl_landing(x, y0 + 2 + 1.62, z, yaw, pitch, y0 + 1.0)
        assert land is not None and abs(land[0] - 2.5) < 0.3 and abs(land[2] - 0.5) < 0.3, (dist, land)
        land1 = pearl_landing(x, y0 + 2 + 1.62, z, yaw, pitch + 1.0, y0 + 1.0)  # one degree off still lands in the bowl
        assert land1 is not None and math.hypot(land1[0] - 0.5, land1[2] - 0.5) < 3.5, (dist, land1)
    assert pearl_aim(2.5 + 70, y0 + 3.62, 0.5, 2.5, y0 + 1.0, 0.5) is None


async def test_pearl_in_lobs_into_the_pit_from_the_watch_spot_in_the_sim():
    """The user 2026-11-06: pearl in at the perch. From 22 out on the east side, pearl_in throws a steep lob (through
    motor.throw with allow_end: use refuses pearls and the End's void gate refused them, live END-16) that lands in the
    fountain's bowl, then settles in the pit stance."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = _end_fountain(seed=39, half=34)
    place_player(w, 24.5, 70.0, 0.5, yaw=90.0, pitch=20.0)
    give(w, ("minecraft:ender_pearl", 4))
    h, reg = await _sim_direct(w)
    prims = reg.get("direct.prims")
    prims._end_y0 = 68  # (bed_setup records it; the sim fountain's pit floor)
    hp0 = w.player.health
    out = await h.run_skill(prims, {"actions": [{"do": "pearl_in"}], "hazard_gate": False, "damage_stop": False}, tick_budget=800)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert (int(w.player.x // 1), int(w.player.z // 1)) == (2, 0) and abs(w.player.y - 69.0) < 0.01, (w.player.x, w.player.y, w.player.z, out.detail)
    assert "pearl_in: thrown" in (out.detail or "") and w.player.health <= hp0 - 4.9, (w.player.health, out.detail)


async def test_pearl_down_cuts_a_long_fall_in_the_sim():
    """Live 2026-11-07 END-16: the dragon's wings flung the pilot 24 blocks over the island; its pearl was refused twice
    and the fall killed it. pearl_down throws a pearl straight down at the ground: the pearl lands first and its teleport
    ends the fall (5 damage, not ~21)."""
    from rsg.bodies.sim.testkit import flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=40, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
    place_player(w, 0.5, 94.0, 0.5, yaw=0.0, pitch=0.0)  # 24 over the ground, falling
    w.player.on_ground = False
    give(w, ("minecraft:ender_pearl", 2))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "pearl_down"}], "hazard_gate": False, "damage_stop": False}, tick_budget=200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    for _ in range(40):
        w.step()
    assert w.player.health >= 14.0 and abs(w.player.y - 70.0) < 0.01, (w.player.health, w.player.y, out.detail)


async def test_an_end_escape_may_stand_up_over_a_short_drop_in_the_sim():
    """Live 2026-11-07 END-18: crouched on a rim in a cloud, sneak on=false was refused (middle over a drop) and the
    pilot burned 10 -> 5 -> dead. In the End the response to being hurt (damage_stop False) may stand up over a drop it
    can take (END_ESCAPE_DROP: a short fall leaves a cloud's disk); a calm call is still refused."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for damage_stop, ok in ((True, False), (False, True)):
        w = flat_world(seed=41, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
        fill(w, -3, 70, -3, 3, 74, 0, "minecraft:end_stone")  # a ledge 5 over the ground, its edge at z 1
        place_player(w, 0.5, 75.0, 1.2, yaw=0.0, pitch=20.0)  # crouched on the rim, the middle past it
        w.player.sneaking = True
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "sneak", "on": True}, {"do": "sneak", "on": False}], "hazard_gate": False, "damage_stop": damage_stop}, tick_budget=200)
        assert (out.status is OutcomeStatus.SUCCEEDED) is ok, (damage_stop, out.reason, out.detail)


async def test_shot_heard_reads_a_fresh_shot_or_burst_only():
    """Live 2026-11-07 END-19: a 120-tick sprint ran on through the dragon's shot into its cloud (20 -> 14 -> 3.5). End
    walks now stop on a fresh 'Dragon shoots' or a nearby burst ('Explosion', the shared stem); old lines do not count."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import shot_heard

    def mc_with(*lines):
        async def snap():
            return SimpleNamespace(subtitles=list(lines))
        return SimpleNamespace(snap=snap)

    shoot = SimpleNamespace(key="entity.ender_dragon.shoot", stem="entity.ender_dragon.shoot", text="Dragon shoots", age_s=0.2)
    burst = SimpleNamespace(key=None, stem="entity.generic.explode", text="Explosion", age_s=0.3)
    flap = SimpleNamespace(key="entity.ender_dragon.flap", stem="entity.ender_dragon.flap", text="Dragon flaps", age_s=0.1)
    assert await shot_heard(mc_with(flap, shoot)) == "Dragon shoots"
    assert await shot_heard(mc_with(burst)) == "Explosion"
    assert await shot_heard(mc_with(SimpleNamespace(**{**shoot.__dict__, "age_s": 2.0}))) is None
    assert await shot_heard(mc_with(flap)) is None



async def test_an_end_escape_by_the_fountain_walks_without_the_gap_look_ahead(monkeypatch):
    """Live 2026-11-07 END-19 (END-14 too): in a breath cloud by the fountain at 10 health, a sprint east over flat end
    stone was refused DROP AHEAD after 0 ticks (the look-ahead misread the ground) and the pilot died there. There is no
    void within FOUNTAIN_ZONE of the pillar: an End escape there walks on without the gap look-ahead; out on the island
    the look-ahead still stops it."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.commander import direct_skill
    from rsg.core.outcome import OutcomeStatus

    async def misread(self, ctx, mc, yaw, feet, s=None):
        return None, None, False  # nothing to walk onto ahead: what END-19's look-ahead reported over flat ground

    monkeypatch.setattr(direct_skill.DirectPrims, "_near_ground", misread)
    for x0, near in ((6.5, True), (31.5, True), (56.5, False)):  # END-21 died 31 out
        w = _end_fountain(seed=42, half=64)
        place_player(w, x0, 70.0, 6.5, yaw=-90.0, pitch=10.0)  # facing east, away from the pillar
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint"], "ticks": 20}], "hazard_gate": True, "damage_stop": False}, tick_budget=400)
        assert out.status is OutcomeStatus.SUCCEEDED, (x0, out.reason, out.detail)
        if near:
            assert "DROP AHEAD" not in (out.detail or "") and w.player.x > x0 + 3.0, (w.player.x, out.detail)
        else:
            assert "DROP AHEAD" in (out.detail or "") and w.player.x < x0 + 0.5, (w.player.x, out.detail)
    # END-28: a blind escape met a one-block step and did not move; it holds jump, so it climbs it
    from rsg.bodies.sim.testkit import fill
    w = _end_fountain(seed=42, half=64)
    fill(w, 9, 70, 3, 16, 70, 10, "minecraft:end_stone")  # a step up, 2.5 blocks ahead
    place_player(w, 6.5, 70.0, 6.5, yaw=-90.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint"], "ticks": 20}], "hazard_gate": True, "damage_stop": False}, tick_budget=400)
    assert w.player.x > 10.0 and w.player.y >= 71.0, (w.player.x, w.player.y, out.detail)
    # END-23: a 130-tick escape from 36 out ran blind past the towers and off the island's edge. The look-ahead comes
    # back after ESCAPE_BLIND_TICKS, and once the feet leave the zone
    for x0 in (20.5, 40.5):
        w = _end_fountain(seed=42, half=64)
        place_player(w, x0, 70.0, 6.5, yaw=-90.0, pitch=10.0)
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint"], "ticks": 80}], "hazard_gate": True, "damage_stop": False}, tick_budget=600)
        assert "DROP AHEAD" in (out.detail or "") and x0 + 3.0 < w.player.x < x0 + 14.0, (x0, w.player.x, out.detail)


def test_near_fountain_zone():
    from types import SimpleNamespace as P

    from rsg.commander.direct_skill import END_Y0_GUESS, near_fountain

    assert near_fountain(P(x=5.1, y=61.2, z=3.8), 61)
    assert not near_fountain(P(x=55.0, y=61.0, z=0.0), 61)  # out past the towers
    assert near_fountain(P(x=3.5, y=61.0, z=31.0), 61)  # END-21's escape
    assert near_fountain(P(x=12.6, y=63.9, z=4.7), 61)  # END-20's run_in start, 13.4 out
    assert not near_fountain(P(x=2.0, y=61 + 11.0, z=0.0), 61)  # on a column high over the pit
    assert near_fountain(P(x=0.0, y=END_Y0_GUESS + 2.0, z=8.0))  # before bed_setup read the floor
    assert not near_fountain(None)


async def test_a_look_ahead_read_while_the_feet_moved_is_taken_again(monkeypatch):
    """Live 2026-11-07 END-19 (probe trace): a breath tick's knockback hop (y 61.0 -> 61.275, 0.2 sideways) between two
    looks of the look-ahead turned flat end stone into DROP AHEAD and the escape stood in the cloud to its death. A
    look-ahead whose looks were read from different places and found a drop is taken again from the ground; a drop
    found from one place still stops the move."""
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.outcome import OutcomeStatus

    orig = DirectPrims._ground_ahead_traced
    for hop in (True, "air", "drift", False):
        calls: list[int] = []
        w = flat_world(seed=7)
        place_player(w, 0.5, 70.0, 0.5, yaw=-90.0, pitch=10.0)

        async def flaky(self, ctx, mc, pitch0, yaw=None, under=False, hop=hop, calls=calls, w=w):
            calls.append(1)
            if len(calls) == 1 or not hop:
                if hop == "drift":  # END-24: steady reads, but frozen mid-sprint: the feet still carry on after
                    w.player.vx = -0.2
                    return ("DROP AHEAD: the ground falls away right in front of you, then a gap", pitch0, None, False)
                if hop == "air":  # END-21: both looks read from the top of a step-up jump, the world frozen
                    from types import SimpleNamespace as P
                    self._probe_positions.extend([P(x=0.5, y=70.753, z=0.5), P(x=0.5, y=70.753, z=0.5)])
                    return ("DROP AHEAD: the ground falls away right in front of you, then a gap", pitch0, None, False)
                await self._probe_look(ctx, mc, -90.0, 70.0)
                if hop is True:
                    w.player.y += 0.3
                    w.player.x += 0.2  # knocked between two looks
                await self._probe_look(ctx, mc, -90.0, 50.0)
                return ("DROP AHEAD: the ground falls away right in front of you, then a gap", pitch0, None, False)
            return await orig(self, ctx, mc, pitch0, yaw, under)

        monkeypatch.setattr(DirectPrims, "_ground_ahead_traced", flaky)
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 20}], "hazard_gate": True}, tick_budget=400)
        assert out.status is OutcomeStatus.SUCCEEDED, (hop, out.reason, out.detail)
        if hop:
            assert "DROP AHEAD" not in (out.detail or "") and w.player.x > 2.5 and len(calls) >= 2, (hop, w.player.x, calls, out.detail)
        else:
            assert "DROP AHEAD" in (out.detail or "") and len(calls) == 1 and w.player.x < 1.0, (w.player.x, calls, out.detail)


def test_probe_moved():
    from types import SimpleNamespace as P

    from rsg.commander.direct_skill import probe_moved

    assert not probe_moved([P(x=5.172, y=61.0, z=3.935)] * 4)
    assert probe_moved([P(x=5.172, y=61.0, z=3.935), P(x=5.23, y=61.275, z=4.146)])  # END-19's two reads
    assert not probe_moved([])
    assert probe_moved([P(x=3.541, y=61.753, z=30.618)] * 2)  # END-21: both reads from the top of a step-up jump


async def test_shelter_says_the_roof_is_not_built_when_nothing_is_overhead():
    """Live 2026-11-07 END-26: "roof uncertain (1 blocks used)": the top was open, the dragon shot into the closed-in
    player and the cloud killed it in the box. The roof is checked by looking straight up; when nothing is there the
    note says NOT BUILT."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=9)
    fill(w, -6, 64, -6, 6, 66, 6, "minecraft:stone")
    give(w, ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 9))  # 8 walls and the third block: none for the roof
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "shelter", "window": False}], "hazard_gate": False}, tick_budget=1300)
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.shelter_open", (out.reason, out.detail)  # END-36: not closed fails
    assert "roof NOT BUILT" in str(out.detail) and "roof built" not in str(out.detail), out.detail
    assert w.block_name(w.player.dim, 0, 72, 0) == "minecraft:air"


def test_bed_bomb_takes_its_slot_list():
    """Live 2026-11-07 END-29: at its first perch every form of slots=2,4,5,8 was refused ("bad word '2,4,5'": slots was a
    plain word, which has no commas), so the pilot dropped the slots it was told to name. A slot list in any form the
    model writes parses to the hotbar slots (0-8 inside)."""
    from rsg.commander.direct import DirectPlanner

    for args in ("n=3 slots=2,4,5,8", "n=3 slots=2/4/5/8", "n=3 slots=[2,4,5,8]"):
        ok = parse_direct2(_answer("bed_bomb", args), actions=LEAN_ACTIONS)
        assert not ok.errors, (args, ok.errors)
        d = DirectPlanner._prim_dict(ok.actions[0], None)
        assert d["slots"] == (1, 3, 4, 7) and d["n"] == 3, (args, d)
    assert parse_direct2(_answer("bed_bomb", "slots=0,10"), actions=LEAN_ACTIONS).errors


async def test_eating_in_the_end_first_looks_down_for_breath():
    """Live 2026-11-07 END-29: out of one cloud at 9 health, it ate (use ticks=35, standing still) at the edge of another:
    9 -> 3 -> dead. A long use in the End first looks straight down; purple there refuses it, with the way out."""
    from types import SimpleNamespace

    import numpy as np

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.units import Dimension

    async def run(purple_below: bool, dim=Dimension.END):
        look = {"pitch": 10.0}
        prims = DirectPrims(None)

        async def probe_look(ctx, mc, yaw, pitch, s=None):
            look["pitch"] = pitch

        prims._probe_look = probe_look
        body = SimpleNamespace(last_frame=None)

        async def capture():
            px = np.full((100, 160, 3), 90, np.uint8)
            if look["pitch"] > 80 and purple_below:
                px[30:60, 40:120] = (200, 40, 200)  # BGR: the breath's magenta
            body.last_frame = SimpleNamespace(pixels=px)

        async def turn(dyaw, dpitch, mode=None):
            look["pitch"] += dpitch

        body.capture = capture
        body.look = turn

        async def snap_motor():
            return SimpleNamespace(dimension=dim, facing=SimpleNamespace(yaw=30.0, pitch=10.0))

        ctx = SimpleNamespace(body=body)
        why = await prims._still_in_breath(ctx, SimpleNamespace(snap_motor=snap_motor), 35)
        return why, look["pitch"]

    why, pitch = await run(True)
    assert why is not None and why.startswith("PURPLE UNDER YOU") and "then eat" in why and pitch == 10.0, (why, pitch)
    why, _ = await run(False)
    assert why is None
    why, _ = await run(True, Dimension.OVERWORLD)
    assert why is None


async def test_goto_cell_refuses_a_cell_with_no_floor_in_the_sim():
    """Live 2026-11-07 END-33: beside its bridge's end, goto_cell 84 17 tapped (no look-ahead) into a cell with no floor:
    a 23-block fall, then the void. The taps first look at the target cell's floor: none within reach refuses; a cell
    with ground goes as before."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=5)
    fill(w, 2, 0, -3, 12, 69, 3, "minecraft:air")  # past x 2 the ground is gone, all the way down
    place_player(w, 1.5, 70.0, 0.5, yaw=-90.0, pitch=10.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 2, "z": 0}], "hazard_gate": True}, tick_budget=400)
    assert out.status is OutcomeStatus.FAILED and "NO FLOOR" in (out.detail or ""), (out.reason, out.detail)
    assert w.player.y >= 70.0 and w.player.x < 2.0, (w.player.x, w.player.y)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 1, "z": 1}], "hazard_gate": True}, tick_budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)


async def test_a_closed_shelter_with_a_gap_fails_and_stops_the_call_in_the_sim():
    """Live 2026-11-07 END-36: shelter window=false placed 7 of 8 walls (the body over one cell's line), the call's wait ran
    on in the open box, a fireball burst through the gap and the cloud filled it: dead. A closed shelter that is not closed
    fails (direct.shelter_open) and the rest of the call does not run."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=9)
    fill(w, -6, 64, -6, 6, 66, 6, "minecraft:stone")
    give(w, ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 9))  # the walls but no roof: not closed
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    t0 = w.tick
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "shelter", "window": False}, {"do": "wait_ticks", "ticks": 200}], "hazard_gate": False}, tick_budget=1300)
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.shelter_open" and "NOT CLOSED" in (out.detail or ""), (out.reason, out.detail)
    assert w.tick - t0 < 180, w.tick - t0  # the 200-tick wait did not run


async def test_breath_views_are_taken_with_the_world_frozen():
    """Live 2026-11-07 END-38: with no read between the turns breath_check still took 10 ticks: outside a frozen read the
    world runs in real time during a call, and the turns and captures take ~0.5 s. The views run in the freeze scope, the
    world frozen once at the start, every capture taken frozen, the scope left after."""
    import contextlib
    from types import SimpleNamespace

    import numpy as np

    from rsg.commander.direct_skill import DirectPrims

    state = {"frozen": False, "scope": 0}
    log: list = []

    @contextlib.asynccontextmanager
    async def frozen_reads():
        state["scope"] += 1
        try:
            yield
        finally:
            state["scope"] -= 1
            state["frozen"] = False

    async def freeze():
        state["frozen"] = True
        return True

    body = SimpleNamespace(last_frame=None)

    async def capture():
        log.append(("capture", state["frozen"]))
        body.last_frame = SimpleNamespace(pixels=np.full((10, 10, 3), 90, np.uint8))

    async def turn(dyaw, dpitch, mode=None):
        log.append(("turn", state["frozen"]))

    body.capture, body.look = capture, turn
    mc = SimpleNamespace(frozen_reads=frozen_reads, freeze=freeze)
    seen = await DirectPrims(None)._views_fast(SimpleNamespace(body=body), (0.0, 0.0), [(180.0, 50.0), (0.0, 89.0)], names=["north", "below"], mc=mc)
    assert set(seen) == {"north", "below"}
    caps = [f for k, f in log if k == "capture"]
    assert caps == [True, True] and state["scope"] == 0 and state["frozen"] is False, (log, state)


async def test_a_turn_leading_an_escape_is_not_stopped_for_a_hit_in_the_sim(monkeypatch):
    """Live 2026-11-07 END-43: "look_at bearing:70; move ..." decided while hurt, out of a cloud; a breath tick during the
    turn (11 -> 5) stopped the call as "still losing health" before the move ran, and the next tick killed it. In a call
    decided while hurt, a turn leading into the next action is not stopped for the loss; the move then runs."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.outcome import OutcomeStatus

    orig = DirectPrims._one
    for damage_stop in (False, True):
        w = _end_fountain(seed=11, half=40)  # the End: a move decided while hurt runs on (an escape)
        place_player(w, 20.5, 70.0, 6.5, yaw=0.0, pitch=10.0)

        async def one(self, ctx, mc, a, p, hp, w=w):
            out = await orig(self, ctx, mc, a, p, hp)
            if a.do == "look_abs":
                w.player.health = max(1.0, w.player.health - 7.0)  # a breath tick during the turn
            return out

        monkeypatch.setattr(DirectPrims, "_one", one)
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "look_abs", "yaw": -90.0}, {"do": "move", "keys": ["forward", "sprint"], "ticks": 20}], "hazard_gate": False, "damage_stop": damage_stop}, tick_budget=400)
        if not damage_stop:
            assert out.status is OutcomeStatus.SUCCEEDED and w.player.x > 23.0, (out.reason, out.detail, w.player.x)
        else:
            assert out.status is OutcomeStatus.FAILED and out.reason == "direct.damaged" and w.player.x < 21.0, (out.reason, w.player.x)


async def test_wait_perch_runs_carry_over_back_to_back_calls():
    """Live 2026-11-07 END-44: the dragon sat 9 times in 80 minutes (~100 ticks each) and wait_perch heard none: the pilot
    waited 20-60 ticks a call, and each call began its wingbeat run from zero (PERCH_POLLS in a row never reached). With
    no game tick between two calls the run goes on; with ticks between, it starts over."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.units import Dimension

    F = "subtitles.entity.ender_dragon.flap"
    flap = SimpleNamespace(subtitles=[SimpleNamespace(key=F, text="Dragon flaps", direction=SimpleNamespace(value="left"), age_s=0.1)], health=20.0)

    async def two_calls(ticks_between: int):
        igt = [1000]
        clock = [0.0]

        async def wait(n):
            igt[0] += n
            clock[0] += 0.5

        async def snap():
            return flap

        async def snap_motor():
            return SimpleNamespace(dimension=Dimension.END, health=20.0)

        async def noop():
            return None

        mc = SimpleNamespace(wait=wait, snap=snap, snap_motor=snap_motor, ensure_running=noop)
        ctx = SimpleNamespace(body=SimpleNamespace(capture=noop), views=SimpleNamespace(latest=lambda: None), call=SimpleNamespace(abort_conditions=()),
                              clock=SimpleNamespace(igt_ticks=lambda: igt[0]))
        prims = DirectPrims(None)
        prims._clock = lambda: clock[0]
        notes = []
        for i in range(2):
            hp = {"notes": []}
            await prims._wait_perch(ctx, mc, 20, hp)
            notes.append(hp["notes"][0])
            igt[0] += ticks_between if i == 0 else 0
        return notes

    first, second = await two_calls(0)
    assert "no perch in 20 ticks" in first and second.startswith("wait_perch: PERCHED"), (first, second)
    first, second = await two_calls(40)  # a move or a meal between: the run starts over
    assert "no perch in 20 ticks" in second, second


async def test_wait_perch_hears_a_landing_by_its_wingbeat():
    """Live 2026-11-08 END-54: the landing strike needs the player in its cell while the dragon is still LANDING, but
    wait_perch spoke only once it sat (6 perches in an hour, no strike). A landing dragon beats every 16-26 ticks (flight
    30-55, sitting 10): two such intervals in a row come back LANDING; flight stays quiet; sitting stays PERCHED."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.units import Dimension

    async def run(period: int, ticks: int = 120) -> str:
        igt = [995]
        wall = [0.0]

        async def wait(n):
            igt[0] += n
            wall[0] += n / 20.0

        async def snap():
            since = igt[0] % period  # ticks since the last beat
            subs = [SimpleNamespace(key="subtitles.entity.ender_dragon.flap", text="Dragon flaps", direction=SimpleNamespace(value="left"), age_s=since / 20.0)] if since < 60 else []
            return SimpleNamespace(subtitles=subs, health=20.0)

        async def snap_motor():
            return SimpleNamespace(dimension=Dimension.END, health=20.0)

        async def noop():
            return None

        mc = SimpleNamespace(wait=wait, snap=snap, snap_motor=snap_motor, ensure_running=noop)
        ctx = SimpleNamespace(body=SimpleNamespace(capture=noop), views=SimpleNamespace(latest=lambda: None), call=SimpleNamespace(abort_conditions=()),
                              clock=SimpleNamespace(igt_ticks=lambda: igt[0]))
        prims = DirectPrims(None)
        prims._clock = lambda: wall[0]
        hp = {"notes": []}
        await prims._wait_perch(ctx, mc, ticks, hp)
        return hp["notes"][0]

    landing = await run(20)
    assert landing.startswith("wait_perch: LANDING"), landing
    flight = await run(40)
    assert "no perch in 120 ticks" in flight, flight
    sitting = await run(10)
    assert sitting.startswith("wait_perch: PERCHED"), sitting


async def test_wait_perch_hears_the_wingbeat_by_its_stem_and_traces_ages():
    """Live 2026-11-07 END-46: a 60-tick wait_perch ran through a sit and reported nothing, with no record of why. The
    wingbeat is matched by the subtitle's key or, when the text has no unique key, its stem; the note carries the
    wingbeat's age at each poll."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.units import Dimension

    flap = SimpleNamespace(subtitles=[SimpleNamespace(key=None, stem="entity.ender_dragon.flap", text="Dragon flaps", direction=SimpleNamespace(value="left"), age_s=0.1)], health=20.0)
    clock = [0.0]

    async def wait(n):
        clock[0] += 0.5

    async def snap():
        return flap

    async def snap_motor():
        return SimpleNamespace(dimension=Dimension.END, health=20.0)

    async def noop():
        return None

    mc = SimpleNamespace(wait=wait, snap=snap, snap_motor=snap_motor, ensure_running=noop)
    ctx = SimpleNamespace(body=SimpleNamespace(capture=noop), views=SimpleNamespace(latest=lambda: None), call=SimpleNamespace(abort_conditions=()), clock=SimpleNamespace(igt_ticks=lambda: 7))
    prims = DirectPrims(None)
    prims._clock = lambda: clock[0]
    hp = {"notes": []}
    await prims._wait_perch(ctx, mc, 60, hp)
    assert hp["notes"][0].startswith("wait_perch: PERCHED") and "flap ages by poll: 0.10,0.10,0.10" in hp["notes"][0], hp["notes"]


async def test_wait_perch_hears_a_capped_subtitle_reading():
    """Live 2026-11-07 END-46 (frame probe): the box read "Dragon roars", "Dragon flaps", "Footsteps", "Player hurts" exactly,
    but another entry was unreadable, so the reading was capped below the confidence floor and Snapshot.subtitles gave
    None: wait_perch heard nothing through 5 sits. The lines present are used for spotting sounds."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims, heard_lines
    from rsg.core.units import Dimension

    line = SimpleNamespace(key="entity.ender_dragon.flap", stem="entity.ender_dragon.flap", text="Dragon flaps", direction=SimpleNamespace(value="left"), age_s=0.1)
    capped = SimpleNamespace(subtitles=None, health=20.0, reading=lambda ch: SimpleNamespace(known=True, value=(line,), confidence=0.2))
    assert heard_lines(capped) == (line,)
    clock = [0.0]

    async def wait(n):
        clock[0] += 0.5

    async def snap():
        return capped

    async def snap_motor():
        return SimpleNamespace(dimension=Dimension.END, health=20.0)

    async def noop():
        return None

    mc = SimpleNamespace(wait=wait, snap=snap, snap_motor=snap_motor, ensure_running=noop)
    ctx = SimpleNamespace(body=SimpleNamespace(capture=noop), views=SimpleNamespace(latest=lambda: None), call=SimpleNamespace(abort_conditions=()), clock=SimpleNamespace(igt_ticks=lambda: 9))
    prims = DirectPrims(None)
    prims._clock = lambda: clock[0]
    hp = {"notes": []}
    await prims._wait_perch(ctx, mc, 60, hp)
    assert hp["notes"][0].startswith("wait_perch: PERCHED"), hp["notes"]


async def test_bed_bomb_stands_up_from_a_crouch_in_the_sim():
    """Live 2026-11-07 END-48: crouched in the pit (as the goal says to wait), bed_bomb aimed for the standing eye, and from
    the crouched eye the S ray landed on the shield: "the S spot is not in view" three times, no damage. bed_bomb lets go
    of the crouch first."""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=24)
    for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 2.5, 69.0, 0.5, yaw=-90.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 3), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "bed_bomb", "n": 3}], "hazard_gate": False, "damage_stop": False, "sneak_mode": True}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "bed 3 (S) exploded" in (out.detail or "") and "not in view" not in (out.detail or ""), out.detail


async def test_run_in_climbs_out_of_a_dip_in_the_sim():
    """Live 2026-11-08 END-52: the perched dragon's charge knocked the run-in 7 blocks north of its lane into a dip two
    deep (9, 60, -13); the leg and the straight way to the pit both made no progress, the perch passed. run_in now
    pillars one block when the ground toward the leg stands two or more above the feet, and goes on."""
    from rsg.bodies.sim.testkit import fill, give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    for climb in (False, True):
        w = _end_fountain(seed=33, half=30)
        for c in ((5, 70, 1), (5, 71, 1), (4, 70, 0)):
            w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
        fill(w, 8, 68, -11, 10, 69, -8, "minecraft:air")  # a dip two deep on the island (floor top 67, feet 68)
        place_player(w, 9.5, 68.0, -9.5, yaw=90.0, pitch=10.0)
        if climb:
            give(w, ("minecraft:cobblestone", 16), ("minecraft:cooked_beef", 4))
        else:
            give(w, ("minecraft:cooked_beef", 4))  # nothing to stand on: stuck, as live
        h, reg = await _sim_direct(w)
        out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "run_in"}], "hazard_gate": True}, tick_budget=2400)
        if not climb:
            assert out.status is OutcomeStatus.FAILED and "no progress" in (out.detail or ""), (out.reason, out.detail)
            continue
        assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
        assert "pillared one block to climb out" in (out.detail or "") and "in the pit, crouched" in (out.detail or ""), out.detail
        assert (math.floor(w.player.x), math.floor(w.player.z)) == (2, 0), (w.player.x, w.player.z, out.detail)


async def test_run_in_goes_straight_to_the_pit_when_a_lane_leg_is_blocked_in_the_sim():
    """Live 2026-11-07: run_in's leg to 1,-5 stalled three times (END-46 twice, END-48) on fountains whose ground rises
    round the ring, and the perch passed with the pilot outside the pit. A lane leg that makes no progress falls back to
    going straight to the stance."""
    from rsg.bodies.sim.testkit import fill, place_player
    from rsg.core.outcome import OutcomeStatus

    w = _end_fountain(seed=31)
    fill(w, 0, 70, -6, 2, 72, -4, "minecraft:end_stone")  # a rise round the lane's 1,-5 waypoint, three high
    place_player(w, 5.5, 70.0, -5.5, yaw=90.0, pitch=10.0)  # north of the craters, east of the waypoint
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "run_in"}], "hazard_gate": True}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "went straight to the pit" in (out.detail or "") and "in the pit, crouched" in (out.detail or ""), out.detail
    assert (math.floor(w.player.x), math.floor(w.player.z)) == (2, 0), (w.player.x, w.player.z)


def test_a_death_yield_tells_the_pilot_it_died() -> None:
    """END-54: a yield on core.dead read "it is not a failure: re-issue it to continue" and the pilot believed it was
    alive from frames taken before the fall. A death yield now says so."""
    from types import SimpleNamespace

    from rsg.commander.direct import DirectPlanner

    p = DirectPlanner.__new__(DirectPlanner)
    p._yield_receipt = lambda it, reason: None  # type: ignore[method-assign]
    p._record = lambda *a, **k: None  # type: ignore[method-assign]
    p.monitor = SimpleNamespace(end_step=lambda uid: None)
    p.dstats, p.queue, p.replan, p.next_trigger, p.ticks_used, p.requests = {}, [], None, None, 200, None
    mk = lambda: SimpleNamespace(plan=SimpleNamespace(uid=1), before={}, label="retrace n=16", receipt=None)  # noqa: E731
    p.cur = mk()
    p._finish("YIELDED", "guard core.dead", "abort condition core.dead {}", None)
    assert "you DIED" in p.next_trigger.detail and "not a failure" not in p.next_trigger.detail
    p.next_trigger, p.cur = None, mk()
    p._finish("YIELDED", "time slice of 3s", "", None)
    assert "not a failure" in p.next_trigger.detail


async def test_goto_cell_settles_after_a_drop_into_the_pit_in_the_sim():
    """Live 2026-11-08 END-58: goto_cell 1,2 from the rim's edge (1.8, 59, 2.4) ended at 1.19 in the pit, "not settled"
    (a drift after the drop, or the landing dragon's wings beside it). It now taps again from the ground. The sim lands
    settled from every start tried (21, with and without the second pass): a regression guard, not a reproduction."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=46)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 2.2, 70.0, 2.45, yaw=90.0, pitch=35.0)  # on the rim cell 2,2's west edge, facing west
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "goto_cell", "x": 1, "z": 2}], "hazard_gate": False}, tick_budget=600)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail, w.player.x, w.player.y, w.player.z)
    assert abs(w.player.x - 1.5) <= 0.25 and abs(w.player.z - 2.5) <= 0.25 and abs(w.player.y - 69.0) < 0.01, (w.player.x, w.player.y, w.player.z)


async def test_landing_bomb_keeps_its_beds_when_the_head_eats_one_in_the_sim():
    """Live 2026-11-08 END-58: arming placed three beds into a sitting dragon's head, each gone the next tick; four of its
    seven beds went that way. One eaten bed now stops the arm and keeps the rest. (The head is stood in for by removing
    any bed beside the pillar's top each tick.)"""
    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.units import Dimension

    w = _end_fountain(seed=47)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 4), ("minecraft:cooked_beef", 4))
    step = w.step

    def head_in_the_spot() -> None:
        step()
        for x, y, z in ((1, 72, 0), (1, 72, -1), (0, 72, 0)):
            if w.block_name(Dimension.END, x, y, z).endswith("_bed"):
                w.store(Dimension.END).set(x, y, z, 0, 0)

    w.step = head_in_the_spot  # type: ignore[method-assign]
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "landing_bomb", "on": True}], "hazard_gate": False, "damage_stop": False}, tick_budget=300)
    beds = w.player.inventory.count("minecraft:white_bed")
    assert "the rest kept" in (out.detail or ""), (out.reason, out.detail)
    assert beds == 3, (beds, out.detail)


async def test_landing_strike_spaces_its_blasts_from_the_blast_not_from_the_re_arm_in_the_sim():
    """Live 2026-11-08 END-61: 3 strikes in a landing, 48-90 ticks apart (the bench's head returns every 10-40): the gap
    was counted from the end of the re-arm, adding END_BED_GAP_TICKS to it. A detector that says near every frame now
    fires again as soon as both the gap since the blast and the re-arm are done, and each strike says how long its fire
    and re-arm took. (The sim's turns cost 3 ticks each, where lockstep's cost none: its re-arm is far slower than live.)"""
    import re

    import numpy as np

    from rsg.bodies.sim.testkit import give, place_player
    from rsg.commander.direct_skill import END_BED_GAP_TICKS
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = _end_fountain(seed=48)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 4), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)

    class Det:
        threshold = 0.5

        def reset(self):
            pass

        def p_near(self, img):
            return 1.0

    skill = reg.get("direct.prims")
    skill._landing_det = Det()
    skill._landing_heard = 0  # wait_perch heard it land (landing_strike's go-ahead)
    h.body.last_pixels = lambda: np.zeros((90, 160, 3), np.uint8)
    out = await h.run_skill(skill, {"actions": [{"do": "landing_strike", "ticks": 50}], "hazard_gate": False, "damage_stop": False}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    ticks = [e.tick for e in w.events("bed_exploded")]
    rearm = [int(x) for x in re.findall(r"re-armed in (\d+) ticks", out.detail or "")]
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert len(ticks) >= 3 and len(rearm) == len(ticks), (ticks, out.detail)
    # the next blast follows the re-arm (and its look back) at once: no END_BED_GAP_TICKS added after it
    assert all(g < max(max(rearm), END_BED_GAP_TICKS) + END_BED_GAP_TICKS for g in gaps), (gaps, rearm, out.detail)


async def test_landing_strike_writes_its_p_trace_when_asked_in_the_sim(tmp_path, monkeypatch):
    """RSG_LANDING_TRACE (operator, research loop): each tick's P as a JSON line, to be joined offline with the oracle's
    head positions (docs/END_RESEARCH.md: the live detector measured as the bench is)."""
    import json

    import numpy as np

    from rsg.bodies.sim.testkit import give, place_player
    from rsg.core.units import Dimension

    path = tmp_path / "trace.jsonl"
    monkeypatch.setenv("RSG_LANDING_TRACE", str(path))
    w = _end_fountain(seed=49)
    for c in ((1, 69, 1), (1, 70, 1)):
        w.store(Dimension.END).set(*c, w.blocks.id("minecraft:obsidian"), 0)
    place_player(w, 1.5, 69.0, 2.5, yaw=180.0, pitch=0.0)
    give(w, ("minecraft:white_bed", 2), ("minecraft:cooked_beef", 4))
    h, reg = await _sim_direct(w)

    class Det:
        threshold = 0.9

        def reset(self):
            pass

        def p_near(self, img):
            return 0.25

    class Ticker:  # the lockstep ticker's exact count (2026-11-11: the clock's igt drifted ~15-47 ticks in a call)
        @property
        def ticks(self):
            return w.tick

    from rsg.motor.context import MotorContext

    monkeypatch.setattr(MotorContext, "lockstep", property(lambda self: Ticker()))
    skill = reg.get("direct.prims")
    skill._landing_det = Det()
    skill._landing_heard = 0  # wait_perch heard it land (landing_strike's go-ahead)
    h.body.last_pixels = lambda: np.zeros((90, 160, 3), np.uint8)
    await h.run_skill(skill, {"actions": [{"do": "landing_strike", "ticks": 12}], "hazard_gate": False, "damage_stop": False}, tick_budget=600)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 12 and all(r["p"] == 0.25 and r["fired"] == 0 for r in rows), rows[:3]
    assert rows[-1]["igt"] > rows[0]["igt"]
    assert [b["lt"] - a["lt"] for a, b in zip(rows, rows[1:])] == [1] * 11, [r["lt"] for r in rows]  # a row a tick
    # the frames beside the trace (live training data, operator only)
    shots = sorted((tmp_path / "landing_frames").glob("*.jpg"))
    assert len(shots) == 12 and all(r.get("frame") for r in rows), (len(shots), rows[0])


async def test_pearl_down_from_a_high_launch_waits_for_the_ground_and_throws_in_the_sim():
    """Live 2026-11-10 (three End deaths): the dragon's wings launched the pilot 55-65 up (y 60 -> 120+); pearl_down
    waited only 24 ticks for the ground to come within F3's 20 blocks, refused ("the void?"), and the pilot's next
    wait_ticks + pearl_down came too late. It now falls on a tick at a time, up to 7 seconds, and throws the moment the
    ground is in reach (the pearl leaves with the fall speed plus 1.5 a tick and lands first)."""
    from rsg.bodies.sim.testkit import flat_world, give, place_player
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.units import Dimension

    w = flat_world(seed=41, dim=Dimension.END, floor="minecraft:end_stone", floor_y=70)
    place_player(w, 0.5, 126.0, 0.5, yaw=0.0, pitch=0.0)  # 56 over the ground, still rising
    w.player.on_ground = False
    w.player.vy = 0.8
    give(w, ("minecraft:ender_pearl", 2))
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "pearl_down"}], "hazard_gate": False, "damage_stop": False}, tick_budget=600)
    # a reading lost right after the teleport leaves the outcome unverified; the throw itself is what counts
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.UNVERIFIED) and "thrown straight down" in (out.detail or ""), (out.reason, out.detail)
    for _ in range(60):
        w.step()
    assert w.player.alive and w.player.health >= 14.0 and abs(w.player.y - 70.0) < 0.01, (w.player.health, w.player.y, out.detail)


def test_in_lava_now_reads_f3s_targeted_fluid_in_the_players_own_cells():
    """Live 2026-11-11 i2: sunk in the Nether's lava sea at y 26.8 with both overlays unread, every move out was refused
    "LAVA AHEAD" and the jump was stopped by the burn (13 -> 0, the kit lost). F3's fluid ray naming lava at the eyes or
    feet now counts as standing in lava (the moves' escape mode: no lava gate, no damage stop); lava a few blocks off
    does not."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import in_lava_now
    from rsg.core.units import BlockPos, Vec3

    pos = Vec3(-234.7, 26.8, -111.5)
    hud = SimpleNamespace(in_lava_overlay=None, on_fire=None)
    assert in_lava_now(SimpleNamespace(position=pos, hud=hud, targeted_fluid=(BlockPos(-235, 28, -112), "minecraft:lava")))
    assert in_lava_now(SimpleNamespace(position=pos, hud=hud, targeted_fluid=(BlockPos(-235, 26, -112), "minecraft:lava")))
    assert not in_lava_now(SimpleNamespace(position=pos, hud=hud, targeted_fluid=(BlockPos(-235, 26, -116), "minecraft:lava")))
    assert not in_lava_now(SimpleNamespace(position=pos, hud=hud, targeted_fluid=(BlockPos(-235, 28, -112), "minecraft:water")))
    assert not in_lava_now(SimpleNamespace(position=pos, hud=hud, targeted_fluid=None))


async def test_a_move_made_in_the_air_steers_the_fall_instead_of_being_refused_in_the_sim():
    """Live 2026-11-11 i2 (r19): dropped through an opened floor toward the Nether's lava sea, the pilot sprint-jumped at a
    netherrack strip below; the look straight down met nothing within reach and the move was refused "DROP UNDER YOU"
    after 0 ticks, so the fall went straight into the lava (the kit lost). In the air (the feet between block heights,
    nothing under them) a move is air control, the only steering left: it runs."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=11)
    fill(w, -4, 40, -6, 4, 69, 20, "minecraft:air")  # a deep pit under the player
    place_player(w, 0.5, 75.4, 0.5, yaw=180.0, pitch=0.0)  # in the air over it, facing north
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward", "sprint"], "ticks": 10}], "hazard_gate": False}, tick_budget=900)
    assert "DROP UNDER YOU" not in (out.detail or ""), out.detail
    assert "held 10t" in (out.detail or ""), out.detail  # the keys were held its whole length (the sim models no air control)


async def test_end_hitboxes_are_confirmed_by_the_chat_and_pressed_again_on_hidden(monkeypatch):
    """Study track 2 (2026-11-16): F3+B is a toggle the client keeps across restarts, so a press can turn the hitboxes
    off. The game's chat line decides: "hidden" is pressed again, "shown" is kept; unread, only a fresh client's first
    press is taken as on."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import DirectPrims
    from rsg.core.observation import ChatLine, GameText

    class Body:
        def __init__(self, on: bool) -> None:
            self.on, self.presses = on, 0

        async def press_chord(self, chord):
            self.on, self.presses = not self.on, self.presses + 1
            return SimpleNamespace(ok=True)

    class Mc:
        def __init__(self, body: Body, readable: bool = True) -> None:
            self.body, self.readable = body, readable

        async def ensure_running(self):
            return None

        async def wait(self, n):
            return None

        async def snap(self, *need):
            text = f"[Debug]: Hitboxes: {'shown' if self.body.on else 'hidden'}"
            return SimpleNamespace(chat=(ChatLine(text=GameText(text=text)),) if self.readable else ())

    monkeypatch.setenv("RSG_END_HITBOXES", "1")
    skill = DirectPrims.__new__(DirectPrims)
    body = Body(on=True)  # on from an earlier session: the first press turns them off
    ctx = SimpleNamespace(body=body)
    hp: dict = {"notes": []}
    assert await skill._end_hitboxes(ctx, Mc(body), hp) is True and body.on and body.presses == 2, hp
    assert await skill._end_hitboxes(ctx, Mc(body), hp) is True and body.presses == 2  # confirmed: never pressed again
    skill2 = DirectPrims.__new__(DirectPrims)
    body2 = Body(on=False)  # a fresh client (the End loop launches one each attempt): the first unread press turned them on
    assert await skill2._end_hitboxes(SimpleNamespace(body=body2), Mc(body2, readable=False), {"notes": []}) is True and body2.presses == 1
    monkeypatch.setenv("RSG_END_HITBOXES", "0")
    skill3 = DirectPrims.__new__(DirectPrims)
    body3 = Body(on=False)
    assert await skill3._end_hitboxes(SimpleNamespace(body=body3), Mc(body3), {"notes": []}) is False and body3.presses == 0


async def test_a_swim_is_not_stopped_by_drops_under_the_water_in_the_sim():
    """Live 2026-11-16 i2: respawned by its portal in a flooded cave, the player sat in a 1x1 pit full of flowing water;
    every standing move north and every retrace stopped "DROP AHEAD" at the uneven floor under the water, and the tunnel
    found no floor under a floating player: 44 steps without progress. Under water a drop is a swim (water breaks a fall):
    no drop look-ahead."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=12)
    fill(w, -3, 60, -12, 3, 69, 3, "minecraft:air")  # a deep basin north of the player...
    fill(w, -3, 60, -12, 3, 71, 3, "minecraft:water")  # ...full of water up to y71, the player's eyes under it
    fill(w, -3, 70, 0, 3, 70, 3, "minecraft:stone")  # a ledge under the player at its start (feet y71)
    place_player(w, 0.5, 71.0, 1.5, yaw=180.0, pitch=0.0)  # facing north, over the ledge, head in water
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": ["forward"], "ticks": 30}], "hazard_gate": False}, tick_budget=900)
    assert "DROP AHEAD" not in (out.detail or "") and "DROP UNDER YOU" not in (out.detail or ""), out.detail
    assert w.player.z < 0.0, (w.player.z, w.player.y, out.detail)


def test_in_water_now_reads_the_underwater_overlay_or_water_in_the_players_own_cells():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import in_water_now

    pos = SimpleNamespace(x=-141.3, y=11.0, z=184.7)
    dry = SimpleNamespace(hud=SimpleNamespace(underwater=False), position=pos, targeted_fluid=None)
    assert not in_water_now(dry)
    assert in_water_now(SimpleNamespace(hud=SimpleNamespace(underwater=True), position=pos, targeted_fluid=None))
    # live 2026-11-16 i2: F3 "Targeted Fluid: -142, 12, 184 flowing_water" with the feet at -141.3 11.0 184.7
    head = SimpleNamespace(hud=SimpleNamespace(underwater=None), position=pos, targeted_fluid=(SimpleNamespace(x=-142, y=12, z=184), "minecraft:flowing_water"))
    assert in_water_now(head)
    far = SimpleNamespace(hud=SimpleNamespace(underwater=None), position=pos, targeted_fluid=(SimpleNamespace(x=-142, y=8, z=180), "minecraft:water"))
    assert not in_water_now(far)
