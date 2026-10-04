"""Label sources: where per-frame screen-space teacher boxes come from, and how they align.

Interfaces (implemented here for files and for any oracle session; the socket client
itself is built by the practice-client module):

* :class:`OracleSession` is the minimal contract a Python client of the rsg-practice mod
  must satisfy (``call``, ``subscribe``, ``next_push``). Errors carry the protocol's
  ``code`` attribute (``dev_mode_off``, ``tick_disabled``, ``conflict`` ...).
* :class:`LabelSource` yields :class:`~rsg.training.practice_labels.PracticeLabelFrame`s.
  :class:`OracleLabelSource` subscribes to the mod's ``labels`` channel through a session;
  :class:`JsonlLabelSource` reads the mod's file sink (``<gamedir>/rsg-practice/labels/*.jsonl``).
  Both are ``PrivilegedAdapter``s requiring ``Channel.TEACHER_LABELS``, so a ruleset AGENT
  can never construct them (and the import guard refuses ``rsg.training`` there anyway).

Alignment of label frames to captured frames:

* :class:`ClockSync`: NTP-style offset between the mod's ``mono_ns`` and the capture clock
  from ``clock.sync`` round trips (the minimum-RTT sample wins);
* :class:`FrameAligner`: exact matching by decoded frame tag when present, otherwise
  one-to-one nearest-time matching within half a render interval (ambiguous captures
  are left unmatched).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterable, Mapping, NoReturn, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import NotConfigured, Unavailable
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter
from rsg.perception.detector.labels import DetectorLabel

from .practice_labels import PracticeLabelFilter, PracticeLabelFrame, labels_from_practice_frame

COMPONENT = "training.practice_labels"
ENABLE_HINT = (
    "run a separate practice instance with the rsg-practice mod, dev_mode and labels.enabled on "
    "(docs/PRACTICE_MOD.md), and connect a practice oracle client"
)

GATE_CODES_NOT_CONFIGURED: frozenset[str] = frozenset(
    {"dev_mode_off", "tick_disabled", "not_integrated", "cheats_disabled", "unauthorized", "protocol_mismatch", "not_implemented", "not_available"}
)
"""Mod error codes that mean "this feature is not enabled here" (fail closed as NotConfigured)."""


def oracle_error_code(exc: BaseException) -> str | None:
    """The protocol error code an oracle client attached to ``exc`` (attribute ``code``), if any."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) else None


def raise_for_oracle_error(exc: BaseException, component: str, what: str) -> NoReturn:
    """Translate an oracle error into the project's fail-closed errors."""
    code = oracle_error_code(exc)
    if code in GATE_CODES_NOT_CONFIGURED:
        raise NotConfigured(component, f"{what}: the practice mod answered {code!r}", doc="docs/PRACTICE_MOD.md") from exc
    if code == "ruleset_run":
        raise NotConfigured(component, f"{what}: the ruleset sentinel is present; practice features are off", doc="docs/PRACTICE_MOD.md") from exc
    raise Unavailable(f"{component}: {what} failed ({code or type(exc).__name__}: {exc})") from exc


@runtime_checkable
class OracleSession(Protocol):
    """What a connected, authenticated rsg-practice client offers (PROTOCOL.md sections 2-3)."""

    async def call(self, op: str, args: Mapping[str, Any] | None = None) -> Any:
        """Send one request; return ``result`` or raise an exception carrying ``.code``."""
        ...

    async def subscribe(self, channels: Sequence[str]) -> None: ...

    async def next_push(self, channel: str, timeout_s: float | None = None) -> dict[str, Any] | None:
        """Next push ``msg`` on ``channel`` (or the full push frame); None once the session closed.

        Raises ``asyncio.TimeoutError`` when ``timeout_s`` elapses first.
        """
        ...


@runtime_checkable
class LabelSource(Protocol):
    """A stream of practice label frames (screen-space teacher boxes per rendered frame)."""

    source_id: str

    async def next_frame(self, timeout_s: float | None = None) -> PracticeLabelFrame | None:
        """The next label frame; None at end of stream. ``asyncio.TimeoutError`` on timeout."""
        ...

    async def close(self) -> None: ...


async def iter_label_frames(source: LabelSource, timeout_s: float | None = None) -> AsyncIterator[PracticeLabelFrame]:
    """Async iteration over a label source until it ends."""
    while True:
        fr = await source.next_frame(timeout_s)
        if fr is None:
            return
        yield fr


class OracleLabelSource(PrivilegedAdapter):
    """Live label stream over an :class:`OracleSession` (``labels`` channel)."""

    REQUIRED_CHANNELS = (Channel.TEACHER_LABELS,)

    def __init__(self, session: OracleSession, *tokens: CapabilityToken, configure: Mapping[str, Any] | None = None, source_id: str = "practice.labels") -> None:
        super().__init__(*tokens)
        self._session = session
        self._configure = dict(configure or {})
        self.source_id = source_id
        self._started = False
        self.dropped_total = 0
        self.frames_read = 0

    async def start(self) -> None:
        """Apply the session's label settings (optional) and subscribe to ``labels``."""
        try:
            if self._configure:
                await self._session.call("labels.configure", self._configure)
            await self._session.subscribe(["labels"])
        except Exception as exc:  # noqa: BLE001 - translated to fail-closed errors
            raise_for_oracle_error(exc, COMPONENT, "subscribing to the label stream")
        self._started = True

    async def next_frame(self, timeout_s: float | None = None) -> PracticeLabelFrame | None:
        if not self._started:
            await self.start()
        push = await self._session.next_push("labels", timeout_s)
        if push is None:
            return None
        frame = PracticeLabelFrame.from_push(push)
        self.dropped_total += frame.dropped
        self.frames_read += 1
        return frame

    async def close(self) -> None:
        if self._started:
            try:
                await self._session.call("unsubscribe", {"channels": ["labels"]})
            except Exception:  # noqa: BLE001 - closing must not raise
                pass
        self._started = False


GAP_SCHEMA = "labels-gap@1"
"""File-sink marker line ``{"schema":"labels-gap@1","dropped":n}`` (PROTOCOL.md 8.1)."""


class JsonlLabelSource(PrivilegedAdapter):
    """Reads the mod's label file sink (one ``labels@1`` message per line).

    ``labels-gap@1`` lines (the sink's bounded queue dropped ``n`` messages) are counted in
    ``dropped_total`` / ``gaps`` and skipped. A trailing line without a newline (the game
    may still be writing it) is ignored; any other malformed line raises ``ValueError``
    naming the line number.
    """

    REQUIRED_CHANNELS = (Channel.TEACHER_LABELS,)

    def __init__(self, path: Path | str, *tokens: CapabilityToken, source_id: str | None = None) -> None:
        super().__init__(*tokens)
        self.path = Path(path)
        if not self.path.exists():
            raise NotConfigured(COMPONENT, f"label file {self.path} does not exist; {ENABLE_HINT}", doc="docs/PRACTICE_MOD.md")
        self.source_id = source_id or f"practice.labels.file:{self.path.name}"
        self._frames: list[PracticeLabelFrame] | None = None
        self._pos = 0
        self.dropped_total = 0
        self.gaps = 0

    def _load(self) -> list[PracticeLabelFrame]:
        text = self.path.read_text(encoding="utf-8")
        lines = text.split("\n")
        complete = lines if text.endswith("\n") else lines[:-1]
        out: list[PracticeLabelFrame] = []
        for i, line in enumerate(complete, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                if isinstance(raw, dict) and raw.get("schema") == GAP_SCHEMA:
                    n = raw.get("dropped")
                    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                        raise ValueError(f"gap line with bad 'dropped' {n!r}")
                    self.dropped_total += n
                    self.gaps += 1
                    continue
                fr = PracticeLabelFrame.from_push(raw)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{self.path}:{i}: bad label line: {exc}") from exc
            self.dropped_total += fr.dropped
            out.append(fr)
        return out

    async def next_frame(self, timeout_s: float | None = None) -> PracticeLabelFrame | None:
        if self._frames is None:
            self.dropped_total = 0
            self.gaps = 0
            self._frames = self._load()
        if self._pos >= len(self._frames):
            return None
        fr = self._frames[self._pos]
        self._pos += 1
        return fr

    async def close(self) -> None:
        self._frames = None
        self._pos = 0


# --- clock alignment ---------------------------------------------------------------------------------


class ClockSample(BaseModel):
    model_config = ConfigDict(frozen=True)

    t0_ns: int  # local clock when the request was sent
    remote_ns: int  # mod mono_ns in the reply
    t1_ns: int  # local clock when the reply arrived

    @property
    def rtt_ns(self) -> int:
        return self.t1_ns - self.t0_ns

    @property
    def offset_ns(self) -> float:
        """remote - local, assuming a symmetric path."""
        return self.remote_ns - (self.t0_ns + self.t1_ns) / 2.0


class ClockSync(BaseModel):
    """Offset between the mod's ``mono_ns`` and the local capture clock (``time.monotonic_ns``)."""

    model_config = ConfigDict(frozen=True)

    samples: tuple[ClockSample, ...] = Field(min_length=1)

    @property
    def best(self) -> ClockSample:
        return min(self.samples, key=lambda s: s.rtt_ns)

    @property
    def offset_ns(self) -> float:
        return self.best.offset_ns

    @property
    def uncertainty_ns(self) -> float:
        """Half the best round trip: the offset error bound under any path asymmetry."""
        return self.best.rtt_ns / 2.0

    def remote_to_local_s(self, remote_ns: int) -> float:
        """Mod ``mono_ns`` -> local monotonic seconds (the ``Frame.wall`` clock)."""
        return (remote_ns - self.offset_ns) / 1e9


async def sync_clock(session: OracleSession, rounds: int = 8, now_ns: Callable[[], int] = time.monotonic_ns) -> ClockSync:
    """Run ``clock.sync`` ``rounds`` times and keep every sample."""
    if rounds < 1:
        raise ValueError("rounds must be >= 1")
    samples: list[ClockSample] = []
    for _ in range(rounds):
        t0 = now_ns()
        try:
            res = await session.call("clock.sync", {"t0_ns": t0})
        except Exception as exc:  # noqa: BLE001
            raise_for_oracle_error(exc, COMPONENT, "clock.sync")
        t1 = now_ns()
        remote = res.get("mono_ns") if isinstance(res, Mapping) else None
        if remote is None:
            raise Unavailable(f"{COMPONENT}: clock.sync reply carries no mono_ns")
        samples.append(ClockSample(t0_ns=t0, remote_ns=int(remote), t1_ns=t1))
    return ClockSync(samples=tuple(samples))


class CaptureRecord(BaseModel):
    """One captured frame as the aligner sees it."""

    model_config = ConfigDict(frozen=True)

    frame_id: int
    wall_s: float  # Frame.wall (time.monotonic seconds at capture)
    tag: int | None = None  # decoded frame tag (mod render counter), when the tag was on


class AlignedLabelFrame(BaseModel):
    model_config = ConfigDict(frozen=True)

    capture_frame_id: int
    label_frame: PracticeLabelFrame
    dt_s: float | None  # capture time - label time (None for tag matches)
    by_tag: bool

    @property
    def vfov_deg(self) -> float | None:
        """The rendered vertical FOV of the matched frame (record it per step: FOV changes)."""
        cam = self.label_frame.camera
        return cam.fov if cam is not None else None


def render_interval_s(labels: Sequence[PracticeLabelFrame]) -> float | None:
    """Median seconds per RENDERED frame, from ``mono_ns`` and the mod's frame counter.

    Dividing by the frame-counter gap makes the estimate independent of
    ``labels.every_n_frames`` and of missing label frames. None with fewer than two usable
    frames.
    """
    pts = sorted((lf.frame, lf.mono_ns) for lf in labels if lf.mono_ns is not None)
    per: list[float] = []
    for (f0, t0), (f1, t1) in zip(pts, pts[1:]):
        if f1 > f0 and t1 > t0:
            per.append((t1 - t0) / 1e9 / (f1 - f0))
    if not per:
        return None
    per.sort()
    return per[len(per) // 2]


class FrameAligner(BaseModel):
    """Pairs label frames with captured frames, one to one.

    Tag matches are exact. Time matches use a tolerance of half the RENDER interval
    (label frames come from rendered frames at the display rate, 60+ fps, not from 20 Hz
    ticks): ``tolerance_s`` when given, else half of ``render_interval_s`` when given, else
    half the interval estimated from the label frames themselves
    (:func:`render_interval_s`). A capture with two label frames inside the tolerance is
    ambiguous and left unmatched, and so is any capture when no interval is known.
    """

    model_config = ConfigDict(frozen=True)

    tolerance_s: float | None = Field(default=None, gt=0.0)
    render_interval_s: float | None = Field(default=None, gt=0.0)
    capture_latency_s: float = 0.0  # expected capture delay after the buffer swap

    def effective_tolerance_s(self, labels: Sequence[PracticeLabelFrame]) -> float | None:
        if self.tolerance_s is not None:
            return self.tolerance_s
        interval = self.render_interval_s if self.render_interval_s is not None else render_interval_s(labels)
        return None if interval is None else interval / 2.0

    def align(
        self,
        captures: Sequence[CaptureRecord],
        labels: Sequence[PracticeLabelFrame],
        clock: ClockSync | None = None,
    ) -> list[AlignedLabelFrame]:
        out: list[AlignedLabelFrame] = []
        used_caps: set[int] = set()
        used_labels: set[int] = set()
        by_tag = {c.tag: c for c in captures if c.tag is not None}
        for li, lf in enumerate(labels):
            cap = by_tag.get(lf.frame & 0xFFFFFFFF)
            if cap is not None and cap.frame_id not in used_caps:
                out.append(AlignedLabelFrame(capture_frame_id=cap.frame_id, label_frame=lf, dt_s=None, by_tag=True))
                used_caps.add(cap.frame_id)
                used_labels.add(li)
        tol = self.effective_tolerance_s(labels)
        if clock is not None and tol is not None:
            t_labels = {
                li: clock.remote_to_local_s(lf.mono_ns) + self.capture_latency_s
                for li, lf in enumerate(labels)
                if lf.mono_ns is not None
            }
            cands: list[tuple[float, int, int, float]] = []
            for ci, cap in enumerate(captures):
                if cap.frame_id in used_caps or cap.tag is not None:
                    continue  # a tagged capture matches by its tag or not at all
                near = [(cap.wall_s - t, li) for li, t in t_labels.items() if abs(cap.wall_s - t) <= tol]
                if len(near) != 1:
                    continue  # no candidate, or ambiguous between two rendered frames
                dt, li = near[0]
                if li not in used_labels:
                    cands.append((abs(dt), li, ci, dt))
            for _, li, ci, dt in sorted(cands):
                cap = captures[ci]
                if li in used_labels or cap.frame_id in used_caps:
                    continue
                out.append(AlignedLabelFrame(capture_frame_id=cap.frame_id, label_frame=labels[li], dt_s=dt, by_tag=False))
                used_caps.add(cap.frame_id)
                used_labels.add(li)
        out.sort(key=lambda a: a.capture_frame_id)
        return out


def labels_for_captures(
    aligned: Iterable[AlignedLabelFrame],
    capture_size: tuple[int, int],
    flt: PracticeLabelFilter | None = None,
) -> dict[int, list[DetectorLabel]]:
    """Convert aligned label frames into ``DetectorLabel`` lists keyed by captured frame id.

    Only frames whose labels are complete ground truth appear (``PracticeConversion.labelled``):
    skipped frames (screen open, paused ...) and frames where a box was dropped for unknown
    visibility are left out, so a missing key means "not labelled", never "no objects".
    Pass the result's keys as ``labelled=True`` to ``EpisodeWriter.add_step``.
    """
    out: dict[int, list[DetectorLabel]] = {}
    for a in aligned:
        conv = labels_from_practice_frame(a.label_frame, frame_id=a.capture_frame_id, capture_size=capture_size, flt=flt)
        if conv.labelled:
            out[a.capture_frame_id] = list(conv.labels)
    return out


async def collect(source: LabelSource, limit: int | None = None, timeout_s: float | None = None) -> list[PracticeLabelFrame]:
    """Read up to ``limit`` frames (all, if None) from a label source."""
    out: list[PracticeLabelFrame] = []
    while limit is None or len(out) < limit:
        try:
            fr = await source.next_frame(timeout_s)
        except asyncio.TimeoutError:
            break
        if fr is None:
            break
        out.append(fr)
    return out
