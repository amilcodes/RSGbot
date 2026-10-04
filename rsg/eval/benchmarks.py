"""Typed view of the frozen evaluation data in ``rsg/core/data/benchmarks.yaml``.

The YAML is core data (one owner). This module only parses and validates it, so every
pass bar, prior and band table used by the eval package comes from that file and never
from literals:

* :class:`PassBar` per timing tier (completion rate, N, cap, resets, frozen build ...);
* :class:`EloBandTable` (MCSR winners' median segment durations) and the
  ``phase_to_segment`` mapping;
* :class:`DeathPrior` (MCSR death shares by phase and per-run rates);
* the six builds, the ablation catalogue, the recovery drills and the fast-mode track.
"""

from functools import lru_cache
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.catalogs import load_benchmarks
from rsg.core.knowledge import PhaseId
from rsg.core.ruleset import TimingTier

from .errors import BenchmarkDataError

ELO_FINISH_SEGMENT = "median_finish"
"""Name of the whole-run column of the Elo-band table."""


def parse_mmss(text: str) -> float:
    """``"m:ss"`` (or ``"h:mm:ss"``) to seconds."""
    parts = str(text).strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        raise BenchmarkDataError(f"not a m:ss duration: {text!r}")
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return float(total)


def format_mmss(seconds: float | None) -> str:
    """Seconds to ``m:ss`` (``h:mm:ss`` past an hour); ``"-"`` for unknown."""
    if seconds is None:
        return "-"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


class PassBar(BaseModel):
    """The declared consistency pass bar of one timing tier."""

    model_config = ConfigDict(frozen=True)

    tier: TimingTier
    completion_rate_min: float = Field(gt=0, le=1)
    consecutive_fresh_unfiltered_seeds_min: int = Field(gt=0)
    resets: str
    frozen_build: bool
    publish_every_attempt: bool
    igt_cap_minutes: float = Field(gt=0)
    expected_igt_minutes: tuple[float, float] | None = None
    median_target_minutes: tuple[float, float] | None = None
    authority: str = ""

    @property
    def resets_allowed(self) -> bool:
        return self.resets != "none"

    @property
    def igt_cap_seconds(self) -> float:
        return self.igt_cap_minutes * 60.0


class EloBandTable(BaseModel):
    """Winners' median segment durations (seconds) per MCSR Elo band, fastest band first."""

    model_config = ConfigDict(frozen=True)

    source: str
    segments: tuple[str, ...]
    bands: dict[str, dict[str, float]]
    band_order: tuple[str, ...]

    def median(self, band: str, segment: str) -> float:
        return self.bands[band][segment]

    @property
    def phase_segments(self) -> tuple[str, ...]:
        """Segments that phases map onto (everything except the whole-run column)."""
        return tuple(s for s in self.segments if s != ELO_FINISH_SEGMENT)


class DeathPrior(BaseModel):
    """MCSR death prior: share of deaths (with no spawn set) by phase category, and per-run rates."""

    model_config = ConfigDict(frozen=True)

    source: str
    sample: str
    shares: dict[str, float]
    per_run: dict[str, float]

    @model_validator(mode="after")
    def _check(self) -> "DeathPrior":
        total = sum(self.shares.values())
        if not 0.98 <= total <= 1.02:
            raise ValueError(f"death prior shares must sum to ~1, got {total:.3f}")
        return self


class BuildSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    what: str
    pass_criterion: str


class FastModeTrack(BaseModel):
    model_config = ConfigDict(frozen=True)

    order: tuple[str, ...]
    regime: str
    targets_minutes: tuple[float, ...]


class Benchmarks(BaseModel):
    """All of ``benchmarks.yaml`` in typed form."""

    model_config = ConfigDict(frozen=True)

    version: str
    pass_bars: dict[TimingTier, PassBar]
    set_piece_pass_rate_after_retries_min: float
    rehearsal_stage1_completion_min: float
    hybrid_ladder_max_drop_points: float
    death_prior: DeathPrior
    elo: EloBandTable
    phase_to_segment: dict[str, str]
    six_builds: tuple[BuildSpec, ...]
    ablations: dict[str, tuple[str, ...]]
    recovery_drills: tuple[str, ...]
    fast_mode: FastModeTrack

    @model_validator(mode="after")
    def _check(self) -> "Benchmarks":
        phases = {p.value for p in PhaseId}
        unknown = set(self.phase_to_segment) - phases
        if unknown:
            raise ValueError(f"phase_to_segment names unknown phases: {sorted(unknown)}")
        missing = phases - set(self.phase_to_segment)
        if missing:
            raise ValueError(f"phase_to_segment misses phases: {sorted(missing)}")
        bad_seg = set(self.phase_to_segment.values()) - set(self.elo.phase_segments)
        if bad_seg:
            raise ValueError(f"phase_to_segment maps to unknown segments: {sorted(bad_seg)}")
        if set(self.pass_bars) != set(TimingTier):
            raise ValueError("benchmarks.yaml must declare a pass bar for every timing tier")
        return self

    def pass_bar(self, tier: TimingTier | str) -> PassBar:
        return self.pass_bars[TimingTier(tier)]

    def build(self, build_id: str) -> BuildSpec:
        for b in self.six_builds:
            if b.id == build_id:
                return b
        raise KeyError(build_id)

    @classmethod
    def from_doc(cls, doc: Mapping[str, Any]) -> "Benchmarks":
        try:
            bars_doc = doc["pass_bars"]
            pass_bars = {
                TimingTier.PAUSE: PassBar(tier=TimingTier.PAUSE, **bars_doc["pause_tier"]),
                TimingTier.REALTIME: PassBar(tier=TimingTier.REALTIME, **bars_doc["realtime_tier"]),
            }
            elo_doc = doc["elo_band_splits"]
            segments = tuple(elo_doc["segments"])
            bands: dict[str, dict[str, float]] = {}
            for band, values in elo_doc["bands"].items():
                if len(values) != len(segments):
                    raise BenchmarkDataError(f"Elo band {band!r} has {len(values)} values for {len(segments)} segments")
                bands[str(band)] = {seg: parse_mmss(v) for seg, v in zip(segments, values)}
            order = tuple(sorted(bands, key=lambda b: bands[b][ELO_FINISH_SEGMENT]))
            elo = EloBandTable(source=elo_doc["source"], segments=segments, bands=bands, band_order=order)
            prior_doc = doc["death_prior_mcsr"]
            prior = DeathPrior(
                source=prior_doc["source"],
                sample=prior_doc["sample"],
                shares={str(k): float(v) for k, v in prior_doc["shares"].items()},
                per_run={str(k): float(v) for k, v in prior_doc["per_run"].items()},
            )
            builds = tuple(BuildSpec(id=b["id"], what=b["what"], pass_criterion=b["pass"]) for b in doc["six_builds"])
            fm = doc["fast_mode_track"]
            return cls(
                version=str(doc["version"]),
                pass_bars=pass_bars,
                set_piece_pass_rate_after_retries_min=float(bars_doc["set_piece_pass_rate_after_retries_min"]),
                rehearsal_stage1_completion_min=float(bars_doc["rehearsal_stage1_completion_min"]),
                hybrid_ladder_max_drop_points=float(bars_doc["hybrid_ladder_max_drop_points"]),
                death_prior=prior,
                elo=elo,
                phase_to_segment={str(k): str(v) for k, v in doc["phase_to_segment"].items()},
                six_builds=builds,
                ablations={str(k): tuple(str(x) for x in v) for k, v in doc["ablations"].items()},
                recovery_drills=tuple(str(x) for x in doc["recovery_drills"]),
                fast_mode=FastModeTrack(
                    order=tuple(fm["order"]), regime=str(fm["regime"]), targets_minutes=tuple(float(x) for x in fm["targets_minutes"])
                ),
            )
        except KeyError as exc:
            raise BenchmarkDataError(f"benchmarks.yaml is missing key {exc}") from exc


@lru_cache(maxsize=1)
def load() -> Benchmarks:
    """Parse the frozen core ``benchmarks.yaml`` once per process."""
    return Benchmarks.from_doc(load_benchmarks())
