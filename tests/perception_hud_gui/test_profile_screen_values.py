"""Option value labels in ScreenState (what the FOV switch verifies against) and the overlay
layout defaults that follow the client profile's text-background options."""

from __future__ import annotations

from typing import Callable

from rsg.core.config import ClientSettingsProfile
from rsg.core.observation import Frame, ScreenType
from rsg.motor.fov import fov_from_label
from rsg.perception.calibration.store import SUBTITLE_FALLBACK_ALPHA, CalibrationRecord, layout_for_profile
from rsg.perception.gui import synth as gs
from rsg.perception.gui.screen import ScreenReader
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.synth import SyntheticHudAssets
from rsg.perception.text import BitmapFont


def test_options_screen_publishes_the_fov_label(ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    reader = ScreenReader(ctx)
    for shown, want in ((lang["options.fov.max"], 110), ("30", 30), (lang["options.fov.min"], 70)):
        frame = make_frame(lambda px, s, f=shown: gs.render_options(px, assets, font, lang, s, fov=f), 3)
        st = reader.read(frame).to_state()
        assert st.screen is ScreenType.OPTIONS and "options.fov" in st.widgets
        assert st.values["options.fov"] == shown
        assert fov_from_label(st.values["options.fov"], lang) == want


def test_overlay_layout_follows_the_text_background_options() -> None:
    solid = layout_for_profile(ClientSettingsProfile())
    assert solid.chat.background_alpha == 1.0 and solid.subtitles.box_alpha == 1.0
    chat_only = layout_for_profile(ClientSettingsProfile(text_background_opacity=0.5, background_for_chat_only=True))
    assert chat_only.chat.background_alpha == 0.5 and chat_only.subtitles.box_alpha == SUBTITLE_FALLBACK_ALPHA
    rec = CalibrationRecord.default(profile=ClientSettingsProfile(text_background_opacity=0.25))
    assert rec.layout.chat.background_alpha == 0.25 and rec.layout.subtitles.box_alpha == 0.25


def test_chat_screen_box_follows_the_text_background_options(font: BitmapFont, assets: SyntheticHudAssets, lexicon, library, make_frame: Callable[..., Frame]) -> None:
    """ChatScreen's input box is options.getTextBackgroundColor(Integer.MIN_VALUE): 0x80 black with
    "Chat", textBackgroundOpacity black with "Everywhere" (opaque in the practice/ruleset profiles)."""
    from rsg.core.config import CLIENT_PROFILE_PRESETS
    from rsg.perception.hud.calibration import HudGuiCalibration

    for prof, alpha in (
        (CLIENT_PROFILE_PRESETS["practice"], 1.0),
        (CLIENT_PROFILE_PRESETS["ruleset"], 1.0),
        (ClientSettingsProfile(background_for_chat_only=True, text_background_opacity=1.0), 0x7F / 255.0),
        (ClientSettingsProfile(text_background_opacity=0.5), 127 / 255.0),
    ):
        cal = HudGuiCalibration.default(profile=prof)
        assert abs(cal.gui.chat_box_alpha - alpha) < 1e-9, prof
        ctx = HudGuiContext(font, assets, lexicon=lexicon, library=library, profile=prof, hud_gui=cal)
        for scale in (2, 3):
            frame = make_frame(lambda px, s, g=cal.gui: gs.render_chat_screen(px, s, g), scale)
            assert ScreenReader(ctx).read(frame).screen is ScreenType.CHAT, (prof.background_for_chat_only, prof.text_background_opacity, scale)


def test_accessibility_done_sits_below_the_option_grid() -> None:
    """1.16.1 AccessibilityOptionsScreen: Done at (sw/2 - 100, sh/6 + 144), not at sh - 27."""
    from rsg.perception.gui.layouts import GuiLayout

    gui = GuiLayout()
    menu = gui.menu("accessibility")
    assert menu is not None and menu.title_y == 20
    done = next(b for b in menu.buttons if b.widget == "accessibility.done")
    assert gui.button_rect(done, 960, 582) == (380, 582 // 6 + 144, 200, 20)
