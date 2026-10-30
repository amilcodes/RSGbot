"""Claude Code bridge: the harness's `claude` sessions on a machine without a Claude login run on one with it.

The cloud machine (2026-10-22, the user: "can we make a service so it can essentially api this laptop for llm
usage") has no Claude login; the Mac has. ``serve`` (on the Mac) listens on 127.0.0.1 and runs the Mac's ``claude``
for each connection; an ssh reverse tunnel opened from the Mac (``ssh -R 127.0.0.1:P:127.0.0.1:P <cloud>``) makes the
port reachable as 127.0.0.1:P on the cloud machine only, and nothing listens on a public address. There ``client``
stands in for the ``claude`` executable (``~/.local/bin/claude``): it sends its argv and the SDK's environment
variables, then relays stdin, stdout, stderr and the exit code. The Python SDK on the cloud machine is unchanged.

The server runs what the harness runs and nothing else, because anyone with a shell on the cloud machine can reach
the port: a shared token; argv from an allow-list (the stream-json session of
:func:`rsg.llm.claude_code_client.isolated_option_kwargs`: no tools, no settings, permission mode dontAsk, no
session file; plus ``-v`` and ``auth status``); every stdin line checked (user messages and the SDK's own control
requests, never ones that add MCP servers or rewind files); a fresh empty working directory and a clean environment
per session (the subscription login, no API key). ``auth status`` answers only whether the Mac is logged in.

Wire format: the client sends one JSON header line ``{"token", "argv", "env"}`` and then its stdin bytes (EOF as a
half-close); the server sends frames ``kind (1 byte: O stdout, E stderr, X exit) + length (4 bytes) + payload``.

Usage:
  python scripts/claude_bridge.py serve [--port 47710] [--claude PATH] [--log FILE]       (the logged-in machine)
  python scripts/claude_bridge.py client ARGS...                                         (as `claude` elsewhere)
  python scripts/claude_bridge.py token                                                  (print / create the token)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

PORT = 47710
TOKEN_FILE = Path.home() / ".config" / "rsg" / "claude_bridge.token"
LINE_LIMIT = 64 * 1024 * 1024  # a user message carries base64 frames
MAX_RUNNING = 6  # claude processes at once; more sessions wait their turn (live 2026-10-30: a burst of 12 session restarts
# from the two runs started 12 CLIs together, the Mac's load reached 72, and every session open timed out for an hour)

# -- what the server runs ------------------------------------------------------------------------------------------
FIXED = {"--output-format": "stream-json", "--input-format": "stream-json", "--tools": "", "--permission-mode": "dontAsk"}
REQUIRED = ("--output-format", "--input-format", "--tools", "--permission-mode", "--setting-sources=", "--no-session-persistence")
BARE = {"--verbose", "--setting-sources=", "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config"}
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.\-\[\]]{1,63}$")
VALUES: dict[str, Any] = {
    "--system-prompt": None,  # any text
    "--model": MODEL_RE,
    "--fallback-model": MODEL_RE,
    "--thinking": {"adaptive", "disabled", "enabled"},
    "--effort": {"low", "medium", "high", "xhigh", "max"},
    "--max-thinking-tokens": re.compile(r"^\d{1,7}$"),
    "--max-turns": re.compile(r"^\d{1,4}$"),
    "--json-schema": "json",
    "--mcp-config": "sdk_servers",  # in-process SDK servers only: their tools run in the harness, never here
    "--allowedTools": "mcp_tools",
}
TOOL_RE = re.compile(r"^mcp__[A-Za-z0-9_\-]{1,128}$")
SIMPLE = ([("-v",), ("--version",), ("auth", "status"), ("auth", "status", "--json")])
ENV_FORWARD = {
    "CLAUDE_AGENT_SDK_VERSION": re.compile(r"^[0-9A-Za-z.\-+]{1,32}$"),
    "CLAUDE_CODE_SDK_READS_SESSION_STATE": re.compile(r"^[01]$"),
    "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING": re.compile(r"^(true|false)$"),
    "MAX_THINKING_TOKENS": re.compile(r"^\d{1,7}$"),
}
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")
ENV_FIXED = {"CLAUDE_CODE_ENTRYPOINT": "sdk-py", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": "", "DISABLE_AUTOUPDATER": "1"}
LINE_TYPES = {"user", "control_response", "control_cancel_request", "keep_alive"}
CONTROL_SUBTYPES = {"initialize", "interrupt", "get_context_usage", "mcp_status", "set_model", "set_permission_mode", "stop_task"}
INIT_KEYS = {"subtype", "hooks"}
AUTH_KEYS = ("loggedIn", "authMethod", "apiProvider", "subscriptionType")


class Refused(Exception):
    pass


def check_argv(argv: list[str]) -> str:
    """``"simple"`` / ``"auth"`` / ``"session"`` for an allowed argv; Refused otherwise."""
    t = tuple(argv)
    if t in SIMPLE:
        return "auth" if t[:2] == ("auth", "status") else "simple"
    seen: set[str] = set()
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in BARE:
            seen.add(a)
            i += 1
            continue
        if a in FIXED or a in VALUES:
            if i + 1 >= len(argv):
                raise Refused(f"{a} without a value")
            v = argv[i + 1]
            if a in FIXED and v != FIXED[a]:
                raise Refused(f"{a} must be {FIXED[a]!r}")
            rule = VALUES.get(a)
            if rule in ("json", "sdk_servers"):
                try:
                    doc = json.loads(v)
                except ValueError:
                    raise Refused(f"{a} is not JSON") from None
                if rule == "sdk_servers":
                    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
                    if not isinstance(servers, dict) or set(doc) != {"mcpServers"} or any(
                        not isinstance(c, dict) or c.get("type") != "sdk" or set(c) - {"type", "name"} for c in servers.values()
                    ):
                        raise Refused(f"{a} may only name in-process SDK servers")
            elif rule == "mcp_tools":
                if not all(TOOL_RE.match(t) for t in v.split(",")):
                    raise Refused(f"{a} may only name mcp__ tools")
            elif isinstance(rule, set) and v not in rule:
                raise Refused(f"{a} {v!r} is not allowed")
            elif isinstance(rule, re.Pattern) and not rule.match(v):
                raise Refused(f"{a} {v!r} is not allowed")
            seen.add(a)
            i += 2
            continue
        raise Refused(f"argument {a[:40]!r} is not allowed through the bridge")
    missing = [r for r in REQUIRED if r not in seen]
    if missing:
        raise Refused(f"missing {', '.join(missing)}")
    return "session"


def check_line(line: bytes) -> None:
    """One stdin line of a stream-json session: a user message or one of the SDK's control messages."""
    if not line.strip():
        return
    try:
        msg = json.loads(line)
    except ValueError:
        raise Refused("a stdin line is not JSON") from None
    if not isinstance(msg, dict):
        raise Refused("a stdin line is not an object")
    kind = msg.get("type")
    if kind in LINE_TYPES:
        return
    if kind != "control_request":
        raise Refused(f"stdin message type {str(kind)[:40]!r} is not allowed")
    req = msg.get("request") or {}
    sub = req.get("subtype")
    if sub not in CONTROL_SUBTYPES:
        raise Refused(f"control request {str(sub)[:40]!r} is not allowed")
    if sub == "initialize" and (set(req) - INIT_KEYS or not isinstance(req.get("hooks"), (dict, type(None)))):
        raise Refused(f"initialize with {sorted(set(req) - INIT_KEYS)} is not allowed")
    if sub == "set_permission_mode" and req.get("mode") not in ("dontAsk", "default"):
        raise Refused("only the dontAsk / default permission modes are allowed")


def clean_env(sent: dict[str, str]) -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update(ENV_FIXED)
    for k, rule in ENV_FORWARD.items():
        v = sent.get(k)
        if isinstance(v, str) and rule.match(v):
            env[k] = v
    return env


def read_token(create: bool = False) -> str:
    if not TOKEN_FILE.exists():
        if not create:
            raise SystemExit(f"no bridge token at {TOKEN_FILE}")
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(secrets.token_hex(24) + "\n")
        TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


# -- server --------------------------------------------------------------------------------------------------------
def frame(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack(">I", len(payload)) + payload


class Server:
    def __init__(self, claude: str, token: str, log: Path | None, max_running: int = MAX_RUNNING) -> None:
        self.claude, self.token, self.log_path = claude, token, log
        self.n = 0
        self.slots = asyncio.Semaphore(max_running)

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
        slot = False

        async def send(kind: bytes, payload: bytes) -> None:
            writer.write(frame(kind, payload))
            await writer.drain()

        try:
            head = json.loads(await reader.readline())
            if not secrets.compare_digest(str(head.get("token", "")), self.token):
                raise Refused("bad token")
            argv = [str(a) for a in head.get("argv", [])]
            mode = check_argv(argv)
            model = argv[argv.index("--model") + 1] if "--model" in argv else "-"
            self.log(f"#{sid} {mode} {' '.join(argv) if mode != 'session' else 'model=' + model}")
            if self.slots.locked():
                self.log(f"#{sid} waits for a free slot")
            await self.slots.acquire()
            slot = True
            work = tempfile.mkdtemp(prefix="claude-bridge-")
            proc = await asyncio.create_subprocess_exec(
                self.claude, *argv, cwd=work, env=clean_env(head.get("env") or {}),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=LINE_LIMIT,
            )
            if mode == "auth":
                out, err = await proc.communicate()
                try:
                    data = json.loads(out)
                    out = json.dumps({k: data.get(k) for k in AUTH_KEYS if k in data}).encode()
                except ValueError:
                    out = b""
                await send(b"O", out)
                await send(b"X", str(proc.returncode).encode())
                return

            async def pump_in() -> None:
                assert proc is not None and proc.stdin is not None
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    if mode == "session":
                        check_line(line)
                    proc.stdin.write(line)
                    await proc.stdin.drain()
                proc.stdin.close()

            async def pump_out(stream: asyncio.StreamReader, kind: bytes) -> None:
                while True:
                    chunk = await stream.read(65536)
                    if not chunk:
                        return
                    await send(kind, chunk)

            tin = asyncio.create_task(pump_in())
            outs = asyncio.gather(pump_out(proc.stdout, b"O"), pump_out(proc.stderr, b"E"))  # type: ignore[arg-type]
            done, _ = await asyncio.wait({tin, asyncio.ensure_future(outs)}, return_when=asyncio.FIRST_EXCEPTION)
            for d in done:
                if d.exception() is not None:
                    raise d.exception()  # type: ignore[misc]
            if not outs.done():
                await outs
            code = await proc.wait()
            tin.cancel()
            await send(b"X", str(code).encode())
            self.log(f"#{sid} exit {code} after {time.monotonic() - t0:.0f} s")
        except Refused as exc:
            self.log(f"#{sid} REFUSED: {exc}")
            try:
                await send(b"E", f"claude bridge: refused: {exc}\n".encode())
                await send(b"X", b"3")
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001 - a lost connection or a malformed header ends the session
            self.log(f"#{sid} ended: {type(exc).__name__}: {str(exc)[:160]}")
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            if slot:
                self.slots.release()
            writer.close()


async def serve(port: int, claude: str, log: Path | None) -> None:
    srv = Server(claude, read_token(create=True), log)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", port, limit=LINE_LIMIT)
    srv.log(f"listening on 127.0.0.1:{port}, claude = {claude}")
    async with server:
        await server.serve_forever()


# -- client --------------------------------------------------------------------------------------------------------
def client(argv: list[str]) -> int:
    addr = os.environ.get("RSG_CLAUDE_BRIDGE", f"127.0.0.1:{PORT}")
    host, _, port = addr.rpartition(":")
    try:
        sock = socket.create_connection((host or "127.0.0.1", int(port)), timeout=15)
    except OSError as exc:
        sys.stderr.write(f"claude bridge: cannot reach {addr} ({exc}); is the tunnel from the logged-in machine up?\n")
        return 1
    sock.settimeout(None)
    env = {k: os.environ[k] for k in ENV_FORWARD if k in os.environ}
    sock.sendall((json.dumps({"token": read_token(), "argv": argv, "env": env}) + "\n").encode())

    def pump_stdin() -> None:
        try:
            while True:
                chunk = sys.stdin.buffer.read1(65536) if hasattr(sys.stdin.buffer, "read1") else sys.stdin.buffer.read(65536)
                if not chunk:
                    break
                sock.sendall(chunk)
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    threading.Thread(target=pump_stdin, daemon=True).start()
    f = sock.makefile("rb")
    while True:
        head = f.read(5)
        if len(head) < 5:
            sys.stderr.write("claude bridge: the connection to the logged-in machine was lost\n")
            return 1
        kind, n = head[:1], struct.unpack(">I", head[1:])[0]
        payload = f.read(n)
        if kind == b"X":
            return int(payload or b"1")
        out = sys.stdout.buffer if kind == b"O" else sys.stderr.buffer
        out.write(payload)
        out.flush()


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "client":
        code = client(sys.argv[2:])
        sys.stdout.flush()
        sys.stderr.flush()
        # not a normal exit: the stdin thread may be blocked in a read holding the buffer's lock, and the interpreter's
        # shutdown then aborts (SIGABRT, "could not acquire lock for <stdin>"), which the SDK reports as exit -6
        os._exit(code)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=("serve", "token"))
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--claude", default=None, help="the logged-in claude executable (default: claude on PATH)")
    ap.add_argument("--log", type=Path, default=None)
    a = ap.parse_args()
    if a.cmd == "token":
        print(read_token(create=True))
        return 0
    claude = a.claude or shutil.which("claude")
    if not claude:
        raise SystemExit("no claude executable on PATH (pass --claude)")
    asyncio.run(serve(a.port, claude, a.log))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
