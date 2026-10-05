"""Client settings through the options widgets: ``set_fov``.

FOV 30 is used for eye alignment and entity-counter sweeps; the normal FOV otherwise. The
options screen is behind the pause menu, so this only works in the pause tier with the Esc
menu variant (F3+Esc has no menu). The pause is taken through the PauseController (reason
OTHER) and resumed afterwards, so it is accounted like every other pause. When the world is
already paused (by the supervisor, an alarm or a motor step) the menu is used as it is and
the pause is left to its owner: set_fov resumes only a pause it took itself.
The slider range comes from the ``options.fov_range`` fact.

Verification: the FOV value is confirmed only when perception publishes it
(``Observation.extras["perception.fov_detected"]``, from the options-screen read of
``rsg.perception.gui.settings_check`` or a frame measurement). Without that reading the
result is ``ok`` with no evidence, which the outcome mapping turns into UNVERIFIED.
"""

from __future__ import annotations

from rsg.core.clock import PauseReason, PauseVariant
from rsg.core.errors import Unavailable
from rsg.core.evidence import EvidenceKind

from ..context import MotorContext, fail
from ..result import MotorResult
from ..sense import FOV_EXTRA_KEY

OPTIONS_WIDGET = "pause_menu.options"
FOV_WIDGET_PREFIX = "options.fov."
DONE_WIDGET = "options.done"


def fov_widget(value: int) -> str:
    return f"{FOV_WIDGET_PREFIX}{int(value)}"


async def set_fov(mc: MotorContext, value: int) -> MotorResult:
    """Set the FOV slider to ``value`` through Esc -> Options -> FOV -> Done -> resume."""
    lo, hi = mc.facts.fov_range()
    if not lo <= int(value) <= hi:
        raise fail("motor.fov_out_of_range", f"FOV {value} is outside the slider range {lo}..{hi}")
    if not mc.pause_tier:
        raise fail("motor.realtime_no_menu", "the options menu pauses the game; not in the realtime tier")
    if mc.ctx.pause.variant is not PauseVariant.ESC_MENU:
        raise fail("motor.menu_unavailable", f"pause variant {mc.ctx.pause.variant.value} has no menu")
    mc.check_cancel()
    was_paused = mc.ctx.clock.paused
    if not was_paused:
        await mc.release()
        try:
            await mc.ctx.pause.pause(PauseReason.OTHER)
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", str(exc)) from exc
    failed: str | None = None
    try:
        for wid in (OPTIONS_WIDGET, fov_widget(value), DONE_WIDGET):
            r = await mc.body.click_widget(wid)
            if not r.ok:
                failed = f"{wid}: {r.reason}"
                break
    finally:
        if not was_paused:  # never end a pause another owner took (its ClockAccountant record is theirs)
            try:
                await mc.ctx.pause.resume()
            except Unavailable as exc:
                raise fail("motor.pause_unconfirmed", str(exc)) from exc
    if failed is not None:
        raise fail("motor.widget_failed", failed)
    s = await mc.snap()
    seen = s.fov()
    if seen is None:
        return MotorResult(ok=True, reason="core.ok", detail=f"FOV {value} requested; no FOV reading to confirm it", data={"fov_requested": int(value), "fov_verified": False})
    if abs(seen - value) > 0.5:
        raise fail("motor.fov_unverified", f"FOV reads {seen:g}, requested {value}")
    r = s.obs.extras[FOV_EXTRA_KEY]
    from rsg.core.evidence import Evidence

    ev = Evidence(kind=EvidenceKind.READING, provenance=r.provenance, stamp=r.stamp, source=r.source, summary=f"FOV reads {seen:g}", after=seen)
    return MotorResult.success([ev], data={"fov_requested": int(value), "fov_verified": True})
