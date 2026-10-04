"""HUD round trips: synthetic HUD renders -> HudSource readings (and UNKNOWN under occlusion)."""

from __future__ import annotations

import time
from typing import Callable

import numpy as np
import pytest

from rsg.core.items import SlotState
from rsg.core.observation import CHANNEL_PAYLOAD, Frame, HudState, ObsChannel, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.perception.hud.calibration import HudGuiCalibration
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import IconLibrary
from rsg.perception.hud.layout import HudLayout, OverlayThresholds
from rsg.perception.hud.reader import HudReader
from rsg.perception.hud.source import HudSource
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, render_f3_boxes, render_hud
from rsg.perception.overlay.synth import render_action_bar
from rsg.perception.text import BitmapFont
from rsg.perception.text.render import fill

FLAT_ITEMS = ["ender_pearl", "bread", "iron_pickaxe", "bucket", "flint_and_steel", "blaze_rod", "ender_eye", "oak_boat", "string", "gold_ingot", "arrow", "bow", "stone_axe"]
BLOCK_ITEMS = ["cobblestone", "obsidian", "oak_log", "crafting_table", "gold_block"]
STACKABLE = {"ender_pearl": 16, "bread": 64, "string": 64, "gold_ingot": 64, "arrow": 64, "ender_eye": 64, "blaze_rod": 64, "cobblestone": 64, "obsidian": 64, "oak_log": 64, "gold_block": 64, "crafting_table": 64}


def random_scene(seed: int) -> HudScene:
    rng = np.random.default_rng(seed)
    hotbar: list = []
    for _ in range(9):
        r = rng.random()
        if r < 0.3:
            hotbar.append(None)
        else:
            name = str(rng.choice(FLAT_ITEMS + BLOCK_ITEMS))
            hotbar.append((name, int(rng.integers(1, STACKABLE.get(name, 1) + 1))))
    health = int(rng.integers(1, 21))
    absorption = int(rng.choice([0, 0, 2, 4, 7]))
    return HudScene(
        hotbar=hotbar,
        selected=int(rng.integers(0, 9)),
        offhand=("shield", 1) if rng.random() < 0.5 else None,
        health=health,
        absorption=absorption,
        hunger=int(rng.integers(0, 21)),
        armor=int(rng.integers(0, 21)),
        xp_level=int(rng.integers(0, 120)),
        xp_progress=float(rng.random()),
        air_full=int(rng.integers(1, 10)) if rng.random() < 0.3 else None,  # 0 bubbles happens only underwater
        effects=[("fire_resistance", 1.0)] if rng.random() < 0.5 else [],
        attack_progress=None if rng.random() < 0.5 else float(rng.random()),
    )


def check_state(st: HudState, sc: HudScene, strict_attack: bool = True, kind: str = "gradient") -> None:
    assert st.health == float(sc.health)
    assert st.absorption == float(sc.absorption)
    assert st.hunger == sc.hunger
    if sc.armor == 0 and kind == "dark":
        # a hidden row is 0 only where the chat-line area is verified unobstructed; a dark scene cannot show it
        assert st.armor in (0, None)
    else:
        assert st.armor == sc.armor
    assert st.selected_slot == sc.selected
    assert st.xp_level == sc.xp_level
    assert st.saturation_estimate is None
    assert len(st.hotbar) == 9
    for got, want in zip(st.hotbar, sc.hotbar):
        if want is None:
            assert got.state is SlotState.EMPTY
        else:
            assert got.state is SlotState.STACK, (got, want)
            assert got.stack is not None and got.stack.item == f"minecraft:{want[0]}" and got.stack.count == want[1]
    if sc.offhand is None:
        assert st.offhand is not None and st.offhand.state is SlotState.EMPTY
    else:
        assert st.offhand is not None and st.offhand.stack is not None and st.offhand.stack.item == "minecraft:shield"
    if sc.air_full is not None:
        assert st.air == sc.air_full
    else:
        assert st.air is None  # hidden row: full air or drowning, undecidable without validated overlays
    assert st.effects is not None
    assert [e.effect for e in st.effects] == [f"minecraft:{n}" for n, _ in sc.effects]
    expected = 1.0 if sc.attack_progress is None else int(sc.attack_progress * 17) / 17
    if strict_attack:
        assert st.attack_cooldown == pytest.approx(expected)
    else:  # a mid-grey scene behind the crosshair carries no evidence: unknown is fine, wrong is not
        assert st.attack_cooldown is None or st.attack_cooldown == pytest.approx(expected)


@pytest.mark.parametrize("scale", [2, 3])
@pytest.mark.parametrize("seed", range(6))
def test_hud_round_trip(scale: int, seed: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    sc = random_scene(seed * 10 + scale)
    kind = "dark" if seed % 2 else "gradient"
    frame = make_frame(lambda px, s: render_hud(px, assets, library, sc, s), scale, kind=kind, seed=seed)
    st = HudReader(ctx).read(frame).to_state()
    check_state(st, sc, strict_attack=kind == "dark", kind=kind)


@pytest.mark.parametrize("kind", ["noise", "bright", "dark"])
def test_hud_over_different_scenes(kind: str, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    sc = HudScene(hotbar=[("ender_pearl", 12), None, ("cobblestone", 64), ("bread", 5), None, None, ("bucket", 1), None, ("obsidian", 10)], selected=2, health=13, hunger=17, armor=4)
    frame = make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2, kind=kind, seed=3)
    parse = HudReader(ctx).read(frame)
    st = parse.to_state()
    assert st.health == 13.0 and st.hunger == 17 and st.armor == 4 and st.selected_slot == 2
    assert [s.stack.count if s.stack else None for s in st.hotbar] == [12, None, 64, 5, None, None, 1, None, 10]


@pytest.mark.parametrize(
    "kw,health,absorption",
    [
        ({"heart_variant": "poison"}, 9, 0),
        ({"heart_variant": "wither"}, 15, 0),
        ({"blink_previous": 18}, 11, 0),
        ({"regen_index": 3}, 20, 0),
        ({"shake": {0: 1, 1: 0, 2: 1}}, 3, 0),
        ({}, 20, 7),
        ({}, 6, 4),
        ({}, 1, 0),
        ({}, 0, 0),
    ],
)
def test_heart_variants(kw: dict, health: int, absorption: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    sc = HudScene(health=health, absorption=absorption, **kw)
    frame = make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2)
    parse = HudReader(ctx).read(frame)
    assert parse.hearts is not None
    assert parse.hearts.health == health, parse.hearts
    assert parse.hearts.absorption == absorption
    if "heart_variant" in kw:
        assert parse.hearts.variant == kw["heart_variant"]
    if "blink_previous" in kw:
        assert parse.hearts.blinking


def test_food_variants(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    for hunger, effect, jitter in ((7, True, {}), (20, False, {0: -1, 3: 1, 9: 1}), (0, False, {}), (1, True, {2: -1})):
        sc = HudScene(hunger=hunger, hunger_effect=effect, food_jitter=jitter)
        parse = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2))
        assert parse.food is not None and parse.food.value == hunger
        assert parse.food.flags["hunger_effect"] is effect


@pytest.fixture(scope="module")
def ctx_validated(font: BitmapFont, assets: SyntheticHudAssets, lexicon, library: IconLibrary) -> HudGuiContext:  # noqa: ANN001
    """A context whose overlay thresholds were (notionally) validated by the practice mod."""
    hud = HudLayout(overlays=OverlayThresholds(validated=True))
    cal = HudGuiCalibration(hud=hud, is_default=False, validated_refs=("practice:overlays-1",))
    return HudGuiContext(font, assets, lexicon=lexicon, library=library, hud_gui=cal)


def _uniform(bgr: tuple[int, int, int], draw: Callable[[np.ndarray, int], None]) -> Callable[[np.ndarray, int], None]:
    def f(px: np.ndarray, s: int) -> None:
        px[...] = bgr
        draw(px, s)

    return f


def test_air_semantics(ctx: HudGuiContext, ctx_validated: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    p = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(air_full=4, air_popping=1), s), 2))
    assert p.to_state().air == 4 and p.air is not None and p.air.flags["popping"] == 1
    plain = lambda px, s: render_hud(px, assets, library, HudScene(), s)  # noqa: E731
    # hidden bar: full air out of water or 0 air while drowning; unvalidated overlays never decide
    for bgr in ((200, 90, 20), (60, 60, 20), (8, 6, 4), (255, 167, 120)):  # deep blue, swamp olive, near black, sky
        st = reader.read(make_frame(_uniform(bgr, plain), 2)).to_state()
        assert st.air is None and st.underwater is None, bgr
    # validated thresholds: deep water blue -> 0, a clearly dry gradient scene -> 10
    vr = HudReader(ctx_validated)
    st = vr.read(make_frame(_uniform((200, 90, 20), plain), 2)).to_state()
    assert st.underwater is True and st.air == 0
    def meadow(px: np.ndarray, s: int) -> None:  # textured greens and browns in daylight
        rng = np.random.default_rng(5)
        px[...] = np.stack([rng.integers(20, 70, px.shape[:2]), rng.integers(90, 200, px.shape[:2]), rng.integers(60, 150, px.shape[:2])], axis=-1).astype(np.uint8)
        plain(px, s)

    st = vr.read(make_frame(meadow, 2)).to_state()
    assert st.underwater is False and st.air == 10
    # drowning in murky water (olive swamp fog, near-black depths): never full air
    for bgr in ((60, 60, 20), (8, 6, 4)):
        st = vr.read(make_frame(_uniform(bgr, plain), 2)).to_state()
        assert st.air != 10, bgr


def test_sky_and_lava_lake_are_not_overlays(ctx_validated: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    vr = HudReader(ctx_validated)
    plain = lambda px, s: render_hud(px, assets, library, HudScene(), s)  # noqa: E731
    st = vr.read(make_frame(_uniform((255, 167, 120), plain), 2)).to_state()  # clear sky 0x78A7FF
    assert st.underwater is not True and st.air != 0

    def sky_above_ground(px: np.ndarray, s: int) -> None:
        px[: px.shape[0] // 2] = (255, 167, 120)
        px[px.shape[0] // 2 :] = (40, 90, 60)
        plain(px, s)

    st = vr.read(make_frame(sky_above_ground, 2)).to_state()
    assert st.underwater is not True and st.air != 0

    def lava_lake(px: np.ndarray, s: int) -> None:  # looking down at a lava lake: lower half orange
        px[: px.shape[0] // 2] = (40, 60, 70)
        px[px.shape[0] // 2 :] = (10, 70, 230)
        plain(px, s)

    st = vr.read(make_frame(lava_lake, 2)).to_state()
    assert st.in_lava_overlay is not True and st.on_fire is not True


def test_armor_zero_when_row_hidden(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    st = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(armor=0), s), 2)).to_state()
    assert st.armor == 0
    st = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(armor=13, absorption=4), s), 2)).to_state()
    assert st.armor == 13 and st.absorption == 4.0


@pytest.mark.parametrize("level", [1, 7, 30, 99, 250, 1234])
def test_xp_levels(level: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    sc = HudScene(xp_level=level, xp_progress=0.75)
    p = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 3))
    assert p.xp is not None and p.xp.level == level and p.xp.progress == pytest.approx(0.75, abs=0.02)
    p0 = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(xp_level=0), s), 3))
    assert p0.to_state().xp_level == 0
    none = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(xp_bar=False), s), 3))
    assert none.to_state().xp_level is None


def test_effects_plain_fading_and_under_f3(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    sc = HudScene(effects=[("fire_resistance", 1.0), ("regeneration", 1.0), ("poison", 1.0), ("absorption", 0.4)])
    p = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2))
    assert p.effects is not None and p.effects.read
    names = [e.effect for e in p.effects.effects]
    assert sorted(names) == sorted(["fire_resistance", "regeneration", "poison", "absorption"])
    fading = [e for e in p.effects.effects if e.effect == "absorption"][0]
    assert fading.alpha < 0.7
    assert [e.effect for e in p.effects.effects if e.harmful_row] == ["poison"]

    def with_f3(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, HudScene(effects=[("fire_resistance", 1.0), ("poison", 1.0)]), s)
        render_f3_boxes(px, s, [120, 90, 150, 60], font=font, seed=2)

    p = reader.read(make_frame(with_f3, 2))
    assert p.effects is not None and p.effects.read
    assert sorted(e.effect for e in p.effects.effects) == ["fire_resistance", "poison"]
    p = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), 2))
    assert p.to_state().effects == ()


def test_attack_indicator_and_debug_crosshair(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    for scale in (2, 3):
        for prog in (0.0, 0.12, 0.5, 0.94):
            st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(attack_progress=prog), s), scale, kind="dark")).to_state()
            assert st.attack_cooldown == pytest.approx(int(prog * 17) / 17)
        st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), scale, kind="dark")).to_state()
        assert st.attack_cooldown == 1.0
        st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), scale, kind="bright")).to_state()
        assert st.attack_cooldown == 1.0
        st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(debug_crosshair=True, attack_progress=0.3), s), scale, kind="dark")).to_state()
        assert st.attack_cooldown is None  # F3 replaces the crosshair: unobservable, not "charged"
    # a flat mid-grey view gives no evidence about the inverted crosshair
    def grey(px: np.ndarray, s: int) -> None:
        px[...] = 128
        render_hud(px, assets, library, HudScene(attack_progress=0.5), s)

    assert reader.read(make_frame(grey, 2)).to_state().attack_cooldown is None


def test_mounted(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(mount_health=13), s), 2)).to_state()
    assert st.mounted is True and st.hunger is None
    msg = lang["mount.onboard"].replace("%1$s", lang["key.keyboard.left.shift"])

    def boat(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, HudScene(), s)
        render_action_bar(px, font, s, msg)

    st = reader.read(make_frame(boat, 2, kind="dark")).to_state()
    assert st.mounted is True and st.hunger == 20
    st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), 2)).to_state()
    assert st.mounted is None  # a boat changes nothing on the HUD: unknown, never False


def test_screen_overlays(ctx: HudGuiContext, ctx_validated: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    def lava(px: np.ndarray, s: int) -> None:
        px[...] = (10, 70, 230)  # BGR orange
        render_hud(px, assets, library, HudScene(), s)

    def fire(px: np.ndarray, s: int) -> None:
        h, w = px.shape[:2]
        px[h // 2 :, : w // 3] = (40, 160, 250)
        px[h // 2 :, 2 * w // 3 :] = (40, 160, 250)
        render_hud(px, assets, library, HudScene(), s)

    # unvalidated heuristics publish nothing (fractions are still measured for calibration)
    p = HudReader(ctx).read(make_frame(lava, 2))
    st = p.to_state()
    assert st.in_lava_overlay is None and st.on_fire is None and st.underwater is None
    assert p.overlays is not None and p.overlays.lava_fraction > 0.9 and not p.overlays.validated
    reader = HudReader(ctx_validated)
    st = reader.read(make_frame(lava, 2)).to_state()
    assert st.in_lava_overlay is True and st.on_fire is True and st.underwater is False
    st = reader.read(make_frame(fire, 2, kind="dark")).to_state()
    assert st.on_fire is True
    st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), 2, kind="dark")).to_state()
    assert st.on_fire is False and st.in_lava_overlay is False and st.underwater is False


def test_occlusion_gives_unknown(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    sc = HudScene(hotbar=[("bread", 3)] * 9, health=11, hunger=9)

    def covered_hearts(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, sc, s)
        sw, sh = px.shape[1] // s, px.shape[0] // s
        fill(px, sw // 2 - 91 + 30, sh - 41, sw // 2 - 91 + 50, sh - 28, (30, 200, 30), 1.0, scale=s)

    st = reader.read(make_frame(covered_hearts, 2)).to_state()
    assert st.health is None and st.hunger == 9

    def covered_slot(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, sc, s)
        sw, sh = px.shape[1] // s, px.shape[0] // s
        x = sw // 2 - 91 + 3 + 4 * 20
        fill(px, x + 2, sh - 19, x + 14, sh - 8, (250, 20, 200), 1.0, scale=s)

    st = reader.read(make_frame(covered_slot, 2)).to_state()
    assert st.hotbar[4].state is SlotState.UNKNOWN
    assert st.hotbar[3].state is SlotState.STACK

    # no HUD at all (a screen darkens everything / F1): the source reports UNKNOWN
    src = HudSource(ctx)
    frame = make_frame(lambda px, s: None, 2, kind="noise")
    r = src.read_frame(frame, Stamp(tick=5))
    assert r.status is ReadingStatus.UNKNOWN and r.value is None


async def test_hud_source_contract(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    src = HudSource(ctx)
    assert src.channel is ObsChannel.HUD and src.provenance is Provenance.PIXEL_HUD and src.source_id == "perception.hud"
    r = await src.read(None, Stamp(tick=1))
    assert r.status is ReadingStatus.UNAVAILABLE
    frame = make_frame(lambda px, s: render_hud(px, assets, library, HudScene(health=7), s), 2)
    r = await src.read(frame, Stamp(tick=2, frame_id=1))
    assert r.known and isinstance(r.value, CHANNEL_PAYLOAD[ObsChannel.HUD])
    assert r.provenance is Provenance.PIXEL_HUD and r.value.health == 7.0
    assert src.last_parse is not None and src.last_parse.visible


def test_calibrated_origin_offset(font: BitmapFont, assets: SyntheticHudAssets, library: IconLibrary, lexicon) -> None:  # noqa: ANN001
    from rsg.perception.calibration import CalibrationRecord, GlyphCalibration

    rec = CalibrationRecord.default().evolve(glyph=GlyphCalibration(gui_scale=2, origin_x_px=7, origin_y_px=31, content_size_px=(1280, 720)))
    ctx = HudGuiContext(font, assets, lexicon=lexicon, calibration=rec, library=library)
    game = np.zeros((720, 1280, 3), np.uint8)
    game[...] = (60, 90, 120)
    render_hud(game, assets, library, HudScene(hotbar=[("bread", 4)] + [None] * 8, health=12), 2)
    framepx = np.zeros((720 + 40, 1280 + 20, 3), np.uint8)
    framepx[31 : 31 + 720, 7 : 7 + 1280] = game
    st = HudReader(ctx).read(Frame(frame_id=1, pixels=framepx, wall=0.0)).to_state()
    assert st.health == 12.0 and st.hotbar[0].stack is not None and st.hotbar[0].stack.count == 4


def test_hud_throughput(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    sc = random_scene(77)
    frame = make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2)
    reader = HudReader(ctx)
    reader.read(frame)
    t = time.perf_counter()
    n = 10
    for _ in range(n):
        reader.read(frame)
    per = (time.perf_counter() - t) / n
    assert per < 0.06, f"{per * 1000:.1f} ms per HUD read (target 10-15 ms)"


@pytest.mark.parametrize("scale", [2, 3])
def test_hud_with_the_debug_screen_open(scale: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, make_frame: Callable[..., Frame]) -> None:
    from rsg.core.units import Vec3
    from rsg.perception.overlay.synth import F3Scene, render_f3

    f3 = F3Scene(Vec3(10.5, 70.0, -33.25), yaw=12.0, pitch=-5.0)
    sc = HudScene(hotbar=[("ender_pearl", 14), None, ("bread", 20)] + [None] * 6, health=16, hunger=18, effects=[("fire_resistance", 1.0)], debug_crosshair=True)

    def draw(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, sc, s)
        render_f3(px, font, s, f3.left_lines(), f3.right_lines())

    st = HudReader(ctx).read(make_frame(draw, scale, kind="dark")).to_state()
    assert st.health == 16.0 and st.hunger == 18
    assert st.hotbar[0].stack is not None and st.hotbar[0].stack.count == 14
    assert st.attack_cooldown is None  # the debug axes replace the indicator
    assert st.effects is None or [e.effect for e in st.effects] == ["minecraft:fire_resistance"]
