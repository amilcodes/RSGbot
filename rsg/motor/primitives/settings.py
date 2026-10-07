"""Client settings through the options widgets: ``set_fov``.

The profile's FOVs (:class:`~rsg.core.config.ClientSettingsProfile`): ``fov_normal`` 110 (Quake
Pro), ``fov_alignment`` 30 for eye alignment and entity-counter sweeps, ``fov_precise`` 70 for
precise aiming and distant-structure scans. The FOV slider is on the main Options screen, behind
the Esc menu, so this only works in the pause tier: the world is frozen the whole time (every
options screen is a pause screen), so the switch costs no IGT.

Procedure: Esc menu -> Options -> click the slider at the value's position
(``options.fov.<value>``: :mod:`rsg.perception.gui.sliders`; a click sets the value at once) ->
read the slider label back (``ScreenState.values["options.fov"]``) and click once more if it
shows another value -> Done -> resume.

Pauses: when the world is running, the pause is taken through the PauseController (reason
OTHER) WITH THE ESC MENU even where F3+Esc is the preferred variant (F3+Esc has no menu), and
resumed afterwards, so it is accounted like every other pause. When the world is already paused
(by the supervisor, an alarm, the operator or a motor step) the menu is used as it is, and the
pause is left to its owner; an existing F3+Esc pause has no menu and is refused
(``motor.menu_unavailable``). The slider range comes from the ``options.fov_range`` fact.

Verification: the slider label read on the Options screen (pixel bodies), or perception's
published FOV (``Observation.extras["perception.fov_detected"]``) after resuming. Without either
the result is ``ok`` with no evidence, which the outcome mapping turns into UNVERIFIED. A
verified (or at least requested) value is declared to the body and recorded in the run's
:class:`~rsg.motor.fov.FovState`, so later pixel -> angle conversions use it.
"""

from __future__ import annotations

from rsg.core.clock import PauseReason, PauseVariant
from rsg.core.errors import Unavailable
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.observation import ObsChannel, ScreenType

from .. import fov as F
from ..context import MotorContext, fail
from ..result import MotorResult
from ..sense import FOV_EXTRA_KEY

OPTIONS_WIDGET = "pause_menu.options"
FOV_WIDGET_PREFIX = "options.fov."
DONE_WIDGET = "options.done"
LABEL_ATTEMPTS = 2  # slider clicks before a label that still shows another value fails the call


def fov_widget(value: int) -> str:
    return f"{FOV_WIDGET_PREFIX}{int(value)}"


async def _click(mc: MotorContext, widget: str) -> str | None:
    r = await mc.body.click_widget(widget)
    return None if r.ok else f"{widget}: {r.reason}"


async def _label_fov(mc: MotorContext) -> tuple[int | None, object | None]:
    """(FOV shown by the slider label, the screen reading) on the Options screen, or (None, ...)."""
    s = await mc.snap()
    st = s.screen
    if st is None or F.FOV_WIDGET not in st.values:
        return None, None
    return F.fov_from_label(st.values.get(F.FOV_WIDGET), F.lexicon_of(mc)), s.reading(ObsChannel.SCREEN)


async def set_fov(mc: MotorContext, value: int) -> MotorResult:
    """Set the FOV slider to ``value`` through Esc -> Options -> FOV -> Done -> resume."""
    lo, hi = mc.facts.fov_range()
    if not lo <= int(value) <= hi:
        raise fail("motor.fov_out_of_range", f"FOV {value} is outside the slider range {lo}..{hi}")
    if not mc.pause_tier:
        raise fail("motor.realtime_no_menu", "the options menu pauses the game; not in the realtime tier")
    mc.check_cancel()
    was_paused = mc.ctx.clock.paused
    if was_paused:
        s0 = await mc.snap()
        if s0.screen_type is ScreenType.PAUSE_F3ESC or (s0.screen_type is None and mc.ctx.pause.variant is not PauseVariant.ESC_MENU):
            raise fail("motor.menu_unavailable", "the world is paused with F3+Esc (no menu); the pause belongs to its owner")
    else:
        await mc.release()
        try:
            if mc.ctx.pause.variant is PauseVariant.ESC_MENU:
                await mc.ctx.pause.pause(PauseReason.OTHER)
            else:
                await mc.ctx.pause.pause(PauseReason.OTHER, variant=PauseVariant.ESC_MENU)
        except TypeError as exc:  # a pause controller without per-pause variants
            raise fail("motor.menu_unavailable", f"pause variant {mc.ctx.pause.variant.value} has no menu") from exc
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", str(exc)) from exc
    failed: str | None = None
    label: int | None = None
    label_reading: object | None = None
    clicks = 0
    try:
        failed = await _click(mc, OPTIONS_WIDGET)
        while failed is None and clicks < LABEL_ATTEMPTS:
            failed = await _click(mc, fov_widget(value))
            clicks += 1
            if failed is not None:
                break
            label, label_reading = await _label_fov(mc)
            if label is None or label == int(value):
                break
        if failed is None:
            failed = await _click(mc, DONE_WIDGET)
    finally:
        if not was_paused:  # never end a pause another owner took (its ClockAccountant record is theirs)
            try:
                await mc.ctx.pause.resume()
            except Unavailable as exc:
                raise fail("motor.pause_unconfirmed", str(exc)) from exc
    if failed is not None:
        raise fail("motor.widget_failed", failed)
    data = {"fov_requested": int(value), "fov_verified": False, "slider_clicks": clicks}
    if label is not None:
        data["fov_label"] = label
        if label != int(value):
            F.declare(mc, float(label), verified=True)  # what the client really shows now
            raise fail("motor.fov_unverified", f"the FOV slider shows {label} after {clicks} clicks, requested {value}", data=data)
        F.declare(mc, float(value), verified=True)
        r = label_reading
        ev = Evidence(kind=EvidenceKind.READING, provenance=r.provenance, stamp=r.stamp, source=r.source, summary=f"FOV slider label reads {label}", after=float(label))  # type: ignore[attr-defined]
        return MotorResult.success([ev], data={**data, "fov_verified": True, "verified_by": "slider_label"})
    s = await mc.snap()
    seen = s.fov()
    if seen is None:
        F.declare(mc, float(value), verified=False)
        return MotorResult(ok=True, reason="core.ok", detail=f"FOV {value} requested; no FOV reading to confirm it", data=data)
    if abs(seen - value) > 0.5:
        F.declare(mc, float(seen), verified=True)
        raise fail("motor.fov_unverified", f"FOV reads {seen:g}, requested {value}")
    F.declare(mc, float(value), verified=True)
    rd = s.obs.extras[FOV_EXTRA_KEY]
    ev = Evidence(kind=EvidenceKind.READING, provenance=rd.provenance, stamp=rd.stamp, source=rd.source, summary=f"FOV reads {seen:g}", after=seen)
    return MotorResult.success([ev], data={**data, "fov_verified": True, "verified_by": "perception"})
