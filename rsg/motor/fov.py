"""The FOV in force: which client profile is active, what ``set_fov`` last left, and label parsing.

Every pixel -> angle conversion (aim at a detection, the eye residual, the vision spotter's
world directions, sweeps) needs the vertical FOV actually rendered. Sources, best first:

1. perception's published reading (``Observation.extras["perception.fov_detected"]``);
2. the value the last verified ``set_fov`` left (:class:`FovState`, shared by every skill call
   of a run through ``SkillContext.extras["fov_state"]``; the runner injects one);
3. ``MotorConfig.fov_deg`` (a test or tool override);
4. the active client profile's ``fov_normal`` (``SkillContext.extras["client_profile"]``, the
   run's :class:`~rsg.core.config.ClientSettingsProfile`; the class default otherwise).

Sprinting and a drawn bow scale the rendered FOV in 1.16.1 (there is no "FOV Effects" option
before 1.16.2); the pixel actuator refuses to aim by pixels while either is held.

:func:`fov_from_label` reads the Options screen's FOV slider label (``ScreenState.values``):
digits, or the language table's ``options.fov.min`` (70, "Normal") / ``options.fov.max``
(110, "Quake Pro") words. Without a language table only digits are read.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator

from rsg.core.config import ClientSettingsProfile

if TYPE_CHECKING:  # pragma: no cover
    from .context import MotorContext
    from .sense import Snapshot

CLIENT_PROFILE_EXTRA = "client_profile"
FOV_STATE_EXTRA = "fov_state"
FOV_WIDGET = "options.fov"
FOV_MIN_LABEL_VALUE = 70  # "options.fov.min" is shown at FOV 70 (Option.FOV display)
FOV_MAX_LABEL_VALUE = 110  # "options.fov.max" at the slider maximum


@dataclass
class FovState:
    """The FOV the run's own ``set_fov`` calls left in force (None: never changed this run)."""

    in_force: float | None = None
    verified: bool = False
    history: list[tuple[float, bool]] = field(default_factory=list)

    def set(self, value: float, verified: bool) -> None:
        self.in_force = float(value)
        self.verified = bool(verified)
        self.history.append((float(value), bool(verified)))


def client_profile(mc: "MotorContext | None") -> ClientSettingsProfile:
    """The run's client profile (``extras["client_profile"]``), else the class default."""
    if mc is not None:
        p = mc.ctx.extras.get(CLIENT_PROFILE_EXTRA)
        if isinstance(p, ClientSettingsProfile):
            return p
    return ClientSettingsProfile()


def fov_state(mc: "MotorContext") -> FovState:
    st = mc.ctx.extras.get(FOV_STATE_EXTRA)
    if not isinstance(st, FovState):
        st = FovState()
        mc.ctx.extras[FOV_STATE_EXTRA] = st
    return st


def fov_in_force(mc: "MotorContext", snap: "Snapshot | None" = None) -> float:
    """Vertical FOV in degrees (see the module docstring for the order of sources)."""
    if snap is not None:
        f = snap.fov()
        if f is not None:
            return f
    st = mc.ctx.extras.get(FOV_STATE_EXTRA)
    if isinstance(st, FovState) and st.in_force is not None:
        return st.in_force
    if mc.config.fov_deg is not None:
        return float(mc.config.fov_deg)
    return float(client_profile(mc).fov_normal)


def declare(mc: "MotorContext", value: float, *, verified: bool) -> None:
    """Record the FOV now in force and tell the body (the pixel body stamps it into every frame's
    ``perception.fov_deg`` hint, which the detector and the vision spotter project with)."""
    fov_state(mc).set(value, verified)
    for target in (mc.body, _raw_body(mc.body)):
        fn = getattr(target, "declare_fov", None)
        if callable(fn):
            try:
                fn(float(value))
            except ValueError:
                pass
            return


def _raw_body(body: Any) -> Any:
    lease = getattr(body, "_lease", None)
    lock = getattr(lease, "_lock", None)
    return getattr(lock, "raw_body", None)


def fov_from_label(text: str | None, lexicon: Any = None) -> int | None:
    """The FOV shown by the slider's value label, or None when it cannot be read."""
    if text is None:
        return None
    t = text.strip()
    if t.lstrip("-").isdigit():
        return int(t)
    if lexicon is None:
        return None
    from rsg.perception.text.lexicon import normalise

    for key, value in (("options.fov.min", FOV_MIN_LABEL_VALUE), ("options.fov.max", FOV_MAX_LABEL_VALUE)):
        word = lexicon.get(key)
        if word is not None and normalise(word) == normalise(t):
            return value
    return None


def lexicon_of(mc: "MotorContext") -> Any:
    return mc.ctx.extras.get("lang")


@asynccontextmanager
async def fov_for(mc: "MotorContext", value: int, *, restore: int | None = None) -> AsyncIterator[dict[str, Any]]:
    """Set the FOV for a block and restore it afterwards (``restore`` defaults to what was in
    force before: the last ``set_fov`` result, else the profile's ``fov_normal``). Yields a dict
    with the set result (``verified``) and, after the block, the restore result."""
    from .primitives.settings import set_fov

    before = int(round(fov_in_force(mc))) if restore is None else int(restore)
    info: dict[str, Any] = {"requested": int(value), "restore_to": before}
    if before == int(value):
        info["skipped"] = True
        yield info
        return
    r = await set_fov(mc, int(value))
    info["verified"] = bool(r.data.get("fov_verified")) if r.ok else False
    try:
        yield info
    finally:
        from .context import MotorAbort

        try:
            back = await set_fov(mc, before)
            info["restored"] = back.ok
            info["restore_verified"] = bool(back.data.get("fov_verified"))
        except MotorAbort as exc:  # the block's own result must not be masked by the restore
            info["restored"] = False
            info["restore_reason"] = exc.result.reason


__all__ = [
    "CLIENT_PROFILE_EXTRA",
    "FOV_STATE_EXTRA",
    "FovState",
    "client_profile",
    "declare",
    "fov_for",
    "fov_from_label",
    "fov_in_force",
    "fov_state",
]
