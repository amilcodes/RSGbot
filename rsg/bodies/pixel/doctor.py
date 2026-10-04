"""``rsg doctor`` checks for the PixelBody: OS permissions, the game window, capture, input.

macOS gates screen capture behind **Screen Recording** and event injection (and global
hotkeys) behind **Accessibility**, both granted per executable (the terminal or the python
running rsg) in System Settings > Privacy & Security. The probes are side-effect free
(``CGPreflightScreenCaptureAccess`` and ``AXIsProcessTrusted`` never prompt). Window titles
are only visible to processes with Screen Recording, so the window check runs after it.

:func:`doctor_checks` returns :class:`~rsg.core.availability.HealthReport`s;
:func:`require_permissions` raises ``NotConfigured`` with the instructions (the runner calls
it before building the body). Every probe is injectable (:class:`DoctorProbes`) so the
logic is tested without a window server.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, Unavailable
from rsg.shell.audio import audio_availability
from rsg.shell.killswitch import parse_hotkey
from rsg.shell.macos import accessibility_trusted, is_macos, quartz, screen_capture_preflight
from rsg.shell.window import PRACTICE_TITLE_MARKER, QuartzWindowLister, WindowFinder, WindowLister, content_geometry

from .aim import CALIBRATE_HINT, AimGainStore

DOC = "docs/ENABLING.md#os-permissions"
SCREEN_RECORDING_HINT = "System Settings > Privacy & Security > Screen Recording: enable the terminal / python that runs rsg, then restart it"
ACCESSIBILITY_HINT = "System Settings > Privacy & Security > Accessibility: enable the terminal / python that runs rsg, then restart it"


@untested("needs macOS; creates (does not post) a CGEvent unless post=True")
def quartz_event_probe(post: bool = False) -> bool:
    """Create a keyboard CGEvent; with ``post`` send F15 down / up (unbound in the client)."""
    q = quartz("shell.input")
    ev_down = q.CGEventCreateKeyboardEvent(None, 0x71, True)
    ev_up = q.CGEventCreateKeyboardEvent(None, 0x71, False)
    if ev_down is None or ev_up is None:
        return False
    if post:
        q.CGEventPost(q.kCGHIDEventTap, ev_down)
        q.CGEventPost(q.kCGHIDEventTap, ev_up)
    return True


@dataclass
class DoctorProbes:
    platform: Callable[[], bool] = is_macos
    screen_recording: Callable[[], bool | None] = screen_capture_preflight
    accessibility: Callable[[], bool | None] = accessibility_trusted
    lister: Callable[[], WindowLister] = QuartzWindowLister
    event: Callable[[bool], bool] = quartz_event_probe
    grab: Callable[[tuple[float, float, float, float]], np.ndarray] | None = None
    pynput_available: Callable[[], bool] | None = None


def _pynput_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("pynput") is not None


def _report(component: str, availability: Availability, detail: str = "", hint: str = "") -> HealthReport:
    return HealthReport(component=component, availability=availability, detail=detail, enable_hint=hint)


def permission_reports(probes: DoctorProbes | None = None) -> list[HealthReport]:
    p = probes or DoctorProbes()
    if not p.platform():
        return [_report("shell.platform", Availability.NOT_CONFIGURED, "the pixel shell drives a macOS client (Quartz capture and input)", "run rsg on macOS")]
    out = [_report("shell.platform", Availability.AVAILABLE, "macOS")]
    for comp, fn, hint, what in (
        ("shell.screen_recording", p.screen_recording, SCREEN_RECORDING_HINT, "frame capture and window titles"),
        ("shell.accessibility", p.accessibility, ACCESSIBILITY_HINT, "keyboard / mouse injection and the kill-switch hotkey"),
    ):
        try:
            v = fn()
        except Exception as exc:  # a broken framework install
            out.append(_report(comp, Availability.UNAVAILABLE, f"probe failed: {exc!r}", hint))
            continue
        if v is True:
            out.append(_report(comp, Availability.AVAILABLE, f"granted ({what})"))
        elif v is False:
            out.append(_report(comp, Availability.NOT_CONFIGURED, f"not granted: needed for {what}", hint))
        else:
            out.append(_report(comp, Availability.UNAVAILABLE, "the permission could not be queried (pyobjc missing?)", hint))
    return out


def require_permissions(probes: DoctorProbes | None = None) -> None:
    """NotConfigured listing every missing permission (with instructions)."""
    missing = [r for r in permission_reports(probes) if r.availability is not Availability.AVAILABLE]
    if missing:
        raise NotConfigured("shell.os_permissions", "; ".join(f"{r.component}: {r.detail} -> {r.enable_hint}" for r in missing), doc=DOC)


def doctor_checks(
    settings: Settings,
    *,
    probes: DoctorProbes | None = None,
    live: bool = False,
    post_test_event: bool = False,
    machine_id: str | None = None,
    ruleset_run: bool = True,
) -> list[HealthReport]:
    """Every PixelBody check for ``rsg doctor``. ``live`` grabs one frame of the game window."""
    p = probes or DoctorProbes()
    reports = permission_reports(p)
    perms_ok = all(r.availability is Availability.AVAILABLE for r in reports)
    screen_ok = any(r.component == "shell.screen_recording" and r.availability is Availability.AVAILABLE for r in reports)
    access_ok = any(r.component == "shell.accessibility" and r.availability is Availability.AVAILABLE for r in reports)

    # game window (titles need Screen Recording)
    geometry: Any = None
    if screen_ok:
        markers = (PRACTICE_TITLE_MARKER,) if ruleset_run else ()
        try:
            finder = WindowFinder(p.lister(), settings.input.window_title_regex, refuse_markers=markers)
            win = finder.find()
            geometry = content_geometry(win, settings.client)
            w, h = geometry.size_px
            ok_size = (w, h) == (settings.client.window_width, settings.client.window_height)
            reports.append(
                _report(
                    "shell.game_window",
                    Availability.AVAILABLE if ok_size else Availability.DEGRADED,
                    f"{win.title!r} pid {win.owner_pid}, content {w}x{h} px at scale {geometry.scale:g}"
                    + ("" if ok_size else f" (profile declares {settings.client.window_width}x{settings.client.window_height})"),
                )
            )
        except (Unavailable, NotConfigured) as exc:
            reports.append(_report("shell.game_window", Availability.UNAVAILABLE, str(exc), "start one 1.16.1 client whose title matches input.window_title_regex"))
        except Exception as exc:  # WindowRefused (practice mod) and friends
            reports.append(_report("shell.game_window", Availability.UNAVAILABLE, f"{type(exc).__name__}: {exc}", "remove the practice mod for ruleset runs"))
    else:
        reports.append(_report("shell.game_window", Availability.UNAVAILABLE, "skipped: window titles need Screen Recording"))

    if live and geometry is not None and p.grab is not None:
        try:
            px = p.grab(geometry.content_pt)
            uniform = int(px.max()) - int(px.min()) < 8 if px.size else True
            reports.append(_report("shell.test_capture", Availability.UNAVAILABLE if uniform else Availability.AVAILABLE, f"{px.shape[1]}x{px.shape[0]} frame" + (" is blank" if uniform else "")))
        except Exception as exc:
            reports.append(_report("shell.test_capture", Availability.UNAVAILABLE, repr(exc), SCREEN_RECORDING_HINT))

    if access_ok:
        try:
            made = p.event(post_test_event)
            reports.append(_report("shell.input_event", Availability.AVAILABLE if (made and post_test_event) else Availability.UNTESTED, "test key event " + ("posted" if post_test_event else "created (not posted)") if made else "event creation failed"))
        except Exception as exc:
            reports.append(_report("shell.input_event", Availability.UNAVAILABLE, repr(exc), ACCESSIBILITY_HINT))
    try:
        parse_hotkey(settings.input.kill_switch_hotkey)
        has_pynput = (p.pynput_available or _pynput_available)()
        if not has_pynput:
            reports.append(_report("shell.kill_switch", Availability.NOT_CONFIGURED, "pynput is not installed", "pip install pynput"))
        elif not access_ok:
            reports.append(_report("shell.kill_switch", Availability.NOT_CONFIGURED, f"{settings.input.kill_switch_hotkey} needs Accessibility", ACCESSIBILITY_HINT))
        else:
            reports.append(_report("shell.kill_switch", Availability.UNTESTED, f"hotkey {settings.input.kill_switch_hotkey}; press it once with the game focused to verify"))
    except ValueError as exc:
        reports.append(_report("shell.kill_switch", Availability.NOT_CONFIGURED, str(exc), "fix input.kill_switch_hotkey"))

    if machine_id is not None:
        gain = AimGainStore.from_settings(settings, machine_id).load(settings.client)
        reports.append(
            _report("body_pixel.aim_gain", Availability.AVAILABLE, f"{gain.counts_per_degree_yaw:.3f} counts/deg yaw") if gain is not None else _report("body_pixel.aim_gain", Availability.NOT_CONFIGURED, "no calibrated aim gain for this machine and profile", CALIBRATE_HINT)
        )
    reports.append(audio_availability(settings))
    if not perms_ok:
        reports.append(_report("body_pixel", Availability.NOT_CONFIGURED, "PixelBody capture / input blocked by missing permissions", DOC))
    return reports


__all__ = ["DoctorProbes", "doctor_checks", "permission_reports", "quartz_event_probe", "require_permissions"]
