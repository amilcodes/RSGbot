"""The progression ladder: ordered milestones with how-to tactics, time targets and rules.

``rsg/knowledge/data/progression.yaml`` holds the safe structureless route as milestones (logs ->
table -> wooden pickaxe -> first stone -> ... -> portal -> Nether -> ... -> dragon). Each milestone
names its preconditions (``requires``), when it counts as done (inventory, landmarks, supervisor
milestones, dimension), a cumulative IGT target, tactics chosen from the situation (the first whose
condition holds), fallbacks for when it runs late, cues, the skills that serve it and the phase-card
steps that concern it. General rules (dusk, night on the surface, hunger, creepers, deep lava) apply
whatever the milestone.

This module is pure: a :class:`Situation` (plain readings) in, text out. The Commander side
(:mod:`rsg.commander.progression`) builds the Situation from the WorldView, F3 and memory and puts
the NEXT block into the shared packet when ``commander.progression_context`` is on (OFF by default).

Nothing here decides anything: the text is advice in the packet; gates, reflexes and the
supervisor's deadlines are unchanged. Numbers follow the 1.16.1 jar fact-check (DECISIONS
2026-10-07 progression context).
"""

from __future__ import annotations

import dataclasses
import fnmatch
import functools
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.knowledge import PhaseCard, PhaseId, estimate_tokens, lint_text_against_rejected_claims
from rsg.core.version import GAME_VERSION

DATA_FILE = Path(__file__).parent / "data" / "progression.yaml"
NEXT_MAX_TOKENS = 250
DEATH_NOTE_S = 300.0
"""IGT after a death during which NEXT says the dropped items come first (item despawn: 6000 ticks)."""
"""Budget of the NEXT block (``estimate_tokens``, conservative ~3.5 chars per token)."""

PHASE_ORDER: tuple[str, ...] = tuple(p.value for p in PhaseId)
TEMPLATE_RE = re.compile(r"\{([^{}]*)\}")
_TEMPLATE_OK = re.compile(r"^(y([+-]\d{1,3})?|lm:[a-z_]+(\|[a-z_]+)*|have:#?[a-z0-9_:]+|target|food|health|hunger)$")


class Weighted(BaseModel):
    """``sum(weight * count(item)) >= n`` (crafted products count back toward their inputs)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: dict[str, float]
    n: float = Field(gt=0)


class When(BaseModel):
    """A condition on the situation: every given key must hold; an unknown reading never holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    have: dict[str, int] = Field(default_factory=dict)
    lacks: tuple[str, ...] = ()
    weighted: Weighted | None = None
    y_above: float | None = None
    y_below: float | None = None
    dim: str | None = None
    day_between: tuple[int, int] | None = None
    food_at_most: int | None = None
    health_below: float | None = None
    sky_light_at_least: int | None = None
    target: tuple[str, ...] = ()
    seen: tuple[str, ...] = ()
    heard: tuple[str, ...] = ()
    biome: tuple[str, ...] = ()
    landmark: tuple[str, ...] = ()
    landmark_within: float | None = None  # `landmark` must be this close (horizontal blocks; unknown position: any)
    no_landmark: tuple[str, ...] = ()
    milestone: tuple[str, ...] = ()
    food_points_at_least: float | None = None
    failing: tuple[str, ...] = ()  # every listed action is unreliable this attempt (the skill record)
    # objective-tree keys (docs/OBJECTIVE_TREE.md 7; no ladder milestone or rule uses them, so NEXT is unchanged):
    screen: tuple[str, ...] = ()  # the screen reader names one of these screens (crafting_table, furnace, inventory ...)
    holding: tuple[str, ...] = ()  # the selected hotbar item is one of these (fnmatch on the bare or namespaced id)
    moved_at_least: float | None = None  # horizontal blocks from the position bound when the tree step became active
    descended_at_least: float | None = None  # blocks below the feet Y bound when the tree step became active

    def items(self) -> set[str]:
        out = set(self.have) | set(self.lacks)
        if self.weighted is not None:
            out |= set(self.weighted.items)
        return out


class Tactic(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    when: When = When()
    do: tuple[str, ...]
    skill: str | None = None  # the action the lines rely on; unreliable this attempt -> alt lines
    alt: tuple[str, ...] = ()


class Route(BaseModel):
    """One alternative of a milestone (objective tree OR node; NEXT ignores routes). ``tactics`` index the
    milestone's tactics (one copy of the text); ``do`` lines are only for routes no tactic describes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    title: str = Field(max_length=60)
    tactics: tuple[int, ...] = ()
    do: tuple[str, ...] = ()
    fallback: str | None = None  # a phases.yaml fallback id: FallbackTriggered / DeadlineExpired with it switches here
    deadline: str | None = None  # a phases.yaml deadline id that switches here
    default: bool = False
    splits: tuple[str, ...] | None = None  # procedures allowed under this route (None: the milestone's splits)


class MilestoneBudget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attempts: int = Field(4, ge=1, le=20)  # charged results without new evidence before the node is stuck
    late_s: float = Field(60.0, ge=0)  # IGT past target_s before the node is late


class ProcStep(BaseModel):
    """One step of a split procedure: ``done`` is evidence alternatives, or ``milestone`` (the milestone's own done)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    do: str
    done: tuple[When, ...] | Literal["milestone"]


class Milestone(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    phase: PhaseId
    title: str = Field(max_length=60)
    requires: tuple[str, ...] = ()
    implies: tuple[str, ...] | None = None  # done here proves these done too (None: the requires)
    optional: bool = False  # never the current step of NEXT / TREE (still listed with its tactics; the model may pick it up)
    held: bool = False  # a tool the route keeps using: done only while held (the hook drops it after repeated misses)
    done: tuple[When, ...] = Field(min_length=1)
    target_s: int = Field(ge=0)
    skills: tuple[str, ...] = ()
    card_steps: tuple[int, ...] = ()
    card_fallbacks: tuple[int, ...] = ()
    tactics: tuple[Tactic, ...] = Field(min_length=1)
    behind: tuple[str, ...] = ()
    cues: tuple[str, ...] = ()
    # objective-tree keys (docs/OBJECTIVE_TREE.md 7; the NEXT renderer ignores them)
    routes: tuple[Route, ...] = ()
    splits: tuple[str, ...] = ()  # procedure names a stuck node of this milestone may be split into
    aim: tuple[str, ...] = ()  # F3 targeted-block patterns a procedure's {aim} target means for this milestone
    budget: MilestoneBudget | None = None

    @model_validator(mode="after")
    def _routes(self) -> "Milestone":
        if self.routes:
            if len(self.routes) < 2:
                raise ValueError(f"{self.id}: routes need at least two alternatives")
            if len({r.id for r in self.routes}) != len(self.routes):
                raise ValueError(f"{self.id}: duplicate route id")
            if sum(r.default for r in self.routes) != 1:
                raise ValueError(f"{self.id}: exactly one route is the default")
            for r in self.routes:
                for i in r.tactics:
                    if not 0 <= i < len(self.tactics):
                        raise ValueError(f"{self.id}.{r.id}: tactic index {i} out of range")
                if not r.tactics and not r.do and not r.fallback:
                    raise ValueError(f"{self.id}.{r.id}: a route needs tactics, do lines or a fallback")
        return self

    @property
    def implied(self) -> tuple[str, ...]:
        return self.requires if self.implies is None else self.implies


class Rule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    priority: int = Field(5, ge=0, le=9)
    when: When
    text: str


class ProgressionFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    authority: str
    sources: tuple[str, ...] = ()
    milestones: tuple[Milestone, ...]
    rules: tuple[Rule, ...] = ()
    skill_hints: dict[str, str] = Field(default_factory=dict)
    procedures: dict[str, tuple[ProcStep, ...]] = Field(default_factory=dict)  # objective-tree split templates

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != GAME_VERSION:
            raise ValueError(f"the progression ladder is pinned to {GAME_VERSION}")
        return v

    @model_validator(mode="after")
    def _graph(self) -> "ProgressionFile":
        seen: dict[str, Milestone] = {}
        for m in self.milestones:
            if m.id in seen:
                raise ValueError(f"duplicate milestone {m.id}")
            for r in m.requires:
                if r not in seen:
                    raise ValueError(f"{m.id} requires {r}, which is not an earlier milestone (the ladder is ordered)")
                if seen[r].target_s > m.target_s:
                    raise ValueError(f"{m.id} target {m.target_s}s is before its requirement {r} ({seen[r].target_s}s)")
            for r in m.implies or ():
                if r not in seen:
                    raise ValueError(f"{m.id} implies {r}, which is not an earlier milestone")
            seen[m.id] = m
        if len({r.id for r in self.rules}) != len(self.rules):
            raise ValueError("duplicate rule id")
        for m in self.milestones:
            for sp in m.splits:
                if sp not in self.procedures:
                    raise ValueError(f"{m.id}: split {sp} is not a procedure")
        for name, steps in self.procedures.items():
            if not 1 <= len(steps) <= 6:
                raise ValueError(f"procedure {name}: 1 to 6 steps")
            if len({st.id for st in steps}) != len(steps):
                raise ValueError(f"procedure {name}: duplicate step id")
        return self

    def milestone(self, mid: str) -> Milestone:
        return next(m for m in self.milestones if m.id == mid)

    def texts(self) -> Iterable[str]:
        for m in self.milestones:
            yield m.title
            for t in m.tactics:
                yield from t.do
                yield from t.alt
            yield from m.behind
            yield from m.cues
            for rt in m.routes:
                yield rt.title
                yield from rt.do
        for steps in self.procedures.values():
            for st in steps:
                yield st.do
        for r in self.rules:
            yield r.text
        yield from self.skill_hints.values()


@dataclass(frozen=True)
class LandmarkRef:
    kind: str
    x: float
    y: float | None
    z: float
    dimension: str | None = None


@dataclass
class Situation:
    """Plain readings for one decision (None / empty = unknown). Item ids are namespaced."""

    igt_s: float
    phase: str | None = None
    inventory: Mapping[str, int] | None = None
    pos: tuple[float, float, float] | None = None
    dim: str | None = None  # overworld | the_nether | the_end
    day_tick: int | None = None
    hunger: int | None = None
    health: float | None = None
    sky_light: int | None = None
    target: str | None = None
    seen: tuple[str, ...] = ()
    heard: tuple[str, ...] = ()
    biome: str | None = None
    landmarks: tuple[LandmarkRef, ...] = ()
    milestones: frozenset[str] = frozenset()
    food_points: float | None = None
    dead: bool = False
    since_death_s: float | None = None  # IGT since the last death this attempt (None: no death)
    failing: frozenset[str] = frozenset()  # actions unreliable this attempt (render_next fills it from the record)
    screen: str | None = None  # the screen reader's screen (objective tree only; None: unknown / not read)
    holding: str | None = None  # the selected hotbar item (objective tree only)

    @property
    def y(self) -> float | None:
        return None if self.pos is None else self.pos[1]


def ns(item: str) -> str:
    return item if item.startswith(("#", "minecraft:")) else f"minecraft:{item}"


def bare(item: str) -> str:
    return item.removeprefix("minecraft:")


def _mmss(s: float) -> str:
    s = max(0, int(round(s)))
    return f"{s // 60}:{s % 60:02d}"


@dataclass
class Reliability:
    ok: int = 0
    failed: int = 0
    last_reason: str = ""

    @property
    def unreliable(self) -> bool:
        return self.failed >= 2 and self.failed > self.ok


class Ladder:
    """Evaluates the ladder against a :class:`Situation` (``members`` resolves ``#group`` items)."""

    def __init__(self, data: ProgressionFile, members: Callable[[str], Sequence[str]] | None = None) -> None:
        self.data = data
        self.members = members or (lambda g: (g,))
        self.by_id = {m.id: m for m in data.milestones}
        self.dependents: dict[str, list[str]] = {m.id: [] for m in data.milestones}
        for m in data.milestones:
            for r in m.requires:
                self.dependents[r].append(m.id)

    # -- conditions ------------------------------------------------------------------------------------------------
    def count(self, sit: Situation, item: str) -> int | None:
        if sit.inventory is None:
            return None
        it = ns(item)
        ids = self.members(it) if it.startswith("#") else (it,)
        return sum(int(sit.inventory.get(i, 0)) for i in ids)

    def weighted(self, sit: Situation, w: Weighted) -> float | None:
        if sit.inventory is None:
            return None
        return sum(wt * (self.count(sit, i) or 0) for i, wt in w.items.items())

    def nearest(self, sit: Situation, kinds: Sequence[str]) -> LandmarkRef | None:
        ls = [l for l in sit.landmarks if l.kind in kinds and (l.dimension is None or sit.dim is None or bare(l.dimension) == sit.dim)]
        if not ls:
            return None
        if sit.pos is None:
            return ls[0]
        return min(ls, key=lambda l: (l.x - sit.pos[0]) ** 2 + (l.z - sit.pos[2]) ** 2)  # type: ignore[index]

    def holds(self, w: When, sit: Situation) -> bool:  # noqa: C901 - one flat check per key
        for item, n in w.have.items():
            c = self.count(sit, item)
            if c is None or c < n:
                return False
        for item in w.lacks:
            c = self.count(sit, item)
            if c is None or c > 0:
                return False
        if w.weighted is not None:
            v = self.weighted(sit, w.weighted)
            if v is None or v < w.weighted.n:
                return False
        if w.y_above is not None and (sit.y is None or not sit.y > w.y_above):
            return False
        if w.y_below is not None and (sit.y is None or not sit.y < w.y_below):
            return False
        if w.dim is not None and sit.dim != w.dim:
            return False
        if w.day_between is not None and (sit.day_tick is None or not w.day_between[0] <= sit.day_tick <= w.day_between[1]):
            return False
        if w.food_at_most is not None and (sit.hunger is None or sit.hunger > w.food_at_most):
            return False
        if w.health_below is not None and (sit.health is None or not sit.health < w.health_below):
            return False
        if w.sky_light_at_least is not None and (sit.sky_light is None or sit.sky_light < w.sky_light_at_least):
            return False
        if w.target and (sit.target is None or not any(fnmatch.fnmatch(sit.target, p) or fnmatch.fnmatch(bare(sit.target), p) for p in w.target)):
            return False
        if w.seen and not any(s in x for s in w.seen for x in sit.seen):
            return False
        if w.heard and not any(s in x for s in w.heard for x in sit.heard):
            return False
        if w.biome and (sit.biome is None or not any(fnmatch.fnmatch(sit.biome, p) for p in w.biome)):
            return False
        if w.landmark:
            lm = self.nearest(sit, w.landmark)
            if lm is None:
                return False
            if w.landmark_within is not None and sit.pos is not None and math.hypot(lm.x - sit.pos[0], lm.z - sit.pos[2]) > w.landmark_within:
                return False
        if w.no_landmark and self.nearest(sit, w.no_landmark) is not None:
            return False
        if w.milestone and not set(w.milestone) & sit.milestones:
            return False
        if w.food_points_at_least is not None and (sit.food_points is None or sit.food_points < w.food_points_at_least):
            return False
        if w.failing and not set(w.failing) <= sit.failing:
            return False
        if w.screen and (sit.screen is None or sit.screen not in w.screen):
            return False
        if w.holding and (sit.holding is None or not any(fnmatch.fnmatch(sit.holding, p) or fnmatch.fnmatch(bare(sit.holding), p) for p in w.holding)):
            return False
        if (w.moved_at_least is not None or w.descended_at_least is not None) and not self.holds_bound(w, sit, None):
            return False
        return True

    @staticmethod
    def holds_bound(w: When, sit: Situation, origin: tuple[float, float, float] | None) -> bool:
        """The position-relative keys against ``origin`` (the position bound when a tree step became
        active); without an origin or a position they never hold."""
        if w.moved_at_least is None and w.descended_at_least is None:
            return True
        if origin is None or sit.pos is None:
            return False
        if w.moved_at_least is not None and math.hypot(sit.pos[0] - origin[0], sit.pos[2] - origin[2]) < w.moved_at_least:
            return False
        if w.descended_at_least is not None and origin[1] - sit.pos[1] < w.descended_at_least:
            return False
        return True

    # -- progress -----------------------------------------------------------------------------------------------------
    def done_set(self, sit: Situation, achieved: Iterable[str] = ()) -> set[str]:
        """Milestones done now (or ``achieved`` earlier this attempt), closed over ``implies``: a wooden
        pickaxe proves the table and the logs (used up to make it), cobblestone does not prove a pickaxe."""
        done = {a for a in achieved if a in self.by_id} | {m.id for m in self.data.milestones if any(self.holds(w, sit) for w in m.done)}
        stack = list(done)
        while stack:
            for r in self.by_id[stack.pop()].implied:
                if r not in done:
                    done.add(r)
                    stack.append(r)
        return done

    @staticmethod
    def _by_inventory(m: Milestone) -> bool:
        return any(w.have or w.lacks or w.weighted is not None for w in m.done)

    def rebuild_root(self, m: Milestone, done: set[str]) -> Milestone:
        """Walk back from ``m`` through its first not-done requirement while that requirement is an
        inventory milestone (a lost kit item: a death, lava, a broken tool), across phases. The walk
        stops at a milestone known only from the supervisor's ledger, a landmark or the dimension
        (a segment that starts mid-route has none of those for earlier phases)."""
        while True:
            miss = [self.by_id[r] for r in m.requires if r not in done]
            if not miss or not self._by_inventory(miss[0]):
                return m
            m = miss[0]

    def upcoming(self, sit: Situation, done: set[str], n: int = 3) -> list[Milestone]:
        """The current milestone (the first in ladder order that is not done and whose requirements are
        all done), then the next ``n - 1`` not-done milestones after it in ladder order. Milestones of a
        phase the supervisor has already left are skipped, unless none of the rest is ready: then the
        missing kit of an earlier phase comes first (:meth:`rebuild_root`)."""
        floor = PHASE_ORDER.index(sit.phase) if sit.phase in PHASE_ORDER else 0
        todo = [m for m in self.data.milestones if m.id not in done and not m.optional and PHASE_ORDER.index(m.phase.value) >= floor]
        if not todo:
            return []
        first = next((m for m in todo if all(r in done for r in m.requires)), None)
        if first is None:
            first = self.rebuild_root(todo[0], done)
            if first is not todo[0]:
                order = [m.id for m in self.data.milestones]
                i = order.index(first.id)
                return [first, *[m for m in self.data.milestones[i + 1 :] if m.id not in done][: n - 1]]
        return [first, *[m for m in todo if m is not first][: n - 1]]

    def tactic_lines(self, m: Milestone, sit: Situation, rel: Mapping[str, Reliability]) -> list[str]:
        for t in m.tactics:
            if self.holds(t.when, sit):
                r = rel.get(t.skill or "")
                return list(t.alt if (r is not None and r.unreliable and t.alt) else t.do)
        return []

    def progress_line(self, m: Milestone, sit: Situation) -> str:
        w = m.done[0]
        if w.weighted is not None:
            v = self.weighted(sit, w.weighted)
            if v is not None:
                first = bare(next(iter(w.weighted.items))).lstrip("#")
                return f"have {v:g}/{w.weighted.n:g} {first} (products made from it count)"
        if w.have:
            parts = []
            for item, n in w.have.items():
                c = self.count(sit, item)
                parts.append(f"{bare(item).lstrip('#')} {'?' if c is None else c}/{n}")
            return "have " + ", ".join(parts)
        if w.food_points_at_least is not None:
            return f"food points {'?' if sit.food_points is None else f'{sit.food_points:.0f}'}/{w.food_points_at_least:g}"
        return ""

    def fill(self, text: str, sit: Situation) -> str:
        def sub(mt: re.Match[str]) -> str:
            key = mt.group(1)
            if key.startswith("y"):
                if sit.y is None:
                    return "?"
                off = int(key[1:]) if len(key) > 1 else 0
                return str(int(sit.y // 1) + off)
            if key.startswith("lm:"):
                lm = self.nearest(sit, key[3:].split("|"))
                if lm is None:
                    return "(none recorded)"
                d = ""
                if sit.pos is not None:
                    d = f", {((lm.x - sit.pos[0]) ** 2 + (lm.z - sit.pos[2]) ** 2) ** 0.5:.0f}b away"
                return f"({lm.x:.0f} {'?' if lm.y is None else f'{lm.y:.0f}'} {lm.z:.0f}{d})"
            if key.startswith("have:"):
                c = self.count(sit, key[5:])
                return "?" if c is None else str(c)
            if key == "target":
                return bare(sit.target) if sit.target else "unknown"
            if key == "food":
                return "?" if sit.food_points is None else f"{sit.food_points:.0f}"
            if key == "health":
                return "?" if sit.health is None else f"{sit.health:g}"
            if key == "hunger":
                return "?" if sit.hunger is None else str(sit.hunger)
            return mt.group(0)

        return TEMPLATE_RE.sub(sub, text)

    def rules_now(self, sit: Situation, limit: int = 2) -> list[str]:
        rs = sorted((r for r in self.data.rules if self.holds(r.when, sit)), key=lambda r: r.priority)
        return [self.fill(r.text, sit) for r in rs[:limit]]

    # -- the NEXT block -------------------------------------------------------------------------------------------------
    def render_next(self, sit: Situation, *, achieved: Iterable[str] = (), reliability: Mapping[str, Reliability] | None = None, max_tokens: int = NEXT_MAX_TOKENS) -> str:
        """The NEXT packet block (<= ``max_tokens`` by :func:`estimate_tokens`): the current milestone with
        its time target and how far ahead / behind, 1-3 concrete how-to lines chosen from the situation,
        the next milestones, the rules that apply now and the skills that keep failing."""
        rel = dict(reliability or {})
        achieved = tuple(achieved)
        head = "code-computed from inventory, phase and IGT; advice: gates, reflexes and deadlines still decide"
        fresh = self.fresh_start(sit, achieved)
        if fresh is not None:
            sit = fresh
            head += "; inventory not read yet, assumed empty (fresh world)"
        if sit.inventory is None:
            return f"({head})\ninventory unknown: reread the inventory first, then the next milestone can be computed"
        sit = dataclasses.replace(sit, failing=frozenset(k for k, r in rel.items() if r.unreliable))
        done = self.done_set(sit, achieved)
        nxt = self.upcoming(sit, done)
        rules = self.rules_now(sit)
        skills = self.skill_lines(rel)
        if not nxt:
            body = ["now: every ladder milestone is done; follow the phase card"]
            return "\n".join([f"({head})", *body, *(f"rule: {r}" for r in rules)])
        m = nxt[0]
        delta = sit.igt_s - m.target_s
        pace = f"behind by {_mmss(delta)}" if delta > 0 else f"{_mmss(-delta)} to spare"
        total = len([x for x in self.data.milestones if x.phase == m.phase])
        idx = 1 + [x.id for x in self.data.milestones if x.phase == m.phase].index(m.id)
        lost = sit.phase in PHASE_ORDER and PHASE_ORDER.index(m.phase.value) < PHASE_ORDER.index(sit.phase)  # type: ignore[arg-type]
        where = f"lost kit of {m.phase.value}, rebuild it" if lost else f"{idx}/{total} of {m.phase.value}"
        # a rebuilt milestone's world-start target says nothing about pace: no target, no 'late' line
        now = f"now: {m.title} [{m.id}, {where}]" + (f"; IGT {_mmss(sit.igt_s)}" if lost else f"; target IGT {_mmss(m.target_s)}, now {_mmss(sit.igt_s)} ({pace})")
        prog = self.progress_line(m, sit)
        if sit.since_death_s is not None and sit.since_death_s < DEATH_NOTE_S:
            # a death drops the inventory: the supervisor's death recovery (a corpse run) outranks rebuilding
            prog = (f"{prog}; " if prog else "") + f"died {_mmss(sit.since_death_s)} ago: dropped items despawn 5:00 after it (lava burns them); a death recovery goes first"
        how = [self.fill(t, sit) for t in self.tactic_lines(m, sit, rel)]
        late = [self.fill(t, sit) for t in m.behind] if delta >= 60 and not lost else []
        then = "then: " + "; ".join(f"{x.title} (by {_mmss(x.target_s)})" for x in nxt[1:]) if len(nxt) > 1 else ""
        cue = [self.fill(c, sit) for c in m.cues[:1]]

        def build(n_how: int, n_rules: int, n_skills: int, with_late: bool, with_then: bool, with_cue: bool, with_prog: bool) -> str:
            lines = [f"({head})", now]
            if prog and with_prog:
                lines.append(f"  {prog}")
            lines += [f"  do: {h}" for h in how[:n_how]]
            if with_late:
                lines += [f"  late: {x}" for x in late[:1]]
            if with_cue:
                lines += [f"  know: {c}" for c in cue]
            if then and with_then:
                lines.append(then)
            lines += [f"rule now: {r}" for r in rules[:n_rules]]
            lines += [f"skill record: {s}" for s in skills[:n_skills]]
            return "\n".join(lines)

        # trim from the least to the most useful until it fits (safety rules outlast pace and preview lines)
        for args in (
            (3, 2, 2, True, True, True, True),
            (3, 2, 2, True, True, False, True),
            (3, 2, 2, False, True, False, True),
            (3, 2, 2, False, False, False, True),
            (3, 2, 1, False, False, False, True),
            (2, 2, 1, False, False, False, True),
            (2, 1, 1, False, False, False, True),
            (1, 1, 1, False, False, False, True),
            (1, 1, 0, False, False, False, True),
            (1, 0, 0, False, False, False, False),
        ):
            text = build(*args)
            if estimate_tokens(text) <= max_tokens:
                return text
        return text[: int(max_tokens * 3.5) - 4] + " ..."

    def skill_lines(self, rel: Mapping[str, Reliability], limit: int = 3) -> list[str]:
        rows = sorted(((k, r) for k, r in rel.items() if r.failed > 0), key=lambda t: (-(t[1].failed - t[1].ok), -t[1].failed, t[0]))[:limit]
        bad = {k for k, r in rel.items() if r.unreliable}
        out = []
        for k, r in rows:
            s = f"{k} {r.ok}/{r.ok + r.failed} ok"
            if r.last_reason:
                s += f" (last fail {r.last_reason[:60]})"
            if r.unreliable:
                hint = self.data.skill_hints.get(k)
                # a hint that sends the agent to another action that keeps failing too is a loop (replay 2026-10-07:
                # craft -> craft_item -> craft); say so instead of pointing back and forth
                also = sorted(b for b in bad - {k} if hint and re.search(rf"\b{re.escape(b)}\b", hint))
                if also:
                    hint = f"its usual alternative {', '.join(also)} fails too; change the setup, not the call"
                s += "; do not retry it unchanged" + (f": {hint}" if hint else "")
            out.append(s)
        return out

    # -- the phase card trimmed to the milestone ----------------------------------------------------------------------
    FRESH_WORLD_S = 60.0

    def fresh_start(self, sit: Situation, achieved: Iterable[str] = ()) -> Situation | None:
        """An unread inventory in the first minute of a fresh world with nothing achieved is empty
        (RSG starts with nothing held): the ladder can start at the logs. None otherwise."""
        if sit.inventory is not None or sit.igt_s >= self.FRESH_WORLD_S or any(True for _ in achieved) or sit.milestones:
            return None
        if sit.phase not in (None, PHASE_ORDER[0]):  # a segment that starts later holds a kit (declared or not)
            return None
        return dataclasses.replace(sit, inventory={})

    def current(self, sit: Situation, achieved: Iterable[str] = ()) -> Milestone | None:
        achieved = tuple(achieved)
        sit = self.fresh_start(sit, achieved) or sit
        if sit.inventory is None:
            return None
        nxt = self.upcoming(sit, self.done_set(sit, achieved), n=1)
        return nxt[0] if nxt else None

    @staticmethod
    def focused_card(card: PhaseCard, m: Milestone | None) -> str:
        """The phase card cut to the steps and fallbacks of milestone ``m`` (the whole card when ``m``
        is None, belongs to another phase or names no steps). Entry and exit stay."""
        if m is None or m.phase != card.phase_id or not m.card_steps:
            return card.render()
        lines = [f"PHASE {card.phase_id.value}: {card.title} (trimmed to the current milestone: {m.title}; NEXT has the live step)", f"ENTRY: {card.entry}", "STEPS (of this milestone):"]
        lines += [f"  {i}. {card.steps[i - 1]}" for i in m.card_steps if 1 <= i <= len(card.steps)]
        lines.append(f"EXIT: {card.exit}")
        fb = [card.fallbacks[i - 1] for i in m.card_fallbacks if 1 <= i <= len(card.fallbacks)]
        if fb:
            lines.append("FALLBACKS:")
            lines += [f"  - {f}" for f in fb]
        return "\n".join(lines)


# --- loading and lint ---------------------------------------------------------------------------------------------------


def read_progression(path: Path | str | None = None) -> ProgressionFile:
    p = Path(path) if path is not None else DATA_FILE
    return ProgressionFile.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))


@functools.cache
def default_progression() -> ProgressionFile:
    return read_progression()


def lint_tree_data(pf: ProgressionFile, phases: Any = None) -> list[str]:
    """The objective-tree keys (docs/OBJECTIVE_TREE.md 7): every route and procedure resolves, every
    procedure step has code evidence (no empty condition), route fallback and deadline ids exist in the
    phase table (when given), and a split procedure ending in ``milestone`` is the last step."""
    probs: list[str] = []
    fbs = {f.id for f in getattr(phases, "fallbacks", ())} if phases is not None else None
    dls = {d.id for p in getattr(phases, "phases", ()) for d in p.deadlines} if phases is not None else None
    for m in pf.milestones:
        for r in m.routes:
            if fbs is not None and r.fallback is not None and r.fallback not in fbs:
                probs.append(f"{m.id}.{r.id}: unknown fallback {r.fallback}")
            if dls is not None and r.deadline is not None and r.deadline not in dls:
                probs.append(f"{m.id}.{r.id}: unknown deadline {r.deadline}")
        for sp in m.splits:
            if sp not in pf.procedures:
                probs.append(f"{m.id}: split {sp} is not a procedure")
        for r in m.routes:
            for sp in r.splits or ():
                if sp not in m.splits:
                    probs.append(f"{m.id}.{r.id}: route split {sp} is not one of the milestone's splits")
    for m in pf.milestones:
        for sp in m.splits:
            uses_aim = any("{aim}" in w.target for st in pf.procedures.get(sp, ()) if st.done != "milestone" for w in st.done)
            if uses_aim and not m.aim:
                probs.append(f"{m.id}: split {sp} aims at {{aim}} but the milestone has no aim patterns")
    for name, steps in pf.procedures.items():
        for i, st in enumerate(steps):
            if st.done == "milestone":
                if i != len(steps) - 1:
                    probs.append(f"procedure {name}.{st.id}: 'milestone' evidence only on the last step")
                continue
            if not st.done:
                probs.append(f"procedure {name}.{st.id}: no done condition")
            for w in st.done:
                if not w.model_dump(exclude_defaults=True):
                    probs.append(f"procedure {name}.{st.id}: an empty condition always holds (no code evidence)")
    return probs


def lint_progression(pf: ProgressionFile, *, cards: Mapping[str, PhaseCard] | None = None, item_ok: Callable[[str], bool] | None = None, skill_ok: Callable[[str], bool] | None = None) -> list[str]:
    """Contract problems (empty list = clean): templates, rejected claims, card step indices, item and
    skill names (when checkers are given), line lengths, and the objective-tree keys."""
    probs: list[str] = lint_tree_data(pf)
    for t in pf.texts():
        for key in TEMPLATE_RE.findall(t):
            if not _TEMPLATE_OK.match(key):
                probs.append(f"unknown template {{{key}}} in {t[:60]!r}")
        if len(t) > 240:
            probs.append(f"line over 240 chars: {t[:60]!r}")
    hits = lint_text_against_rejected_claims("\n".join(pf.texts()))
    if hits:
        probs.append(f"rejected claims {hits}")
    for m in pf.milestones:
        whens = [*m.done, *(t.when for t in m.tactics)]
        if item_ok is not None:
            for w in whens:
                for it in w.items():
                    if not item_ok(ns(it)):
                        probs.append(f"{m.id}: unknown item {it}")
        if skill_ok is not None:
            for s in (*m.skills, *(t.skill for t in m.tactics if t.skill), *(f for t in m.tactics for f in t.when.failing)):
                if not skill_ok(s):
                    probs.append(f"{m.id}: unknown skill / action {s}")
        if cards is not None:
            c = cards.get(m.phase.value)
            if c is None:
                probs.append(f"{m.id}: no phase card {m.phase.value}")
            else:
                if not m.card_steps:
                    probs.append(f"{m.id}: names no card steps")
                for i in m.card_steps:
                    if not 1 <= i <= len(c.steps):
                        probs.append(f"{m.id}: card step {i} out of range 1..{len(c.steps)}")
                for i in m.card_fallbacks:
                    if not 1 <= i <= len(c.fallbacks):
                        probs.append(f"{m.id}: card fallback {i} out of range 1..{len(c.fallbacks)}")
        if not any(not t.when.model_dump(exclude_defaults=True) for t in m.tactics):
            probs.append(f"{m.id}: no unconditional last tactic (some situation would get no how-to)")
    if skill_ok is not None:
        for k in pf.skill_hints:
            if not skill_ok(k):
                probs.append(f"skill hint for unknown action {k}")
    return probs


__all__ = [
    "DATA_FILE",
    "NEXT_MAX_TOKENS",
    "Ladder",
    "LandmarkRef",
    "Milestone",
    "MilestoneBudget",
    "ProcStep",
    "ProgressionFile",
    "Reliability",
    "Route",
    "Rule",
    "Situation",
    "Tactic",
    "Weighted",
    "When",
    "default_progression",
    "lint_progression",
    "lint_tree_data",
    "read_progression",
]


ROUTE_GUIDE = Path(__file__).parent / "data" / "route_guide.md"


def route_guide_text() -> str:
    """The ROUTE GUIDE prompt section (``commander.route_guide``): the whole speedrun route as written advice."""
    return ROUTE_GUIDE.read_text(encoding="utf-8").strip()
