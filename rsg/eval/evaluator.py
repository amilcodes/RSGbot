"""The EVALUATOR role: an independent scoring process beside a ruleset run.

During a ``RULESET_*`` run the evaluator is a **separate OS process** (rsg.eval.process)
holding only the evaluator-during-run grant: State Output, the SpeedRunIGT record, video
and the write-only result sink. It has no handle into agent memory and cannot read the
agent's run log until the run has terminated:

* :class:`StateOutputReader` reads the State Output mod's ``wpstateout.txt``
  (``title``, ``generating,NN``, ``inworld,unpaused`` / ``paused`` / ``gamescreenopen`` ...),
  which gives the evaluator its own pause count, paused time and world-exit detection;
* :class:`SpeedRunIgtRecordReader` reads the SpeedRunIGT ``record.json`` after the run
  (official IGT / RTA, retimed IGT, completion flag, timelines);
* :class:`WriteOnlyResultSink` appends hash-chained JSON lines to the evaluator's sink
  directory (forbidden to the agent process). It has no read API;
  :func:`verify_sink_chain` checks the chain post-run;
* :class:`ObsVideoHook` drives OBS through obs-websocket v5 (placeholder until OBS is
  configured) and :class:`VideoProbe` measures a recording's duration post-run;
* :class:`EvaluatorSession` ties them together. ``open_agent_log`` asks the installed
  ruleset for a ``RUN_LOG_READ`` token, which raises ``PrivilegedChannelForbidden``
  during a run.

Missing configuration is recorded as an unavailable component in the
:class:`EvaluatorReport`; nothing is ever fabricated.
"""

import asyncio
import base64
import hashlib
import json
import os
import time
import uuid as uuid_mod
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.records import canonical_hash
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter, ProcessRole, Ruleset

from .errors import SinkTampered
from .logs import RunArtifactReader

# --- State Output ---------------------------------------------------------------------------------------


class GameState(StrEnum):
    """States written by the State Output mod (``wpstateout.txt``)."""

    WAITING = "waiting"
    TITLE = "title"
    GENERATING = "generating"
    PREVIEWING = "previewing"
    WALL = "wall"
    INWORLD_UNPAUSED = "inworld_unpaused"
    INWORLD_PAUSED = "inworld_paused"
    INWORLD_GAMESCREEN = "inworld_gamescreenopen"
    UNKNOWN = "unknown"

    @property
    def in_world(self) -> bool:
        return self in (GameState.INWORLD_UNPAUSED, GameState.INWORLD_PAUSED, GameState.INWORLD_GAMESCREEN)


class StateSample(BaseModel):
    model_config = ConfigDict(frozen=True)

    wall: float
    state: GameState
    progress: int | None = None  # generating / previewing percentage
    raw: str | None = None


def parse_state_output(text: str | None, wall: float) -> StateSample:
    """Parse one ``wpstateout.txt`` content. Unrecognised content is UNKNOWN (never guessed)."""
    if text is None:
        return StateSample(wall=wall, state=GameState.UNKNOWN)
    raw = text.strip()
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if not parts:
        return StateSample(wall=wall, state=GameState.UNKNOWN, raw=raw)
    head, rest = parts[0], parts[1:]
    if head == "inworld":
        sub = rest[0] if rest else ""
        mapping = {"unpaused": GameState.INWORLD_UNPAUSED, "paused": GameState.INWORLD_PAUSED, "gamescreenopen": GameState.INWORLD_GAMESCREEN}
        return StateSample(wall=wall, state=mapping.get(sub, GameState.UNKNOWN), raw=raw)
    if head in ("generating", "previewing"):
        prog = int(rest[0]) if rest and rest[0].isdigit() else None
        return StateSample(wall=wall, state=GameState(head), progress=prog, raw=raw)
    if head in ("waiting", "title", "wall"):
        return StateSample(wall=wall, state=GameState(head), raw=raw)
    return StateSample(wall=wall, state=GameState.UNKNOWN, raw=raw)


class StateTimelineSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    samples: int
    transitions: int
    first_inworld_wall: float | None
    last_wall: float | None
    pause_count: int  # thinking pauses: every pause except the world-load pause
    paused_seconds: float
    inworld_seconds: float
    world_exits: int  # left the world (title / generating / waiting) after first entering it
    unknown_seconds: float  # unreadable / unrecognised samples (overlaps the surrounding known state)
    states_seen: tuple[str, ...]
    load_pauses: int = 0  # paused on world entry before the first unpaused sample (legal, not a thinking pause)
    load_paused_seconds: float = 0.0


class StateTimeline:
    """Evaluator-side game-state timeline built from State Output samples (change points only).

    UNKNOWN samples (unreadable, empty or half-written ``wpstateout.txt``: the mod rewrites
    it in place) never become change points. The previous known state is kept through the
    gap, whose length is reported in ``unknown_seconds``, so a transient read glitch inside
    a pause cannot split it into two pauses.
    """

    def __init__(self) -> None:
        self.points: list[StateSample] = []
        self.samples = 0
        self.unknown_spans: list[tuple[float, float]] = []
        self._unknown_since: float | None = None

    def observe(self, sample: StateSample) -> bool:
        """Record a sample; returns True when the (known) state changed."""
        self.samples += 1
        if sample.state is GameState.UNKNOWN:
            if self._unknown_since is None:
                self._unknown_since = sample.wall
            return False
        if self._unknown_since is not None:
            self.unknown_spans.append((self._unknown_since, sample.wall))
            self._unknown_since = None
        if self.points and self.points[-1].state is sample.state:
            return False
        self.points.append(sample)
        return True

    def summary(self, end_wall: float | None = None) -> StateTimelineSummary:
        pts = self.points
        end = end_wall if end_wall is not None else (pts[-1].wall if pts else None)
        first_in = next((p.wall for p in pts if p.state.in_world), None)
        pause_count = load_pauses = 0
        paused = load_paused = inworld = 0.0
        exits = 0
        entered = False
        unpaused_seen = False  # since the last world entry
        for i, p in enumerate(pts):
            nxt = pts[i + 1].wall if i + 1 < len(pts) else end
            dur = max(0.0, (nxt or p.wall) - p.wall)
            if p.state.in_world and not entered:
                entered = True
                unpaused_seen = False
            if p.state is GameState.INWORLD_UNPAUSED:
                unpaused_seen = True
            if p.state is GameState.INWORLD_PAUSED:
                if unpaused_seen:
                    pause_count += 1
                    paused += dur
                else:  # the world opened paused (world-load pause): legal, not a thinking pause
                    load_pauses += 1
                    load_paused += dur
            if p.state.in_world:
                inworld += dur
            elif entered and p.state in (GameState.TITLE, GameState.WAITING, GameState.GENERATING, GameState.PREVIEWING, GameState.WALL):
                exits += 1
                entered = False
        unknown = sum(b - a for a, b in self.unknown_spans)
        if self._unknown_since is not None and end is not None:
            unknown += max(0.0, end - self._unknown_since)
        seen = list(dict.fromkeys(p.state.value for p in pts))
        if self.unknown_spans or self._unknown_since is not None:
            seen.append(GameState.UNKNOWN.value)
        return StateTimelineSummary(
            samples=self.samples,
            transitions=max(0, len(pts) - 1),
            first_inworld_wall=first_in,
            last_wall=end,
            pause_count=pause_count,
            paused_seconds=paused,
            inworld_seconds=inworld,
            world_exits=exits,
            unknown_seconds=unknown,
            states_seen=tuple(seen),
            load_pauses=load_pauses,
            load_paused_seconds=load_paused,
        )


class StateOutputReader(PrivilegedAdapter):
    """Reads the State Output mod file (evaluator only)."""

    REQUIRED_CHANNELS = (Channel.STATE_OUTPUT,)

    def __init__(self, path: Path | str, *tokens: CapabilityToken, wall: Callable[[], float] = time.time) -> None:
        super().__init__(*tokens)
        self.path = Path(path)
        self._wall = wall

    @classmethod
    def from_settings(cls, settings: Settings, *tokens: CapabilityToken, wall: Callable[[], float] = time.time) -> "StateOutputReader":
        path = settings.eval.state_output_path
        if path is None:
            raise NotConfigured(
                "eval.state_output",
                "install the State Output mod and set eval.state_output_path to its wpstateout.txt",
                env_var="RSG__EVAL__STATE_OUTPUT_PATH",
                config_key="eval.state_output_path",
                doc="docs/ENABLING.md#evaluator-mods",
            )
        return cls(path, *tokens, wall=wall)

    def read(self) -> StateSample:
        now = self._wall()
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return StateSample(wall=now, state=GameState.UNKNOWN)
        return parse_state_output(text, now)


# --- SpeedRunIGT -------------------------------------------------------------------------------------------------


class IgtTimelineEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    igt_ms: int | None = None
    rta_ms: int | None = None


class SpeedRunIgtRecord(BaseModel):
    """The fields of a SpeedRunIGT ``record.json`` the evaluator uses (others kept in ``raw``)."""

    model_config = ConfigDict(frozen=True)

    final_igt_ms: int | None = None
    final_rta_ms: int | None = None
    retimed_igt_ms: int | None = None
    is_completed: bool | None = None
    run_type: str | None = None
    category: str | None = None
    mc_version: str | None = None
    open_lan: Any = None
    is_cheat_allowed: bool | None = None
    timelines: tuple[IgtTimelineEntry, ...] = ()
    source_path: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)

    @property
    def igt_seconds(self) -> float | None:
        return None if self.final_igt_ms is None else self.final_igt_ms / 1000.0

    @property
    def rta_seconds(self) -> float | None:
        return None if self.final_rta_ms is None else self.final_rta_ms / 1000.0

    def timeline(self, name: str) -> IgtTimelineEntry | None:
        return next((t for t in self.timelines if t.name == name), None)


def _int_or_none(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def parse_speedrunigt_record(doc: Mapping[str, Any], source_path: str | None = None) -> SpeedRunIgtRecord:
    """Tolerant parser (the record schema is not formally published; unknown fields are kept in ``raw``)."""
    tl_raw = doc.get("timelines") or []
    entries: list[IgtTimelineEntry] = []
    if isinstance(tl_raw, Mapping):
        tl_raw = [{"name": k, **(v if isinstance(v, Mapping) else {"igt": v})} for k, v in tl_raw.items()]
    for t in tl_raw:
        if isinstance(t, Mapping) and t.get("name"):
            entries.append(IgtTimelineEntry(name=str(t["name"]), igt_ms=_int_or_none(t.get("igt")), rta_ms=_int_or_none(t.get("rta"))))
    cheat = doc.get("is_cheat_allowed")
    done = doc.get("is_completed")
    return SpeedRunIgtRecord(
        final_igt_ms=_int_or_none(doc.get("final_igt")),
        final_rta_ms=_int_or_none(doc.get("final_rta")),
        retimed_igt_ms=_int_or_none(doc.get("retimed_igt")),
        is_completed=None if done is None else bool(done),
        run_type=doc.get("run_type"),
        category=doc.get("category"),
        mc_version=doc.get("mc_version"),
        open_lan=doc.get("open_lan"),
        is_cheat_allowed=None if cheat is None else bool(cheat),
        timelines=tuple(entries),
        source_path=source_path,
        raw=dict(doc),
    )


class SpeedRunIgtRecordReader(PrivilegedAdapter):
    """Reads SpeedRunIGT records from its global records directory (evaluator only)."""

    REQUIRED_CHANNELS = (Channel.SPEEDRUN_IGT_RECORD,)

    def __init__(self, records_dir: Path | str, *tokens: CapabilityToken) -> None:
        super().__init__(*tokens)
        self.records_dir = Path(records_dir)

    @classmethod
    def from_settings(cls, settings: Settings, *tokens: CapabilityToken) -> "SpeedRunIgtRecordReader":
        d = settings.eval.speedrunigt_records_dir
        if d is None:
            raise NotConfigured(
                "eval.speedrunigt",
                "install SpeedRunIGT and set eval.speedrunigt_records_dir to its records directory",
                env_var="RSG__EVAL__SPEEDRUNIGT_RECORDS_DIR",
                config_key="eval.speedrunigt_records_dir",
                doc="docs/ENABLING.md#evaluator-mods",
            )
        return cls(d, *tokens)

    def latest(self, *, modified_after: float | None = None) -> SpeedRunIgtRecord | None:
        """The newest ``*.json`` record (optionally only those written after ``modified_after``)."""
        if not self.records_dir.is_dir():
            return None
        candidates = []
        for p in self.records_dir.glob("*.json"):
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if modified_after is None or mtime >= modified_after:
                candidates.append((mtime, p))
        for _, p in sorted(candidates, reverse=True):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(doc, Mapping):
                return parse_speedrunigt_record(doc, source_path=str(p))
        return None

    def read(self, path: Path | str) -> SpeedRunIgtRecord:
        p = Path(path)
        return parse_speedrunigt_record(json.loads(p.read_text(encoding="utf-8")), source_path=str(p))


# --- write-only result sink -------------------------------------------------------------------------------------------

SINK_FILE = "sink.jsonl"
POSTRUN_FILE = "postrun.jsonl"
"""Where post-run verdicts go when the during-run sink failed verification (never appended to)."""
GENESIS_HASH = "0" * 64


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sink_line_hash(record: Mapping[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return canonical_hash(body)


class SinkReceipt(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int
    kind: str
    hash: str


class WriteOnlyResultSink(PrivilegedAdapter):
    """Append-only, hash-chained JSONL sink. There is deliberately no read method.

    Every line holds ``seq``, ``kind``, ``run_id``, ``written_utc``, ``payload``, ``prev``
    (the previous line's hash) and ``hash`` (SHA-256 over the canonical JSON of the other
    fields). Appending to an existing sink continues its chain, which the constructor
    recovers from the last line only.
    """

    REQUIRED_CHANNELS = (Channel.RESULT_SINK_WRITE,)

    def __init__(self, root: Path | str, run_id: str, *tokens: CapabilityToken, file_name: str = SINK_FILE) -> None:
        super().__init__(*tokens)
        if not run_id or "/" in run_id or run_id in (".", ".."):
            raise ValueError(f"invalid run id for a sink directory: {run_id!r}")
        if not file_name or "/" in file_name or file_name in (".", ".."):
            raise ValueError(f"invalid sink file name: {file_name!r}")
        self.run_id = run_id
        self.dir = Path(root) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / file_name
        self._seq, self._prev = self._tail()

    @classmethod
    def from_settings(cls, settings: Settings, run_id: str, *tokens: CapabilityToken) -> "WriteOnlyResultSink":
        return cls(settings.paths.eval_sink_dir, run_id, *tokens)

    def _tail(self) -> tuple[int, str]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return 0, GENESIS_HASH
        with self.path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            back = min(size, 1 << 20)
            fh.seek(size - back)
            tail = fh.read().decode("utf-8", errors="replace").strip().splitlines()
        last = json.loads(tail[-1])
        return int(last["seq"]), str(last["hash"])

    def append(self, kind: str, payload: Mapping[str, Any] | BaseModel) -> SinkReceipt:
        body = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else json.loads(json.dumps(dict(payload), default=str))
        record: dict[str, Any] = {
            "seq": self._seq + 1,
            "kind": kind,
            "run_id": self.run_id,
            "written_utc": _utc_now(),
            "payload": body,
            "prev": self._prev,
        }
        record["hash"] = sink_line_hash(record)
        line = json.dumps(record, sort_keys=True, separators=(",", ":"), default=str) + "\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        try:
            os.write(fd, line.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        self._seq, self._prev = record["seq"], record["hash"]
        return SinkReceipt(seq=record["seq"], kind=kind, hash=record["hash"])


class SinkRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int
    kind: str
    run_id: str
    written_utc: str
    payload: dict[str, Any]
    prev: str
    hash: str


def verify_sink_chain(lines: Iterable[str], run_id: str | None = None) -> tuple[list[SinkRecord], list[str]]:
    """Parse and verify a sink file's lines. Returns the records and every problem found."""
    records: list[SinkRecord] = []
    problems: list[str] = []
    prev = GENESIS_HASH
    expected_seq = 1
    for i, raw in enumerate(lines, start=1):
        s = raw.strip()
        if not s:
            continue
        try:
            rec = json.loads(s)
            sr = SinkRecord.model_validate(rec)
        except Exception as exc:
            problems.append(f"line {i}: unreadable ({exc})")
            break
        if sink_line_hash(rec) != sr.hash:
            problems.append(f"line {i}: hash mismatch (content altered)")
        if sr.prev != prev:
            problems.append(f"line {i}: chain broken (prev does not match the previous hash)")
        if sr.seq != expected_seq:
            problems.append(f"line {i}: seq {sr.seq}, expected {expected_seq}")
        if run_id is not None and sr.run_id != run_id:
            problems.append(f"line {i}: run id {sr.run_id!r}, expected {run_id!r}")
        records.append(sr)
        prev = sr.hash
        expected_seq = sr.seq + 1
    return records, problems


class SinkReader(PrivilegedAdapter):
    """Post-run reader of an evaluator sink (``RUN_LOG_READ``: only after the run terminated)."""

    REQUIRED_CHANNELS = (Channel.RUN_LOG_READ,)

    def __init__(self, root: Path | str, run_id: str, *tokens: CapabilityToken, file_name: str = SINK_FILE) -> None:
        super().__init__(*tokens)
        self.run_id = run_id
        self.path = Path(root) / run_id / file_name

    def read(self, *, strict: bool = True) -> list[SinkRecord]:
        if not self.path.is_file():
            raise SinkTampered(f"no evaluator sink at {self.path}")
        records, problems = verify_sink_chain(self.path.read_text(encoding="utf-8").splitlines(), self.run_id)
        if problems and strict:
            raise SinkTampered("; ".join(problems))
        return records

    def verify(self) -> tuple[bool, list[str]]:
        if not self.path.is_file():
            return False, [f"no evaluator sink at {self.path}"]
        _, problems = verify_sink_chain(self.path.read_text(encoding="utf-8").splitlines(), self.run_id)
        return not problems, problems


# --- video -------------------------------------------------------------------------------------------------------------

OBS_PASSWORD_ENV = "RSG_OBS_PASSWORD"
"""Env var holding the obs-websocket password (Settings has no field for it yet; see docs/modules/eval.md)."""

OBS_TIMEOUT_S = 10.0
"""Default bound on one obs-websocket exchange; a hung OBS must never stall the evaluator."""


def obs_auth_string(password: str, salt: str, challenge: str) -> str:
    """obs-websocket v5 authentication: base64(sha256(base64(sha256(password + salt)) + challenge))."""
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


def obs_request(request_type: str, request_id: str, data: Mapping[str, Any] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"op": 6, "d": {"requestType": request_type, "requestId": request_id}}
    if data:
        msg["d"]["requestData"] = dict(data)
    return msg


class VideoRecordInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    started_wall: float | None = None
    stopped_wall: float | None = None
    output_path: str | None = None


@placeholder("eval.obs_video", "set eval.obs_websocket_url (obs-websocket v5) and export RSG_OBS_PASSWORD if OBS requires auth")
class ObsVideoHook(PrivilegedAdapter):
    """Starts / stops an OBS recording through obs-websocket v5 (evaluator only).

    Raises ``NotConfigured`` until ``eval.obs_websocket_url`` is set. The protocol code
    (Hello / Identify / Request) is written against the obs-websocket 5.x spec and has
    never run against a real OBS here.
    """

    REQUIRED_CHANNELS = (Channel.VIDEO_RECORD,)

    def __init__(self, url: str | None, *tokens: CapabilityToken, password_env: str = OBS_PASSWORD_ENV, timeout_s: float = OBS_TIMEOUT_S) -> None:
        super().__init__(*tokens)
        self.url = url
        self.password_env = password_env
        self.timeout_s = timeout_s
        self.info = VideoRecordInfo()

    @classmethod
    def from_settings(cls, settings: Settings, *tokens: CapabilityToken) -> "ObsVideoHook":
        return cls(settings.eval.obs_websocket_url, *tokens)

    def _require_url(self) -> str:
        if not self.url:
            raise NotConfigured(
                "eval.obs_video",
                "set eval.obs_websocket_url to the obs-websocket v5 address (e.g. ws://127.0.0.1:4455)",
                env_var="RSG__EVAL__OBS_WEBSOCKET_URL",
                config_key="eval.obs_websocket_url",
                doc="docs/ENABLING.md#evaluator-mods",
            )
        return self.url

    async def _request(self, request_type: str) -> dict[str, Any]:
        """One request, bounded by ``timeout_s`` (``asyncio.TimeoutError`` on a hung OBS)."""
        url = self._require_url()
        return await asyncio.wait_for(self._exchange(url, request_type), self.timeout_s)

    @untested("needs a running OBS with obs-websocket 5.x")
    async def _exchange(self, url: str, request_type: str) -> dict[str, Any]:
        import websockets  # lazy: only the evaluator process with OBS configured needs it

        async with websockets.connect(url, open_timeout=self.timeout_s) as ws:
            hello = json.loads(await ws.recv())
            identify: dict[str, Any] = {"op": 1, "d": {"rpcVersion": 1}}
            auth = (hello.get("d") or {}).get("authentication")
            if auth:
                password = os.environ.get(self.password_env)
                if not password:
                    raise NotConfigured("eval.obs_video", f"export {self.password_env} (OBS requires authentication)", env_var=self.password_env)
                identify["d"]["authentication"] = obs_auth_string(password, auth["salt"], auth["challenge"])
            await ws.send(json.dumps(identify))
            identified = json.loads(await ws.recv())
            if identified.get("op") != 2:
                raise NotConfigured("eval.obs_video", f"obs-websocket refused identification: {identified}")
            rid = str(uuid_mod.uuid4())
            await ws.send(json.dumps(obs_request(request_type, rid)))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("op") == 7 and (msg.get("d") or {}).get("requestId") == rid:
                    return msg["d"]

    async def start(self) -> VideoRecordInfo:
        resp = await self._request("StartRecord")
        status = resp.get("requestStatus") or {}
        if not status.get("result"):
            raise NotConfigured("eval.obs_video", f"OBS refused StartRecord: {status}")
        self.info = VideoRecordInfo(started_wall=time.time())
        return self.info

    async def stop(self) -> VideoRecordInfo:
        resp = await self._request("StopRecord")
        status = resp.get("requestStatus") or {}
        if not status.get("result"):
            raise NotConfigured("eval.obs_video", f"OBS refused StopRecord: {status}")
        out = (resp.get("responseData") or {}).get("outputPath")
        self.info = self.info.model_copy(update={"stopped_wall": time.time(), "output_path": out})
        return self.info


class VideoProbeResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    duration_s: float
    frames: int
    fps: float


class VideoProbe(PrivilegedAdapter):
    """Measures a recording's duration (post-run verification). Uses OpenCV, imported lazily."""

    REQUIRED_CHANNELS = (Channel.VIDEO_RECORD,)

    def probe(self, path: Path | str) -> VideoProbeResult | None:
        """Duration from frame count / fps; ``None`` when the file cannot be decoded."""
        p = Path(path)
        if not p.is_file():
            return None
        import cv2  # lazy: heavy native module, only needed post-run

        cap = cv2.VideoCapture(str(p))
        try:
            if not cap.isOpened():
                return None
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        finally:
            cap.release()
        if fps <= 0 or frames <= 0:
            return None
        return VideoProbeResult(path=str(p), duration_s=frames / fps, frames=frames, fps=fps)

    @staticmethod
    def find_recording(video_dir: Path | str, run_id: str) -> Path | None:
        """The recording named after the run (``<run_id>.<ext>``), if present."""
        d = Path(video_dir)
        if not d.is_dir():
            return None
        hits = sorted(p for p in d.iterdir() if p.is_file() and p.stem == run_id)
        return hits[0] if hits else None


# --- the session --------------------------------------------------------------------------------------------------------


class EvaluatorReport(BaseModel):
    """What the during-run evaluator writes to its sink at termination."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    mode: str
    ruleset_hash: str
    started_wall: float
    ended_wall: float
    termination_reason: str
    timeline: StateTimelineSummary | None
    igt_record: SpeedRunIgtRecord | None
    video: VideoRecordInfo | None
    unavailable: dict[str, str] = Field(default_factory=dict)
    guards: dict[str, Any] = Field(default_factory=dict)  # what install_process_guards installed in this process


VIDEO_COMPONENT = "eval.obs_video"


class EvaluatorSession:
    """The evaluator's work during one run (constructed in the EVALUATOR process)."""

    def __init__(
        self,
        ruleset: Ruleset,
        run_id: str,
        sink: WriteOnlyResultSink,
        *,
        state_reader: StateOutputReader | None = None,
        igt_reader: SpeedRunIgtRecordReader | None = None,
        video: ObsVideoHook | None = None,
        unavailable: Mapping[str, str] | None = None,
        wall: Callable[[], float] = time.time,
        guards: Mapping[str, Any] | None = None,
        video_timeout_s: float = OBS_TIMEOUT_S,
    ) -> None:
        if ruleset.role is not ProcessRole.EVALUATOR:
            raise RulesetViolation(f"the evaluator session needs the EVALUATOR role, not {ruleset.role.value!r}")
        self.ruleset = ruleset
        self.run_id = run_id
        self.sink = sink
        self.state_reader = state_reader
        self.igt_reader = igt_reader
        self.video = video
        self.unavailable: dict[str, str] = dict(unavailable or {})
        self.timeline = StateTimeline()
        self.guards: dict[str, Any] = json.loads(json.dumps(dict(guards or {}), default=str))
        self.video_timeout_s = video_timeout_s
        self._wall = wall
        self.started_wall: float | None = None
        self.finished = False

    @classmethod
    def from_settings(cls, settings: Settings, ruleset: Ruleset, run_id: str, *, wall: Callable[[], float] = time.time, guards: Mapping[str, Any] | None = None) -> "EvaluatorSession":
        """Build every reader the grant and the configuration allow; record what is missing."""
        unavailable: dict[str, str] = {}
        sink = WriteOnlyResultSink.from_settings(settings, run_id, ruleset.require(Channel.RESULT_SINK_WRITE))
        state_reader = igt_reader = video = None
        try:
            state_reader = StateOutputReader.from_settings(settings, ruleset.require(Channel.STATE_OUTPUT), wall=wall)
        except NotConfigured as exc:
            unavailable["eval.state_output"] = str(exc)
        try:
            igt_reader = SpeedRunIgtRecordReader.from_settings(settings, ruleset.require(Channel.SPEEDRUN_IGT_RECORD))
        except NotConfigured as exc:
            unavailable["eval.speedrunigt"] = str(exc)
        if settings.eval.obs_websocket_url:
            video = ObsVideoHook.from_settings(settings, ruleset.require(Channel.VIDEO_RECORD))
        else:
            unavailable["eval.obs_video"] = "eval.obs_websocket_url is not set"
        return cls(ruleset, run_id, sink, state_reader=state_reader, igt_reader=igt_reader, video=video, unavailable=unavailable, wall=wall, guards=guards)

    def open_agent_log(self, run_dir: Path | str) -> RunArtifactReader:
        """Agent run artefacts. Raises ``PrivilegedChannelForbidden`` while the run is live."""
        return RunArtifactReader(run_dir, self.ruleset.require(Channel.RUN_LOG_READ))

    def start(self) -> None:
        self.started_wall = self._wall()
        self.sink.append(
            "evaluator_started",
            {
                "run_id": self.run_id,
                "mode": self.ruleset.mode.value,
                "ruleset_hash": self.ruleset.ruleset_hash(),
                "channels": sorted(c.value for c in self.ruleset.allowed_channels),
                "unavailable": self.unavailable,
                "guards": self.guards,
                "wall": self.started_wall,
            },
        )

    def _video_failed(self, exc: BaseException) -> None:
        detail = str(exc) if isinstance(exc, NotConfigured) else f"{type(exc).__name__}: {exc}"
        self.unavailable[VIDEO_COMPONENT] = detail
        self.video = None

    async def start_video(self) -> None:
        """Start OBS. Any failure (not configured, refused, unreachable, hung) only marks video unavailable."""
        if self.video is None:
            return
        try:
            info = await asyncio.wait_for(self.video.start(), self.video_timeout_s)
        except Exception as exc:  # optional component: never lose the run's other evidence over it
            self._video_failed(exc)
            return
        self.sink.append("video_started", info)

    def poll(self) -> StateSample | None:
        """Sample State Output once; state changes are appended to the sink."""
        if self.state_reader is None:
            return None
        sample = self.state_reader.read()
        if self.timeline.observe(sample):
            self.sink.append("state", sample)
        return sample

    async def finalize(self, termination_reason: str) -> EvaluatorReport:
        if self.finished:
            raise RulesetViolation("evaluator session already finalized")
        ended = self._wall()
        video_info: VideoRecordInfo | None = None
        if self.video is not None:
            try:
                video_info = await asyncio.wait_for(self.video.stop(), self.video_timeout_s)
            except Exception as exc:  # the report must still be written
                self._video_failed(exc)
        record: SpeedRunIgtRecord | None = None
        if self.igt_reader is not None:
            try:
                record = self.igt_reader.latest(modified_after=self.started_wall)
            except Exception as exc:  # unreadable records directory: unavailable, report still written
                self.unavailable["eval.speedrunigt"] = f"{type(exc).__name__}: {exc}"
            else:
                if record is None:
                    self.unavailable["eval.speedrunigt"] = f"no record written under {self.igt_reader.records_dir} since the run started"
        report = EvaluatorReport(
            run_id=self.run_id,
            mode=self.ruleset.mode.value,
            ruleset_hash=self.ruleset.ruleset_hash(),
            started_wall=self.started_wall if self.started_wall is not None else ended,
            ended_wall=ended,
            termination_reason=termination_reason,
            timeline=self.timeline.summary(end_wall=ended) if self.state_reader is not None else None,
            igt_record=record,
            video=video_info,
            unavailable=dict(self.unavailable),
            guards=dict(self.guards),
        )
        self.sink.append("evaluator_report", report)
        self.finished = True
        return report


def evaluator_report_from_sink(records: Iterable[SinkRecord]) -> EvaluatorReport | None:
    """The last ``evaluator_report`` in a verified sink."""
    last = None
    for r in records:
        if r.kind == "evaluator_report":
            last = r
    return None if last is None else EvaluatorReport.model_validate(last.payload)
