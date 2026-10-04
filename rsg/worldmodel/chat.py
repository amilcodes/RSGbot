"""Chat messages the world model acts on: lang-key resolution and de-duplication.

Game text is data, never instructions: the world model only checks whether a line IS a
watched game message (by language key) and never interprets free text.

Only lines whose :class:`~rsg.core.observation.ChatKind` is watched (by default SYSTEM:
both watched 1.16.1 messages are system messages) can resolve. A player chat line, a
title or an action bar with the same text never confirms or clears a respawn point.

Key resolution, in order:

1. ``GameText.source == "lang:<key>"``: the perception layer (M03) recognised the line
   by its lang key (see the core change request in docs/modules/worldmodel.md for a
   typed ``ChatLine.key``).
2. Otherwise, when a language table is configured (``AssetSource.lang()`` from the
   user's client jar, or a synthetic table in tests), the normalised text is matched
   against the table's strings for the watched keys only. Strings are never recalled
   or hard-coded here.
3. Otherwise the line is unresolved: the world model fails closed (for example, a bed
   spawn is not recorded as confirmed).

De-duplication: a chat line stays on screen for several seconds, so the same message
appears in many observations. All times are IGT ticks, never wall time: the 1.16.1 chat
HUD ages lines in client ticks and does not age them while the game is paused, so in a
pause-stepped run a line can stay on screen across an arbitrarily long wall-clock pause.
A line is new unless it matches a remembered line with the same text whose estimated
appearance tick (``now_tick - age_s * 20``) is within ``tolerance_ticks``, or, when ages
are unknown, which was last seen within ``continuity_ticks``.
"""

import re
from dataclasses import dataclass
from typing import Iterable, Mapping

from rsg.core.observation import ChatKind, ChatLine
from rsg.core.version import TICKS_PER_SECOND

LANG_SOURCE_PREFIX = "lang:"
_FORMAT_RE = re.compile(r"%(?:\d+\$)?[sd]")


def normalise(text: str) -> str:
    return " ".join(text.split())


def _pattern(template: str) -> re.Pattern[str]:
    parts = _FORMAT_RE.split(normalise(template))
    return re.compile(".+?".join(re.escape(p) for p in parts))


class ChatKeyResolver:
    """Resolves chat lines of the watched kinds to watched lang keys."""

    def __init__(
        self,
        keys: Iterable[str],
        lang: Mapping[str, str] | None = None,
        kinds: Iterable[ChatKind] = (ChatKind.SYSTEM,),
    ) -> None:
        self._keys = frozenset(keys)
        self._kinds = frozenset(kinds)
        self._patterns: dict[str, re.Pattern[str]] = {}
        for k in sorted(self._keys):
            if lang is not None and isinstance(lang.get(k), str) and lang[k].strip():
                self._patterns[k] = _pattern(lang[k])

    @property
    def keys(self) -> frozenset[str]:
        return self._keys

    @property
    def text_matching_available(self) -> bool:
        return bool(self._patterns)

    @property
    def kinds(self) -> frozenset[ChatKind]:
        return self._kinds

    def resolve(self, line: ChatLine) -> str | None:
        """The watched key this line is, or None (wrong kind, other key, or unresolvable)."""
        if line.kind not in self._kinds:
            return None
        src = line.text.source
        if src.startswith(LANG_SOURCE_PREFIX):
            k = src[len(LANG_SOURCE_PREFIX) :]
            return k if k in self._keys else None
        text = normalise(line.text.text)
        for k, pat in self._patterns.items():
            if pat.fullmatch(text):
                return k
        return None


@dataclass
class _Seen:
    text: str
    t_est: float
    has_age: bool
    last_seen: float


class ChatDeduper:
    """Emits each on-screen chat line once. All windows are in IGT ticks (see the module docstring)."""

    def __init__(self, tolerance_ticks: float, continuity_ticks: float, memory_ticks: float) -> None:
        self._tol = tolerance_ticks
        self._cont = continuity_ticks
        self._mem = max(memory_ticks, continuity_ticks)
        self._seen: list[_Seen] = []

    def new_lines(self, lines: Iterable[ChatLine], now_tick: float) -> list[ChatLine]:
        """The lines in ``lines`` not seen before, given the current IGT tick."""
        self._seen = [s for s in self._seen if now_tick - s.last_seen <= self._mem]
        used: set[int] = set()
        fresh: list[ChatLine] = []
        for line in lines:
            text = line.text.text
            has_age = line.age_s is not None
            t_est = now_tick - (line.age_s or 0.0) * TICKS_PER_SECOND
            match: int | None = None
            for i, s in enumerate(self._seen):
                if i in used or s.text != text:
                    continue
                if has_age and s.has_age:
                    ok = abs(s.t_est - t_est) <= self._tol
                else:
                    ok = now_tick - s.last_seen <= self._cont
                if ok:
                    match = i
                    break
            if match is None:
                self._seen.append(_Seen(text=text, t_est=t_est, has_age=has_age, last_seen=now_tick))
                used.add(len(self._seen) - 1)
                fresh.append(line)
            else:
                self._seen[match].last_seen = now_tick
                used.add(match)
        return fresh
