"""M07 PixelBody: the real 1.16.1 client through screen capture and OS keyboard / mouse.

Entry point (``rsg.core.registry``)::

    build_pixel_body(settings, ruleset, clock, bus) -> ComposedBody   (a PixelBody)

The only body allowed in ruleset runs. It is a :class:`~rsg.core.body.ComposedBody` of

* the frame source :class:`~rsg.shell.capture.ScreenCapture` (mss, exactly one game window),
* the pixel perception sources: overlay (M03: F3, pie chart, subtitles, chat, boss bar,
  death), HUD and screen (M04), detections / hazards / eye track (M05, classical CV plus the
  learned detector when configured), and the optional audio source,
* the :class:`~rsg.bodies.pixel.actuator.PixelActuator` over the
  :class:`~rsg.shell.input.InputController` (focus check per batch, denylist, max hold,
  release on exception, kill switch).

Capabilities: ``aim_at_screen`` (only with an input backend that can turn a captured camera),
``can_pause`` with ``pause_variants`` = {ESC_MENU} plus F3_ESC
once validation fact V20 is validated (and in VALIDATION mode, where V20 is measured), a
real GUI cursor, the recipe book, and every chord the ruleset policy allows. No exact ticks
(the clock integrates unpaused wall time), never synchronous stepping.

Everything external fails closed: off macOS, without the Screen Recording / Accessibility
permissions or without the client jar, building raises ``NotConfigured``; looking or aiming
without a calibrated aim gain raises ``NotConfigured`` (see :mod:`rsg.bodies.pixel.aim`).
A ruleset run refuses ``input.require_focus: false`` and the pynput fallback backend; outside
ruleset runs the focus check may only be disabled with an injected (test or tool) backend,
never with the real OS input stream.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Sequence

from rsg.core.body import BodyCapabilities, BodyKind, ObservationSource
from rsg.core.clock import GameClock, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation, FactNotFound, RulesetViolation
from rsg.core.events import EventBus
from rsg.core.input_policy import PAUSE_ONLY_CHORDS, Chord, InputPolicy
from rsg.core.knowledge import FactBase, FactStatus
from rsg.core.latency import LatencyMonitor
from rsg.core.observation import ObsChannel
from rsg.core.provenance import PIXEL_PROVENANCES
from rsg.core.registry import check_body_allowed
from rsg.core.ruleset import Channel, Ruleset, RunMode
from rsg.shell.capture import Grabber, MssGrabber, ScreenCapture, game_window_from_settings
from rsg.shell.input import FocusGuard, FocusProbe, InputBackend, InputController, QuartzFocusProbe, make_backend
from rsg.shell.keys import KeyMap, PhysicalDenylist
from rsg.shell.killswitch import HotkeyListener, KillSwitch, PynputHotkeyListener
from rsg.shell.pause import FreezeTuning, FrozenFrameConfirmer, PauseKeys
from rsg.shell.window import GameWindow, WindowLister

from .actuator import PixelActuator, PixelTuning
from .aim import AimGain, AimGainStore, gain_from_facts
from .body import PixelBody
from .events import REASON_NAMESPACE
from .view import PixelView

COMPONENT = "body_pixel"
V20_FACT = "validation.pause_frame_f3esc"


def pause_variants_for(ruleset: Ruleset, facts: FactBase | None) -> frozenset[PauseVariant]:
    """{ESC_MENU} (+ F3_ESC once V20 is validated, or in VALIDATION mode); empty in the realtime tier."""
    if not ruleset.pauses_allowed:
        return frozenset()
    variants = {PauseVariant.ESC_MENU}
    validated = False
    if facts is not None:
        try:
            validated = facts.effective_status(V20_FACT) is FactStatus.VALIDATED
        except FactNotFound:
            validated = False
    if validated or ruleset.mode is RunMode.VALIDATION:
        variants.add(PauseVariant.F3_ESC)
    return frozenset(variants)


def allowed_chords(policy: InputPolicy) -> frozenset[Chord]:
    """Every chord the body may press: all but the pause chords and (when enforced) the denied ones."""
    out = {c for c in Chord if c not in PAUSE_ONLY_CHORDS}
    if policy.enforce:
        out -= set(policy.denied_chords)
    return frozenset(out)


def pixel_capabilities(channels: frozenset[ObsChannel], policy: InputPolicy, variants: frozenset[PauseVariant], *, can_turn: bool = True) -> BodyCapabilities:
    """The PixelBody's capabilities; ``can_turn`` is False for a backend without camera turns."""
    return BodyCapabilities(
        kind=BodyKind.PIXEL,
        channels=channels,
        has_frames=True,
        has_audio=ObsChannel.AUDIO in channels,
        aim_at_screen=can_turn,
        can_pause=bool(variants),
        pause_variants=variants,
        exact_ticks=False,
        sync_stepping=False,
        real_cursor_gui=True,
        recipe_book=True,
        chords=allowed_chords(policy),
        max_actions_per_tick=1,
    )


def colour_calibration(settings: Settings, machine_id: str) -> dict[str, Any] | None:
    """Optional detector colour models (``ColourBook.from_mapping`` format) for this machine."""
    p = Path(settings.paths.calibration_dir) / machine_id / "pixel" / "colours.json"
    if not p.is_file():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def default_pixel_sources(settings: Settings, facts: FactBase, bus: EventBus, machine_id: str) -> list[ObservationSource]:
    """Overlay (M03) + HUD / screen (M04) + detector (M05) + optional audio. NotConfigured without the jar."""
    from rsg.core.assets import JarAssetSource
    from rsg.perception.detector.sources import build_detector_sources
    from rsg.perception.hud.factory import hud_gui_sources_from_settings
    from rsg.perception.overlay.factory import overlay_sources_from_settings
    from rsg.shell.audio import audio_source_from_settings

    sources: list[ObservationSource] = list(overlay_sources_from_settings(settings, facts=facts, machine_id=machine_id))
    sources += list(hud_gui_sources_from_settings(settings, facts=facts, machine_id=machine_id))
    assets = JarAssetSource(settings.paths.client_jar_path)
    sources += list(
        build_detector_sources(settings, facts, assets=assets, calibration_colours=colour_calibration(settings, machine_id), publish=bus.publish).all()
    )
    if settings.audio.enabled:
        sources.append(audio_source_from_settings(settings, machine_id=machine_id))
    return sources


def _recipe_items(sources: Sequence[ObservationSource]) -> set[str]:
    for s in sources:
        lib = getattr(getattr(s, "ctx", None), "library", None)
        if lib is not None and hasattr(lib, "items"):
            return set(lib.items())
    return set()


def require_os_permissions() -> None:
    """NotConfigured unless macOS grants Screen Recording and Accessibility to this process."""
    from .doctor import require_permissions

    require_permissions()


def build_pixel_body(
    settings: Settings,
    ruleset: Ruleset,
    clock: GameClock,
    bus: EventBus,
    *,
    facts: FactBase | None = None,
    sources: Sequence[ObservationSource] | None = None,
    backend: InputBackend | None = None,
    lister: WindowLister | None = None,
    window: GameWindow | None = None,
    focus_probe: FocusProbe | None = None,
    grabber: Grabber | None = None,
    hotkey_listener: HotkeyListener | None = None,
    latency: LatencyMonitor | None = None,
    machine_id: str | None = None,
    aim_gain: AimGain | None = None,
    tuning: PixelTuning | None = None,
    freeze_tuning: FreezeTuning | None = None,
    known_widgets: frozenset[str] | None = None,
    sleep: Callable[[float], Any] | None = None,
) -> PixelBody:
    """The PixelBody for ``settings`` under ``ruleset``.

    Injection points (``sources``, ``backend``, ``lister``/``window``, ``focus_probe``,
    ``grabber``, ``hotkey_listener``) exist for tests and tools; a run passes none of them and
    gets Quartz / mss / pynput and the perception modules' sources.
    """
    check_body_allowed("pixel", ruleset)
    ruleset.require(Channel.FRAME)
    ruleset.require(Channel.INPUT_OS)
    injected_os = backend is not None and grabber is not None and (lister is not None or window is not None) and focus_probe is not None
    if not injected_os:
        require_os_permissions()
    facts = facts if facts is not None else FactBase.load_core()
    if machine_id is None:
        from rsg.perception.calibration.store import default_machine_id

        machine_id = default_machine_id()

    srcs = list(sources) if sources is not None else default_pixel_sources(settings, facts, bus, machine_id)
    for s in srcs:
        if s.provenance not in PIXEL_PROVENANCES:
            raise ContractViolation(f"pixel body source {s.source_id} has provenance {s.provenance.value}, not a pixel one")

    win = window or game_window_from_settings(settings, ruleset=ruleset, lister=lister)
    keymap = KeyMap.from_profile(settings.client)
    policy = InputPolicy.for_ruleset(ruleset)
    denylist = PhysicalDenylist.build(policy, keymap)
    require_focus = settings.input.require_focus
    if not require_focus:
        if ruleset.mode.is_ruleset:
            raise RulesetViolation("input.require_focus: false is refused in ruleset runs (the spec requires a focus check before every event batch)")
        if backend is None:
            raise RulesetViolation("input.require_focus: false would inject into whatever application is frontmost; it is only honoured with an injected test/tool backend")
    focus = FocusGuard(focus_probe or QuartzFocusProbe(), win, require=require_focus)
    controller = InputController(
        backend if backend is not None else make_backend(allow_fallback=not ruleset.mode.is_ruleset),
        denylist=denylist,
        focus=focus,
        max_hold_s=settings.input.max_key_hold_s,
        latency=latency,
        publish=bus.publish,
    )
    gui_scale = settings.client.gui_scale if settings.client.gui_scale > 0 else None
    sneak_key = keymap.physical("sneak")
    from .actuator import MOVEMENT_FIELDS

    movement_keys = frozenset(keymap.physical(f) for f in MOVEMENT_FIELDS if f not in ("sneak", "sprint"))
    view = PixelView(
        fov_deg=float(settings.client.fov_normal),
        gui_scale=gui_scale,
        sneaking=lambda: sneak_key in controller.held,
        moving=lambda: bool(movement_keys & controller.held),
        turn_latency_s=(tuning or PixelTuning()).turn_settle_s,
    )
    capture = ScreenCapture(win, grabber if grabber is not None else MssGrabber(), clock=clock, latency=latency, gui_scale=gui_scale)

    gain = aim_gain or AimGainStore.from_settings(settings, machine_id).load(settings.client) or gain_from_facts(facts, settings.client.mouse_sensitivity)
    channels = frozenset(s.channel for s in srcs)
    from rsg.perception.gui.widgets import known_widgets as gui_known_widgets

    known = known_widgets if known_widgets is not None else gui_known_widgets(recipe_items=_recipe_items(srcs))
    actuator_kw: dict[str, Any] = {}
    if sleep is not None:
        actuator_kw["sleep"] = sleep
    actuator = PixelActuator(
        controller=controller,
        keymap=keymap,
        window=win,
        view=view,
        policy=policy,
        pause_keys=PauseKeys(controller, keymap),
        gain=gain,
        tuning=tuning,
        has_screen_channel=ObsChannel.SCREEN in channels,
        known_widgets=known,
        **actuator_kw,
    )
    variants = pause_variants_for(ruleset, facts)
    kill = KillSwitch(
        controller,
        hotkey=settings.input.kill_switch_hotkey,
        publish=bus.publish,
        listener=hotkey_listener if hotkey_listener is not None else PynputHotkeyListener(),
    )
    body_kw: dict[str, Any] = {}
    if sleep is not None:
        body_kw["sleep"] = sleep
    return PixelBody(
        capabilities=pixel_capabilities(channels, policy, variants, can_turn=controller.supports_relative_motion),
        actuator=actuator,
        sources=srcs,
        clock=clock,
        frame_source=capture,
        window=win,
        controller=controller,
        view=view,
        confirmer=FrozenFrameConfirmer(freeze_tuning),
        kill_switch=kill,
        input_policy=policy,
        known_widgets=known,
        publish=bus.publish,
        **body_kw,
    )


__all__ = [
    "COMPONENT",
    "PixelActuator",
    "PixelBody",
    "PixelTuning",
    "PixelView",
    "REASON_NAMESPACE",
    "allowed_chords",
    "build_pixel_body",
    "default_pixel_sources",
    "pause_variants_for",
    "pixel_capabilities",
    "require_os_permissions",
]
