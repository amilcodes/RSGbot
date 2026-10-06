"""V09 (entity counter) and V10 (pie chart) procedures on a driver with a client overlay.

The fake world is the RCON fake server; the driver additionally claims an integrated world and
a client overlay whose F3 / pie chart are computed from that world (what the practice driver
with a PixelBody provides live)."""

from __future__ import annotations

import math
from typing import Any

from rsg.core.input_policy import PIE_DIGITS, Chord
from rsg.core.observation import F3Readout, ObsChannel, Observation, PieChart, PieEntry, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Vec3
from rsg.validation.driver import DriverCapability
from rsg.validation.results import FactDecision
from rsg.validation.scenarios import load_scenarios
from rsg.validation.scenarios.v09_entity_counter import site_spiral
from rsg.validation.testing import FakeServer, connected_fake_driver, validator_tokens

STAMP = Stamp(tick=None, wall=0.0)
RD = 12
TREE: dict[tuple[str, ...], list[tuple[str, int]]] = {
    ("root",): [("gameRenderer", 1), ("tick", 2)],
    ("root", "tick"): [("textures", 1), ("level", 2)],
    ("root", "tick", "level"): [("chunks", 1), ("entities", 2)],
    ("root", "tick", "level", "entities"): [("regular", 1), ("blockEntities", 2)],
}


def get(vid: str) -> Any:
    return load_scenarios()[vid]


class OverlayWorld:
    """Turns the fake server's state into F3 / pie-chart readings, and pie chords into navigation."""

    def __init__(self, server: FakeServer, *, bastions: list[tuple[int, int]] = (), chart_open: bool = False, path: tuple[str, ...] = ("root",)) -> None:
        self.s = server
        self.bastions = list(bastions)
        self.chart_open = chart_open
        self.path = path
        self.chords: list[Chord] = []

    def pie(self) -> PieChart | None:
        if not self.chart_open:
            return None
        if self.path[-1] == "blockEntities":
            px, _, pz = self.s.player.pos
            n = sum(1 for (dim, x, _y, z), b in self.s.blocks.items() if b == "minecraft:spawner" and math.hypot(x - px, z - pz) <= RD * 16)
            entries = [PieEntry(name="minecraft:chest", pct_of_parent=100.0 if not n else 40.0)]
            if n:
                entries.append(PieEntry(name="minecraft:mob_spawner", pct_of_parent=60.0))
            return PieChart(path=self.path, entries=tuple(entries))
        return PieChart(path=self.path, entries=tuple(PieEntry(name=n, index=i, pct_of_parent=50.0) for n, i in TREE[self.path]))

    def f3(self) -> F3Readout:
        x, _, z = self.s.player.pos
        near = any(math.hypot(bx - x, bz - z) <= 160 for bx, bz in self.bastions)
        loaded = 70 if near else 22
        return F3Readout(xyz=Vec3(*self.s.player.pos), entities_loaded=loaded, mob_counts={"monster": 15, "creature": 5}, render_distance=RD)

    async def observe(self) -> Observation:
        readings: dict[ObsChannel, Reading[Any]] = {ObsChannel.F3: Reading.ok(self.f3(), provenance=Provenance.PIXEL_OVERLAY, stamp=STAMP, source="test.f3")}
        chart = self.pie()
        if chart is not None:
            readings[ObsChannel.PIE_CHART] = Reading.ok(chart, provenance=Provenance.PIXEL_OVERLAY, stamp=STAMP, source="test.pie")
        return Observation(frame_id=1, stamp=STAMP, body_kind="pixel", readings=readings)

    async def press_chord(self, chord: Chord) -> Any:
        self.chords.append(chord)
        if chord is Chord.SHIFT_F3:
            self.chart_open = not self.chart_open
            self.path = ("root",)
        elif chord in PIE_DIGITS:
            i = PIE_DIGITS.index(chord)
            for name, idx in TREE.get(self.path, []):
                if idx == i:
                    self.path = self.path + (name,)
        return None


async def overlay_driver(server: FakeServer, world: OverlayWorld, *, with_body: bool = True) -> Any:
    _, tokens = validator_tokens()
    drv, _ = await connected_fake_driver(server, *tokens, body=True)
    base = drv.capabilities()
    drv.capabilities = lambda: base | {DriverCapability.INTEGRATED_WORLD, DriverCapability.CLIENT_OVERLAY}  # type: ignore[method-assign]
    drv.observe = world.observe  # type: ignore[method-assign]
    if with_body:
        drv.body.press_chord = world.press_chord  # the subject body's chords (PixelBody.press_chord live)
    else:
        drv.body = None
    return drv


V10_PARAMS = {"distances": [8, 32, 96], "repeats": 7, "negatives": 4, "settle_ticks": 2, "chart_settle_ticks": 1, "origin": [100, 80, 100]}


async def test_v10_reads_the_pie_chart_channel_and_descends_to_block_entities(facts) -> None:
    s = FakeServer()
    w = OverlayWorld(s)
    drv = await overlay_driver(s, w)
    sc = get("V10")
    run = await sc.run(drv, params=V10_PARAMS, facts=facts)
    assert run.status == "completed", run
    # Shift+F3, then the digit of each slice: tick (2), level (2), entities (2), blockEntities (2)
    assert w.chords == [Chord.SHIFT_F3, PIE_DIGITS[2], PIE_DIGITS[2], PIE_DIGITS[2], PIE_DIGITS[2]]
    ok = run.ok_samples()
    pos = [x for x in ok if x.params["distance"] is not None]
    neg = [x for x in ok if x.params["distance"] is None]
    assert len(pos) == 21 and len(neg) == 4
    assert all(x.measured["detected"] for x in pos) and not any(x.measured["detected"] for x in neg)
    assert all(x.params["render_distance"] == RD for x in ok)
    v = sc.evaluate([run], facts)
    assert v.fact("pie_chart.spawner_signal").decision is FactDecision.VALIDATED


async def test_v10_off_slice_reads_are_invalid_not_negative(facts) -> None:
    s = FakeServer()
    w = OverlayWorld(s, chart_open=True, path=("root", "tick", "level", "entities"))  # one level short
    drv = await overlay_driver(s, w, with_body=False)
    run = await get("V10").run(drv, params={**V10_PARAMS, "repeats": 1, "negatives": 1}, facts=facts)
    # no subject body to descend with: the run aborts instead of recording false negatives
    assert run.status != "completed" and not run.ok_samples()
    sc = get("V10")
    w2 = OverlayWorld(s, chart_open=True, path=("root", "tick", "level", "entities", "blockEntities"))
    drv2 = await overlay_driver(s, w2, with_body=False)
    orig = w2.pie

    calls = {"n": 0}

    def flaky() -> PieChart | None:
        calls["n"] += 1
        c = orig()
        return c.model_copy(update={"path": ("root", "tick")}) if c is not None and calls["n"] == 3 else c

    w2.pie = flaky  # type: ignore[method-assign]
    run2 = await sc.run(drv2, params={**V10_PARAMS, "repeats": 1, "negatives": 1}, facts=facts)
    assert run2.status == "completed"
    assert [x.outcome for x in run2.samples].count("invalid") == 1 and len(run2.ok_samples()) == 3


def test_site_spiral_is_distinct_and_spaced() -> None:
    pts = site_spiral(50, 2048)
    assert len(set(pts)) == 50 and (0, 0) not in pts
    assert min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1 :]) >= 2048


async def test_v09_probes_sites_without_world_rotation(facts) -> None:
    s = FakeServer()
    sites = site_spiral(6, 2048)
    bastions = [(sites[0][0] + 60, sites[0][1]), (sites[3][0], sites[3][1] - 100)]  # present at sites 0 and 3
    w = OverlayWorld(s, bastions=bastions)

    def nearest(here: tuple[float, float, float], dim: str) -> tuple[int, int] | None:
        far = (int(here[0]) + 900, int(here[2]))
        return min(bastions + [far], key=lambda b: math.hypot(b[0] - here[0], b[1] - here[2]))

    s.structures["bastion_remnant"] = nearest
    drv = await overlay_driver(s, w)
    assert not drv.has(DriverCapability.WORLD_ROTATION)
    sc = get("V09")
    run = await sc.run(drv, params={"count": 6, "load_ticks": 2}, facts=facts)
    assert run.status == "completed", run
    ok = run.ok_samples()
    assert [x.params["world"] for x in ok] == [f"site{k}@{x},{z}" for k, (x, z) in enumerate(sites)]
    assert [x.measured["present"] for x in ok] == [True, False, False, True, False, False]
    assert {x.measured["signal"] for x in ok if x.measured["present"]} == {50} and {x.measured["signal"] for x in ok if not x.measured["present"]} == {2}
    v = sc.evaluate([run], facts)
    assert v.details["seeds"] == 6  # each site counts as one world (inconclusive below 50)


def test_live_runner_params() -> None:
    from rsg.practice.live_validation import parse_params

    assert parse_params(["distances=[8, 16]", "count=5", "origin=[1,2,3]"]) == {"distances": [8, 16], "count": 5, "origin": [1, 2, 3]}
    import pytest

    with pytest.raises(ValueError):
        parse_params(["oops"])


async def test_live_runner_drives_the_harness(tmp_settings) -> None:
    from rsg.practice.live_validation import run_live

    s = FakeServer()
    w = OverlayWorld(s)
    drv = await overlay_driver(s, w)
    out = await run_live(["V10"], tmp_settings, params={**V10_PARAMS, "repeats": 1, "negatives": 1}, driver=drv, calibrate=False)
    assert [r["validation_id"] for r in out] == ["V10"] and out[0]["status"] == "evaluated" and len(out[0]["run_files"]) == 1
    assert out[0]["passed"] is None  # 3 in-range probes < 20: inconclusive, nothing written
