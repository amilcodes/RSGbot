"""Operator pause in a live segment attempt (the director's side).

:class:`DirectorOperatorPause` puts a :class:`~rsg.bodies.pixel.operator.OperatorPauseCoordinator`
around one attempt:

* an attempt does not START while the operator pause is on (:meth:`wait_before_start`, before
  the game window is activated);
* the coordinator runs from the body start to the end of the attempt (freeze / release /
  re-activate / re-prime / re-capture, see its module);
* while paused the director's watch loop holds (:meth:`hold`): no scoring, no frozen-world
  watchdog, no frames saved; the paused wall time is excluded from the wall budget and the
  IGT the world ran meanwhile (it does when it could not be frozen) from the IGT budget; the
  watchdog's history restarts after the resume;
* the attempt record gets ``operator_pauses`` (count, paused seconds, intervals, why the
  oracle tick freeze was not used).

Freezing through the oracle (:class:`OracleTickFreezer`, ``tick.freeze`` / ``tick.unfreeze``)
needs the ``SYNC_STEPPING`` capability, which the ruleset grants to TRAINING / TRAINER only. A live attempt run as VALIDATION / VALIDATOR gets a freezer
that reports itself unavailable (the reason is logged and recorded) and the in-game pause is
used, only while Minecraft is frontmost. A TRAINING attempt (``rsg.live.bench --mode training``)
freezes ticks for operator pauses and, with ``DirectorOptions.think_pause="tick_freeze"``, for
the agent's think pauses too (:class:`TickFreezePauser`, one shared owner-counted freezer).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from rsg.core.ruleset import Channel, active_ruleset


class OracleTickFreezer:
    """``tick.freeze`` / ``tick.unfreeze`` through the arena's oracle client, when it holds SYNC_STEPPING.

    Shared by the operator pause and the agent's think pauses (:class:`TickFreezePauser`), so it
    counts owners: the world is frozen while ANY owner holds it, and ``tick.unfreeze`` is sent
    only when the last owner lets go (an operator resume never unfreezes a think pause, nor the
    other way round)."""

    def __init__(self, arena: Any) -> None:
        self.arena = arena
        self.owners: set[str] = set()
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        client = getattr(self.arena, "client", None)
        holds = getattr(client, "holds", None)
        if callable(holds) and holds(Channel.SYNC_STEPPING):
            return True, "the oracle client holds SYNC_STEPPING"
        rs = active_ruleset()
        who = f"{rs.role.value} in {rs.mode.value}" if rs is not None else "this process"
        return False, (
            f"oracle tick freeze not allowed: SYNC_STEPPING is not granted to {who} "
            "(TRAINING / TRAINER only, minted by TrainingMode); the in-game pause is used while Minecraft is frontmost"
        )

    async def freeze(self, owner: str = "operator") -> Any:
        first = not self.owners
        self.owners.add(owner)
        if not first:
            return {"frozen": True, "already": sorted(self.owners - {owner})}
        try:
            self.calls += 1
            return await self.arena.client.call("tick.freeze")
        except BaseException:
            self.owners.discard(owner)
            raise

    async def unfreeze(self, owner: str = "operator") -> Any:
        self.owners.discard(owner)
        if self.owners:
            return {"frozen": True, "held_by": sorted(self.owners)}
        self.calls += 1
        return await self.arena.client.call("tick.unfreeze")

    async def frozen(self) -> bool | None:
        """The mod's own view (``tick.status``); None when it cannot be read."""
        try:
            st = await self.arena.client.call("tick.status")
        except Exception:  # noqa: BLE001
            return None
        if isinstance(st, dict):
            v = st.get("frozen")
            return bool(v) if v is not None else None
        v = getattr(st, "frozen", None)
        return bool(v) if v is not None else None

    async def force_unfreeze(self) -> Any:
        """Drop every owner and unfreeze (attempt start / end: no stale freeze outlives an attempt)."""
        self.owners.clear()
        self.calls += 1
        return await self.arena.client.call("tick.unfreeze")


THINK_OWNER = "think"


class TickFreezePauser:
    """The agent's :class:`~rsg.core.clock.PauseActuator` in TRAINING: think pauses freeze the
    world through the oracle (``tick.freeze``) instead of opening the in-game pause menu.

    * no key is pressed (no Esc menu, no F3+Esc chord that can leave F3 closed, nothing that
      depends on reading a white "Game paused" label over snow), and the frame stays the game
      view, so perception keeps working while Claude thinks;
    * keys and buttons are released before freezing (a held key would apply on the first tick
      after the unfreeze);
    * confirmation is the mod's ``tick.status`` (``frozen``), not the frame;
    * ``pause`` with any variant freezes (the Esc-menu-only callers, e.g. the options-menu
      primitive, are not used by the micro-bench tasks; they fail on the missing menu).

    TRAINING only: the oracle client must hold ``SYNC_STEPPING`` (``OracleTickFreezer.available``).
    """

    variant_label = "tick_freeze"

    def __init__(self, body: Any, freezer: OracleTickFreezer, *, owner: str = THINK_OWNER) -> None:
        self.body = body
        self.freezer = freezer
        self.owner = owner
        self.pauses = 0
        self.freeze_s = 0.0
        self._t0: float | None = None

    async def pause(self, variant: Any = None) -> Any:  # noqa: ARG002 - every variant freezes
        from rsg.core.body import PrimitiveResult

        try:
            await self.body.release_all()
        except Exception:  # noqa: BLE001 - the freeze still stops the world
            pass
        try:
            await self.freezer.freeze(self.owner)
        except Exception as exc:  # noqa: BLE001
            return PrimitiveResult.failure("live.tick_freeze_failed", detail={"error": f"{type(exc).__name__}: {exc}"})
        self.pauses += 1
        self._t0 = time.monotonic()
        return PrimitiveResult.success(detail={"variant": self.variant_label})

    async def resume(self) -> Any:
        from rsg.core.body import PrimitiveResult

        try:
            await self.freezer.unfreeze(self.owner)
        except Exception as exc:  # noqa: BLE001
            return PrimitiveResult.failure("live.tick_unfreeze_failed", detail={"error": f"{type(exc).__name__}: {exc}"})
        if self._t0 is not None:
            self.freeze_s += time.monotonic() - self._t0
            self._t0 = None
        return PrimitiveResult.success(detail={"variant": self.variant_label})

    async def confirm_paused(self) -> bool:
        return self.owner in self.freezer.owners and (await self.freezer.frozen()) is True

    async def confirm_running(self) -> bool:
        if self.owner in self.freezer.owners:
            return False
        if self.freezer.owners:
            return True  # another owner (the operator pause) holds the world; this pause is over
        return (await self.freezer.frozen()) is False

    def record(self) -> dict[str, Any]:
        return {"mode": self.variant_label, "pauses": self.pauses, "frozen_s": round(self.freeze_s, 2), "oracle_calls": self.freezer.calls}


class DirectorOperatorPause:
    """The operator pause of one :class:`~rsg.live.director.SegmentDirector` attempt."""

    def __init__(self, director: Any, agent: Any, coordinator: Any) -> None:
        self.d = director
        self.agent = agent
        self.coord = coordinator

    @classmethod
    def attach(cls, director: Any, agent: Any, gate: Any = None) -> "DirectorOperatorPause | None":
        """None when the body has no operator gate (and none was given)."""
        from rsg.bodies.pixel.operator import OperatorPauseCoordinator

        controller = getattr(agent.body, "controller", None)
        if gate is not None and controller is not None:
            controller.operator_gate = gate
        gate = getattr(controller, "operator_gate", None)
        if gate is None:
            return None
        coord = OperatorPauseCoordinator(
            agent.body,
            gate,
            agent_pause=agent.pause,
            activate=director.activate,
            freezer=director.tick_freezer(),
            log_fn=lambda action, result="": director._oplog(action, result),
            resume_unowned=True,  # the director resumes unowned pause screens anyway (auto_resume_unexpected)
            resume_timeout_s=120.0,  # a game that cannot be activated again ends the attempt instead of hanging it
            what=f"segment {director.spec.id} attempt {director.attempt_id}",
        )
        return cls(director, agent, coord)

    @property
    def paused(self) -> bool:
        return self.coord.paused

    def gate_closed(self) -> bool:
        try:
            return bool(self.coord.gate.closed())
        except Exception:  # noqa: BLE001
            return True

    async def wait_before_start(self) -> float:
        return await self.coord.wait_resumed()

    def start(self) -> None:
        self.coord.start()

    async def stop(self) -> None:
        await self.coord.stop()

    def _killed(self) -> bool:
        """The operator kill switch fired: it takes precedence, the hold never outlasts it."""
        return bool(getattr(getattr(getattr(self.agent, "body", None), "controller", None), "killed", False))

    async def hold(self, stack_task: "asyncio.Task[Any]") -> None:
        """The watch loop while paused: wait for the resume (or the stack ending / a violation),
        then exclude the paused wall time and the IGT the world ran meanwhile."""
        d, w = self.d, self.d.w
        t0 = time.monotonic()
        s0 = await d.arena.sample(gate=d.spec.exit_gate)
        d._note_sample(s0)
        igt0 = s0.igt_ticks if s0.error is None else w.igt_last
        while self.coord.paused and not stack_task.done() and w.violation is None and not self._killed():
            await asyncio.wait({stack_task}, timeout=0.25)
        w.op_wall_excluded += time.monotonic() - t0
        s1 = await d.arena.sample(gate=d.spec.exit_gate)
        ran = 0
        if s1.error is None and s1.igt_ticks is not None and igt0 is not None:
            ran = max(0, s1.igt_ticks - igt0)
            w.op_igt_excluded += ran  # also when the attempt ends while paused: that IGT is not the agent's
        d._note_sample(s1)
        if self.coord.paused:
            return  # the attempt ends while paused (the director stops it), or the kill switch fired
        # the frozen-world watchdog and the exit gate's hold start over
        w.frozen_since = None
        w.igt_prev = None
        w.igt_trail.clear()
        w.pass_since = None
        d._oplog("operator pause excluded", f"wall {time.monotonic() - t0:.1f}s, IGT {ran / 20:.1f}s (world {'frozen' if ran == 0 else 'ran'} while paused)")

    def record(self) -> dict[str, Any]:
        rec = self.coord.record()
        rec["igt_excluded_s"] = round(self.d.w.op_igt_excluded / 20, 2)
        rec["wall_excluded_s"] = round(self.d.w.op_wall_excluded, 2)
        return rec


__all__ = ["DirectorOperatorPause", "OracleTickFreezer", "THINK_OWNER", "TickFreezePauser"]
