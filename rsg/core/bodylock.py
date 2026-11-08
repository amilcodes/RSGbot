"""Single body lock: exactly one model-directed task or autonomous reflex owns the body.

Priorities: OPERATOR > REFLEX > SUPERVISOR > SKILL. A higher-priority acquisition
preempts the holder: its lease is revoked, all keys are released, and the holder's
next body call raises ``BodyLockLost`` (the skill executor turns that into a CANCELLED
outcome with reason ``core.preempted``). Equal or lower priority waits.

Skills receive ``lease.body`` (a :class:`LeasedBody`), which checks the lease on every
call and does not expose ``pause``/``resume``.
"""

import asyncio
import itertools
from contextlib import asynccontextmanager
from enum import IntEnum
from typing import Any, AsyncIterator, Callable

from .body import Body, BodyCapabilities, KeyState, LookMode, MouseButton, PrimitiveResult
from .errors import BodyLockLost
from .input_policy import Chord
from .observation import Observation


class Priority(IntEnum):
    SKILL = 10
    SUPERVISOR = 20
    REFLEX = 30
    OPERATOR = 40


class Lease:
    _ids = itertools.count(1)

    def __init__(self, lock: "BodyLock", owner: str, priority: Priority) -> None:
        self.lease_id = next(Lease._ids)
        self.owner = owner
        self.priority = priority
        self._lock = lock
        self.active = True
        self.revoked_by: str | None = None
        self.revoked = asyncio.Event()
        self.body = LeasedBody(self)

    def check(self) -> None:
        if not self.active:
            raise BodyLockLost(f"lease of {self.owner!r} was revoked by {self.revoked_by!r}")

    def release(self) -> None:
        self._lock.release(self)

    def __repr__(self) -> str:
        return f"Lease({self.owner!r}, {self.priority.name}, active={self.active})"


class BodyLock:
    def __init__(self, body: Body, publish: Callable[[Any], None] | None = None) -> None:
        self._body = body
        self._holder: Lease | None = None
        self._cond = asyncio.Condition()
        self._publish = publish

    @property
    def raw_body(self) -> Body:
        """The unleased body: runner/PauseController only."""
        return self._body

    def current(self) -> Lease | None:
        return self._holder

    def _emit(self, owner: str | None, priority: int | None, preempted: str | None) -> None:
        if self._publish is None:
            return
        from .events import BodyLockChanged

        self._publish(BodyLockChanged(owner=owner, priority=priority, preempted=preempted))

    async def acquire(self, owner: str, priority: Priority, *, preempt: bool = True, timeout: float | None = None) -> Lease:
        preempted: str | None = None
        async with self._cond:
            while self._holder is not None:
                holder = self._holder
                if preempt and priority > holder.priority:
                    holder.active = False
                    holder.revoked_by = owner
                    holder.revoked.set()
                    self._holder = None
                    preempted = holder.owner
                    await self._body.release_all()
                    break
                try:
                    await asyncio.wait_for(self._cond.wait(), timeout)
                except asyncio.TimeoutError as exc:
                    raise BodyLockLost(f"{owner!r} timed out waiting for the body (held by {holder.owner!r})") from exc
            lease = Lease(self, owner, priority)
            self._holder = lease
        self._emit(owner, int(priority), preempted)
        return lease

    def release(self, lease: Lease) -> None:
        if self._holder is lease:
            self._holder = None
            lease.active = False
            self._emit(None, None, None)

            async def _notify() -> None:
                async with self._cond:
                    self._cond.notify_all()

            try:
                asyncio.get_running_loop().create_task(_notify())
            except RuntimeError:
                pass

    @asynccontextmanager
    async def hold(self, owner: str, priority: Priority, **kw: Any) -> AsyncIterator[Lease]:
        lease = await self.acquire(owner, priority, **kw)
        try:
            yield lease
        finally:
            if lease.active:
                try:
                    await self._body.release_all()
                finally:
                    self.release(lease)


class LeasedBody:
    """Lease-checked body facade handed to skills and reflexes (no pause/resume)."""

    def __init__(self, lease: Lease) -> None:
        self._lease = lease

    @property
    def _b(self) -> Body:
        self._lease.check()
        return self._lease._lock.raw_body

    @property
    def capabilities(self) -> BodyCapabilities:
        return self._lease._lock.raw_body.capabilities

    @property
    def lease_active(self) -> bool:
        return self._lease.active

    def client_fps(self) -> float | None:
        """The client's frame rate when the body knows it (a read: no lease needed)."""
        fn = getattr(self._lease._lock.raw_body, "client_fps", None)
        return fn() if callable(fn) else None

    async def capture(self) -> Observation:
        return await self._lease._lock.raw_body.capture()  # perception is shared; no lease needed

    async def capture_motor(self) -> Observation:
        """The motor fast path (``PixelBody.capture_motor``: fresh F3 / HUD, slower channels from a
        parallel full read); bodies without one capture fully. Perception, so no lease needed."""
        fast = getattr(self._lease._lock.raw_body, "capture_motor", None)
        return await (fast() if fast is not None else self.capture())

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode = LookMode.ABS) -> PrimitiveResult:
        return await self._b.look(yaw_deg, pitch_deg, mode)

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        return await self._b.aim_at_screen(px, py)

    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        return await self._b.set_keys(keys)

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        return await self._b.move(keys, ticks)

    async def attack(self, hold_ticks: int = 1) -> PrimitiveResult:
        return await self._b.attack(hold_ticks)

    async def use(self, hold_ticks: int = 1) -> PrimitiveResult:
        return await self._b.use(hold_ticks)

    async def select_slot(self, slot: int) -> PrimitiveResult:
        return await self._b.select_slot(slot)

    def last_pixels(self) -> Any:
        """The last captured frame's pixels (H x W x 3 BGR uint8), or None: a body that keeps no frame (the sim)."""
        fn = getattr(self._b, "last_pixels", None)
        if fn is not None:
            return fn()
        fr = getattr(self._b, "last_frame", None)
        return getattr(fr, "pixels", None) if fr is not None else None

    async def pick_block(self) -> PrimitiveResult:
        fn = getattr(self._b, "pick_block", None)
        if fn is None:
            return PrimitiveResult.failure("body.unsupported", detail={"action": "pick_block"})
        return await fn()

    async def drop(self, stack: bool = False) -> PrimitiveResult:
        return await self._b.drop(stack)

    async def swap_offhand(self) -> PrimitiveResult:
        return await self._b.swap_offhand()

    async def open_inventory(self) -> PrimitiveResult:
        return await self._b.open_inventory()

    async def close_screen(self) -> PrimitiveResult:
        return await self._b.close_screen()

    async def gui_click(self, slot_id: int, button: MouseButton = MouseButton.LEFT, shift: bool = False) -> PrimitiveResult:
        return await self._b.gui_click(slot_id, button, shift)

    async def click_widget(self, widget_id: str) -> PrimitiveResult:
        return await self._b.click_widget(widget_id)

    async def recipe_book_craft(self, item_id: str, count: int = 1) -> PrimitiveResult:
        return await self._b.recipe_book_craft(item_id, count)

    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        return await self._b.press_chord(chord)

    async def wait_ticks(self, ticks: int) -> PrimitiveResult:
        return await self._b.wait_ticks(ticks)

    async def refresh_held(self) -> None:
        fn = getattr(self._b, "refresh_held", None)
        if fn is not None:
            await fn()

    @property
    def last_frame(self) -> Any:
        """The raw body's newest captured frame (pixels; perception is shared, no lease needed), or None."""
        return getattr(self._lease._lock.raw_body, "last_frame", None)

    @property
    def last_motor_frame(self) -> Any:
        """The motor fast path's newest GUI-resolution frame, or None."""
        return getattr(self._lease._lock.raw_body, "last_motor_frame", None)

    @property
    def fov_deg(self) -> float | None:
        """The client's vertical FOV as the body knows it (the pixel view's), or None."""
        v = getattr(getattr(self._lease._lock.raw_body, "view", None), "fov_deg", None)
        return float(v) if isinstance(v, (int, float)) else None

    async def release_all(self) -> PrimitiveResult:
        if not self._lease.active:  # keys belong to whoever preempted us
            return PrimitiveResult.success(detail={"skipped": "lease inactive"})
        return await self._lease._lock.raw_body.release_all()

    def set_f3_heal(self, on: bool) -> None:
        """``PixelBody.set_f3_heal`` (no-op on bodies without an F3 auto-heal)."""
        fn = getattr(self._lease._lock.raw_body, "set_f3_heal", None)
        if fn is not None:
            fn(bool(on))

    async def park_after_open(self) -> bool:
        """``ComposedBody.park_after_open`` (False on bodies without it)."""
        fn = getattr(self._b, "park_after_open", None)
        return bool(await fn()) if fn is not None else False

    @property
    def sneak_pinned(self) -> bool | None:
        """The raw body's pinned crouch (a read: no lease needed); None when the body cannot pin one. Live 2026-10-27:
        release_crouch read ``keymap`` / ``controller``, which this facade lacks, so the crouch was never lifted for the
        F3 presses that close the profiler chart, and each close after a crouched bridge hid F3."""
        v = getattr(self._lease._lock.raw_body, "sneak_pinned", None)
        return None if v is None else bool(v)

    async def hold_sneak(self, on: bool) -> PrimitiveResult:
        """Pin or release the crouch key (``ComposedBody.hold_sneak``); bodies without it fail, so the caller holds sneak
        per action. Live 2026-10-15: this facade lacked it, so the pinned crouch never engaged."""
        fn = getattr(self._b, "hold_sneak", None)
        if fn is None:
            return PrimitiveResult.failure("body.no_pinned_crouch")
        return await fn(bool(on))
