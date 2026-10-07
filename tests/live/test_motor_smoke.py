"""rsg.live.motor_smoke: the offline plans and meters of the motor restart smoke (no game)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from rsg.live.arena import OracleSample, score_gate
from rsg.live.motor_smoke import CHECKS, FallMeter, SneakMeter, check_spec, plan_descent, plan_level_walk


def _flat(y: int = 64, r: int = 40) -> dict[tuple[int, int, int], str]:
    out = {}
    for x in range(-r, r + 1):
        for z in range(-r, r + 1):
            out[(x, y - 1, z)] = "minecraft:grass_block"
            out[(x, y - 2, z)] = "minecraft:dirt"
            for dy in range(0, 4):
                out[(x, y + dy, z)] = "minecraft:air"
    return out


def test_level_walk_is_found_on_flat_ground_and_refused_across_a_step():
    blocks = _flat()
    line = plan_level_walk(blocks, (0, 64, 0))
    assert line is not None and line["step_ups"] == 0 and line["step_downs"] == 0
    assert abs(line["distance"] - 30.0) < 1.0
    # a one-block step across every heading at radius 10 (a ring wall): no level line exists
    for x in range(-40, 41):
        for z in range(-40, 41):
            if 10 <= max(abs(x), abs(z)) <= 11:
                blocks[(x, 64, z)] = "minecraft:stone"
    assert plan_level_walk(blocks, (0, 64, 0)) is None


def test_level_walk_keeps_two_columns_from_water():
    blocks = _flat()
    for x in range(-40, 41):
        for z in range(-40, 41):
            if x > 1 or x < -1:
                blocks[(x, 63, z)] = "minecraft:water"  # a 3-wide dry strip: water within two columns of any line
    line = plan_level_walk(blocks, (0, 64, 0))
    assert line is None
    blocks2 = _flat()
    for x in range(-40, 41):
        for z in range(-40, 41):
            if x > 3 or x < -3:
                blocks2[(x, 63, z)] = "minecraft:water"
    line2 = plan_level_walk(blocks2, (0, 64, 0))
    assert line2 is not None and line2["target"][0] == 0


class _Reader:
    """A WorldReader stand-in: a heightmap (feet = h + 1) over stone, nothing else."""

    def __init__(self, height):
        self.height = height

    def surface_y(self, x, z, *, top=255, skip=()):
        return self.height(x, z)

    def block(self, x, y, z):
        h = self.height(x, z)
        return ("minecraft:stone", {}) if y <= h else ("minecraft:air", {})


def test_descent_takes_a_staircase_of_three_block_steps_and_refuses_a_cliff():
    # a cone: 3 blocks lower per block outward, down to y 70
    stairs = _Reader(lambda x, z: max(70, 120 - 3 * int(max(abs(x), abs(z)))))
    d = plan_descent(stairs, (0, 121, 0), rmin=20, rmax=30, max_y=86)
    assert d is not None and d["max_step_down"] <= 3 and d["target"][1] <= 86
    # a 20-block cliff at radius 5: no line down without a drop over 3
    cliff = _Reader(lambda x, z: 120 if max(abs(x), abs(z)) < 5 else 70)
    assert plan_descent(cliff, (0, 121, 0), rmin=20, rmax=30, max_y=86) is None


def test_sneak_meter_counts_key_downs_ticks_and_oracle_toggles():
    calls = []

    class Body:
        async def set_keys(self, keys):
            calls.append(("set", keys.sneak))

        async def move(self, keys, ticks):
            calls.append(("move", keys.sneak, ticks))

        async def release_all(self):
            calls.append(("release",))

    body = Body()
    m = SneakMeter()
    m.install(body)
    K = lambda s: SimpleNamespace(sneak=s)  # noqa: E731

    async def go():
        await body.move(K(False), 10)
        await body.move(K(True), 4)
        await body.move(K(True), 4)  # move releases at the end: this is a second crouch
        await body.set_keys(K(True))
        await body.set_keys(K(True))  # held: not a new toggle
        await body.release_all()

    asyncio.run(go())
    m.uninstall(body)
    assert m.body_toggles == 3 and m.body_sneak_ticks == 8 and m.body_move_ticks == 18
    assert ("release",) in calls
    for s in (False, False, True, True, False, True):
        m.note_oracle(s)
    assert m.oracle_toggles == 2 and m.as_dict()["oracle_sneak_share"] == 0.5


def test_fall_meter_measures_landed_drops_only():
    f = FallMeter()
    for y, g in ((100, True), (99.5, False), (97.0, True), (97.0, True), (93.0, False), (90.0, True)):
        f.note({"pos": [0, y, 0], "on_ground": g, "health": 20.0})
    assert f.falls == [3.0, 7.0]
    assert f.as_dict()["falls_over_3"] == 1


def test_smoke_specs_never_pass_their_gate_and_start_at_anchors():
    for c in CHECKS.values():
        spec = check_spec(c)
        assert spec.setup.anchor_set == c.anchor_set and spec.id == f"smoke.motor_{c.id}"
        s = OracleSample(0.0, 100, False, {"pos": [0.0, 64.0, 0.0], "health": 20.0, "inventory": []})
        assert not score_gate(spec.exit_gate, s).passed
    assert CHECKS["descent"].anchor_set == "s1_stress" and CHECKS["descent"].sentinel
