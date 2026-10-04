"""Teacher episode recorder, writing the M21 episode format (``rsg-training/episode@1``).

Privileged-teacher distillation (design report, "Data: distil privileged teachers") needs, per
tick, what the teacher did in the student's action space and what it knew. Episodes are written in
the layout and field names of ``rsg.training.episodes`` (M21) as plain JSON, so
``rsg.training.episodes.EpisodeReader`` loads them directly; this module does not import
``rsg.training``. One episode is a directory::

    <root>/<episode_id>/
        manifest.json     EpisodeManifest, written LAST with ``complete`` (no manifest = aborted)
        steps.jsonl       EpisodeStep per snapshot: tick, frame ref, the executed / target
                          PolicyAction (held keys incl. mouse buttons, camera delta to the next
                          step, hotbar / drop / swap / inventory presses, GUI cursor), cursor path
        teacher.jsonl     {"index": i, "state": TeacherState}: PRIVILEGED (full-session labels, with
                          the ids the line-of-sight filter let through) or STATE_LOS (LOS session)
        labels.jsonl      detector labels only (DetectorLabel); empty here: they are projected later
                          from teacher.jsonl by M21's label projection, never mixed with state
        frames/NNNNNNNN.png   mirror-client frames attached to steps (same size as the camera)
        actions.jsonl     body_state extension (ignored by M21): every actuator call with its
                          result and rendered cursor path
        recording.json    body_state extension: bridge hello, GUI geometry, mirror kind, counts

Step semantics follow M21: step ``i`` holds the snapshot (and frame) at ``tick`` and the action
executed until step ``i + 1``; its camera delta is the change of the F3 facing to the next step.
Teacher episodes record ``executed == target`` with ``executed_by = target_by = "teacher"``.

Frames from a ``/spectate`` mirror client show the bot's view but not its HUD, GUI screens or
cursor; the manifest notes say so (``mirror="spectate"``), so GUI steps are not trained on them.

Recording needs a ``TEACHER_LABELS`` capability token, and is refused in ruleset runs.
"""

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ClassVar, Literal, TextIO

from pydantic import BaseModel, ConfigDict

from rsg.core.body import FrameSource, KeyState
from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.observation import Frame
from rsg.core.provenance import Provenance
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter, active_ruleset
from rsg.core.units import Dimension, facing_from_mineflayer, yaw_delta
from rsg.core.version import GAME_VERSION

from .actuator import ActionRecord, StateActuator
from .client import StateBridgeClient
from .cursor import CursorPoint, GuiGeometry
from .protocol import WireEntity, WireSnapshot

EPISODE_SCHEMA = "rsg-training/episode@1"
EPISODE_FORMAT = EPISODE_SCHEMA  # kept for callers of the earlier name
MANIFEST_FILE = "manifest.json"
STEPS_FILE = "steps.jsonl"
TEACHER_FILE = "teacher.jsonl"
LABELS_FILE = "labels.jsonl"
ACTIONS_FILE = "actions.jsonl"
RECORDING_FILE = "recording.json"
FRAMES_DIR = "frames"
TEACHER_NAME = "rsg.bodies.state"
TEACHER_VERSION = "2"

MirrorKind = Literal["spectate", "protocol"]

_GUI_SCREENS = frozenset({"inventory", "crafting_table", "furnace", "chest_small", "chest_large", "unknown"})
_PRESS_ACTIONS = {"drop": "drop", "swap_offhand": "swap_offhand", "open_inventory": "inventory", "close_screen": "inventory"}


def _jsonl(fh: TextIO, obj: dict[str, Any]) -> None:
    fh.write(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")


def _keys_or(*states: KeyState | None) -> KeyState:
    out = {k: False for k in KeyState.model_fields}
    for st in states:
        if st is None:
            continue
        for k, v in st.model_dump().items():
            out[k] = out[k] or bool(v)
    return KeyState(**out)


def _entity_box(e: WireEntity) -> list[float]:
    x, y, z = e.pos
    hw = e.width / 2.0
    return [x - hw, y, z - hw, x + hw, y + e.height, z + hw]


def _teacher_entity(raw: dict[str, Any] | WireEntity) -> dict[str, Any] | None:
    e = raw if isinstance(raw, WireEntity) else WireEntity.model_validate({"visible_fraction": 1.0, **raw})
    name = e.name.lower()
    if not name or name in ("unknown",):
        return None
    attrs: dict[str, Any] = {"kind": e.kind, "visible_fraction": e.visible_fraction}
    if e.tags:
        attrs["tags"] = list(e.tags)
    if e.item is not None:
        attrs["item"] = e.item.item
        attrs["item_count"] = e.item.count
    return {"ref": str(e.id), "type_id": f"minecraft:{name}", "pos": list(e.pos), "aabb": _entity_box(e), "attrs": attrs}


def teacher_state(snap: WireSnapshot) -> dict[str, Any] | None:
    """The M21 ``TeacherState`` (as JSON) of one snapshot, or None before the bot spawned.

    A full session's ``privileged`` labels give a PRIVILEGED state (every entity, unfiltered); a
    line-of-sight session gives a STATE_LOS state of the entities the filter let through.
    """
    p = snap.player
    if p is None:
        return None
    f = facing_from_mineflayer(p.yaw, p.pitch)
    priv = snap.privileged
    los_ids = sorted(e.id for e in snap.entities)
    if priv is not None:
        raw_entities: list[Any] = list(priv.get("entities") or [])
        provenance, los_filtered = Provenance.PRIVILEGED, False
    else:
        raw_entities = list(snap.entities)
        provenance, los_filtered = Provenance.STATE_LOS, True
    entities: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_entities:
        te = _teacher_entity(raw)
        if te is not None and te["ref"] not in seen:
            seen.add(te["ref"])
            entities.append(te)
    dims = {d.value for d in Dimension}
    extras: dict[str, Any] = {"rsg.state.los_entity_ids": los_ids, "rsg.state.mode": snap.mode}
    if priv is not None:
        for key in ("saturation", "inventory", "effects", "world_age", "time_of_day"):
            if key in priv:
                extras[f"rsg.state.{key}"] = priv[key]
    x, y, z = p.pos
    return {
        "provenance": provenance.value,
        "tick": snap.server_tick if snap.server_tick is not None else snap.tick,
        "dimension": snap.dimension if snap.dimension in dims else None,
        "feet": [x, y, z],
        "eye": [x, y + p.eye_height, z],
        "facing": [f.yaw, f.pitch],
        "sneaking": p.sneaking,
        "health": p.health,
        "food": p.food,
        "entities": entities,
        "blocks": [],
        "los_filtered": los_filtered,
        "extras": extras,
    }


class TeacherEpisode(BaseModel):
    """A recorded episode read back from disk (plain JSON; M21's ``EpisodeReader`` reads the same files)."""

    model_config = ConfigDict(frozen=True)

    root: Path
    manifest: dict[str, Any]
    steps: list[dict[str, Any]]
    teacher: list[dict[str, Any]]
    labels: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    recording: dict[str, Any] | None


class _Step:
    """The step being recorded (written when the next snapshot gives its camera delta)."""

    __slots__ = ("index", "tick", "facing", "frame", "keys", "presses", "hotbar", "cursor_px", "cursor_path", "teacher")

    def __init__(self, index: int, tick: int | None, facing: tuple[float, float] | None) -> None:
        self.index = index
        self.tick = tick
        self.facing = facing
        self.frame: dict[str, Any] | None = None
        self.keys = KeyState()
        self.presses: set[str] = set()
        self.hotbar: int | None = None
        self.cursor_px: tuple[float, float] | None = None
        self.cursor_path: list[dict[str, float]] = []
        self.teacher: dict[str, Any] | None = None


class TeacherRecorder(PrivilegedAdapter):
    """Writes one M21 teacher episode. Attach it to the bridge client and the state actuator."""

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = (Channel.TEACHER_LABELS,)

    def __init__(
        self,
        *tokens: CapabilityToken,
        root: Path | str,
        episode_id: str | None = None,
        geometry: GuiGeometry | None = None,
        label_every: int = 1,
        frame_every: int = 1,
        wall: Any = time.monotonic,
        mirror: MirrorKind | None = "spectate",
        body_kind: str = "state",
        scenario_id: str | None = None,
        notes: str = "",
    ) -> None:
        super().__init__(*tokens)
        token = next(t for t in self._capability_tokens if t.channel is Channel.TEACHER_LABELS)
        if token.mode.is_ruleset:
            raise PrivilegedChannelForbidden("teacher episodes cannot be recorded in a ruleset run")
        self._token = token
        self.episode_id = (episode_id or uuid.uuid4().hex[:12]).lower()
        self.dir = Path(root) / self.episode_id
        self.geometry = geometry
        self.label_every = max(1, label_every)
        self.frame_every = max(1, frame_every)
        self.mirror = mirror
        self.body_kind = body_kind
        self.scenario_id = scenario_id
        self.notes = notes
        self._wall = wall
        self._files: dict[str, TextIO] = {}
        self._camera: dict[str, Any] | None = None
        self._bridge: dict[str, Any] | None = None
        self._created_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._segments: list[dict[str, Any]] = []
        self._open_segments: dict[str, int] = {}
        self._pending: _Step | None = None
        self._n = 0
        self._last_tick: int | None = None
        # held inputs: persistent set_keys state, a running move, timed button holds
        self._base_keys = KeyState()
        self._move_keys: KeyState | None = None
        self._button_holds: set[str] = set()
        self._carry: _Step = _Step(-1, None, None)  # presses that arrive before the first step
        self._cursor: tuple[float, float] | None = None
        self._path: tuple[int, tuple[CursorPoint, ...]] | None = None
        self._screen: str | None = None
        self._latest_frame: Frame | None = None
        self._frames_seen = 0
        self._frame_ids: set[int] = set()
        self.counts = {"steps": 0, "teacher": 0, "actions": 0, "frames": 0, "frames_wrong_size": 0}
        self._client: StateBridgeClient | None = None
        self._actuator: StateActuator | None = None
        self.closed = False

    # -- lifecycle -----------------------------------------------------------------------------------
    def open(self, *, bridge: dict[str, Any] | None = None, camera: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> Path:
        """Create the episode directory (``camera`` is the session's {fov_deg, width, height})."""
        if self.dir.exists() and any(self.dir.iterdir()):
            raise FileExistsError(f"episode directory {self.dir} already exists")
        (self.dir / FRAMES_DIR).mkdir(parents=True, exist_ok=True)
        self._camera = camera
        self._bridge = bridge
        self._extra = dict(extra or {})
        for name, fname in (("steps", STEPS_FILE), ("teacher", TEACHER_FILE), ("labels", LABELS_FILE), ("actions", ACTIONS_FILE)):
            self._files[name] = (self.dir / fname).open("w", encoding="utf-8")
        return self.dir

    def attach(self, client: StateBridgeClient, actuator: StateActuator | None = None) -> None:
        if not self._files:
            hello = client.hello_result.model_dump() if client.hello_result else None
            self.open(bridge=hello, camera=client.config.get("camera"))
        self._client = client
        if client.latest is not None:
            self.on_snapshot(client.latest)  # step 0 is the state at attach time
        client.add_listener(self.on_snapshot)
        if actuator is not None:
            self._actuator = actuator
            actuator.observers.append(self.on_action)

    def begin_segment(self, tag: str) -> None:
        """Open an M21 segment (e.g. "bastion", "eye_measurement") at the next step."""
        if tag in self._open_segments:
            raise ValueError(f"segment {tag} already open")
        self._open_segments[tag] = self._n

    def end_segment(self, tag: str) -> None:
        start = self._open_segments.pop(tag)
        end = self._n + (1 if self._pending is not None else 0)
        if end > start:
            self._segments.append({"tag": tag, "start_step": start, "end_step": end})

    def close(self, *, complete: bool = True, **summary: Any) -> Path:
        """Finish the last step, close the files and write the manifest (last)."""
        if self.closed:
            return self.dir
        if self._client is not None:
            self._client.remove_listener(self.on_snapshot)
        if self._actuator is not None and self.on_action in self._actuator.observers:
            self._actuator.observers.remove(self.on_action)
        if self._pending is not None:
            self._finish(self._pending, None)
            self._pending = None
        for tag in list(self._open_segments):
            self.end_segment(tag)
        for f in self._files.values():
            f.close()
        recording = {
            "bridge": self._bridge,
            "gui": (
                {"width": self.geometry.width, "height": self.geometry.height, "gui_scale": self.geometry.gui_scale}
                if self.geometry
                else None
            ),
            "mirror": self.mirror,
            "counts": dict(self.counts),
            "ended_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **getattr(self, "_extra", {}),
            **summary,
        }
        (self.dir / RECORDING_FILE).write_text(json.dumps(recording, indent=2, sort_keys=True, default=str), encoding="utf-8")
        manifest = self.manifest(complete=complete)
        (self.dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.closed = True
        return self.dir

    def manifest(self, *, complete: bool) -> dict[str, Any]:
        """The M21 ``EpisodeManifest`` as JSON."""
        rs = active_ruleset()
        cam = self._camera or {}
        notes = [self.notes] if self.notes else []
        if self.mirror == "spectate":
            notes.append("frames from a /spectate mirror client: no HUD, GUI screens or cursor (do not train GUI steps on them)")
        notes.append(f"body_state extensions: {ACTIONS_FILE}, {RECORDING_FILE}")
        return {
            "schema": EPISODE_SCHEMA,
            "episode_id": self.episode_id,
            "source": "teacher_los",  # the teacher acts on line-of-sight state; labels may be privileged
            "run_mode": (rs.mode if rs is not None else self._token.mode).value,
            "ruleset_hash": rs.ruleset_hash() if rs is not None else self._token.ruleset_hash,
            "game_version": GAME_VERSION,
            "body_kind": self.body_kind,
            "camera": {
                "width": int(cam.get("width", self.geometry.width if self.geometry else 1)),
                "height": int(cam.get("height", self.geometry.height if self.geometry else 1)),
                "vfov_deg": float(cam.get("fov_deg", 70.0)),
                "gui_scale": self.geometry.gui_scale if self.geometry else None,
            },
            "scenario_id": self.scenario_id,
            "teacher": {"name": TEACHER_NAME, "los_restricted": True, "version": TEACHER_VERSION},
            "segments": list(self._segments),
            "dagger_iteration": None,
            "parent_episode": None,
            "created_utc": self._created_utc,
            "frame_format": "png",
            "n_steps": self._n,
            "complete": bool(complete),
            "notes": "; ".join(notes),
        }

    # -- held inputs -----------------------------------------------------------------------------------
    def _held(self) -> KeyState:
        holds = KeyState(**{k: True for k in self._button_holds})
        return _keys_or(self._base_keys, self._move_keys, holds)

    def _target(self) -> _Step:
        return self._pending if self._pending is not None else self._carry

    def _note_keys(self) -> None:
        tgt = self._target()
        tgt.keys = _keys_or(tgt.keys, self._held())

    # -- streams -----------------------------------------------------------------------------------------
    def _cursor_at(self, tick: int | None) -> tuple[float, float] | None:
        if self._path is not None and tick is not None:
            t0, pts = self._path
            for pt in pts:
                if t0 + pt.tick == tick:
                    return (pt.x, pt.y)
            if tick > t0 + pts[-1].tick:
                self._cursor, self._path = (pts[-1].x, pts[-1].y), None
        return self._cursor

    def _path_samples(self, tick: int | None, next_tick: int | None) -> list[dict[str, float]]:
        if self._path is None or tick is None:
            return []
        t0, pts = self._path
        end = next_tick if next_tick is not None and next_tick > tick else tick + 1
        return [{"dt_ms": float((t0 + p.tick - tick) * 50), "x": p.x, "y": p.y} for p in pts if tick <= t0 + p.tick < end]

    def on_snapshot(self, snap: WireSnapshot) -> None:
        facing = None
        if snap.player is not None:
            f = facing_from_mineflayer(snap.player.yaw, snap.player.pitch)
            facing = (f.yaw, f.pitch)
        tick = snap.tick
        if tick is not None and self._last_tick is not None and tick < self._last_tick:
            tick = self._last_tick  # M21 steps never go back in time
        if self._pending is not None:
            self._finish(self._pending, facing, next_tick=tick)
        step = _Step(self._n, tick, facing)  # _n counts the steps written so far
        self._pending = step
        # inputs that arrived before this step
        step.keys = _keys_or(self._carry.keys, self._held())
        step.presses |= self._carry.presses
        step.hotbar = self._carry.hotbar
        self._carry = _Step(-1, None, None)
        self._screen = snap.screen.type if snap.screen else None
        if self._screen in _GUI_SCREENS:
            step.cursor_px = self._cursor_at(tick)
        step.frame = self._attach_frame()
        if step.index % self.label_every == 0:
            step.teacher = teacher_state(snap)
        if tick is not None:
            self._last_tick = tick

    def _attach_frame(self) -> dict[str, Any] | None:
        frame, self._latest_frame = self._latest_frame, None
        if frame is None or frame.frame_id in self._frame_ids:
            return None
        cam = self._camera or {}
        h, w = frame.pixels.shape[:2]
        if (w, h) != (cam.get("width"), cam.get("height")) or frame.pixels.ndim != 3 or frame.pixels.shape[2] != 3:
            self.counts["frames_wrong_size"] += 1
            return None
        import cv2  # lazy: only frame recording needs image encoding

        ok, buf = cv2.imencode(".png", frame.pixels)
        if not ok:
            return None
        data = buf.tobytes()
        rel = f"{FRAMES_DIR}/{frame.frame_id:08d}.png"
        (self.dir / rel).write_bytes(data)
        self._frame_ids.add(frame.frame_id)
        self.counts["frames"] += 1
        return {"frame_id": frame.frame_id, "file": rel, "sha256": hashlib.sha256(data).hexdigest(), "wall_s": frame.wall}

    def _finish(self, step: _Step, next_facing: tuple[float, float] | None, next_tick: int | None = None) -> None:
        if step.facing is not None and next_facing is not None:
            camera = [yaw_delta(step.facing[0], next_facing[0]), next_facing[1] - step.facing[1]]
        else:
            camera = [0.0, 0.0]
        action = {
            "keys": step.keys.model_dump(),
            "camera": camera,
            "hotbar": step.hotbar,
            "drop": "drop" in step.presses,
            "swap_offhand": "swap_offhand" in step.presses,
            "inventory": "inventory" in step.presses,
            "cursor_px": list(step.cursor_px) if step.cursor_px is not None else None,
        }
        _jsonl(self._files["steps"], {
            "index": step.index,
            "tick": step.tick,
            "frame": step.frame,
            "executed": action,
            "executed_by": "teacher",
            "target": action,
            "target_by": "teacher",
            "target_confidence": None,
            "cursor_path": self._path_samples(step.tick, next_tick) if step.cursor_px is not None else [],
        })
        self.counts["steps"] += 1
        if step.teacher is not None:
            _jsonl(self._files["teacher"], {"index": step.index, "state": step.teacher})
            self.counts["teacher"] += 1
        self._n = step.index + 1

    def on_action(self, rec: ActionRecord) -> None:
        if rec.phase == "start":
            if rec.name == "set_keys" and rec.keys is not None:
                self._base_keys = rec.keys
            elif rec.name == "move" and rec.keys is not None:
                self._move_keys = rec.keys
            elif rec.name in ("attack", "use"):
                self._button_holds.add(rec.name)
            elif rec.name == "select_slot":
                self._target().hotbar = int(rec.args["slot"])
            elif rec.name in _PRESS_ACTIONS:
                self._target().presses.add(_PRESS_ACTIONS[rec.name])
            if rec.cursor_path:
                self._path = (rec.tick if rec.tick is not None else 0, rec.cursor_path)
            self._note_keys()
            return
        if rec.name == "move":
            self._move_keys = None
        elif rec.name in ("attack", "use"):
            self._button_holds.discard(rec.name)
        elif rec.name == "release_all":
            self._base_keys, self._move_keys, self._button_holds = KeyState(), None, set()
        elif rec.name == "set_keys" and rec.result is not None and not rec.result.ok:
            self._base_keys = KeyState()  # not held after all
        if rec.name == "close_screen":
            self._cursor, self._path = None, None
        if rec.cursor_path:
            last = rec.cursor_path[-1]
            self._cursor = (last.x, last.y)
        result = rec.result
        assert result is not None
        _jsonl(self._files["actions"], {
            "kind": "action", "tick": rec.tick, "wall": self._wall(), "name": rec.name, "args": rec.args,
            "ok": result.ok, "reason": result.reason, "ticks_elapsed": result.ticks_elapsed,
            "detail": result.detail, "keys": rec.keys.model_dump() if rec.keys is not None else None,
            "cursor_path": [[p.tick, p.x, p.y] for p in rec.cursor_path],
        })
        self.counts["actions"] += 1

    def record_frame(self, frame: Frame, tick: int | None = None) -> bool:
        """Offer a mirror-client frame (every ``frame_every``-th is kept); it is attached to the next step.

        Returns True when the frame was kept. ``tick`` is accepted for compatibility and ignored:
        a frame belongs to the step of the next snapshot.
        """
        self._frames_seen += 1
        if (self._frames_seen - 1) % self.frame_every:
            return False
        self._latest_frame = frame
        return True

    async def pump_frames(self, source: FrameSource, stop: asyncio.Event, period_s: float = 0.05) -> None:
        """Grab mirror-client frames until ``stop`` is set."""
        while not stop.is_set():
            self.record_frame(await source.grab())
            try:
                await asyncio.wait_for(stop.wait(), period_s)
            except asyncio.TimeoutError:
                pass


def _lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_teacher_episode(path: Path | str) -> TeacherEpisode:
    """Read an episode written by :class:`TeacherRecorder` (plain JSON, no M21 import)."""
    root = Path(path)
    mpath = root / MANIFEST_FILE
    if not mpath.exists():
        raise ValueError(f"{root} has no {MANIFEST_FILE} (aborted recording or not an episode)")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    if manifest.get("schema") != EPISODE_SCHEMA:
        raise ValueError(f"{root} is {manifest.get('schema')!r}, expected {EPISODE_SCHEMA}")
    rpath = root / RECORDING_FILE
    return TeacherEpisode(
        root=root,
        manifest=manifest,
        steps=_lines(root / STEPS_FILE),
        teacher=_lines(root / TEACHER_FILE),
        labels=_lines(root / LABELS_FILE),
        actions=_lines(root / ACTIONS_FILE),
        recording=json.loads(rpath.read_text(encoding="utf-8")) if rpath.exists() else None,
    )
