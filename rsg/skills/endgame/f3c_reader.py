"""F3+C as an exact yaw / position source: tap-only, clipboard saved and restored, OFF by default.

Flag: ``F3CReader(enabled=False)`` unless the caller opts in, AND the ruleset input policy must
allow the chord (``calculator_mode: f3c_clipboard``); a denial disables the reader for the rest
of the run instead of raising into the skill. See ``docs/BOT_ADVANTAGES.md`` item 1b.

Safety
    * Tap only: the body presses F3 + C and releases in one batch. The reader refuses to start
      when the body's configured tap (``tuning.key_tap_s``) exceeds :data:`F3C_MAX_HOLD_S`,
      measures every chord call, and on any call longer than that releases all keys and
      disables itself (the client's debug crash needs both keys held for 10 s).
    * The user's clipboard: every read saves the whole pasteboard (all items, all types) first
      and restores it right after, also on errors. A clipboard that cannot be saved faithfully
      disables the reader (never clobber content we cannot put back).
    * ``user_active``: an optional callable; while it returns True (the user is at the Mac) the
      reader does nothing, so the copy never lands in a clipboard someone is using.

The yaw is returned as TEXT (two decimals) for :meth:`rsg.calculators.yaw_ledger.AxisLedger.observe_f3c`.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Protocol

from rsg.calculators.f3c import F3C_MAX_HOLD_S, F3CReading, parse_f3c
from rsg.core.errors import InputDenied
from rsg.core.input_policy import Chord


class Clipboard(Protocol):
    def change_count(self) -> int: ...

    def text(self) -> str | None: ...

    def snapshot(self) -> Any: ...

    def restore(self, snap: Any) -> None: ...


class MemoryClipboard:
    """In-process clipboard (tests, and bodies that are not on macOS)."""

    def __init__(self, content: dict[str, bytes] | None = None) -> None:
        self.items: list[dict[str, bytes]] = [dict(content)] if content else []
        self._count = 0

    def change_count(self) -> int:
        return self._count

    def text(self) -> str | None:
        for it in self.items:
            b = it.get("public.utf8-plain-text")
            if b is not None:
                return b.decode("utf-8", "replace")
        return None

    def set_text(self, s: str) -> None:  # what the game does on F3+C
        self.items = [{"public.utf8-plain-text": s.encode("utf-8")}]
        self._count += 1

    def snapshot(self) -> Any:
        return [dict(it) for it in self.items]

    def restore(self, snap: Any) -> None:
        self.items = [dict(it) for it in snap]
        self._count += 1


class AppKitClipboard:
    """The macOS general pasteboard through PyObjC: every item and every type is saved."""

    def __init__(self) -> None:
        from AppKit import NSPasteboard  # type: ignore[import-not-found]

        self._pb = NSPasteboard.generalPasteboard()

    def change_count(self) -> int:
        return int(self._pb.changeCount())

    def text(self) -> str | None:
        s = self._pb.stringForType_("public.utf8-plain-text")
        return None if s is None else str(s)

    def snapshot(self) -> Any:
        items = []
        for it in self._pb.pasteboardItems() or []:
            d = {}
            for t in it.types():
                data = it.dataForType_(t)
                if data is None:
                    raise RuntimeError(f"pasteboard type {t} has no data (lazy provider): cannot save it faithfully")
                d[str(t)] = bytes(data)
            items.append(d)
        return items

    def restore(self, snap: Any) -> None:
        from AppKit import NSPasteboardItem  # type: ignore[import-not-found]
        from Foundation import NSData  # type: ignore[import-not-found]

        self._pb.clearContents()
        objs = []
        for d in snap:
            item = NSPasteboardItem.alloc().init()
            for t, b in d.items():
                item.setData_forType_(NSData.dataWithBytes_length_(b, len(b)), t)
            objs.append(item)
        if objs:
            self._pb.writeObjects_(objs)


class F3CReader:
    """One F3+C read per :meth:`read`; None whenever it is off, disabled or the copy failed."""

    def __init__(
        self,
        body: Any,
        clipboard: Clipboard | None,
        *,
        enabled: bool = False,
        max_hold_s: float = F3C_MAX_HOLD_S,
        user_active: Callable[[], bool] | None = None,
        timeout_s: float = 0.6,
        poll_s: float = 0.02,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.body = body
        self.clipboard = clipboard
        self.enabled = bool(enabled)
        self.max_hold_s = float(max_hold_s)
        self.user_active = user_active
        self.timeout_s = float(timeout_s)
        self.poll_s = float(poll_s)
        self.clock = clock
        self.sleep = sleep
        self.disabled_reason: str | None = None
        self.reads = 0
        self.notes: list[str] = []
        tap = getattr(getattr(body, "tuning", None), "key_tap_s", None)
        if isinstance(tap, (int, float)) and tap > self.max_hold_s:
            self.disabled_reason = f"the body's key tap is {tap:.2f} s (> {self.max_hold_s:.2f} s): F3+C would not be a tap"
        if clipboard is None:
            self.disabled_reason = self.disabled_reason or "no clipboard backend"

    @property
    def available(self) -> bool:
        return self.enabled and self.disabled_reason is None

    def _disable(self, why: str) -> None:
        self.disabled_reason = why
        self.notes.append(f"F3+C disabled: {why}")

    async def read(self) -> F3CReading | None:
        if not self.available:
            return None
        if self.user_active is not None and self.user_active():
            self.notes.append("F3+C skipped: the user is active on this Mac")
            return None
        cb = self.clipboard
        assert cb is not None
        try:
            saved = cb.snapshot()
        except Exception as e:  # noqa: BLE001 - any failure to save means we must not overwrite
            self._disable(f"clipboard cannot be saved ({e})")
            return None
        before = cb.change_count()
        t0 = self.clock()
        changed = False
        try:
            try:
                r = await self.body.press_chord(Chord.F3_C)
            except InputDenied as e:
                self._disable(f"input policy: {e}")
                return None
            finally:
                held = self.clock() - t0
                if held > self.max_hold_s:
                    rel = getattr(self.body, "release_all", None)
                    if rel is not None:
                        await rel()
                    self._disable(f"the chord call lasted {held:.2f} s (> {self.max_hold_s:.2f} s)")
            if r is not None and getattr(r, "ok", True) is False:
                self.notes.append(f"F3+C chord not pressed: {getattr(r, 'reason', r)}")
                return None
            waited = 0.0
            while cb.change_count() == before and waited < self.timeout_s:
                await self.sleep(self.poll_s)
                waited += self.poll_s
            changed = cb.change_count() != before
            if not changed:
                self.notes.append("F3+C: the clipboard did not change")
                return None
            reading = parse_f3c(cb.text())
            if reading is None:
                self.notes.append("F3+C: unexpected clipboard text")
            else:
                self.reads += 1
            return reading
        finally:
            if changed or cb.change_count() != before:
                try:
                    cb.restore(saved)
                except Exception as e:  # noqa: BLE001
                    self._disable(f"clipboard restore failed ({e})")


__all__ = ["AppKitClipboard", "Clipboard", "F3CReader", "MemoryClipboard"]
