"""Parity: StateSource payloads have the CHANNEL_PAYLOAD types and the pixel body's None fields."""

import pytest

from rsg.core.observation import CHANNEL_PAYLOAD, HudState, ObsChannel, ScreenType
from rsg.core.stamp import Stamp
from rsg.bodies.state import convert
from rsg.bodies.state.constants import StateBodyTuning
from rsg.bodies.state.cursor import GuiGeometry
from rsg.bodies.state.parity import (
    HUD_INVENTORY_ONLY,
    PIXEL_UNOBSERVABLE,
    SERVER_ONLY,
    STATE_CANNOT_PRODUCE,
    must_be_none,
    none_fields,
    significant_none_fields,
    parity_violations,
    payload_type_ok,
)
from rsg.bodies.state.protocol import WireSnapshot
from rsg.bodies.state.sources import STATE_CHANNELS, SnapshotHub
from rsg.bodies.state.subtitles import HeardSound, synthesize
from rsg.bodies.state.testing import connected_state_body, core_facts, synthetic_subtitle_catalog, wire_snapshot
from rsg.core.units import Vec3

FACTS = core_facts()


def rich_snapshot(screen: str = "chest_small") -> WireSnapshot:
    """Everything a player could observe is present at once."""
    return WireSnapshot.model_validate(
        wire_snapshot(
            f3__targeted_fluid={"pos": [10, 63, -23], "name": "minecraft:water"},
            entities=[{"id": 5, "name": "blaze", "kind": "mob", "pos": [10.5, 64.0, -30.25], "width": 0.6, "height": 1.8, "visible_fraction": 1.0}],
            blocks=[
                {"pos": [12, 63, -24], "name": "lava", "face": "up", "distance": 4.0},
                {"pos": [11, 55, -22], "name": "stone", "face": "up", "distance": 9.0},
            ],
            void_rays=[{"dir": [0.0, -1.0, 0.0], "distance": 70.0}],
            sounds=[{"name": "entity.creeper.primed", "sound_id": None, "category": "hostile", "pos": [20.0, 64.0, -20.0], "volume": 1.0, "pitch": 1.0, "age_ticks": 4}],
            chat=[{"text": "Respawn point set", "kind": "system", "translate": "block.minecraft.set_spawn", "args": [], "age_ticks": 4}],
            bossbars=[{"name": "Ender Dragon", "fraction": 0.5, "color": "pink"}],
            death={"dead": True, "message": "x burned", "translate": "death.attack.onFire", "args": ["x"]},
            pie={"open": True, "path": ["root", "tick", "level", "entities", "blockEntities"], "entries": [{"name": "mob_spawner", "index": 1}]},
            screen={"type": screen, "title": "Chest" if screen == "chest_small" else None, "slots": {"0": {"item": "minecraft:obsidian", "count": 3}},
                    "cursor": {"item": "minecraft:bread", "count": 2}, "recipe_book_open": True if screen == "inventory" else None},
            player__effects=[{"id": "minecraft:fire_resistance", "amplifier": 0 if screen == "inventory" else None,
                              "duration_ticks": 600 if screen == "inventory" else None}],
        )
    )


def payloads(snap: WireSnapshot) -> dict[ObsChannel, object]:
    tr = convert.EyeTracker(StateBodyTuning())
    stamp = Stamp(tick=snap.tick)
    eye_snap = snap.model_copy(update={"entities": [*snap.entities, *WireSnapshot.model_validate(wire_snapshot(
        entities=[{"id": 9, "name": "eye_of_ender", "kind": "mob", "pos": [10.5, 66.0, -26.25], "width": 0.25, "height": 0.25, "visible_fraction": 1.0}]
    )).entities]})
    tr.update(eye_snap, stamp)
    later = eye_snap.model_copy(update={"tick": snap.tick + 1, "seq": snap.seq + 1, "entities": [
        e.model_copy(update={"pos": (10.5, 66.5, -26.25)}) if e.name == "eye_of_ender" else e for e in eye_snap.entities]})
    return {
        ObsChannel.F3: convert.to_f3(snap),
        ObsChannel.PIE_CHART: convert.to_pie(snap),
        ObsChannel.HUD: convert.to_hud(snap, FACTS),
        ObsChannel.SCREEN: convert.to_screen(snap, GuiGeometry(1280, 720, 2)),
        ObsChannel.DETECTIONS: convert.to_detections(snap, convert.TrackIds(10)),
        ObsChannel.HAZARDS: convert.to_hazards(snap, FACTS, StateBodyTuning()),
        ObsChannel.SUBTITLES: synthesize(
            [HeardSound(s.name, Vec3(*s.pos), s.age_ticks / 20) for s in snap.sounds], synthetic_subtitle_catalog(),
            convert.player_eye(snap), convert.player_facing(snap), display_s=3.0, front_cos=0.5,
        ),
        ObsChannel.CHAT: convert.to_chat(snap, FACTS),
        ObsChannel.BOSSBAR: convert.to_bossbar(snap),
        ObsChannel.EYE_TRACK: tr.update(later, Stamp(tick=snap.tick + 1)),
        ObsChannel.DEATH: convert.to_death(snap),
    }


# None fields of the rich scenario that are situational (nothing to show), with the reason.
SITUATIONAL = {
    ObsChannel.HAZARDS: {"[].depth_blocks", "[].position"},  # lava has no depth; the void has no position
    ObsChannel.SCREEN: set(),
}


@pytest.mark.parametrize("screen", ["chest_small", "inventory"])
def test_every_payload_has_the_channel_type_and_the_pixel_none_set(screen):
    snap = rich_snapshot(screen)
    st = ScreenType.INVENTORY if screen == "inventory" else ScreenType.CHEST_SMALL
    out = payloads(snap)
    assert set(out) == set(STATE_CHANNELS)
    for ch, value in out.items():
        assert value is not None, ch
        assert payload_type_ok(ch, value), (ch, type(value))
        expected = set(must_be_none(ch, st)) | set(STATE_CANNOT_PRODUCE.get(ch, frozenset())) | SITUATIONAL.get(ch, set())
        if ch is ObsChannel.SCREEN and screen == "chest_small":
            expected |= {"recipe_book_open"}  # chests have no recipe book, on either body
        if ch is ObsChannel.SCREEN and screen == "inventory":
            expected |= {"title"}  # the bridge reports container titles only
        assert significant_none_fields(value) == expected, ch
        assert parity_violations(ch, value, st) == [], ch


def test_state_sources_in_a_live_body_respect_parity():
    async def run():
        h = await connected_state_body()
        obs = await h.body.capture()
        for ch in STATE_CHANNELS:
            r = obs.readings[ch]
            if r.known:
                assert payload_type_ok(ch, r.value)
                screen = obs.screen.value.screen if obs.screen.known else None
                assert parity_violations(ch, r.value, screen) == [], ch

    import asyncio

    asyncio.run(run())


def test_parity_checker_catches_a_leak():
    leaky = HudState(saturation_estimate=4.5)
    assert parity_violations(ObsChannel.HUD, leaky, ScreenType.IN_GAME)
    assert "saturation_estimate" in PIXEL_UNOBSERVABLE[ObsChannel.HUD]
    assert HUD_INVENTORY_ONLY <= must_be_none(ObsChannel.HUD, ScreenType.IN_GAME)
    assert not (HUD_INVENTORY_ONLY & must_be_none(ObsChannel.HUD, ScreenType.INVENTORY))
    assert SERVER_ONLY[ObsChannel.F3] <= must_be_none(ObsChannel.F3)
    assert not (SERVER_ONLY[ObsChannel.F3] & must_be_none(ObsChannel.F3, single_player=True))


def test_none_fields_paths():
    hud = HudState(hotbar=(), effects=())
    paths = none_fields(hud)
    assert {"health", "saturation_estimate", "offhand"} <= paths
    from rsg.core.items import SlotReading

    hud2 = HudState(offhand=SlotReading.empty())
    assert "offhand.stack" in none_fields(hud2) and "offhand.stack" not in significant_none_fields(hud2)


def test_pie_paths_follow_the_core_profiler_path():
    from rsg.core.observation import PieChart

    doc = PieChart.model_fields["path"]
    snap = rich_snapshot()
    assert convert.to_pie(snap).path == ("root", "tick", "level", "entities", "blockEntities")
    assert snap.pie.path[:2] == ["root", "tick"] and doc is not None


# -- parity with the pixel body's own F3 parser (M03) ------------------------------------------------------


def _f3_lines(f3) -> list[str]:
    """The F3 lines a vanilla client would print for this readout; a line is omitted when the state
    body lacks any of its fields (that is how a missing overlay line looks to the pixel parser)."""
    synth = pytest.importorskip("rsg.perception.overlay.synth")
    from rsg.core.units import Dimension, Vec3

    sc = synth.F3Scene(
        position=f3.xyz if f3.xyz else Vec3(0.0, 64.0, 0.0),
        yaw=f3.facing.yaw, pitch=f3.facing.pitch, dimension=f3.dimension or Dimension.OVERWORLD,
        entities_rendered=f3.entities_rendered, entities_loaded=f3.entities_loaded,
        spawn_chunks=f3.spawn_chunks or 0,
        mob_counts=tuple((f3.mob_counts or {}).get(k, 0) for k in ("monster", "creature", "ambient", "water_creature", "water_ambient", "misc")),
        render_distance=f3.render_distance, light=(f3.light_client, f3.light_sky, f3.light_block), biome=f3.biome,
        local_difficulty=(f3.local_difficulty or 0.0, 0.0), day=f3.day or 0,
        targeted_block=(f3.targeted_block, f3.targeted_block_id) if f3.targeted_block else None,
        targeted_fluid=(f3.targeted_fluid, f3.targeted_fluid_id) if f3.targeted_fluid else None,
    )
    left = []
    for line in sc.left_lines():
        if " fps " in line:
            continue  # a protocol client renders no frames
        if line.startswith("Local Difficulty") and (f3.local_difficulty is None or f3.day is None):
            continue
        if line.startswith("SC:") and (f3.mob_counts is None or f3.spawn_chunks is None):
            continue
        left.append(line)
    return left, sc.right_lines()


@pytest.mark.parametrize(
    "server_f3",
    [
        None,  # dedicated rehearsal server, no provider
        {"mob_counts": {"monster": 12, "creature": 5, "ambient": 0, "water_creature": 2, "water_ambient": 3, "misc": 0, "water": 5},
         "spawn_chunks": 289, "local_difficulty": None},
        {"mob_counts": None, "spawn_chunks": None, "local_difficulty": 1.5},
    ],
)
def test_state_f3_none_set_matches_what_the_m03_parser_reads_back(server_f3):
    f3_mod = pytest.importorskip("rsg.perception.overlay.f3")
    from rsg.perception.overlay import lines_from_strings

    overrides = {"f3__day": 4}
    if server_f3:
        overrides.update({f"f3__{k}": v for k, v in server_f3.items()})
    state = convert.to_f3(WireSnapshot.model_validate(wire_snapshot(**overrides)))
    left, right = _f3_lines(state)
    parsed = f3_mod.parse_f3(lines_from_strings(left), lines_from_strings(right)).readout
    ignore = {"fps"}  # the state body never has a frame rate
    assert significant_none_fields(state) - ignore == significant_none_fields(parsed) - ignore
    if state.mob_counts is not None:
        assert parsed.mob_counts == state.mob_counts and parsed.bastion_signal() == state.bastion_signal()
    assert (parsed.local_difficulty is None) == (state.local_difficulty is None) and parsed.day == state.day


def test_parity_tables_cover_every_state_channel():
    for ch in STATE_CHANNELS:
        assert ch in PIXEL_UNOBSERVABLE and ch in CHANNEL_PAYLOAD
    assert SnapshotHub  # imported for the sources' contract
