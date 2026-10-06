"""Tick-stepped closed loop for VPT / STEVE-1 in the live practice game (TRAINING only).

This runs the learned controllers the way they were trained (MineRL): one model step is one
game tick, and the world does not move while the model thinks. The game is frozen with the
practice mod's tick control (``tick.freeze``; ``Channel.SYNC_STEPPING``, TRAINING / TRAINER).
Each loop iteration:

1. capture the game window's own image (window-only capture, never a screen region);
2. one model step on it (``NativeVptPolicy.decide``: 16:9 crop, 128x128 INTER_LINEAR, RGB);
3. the task's safety filter (:class:`~rsg.policy_vpt.safety.TaskActionFilter`) on an
   oracle-backed view (:class:`OracleSafetyView`): the targeted block comes from a ray cast
   over ``state.blocks`` from the oracle's eye position and look angles, because the VPT
   conditions hide F3. Every veto is counted;
4. the filtered action as remote-input events (``input.events``: key/button diffs, hotbar taps,
   ``look`` counts with sub-count carry), then wait until the mod has applied them
   (``input.status`` reports nothing queued on a later frame);
5. ``tick.step_observe {n: 1, await_frame: true}``: exactly one server and client tick, the
   reply after the frame that shows it, plus a snapshot (player with inventory, entities) taken
   in the same frozen state.

Success is the oracle's log count going up. Everything here is duck-typed so the tests drive
it with fakes; the live driver builds the real parts (``PracticeTickStepper``,
``ModInputBackend``, ``WindowImageGrabber``).

The policy sees pixels only. The oracle is used for the safety filter, scoring and setup,
which is a TRAINING-mode benchmark convenience, never a ruleset path.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Iterable, Mapping, Protocol, Sequence

import numpy as np

from rsg.core.units import BlockPos, Vec3
from rsg.motor.policy.actions import PolicyAction

from .safety import LOG_BLOCKS, TaskActionFilter, TaskSafety

TICKS_PER_SECOND = 20
BLOCK_REACH = 4.5  # survival block reach from the eye (fact player.block_reach)
ENTITY_REACH = 3.0  # fact player.entity_reach
ENDERMAN_CONE_DEG = 15.0

KEY_NAMES: dict[str, str] = {
    "forward": "w",
    "back": "s",
    "left": "a",
    "right": "d",
    "jump": "space",
    "sneak": "left.shift",
    "sprint": "left.control",
    "attack": "mouse.left",
    "use": "mouse.right",
}
"""``KeyState`` field -> the shell's physical key name (vanilla default bindings)."""

PASSABLE = (
    "minecraft:air",
    "minecraft:cave_air",
    "minecraft:void_air",
    "minecraft:water",
    "minecraft:lava",
)
"""Blocks a crosshair ray passes through (fluids are not targeted in survival)."""

SMALL_PLANTS = (
    "minecraft:grass",
    "minecraft:tall_grass",
    "minecraft:fern",
    "minecraft:large_fern",
    "minecraft:dandelion",
    "minecraft:poppy",
    "minecraft:*_tulip",
    "minecraft:azure_bluet",
    "minecraft:oxeye_daisy",
    "minecraft:cornflower",
    "minecraft:allium",
    "minecraft:blue_orchid",
    "minecraft:lily_of_the_valley",
    "minecraft:dead_bush",
    "minecraft:sweet_berry_bush",
    "minecraft:*_sapling",
    "minecraft:*_mushroom",
    "minecraft:snow",
)
"""Targetable but not full cubes; the ray uses a lower box for them (an approximation)."""


# --- geometry: the crosshair ray ------------------------------------------------------------------------------------


def look_vector(yaw: float, pitch: float) -> tuple[float, float, float]:
    """Minecraft's look direction (yaw 0 = +z / south, positive pitch looks down)."""
    y, p = math.radians(yaw), math.radians(pitch)
    return (-math.sin(y) * math.cos(p), -math.sin(p), math.cos(y) * math.cos(p))


def _matches(block_id: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(block_id, p) for p in patterns)


def _slab_hit(o: Sequence[float], d: Sequence[float], lo: Sequence[float], hi: Sequence[float]) -> float | None:
    """Entry distance of the ray o + t d into the box [lo, hi], None when it misses."""
    t0, t1 = 0.0, math.inf
    for i in range(3):
        if abs(d[i]) < 1e-12:
            if o[i] < lo[i] or o[i] > hi[i]:
                return None
            continue
        a, b = (lo[i] - o[i]) / d[i], (hi[i] - o[i]) / d[i]
        if a > b:
            a, b = b, a
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return None
    return t0


def cast_ray(eye: Sequence[float], yaw: float, pitch: float, blocks: Mapping[tuple[int, int, int], str], reach: float = BLOCK_REACH) -> tuple[tuple[int, int, int], str, float] | None:
    """The first targeted block within ``reach`` (voxel walk over ``blocks``; missing = air).

    Small plants get a 0.8-high box, snow layers a 0.125-high one; everything else is a full
    cube (stairs, slabs and fences are rare at a T1 spot and only make the ray conservative).
    """
    d = look_vector(yaw, pitch)
    x, y, z = (math.floor(eye[0]), math.floor(eye[1]), math.floor(eye[2]))
    step = tuple(1 if c > 0 else -1 if c < 0 else 0 for c in d)
    t_max = []
    t_delta = []
    for i, c in enumerate(d):
        cell = (x, y, z)[i]
        if c > 0:
            t_max.append((cell + 1 - eye[i]) / c)
            t_delta.append(1.0 / c)
        elif c < 0:
            t_max.append((eye[i] - cell) / -c)
            t_delta.append(1.0 / -c)
        else:
            t_max.append(math.inf)
            t_delta.append(math.inf)
    t = 0.0
    pos = [x, y, z]
    for _ in range(64):
        if t > reach:
            return None
        key = (pos[0], pos[1], pos[2])
        bid = blocks.get(key)
        if bid is not None and bid not in PASSABLE:
            height = 0.125 if bid == "minecraft:snow" else 0.8 if _matches(bid, SMALL_PLANTS) else 1.0
            lo = (pos[0], pos[1], pos[2])
            hi = (pos[0] + 1, pos[1] + height, pos[2] + 1)
            hit = _slab_hit(eye, d, lo, hi)
            if hit is not None and hit <= reach:
                return key, bid, hit
        i = int(np.argmin(t_max))
        t = t_max[i]
        pos[i] += step[i]
        t_max[i] += t_delta[i]
    return None


# --- the oracle-backed view the safety filter reads -----------------------------------------------------------------


class _F3Stub:
    """Truthy stand-in for the F3 readout (the filter only checks it is present)."""

    def __bool__(self) -> bool:
        return True


@dataclass
class OracleSafetyView:
    """The attributes :class:`TaskActionFilter` reads, filled from the oracle (F3 is hidden)."""

    position: Vec3 | None
    targeted_block: BlockPos | None
    targeted_block_id: str | None
    detections: tuple[Any, ...] = ()
    f3: Any = field(default_factory=_F3Stub)
    eye: Vec3 | None = None


def oracle_detections(player: Mapping[str, Any], entities: Iterable[Mapping[str, Any]]) -> tuple[Any, ...]:
    """Entities as crosshair-relative detections (angles from the oracle eye and look)."""
    eye = player.get("eye_pos") or player.get("pos")
    if not eye:
        return ()
    yaw, pitch = float(player.get("yaw") or 0.0), float(player.get("pitch") or 0.0)
    out = []
    for e in entities:
        t = str(e.get("type") or "")
        if not t.startswith("minecraft:") or t == "minecraft:item" or t == "minecraft:player":
            continue
        p = e.get("pos")
        if not p:
            continue
        h = float(e.get("eye_height") or 1.0) * 0.6
        dx, dy, dz = float(p[0]) - float(eye[0]), float(p[1]) + h - float(eye[1]), float(p[2]) - float(eye[2])
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        if dist < 1e-6:
            continue
        e_yaw = math.degrees(math.atan2(-dx, dz))
        e_pitch = -math.degrees(math.asin(max(-1.0, min(1.0, dy / dist))))
        out.append(
            SimpleNamespace(
                cls="entity." + t.replace(":", "."),
                yaw_offset_deg=((e_yaw - yaw + 180.0) % 360.0) - 180.0,
                pitch_offset_deg=e_pitch - pitch,
                distance_est=dist,
            )
        )
    return tuple(out)


def safety_context(block_reach: float = BLOCK_REACH, entity_reach: float = ENTITY_REACH, cone: float = ENDERMAN_CONE_DEG, eye: Callable[[Vec3], Vec3] | None = None) -> Any:
    """The slice of ``MotorContext`` the task filter uses. ``eye(feet)`` defaults to +1.62."""
    return SimpleNamespace(
        facts=SimpleNamespace(block_reach=block_reach, entity_reach=entity_reach),
        config=SimpleNamespace(enderman_look_cone_deg=cone),
        eye=eye or (lambda feet: Vec3(feet.x, feet.y + 1.62, feet.z)),
    )


# --- remote input: one policy action -> input.events ------------------------------------------------------------------


class InputSink(Protocol):
    def key_down(self, key: str) -> None: ...
    def key_up(self, key: str) -> None: ...
    def mouse_down(self, button: str) -> None: ...
    def mouse_up(self, button: str) -> None: ...
    def move_relative(self, dx: int, dy: int) -> None: ...


class ActionInjector:
    """Turns per-tick :class:`PolicyAction` s into held-state diffs on an input sink.

    Held buttons only change on a diff (a held attack keeps mining across ticks). A hotbar
    choice is a key tap. The camera is degrees -> counts (``counts_per_degree``; 6.667 on this
    machine = VPT's 0.15 deg/count at sensitivity 0.5) with the fractional remainder carried to
    the next tick, so small bins are not rounded away.
    """

    def __init__(self, sink: InputSink, counts_per_degree: float) -> None:
        self.sink = sink
        self.cpd = float(counts_per_degree)
        self.held: set[str] = set()
        self._carry = [0.0, 0.0]
        self.sent_counts = [0, 0]

    @staticmethod
    def wanted(a: PolicyAction) -> set[str]:
        ks = a.keys.model_dump()
        return {KEY_NAMES[k] for k, v in ks.items() if v and k in KEY_NAMES}

    def _press(self, name: str) -> None:
        (self.sink.mouse_down if name.startswith("mouse.") else self.sink.key_down)(name)

    def _release(self, name: str) -> None:
        (self.sink.mouse_up if name.startswith("mouse.") else self.sink.key_up)(name)

    def apply(self, a: PolicyAction) -> dict[str, Any]:
        want = self.wanted(a)
        for name in sorted(self.held - want):
            self._release(name)
        for name in sorted(want - self.held):
            self._press(name)
        self.held = want
        if a.hotbar is not None:
            k = str(int(a.hotbar) + 1)
            self.sink.key_down(k)
            self.sink.key_up(k)
        fx = a.d_yaw * self.cpd + self._carry[0]
        fy = a.d_pitch * self.cpd + self._carry[1]
        dx, dy = int(round(fx)), int(round(fy))
        self._carry = [fx - dx, fy - dy]
        if dx or dy:
            self.sink.move_relative(dx, dy)
            self.sent_counts[0] += dx
            self.sent_counts[1] += dy
        return {"held": sorted(want), "look": [dx, dy], "hotbar": a.hotbar}

    def release_all(self) -> None:
        for name in sorted(self.held):
            self._release(name)
        self.held = set()
        self._carry = [0.0, 0.0]


# --- the trial ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TickLoopConfig:
    max_ticks: int = 60 * TICKS_PER_SECOND  # 60 s of game time
    strip_every: int = 40  # save a frame every N ticks (2 s of game time) for the frame strip
    strip_max: int = 32
    stale_turn_ticks: int = 10  # identical frames across this many camera-turning ticks -> the capture is stale
    entities_radius: int = 16
    settle_timeout_s: float = 2.0  # wait for the mod to apply the tick's input events
    item_patterns: tuple[str, ...] = ("minecraft:*_log",)
    max_health_loss: float = 4.0
    stop_on_success: bool = True


@dataclass
class TickTrialResult:
    success: bool = False
    outcome: str = "running"
    ticks: int = 0
    first_item_tick: int | None = None
    start_count: int = 0
    end_count: int = 0
    wall_s: float = 0.0
    vetoes: Counter = field(default_factory=Counter)
    veto_ticks: int = 0
    infer_ms: list[float] = field(default_factory=list)
    capture_ms: list[float] = field(default_factory=list)
    step_ms: list[float] = field(default_factory=list)
    settle_ms: list[float] = field(default_factory=list)
    attack_ticks: int = 0
    attack_on_allowed: int = 0
    action_counts: Counter = field(default_factory=Counter)
    strip: list[tuple[int, np.ndarray]] = field(default_factory=list)
    error: str | None = None
    notes: list[str] = field(default_factory=list)
    paused_s: float = 0.0  # operator pauses (excluded from wall_s)

    @property
    def game_s(self) -> float:
        return self.ticks / TICKS_PER_SECOND

    def summary(self) -> dict[str, Any]:
        def p(xs: list[float], q: float) -> float | None:
            return round(float(np.percentile(xs, q)), 1) if xs else None

        return {
            "success": self.success,
            "outcome": self.outcome,
            "ticks": self.ticks,
            "game_s": round(self.game_s, 2),
            "first_item_s": None if self.first_item_tick is None else round(self.first_item_tick / TICKS_PER_SECOND, 2),
            "items": self.end_count - self.start_count,
            "wall_s": round(self.wall_s, 1),
            "wall_per_game_s": round(self.wall_s / self.game_s, 2) if self.ticks else None,
            "steps_per_s": round(self.ticks / self.wall_s, 2) if self.wall_s > 0 else None,
            "infer_ms_p50": p(self.infer_ms, 50),
            "infer_ms_p95": p(self.infer_ms, 95),
            "capture_ms_p50": p(self.capture_ms, 50),
            "step_ms_p50": p(self.step_ms, 50),
            "settle_ms_p50": p(self.settle_ms, 50),
            "vetoes": dict(self.vetoes),
            "veto_ticks": self.veto_ticks,
            "attack_ticks": self.attack_ticks,
            "attack_allowed_ticks": self.attack_on_allowed,
            "actions": dict(self.action_counts),
            "paused_s": round(self.paused_s, 1),
            "error": self.error,
            "notes": self.notes[-8:],
        }


def count_items(player: Mapping[str, Any] | None, patterns: Sequence[str]) -> int:
    if not player:
        return 0
    n = 0
    for s in player.get("inventory") or ():
        item = str(s.get("item") or "")
        if _matches(item, patterns):
            n += int(s.get("count") or 0)
    off = player.get("offhand") or {}
    if off and _matches(str(off.get("item") or ""), patterns):
        n += int(off.get("count") or 0)
    return n


class TickLoop:
    """One trial of a learned controller, tick-stepped, against the live practice game."""

    def __init__(
        self,
        *,
        policy: Any,  # .decide(frame) -> Decision (async)
        stepper: Any,  # .step_observe(n, observe) -> SteppedObservation; .freeze(); .unfreeze()
        injector: ActionInjector,
        grab: Callable[[], np.ndarray],
        blocks_around: Callable[[Sequence[float], int], Awaitable[Mapping[tuple[int, int, int], str]]],
        settle: Callable[[], Awaitable[float]],
        safety: TaskSafety | None = None,
        cfg: TickLoopConfig | None = None,
        should_pause: Callable[[], bool] | None = None,
        resume: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self.policy = policy
        self.stepper = stepper
        self.injector = injector
        self.grab = grab
        self.blocks_around = blocks_around
        self.settle = settle
        self.safety = safety or TaskSafety(attack_blocks=LOG_BLOCKS, allow_hotbar=False)
        self.filter = TaskActionFilter(safety_context(), self.safety)  # type: ignore[arg-type]
        self.cfg = cfg or TickLoopConfig()
        self.should_pause = should_pause or (lambda: False)
        self.resume = resume

    def _observe_args(self) -> dict[str, Any]:
        return {"include": ["player", "entities"], "entities_radius": self.cfg.entities_radius}

    async def view(self, snap: Mapping[str, Any]) -> OracleSafetyView:
        player = snap.get("player") or {}
        pos = player.get("pos")
        eye = player.get("eye_pos") or ([pos[0], pos[1] + 1.62, pos[2]] if pos else None)
        ents = snap.get("entities")
        if isinstance(ents, Mapping):
            ents = ents.get("entities") or []
        dets = oracle_detections(player, ents or [])
        tb = tb_id = None
        if eye is not None:
            blocks = await self.blocks_around(eye, int(math.ceil(BLOCK_REACH)) + 1)
            hit = cast_ray(eye, float(player.get("yaw") or 0.0), float(player.get("pitch") or 0.0), blocks)
            if hit is not None:
                tb, tb_id = BlockPos(*hit[0]), hit[1]
        return OracleSafetyView(
            position=Vec3(*pos) if pos else None,
            targeted_block=tb,
            targeted_block_id=tb_id,
            detections=dets,
            eye=Vec3(*eye) if eye else None,
        )

    def _filter(self, a: PolicyAction, view: OracleSafetyView) -> PolicyAction:
        # the filter's distance check uses mc.eye(position); give it the oracle's eye exactly
        eye = view.eye
        if eye is not None:
            self.filter.mc.eye = lambda feet, _e=eye: _e  # type: ignore[attr-defined]
        return self.filter.apply(a, view)  # type: ignore[arg-type]

    async def run(self) -> TickTrialResult:
        res = TickTrialResult()
        cfg = self.cfg
        t_start = time.perf_counter()
        try:
            obs = await self.stepper.step_observe(1, self._observe_args())
            snap = obs.snapshot or {}
            player = snap.get("player") or {}
            res.start_count = res.end_count = count_items(player, cfg.item_patterns)
            h0 = player.get("health")
            res.ticks = 0
            last_digest: bytes | None = None
            stale_turns = 0
            counts_at_digest = list(self.injector.sent_counts)
            while res.ticks < cfg.max_ticks:
                if self.should_pause():
                    # the world is frozen between steps anyway; just hold still until the operator resumes
                    self.injector.release_all()
                    res.notes.append(f"operator pause at tick {res.ticks}")
                    t_pause = time.perf_counter()
                    while self.should_pause():
                        await asyncio.sleep(1.0)
                    res.paused_s += time.perf_counter() - t_pause
                    if self.resume is not None:
                        await self.resume()
                t = time.perf_counter()
                frame = self.grab()
                res.capture_ms.append((time.perf_counter() - t) * 1000)
                digest = hashlib.blake2b(np.ascontiguousarray(frame).tobytes(), digest_size=16).digest()
                if digest == last_digest:
                    if self.injector.sent_counts != counts_at_digest:
                        stale_turns += 1
                        counts_at_digest = list(self.injector.sent_counts)
                    if stale_turns >= cfg.stale_turn_ticks:
                        # macOS does not refresh a fully covered window's image: the camera turned
                        # but every frame is byte-identical, so the policy would act blind
                        res.outcome = "stale_capture"
                        res.error = f"{stale_turns} camera-turning ticks with byte-identical frames (game window fully covered?)"
                        break
                else:
                    last_digest, stale_turns, counts_at_digest = digest, 0, list(self.injector.sent_counts)
                if res.ticks % cfg.strip_every == 0 and len(res.strip) < cfg.strip_max:
                    res.strip.append((res.ticks, frame))
                d = await self.policy.decide(frame)
                res.infer_ms.append(float(getattr(d, "infer_ms", 0.0)))
                a: PolicyAction = d.action
                for k, v in a.keys.model_dump().items():
                    if v:
                        res.action_counts[k] += 1
                if a.d_yaw or a.d_pitch:
                    res.action_counts["camera"] += 1
                before = Counter(self.filter.vetoes)
                if a.keys.attack or a.d_yaw or a.d_pitch or a.drop or a.inventory or a.keys.use or a.hotbar is not None or a.keys.sprint:
                    view = await self.view(snap)
                    if a.keys.attack:
                        res.attack_ticks += 1
                        if self.safety.attack_allowed_on(view.targeted_block_id):
                            res.attack_on_allowed += 1
                    fa = self._filter(a, view)
                else:
                    fa = a
                diff = Counter(self.filter.vetoes)
                diff.subtract(before)
                diff = +diff
                if diff:
                    res.vetoes.update(diff)
                    res.veto_ticks += 1
                self.injector.apply(fa)
                res.settle_ms.append(await self.settle())
                t = time.perf_counter()
                obs = await self.stepper.step_observe(1, self._observe_args())
                res.step_ms.append((time.perf_counter() - t) * 1000)
                res.ticks += 1
                snap = obs.snapshot or snap
                player = snap.get("player") or player
                n = count_items(player, cfg.item_patterns)
                if n > res.end_count and res.first_item_tick is None:
                    res.first_item_tick = res.ticks
                res.end_count = max(res.end_count, n)
                if res.end_count > res.start_count:
                    res.success = True
                    if cfg.stop_on_success:
                        res.outcome = "success"
                        break
                hp = player.get("health")
                if h0 is not None and hp is not None and float(h0) - float(hp) >= cfg.max_health_loss:
                    res.outcome = "aborted_damage"
                    break
                if player.get("dimension") not in (None, "minecraft:overworld"):
                    res.outcome = "aborted_dimension"
                    break
            else:
                res.outcome = "success" if res.success else "timeout"
        except Exception as exc:  # noqa: BLE001 - reported in the row; keys are released below
            res.outcome = "error"
            res.error = f"{type(exc).__name__}: {exc}"[:400]
        finally:
            try:
                self.injector.release_all()
                await self.settle()
            except Exception as exc:  # noqa: BLE001
                res.notes.append(f"release: {type(exc).__name__}: {exc}"[:200])
            res.wall_s = time.perf_counter() - t_start - res.paused_s
        return res


# --- helpers the live driver uses -------------------------------------------------------------------------------------


def blocks_from_listing(listing: Mapping[str, Any]) -> dict[tuple[int, int, int], str]:
    out: dict[tuple[int, int, int], str] = {}
    for b in listing.get("blocks") or ():
        p = b.get("pos")
        if p is not None:
            out[(int(p[0]), int(p[1]), int(p[2]))] = str(b.get("id"))
    return out


def oracle_blocks_reader(client: Any) -> Callable[[Sequence[float], int], Awaitable[dict[tuple[int, int, int], str]]]:
    """``state.blocks`` around the eye (non-air blocks, never loads chunks)."""

    async def read(eye: Sequence[float], r: int) -> dict[tuple[int, int, int], str]:
        ex, ey, ez = (math.floor(eye[0]), math.floor(eye[1]), math.floor(eye[2]))
        listing = await client.state_blocks(min=[ex - r, ey - r, ez - r], max=[ex + r, ey + r, ez + r], limit=4096)
        return blocks_from_listing(listing)

    return read


def input_settler(status: Callable[[], Awaitable[Mapping[str, Any]]], timeout_s: float = 2.0) -> Callable[[], Awaitable[float]]:
    """Wait until the mod reports no queued input on a frame after the call (events applied).

    Returns the wait in ms. ``input.events`` replies on enqueue, not on apply; the mod applies
    queued events at the head of the next rendered frame (PROTOCOL.md section 14)."""

    async def settle() -> float:
        t0 = time.perf_counter()
        first = await status()
        f0 = first.get("frame")
        while time.perf_counter() - t0 < timeout_s:
            st = await status()
            if not st.get("queued") and (f0 is None or st.get("frame") is None or st.get("frame") > f0):
                return (time.perf_counter() - t0) * 1000
            await asyncio.sleep(0.003)
        raise TimeoutError(f"remote input not applied within {timeout_s:.1f}s (queued={first.get('queued')}, phase={first.get('phase')})")

    return settle
