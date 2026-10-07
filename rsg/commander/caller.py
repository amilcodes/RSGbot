"""One model call for a Commander role, with everything around it: timeout, usage-limit latch,
meter, ``ModelCallRecord`` (model_calls.jsonl / decisions.md), and the decision replay set
(``commander/calls/NNN/request.json``, ``frame_*.jpg``, ``response.json``).

Never retries: a failed call is reported (``CallResult.error``) and the caller falls back.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar

from rsg.core.errors import NotConfigured
from rsg.core.events import Event
from rsg.llm.base import ContextBlock, LlmError, LlmImage, LlmRequest, LlmResponse, LlmTimeout, StopKind, TokenUsage, no_tools
from rsg.llm.calllog import ModelCallRecord
from rsg.llm.limits import UsageLimitLatch, is_usage_limit

from .meter import CommanderMeter
from .providers import RoleClients

log = logging.getLogger(__name__)

MAX_IMAGES = 2
"""Hard cap on images per call (the packet sends one frame; a contact sheet would be the second)."""


class CommanderLine(Event):
    """One decisions.md line (PLAN, STEP, VERIFY, CHECK, SKIP, ABORT, CRITIC, ESCALATE, FALLBACK ...)."""

    kind: ClassVar[str] = "commander.line"
    tag: str
    text: str


@dataclass
class CallResult:
    role: str
    model: str | None
    provider: str | None
    text: str | None = None
    error: str | None = None  # timeout | provider_error | refused | usage_limit | not_configured | budget
    detail: str = ""
    latency_s: float = 0.0
    usage: TokenUsage | None = None
    shadow_usd: float = 0.0
    call_no: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None and self.text is not None


@dataclass
class ModelCaller:
    clients: RoleClients
    meter: CommanderMeter
    publish: Callable[[Event], Any] | None = None
    latch: UsageLimitLatch | None = None
    out_dir: Path | None = None
    log_calls: bool = True
    calls: int = 0
    records: list[dict[str, Any]] = field(default_factory=list)

    def line(self, tag: str, text: str) -> None:
        if self.publish is not None:
            try:
                self.publish(CommanderLine(tag=tag, text=text[:600]))
            except Exception:  # noqa: BLE001
                pass
        self.jsonl({"kind": "line", "tag": tag, "text": text[:600]})

    def jsonl(self, row: dict[str, Any]) -> None:
        if self.out_dir is None:
            return
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            with open(self.out_dir / "commander.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": round(time.time(), 3), **row}, default=str) + "\n")
        except OSError:
            pass

    async def call(self, role: str, system: str, blocks: list[ContextBlock], schema: dict[str, Any], *, images: tuple[LlmImage, ...] = (), schema_name: str = "commander_program", trigger: str = "", decision: Callable[[str | None], str] | None = None) -> CallResult:
        self.calls += 1
        n = self.calls
        model = self.clients.model(role)
        res = CallResult(role=role, model=model, provider=None, call_no=n)
        if self.latch is not None and self.latch.tripped:
            self.latch.note_skip(role)
            res.error, res.detail = "usage_limit", "a usage limit was hit earlier in the attempt"
            return res
        ok, why = self.meter.allow(role)
        if not ok:
            res.error, res.detail = "budget", why
            return res
        try:
            client = self.clients.get(role)
        except NotConfigured as exc:
            res.error, res.detail = "not_configured", str(exc)[:300]
            return res
        res.provider = getattr(client, "provider", None)
        res.model = getattr(client, "model", model)
        if len(images) > MAX_IMAGES:
            log.warning("commander %s call: %d images capped to %d", role, len(images), MAX_IMAGES)
            images = tuple(images[:MAX_IMAGES])
        req = LlmRequest(system=system, blocks=tuple(blocks), output_schema=schema, output_schema_name=schema_name, images=tuple(images), max_tool_rounds=0, max_tool_calls=0)
        self._log_request(n, role, req)
        t0 = time.perf_counter()
        resp: LlmResponse | None = None
        try:
            resp = await asyncio.wait_for(client.complete(req, no_tools), timeout=self.clients.timeout(role) + 5.0)
        except (asyncio.TimeoutError, LlmTimeout) as exc:
            res.error, res.detail = "timeout", repr(exc)[:300]
        except LlmError as exc:
            if is_usage_limit(exc):
                res.error = "usage_limit"
                if self.latch is not None:
                    self.latch.check(role, exc, provider=res.provider, model=res.model)
            else:
                res.error = "provider_error"
            res.detail = str(exc)[:300]
        except NotConfigured as exc:
            res.error, res.detail = "not_configured", str(exc)[:300]
        except Exception as exc:  # noqa: BLE001 - a broken client never breaks the run
            log.exception("commander %s call raised", role)
            res.error, res.detail = "provider_error", repr(exc)[:300]
        res.latency_s = time.perf_counter() - t0
        if resp is not None:
            res.usage = resp.usage
            res.model = resp.model_served or res.model
            if resp.stop is StopKind.END and resp.text:
                res.text = resp.text
            else:
                res.error = "refused" if resp.stop is StopKind.REFUSAL else "truncated" if resp.stop is StopKind.MAX_TOKENS else "no_answer"
                res.detail = resp.stop_detail or resp.stop.value
        from .providers import role_model

        try:
            rm = role_model(self.clients.cfg, role)
        except KeyError:
            rm = None
        res.shadow_usd = self.meter.record(role, res.provider or "?", str(res.model or "?"), res.usage, res.latency_s, res.error or "ok", price_as=rm.model if rm is not None else None)
        self._log_response(n, res)
        if self.publish is not None:
            try:
                self.publish(
                    ModelCallRecord(
                        role=f"commander.{role}",
                        provider=res.provider,
                        model=res.model,
                        trigger=trigger[:200],
                        outcome=res.error or "ok",
                        decision=(decision(res.text) if decision is not None and res.text else "")[:300],
                        latency_ms=res.latency_s * 1000.0,
                        tokens_in=res.usage.total_input if res.usage else None,
                        tokens_out=res.usage.output_tokens if res.usage else None,
                        cache_read_tokens=res.usage.cache_read_tokens if res.usage else None,
                        images=len(images),
                        detail=res.detail[:300],
                        extra={"call_no": n, "shadow_usd": round(res.shadow_usd, 5)},
                    )
                )
            except Exception:  # noqa: BLE001
                pass
        return res

    # -- the decision replay set ----------------------------------------------------------------------------
    def _dir(self, n: int) -> Path | None:
        if self.out_dir is None or not self.log_calls:
            return None
        d = self.out_dir / "commander" / "calls" / f"{n:03d}"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        return d

    def _log_request(self, n: int, role: str, req: LlmRequest) -> None:
        d = self._dir(n)
        if d is None:
            return
        try:
            imgs = []
            for i, img in enumerate(req.images):
                p = d / f"image_{i}.jpg"
                p.write_bytes(base64.b64decode(img.data_b64))
                imgs.append({"file": p.name, "label": img.label, "width": img.width, "height": img.height})
            body = {"role": role, "system_sha": __import__("hashlib").sha256(req.system.encode()).hexdigest()[:16], "blocks": [b.model_dump() for b in req.blocks], "images": imgs, "schema_name": req.output_schema_name}
            (d / "request.json").write_text(json.dumps(body, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _log_response(self, n: int, res: CallResult) -> None:
        d = self._dir(n)
        row = {"kind": "call", "call_no": n, "role": res.role, "model": res.model, "provider": res.provider, "error": res.error, "detail": res.detail, "latency_s": round(res.latency_s, 2), "tokens_in": res.usage.total_input if res.usage else None, "tokens_out": res.usage.output_tokens if res.usage else None, "shadow_usd": round(res.shadow_usd, 5)}
        self.records.append(row)
        self.jsonl(row)
        if d is None:
            return
        try:
            (d / "response.json").write_text(json.dumps({**row, "text": res.text}, indent=1), encoding="utf-8")
        except OSError:
            pass


__all__ = ["MAX_IMAGES", "CallResult", "CommanderLine", "ModelCaller"]
