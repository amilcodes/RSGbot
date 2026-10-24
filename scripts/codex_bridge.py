"""Codex bridge: the harness's `codex` sessions on a machine without a Codex login run on one with it.

The same arrangement as scripts/claude_bridge.py (the user 2026-10-23: "swap to ... sol ... due to claude usage limits
getting a bit tight"; the cloud machine has no Codex login, the Mac has): ``serve`` on the Mac listens on 127.0.0.1
and runs the Mac's ``codex`` for each connection; an ssh reverse tunnel opened from the Mac makes the port 127.0.0.1:P
on the cloud machine only. There ``client`` stands in for the ``codex`` executable (``~/.local/bin/codex``).

``codex exec`` takes its files by path (the output schema, the images) and its prompt on stdin, so the client sends
them with the argv: one JSON header line ``{"token", "argv", "files": [base64], "stdin": base64}``, where each file
argument in argv is replaced by ``@F<n>`` and the working directory by ``@WORK``. The server writes the files into a
fresh empty directory, puts their paths back and runs codex there; it answers with the claude bridge's frames
(``kind (O stdout, E stderr, X exit) + length + payload``).

The server runs what rsg/llm/codex_session.py runs and nothing else (anyone with a shell on the cloud machine can
reach the port): the shared claude bridge token; ``exec`` (a new thread: read-only sandbox, working directory @WORK)
or ``exec resume <thread>``, with only the session's own options (model, reasoning effort, the default service tier,
the JSON output schema, images, browser / computer use / apps disabled), the prompt on stdin (``-``); plus
``--version``. A clean environment: the ChatGPT login, no API key.

Usage:
  python scripts/codex_bridge.py serve [--port 47711] [--codex PATH] [--log FILE]       (the logged-in machine)
  python scripts/codex_bridge.py client ARGS...                                       (as `codex` elsewhere)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location("claude_bridge", Path(__file__).resolve().with_name("claude_bridge.py"))
cb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cb)  # type: ignore[union-attr]
Refused, frame, read_token = cb.Refused, cb.frame, cb.read_token

PORT = 47711
LINE_LIMIT = 64 * 1024 * 1024  # the header carries the step's images
HEARTBEAT_S = 20.0  # an empty stderr frame while codex runs: a write is the only way to see a client that left
MAX_S = 900.0  # hard cap on one codex run (the harness's step timeout is 400 s)
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,63}$")
THREAD_RE = re.compile(r"^[0-9a-fA-F][0-9a-fA-F\-]{7,63}$")
FILE_RE = re.compile(r"^@F\d{1,3}$")
CONFIGS = re.compile(r"^(model_reasoning_effort=(low|medium|high|xhigh|max|ultra)|service_tier=default)$")
DISABLE = {"browser_use", "computer_use", "apps"}
BARE = {"--json", "--skip-git-repo-check"}
FILE_FLAGS = ("--output-schema", "--image")
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")
ENV_FIXED = {"OPENAI_API_KEY": "", "CODEX_API_KEY": ""}


def check_argv(argv: list[str]) -> str:
    """``"simple"`` (--version) or ``"exec"`` for an allowed argv; Refused otherwise."""
    if argv == ["--version"]:
        return "simple"
    if not argv or argv[0] != "exec":
        raise Refused("only `codex exec` runs through the bridge")
    i, resume = 1, False
    if len(argv) > 2 and argv[1] == "resume":
        if not THREAD_RE.match(argv[2]):
            raise Refused("resume needs a thread id")
        i, resume = 3, True
    if argv[-1] != "-":
        raise Refused("the prompt must come on stdin (`-`)")
    seen: dict[str, list[str]] = {}
    body = argv[i:-1]
    j = 0
    while j < len(body):
        a = body[j]
        if a in BARE:
            seen.setdefault(a, []).append("")
            j += 1
            continue
        if j + 1 >= len(body):
            raise Refused(f"{a[:40]!r} without a value")
        v = body[j + 1]
        ok = ((a == "-m" and MODEL_RE.match(v)) or (a == "-c" and CONFIGS.match(v)) or (a == "--disable" and v in DISABLE)
              or (a in FILE_FLAGS and FILE_RE.match(v)) or (a == "--sandbox" and v == "read-only" and not resume)
              or (a == "-C" and v == "@WORK" and not resume))
        if not ok:
            raise Refused(f"argument {a[:40]!r} {v[:40]!r} is not allowed through the bridge")
        seen.setdefault(a, []).append(v)
        j += 2
    if set(seen.get("--disable", [])) != DISABLE:
        raise Refused("browser use, computer use and apps must be disabled")
    if "--output-schema" not in seen or "-m" not in seen or "--json" not in seen:
        raise Refused("missing the output schema, the model or --json")
    if not resume and (seen.get("--sandbox") != ["read-only"] or seen.get("-C") != ["@WORK"]):
        raise Refused("a new thread runs read-only in the bridge's own directory")
    return "exec"


def place(argv: list[str], files: list[bytes], work: Path) -> list[str]:
    """argv with @F<n> / @WORK replaced by the files written into ``work`` and ``work`` itself."""
    out = []
    for k, a in enumerate(argv):
        if FILE_RE.match(a) and k > 0 and argv[k - 1] in FILE_FLAGS:
            n = int(a[2:])
            if n >= len(files):
                raise Refused(f"{a} names no file")
            ext = ".json" if argv[k - 1] == "--output-schema" else (".png" if files[n][:4] == b"\x89PNG" else ".jpg")
            p = work / f"f{n:03d}{ext}"
            p.write_bytes(files[n])
            out.append(str(p))
        elif a == "@WORK":
            out.append(str(work))
        else:
            out.append(a)
    return out


def clean_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update(ENV_FIXED)
    return env


# -- server --------------------------------------------------------------------------------------------------------
class Server:
    def __init__(self, codex: str, token: str, log: Path | None, *, heartbeat_s: float = HEARTBEAT_S, max_s: float = MAX_S) -> None:
        self.codex, self.token, self.log_path = codex, token, log
        self.heartbeat_s, self.max_s = heartbeat_s, max_s
        self.n = 0

    def log(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        if self.log_path is None:
            print(line, flush=True)
            return
        with open(self.log_path, "a") as f:
            f.write(line + "\n")

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.n += 1
        sid = self.n
        t0 = time.monotonic()
        proc: asyncio.subprocess.Process | None = None
        work: Path | None = None

        async def send(kind: bytes, payload: bytes) -> None:
            writer.write(frame(kind, payload))
            await writer.drain()

        try:
            head = json.loads(await reader.readline())
            if not secrets.compare_digest(str(head.get("token", "")), self.token):
                raise Refused("bad token")
            argv = [str(a) for a in head.get("argv", [])]
            mode = check_argv(argv)
            files = [base64.b64decode(f) for f in head.get("files") or []]
            work = Path(tempfile.mkdtemp(prefix="codex-bridge-"))
            run = place(argv, files, work)
            model = argv[argv.index("-m") + 1] if "-m" in argv else "-"
            self.log(f"#{sid} {mode} {'resume' if 'resume' in argv[:2] else 'new'} model={model} files={len(files)}")
            proc = await asyncio.create_subprocess_exec(
                self.codex, *run, cwd=str(work), env=clean_env(),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=LINE_LIMIT,
            )
            # the client half-closes after the header, so a client that gave up (the harness's step timeout) is only
            # seen on a write: an empty E frame every HEARTBEAT_S, and a hard cap. Live 2026-10-24: a Mac network blip
            # left codex waiting on a dead stream; nothing killed it (one ran 68 min after its client had gone)
            comm = asyncio.ensure_future(proc.communicate(base64.b64decode(head.get("stdin") or "")))
            try:
                while not (await asyncio.wait({comm}, timeout=self.heartbeat_s))[0]:
                    if time.monotonic() - t0 > self.max_s:
                        raise TimeoutError(f"codex still running after {self.max_s:.0f} s")
                    await send(b"E", b"")
            finally:
                if not comm.done():
                    proc.kill()
                    await asyncio.wait({comm})
            out, err = comm.result()
            if err:
                await send(b"E", err)
            if out:
                await send(b"O", out)
            await send(b"X", str(proc.returncode).encode())
            self.log(f"#{sid} exit {proc.returncode} after {time.monotonic() - t0:.0f} s")
        except Refused as exc:
            self.log(f"#{sid} REFUSED: {exc}")
            try:
                await send(b"E", f"codex bridge: refused: {exc}\n".encode())
                await send(b"X", b"3")
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001 - a lost connection or a malformed header ends the session
            self.log(f"#{sid} ended: {type(exc).__name__}: {str(exc)[:160]}")
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)
            writer.close()


async def serve(port: int, codex: str, log: Path | None) -> None:
    srv = Server(codex, read_token(create=True), log)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", port, limit=LINE_LIMIT)
    srv.log(f"listening on 127.0.0.1:{port}, codex = {codex}")
    async with server:
        await server.serve_forever()


# -- client --------------------------------------------------------------------------------------------------------
def pack(argv: list[str], stdin: bytes) -> dict[str, object]:
    """The header for ``argv``: file arguments sent as data (@F<n>), the working directory as @WORK."""
    files: list[str] = []
    sent: list[str] = []
    k = 0
    while k < len(argv):
        a = argv[k]
        if a in FILE_FLAGS and k + 1 < len(argv):
            files.append(base64.b64encode(Path(argv[k + 1]).read_bytes()).decode())
            sent += [a, f"@F{len(files) - 1}"]
            k += 2
        elif a == "-C" and k + 1 < len(argv):
            sent += [a, "@WORK"]
            k += 2
        else:
            sent.append(a)
            k += 1
    return {"argv": sent, "files": files, "stdin": base64.b64encode(stdin).decode()}


def client(argv: list[str]) -> int:
    addr = os.environ.get("RSG_CODEX_BRIDGE", f"127.0.0.1:{PORT}")
    host, _, port = addr.rpartition(":")
    try:
        sock = socket.create_connection((host or "127.0.0.1", int(port)), timeout=15)
    except OSError as exc:
        sys.stderr.write(f"codex bridge: cannot reach {addr} ({exc}); is the tunnel from the logged-in machine up?\n")
        return 1
    sock.settimeout(None)
    stdin = b"" if argv == ["--version"] else sys.stdin.buffer.read()
    head = {"token": read_token(), **pack(argv, stdin)}
    sock.sendall((json.dumps(head) + "\n").encode())
    sock.shutdown(socket.SHUT_WR)
    f = sock.makefile("rb")
    while True:
        h = f.read(5)
        if len(h) < 5:
            sys.stderr.write("codex bridge: the connection to the logged-in machine was lost\n")
            return 1
        kind, n = h[:1], struct.unpack(">I", h[1:])[0]
        payload = f.read(n)
        if kind == b"X":
            return int(payload or b"1")
        out = sys.stdout.buffer if kind == b"O" else sys.stderr.buffer
        out.write(payload)
        out.flush()


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "client":
        return client(sys.argv[2:])
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=("serve",))
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--codex", default=None, help="the logged-in codex executable (default: codex on PATH)")
    ap.add_argument("--log", type=Path, default=None)
    a = ap.parse_args()
    codex = a.codex or shutil.which("codex")
    if not codex:
        raise SystemExit("no codex executable on PATH (pass --codex)")
    asyncio.run(serve(a.port, codex, a.log))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
