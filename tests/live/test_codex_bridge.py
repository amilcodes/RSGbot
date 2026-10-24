"""scripts/codex_bridge.py: the cloud machine's `codex` runs on the Mac's ChatGPT login (2026-10-23, the user: swap the
pilot to Sol). Anyone with a shell there can reach the tunnelled port, so the server runs the harness's read-only
`codex exec` and nothing else; files and the prompt travel with the call."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import socket
import struct
import sys
from pathlib import Path

import pytest

from rsg.llm.codex_session import CodexSession, CodexSessionProvider

_spec = importlib.util.spec_from_file_location("codex_bridge", Path(__file__).resolve().parents[2] / "scripts" / "codex_bridge.py")
xb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(xb)  # type: ignore[union-attr]


def _session_argv(tmp_path: Path, resume: bool) -> list[str]:
    """What rsg/llm/codex_session.py runs (its own _args), as the client receives it."""
    prov = CodexSessionProvider(model="gpt-6-sol", effort="xhigh", cli="codex", workdir=tmp_path)
    s = CodexSession(prov, "SYS", {"type": "object"}, name="t")
    img = s.dir / "t0001_00.jpg"
    img.write_bytes(b"\xff\xd8jpeg")
    if resume:
        s.thread_id = "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
    return s._args([img])[1:]  # without the executable


def test_the_sessions_new_and_resumed_calls_pass(tmp_path):
    for resume in (False, True):
        argv = _session_argv(tmp_path, resume)
        head = xb.pack(argv, b"prompt")
        assert xb.check_argv(head["argv"]) == "exec", head["argv"]
        assert len(head["files"]) == 2 and "@F0" in head["argv"] and "@F1" in head["argv"]
    assert xb.check_argv(["--version"]) == "simple"


@pytest.mark.parametrize("edit", [
    lambda a: [*a[:-1], "--dangerously-bypass-approvals-and-sandbox", "-"],
    lambda a: [x if x != "read-only" else "danger-full-access" for x in a],
    lambda a: [x if x != "apps" else "plugins" for x in a],  # apps left enabled
    lambda a: [*a[:-1], "-c", "sandbox_mode=danger-full-access", "-"],
    lambda a: a[:-1] + ["do something"],  # a prompt in argv instead of stdin
    lambda a: ["login"],
    lambda a: ["exec", "resume", "--last", *a[1:]],
    lambda a: [x if x != "@WORK" else "/" for x in a],
])
def test_anything_else_is_refused(tmp_path, edit):
    argv = xb.pack(_session_argv(tmp_path, False), b"")["argv"]
    with pytest.raises(xb.Refused):
        xb.check_argv(edit(argv))


def test_files_are_written_into_the_work_directory(tmp_path):
    argv = _session_argv(tmp_path, False)
    head = xb.pack(argv, b"")
    work = tmp_path / "work"
    work.mkdir()
    run = xb.place(head["argv"], [base64.b64decode(f) for f in head["files"]], work)
    schema = run[run.index("--output-schema") + 1]
    image = run[run.index("--image") + 1]
    assert json.loads(Path(schema).read_text()) == {"type": "object"} and Path(image).read_bytes() == b"\xff\xd8jpeg"
    assert run[run.index("-C") + 1] == str(work) and Path(schema).parent == work


async def test_a_call_runs_through_the_server_with_its_files_and_prompt(tmp_path, monkeypatch):
    body = tmp_path / "fake_codex.py"
    fake = tmp_path / "codex"
    fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{body}" "$@"\n')  # the venv path has spaces: no shebang to it
    body.write_text(
        "import json, sys, pathlib\n"
        "a = sys.argv[1:]\n"
        "s = pathlib.Path(a[a.index('--output-schema') + 1]).read_text()\n"
        "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps({'prompt': sys.stdin.read(), 'schema': s})}}))\n"
    )
    fake.chmod(0o755)
    monkeypatch.setattr(xb, "read_token", lambda create=False: "tok")
    srv = xb.Server(str(fake), "tok", None)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", 0, limit=xb.LINE_LIMIT)
    port = server.sockets[0].getsockname()[1]
    head = {"token": "tok", **xb.pack(_session_argv(tmp_path, False), "the step".encode())}

    def call() -> tuple[bytes, int]:
        sock = socket.create_connection(("127.0.0.1", port))
        sock.sendall((json.dumps(head) + "\n").encode())
        sock.shutdown(socket.SHUT_WR)
        f = sock.makefile("rb")
        out = b""
        while True:
            h = f.read(5)
            kind, n = h[:1], struct.unpack(">I", h[1:])[0]
            payload = f.read(n)
            if kind == b"X":
                return out, int(payload)
            if kind == b"O":
                out += payload

    async with server:
        out, code = await asyncio.to_thread(call)
    msg = json.loads(json.loads(out.decode().splitlines()[0])["item"]["text"])
    assert code == 0 and msg["prompt"] == "the step" and json.loads(msg["schema"]) == {"type": "object"}


def _slow_codex(tmp_path: Path, sleep_s: float) -> Path:
    """A codex that records its pid, sleeps, then answers (a stream stalled by a network blip)."""
    body = tmp_path / "slow_codex.py"
    fake = tmp_path / "codex"
    fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{body}" "$@"\n')
    body.write_text(
        "import os, sys, time, pathlib\n"
        f"pathlib.Path({str(tmp_path / 'pid')!r}).write_text(str(os.getpid()))\n"
        "sys.stdin.read()\n"
        f"time.sleep({sleep_s})\n"
        "print('{}')\n"
    )
    fake.chmod(0o755)
    return fake


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_heartbeats_keep_a_slow_call_readable(tmp_path):
    """Empty E frames while codex runs: the client writes nothing for them and still gets the answer."""
    srv = xb.Server(str(_slow_codex(tmp_path, 0.6)), "tok", None, heartbeat_s=0.1)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", 0, limit=xb.LINE_LIMIT)
    port = server.sockets[0].getsockname()[1]
    head = {"token": "tok", **xb.pack(_session_argv(tmp_path, False), b"x")}

    def call() -> tuple[list[bytes], bytes, int]:
        sock = socket.create_connection(("127.0.0.1", port))
        sock.sendall((json.dumps(head) + "\n").encode())
        sock.shutdown(socket.SHUT_WR)
        f = sock.makefile("rb")
        errs, out = [], b""
        while True:
            h = f.read(5)
            kind, n = h[:1], struct.unpack(">I", h[1:])[0]
            payload = f.read(n)
            if kind == b"X":
                return errs, out, int(payload)
            if kind == b"E":
                errs.append(payload)
            elif kind == b"O":
                out += payload

    async with server:
        errs, out, code = await asyncio.to_thread(call)
    assert code == 0 and out.strip() == b"{}" and len(errs) >= 2 and set(errs) == {b""}


async def test_a_client_that_left_gets_its_codex_killed(tmp_path):
    """Live 2026-10-24: the harness gave up at 400 s, the stalled codex ran on for an hour. A write now finds the
    closed connection and the server kills the run."""
    srv = xb.Server(str(_slow_codex(tmp_path, 60)), "tok", None, heartbeat_s=0.05)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", 0, limit=xb.LINE_LIMIT)
    port = server.sockets[0].getsockname()[1]
    head = {"token": "tok", **xb.pack(_session_argv(tmp_path, False), b"x")}
    async with server:
        sock = socket.create_connection(("127.0.0.1", port))
        sock.sendall((json.dumps(head) + "\n").encode())
        sock.shutdown(socket.SHUT_WR)
        for _ in range(100):
            if (tmp_path / "pid").exists():
                break
            await asyncio.sleep(0.05)
        pid = int((tmp_path / "pid").read_text())
        sock.close()
        for _ in range(100):
            if not _alive(pid):
                break
            await asyncio.sleep(0.05)
    assert not _alive(pid)


async def test_a_run_past_the_cap_is_killed(tmp_path):
    srv = xb.Server(str(_slow_codex(tmp_path, 60)), "tok", None, heartbeat_s=0.05, max_s=0.5)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", 0, limit=xb.LINE_LIMIT)
    port = server.sockets[0].getsockname()[1]
    head = {"token": "tok", **xb.pack(_session_argv(tmp_path, False), b"x")}

    def call() -> bytes:
        sock = socket.create_connection(("127.0.0.1", port))
        sock.sendall((json.dumps(head) + "\n").encode())
        sock.shutdown(socket.SHUT_WR)
        return sock.makefile("rb").read()  # until the server closes

    async with server:
        await asyncio.wait_for(asyncio.to_thread(call), timeout=10)
    pid = int((tmp_path / "pid").read_text())
    assert not _alive(pid)
