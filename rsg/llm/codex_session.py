"""Direct v2's persistent session through the OpenAI Codex CLI on the user's ChatGPT login (``codex exec``).

The same contract as :class:`rsg.llm.claude_session.SessionActor` (``turn(content, timeout_s) -> TurnResult``,
``close()``), so Direct v2 can be decided by an OpenAI model (the user 2026-10-11: "chatgpt ... sol ... through my
pro account on this same pc"). One Codex thread per session: the first turn is ``codex exec`` with the system prompt
in front of the step, every later turn ``codex exec resume <thread>``. Images go as files (``--image``) in the order
their labels appear in the text; the answer is held to the Direct v2 JSON schema (``--output-schema``).

Codex is a coding agent with tools: every call runs in a read-only sandbox in its own empty directory, with browser,
computer use and apps disabled, and the prompt says to answer only with the JSON object.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from .base import TokenUsage
from .claude_session import TurnResult

log = logging.getLogger("rsg.llm.codex_session")

DISABLED_FEATURES = ("browser_use", "computer_use", "apps")
NO_TOOLS_NOTE = (
    "\n\nYou are called through the Codex CLI only to make decisions for this game: never run commands, read files or use "
    "any tool. Answer every turn with exactly one JSON object that matches the output schema, nothing else. Images for a "
    "turn are attached in the order their labels appear in the text."
)


class CodexSession:
    """One Codex thread (a Direct v2 chapter)."""

    def __init__(self, provider: "CodexSessionProvider", system: str, schema: Mapping[str, Any], *, name: str) -> None:
        self.provider = provider
        self.system = system
        self.name = name
        self.model = provider.model
        self.dir = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=provider.workdir))
        self.schema_path = self.dir / "schema.json"
        self.schema_path.write_text(json.dumps(schema), encoding="utf-8")
        self.thread_id: str | None = None
        self.turns = 0
        self.connect_s = 0.0
        self.stderr: list[str] = []
        self.closed = False
        self._cum = (0, 0, 0)  # Codex reports usage as the thread's running totals: (input, cached, output) so far

    def _args(self, images: list[Path]) -> list[str]:
        p = self.provider
        common = ["--json", "--skip-git-repo-check", "-m", p.model, "-c", f"model_reasoning_effort={p.effort}", "-c", "service_tier=default", "--output-schema", str(self.schema_path)]
        for f in DISABLED_FEATURES:
            common += ["--disable", f]
        for im in images:
            common += ["--image", str(im)]
        if self.thread_id is None:
            return [p.cli, "exec", "--sandbox", "read-only", "-C", str(self.dir), *common, "-"]
        return [p.cli, "exec", "resume", self.thread_id, *common, "-"]

    def _prompt(self, content: list[dict[str, Any]]) -> tuple[str, list[Path]]:
        texts: list[str] = []
        images: list[Path] = []
        for part in content:
            if part.get("type") == "image":
                src = part.get("source") or {}
                data = src.get("data")
                if not data:
                    continue
                ext = "png" if "png" in str(src.get("media_type", "")) else "jpg"
                path = self.dir / f"t{self.turns:04d}_{len(images):02d}.{ext}"
                path.write_bytes(base64.b64decode(data))
                images.append(path)
                texts.append(f"[image {len(images)}]")
            elif part.get("type") == "text":
                texts.append(str(part.get("text", "")))
        body = "\n\n".join(t for t in texts if t)
        if self.thread_id is None:
            body = self.system + NO_TOOLS_NOTE + "\n\n=====\n\n" + body
        return body, images

    async def turn(self, content: list[dict[str, Any]], timeout_s: float) -> TurnResult:
        if self.closed:
            return TurnResult(ok=False, error="closed", detail="session closed", model=self.model)
        self.turns += 1
        prompt, images = self._prompt(content)
        t0 = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(*self._args(images), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=str(self.dir))
        except OSError as exc:
            return TurnResult(ok=False, error="crash", detail=f"codex did not start: {exc}", model=self.model, turn_no=self.turns)
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=timeout_s)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return TurnResult(ok=False, error="timeout", detail=f"codex turn over {timeout_s:.0f}s", latency_s=time.monotonic() - t0, model=self.model, session_id=self.thread_id, turn_no=self.turns)
        latency = time.monotonic() - t0
        if err:
            self.stderr.append(err.decode("utf-8", "replace")[-2000:])
        return self._parse(out.decode("utf-8", "replace"), proc.returncode, latency)

    def _parse(self, stdout: str, rc: int | None, latency: float) -> TurnResult:
        text: str | None = None
        usage = TokenUsage()
        failure = ""
        for line in stdout.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            t = e.get("type")
            item = e.get("item") or {}
            if t == "thread.started" and e.get("thread_id"):
                self.thread_id = str(e["thread_id"])
            elif t == "item.completed" and item.get("type") == "agent_message":
                text = item.get("text")
            elif t == "turn.completed":
                # running totals for the whole thread (live 2026-10-11: 31k, 65k, 102k ... inside one thread, steps of the
                # context size): this turn = the difference, so Direct v2 sees the real context and does not restart early
                u = e.get("usage") or {}
                cum = (int(u.get("input_tokens") or 0), int(u.get("cached_input_tokens") or 0), int(u.get("output_tokens") or 0))
                prev = self._cum if all(c >= p for c, p in zip(cum, self._cum)) else (0, 0, 0)
                self._cum = cum
                inp, cached, out = (c - p for c, p in zip(cum, prev))
                usage = TokenUsage(input_tokens=max(0, inp - cached), output_tokens=out, cache_read_tokens=cached)
            elif t in ("turn.failed", "error"):
                err = e.get("error") if isinstance(e.get("error"), dict) else {}
                failure = str(err.get("message") or e.get("message") or t)
        base = {"usage": usage, "latency_s": latency, "session_id": self.thread_id, "model": self.model, "turn_no": self.turns}
        if failure:
            status = 429 if ("usage limit" in failure.lower() or '"status":429' in failure) else None
            return TurnResult(ok=False, error="usage_limit" if status == 429 else "api", detail=failure[:400], api_status=status, **base)
        if text is None:
            return TurnResult(ok=False, error="crash", detail=f"codex exited {rc} without an answer", **base)
        try:
            structured = json.loads(text)
        except ValueError:
            return TurnResult(ok=False, error="invalid", text=text, detail="the answer is not JSON", **base)
        return TurnResult(ok=True, structured=structured if isinstance(structured, dict) else None, text=text, **base)

    @property
    def alive(self) -> bool:
        """Direct v2 reuses a session while this holds (one Codex thread per chapter)."""
        return not self.closed

    async def close(self) -> None:
        self.closed = True


class CodexSessionProvider:
    """Opens :class:`CodexSession` threads on the Codex CLI login (``codex login`` with ChatGPT)."""

    provider = "codex"

    def __init__(self, *, model: str, effort: str = "high", cli: str, workdir: str | Path | None = None) -> None:
        self.model = model
        self.effort = effort
        self.cli = cli
        self.workdir = str(workdir) if workdir is not None else tempfile.mkdtemp(prefix="rsg-codex-session-")
        Path(self.workdir).mkdir(parents=True, exist_ok=True)
        self.opened = 0

    @classmethod
    def from_settings(cls, settings: Any, ruleset: Any, *, model: str, effort: str = "high", which: Any = shutil.which) -> "CodexSessionProvider":
        from rsg.core.errors import NotConfigured
        from rsg.core.ruleset import Channel

        if ruleset is not None:
            ruleset.require(Channel.LLM_API)
        cli = which("codex")
        if cli is None:
            raise NotConfigured("commander", "install the Codex CLI and run `codex login` (no `codex` on PATH)")
        workdir = None
        try:
            from rsg.live.paths import live_root

            workdir = live_root() / "codex_sessions"
        except Exception:  # noqa: BLE001 - no live workspace: a temp dir
            pass
        return cls(model=model, effort=effort, cli=cli, workdir=workdir)

    async def open(self, system: str, schema: Mapping[str, Any], *, name: str = "session") -> CodexSession:
        self.opened += 1
        return CodexSession(self, system, schema, name=name)


__all__ = ["CodexSession", "CodexSessionProvider"]
