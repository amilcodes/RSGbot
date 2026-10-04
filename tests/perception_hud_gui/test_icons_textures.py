"""Textures, item models, icon templates and the icon matcher."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from rsg.core.errors import NotConfigured
from rsg.core.items import IRREPLACEABLE_ITEMS, KIT_CRITICAL_ITEMS
from rsg.core.knowledge import FactBase
from rsg.perception.hud.icons import (
    BlockProjection,
    IconKind,
    IconLibrary,
    IconMatcher,
    ItemSpec,
    build_template,
    default_vocabulary,
    render_block_icon,
    resolve_item_model,
    vocabulary_from_facts,
)
from rsg.perception.hud.sprites import Interval, SpriteSheets
from rsg.perception.hud.layout import HudLayout
from rsg.perception.hud.synth import SyntheticHudAssets, write_synthetic_jar
from rsg.perception.hud.textures import AssetTextureSource, JarTextureSource, require_jar_textures

PROJECT = Path(__file__).resolve().parents[2]


def test_jar_texture_source_requires_a_jar(tmp_path: Path) -> None:
    with pytest.raises(NotConfigured) as e:
        require_jar_textures(None)
    assert e.value.config_key == "paths.client_jar_path"
    with pytest.raises(NotConfigured):
        JarTextureSource(tmp_path / "missing.jar")


def test_jar_texture_source_reads_textures_and_models(tmp_path: Path, assets: SyntheticHudAssets) -> None:
    jar = write_synthetic_jar(tmp_path / "1.16.1.jar", assets, ["minecraft:ender_pearl", "minecraft:obsidian", "minecraft:shield"])
    src = JarTextureSource(jar)
    icons = src.texture("gui/icons")
    assert icons is not None and icons.shape == (256, 256, 4)
    assert np.array_equal(icons, assets.texture("gui/icons"))
    assert src.texture("mob_effect/fire_resistance") is not None
    assert src.texture("gui/does_not_exist") is None
    assert src.model("item/ender_pearl") == assets.model("item/ender_pearl")
    assert src.model("minecraft:item/obsidian") is not None
    assert src.assets.lang() == assets.lang()
    assert "jar:" in src.describe()


def test_asset_texture_source_adapter() -> None:
    from rsg.core.assets import SyntheticAssetSource

    core = SyntheticAssetSource(seed=3)
    a = AssetTextureSource(core)
    assert a.texture("item/ender_pearl") is not None
    assert a.texture("gui/icons") is None  # the core synthetic source has no GUI sheets
    assert a.model("item/ender_pearl") is None
    lib = IconLibrary.from_textures(a, [ItemSpec(item="minecraft:ender_pearl")])
    assert len(lib) == 1 and lib.templates()[0].kind is IconKind.FLAT


def test_resolve_item_model_kinds(assets: SyntheticHudAssets) -> None:
    flat = resolve_item_model(assets, "minecraft:ender_pearl")
    assert flat.kind == "flat" and flat.layers == ["item/ender_pearl"]
    block = resolve_item_model(assets, "minecraft:obsidian")
    assert block.kind == "block" and set(block.faces) >= {"up", "north", "east"}
    log = resolve_item_model(assets, "minecraft:oak_log")
    assert log.faces["up"] == "block/oak_log_top" and log.faces["north"] == "block/oak_log"
    assert resolve_item_model(assets, "minecraft:shield").kind == "special"
    assert resolve_item_model(assets, "minecraft:white_bed").kind == "special"
    assert resolve_item_model(assets, "minecraft:not_an_item_at_all").kind in ("missing", "flat")


def test_flat_and_tinted_templates(assets: SyntheticHudAssets) -> None:
    pearl = build_template(assets, ItemSpec(item="minecraft:ender_pearl"))
    assert pearl is not None and pearl.kind is IconKind.FLAT
    tex = assets.texture("item/ender_pearl")
    assert tex is not None
    opaque = tex[..., 3] == 255
    assert np.array_equal(pearl.rgba[..., 3] == 255, opaque)
    assert np.array_equal(pearl.rgba[opaque][:, :3].astype(np.uint8), tex[opaque][:, :3])
    fire = build_template(assets, ItemSpec(item="minecraft:potion", variant="fire_resistance"))
    water = build_template(assets, ItemSpec(item="minecraft:potion", variant="water"))
    assert fire is not None and water is not None
    assert not np.allclose(fire.rgba, water.rgba)  # the liquid tint differs
    assert build_template(assets, ItemSpec(item="minecraft:potion", variant="no_such_effect")) is None
    assert build_template(assets, ItemSpec(item="minecraft:shield")) is None  # special: capture only


def test_block_icon_projection_is_deterministic_and_shaded(assets: SyntheticHudAssets) -> None:
    faces = {k: assets.texture("block/obsidian") for k in ("up", "north", "east", "south", "west", "down")}
    a = render_block_icon(faces, BlockProjection())  # type: ignore[arg-type]
    b = render_block_icon(faces, BlockProjection())  # type: ignore[arg-type]
    assert np.array_equal(a, b)
    coverage = (a[..., 3] > 127).mean()
    assert 0.4 < coverage < 0.95  # a cube silhouette, not a full square
    darker = render_block_icon(faces, BlockProjection(shade_left=0.4, shade_right=0.3))  # type: ignore[arg-type]
    assert darker[..., :3].sum() < a[..., :3].sum()
    t = build_template(assets, ItemSpec(item="minecraft:crafting_table"))
    assert t is not None and t.kind is IconKind.BLOCK and t.approximate


def test_vocabulary_covers_policy_items_and_facts() -> None:
    vocab = {(s.item, s.variant) for s in default_vocabulary()}
    for item in KIT_CRITICAL_ITEMS:
        assert (item, None) in vocab
    for item, variant in IRREPLACEABLE_ITEMS:
        if variant is None:
            assert (item, None) in vocab
        else:
            assert (item, variant.removeprefix("long_")) in vocab
    facts = FactBase.load_core(extra_paths=[PROJECT / "data" / "facts" / "foods.yaml", PROJECT / "data" / "facts" / "tags.yaml"])
    more = {(s.item, s.variant) for s in vocabulary_from_facts(facts)}
    assert ("minecraft:cooked_beef", None) in more
    assert ("minecraft:red_bed", None) in more
    assert vocab <= more
    assert {(s.item, s.variant) for s in vocabulary_from_facts(None)} == vocab


def test_library_capture_overrides_and_persists(tmp_path: Path, assets: SyntheticHudAssets) -> None:
    lib = IconLibrary.from_textures(assets, [ItemSpec(item="minecraft:obsidian"), ItemSpec(item="minecraft:ender_pearl")])
    assert lib.get("minecraft:obsidian").kind is IconKind.BLOCK  # type: ignore[union-attr]
    rgb = np.full((16, 16, 3), 40.0, np.float32)
    mask = np.zeros((16, 16), bool)
    mask[2:14, 2:14] = True
    lib.capture("minecraft:obsidian", rgb, mask)
    assert lib.get("minecraft:obsidian").kind is IconKind.CAPTURED  # type: ignore[union-attr]
    assert len(lib) == 2
    path = lib.save_captured(tmp_path / "icons.npz")
    fresh = IconLibrary.from_textures(assets, [ItemSpec(item="minecraft:obsidian")])
    assert fresh.load_captured(path) == 1
    assert fresh.get("minecraft:obsidian").kind is IconKind.CAPTURED  # type: ignore[union-attr]
    assert fresh.load_captured(tmp_path / "missing.npz") == 0
    with pytest.raises(ValueError):
        lib.add(lib.templates()[0].__class__("minecraft:x", None, np.zeros((8, 8, 4), np.float32), IconKind.FLAT))


def _slot_obs(template_rgba: np.ndarray, bg_rgb: tuple[int, int, int]) -> np.ndarray:
    a = template_rgba[..., 3:4] / 255.0
    return template_rgba[..., :3] * a + np.asarray(bg_rgb, np.float32) * (1 - a)


def test_matcher_item_empty_unknown(assets: SyntheticHudAssets, library: IconLibrary) -> None:
    m = IconMatcher(library)
    bg = Interval.solid(16, 16, (139, 139, 139))
    pearl = library.get("minecraft:ender_pearl")
    assert pearl is not None
    obs = _slot_obs(pearl.rgba, (139, 139, 139))
    r = m.match(obs, obs, bg)
    assert r.state == "item" and r.item == "minecraft:ender_pearl" and r.confidence > 0.9
    empty = np.full((16, 16, 3), 139.0, np.float32)
    assert m.match(empty, empty, bg).state == "empty"
    # an icon that is not in the library: unknown, never empty
    stranger = SyntheticHudAssets(seed=999).texture("item/ender_pearl").astype(np.float32)  # type: ignore[union-attr]
    o2 = _slot_obs(stranger, (139, 139, 139))
    assert m.match(o2, o2, bg).state == "unknown"
    # outside the frame
    nan = np.full((16, 16, 3), np.nan, np.float32)
    assert m.match(nan, nan, bg).state == "unknown"
    # a translucent background (hotbar) is an interval, not a colour
    layer = np.zeros((16, 16, 4), np.float32)
    layer[...] = (36, 36, 44, 150)
    tbg = Interval.unknown(16, 16).over(layer)
    scene_ = np.random.default_rng(1).integers(0, 256, size=(16, 16, 3)).astype(np.float32)
    seen = scene_ * (1 - 150 / 255) + np.array([36, 36, 44], np.float32) * (150 / 255)
    assert m.match(seen, seen, tbg).state == "empty"


def test_matcher_highlight(library: IconLibrary) -> None:
    m = IconMatcher(library)
    bg = Interval.solid(16, 16, (139, 139, 139))
    bread = library.get("minecraft:bread")
    assert bread is not None
    obs = _slot_obs(bread.rgba, (139, 139, 139))
    a = 0x80 / 255
    hl = obs * (1 - a) + 255 * a
    assert m.match(hl, hl, bg).state != "item" or m.match(hl, hl, bg).item != "minecraft:bread"
    r = m.match(hl, hl, bg, highlight=a)
    assert r.state == "item" and r.item == "minecraft:bread"


def test_sprite_sheets_cut_vanilla_coordinates(assets: SyntheticHudAssets) -> None:
    sheets = SpriteSheets(assets)
    lay = HudLayout()
    heart = sheets.sprite(lay.hearts.full)
    assert heart is not None and heart.shape == (9, 9, 4)
    assert sheets.sprite(lay.hotbar.sprite).shape == (22, 182, 4)  # type: ignore[union-attr]
    from rsg.perception.hud.layout import SpriteRef

    assert sheets.sprite(SpriteRef(sheet="nope", u=0, v=0, w=4, h=4)) is None
    with pytest.raises(KeyError):
        sheets.require(SpriteRef(sheet="nope", u=0, v=0, w=4, h=4))
    # a double-resolution pack is reduced to one texel per GUI unit
    big = np.kron(assets.texture("gui/icons"), np.ones((2, 2, 1), np.uint8))  # type: ignore[arg-type]

    class Hi:
        def texture(self, path: str) -> np.ndarray | None:
            return big if path == "gui/icons" else None

        def model(self, name: str) -> None:
            return None

        def describe(self) -> str:
            return "hi"

    hs = SpriteSheets(Hi())  # type: ignore[arg-type]
    assert np.allclose(hs.sprite(lay.hearts.full), heart)  # type: ignore[arg-type]
