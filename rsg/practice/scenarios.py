"""Scenario and kit control of the rsg-practice mod (PROTOCOL.md section 9, DESIGN.md section 3).

Two mechanisms reach the same ``ScenarioRunner`` in the game:

* the oracle API (:class:`PracticeScenarios`): ``scenario.start/status/stop/reset``,
  ``kit.list/apply`` and ``structures.locate``, with the ``scenario`` push channel feeding
  a record cache keyed by ``run_id`` (so a finished record is still available after the
  next scenario started), and :meth:`PracticeScenarios.wait_finished`, which returns
  ``None`` rather than an invented outcome when a run does not finish in time;
* ``/rsgp`` chat commands (DESIGN.md section 3, "Implementation notes"): the builders below
  produce exact command lines for an operator, for docs, or for
  :meth:`PracticeScenarios.run_command`, which sends them through ``world.command``.
  Every token is validated, so no argument can smuggle another flag or command.

Starting, stopping, resetting and kit changes need a ``COMMANDS`` token (the world
changes); reads need only the client's ``MINEFLAYER_STATE_FULL``. Scenario records are
privileged scoring data: they grade an attempt and are never an agent input.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import untested
from rsg.core.events import Event

from .client import PracticeOracleClient
from .errors import PracticeBadRequest, PracticeProtocolError, PracticeTimeout
from .events import PracticeScenarioFinished
from .protocol import SCHEMA_SCENARIO_RECORD, CommandResult, PushChannel

SCENARIO_ID_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
KIT_ID_RE = re.compile(r"^[a-z0-9_]+$")
PARAM_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
MARK_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
STRUCTURE_KIND_RE = re.compile(r"^(?:minecraft:)?[a-z_]+$")
TARGET_RE = re.compile(r"^[A-Za-z0-9_.:]+$")

SCENARIO_OUTCOMES: tuple[str, ...] = ("success", "failure", "timeout", "aborted")
TIME_WORDS: tuple[str, ...] = ("day", "noon", "dusk", "night", "midnight")
DIFFICULTIES: tuple[str, ...] = ("peaceful", "easy", "normal", "hard")
DIMENSION_WORDS: tuple[str, ...] = ("overworld", "nether", "end")


class ScenarioDefinition(BaseModel):
    """One ``scenario.list`` entry (``ScenarioDefinition`` in the mod)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str
    phase: str | None = None
    title: str | None = None
    procedure: str | None = None
    dimension: str | None = None
    kit: str | None = None
    difficulty: str | None = None
    variants: int | None = None
    set_piece: bool | str | None = None  # the catalogue uses a flag; PROTOCOL.md allows a set-piece id
    fact_ids: tuple[str, ...] = ()
    params: dict[str, Any] = Field(default_factory=dict)
    success: tuple[dict[str, Any], ...] = ()
    fail: tuple[dict[str, Any], ...] = ()
    implemented: bool | None = None
    time_limit_s: float | None = None
    notes: str | None = None


def check_record(doc: Any, *, op: str = "scenario") -> dict[str, Any]:
    """Validate a ``rsg-practice/scenario-record@1`` document's identity fields; returns it as a dict."""
    if not isinstance(doc, Mapping):
        raise PracticeProtocolError("protocol_error", f"expected a scenario record, got {type(doc).__name__}", op=op)
    if doc.get("schema") not in (None, SCHEMA_SCENARIO_RECORD):
        raise PracticeProtocolError("protocol_error", f"not a {SCHEMA_SCENARIO_RECORD} document (schema={doc.get('schema')!r})", op=op)
    if not isinstance(doc.get("run_id"), str) or not isinstance(doc.get("scenario"), str):
        raise PracticeProtocolError("protocol_error", "scenario record without run_id / scenario", op=op)
    outcome = doc.get("outcome")
    if outcome is not None and outcome not in SCENARIO_OUTCOMES:
        raise PracticeProtocolError("protocol_error", f"unknown scenario outcome {outcome!r}", op=op)
    return dict(doc)


def record_finished(doc: Mapping[str, Any]) -> bool:
    return doc.get("outcome") in SCENARIO_OUTCOMES


# --- /rsgp command builders ---------------------------------------------------------------------------------


def _need(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise PracticeBadRequest("bad_request", f"invalid {what}: {value!r}", op="rsgp")
    return value


def _json_token(value: Any, what: str, *, greedy: bool = False) -> str:
    """Compact JSON for a command argument (``ensure_ascii``: never a raw newline).

    ``--param k=v`` flags are split on whitespace by the mod, so their values must be one
    token; a trailing greedy argument (``validate`` params, a mark value) may contain spaces.
    """
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if not greedy and any(ch.isspace() for ch in text):
        raise PracticeBadRequest("bad_request", f"{what} must not contain whitespace (one command token): {text!r}", op="rsgp")
    return text


def rsgp_scenario_start(scenario_id: str, *, variant: int | None = None, kit: str | None = None, params: Mapping[str, Any] | None = None) -> str:
    """``/rsgp scenario start <id> [--variant n] [--kit k] [--param k=v ...]`` (values as JSON)."""
    parts = ["/rsgp", "scenario", "start", _need(SCENARIO_ID_RE, scenario_id, "scenario id")]
    if variant is not None:
        if isinstance(variant, bool) or not isinstance(variant, int) or variant < 0:
            raise PracticeBadRequest("bad_request", f"variant must be a non-negative int, got {variant!r}", op="rsgp")
        parts += ["--variant", str(variant)]
    if kit is not None:
        parts += ["--kit", _need(KIT_ID_RE, kit, "kit id")]
    for k, v in (params or {}).items():
        parts += ["--param", f"{_need(PARAM_KEY_RE, k, 'param key')}={_json_token(v, f'param {k}')}"]
    return " ".join(parts)


def rsgp_scenario(action: Literal["list", "status", "stop", "reset"]) -> str:
    if action not in ("list", "status", "stop", "reset"):
        raise PracticeBadRequest("bad_request", f"unknown scenario action {action!r}", op="rsgp")
    return f"/rsgp scenario {action}"


def rsgp_kit_apply(kit: str, *, keep: bool = False) -> str:
    return f"/rsgp kit apply {_need(KIT_ID_RE, kit, 'kit id')}" + (" --keep" if keep else "")


def rsgp_locate(kind: str, *, bastion_type: str | None = None, max_results: int | None = None, radius_chunks: int | None = None, dimension: str | None = None) -> str:
    parts = ["/rsgp", "locate", _need(STRUCTURE_KIND_RE, kind, "structure kind")]
    if bastion_type is not None:
        parts += ["--type", _need(KIT_ID_RE, bastion_type, "bastion type")]
    if max_results is not None:
        parts += ["--max", str(int(max_results))]
    if radius_chunks is not None:
        parts += ["--radius", str(int(radius_chunks))]
    if dimension is not None:
        if dimension not in DIMENSION_WORDS:
            raise PracticeBadRequest("bad_request", f"dimension must be one of {DIMENSION_WORDS}", op="rsgp")
        parts += ["--dim", dimension]
    return " ".join(parts)


def rsgp_player_reset(*, clear: bool = False, kit: str | None = None) -> str:
    parts = ["/rsgp", "player", "reset"]
    if clear:
        parts.append("--clear")
    if kit is not None:
        parts += ["--kit", _need(KIT_ID_RE, kit, "kit id")]
    return " ".join(parts)


def rsgp_difficulty(level: str) -> str:
    if level not in DIFFICULTIES:
        raise PracticeBadRequest("bad_request", f"difficulty must be one of {DIFFICULTIES}", op="rsgp")
    return f"/rsgp difficulty {level}"


def rsgp_time(value: int | str) -> str:
    if isinstance(value, bool):
        raise PracticeBadRequest("bad_request", "time must be ticks or a word", op="rsgp")
    if isinstance(value, int):
        if value < 0:
            raise PracticeBadRequest("bad_request", "time ticks must be >= 0", op="rsgp")
        return f"/rsgp time {value}"
    if value not in TIME_WORDS:
        raise PracticeBadRequest("bad_request", f"time must be ticks or one of {TIME_WORDS}", op="rsgp")
    return f"/rsgp time {value}"


def rsgp_validate(target: str, params: Mapping[str, Any] | None = None) -> str:
    """``/rsgp validate <fact-id|V-id|experiment|all> [json-params]``."""
    line = f"/rsgp validate {_need(TARGET_RE, target, 'validation target')}"
    if params:
        line += " " + _json_token(dict(params), "params", greedy=True)
    return line


def rsgp_validate_mark(key: str, value: Any = None) -> str:
    """``/rsgp validate mark <key> [value]``; the mod parses the value as JSON (raw text otherwise)."""
    line = f"/rsgp validate mark {_need(MARK_KEY_RE, key, 'mark key')}"
    if value is not None:
        line += " " + _json_token(value, "mark value", greedy=True)
    return line


# --- oracle-API control -----------------------------------------------------------------------------------------


@untested("exercised against rsg.practice.testing.FakePracticeServer only; never against a live rsg-practice build")
class PracticeScenarios:
    """Scenario / kit control over a connected :class:`PracticeOracleClient`."""

    def __init__(self, client: PracticeOracleClient, *, publish: Callable[[Event], Any] | None = None) -> None:
        self.client = client
        self._publish = publish
        self._records: dict[str, dict[str, Any]] = {}
        self._remove = client.add_listener(PushChannel.SCENARIO.value, self._on_push)
        self._watching = False

    def close(self) -> None:
        """Stop listening to scenario pushes (the client stays open)."""
        self._remove()

    async def watch(self) -> None:
        """Subscribe to the ``scenario`` channel so finished records arrive as they happen."""
        await self.client.subscribe([PushChannel.SCENARIO.value], queue=False)
        self._watching = True

    def _remember(self, doc: Mapping[str, Any]) -> dict[str, Any]:
        rec = check_record(doc)
        prev = self._records.get(rec["run_id"])
        if prev is not None and record_finished(prev) and not record_finished(rec):
            return prev  # never let a stale running copy overwrite a finished record
        self._records[rec["run_id"]] = rec
        return rec

    def _on_push(self, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        rec = msg.get("record")
        if kind not in ("scenario_started", "scenario_finished") or not isinstance(rec, Mapping):
            return
        try:
            stored = self._remember(rec)
        except PracticeProtocolError:
            return
        if kind == "scenario_finished" and self._publish is not None:
            self._publish(PracticeScenarioFinished(practice_run_id=stored["run_id"], scenario=stored["scenario"], outcome=stored.get("outcome")))

    def cached(self, run_id: str) -> dict[str, Any] | None:
        rec = self._records.get(run_id)
        return None if rec is None else dict(rec)

    # -- reads ------------------------------------------------------------------------------------------------
    async def list(self) -> list[ScenarioDefinition]:
        res = await self.client.request("scenario.list")
        return [ScenarioDefinition.model_validate(d) for d in (res or [])]

    async def status(self) -> dict[str, Any] | None:
        """The active scenario's record so far, else the last one, else ``None``."""
        res = await self.client.request("scenario.status")
        return None if res is None else self._remember(res)

    async def record(self, run_id: str) -> dict[str, Any] | None:
        """The record of ``run_id`` from the cache or ``scenario.status``; ``None`` if unknown."""
        rec = self._records.get(run_id)
        if rec is not None and record_finished(rec):
            return dict(rec)
        cur = await self.status()
        if cur is not None and cur["run_id"] == run_id:
            return dict(cur)
        return None if rec is None else dict(rec)

    async def kits(self) -> list[dict[str, Any]]:
        return [dict(k) for k in (await self.client.request("kit.list") or [])]

    async def locate(
        self,
        kinds: Sequence[str],
        *,
        dimension: str | None = None,
        bastion_type: str | None = None,
        max_results: int = 8,
        radius_chunks: int = 64,
        from_pos: Sequence[float] | None = None,
        exhaustive: bool = True,
    ) -> list[dict[str, Any]]:
        """Structure starts (``structures.locate`` with ``exhaustive``, else held data only)."""
        args: dict[str, Any] = {"kinds": [_need(STRUCTURE_KIND_RE, k, "structure kind") for k in kinds], "max": max_results, "radius_chunks": radius_chunks}
        if dimension is not None:
            args["dimension"] = dimension
        if bastion_type is not None:
            args["bastion_type"] = bastion_type
        if from_pos is not None:
            args["from"] = list(from_pos)
        return await self.client.state_structures(locate=exhaustive, **args)

    # -- changes (COMMANDS) ----------------------------------------------------------------------------------
    async def start(
        self,
        scenario_id: str,
        *,
        variant: int = 0,
        kit: str | None = None,
        params: Mapping[str, Any] | None = None,
        wait_setup: bool = True,
    ) -> dict[str, Any]:
        """Start a scenario (aborting any active one); returns the record after setup (``outcome: null``)."""
        _need(SCENARIO_ID_RE, scenario_id, "scenario id")
        if isinstance(variant, bool) or not isinstance(variant, int) or variant < 0:
            raise PracticeBadRequest("bad_request", f"variant must be a non-negative int, got {variant!r}", op="scenario.start")
        args: dict[str, Any] = {"id": scenario_id, "variant": variant, "wait_setup": wait_setup}
        if kit is not None:
            args["kit"] = _need(KIT_ID_RE, kit, "kit id")
        if params:
            args["params"] = dict(params)
        return self._remember(await self.client.request("scenario.start", args))

    async def stop(self, reason: str | None = None) -> dict[str, Any]:
        return self._remember(await self.client.request("scenario.stop", {"reason": reason} if reason else {}))

    async def reset(self) -> dict[str, Any]:
        """Restart the current scenario with the same id, variant, kit and params."""
        return self._remember(await self.client.request("scenario.reset"))

    async def apply_kit(self, kit: str, *, clear: bool = True) -> dict[str, Any]:
        return dict(await self.client.request("kit.apply", {"kit": _need(KIT_ID_RE, kit, "kit id"), "clear": clear}))

    async def run_command(self, command: str, *, as_player: str | bool | None = None) -> CommandResult:
        """Send one ``/rsgp`` command line through ``world.command`` (permission level 2).

        The client's command policy applies: ``/rsgp tick ...`` needs SYNC_STEPPING and
        ``/rsgp labels ...`` TEACHER_LABELS (``PrivilegedChannelForbidden`` otherwise).
        """
        if not command.startswith("/rsgp ") or "\n" in command or "\r" in command:
            raise PracticeBadRequest("bad_request", f"not a single /rsgp command line: {command!r}", op="world.command")
        return await self.client.world_command(command, as_player=as_player)

    # -- waiting -----------------------------------------------------------------------------------------------
    async def wait_finished(self, run_id: str, *, timeout_s: float, poll_s: float = 1.0) -> dict[str, Any] | None:
        """The finished record of ``run_id``, or ``None`` if it did not finish within ``timeout_s``.

        Uses ``scenario_finished`` pushes when :meth:`watch` was called and polls
        ``scenario.status`` every ``poll_s`` otherwise (and as a fallback). Never invents an
        outcome.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            rec = self._records.get(run_id)
            if rec is not None and record_finished(rec):
                return dict(rec)
            cur = await self.status()
            if cur is not None and cur["run_id"] == run_id and record_finished(cur):
                return dict(cur)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            step = min(poll_s, remaining)
            if self._watching:
                try:
                    await self.client.wait_push(
                        PushChannel.SCENARIO.value,
                        lambda m: m.get("kind") == "scenario_finished" and isinstance(m.get("record"), Mapping) and m["record"].get("run_id") == run_id,
                        timeout_s=step,
                    )
                except PracticeTimeout:
                    pass
            else:
                await asyncio.sleep(step)
