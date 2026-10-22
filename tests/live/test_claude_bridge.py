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
