"""Frames read inside the client by the rsg-practice mod (TRAINING / VALIDATION only; never a ruleset run).

The window server stops refreshing a fully covered window's image (live finding 2026-10-06 16:25:
``CGWindowListCreateImage`` returned byte-identical frames while the client rendered at 58 fps), so
a background session (``input_path="mod"``) was blind whenever the operator covered the game. With
``"frame_export": {"enabled": true}`` the practice mod copies its own finished frame on the render
thread (asynchronous pixel-buffer readback just before the blit to the window: world, HUD, F3, chat,
screens, exactly what the window shows) and serves it on a sibling localhost socket with the
oracle's token (``mods/rsg-practice/PROTOCOL.md`` section 15). Covered, minimized or on another
Space, the frames stay live; the mod only ever has the game's own pixels.

:class:`ModFrameClient`
    Blocking socket client of the frame socket (``hello`` with the token, ``frame.get``,
    ``frame.subscribe`` / :meth:`~ModFrameClient.next_frame`, ``frame.status``). Each mod message is
    one JSON line; a top-level ``"bytes": N`` means N raw pixel bytes follow (rows top-down,
    H x W x C uint8).
:class:`ModFrameGrabber` (a :class:`~rsg.shell.capture.Grabber`, ``covered_safe = True``)
    A :class:`~rsg.core.ruleset.PrivilegedAdapter` that needs a ``Channel.FRAME_MOD`` token
    (TRAINING / TRAINER and VALIDATION / VALIDATOR only). Every grab returns a frame captured
    after the previous one (``after_seq``) and at most ``max_age_ms`` (400) old, so a repeated
    picture means the client stopped rendering, never a stale capture path; when no such frame
    arrives within ``timeout_ms`` the grab raises (``timeout``) instead of returning an old frame
    (only after a reconnect, whose seqs restart, is the seq condition dropped; the age bound stays).
    ``grab(region_pt)`` maps the requested
    global-point region onto framebuffer pixels through the bound window's content rectangle (the
    whole content area, which is what :class:`~rsg.shell.capture.ScreenCapture` asks for, returns
    the full framebuffer: on Retina 2 px per point, the same size and layout as the window image)
    and returns BGR pixels. :meth:`~ModFrameGrabber.frame_meta` is a ScreenCapture meta provider
    (``shell.capture_path = "mod"``, the mod's frame counter, frame age, server tick).
:func:`compare_images` / ``python -m rsg.shell.mod_frames compare``
    Live bring-up check: one window-image frame vs one mod frame of the same (uncovered, paused)
    game: size, mean and max differences, best small offset, per-channel bias.

This module imports nothing from ``rsg.practice``: the token and port come from the caller
(:class:`rsg.live.background.BackgroundInput` passes its practice client config) or from
:func:`endpoint_from_env` (``RSG_PRACTICE_TOKEN`` / ``RSG_PRACTICE_GAME_DIR``, the mod config file).
"""

from __future__ import annotations

import json
import logging
import os
import select
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from rsg.core.errors import NotConfigured, Unavailable
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter

log = logging.getLogger(__name__)

COMPONENT = "shell.mod_frames"
LOOPBACK = "127.0.0.1"
DEFAULT_ORACLE_PORT = 47615
FRAME_MARKER = "rsg-practice/frame@1"
CAPTURE_PATH = "mod"
TOKEN_ENV = "RSG_PRACTICE_TOKEN"
GAME_DIR_ENV = "RSG_PRACTICE_GAME_DIR"
FRAME_PORT_ENV = "RSG_PRACTICE_FRAME_PORT"
MAX_HEADER_BYTES = 1 << 20
MAX_PAYLOAD_BYTES = 256 << 20
FORMATS: dict[str, int] = {"bgr": 3, "rgb": 3, "bgra": 4, "gray": 1}

Rect = tuple[float, float, float, float]


class ModFrameError(Unavailable):
    """The frame socket refused or failed a request (``code`` is the mod's error code)."""

    def __init__(self, code: str, message: str, detail: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.detail = detail


@dataclass
class ModFrame:
    """One frame from the mod: its header (PROTOCOL.md section 15) and pixels (H x W x C uint8)."""

    header: dict[str, Any]
    pixels: np.ndarray

    @property
    def frame(self) -> int | None:
        f = self.header.get("frame")
        return int(f) if isinstance(f, int) else None

    @property
    def seq(self) -> int | None:
        s = self.header.get("seq")
        return int(s) if isinstance(s, int) else None


@dataclass(frozen=True)
class FrameEndpoint:
    """Where the frame socket listens and the token it wants (never in a repr)."""

    port: int
    token: str = field(repr=False)
    host: str = LOOPBACK
    enabled_in_config: bool | None = None  # frame_export.enabled in the mod config file, when read


def frame_port(oracle_port: int, configured: int | None = None) -> int:
    """The mod's ``FrameExport#effectivePort``: ``frame_export.port`` or ``oracle.port + 1``."""
    if configured:
        return int(configured)
    return oracle_port + 1 if oracle_port < 65535 else oracle_port - 1


def read_mod_config(game_dir: Path | str) -> dict[str, Any] | None:
    """``<game_dir>/config/rsg-practice.json`` as a dict, or None."""
    p = Path(game_dir) / "config" / "rsg-practice.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def endpoint_from_config(cfg: Mapping[str, Any], *, token: str | None = None) -> FrameEndpoint:
    """The endpoint from a parsed mod config (``token`` overrides the file's)."""
    oracle = cfg.get("oracle") if isinstance(cfg.get("oracle"), dict) else {}
    fx = cfg.get("frame_export") if isinstance(cfg.get("frame_export"), dict) else {}
    op = oracle.get("port")
    oracle_port = op if isinstance(op, int) and not isinstance(op, bool) and 1024 <= op <= 65535 else DEFAULT_ORACLE_PORT
    fp = fx.get("port")
    configured = fp if isinstance(fp, int) and not isinstance(fp, bool) and 1024 <= fp <= 65535 and fp != oracle_port else None
    tok = token or (oracle.get("token") if isinstance(oracle.get("token"), str) else None)
    if not tok:
        raise NotConfigured(COMPONENT, f"no oracle token: export {TOKEN_ENV} or set oracle.token in config/rsg-practice.json", env_var=TOKEN_ENV)
    enabled = cfg.get("dev_mode") is True and fx.get("enabled") is True and oracle.get("enabled") is True
    return FrameEndpoint(port=frame_port(oracle_port, configured), token=tok, enabled_in_config=enabled)


def endpoint_from_env(env: Mapping[str, str] | None = None, *, game_dir: Path | str | None = None) -> FrameEndpoint:
    """The endpoint from ``RSG_PRACTICE_TOKEN`` / ``RSG_PRACTICE_FRAME_PORT`` and the mod config of
    ``game_dir`` (default ``RSG_PRACTICE_GAME_DIR``). Raises ``NotConfigured`` without a token."""
    env = os.environ if env is None else env
    gd = game_dir or env.get(GAME_DIR_ENV)
    cfg = read_mod_config(gd) if gd else None
    token = env.get(TOKEN_ENV) or None
    if cfg is not None:
        ep = endpoint_from_config(cfg, token=token)
    elif token:
        ep = FrameEndpoint(port=frame_port(DEFAULT_ORACLE_PORT), token=token)
    else:
        raise NotConfigured(COMPONENT, f"export {TOKEN_ENV} (the practice instance's oracle.token) or {GAME_DIR_ENV}", env_var=TOKEN_ENV)
    if env.get(FRAME_PORT_ENV):
        try:
            ep = FrameEndpoint(port=int(env[FRAME_PORT_ENV]), token=ep.token, host=ep.host, enabled_in_config=ep.enabled_in_config)
        except ValueError as exc:
            raise NotConfigured(COMPONENT, f"{FRAME_PORT_ENV} must be an integer port", env_var=FRAME_PORT_ENV) from exc
    return ep


def decode_pixels(header: Mapping[str, Any], payload: bytes | bytearray) -> np.ndarray:
    """The payload as an H x W x C (C = 1 for gray: H x W x 1) uint8 array; checks the header."""
    w, h = header.get("width"), header.get("height")
    fmt = str(header.get("format") or "bgr")
    ch = FORMATS.get(fmt)
    if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0 or ch is None:
        raise ModFrameError("bad_frame", f"frame header without a valid size / format: {dict(header)!r}")
    if len(payload) != w * h * ch:
        raise ModFrameError("bad_frame", f"payload has {len(payload)} bytes, header says {w}x{h}x{ch}")
    return np.frombuffer(payload, dtype=np.uint8).reshape(h, w, ch)


class _SocketReader:
    """Buffered reads from a socket that survive a poll timeout.

    ``socket.makefile`` readers are unusable after any timeout (CPython marks them "timed out"),
    so waiting for the next stream push with a short timeout would break the connection. Here
    waiting (:meth:`wait`, ``select``) is separate from reading (blocking, with the socket's I/O
    timeout; a timeout in the middle of a message drops the connection)."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = bytearray()

    def wait(self, timeout_s: float) -> bool:
        """True when a message has started arriving (buffered bytes or a readable socket)."""
        if self.buf:
            return True
        try:
            r, _, _ = select.select([self.sock], [], [], max(0.0, timeout_s))
        except (OSError, ValueError):
            return True  # let the read report the failure
        return bool(r)

    def _fill(self) -> bool:
        chunk = self.sock.recv(1 << 20)
        if not chunk:
            return False
        self.buf += chunk
        return True

    def readline(self, limit: int) -> bytes:
        """One line including its newline; b"" at EOF before any byte; at most ``limit`` + 1 bytes."""
        start = 0
        while True:
            i = self.buf.find(b"\n", start)
            if i >= 0:
                line = bytes(self.buf[: i + 1])
                del self.buf[: i + 1]
                return line
            if len(self.buf) > limit:
                line = bytes(self.buf[: limit + 1])
                del self.buf[: limit + 1]
                return line
            start = len(self.buf)
            if not self._fill():
                line = bytes(self.buf)
                self.buf.clear()
                return line

    def readinto(self, view: memoryview) -> int:
        if self.buf:
            n = min(len(view), len(self.buf))
            view[:n] = self.buf[:n]
            del self.buf[:n]
            return n
        return self.sock.recv_into(view)

    def close(self) -> None:
        self.buf.clear()


class ModFrameClient:
    """Blocking client of the mod's frame socket (thread-safe: one request at a time)."""

    def __init__(
        self,
        endpoint: FrameEndpoint,
        *,
        client_name: str = "rsg.shell.mod_frames/0.1",
        role: str = "trainer",
        connect_timeout_s: float = 3.0,
        io_timeout_s: float = 15.0,
        connector: Callable[[str, int, float], socket.socket] | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.client_name = client_name
        self.role = role
        self.connect_timeout_s = connect_timeout_s
        self.io_timeout_s = io_timeout_s
        self._connector = connector or (lambda h, p, t: socket.create_connection((h, p), timeout=t))
        self._sock: socket.socket | None = None
        self._rfile: Any = None
        self._lock = threading.RLock()
        self._ids = 0
        self._pushes: deque[tuple[dict[str, Any], bytearray]] = deque(maxlen=8)
        self.hello: dict[str, Any] = {}
        self.generation = 0  # +1 per successful hello: the mod's frame seq restarts with a new game
        self.frames = 0
        self.bytes = 0

    def __repr__(self) -> str:  # never the token
        return f"ModFrameClient({self.endpoint.host}:{self.endpoint.port}, connected={self.connected})"

    @property
    def connected(self) -> bool:
        return self._sock is not None

    # -- connection ------------------------------------------------------------------------------------------
    def connect(self) -> dict[str, Any]:
        with self._lock:
            if self._sock is not None:
                return self.hello
            try:
                s = self._connector(self.endpoint.host, self.endpoint.port, self.connect_timeout_s)
            except OSError as exc:
                raise ModFrameError(
                    "unreachable",
                    f"no frame socket on {self.endpoint.host}:{self.endpoint.port} ({exc}); the mod needs dev_mode, oracle.enabled and frame_export.enabled at game start",
                ) from exc
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
            except OSError:
                pass
            s.settimeout(self.io_timeout_s)
            self._sock = s
            self._rfile = _SocketReader(s)
            try:
                hdr, _ = self._request("hello", {"token": self.endpoint.token, "protocol": 1, "client": self.client_name, "role": self.role})
            except BaseException:
                self._drop()
                raise
            self.hello = dict(hdr.get("result") or {})
            self.generation += 1
            return self.hello

    def _drop(self) -> None:
        s, self._sock = self._sock, None
        rf, self._rfile = self._rfile, None
        for c in (rf, s):
            try:
                if c is not None:
                    c.close()
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                try:
                    self._send({"id": "bye", "op": "bye", "args": {}})
                except OSError:
                    pass
            self._drop()

    # -- wire ------------------------------------------------------------------------------------------------
    def _send(self, req: Mapping[str, Any]) -> None:
        assert self._sock is not None
        self._sock.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))

    def _read_message(self) -> tuple[dict[str, Any], bytearray]:
        rf = self._rfile
        if rf is None:
            raise ModFrameError("closed", "frame socket closed")
        line = rf.readline(MAX_HEADER_BYTES + 1)
        if not line:
            raise ModFrameError("closed", "the mod closed the frame socket")
        if len(line) > MAX_HEADER_BYTES:
            raise ModFrameError("bad_frame", "header line too long")
        msg = json.loads(line.decode("utf-8"))
        if not isinstance(msg, dict):
            raise ModFrameError("bad_frame", "header is not a JSON object")
        n = msg.get("bytes") or 0
        if not isinstance(n, int) or n < 0 or n > MAX_PAYLOAD_BYTES:
            raise ModFrameError("bad_frame", f"bad payload size {n!r}")
        payload = bytearray(n)  # writable: numpy views of it can be modified downstream
        view = memoryview(payload)
        got = 0
        while got < n:
            k = rf.readinto(view[got:])
            if not k:
                raise ModFrameError("closed", f"frame socket closed after {got} of {n} payload bytes")
            got += k
        return msg, payload

    def _request(self, op: str, args: Mapping[str, Any]) -> tuple[dict[str, Any], bytearray]:
        self._ids += 1
        rid = str(self._ids)
        try:
            self._send({"id": rid, "op": op, "args": dict(args)})
            while True:
                msg, payload = self._read_message()
                t = msg.get("type")
                if t == "push":
                    self._pushes.append((msg, payload))
                    continue
                if t == "error":
                    self._drop()
                    raise ModFrameError(str(msg.get("code") or "error"), str(msg.get("message") or ""))
                if t == "response" and str(msg.get("id")) == rid:
                    if not msg.get("ok"):
                        err = msg.get("error") or {}
                        raise ModFrameError(str(err.get("code") or "error"), str(err.get("message") or ""), err.get("detail"))
                    return msg, payload
        except ModFrameError as exc:
            if exc.code in ("closed", "bad_frame"):
                self._drop()  # the stream position is lost: a later call reconnects
            raise
        except (OSError, ValueError) as exc:
            self._drop()
            raise ModFrameError("closed", f"frame socket failed during {op}: {exc}") from exc

    def call(self, op: str, args: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], bytearray]:
        """One request; (result, payload). Reconnects once after a lost connection."""
        with self._lock:
            for attempt in (0, 1):
                if self._sock is None:
                    self.connect()
                try:
                    msg, payload = self._request(op, args or {})
                    return dict(msg.get("result") or {}), payload
                except ModFrameError as exc:
                    if exc.code == "closed" and attempt == 0:
                        continue
                    raise
            raise ModFrameError("closed", "unreachable")  # pragma: no cover

    # -- ops -------------------------------------------------------------------------------------------------
    def get(
        self,
        *,
        region: Sequence[int] | None = None,
        scale: int = 1,
        fmt: str = "bgr",
        resample: str = "box",
        max_age_ms: int = 200,
        min_frame: int | None = None,
        after_seq: int | None = None,
        timeout_ms: int = 2000,
    ) -> ModFrame:
        args: dict[str, Any] = {"scale": int(scale), "format": fmt, "resample": resample, "max_age_ms": int(max_age_ms), "timeout_ms": int(timeout_ms)}
        if region is not None:
            args["region"] = [int(v) for v in region]
        if min_frame is not None:
            args["min_frame"] = int(min_frame)
        if after_seq is not None:
            args["after_seq"] = int(after_seq)
        hdr, payload = self.call("frame.get", args)
        px = decode_pixels(hdr, payload)
        self.frames += 1
        self.bytes += len(payload)
        return ModFrame(hdr, px)

    def status(self) -> dict[str, Any]:
        return self.call("frame.status")[0]

    def subscribe(self, hz: float, *, region: Sequence[int] | None = None, scale: int = 1, fmt: str = "bgr", resample: str = "box") -> dict[str, Any]:
        args: dict[str, Any] = {"hz": float(hz), "scale": int(scale), "format": fmt, "resample": resample}
        if region is not None:
            args["region"] = [int(v) for v in region]
        return self.call("frame.subscribe", args)[0]

    def unsubscribe(self) -> None:
        self.call("frame.unsubscribe")

    def next_frame(self, timeout_s: float | None = None) -> ModFrame | None:
        """The next pushed frame of a subscription (None on a ``stopped`` push or when nothing
        arrives within ``timeout_s``; the connection stays usable). A message that starts arriving
        is read whole (socket I/O timeout); a failure in the middle drops the connection."""
        with self._lock:
            if self._pushes:
                msg, payload = self._pushes.popleft()
            else:
                if self._sock is None or self._rfile is None:
                    raise ModFrameError("closed", "not connected")
                if not self._rfile.wait(timeout_s if timeout_s is not None else self.io_timeout_s):
                    return None
                try:
                    msg, payload = self._read_message()
                except ModFrameError as exc:
                    if exc.code in ("closed", "bad_frame"):
                        self._drop()
                    raise
                except (OSError, ValueError) as exc:
                    self._drop()
                    raise ModFrameError("closed", str(exc)) from exc
            body = msg.get("msg") or {}
            if msg.get("type") != "push" or body.get("kind") != "frame":
                return None
            self.frames += 1
            self.bytes += len(payload)
            return ModFrame(dict(body), decode_pixels(body, payload))


MAX_AGE_MS = 400
"""How old a grabbed frame may be (each grab also asks for a frame newer than the last). The readback is asynchronous (a
pixel buffer: a frame is published one or two rendered frames late), so the bound must cover ~2 frame intervals of the
slowest client: live 2026-10-25 EC2 i1 rendered a rainy taiga village at ~9 fps in software (llvmpipe); at 100 ms no frame
ever qualified and every start was refused 'no frame ... within 3000 ms'."""


class ModFrameGrabber(PrivilegedAdapter):
    """:class:`~rsg.shell.capture.Grabber` over the mod's own framebuffer (see the module docstring)."""

    REQUIRED_CHANNELS = (Channel.FRAME_MOD,)

    covered_safe = True
    """Frames only ever contain the game's own pixels (the background-input mode requires this)."""
    capture_path = CAPTURE_PATH

    def __init__(
        self,
        *tokens: CapabilityToken,
        client: ModFrameClient,
        window: Any = None,
        max_age_ms: int = MAX_AGE_MS,
        timeout_ms: int = 3000,
        full_tolerance_pt: float = 0.75,
        fresh: bool = True,
    ) -> None:
        super().__init__(*tokens)
        self.client = client
        self.window = window
        self.max_age_ms = int(max_age_ms)
        self.timeout_ms = int(timeout_ms)
        self.full_tolerance_pt = float(full_tolerance_pt)
        self.fresh = fresh
        self.last: ModFrame | None = None
        self._gen = -1
        self.last_ms: float | None = None
        self._last_seq: int | None = None
        self._repeats = 0
        self.last_gui_scale: int | None = None  # the GUI scale of the last grab_gui (None: the last grab was full resolution)
        self.last_strip_lag: int | None = None
        self.after_waits = 0  # frames grab_after skipped because they were captured before the turn
        self.not_before_ms: float | None = None  # every grab: a frame captured at or after this wall clock (ms), set by the body after its input
        self.floor_frames = 12  # at most this many frames read while waiting for one past ``not_before_ms``

    @classmethod
    def from_endpoint(cls, *tokens: CapabilityToken, endpoint: FrameEndpoint, window: Any = None, **kw: Any) -> "ModFrameGrabber":
        return cls(*tokens, client=ModFrameClient(endpoint), window=window, **kw)

    def bind_window(self, window: Any) -> None:
        self.window = window

    def region_fb(self, region_pt: Rect) -> list[int] | None:
        """``region_pt`` (global points) as framebuffer pixels from the content's top-left; None = full frame."""
        if self.window is None:
            return None
        geo = self.window.geometry()
        cx, cy, cw, ch = geo.content_pt
        rx, ry, rw, rh = region_pt
        tol = self.full_tolerance_pt
        if abs(rx - cx) <= tol and abs(ry - cy) <= tol and abs(rw - cw) <= tol and abs(rh - ch) <= tol:
            return None
        s = float(geo.scale) or 1.0
        x0, y0 = int(round((rx - cx) * s)), int(round((ry - cy) * s))
        w, h = int(round(rw * s)), int(round(rh * s))
        if x0 < 0 or y0 < 0 or w <= 0 or h <= 0:
            raise ValueError(f"region {region_pt} is not inside the game window's content {geo.content_pt}")
        fb = self._fb_size()
        if fb is not None:  # rounding at the right / bottom edge must not overshoot the framebuffer
            fw, fh = fb
            if x0 >= fw or y0 >= fh:
                raise ValueError(f"region {region_pt} starts outside the {fw}x{fh} framebuffer")
            w, h = min(w, fw - x0), min(h, fh - y0)
        return [x0, y0, w, h]

    def _fb_size(self) -> tuple[int, int] | None:
        """The framebuffer size the mod last reported (frame header, else hello), or None."""
        for src in ((self.last.header if self.last is not None else None), self.client.hello):
            fb = (src or {}).get("fb")
            if isinstance(fb, (list, tuple)) and len(fb) == 2 and all(isinstance(v, int) and v > 0 for v in fb):
                return int(fb[0]), int(fb[1])
        return None

    def _fresh_get(self, region: list[int] | None, *, scale: int = 1, resample: str = "box") -> ModFrame:
        """``frame.get`` of a frame newer than the last one this grabber returned (see the module docstring),
        captured at or after ``not_before_ms`` when that is set.

        A fresh frame can still be one captured before the body's last turn reached the client (cloud machine
        2026-10-22, software renderer: every aim-calibration read showed the facing from before its turn), so
        the body sets the floor to the moment its input can have rendered."""
        f = self._get_newer(region, scale=scale, resample=resample)
        floor = self.not_before_ms
        for _ in range(max(0, self.floor_frames - 1)):
            w = f.header.get("wall_ms")
            if floor is None or not isinstance(w, (int, float)) or float(w) >= floor:
                break
            self.after_waits += 1
            f = self._get_newer(region, scale=scale, resample=resample)
        return f

    def _get_newer(self, region: list[int] | None, *, scale: int = 1, resample: str = "box") -> ModFrame:
        if self.client.generation != self._gen:  # a new connection (maybe a restarted game): seqs restart
            self._last_seq = None
        after = self._last_seq if (self.fresh and self._last_seq is not None) else None
        gen = self.client.generation
        t0 = time.monotonic()
        try:
            f = self.client.get(region=region, scale=scale, fmt="bgr", resample=resample, max_age_ms=self.max_age_ms, after_seq=after, timeout_ms=self.timeout_ms)
        except ModFrameError as exc:
            # Only a reconnect inside the call (a restarted game: its seqs start again at 1) excuses
            # the seq condition, and the age bound still holds. A timeout on the same connection
            # means the client stopped rendering or capturing: raise, never hand back a stale frame.
            if exc.code != "timeout" or after is None or self.client.generation == gen:
                raise
            f = self.client.get(region=region, scale=scale, fmt="bgr", resample=resample, max_age_ms=self.max_age_ms, timeout_ms=self.timeout_ms)
        self._gen = self.client.generation
        self.last_ms = (time.monotonic() - t0) * 1000.0
        seq = f.seq
        self._repeats = self._repeats + 1 if (seq is not None and seq == self._last_seq) else 0
        self._last_seq = seq
        self.last = f
        return f

    def grab(self, region_pt: Rect) -> np.ndarray:
        f = self._fresh_get(self.region_fb(region_pt))
        self.last_gui_scale = None
        return _bgr(f.pixels)

    def grab_after(self, region_pt: Rect, min_wall_ms: float, *, max_frames: int = 12) -> np.ndarray:
        """The first new frame captured at or after ``min_wall_ms`` (the header's ``wall_ms``: the
        render thread's wall clock when the frame was read back). The instant survey sweep turns
        the camera and asks for the first frame rendered after the turn was acknowledged: one or two
        captures (~35-70 ms at the 30 Hz capture rate), never a settle sleep and never a stale
        frame. A header without ``wall_ms`` (an older mod) is taken as it is."""
        region = self.region_fb(region_pt)
        f = self._fresh_get(region)
        for _ in range(max(0, max_frames - 1)):
            w = f.header.get("wall_ms")
            if not isinstance(w, (int, float)) or float(w) >= min_wall_ms:
                break
            self.after_waits += 1
            f = self._fresh_get(region)
        self.last_gui_scale = None
        return _bgr(f.pixels)

    def grab_gui(self, scale: int) -> np.ndarray:
        """The whole game image at GUI resolution for GUI scale ``scale``: every block's centre pixel
        (``frame.get {scale, resample: "nearest"}``), ``ceil(h / scale)`` x ``ceil(w / scale)``, the
        same picture :func:`rsg.perception.fast.gui_grid` makes from a full frame (the motor fast
        path). The mod drops a partial last block row / column (its regions are whole blocks); the
        client's GUI is ``ceil`` sized and the hotbar ends in that partial row, so a second request
        fetches the partial strip at full resolution and samples it the same way (a frame at least
        as new as the main one; ``mod.gui_strip_lag`` records how many frames newer it was)."""
        from rsg.perception.fast import block_centre

        s = max(1, int(scale))
        f = self._fresh_get(None, scale=s, resample="nearest")
        px = _bgr(f.pixels)
        self.last_gui_scale = s
        self.last_strip_lag = None
        fb = f.header.get("fb")
        if s == 1 or not (isinstance(fb, (list, tuple)) and len(fb) == 2):
            return px
        fw, fh = int(fb[0]), int(fb[1])
        sh, sw = -(-fh // s), -(-fw // s)
        if px.shape[0] >= sh and px.shape[1] >= sw:
            return px
        c = block_centre(s)
        rows = [px]
        if px.shape[0] < sh:
            y0 = (fh // s) * s
            strip = self.client.get(region=[0, y0, fw, fh - y0], scale=1, fmt="bgr", max_age_ms=self.max_age_ms, min_frame=f.frame, timeout_ms=self.timeout_ms)
            sp = _bgr(strip.pixels)
            row = sp[min(c, sp.shape[0] - 1) : min(c, sp.shape[0] - 1) + 1, c::s][:, : px.shape[1]]
            rows.append(row)
            if strip.frame is not None and f.frame is not None:
                self.last_strip_lag = strip.frame - f.frame
        out = np.concatenate(rows, axis=0) if len(rows) > 1 else px
        if out.shape[1] < sw:
            x0 = (fw // s) * s
            strip = self.client.get(region=[x0, 0, fw - x0, fh], scale=1, fmt="bgr", max_age_ms=self.max_age_ms, min_frame=f.frame, timeout_ms=self.timeout_ms)
            sp = _bgr(strip.pixels)
            col = sp[c::s, min(c, sp.shape[1] - 1) : min(c, sp.shape[1] - 1) + 1]
            if col.shape[0] < out.shape[0]:
                col = np.concatenate([col, sp[-1:, min(c, sp.shape[1] - 1) : min(c, sp.shape[1] - 1) + 1]], axis=0)
            out = np.concatenate([out, col[: out.shape[0]]], axis=1)
        return np.ascontiguousarray(out)

    def frame_meta(self) -> dict[str, Any]:
        """ScreenCapture meta provider: evidence records ``shell.capture_path = "mod"``."""
        f = self.last
        meta: dict[str, Any] = {"shell.capture_path": CAPTURE_PATH}
        if f is None:
            return meta
        h = f.header
        meta.update(
            {
                "mod.marker": h.get("marker"),
                "mod.frame": h.get("frame"),
                "mod.seq": h.get("seq"),
                "mod.age_ms": h.get("age_ms"),
                "mod.server_tick": h.get("server_tick"),
                "mod.world_time": h.get("world_time"),
                "mod.fb": h.get("fb"),
                "mod.gui_scale": h.get("gui_scale"),
                "mod.world_fov": h.get("world_fov"),
                "mod.paused": h.get("paused"),
                "mod.readback_us": h.get("readback_us"),
                "mod.request_ms": None if self.last_ms is None else round(self.last_ms, 2),
                "mod.repeated": self._repeats,
                "mod.gui_scale_grab": self.last_gui_scale,
                "mod.gui_strip_lag": self.last_strip_lag,
            }
        )
        return meta

    def close(self) -> None:
        self.client.close()


def _bgr(px: np.ndarray) -> np.ndarray:
    return px if px.shape[2] == 3 else np.ascontiguousarray(px[:, :, :3])


# -- bring-up checks ---------------------------------------------------------------------------------------------


def compare_images(window_img: np.ndarray, mod_img: np.ndarray, *, max_shift: int = 3) -> dict[str, Any]:
    """Compare a window-image frame with a mod frame of the same scene (both H x W x 3 BGR).

    Reports both sizes, whether they match, and, over the common area, the mean / p99 / max absolute
    difference at the best integer offset within ``max_shift`` px plus the per-channel mean bias
    (mod - window: a colour-management difference shows up as a bias)."""
    a = np.asarray(window_img)[:, :, :3].astype(np.int16)
    b = np.asarray(mod_img)[:, :, :3].astype(np.int16)
    out: dict[str, Any] = {
        "window_size": [int(a.shape[1]), int(a.shape[0])],
        "mod_size": [int(b.shape[1]), int(b.shape[0])],
        "same_size": a.shape == b.shape,
    }
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    m = max_shift
    if h <= 2 * m + 1 or w <= 2 * m + 1:
        out["error"] = "images too small to compare"
        return out
    best: tuple[float, int, int] | None = None
    core = a[m : h - m, m : w - m]
    for dy in range(-m, m + 1):
        for dx in range(-m, m + 1):
            sub = b[m + dy : h - m + dy, m + dx : w - m + dx]
            d = float(np.abs(core - sub).mean())
            if best is None or d < best[0]:
                best = (d, dx, dy)
    assert best is not None
    _, dx, dy = best
    sub = b[m + dy : h - m + dy, m + dx : w - m + dx]
    diff = np.abs(core - sub)
    out.update(
        {
            "best_offset_px": [dx, dy],
            "mean_abs_diff": round(float(diff.mean()), 3),
            "p99_abs_diff": float(np.percentile(diff, 99)),
            "max_abs_diff": int(diff.max()),
            "bias_bgr": [round(float((sub[:, :, c] - core[:, :, c]).mean()), 3) for c in range(3)],
        }
    )
    out["verdict"] = "match" if out["same_size"] and best[1:] == (0, 0) and out["mean_abs_diff"] <= 2.0 else "differs"
    return out


def _cli(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live bring-up tool
    import argparse

    ap = argparse.ArgumentParser(prog="python -m rsg.shell.mod_frames", description="rsg-practice frame export: status, grab, compare, bench (practice instance only)")
    ap.add_argument("cmd", choices=("status", "grab", "compare", "bench"))
    ap.add_argument("--game-dir", default=os.environ.get(GAME_DIR_ENV) or str(Path.home() / "Library" / "Application Support" / "minecraft-rsg-practice"))
    ap.add_argument("--out", default=None, help="grab / compare: write PNGs here")
    ap.add_argument("--region", default=None, help="grab / bench: x,y,w,h framebuffer pixels")
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--hz", type=float, default=20.0, help="bench: poll rate")
    ap.add_argument("--seconds", type=float, default=10.0, help="bench: duration")
    ap.add_argument("--config", default=None, help="compare: rsg.yaml with the client profile (window size) of the practice instance")
    a = ap.parse_args(argv)
    ep = endpoint_from_env(game_dir=a.game_dir)
    cl = ModFrameClient(ep, client_name="rsg.shell.mod_frames.cli")
    region = [int(v) for v in a.region.split(",")] if a.region else None
    try:
        cl.connect()
        if a.cmd == "status":
            print(json.dumps({"hello": cl.hello, "status": cl.status()}, indent=1, default=str))
            return 0
        if a.cmd == "grab":
            f = cl.get(region=region, scale=a.scale, max_age_ms=500)
            print(json.dumps(f.header, indent=1))
            if a.out:
                import cv2

                Path(a.out).mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(Path(a.out) / f"mod_frame_{f.header.get('frame')}.png"), f.pixels)
            return 0
        if a.cmd == "compare":
            return _cli_compare(cl, a)
        return _cli_bench(cl, a, region)
    finally:
        cl.close()


def _cli_compare(cl: ModFrameClient, a: Any) -> int:  # pragma: no cover - needs the live game
    """One window-image frame and one mod frame of the (uncovered, preferably paused) game.

    The window image is cropped twice: at the content rectangle the shell's geometry estimates (what
    ScreenCapture asks for) and at the one the mod reports (window bounds minus the client's own
    window height in points: exact). Both must match the mod frame for perception to see the same
    pixels through either capture path."""
    from rsg.core.config import Settings

    from .capture import game_window_from_settings
    from .window_capture import WindowImageGrabber

    settings = Settings.load(a.config)
    win = game_window_from_settings(settings)
    geo = win.geometry()
    mf = cl.get(max_age_ms=500)
    grab = WindowImageGrabber(win)
    ww, wh = mf.header.get("window") or (0, 0)
    bx, by, bw, bh = geo.window.bounds_pt
    content_mod = (bx, by + bh - float(wh), float(ww), float(wh))
    rep = compare_images(grab.grab(content_mod), mf.pixels)
    est = compare_images(grab.grab(geo.content_pt), mf.pixels)
    rep["geometry_estimate"] = {"content_pt": list(geo.content_pt), "scale": geo.scale, "size_px": list(geo.size_px), "verdict": est.get("verdict"), "mean_abs_diff": est.get("mean_abs_diff"), "best_offset_px": est.get("best_offset_px")}
    rep["mod_content_pt"] = list(content_mod)
    rep["mod_header"] = {k: mf.header.get(k) for k in ("fb", "window", "content_scale", "gui_scale", "paused", "focused", "frame", "age_ms", "readback")}
    print(json.dumps(rep, indent=1))
    if a.out:
        import cv2

        Path(a.out).mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(Path(a.out) / "compare_window.png"), grab.grab(content_mod))
        cv2.imwrite(str(Path(a.out) / "compare_mod.png"), mf.pixels)
    return 0 if rep.get("verdict") == "match" and est.get("verdict") == "match" else 1


def _cli_bench(cl: ModFrameClient, a: Any, region: list[int] | None) -> int:  # pragma: no cover - needs the live game
    """Polls frames at ``--hz`` for ``--seconds``; reports request latency and the client's fps / render cost."""
    before = cl.status()
    lat: list[float] = []
    frames: list[int] = []
    period = 1.0 / a.hz
    t_end = time.monotonic() + a.seconds
    nxt = time.monotonic()
    while time.monotonic() < t_end:
        t0 = time.monotonic()
        f = cl.get(region=region, scale=a.scale, max_age_ms=int(1000 * period) + 50)
        lat.append((time.monotonic() - t0) * 1000.0)
        if f.frame is not None:
            frames.append(f.frame)
        nxt += period
        time.sleep(max(0.0, nxt - time.monotonic()))
    after = cl.status()
    arr = np.array(lat)
    print(
        json.dumps(
            {
                "requests": len(lat),
                "latency_ms": {"p50": round(float(np.percentile(arr, 50)), 2), "p95": round(float(np.percentile(arr, 95)), 2), "max": round(float(arr.max()), 2)},
                "distinct_frames": len(set(frames)),
                "client_fps_before": before.get("fps"),
                "client_fps_after": after.get("fps"),
                "render_cost_us": after.get("render_cost_us"),
                "mode": after.get("mode"),
                "dropped": after.get("dropped"),
            },
            indent=1,
        )
    )
    return 0


__all__ = [
    "CAPTURE_PATH",
    "FRAME_MARKER",
    "FrameEndpoint",
    "ModFrame",
    "ModFrameClient",
    "ModFrameError",
    "ModFrameGrabber",
    "compare_images",
    "decode_pixels",
    "endpoint_from_config",
    "endpoint_from_env",
    "frame_port",
    "read_mod_config",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli())
