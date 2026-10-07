"""Calibration store, geometry probe, source factory (NotConfigured / fake jar) and ComposedBody integration."""

import json
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest

from rsg.core.assets import SyntheticAssetSource
from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody, ObservationSource
from rsg.core.clock import GameClock
from rsg.core.config import ClientSettingsProfile, Settings
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.observation import DeathCause, Frame, ObsChannel, ReadingStatus, SubtitleDirection
from rsg.core.provenance import Provenance
from rsg.core.testing import ManualTickSource, RecordingActuator
from rsg.core.units import BlockPos, Vec3
from rsg.perception.calibration import (
    MACHINE_ID_ENV,
    BastionCalibration,
    CalibrationRecord,
    CalibrationStore,
    GlyphCalibration,
    PieCalibration,
    bastion_threshold,
    default_machine_id,
    pie_spawner_policy,
)
from rsg.perception.calibration.probe import probe_f3_against, probe_glyph_geometry
from rsg.perception.overlay import F3Source, OverlayContext, build_overlay_sources, overlay_sources_from_settings
from rsg.perception.overlay.synth import (
    SYNTHETIC_LANG,
    F3Scene,
    render_boss_bar,
    render_chat,
    render_death_screen,
    render_f3,
    render_subtitles,
    scene,
)
from rsg.perception.text import BitmapFont


# -- store -------------------------------------------------------------------------------------------------------


def test_store_roundtrip_and_keys(tmp_path: Path) -> None:
    store = CalibrationStore(tmp_path, machine_id="test-machine")
    prof = ClientSettingsProfile(render_distance=12)
    rec = store.load(prof)
    assert rec.is_default and rec.calibration_key == prof.calibration_key() and rec.machine_id == "test-machine"
    assert not store.exists(prof) and store.keys() == []
    new = rec.evolve(
        glyph=GlyphCalibration(gui_scale=2, origin_x_px=8, origin_y_px=30),
        bastion=BastionCalibration(entity_counter_threshold=27, partial_floor=12, validation_ref="V09", evidence_refs=("run-1",)),
        notes="measured",
    )
    path = store.save(new)
    assert path == store.path_for(prof) and path.is_file()
    back = store.load(prof)
    assert not back.is_default and back.glyph.origin_y_px == 30 and back.bastion.entity_counter_threshold == 27
    assert back.created_at is not None and back.updated_at is not None
    assert store.keys() == [prof.calibration_key()]
    # another client profile is another record
    other = ClientSettingsProfile(render_distance=16)
    assert store.load(other).is_default
    upd = store.update(prof, pie=PieCalibration(spawner_min_pct_of_parent=5.0, validation_ref="V10"))
    assert upd.pie.spawner_min_pct_of_parent == 5.0 and upd.bastion.entity_counter_threshold == 27
    assert not any(p.name.startswith(".cal-") for p in path.parent.iterdir())  # no temp files left


def test_store_refuses_foreign_records(tmp_path: Path) -> None:
    store = CalibrationStore(tmp_path, machine_id="a")
    prof = ClientSettingsProfile()
    with pytest.raises(ValueError):
        store.save(CalibrationRecord.default("b", prof))
    p = store.path_for(prof)
    p.parent.mkdir(parents=True)
    p.write_text(CalibrationRecord.default("b", prof).model_dump_json())
    with pytest.raises(ValueError):
        store.load(prof)
    with pytest.raises(ValueError):
        CalibrationStore(tmp_path, machine_id="../escape")
    bad = json.loads(CalibrationRecord.default("a", prof).model_dump_json())
    bad["schema_version"] = 99
    p.write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        store.load(prof)


def test_machine_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(MACHINE_ID_ENV, raising=False)
    monkeypatch.setenv("RSG_MACHINE_ID_FILE", str(tmp_path / "machine_id"))
    a = default_machine_id()
    assert a.startswith("m-") and a == default_machine_id()
    monkeypatch.setenv(MACHINE_ID_ENV, "rig-7")
    assert default_machine_id() == "rig-7"
    monkeypatch.setenv(MACHINE_ID_ENV, "bad id!")
    with pytest.raises(ValueError):
        default_machine_id()


def test_machine_id_survives_a_reboot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """2026-10-07 13:03 reboot: uuid.getnode() returned a new (per-boot) MAC, the hashed id changed
    and every aim-gain / layout record was orphaned. The first id is kept in a file and reused."""
    import uuid

    monkeypatch.delenv(MACHINE_ID_ENV, raising=False)
    monkeypatch.setenv("RSG_MACHINE_ID_FILE", str(tmp_path / "state" / "machine_id"))
    monkeypatch.setattr(uuid, "getnode", lambda: 0x43F02F28A97D)
    before = default_machine_id()
    assert (tmp_path / "state" / "machine_id").read_text().strip() == before
    monkeypatch.setattr(uuid, "getnode", lambda: 0xDA539A21DA84)  # after the reboot
    assert default_machine_id() == before
    (tmp_path / "state" / "machine_id").write_text("bad id!\n")
    assert default_machine_id().startswith("m-")  # an unsafe kept value is ignored and replaced


def test_store_from_settings(tmp_path: Path) -> None:
    s = Settings.load(path=tmp_path / "none.yaml", env={"RSG__PATHS__CALIBRATION_DIR": str(tmp_path / "cal")})
    store = CalibrationStore.from_settings(s, "m1")
    assert store.root == tmp_path / "cal"


def test_threshold_fallbacks(facts: FactBase) -> None:
    rec = CalibrationRecord.default()
    th = bastion_threshold(rec, facts)
    assert th is not None and th.source == "fact" and th.used_conservative and th.value == int(facts.num("bastion.entity_counter_threshold"))
    assert bastion_threshold(rec, None) is None
    cal = rec.evolve(bastion=BastionCalibration(entity_counter_threshold=31, validation_ref="V09"))
    th2 = bastion_threshold(cal, facts)
    assert th2.value == 31 and th2.source == "calibration" and th2.validated
    pol = pie_spawner_policy(rec, facts)
    assert pol.source == "fact" and pol.value == facts.value("pie_chart.spawner_signal").value


# -- probe -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale,offset", [(2, (0, 0)), (2, (8, 31)), (3, (5, 26))])
def test_probe_glyph_geometry(font: BitmapFont, scale: int, offset: tuple[int, int]) -> None:
    px = scene(1290, 760, seed=scale, kind="gradient")
    sc = F3Scene(Vec3(1.5, 64, -2.5))
    render_f3(px, font, scale, sc.left_lines(), sc.right_lines(), origin_px=offset)
    g = probe_glyph_geometry(px, font)
    assert g is not None and (g.gui_scale, g.origin_x_px, g.origin_y_px) == (scale, *offset)
    assert g.font_fingerprint == font.fingerprint
    assert probe_glyph_geometry(scene(400, 300, kind="dark"), font) is None


def test_probe_f3_against(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, kind="dark")
    sc = F3Scene(Vec3(10.5, 70, 10.5), entities_loaded=99)
    render_f3(px, font, 2, sc.left_lines(), sc.right_lines())
    r = F3Source(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), _stamp()).value
    assert probe_f3_against(r, {"block": BlockPos(10, 70, 10), "entities_loaded": 99}) == {}
    assert probe_f3_against(r, {"entities_loaded": 98}) == {"entities_loaded": (99, 98)}


def _stamp():
    from rsg.core.stamp import Stamp

    return Stamp(tick=0, wall=0.0)


# -- factory -----------------------------------------------------------------------------------------------------


def test_sources_from_settings_fail_closed_without_jar(tmp_path: Path) -> None:
    s = Settings.load(path=tmp_path / "none.yaml", env={})
    with pytest.raises(NotConfigured) as ei:
        overlay_sources_from_settings(s)
    assert "client_jar_path" in str(ei.value)


def _png(rgba: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
    assert ok
    return buf.tobytes()


def _fake_jar(path: Path, assets: SyntheticAssetSource) -> Path:
    """A synthetic stand-in for the user's 1.16.1 jar (procedural font, invented strings)."""
    bars = np.zeros((256, 256, 4), np.uint8)
    bars[0:5, :182] = (90, 10, 70, 255)
    bars[5:10, :182] = (236, 0, 184, 255)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1", "name": "1.16.1"}))
        z.writestr("assets/minecraft/textures/font/ascii.png", _png(assets.font_page()))
        z.writestr("assets/minecraft/lang/en_us.json", json.dumps(SYNTHETIC_LANG))
        z.writestr("assets/minecraft/textures/gui/bars.png", _png(bars))
        sounds = {
            "entity.ghast.warn": {"subtitle": "subtitles.entity.ghast.warn", "sounds": []},
            "block.stone.break": {"subtitle": "subtitles.block.generic.break", "sounds": []},
            "block.dirt.break": {"subtitle": "subtitles.block.generic.break", "sounds": []},
        }
        z.writestr("assets/minecraft/sounds.json", json.dumps(sounds))
    return path


class _OneFrame:
    def __init__(self, frame: Frame) -> None:
        self.frame = frame

    async def grab(self) -> Frame:
        return self.frame


async def test_full_stack_through_composed_body(tmp_path: Path, assets: SyntheticAssetSource, facts: FactBase) -> None:
    jar = _fake_jar(tmp_path / "1.16.1.jar", assets)
    env = {"RSG__PATHS__CLIENT_JAR_PATH": str(jar), "RSG__PATHS__CALIBRATION_DIR": str(tmp_path / "cal")}
    settings = Settings.load(path=tmp_path / "none.yaml", env=env)
    sources = overlay_sources_from_settings(settings, facts=facts, machine_id="ci")
    assert [s.channel for s in sources] == [ObsChannel.F3, ObsChannel.PIE_CHART, ObsChannel.SUBTITLES, ObsChannel.CHAT, ObsChannel.BOSSBAR, ObsChannel.DEATH]
    assert all(isinstance(s, ObservationSource) and s.provenance is Provenance.PIXEL_OVERLAY for s in sources)

    font = BitmapFont.from_assets(assets)
    px = scene(1280, 720, seed=9, kind="dark")
    sc = F3Scene(Vec3(-100.25, 40, 300.75), entities_loaded=140, mob_counts=(70, 30, 0, 0, 0, 0), targeted_block=(BlockPos(-101, 39, 300), "minecraft:stone"))
    render_f3(px, font, 2, sc.left_lines(), sc.right_lines())
    render_subtitles(px, font, 2, [("Ghast howls", SubtitleDirection.LEFT, 0.0)])
    render_chat(px, font, 2, ["Steve forgot to breathe", "{Alex} gg"])
    render_boss_bar(px, font, 2, "Sky Wyrm", 1.0, progress_rgb=(236, 0, 184), background_rgb=(90, 10, 70))
    frame = Frame(5, px, 0.0, gui_scale=2)

    clock = GameClock(tick_source=ManualTickSource(40))
    clock.start()
    caps = BodyCapabilities(kind=BodyKind.PIXEL, channels=frozenset(s.channel for s in sources), has_frames=True)
    body = ComposedBody(kind=BodyKind.PIXEL, capabilities=caps, actuator=RecordingActuator(), sources=sources, clock=clock, frame_source=_OneFrame(frame))
    obs = await body.capture()
    assert obs.frame_id == 5
    f3 = obs.f3
    assert f3.status is ReadingStatus.OK and f3.value.block == BlockPos(-101, 40, 300) and f3.value.bastion_signal() == 40
    assert f3.value.targeted_block_id == "minecraft:stone"
    assert obs.get(ObsChannel.SUBTITLES).value[0].key == "entity.ghast.warn"
    sub_src = sources[2]
    assert sub_src.sound_events is not None and sub_src.key_for("Something crumbles") is None  # sounds.json: several break events
    assert obs.get(ObsChannel.CHAT).value[0].text.text == "Steve forgot to breathe"
    bar = obs.get(ObsChannel.BOSSBAR).value
    assert bar.name == "Sky Wyrm" and bar.fraction == 1.0 and bar.color == "pink"  # references from the jar texture
    death = obs.get(ObsChannel.DEATH)
    assert death.status is ReadingStatus.OK and death.value.dead is False  # tint absent, newest chat line is not a death
    assert obs.get(ObsChannel.PIE_CHART).status is ReadingStatus.UNKNOWN
    for r in obs.readings.values():
        assert r.provenance is Provenance.PIXEL_OVERLAY and r.stamp.frame_id == 5

    dead = scene(1280, 720, seed=10, kind="noise")
    render_death_screen(dead, font, 2, "You perished!", "Steve tried a lava bath")
    body2 = ComposedBody(kind=BodyKind.PIXEL, capabilities=caps, actuator=RecordingActuator(), sources=sources, clock=clock, frame_source=_OneFrame(Frame(6, dead, 0.0, gui_scale=2)))
    info = (await body2.capture()).get(ObsChannel.DEATH).value
    assert info.dead and info.cause is DeathCause.LAVA and info.cause.items_lost


def test_build_sources_share_one_context(ctx: OverlayContext) -> None:
    srcs = build_overlay_sources(ctx)
    assert len({id(s.ctx) for s in srcs}) == 1 and len({s.source_id for s in srcs}) == 6


# -- the user's real jar (skipped unless configured) -------------------------------------------------------------


@pytest.mark.untested_integration
def test_real_jar_font_and_language_table(tmp_path: Path) -> None:
    import os

    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
    from rsg.core.assets import JarAssetSource

    assets = JarAssetSource(jar)
    ctx = OverlayContext.from_assets(assets)
    for key in ("deathScreen.title", "block.minecraft.set_spawn", "entity.minecraft.ender_dragon", "chat.type.text", "death.attack.lava"):
        assert ctx.lexicon is not None and ctx.lexicon.get(key), key
    assert bar_refs_ok(assets)
    # the real glyph table round-trips a synthetic F3 screen drawn with it
    sc = F3Scene(Vec3(-123.456, 64.0, 789.5), yaw=-45.2, pitch=10.0, targeted_block=(BlockPos(-124, 63, 789), "minecraft:stone"))
    for scale in (2, 3):
        px = scene(1280, 720, seed=scale, kind="gradient")
        render_f3(px, ctx.font, scale, sc.left_lines(), sc.right_lines())
        r = F3Source(ctx).read_frame(Frame(1, px, 0.0, gui_scale=scale), _stamp()).value
        assert r.block == BlockPos(-124, 64, 789) and r.targeted_block_id == "minecraft:stone"


def bar_refs_ok(assets) -> bool:
    from rsg.perception.overlay import bar_reference_colours

    refs = bar_reference_colours(assets)
    return refs is not None and "pink" in refs
