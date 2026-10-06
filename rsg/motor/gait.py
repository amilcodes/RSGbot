"""Gait control for continuous walking: the vanilla acceleration model, the sneak latch and the
per-walk gait trace.

Live micro-bench T1 (2026-10-06, requests.md 14:58): the player crouched and hopped constantly.
Three causes, three tools here:

* **Stop-and-go.** Each 5-tick chunk started from rest and released every key before a capture.
  :func:`walk_distance` / :func:`glide` give the vanilla ground model (velocity += input,
  velocity *= 0.546 per tick on the ground), so a walk can keep its keys held across captures,
  release early enough to coast onto the target, and size a final tap.
* **False stalls.** "Moved less than 30 % of ``ticks * speed``" ignored the acceleration from
  rest and the input latency, so short chunks read as stalls and triggered blind jumps.
  :func:`expected_progress` is the distance the model predicts for the ticks the keys were
  really held (minus the latency), which a stall test can trust.
* **Sneak flicker.** The sneak verdict was recomputed every chunk from a mostly unknown hazard
  channel. :class:`SneakLatch` adds hysteresis: sneak turns on at once when a reason appears and
  turns off only after the reason has been absent for ``clear_ticks`` and the sneak has lasted
  ``min_on_ticks``.

:class:`GaitTrace` counts what the bench reports per walk: sneak toggles, jumps (and how many a
confirmed step justified), stops (keys released with distance left), glances, steering looks,
ticks and blocks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

GROUND_FRICTION = 0.546  # block slipperiness 0.6 * 0.91 (vanilla, ordinary blocks)
AIR_FRICTION = 0.91


def walk_distance(ticks: float, speed_bpt: float, v0: float = 0.0, *, friction: float = GROUND_FRICTION) -> float:
    """Blocks covered holding a movement key for ``ticks`` ticks on the ground, starting at a
    per-tick displacement ``v0``, with top speed ``speed_bpt`` blocks per tick (vanilla: each tick
    ``v = v * f + speed * (1 - f)``, then the player moves ``v``)."""
    n = max(0, int(round(ticks)))
    v = max(0.0, v0)
    d = 0.0
    a = speed_bpt * (1.0 - friction)
    for _ in range(n):
        v = v * friction + a
        d += v
    return d


def glide(v_bpt: float, *, friction: float = GROUND_FRICTION) -> float:
    """Blocks a player moving ``v_bpt`` blocks per tick still slides after every key is released."""
    return max(0.0, v_bpt) * friction / (1.0 - friction)


def ticks_to_cover(dist: float, speed_bpt: float, v0: float = 0.0, *, friction: float = GROUND_FRICTION, max_ticks: int = 200) -> int:
    """Fewest ticks of held movement after which the walk plus the glide reaches ``dist``."""
    v = max(0.0, v0)
    d = 0.0
    a = speed_bpt * (1.0 - friction)
    for n in range(1, max_ticks + 1):
        v = v * friction + a
        d += v
        if d + glide(v, friction=friction) >= dist:
            return n
    return max_ticks


def expected_progress(held_ticks: float, speed_bpt: float, v0: float = 0.0, *, latency_ticks: float = 0.0) -> float:
    """What a stall test may expect after the keys were held ``held_ticks``: the model's distance
    for the ticks the game actually applied them (``latency_ticks`` fewer)."""
    return walk_distance(max(0.0, held_ticks - latency_ticks), speed_bpt, v0)


@dataclass
class SneakLatch:
    """Hysteresis for the sneak key: on as soon as a reason appears; off once no reason was seen for
    ``clear_ticks`` AND the sneak has lasted ``min_on_ticks`` (never on/off chunk by chunk)."""

    min_on_ticks: float = 20.0
    clear_ticks: float = 10.0
    on: bool = False
    reason: str | None = None
    since: float | None = None
    last_reason_at: float | None = None
    toggles: int = 0

    def update(self, reason: str | None, now: float) -> bool:
        if reason is not None:
            self.last_reason_at = now
            if not self.on:
                self.on, self.since, self.reason = True, now, reason
                self.toggles += 1
            else:
                self.reason = reason
            return True
        if not self.on:
            return False
        held = now - (self.since if self.since is not None else now)
        quiet = now - (self.last_reason_at if self.last_reason_at is not None else now)
        if held >= self.min_on_ticks and quiet >= self.clear_ticks:
            self.on, self.reason, self.since = False, None, None
            self.toggles += 1
            return False
        return True

    def force_off(self) -> None:
        """The keys were released (a stop): the next sneak is a new toggle."""
        if self.on:
            self.on, self.reason, self.since = False, None, None
            self.toggles += 1


@dataclass
class GaitTrace:
    """Per-walk gait counters (the bench's gait metrics; ``walk_to`` returns ``as_dict()``)."""

    sneak_toggles: int = 0
    jumps: int = 0
    failed_jumps: int = 0  # jumps that did not lift the feet (the block is never jumped at again)
    step_jumps: int = 0  # jumps a confirmed 1-high step justified (F3 targeted block at the feet level ahead)
    swim_ticks: int = 0
    stops: int = 0  # keys released while distance remained (hazards, glances at rest, turns, stalls)
    glances: int = 0
    steer_looks: int = 0
    path_surveys: int = 0  # looks along the whole path at a shallow pitch (lava corridor into the hazard memory)
    lava_looks: int = 0  # cycles whose pitch was lowered toward unverified lava columns beyond the stop distance
    edge_probes: int = 0  # sneaking stalls answered by a look straight down at the column ahead
    probe_tracks: int = 0  # cycles whose walking pitch was raised to aim the F3 probe at unconfirmed floor (keys held)
    stalls: int = 0
    cycles: int = 0
    ticks: int = 0
    blocks: float = 0.0
    sneak_ticks: int = 0
    reasons: dict[str, int] = field(default_factory=dict)  # cycles by gait reason ("walk", "sneak:edge_seen", ...)

    def count(self, reason: str) -> None:
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        bps = (self.blocks / (self.ticks / 20.0)) if self.ticks > 0 else None
        per10 = (lambda n: round(10.0 * n / self.blocks, 2)) if self.blocks > 0.5 else (lambda n: None)
        return {
            "sneak_toggles": self.sneak_toggles,
            "jumps": self.jumps,
            "step_jumps": self.step_jumps,
            "failed_jumps": self.failed_jumps,
            "stops": self.stops,
            "glances": self.glances,
            "steer_looks": self.steer_looks,
            "probe_tracks": self.probe_tracks,
            "edge_probes": self.edge_probes,
            "path_surveys": self.path_surveys,
            "lava_looks": self.lava_looks,
            "stalls": self.stalls,
            "cycles": self.cycles,
            "ticks": self.ticks,
            "sneak_ticks": self.sneak_ticks,
            "swim_ticks": self.swim_ticks,
            "blocks": round(self.blocks, 2),
            "bps_igt": None if bps is None else round(bps, 2),
            "stops_per_10_blocks": per10(self.stops),
            "jumps_per_10_blocks": per10(self.jumps),
            "sneak_toggles_per_10_blocks": per10(self.sneak_toggles),
            "reasons": dict(self.reasons),
        }


__all__ = ["AIR_FRICTION", "GROUND_FRICTION", "GaitTrace", "SneakLatch", "expected_progress", "glide", "ticks_to_cover", "walk_distance"]
