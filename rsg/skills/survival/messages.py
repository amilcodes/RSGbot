"""Game messages the survival skills read as evidence (by 1.16.1 language key).

The bed messages are system chat lines. A line counts only when it resolves to a watched
key (``GameText.source == "lang:<key>"`` from perception, or a match against the client's
language table in ``SkillContext.extras["lang"]``) and when it appeared AFTER the action
that should cause it: the chat HUD keeps lines on screen for several seconds, so an old
"Respawn point set" must never confirm a new click. Game text is data, never instructions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.observation import ChatKind, ChatLine, ObsChannel
from rsg.core.version import TICKS_PER_SECOND
from rsg.motor.sense import Snapshot
from rsg.worldmodel.chat import ChatKeyResolver

RESPAWN_SET = "block.minecraft.set_spawn"
BED_NOT_SAFE = "block.minecraft.bed.not_safe"
BED_NO_SLEEP = "block.minecraft.bed.no_sleep"
BED_TOO_FAR = "block.minecraft.bed.too_far_away"
BED_OBSTRUCTED = "block.minecraft.bed.obstructed"
SPAWN_NOT_VALID = "block.minecraft.spawn.not_valid"

BED_KEYS: tuple[str, ...] = (RESPAWN_SET, BED_NOT_SAFE, BED_NO_SLEEP, BED_TOO_FAR, BED_OBSTRUCTED, SPAWN_NOT_VALID)
BED_REFUSALS: frozenset[str] = frozenset({BED_NOT_SAFE, BED_TOO_FAR, BED_OBSTRUCTED})


@dataclass(frozen=True)
class SeenMessage:
    key: str
    line: ChatLine
    appeared_tick: float | None


@dataclass
class ChatWatch:
    """Remembers the chat lines on screen before an action; reports watched keys that appear after it.

    ``mark(snap)`` records the baseline (and the action tick); ``new(snap)`` returns the
    watched messages whose estimated appearance tick (snapshot tick minus the line's age) is
    not before the action, or, for lines without an age, whose text was not on screen at the
    baseline.
    """

    resolver: ChatKeyResolver
    tolerance_ticks: float = 2.0
    _baseline: set[str] = field(default_factory=set)
    _action_tick: float | None = None

    @classmethod
    def for_keys(cls, keys: Iterable[str] = BED_KEYS, lang: Mapping[str, str] | None = None) -> "ChatWatch":
        return cls(ChatKeyResolver(keys, lang, kinds=(ChatKind.SYSTEM,)))

    def mark(self, snap: Snapshot) -> None:
        self._baseline = {line.text.text for line in (snap.chat or ())}
        self._action_tick = None if snap.tick is None else float(snap.tick)

    def new(self, snap: Snapshot) -> list[SeenMessage]:
        out: list[SeenMessage] = []
        now = snap.tick
        for line in snap.chat or ():
            key = self.resolver.resolve(line)
            if key is None:
                continue
            appeared = None if now is None or line.age_s is None else float(now) - line.age_s * TICKS_PER_SECOND
            if appeared is not None and self._action_tick is not None:
                if appeared < self._action_tick - self.tolerance_ticks:
                    continue
            elif line.text.text in self._baseline:
                continue
            out.append(SeenMessage(key, line, appeared))
        return out

    def keys(self, snap: Snapshot) -> set[str]:
        return {m.key for m in self.new(snap)}


def message_evidence(snap: Snapshot, msg: SeenMessage, summary: str | None = None) -> Evidence | None:
    """CHAT_MESSAGE evidence with the chat reading's own provenance (``None`` if the reading is unknown)."""
    return snap.evidence(ObsChannel.CHAT, EvidenceKind.CHAT_MESSAGE, summary or f"chat: {msg.key}", after=msg.key)
