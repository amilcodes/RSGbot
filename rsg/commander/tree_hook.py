"""The objective-tree hook (flag ``commander.objective_tree``, OFF by default; docs/OBJECTIVE_TREE.md 8).

One hook for both the Commander (program) and the Direct (per-step) policy. It wraps
:class:`~rsg.commander.progression.ProgressionHook`, so it reuses the situation, the auto-landmarks,
the skill record and the phase card trimming, and replaces the NEXT block with the TREE block
(:class:`~rsg.knowledge.objective_tree.ObjectiveTree`) in the same packet slot.

* Every decision (Direct) / program (Commander): code readings -> :meth:`ObjectiveTree.tick` (evidence,
  deaths, held tools, unblocking, the goal-graph expansion of the active item milestone, active selection,
  late / stuck, code steering) -> the TREE block.
* Evidence is code readings only. The tree's situation keeps **verified** landmarks only (F3-observed,
  CoordinateBook); spotter estimates never complete a node. How-to lines still see every landmark.
* Results are charged to the node they served (:meth:`charge_actions` for Direct items, :meth:`charge_step`
  for Commander steps, whose ``serves`` may name a tree node); the model's ops go through
  :meth:`apply_ops`. Supervisor events (deaths, deadlines, fallbacks, phase changes) through :meth:`on_event`.
* Evidence files in the attempt folder: ``tree.json`` (atomic, at most once per decision, when something
  changed), ``tree.md`` (at each phase change and at the end) and ``tree_status`` / ``tree_op`` rows in
  ``commander.jsonl``. No oracle data is read and the game's command line is never stored.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from rsg.knowledge.objective_tree import GraphStep, ObjectiveTree, OpResult, TreeOp, milestone_items, milestone_target
from rsg.knowledge.progression import DATA_FILE, Ladder, LandmarkRef, Milestone, Situation, bare

from .dsl import item_members
from .memory import CommanderMemory, fingerprint, reason_class
from .progression import ProgressionHook

LOOK_ACTIONS = frozenset({"scan"})  # Direct v2 actions that only look (an OK one spends no attempt of the tree step)
DEATH_DEDUPE_S = 10.0  # the bus's Death event and the death screen in the next packet are one death


def _sha(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    except OSError:
        return "missing"


def source_hashes() -> dict[str, str]:
    from rsg.core.config import PROJECT_ROOT
    from rsg.core.knowledge import CORE_DATA_DIR

    out = {"progression.yaml": _sha(DATA_FILE), "phases.yaml": _sha(CORE_DATA_DIR / "phases.yaml")}
    for name in ("recipes.yaml", "acquisition.yaml", "tags.yaml"):
        out[f"facts/{name}"] = _sha(PROJECT_ROOT / "data" / "facts" / name)
    return out


class TreeHook(ProgressionHook):
    def __init__(
        self,
        ladder: Ladder | None = None,
        *,
        food_points: Callable[[Any], float | None] | None = None,
        phases: Any = None,
        graph: Any = None,
        out_dir: Callable[[], Path | None] = lambda: None,
        jsonl: Callable[[dict[str, Any]], None] | None = None,
        root_title: str = "",
        line: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(ladder, food_points=food_points)
        if phases is None:
            try:
                from rsg.core.knowledge import load_phase_table

                phases = load_phase_table()
            except Exception:  # noqa: BLE001 - no phase budgets / fallback texts; the tree still works
                phases = None
        self.phases = phases
        self._graph = graph
        self._graph_failed = False
        self.out_dir = out_dir
        self.jsonl = jsonl or (lambda row: None)
        self.line = line or (lambda tag, text: None)
        self.tree = ObjectiveTree(self.ladder, phases, root_title=root_title or "beat the game (credits)", expand=self._expand, sources=source_hashes())
        self._owners: dict[str, str] | None = None
        self._last_death: float | None = None
        self.writes = {"tree.json": 0, "tree.md": 0}

    # -- the situation --------------------------------------------------------------------------------------------
    def situation(self, view: Any, f3: Any, memory: CommanderMemory) -> Situation:
        sit = super().situation(view, f3, memory)
        screen = holding = None
        try:
            # a low-confidence screen type counts (the uncalibrated layout caps the status; the night run read crafting_table
            # 519 times that way); a stale one does not
            if view.screen.known and view.screen.value is not None and getattr(view.screen.status, "value", "") != "stale":
                screen = str(getattr(view.screen.value.screen, "value", view.screen.value.screen))
        except Exception:  # noqa: BLE001
            screen = None
        try:
            h = view.hud.value_or_none() if view.hud.known else None
            if h is not None and h.selected_slot is not None and h.hotbar:
                st = h.hotbar[h.selected_slot].stack
                holding = None if st is None else str(st.item)
        except Exception:  # noqa: BLE001
            holding = None
        return dataclasses.replace(sit, screen=screen, holding=holding)

    @staticmethod
    def verified_only(sit: Situation, memory: CommanderMemory) -> Situation:
        return dataclasses.replace(sit, landmarks=tuple(LandmarkRef(l.kind, l.x, l.y, l.z, l.dimension) for l in memory.landmarks.values() if l.verified))

    def update(self, view: Any, f3: Any, memory: CommanderMemory) -> Situation:
        """Observe, build the situation, handle a death screen, tick the tree. Returns the full situation
        (every landmark, for how-to lines); the tree's evidence saw verified landmarks only."""
        self.observe(view, f3, memory)
        sit = self.situation(view, f3, memory)
        if sit.dead:
            if not self._death_seen:
                cause = ""
                try:
                    c = view.death.value.cause
                    cause = str(getattr(c, "value", c) or "")
                except Exception:  # noqa: BLE001
                    cause = ""
                self.on_death(sit.igt_s, cause)
                sit.since_death_s = 0.0
            self._death_seen = True
        elif sit.inventory is not None:
            self._death_seen = False
        fresh = self.ladder.fresh_start(sit, self.tree.done_milestones())
        if fresh is not None:
            sit = fresh
        fp = None
        try:
            fp = fingerprint(view)
        except Exception:  # noqa: BLE001
            fp = None
        self.tree.tick(self.verified_only(sit, memory), fp=fp)
        self.achieved = self.tree.done_milestones()
        self.flush()
        self.last_sit = sit
        return sit

    def active_milestone(self) -> Any:
        """The tree's active milestone (the TREE block's path)."""
        return self.ladder.by_id.get(self.tree.active_ms or "") or self._card_m

    # -- packet text ------------------------------------------------------------------------------------------------
    def next_text(self, view: Any, f3: Any, memory: CommanderMemory) -> str:
        sit = self.update(view, f3, memory)
        text = self.tree.render(sit, self.reliability(memory))
        self.tree.op_results = []  # shown once
        return text

    def phase_card(self, card: Any, view: Any, f3: Any, memory: CommanderMemory) -> str:
        """The card trimmed to the tree's active milestone (computed by the packet's TREE block this decision;
        no second tick)."""
        m = self.ladder.by_id.get(self.tree.active_ms or "")
        if m is None:
            m = self._card_m
        self._card_m = m
        return self.ladder.focused_card(card, m)

    # -- goal-graph expansion ------------------------------------------------------------------------------------------
    @property
    def graph(self) -> Any:
        if self._graph is None and not self._graph_failed:
            try:
                from rsg.knowledge.goal_graph import GoalGraph

                self._graph = GoalGraph.default()
            except Exception:  # noqa: BLE001 - no facts: milestones stay leaves
                self._graph_failed = True
        return self._graph

    def owners(self) -> dict[str, str]:
        """item -> the milestone whose primary target it is (an exact item before a group member, ladder order)."""
        if self._owners is None:
            exact: dict[str, str] = {}
            group: dict[str, str] = {}
            for m in self.ladder.data.milestones:
                for w in m.done:
                    keys = list(w.have) if w.have else []
                    if w.weighted is not None:
                        keys.append(next(iter(w.weighted.items)))
                    for it in keys:
                        full = it if it.startswith(("#", "minecraft:")) else f"minecraft:{it}"
                        if full.startswith("#"):
                            for x in item_members(full):
                                group.setdefault(x, m.id)
                        else:
                            exact.setdefault(full, m.id)
                    if keys:
                        break
            self._owners = {**group, **exact}
        return self._owners

    def _expand(self, m: Milestone, sit: Situation, done: set[str]) -> list[GraphStep]:
        g = self.graph
        if g is None:
            return []
        targets = milestone_target(m, sit, self.ladder)
        if not targets:
            return []
        have = dict(sit.inventory or {})
        for mid in done:  # a placed station (its milestone done from a landmark) is held for planning
            mm = self.ladder.by_id[mid]
            if any(w.landmark for w in mm.done):
                its = milestone_items(mm, item_members)
                if its and its[0].startswith("minecraft:"):
                    have[its[0]] = max(1, int(have.get(its[0], 0)))
        plan = g.plan(targets, have)
        owner = self.owners()
        steps: list[GraphStep] = []
        sid_of: dict[str, str] = {}
        for s in plan.steps:
            o = owner.get(s.item)
            if o is not None and o != m.id and o not in done:
                continue  # another open milestone's target: a precondition, not a duplicate step
            sid = f"{s.kind}_{bare(s.item)}"
            deps = tuple(dict.fromkeys(sid_of[i] for i in (*s.inputs, *s.tools) if i in sid_of and sid_of[i] != sid))
            sid_of[s.item] = sid
            steps.append(GraphStep(sid, s.kind, s.item, s.describe(), deps))
        return steps

    # -- results, ops and events --------------------------------------------------------------------------------------
    def charge_actions(self, names: Sequence[str], kind: str, result: str, reason: str = "") -> str | None:
        """A Direct item's result: an OK aiming / walking primitive batch, or an OK scan (looking costs no game time and
        changes nothing), counts as a success without spending the attempt budget; a failed one counts like a failed
        skill. (Live S2_portal 2026-10-09 105710: goto, build_portal, a scan and find_lava made portal_frame 'STUCK
        after 4 tries' one build_portal after the pool was found.)"""
        cls = reason if reason.startswith("interrupted") else reason_class(reason) if reason else ""
        looked = kind == "prims" or (bool(names) and all(n in LOOK_ACTIONS for n in names))
        nid = self.tree.charge(result, cls, attempt=not (looked and result in ("OK", "UNVERIFIED", "ALREADY")))
        self.flush()
        return nid

    def charge_step(self, serves: str | None, outcome: str, reason: str = "") -> str | None:
        cls = reason if reason.startswith("interrupted") else reason_class(reason) if reason else ""
        nid = self.tree.charge(outcome, cls, serves)
        self.flush()
        return nid

    def apply_ops(self, ops: Iterable[TreeOp], *, role: str = "commander", igt_s: float | None = None) -> list[OpResult]:
        if igt_s is not None:
            self.tree.igt = max(self.tree.igt, float(igt_s))
        res = self.tree.apply_ops(list(ops), role=role)
        for r in res:
            self.line("TREE", r.line()[:200])
        self.flush()
        return res

    def valid_node(self, nid: str | None) -> bool:
        return bool(nid) and nid in self.tree.by_id

    def want_opus(self) -> str | None:
        return self.tree.want_opus()

    def on_death(self, igt_s: float | None = None, cause: str = "") -> None:
        if igt_s is not None and igt_s <= 0.0:
            igt_s = None  # monitor.igt_s reads 0.0 when the clock is unknown
        if self._death_seen and (igt_s is None or self._last_death is None or abs(igt_s - self._last_death) < DEATH_DEDUPE_S):
            return  # the bus event and the death screen are the same death (review 2026-10-07: a clockless bus view counted 2)
        super().on_death(igt_s)
        self._death_seen = True  # the death screen in the next packet is this death
        self._last_death = igt_s if igt_s is not None else self._last_death
        self.tree.on_death(igt_s, cause)
        self.flush()

    def on_event(self, ev: Any) -> None:
        from rsg.core.events import DeadlineExpired, FallbackTriggered, PhaseChanged

        try:
            if isinstance(ev, (DeadlineExpired, FallbackTriggered)) and not getattr(self, "deadlines", True):
                # commander.tree_deadlines off: advice only, the model keeps its route
                self.line("TREE", f"deadline {ev.deadline_id or ev.fallback_id} passed (advice only: the route is not switched)")
                return
            if isinstance(ev, DeadlineExpired):
                r = self.tree.on_fallback(ev.fallback_id, ev.deadline_id)
                if r is not None:
                    self.line("TREE", f"deadline {ev.deadline_id}: route -> {r}")
            elif isinstance(ev, FallbackTriggered):
                r = self.tree.on_fallback(ev.fallback_id, ev.deadline_id)
                if r is not None:
                    self.line("TREE", f"fallback {ev.fallback_id}: route -> {r}")
            elif isinstance(ev, PhaseChanged):
                self.tree.on_phase(ev.new)
            self.flush()
        except Exception:  # noqa: BLE001 - bookkeeping never breaks the bus
            pass

    # -- evidence files ----------------------------------------------------------------------------------------------
    def _write(self, name: str, text: str) -> None:
        d = self.out_dir()
        if d is None:
            return
        try:
            d = Path(d)
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f".{name}.tmp"
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, d / name)
            self.writes[name] = self.writes.get(name, 0) + 1
        except OSError:
            pass

    def flush(self) -> None:
        for row in self.tree.drain_rows():
            try:
                self.jsonl(row)
            except Exception:  # noqa: BLE001
                pass
        if self.tree.dirty:
            self.tree.dirty = False
            self._write("tree.json", json.dumps(self.tree.to_json(), ensure_ascii=False, indent=1))
        if self.tree.phase_changed:
            self.tree.phase_changed = False
            self._write("tree.md", self.tree.to_md())

    def summary(self) -> dict[str, Any]:
        out = super().summary()
        self.tree.dirty = True
        self.flush()
        self._write("tree.md", self.tree.to_md())
        out["tree"] = {**self.tree.summary(), "writes": dict(self.writes)}
        return out


__all__ = ["TreeHook", "source_hashes"]
