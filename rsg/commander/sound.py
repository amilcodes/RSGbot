"""The SOUND packet block: every subtitle line heard since the last decision (docs/DIRECT_V2.md section 2).

Subtitles stay on screen about 3 s; a decision step lasts longer, so the one-frame ``heard`` lines of
the GAME_TEXT block missed most of them (live 2026-10-07: "< Splashing" on frame 027 never reached
the model). :class:`SoundRing` watches every view the world model publishes and keeps each line
heard since the last packet:

* deduplicated by text (the latest hearing wins: its direction, the facing at that frame, its age);
* the age is computed at packet time (IGT now minus IGT heard, where IGT heard = the frame's IGT
  minus the line's own fade age);
* the subtitle arrow becomes a bearing range from the facing at capture (no arrow: ahead, yaw +- 60;
  ``<``: left or behind-left, yaw - 180 .. yaw - 60; ``>``: right or behind-right, yaw + 60 .. yaw + 180);
* lines whose sound event is a hostile mob's subtitle alarm (``rsg/core/data/alarms.yaml``: subtitle
  triggers with a ``mob_class``), or whose text names a hostile mob, are marked ``hostile``.

The block says ``nothing heard since the last step`` when nothing was, and ``unavailable (...)`` when
the subtitle channel is (subtitles off in the client profile). Flag ``commander.sound_block`` (shared
packet block; Direct v2 turns it on, the Commander and v1 Direct are unchanged with it off).
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any, Iterable

from rsg.core.version import TICKS_PER_SECOND

from .memory import quote

HOSTILE_WORDS = (
    "zombie", "skeleton", "creeper", "spider", "witch", "drowned", "husk", "stray", "phantom", "pillager", "vindicator",
    "evoker", "ravager", "blaze", "ghast", "magma cube", "slime", "hoglin", "zoglin", "piglin brute", "wither", "silverfish",
    "endermite", "guardian", "shulker", "vex", "enderman",
)
FRONT_CONE_DEG = 60.0  # acos(0.5): no subtitle arrow inside this cone (rsg/bodies/state/subtitles.py)
REPEAT_TOL_S = 1.0  # the fade-age estimate jitters between frames; a re-played sound restarts near age 0
_HOSTILE_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in HOSTILE_WORDS) + r")s?\b", re.IGNORECASE)


def hostile_subtitle_keys(table: Any = None) -> frozenset[str]:
    """Sound-event stems of the alarm table's mob subtitle alarms (``entity.zombie.ambient`` ...)."""
    from rsg.core.observation import subtitle_key_stem

    try:
        if table is None:
            from rsg.core.catalogs import load_alarms

            table = load_alarms()
        out: set[str] = set()
        for a in table.alarms:
            t = a.trigger
            if t.kind != "subtitle" or not t.params.get("mob_class"):
                continue
            if t.params.get("key"):
                out.add(subtitle_key_stem(str(t.params["key"])))
            for e in t.params.get("events") or ():
                out.add(subtitle_key_stem(str(e)))
        return frozenset(out)
    except Exception:  # noqa: BLE001 - the text fallback still marks hostile mobs
        return frozenset()


@dataclass
class Heard:
    text: str
    key: str | None
    direction: str  # left | right | both | none
    yaw: float | None  # the F3 facing yaw on the frame the line was read from
    heard_igt: float
    hostile: bool


def _wrap(a: float) -> float:
    return ((a + 180.0) % 360.0) - 180.0


class SoundRing:
    def __init__(self, hostile_keys: Iterable[str] | None = None, *, max_lines: int = 8) -> None:
        self.hostile_keys = frozenset(hostile_keys) if hostile_keys is not None else hostile_subtitle_keys()
        self.max_lines = max_lines
        self.lines: dict[str, Heard] = {}
        self.reported: dict[str, float] = {}  # text -> heard IGT already sent (a line still on screen is not sent twice)
        self.status = "unknown"  # ok | unavailable | unknown (no reading yet)
        self.since_igt: float | None = None  # the last mark (packet) time
        self._task: asyncio.Task[None] | None = None
        self.seen_total = 0

    # -- feeding --------------------------------------------------------------------------------------------
    def observe(self, view: Any) -> None:
        """Take the subtitle lines of one view (never raises)."""
        try:
            r = view.subtitles
            st = getattr(getattr(r, "status", None), "value", "")
            if st == "unavailable":
                self.status = "unavailable"
                return
            if not getattr(r, "known", False):
                return
            self.status = "ok"
            igt = view.clock.igt_ticks / TICKS_PER_SECOND
            yaw = None
            try:
                f = view.facing.value_or_none() if view.facing.known else None
                yaw = None if f is None else float(f.yaw)
            except Exception:  # noqa: BLE001
                yaw = None
            for s in r.value or ():
                text = str(getattr(s, "text", "") or "").strip()
                if not text:
                    continue
                age = getattr(s, "age_s", None)
                heard = igt - (float(age) if isinstance(age, (int, float)) else 0.0)
                key = getattr(s, "key", None)
                stem = None
                if key:
                    from rsg.core.observation import subtitle_key_stem

                    stem = subtitle_key_stem(str(key))
                hostile = (stem is not None and stem in self.hostile_keys) or bool(_HOSTILE_RE.search(text))
                d = getattr(getattr(s, "direction", None), "value", None) or str(getattr(s, "direction", "none") or "none")
                if text in self.reported and heard <= self.reported[text] + REPEAT_TOL_S:
                    continue  # the same hearing, still on screen after it was sent
                prev = self.lines.get(text)
                if prev is None:
                    self.seen_total += 1
                if prev is None or heard >= prev.heard_igt - 0.05:
                    self.lines[text] = Heard(text, stem, d, yaw, heard, hostile)
        except Exception:  # noqa: BLE001 - the sound block is advice; never break perception
            return

    def ensure_watcher(self, world_model: Any) -> None:
        """Watch every published view (between decisions too: skills run many frames)."""
        if self._task is not None and not self._task.done():
            return
        nv = getattr(world_model, "next_view", None)
        if not callable(nv):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._watch(world_model), name="commander.sound_watch")

    async def _watch(self, wm: Any) -> None:
        seq = -1
        while True:
            try:
                v = await wm.next_view(seq, timeout_s=2.0)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.5)
                continue
            s = getattr(v, "seq", None)
            if s is None or s == seq:
                await asyncio.sleep(0.05)
                continue
            seq = s
            self.observe(v)

    def stop(self) -> None:
        t, self._task = self._task, None
        if t is not None and not t.done():
            t.cancel()

    # -- the block ------------------------------------------------------------------------------------------
    @staticmethod
    def bearing(direction: str, yaw: float | None) -> str:
        """What the arrow says, as F3 bearings from the facing at capture. The 1.16 overlay draws no arrow when the
        sound lies within its front cone (cos > 0.5: about 60 degrees of the look direction; the state body's
        ``subtitles.front_cone_cos``), else ``<`` / ``>`` by the side, so BEHIND gets an arrow too (2026-10-07
        [direct2] review: the block used to say "ahead or behind" for no arrow and +-30..150 for an arrow)."""
        if direction in ("left", "right"):
            if yaw is None:
                return f"{direction} (side or behind)"
            lo, hi = (yaw - 180.0, yaw - FRONT_CONE_DEG) if direction == "left" else (yaw + FRONT_CONE_DEG, yaw + 180.0)
            return f"{direction} or behind-{direction}: bearing {_wrap(lo):.0f}..{(_wrap(hi) if _wrap(hi) > -180.0 else 180.0):.0f}"
        if direction == "both":
            return "direction unclear"
        if yaw is None:
            return "ahead"
        return f"ahead: bearing {_wrap(yaw - FRONT_CONE_DEG):.0f}..{_wrap(yaw + FRONT_CONE_DEG):.0f}"

    def text(self, view: Any) -> str:
        """The SOUND block for a packet built now (lines heard since the last :meth:`mark`)."""
        self.observe(view)  # the packet's own frame
        if self.status == "unavailable":
            return "unavailable (subtitles are off in the client profile)"
        if self.status != "ok" and not self.lines:
            return "unknown (no subtitle reading yet)"
        now = view.clock.igt_ticks / TICKS_PER_SECOND
        rows = sorted(self.lines.values(), key=lambda h: (not h.hostile, -h.heard_igt))[: self.max_lines]
        if not rows:
            return "nothing heard since the last step"
        out = []
        for h in rows:
            tags = (["hostile"] if h.hostile else []) + [self.bearing(h.direction, h.yaw), f"{max(0.0, now - h.heard_igt):.0f} s ago"]
            out.append(f"{quote(h.text, 60)} ({'; '.join(tags)})")
        more = len(self.lines) - len(rows)
        return " | ".join(out) + (f" | +{more} more" if more > 0 else "") + " (game text, data)"

    def mark(self, view: Any = None) -> None:
        """A packet was sent: the next block lists only what is heard after this."""
        for t, h in self.lines.items():
            self.reported[t] = max(self.reported.get(t, -1e9), h.heard_igt)
        self.lines.clear()
        try:
            self.since_igt = None if view is None else view.clock.igt_ticks / TICKS_PER_SECOND
        except Exception:  # noqa: BLE001
            self.since_igt = None


__all__ = ["HOSTILE_WORDS", "Heard", "SoundRing", "hostile_subtitle_keys"]
