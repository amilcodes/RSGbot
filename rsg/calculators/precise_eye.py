"""Precise eye bearings (exact yaw + sub-pixel sprite) and their effect on the stronghold fix.

Flag: OFF by default (``docs/BOT_ADVANTAGES.md`` item 1, ``docs/DECISIONS.md``).

A precise measurement is::

    bearing = world yaw of the ray through the eye ENTITY's pixel (:mod:`.eye_subpixel`)
              from a camera whose yaw is known EXACTLY (:mod:`.yaw_ledger`)

No crosshair alignment, no F3 rounding. Its honest 1-sigma (:func:`error_budget`) adds in
quadrature: the sprite registration (pixels times degrees per pixel), the viewport-centre
calibration, the FOV calibration times the eye's offset from the crosshair (centre the eye
first and this vanishes), the client's position quantisation of the eye (1/4096 block per
axis at the eye's distance) and the ledger's residual spread (uniform). The result feeds the
existing :class:`~rsg.calculators.triangulation.BayesianSolver` unchanged, through a
:class:`ThrowObservation` whose ``sigma_deg`` is that budget.

:func:`simulate_campaign` is the Monte Carlo behind the expected-error table in
``docs/BOT_ADVANTAGES.md``: random first-ring layouts, throws from the scenario's start
(``exit.eye_triangulation``: 1000 blocks from a stronghold; the Nether exit; spawn),
per-throw measurements by method (``current`` = the F3-aligned path with the sprite's
half-texel bias, ``precise`` = the full synthetic render -> registration -> ledger pipeline,
``precise_slip`` = the same with a mis-anchored ledger in 5% of throws), then the solver's
posterior against the truth.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal, Sequence

import numpy as np

from rsg.core.units import Facing, Vec3
from .camera import CameraModel

from .eye_subpixel import TEXEL_BLOCKS, SpriteFix, SpriteTemplate, bearing_of_pixel, bearing_sensitivity, disc_template, register_sprite, render_sprite_mask
from .triangulation import BayesianSolver, ThrowObservation, yaw_from

RENDER_QUANTUM_BLOCKS = 1.0 / 4096.0
"""Entity positions reach the client on a 1/4096-block grid (relative-move encoding)."""


@dataclass(frozen=True)
class CameraCalibration:
    """What we do not know exactly about the capture geometry (validate per machine)."""

    fov_rel_sigma: float = 0.001  # relative error of the effective vertical FOV / focal length
    center_sigma_px: float = 0.25  # error of the viewport centre in the captured frame
    extra_floor_deg: float = 0.0005  # anything unmodelled (bobbing residue, capture resampling)


@dataclass(frozen=True)
class PreciseBearing:
    bearing_deg: float
    sigma_deg: float
    components: dict[str, float]
    offset_deg: float  # horizontal angle of the eye from the crosshair
    fix: SpriteFix | None = None


def error_budget(
    fix: SpriteFix,
    camera: CameraModel,
    yaw: float,
    pitch: float,
    *,
    eye_distance_blocks: float | None,
    ledger_halfwidth_deg: float = 0.0,
    calib: CameraCalibration = CameraCalibration(),
) -> PreciseBearing:
    """The bearing of ``fix`` from a camera at (yaw, pitch) and its honest 1-sigma."""
    u, v = fix.entity_px
    b, _ = bearing_of_pixel(camera, u, v, yaw, pitch)
    du, _dv = bearing_sensitivity(camera, u, v, yaw, pitch)
    offset = (b - yaw + 180.0) % 360.0 - 180.0
    if eye_distance_blocks is not None and eye_distance_blocks > 0:
        d = float(eye_distance_blocks)
    elif fix.px_per_texel and math.isfinite(fix.px_per_texel) and fix.px_per_texel > 0:
        d = camera.focal_px * TEXEL_BLOCKS / fix.px_per_texel  # depth from the sprite's size
    else:
        d = 10.0
    comp = {
        "registration": abs(du) * fix.sigma_px,
        "viewport_centre": abs(du) * calib.center_sigma_px,
        "fov_scale": calib.fov_rel_sigma * abs(offset),
        "render_quantum": math.degrees(RENDER_QUANTUM_BLOCKS / math.sqrt(6.0) / max(1.0, d)),
        "ledger": ledger_halfwidth_deg / math.sqrt(3.0),
        "floor": calib.extra_floor_deg,
    }
    sigma = math.sqrt(sum(c * c for c in comp.values()))
    return PreciseBearing(b, sigma, comp, offset, fix)


def observation(x: float, z: float, pb: PreciseBearing, behaviour: str = "unknown") -> ThrowObservation:
    beh = behaviour if behaviour in ("rising", "sinking") else "unknown"
    yaw = (pb.bearing_deg + 180.0) % 360.0 - 180.0
    return ThrowObservation(x=x, z=z, yaw=yaw, sigma_deg=max(1e-4, pb.sigma_deg), behaviour=beh)  # type: ignore[arg-type]


# --- Monte Carlo -------------------------------------------------------------------------------------------------

Scenario = Literal["exit_1000", "nether_exit", "spawn"]
Method = Literal["current", "precise", "precise_slip"]


@dataclass
class CampaignStats:
    scenario: str
    method: str
    throws: int
    sidestep: float
    n: int
    solver_sigma: float
    map_hit: float
    top3_hit: float
    median_err: float
    p90_err: float
    p99_err: float
    confident_wrong: float  # P(map probability >= 0.9 and wrong)
    confident: float  # P(map probability >= 0.9)
    throw_err_sd_deg: float
    throw_err_p95_deg: float
    mean_sigma_deg: float
    seconds_per_trial: float
    notes: list[str] = field(default_factory=list)

    def row(self) -> str:
        return (
            f"| {self.scenario} | {self.method} | {self.throws}{'' if self.throws == 1 else f' ({self.sidestep:g}-block sidestep)'} | "
            f"{self.throw_err_sd_deg:.4f} | {self.map_hit:.3f} | {self.top3_hit:.3f} | {self.median_err:.0f} | {self.p90_err:.0f} | {self.p99_err:.0f} | "
            f"{self.confident:.2f} | {self.confident_wrong:.3f} |"
        )


def _ring(rng: np.random.Generator, band: tuple[float, float], count: int) -> list[tuple[float, float]]:
    phase = rng.uniform(0.0, 2.0 * math.pi)
    out = []
    for k in range(count):
        r = rng.uniform(*band)
        a = phase + 2.0 * math.pi * k / count
        x, z = r * math.cos(a), r * math.sin(a)
        out.append((16.0 * math.floor(x / 16.0) + 8.0, 16.0 * math.floor(z / 16.0) + 8.0))
    return out


def _nearest(sh: Sequence[tuple[float, float]], p: tuple[float, float]) -> tuple[float, float]:
    return min(sh, key=lambda s: math.hypot(s[0] - p[0], s[1] - p[1]))


def _start(rng: np.random.Generator, sh: Sequence[tuple[float, float]], scenario: Scenario) -> tuple[float, float]:
    if scenario == "spawn":
        a, r = rng.uniform(0, 2 * math.pi), rng.uniform(0, 150)
        return (r * math.cos(a), r * math.sin(a))
    t = sh[int(rng.integers(len(sh)))]
    a = rng.uniform(0, 2 * math.pi)
    r = 1000.0 if scenario == "exit_1000" else rng.uniform(150, 400)
    return (t[0] + r * math.cos(a), t[1] + r * math.sin(a))


def _true_bearing(p: tuple[float, float], t: tuple[float, float]) -> float:
    return float(yaw_from(p[0], p[1], t[0], t[1]))


class _PreciseThrowSim:
    """One synthetic precise measurement: render the billboard, register it, bearing + budget."""

    def __init__(self, rng: np.random.Generator, template: SpriteTemplate, frame: tuple[int, int] = (2880, 1744), fov: float = 30.0, calib: CameraCalibration = CameraCalibration()) -> None:
        self.rng = rng
        self.tpl = template
        self.cam = CameraModel(frame[0], frame[1], fov)
        self.calib = calib
        # per-session capture-geometry errors (what calibration did not remove)
        self.fov_err = rng.normal(0.0, calib.fov_rel_sigma)
        self.cx_err = rng.normal(0.0, calib.center_sigma_px)
        self.est_cam = CameraModel(frame[0], frame[1], fov * (1.0 + self.fov_err))

    def measure(self, p: tuple[float, float], true_bearing: float, *, ledger_slip_counts: int = 0, q: float = 1.0 / 64.0, centre_within_deg: float = 1.5) -> tuple[float, float]:
        rng = self.rng
        feet_y = 70.0
        cam_pos = Vec3(p[0], feet_y + 1.62, p[1])
        h = rng.uniform(4.0, 12.0)
        elev = rng.uniform(-5.0, 30.0)
        ex = p[0] - h * math.sin(math.radians(true_bearing)) + rng.uniform(-0.5, 0.5) * RENDER_QUANTUM_BLOCKS * 2
        ez = p[1] + h * math.cos(math.radians(true_bearing)) + rng.uniform(-0.5, 0.5) * RENDER_QUANTUM_BLOCKS * 2
        ey = cam_pos.y + h * math.tan(math.radians(elev))
        yaw_true = round((true_bearing + rng.uniform(-centre_within_deg, centre_within_deg)) / q) * q
        pitch = round((-elev + rng.uniform(-3.0, 3.0)) / q) * q
        out = render_sprite_mask(self.cam, cam_pos, Facing(yaw_true, pitch), Vec3(ex, ey, ez), self.tpl)
        if out is None:
            raise RuntimeError("eye behind the camera in the simulation")
        mask, origin = out
        if rng.random() < 0.3:  # a portal particle in front of the sprite: knock out a small square
            hgt, wid = mask.shape
            s = max(2, int(rng.uniform(0.05, 0.15) * wid))
            y0, x0 = int(rng.integers(0, max(1, hgt - s))), int(rng.integers(0, max(1, wid - s)))
            mask[y0 : y0 + s, x0 : x0 + s] = 0.0
        fix = register_sprite(mask, self.tpl, origin=(origin[0] + self.cx_err, origin[1]))
        yaw_used = yaw_true + ledger_slip_counts * q
        pb = error_budget(fix, self.est_cam, yaw_used, pitch, eye_distance_blocks=None, calib=self.calib)
        return pb.bearing_deg, pb.sigma_deg


def simulate_campaign(
    facts: object,
    *,
    scenario: Scenario = "exit_1000",
    method: Method = "precise",
    throws: int = 1,
    sidestep: float = 30.0,
    n: int = 100,
    seed: int = 0,
    solver_sigma: float | None = None,
    template: SpriteTemplate | None = None,
) -> CampaignStats:
    """Monte Carlo of one (scenario, method, throw plan); see the module docstring."""
    import time

    rng = np.random.default_rng(seed)
    tpl = template or disc_template()
    band = (1280.0, 2816.0)
    precise = method in ("precise", "precise_slip")
    if solver_sigma is None:
        solver_sigma = 0.004 if precise else 0.3
    solver = BayesianSolver(facts, sigma_deg=solver_sigma, min_sigma_deg=solver_sigma if not precise else 1e-3, outlier_prob=0.02)  # type: ignore[arg-type]
    hits = top3 = conf = conf_wrong = 0
    errs: list[float] = []
    terrs: list[float] = []
    sigmas: list[float] = []
    t0 = time.time()
    for _ in range(n):
        sh = _ring(rng, band, 3)
        sim = _PreciseThrowSim(rng, tpl) if precise else None  # a fresh capture calibration per run
        p1 = _start(rng, sh, scenario)
        tgt = _nearest(sh, p1)
        pts = [p1]
        if throws >= 2:
            side = math.radians(_true_bearing(p1, tgt) + 90.0)
            pts.append((p1[0] - sidestep * math.sin(side), p1[1] + sidestep * math.cos(side)))
        obs = []
        for p in pts:
            tb = _true_bearing(p, _nearest(sh, p))
            if sim is not None:
                slip = int(rng.choice([-1, 1])) if (method == "precise_slip" and rng.random() < 0.05) else 0
                b, sg = sim.measure(p, tb, ledger_slip_counts=slip)
            else:
                # the F3-aligned path: crosshair on the sprite's visible centroid (half a texel right of
                # the entity), alignment residual, F3 tenths
                h = rng.uniform(4.0, 12.0)
                bias = math.degrees(math.atan(0.5 * TEXEL_BLOCKS / h))
                b = tb + bias + rng.normal(0.0, 0.03) + rng.uniform(-0.05, 0.05)
                sg = solver_sigma
            e = (b - tb + 180.0) % 360.0 - 180.0
            terrs.append(e)
            sigmas.append(sg)
            obs.append(ThrowObservation(x=p[0], z=p[1], yaw=(b + 180.0) % 360.0 - 180.0, sigma_deg=max(1e-3, min(45.0, sg))))
        try:
            post = solver.posterior(obs, top_k=3)
        except ValueError:
            errs.append(math.inf)
            continue
        c = post.candidates
        ok = c[0].target == tgt
        hits += ok
        top3 += any(cc.target == tgt for cc in c)
        if post.map_probability >= 0.9:
            conf += 1
            conf_wrong += not ok
        errs.append(math.hypot(c[0].target[0] - tgt[0], c[0].target[1] - tgt[1]))
    e = np.array(errs)
    te = np.abs(np.array(terrs))
    return CampaignStats(
        scenario=scenario,
        method=method,
        throws=throws,
        sidestep=sidestep,
        n=n,
        solver_sigma=solver_sigma,
        map_hit=hits / n,
        top3_hit=top3 / n,
        median_err=float(np.median(e)),
        p90_err=float(np.percentile(e, 90)),
        p99_err=float(np.percentile(e, 99)),
        confident_wrong=conf_wrong / n,
        confident=conf / n,
        throw_err_sd_deg=float(np.sqrt(np.mean(np.array(terrs) ** 2))),
        throw_err_p95_deg=float(np.percentile(te, 95)),
        mean_sigma_deg=float(np.mean(sigmas)),
        seconds_per_trial=(time.time() - t0) / max(1, n),
    )


TABLE_HEADER = (
    "| scenario | method | throws | per-throw RMS err (deg) | P(MAP chunk = truth) | P(truth in top 3) | median err (blocks) | p90 | p99 | P(MAP prob >= 0.9) | P(confident and wrong) |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|"
)

__all__ = [
    "CameraCalibration",
    "CampaignStats",
    "PreciseBearing",
    "RENDER_QUANTUM_BLOCKS",
    "TABLE_HEADER",
    "error_budget",
    "observation",
    "simulate_campaign",
]
