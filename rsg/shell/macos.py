"""Lazy access to the macOS frameworks (pyobjc Quartz, AppKit, ApplicationServices).

Nothing here is imported at module load, so the shell imports on every platform and in
tests. Each accessor raises ``NotConfigured`` with an instruction when the platform or the
framework is missing. The permission probes are side-effect free (``CGPreflight*`` never
prompts); :func:`request_screen_capture_access` is the one call that may show the system
prompt and is only used by ``rsg doctor --request``.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType
from typing import Any

from rsg.core.errors import NotConfigured

COMPONENT = "shell.macos"
ENABLE_DOC = "docs/ENABLING.md#os-permissions"


def is_macos() -> bool:
    return sys.platform == "darwin"


def require_macos(component: str = COMPONENT) -> None:
    if not is_macos():
        raise NotConfigured(
            component,
            "the pixel shell drives a macOS client (Quartz capture and input); run on macOS or inject fake backends",
            doc=ENABLE_DOC,
        )


def _framework(name: str, component: str) -> ModuleType:
    require_macos(component)
    try:
        return importlib.import_module(name)
    except ImportError as exc:  # pyobjc missing from the venv
        raise NotConfigured(component, f"install pyobjc ({name}): pip install pyobjc-framework-Quartz pyobjc-framework-Cocoa", doc=ENABLE_DOC) from exc


def quartz(component: str = COMPONENT) -> Any:
    return _framework("Quartz", component)


def appkit(component: str = COMPONENT) -> Any:
    return _framework("AppKit", component)


def application_services(component: str = COMPONENT) -> Any:
    return _framework("ApplicationServices", component)


def screen_capture_preflight() -> bool | None:
    """``CGPreflightScreenCaptureAccess()``; None when the platform or API is missing."""
    if not is_macos():
        return None
    try:
        q = quartz()
    except NotConfigured:
        return None
    fn = getattr(q, "CGPreflightScreenCaptureAccess", None)
    if fn is None:  # macOS < 10.15 has no Screen Recording permission
        return True
    return bool(fn())


def accessibility_trusted() -> bool | None:
    """``AXIsProcessTrusted()``; None when the platform or API is missing."""
    if not is_macos():
        return None
    try:
        ax = application_services()
    except NotConfigured:
        return None
    fn = getattr(ax, "AXIsProcessTrusted", None)
    if fn is None:
        return None
    return bool(fn())


def request_screen_capture_access() -> bool | None:
    """``CGRequestScreenCaptureAccess()``: may show the system prompt (doctor ``--request`` only)."""
    if not is_macos():
        return None
    q = quartz()
    fn = getattr(q, "CGRequestScreenCaptureAccess", None)
    return None if fn is None else bool(fn())


__all__ = [
    "accessibility_trusted",
    "appkit",
    "application_services",
    "is_macos",
    "quartz",
    "request_screen_capture_access",
    "require_macos",
    "screen_capture_preflight",
]
