"""GUI perception (M04 perception_hud_gui).

    layouts.GuiLayout           container slot grids (1.16.1 menu slot ids), recipe book, menu buttons
    widgets                     button finder, label reading, widget ids, known_widgets() / readable_widgets()
    containers.ContainerReader  panel location, slots, cursor stack, tooltip, titles, effect list
    recipe_book.RecipeBookReader open state, recipe buttons (recipe_book.recipe.<item>), page
    classifier.ScreenClassifier every ScreenType (plus finer menu ids), every button in frame pixels
    screen.ScreenReader         frame -> ScreenParse -> ScreenState
    source.ScreenSource         ObservationSource (SCREEN, PIXEL_GUI)
    settings_check              ClientSettingsProfile verification through the options screens
    synth                       synthetic screens for tests

Names are resolved lazily (PEP 562) so that ``rsg.perception.hud`` can import
``rsg.perception.gui.layouts`` without pulling the readers (which import the HUD
package) into a cycle.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, str] = {
    "Classification": "classifier",
    "FrameButton": "classifier",
    "ScreenClassifier": "classifier",
    "ContainerRead": "containers",
    "ContainerReader": "containers",
    "PanelFit": "containers",
    "ContainerLayout": "layouts",
    "GuiLayout": "layouts",
    "MenuButton": "layouts",
    "MenuLayout": "layouts",
    "PanelStyle": "layouts",
    "RecipeBookLayout": "layouts",
    "RecipeBookRead": "recipe_book",
    "RecipeBookReader": "recipe_book",
    "RecipeButton": "recipe_book",
    "CURSOR_META_KEY": "screen",
    "ScreenParse": "screen",
    "ScreenReader": "screen",
    "CheckStatus": "settings_check",
    "LabelSemantics": "settings_check",
    "SettingCheck": "settings_check",
    "SettingsChecker": "settings_check",
    "SettingsScreenRead": "settings_check",
    "SettingsStep": "settings_check",
    "SettingsVerification": "settings_check",
    "settings_plan": "settings_check",
    "ScreenSource": "source",
    "ButtonFinder": "widgets",
    "ButtonRead": "widgets",
    "IdentifiedButton": "widgets",
    "denied_known_widgets": "widgets",
    "identify_buttons": "widgets",
    "known_widgets": "widgets",
    "readable_widgets": "widgets",
    "CLICKABLE_MENU_WIDGETS": "widgets",
    "potion_variant_from_tooltip": "containers",
    "recipe_widget": "widgets",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    mod = _EXPORTS.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{mod}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
