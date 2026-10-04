"""F3 reader + parser: synthetic round trips, occlusion, cross-checks, bastion signal."""

import asyncio

import numpy as np
import pytest

from rsg.core.body import ObservationSource
from rsg.core.knowledge import FactBase
from rsg.core.observation import F3Readout, Frame, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Cardinal, Dimension, Facing, Vec3
from rsg.perception.calibration import BastionCalibration, CalibrationRecord, F3Layout
from rsg.perception.overlay import OverlayContext, TextLine, bastion_check, lines_from_strings, parse_f3
from rsg.perception.overlay.f3 import F3Reader, F3Source, box_ceiling
from rsg.perception.overlay.synth import F3Scene, add_noise, render_f3, scene
from rsg.perception.text import BitmapFont, LangLexicon

STAMP = Stamp(tick=100, wall=5.0, frame_id=1)
XYZ_BAND = 10  # line index of "XYZ:" in F3Scene.left_lines()
FACING_BAND = 13


def _frame(font: BitmapFont, sc: F3Scene, scale: int, *, kind: str = "noise", seed: int = 0, noise: float = 0.0) -> Frame:
    px = scene(1280, 720, seed=seed, kind=kind)
    render_f3(px, font, scale, sc.left_lines(), sc.right_lines())
    if noise:
        px = add_noise(px, noise, seed=seed + 1)
    return Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale)


def _random_scene(rng: np.random.Generator, extent: float = 30000.0) -> F3Scene:
    x = float(rng.uniform(-extent, extent))
    z = float(rng.uniform(-extent, extent))
    y = float(rng.uniform(1, 250))
    dim = [Dimension.OVERWORLD, Dimension.NETHER, Dimension.END][int(rng.integers(0, 3))]
    tb = Vec3(x, y, z).block().offset(int(rng.integers(-4, 5)), -1, int(rng.integers(-4, 5)))
    return F3Scene(
        position=Vec3(x, y, z),
        yaw=float(rng.uniform(-180, 180)),
        pitch=float(rng.uniform(-90, 90)),
        dimension=dim,
        entities_rendered=int(rng.integers(0, 40)),
        entities_loaded=int(rng.integers(40, 300)),
        spawn_chunks=int(rng.integers(100, 500)),
        mob_counts=tuple(int(v) for v in rng.integers(0, 80, size=6)),  # type: ignore[arg-type]
        render_distance=int(rng.integers(2, 33)),
        light=(int(rng.integers(0, 16)), int(rng.integers(0, 16)), int(rng.integers(0, 16))),
        biome="minecraft:nether_wastes" if dim is Dimension.NETHER else "minecraft:plains",
        local_difficulty=(float(rng.uniform(0, 2)), 0.0),
        day=int(rng.integers(0, 5)),
        fps=int(rng.integers(20, 300)),
        targeted_block=(tb, "minecraft:netherrack" if dim is Dimension.NETHER else "minecraft:stone"),
    )


def _check_roundtrip(r: F3Readout, sc: F3Scene) -> None:
    p = sc.position
    assert r.xyz == Vec3(float(f"{p.x:.3f}"), float(f"{p.y:.5f}"), float(f"{p.z:.3f}"))
    assert r.block == p.block()
    b = p.block()
    assert r.chunk_relative == (b.x & 15, b.y & 15, b.z & 15)
    assert r.chunk == (b.x >> 4, b.y >> 4, b.z >> 4)
    assert r.facing is not None and abs(Facing(sc.yaw, 0).yaw - r.facing.yaw) <= 0.05 + 1e-9 or abs(abs(r.facing.yaw) - 180) < 0.06
    assert abs(r.facing.pitch - sc.pitch) <= 0.05 + 1e-9
    assert r.dimension is sc.dimension
    assert (r.entities_rendered, r.entities_loaded) == (sc.entities_rendered, sc.entities_loaded)
    m, c, a, w1, w2, misc = sc.mob_counts
    assert r.mob_counts is not None and r.mob_counts["monster"] == m and r.mob_counts["creature"] == c
    assert r.mob_counts["water"] == w1 + w2 and r.mob_counts["ambient"] == a
    assert r.spawn_chunks == sc.spawn_chunks and r.render_distance == sc.render_distance
    assert (r.light_client, r.light_sky, r.light_block) == sc.light
    assert r.biome == sc.biome and r.day == sc.day and r.fps == sc.fps
    assert r.local_difficulty == pytest.approx(round(sc.local_difficulty[0], 2))
    assert sc.targeted_block is not None
    assert r.targeted_block == sc.targeted_block[0] and r.targeted_block_id == sc.targeted_block[1]
    assert r.bastion_signal() == sc.entities_loaded - (m + c)


@pytest.mark.parametrize("scale", [2, 3])
@pytest.mark.parametrize("kind", ["noise", "bright", "gradient", "dark"])
def test_synthetic_f3_roundtrip(ctx: OverlayContext, font: BitmapFont, scale: int, kind: str) -> None:
    src = F3Source(ctx)
    rng = np.random.default_rng(scale * 100 + ["noise", "bright", "gradient", "dark"].index(kind))
    for i in range(6):
        # at GUI scale 3 on 720p, long coordinates make the XYZ line run into the right column
        # (the real client overlaps them too; see test_overlapping_columns_are_unknown)
        sc = _random_scene(rng, 30000.0 if scale == 2 else 3000.0)
        rd = src.read_frame(_frame(font, sc, scale, kind=kind, seed=i), STAMP)
        assert rd.status is ReadingStatus.OK, rd.detail
        assert rd.confidence == 1.0 and rd.provenance is Provenance.PIXEL_OVERLAY and rd.source == "perception.overlay.f3"
        assert rd.stamp == STAMP
        _check_roundtrip(rd.value, sc)


def test_roundtrip_with_capture_noise(ctx: OverlayContext, font: BitmapFont) -> None:
    src = F3Source(ctx)
    sc = F3Scene(Vec3(-0.25, 70.0, -1e-4), yaw=179.96, pitch=-90.0, targeted_block=(BlockPos(-1, 69, -1), "minecraft:stone"))
    rd = src.read_frame(_frame(font, sc, 3, kind="noise", noise=10.0), STAMP)
    assert rd.status is ReadingStatus.OK
    r = rd.value
    assert r.block == BlockPos(-1, 70, -1) and r.xyz is not None and r.xyz.z == 0.0  # printed "-0.000"
    assert r.facing is not None and r.facing.yaw == 180.0 and r.facing_cardinal is Cardinal.NORTH


def test_negative_numbers_everywhere(ctx: OverlayContext, font: BitmapFont) -> None:
    sc = F3Scene(Vec3(-29999.999, -12.5, -0.5), yaw=-0.04, pitch=-45.0, targeted_block=(BlockPos(-30000, -13, -1), "minecraft:stone"))
    r = F3Source(ctx).read_frame(_frame(font, sc, 2), STAMP).value
    assert r.block == BlockPos(-30000, -13, -1) and r.chunk == (-1875, -1, -1) and r.chunk_relative == (0, 3, 15)
    assert r.facing.yaw == -0.0 and r.facing_cardinal is Cardinal.SOUTH


def test_partial_occlusion_gives_unknown_fields(ctx: OverlayContext, font: BitmapFont) -> None:
    src = F3Source(ctx)
    sc = F3Scene(Vec3(123.456, 64.0, -789.123), yaw=33.3, pitch=10.0, entities_loaded=150)
    for scale in (2, 3):
        base = _frame(font, sc, scale, kind="dark")
        y = (2 + 9 * XYZ_BAND) * scale
        for colour in (0, 255):  # occluder darker or brighter than the text
            px = base.pixels.copy()
            px[y : y + 8 * scale, 100 * scale : 130 * scale] = colour  # cuts through the X / Y numbers
            rd = src.read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP)
            assert rd.known
            assert rd.value.xyz is None  # never a wrong number
            assert rd.value.block == BlockPos(123, 64, -790)  # block + chunk still agree with each other
            yf = (2 + 9 * FACING_BAND) * scale
            px[yf : yf + 8 * scale, 150 * scale : 200 * scale] = colour
            r2 = src.read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP).value
            assert r2.facing is None and r2.facing_cardinal is None


def test_truncated_trailing_digit_is_refused(ctx: OverlayContext, font: BitmapFont) -> None:
    sc = F3Scene(Vec3(10.25, 64.0, 98765.437))
    px = _frame(font, sc, 2, kind="dark").pixels
    xyz_text = sc.left_lines()[XYZ_BAND]
    end = 2 + font.text_width(xyz_text)
    last = font.advance("7")
    y = (2 + 9 * XYZ_BAND) * 2
    px[y : y + 16, (end - last) * 2 : (end + 1) * 2] = 0  # erase the last decimal of Z ("98765.43")
    r = F3Source(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP).value
    assert r.xyz is None and r.block == BlockPos(10, 64, 98765)


def test_overlapping_columns_are_unknown(ctx: OverlayContext, font: BitmapFont) -> None:
    sc = F3Scene(Vec3(17095.57, 163.57739, -10676.404), targeted_block=(BlockPos(17091, 162, -10680), "minecraft:stone"))
    assert font.text_width(sc.left_lines()[XYZ_BAND]) + font.text_width(sc.right_lines()[XYZ_BAND]) + 4 > 427
    r = F3Source(ctx).read_frame(_frame(font, sc, 3), STAMP).value
    assert r.xyz is None and r.targeted_block is None  # unreadable, never mixed up
    assert r.block == BlockPos(17095, 163, -10677)


def test_occluding_everything_gives_unknown(ctx: OverlayContext, font: BitmapFont) -> None:
    px = _frame(font, F3Scene(Vec3(1, 2, 3)), 2).pixels
    px[:400, :] = 0
    rd = F3Source(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and rd.value is None


def test_no_f3_and_no_frame(ctx: OverlayContext) -> None:
    src = F3Source(ctx)
    blank = Frame(1, scene(1280, 720, seed=1), 0.0, gui_scale=2)
    assert src.read_frame(blank, STAMP).status is ReadingStatus.UNKNOWN
    rd = asyncio.run(src.read(None, STAMP))
    assert rd.status is ReadingStatus.UNAVAILABLE
    assert isinstance(src, ObservationSource)


def test_gui_scale_from_calibration_and_auto(font: BitmapFont, lexicon: LangLexicon, facts: FactBase) -> None:
    sc = F3Scene(Vec3(5.5, 70, 5.5))
    fr = _frame(font, sc, 3)
    auto = Frame(1, fr.pixels, 0.0)  # no gui_scale: the auto rule picks 3 at 1280x720
    ctx = OverlayContext(font, CalibrationRecord.default(), lexicon=lexicon, facts=facts)
    assert F3Source(ctx).read_frame(auto, STAMP).value.block == BlockPos(5, 70, 5)
    fr2 = _frame(font, sc, 2)
    cal = CalibrationRecord.default().evolve(glyph=CalibrationRecord.default().glyph.model_copy(update={"gui_scale": 2}))
    ctx2 = OverlayContext(font, cal, lexicon=lexicon)
    assert F3Source(ctx2).read_frame(Frame(1, fr2.pixels, 0.0), STAMP).value.block == BlockPos(5, 70, 5)


def test_origin_offset_from_calibration(font: BitmapFont, lexicon: LangLexicon) -> None:
    px = scene(1300, 760, seed=2, kind="dark")
    sc = F3Scene(Vec3(-7.75, 80, 3.25))
    render_f3(px, font, 2, sc.left_lines(), sc.right_lines(), origin_px=(9, 31))
    cal = CalibrationRecord.default()
    cal = cal.evolve(glyph=cal.glyph.model_copy(update={"origin_x_px": 9, "origin_y_px": 31, "gui_scale": 2}))
    r = F3Source(OverlayContext(font, cal, lexicon=lexicon)).read_frame(Frame(1, px, 0.0), STAMP).value
    assert r.block == BlockPos(-8, 80, 3)


# -- parser unit tests ---------------------------------------------------------------------------------------


def _lines(**over: str) -> list[str]:
    base = {
        "xyz": "XYZ: 4.500 / 64.00000 / -0.000",
        "block": "Block: 4 64 -1",
        "chunk": "Chunk: 4 0 15 in 0 4 -1",
        "facing": "Facing: west (Towards negative X) (90.0 / 0.0)",
    }
    base.update(over)
    return ["Minecraft 1.16.1 (1.16.1/vanilla)", base["xyz"], base["block"], base["chunk"], base["facing"]]


def test_rounding_edges_pass_cross_check() -> None:
    p = parse_f3(lines_from_strings(_lines(xyz="XYZ: 5.000 / 64.00000 / -0.000")))
    assert p.readout.block == BlockPos(4, 64, -1) and p.readout.xyz == Vec3(5.0, 64.0, -0.0)
    assert p.position_corroborated and p.confidence == 1.0


def test_xyz_block_disagreement_drops_the_odd_one_out() -> None:
    p = parse_f3(lines_from_strings(_lines(xyz="XYZ: 7.000 / 64.00000 / -0.500")))
    assert p.readout.xyz is None and p.readout.block == BlockPos(4, 64, -1) and p.readout.chunk == (0, 4, -1)
    p2 = parse_f3(lines_from_strings(_lines(xyz="XYZ: 7.000 / 64.00000 / -0.500", chunk="Chunk: 1 0 15 in 0 4 -1")))
    assert p2.readout.xyz is None and p2.readout.block is None and p2.readout.chunk is None
    p3 = parse_f3(lines_from_strings(_lines(xyz="XYZ: 4.500 / 64.00000 / -0.500", chunk="Chunk: 4 0 15 in 9 4 -1")))
    assert p3.readout.xyz is not None and p3.readout.block is not None and p3.readout.chunk is None


def test_decimals_and_formats_are_enforced() -> None:
    p = parse_f3(lines_from_strings(_lines(xyz="XYZ: 4.5 / 64.00000 / -0.500")))
    assert p.readout.xyz is None
    p2 = parse_f3(lines_from_strings(_lines(facing="Facing: west (Towards negative X) (90.05 / 0.0)")))
    assert p2.readout.facing is None


def test_facing_consistency_checks() -> None:
    assert parse_f3(lines_from_strings(_lines(facing="Facing: east (Towards negative X) (90.0 / 0.0)"))).readout.facing is None
    assert parse_f3(lines_from_strings(_lines(facing="Facing: south (Towards positive Z) (90.0 / 0.0)"))).readout.facing is None
    edge = parse_f3(lines_from_strings(_lines(facing="Facing: south (Towards positive Z) (45.0 / 0.0)"))).readout
    assert edge.facing == Facing(45.0, 0.0) and edge.facing_cardinal is Cardinal.SOUTH  # rounding at the boundary
    assert parse_f3(lines_from_strings(_lines(facing="Facing: west (Towards negative X) (90.0 / 95.0)"))).readout.facing is None


def test_inexact_lines_never_become_numbers() -> None:
    ls: list[TextLine | None] = [TextLine(t) for t in _lines()]
    ls[2] = TextLine("Block: 4 64 -1", confidence=0.9, exact=False)
    p = parse_f3(ls)
    assert p.readout.block is None and p.readout.xyz is not None
    ls[1] = TextLine(ls[1].text, 0.5, True)  # ambiguous exact read
    assert parse_f3(ls).readout.xyz is None


def test_version_mismatch_is_refused() -> None:
    p = parse_f3(lines_from_strings(["Minecraft 1.16.5 (1.16.5/vanilla)", "XYZ: 1.000 / 2.00000 / 3.000"]))
    assert p.refused and p.readout.xyz is None


def test_plausibility_limits() -> None:
    p = parse_f3(lines_from_strings(["XYZ: 99999999.000 / 64.00000 / 0.000", "Block: 99999999 64 0", "Client Light: 15 (99 sky, 0 block)", "C: 1/2 (s) D: 200, pC: 0"]))
    r = p.readout
    assert r.xyz is None and r.block is None and r.light_client is None and r.render_distance is None


def test_spawn_count_line_variants() -> None:
    six = parse_f3(lines_from_strings(["SC: 10, M: 1, C: 2, A: 3, W: 4, W: 5, M: 6"])).readout.mob_counts
    assert six == {"monster": 1, "creature": 2, "ambient": 3, "water_creature": 4, "water_ambient": 5, "misc": 6, "water": 9}
    five = parse_f3(lines_from_strings(["SC: 10, M: 1, C: 2, A: 3, W: 4, M: 6"])).readout.mob_counts
    assert five == {"monster": 1, "creature": 2, "ambient": 3, "water_creature": 4, "misc": 6, "water": 4}
    assert parse_f3(lines_from_strings(["SC: 10, M: 1, C: 2, A: 3, W: 4, W: 5"])).readout.mob_counts is None
    unverified = parse_f3([TextLine("SC: 10, M: 1, C: 2, A: 3, W: 4, W: 5, M: 6", end_verified=False)]).readout.mob_counts
    assert unverified is not None and "misc" not in unverified and unverified["monster"] == 1


def test_entity_line_requires_its_continuation() -> None:
    assert parse_f3(lines_from_strings(["E: 12/7"])).readout.entities_loaded is None
    r = parse_f3(lines_from_strings(["E: 12/76, B: 0"])).readout
    assert (r.entities_rendered, r.entities_loaded) == (12, 76)
    assert parse_f3(lines_from_strings(["E: 80/76, B: 0"])).readout.entities_loaded is None


def test_ids_validated_against_language_table(lexicon: LangLexicon) -> None:
    right = ["", "Targeted Block: 1, 2, 3", "minecraft:ston", "", "Targeted Fluid: 1, 1, 3", "minecraft:lava"]
    p = parse_f3(lines_from_strings(["Biome: minecraft:plain"]), lines_from_strings(right), lexicon=lexicon)
    r = p.readout
    assert r.biome is None and r.targeted_block == BlockPos(1, 2, 3) and r.targeted_block_id is None
    assert r.targeted_fluid == BlockPos(1, 1, 3) and r.targeted_fluid_id == "minecraft:lava"
    ok = parse_f3(lines_from_strings(["Biome: minecraft:plains"]), lines_from_strings(["Targeted Block: 1, 2, 3", "minecraft:stone"]), lexicon=lexicon).readout
    assert ok.biome == "minecraft:plains" and ok.targeted_block_id == "minecraft:stone"
    modded = parse_f3(lines_from_strings(["Biome: othermod:plains", "othermod:dim FC: 0"])).readout
    assert modded.biome is None and modded.dimension is None


def test_box_ceiling_below_ink_threshold() -> None:
    lay = F3Layout()
    assert box_ceiling(lay) < lay.ink_threshold
    with pytest.raises(ValueError):
        F3Reader(None, lay.model_copy(update={"ink_threshold": 100}))  # type: ignore[arg-type]


# -- bastion signal (V09) ---------------------------------------------------------------------------------------


def test_bastion_signal_and_check(ctx: OverlayContext, font: BitmapFont, facts: FactBase) -> None:
    sc = F3Scene(Vec3(50.5, 70, 50.5), dimension=Dimension.NETHER, entities_loaded=150, mob_counts=(80, 30, 0, 0, 0, 0))
    r = F3Source(ctx).read_frame(_frame(font, sc, 2), STAMP).value
    assert r.bastion_signal() == 40
    chk = bastion_check(r, ctx.calibration, facts)
    th = int(facts.num("bastion.entity_counter_threshold"))
    assert chk.threshold == th and chk.threshold_source == "fact" and chk.used_conservative
    assert chk.above_threshold is (40 >= th) and chk.partial is None
    cal = ctx.calibration.evolve(bastion=BastionCalibration(entity_counter_threshold=45, partial_floor=10, validation_ref="V09"))
    chk2 = bastion_check(r, cal, facts)
    assert chk2.threshold == 45 and chk2.threshold_source == "calibration" and chk2.above_threshold is False and chk2.partial is True
    unknown = bastion_check(F3Readout(), cal, facts)
    assert unknown.signal is None and unknown.above_threshold is None
    assert bastion_check(r, CalibrationRecord.default(), None).threshold is None
    assert chk2.validated and not chk.validated and chk2.retest_advised


def test_bastion_unvalidated_calibration_never_lowers_the_fact(facts: FactBase) -> None:
    r = F3Readout(entities_loaded=150, mob_counts={"monster": 110, "creature": 20})  # signal 20
    fact_th = int(facts.num("bastion.entity_counter_threshold"))
    low = CalibrationRecord.default().evolve(bastion=BastionCalibration(entity_counter_threshold=fact_th - 10))  # hand-written, no V09
    chk = bastion_check(r, low, facts)
    assert chk.threshold == fact_th and chk.threshold_source == "fact" and not chk.validated
    high = CalibrationRecord.default().evolve(bastion=BastionCalibration(entity_counter_threshold=fact_th + 10))
    chk2 = bastion_check(r, high, facts)
    assert chk2.threshold == fact_th + 10 and chk2.threshold_source == "calibration_unvalidated" and not chk2.validated
    assert bastion_check(r, low, None).threshold is None  # unvalidated and nothing to compare with: not used
    assert bastion_check(r, low, facts).partial is None  # no floor until the core fact or a calibration provides one


# -- truncation and the Block / Chunk vote ----------------------------------------------------------------------


def test_block_chunk_disagreement_without_xyz_drops_both() -> None:
    p = parse_f3(lines_from_strings(["Block: 10 64 12", "Chunk: 10 0 3 in 0 4 12"]))
    assert p.readout.block is None and p.readout.chunk is None and not p.position_corroborated
    assert any("both dropped" in x for x in p.problems)


def test_unverified_block_needs_a_verified_partner() -> None:
    trunc = TextLine("Block: 123 64 -79", end_verified=False)  # true z -791, last glyph lost
    assert parse_f3([trunc]).readout.block is None
    # the chunk line of the true position disagrees: both go
    assert parse_f3([trunc, TextLine("Chunk: 11 0 9 in 7 4 -50")]).readout.block is None
    # an unverified block that XYZ corroborates is fine
    ok = parse_f3([TextLine("XYZ: 123.500 / 64.00000 / -78.500"), TextLine("Block: 123 64 -79", end_verified=False)]).readout
    assert ok.block == BlockPos(123, 64, -79)
    # ... or a verified chunk line
    ok2 = parse_f3([TextLine("Block: 123 64 -79", end_verified=False), TextLine("Chunk: 11 0 1 in 7 4 -5")]).readout
    assert ok2.block == BlockPos(123, 64, -79) and ok2.chunk == (7, 4, -5)
    # two unverified lines cannot vouch for each other
    both = parse_f3([TextLine("Block: 123 64 -79", end_verified=False), TextLine("Chunk: 11 0 1 in 7 4 -5", end_verified=False)]).readout
    assert both.block is None and both.chunk is None


def test_unverified_biome_needs_an_unextendable_id(lexicon: LangLexicon) -> None:
    lex = LangLexicon({**dict.fromkeys(("biome.minecraft.desert", "biome.minecraft.desert_hills", "biome.minecraft.plains"), "x")})
    assert parse_f3([TextLine("Biome: minecraft:desert", end_verified=False)], lexicon=lex).readout.biome is None
    assert parse_f3([TextLine("Biome: minecraft:desert")], lexicon=lex).readout.biome == "minecraft:desert"
    assert parse_f3([TextLine("Biome: minecraft:plains", end_verified=False)], lexicon=lex).readout.biome == "minecraft:plains"
    assert parse_f3([TextLine("Biome: minecraft:plains", end_verified=False)]).readout.biome is None  # no table: no proof


@pytest.mark.parametrize("scale", [2, 3])
def test_truncated_block_line_is_refused_through_pixels(ctx: OverlayContext, font: BitmapFont, scale: int) -> None:
    """The last glyph of Block (and the tails of XYZ / Chunk) erased: never a shortened number."""
    sc = F3Scene(Vec3(123.25, 64.0, -790.5))
    lines = sc.left_lines()
    assert lines[XYZ_BAND + 1].endswith("-791")
    for colour in (0, 40):
        px = _frame(font, sc, scale, kind="dark").pixels
        for band in (XYZ_BAND, XYZ_BAND + 1, XYZ_BAND + 2):
            text = lines[band]
            end = 2 + font.text_width(text)
            last = font.advance(text[-1])
            y = (2 + 9 * band) * scale
            px[y - scale : y + 8 * scale, (end - last) * scale : (end + 1) * scale] = colour
        lines_read = F3Reader(ctx.reader, ctx.layout.f3).read(px, scale)
        assert lines_read.left[XYZ_BAND + 1].text == "Block: 123 64 -79"  # the shortened read exists ...
        assert lines_read.left_end_verified[XYZ_BAND + 1] is False  # ... but its end is not proven
        r = F3Source(ctx).read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP).value
        assert r.block is None and r.xyz is None and r.chunk is None, (colour, r.block)


def test_font_fingerprint_mismatch_is_refused(font: BitmapFont, lexicon: LangLexicon) -> None:
    from rsg.perception.calibration import CalibrationMismatch, GlyphCalibration

    good = CalibrationRecord.default().evolve(glyph=GlyphCalibration(font_fingerprint=font.fingerprint))
    assert OverlayContext(font, good, lexicon=lexicon).calibration is good
    stale = CalibrationRecord.default().evolve(glyph=GlyphCalibration(font_fingerprint="0" * 16))
    with pytest.raises(CalibrationMismatch):
        OverlayContext(font, stale, lexicon=lexicon)
