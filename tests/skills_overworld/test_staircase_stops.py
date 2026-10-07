"""``overworld.staircase_down`` stops: water in the way turns the descent, and a stop keeps its motor
diagnostics (live S1b 2026-10-07: trapped in a flooded channel; an aim failure on the snowy peak (I3)
could not be diagnosed because the result kept only the reason)."""

from __future__ import annotations

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.motor import MotorResult
from rsg.motor.primitives import move as move_mod
from rsg.skills.overworld import STAIRCASE_DOWN
from rsg.skills.overworld.events import DescentDone

PICK = "minecraft:stone_pickaxe"


def _stone_world(seed: int):
    w = flat_world(seed=seed)
    fill(w, -12, 40, -12, 12, 69, 24, "minecraft:stone")
    give(w, (PICK, 1))
    return w


async def test_water_ahead_turns_the_staircase(make_harness, run_skill):
    w = _stone_world(8)
    fill(w, 0, 63, 3, 0, 67, 9, "minecraft:water")  # a 1-wide flooded channel on the south line
    h = await make_harness(w)
    out = await run_skill(h, STAIRCASE_DOWN, {"heading": "south", "target_y_min": 55, "target_y_max": 58, "strip_mine": False, "mine_ores": False})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "motor.water_ahead" in out.detail  # the turn note
    assert 55 <= w.player.y <= 58
    p = w.player
    assert not w.block_name(p.dim, int(p.x // 1), int(p.y // 1), int(p.z // 1)).endswith("water")


async def test_a_stop_keeps_the_motor_diagnostics(make_harness, run_skill, monkeypatch):
    aim = {"facing": (12.0, 61.5), "error_deg": (0.4, 2.7), "gain": (1.0, 0.6), "refused": 0, "stale_reads": 3}

    async def stuck(mc, target_y, heading=None, **kw):
        return MotorResult.failure("motor.aim_not_converged", "error 0.40/2.70 deg after 9 steps; gain 1.00/0.60", data=aim)

    monkeypatch.setattr(move_mod, "staircase_down", stuck)
    w = _stone_world(9)
    h = await make_harness(w)
    seen: list[DescentDone] = []
    h.bus.subscribe(lambda e: seen.append(e) if isinstance(e, DescentDone) else None)
    out = await run_skill(h, STAIRCASE_DOWN, {"heading": "south", "target_y_min": 55, "target_y_max": 58, "strip_mine": False})
    assert out.reason == "overworld.descend_stopped"
    assert "motor.aim_not_converged: error 0.40/2.70 deg" in out.detail
    assert seen and seen[-1].stopped == "motor.aim_not_converged"
    assert seen[-1].stop_data["error_deg"] == [0.4, 2.7] and seen[-1].stop_data["stale_reads"] == 3
    assert "gain 1.00/0.60" in (seen[-1].stop_detail or "")
