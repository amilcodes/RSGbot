"""Reverse maps over the game's language table (``en_us.json`` from the user's jar).

Perception never relies on recalled strings: a subtitle, death message or "respawn
point set" line is recognised by finding the language *key* whose rendered value
matches what was read. At run time the table comes from
:meth:`rsg.core.assets.JarAssetSource.lang`; tests pass a small synthetic table.

Language values are Java format strings. ``%s`` / ``%1$s`` / ``%d`` placeholders become
capture groups, so ``death.attack.lava.player`` ("%1$s ... %2$s") also yields the
player and the killer names. When several templates match one line, the most specific
one wins (most literal characters), e.g. a "... using <item>" variant beats the plain
"slain by" message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping

from rsg.core.assets import AssetSource

_PLACEHOLDER = re.compile(r"%(?:(\d+)\$)?([sd])|%%")

SUBTITLE_PREFIX = "subtitles."


def normalise(text: str) -> str:
    """Collapse runs of whitespace and strip (decoders may emit padded spaces)."""
    return " ".join(text.split())


@dataclass(frozen=True, slots=True)
class MessageTemplate:
    key: str
    text: str
    pattern: re.Pattern[str]
    arg_order: tuple[int, ...]  # argument index (1-based) of each capture group, in group order
    literal_len: int  # characters of fixed text (specificity)

    @property
    def n_args(self) -> int:
        return len(set(self.arg_order))


@dataclass(frozen=True, slots=True)
class MessageMatch:
    """A line recognised as the rendering of language key ``key``."""

    key: str
    text: str
    args: tuple[str, ...]  # placeholder values by argument index (1-based -> args[0])


def compile_template(key: str, value: str) -> MessageTemplate:
    """Turn one language value into an anchored regex with one group per placeholder."""
    text = normalise(value)
    parts: list[str] = []
    order: list[int] = []
    literal = 0
    pos = 0
    seq = 0
    for m in _PLACEHOLDER.finditer(text):
        lit = text[pos : m.start()]
        parts.append(re.escape(lit))
        literal += len(lit)
        if m.group(0) == "%%":
            parts.append("%")
            literal += 1
        else:
            seq += 1
            idx = int(m.group(1)) if m.group(1) else seq
            order.append(idx)
            parts.append(r"(-?\d+)" if m.group(2) == "d" else r"(.+?)")
        pos = m.end()
    tail = text[pos:]
    parts.append(re.escape(tail))
    literal += len(tail)
    return MessageTemplate(key=key, text=value, pattern=re.compile("^" + "".join(parts) + "$"), arg_order=tuple(order), literal_len=literal)


class LangLexicon:
    """Language-table lookups: key -> text, text -> keys, and template matching."""

    def __init__(self, lang: Mapping[str, str]) -> None:
        self._lang = dict(lang)
        self._by_text: dict[str, list[str]] = {}
        for k, v in self._lang.items():
            if isinstance(v, str):
                self._by_text.setdefault(normalise(v), []).append(k)
        self._templates: dict[tuple[str, ...], list[MessageTemplate]] = {}

    @classmethod
    def from_assets(cls, assets: AssetSource) -> "LangLexicon":
        return cls(assets.lang())

    def __len__(self) -> int:
        return len(self._lang)

    def get(self, key: str) -> str | None:
        return self._lang.get(key)

    def keys_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Every key starting with ``prefix`` (sorted)."""
        return tuple(sorted(k for k in self._lang if k.startswith(prefix)))

    def has_extension(self, key: str) -> bool:
        """True when some other key starts with ``key`` (so a cut-off read of that longer
        key could look like ``key``)."""
        return any(k != key and k.startswith(key) for k in self._lang)

    def keys_for_text(self, text: str, prefix: str = "") -> tuple[str, ...]:
        """Every key whose value renders exactly as ``text`` (whitespace-normalised)."""
        return tuple(sorted(k for k in self._by_text.get(normalise(text), ()) if k.startswith(prefix)))

    # -- subtitles ---------------------------------------------------------------------------------------
    def subtitle_keys(self, text: str) -> tuple[str, ...]:
        """Sound-event keys (``subtitles.`` stripped) whose subtitle renders as ``text``."""
        return tuple(k[len(SUBTITLE_PREFIX) :] for k in self.keys_for_text(text, SUBTITLE_PREFIX))

    def subtitle_key(self, text: str) -> str | None:
        """The unique sound-event key for ``text``; None if unknown or shared by several events."""
        keys = self.subtitle_keys(text)
        return keys[0] if len(keys) == 1 else None

    # -- templated messages ------------------------------------------------------------------------------
    def templates(self, prefixes: Iterable[str]) -> list[MessageTemplate]:
        pre = tuple(sorted(prefixes))
        cached = self._templates.get(pre)
        if cached is None:
            cached = [compile_template(k, v) for k, v in sorted(self._lang.items()) if isinstance(v, str) and k.startswith(pre)]
            cached.sort(key=lambda t: -t.literal_len)
            self._templates[pre] = cached
        return cached

    def match(self, text: str, prefixes: Iterable[str]) -> MessageMatch | None:
        """Most specific template under ``prefixes`` that matches the whole of ``text``."""
        line = normalise(text)
        best: tuple[int, MessageMatch] | None = None
        for t in self.templates(prefixes):
            if best is not None and t.literal_len < best[0]:
                break  # sorted by specificity; nothing later can beat the current match
            m = t.pattern.match(line)
            if m is None:
                continue
            n = max(t.arg_order, default=0)
            args = [""] * n
            for gi, idx in enumerate(t.arg_order, start=1):
                args[idx - 1] = m.group(gi)
            cand = MessageMatch(key=t.key, text=line, args=tuple(args))
            if best is None or t.literal_len > best[0]:
                best = (t.literal_len, cand)
        return None if best is None else best[1]
