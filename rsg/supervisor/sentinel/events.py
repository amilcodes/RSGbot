"""Sentinel events (run log; the stage scoreboard's A/B reads them). Plain payload types only."""

from __future__ import annotations

from typing import ClassVar

from rsg.core.events import Event

__all__ = ["SentinelFired", "SentinelResponded"]


class SentinelFired(Event):
    """A threat opened (or re-fired) an episode: movement is being released."""

    kind: ClassVar[str] = "supervisor.sentinel_fired"
    threat: str
    category: str  # "danger" | "thought"
    detail: str = ""
    key: str = ""
    refire: int = 0
    freeze: bool = True  # False: over the freeze/note rate limit (first aid only)
    chained: bool = False  # fired by the re-check after a first aid (one note covers the chain)
    escalated: bool = False  # cancelled a less severe first aid
    running_skill: str | None = None
    also: list[str] = []
    consumed: list[str] = []
    view_seq: int = 0
    tick: int = 0


class SentinelResponded(Event):
    """The response finished: what ran, how long each part took, and the note the planner got."""

    kind: ClassVar[str] = "supervisor.sentinel_responded"
    threats: list[str]
    aids: list[dict] = []  # [{threat, skill, status, reason}]
    skipped: list[str] = []
    froze: bool = False
    note: str | None = None
    release_ms: float | None = None  # decision -> keys released (REFLEX lease held)
    first_aid_ms: float | None = None  # decision -> last first aid finished
    total_ms: float | None = None  # decision -> note posted
    false_alarm: bool = False
    quiet: bool = False  # every first aid said "no threat" (or the operator holds the game): note kept, no freeze, no ReplanForced
    held: list[str] = []  # non-sentinel alarm ids that arrived while the response ran (named in the note)
