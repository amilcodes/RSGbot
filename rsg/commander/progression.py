"""Progression context for the shared packet (flag ``commander.progression_context``, OFF by default).

One hook used by both the Commander (program) and the Direct (per-step) policy, because both build
their packet with :class:`~rsg.commander.packet.PacketBuilder` and their phase card with
``CommanderPlanner._phase_card``:

* **NEXT block**: the progression ladder (:mod:`rsg.knowledge.progression`) evaluated each decision
  against the inventory, phase, IGT and surroundings: the current milestone with its time target and
  pace, 1-3 concrete how-to lines chosen from the situation, the next milestones, the general rules
  that apply now, and the actions that keep failing this attempt (from ``CommanderMemory.skills``).
* **Auto-landmarks**: stations and resources the F3 targeted block / fluid names exactly (crafting
  table, furnace, chest, bed, portal, iron ore, gravel, lava, water) go into the existing
  ``CommanderMemory`` landmarks as verified entries; spotter sightings of lava / iron / gravel / water
  with a bearing and distance go in as unverified estimates. A station picked back up (its item count
  rose next to it) or a cell the F3 now reads as another block is retired.
* **Focused phase card**: the card trimmed to the current milestone's steps and fallbacks.

Done milestones are sticky for the attempt (ore in a furnace leaves the inventory) until a death (the
view's death flag or the bus's ``Death`` event through :meth:`ProgressionHook.on_death`, since a fast
respawn can fall between two decisions). A ``held`` milestone (the stone / iron pickaxe: tools that
break) is dropped after ``HELD_MISSES`` straight inventory reads without it.
"""

from __future__ import annotations

import fnmatch
import math
from typing import Any, Callable, Iterable

from rsg.core.version import TICKS_PER_SECOND
from rsg.knowledge.progression import Ladder, LandmarkRef, Reliability, Situation, default_progression

from .dsl import item_members
from .memory import CommanderMemory

BLOCK_KINDS: tuple[tuple[str, str], ...] = (
    ("minecraft:crafting_table", "crafting_table"),
    ("minecraft:furnace", "furnace"),
    ("minecraft:chest", "chest"),
    ("minecraft:*_bed", "bed"),
    ("minecraft:nether_portal", "nether_portal"),
    ("minecraft:iron_ore", "iron_ore"),
    ("minecraft:gravel", "gravel"),
)
STATION_ITEMS = {"crafting_table": "minecraft:crafting_table", "furnace": "minecraft:furnace", "chest": "minecraft:chest"}
SPOT_KINDS = (("lava", "lava"), ("iron", "iron_ore"), ("gravel", "gravel"), ("water", "water"))
EYE_HEIGHT = 1.62
AUTO = "auto"
HELD_MISSES = 3  # straight inventory reads without a held tool before its milestone is dropped (one misread is not a loss)


def _bare_dim(view: Any) -> tuple[str | None, str | None]:
    try:
        d = view.dimension.value_or_none()
        full = getattr(d, "value", None)
    except Exception:  # noqa: BLE001
        full = None
    return full, (None if full is None else str(full).removeprefix("minecraft:"))


def block_kind(block_id: str | None) -> str | None:
    if not block_id:
        return None
    for pat, kind in BLOCK_KINDS:
        if fnmatch.fnmatch(block_id, pat):
            return kind
    return None


class ProgressionHook:
    def __init__(self, ladder: Ladder | None = None, *, food_points: Callable[[Any], float | None] | None = None, cards: Any = None) -> None:
        self.ladder = ladder or Ladder(default_progression(), item_members)
        self.food_points = food_points
        self.cards = cards
        self.achieved: set[str] = set()
        self.misses: dict[str, int] = {}
        self.death_igt_s: float | None = None
        self._death_seen = False
        self._card_m: Any = None  # the milestone the phase card was last trimmed to (kept while the inventory is unknown)
        self.prev_counts: dict[str, int] = {}
        self.added = 0
        self.retired = 0
        self.last_sit: Situation | None = None  # the last packet's situation (objective_landmark reads it)

    # -- the situation ------------------------------------------------------------------------------------------
    def situation(self, view: Any, f3: Any, memory: CommanderMemory) -> Situation:
        inv = None
        try:
            if view.inventory.known:
                inv = {}
                for (item, _v), n in view.inventory.counts().items():
                    inv[item] = inv.get(item, 0) + n
        except Exception:  # noqa: BLE001
            inv = None
        pos = None
        try:
            p = view.position.value_or_none() if view.position.known else None
            pos = None if p is None else (p.x, p.y, p.z)
        except Exception:  # noqa: BLE001
            pos = None
        _full, dim = _bare_dim(view)
        hunger = health = None
        try:
            h = view.hud.value_or_none() if view.hud.known else None
            if h is not None:
                hunger, health = h.hunger, h.health
        except Exception:  # noqa: BLE001
            pass
        seen: list[str] = []
        try:
            if view.detections.known:
                seen += [str(d.cls).lower() for d in view.detections.value or ()]
            if view.hazards.known:
                seen += [str(getattr(h.kind, "value", h.kind)).lower() for h in view.hazards.value or ()]
        except Exception:  # noqa: BLE001
            pass
        seen += [str(s.cls).lower() for s in memory.spots.values()]
        heard: list[str] = []
        try:
            if view.subtitles.known:
                heard = [f"{s.text} {s.key or ''}".lower() for s in view.subtitles.value or ()]
        except Exception:  # noqa: BLE001
            pass
        if f3 is not None and f3.targeted_fluid_id and "empty" not in str(f3.targeted_fluid_id):
            seen.append(str(f3.targeted_fluid_id).lower())
        ms: frozenset[str] = frozenset()
        try:
            ms = frozenset(view.milestones.ids())
        except Exception:  # noqa: BLE001
            pass
        fp = None
        if self.food_points is not None and inv is not None:
            try:
                fp = self.food_points(view.inventory)
            except Exception:  # noqa: BLE001
                fp = None
        dead = False
        try:
            dead = bool(view.death.known and view.death.value is not None and view.death.value.dead)
        except Exception:  # noqa: BLE001
            pass
        dt = getattr(view.clock, "day_time_ticks", None)
        return Situation(
            igt_s=view.clock.igt_ticks / TICKS_PER_SECOND,
            phase=None if view.phase is None else str(getattr(view.phase, "value", view.phase)),
            inventory=inv,
            pos=pos,
            dim=dim,
            day_tick=None if dt is None else int(dt) % 24000,
            hunger=hunger,
            health=health,
            sky_light=None if f3 is None else f3.light_sky,
            target=None if f3 is None else f3.targeted_block_id,
            seen=tuple(seen),
            heard=tuple(heard),
            biome=None if f3 is None else f3.biome,
            landmarks=tuple(LandmarkRef(l.kind, l.x, l.y, l.z, l.dimension) for l in memory.landmarks.values()),
            milestones=ms,
            food_points=fp,
            dead=dead,
            since_death_s=None if self.death_igt_s is None else max(0.0, view.clock.igt_ticks / TICKS_PER_SECOND - self.death_igt_s),
        )

    # -- auto-landmarks --------------------------------------------------------------------------------------------
    def observe(self, view: Any, f3: Any, memory: CommanderMemory) -> list[str]:
        """Record / retire code-observed landmarks from this view. Returns the landmark ids touched."""
        out: list[str] = []
        try:
            full_dim, _ = _bare_dim(view)
            igt = view.clock.igt_ticks / TICKS_PER_SECOND
            pos = view.position.value_or_none() if view.position.known else None
            counts: dict[str, int] = {}
            if view.inventory.known:
                for (item, _v), n in view.inventory.counts().items():
                    counts[item] = counts.get(item, 0) + n
            if f3 is not None:
                tb, tid = f3.targeted_block, f3.targeted_block_id
                if tb is not None and tid:
                    for l in list(memory.landmarks.values()):
                        # the F3 now reads that exact cell as something else: the station / ore is gone
                        if l.source == AUTO and l.verified and l.kind in {k for _p, k in BLOCK_KINDS} and l.y is not None and (math.floor(l.x), math.floor(l.y), math.floor(l.z)) == (tb.x, tb.y, tb.z) and block_kind(tid) != l.kind:
                            memory.remove_landmark(l.lid)
                            self.retired += 1
                    kind = block_kind(tid)
                    if kind is not None:
                        lm = memory.upsert_landmark(kind, tb.x, tb.y, tb.z, full_dim, verified=True, igt_s=igt, merge_blocks=1.5 if kind in STATION_ITEMS else 3.0)
                        if lm is not None:
                            out.append(lm.lid)
                fl, fid = f3.targeted_fluid, f3.targeted_fluid_id
                if fl is not None and fid and "empty" not in str(fid):
                    kind = "lava" if "lava" in str(fid) else "water" if "water" in str(fid) else None
                    if kind is not None:
                        lm = memory.upsert_landmark(kind, fl.x, fl.y, fl.z, full_dim, verified=True, igt_s=igt, merge_blocks=8.0)
                        if lm is not None:
                            out.append(lm.lid)
            # a station picked back up next to its landmark: retire the nearest one
            if pos is not None and self.prev_counts:
                for kind, item in STATION_ITEMS.items():
                    if counts.get(item, 0) > self.prev_counts.get(item, 0):
                        near = [l for l in memory.landmarks.values() if l.kind == kind and l.source == AUTO and math.hypot(l.x - pos.x, l.z - pos.z) <= 6.0]
                        if near:
                            memory.remove_landmark(min(near, key=lambda l: math.hypot(l.x - pos.x, l.z - pos.z)).lid)
                            self.retired += 1
            if view.inventory.known:
                self.prev_counts = counts  # an empty read too (after a death): a table mined back later still counts as a rise
            # spotter sightings with a bearing and a distance: unverified estimates
            fac = view.facing.value_or_none() if view.facing.known else None
            if pos is not None:
                for s in memory.spots.values():
                    if s.yaw is None or s.distance is None or s.confidence < 0.5:
                        continue
                    kind = next((k for sub, k in SPOT_KINDS if sub in s.cls.lower()), None)
                    if kind is None:
                        continue
                    pitch = s.pitch if s.pitch is not None else (fac.pitch if fac is not None else 0.0)
                    yaw, pr = math.radians(s.yaw), math.radians(pitch)
                    hd = s.distance * math.cos(pr)
                    x, z = pos.x - hd * math.sin(yaw), pos.z + hd * math.cos(yaw)
                    y = pos.y + EYE_HEIGHT - s.distance * math.sin(pr)
                    lm = memory.upsert_landmark(kind, x, y, z, full_dim, verified=False, igt_s=igt, radius=max(4.0, 0.25 * s.distance), merge_blocks=6.0)
                    if lm is not None:
                        out.append(lm.lid)
        except Exception:  # noqa: BLE001 - advice only: never break a decision cycle
            return out
        self.added = sum(1 for l in memory.landmarks.values() if l.source == AUTO)
        return out

    # -- reliability -------------------------------------------------------------------------------------------------
    @staticmethod
    def reliability(memory: CommanderMemory) -> dict[str, Reliability]:
        return {k: Reliability(r.ok, r.failed, r.last_reason) for k, r in memory.skills.items()}

    # -- packet text -------------------------------------------------------------------------------------------------
    def on_death(self, igt_s: float | None = None) -> None:
        """A death drops the inventory: sticky progress is cleared (the supervisor's ledger milestones stay)."""
        self.achieved.clear()
        self.misses.clear()
        if igt_s is not None:
            self.death_igt_s = igt_s

    def _sit(self, view: Any, f3: Any, memory: CommanderMemory) -> Situation:
        self.observe(view, f3, memory)
        sit = self.situation(view, f3, memory)
        if sit.dead:
            if not self._death_seen:  # one death episode, however many decisions see the death screen
                self.on_death(sit.igt_s)
                sit.since_death_s = 0.0
            self._death_seen = True
            self.achieved.clear()
        elif sit.inventory is not None:
            self._death_seen = False
            now = self.ladder.done_set(sit)
            for mid in [a for a in self.achieved if self.ladder.by_id.get(a) is not None and self.ladder.by_id[a].held]:
                if mid in now:
                    self.misses.pop(mid, None)
                    continue
                self.misses[mid] = self.misses.get(mid, 0) + 1
                if self.misses[mid] >= HELD_MISSES:  # broken or lost: rebuild it (wooden 59 uses, stone 131)
                    self.achieved.discard(mid)
                    self.misses.pop(mid, None)
            self.achieved = self.ladder.done_set(sit, self.achieved)
        self.last_sit = sit
        return sit

    def next_text(self, view: Any, f3: Any, memory: CommanderMemory) -> str:
        sit = self._sit(view, f3, memory)
        return self.ladder.render_next(sit, achieved=self.achieved, reliability=self.reliability(memory))

    def phase_card(self, card: Any, view: Any, f3: Any, memory: CommanderMemory) -> str:
        sit = self._sit(view, f3, memory)
        m = self.ladder.current(sit, self.achieved)
        if m is None and sit.inventory is None and not sit.dead:
            m = self._card_m  # an unread inventory for a moment: keep the cached card instead of flapping to the whole one
        self._card_m = m
        return self.ladder.focused_card(card, m)

    def summary(self) -> dict[str, Any]:
        return {"achieved": sorted(self.achieved), "auto_landmarks": self.added, "retired_landmarks": self.retired, "last_death_igt_s": self.death_igt_s}

    # -- the objective's target ------------------------------------------------------------------------------------------
    def active_milestone(self) -> Any:
        """The milestone the NEXT block is about (None: not known yet)."""
        m = None
        if self.last_sit is not None:
            try:
                m = self.ladder.current(self.last_sit, self.achieved)
            except Exception:  # noqa: BLE001
                m = None
        return m or self._card_m

    def objective_landmark(self, memory: CommanderMemory, here: tuple[float, float] | None, within: float) -> Any:
        """The verified landmark the current how-to line works at, when it lies within ``within`` blocks of ``here``
        (x, z); else None. It is the nearest landmark of the kinds named by the first tactic of the active milestone whose
        condition holds (portal_frame: the lava pool build_portal casts at; water_bucket: the water to fill at). Advice
        that would send the agent away from it is worded for it (``CommanderPlanner.advise``; live S2_portal 2026-10-09
        105710: "stuck ... options: go somewhere new (MAP frontier)" 6 b from the only known pool, and the model left)."""
        m, sit = self.active_milestone(), self.last_sit
        if m is None or sit is None or here is None:
            return None
        for t in m.tactics:
            try:
                if not self.ladder.holds(t.when, sit):
                    continue
            except Exception:  # noqa: BLE001
                return None
            if not t.when.landmark:
                return None
            kinds = set(t.when.landmark)
            near = [
                (math.hypot(l.x - here[0], l.z - here[1]), l)
                for l in memory.landmarks.values()
                if l.verified and l.kind in kinds and (l.dimension is None or sit.dim is None or str(l.dimension).removeprefix("minecraft:") == sit.dim)
            ]
            near = [(d, l) for d, l in near if d <= within]
            return min(near, key=lambda x: x[0])[1] if near else None
        return None


def note_actions(memory: CommanderMemory, names: Iterable[str], result: str, reason: str = "", detail: str = "") -> None:
    """Count a Direct item's result per action: a batch of primitives that failed is charged to the
    action its detail names first (``craft_item ... -> motor.screen_unreadable``), else the last one."""
    ns = list(names)
    if not ns:
        return
    if result in ("OK", "ALREADY", "UNVERIFIED"):
        for n in ns:
            memory.note_skill(n, result)
        return
    d = detail.strip()
    blame = next((n for n in ns if d.startswith(n + " ") or d.startswith(n + "(")), ns[-1])
    memory.note_skill(blame, result, reason)


__all__ = ["BLOCK_KINDS", "ProgressionHook", "block_kind", "note_actions"]
