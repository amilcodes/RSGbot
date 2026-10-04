"""Shared test doubles so every module can test against the core contracts without
waiting for SimBody or a real client. Never used at run time.

    ManualTickSource / ManualWall  deterministic time
    RecordingActuator              Actuator that records calls and advances ticks
    ScriptedSource                 ObservationSource returning scripted readings
    StaticViews                    WorldViewProvider with a settable latest view
    sim_ruleset / make_view / ok   convenience constructors
    build_test_harness             BodyLock + lease + SkillContext over a ComposedBody
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .body import (
    BodyCapabilities,
    BodyKind,
    ComposedBody,
    KeyState,
    LookMode,
    MouseButton,
    PrimitiveResult,
)
from .bodylock import BodyLock, Lease, Priority
from .clock import GameClock, PauseController, PauseVariant
from .events import EventBus, MemorySink
from .input_policy import Chord, InputPolicy
from .knowledge import FactBase
from .ledger import CoordinateBook, InventoryLedger, WriterKey
from .observation import Frame, ObsChannel, Reading
from .outcome import Issuer, SkillCall
from .predicates import PredicateRegistry, default_registry
from .provenance import Provenance
from .ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from .skill import CancellationToken, SkillContext
from .stamp import Stamp
from .worldview import WorldView


class ManualTickSource:
    def __init__(self, tick: int = 0) -> None:
        self.tick = tick

    def current_tick(self) -> int | None:
        return self.tick

    def advance(self, n: int) -> None:
        self.tick += n


class ManualWall:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


def sim_ruleset(tier: TimingTier = TimingTier.PAUSE, role: ProcessRole = ProcessRole.TEST) -> Ruleset:
    return Ruleset.for_mode(RunMode.OFFLINE_SIM, role, tier=tier)


def ok(value: Any, provenance: Provenance = Provenance.SIM, *, tick: int = 0, source: str = "test", confidence: float = 1.0) -> Reading[Any]:
    return Reading.ok(value, provenance=provenance, stamp=Stamp(tick=tick, wall=float(tick) / 20.0), source=source, confidence=confidence)


def make_view(mode: RunMode = RunMode.OFFLINE_SIM, *, seq: int = 1, phase: str | None = None, stage_epoch: int = 0, **fields: Any) -> WorldView:
    return WorldView.unavailable(mode, seq=seq, phase=phase, stage_epoch=stage_epoch).evolve(**fields)


class StaticViews:
    def __init__(self, view: WorldView) -> None:
        self.view = view

    def latest(self) -> WorldView:
        return self.view

    async def next_view(self, after_seq: int, timeout_s: float | None = None) -> WorldView:
        return self.view


@dataclass
class RecordingActuator:
    """Records every call. Exact paused state; advances a ManualTickSource on world-time calls."""

    ticks: ManualTickSource | None = None
    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    paused: bool = False
    fail_on: set[str] = field(default_factory=set)

    def _rec(self, name: str, *args: Any, ticks: int = 0) -> PrimitiveResult:
        self.calls.append((name, args))
        if self.ticks is not None and ticks:
            self.ticks.advance(ticks)
        if name in self.fail_on:
            return PrimitiveResult.failure("core.verification_failed")
        return PrimitiveResult.success(ticks_elapsed=ticks)

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        return self._rec("look", yaw_deg, pitch_deg, mode, ticks=1)

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        return self._rec("aim_at_screen", px, py, ticks=1)

    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        return self._rec("set_keys", keys)

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        return self._rec("move", keys, ticks, ticks=ticks)

    async def attack(self, hold_ticks: int) -> PrimitiveResult:
        return self._rec("attack", hold_ticks, ticks=hold_ticks)

    async def use(self, hold_ticks: int) -> PrimitiveResult:
        return self._rec("use", hold_ticks, ticks=hold_ticks)

    async def select_slot(self, slot: int) -> PrimitiveResult:
        return self._rec("select_slot", slot)

    async def drop(self, stack: bool) -> PrimitiveResult:
        return self._rec("drop", stack)

    async def swap_offhand(self) -> PrimitiveResult:
        return self._rec("swap_offhand")

    async def open_inventory(self) -> PrimitiveResult:
        return self._rec("open_inventory")

    async def close_screen(self) -> PrimitiveResult:
        return self._rec("close_screen")

    async def gui_click(self, slot_id: int, button: MouseButton, shift: bool) -> PrimitiveResult:
        return self._rec("gui_click", slot_id, button, shift)

    async def click_widget(self, widget_id: str) -> PrimitiveResult:
        return self._rec("click_widget", widget_id)

    async def recipe_book_craft(self, item_id: str, count: int) -> PrimitiveResult:
        return self._rec("recipe_book_craft", item_id, count)

    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        return self._rec("press_chord", chord)

    async def release_all(self) -> PrimitiveResult:
        return self._rec("release_all")

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        self.paused = True
        return self._rec("pause", variant)

    async def resume(self) -> PrimitiveResult:
        self.paused = False
        return self._rec("resume")

    async def wait_ticks(self, ticks: int) -> PrimitiveResult:
        return self._rec("wait_ticks", ticks, ticks=ticks)

    async def query_paused(self) -> bool | None:
        return self.paused

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


class ScriptedSource:
    """ObservationSource whose readings come from ``fn(frame, stamp)`` or a fixed reading."""

    def __init__(
        self,
        channel: ObsChannel,
        provenance: Provenance = Provenance.SIM,
        fn: Callable[[Frame | None, Stamp], Reading[Any]] | None = None,
        value: Any = None,
        source_id: str | None = None,
    ) -> None:
        self.channel = channel
        self.provenance = provenance
        self.source_id = source_id or f"test.{channel.value}"
        self._fn = fn
        self._value = value

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        if self._fn is not None:
            return self._fn(frame, stamp)
        if self._value is None:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id)
        return Reading.ok(self._value, provenance=self.provenance, stamp=stamp, source=self.source_id)


ALL_TEST_CHORDS = frozenset(c for c in Chord if c not in (Chord.ESC, Chord.F3_ESC))


def make_composed_body(
    *,
    clock: GameClock,
    actuator: RecordingActuator | None = None,
    sources: Iterable[ScriptedSource] = (),
    kind: BodyKind = BodyKind.SIM,
    input_policy: InputPolicy | None = None,
) -> tuple[ComposedBody, RecordingActuator]:
    act = actuator or RecordingActuator()
    srcs = list(sources)
    caps = BodyCapabilities(
        kind=kind,
        channels=frozenset(s.channel for s in srcs) or frozenset({ObsChannel.HUD}),
        has_frames=False,
        can_pause=True,
        pause_variants=frozenset({PauseVariant.ESC_MENU}),
        exact_ticks=True,
        chords=ALL_TEST_CHORDS,
    )
    body = ComposedBody(kind=kind, capabilities=caps, actuator=act, sources=srcs, clock=clock, input_policy=input_policy)
    return body, act


@dataclass
class TestHarness:
    ruleset: Ruleset
    clock: GameClock
    ticks: ManualTickSource
    body: ComposedBody
    actuator: RecordingActuator
    lock: BodyLock
    bus: EventBus
    sink: MemorySink
    pause: PauseController
    inventory: InventoryLedger
    coords: CoordinateBook
    writer: WriterKey
    predicates: PredicateRegistry
    views: StaticViews

    async def context(self, call: SkillCall, priority: Priority = Priority.SKILL, facts: FactBase | None = None) -> tuple[SkillContext, Lease]:
        lease = await self.lock.acquire(f"skill:{call.skill}", priority)
        ctx = SkillContext(
            call=call,
            body=lease.body,
            clock=self.clock,
            pause=self.pause,
            views=self.views,
            inventory=self.inventory,
            coords=self.coords,
            bus=self.bus,
            facts=facts or FactBase([]),
            predicates=self.predicates,
            ruleset=self.ruleset,
            cancel=CancellationToken(),
        )
        return ctx, lease


def build_test_harness(
    *,
    tier: TimingTier = TimingTier.PAUSE,
    sources: Iterable[ScriptedSource] = (),
    view: WorldView | None = None,
) -> TestHarness:
    ruleset = sim_ruleset(tier)
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    body, act = make_composed_body(clock=clock, actuator=RecordingActuator(ticks=ticks), sources=sources)
    bus = EventBus(run_id="test")
    sink = MemorySink()
    bus.add_sink(sink)
    pause = PauseController(ruleset, clock, body, publish=bus.publish)
    writer = WriterKey("worldmodel")
    return TestHarness(
        ruleset=ruleset,
        clock=clock,
        ticks=ticks,
        body=body,
        actuator=act,
        lock=BodyLock(body, publish=bus.publish),
        bus=bus,
        sink=sink,
        pause=pause,
        inventory=InventoryLedger(writer, ruleset.mode),
        coords=CoordinateBook(writer, ruleset.mode),
        writer=writer,
        predicates=default_registry(),
        views=StaticViews(view or make_view()),
    )


def test_call(skill: str, *, tick_budget: int = 200, issued_by: Issuer = Issuer.TEST, **params: Any) -> SkillCall:
    return SkillCall(skill=skill, params=params, tick_budget=tick_budget, issued_by=issued_by, stage_epoch=0)


test_call.__test__ = False  # type: ignore[attr-defined]  # not a pytest test
TestHarness.__test__ = False  # type: ignore[attr-defined]
