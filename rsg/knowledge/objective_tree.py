"""The objective tree: code owns the tree, the model steers it (docs/OBJECTIVE_TREE.md).

One data source: the nodes are instantiated from the progression ladder (``progression.yaml``:
milestones, routes, split procedures, budgets), the phase table (``phases.yaml``: phases, budgets,
deadlines, fallbacks) and, for item milestones, goal-graph steps supplied by an ``expand`` callable
(the hook walks :class:`~rsg.knowledge.goal_graph.GoalGraph`). There is no second ladder.

Code owns every status: completion only from evidence (:meth:`ObjectiveTree.tick` evaluates the
``done_when`` of every open node against a :class:`~rsg.knowledge.progression.Situation` built from
code readings), dependency order (the active milestone is ``Ladder.upcoming()[0]``, so the tree
and NEXT agree), failure counts, late / stuck flags, deadline route switches, death reopening, held
tool loss, auto-unblocking and, when the model does not steer a stuck node, code steering. The model
steers only through checked :class:`TreeOp` edit ops (:meth:`ObjectiveTree.apply_ops`): ``choose``,
``abandon``, ``split`` (known procedures only), ``order`` (ready siblings only), ``note`` and
``expand``. A rejected op never rejects an answer; its reason shows on the next TREE block.

This module is pure: readings in, text / JSON out. The Commander side
(:mod:`rsg.commander.tree_hook`) builds the Situation, feeds events and results, and writes the
evidence files. Flag ``commander.objective_tree`` (OFF by default).
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

from rsg.core.knowledge import estimate_tokens

from .progression import PHASE_ORDER, Ladder, Milestone, Reliability, Situation, When, _mmss, bare

TREE_MAX_TOKENS = 300
EXPAND_MAX_TOKENS = 600
HELD_MISSES = 3  # straight inventory reads without a held tool before its node reopens (as NEXT)
STUCK_SAME_REASON = 3  # failures with the same reason class (no evidence change) -> stuck
STEER_AFTER = 2  # decisions a stuck node waits for the model before code steers it
STUCK_EPISODES = 2  # stuck episodes without new evidence after which neither code nor a choose op switches back to a route
UNBLOCK_S = 120.0  # IGT seconds after which a blocked node is retried
RECOVERY_S = 300.0  # death recovery window (item despawn: 6000 ticks)
STRUCT_NODE_S = 60.0  # one structural op per node per this many IGT seconds
STRUCT_WINDOW_S = 300.0
STRUCT_WINDOW_N = 6  # structural ops per STRUCT_WINDOW_S
MAX_OPS = 3  # ops per answer
NOTE_CHARS = 120
WHY_CHARS = 120
NOTES_KEPT = 3
SPLIT_DEPTH = 2  # split steps at most this many levels below their milestone
MAX_CHILDREN = 6
ID_RE = re.compile(r"^[a-z0-9_.]{1,60}$")
COORD_RE = re.compile(r"-?\d+(?:\.\d+)?\s*[\s,/]\s*-?\d+(?:\.\d+)?\s*[\s,/]\s*-?\d+(?:\.\d+)?")
OPS = ("choose", "abandon", "split", "order", "note", "expand")
STRUCTURAL = frozenset({"choose", "abandon", "split", "order"})
KEEP_ON_DEATH = frozenset({"ledger", "landmark", "dim", "phase", "segment"})
"""Evidence kinds a death does not reopen (everything else came from the dropped inventory)."""
OK_RESULTS = frozenset({"OK", "VERIFIED", "ALREADY", "UNVERIFIED"})
NEUTRAL_RESULTS = frozenset({"DROPPED", "SKIPPED", "CANCELLED", "YIELDED"})  # YIELDED: advisory control handed back (docs/ADVISORY_CONTROL.md)
HEAD = "TREE (code-kept from inventory / F3 / ledger evidence; steer it with tree ops; only code marks done)"


@dataclass(frozen=True)
class TreeOp:
    """One model edit op (parsed by :mod:`rsg.commander.tree_ops`; validated here)."""

    op: str
    node: str = ""
    alt: str = ""
    template: str = ""
    parent: str = ""
    first: tuple[str, ...] = ()
    text: str = ""
    why: str = ""

    def short(self) -> str:
        if self.op == "choose":
            return f"choose {self.node} {self.alt}"
        if self.op == "split":
            return f"split {self.node} {self.template}"
        if self.op == "order":
            return f"order {self.parent} {','.join(self.first)}"
        return f"{self.op} {self.node}".strip()

    def row(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in dataclasses.asdict(self).items() if v not in ("", ())}


@dataclass
class OpResult:
    op: TreeOp
    accepted: bool
    reason: str = ""

    def line(self) -> str:
        return f"{self.op.short()} {'ok' if self.accepted else 'rejected: ' + self.reason}"


@dataclass(frozen=True)
class GraphStep:
    """One goal-graph step for an item milestone's expansion (``deps``: ids of steps it needs)."""

    sid: str  # stable key: <kind>_<bare item>
    kind: str
    item: str
    text: str
    deps: tuple[str, ...] = ()


@dataclass
class Chosen:
    child: str
    by: str  # code | model | deadline:<id>
    why: str = ""
    igt_s: float = 0.0


@dataclass
class Node:
    id: str
    kind: str  # AND | OR | LEAF
    template: str  # run | phase:<id> | milestone:<id> | route:<m>/<r> | procedure:<name>/<step> | goal_graph:<kind>:<item> | fallback:<id>
    title: str
    milestone: str | None = None
    status: str = "pending"  # pending | active | done | blocked | abandoned
    done_when: tuple[When, ...] = ()
    done_milestone: bool = False  # a procedure step whose evidence is the milestone's own done
    requires: tuple[str, ...] = ()
    target_s: float | None = None
    late_s: float = 60.0
    attempts_budget: int = 4
    ok: int = 0
    failed: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    last_reason: str = ""
    chosen: Chosen | None = None
    evidence: str = ""
    evidence_kind: str = ""
    notes: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    children: list["Node"] = field(default_factory=list)
    do: tuple[str, ...] = ()
    tactics: tuple[int, ...] | None = None
    fallback: str | None = None
    deadline: str | None = None
    locked: dict[str, str] = field(default_factory=dict)  # OR: route id -> the deadline that switched away from it
    prefer: list[str] = field(default_factory=list)  # AND: the model's order preference (child ids)
    origin: tuple[float, float, float] | None = None
    blocked_igt: float | None = None
    blocked_by: str | None = None
    blocked_fp: Any = None
    stuck_decision: int | None = None
    steered: bool = False
    window_reasons: dict[str, int] = field(default_factory=dict)
    window_attempts: int = 0
    progress_key: Any = None
    tried: set[str] = field(default_factory=set)  # procedures applied or abandoned under this node
    streak_reason: str = ""
    streak: int = 0
    expires_igt: float | None = None
    split_by: str | None = None
    carried: dict[str, int] = field(default_factory=dict)  # tries and failure reasons of dropped children ("" = tries)
    stuck_n: int = 0  # stuck episodes since the progress key last changed (review 2026-10-07: route flip-flops)

    @property
    def terminal(self) -> bool:
        return self.status in ("done", "abandoned")

    def walk(self) -> Iterable["Node"]:
        yield self
        for c in self.children:
            yield from c.walk()

    def tries(self) -> int:
        return sum(n.ok + n.failed + n.carried.get("", 0) for n in self.walk())

    def drop_children(self) -> None:
        """Forget the children (an abandoned / dropped split, a rebuilt expansion) but keep their tries and reasons."""
        for c in self.children:
            for x in c.walk():
                self.carried[""] = self.carried.get("", 0) + x.ok + x.failed + x.carried.get("", 0)
                for k, v in [*x.reasons.items(), *((k, v) for k, v in x.carried.items() if k)]:
                    self.carried[k] = self.carried.get(k, 0) + v
        self.children = []

    def top_reason(self) -> tuple[str, int]:
        agg: dict[str, int] = {}
        for n in self.walk():
            for k, v in [*n.reasons.items(), *((k, v) for k, v in n.carried.items() if k)]:
                agg[k] = agg.get(k, 0) + v
        if not agg:
            return "", 0
        k = max(sorted(agg), key=lambda r: agg[r])
        return k, agg[k]

    def dump(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "kind": self.kind, "template": self.template, "title": self.title, "status": self.status}
        for k in ("evidence", "evidence_kind", "last_reason", "split_by"):
            v = getattr(self, k)
            if v:
                d[k] = v
        if self.requires:
            d["requires"] = list(self.requires)
        if self.target_s is not None:
            d["target_s"] = self.target_s
        if self.ok or self.failed:
            d["ok"], d["failed"] = self.ok, self.failed
        if self.carried:
            d["carried"] = dict(self.carried)
        if self.reasons:
            d["reasons"] = dict(self.reasons)
        if self.chosen is not None:
            d["chosen"] = dataclasses.asdict(self.chosen)
        if self.locked:
            d["locked"] = dict(self.locked)
        if self.prefer:
            d["prefer"] = list(self.prefer)
        if self.notes:
            d["notes"] = list(self.notes)
        if self.flags:
            d["flags"] = sorted(self.flags)
        if self.tried:
            d["tried"] = sorted(self.tried)
        if self.children:
            d["children"] = [c.dump() for c in self.children]
        return d


def reason_class(reason: str) -> str:
    """``motor.screen_unreadable`` -> ``screen_unreadable`` (the hook passes the Commander's own class when it has one)."""
    r = (reason or "unknown").strip().split(" ", 1)[0]
    return (r.split(".", 1)[1] if "." in r and not r.startswith(("verify:", "death:", "guard:")) else r)[:40]


def evidence_kind(w: When) -> str:
    if w.milestone:
        return "ledger"
    if w.landmark:
        return "landmark"
    if w.dim:
        return "dim"
    if w.have or w.lacks or w.weighted is not None or w.food_points_at_least is not None:
        return "inv"
    if w.screen:
        return "screen"
    return "f3"


def _short_rel(node_id: str, base: str | None) -> str:
    if base and node_id.startswith(base + "."):
        return node_id[len(base):]
    return node_id


class ObjectiveTree:
    """The tree for one attempt. ``expand(milestone, situation, done_ids) -> [GraphStep]`` supplies goal-graph
    steps for the active item milestone (None: no expansion). ``phases`` is the core PhaseTable (or None)."""

    def __init__(
        self,
        ladder: Ladder,
        phases: Any = None,
        *,
        root_title: str = "beat the game (credits)",
        expand: Callable[[Milestone, Situation, set[str]], Sequence[GraphStep]] | None = None,
        sources: Mapping[str, str] | None = None,
    ) -> None:
        self.ladder = ladder
        self.phases = phases
        self.expand_fn = expand
        self.sources = dict(sources or {})
        self.fallback_text: dict[str, str] = {f.id: f.text for f in getattr(phases, "fallbacks", ())}
        self.decision = 0
        self.igt = 0.0
        self.held_misses: dict[str, int] = {}
        self.rows: list[dict[str, Any]] = []
        self.op_results: list[str] = []
        self.struct_times: list[float] = []
        self.node_struct: dict[str, float] = {}
        self.expand_once: str | None = None
        self.recovery: Node | None = None
        self.pre_death_total = 0
        self.inv_total = 0
        self.active_ms: str | None = None
        self.active_leaf: str | None = None
        self.upcoming: list[str] = []
        self.dirty = True
        self.phase_changed = False
        self._want_opus: str | None = None
        self.opus_stuck: set[str] = set()
        self.stats: dict[str, int] = {"ops_accepted": 0, "ops_rejected": 0, "stuck": 0, "code_steers": 0, "status_changes": 0, "longest_same_reason_streak": 0, "deaths": 0, "deadline_switches": 0}
        self._last_tick: tuple[float, int] | None = None
        self._charged_since_tick = False
        self._sit: Situation | None = None
        self.root = self._build(root_title)
        self.by_id: dict[str, Node] = {}
        self.parent: dict[str, str] = {}
        self._index()

    # -- instantiation ------------------------------------------------------------------------------------------
    def _build(self, root_title: str) -> Node:
        root = Node("run", "AND", "run", root_title[:80] or "beat the game (credits)")
        specs = {getattr(p.id, "value", p.id): p for p in getattr(self.phases, "phases", ())}
        for pid in PHASE_ORDER:
            sp = specs.get(pid)
            ph = Node(pid, "AND", f"phase:{pid}", getattr(sp, "title", pid))
            if sp is not None:
                tot = sp.budget_minutes.get("total")
                if tot:
                    ph.do = (f"budget {tot[0]:g}-{tot[1]:g}m",)
            for m in self.ladder.data.milestones:
                if m.phase.value != pid:
                    continue
                ph.children.append(self._milestone_node(m))
            root.children.append(ph)
        return root

    def _milestone_node(self, m: Milestone) -> Node:
        b = m.budget
        n = Node(m.id, "OR" if m.routes else "LEAF", f"milestone:{m.id}", m.title, milestone=m.id, done_when=m.done, requires=m.requires, target_s=float(m.target_s), late_s=b.late_s if b else 60.0, attempts_budget=b.attempts if b else 4)
        for r in m.routes:
            rn = Node(f"{m.id}.{r.id}", "LEAF", f"route:{m.id}/{r.id}", r.title, milestone=m.id, done_when=m.done, tactics=r.tactics, do=r.do, fallback=r.fallback, deadline=r.deadline, late_s=n.late_s, attempts_budget=n.attempts_budget)
            n.children.append(rn)
            if r.default:
                n.chosen = Chosen(rn.id, "code", "default route", 0.0)
        return n

    def _index(self) -> None:
        self.by_id, self.parent = {}, {}

        def rec(n: Node, p: Node | None) -> None:
            self.by_id[n.id] = n
            if p is not None:
                self.parent[n.id] = p.id
            for c in n.children:
                rec(c, n)

        rec(self.root, None)
        if self.recovery is not None:
            self.by_id[self.recovery.id] = self.recovery

    # -- helpers -------------------------------------------------------------------------------------------------
    def node(self, nid: str) -> Node | None:
        return self.by_id.get(nid)

    def resolve(self, nid: str, base: str | None = None) -> Node | None:
        """An id, or one relative to ``base`` (``cave_lava`` under ``lava_found``, ``.g.smelt_iron_ingot`` under a milestone)."""
        nid = (nid or "").strip()
        if not nid:
            return None
        n = self.by_id.get(nid)
        if n is not None:
            return n
        if base is None and nid.startswith("."):
            base = self.active_ms  # the block prints steps relative to the active milestone (".s.craft")
        if base:
            return self.by_id.get(f"{base}.{nid.lstrip('.')}") or self.by_id.get(f"{base}{nid}")
        return None

    def depth_below_milestone(self, n: Node) -> int:
        d, cur = 0, n
        while cur.milestone is not None and cur.id != cur.milestone:
            cur = self.by_id[self.parent[cur.id]]
            d += 1
        return d

    def chain_tried(self, n: Node) -> set[str]:
        """Procedures tried on ``n`` or used / tried by its ancestors up to the milestone (never offered again there)."""
        out: set[str] = set()
        cur: Node | None = n
        while cur is not None:
            out |= cur.tried
            if cur.template.startswith("procedure:"):
                out.add(cur.template.split(":", 1)[1].split("/", 1)[0])
            if cur.split_by:
                out.add(cur.split_by.split(":", 1)[1])
            if cur.milestone is None or cur.id == cur.milestone:
                break
            cur = self.by_id.get(self.parent.get(cur.id, ""))
        return out

    def splits_for(self, n: Node) -> list[str]:
        m = self.ladder.by_id.get(n.milestone or "")
        if m is None or n.children or n.kind == "OR" or n.terminal or self.depth_below_milestone(n) >= SPLIT_DEPTH:
            return []
        used = self.chain_tried(n)
        return [p for p in self._allowed_splits(n, m) if p not in used and p in self.ladder.data.procedures]

    def _allowed_splits(self, n: Node, m: Milestone) -> tuple[str, ...]:
        """The milestone's splits, narrowed by the route ``n`` is on when that route lists its own (a hand
        staircase is for cave lava, not for a surface pool in view)."""
        route = n if n.template.startswith("route:") else self._route_of(n)
        if route is not None:
            r = next((x for x in m.routes if x.id == route.id.split(".")[-1]), None)
            if r is not None and r.splits is not None:
                return tuple(p for p in m.splits if p in r.splits)
        return tuple(m.splits)

    def _exhausted(self, n: Node) -> bool:
        """Stuck :data:`STUCK_EPISODES` times with no new evidence since (the milestone's progress key unchanged):
        a route code and the model do not switch back to (a deadline still can)."""
        if n.stuck_n < STUCK_EPISODES:
            return False
        return self._sit is None or n.progress_key is None or n.progress_key == self._progress_key(n, self._sit)

    def milestone_nodes(self) -> list[Node]:
        return [c for ph in self.root.children for c in ph.children]

    def done_milestones(self) -> set[str]:
        return {n.id for n in self.milestone_nodes() if n.status == "done"}

    def _set(self, n: Node, status: str, evidence: str | None = None, kind: str | None = None, by: str = "code") -> None:
        if evidence is not None:
            n.evidence = evidence[:160]
        if kind is not None:
            n.evidence_kind = kind
        if n.status == status:
            return
        self.rows.append({"kind": "tree_status", "node": n.id, "from": n.status, "to": status, "evidence": n.evidence, "by": by, "decision": self.decision, "igt_s": round(self.igt, 1)})
        n.status = status
        self.stats["status_changes"] += 1
        self.dirty = True

    def _holds(self, w: When, sit: Situation, origin: tuple[float, float, float] | None) -> bool:
        if w.moved_at_least is not None or w.descended_at_least is not None:
            return self.ladder.holds(w.model_copy(update={"moved_at_least": None, "descended_at_least": None}), sit) and Ladder.holds_bound(w, sit, origin)
        return self.ladder.holds(w, sit)

    def _evidence_line(self, w: When, sit: Situation) -> str:
        if w.milestone:
            return "ledger " + "/".join(x for x in w.milestone if x in sit.milestones)[:60]
        if w.landmark:
            lm = self.ladder.nearest(sit, w.landmark)
            return f"landmark {lm.kind} ({lm.x:.0f} {'?' if lm.y is None else f'{lm.y:.0f}'} {lm.z:.0f})" if lm is not None else "landmark"
        if w.dim:
            return f"dim {w.dim}"
        if w.weighted is not None:
            v = self.ladder.weighted(sit, w.weighted)
            first = bare(next(iter(w.weighted.items))).lstrip("#")
            return f"inv {first} {0 if v is None else v:g}>={w.weighted.n:g}"
        if w.have:
            return "inv " + ", ".join(f"{bare(i).lstrip('#')} {self.ladder.count(sit, i)}>={n}" for i, n in w.have.items())
        if w.food_points_at_least is not None:
            return f"inv food {sit.food_points or 0:.0f}>={w.food_points_at_least:g}"
        if w.screen:
            return f"screen {sit.screen}"
        if w.target:
            return f"F3 target {bare(sit.target or '')}"
        if w.y_below is not None or w.y_above is not None:
            return f"F3 Y {'?' if sit.y is None else f'{sit.y:.0f}'}"
        return "F3 position"

    # -- events ----------------------------------------------------------------------------------------------------
    def on_death(self, igt_s: float | None = None, cause: str = "") -> None:
        """A death drops the inventory: nodes whose evidence came from it reopen (ledger, landmark and
        dimension evidence stays), the active leaf is charged ``death:<cause>``, goal-graph expansions are
        rebuilt from the new inventory, and a ``death_recovery`` leaf goes first. Route choices and failure
        counts survive."""
        if igt_s is not None:
            self.igt = max(self.igt, float(igt_s))
        self.stats["deaths"] += 1
        leaf = self.by_id.get(self.active_leaf or "")
        if leaf is not None and leaf.id != "death_recovery":
            self._charge_node(leaf, "FAILED", f"death:{reason_class(cause) if cause else 'unknown'}", attempt=True)
        for n in list(self.root.walk()):
            if n.status == "done" and n.evidence_kind not in KEEP_ON_DEATH:
                self._set(n, "pending", "reopened: death", "")
            if n.children and all(c.template.startswith("goal_graph:") for c in n.children):
                n.drop_children()
                n.kind = "LEAF"
        self.held_misses.clear()
        self.pre_death_total = self.inv_total
        self.recovery = Node("death_recovery", "LEAF", "fallback:core.death_recovery", "death recovery (corpse run)", status="active", expires_igt=self.igt + RECOVERY_S, do=(self.fallback_text.get("core.death_recovery", "Corpse run within the 5-minute window, unless lava or void."),))
        self.rows.append({"kind": "tree_status", "node": "death_recovery", "from": "none", "to": "active", "evidence": f"death {cause}"[:80], "by": "code", "decision": self.decision, "igt_s": round(self.igt, 1)})
        self._index()
        self.dirty = True

    def on_fallback(self, fallback_id: str, deadline_id: str | None = None, igt_s: float | None = None) -> str | None:
        """The supervisor fired ``deadline_id`` / ``fallback_id``: switch the OR node whose route names it
        (``by: deadline:<id>``). The route switched away is locked for the rest of the attempt. Returns the
        new route id (None: no route names it). The supervisor still forces its fallback skill."""
        if igt_s is not None:
            self.igt = max(self.igt, float(igt_s))
        key = deadline_id or fallback_id
        for m in self.milestone_nodes():
            if m.kind != "OR" or m.status == "done":
                continue
            for r in m.children:
                if (r.fallback and r.fallback == fallback_id) or (deadline_id and r.deadline == deadline_id):
                    if m.chosen is not None and m.chosen.child == r.id:
                        return r.id
                    if m.chosen is not None:
                        m.locked[m.chosen.child.split(".")[-1]] = key
                        prev = self.by_id.get(m.chosen.child)
                        if prev is not None and prev.status == "active":
                            self._set(prev, "pending", f"switched away by {key}")
                    m.chosen = Chosen(r.id, f"deadline:{key}", f"fallback {fallback_id}", self.igt)
                    if r.status in ("abandoned", "blocked"):
                        r.blocked_igt = r.blocked_by = r.blocked_fp = None
                        self._set(r, "pending", f"chosen by deadline {key}")
                    r.window_reasons.clear()
                    r.window_attempts = 0
                    r.stuck_n = 0
                    if m.status == "blocked":  # the supervisor forces this route now: the milestone is live again
                        m.blocked_igt = m.blocked_by = m.blocked_fp = None
                        self._set(m, "pending", f"unblocked: deadline {key}")
                    self.rows.append({"kind": "tree_status", "node": m.id, "from": "route", "to": r.id, "evidence": f"deadline {key} -> fallback {fallback_id}", "by": f"deadline:{key}", "decision": self.decision, "igt_s": round(self.igt, 1)})
                    self.stats["deadline_switches"] += 1
                    self.dirty = True
                    return r.id
        return None

    def on_phase(self, new_phase: str) -> None:
        self.phase_changed = True
        self.dirty = True

    # -- the per-decision update ---------------------------------------------------------------------------------
    def tick(self, sit: Situation, *, fp: Any = None) -> None:
        """Code's update before the packet: evidence (with sticky / implies / held misses), phases, death
        recovery, auto-unblock, goal-graph expansion, active selection, pace and stuck, code steering."""
        same = self._last_tick is not None and self._last_tick[0] == sit.igt_s and not self._charged_since_tick
        if not same:
            self.decision += 1
        self._last_tick = (sit.igt_s, self.decision)
        self._sit = sit
        self._charged_since_tick = False
        self.igt = max(self.igt, sit.igt_s)
        if sit.inventory is not None:
            self.inv_total = sum(int(v) for v in sit.inventory.values())
        done = self._evaluate_milestones(sit)
        self._phases(sit)
        self._recovery(sit)
        self._unblock(fp)
        self._select(sit, done)
        self._evaluate_steps(sit, done)
        self._select(sit, done)  # a step that completed hands over to the next one in the same decision
        self._pace_and_stuck(sit)
        if self._steer(sit, done, fp):
            self._select(sit, done)
            self._evaluate_steps(sit, done)
            self._select(sit, done)

    def _evaluate_milestones(self, sit: Situation) -> set[str]:
        prev = self.done_milestones()
        if sit.inventory is not None:
            now = self.ladder.done_set(sit)
            for mid in sorted(prev):
                m = self.ladder.by_id[mid]
                if not m.held:
                    continue
                if mid in now:
                    self.held_misses.pop(mid, None)
                    continue
                self.held_misses[mid] = self.held_misses.get(mid, 0) + 1
                if self.held_misses[mid] >= HELD_MISSES:  # lost or broken: rebuild it
                    self.held_misses.pop(mid, None)
                    n = self.by_id[mid]
                    n.flags.add("rebuild")
                    self._set(n, "pending", f"held tool missing {HELD_MISSES} reads: rebuild", "")
                    for c in n.walk():
                        if c is not n and c.status == "done" and c.evidence_kind not in KEEP_ON_DEATH:
                            self._set(c, "pending", "reopened: tool lost", "")
                    prev.discard(mid)
        done = self.ladder.done_set(sit, prev)
        direct: dict[str, When] = {}
        for m in self.ladder.data.milestones:
            w = next((w for w in m.done if self.ladder.holds(w, sit)), None)
            if w is not None:
                direct[m.id] = w
        for mid in [m.id for m in self.ladder.data.milestones if m.id in done]:
            n = self.by_id[mid]
            if n.status == "done":
                continue
            if mid in direct:
                w = direct[mid]
                self._set(n, "done", self._evidence_line(w, sit) + f" @{_mmss(sit.igt_s)} #{self.decision}", evidence_kind(w))
            else:
                by = next((d for d in sorted(done) if mid in self.ladder.by_id[d].implied and d != mid), "?")
                self._set(n, "done", f"implied by {by} @{_mmss(sit.igt_s)}", "implied")
            n.flags.discard("rebuild")
            n.flags.discard("stuck")
            n.flags.discard("late")
            for c in n.walk():
                if c is n or c.terminal:
                    continue
                if n.kind == "OR" and n.chosen is not None and c.id != n.chosen.child and self.parent.get(c.id) == n.id:
                    continue  # a route not taken stays pending
                self._set(c, "done", f"milestone {mid} done", n.evidence_kind)
        return done

    def _phases(self, sit: Situation) -> None:
        floor = PHASE_ORDER.index(sit.phase) if sit.phase in PHASE_ORDER else 0
        for i, ph in enumerate(self.root.children):
            if i < floor and ph.status != "done":
                self._set(ph, "done", f"supervisor phase {sit.phase}", "phase")
            elif i >= floor and ph.status == "done" and ph.evidence_kind == "phase":
                self._set(ph, "pending", "", "")
        last = self.by_id.get("dragon_killed")
        if last is not None and last.status == "done":
            self._set(self.root, "done", "dragon killed", last.evidence_kind)

    def _recovery(self, sit: Situation) -> None:
        r = self.recovery
        if r is None:
            return
        if self.pre_death_total <= 0:
            self._set(r, "done", "nothing was held", "inv")
        elif sit.inventory is not None and self.inv_total >= max(1, self.pre_death_total // 2):
            self._set(r, "done", f"inv back {self.inv_total}/{self.pre_death_total} items", "inv")
        elif r.expires_igt is not None and self.igt >= r.expires_igt:
            self._set(r, "abandoned", "dropped items despawned (5:00)", "")
        if r.terminal:
            self.recovery = None
            self.by_id.pop(r.id, None)

    def _unblock(self, fp: Any) -> None:
        for n in self.root.walk():
            if n.status != "blocked":
                continue
            why = None
            if n.blocked_by and (b := self.by_id.get(n.blocked_by)) is not None and b.status == "done":
                why = f"blocker {n.blocked_by} done"
            elif n.blocked_igt is not None and self.igt - n.blocked_igt >= UNBLOCK_S:
                why = f"retry after {UNBLOCK_S:.0f}s"
            elif fp is not None and n.blocked_fp is not None and fp != n.blocked_fp:
                why = "situation changed"
            if why is not None:
                n.blocked_igt = n.blocked_by = n.blocked_fp = None
                n.window_reasons.clear()
                n.window_attempts = 0
                self._set(n, "pending", f"unblocked: {why}", "")

    def _ready(self, m: Milestone, done: set[str]) -> bool:
        return all(r in done for r in m.requires)

    def _select(self, sit: Situation, done: set[str]) -> None:
        """Active milestone: ``Ladder.upcoming()[0]`` (phase floor, rebuild root), unless it is blocked or the
        model ordered a ready sibling first; then the first ready pending child down its chosen route / steps."""
        old_path = set(self.active_path())
        ups = self.ladder.upcoming(sit, done, n=len(self.ladder.data.milestones))
        self.upcoming = [m.id for m in ups]
        pick: Milestone | None = None
        if ups:
            ready = [m for i, m in enumerate(ups) if (i == 0 or self._ready(m, done)) and self.by_id[m.id].status not in ("blocked", "abandoned")]
            first = ups[0]
            ph = self.by_id.get(first.phase.value)
            if ph is not None and ph.prefer:
                ids = {m.id for m in ready}
                pref = next((p for p in ph.prefer if p in ids), None)
                if pref is not None:
                    pick = self.ladder.by_id[pref]
            if pick is None:
                pick = ready[0] if ready else first
        self.active_ms = None if pick is None else pick.id
        leaf: Node | None = None
        if pick is not None:
            mn = self.by_id[pick.id]
            if mn.status == "blocked" and not any(self.by_id[m.id].status not in ("blocked", "abandoned") for m in ups):
                mn.blocked_igt = None
                self._set(mn, "pending", "unblocked: nothing else is ready", "")
            leaf = self._descend(mn)
        if self.recovery is not None:
            leaf = self.recovery
        self.active_leaf = None if leaf is None else leaf.id
        new_path = set(self.active_path())
        for nid in old_path - new_path:
            n = self.by_id.get(nid)
            if n is not None and n.status == "active":
                self._set(n, "pending")
        for nid in new_path:
            n = self.by_id.get(nid)
            if n is not None and n.status == "pending":
                self._set(n, "active")
                if n.origin is None and sit.pos is not None and n.template.startswith("procedure:"):
                    n.origin = sit.pos  # moved_at_least / descended_at_least bind here

    def _descend(self, n: Node) -> Node:
        if n.kind == "OR":
            cur = self.by_id.get(n.chosen.child) if n.chosen is not None else None
            if cur is None or cur.terminal or cur.status == "blocked":
                live = [c for c in n.children if not c.terminal and c.status != "blocked" and c.id.split(".")[-1] not in n.locked]
                if not live:
                    return cur or n
                live.sort(key=self._exhausted)  # a route stuck twice without new evidence goes last
                n.chosen = Chosen(live[0].id, "code", "the chosen route is " + ("missing" if cur is None else cur.status), self.igt)
                self.dirty = True
            return self._descend(self.by_id[n.chosen.child])
        if n.children:
            sib = {c.id: c for c in n.children}

            def ready(c: Node) -> bool:
                return not c.terminal and c.status != "blocked" and all(sib[r].status == "done" for r in c.requires if r in sib)

            cands = [c for c in n.children if ready(c)]
            pref = [sib[p] for p in n.prefer if p in sib and ready(sib[p])]
            nxt = (pref or cands or [c for c in n.children if not c.terminal and c.status != "blocked"] or [None])[0]
            return n if nxt is None else self._descend(nxt)
        return n

    def active_path(self) -> list[str]:
        if self.active_leaf is None:
            return []
        if self.active_leaf == "death_recovery":
            return ["run", "death_recovery"]
        out, cur = [], self.active_leaf
        while cur is not None:
            out.append(cur)
            cur = self.parent.get(cur)
        return list(reversed(out))

    def _evaluate_steps(self, sit: Situation, done: set[str]) -> None:
        """Goal-graph expansion of the active item milestone, then procedure-step evidence."""
        mid = self.active_ms
        if mid is not None and self.expand_fn is not None and self.recovery is None:
            mn = self.by_id[mid]
            if mn.kind != "OR" and mn.status != "done" and not any(c.template.startswith("procedure:") for c in mn.children):
                try:
                    steps = list(self.expand_fn(self.ladder.by_id[mid], sit, done))
                except Exception:  # noqa: BLE001 - expansion is advice; the milestone stays a leaf
                    steps = []
                self._apply_expansion(mn, steps)
        for n in list(self.root.walk()):
            if n.terminal or not n.template.startswith("procedure:"):
                continue
            ms = self.by_id.get(n.milestone or "")
            if n.done_milestone:
                if ms is not None and ms.status == "done":
                    self._set(n, "done", f"milestone {ms.id} done", ms.evidence_kind)
                continue
            w = next((w for w in n.done_when if self._holds(w, sit, n.origin)), None)
            if w is not None:
                self._set(n, "done", self._evidence_line(w, sit) + f" @{_mmss(sit.igt_s)}", evidence_kind(w))

    def _apply_expansion(self, mn: Node, steps: list[GraphStep]) -> None:
        old = {c.id: c for c in mn.children if c.template.startswith("goal_graph:")}
        if not old and len(steps) <= 1:
            return  # a one-step plan does not expand
        new_ids = [f"{mn.id}.g.{s.sid}" for s in steps]
        kids: list[Node] = []
        for cid, c in old.items():
            if cid not in new_ids and not c.terminal:
                self._set(c, "done", "inv: the plan no longer needs it", "goal_graph")
            if cid not in new_ids:
                kids.append(c)
        for s, cid in zip(steps, new_ids):
            c = old.get(cid)
            if c is None:
                c = Node(cid, "LEAF", f"goal_graph:{s.kind}:{bare(s.item)}", s.text[:60], milestone=mn.id, late_s=mn.late_s, attempts_budget=mn.attempts_budget)
                self.rows.append({"kind": "tree_status", "node": cid, "from": "none", "to": "pending", "evidence": "goal graph step", "by": "code", "decision": self.decision, "igt_s": round(self.igt, 1)})
                self.dirty = True
            elif c.status == "done":
                self._set(c, "pending", "the plan needs it again", "")
            c.do = (s.text,)
            c.requires = tuple(f"{mn.id}.g.{d}" for d in s.deps if f"{mn.id}.g.{d}" in new_ids)
            kids.append(c)
        mn.children = kids[:24]
        mn.kind = "AND"
        mn.prefer = [p for p in mn.prefer if p in new_ids]
        self._index()

    def _progress_key(self, n: Node, sit: Situation) -> Any:
        m = self.ladder.by_id.get(n.milestone or "")
        mn = self.by_id.get(n.milestone or "")
        return (self.ladder.progress_line(m, sit) if m is not None else "", sum(1 for c in (mn.walk() if mn else ()) if c.status == "done"))

    def _pace_and_stuck(self, sit: Situation) -> None:
        for nid in self.active_path():
            n = self.by_id.get(nid)
            if n is None or n.kind == "AND" and n.milestone is None:
                continue
            if n.target_s is not None and n.id == n.milestone:
                late = sit.igt_s > n.target_s + n.late_s and "rebuild" not in n.flags
                if late and "late" not in n.flags:
                    n.flags.add("late")
                    self.dirty = True
        leaf = self.by_id.get(self.active_leaf or "")
        if leaf is None or leaf.id == "death_recovery":
            return
        key = self._progress_key(leaf, sit)
        for n in {leaf.id: leaf, (leaf.milestone or leaf.id): self.by_id.get(leaf.milestone or leaf.id, leaf)}.values():
            if n.progress_key != key:
                if n.progress_key is not None:
                    n.window_reasons.clear()
                    n.window_attempts = 0
                    n.stuck_n = 0
                    if "stuck" in n.flags:
                        n.flags.discard("stuck")
                        n.stuck_decision = None
                n.progress_key = key

    def _mark_stuck(self, n: Node, why: str) -> None:
        if "stuck" in n.flags or n.terminal:
            return
        n.flags.add("stuck")
        n.stuck_n += 1
        n.stuck_decision = self.decision
        n.steered = False
        self.stats["stuck"] += 1
        self.dirty = True
        self.rows.append({"kind": "tree_status", "node": n.id, "from": n.status, "to": "stuck", "evidence": why, "by": "code", "decision": self.decision, "igt_s": round(self.igt, 1)})
        if n.id not in self.opus_stuck:
            self.opus_stuck.add(n.id)
            self._want_opus = f"tree node {n.id} stuck ({why})"

    def want_opus(self) -> str | None:
        """Once per stuck episode: the reason the stronger model should take the next decision."""
        w, self._want_opus = self._want_opus, None
        return w

    def _steer(self, sit: Situation, done: set[str], fp: Any) -> bool:
        steered = False
        for n in list(self.root.walk()):
            if "stuck" not in n.flags or n.steered or n.stuck_decision is None or n.terminal:
                continue
            if self.decision - n.stuck_decision <= STEER_AFTER:
                continue
            self._code_steer(n, sit, fp)
            steered = True
        return steered

    def _code_steer(self, n: Node, sit: Situation, fp: Any) -> None:
        """The model did not steer a stuck node: apply the first allowed procedure, else the next live route,
        else block it (``stuck: <reason> xN``) so selection moves to the next ready sibling."""
        reason, cnt = n.top_reason()
        n.flags.discard("stuck")
        n.steered = True
        n.window_reasons.clear()
        n.window_attempts = 0
        self.stats["code_steers"] += 1
        m = self.ladder.by_id.get(n.milestone or "")
        fresh = self.splits_for(n)
        if fresh:
            self._split(n, fresh[0], by="code", why=f"stuck: {reason} x{cnt}")
            self.rows.append({"kind": "tree_op", "op": "split", "node": n.id, "template": fresh[0], "by": "code", "accepted": True, "reason": "code steer", "decision": self.decision, "igt_s": round(self.igt, 1)})
            self.op_results.append(f"code split {n.id} {fresh[0]} (stuck {reason} x{cnt})")
            return
        if n.template.startswith("procedure:") and n.id in self.parent:
            # stuck inside a split: that procedure failed; drop it and try the next one on the split node itself
            p = self.by_id[self.parent[n.id]]
            proc = n.template.split(":", 1)[1].split("/", 1)[0]
            for c in p.children:
                if not c.terminal:
                    self._set(c, "abandoned", f"code: {proc} stuck at {c.id.rsplit('.', 1)[-1] if c is n else n.id.rsplit('.', 1)[-1]} ({reason} x{cnt})", "")
            p.tried.add(proc)
            p.drop_children()
            p.kind, p.split_by = "LEAF", None
            self._index()
            self.op_results.append(f"code dropped split {proc} of {p.id} (stuck {reason} x{cnt})")
            n = p
        for proc in self.splits_for(n):
            self._split(n, proc, by="code", why=f"stuck: {reason} x{cnt}")
            self.rows.append({"kind": "tree_op", "op": "split", "node": n.id, "template": proc, "by": "code", "accepted": True, "reason": "code steer", "decision": self.decision, "igt_s": round(self.igt, 1)})
            self.op_results.append(f"code split {n.id} {proc} (stuck {reason} x{cnt})")
            return
        mn = self.by_id.get(n.milestone or "")
        if mn is not None and mn.kind == "OR" and m is not None:
            live = [r for r in mn.children if not (mn.chosen is not None and r.id == mn.chosen.child) and not r.terminal and r.status != "blocked" and r.id.split(".")[-1] not in mn.locked and not self._exhausted(r)]

            def applies(r: Node) -> bool:
                route = next(x for x in m.routes if x.id == r.id.split(".")[-1])
                return not route.tactics or any(self.ladder.holds(m.tactics[i].when, sit) for i in route.tactics)

            live.sort(key=lambda r: not applies(r))  # a route whose tactics hold now first
            if live:
                rid = live[0].id.split(".")[-1]
                mn.chosen = Chosen(live[0].id, "code", f"stuck: {reason} x{cnt}", self.igt)
                if n.status == "active":
                    self._set(n, "pending", f"code switched to {rid} (stuck {reason} x{cnt})")
                self.rows.append({"kind": "tree_op", "op": "choose", "node": mn.id, "alt": rid, "by": "code", "accepted": True, "reason": "code steer", "decision": self.decision, "igt_s": round(self.igt, 1)})
                self.op_results.append(f"code chose {mn.id} {rid} (stuck {reason} x{cnt})")
                self.dirty = True
                return
        n.blocked_igt, n.blocked_fp = self.igt, fp
        self._set(n, "blocked", f"stuck: {reason} x{cnt}", "")
        self.op_results.append(f"code blocked {n.id} (stuck {reason} x{cnt}); retry in {UNBLOCK_S:.0f}s")
        if n.id != n.milestone and mn is not None:
            # a route or a step with nothing live beside it: block the milestone too, so selection moves on
            if mn.kind == "OR":
                alive = any(not r.terminal and r.status != "blocked" and r.id.split(".")[-1] not in mn.locked and not self._exhausted(r) for r in mn.children)
            else:
                alive = any(not c.terminal and c.status != "blocked" for c in self._siblings(n))
            if not alive:
                mn.blocked_igt, mn.blocked_fp = self.igt, fp
                self._set(mn, "blocked", f"stuck: {reason} x{cnt}", "")

    def _siblings(self, n: Node) -> list[Node]:
        p = self.by_id.get(self.parent.get(n.id, ""))
        return [] if p is None else [c for c in p.children if c is not n]

    # -- results --------------------------------------------------------------------------------------------------
    def charge(self, result: str, reason: str = "", node_id: str | None = None, *, attempt: bool = True) -> str | None:
        """Charge one action result to the active leaf; when ``node_id`` (a Commander step's ``serves``) names an
        open node off the active path, to that node's own leaf instead (work on a ready sibling is not charged
        to the active, maybe stuck, step). Neutral results (dropped, skipped, cancelled, ``interrupted (...)``)
        are not charged. ``attempt`` False (an OK aiming primitive) counts the success without spending the
        attempt budget."""
        if result in NEUTRAL_RESULTS or (result not in OK_RESULTS and reason.startswith("interrupted")):
            return None
        n = self.by_id.get(self.active_leaf or "")
        t = self.by_id.get(node_id or "") if node_id else None
        if t is not None and t.id not in self.active_path() and not t.terminal and t.template.startswith(("milestone:", "route:", "procedure:", "goal_graph:")):
            n = self._descend(t)  # work on a ready sibling is not charged to the active (maybe stuck) step
        if n is None:
            return None
        self._charge_node(n, result, reason, attempt=attempt)
        return n.id

    def _charge_node(self, n: Node, result: str, reason: str, *, attempt: bool) -> None:
        self._charged_since_tick = True
        self.dirty = True
        if result in OK_RESULTS:
            n.ok += 1
            n.streak, n.streak_reason = 0, ""
            if attempt:
                n.window_attempts += 1
        else:
            cls = reason_class(reason) if not reason.startswith(("death:", "verify:")) else reason[:40]
            n.failed += 1
            n.reasons[cls] = n.reasons.get(cls, 0) + 1
            n.last_reason = cls
            n.window_reasons[cls] = n.window_reasons.get(cls, 0) + 1
            n.window_attempts += 1
            n.streak = n.streak + 1 if n.streak_reason == cls else 1
            n.streak_reason = cls
            self.stats["longest_same_reason_streak"] = max(self.stats["longest_same_reason_streak"], n.streak)
        if n.id == "death_recovery":
            return
        top = max(n.window_reasons.values(), default=0)
        if top >= STUCK_SAME_REASON:
            k = max(sorted(n.window_reasons), key=lambda r: n.window_reasons[r])
            self._mark_stuck(n, f"{k} x{top}")
        elif n.window_attempts >= n.attempts_budget and n.window_reasons:
            self._mark_stuck(n, f"{n.window_attempts} tries without new evidence")

    # -- model ops --------------------------------------------------------------------------------------------------
    def apply_ops(self, ops: Sequence[TreeOp], *, role: str = "commander", decision: int | None = None) -> list[OpResult]:
        """Validate and apply the model's ops in order (at most :data:`MAX_OPS`); each is checked on its own and a
        rejection never affects the answer. The results show on the next TREE block and go to the log rows."""
        out: list[OpResult] = []
        noted: set[str] = set()
        expanded = False
        for i, op in enumerate(ops):
            if i >= MAX_OPS:
                r = OpResult(op, False, f"at most {MAX_OPS} ops per answer")
            elif op.op not in OPS:
                r = OpResult(op, False, f"unknown op {op.op!r}")
            elif op.op == "note":
                r = self._op_note(op, noted)
            elif op.op == "expand":
                r = self._op_expand(op, expanded)
                expanded = expanded or r.accepted
            else:
                r = self._rate(op) or getattr(self, f"_op_{op.op}")(op, role)
                if r.accepted:
                    self.struct_times.append(self.igt)
                    self.node_struct[op.node or op.parent] = self.igt
            out.append(r)
            self.stats["ops_accepted" if r.accepted else "ops_rejected"] += 1
            self.rows.append({"kind": "tree_op", **op.row(), "by": "model", "role": role, "accepted": r.accepted, "reason": r.reason, "decision": self.decision if decision is None else decision, "igt_s": round(self.igt, 1)})
            self.dirty = True
        self.op_results = [r.line() for r in out]
        return out

    def _rate(self, op: TreeOp) -> OpResult | None:
        key = op.node or op.parent
        t = self.node_struct.get(key)
        if t is not None and self.igt - t < STRUCT_NODE_S:
            return OpResult(op, False, f"rate: 1 structural op per node per {STRUCT_NODE_S:.0f}s IGT")
        recent = [x for x in self.struct_times if self.igt - x < STRUCT_WINDOW_S]
        if len(recent) >= STRUCT_WINDOW_N:
            return OpResult(op, False, f"rate: {STRUCT_WINDOW_N} structural ops per {STRUCT_WINDOW_S / 60:.0f} IGT minutes")
        return None

    def _steered(self, under: Node) -> None:
        for n in under.walk():
            if "stuck" in n.flags:
                n.steered = True
                n.flags.discard("stuck")
                n.window_reasons.clear()
                n.window_attempts = 0
        mid = under.milestone
        if mid and mid in self.by_id:
            for n in self.by_id[mid].walk():
                if "stuck" in n.flags:
                    n.steered = True
                    n.flags.discard("stuck")
                    n.window_reasons.clear()
                    n.window_attempts = 0

    def _op_choose(self, op: TreeOp, role: str) -> OpResult:
        n = self.resolve(op.node)
        if n is None:
            return OpResult(op, False, f"no node {op.node!r}")
        if n.kind != "OR":
            return OpResult(op, False, f"{n.id} has no alternatives (not an OR node)")
        if n.terminal:
            return OpResult(op, False, f"{n.id} is {n.status}")
        alt = self.resolve(op.alt, n.id)
        if alt is None or self.parent.get(alt.id) != n.id:
            return OpResult(op, False, f"{op.alt!r} is not a route of {n.id} ({', '.join(c.id.split('.')[-1] for c in n.children)})")
        rid = alt.id.split(".")[-1]
        if alt.status == "abandoned":
            return OpResult(op, False, f"{rid} was abandoned")
        if rid in n.locked:
            return OpResult(op, False, f"{rid} was switched away by deadline {n.locked[rid]}")
        if n.chosen is not None and n.chosen.child == alt.id:
            return OpResult(op, False, f"{rid} is already the route")
        if self._exhausted(alt):
            return OpResult(op, False, f"{rid} was stuck {alt.stuck_n} times with no new evidence since; split the route or work a ready sibling")
        prev = self.by_id.get(n.chosen.child) if n.chosen else None
        if prev is not None and prev.status == "active":
            self._set(prev, "pending", f"model chose {rid}")
        if alt.status == "blocked":
            alt.blocked_igt = None
            self._set(alt, "pending", "chosen by the model")
        n.chosen = Chosen(alt.id, "model", op.why[:WHY_CHARS], self.igt)
        self._steered(n)
        return OpResult(op, True, "")

    def _op_abandon(self, op: TreeOp, role: str) -> OpResult:
        n = self.resolve(op.node)
        if n is None:
            return OpResult(op, False, f"no node {op.node!r}")
        if n.template == "run" or n.template.startswith(("phase:", "milestone:")):
            return OpResult(op, False, "never on a milestone, a phase or run")
        if n.template.startswith("goal_graph:"):
            return OpResult(op, False, "a goal-graph step is required by the recipe; split it or choose another route")
        if n.terminal:
            return OpResult(op, False, f"{n.id} is {n.status}")
        if len((op.why or "").strip()) < 10:
            return OpResult(op, False, "why: at least 10 characters")
        if n.tries() < 2 and role != "escalation":
            return OpResult(op, False, f"{n.id} has {n.tries()} charged tries; abandon needs 2+ (or the stronger model)")
        if n.template.startswith("route:"):
            p = self.by_id[self.parent[n.id]]
            live = [c for c in p.children if c is not n and not c.terminal and c.id.split(".")[-1] not in p.locked]
            if not live:
                return OpResult(op, False, f"{n.id} is the last live route of {p.id}")
            self._set(n, "abandoned", f"abandoned by the model: {op.why[:80]}", "", by="model")
            if p.chosen is None or p.chosen.child == n.id:
                p.chosen = Chosen(live[0].id, "code", f"after abandon of {n.id.split('.')[-1]}", self.igt)
            self._steered(p)
            return OpResult(op, True, "")
        if n.template.startswith("procedure:"):
            p = self.by_id[self.parent[n.id]]
            proc = n.template.split(":", 1)[1].split("/", 1)[0]
            for c in p.children:
                if not c.terminal:
                    self._set(c, "abandoned", f"split {proc} abandoned by the model: {op.why[:60]}", "", by="model")
            p.tried.add(proc)
            p.drop_children()
            p.kind = "LEAF"
            p.split_by = None
            self._index()
            self._steered(p)
            return OpResult(op, True, "")
        return OpResult(op, False, f"{n.id} cannot be abandoned")

    def _split(self, n: Node, proc: str, *, by: str, why: str = "") -> None:
        steps = self.ladder.data.procedures[proc]
        kids: list[Node] = []
        prev: str | None = None
        aim = self.ladder.by_id[n.milestone].aim if n.milestone in self.ladder.by_id else ()
        for st in steps[:MAX_CHILDREN]:
            cid = f"{n.id}.s.{st.id}"
            whens = () if st.done == "milestone" else tuple(w.model_copy(update={"target": tuple(x for t in w.target for x in (aim if t == "{aim}" else (t,)))}) if "{aim}" in w.target else w for w in st.done)
            c = Node(cid, "LEAF", f"procedure:{proc}/{st.id}", st.do[:60], milestone=n.milestone, done_when=whens, done_milestone=st.done == "milestone", requires=(prev,) if prev else (), do=(st.do,), late_s=n.late_s, attempts_budget=n.attempts_budget)
            kids.append(c)
            prev = cid
        n.children = kids
        n.kind = "AND"
        n.split_by = f"{by}:{proc}"
        n.tried.add(proc)
        if n.status == "blocked":
            n.blocked_igt = None
            self._set(n, "pending", f"split into {proc}")
        self._index()
        self.rows.append({"kind": "tree_status", "node": n.id, "from": "leaf", "to": f"split:{proc}", "evidence": why[:80], "by": by, "decision": self.decision, "igt_s": round(self.igt, 1)})
        self.dirty = True

    def _op_split(self, op: TreeOp, role: str) -> OpResult:
        n = self.resolve(op.node)
        if n is None:
            return OpResult(op, False, f"no node {op.node!r}")
        if n.terminal or n.milestone is None:
            return OpResult(op, False, f"{n.id} cannot be split ({n.status})")
        m = self.ladder.by_id[n.milestone]
        if op.template not in m.splits:
            return OpResult(op, False, f"template {op.template!r} is not in {m.id}'s splits ({', '.join(m.splits) or 'none'})")
        allowed = self._allowed_splits(n, m)
        if op.template not in allowed:
            return OpResult(op, False, f"template {op.template!r} does not fit this route (its splits: {', '.join(allowed) or 'none'})")
        if n.kind == "OR":
            return OpResult(op, False, f"{n.id} has routes: split its route {n.chosen.child if n.chosen else ''}")
        if n.children:
            return OpResult(op, False, f"{n.id} already has steps: split the active step")
        if self.depth_below_milestone(n) >= SPLIT_DEPTH:
            return OpResult(op, False, f"splits go at most {SPLIT_DEPTH} levels below a milestone")
        if op.template in self.chain_tried(n):
            return OpResult(op, False, f"{op.template} was already tried or is in use on {n.id}")
        self._split(n, op.template, by="model", why=op.why)
        self._steered(n)
        return OpResult(op, True, "")

    def _op_order(self, op: TreeOp, role: str) -> OpResult:
        p = self.resolve(op.parent)
        if p is None:
            return OpResult(op, False, f"no node {op.parent!r}")
        if p.kind != "AND" or not p.children:
            return OpResult(op, False, f"{p.id} has no ordered children")
        if not op.first:
            return OpResult(op, False, "first: one or more child ids")
        done = self.done_milestones()
        sib = {c.id for c in p.children}
        ids: list[str] = []
        for f in op.first:
            c = self.resolve(f, p.id)
            if c is None or c.id not in sib:
                return OpResult(op, False, f"{f!r} is not a child of {p.id}")
            if c.terminal:
                return OpResult(op, False, f"{c.id} is {c.status}")
            if c.template.startswith("milestone:"):
                if not all(r in done for r in c.requires):
                    return OpResult(op, False, f"{c.id} is not ready (needs {', '.join(r for r in c.requires if r not in done)})")
            elif not all(self.by_id[r].status == "done" for r in c.requires if r in self.by_id):
                return OpResult(op, False, f"{c.id} is not ready (needs {', '.join(r for r in c.requires if self.by_id[r].status != 'done')})")
            ids.append(c.id)
        path = set(self.active_path())
        cur = next((c.id for c in p.children if c.id in path), None)
        if ids[0] == cur and not any(self.by_id[x].status == "blocked" for x in ids):
            # a no-op order would clear the STUCK flag and code steering would never come (review 2026-10-07)
            return OpResult(op, False, f"{_short_rel(ids[0], self.active_ms)} is already first; steer a STUCK step with split / choose / abandon, or order a different ready sibling")
        for cid in ids:  # ordering a ready sibling that code blocked (stuck) unblocks it: the model takes it back on
            c = self.by_id[cid]
            if c.status == "blocked":
                c.blocked_igt = c.blocked_by = c.blocked_fp = None
                c.window_reasons.clear()
                c.window_attempts = 0
                self._set(c, "pending", "unblocked: model order", "", by="model")
        p.prefer = ids
        self._steered(p)
        return OpResult(op, True, "")

    def _op_note(self, op: TreeOp, noted: set[str]) -> OpResult:
        n = self.resolve(op.node)
        if n is None:
            return OpResult(op, False, f"no node {op.node!r}")
        t = " ".join((op.text or "").split())
        if not t:
            return OpResult(op, False, "empty note")
        cut = len(t) > NOTE_CHARS
        if cut:  # a note carries no structure: keep its first NOTE_CHARS chars (replay: 6 of 9 rejections were long notes)
            t = t[:NOTE_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:") if " " in t[:NOTE_CHARS] else t[:NOTE_CHARS]
        if COORD_RE.search(t):
            return OpResult(op, False, "landmarks are recorded by code from F3; notes hold no coordinates")
        if n.id in noted:
            return OpResult(op, False, "1 note per node per answer")
        noted.add(n.id)
        n.notes = (n.notes + [t])[-NOTES_KEPT:]
        return OpResult(op, True, f"cut to {NOTE_CHARS} chars" if cut else "")

    def _op_expand(self, op: TreeOp, already: bool) -> OpResult:
        n = self.resolve(op.node)
        if n is None:
            return OpResult(op, False, f"no node {op.node!r}")
        if already:
            return OpResult(op, False, "1 expand per answer")
        self.expand_once = n.id
        return OpResult(op, True, "")

    def apply_rows(self, rows: Iterable[Mapping[str, Any]]) -> int:
        """Replay the model-steered state from ``commander.jsonl`` rows (accepted ``tree_op`` rows and deadline
        switches); evidence-based statuses come back from the views. Returns the rows applied."""
        k = 0
        for r in rows:
            if r.get("kind") == "tree_op" and r.get("accepted"):
                op = TreeOp(str(r.get("op")), str(r.get("node") or ""), str(r.get("alt") or ""), str(r.get("template") or ""), str(r.get("parent") or ""), tuple(r.get("first") or ()), str(r.get("text") or ""), str(r.get("why") or ""))
                self.igt = max(self.igt, float(r.get("igt_s") or 0.0))
                if r.get("by") == "code" and op.op == "split":
                    n = self.resolve(op.node)
                    if n is not None and not n.children and op.template in self.ladder.data.procedures:
                        self._split(n, op.template, by="code")
                        k += 1
                    continue
                save = (self.node_struct, self.struct_times)
                self.node_struct, self.struct_times = {}, []
                res = self.apply_ops([op], role=str(r.get("role") or "commander"))
                self.node_struct, self.struct_times = save
                k += sum(1 for x in res if x.accepted)
            elif r.get("kind") == "tree_status" and str(r.get("by", "")).startswith("deadline:") and r.get("from") == "route":
                key = str(r["by"]).split(":", 1)[1]
                ev = str(r.get("evidence") or "")
                fb = ev.split("fallback ", 1)[1] if "fallback " in ev else key
                self.on_fallback(fb, key, float(r.get("igt_s") or 0.0))
                k += 1
        self.rows.clear()
        return k

    # -- rendering ---------------------------------------------------------------------------------------------------
    def _pace(self, n: Node, sit: Situation) -> str:
        if n.target_s is None:
            return ""
        if "rebuild" in n.flags or (sit.phase in PHASE_ORDER and n.milestone and PHASE_ORDER.index(self.ladder.by_id[n.milestone].phase.value) < PHASE_ORDER.index(sit.phase)):  # type: ignore[arg-type]
            return "lost kit, rebuild"
        d = sit.igt_s - n.target_s
        return f"by {_mmss(n.target_s)}, " + (f"behind {_mmss(d)}" if d > 0 else f"{_mmss(-d)} to spare")

    def _tries(self, n: Node) -> str:
        t = n.ok + n.failed
        if not t:
            return ""
        r, c = max(n.reasons.items(), key=lambda kv: kv[1]) if n.reasons else ("", 0)
        return f"{t} {'try' if t == 1 else 'tries'}" + (f", {r} x{c}" if c else "")

    def _how(self, leaf: Node, sit: Situation, rel: Mapping[str, Reliability]) -> list[str]:
        if leaf.id == "death_recovery":
            left = max(0.0, (leaf.expires_igt or self.igt) - self.igt)
            return [f"{leaf.do[0]} Dropped items despawn in {_mmss(left)} (lava burns them); this goes before rebuilding."]
        m = self.ladder.by_id.get(leaf.milestone or "")
        if leaf.template.startswith(("procedure:", "goal_graph:")):
            step = [self.ladder.fill(leaf.do[0], sit) + (f" [{m.title}]" if m is not None and leaf.template.startswith("procedure:") else "")] if leaf.do else []
            if m is None:
                return step
            # the situation's tactic first (the route's, else the milestone's; NEXT's line), then the step: the
            # replay showed a bare procedure line ("look_at the block in the frame ...") dropping "stone is under
            # you, dig here" and the failing-skill alternatives, and the model wandered (docs/OBJECTIVE_TREE.md 12)
            route = self._route_of(leaf)
            tl = self._route_tactics(route, m, sit, rel) if route is not None else []
            if not tl:
                s2 = dataclasses.replace(sit, failing=frozenset(k for k, r in rel.items() if r.unreliable))
                tl = [self.ladder.fill(t, sit) for t in self.ladder.tactic_lines(m, s2, rel)]
            out = [t for t in tl[:2] if t]
            return out + [x for x in step if x not in out]
        if leaf.template.startswith("route:") and m is not None:
            tl = self._route_tactics(leaf, m, sit, rel)
            if tl:
                return tl
            if leaf.do:
                return [self.ladder.fill(x, sit) for x in leaf.do]
            if leaf.fallback and leaf.fallback in self.fallback_text:
                return [self.fallback_text[leaf.fallback]]
            return [leaf.title]
        if m is not None:
            s2 = dataclasses.replace(sit, failing=frozenset(k for k, r in rel.items() if r.unreliable))
            return [self.ladder.fill(t, sit) for t in self.ladder.tactic_lines(m, s2, rel)]
        return []

    def _route_of(self, n: Node) -> Node | None:
        cur: Node | None = n
        while cur is not None and cur.milestone is not None and cur.id != cur.milestone:
            if cur.template.startswith("route:"):
                return cur
            cur = self.by_id.get(self.parent.get(cur.id, ""))
        return None

    def _route_tactics(self, route: Node, m: Milestone, sit: Situation, rel: Mapping[str, Reliability]) -> list[str]:
        """The first of the route's tactics that holds now (its alt lines when its skill is unreliable)."""
        s2 = dataclasses.replace(sit, failing=frozenset(k for k, r in rel.items() if r.unreliable))
        for i in route.tactics or ():
            t = m.tactics[i]
            if self.ladder.holds(t.when, s2):
                r = rel.get(t.skill or "")
                return [self.ladder.fill(x, sit) for x in (t.alt if (r is not None and r.unreliable and t.alt) else t.do)]
        return []

    def _stuck_line(self, leaf: Node, sit: Situation, done: set[str]) -> str:
        stuck = next((self.by_id[n] for n in reversed(self.active_path()) if n in self.by_id and "stuck" in self.by_id[n].flags), None)
        if stuck is None:
            return ""
        reason, cnt = max(stuck.window_reasons.items(), key=lambda kv: kv[1]) if stuck.window_reasons else stuck.top_reason()
        opts: list[str] = []
        sp = self.splits_for(stuck)
        if sp:
            opts.append(f"split {stuck.id} {' | '.join(sp)}")
        elif stuck.template.startswith("procedure:"):
            opts.append(f"abandon {stuck.id} (drops this split)")
        mn = self.by_id.get(stuck.milestone or "")
        if mn is not None and mn.kind == "OR":
            alts = [c.id.split(".")[-1] for c in mn.children if (mn.chosen is None or c.id != mn.chosen.child) and not c.terminal and c.id.split(".")[-1] not in mn.locked]
            if alts:
                opts.append(f"choose {mn.id} {' | '.join(alts)}")
        ready = [x for x in self.upcoming[1:] if x in self.by_id and mn is not None and self.parent.get(x) == self.parent.get(mn.id) and self.by_id[x].status not in ("blocked", "abandoned", "done") and self._ready(self.ladder.by_id[x], done)]
        if ready and mn is not None:
            opts.append(f"order {self.parent.get(mn.id, 'run')} {ready[0]} first")
        left = max(1, STEER_AFTER + 1 - (self.decision - (stuck.stuck_decision or self.decision)))
        return f"  STUCK {stuck.id} ({reason} x{cnt}): steer it: {'; '.join(opts) or 'note what you saw'}. Unsteered, code steers it after {left} more decision{'s' if left != 1 else ''}"

    def _route_text(self, mn: Node) -> str:
        if mn.kind != "OR":
            return ""
        parts = []
        for c in mn.children:
            rid = c.id.split(".")[-1]
            mark = "*" if mn.chosen and mn.chosen.child == c.id else ""
            if c.status == "abandoned":
                mark += "(abandoned)"
            if rid in mn.locked:
                mark += "(locked)"
            parts.append(rid + mark)
        dl = next((c for c in mn.children if c.deadline and (mn.chosen is None or c.id != mn.chosen.child)), None)
        txt = " | ".join(parts)
        if dl is not None:
            txt += f", deadline {dl.deadline} -> {dl.id.split('.')[-1]}"
        if mn.chosen is not None and mn.chosen.by != "code":
            txt += f", chosen by {mn.chosen.by}"
        return txt

    def render(self, sit: Situation, reliability: Mapping[str, Reliability] | None = None, *, max_tokens: int = TREE_MAX_TOKENS) -> str:
        rel = dict(reliability or {})
        done = self.done_milestones()
        rules = self.ladder.rules_now(sit)
        skills = self.ladder.skill_lines(rel)
        ops = ("ops: " + "; ".join(self.op_results))[:200] if self.op_results else ""
        leaf = self.by_id.get(self.active_leaf or "") if self.active_leaf != "death_recovery" else self.recovery
        if leaf is None:
            if sit.inventory is None:
                body = ["inventory unknown: reread the inventory first, then the tree can pick the next step"]
            else:
                body = ["every ladder milestone is done; follow the phase card"]
            return "\n".join([HEAD, *body, *(f"rule now: {r}" for r in rules[:2]), *([ops] if ops else [])])
        mid = self.active_ms
        mn = self.by_id.get(mid or "")
        path = ["run"]
        if self.recovery is not None:
            path.append(f"death_recovery [active; {_mmss(max(0.0, (self.recovery.expires_igt or 0) - self.igt))} of 5:00 left]")
        if mn is not None:
            ph = self.by_id[self.parent[mn.id]]
            sibs = [c.id for c in ph.children]
            bud = ph.do[0].removeprefix("budget ") if ph.do else ""
            path.append(f"{ph.id} {1 + sibs.index(mn.id)}/{len(sibs)} (IGT {_mmss(sit.igt_s)}" + (f", budget {bud})" if bud else ")"))
            bits = [b for b in (self._pace(mn, sit), "LATE" if "late" in mn.flags else "", "REBUILD" if "rebuild" in mn.flags else "") if b]
            if mn.kind == "OR" and mn.chosen is not None:
                bits.append(f"route {mn.chosen.child.split('.')[-1]} by {mn.chosen.by}")
            if leaf is mn:
                bits += [b for b in (self._tries(mn), "STUCK" if "stuck" in mn.flags else "") if b]
            else:
                tot, (rr, rc) = mn.tries(), mn.top_reason()
                if tot:
                    bits.append(f"{tot} tries in all" + (f", {rr} x{rc}" if rc else ""))
                tried = sorted({p for x in mn.walk() for p in x.tried} - {x.split_by.split(":", 1)[1] for x in mn.walk() if x.split_by})
                if tried:
                    bits.append("tried " + ", ".join(tried))
            path.append(f"{mn.id} [{'; '.join(bits)}]" if bits else mn.id)
            chain = [x for x in self.active_path() if x not in ("run", "death_recovery", ph.id, mn.id)]
            for x in chain:
                n = self.by_id[x]
                if n.template.startswith("route:"):
                    continue
                bits = ["active" if n is leaf else n.status, self._tries(n), "STUCK" if "stuck" in n.flags else ""]
                path.append(f"{_short_rel(x, mn.id)} [{'; '.join(b for b in bits if b)}]")
        elif self.recovery is None:
            path.append(leaf.id)
        path_line = "path: " + " > ".join(path)
        if sit.inventory is None:
            path_line += "\n  inventory unknown (not read yet): statuses are the last known; reread it"
        how = self._how(leaf if self.recovery is None else self.recovery, sit, rel)
        if self.recovery is not None and mn is not None:
            how = how[:1]
        stuck = self._stuck_line(leaf, sit, done) if self.recovery is None else ""
        late = [self.ladder.fill(t, sit) for t in self.ladder.by_id[mid].behind[:1]] if mn is not None and "late" in mn.flags and mid else []
        notes = [f'"{t}"' for x in self.active_path() if x in self.by_id for t in self.by_id[x].notes][-3:]
        # siblings: the other milestones of the phase (status, ready / needs), and the steps of the milestone
        sib_line = steps_line = done_line = ""
        if mn is not None:
            ph = self.by_id[self.parent[mn.id]]
            sl = []
            for c in ph.children:
                if c is mn or c.status in ("done",):
                    continue
                m = self.ladder.by_id[c.id]
                miss = [r for r in m.requires if r not in done]
                st = c.status if c.status != "active" else "pending"
                sl.append((bool(miss), f"{c.id} {st}" + (f" (needs {miss[0]})" if miss else ", ready")))
            sl.sort(key=lambda x: x[0])  # ready siblings first (what an order op can pick)
            sib_line = "  siblings: " + " | ".join(x[1] for x in sl[:3]) if sl else ""
            dl = [f"{c.id} ({c.evidence.split(' @')[0]})" for c in ph.children if c.status == "done"][-2:]
            done_line = "  done: " + "; ".join(dl) if dl else ""
            if mn.children and mn.kind == "AND":
                stl = []
                for c in mn.children:
                    if c is leaf:
                        continue
                    need = [r for r in c.requires if r in self.by_id and self.by_id[r].status != "done"]
                    stl.append(f"{_short_rel(c.id, mn.id)} {c.status}" + (f" (needs {_short_rel(need[0], mn.id)})" if need and not c.terminal else ""))
                steps_line = "  steps: " + " | ".join(stl[:4]) if stl else ""
        nxt_parts = []
        for x in [u for u in self.upcoming if u != mid][:2]:
            n = self.by_id[x]
            rt = self._route_text(n)
            nxt_parts.append(f"{x} (by {_mmss(n.target_s or 0)}" + (f"; {rt}" if rt else "") + ")")
        nxt = "next: " + "; ".join(nxt_parts) if nxt_parts else ""
        blocked = [n for n in self.root.walk() if n.status == "blocked"]
        bl = "blocked: " + ("; ".join(f"{n.id} ({n.evidence[:50]}" + (f", retry in {_mmss(max(0.0, UNBLOCK_S - (self.igt - n.blocked_igt)))}" if n.blocked_igt is not None else "") + ")" for n in blocked[:2]) if blocked else "none")
        route_line = f"  routes: {self._route_text(mn)}" if mn is not None and mn.kind == "OR" else ""

        def build(n_how: int, n_rules: int, n_skills: int, w_notes: bool, w_next: bool, w_sib: bool, w_route: bool) -> str:
            lines = [HEAD, path_line]
            if w_sib and done_line:
                lines.append(done_line)
            if w_sib and sib_line:
                lines.append(sib_line)
            if w_sib and steps_line:
                lines.append(steps_line)
            if w_route and route_line:
                lines.append(route_line)
            lines += [f"  how: {h}" for h in how[:n_how]]
            if stuck:
                lines.append(stuck)
            if w_notes:
                lines += [f"  late: {x}" for x in late]
                if notes:
                    lines.append("  notes (planner data): " + " | ".join(notes))
            if w_next and nxt:
                lines.append(nxt)
            if w_next:
                lines.append(bl)
            lines += [f"rule now: {r}" for r in rules[:n_rules]]
            lines += [f"skill record: {s}" for s in skills[:n_skills]]
            if ops:
                lines.append(ops)
            return "\n".join(lines)

        text = ""
        for args in (
            (3, 2, 2, True, True, True, True),
            (3, 2, 2, False, True, True, True),
            (3, 2, 2, False, False, True, True),
            (3, 2, 2, False, False, False, True),
            (3, 2, 1, False, False, False, True),
            (2, 2, 1, False, False, False, True),
            (2, 2, 0, False, False, False, True),
            (1, 2, 0, False, False, False, True),
            (1, 1, 0, False, False, False, True),
            (1, 1, 0, False, False, False, False),
        ):
            text = build(*args)
            if estimate_tokens(text) <= max_tokens:
                break
        else:
            # the kept lines alone are too long: shorten the how / stuck / rule lines, never drop the path
            limit = int(max_tokens * 3.5) - 4
            lines = text.split("\n")
            over = len(text) - limit
            for i in sorted(range(2, len(lines)), key=lambda j: -len(lines[j])):
                if over <= 0:
                    break
                cut = min(over + 4, max(0, len(lines[i]) - 80))
                if cut > 0:
                    lines[i] = lines[i][: len(lines[i]) - cut - 4] + " ..."
                    over -= cut
            text = "\n".join(lines)
            if len(text) > limit:
                text = text[:limit] + " ..."
        if self.expand_once is not None:
            sub = self.render_subtree(self.expand_once, max_tokens=EXPAND_MAX_TOKENS)
            self.expand_once = None
            text += "\n" + sub
        return text

    def render_subtree(self, nid: str, *, max_tokens: int = EXPAND_MAX_TOKENS) -> str:
        n = self.by_id.get(nid)
        if n is None:
            return f"subtree {nid}: no such node"
        lines = [f"subtree {nid} (expanded once):"]

        def rec(x: Node, d: int) -> None:
            bits = [x.status, self._tries(x), x.evidence[:50] if x.evidence else "", ",".join(sorted(x.flags))]
            if x.kind == "OR" and x.chosen is not None:
                bits.append(f"route {x.chosen.child.split('.')[-1]} by {x.chosen.by}")
            lines.append("  " * d + f"- {x.id} {x.kind} [{'; '.join(b for b in bits if b)}]")
            for c in x.children:
                rec(c, d + 1)

        rec(n, 1)
        out = "\n".join(lines)
        while estimate_tokens(out) > max_tokens and len(lines) > 2:
            lines.pop()
            out = "\n".join(lines + ["  ... (cut)"])
        return out

    # -- persistence -------------------------------------------------------------------------------------------------
    def to_json(self) -> dict[str, Any]:
        return {"version": 1, "sources_sha256": self.sources, "igt_s": round(self.igt, 1), "decision": self.decision, "active_milestone": self.active_ms, "active_leaf": self.active_leaf, "stats": dict(self.stats), "recovery": None if self.recovery is None else self.recovery.dump(), "root": self.root.dump()}

    def to_md(self) -> str:
        lines = [f"# Objective tree (IGT {_mmss(self.igt)}, decision {self.decision})", "", f"active: {' > '.join(self.active_path()) or 'none'}", ""]

        def rec(x: Node, d: int) -> None:
            bits = [x.status]
            if x.evidence:
                bits.append(x.evidence)
            if x.ok or x.failed:
                bits.append(f"{x.ok} ok / {x.failed} failed" + (" (" + ", ".join(f"{k} x{v}" for k, v in sorted(x.reasons.items(), key=lambda kv: -kv[1])) + ")" if x.reasons else ""))
            if x.chosen is not None:
                bits.append(f"route {x.chosen.child.split('.')[-1]} by {x.chosen.by}" + (f" ({x.chosen.why})" if x.chosen.why else ""))
            if x.locked:
                bits.append("locked " + ", ".join(f"{k} by {v}" for k, v in x.locked.items()))
            if x.split_by:
                bits.append(f"split {x.split_by}")
            if x.flags:
                bits.append(",".join(sorted(x.flags)))
            lines.append("  " * d + f"- **{x.id}** ({x.kind}) {x.title}: " + "; ".join(bits))
            for t in x.notes:
                lines.append("  " * (d + 1) + f"- note: {json.dumps(t, ensure_ascii=False)}")
            for c in x.children:
                rec(c, d + 1)

        rec(self.root, 0)
        lines += ["", "stats: " + ", ".join(f"{k} {v}" for k, v in self.stats.items())]
        return "\n".join(lines) + "\n"

    def drain_rows(self) -> list[dict[str, Any]]:
        out, self.rows = self.rows, []
        return out

    def summary(self) -> dict[str, Any]:
        return {"active": self.active_path(), "done_milestones": sorted(self.done_milestones()), **self.stats}


def milestone_items(m: Milestone, members: Callable[[str], Sequence[str]]) -> tuple[str, ...]:
    """The concrete items a milestone produces (its primary target): the first ``have`` alternative's keys
    (groups resolved to members) and the first key of a ``weighted`` condition."""
    out: list[str] = []
    for w in m.done:
        if w.have:
            for it in w.have:
                full = it if it.startswith(("#", "minecraft:")) else f"minecraft:{it}"
                out += list(members(full)) if full.startswith("#") else [full]
            break
    for w in m.done:
        if w.weighted is not None:
            it = next(iter(w.weighted.items))
            full = it if it.startswith(("#", "minecraft:")) else f"minecraft:{it}"
            out += list(members(full)) if full.startswith("#") else [full]
            break
    return tuple(dict.fromkeys(out))


def milestone_target(m: Milestone, sit: Situation, ladder: Ladder) -> dict[str, int]:
    """What is still missing for an item milestone, as concrete goal-graph targets (empty: not an item milestone)."""
    if sit.inventory is None:
        return {}
    for w in m.done:
        if w.weighted is not None:
            v = ladder.weighted(sit, w.weighted) or 0.0
            it, wt = next(iter(w.weighted.items.items()))
            need = math.ceil((w.weighted.n - v) / max(wt, 1e-9))
            full = it if it.startswith(("#", "minecraft:")) else f"minecraft:{it}"
            if full.startswith("#"):
                ms = ladder.members(full)
                full = ms[0] if ms else full
            return {full: need} if need > 0 and not full.startswith("#") else {}
        if w.have:
            out: dict[str, int] = {}
            for it, n in w.have.items():
                c = ladder.count(sit, it) or 0
                if c >= n:
                    continue
                full = it if it.startswith(("#", "minecraft:")) else f"minecraft:{it}"
                if full.startswith("#"):
                    ms = ladder.members(full)
                    if not ms or ms[0] == full:
                        return {}
                    full = ms[0]
                out[full] = n - c
            return out
    return {}


__all__ = [
    "EXPAND_MAX_TOKENS",
    "HELD_MISSES",
    "OPS",
    "STUCK_EPISODES",
    "TREE_MAX_TOKENS",
    "Chosen",
    "GraphStep",
    "Node",
    "ObjectiveTree",
    "OpResult",
    "TreeOp",
    "evidence_kind",
    "milestone_items",
    "milestone_target",
    "reason_class",
]
