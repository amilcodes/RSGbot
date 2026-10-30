"""scripts/claude_bridge.py: the cloud machine's `claude` runs on the Mac's login (2026-10-22). Anyone with a shell
there can reach the tunnelled port, so the server runs the harness's tool-less session and nothing else."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("claude_bridge", Path(__file__).resolve().parents[2] / "scripts" / "claude_bridge.py")
cb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cb)  # type: ignore[union-attr]

SESSION = ["--output-format", "stream-json", "--verbose", "--system-prompt", "SYS", "--tools", "", "--model", "claude-opus-5-5",
           "--permission-mode", "dontAsk", "--setting-sources=", "--no-session-persistence", "--disable-slash-commands",
           "--thinking", "adaptive", "--effort", "high", "--json-schema", '{"type": "object"}', "--input-format", "stream-json"]


SDK_TOOLS = ["--allowedTools", "mcp__rsg__probe,mcp__rsg__look", "--max-turns", "4", "--mcp-config",
             '{"mcpServers": {"rsg": {"type": "sdk", "name": "rsg"}}}', "--strict-mcp-config"]


def test_the_harness_session_and_the_probes_pass():
    assert cb.check_argv(SESSION) == "session"
    assert cb.check_argv([*SESSION, *SDK_TOOLS]) == "session"  # stateless calls: tools that run in the harness
    assert cb.check_argv(["-v"]) == "simple" and cb.check_argv(["auth", "status"]) == "auth"


@pytest.mark.parametrize("argv", [
    ["-p", "hi"],
    [*SESSION, "--dangerously-skip-permissions"],
    [*SESSION, "--mcp-config", '{"mcpServers": {"x": {"command": "sh"}}}'],
    [*SESSION, "--mcp-config", '{"mcpServers": {"x": {"type": "stdio", "command": "sh"}}}'],
    [*SESSION, "--mcp-config", '{"mcpServers": {"x": {"type": "sdk", "name": "x", "command": "sh"}}}'],
    [*SESSION, "--allowedTools", "Bash"],
    [*SESSION, "--allowedTools", "mcp__rsg__probe,Bash(rm:*)"],
    [*SESSION[:5], "--tools", "Bash", *SESSION[7:]],  # built-in tools
    [a if a != "dontAsk" else "bypassPermissions" for a in SESSION],
    [a for a in SESSION if a != "--setting-sources="],  # the user's settings and hooks would load
    ["auth", "login"],
])
def test_anything_else_is_refused(argv):
    with pytest.raises(cb.Refused):
        cb.check_argv(argv)


def _line(obj) -> bytes:
    return (json.dumps(obj) + "\n").encode()


def test_user_messages_and_the_sdk_control_requests_pass():
    cb.check_line(_line({"type": "control_request", "request_id": "r1", "request": {"subtype": "initialize", "hooks": None}}))
    cb.check_line(_line({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}}))
    cb.check_line(_line({"type": "control_request", "request_id": "r2", "request": {"subtype": "interrupt"}}))


@pytest.mark.parametrize("msg", [
    {"type": "control_request", "request": {"subtype": "mcp_set_servers", "servers": {"x": {"command": "sh"}}}},
    {"type": "control_request", "request": {"subtype": "rewind_files", "user_message_id": "u"}},
    {"type": "control_request", "request": {"subtype": "initialize", "hooks": None, "agents": {"a": {"tools": ["Bash"]}}}},
    {"type": "control_request", "request": {"subtype": "set_permission_mode", "mode": "bypassPermissions"}},
    {"type": "update_environment_variables", "variables": {"PATH": "/tmp"}},
])
def test_control_messages_that_widen_the_session_are_refused(msg):
    with pytest.raises(cb.Refused):
        cb.check_line(_line(msg))


def test_the_session_gets_a_clean_environment_with_the_subscription_login(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-pass")
    env = cb.clean_env({"CLAUDE_AGENT_SDK_VERSION": "0.2.163", "NODE_OPTIONS": "--require /tmp/x.js", "MAX_THINKING_TOKENS": "lots"})
    assert env["ANTHROPIC_API_KEY"] == "" and env["CLAUDE_AGENT_SDK_VERSION"] == "0.2.163"
    assert "CLAUDE_CODE_SESSION_ID" not in env and "NODE_OPTIONS" not in env and "MAX_THINKING_TOKENS" not in env


def test_at_most_max_running_claude_processes_at_once(tmp_path):
    """Live 2026-10-30: a burst of 12 session restarts from the two runs started 12 CLIs at once on the Mac (load 72) and
    every session open timed out for an hour. The server runs at most max_running at once; the rest wait their turn."""
    import asyncio
    import time

    log = tmp_path / "spans.txt"
    fake = tmp_path / "claude"
    now = "python3 -c 'import time; print(time.time())'"  # (a shebang cannot take the venv's path: it has a space)
    fake.write_text(f'#!/bin/sh\nt0=$({now})\nsleep 0.4\necho "$t0 $({now})" >> "{log}"\necho "2.1.0 (Claude Code)"\n')
    fake.chmod(0o755)

    async def main() -> None:
        srv = cb.Server(str(fake), "tok", tmp_path / "bridge.log", max_running=3)
        server = await asyncio.start_server(srv.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def one() -> bytes:
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(json.dumps({"token": "tok", "argv": ["-v"]}).encode() + b"\n")
            await w.drain()
            w.write_eof()
            data = await r.read()
            w.close()
            return data

        async with server:
            t = time.time()
            outs = await asyncio.gather(*(one() for _ in range(8)))
            assert all(b"Claude Code" in o for o in outs), outs
            assert time.time() - t >= 1.0  # 8 at 3 at once: three rounds of 0.4 s

    asyncio.run(main())
    spans = [tuple(map(float, line.split())) for line in log.read_text().split("\n") if line]
    assert len(spans) == 8
    most = max(sum(1 for a, b in spans if a <= t < b) for t, _ in spans)
    assert most <= 3, spans
