"""Pie chart legend and subtitle round trips."""

import numpy as np
import pytest

from rsg.core.config import ClientSettingsProfile
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, PieChart, PieEntry, ReadingStatus, SubtitleDirection
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view
from rsg.perception.calibration import CalibrationRecord, PieCalibration
from rsg.perception.overlay import ChatSource, OverlayContext, PieSource, SoundEventIndex, SubtitleSource, normalise_subtitle_key, spawner_signal
from rsg.perception.overlay.synth import pie_colour, render_pie, render_subtitles, scene, subtitle_grey
from rsg.perception.text import BitmapFont

STAMP = Stamp(tick=1, wall=0.0)
PATH = ("root", "tick", "level", "entities", "blockEntities")


def _pie_frame(font: BitmapFont, entries, path=PATH, *, kind: str = "dark", seed: int = 0, **kw) -> Frame:
    px = scene(1280, 720, seed=seed, kind=kind)
    render_pie(px, font, path, entries, **kw)
    return Frame(1, px, 0.0, gui_scale=2)


def test_pie_legend_roundtrip(ctx: OverlayContext, font: BitmapFont) -> None:
    rng = np.random.default_rng(3)
    names = ["minecraft:mob_spawner", "minecraft:chest", "minecraft:furnace", "minecraft:hopper", "minecraft:sign"]
    for trial in range(5):
        k = int(rng.integers(1, len(names) + 1))
        pp = rng.dirichlet(np.ones(k)) * 100
        entries = [(names[i], round(float(pp[i]), 2), round(float(pp[i]) * 0.07, 2)) for i in range(k)]
        entries.sort(key=lambda e: -e[1])
        rd = PieSource(ctx).read_frame(_pie_frame(font, entries, seed=trial), STAMP)
        assert rd.status is ReadingStatus.OK, rd.detail
        pie = rd.value
        assert pie.path == PATH
        assert [e.name for e in pie.entries] == [e[0] for e in entries]
        for got, (name, a, b) in zip(pie.entries, entries):
            assert got.pct_of_parent == pytest.approx(a) and got.pct_of_total == pytest.approx(b)
            assert got.color_rgb == pie_colour(name)
        assert [e.index for e in pie.entries] == list(range(1, k + 1))


def test_pie_unspecified_and_root_header(ctx: OverlayContext, font: BitmapFont) -> None:
    entries = [("tick", 70.0, 70.0), ("render", 20.0, 20.0), ("unspecified", 10.0, 10.0)]
    pie = PieSource(ctx).read_frame(_pie_frame(font, entries, ("root",), unspecified_last=True), STAMP).value
    assert pie.path == ("root",)
    assert [e.index for e in pie.entries] == [1, 2, None]
    assert pie.find("render").pct_of_parent == 20.0


def test_a_legend_line_that_does_not_decode_hides_none_below_it(ctx: OverlayContext, font: BitmapFont) -> None:
    """Live 2026-10-22 (cloud machine, purple Nether background): "[2] unspecified" did not decode, the reader stopped there,
    and pie_scan never saw "[3] entities" (its bearing sweep failed every time)."""
    entries = [("terrain", 85.3, 65.6), ("sky", 6.4, 4.9), ("entities", 3.4, 2.6), ("lightTex", 1.4, 1.1)]
    frame = _pie_frame(font, entries, ("root", "gameRenderer", "level"))
    lay = ctx.layout.pie
    x0 = 1280 - lay.centre_right + lay.label_dx
    y = 720 - lay.centre_bottom + lay.entries_dy + 1 * lay.entry_pitch  # the second legend line
    rng = np.random.default_rng(7)
    frame.pixels[y : y + 8, x0 : x0 + 60] = rng.integers(0, 255, size=(8, 60, 3), dtype=np.uint8)
    pie = PieSource(ctx).read_frame(frame, STAMP).value
    names = [e.name for e in pie.entries]
    assert "sky" not in names and names == ["terrain", "entities", "lightTex"], names
    assert pie.find("entities").index == 3


def test_pie_not_open_is_unknown(ctx: OverlayContext) -> None:
    rd = PieSource(ctx).read_frame(Frame(1, scene(1280, 720, kind="dark"), 0.0), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and "not visible" in (rd.detail or "")


def test_spawner_signal_policy(ctx: OverlayContext, facts: FactBase) -> None:
    pie = PieChart(path=PATH, entries=(PieEntry(name="minecraft:mob_spawner", pct_of_parent=12.5), PieEntry(name="minecraft:chest", pct_of_parent=87.5)))
    sig = spawner_signal(pie, ctx.calibration, facts)
    assert sig.in_section and sig.present and sig.pct_of_parent == 12.5
    assert sig.tie_breaker_only and sig.meets_threshold is None and sig.policy.used_conservative  # V10 untested
    cal = ctx.calibration.evolve(pie=PieCalibration(spawner_min_pct_of_parent=20.0, validation_ref="V10"))
    sig2 = spawner_signal(pie, cal, facts)
    assert not sig2.tie_breaker_only and sig2.meets_threshold is False
    none = spawner_signal(PieChart(path=PATH, entries=(PieEntry(name="minecraft:chest"),)), cal, facts)
    assert none.present is False and none.meets_threshold is False
    wrong = spawner_signal(PieChart(path=("root", "tick"), entries=pie.entries), ctx.calibration, facts)
    assert not wrong.in_section and wrong.present is None
    assert spawner_signal(pie, CalibrationRecord.default(), None).policy.value == "tie_breaker_only"


def test_unvalidated_calibrated_pie_threshold_stays_a_tie_breaker(ctx: OverlayContext, facts: FactBase) -> None:
    pie = PieChart(path=PATH, entries=(PieEntry(name="minecraft:mob_spawner", pct_of_parent=30.0),))
    cal = ctx.calibration.evolve(pie=PieCalibration(spawner_min_pct_of_parent=20.0))  # no validation_ref
    sig = spawner_signal(pie, cal, facts)
    assert sig.policy.source == "calibration" and not sig.policy.validated
    assert sig.tie_breaker_only and sig.meets_threshold is None


# -- subtitles -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
@pytest.mark.parametrize("kind", ["bright", "noise", "dark"])
def test_subtitle_roundtrip(ctx: OverlayContext, font: BitmapFont, scale: int, kind: str) -> None:
    entries = [
        ("Creeper fizzes", SubtitleDirection.LEFT, 0.25),
        ("Feet patter", SubtitleDirection.RIGHT, 1.5),
        ("Magma blips", SubtitleDirection.NONE, 0.0),
        ("Ghast howls", SubtitleDirection.LEFT, 2.9),
        ("Unknown noise here", SubtitleDirection.RIGHT, 1.0),
    ]
    px = scene(1280, 720, seed=scale, kind=kind)
    render_subtitles(px, font, scale, entries)
    rd = SubtitleSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP)
    assert rd.status is ReadingStatus.OK, rd.detail
    subs = rd.value
    assert [s.text for s in subs] == [e[0] for e in entries]
    assert [s.direction for s in subs] == [e[1] for e in entries]
    assert [s.key for s in subs] == ["entity.creeper.primed", None, "block.lava.pop", "entity.ghast.warn", None]
    for s, (_, _, age) in zip(subs, entries):
        lvl = subtitle_grey(age)
        assert s.age_s == pytest.approx((255 - lvl) / 180 * 3.0, abs=1e-6)
        assert abs(s.age_s - age) < 0.02


def test_subtitle_candidates_and_empty(ctx: OverlayContext) -> None:
    src = SubtitleSource(ctx)
    assert set(src.candidates("Feet patter")) == {"entity.generic.footsteps", "block.generic.footsteps"}
    rd = src.read_frame(Frame(1, scene(1280, 720, kind="bright"), 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.OK and rd.value == ()


def test_subtitles_without_language_table_have_no_keys(font: BitmapFont) -> None:
    px = scene(1280, 720, kind="dark")
    render_subtitles(px, font, 2, [("Creeper fizzes", SubtitleDirection.RIGHT, 0.0)])
    rd = SubtitleSource(OverlayContext(font)).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.value[0].text == "Creeper fizzes" and rd.value[0].key is None


def _smear_line(px: np.ndarray, ctx: OverlayContext, index: int, scale: int = 2) -> None:
    """Paint ink stripes over subtitle entry ``index`` so it cannot be decoded."""
    lay = ctx.layout.subtitles
    sh, sw = px.shape[0] // scale, px.shape[1] // scale
    top = sh - lay.bottom - index * lay.line_pitch - lay.half_height
    for x in range(sw - 60, sw - 30, 2):
        px[top * scale : (top + 8) * scale, x * scale : (x + 1) * scale] = 230


def test_unreadable_subtitle_lines_never_read_as_none(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=1, kind="dark")
    render_subtitles(px, font, 2, [("Creeper fizzes", SubtitleDirection.LEFT, 0.0)])
    _smear_line(px, ctx, 0)
    rd = SubtitleSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and not rd.known
    assert make_view(subtitles=rd).subtitle_seen("entity.creeper.primed") is None  # not "no hiss"
    two = scene(1280, 720, seed=1, kind="dark")
    render_subtitles(two, font, 2, [("Creeper fizzes", SubtitleDirection.LEFT, 0.0), ("Magma blips", SubtitleDirection.NONE, 0.5)])
    _smear_line(two, ctx, 0)
    rd2 = SubtitleSource(ctx).read_frame(Frame(1, two, 0.0, gui_scale=2), STAMP)
    assert rd2.status is ReadingStatus.LOW_CONFIDENCE and "unreadable" in (rd2.detail or "")
    assert [x.key for x in rd2.value] == ["block.lava.pop"]  # the readable entry is kept (positive evidence)
    assert rd2.confidence < ctx.calibration.policy.low_confidence_below


@pytest.mark.parametrize("entries", [1, 2])
def test_a_dark_scene_beside_the_bottom_entry_does_not_widen_the_box(ctx: OverlayContext, font: BitmapFont, entries: int) -> None:
    """Live 2026-10-30 END-13: the scene was dark beside the bottom entry's top row, so the box seemed to run far left
    of its real edge, a bright speck there joined the text ("' Dragon flaps >") and the entry was unreadable. The box's
    edge is the tightest dark run over every entry's text-free rows (above and below its text)."""
    lay = ctx.layout.subtitles
    px = scene(1280, 720, seed=3, kind="dark")
    rows = [("Creeper fizzes", SubtitleDirection.RIGHT, 0.5), ("Magma blips", SubtitleDirection.NONE, 1.0)][:entries]
    render_subtitles(px, font, 2, rows)
    sh, sw = 360, 640
    top0 = sh - lay.bottom - lay.half_height
    px[top0 * 2 : (top0 + 7) * 2, (sw - 170) * 2 : (sw - 169) * 2] = 230  # a speck left of the box, in the text rows
    edge_row = top0 + 2 * lay.half_height if entries == 1 else top0 - lay.line_pitch - 1  # a text-free row of the box
    px[edge_row * 2 : (edge_row + 1) * 2, (sw - 180) * 2 : (sw - 160) * 2] = 230
    rd = SubtitleSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.OK, rd.detail
    assert [s.text for s in rd.value] == [r[0] for r in rows]


def test_a_dark_patch_above_the_box_does_not_cut_its_entries_short(ctx: OverlayContext, font: BitmapFont) -> None:
    """Live END-13 frame: the scene above a one-entry box was dark for 60 columns from the right edge and bright beyond,
    so it passed for a narrower second entry, and narrowing the box to it read "yer hurts"."""
    lay = ctx.layout.subtitles
    px = scene(1280, 720, seed=4, kind="dark")
    render_subtitles(px, font, 2, [("Creeper fizzes", SubtitleDirection.NONE, 0.5)])
    cy0 = 360 - lay.bottom
    px[(cy0 - 15) * 2 : (cy0 - 5) * 2, : (640 - 60) * 2] = 200  # the scene above the box: bright, but dark at the right
    rd = SubtitleSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert [s.text for s in rd.value] == ["Creeper fizzes"], rd.detail


def test_subtitles_disabled_or_blank_frame(font: BitmapFont, ctx: OverlayContext) -> None:
    off = OverlayContext(font, lexicon=ctx.lexicon, profile=ClientSettingsProfile(subtitles=False))
    rd = SubtitleSource(off).read_frame(Frame(1, scene(1280, 720, kind="dark"), 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNAVAILABLE and "disabled" in (rd.detail or "")
    for value in (0, 128):
        blank = SubtitleSource(ctx).read_frame(Frame(1, np.full((720, 1280, 3), value, np.uint8), 0.0, gui_scale=2), STAMP)
        assert blank.status is ReadingStatus.UNKNOWN
    chat_blank = ChatSource(ctx).read_frame(Frame(1, np.zeros((720, 1280, 3), np.uint8), 0.0, gui_scale=2), STAMP)
    assert chat_blank.status is ReadingStatus.UNKNOWN


SOUNDS = {
    "entity.creeper.primed": {"subtitle": "subtitles.entity.creeper.primed", "sounds": []},
    "minecraft:block.lava.pop": {"subtitle": "subtitles.block.lava.pop", "sounds": []},
    "block.stone.break": {"subtitle": "subtitles.block.generic.break", "sounds": []},
    "block.dirt.break": {"subtitle": "subtitles.block.generic.break", "sounds": []},
    "entity.ghast.warn": {"subtitle": "subtitles.entity.ghast.warn"},
    "music.game": {"sounds": []},
}


def test_sound_event_index_maps_subtitles_to_events(ctx: OverlayContext, font: BitmapFont) -> None:
    idx = SoundEventIndex.from_sounds_json(SOUNDS)
    assert idx.for_stem("block.generic.break") == ("block.dirt.break", "block.stone.break")
    assert idx.for_stem("block.lava.pop") == ("block.lava.pop",)  # namespace stripped
    src = SubtitleSource(ctx, idx)
    assert src.key_for("Creeper fizzes") == "entity.creeper.primed"
    assert src.key_for("Something crumbles") is None  # one subtitle, several events: no guess
    assert src.candidates("Something crumbles") == ("block.dirt.break", "block.stone.break")
    px = scene(1280, 720, seed=2, kind="noise")
    render_subtitles(px, font, 2, [("Something crumbles", SubtitleDirection.RIGHT, 0.2), ("Creeper fizzes", SubtitleDirection.LEFT, 0.1)])
    subs = src.read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP).value
    assert [(x.text, x.key) for x in subs] == [("Something crumbles", None), ("Creeper fizzes", "entity.creeper.primed")]
    # the subtitle's own stem stays known when its sound event does not (1.16.1 "Explosion": a dragon fireball's burst,
    # TNT, a creeper)
    assert [x.stem for x in subs] == ["block.generic.break", "entity.creeper.primed"]


def test_pixel_subtitle_keys_match_safety_consumers(ctx: OverlayContext, font: BitmapFont) -> None:
    """The arbiter's creeper check and the alarm table's subtitle keys see the pixel reading."""
    import yaml
    from importlib.resources import files

    from rsg.arbiter.coded import CREEPER_PRIMED_SUBTITLE

    px = scene(1280, 720, seed=4, kind="bright")
    render_subtitles(px, font, 2, [("Creeper fizzes", SubtitleDirection.LEFT, 0.3)])
    rd = SubtitleSource(ctx, SoundEventIndex.from_sounds_json(SOUNDS)).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    view = make_view(subtitles=rd)
    assert view.subtitle_seen(CREEPER_PRIMED_SUBTITLE) is True
    alarms = yaml.safe_load(files("rsg.core").joinpath("data/alarms.yaml").read_text(encoding="utf-8"))
    sub_keys = [a["trigger"]["params"]["key"] for a in _walk_alarms(alarms) if a.get("trigger", {}).get("kind") == "subtitle"]
    assert "subtitles.entity.creeper.primed" in sub_keys
    for key in sub_keys:  # every alarm key names a subtitle the lexicon knows, in the emitted (stem) form
        assert ctx.lexicon.get(key) is not None, key
        assert ctx.lexicon.subtitle_key(ctx.lexicon.get(key)) == normalise_subtitle_key(key)
    seen = {normalise_subtitle_key(k) for k in sub_keys if view.subtitle_seen(normalise_subtitle_key(k))}
    assert seen == {"entity.creeper.primed"}


def test_alarm_table_form_matches_verbatim(ctx: OverlayContext, font: BitmapFont) -> None:
    """WorldView.subtitle_seen ignores a leading 'subtitles.' on either side (alarms.yaml form vs pixel stem)."""
    px = scene(1280, 720, seed=4, kind="bright")
    render_subtitles(px, font, 2, [("Creeper fizzes", SubtitleDirection.LEFT, 0.3)])
    rd = SubtitleSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.value[0].key == "entity.creeper.primed"  # pixels emit the stem
    view = make_view(subtitles=rd)
    assert view.subtitle_seen("subtitles.entity.creeper.primed") is True
    assert view.subtitle_seen("entity.creeper.primed") is True
    assert view.subtitle_seen("subtitles.entity.zombie.ambient") is False


def _walk_alarms(node):
    if isinstance(node, dict):
        if "trigger" in node:
            yield node
        for v in node.values():
            yield from _walk_alarms(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_alarms(v)


@pytest.mark.parametrize("kind", ["stone", "noise", "dark"])
def test_pie_legend_reads_over_the_world_when_the_background_quad_is_transparent(ctx: OverlayContext, font: BitmapFont, kind: str) -> None:
    """Live 2026-10-15: 1.16.1 draws the chart's background with alpha 0, so the legend sits on the world itself (daylight
    stone); the max-channel threshold read nothing. The shadow-keyed band finds each line's colour. (Near-white snow
    behind the white header is still unreadable.)"""
    from rsg.perception.overlay.synth import DEFAULT_LAYOUT

    clear = DEFAULT_LAYOUT.model_copy(update={"pie": DEFAULT_LAYOUT.pie.model_copy(update={"background_argb": 0x00000000})})
    entries = [("unspecified", 82.04, 6.1), ("minecraft:mob_spawner", 11.65, 0.9), ("minecraft:chest", 6.31, 0.5)]
    if kind == "stone":
        px = np.random.default_rng(4).integers(110, 201, size=(720, 1280, 3), dtype=np.uint8)
        render_pie(px, font, PATH, entries, layout=clear)
        frame = Frame(1, px, 0.0, gui_scale=2)
    else:
        frame = _pie_frame(font, entries, kind=kind, seed=4, layout=clear)
    rd = PieSource(ctx).read_frame(frame, STAMP)
    assert rd.status is ReadingStatus.OK, rd.detail
    assert [e.name for e in rd.value.entries] == [e[0] for e in entries]
    assert rd.value.entries[1].pct_of_parent == pytest.approx(11.65)
