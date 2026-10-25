"""Frames read inside the client by the practice mod (rsg.shell.mod_frames) against a fake frame socket.

Covers: the FRAME_MOD grant (TRAINING / VALIDATION only), the frame-socket wire (hello with the
token, JSON header plus raw payload, errors, reconnect, the subscribe stream), the mapping of a
global-point region onto framebuffer pixels on a Retina window (the full content area is the full
framebuffer, so ScreenCapture sees the window image's size), the evidence meta, the background
grabber selection, the ruleset refusal of the mod capture path, and the window-vs-mod comparison
used at live bring-up. Nothing here touches a real game or window server.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from rsg.core.config import ClientSettingsProfile, InputConfig
from rsg.core.errors import CapabilityError, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.shell.capture import ScreenCapture
from rsg.shell.fakes import StaticWindowLister, game_window
from rsg.shell.mod_frames import (
    FrameEndpoint,
    ModFrameClient,
    ModFrameError,
    ModFrameGrabber,
    compare_images,
    endpoint_from_config,
    endpoint_from_env,
    frame_port,
)
from rsg.shell.window import GameWindow, WindowFinder
from rsg.shell.window_capture import WindowImageGrabber

TOKEN = "ab" * 32


# -- a fake frame socket (the mod's FrameSession wire, PROTOCOL.md section 15) ---------------------------------


class FakeFrameServer:
    """Threaded loopback server speaking the frame-socket protocol over a synthetic framebuffer."""

    def __init__(self, fb: tuple[int, int], *, gate: str | None = None) -> None:
        self.fb_w, self.fb_h = fb
        yy, xx = np.mgrid[0 : self.fb_h, 0 : self.fb_w]
        self.image = np.stack([(xx * 3) % 256, (yy * 5) % 256, (xx + yy) % 256], axis=-1).astype(np.uint8)  # BGR, top-down
        self.gate = gate
        self.frame = 100
        self.seq = 0
        self.requests: list[dict[str, Any]] = []
        self.drop_next = False
        self.push_delay_s = 0.0
        self.stalled = False  # the client stopped rendering: frame.get with after_seq times out
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self.port = self._srv.getsockname()[1]
        self._stop = False
        self._threads: list[threading.Thread] = []
        t = threading.Thread(target=self._accept, daemon=True)
        t.start()
        self._threads.append(t)

    def endpoint(self, token: str = TOKEN) -> FrameEndpoint:
        return FrameEndpoint(port=self.port, token=token, enabled_in_config=True)

    def close(self) -> None:
        self._stop = True
        try:
            self._srv.close()
        except OSError:
            pass

    def _accept(self) -> None:
        while not self._stop:
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            t = threading.Thread(target=self._serve, args=(c,), daemon=True)
            t.start()

    @staticmethod
    def _send(c: socket.socket, obj: dict[str, Any], payload: bytes = b"") -> None:
        c.sendall((json.dumps(obj) + "\n").encode() + payload)

    def _frame(self, args: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        region = args.get("region") or [0, 0, self.fb_w, self.fb_h]
        x, y, w, h = region
        s = int(args.get("scale", 1))
        img = self.image[y : y + h, x : x + w]
        ow, oh = w // s, h // s
        if s > 1 and args.get("resample") == "nearest":
            img = img[s // 2 : oh * s : s, s // 2 : ow * s : s]  # block centres
        elif s > 1:
            img = img[: oh * s, : ow * s].reshape(oh, s, ow, s, 3).mean(axis=(1, 3)).round().astype(np.uint8)
        self.seq += 1
        self.frame += 1
        hdr = {
            "marker": "rsg-practice/frame@1", "capture_path": "mod", "seq": self.seq, "frame": self.frame,
            "wall_ms": 1, "age_ms": 7, "server_tick": 4000 + self.seq, "width": ow, "height": oh, "channels": 3,
            "format": "bgr", "region": [x, y, ow * s, oh * s], "scale": s, "fb": [self.fb_w, self.fb_h],
            "window": [self.fb_w // 2, self.fb_h // 2], "content_scale": 2.0, "gui_scale": 2.0, "fov": 70.0,
            "world_fov": 70.0, "paused": False, "focused": False, "screen_open": False, "readback": "pbo", "readback_us": 900,
        }
        return hdr, np.ascontiguousarray(img).tobytes()

    def _serve(self, c: socket.socket) -> None:
        rf = c.makefile("rb")
        try:
            hello = json.loads(rf.readline())
            if hello.get("op") != "hello" or hello.get("args", {}).get("token") != TOKEN:
                self._send(c, {"type": "error", "code": "unauthorized", "message": "wrong or missing token"})
                return
            self._send(c, {"type": "response", "id": hello["id"], "ok": True, "result": {"session": "f1", "protocol": 1, "frame_protocol": 1, "fb": [self.fb_w, self.fb_h], "gate": self.gate}})
            while True:
                line = rf.readline()
                if not line:
                    return
                req = json.loads(line)
                self.requests.append(req)
                rid, op, args = req["id"], req["op"], req.get("args", {})
                if self.drop_next:
                    self.drop_next = False
                    return  # connection lost mid-request
                if op == "bye":
                    self._send(c, {"type": "response", "id": rid, "ok": True, "result": {"bye": True}})
                    return
                if op == "frame.status":
                    self._send(c, {"type": "response", "id": rid, "ok": True, "result": {"installed": True, "fps": 59.9, "mode": "pbo"}})
                    continue
                if self.gate is not None:
                    self._send(c, {"type": "response", "id": rid, "ok": False, "error": {"code": self.gate, "message": "refused", "detail": None}})
                    continue
                if op == "frame.get" and self.stalled and "after_seq" in args:
                    self._send(c, {"type": "response", "id": rid, "ok": False, "error": {"code": "timeout", "message": "no frame matching the request", "detail": None}})
                    continue
                if op == "frame.get":
                    hdr, payload = self._frame(args)
                    self._send(c, {"type": "response", "id": rid, "ok": True, "bytes": len(payload), "result": hdr}, payload)
                elif op == "frame.subscribe":
                    self._send(c, {"type": "response", "id": rid, "ok": True, "result": {"subscribed": True, "ch": "frames", "hz": args.get("hz")}})
                    if self.push_delay_s:
                        time.sleep(self.push_delay_s)
                    for i in range(2):
                        hdr, payload = self._frame(args)
                        hdr["kind"] = "frame"
                        self._send(c, {"type": "push", "ch": "frames", "seq": i + 1, "bytes": len(payload), "msg": hdr}, payload)
                    self._send(c, {"type": "push", "ch": "frames", "seq": 3, "msg": {"kind": "stopped", "reason": "no_world"}})
                else:
                    self._send(c, {"type": "response", "id": rid, "ok": False, "error": {"code": "unknown_op", "message": op, "detail": None}})
        except (OSError, ValueError):
            return
        finally:
            try:
                c.close()
            except OSError:
                pass


@pytest.fixture
def rs() -> Ruleset:
    r = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, run_id="test-mod-frames")
    install_ruleset(r)
    return r


@pytest.fixture
def window() -> GameWindow:
    win = GameWindow(WindowFinder(StaticWindowLister([game_window(content_px=(320, 200), scale=2.0)]), InputConfig().window_title_regex), ClientSettingsProfile())
    win.locate()
    return win


@pytest.fixture
def fake(window):
    srv = FakeFrameServer(window.geometry().size_px)
    yield srv
    srv.close()


# -- capability ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode,role", [(RunMode.RULESET_PAUSE, ProcessRole.AGENT), (RunMode.RULESET_REALTIME, ProcessRole.AGENT), (RunMode.TEACHER, ProcessRole.TEACHER)])
def test_frame_mod_refused_outside_training_and_validation(mode, role):
    r = Ruleset.for_mode(mode, role)
    assert not r.allows(Channel.FRAME_MOD)
    with pytest.raises((PrivilegedChannelForbidden, CapabilityError, RulesetViolation)):
        r.require(Channel.FRAME_MOD)


@pytest.mark.parametrize("mode,role", [(RunMode.TRAINING, ProcessRole.TRAINER), (RunMode.VALIDATION, ProcessRole.VALIDATOR)])
def test_frame_mod_granted_to_training_and_validation(mode, role):
    assert Ruleset.for_mode(mode, role).allows(Channel.FRAME_MOD)


def test_grabber_needs_the_frame_mod_token(rs, fake):
    with pytest.raises(CapabilityError):
        ModFrameGrabber(rs.require(Channel.INPUT_MOD), client=ModFrameClient(fake.endpoint()))
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(fake.endpoint()))
    assert g.covered_safe and g.capture_path == "mod"


# -- wire ---------------------------------------------------------------------------------------------------------


def test_full_frame_round_trip(fake):
    cl = ModFrameClient(fake.endpoint())
    try:
        hello = cl.connect()
        assert hello["fb"] == [fake.fb_w, fake.fb_h]
        f = cl.get()
        assert f.pixels.shape == (fake.fb_h, fake.fb_w, 3)
        assert np.array_equal(f.pixels, fake.image)
        assert f.pixels.flags.writeable
        assert f.header["marker"] == "rsg-practice/frame@1" and f.header["capture_path"] == "mod"
        assert fake.requests[-1]["args"]["format"] == "bgr" and "region" not in fake.requests[-1]["args"]
        g = cl.get(region=[10, 20, 64, 32], scale=4)
        assert g.pixels.shape == (8, 16, 3)
        assert cl.status()["mode"] == "pbo"
    finally:
        cl.close()


def test_wrong_token_is_unauthorized(fake):
    cl = ModFrameClient(fake.endpoint(token="cd" * 32))
    with pytest.raises(ModFrameError) as e:
        cl.connect()
    assert e.value.code == "unauthorized"
    assert not cl.connected
    assert "cd" * 32 not in repr(cl)


def test_gate_refusal_reaches_the_caller(window):
    srv = FakeFrameServer(window.geometry().size_px, gate="frame_export_disabled")
    try:
        cl = ModFrameClient(srv.endpoint())
        with pytest.raises(ModFrameError) as e:
            cl.get()
        assert e.value.code == "frame_export_disabled"
        cl.close()
    finally:
        srv.close()


def test_unreachable_socket_says_what_to_enable():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(ModFrameError) as e:
        ModFrameClient(FrameEndpoint(port=port, token=TOKEN), connect_timeout_s=0.5).connect()
    assert e.value.code == "unreachable" and "frame_export.enabled" in str(e.value)


def test_reconnects_once_after_a_lost_connection(fake):
    cl = ModFrameClient(fake.endpoint())
    try:
        cl.get()
        fake.drop_next = True
        f = cl.get()  # the first attempt loses the socket, the second reconnects
        assert f.pixels.shape[0] == fake.fb_h
    finally:
        cl.close()


def test_subscribe_stream_and_stop(fake):
    cl = ModFrameClient(fake.endpoint())
    try:
        r = cl.subscribe(10.0, scale=2)
        assert r["subscribed"]
        a, b = cl.next_frame(2.0), cl.next_frame(2.0)
        assert a is not None and b is not None and b.frame == a.frame + 1
        assert a.pixels.shape == (fake.fb_h // 2, fake.fb_w // 2, 3)
        assert cl.next_frame(2.0) is None  # the "stopped" push
    finally:
        cl.close()


def test_stream_poll_timeout_keeps_the_connection_usable(fake):
    fake.push_delay_s = 0.3
    cl = ModFrameClient(fake.endpoint())
    try:
        cl.subscribe(10.0)
        assert cl.next_frame(0.02) is None  # nothing yet: a poll timeout, not a broken socket
        assert cl.connected
        a = cl.next_frame(3.0)
        assert a is not None and a.pixels.shape == (fake.fb_h, fake.fb_w, 3)
        assert cl.next_frame(3.0) is not None
        assert cl.next_frame(3.0) is None  # the "stopped" push
        assert cl.status()["installed"] is True  # same connection, still in sync
        assert cl.generation == 1
    finally:
        cl.close()


def test_grabber_never_returns_a_stale_frame_when_capture_stalls(rs, fake, window):
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(fake.endpoint()), window=window)
    try:
        geo = window.geometry()
        g.grab(geo.content_pt)
        fake.stalled = True  # same connection, no newer frame: the old one must not come back
        with pytest.raises(ModFrameError) as ei:
            g.grab(geo.content_pt)
        assert ei.value.code == "timeout"
        assert all(r["args"].get("max_age_ms") != -1 for r in fake.requests if r["op"] == "frame.get")
    finally:
        g.close()


def test_grabs_skip_frames_captured_before_the_floor_the_body_set(rs):
    """Cloud machine 2026-10-22 (software renderer): a fresh frame captured before the last turn reached the
    client showed the old facing; after its input the body sets a capture-time floor that every grab honours."""
    from rsg.shell.mod_frames import ModFrame

    class Clock:
        generation = 1
        hello = {"fb": [8, 8]}

        def __init__(self) -> None:
            self.wall, self.gets = 1000.0, 0

        def get(self, region: Any = None, **kw: Any) -> ModFrame:
            self.gets += 1
            self.wall += 30.0  # a frame captured every 30 ms
            return ModFrame({"seq": self.gets, "wall_ms": self.wall, "fb": [8, 8]}, np.zeros((8, 8, 3), np.uint8))

    cl = Clock()
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=cl)
    g.grab((0.0, 0.0, 0.0, 0.0))
    assert cl.gets == 1  # no floor: the first fresh frame
    cap = ScreenCapture.__new__(ScreenCapture)
    cap.grabber = g
    cap.frames_not_before(1100.0)
    g.grab((0.0, 0.0, 0.0, 0.0))
    assert g.last.header["wall_ms"] == 1120.0 and g.after_waits == 2, (g.last.header, g.after_waits)
    g.grab_gui(1)
    assert cl.gets == 5 and g.after_waits == 2  # past the floor already: one frame


def test_region_rounding_is_clamped_to_the_framebuffer(rs, fake, window):
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(fake.endpoint()), window=window)
    try:
        geo = window.geometry()
        g.grab(geo.content_pt)  # the mod reported fb = size_px
        x, y, cw, ch = geo.content_pt
        r = g.region_fb((x + cw - 10.3, y + ch - 10.3, 10.6, 10.6))
        fw, fh = geo.size_px
        assert r is not None and r[0] + r[2] == fw and r[1] + r[3] == fh
        px = g.grab((x + cw - 10.3, y + ch - 10.3, 10.6, 10.6))
        assert px.shape[:2] == (r[3], r[2])
    finally:
        g.close()


# -- grabber: Retina mapping, evidence meta ---------------------------------------------------------------------------


def test_full_content_region_is_the_full_framebuffer_on_retina(rs, fake, window):
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(fake.endpoint()), window=window)
    try:
        geo = window.geometry()
        assert g.region_fb(geo.content_pt) is None
        px = g.grab(geo.content_pt)
        assert (px.shape[1], px.shape[0]) == geo.size_px  # the window image's size: 2 px per point
        x, y, _, _ = geo.content_pt
        assert g.region_fb((x + 10, y + 5, 40, 20)) == [20, 10, 80, 40]
        sub = g.grab((x + 10, y + 5, 40, 20))
        assert np.array_equal(sub, fake.image[10:50, 20:100])
        assert "after_seq" not in fake.requests[0]["args"]  # the first grab takes the latest frame
        assert fake.requests[-1]["args"]["after_seq"] == fake.seq - 1  # every later grab a newer one
        from rsg.shell.mod_frames import MAX_AGE_MS

        assert fake.requests[-1]["args"]["max_age_ms"] == MAX_AGE_MS == 400  # ~2 frames of a 9 fps software render
        with pytest.raises(ValueError):
            g.region_fb((x - 5, y, 10, 10))
    finally:
        g.close()


def test_screen_capture_records_the_mod_capture_path(rs, fake, window):
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(fake.endpoint()), window=window)
    cap = ScreenCapture(window, g, use_thread=False, meta_providers=[g.frame_meta])
    try:
        fr = cap.grab_sync()
        assert fr.meta["shell.capture_path"] == "mod"
        assert fr.meta["shell.size_mismatch"] is False
        assert fr.meta["mod.frame"] == fake.frame and fr.meta["mod.marker"] == "rsg-practice/frame@1"
        assert fr.meta["mod.repeated"] == 0
    finally:
        cap.close()


def test_ruleset_run_refuses_the_mod_capture_path():
    from rsg.bodies.pixel import _check_capture_path

    _check_capture_path(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR), SimpleNamespace(capture_path="mod"))
    with pytest.raises(RulesetViolation):
        _check_capture_path(Ruleset.ruleset_run(), SimpleNamespace(capture_path="mod"))
    _check_capture_path(Ruleset.ruleset_run(), SimpleNamespace(capture_path="window"))


def test_background_grabber_prefers_the_mod_when_enabled(rs, window, fake):
    from rsg.bodies.pixel import background_grabber

    g = background_grabber(rs, window, endpoint=fake.endpoint())
    assert isinstance(g, ModFrameGrabber)
    off = FrameEndpoint(port=fake.port, token=TOKEN, enabled_in_config=False)
    assert isinstance(background_grabber(rs, window, endpoint=off), WindowImageGrabber)
    teacher = Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER)
    assert isinstance(background_grabber(teacher, window, endpoint=fake.endpoint()), WindowImageGrabber)


def test_capture_path_recorded_by_the_director():
    from rsg.live.director import capture_path_of

    def body(grabber):
        return SimpleNamespace(capture_source=SimpleNamespace(grabber=grabber))

    assert capture_path_of(body(SimpleNamespace(capture_path="mod"))) == "mod"
    assert capture_path_of(body(WindowImageGrabber(None))) == "window"  # type: ignore[arg-type]
    assert capture_path_of(None) is None


def test_background_input_builds_the_mod_grabber_from_the_practice_config(rs, monkeypatch, tmp_path):
    from rsg.live import background as bgmod

    monkeypatch.setenv("RSG_OPERATOR_DIR", str(tmp_path / "operator"))
    view = SimpleNamespace(frame_export_enabled=True, frame_port=47616)
    cfg = SimpleNamespace(mod_config=lambda: view, resolve_token=lambda: TOKEN)
    client = SimpleNamespace(config=cfg, connected=False)
    bg = bgmod.BackgroundInput(rs, client=client)
    assert bg.capture_path == "mod" and bg.frame_endpoint.port == 47616
    assert isinstance(bg.frame_grabber(), ModFrameGrabber)
    view.frame_export_enabled = False
    bg2 = bgmod.BackgroundInput(rs, client=client)
    assert bg2.capture_path == "window" and bg2.frame_grabber() is None


# -- endpoint discovery -----------------------------------------------------------------------------------------------


def test_endpoint_from_the_mod_config(tmp_path):
    assert frame_port(47615) == 47616 and frame_port(47615, 50000) == 50000 and frame_port(65535) == 65534
    cfg = {"dev_mode": True, "oracle": {"enabled": True, "port": 47700, "token": TOKEN}, "frame_export": {"enabled": True}}
    ep = endpoint_from_config(cfg)
    assert ep.port == 47701 and ep.token == TOKEN and ep.enabled_in_config is True
    assert TOKEN not in repr(ep)
    cfg["frame_export"] = {"enabled": True, "port": 47700}  # equal to the oracle port: the mod ignores it
    assert endpoint_from_config(cfg).port == 47701
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "rsg-practice.json").write_text(json.dumps({"dev_mode": True, "oracle": {"enabled": True, "token": TOKEN}}))
    ep = endpoint_from_env({}, game_dir=tmp_path)
    assert ep.port == 47616 and ep.enabled_in_config is False
    assert endpoint_from_env({"RSG_PRACTICE_FRAME_PORT": "50001"}, game_dir=tmp_path).port == 50001


def test_practice_config_view_reads_frame_export(tmp_path):
    from rsg.practice.config import ModConfigView

    p = tmp_path / "rsg-practice.json"
    p.write_text(json.dumps({"dev_mode": True, "oracle": {"enabled": True, "port": 47615, "token": TOKEN}, "frame_export": {"enabled": True}, "autoload_world": "New World"}))
    v = ModConfigView.load(p)
    assert v is not None and v.frame_export_enabled and v.frame_port == 47616 and v.autoload_world == "New World"


# -- bring-up comparison ---------------------------------------------------------------------------------------------


def test_compare_images_match_shift_and_bias():
    rng = np.random.default_rng(3)
    img = rng.integers(0, 256, size=(60, 80, 3), dtype=np.uint8)
    same = compare_images(img, img.copy())
    assert same["verdict"] == "match" and same["mean_abs_diff"] == 0 and same["best_offset_px"] == [0, 0]
    shifted = np.roll(img, 1, axis=1)
    r = compare_images(img, shifted)
    assert r["best_offset_px"] == [1, 0] and r["verdict"] == "differs"
    biased = np.clip(img.astype(int) + 6, 0, 255).astype(np.uint8)
    b = compare_images(img, biased)
    assert b["best_offset_px"] == [0, 0] and all(v > 4 for v in b["bias_bgr"])
    assert compare_images(img, img[:-2])["same_size"] is False


# -- GUI-resolution grabs (the motor fast path) ------------------------------------------------------------------


@pytest.mark.parametrize("fb", [(30, 25), (31, 25), (30, 24)])
def test_grab_gui_matches_gui_grid_including_the_partial_last_row_and_column(rs, fb):
    """The mod rounds regions down to whole blocks; the client's GUI is ceil sized (1744 px at GUI 3 shows
    one pixel row of GUI row 581, where the hotbar ends). grab_gui fetches the partial strips so the
    picture equals rsg.perception.fast.gui_grid of the full frame."""
    from rsg.perception.fast import gui_grid

    srv = FakeFrameServer(fb)
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(srv.endpoint()))
    try:
        g.grab((0, 0, 1, 1))  # learn the framebuffer size (window None: full frame)
        px = g.grab_gui(3)
        want = gui_grid(srv.image, 3)
        assert px.shape == want.shape == (-(-fb[1] // 3), -(-fb[0] // 3), 3)
        assert np.array_equal(px, want)
        gets = [r["args"] for r in srv.requests if r["op"] == "frame.get"]
        assert gets[1]["scale"] == 3 and gets[1]["resample"] == "nearest" and "after_seq" in gets[1]
        n_strips = int(fb[1] % 3 != 0) + int(fb[0] % 3 != 0)
        assert len(gets) == 2 + n_strips
        meta = g.frame_meta()
        assert meta["mod.gui_scale_grab"] == 3
        g.grab((0, 0, 1, 1))
        assert g.frame_meta()["mod.gui_scale_grab"] is None
    finally:
        g.close()
        srv.close()
