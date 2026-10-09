"""Deterministic monitors at tick rate: the ``commander.*`` guard predicates, salience, the
interrupt flag, the cooperative checkpoint hook, and the think-pause health check.

How it runs without new executor paths (docs/COMMANDER.md 5.4, 6.3):

* Step guards compile to ``PredicateSpec`` abort conditions on the ``SkillCall``;
  ``run_skill_call`` polls them against the newest WorldView every 50 ms, so a trip cancels the
  call within one view refresh (outcome CANCELLED ``core.aborted``).
* ``commander.interrupt{step}`` is always the first abort condition. Evaluating it also feeds
  the view to :meth:`CommanderMonitor.observe` (deduplicated by ``view.seq``): position / count
  history for ``no_progress``, salience for glances. This is the tick-rate monitor; it costs a
  few comparisons per view and never calls a model.
* A glance (Haiku) is never awaited here: when salience or slow progress fires, the monitor
  hands the step to ``on_glance`` (the planner spawns a background task); an abort verdict sets
  the interrupt flag, which the next poll turns into a cancellation. Hazards (lava, drops,
  water, mobs, fire) stay with the supervisor's alarms and reflexes ([R6]).
* [R8]: a guard whose deciding reading is ``suspect`` (low confidence, stale) does not fail the
  step on that reading; it must trip again on a later view (one fresh re-read).
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping

from rsg.core.predicates import OnUnknown, PredicateRegistry, PredicateSpec
from rsg.core.version import TICKS_PER_SECOND

from .compile import StepPlan, inv_count
from .config import CheckinConfig
from .dsl import Guard

log = logging.getLogger(__name__)

HOSTILE_PREFIXES = tuple(
    f"entity.minecraft.{m}"
    for m in ("zombie", "skeleton", "creeper", "spider", "enderman", "witch", "drowned", "husk", "stray", "piglin", "hoglin", "blaze", "ghast", "magma_cube", "wither_skeleton", "zombified_piglin", "pillager", "phantom")
)
SUSPECT_CONF = 0.8
NIGHT_TICK = 12000


def igt_s(view: Any) -> float:
    try:
        return float(view.clock.igt_ticks) / TICKS_PER_SECOND
    except Exception:  # noqa: BLE001
        return 0.0


def _reading(view: Any, name: str) -> Any:
    try:
        return getattr(view, name)
    except Exception:  # noqa: BLE001
        return None


def suspect(r: Any) -> bool:
    """A reading the plan must not rest on: low confidence, stale, low-confidence status."""
    if r is None:
        return True
    st = getattr(getattr(r, "status", None), "value", "")
    return st in ("stale", "low_confidence") or float(getattr(r, "confidence", 1.0) or 0.0) < SUSPECT_CONF


def _pos(view: Any) -> tuple[float, float, float] | None:
    r = _reading(view, "position")
    v = r.value_or_none() if r is not None else None
    return None if v is None else (v.x, v.y, v.z)


def _targeted_block(view: Any) -> str | None:
    """The F3 targeted block id (``None`` when nothing is targeted or F3 is unknown)."""
    r = _reading(view, "f3")
    v = r.value_or_none() if r is not None else None
    if v is None or getattr(v, "targeted_block", None) is None:
        return None
    bid = getattr(v, "targeted_block_id", None)
    return str(bid) if bid and not str(bid).endswith(":air") else None


def _target(view: Any) -> tuple[bool, tuple[tuple[int, int, int], str] | None]:
    """(F3 known, the targeted block as (position, id) or None when nothing solid is targeted)."""
    r = _reading(view, "f3")
    v = r.value_or_none() if r is not None else None
    if v is None:
        return False, None
    tb, bid = getattr(v, "targeted_block", None), getattr(v, "targeted_block_id", None)
    if tb is None or not bid or str(bid).endswith(":air"):
        return True, None
    return True, ((int(tb.x), int(tb.y), int(tb.z)), str(bid))


def _facing(view: Any) -> tuple[float, float] | None:
    r = _reading(view, "facing")
    v = r.value_or_none() if r is not None else None
    return None if v is None else (float(v.yaw), float(v.pitch))


PROGRESS_MOVE_BLOCKS = 3.0
"""Net displacement (blocks, 3D) in the progress window that counts as a call working (:meth:`CommanderMonitor.recent_progress`):
walking covers ~4 b/s and a staircase step ~1.4 b, so a call that moves less than this in 20 s is not travelling."""

BREAK_STEADY_BLOCKS = 0.3
BREAK_STEADY_DEG = 3.0


def _broke_block(prev: tuple[Any, Any, Any] | None, tgt: Any, pos: Any, fac: Any) -> bool:
    """The block the crosshair was on is gone while the player stood still and did not turn: it was broken.

    Standing still and not turning between two F3-known views, the targeted block can only change by
    the block changing: broken (the crosshair falls through to the block behind, or to nothing) or replaced.
    A turn or a step is never counted (unknown facing or position counts as moving)."""
    if prev is None or prev[0] is None or pos is None or fac is None or prev[1] is None or prev[2] is None:
        return False
    if math.dist(pos, prev[1]) > BREAK_STEADY_BLOCKS:
        return False
    dyaw = abs((fac[0] - prev[2][0] + 180.0) % 360.0 - 180.0)
    if dyaw > BREAK_STEADY_DEG or abs(fac[1] - prev[2][1]) > BREAK_STEADY_DEG:
        return False
    return tgt is None or tgt[0] != prev[0][0]


def _hud(view: Any) -> Any:
    r = _reading(view, "hud")
    return r.value_or_none() if r is not None else None


def _inv_counts(view: Any) -> dict[str, int] | None:
    """Per-item inventory counts of a view (None when the inventory is unknown)."""
    try:
        inv = view.inventory
        if not inv.known:
            return None
        out: dict[str, int] = {}
        for (item, _variant), n in inv.counts().items():
            out[str(item)] = out.get(str(item), 0) + int(n)
        return out
    except Exception:  # noqa: BLE001 - a guard reading never breaks a poll
        return None


@dataclass
class StepWatch:
    uid: str
    op: str
    progress: str  # position | count | none
    watch: bool
    start_s: float
    start_pos: tuple[float, float, float] | None
    start_health: float | None
    start_food: int | None
    count_item: str | None
    start_count: int | None
    ring: deque[tuple[float, tuple[float, float, float] | None, int | None, dict[str, int] | None]] = field(default_factory=lambda: deque(maxlen=400))
    interrupt: str | None = None
    pending: dict[str, int] = field(default_factory=dict)  # guard id -> view seq of the first (suspect) trip
    working_since: float | None = None  # IGT s a count guard first held off a trip for a targeted block
    last_target: tuple[Any, Any, Any] | None = None  # (targeted (pos, id) or None, player pos, facing) of the last F3-known view
    last_break_s: float | None = None  # IGT s a block was last seen broken (see :func:`_broke_block`)
    trips: list[dict[str, Any]] = field(default_factory=list)
    last_glance_s: float = 0.0
    glances: int = 0
    glance_inflight: bool = False
    slow_checks: int = 0
    last_check_s: float = 0.0
    seen_classes: set[str] = field(default_factory=set)
    last_health: float | None = None
    last_food: int | None = None
    seen_hazards: set[str] = field(default_factory=set)
    dimension: str | None = None
    start_inv: dict[str, int] | None = None  # every item count when the step began (recent_progress)


GlanceCallback = Callable[[StepWatch, list[str], Any], None]


def expected_step_ticks(plan: Any, pos: tuple[float, float, float] | None, speed_bps: float) -> int | None:
    """R6 layer L1's step deadline (MINE_AI_MCP 3.3: a movement step fails past its expected ticks + 100): the ticks a
    movement step should take at the measured live walking speed (``CheckinConfig.expected_speed_bps``) over the
    distance it has to cover (``goto`` / ``approach``: to the resolved target minus its tolerance; ``walk_bearing``: its
    blocks). None for every other step: gathering, mining and crafting end on progress (R3), never on a clock."""
    step = plan.step
    a = step.args or {}
    if step.op == "walk_bearing" and isinstance(a.get("blocks"), (int, float)):
        d = float(a["blocks"])
    elif step.op in ("goto", "approach") and plan.target is not None and pos is not None:
        stop = a.get("tol") if step.op == "goto" else a.get("stop_within")
        d = max(0.0, math.hypot(plan.target.x - pos[0], plan.target.z - pos[2]) - float(stop or 0.0))
    else:
        return None
    return int(math.ceil(d / max(1e-6, float(speed_bps)) * 20.0))


class CommanderMonitor:
    def __init__(self, cfg: CheckinConfig, *, on_glance: GlanceCallback | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.on_glance = on_glance
        self._clock = clock
        self.steps: dict[str, StepWatch] = {}
        self.active: str | None = None
        self._last_seq: int | None = None
        self.views_seen = 0
        self.glance_budget_ok: Callable[[], bool] = lambda: True
        # uids of steps that ended (program ended by a phase change / death / glance while a call was
        # in flight): their interrupt stays raised, so the stale call is cancelled by its own poll
        self.ended: deque[str] = deque(maxlen=256)
        self.stuck: Any = None  # R6 StuckLayers (commander.layered_stuck; rsg/commander/stuck.py): fed L1 / L4 here

    # -- step lifecycle -------------------------------------------------------------------------------------------
    def begin_step(self, plan: StepPlan, view: Any) -> StepWatch:
        from .dsl import OPS

        spec = OPS.get(plan.step.op)
        hud = _hud(view)
        item = None
        if spec is not None and spec.progress == "count":
            item = plan.step.args.get("item") or ("minecraft:cobblestone" if plan.step.op in ("mine_down", "dig_to_stronghold") else None)
        dim = None
        try:
            d = view.dimension.value_or_none()
            dim = getattr(d, "value", None)
        except Exception:  # noqa: BLE001
            pass
        sw = StepWatch(
            uid=plan.uid,
            op=plan.step.op,
            progress=spec.progress if spec is not None else "none",
            watch=bool(spec.watch) if spec is not None else False,
            start_s=igt_s(view),
            start_pos=_pos(view),
            start_health=getattr(hud, "health", None),
            start_food=getattr(hud, "hunger", None),
            count_item=item,
            start_count=inv_count(view, item) if item else None,
            last_glance_s=igt_s(view),
            last_check_s=igt_s(view),
            last_health=getattr(hud, "health", None),
            last_food=getattr(hud, "hunger", None),
            dimension=dim,
            start_inv=_inv_counts(view),
        )
        dets = _reading(view, "detections")
        for d in (dets.value_or_none() or ()) if dets is not None else ():
            sw.seen_classes.add(d.cls)
        if plan.uid in self.ended:
            self.ended.remove(plan.uid)
        self.steps[plan.uid] = sw
        self.active = plan.uid
        if self.stuck is not None:
            from .stuck import sample_of

            p0 = plan.calls[0].params if plan.calls else {}
            tgt = (math.floor(p0["x"]), math.floor(p0["y"]), math.floor(p0["z"])) if all(isinstance(p0.get(k), (int, float)) for k in ("x", "y", "z")) else None
            smp = sample_of(view)
            exp = expected_step_ticks(plan, smp.pos, self.cfg.expected_speed_bps)
            self.stuck.step_started(plan.step.short(), smp, target=tgt, op=plan.step.op, expected_ticks=exp)
        return sw

    def end_step(self, uid: str) -> StepWatch | None:
        sw = self.steps.pop(uid, None)
        if sw is not None:
            self.ended.append(uid)
        if self.active == uid:
            self.active = None
            if self.stuck is not None:
                self.stuck.step_ended()
        return sw

    def interrupt(self, uid: str, reason: str) -> bool:
        sw = self.steps.get(uid)
        if sw is None or sw.interrupt is not None:
            return False
        sw.interrupt = reason
        return True

    # -- the tick-rate observer --------------------------------------------------------------------------------
    def observe(self, view: Any) -> None:
        seq = getattr(view, "seq", None)
        if seq is not None and seq == self._last_seq:
            return
        self._last_seq = seq
        self.views_seen += 1
        if self.stuck is not None and self.active is not None:
            from .stuck import sample_of

            self.stuck.observe(sample_of(view))  # L1 at tick rate while a call runs
        uid = self.active
        sw = self.steps.get(uid) if uid else None
        if sw is None:
            return
        now = igt_s(view)
        pos = _pos(view)
        cnt = inv_count(view, sw.count_item) if sw.count_item else None
        # inventory counts and block breaks are sampled for every step: the count guard reads them, and so does
        # recent_progress (a stall / loop replan never cuts a call that is measurably working)
        sw.ring.append((now, pos, cnt, _inv_counts(view)))
        known, tgt = _target(view)
        if known:
            fac = _facing(view)
            if _broke_block(sw.last_target, tgt, pos, fac):
                sw.last_break_s = now
            sw.last_target = (tgt, pos, fac)
        try:
            reasons = self.salience(sw, view, now, pos)
        except Exception:  # noqa: BLE001 - salience is advisory; never break a poll
            log.debug("salience failed", exc_info=True)
            reasons = []
        if self.on_glance is None or not self.cfg.enabled or sw.glance_inflight:
            return
        if sw.glances >= self.cfg.max_per_step or not self.glance_budget_ok():
            return
        due = bool(reasons)
        if not due and sw.watch and self.cfg.cadence_s is not None and now - sw.last_glance_s >= self.cfg.cadence_s:
            reasons = ["cadence"]
            due = True
        if not due and sw.watch and now - sw.last_glance_s >= self.cfg.max_silence_s:
            reasons = ["max_silence"]
            due = True
        if due:
            sw.glance_inflight = True
            sw.glances += 1
            sw.last_glance_s = now
            try:
                self.on_glance(sw, reasons, view)
            except Exception:  # noqa: BLE001
                sw.glance_inflight = False
                log.exception("glance callback failed")

    def salience(self, sw: StepWatch, view: Any, now: float, pos: tuple[float, float, float] | None) -> list[str]:
        """Cheap reasons to glance now (never aborts anything by itself)."""
        out: list[str] = []
        dets = _reading(view, "detections")
        for d in (dets.value_or_none() or ()) if dets is not None else ():
            if d.cls not in sw.seen_classes:
                sw.seen_classes.add(d.cls)
                if d.cls.startswith(HOSTILE_PREFIXES):
                    out.append(f"new hostile {d.cls.split('.')[-1]}")
        hud = _hud(view)
        if hud is not None:
            h, f = getattr(hud, "health", None), getattr(hud, "hunger", None)
            if h is not None and sw.last_health is not None and h < sw.last_health - 0.5:
                out.append(f"health {sw.last_health:.0f}->{h:.0f}")
            if f is not None and sw.last_food is not None and f < sw.last_food - 1:
                out.append(f"food {sw.last_food}->{f}")
            sw.last_health = h if h is not None else sw.last_health
            sw.last_food = f if f is not None else sw.last_food
        hz = _reading(view, "hazards")
        for h in (hz.value_or_none() or ()) if hz is not None else ():
            kind = getattr(h.kind, "value", str(h.kind))
            if kind in ("lava", "drop", "water") and h.distance_est is not None and h.distance_est <= 6.0 and kind not in sw.seen_hazards:
                sw.seen_hazards.add(kind)
                out.append(f"{kind} within {h.distance_est:.0f}b")
        try:
            d = view.dimension.value_or_none()
            dim = getattr(d, "value", None)
            if dim is not None and sw.dimension is not None and dim != sw.dimension:
                out.append(f"dimension {sw.dimension}->{dim}")
            sw.dimension = dim or sw.dimension
        except Exception:  # noqa: BLE001
            pass
        if now - sw.last_check_s >= self.cfg.progress_check_s and sw.progress == "position" and pos is not None:
            window = now - sw.last_check_s
            past = self._at(sw, sw.last_check_s)
            sw.last_check_s = now
            if past is not None and past[1] is not None:
                moved = math.hypot(pos[0] - past[1][0], pos[2] - past[1][2])
                if moved < 0.5 * self.cfg.expected_speed_bps * window:
                    sw.slow_checks += 1
                else:
                    sw.slow_checks = 0
                if sw.slow_checks >= 2:
                    sw.slow_checks = 0
                    out.append(f"slow progress {moved / max(window, 1e-6):.1f} b/s")
        return out

    def recent_progress(self, view: Any, window_s: float) -> str | None:
        """What the running step measurably achieved in the last ``window_s`` IGT seconds, or None.

        Progress is a block broken, any inventory count risen (the ledger), or a net displacement of at least
        :data:`PROGRESS_MOVE_BLOCKS` (3D: a staircase going down counts). Used by guarded control so that a stall
        or loop replan never cancels a call that is working (live S1 2026-10-07..09: 31 stall detections, 85
        forced replans cut running gathers and staircases)."""
        sw = self.steps.get(self.active) if self.active else None
        if sw is None or window_s <= 0:
            return None
        now = igt_s(view)
        if sw.last_break_s is not None and now - sw.last_break_s <= window_s:
            return f"broke a block {now - sw.last_break_s:.0f}s ago"
        past = self._at(sw, now - window_s)
        if (past is None or past[0] > now - window_s) and sw.start_s >= now - window_s:
            past = (sw.start_s, sw.start_pos, None, sw.start_inv)  # the step began inside the window: from its start
        if past is None:
            return None
        inv = _inv_counts(view)
        if inv is not None and past[3] is not None:
            gained = sorted(k.removeprefix("minecraft:") for k, n in inv.items() if n > past[3].get(k, 0))
            if gained:
                return "gained " + ", ".join(gained[:3])
        pos = _pos(view)
        if pos is not None and past[1] is not None:
            d = math.dist(pos, past[1])
            if d >= PROGRESS_MOVE_BLOCKS:
                return f"moved {d:.1f} b"
        return None

    @staticmethod
    def _at(sw: StepWatch, t: float) -> tuple[float, tuple[float, float, float] | None, int | None, dict[str, int] | None] | None:
        best = None
        for e in sw.ring:
            if e[0] <= t + 1e-6:
                best = e
            else:
                break
        return best or (sw.ring[0] if sw.ring else None)

    # -- guard predicates -------------------------------------------------------------------------------------
    def _confirm(self, sw: StepWatch | None, gid: str, view: Any, tripped: bool | None, is_suspect: bool, reading: Any = None) -> bool | None:
        if tripped is None:
            return None
        if sw is None:
            return bool(tripped)
        if not tripped:
            sw.pending.pop(gid, None)
            return False
        seq = getattr(view, "seq", 0)
        if is_suspect:
            first = sw.pending.get(gid)
            if first is None:
                sw.pending[gid] = seq
                return False
            if first == seq:
                return False
        sw.trips.append({"guard": gid, "reading": reading, "suspect": is_suspect, "igt_s": igt_s(view)})
        return True

    def p_interrupt(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        self.observe(view)
        uid = a.get("step", "")
        sw = self.steps.get(uid)
        if sw is None:
            # the step is over (its program ended while this call ran): cancel the stale call
            return uid in self.ended
        return sw.interrupt is not None

    def p_no_progress(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        sw = self.steps.get(a.get("step", ""))
        if sw is None:
            return False
        now = igt_s(view)
        secs = float(a.get("seconds", 8.0))
        if now - sw.start_s < secs:
            return False
        past = self._at(sw, now - secs)
        if past is None:
            return None
        if a.get("mode", "position") == "count":
            item = a.get("item") or sw.count_item
            cur = inv_count(view, item) if item else None
            if cur is None or past[2] is None:
                return None
            tripped = (cur - past[2]) < float(a.get("blocks", 1.0))
            moved3 = None
            pos = _pos(view)
            if tripped and pos is not None and past[1] is not None:
                # moving counts as progress for count steps too: a staircase through dirt before the first
                # cobblestone, or gather's own exploration legs (live S1 2026-10-07: mine_down aborted at y 66
                # after 20 s of digging dirt)
                moved3 = math.dist(pos, past[1])
                tripped = moved3 < 1.5
            other: list[str] = []
            if tripped and past[3] is not None:
                # any other item collected in the window counts too: a staircase digging dirt before the
                # first stone, a gather clearing leaves (live S1 2026-10-07 N4: mine_down cut at 20 s with
                # 3 dirt collected and 0 cobblestone; the budget still caps a skill that never converts)
                now_counts = _inv_counts(view) or {}
                other = sorted(k for k, n in now_counts.items() if n > past[3].get(k, 0))
                tripped = not other
            descent = None
            if tripped and pos is not None and past[1] is not None:
                # going down counts (a staircase step is about 1.4 b of travel, under the 1.5 b above)
                descent = round(past[1][1] - pos[1], 2)
                tripped = descent < 1.0
            broke = None
            if tripped and sw.last_break_s is not None:
                # a block broken in the window counts even when it dropped nothing (snow, leaves, grass by
                # hand: live S1 2026-10-07, the v1 snowy peak)
                broke = round(now - sw.last_break_s, 1)
                tripped = broke >= secs
            working = None
            if tripped:
                # the crosshair is on a block (F3 targeted block): the step may be breaking it, and the
                # item arrives only when it breaks. One grace of half the window per no-progress episode
                # (live S1 2026-10-07 N4: the first gather was cut at 20 s, about 1 s before its first log)
                working = _targeted_block(view)
                if working is not None:
                    if sw.working_since is None:
                        sw.working_since = now
                    if now - sw.working_since < secs / 2.0:
                        tripped = False
            else:
                sw.working_since = None
            return self._confirm(sw, "no_progress", view, tripped, False, {"count_now": cur, "count_then": past[2], "moved": None if moved3 is None else round(moved3, 2), "other_gains": other[:4], "descent": descent, "broke_s_ago": broke, "targeted": working})
        pos = _pos(view)
        if pos is None or past[1] is None:
            return None
        moved = math.hypot(pos[0] - past[1][0], pos[2] - past[1][2])
        tripped = moved < float(a.get("blocks", 2.0))
        broke = None
        if tripped and sw.last_break_s is not None:
            # a block broken in the window is progress for a digging move (tunnel through stone: live FULL
            # 2026-10-09 attempt 014042, five tunnels cut at under 2 b in 8 s while breaking stone)
            broke = round(now - sw.last_break_s, 1)
            tripped = broke >= secs
        return self._confirm(sw, "no_progress", view, tripped, suspect(_reading(view, "position")), {"moved": round(moved, 2), "window_s": secs, "broke_s_ago": broke})

    def p_outside_radius(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        pos = _pos(view)
        if pos is None:
            return None
        sw = self.steps.get(a.get("step", ""))
        d = math.hypot(pos[0] - float(a["x"]), pos[2] - float(a["z"]))
        return self._confirm(sw, "outside_radius", view, d > float(a["blocks"]), suspect(_reading(view, "position")), {"dist": round(d, 1)})

    def p_y_below(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        pos = _pos(view)
        if pos is None:
            return None
        sw = self.steps.get(a.get("step", ""))
        return self._confirm(sw, "y_below", view, pos[1] < float(a["y"]), suspect(_reading(view, "position")), {"y": pos[1]})

    def p_y_above(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        pos = _pos(view)
        if pos is None:
            return None
        sw = self.steps.get(a.get("step", ""))
        return self._confirm(sw, "y_above", view, pos[1] > float(a["y"]), suspect(_reading(view, "position")), {"y": pos[1]})

    def p_health_dropped(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        sw = self.steps.get(a.get("step", ""))
        hud = _hud(view)
        h = getattr(hud, "health", None)
        if sw is None or h is None or sw.start_health is None:
            return None
        return self._confirm(sw, "took_damage", view, sw.start_health - h >= float(a["hp"]), suspect(_reading(view, "hud")), {"health": h})

    def p_air_below(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        hud = _hud(view)
        air = getattr(hud, "air", None)
        if air is None:
            return None
        sw = self.steps.get(a.get("step", ""))
        dry = getattr(hud, "underwater", None) is False  # [R4] phantom low air on dry land
        return self._confirm(sw, "air_below", view, air < int(a["n"]), suspect(_reading(view, "hud")) or dry, {"air": air, "underwater": getattr(hud, "underwater", None)})

    def p_item_at_least(self, view: Any, a: Mapping[str, Any]) -> bool | None:
        c = inv_count(view, a["item"])
        if c is None:
            return None
        return c >= int(a["n"])

    def register(self, reg: PredicateRegistry) -> None:
        defs = (
            ("commander.interrupt", self.p_interrupt, "a glance, the operator or the planner interrupted the step (also feeds the tick-rate monitor)"),
            ("commander.no_progress", self.p_no_progress, "less than args.blocks of position (or count) progress over args.seconds IGT"),
            ("commander.outside_radius", self.p_outside_radius, "farther than args.blocks from (args.x, args.z)"),
            ("commander.y_below", self.p_y_below, "F3 Y < args.y"),
            ("commander.y_above", self.p_y_above, "F3 Y > args.y"),
            ("commander.health_dropped", self.p_health_dropped, "health fell by args.hp since the step started"),
            ("commander.air_below", self.p_air_below, "air bubbles < args.n (dry-land readings need a second read)"),
            ("commander.item_at_least", self.p_item_at_least, "verified count of args.item (or item group) >= args.n"),
        )
        for name, fn, desc in defs:
            reg.register(name, fn, desc, OnUnknown.FALSE, replace=True)

    # -- guard -> PredicateSpec ----------------------------------------------------------------------------------
    @staticmethod
    def specs_for(plan: StepPlan, guards: tuple[Guard, ...] | None = None) -> tuple[PredicateSpec, ...]:
        """The step's abort conditions: the interrupt first, then each guard."""
        out = [PredicateSpec(name="commander.interrupt", args={"step": plan.uid})]
        for g in guards if guards is not None else plan.guards:
            s = guard_spec(g, plan)
            if s is not None:
                out.append(s)
        return tuple(out)


def guard_spec(g: Guard, plan: StepPlan) -> PredicateSpec | None:
    uid = plan.uid
    k = g.guard
    if k == "health_below":
        return PredicateSpec(name="core.health_below", args={"hp": g.hp})
    if k == "hunger_at_most":
        return PredicateSpec(name="core.hunger_at_most", args={"n": g.n})
    if k == "hostile_within":
        cls = g.cls or ""
        prefix = cls if cls.startswith("entity.") else f"entity.minecraft.{cls}" if cls and cls != "hostile" else "entity.minecraft."
        return PredicateSpec(name="core.detection_within", args={"cls_prefix": prefix, "blocks": g.blocks})
    if k == "no_progress":
        from .dsl import OPS

        spec = OPS.get(plan.step.op)
        mode = "count" if spec is not None and spec.progress == "count" else "position"
        args: dict[str, Any] = {"step": uid, "seconds": g.seconds, "blocks": g.blocks, "mode": mode}
        if mode == "count":
            item = plan.step.args.get("item") or ("minecraft:cobblestone" if plan.step.op in ("mine_down", "dig_to_stronghold") else None)
            if item is None:
                return None
            args["item"] = item
        return PredicateSpec(name="commander.no_progress", args=args)
    if k == "outside_radius":
        c = g.center
        if c is None:
            return None
        if c.kind == "xyz" and c.xyz is not None:
            x, z = c.xyz[0], c.xyz[2]
        elif plan.target is not None:
            x, z = plan.target.x, plan.target.z
        else:
            return None
        return PredicateSpec(name="commander.outside_radius", args={"step": uid, "x": x, "z": z, "blocks": g.blocks})
    if k == "y_below":
        return PredicateSpec(name="commander.y_below", args={"step": uid, "y": g.y})
    if k == "y_above":
        return PredicateSpec(name="commander.y_above", args={"step": uid, "y": g.y})
    if k == "took_damage":
        return PredicateSpec(name="commander.health_dropped", args={"step": uid, "hp": g.hp})
    if k == "air_below":
        return PredicateSpec(name="commander.air_below", args={"step": uid, "n": g.n})
    if k == "night":
        return PredicateSpec(name="core.day_time_at_least", args={"tick": NIGHT_TICK})
    if k == "item_at_least":
        return PredicateSpec(name="commander.item_at_least", args={"item": g.item, "n": g.n})
    return None


def guard_holds(reg: PredicateRegistry, g: Guard, plan: StepPlan, view: Any) -> bool:
    """Whether ``g`` holds on ``view`` now (which guard ended a step, and done-guards)."""
    s = guard_spec(g, plan)
    if s is None:
        return False
    try:
        return bool(reg.evaluate(s, view).value)
    except KeyError:
        return False


# --- cooperative checkpoints (core change request 5) --------------------------------------------------------------

CHECKPOINT_EXTRA = "commander.checkpoint"


class CheckpointHook:
    """``ctx.extras["commander.checkpoint"]``: a motor loop awaits :func:`maybe_checkpoint` at a cycle
    boundary with no keys held; a due glance then runs inside a proper think pause. v1 runs glances in
    the background instead (the motor loops do not call this yet), so this hook only drains a queued
    blocking glance when a loop adopts it."""

    def __init__(self, run: Callable[[], Awaitable[None]] | None = None) -> None:
        self._run = run
        self.due = False
        self.calls = 0

    async def __call__(self) -> None:
        self.calls += 1
        if self.due and self._run is not None:
            self.due = False
            await self._run()


async def maybe_checkpoint(ctx: Any) -> None:
    hook = getattr(ctx, "extras", {}).get(CHECKPOINT_EXTRA) if ctx is not None else None
    if hook is not None:
        await hook()


# --- think-pause health ([R3]) ------------------------------------------------------------------------------------


@dataclass
class PauseHealth:
    max_leaks: int = 2
    leaks: int = 0
    checks: int = 0
    events: list[str] = field(default_factory=list)

    async def after_think(self, pause: Any, clock: Any, *, where: str) -> bool:
        """After a think pause closed: the world must be running again. The agent-side clock is
        checked first; a tick-freeze actuator (TRAINING) is also asked whether the oracle world
        runs (``confirm_running``), since a leaked freeze is invisible to the clock. A leak is
        force-resumed (force-unfreeze as the owner) and counted; returns False when the leak
        budget is spent (the attempt ends ``infra:pause_leak``)."""
        self.checks += 1
        leaked = bool(getattr(clock, "paused", False))
        act = getattr(pause, "actuator", None)
        confirm = getattr(act, "confirm_running", None)
        if not leaked and callable(confirm) and getattr(act, "freezer", None) is not None:
            try:
                leaked = (await confirm()) is False
            except Exception:  # noqa: BLE001 - an oracle hiccup is not a leak
                leaked = False
        if not leaked:
            return True
        self.leaks += 1
        self.events.append(f"PAUSE_LEAK after {where}")
        try:
            fz = getattr(act, "freezer", None)
            if fz is not None and callable(getattr(fz, "force_unfreeze", None)):
                await fz.force_unfreeze()
            if getattr(clock, "paused", False):
                await pause.resume()
        except Exception as exc:  # noqa: BLE001
            self.events.append(f"force resume failed: {exc!r}"[:200])
        return self.leaks < self.max_leaks


__all__ = [
    "CHECKPOINT_EXTRA",
    "CheckpointHook",
    "CommanderMonitor",
    "PauseHealth",
    "StepWatch",
    "guard_holds",
    "guard_spec",
    "igt_s",
    "maybe_checkpoint",
    "suspect",
]
