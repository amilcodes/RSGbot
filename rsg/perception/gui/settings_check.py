"""Client-settings verification through the options screens (pixels only).

Perception thresholds and calibration records are keyed by
:class:`~rsg.core.config.ClientSettingsProfile`, so before world load the pixel body
(M07) walks the options screens and this module checks what they *show*: FOV, GUI
scale, render and entity distance, brightness, subtitles, auto-jump, raw input,
fullscreen, mouse sensitivity, difficulty, the attack-indicator mode the HUD reader
assumes, the window size (from the frame) and the language (the labels must decode to
the language table the perception layer uses, which is the jar's ``en_us.json``).
Options files are never read: the agent process may not open ``options.txt``.

Procedure (:func:`settings_plan`): from the title screen or the pause menu, open
Options, read it, open Video Settings, read, go back, open Controls, read, open Mouse
Settings, read, back, back, open Music & Sounds, read, back, open Accessibility Settings
(text background opacity, "Text Background: Chat / Everywhere"), read, back, Done.

Every expected value comes from the profile (``attack_indicator``, ``graphics``, ``clouds``,
``particles``, ``view_bobbing``, ``mipmap_levels``, ``biome_blend_radius``, ``entity_shadows``,
``text_background_opacity``, ``background_for_chat_only`` ...), so the practice and ruleset
presets (:data:`rsg.core.config.CLIENT_PROFILE_PRESETS`) are each verified against their own
values. Options without a menu (``advancedItemTooltips``, ``pauseOnLostFocus``, the unbound
smooth-camera key, ``tutorialStep``) are verified from options.txt by the operator-side
preflight (:mod:`rsg.runner.client_settings`), never by the agent. Only navigation and
"Done" buttons are clicked; option buttons are never clicked, and the ruleset-denied
ones (language, difficulty, resource packs) are only read.

Labels are parsed through the language table (``options.generic_value`` "Name: value",
``options.percent_value``, ``options.percent_add_value``, ``options.on`` /
``options.off``, ``options.chunks`` ...), never through recalled English strings.

1.16.1 screen contents the checks account for:

* the Options screen shows Difficulty (and its lock) only with a world loaded; opened
  from the title screen it shows "Realms Notifications" in that place, so difficulty is
  NOT_CHECKABLE there (a new world's difficulty is chosen on the Create World screen;
  run :func:`settings_plan` ``("pause_menu")`` after load to verify it);
* Mouse Settings lists "Raw Input" only when GLFW supports raw mouse motion (not on
  macOS): a fully read list without it makes ``raw_input`` NOT_CHECKABLE;
* the Brightness label shows "Bright" (``options.gamma.max``) for every gamma >= 1.0
  (``DoubleOption.getRatio`` clamps), so the runners' gamma 5.0 is checked as ">= 1.0";
* GUI scale "Auto" matches a profile that declares auto (``gui_scale == 0``), and is
  otherwise resolved for the *observed* game image size;
* an undeclared ``render_distance`` (the profile must declare it: it keys calibration)
  is UNDECLARED, which fails verification.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Iterable, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.config import ClientSettingsProfile
from rsg.core.errors import NotConfigured
from rsg.core.observation import Frame

from ..hud.context import HudGuiContext
from ..text.ink import auto_gui_scale
from ..text.lexicon import LangLexicon, compile_template, normalise
from .screen import ScreenReader
from .widgets import split_value_label


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LabelSemantics(_Model):
    """Values behind the option labels that print words instead of numbers (1.16.1 option code)."""

    fov_min_label_value: int = 70  # "options.fov.min" is shown when FOV == 70
    fov_max_label_value: int = 110  # "options.fov.max" at the slider maximum
    gamma_max_label_value: float = 1.0  # "options.gamma.max" is shown for every gamma >= 1.0 (ratio clamped)
    sensitivity_percent_divisor: float = 200.0  # "Sensitivity: N%" shows int(value * 200)
    float_tolerance: float = 0.011


class CheckStatus(StrEnum):
    MATCH = "match"
    MISMATCH = "mismatch"
    UNREAD = "unread"  # the screen / option was not read
    NOT_CHECKABLE = "not_checkable"  # the profile leaves it open, or pixels cannot show it
    UNDECLARED = "undeclared"  # the profile must declare this setting and does not (fails verification)


class SettingCheck(_Model):
    name: str
    expected: Any = None
    observed: Any = None
    status: CheckStatus
    screen: str | None = None
    detail: str = ""


class SettingsVerification(_Model):
    """The report the pixel body logs (and refuses to start on) before world load."""

    profile_key: str
    checks: tuple[SettingCheck, ...]
    screens_read: tuple[str, ...]
    labels_recognised: int
    labels_total: int

    @property
    def ok(self) -> bool:
        """True when nothing mismatches and every checkable setting was read."""
        return all(c.status in (CheckStatus.MATCH, CheckStatus.NOT_CHECKABLE) for c in self.checks)

    @property
    def mismatches(self) -> tuple[SettingCheck, ...]:
        return tuple(c for c in self.checks if c.status is CheckStatus.MISMATCH)

    @property
    def unread(self) -> tuple[SettingCheck, ...]:
        return tuple(c for c in self.checks if c.status is CheckStatus.UNREAD)

    @property
    def undeclared(self) -> tuple[SettingCheck, ...]:
        return tuple(c for c in self.checks if c.status is CheckStatus.UNDECLARED)

    def get(self, name: str) -> SettingCheck | None:
        for c in self.checks:
            if c.name == name:
                return c
        return None

    def summary(self) -> str:
        bad = [f"{c.name}: expected {c.expected!r}, saw {c.observed!r}" for c in self.mismatches]
        missing = [c.name for c in self.unread]
        undeclared = [c.name for c in self.undeclared]
        parts = ["settings verified" if self.ok else "settings NOT verified"]
        if bad:
            parts.append("mismatch: " + "; ".join(bad))
        if missing:
            parts.append("unread: " + ", ".join(missing))
        if undeclared:
            parts.append("undeclared in the profile: " + ", ".join(undeclared))
        return " | ".join(parts)


class OptionValue(_Model):
    widget: str
    name_key: str | None
    raw: str | None
    value: Any = None


class SettingsScreenRead(_Model):
    menu: str | None
    title: str | None
    options: dict[str, OptionValue] = Field(default_factory=dict)
    labels_recognised: int = 0
    labels_total: int = 0
    game_size: tuple[int, int] | None = None


class SettingsStep(_Model):
    action: Literal["click", "read"]
    widget: str | None = None  # for clicks
    expect_menu: str | None = None  # the menu that must be on screen for this step


def settings_plan(start: Literal["title", "pause_menu"] = "title") -> tuple[SettingsStep, ...]:
    """The click / read sequence the pixel body executes (navigation and Done buttons only)."""
    first = "title.options" if start == "title" else "pause_menu.options"
    s = SettingsStep
    return (
        s(action="click", widget=first, expect_menu=start),
        s(action="read", expect_menu="options"),
        s(action="click", widget="options.video", expect_menu="options"),
        s(action="read", expect_menu="video_settings"),
        s(action="click", widget="video_settings.done", expect_menu="video_settings"),
        s(action="click", widget="options.controls", expect_menu="options"),
        s(action="read", expect_menu="controls"),
        s(action="click", widget="controls.mouse_settings", expect_menu="controls"),
        s(action="read", expect_menu="mouse_settings"),
        s(action="click", widget="mouse_settings.done", expect_menu="mouse_settings"),
        s(action="click", widget="controls.done", expect_menu="controls"),
        s(action="click", widget="options.sounds", expect_menu="options"),
        s(action="read", expect_menu="sound"),
        s(action="click", widget="sound.done", expect_menu="sound"),
        s(action="click", widget="options.accessibility", expect_menu="options"),
        s(action="read", expect_menu="accessibility"),
        s(action="click", widget="accessibility.done", expect_menu="accessibility"),
        s(action="click", widget="options.done", expect_menu="options"),
    )


PLAN_WIDGETS: frozenset[str] = frozenset(
    st.widget for st in settings_plan("title") + settings_plan("pause_menu") if st.widget is not None
)
"""Every widget the settings procedure clicks (all known, none denied by the ruleset)."""


# -- value parsing --------------------------------------------------------------------------------------------------


class ValueParser:
    """Turns an option's displayed value into a typed value through the language table."""

    def __init__(self, lexicon: LangLexicon, semantics: LabelSemantics | None = None) -> None:
        self.lex = lexicon
        self.sem = semantics or LabelSemantics()

    def _is(self, text: str, key: str) -> bool:
        v = self.lex.get(key)
        return v is not None and normalise(v) == normalise(text)

    def _bool(self, text: str) -> bool | None:
        if self._is(text, "options.on"):
            return True
        if self._is(text, "options.off"):
            return False
        return None

    @staticmethod
    def _int(text: str) -> int | None:
        t = text.strip()
        return int(t) if t.lstrip("-").isdigit() else None

    @staticmethod
    def _percent(text: str) -> float | None:
        t = text.strip().lstrip("+")
        if t.endswith("%") and t[:-1].lstrip("-").isdigit():
            return int(t[:-1]) / 100.0
        return None

    def parse(self, name_key: str, value: str) -> Any:
        v = normalise(value)
        if name_key == "options.fov":
            if self._is(v, "options.fov.min"):
                return self.sem.fov_min_label_value
            if self._is(v, "options.fov.max"):
                return self.sem.fov_max_label_value
            return self._int(v)
        if name_key == "options.difficulty":
            keys = [k for k in self.lex.keys_for_text(v) if k.startswith("options.difficulty.")]
            return keys[0].rsplit(".", 1)[1] if keys else None
        if name_key == "options.renderDistance":
            tmpl = self.lex.get("options.chunks")
            if tmpl:
                m = compile_template("options.chunks", tmpl).pattern.match(v)
                if m and m.group(1).isdigit():
                    return int(m.group(1))
            return self._int(v)
        if name_key == "options.guiScale":
            if self._is(v, "options.guiScale.auto"):
                return "auto"
            return self._int(v)
        if name_key == "options.gamma":
            if self._is(v, "options.gamma.min"):
                return 0.0
            if self._is(v, "options.gamma.max"):
                return self.sem.gamma_max_label_value
            return self._percent(v)
        if name_key == "options.entityDistanceScaling":
            return self._percent(v)
        if name_key == "options.sensitivity":
            if self._is(v, "options.sensitivity.min"):
                return 0.0
            if self._is(v, "options.sensitivity.max"):
                return 1.0
            p = self._percent(v)
            return None if p is None else p * 100.0 / self.sem.sensitivity_percent_divisor
        if name_key == "options.attackIndicator":
            keys = [k for k in self.lex.keys_for_text(v) if k.startswith("options.attack.")]
            return keys[0].rsplit(".", 1)[1] if keys else None
        if name_key in ("options.fullscreen", "options.rawMouseInput", "options.showSubtitles", "options.autoJump", "options.invertMouse",
                        "options.viewBobbing", "options.entityShadows"):
            return self._bool(v)
        if name_key == "options.graphics":
            return self._enum(v, "options.graphics.", ("fast", "fancy", "fabulous"))
        if name_key == "options.particles":
            return self._enum(v, "options.particles.", ("all", "decreased", "minimal"))
        if name_key == "options.renderClouds":
            if self._is(v, "options.off"):
                return "off"
            return self._enum(v, "options.clouds.", ("fast", "fancy"))
        if name_key == "options.mipmapLevels":
            if self._is(v, "options.off"):
                return 0
            return self._int(v)
        if name_key == "options.biomeBlendRadius":
            keys = [k for k in self.lex.keys_for_text(v) if k.startswith("options.biomeBlendRadius.")]
            if keys:
                return (int(keys[0].rsplit(".", 1)[1]) - 1) // 2  # "options.biomeBlendRadius.<2r+1>"
            return None
        if name_key in ("options.accessibility.text_background_opacity", "options.chat.opacity", "options.chat.line_spacing"):
            return self._percent(v)
        if name_key == "options.accessibility.text_background":
            return self._enum(v, "options.accessibility.text_background.", ("chat", "everywhere"))
        return v

    def _enum(self, text: str, prefix: str, values: tuple[str, ...]) -> str | None:
        keys = [k for k in self.lex.keys_for_text(text) if k.startswith(prefix) and k[len(prefix):] in values]
        return keys[0][len(prefix):] if keys else None


# -- the checker ----------------------------------------------------------------------------------------------------

MOUSE_BASE_WIDGETS: tuple[str, ...] = (
    "mouse_settings.sensitivity",
    "mouse_settings.invert_mouse",
    "mouse_settings.wheel_sensitivity",
    "mouse_settings.discrete_scrolling",
    "mouse_settings.touchscreen",
)
"""The options ``MouseOptionsScreen`` always lists; all read and no Raw Input row means the platform has none."""


class SettingsChecker:
    def __init__(self, ctx: HudGuiContext, *, semantics: LabelSemantics | None = None) -> None:
        if ctx.lexicon is None:
            raise NotConfigured(
                "perception.settings_check",
                "settings verification reads option labels through the language table: set paths.client_jar_path",
                env_var="RSG__PATHS__CLIENT_JAR_PATH",
                config_key="paths.client_jar_path",
            )
        self.ctx = ctx
        self.screens = ScreenReader(ctx)
        self.values = ValueParser(ctx.lexicon, semantics)
        self.semantics = semantics or LabelSemantics()

    def read(self, frame: Frame | np.ndarray) -> SettingsScreenRead:
        parse = self.screens.read(frame)
        c = parse.classification
        options: dict[str, OptionValue] = {}
        for ib in c.identified:
            value = None
            if ib.value is not None and ib.key is not None:
                value = self.values.parse(ib.key, ib.value)
            options[ib.widget] = OptionValue(widget=ib.widget, name_key=ib.key, raw=ib.button.label, value=value)
        labels = [b.label for b in c.buttons if b.label]
        lex = self.ctx.lexicon
        assert lex is not None
        recognised = 0
        for lab in labels:
            if lex.keys_for_text(lab):
                recognised += 1
            else:
                parts = split_value_label(lab, lex)
                if parts is not None and lex.keys_for_text(parts[0]):
                    recognised += 1
        if c.title and lex.keys_for_text(c.title):
            recognised += 1
            labels.append(c.title)
        g = parse.geometry
        size = (int(g.pixels.shape[1]), int(g.pixels.shape[0]))
        return SettingsScreenRead(menu=c.menu, title=c.title, options=options, labels_recognised=recognised, labels_total=len(labels), game_size=size)

    def _check_gamma(self, checks: list[SettingCheck], profile: ClientSettingsProfile, opt: Any) -> None:
        """Brightness: exact for percent labels; the maximum label means "gamma >= 1.0"."""
        observed, seen, screen = opt("video_settings", "video_settings.brightness")
        tol = self.semantics.float_tolerance
        top = self.semantics.gamma_max_label_value
        if not seen:
            checks.append(SettingCheck(name="gamma", expected=profile.gamma, status=CheckStatus.UNREAD, screen=screen))
            return
        if isinstance(observed, (int, float)) and abs(float(observed) - top) <= tol:
            good = profile.gamma >= top - tol
            checks.append(SettingCheck(name="gamma", expected=profile.gamma, observed=f">={top}", status=CheckStatus.MATCH if good else CheckStatus.MISMATCH, screen=screen,
                                       detail="the slider label shows its maximum for every gamma >= 1.0 (values above are not distinguishable)"))
            return
        good = isinstance(observed, (int, float)) and abs(float(observed) - profile.gamma) <= tol
        checks.append(SettingCheck(name="gamma", expected=profile.gamma, observed=observed, status=CheckStatus.MATCH if good else CheckStatus.MISMATCH, screen=screen))

    def verify(self, reads: Iterable[SettingsScreenRead], profile: ClientSettingsProfile) -> SettingsVerification:
        reads = list(reads)
        by_menu: dict[str, SettingsScreenRead] = {r.menu: r for r in reads if r.menu}
        checks: list[SettingCheck] = []
        tol = self.semantics.float_tolerance

        def opt(menu: str, widget: str) -> tuple[Any, bool, str | None]:
            r = by_menu.get(menu)
            if r is None:
                return None, False, None
            o = r.options.get(widget)
            if o is None or o.value is None:
                return None, False, menu
            return o.value, True, menu

        def check(name: str, expected: Any, menu: str, widget: str, *, compare: str = "eq") -> None:
            observed, seen, screen = opt(menu, widget)
            if expected is None:
                checks.append(SettingCheck(name=name, expected=None, observed=observed, status=CheckStatus.NOT_CHECKABLE, screen=screen, detail="the profile does not declare it"))
                return
            if not seen:
                checks.append(SettingCheck(name=name, expected=expected, observed=None, status=CheckStatus.UNREAD, screen=screen, detail=f"{widget} not read on {menu}"))
                return
            if compare == "float":
                good = isinstance(observed, (int, float)) and abs(float(observed) - float(expected)) <= tol
            else:
                good = observed == expected
            checks.append(SettingCheck(name=name, expected=expected, observed=observed, status=CheckStatus.MATCH if good else CheckStatus.MISMATCH, screen=screen))

        sizes = {r.game_size for r in reads if r.game_size is not None}
        check("fov", profile.fov_normal, "options", "options.fov")
        # difficulty: the options screen shows it only with a world loaded
        opts = by_menu.get("options")
        if opts is not None and "options.difficulty" not in opts.options and "options.realms_notifications" in opts.options:
            checks.append(SettingCheck(name="difficulty", expected=profile.difficulty, status=CheckStatus.NOT_CHECKABLE, screen="options",
                                       detail="no world loaded (Realms Notifications shown instead): verify on the Create World screen or from the pause-menu options after load"))
        else:
            check("difficulty", profile.difficulty, "options", "options.difficulty")
        # GUI scale: "auto" matches a profile declaring auto, else resolves for the observed window
        observed, seen, screen = opt("video_settings", "video_settings.gui_scale")
        want_scale: Any = "auto" if profile.gui_scale == 0 else profile.gui_scale
        detail = ""
        if seen and observed == "auto" and want_scale != "auto":
            vs = by_menu.get("video_settings")
            w, h = vs.game_size if vs is not None and vs.game_size is not None else (profile.window_width, profile.window_height)
            observed = auto_gui_scale(w, h)
            detail = f"Auto resolves to {observed} at {w}x{h}"
        if not seen:
            checks.append(SettingCheck(name="gui_scale", expected=want_scale, status=CheckStatus.UNREAD, screen=screen))
        else:
            checks.append(SettingCheck(name="gui_scale", expected=want_scale, observed=observed, status=CheckStatus.MATCH if observed == want_scale else CheckStatus.MISMATCH, screen=screen, detail=detail))
        if profile.render_distance is None:
            observed, _, screen = opt("video_settings", "video_settings.render_distance")
            checks.append(SettingCheck(name="render_distance", expected=None, observed=observed, status=CheckStatus.UNDECLARED, screen=screen,
                                       detail="the profile must declare render_distance (it keys perception calibration)"))
        else:
            check("render_distance", profile.render_distance, "video_settings", "video_settings.render_distance")
        check("entity_distance_scaling", profile.entity_distance_scaling, "video_settings", "video_settings.entity_distance", compare="float")
        self._check_gamma(checks, profile, opt)
        check("fullscreen", profile.fullscreen, "video_settings", "video_settings.fullscreen")
        check("attack_indicator", profile.attack_indicator, "video_settings", "video_settings.attack_indicator")
        check("view_bobbing", profile.view_bobbing, "video_settings", "video_settings.view_bobbing")
        check("graphics", profile.graphics, "video_settings", "video_settings.graphics")
        check("clouds", profile.clouds, "video_settings", "video_settings.clouds")
        check("particles", profile.particles, "video_settings", "video_settings.particles")
        check("mipmap_levels", profile.mipmap_levels, "video_settings", "video_settings.mipmap_levels")
        check("biome_blend_radius", profile.biome_blend_radius, "video_settings", "video_settings.biome_blend")
        check("entity_shadows", profile.entity_shadows, "video_settings", "video_settings.entity_shadows")
        check("text_background_opacity", profile.text_background_opacity, "accessibility", "accessibility.text_background_opacity", compare="float")
        check("text_background", "chat" if profile.background_for_chat_only else "everywhere", "accessibility", "accessibility.text_background")
        check("auto_jump", profile.auto_jump, "controls", "controls.auto_jump")
        # raw input: listed only where GLFW supports raw mouse motion (never on macOS)
        mouse = by_menu.get("mouse_settings")
        if (mouse is not None and "mouse_settings.raw_input" not in mouse.options
                and all(w in mouse.options for w in MOUSE_BASE_WIDGETS)):
            checks.append(SettingCheck(name="raw_input", expected=profile.raw_input, status=CheckStatus.NOT_CHECKABLE, screen="mouse_settings",
                                       detail="raw mouse motion unsupported on this platform: the option is not listed"))
        else:
            check("raw_input", profile.raw_input, "mouse_settings", "mouse_settings.raw_input")
        check("mouse_sensitivity", profile.mouse_sensitivity, "mouse_settings", "mouse_settings.sensitivity", compare="float")
        check("subtitles", profile.subtitles, "sound", "sound.subtitles")
        # window size from the captured game image
        want = (profile.window_width, profile.window_height)
        if not sizes:
            checks.append(SettingCheck(name="window_size", expected=want, status=CheckStatus.UNREAD))
        else:
            size = sizes.pop() if len(sizes) == 1 else None
            checks.append(SettingCheck(name="window_size", expected=want, observed=size, status=CheckStatus.MATCH if size == want else CheckStatus.MISMATCH, detail="" if size is not None else "the game image changed size between screens"))
        # language: the labels must render in the table perception reads (the jar's en_us.json)
        rec = sum(r.labels_recognised for r in reads)
        tot = sum(r.labels_total for r in reads)
        if tot < 3:
            lang_status, detail = CheckStatus.UNREAD, "too few labels read"
        elif rec / tot >= 0.8:
            lang_status, detail = (CheckStatus.MATCH if profile.language == "en_us" else CheckStatus.MISMATCH), f"{rec}/{tot} labels in the en_us table"
        elif rec / tot <= 0.3:
            lang_status, detail = CheckStatus.MISMATCH, f"only {rec}/{tot} labels in the en_us table: another language is selected"
        else:
            lang_status, detail = CheckStatus.UNREAD, f"{rec}/{tot} labels recognised: inconclusive"
        checks.append(SettingCheck(name="language", expected=profile.language, observed="en_us" if lang_status is CheckStatus.MATCH else None, status=lang_status, detail=detail))
        why = {
            "f3_open": "the debug screen is verified in game by the overlay reader (F3 lines present)",
            "pause_on_lost_focus": "only toggled by F3+P (denied in ruleset runs); not shown on any options screen",
            "key_bindings": "the key list scrolls and is not parsed; non-default bindings must be declared and are trusted",
            "advanced_tooltips": "only toggled by F3+H; verified from options.txt by the operator preflight (rsg settings verify)",
            "smooth_camera_unbound": "a key binding (the key list is not parsed); verified from options.txt by the operator preflight",
            "tutorial_step": "not shown on any options screen; verified from options.txt by the operator preflight",
            "force_unicode_font": "on the Language screen (ruleset-denied, never opened); verified from options.txt by the operator preflight",
            "reduced_debug_info": "on the Chat Settings screen (not walked); the F3 reader sees coordinates only when it is off",
        }
        for name, detail in why.items():
            checks.append(SettingCheck(name=name, expected=getattr(profile, name), status=CheckStatus.NOT_CHECKABLE, detail=detail))
        return SettingsVerification(
            profile_key=profile.calibration_key(),
            checks=tuple(checks),
            screens_read=tuple(r.menu for r in reads if r.menu),
            labels_recognised=rec,
            labels_total=tot,
        )
