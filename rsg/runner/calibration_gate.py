"""Per-profile calibration before the first attempt: detect what is missing for the ACTIVE client
profile and measure it automatically.

Calibration records are keyed by ``(machine id, ClientSettingsProfile.calibration_key())``, so a
profile change (FOV 70 -> 110, the text-background options, practice vs ruleset) starts with no
records. :func:`calibration_status` reports, for the active profile:

* ``aim_gain``  ``calibrated`` / ``provisional`` / ``missing``
  (``<calibration_dir>/<machine>/pixel/aim_gain_<key>.json``);
* ``overlay``   ``measured`` / ``default`` (``<calibration_dir>/<machine>/<key>.json``: the
  glyph geometry probe and the overlay layout);
* ``hud_gui``   ``validated`` / ``saved`` / ``default`` (``.../hud_gui/<key>.json``).

:func:`ensure_profile_calibration` (pixel body, in a loaded world, F3 open, world RUNNING: the
camera only turns in game) then runs what is missing:

1. **aim gain from F3 deltas** (:func:`rsg.bodies.pixel.aim.calibrate_aim_gain`: known counts,
   the F3 facing read after each, a through-origin fit with a linearity check), stored for the
   profile and installed on the actuator;
2. **layout validation**: :func:`~rsg.perception.calibration.probe.probe_glyph_geometry` on a live
   frame must decode the F3 first line bit-exactly at the profile's GUI scale; with an oracle
   sample (practice instance) the parsed F3 position and facing must agree with it. The measured
   result is saved as the profile's overlay record (font page pinned, geometry left adaptive;
   its layout follows the profile's text-background options:
   ``rsg.perception.calibration.store.layout_for_profile``).

The HUD/GUI layout record is reported, never invented: it becomes "validated" only through
practice-mod evidence (``HudGuiCalibration.validated_refs``).

Used by the segment director before the first attempt (``rsg.live``) and by ``run_agent``'s
pixel self-test for ruleset runs (``calibrate_aim`` when the gain is missing).
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable, Literal, Mapping

from rsg.core.config import ClientSettingsProfile, Settings

__all__ = ["CalibrationGateError", "ProfileCalibration", "calibration_status", "derive_render_variant", "ensure_profile_calibration", "render_siblings"]


class CalibrationGateError(RuntimeError):
    """The active profile's calibration is missing and could not be measured."""


@dataclass
class ProfileCalibration:
    machine_id: str
    profile_key: str
    aim_gain: Literal["calibrated", "provisional", "missing"]
    overlay: Literal["measured", "default"]
    hud_gui: Literal["validated", "saved", "default"]
    paths: dict[str, str] = field(default_factory=dict)

    @property
    def needs_aim(self) -> bool:
        return self.aim_gain != "calibrated"

    @property
    def needs_layout(self) -> bool:
        return self.overlay != "measured"

    @property
    def complete(self) -> bool:
        return not (self.needs_aim or self.needs_layout)

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "complete": self.complete}


def calibration_status(settings: Settings, machine_id: str | None = None, profile: ClientSettingsProfile | None = None) -> ProfileCalibration:
    from rsg.bodies.pixel.aim import AimGain, AimGainStore
    from rsg.perception.calibration.store import CalibrationStore, default_machine_id
    from rsg.perception.hud.calibration import HudGuiCalibrationStore

    mid = machine_id or default_machine_id()
    prof = profile or settings.client
    aim_store = AimGainStore.from_settings(settings, mid)
    aim_path = aim_store.path_for(prof)
    aim: Literal["calibrated", "provisional", "missing"] = "missing"
    if aim_path.is_file():
        try:
            g = AimGain.model_validate_json(aim_path.read_text(encoding="utf-8"))
            aim = "provisional" if g.provisional else "calibrated"
        except ValueError:
            aim = "missing"
    ov_store = CalibrationStore.from_settings(settings, mid)
    hud_store = HudGuiCalibrationStore.from_settings(settings, mid)
    hud: Literal["validated", "saved", "default"] = "default"
    if hud_store.path_for(prof).is_file():
        try:
            hud = "validated" if hud_store.load(prof).layout_validated else "saved"
        except ValueError:
            hud = "default"
    return ProfileCalibration(
        machine_id=mid,
        profile_key=prof.calibration_key(),
        aim_gain=aim,
        overlay="measured" if ov_store.exists(prof) else "default",
        hud_gui=hud,
        paths={"aim_gain": str(aim_path), "overlay": str(ov_store.path_for(prof)), "hud_gui": str(hud_store.path_for(prof))},
    )


def render_siblings(profile: ClientSettingsProfile) -> list[ClientSettingsProfile]:
    """``profile`` with each preset's render-cost values (:data:`rsg.core.config.RENDER_COST_FIELDS`),
    other keys first-come, its own key excluded: the profiles whose records ``profile`` may reuse."""
    from rsg.core.config import CLIENT_PROFILE_PRESETS

    own = profile.calibration_key()
    out: list[ClientSettingsProfile] = []
    seen = {own}
    for preset in CLIENT_PROFILE_PRESETS.values():
        sib = profile.render_sibling(**preset.render_cost())
        k = sib.calibration_key()
        if k not in seen:
            seen.add(k)
            out.append(sib)
    return out


def derive_render_variant(settings: Settings, machine_id: str | None = None, profile: ClientSettingsProfile | None = None) -> list[dict[str, Any]]:
    """Copy the records the active profile lacks from a render sibling that has them.

    Render distance, max fps, entity distance and particles change neither the aim gain (counts per
    degree: mouse sensitivity, raw input, the OS) nor the overlay / HUD-GUI layout (GUI scale, window
    size, fonts, text backgrounds), so a ``practice_lean`` profile reuses ``practice``'s calibrated
    records under its own key instead of measuring them live. Only CALIBRATED aim gains, MEASURED
    overlay records and SAVED HUD/GUI records are copied; the copy names its source. Idempotent."""
    import shutil

    from rsg.bodies.pixel.aim import AimGain, AimGainStore
    from rsg.perception.calibration.store import CalibrationStore, default_machine_id
    from rsg.perception.hud.calibration import HudGuiCalibration, HudGuiCalibrationStore

    mid = machine_id or default_machine_id()
    prof = profile or settings.client
    key = prof.calibration_key()
    status = calibration_status(settings, mid, prof)
    aim_store = AimGainStore.from_settings(settings, mid)
    ov_store = CalibrationStore.from_settings(settings, mid)
    hud_store = HudGuiCalibrationStore.from_settings(settings, mid)
    done: list[dict[str, Any]] = []
    for sib in render_siblings(prof):
        skey = sib.calibration_key()
        if status.aim_gain != "calibrated" and not any(d["record"] == "aim_gain" for d in done):
            g = aim_store.load(sib)
            if g is not None and not g.provisional:
                path = aim_store.save(g.model_copy(update={"profile_key": key}), prof)
                done.append({"record": "aim_gain", "from_key": skey, "to_key": key, "path": str(path)})
        if status.overlay != "measured" and not any(d["record"] == "overlay" for d in done) and ov_store.exists(sib):
            rec = ov_store.load(sib)
            note = (rec.notes + " " if rec.notes else "") + f"[derived from render sibling {skey}]"
            path = ov_store.save(rec.evolve(calibration_key=key, profile=prof.model_dump(mode="json"), notes=note))
            done.append({"record": "overlay", "from_key": skey, "to_key": key, "path": str(path)})
        if status.hud_gui == "default" and not any(d["record"] == "hud_gui" for d in done) and hud_store.path_for(sib).is_file():
            hrec: HudGuiCalibration = hud_store.load(sib)
            note = (hrec.notes + " " if hrec.notes else "") + f"[derived from render sibling {skey}]"
            path = hud_store.save(hrec.model_copy(update={"calibration_key": key, "notes": note}))
            if hud_store.icons_path(sib).is_file() and not hud_store.icons_path(prof).exists():
                shutil.copy2(hud_store.icons_path(sib), hud_store.icons_path(prof))
            done.append({"record": "hud_gui", "from_key": skey, "to_key": key, "path": str(path)})
    return done


OracleFacing = Callable[[], Awaitable[Mapping[str, Any] | None]]
"""Returns the oracle player record (``pos`` [x, y, z], ``yaw``, ``pitch``) or None; practice only."""


def _wrap(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


async def _calibrate_aim(body: Any, settings: Settings, mid: str, sleep: Callable[[float], Awaitable[Any]]) -> dict[str, Any]:
    from rsg.bodies.pixel.aim import AimGainStore, calibrate_aim_gain
    from rsg.core.observation import ObsChannel

    act = body.actuator
    settle = float(getattr(getattr(act, "tuning", None), "turn_settle_s", 0.08))

    async def facing() -> Any:
        await sleep(settle)
        obs = await body.observe(frozenset({ObsChannel.F3}))
        f3 = obs.f3.value_or_none()
        return f3.facing if f3 is not None else None

    gain = await calibrate_aim_gain(lambda dx, dy: act.turn_counts(dx, dy, name="calibration_gate.aim"), facing, profile_key=settings.client.calibration_key())
    path = AimGainStore.from_settings(settings, mid).save(gain, settings.client)
    act.gain = gain
    return {"action": "aim_gain", "path": str(path), "counts_per_degree_yaw": gain.counts_per_degree_yaw, "counts_per_degree_pitch": gain.counts_per_degree_pitch, "residual_deg": gain.residual_deg, "samples": gain.samples}


async def _validate_layout(body: Any, settings: Settings, mid: str, oracle: OracleFacing | None, *, pos_tol: float, angle_tol: float) -> dict[str, Any]:
    from rsg.core.observation import ObsChannel
    from rsg.perception.calibration.probe import probe_glyph_geometry
    from rsg.perception.calibration.store import CalibrationRecord, CalibrationStore, GlyphCalibration

    prof = settings.client
    src = body.source(ObsChannel.F3) if callable(getattr(body, "source", None)) else None
    ctx = getattr(src, "ctx", None)
    if ctx is None:
        raise CalibrationGateError("the body has no F3 overlay source (pixel perception) to validate the layout with")
    frame = await body.capture_source.grab()
    glyph = probe_glyph_geometry(frame, ctx.font, layout=ctx.layout.f3, dim=ctx.layout.pause_dim, check=ctx.first_line)
    if glyph is None:
        raise CalibrationGateError("the F3 first line does not decode on a live frame (is F3 open and the world loaded?)")
    if prof.gui_scale and glyph.gui_scale != prof.gui_scale:
        raise CalibrationGateError(f"the client draws at GUI scale {glyph.gui_scale}; the profile declares {prof.gui_scale} (apply the profile with the game closed)")
    out: dict[str, Any] = {"action": "layout", "gui_scale": glyph.gui_scale, "origin_px": [glyph.origin_x_px, glyph.origin_y_px]}
    if oracle is not None:
        obs = await body.observe(frozenset({ObsChannel.F3}))
        truth = await oracle()
        f3 = obs.f3.value_or_none()
        if truth is not None and f3 is not None:
            bad: dict[str, Any] = {}
            pos = truth.get("pos")
            if pos is not None and f3.xyz is not None:
                d = math.dist((f3.xyz.x, f3.xyz.y, f3.xyz.z), tuple(float(v) for v in pos))
                if d > pos_tol:
                    bad["xyz"] = [round(d, 3), pos_tol]
            if truth.get("yaw") is not None and f3.facing is not None:
                dy = abs(_wrap(float(f3.facing.yaw) - float(truth["yaw"])))
                if dy > angle_tol:
                    bad["yaw"] = [round(dy, 3), angle_tol]
            if truth.get("pitch") is not None and f3.facing is not None:
                dp = abs(float(f3.facing.pitch) - float(truth["pitch"]))
                if dp > angle_tol:
                    bad["pitch"] = [round(dp, 3), angle_tol]
            out["oracle_check"] = bad or "agrees"
            if bad:
                raise CalibrationGateError(f"the F3 parse disagrees with the oracle: {bad}")
    store = CalibrationStore.from_settings(settings, mid)
    # the geometry stays adaptive (a pinned glyph.gui_scale / origin would stop the per-frame
    # re-validation); the record pins the font page and documents the measurement
    note = (f"calibration_gate {time.strftime('%Y-%m-%dT%H:%M:%S')}: F3 first line decoded at GUI scale {glyph.gui_scale}, "
            f"origin ({glyph.origin_x_px}, {glyph.origin_y_px}) px" + (", agreed with the oracle" if out.get("oracle_check") == "agrees" else ""))
    rec = CalibrationRecord.default(mid, prof).evolve(glyph=GlyphCalibration(font_fingerprint=glyph.font_fingerprint), notes=note)
    out["path"] = str(store.save(rec))
    return out


async def ensure_profile_calibration(
    body: Any,
    settings: Settings,
    *,
    machine_id: str | None = None,
    oracle: OracleFacing | None = None,
    aim: bool = True,
    layout: bool = True,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    pos_tol: float = 0.05,  # F3 prints 3 decimals; the oracle sample follows the read by a few ms
    angle_tol: float = 0.15,  # F3 prints the facing to 0.1 degree
) -> dict[str, Any]:
    """Measure what the active profile is missing (see the module docstring). Returns a report
    ``{"profile_key", "before", "actions", "after"}``; raises :class:`CalibrationGateError` when a
    needed measurement fails (the attempt must not start on another profile's calibration)."""
    from rsg.perception.calibration.store import default_machine_id

    mid = machine_id or default_machine_id()
    derived = derive_render_variant(settings, mid)  # a render sibling's records (practice_lean <- practice): nothing to measure
    before = calibration_status(settings, mid)
    report: dict[str, Any] = {"profile_key": before.profile_key, "machine_id": mid, "before": before.as_dict(), "actions": [], "derived": derived}
    if layout and before.needs_layout:
        report["actions"].append(await _validate_layout(body, settings, mid, oracle, pos_tol=pos_tol, angle_tol=angle_tol))
    if aim and before.needs_aim:
        try:
            report["actions"].append(await _calibrate_aim(body, settings, mid, sleep))
        except Exception as exc:  # noqa: BLE001 - AimCalibrationError, NotConfigured, input errors
            raise CalibrationGateError(f"aim-gain calibration failed: {type(exc).__name__}: {exc}") from exc
    elif aim and (getattr(getattr(body, "actuator", None), "gain", None) is None or any(d["record"] == "aim_gain" for d in derived)):
        # no gain yet, or the body was built with the provisional facts gain before the derived one existed
        from rsg.bodies.pixel.aim import AimGainStore

        g = AimGainStore.from_settings(settings, mid).load(settings.client)
        if g is not None:
            body.actuator.gain = g
    report["after"] = calibration_status(settings, mid).as_dict()
    return report
