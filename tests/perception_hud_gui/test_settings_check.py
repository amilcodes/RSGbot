"""ClientSettingsProfile verification through synthetic options screens."""

from __future__ import annotations

from typing import Callable

import numpy as np
import pytest

from rsg.core.config import ClientSettingsProfile
from rsg.core.errors import NotConfigured
from rsg.core.input_policy import RULESET_DENIED_WIDGETS
from rsg.core.observation import Frame
from rsg.perception.gui import synth as gs
from rsg.perception.gui.settings_check import (
    PLAN_WIDGETS,
    CheckStatus,
    SettingsChecker,
    SettingsScreenRead,
    ValueParser,
    settings_plan,
)
from rsg.perception.gui.widgets import known_widgets
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.synth import SyntheticHudAssets
from rsg.perception.text import BitmapFont, LangLexicon

PROFILE = ClientSettingsProfile(render_distance=12, mouse_sensitivity=0.5)


def capture(make_frame: Callable[..., Frame], assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], *, fov: str | None = None, gui_scale: str = "2",
            gamma: tuple[str, str] = ("500", "percent_add"), entity: str = "500", subtitles: bool = True, auto_jump: bool = False, raw: bool = True,
            difficulty: str = "options.difficulty.easy", scale: int = 2, render: str = "12", sensitivity: str = "100",
            raw_listed: bool = True, options_bg: str = "world", attack: str = "options.attack.hotbar", graphics: str = "options.graphics.fast",
            clouds: str = "options.off", bobbing: bool = False, text_bg: str = "100", text_bg_where: str = "options.accessibility.text_background.everywhere") -> list[Frame]:
    L = lang
    mouse = [
        ("options.sensitivity", sensitivity, "percent"),
        ("options.invertMouse", L["options.off"], "generic"),
        ("options.mouseWheelSensitivity", "1.0", "generic"),
        ("options.discrete_mouse_scroll", L["options.off"], "generic"),
        ("options.touchscreen", L["options.off"], "generic"),
    ]
    if raw_listed:
        mouse.append(("options.rawMouseInput", L["options.on" if raw else "options.off"], "generic"))
    return [
        make_frame(lambda px, s: gs.render_options(px, assets, font, L, s, fov=fov or L["options.fov.max"], difficulty_key=difficulty, background=options_bg), scale),
        make_frame(lambda px, s: gs.render_list_screen(px, assets, font, L, "video_settings", s, [
            ("options.renderDistance", L["options.chunks"].replace("%s", render), "generic"),
            ("options.guiScale", gui_scale, "generic"),
            ("options.gamma", gamma[0], gamma[1]),
            ("options.entityDistanceScaling", entity, "percent"),
            ("options.fullscreen", L["options.off"], "generic"),
            ("options.attackIndicator", L[attack], "generic"),
            ("options.graphics", L[graphics], "generic"),
            ("options.viewBobbing", L["options.on" if bobbing else "options.off"], "generic"),
            ("options.renderClouds", L[clouds], "generic"),
            ("options.particles", L["options.particles.all"], "generic"),
            ("options.mipmapLevels", L["options.off"], "generic"),
            ("options.entityShadows", L["options.off"], "generic"),
            ("options.biomeBlendRadius", L["options.biomeBlendRadius.1"], "generic"),
        ]), scale),
        make_frame(lambda px, s: gs.render_controls(px, assets, font, L, s, auto_jump=auto_jump), scale),
        make_frame(lambda px, s: gs.render_list_screen(px, assets, font, L, "mouse_settings", s, mouse), scale),
        make_frame(lambda px, s: gs.render_list_screen(px, assets, font, L, "sound", s, [
            ("soundCategory.master", "100", "percent"),
            ("options.showSubtitles", L["options.on" if subtitles else "options.off"], "generic"),
        ]), scale),
        make_frame(lambda px, s: gs.render_list_screen(px, assets, font, L, "accessibility", s, [
            ("options.accessibility.text_background_opacity", text_bg, "percent"),
            ("options.accessibility.text_background", L[text_bg_where], "generic"),
        ]), scale),
    ]


@pytest.mark.parametrize("scale", [2, 3])
def test_verification_passes_for_the_profile(scale: int, ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    chk = SettingsChecker(ctx)
    reads = [chk.read(f) for f in capture(make_frame, assets, font, lang, scale=scale, gui_scale=str(scale))]
    assert [r.menu for r in reads] == ["options", "video_settings", "controls", "mouse_settings", "sound", "accessibility"]
    v = chk.verify(reads, PROFILE.model_copy(update={"gui_scale": scale}))
    assert v.ok, v.summary()
    assert v.get("fov").observed == 110  # type: ignore[union-attr]
    assert v.get("attack_indicator").observed == "hotbar"  # type: ignore[union-attr]
    assert v.get("graphics").observed == "fast" and v.get("clouds").observed == "off"  # type: ignore[union-attr]
    assert v.get("biome_blend_radius").observed == 0 and v.get("mipmap_levels").observed == 0  # type: ignore[union-attr]
    assert v.get("text_background_opacity").observed == pytest.approx(1.0)  # type: ignore[union-attr]
    assert v.get("text_background").observed == "everywhere"  # type: ignore[union-attr]
    assert v.get("gamma").observed == pytest.approx(5.0)  # type: ignore[union-attr]
    assert v.get("entity_distance_scaling").observed == pytest.approx(5.0)  # type: ignore[union-attr]
    assert v.get("render_distance").observed == 12  # type: ignore[union-attr]
    assert v.get("mouse_sensitivity").observed == pytest.approx(0.5)  # type: ignore[union-attr]
    assert v.get("language").status is CheckStatus.MATCH  # type: ignore[union-attr]
    assert v.get("window_size").observed == (1280, 720)  # type: ignore[union-attr]
    assert v.get("f3_open").status is CheckStatus.NOT_CHECKABLE  # type: ignore[union-attr]
    assert v.profile_key == PROFILE.model_copy(update={"gui_scale": scale}).calibration_key()


@pytest.mark.parametrize(
    "kw,name,observed",
    [
        ({"gui_scale": "3"}, "gui_scale", 3),
        ({"subtitles": False}, "subtitles", False),
        ({"auto_jump": True}, "auto_jump", True),
        ({"raw": False}, "raw_input", False),
        ({"fov": "30"}, "fov", 30),
        ({"entity": "100"}, "entity_distance_scaling", 1.0),
        ({"difficulty": "options.difficulty.normal"}, "difficulty", "normal"),
        ({"render": "8"}, "render_distance", 8),
        ({"attack": "options.attack.crosshair"}, "attack_indicator", "crosshair"),
        ({"graphics": "options.graphics.fancy"}, "graphics", "fancy"),
        ({"clouds": "options.clouds.fast"}, "clouds", "fast"),
        ({"bobbing": True}, "view_bobbing", True),
        ({"text_bg": "50"}, "text_background_opacity", 0.5),
        ({"text_bg_where": "options.accessibility.text_background.chat"}, "text_background", "chat"),
    ],
)
def test_mismatches_are_reported(kw: dict, name: str, observed: object, ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    chk = SettingsChecker(ctx)
    frames = capture(make_frame, assets, font, lang, **kw)
    v = chk.verify([chk.read(f) for f in frames], PROFILE)
    assert not v.ok
    c = v.get(name)
    assert c is not None and c.status is CheckStatus.MISMATCH and c.observed == observed, v.summary()
    assert [m.name for m in v.mismatches] == [name]


def _with_gamma_label(make_frame: Callable[..., Frame], assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], label: str) -> list[Frame]:
    L = lang
    frames = capture(make_frame, assets, font, lang)
    frames[1] = make_frame(lambda px, s: gs.render_list_screen(px, assets, font, L, "video_settings", s, [
        ("options.renderDistance", L["options.chunks"].replace("%s", "12"), "generic"),
        ("options.guiScale", "2", "generic"),
        ("options.gamma", label, "generic"),
        ("options.entityDistanceScaling", "500", "percent"),
        ("options.fullscreen", L["options.off"], "generic"),
        ("options.attackIndicator", L["options.attack.hotbar"], "generic"),
        ("options.graphics", L["options.graphics.fast"], "generic"),
        ("options.viewBobbing", L["options.off"], "generic"),
        ("options.renderClouds", L["options.off"], "generic"),
        ("options.particles", L["options.particles.all"], "generic"),
        ("options.mipmapLevels", L["options.off"], "generic"),
        ("options.entityShadows", L["options.off"], "generic"),
        ("options.biomeBlendRadius", L["options.biomeBlendRadius.1"], "generic"),
    ]), 2)
    return frames


def test_brightness_maximum_label_covers_gamma_5(ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """1.16.1 clamps the slider ratio: every gamma >= 1.0 (the runners' 5.0 included) shows the maximum label."""
    chk = SettingsChecker(ctx)
    reads = [chk.read(f) for f in _with_gamma_label(make_frame, assets, font, lang, lang["options.gamma.max"])]
    v = chk.verify(reads, PROFILE)
    c = v.get("gamma")
    assert c is not None and c.status is CheckStatus.MATCH and c.observed == ">=1.0", v.summary()
    assert v.ok, v.summary()
    low = chk.verify(reads, PROFILE.model_copy(update={"gamma": 0.5}))
    assert low.get("gamma").status is CheckStatus.MISMATCH  # type: ignore[union-attr]
    # a percent label is compared exactly
    reads = [chk.read(f) for f in _with_gamma_label(make_frame, assets, font, lang, lang["options.gamma.min"])]
    assert chk.verify(reads, PROFILE).get("gamma").status is CheckStatus.MISMATCH  # type: ignore[union-attr]


def test_title_screen_options_have_no_difficulty(ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """Opened from the title screen (no world), Options shows Realms Notifications where Difficulty is."""
    chk = SettingsChecker(ctx)
    reads = [chk.read(f) for f in capture(make_frame, assets, font, lang, options_bg="title")]
    assert "options.realms_notifications" in reads[0].options and "options.difficulty" not in reads[0].options
    v = chk.verify(reads, PROFILE)
    d = v.get("difficulty")
    assert d is not None and d.status is CheckStatus.NOT_CHECKABLE and "no world loaded" in d.detail
    assert v.ok, v.summary()  # the title-screen walk can pass
    # in game the difficulty is checked (and a wrong one fails)
    reads = [chk.read(f) for f in capture(make_frame, assets, font, lang, difficulty="options.difficulty.hard")]
    assert chk.verify(reads, PROFILE).get("difficulty").status is CheckStatus.MISMATCH  # type: ignore[union-attr]


def test_raw_input_not_listed_on_this_platform(ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    chk = SettingsChecker(ctx)
    reads = [chk.read(f) for f in capture(make_frame, assets, font, lang, raw_listed=False)]
    v = chk.verify(reads, PROFILE)
    c = v.get("raw_input")
    assert c is not None and c.status is CheckStatus.NOT_CHECKABLE and "unsupported" in c.detail
    assert v.ok, v.summary()
    # a partly read list (the base options not all seen) stays UNREAD
    partial = reads[3].model_copy(update={"options": {k: o for k, o in reads[3].options.items() if k != "mouse_settings.touchscreen"}})
    v = chk.verify(reads[:3] + [partial] + reads[4:], PROFILE)
    assert v.get("raw_input").status is CheckStatus.UNREAD  # type: ignore[union-attr]


def test_language_mismatch_when_labels_do_not_decode(ctx: HudGuiContext, font: BitmapFont, make_frame: Callable[..., Frame]) -> None:
    # the client renders another language: none of its labels are values of the table perception reads
    other = {k: v.upper().replace("A", "4") for k, v in SyntheticHudAssets(seed=11).lang().items()}
    assets_other = SyntheticHudAssets(seed=11, lang=other)
    chk = SettingsChecker(ctx)
    reads = [chk.read(f) for f in capture(make_frame, assets_other, font, other)]
    v = chk.verify(reads, PROFILE)
    lang_check = v.get("language")
    assert lang_check is not None and lang_check.status is CheckStatus.MISMATCH, lang_check


def test_checker_requires_the_language_table(ctx_nolex: HudGuiContext) -> None:
    with pytest.raises(NotConfigured) as e:
        SettingsChecker(ctx_nolex)
    assert e.value.config_key == "paths.client_jar_path"


def test_value_parser_through_the_table(lexicon: LangLexicon, lang: dict[str, str]) -> None:
    vp = ValueParser(lexicon)
    assert vp.parse("options.fov", lang["options.fov.max"]) == 110
    assert vp.parse("options.fov", "85") == 85
    assert vp.parse("options.gamma", lang["options.gamma.min"]) == 0.0
    assert vp.parse("options.gamma", "+250%") == pytest.approx(2.5)
    assert vp.parse("options.sensitivity", lang["options.sensitivity.max"]) == 1.0
    assert vp.parse("options.sensitivity", "50%") == pytest.approx(0.25)
    assert vp.parse("options.rawMouseInput", lang["options.on"]) is True
    assert vp.parse("options.rawMouseInput", "maybe") is None
    assert vp.parse("options.renderDistance", lang["options.chunks"].replace("%s", "16")) == 16
    assert vp.parse("options.guiScale", lang["options.guiScale.auto"]) == "auto"
    assert vp.parse("options.attackIndicator", lang["options.attack.hotbar"]) == "hotbar"


def test_plan_clicks_only_known_navigation_widgets() -> None:
    for start in ("title", "pause_menu"):
        plan = settings_plan(start)  # type: ignore[arg-type]
        assert plan[0].action == "click" and plan[0].expect_menu == start
        reads = [s.expect_menu for s in plan if s.action == "read"]
        assert reads == ["options", "video_settings", "controls", "mouse_settings", "sound", "accessibility"]
        assert plan[-1].widget == "options.done"
    known = known_widgets()
    assert PLAN_WIDGETS <= known
    assert not (PLAN_WIDGETS & RULESET_DENIED_WIDGETS)


def test_screen_read_model_is_serialisable(ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    chk = SettingsChecker(ctx)
    r = chk.read(capture(make_frame, assets, font, lang)[0])
    again = SettingsScreenRead.model_validate_json(r.model_dump_json())
    assert again.options["options.fov"].value == 110
    v = chk.verify([r], PROFILE)
    assert "settings NOT verified" in v.summary()
    assert np.isfinite(len(v.checks))
