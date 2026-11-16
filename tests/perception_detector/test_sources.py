"""DetectionSource / HazardSource / EyeTrackSource: channel contract, fail-closed paths, wiring."""

import statistics
import time

import numpy as np
import pytest

from rsg.core.availability import Availability, HealthReport
from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody, ObservationSource
from rsg.core.clock import GameClock
from rsg.core.config import Settings
from rsg.core.events import NotConfiguredEncountered
from rsg.core.knowledge import FactBase
from rsg.core.observation import (
    CHANNEL_PAYLOAD,
    EyeOutcome,
    EyeThrow,
    Frame,
    HazardKind,
    ObsChannel,
    ReadingStatus,
)
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.testing import ManualTickSource, RecordingActuator
from rsg.core.units import Dimension, Facing, Vec3
from rsg.perception.detector import build_detector_sources
from rsg.perception.detector.class_map import ClassMap
from rsg.perception.detector.postprocess import RawDetection
from rsg.perception.detector.sources import (
    DetectionSource,
    DetectorSources,
    SharedPerception,
    merge_detections,
    perception_detector_health,
)
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.hints import (
    META_DEBUG_SCREEN,
    META_DIMENSION,
    META_EXCLUDE,
    META_FACING,
    META_FOV,
    META_POSITION,
    META_SCENE_VISIBLE,
    META_SNEAKING,
    StaticHints,
    ViewHints,
    hints_from_frame,
)

FEET = Vec3(0.5, 64.0, 0.5)
EYE = Vec3(0.5, 65.62, 0.5)


def stamp(tick: int = 0) -> Stamp:
    return Stamp(tick=tick, wall=tick / 20.0)


def end_frame(cam, facing: Facing, frame_id: int = 1, shift_z: float = 0.0) -> Frame:
    img = syn.noise_background(720, 1280, seed=3)
    syn.draw_entity_hitbox(img, cam, EYE, facing, Vec3(3.0, 64.0, 20.0 + shift_z), 0.6, 2.9, eye_height=2.55, look_yaw=180.0)
    syn.draw_entity_hitbox(img, cam, EYE, facing, Vec3(-6.0, 74.0, 45.0), 2.0, 2.0)
    meta = {META_FOV: 70.0, META_FACING: facing, META_POSITION: FEET, META_DIMENSION: Dimension.END}
    return syn.make_frame(img, frame_id, meta=meta)


def make_sources(facts: FactBase, book: ColourBook, **kw) -> DetectorSources:
    shared = SharedPerception(facts, book=book, hints=StaticHints(ViewHints(gui_scale=2)), **kw)
    from rsg.perception.detector.sources import EyeTrackSource, HazardSource

    return DetectorSources(shared, DetectionSource(shared), HazardSource(shared), EyeTrackSource(shared))


class FakeDetector:
    """Test double of the Detector protocol (stands in for trained weights)."""

    name = "fake"

    def __init__(self, raws: list[RawDetection], fail: bool = False) -> None:
        self.class_map = ClassMap.from_mapping(
            {
                "classes": [
                    {"index": 0, "cls": "entity.minecraft.blaze", "entity": "blaze"},
                    {"index": 1, "cls": "hazard.drop", "hazard": "drop"},
                ]
            }
        )
        self.raws = raws
        self.fail = fail
        self.calls = 0

    def health(self) -> HealthReport:
        return HealthReport(component="fake", availability=Availability.AVAILABLE)

    def detect(self, frame: Frame) -> list[RawDetection]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("inference blew up")
        return list(self.raws)


# --- contract ------------------------------------------------------------------------------------------


def test_channels_and_provenance(facts: FactBase, book: ColourBook) -> None:
    srcs = make_sources(facts, book)
    for src in srcs.all():
        assert isinstance(src, ObservationSource)
        assert src.provenance is Provenance.PIXEL_DETECTOR
    assert [s.channel for s in srcs.all()] == [ObsChannel.DETECTIONS, ObsChannel.HAZARDS, ObsChannel.EYE_TRACK]
    assert CHANNEL_PAYLOAD[ObsChannel.EYE_TRACK] is EyeThrow


async def test_no_frame_is_unavailable(facts: FactBase, book: ColourBook) -> None:
    for src in make_sources(facts, book).all():
        r = await src.read(None, stamp())
        assert r.status is ReadingStatus.UNAVAILABLE and r.value is None


@pytest.mark.parametrize("fill", [(0, 0, 0), (255, 255, 255), (90, 120, 60)])
async def test_blank_frames_are_unknown(fill, facts: FactBase, book: ColourBook) -> None:
    frame = syn.make_frame(syn.uniform(720, 1280, fill), meta={META_FOV: 70.0})
    for src in make_sources(facts, book).all():
        r = await src.read(frame, stamp())
        assert r.status is ReadingStatus.UNKNOWN and r.value is None and "blank" in (r.detail or "")


async def test_gui_covering_the_view_is_unknown(facts: FactBase, book: ColourBook, cam70) -> None:
    f = end_frame(cam70, Facing(0.0, 0.0))
    f.meta[META_SCENE_VISIBLE] = False
    for src in make_sources(facts, book).all():
        r = await src.read(f, stamp())
        assert r.status is ReadingStatus.UNKNOWN and "GUI" in (r.detail or "")


# --- detections -----------------------------------------------------------------------------------------------


async def test_end_scene_detections_tracked_across_frames(facts: FactBase, book: ColourBook, cam70) -> None:
    published = []
    srcs = make_sources(facts, book, publish=published.append, detector_unavailable="perception.detector is not configured")
    facing = Facing(0.0, -5.0)
    r1 = await srcs.detections.read(end_frame(cam70, facing, 1), stamp(1))
    assert r1.status is ReadingStatus.OK and r1.provenance is Provenance.PIXEL_DETECTOR
    assert r1.confidence == pytest.approx(0.5) and "classical CV only" in (r1.detail or "")
    classes = {d.cls for d in r1.value}
    assert {"entity.minecraft.enderman", "entity.minecraft.end_crystal", "hitbox.head.enderman"} <= classes
    ender = next(d for d in r1.value if d.cls == "entity.minecraft.enderman")
    assert ender.world_yaw is not None and ender.distance_est is not None and ender.track_id is not None
    r2 = await srcs.detections.read(end_frame(cam70, facing, 2, shift_z=-0.3), stamp(2))
    ender2 = next(d for d in r2.value if d.cls == "entity.minecraft.enderman")
    assert ender2.track_id == ender.track_id
    # the missing learned detector was reported exactly once
    assert len(published) == 1 and isinstance(published[0], NotConfiguredEncountered)
    assert published[0].component == "perception.detector"


async def test_hitboxes_off_and_unknown_fov(facts: FactBase, book: ColourBook, cam70) -> None:
    srcs = make_sources(facts, book)
    f = end_frame(cam70, Facing(0.0, 0.0))
    f.meta["perception.hitboxes_on"] = False
    r = await srcs.detections.read(f, stamp())
    assert r.value == () and "hitboxes off" in (r.detail or "")
    f2 = end_frame(cam70, Facing(0.0, 0.0))
    del f2.meta[META_FOV]
    r2 = await srcs.detections.read(f2, stamp())
    assert r2.value and all(d.yaw_offset_deg is None for d in r2.value)
    assert "FOV unknown" in (r2.detail or "")


async def test_learned_detector_merges_and_feeds_hazards(facts: FactBase, book: ColourBook, cam70) -> None:
    raws = [RawDetection((100.0, 300.0, 130.0, 360.0), 0.9, 0), RawDetection((500.0, 600.0, 800.0, 700.0), 0.8, 1)]
    fake = FakeDetector(raws)
    srcs = make_sources(facts, book, detector=fake)  # type: ignore[arg-type]
    f = end_frame(cam70, Facing(0.0, 20.0))
    rd = await srcs.detections.read(f, stamp())
    rh = await srcs.hazards.read(f, stamp())
    assert fake.calls == 1  # shared per frame
    assert rd.confidence == pytest.approx(0.8)
    blaze = [d for d in rd.value if d.cls == "entity.minecraft.blaze"]
    assert len(blaze) == 1 and "learned" in blaze[0].tags
    assert not any(d.cls == "hazard.drop" for d in rd.value)  # hazards go to the hazard channel
    drops = [h for h in rh.value if h.kind is HazardKind.DROP]
    assert len(drops) == 1 and drops[0].distance_est is not None
    # End frame, no void model and no learned void class: the learned coverage does not override the void cap
    assert rh.status is ReadingStatus.LOW_CONFIDENCE and "void edges not checked" in (rh.detail or "")


async def test_learned_failure_degrades_to_classical(facts: FactBase, book: ColourBook, cam70) -> None:
    srcs = make_sources(facts, book, detector=FakeDetector([], fail=True))  # type: ignore[arg-type]
    r = await srcs.detections.read(end_frame(cam70, Facing(0.0, 0.0)), stamp())
    assert r.status is ReadingStatus.OK and "inference blew up" in (r.detail or "")
    assert any(d.cls == "entity.minecraft.enderman" for d in r.value)


def test_merge_detections_keeps_the_most_confident() -> None:
    from rsg.core.observation import Detection

    a = Detection(cls="entity.minecraft.blaze", bbox_px=(0, 0, 10, 20), confidence=0.6, tags=("hitbox_visible",))
    b = Detection(cls="entity.minecraft.blaze", bbox_px=(1, 0, 11, 20), confidence=0.9, tags=("learned",))
    c = Detection(cls="entity.minecraft.ghast", bbox_px=(1, 0, 11, 20), confidence=0.5)
    out = merge_detections([a, b, c], 0.5)
    assert len(out) == 2 and out[0].confidence == 0.9 and set(out[0].tags) == {"hitbox_visible", "learned"}


# --- hazards -------------------------------------------------------------------------------------------------------


async def test_hazard_source_lava_with_ground_distance(facts: FactBase, book: ColourBook, palettes, cam70) -> None:
    facing = Facing(0.0, 35.0)
    img = syn.noise_background(720, 1280, seed=2)
    quad = [Vec3(-1.5, 64.0, 6.5), Vec3(2.5, 64.0, 6.5), Vec3(2.5, 64.0, 9.5), Vec3(-1.5, 64.0, 9.5)]
    syn.fill_world_quad(img, cam70, EYE, facing, quad, palettes["lava"], seed=1)
    meta = {META_FOV: 70.0, META_FACING: facing, META_POSITION: FEET, META_DIMENSION: Dimension.NETHER}
    standing = syn.make_frame(img, meta={**meta, META_SNEAKING: False})
    r = await make_sources(facts, book).hazards.read(standing, stamp())
    assert r.status is ReadingStatus.OK
    (lava,) = r.value
    # lower bound to the plane one block above the feet, standing eye height
    assert lava.kind is HazardKind.LAVA and lava.distance_est == pytest.approx(6.0 * 0.62 / 1.62, abs=0.3)
    assert lava.position is not None and lava.position.y == pytest.approx(65.0)
    assert "drops need the learned detector" in (r.detail or "")
    # sneaking state unknown: the sneaking eye height (1.27) gives an even nearer bound
    r2 = await make_sources(facts, book).hazards.read(syn.make_frame(img, meta=meta), stamp())
    (lava2,) = r2.value
    assert lava2.distance_est is not None and lava2.distance_est < lava.distance_est <= 6.0


async def test_uncalibrated_lava_model_lowers_hazard_coverage(facts: FactBase, palettes, cam70) -> None:
    img = syn.noise_background(720, 1280, seed=2)
    f = syn.make_frame(img, meta={META_FOV: 70.0, META_FACING: Facing(0.0, 30.0), META_DIMENSION: Dimension.NETHER})
    r = await make_sources(facts, ColourBook.defaults()).hazards.read(f, stamp())
    assert r.value == () and r.status is ReadingStatus.LOW_CONFIDENCE  # an empty list is not a confident "no lava"
    assert "uncalibrated" in (r.detail or "")


async def test_learned_runtime_failure_is_reported_by_hazards(facts: FactBase, book: ColourBook, cam70) -> None:
    srcs = make_sources(facts, book, detector=FakeDetector([], fail=True))  # type: ignore[arg-type]
    f = end_frame(cam70, Facing(0.0, 20.0))
    f.meta[META_DIMENSION] = Dimension.NETHER
    r = await srcs.hazards.read(f, stamp())
    assert "learned detector failed" in (r.detail or "") and "drops not checked" in (r.detail or "")
    assert r.confidence == pytest.approx(0.5)


async def test_learned_detector_is_disabled_after_repeated_failures(facts: FactBase, book: ColourBook, cam70) -> None:
    published = []
    fake = FakeDetector([], fail=True)
    srcs = make_sources(facts, book, detector=fake, publish=published.append)  # type: ignore[arg-type]
    for i in range(6):
        await srcs.detections.read(end_frame(cam70, Facing(0.0, 0.0), i + 1), stamp(i + 1))
    assert fake.calls == 3  # max_learned_failures; never retried afterwards
    assert not srcs.shared.learned_available and "disabled" in (srcs.shared.learned_error or "")
    assert len(published) == 1 and isinstance(published[0], NotConfiguredEncountered)


async def test_learned_load_failure_disables_immediately(facts: FactBase, book: ColourBook, cam70) -> None:
    from rsg.core.errors import NotConfigured

    class BadWeights(FakeDetector):
        def detect(self, frame: Frame) -> list[RawDetection]:
            self.calls += 1
            raise NotConfigured("perception.detector", "could not load detector weights: corrupt", config_key="models.detector_weights_path")

    bad = BadWeights([])
    srcs = make_sources(facts, book, detector=bad)  # type: ignore[arg-type]
    for i in range(3):
        r = await srcs.detections.read(end_frame(cam70, Facing(0.0, 0.0), i + 1), stamp(i + 1))
    assert bad.calls == 1 and "could not load detector weights" in (r.detail or "")
    reports = {h.component: h for h in perception_detector_health(Settings(), srcs.shared)}
    assert reports["perception.detector.runtime"].availability is Availability.UNAVAILABLE


def test_malformed_class_map_does_not_crash_body_construction(facts: FactBase, tmp_path, monkeypatch) -> None:
    from rsg.perception.detector import runtime

    monkeypatch.setattr(runtime, "_module_available", lambda name: True)
    w = tmp_path / "det.onnx"
    w.write_bytes(b"weights")
    c = tmp_path / "classes.yaml"
    c.write_text("classes: [{index: 0}]\n", encoding="utf-8")
    s = Settings()
    s.models.detector_weights_path = w
    s.models.detector_class_map_path = c
    srcs = build_detector_sources(s, facts)
    assert srcs.shared.detector is None and "class map invalid" in (srcs.shared.detector_unavailable or "")
    c.write_text(": not yaml : [", encoding="utf-8")
    assert build_detector_sources(s, facts).shared.detector is None


async def test_hazards_without_eye_height_fact(facts_factory, book: ColourBook, palettes, cam70) -> None:
    facing = Facing(0.0, 35.0)
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_screen_rect(img, (100, 560, 200, 80), palettes["lava"])  # left of the HUD strip (lava under the HUD reads 0.0)
    f = syn.make_frame(img, meta={META_FOV: 70.0, META_FACING: facing})
    r = await make_sources(facts_factory(with_player_eye=False), book).hazards.read(f, stamp())
    assert r.value and r.value[0].distance_est is None
    assert "eye height" in (r.detail or "")


async def test_hazards_in_the_end_without_void_model_are_low_confidence(facts: FactBase, book: ColourBook, cam70) -> None:
    r = await make_sources(facts, book).hazards.read(end_frame(cam70, Facing(0.0, 30.0)), stamp())
    assert r.status is ReadingStatus.LOW_CONFIDENCE and "void edges not checked" in (r.detail or "")


async def test_hazards_unavailable_without_any_model(facts: FactBase) -> None:
    r = await make_sources(facts, ColourBook({})).hazards.read(syn.make_frame(syn.noise_background(72, 128)), stamp())
    assert r.status is ReadingStatus.UNAVAILABLE


# --- eye track ---------------------------------------------------------------------------------------------------


async def test_eye_track_source_sequence(facts: FactBase, book: ColourBook, palettes) -> None:
    src = make_sources(facts, book).eye_track
    first = await src.read(syn.make_frame(syn.noise_background(720, 1280, seed=1), meta={META_FOV: 70.0}), stamp(0))
    assert first.status is ReadingStatus.UNKNOWN and "no thrown eye" in (first.detail or "")
    last = None
    seq = [((640.0, 420.0 - 12.0 * t), True) for t in range(20)] + [((640.0, 192.0), True)] * 6 + [(None, False)] * 3
    for i, (pos, parts) in enumerate(seq, start=1):
        img = syn.noise_background(720, 1280, seed=1)
        if pos is not None:
            syn.draw_particles(img, pos, 40, 40.0, palettes["particles"], seed=i)
            syn.draw_sprite(img, pos, 16, palettes["eye"], seed=i)
        meta = {META_FOV: 70.0, META_FACING: Facing(10.0, 0.0), META_POSITION: FEET}
        last = await src.read(syn.make_frame(img, i, meta=meta), stamp(i))
    assert last is not None and last.status in (ReadingStatus.OK, ReadingStatus.LOW_CONFIDENCE)
    thr = last.value
    assert isinstance(thr, EyeThrow) and thr.outcome is EyeOutcome.SHATTERED and thr.thrown_from == FEET
    assert thr.aligned_facing is not None and abs(thr.aligned_facing.yaw - 10.0) < 0.5


async def test_eye_track_unavailable_without_sprite_model(facts: FactBase) -> None:
    r = await make_sources(facts, ColourBook({})).eye_track.read(syn.make_frame(syn.noise_background(72, 128)), stamp())
    assert r.status is ReadingStatus.UNAVAILABLE


# --- wiring ----------------------------------------------------------------------------------------------------------


def test_hints_from_frame_meta() -> None:
    f = syn.make_frame(np.zeros((4, 4, 3), np.uint8), meta={META_FACING: (90.0, 10.0), META_POSITION: (1, 2, 3), META_DIMENSION: "minecraft:the_end"}, gui_scale=3)
    h = hints_from_frame(f, ViewHints(fov_deg=70.0, fov_assumed=True))
    assert h.facing == Facing(90.0, 10.0) and h.position == Vec3(1, 2, 3) and h.dimension is Dimension.END
    assert h.fov_deg == 70.0 and h.gui_scale == 3 and h.fov_assumed  # defaulted FOV stays flagged
    assert h.sneaking is None and h.debug_screen is None
    f.meta.update({META_FOV: 30.0, META_SNEAKING: True, META_DEBUG_SCREEN: False, META_EXCLUDE: [(0, 0, 10, 10)]})
    h2 = hints_from_frame(f, ViewHints(fov_deg=70.0, fov_assumed=True))
    assert h2.fov_deg == 30.0 and not h2.fov_assumed and h2.sneaking is True and h2.debug_screen is False
    assert h2.exclude_rects == ((0, 0, 10, 10),)
    assert h.eye_position(1.62) == Vec3(1, 3.62, 3) and h.eye_position(None) is None
    with pytest.raises(TypeError):
        hints_from_frame(syn.make_frame(np.zeros((4, 4, 3), np.uint8), meta={META_FACING: "north"}))


async def test_build_detector_sources_unconfigured_and_health(facts: FactBase) -> None:
    from rsg.core.assets import SyntheticAssetSource

    s = Settings()
    srcs = build_detector_sources(s, facts, assets=SyntheticAssetSource(seed=2))
    assert srcs.shared.detector is None and "detector_weights_path" in (srcs.shared.detector_unavailable or "")
    assert srcs.shared.book.source.startswith("defaults+assets")
    h = srcs.shared.hints(None)
    assert h.fov_deg is None and h.gui_scale == s.client.gui_scale  # no per-frame FOV: bearings fail closed
    reports = perception_detector_health(s, srcs.shared)
    by = {r.component: r for r in reports}
    assert by["perception.detector"].availability is Availability.NOT_CONFIGURED
    assert by["perception.vision.lava"].availability is Availability.AVAILABLE  # jar-style palette
    assert by["perception.vision.purple_particles"].availability is Availability.DEGRADED
    assert by["perception.vision.void"].availability is Availability.NOT_CONFIGURED
    assert by["perception.vision.basalt"].availability is Availability.NOT_CONFIGURED  # no jar palette: it matched shadows (2026-11-16)
    assert perception_detector_health(s)[0].component == "perception.detector"
    core_only = {r.component: r for r in perception_detector_health(s, build_detector_sources(s, FactBase.load_core()).shared)}
    assert core_only["perception.vision.ground_distance"].availability is Availability.DEGRADED
    assert core_only["perception.vision.gaze_cone"].availability is Availability.DEGRADED


async def test_default_fov_is_flagged_as_assumed(facts: FactBase, book: ColourBook, cam70) -> None:
    s = Settings()
    srcs = build_detector_sources(s, facts, default_fov_deg=float(s.client.fov_normal))
    srcs.shared.book = book
    f = end_frame(cam70, Facing(0.0, -5.0))
    del f.meta[META_FOV]
    r = await srcs.detections.read(f, stamp())
    assert r.value and all("fov_assumed" in d.tags for d in r.value)
    assert "FOV assumed" in (r.detail or "")
    # a per-frame FOV clears the flag
    r2 = await srcs.detections.read(end_frame(cam70, Facing(0.0, -5.0), 2), stamp(2))
    assert r2.value and not any("fov_assumed" in d.tags for d in r2.value)


async def test_sources_inside_a_composed_body(facts: FactBase, book: ColourBook, cam70) -> None:
    class Frames:
        def __init__(self) -> None:
            self.n = 0

        async def grab(self) -> Frame:
            self.n += 1
            return end_frame(cam70, Facing(0.0, -5.0), self.n)

    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    srcs = make_sources(facts, book)
    caps = BodyCapabilities(kind=BodyKind.PIXEL, channels=frozenset(s.channel for s in srcs.all()), has_frames=True)
    body = ComposedBody(kind=BodyKind.PIXEL, capabilities=caps, actuator=RecordingActuator(ticks=ticks), sources=list(srcs.all()), clock=clock, frame_source=Frames())
    obs = await body.capture()
    dets = obs.get(ObsChannel.DETECTIONS)
    assert dets.known and dets.provenance is Provenance.PIXEL_DETECTOR
    assert any(d.cls == "entity.minecraft.enderman" for d in dets.value)
    assert obs.get(ObsChannel.HAZARDS).status in (ReadingStatus.OK, ReadingStatus.LOW_CONFIDENCE)
    assert obs.get(ObsChannel.EYE_TRACK).status is ReadingStatus.UNKNOWN


async def test_throughput_on_a_1280x720_frame(facts: FactBase, book: ColourBook, palettes, cam70) -> None:
    """Generous bound: the design budget is ~10-15 ms per channel; CI machines vary."""
    srcs = make_sources(facts, book)
    f = end_frame(cam70, Facing(0.0, 20.0))
    syn.fill_screen_rect(f.pixels, (200, 600, 300, 100), palettes["lava"])
    syn.draw_particles(f.pixels, (900.0, 300.0), 40, 40.0, palettes["particles"])
    syn.draw_sprite(f.pixels, (900.0, 300.0), 16, palettes["eye"])
    times: dict[str, list[float]] = {"det": [], "haz": [], "eye": []}
    for i in range(7):
        frame = Frame(frame_id=i, pixels=f.pixels, wall=0.0, gui_scale=2, meta=dict(f.meta))
        for key, src in (("det", srcs.detections), ("haz", srcs.hazards), ("eye", srcs.eye_track)):
            t = time.perf_counter()
            await src.read(frame, stamp(i))
            times[key].append((time.perf_counter() - t) * 1000)
    med = {k: statistics.median(v[1:]) for k, v in times.items()}
    print("median ms per channel:", {k: round(v, 2) for k, v in med.items()})
    assert all(v < 60.0 for v in med.values()), med
