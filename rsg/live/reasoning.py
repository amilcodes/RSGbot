"""The per-attempt reasoning log of a live segment: every model call, and a readable ``decisions.md``.

:class:`ReasoningLog` is a bus handler the segment director subscribes for the attempt:

* every :class:`~rsg.llm.calllog.ModelCallRecord` (strategist, skill picker, vision spotter)
  is appended to ``model_calls.jsonl`` (role, model, latency, tokens, decision, rationale);
* ``decisions.md`` gets one compact line per model call, skill start / end, coded decision,
  directive, phase change, milestone, alarm, death and usage limit, written as it happens so
  the operator can follow the reasoning live (``tail -f decisions.md``).

It also counts calls by role and outcome for the attempt record (:meth:`ReasoningLog.summary`).
Writing never raises into the run.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

from rsg.core.events import (
    AlarmRaised,
    ArbiterDecided,
    Death,
    DirectiveDropped,
    DirectiveReceived,
    Event,
    LoopDetected,
    MilestoneReached,
    PhaseChanged,
    SkillFinished,
    SkillStarted,
)
from rsg.llm.calllog import ModelCallRecord
from rsg.llm.limits import UsageLimitReached

log = logging.getLogger(__name__)

ROLE_TAG = {"strategist": "THINK", "arbiter": "PICK", "vision": "LOOK"}


def _k(n: int | None) -> str:
    if n is None:
        return "?"
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _params(p: dict[str, Any], limit: int = 120) -> str:
    if not p:
        return ""
    try:
        text = json.dumps(p, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        text = str(p)
    return text if len(text) <= limit else text[: limit - 3] + "..."


class ReasoningLog:
    """Bus handler writing ``model_calls.jsonl`` and ``decisions.md`` for one attempt."""

    def __init__(self, directory: Path, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.dir = Path(directory)
        self.md = self.dir / "decisions.md"
        self.jsonl = self.dir / "model_calls.jsonl"
        self._clock = clock
        self.t0 = clock()
        self.calls: dict[str, dict[str, int]] = {}
        self.latency_ms: dict[str, float] = {}
        self.tokens: dict[str, list[int]] = {}
        self.usage_limit: dict[str, Any] | None = None

    # -- writing ---------------------------------------------------------------------------------------------
    def _line(self, text: str) -> None:
        try:
            with open(self.md, "a", encoding="utf-8") as f:
                f.write(text.rstrip("\n") + "\n")
        except OSError:
            pass

    def header(self, title: str, lines: list[str]) -> None:
        self._line(f"# {title}\n")
        for ln in lines:
            self._line(f"- {ln}")
        self._line("\nt = wall seconds since the attempt started. THINK = strategist, PICK = skill picker, LOOK = vision spotter.\n")

    def note(self, text: str) -> None:
        self._line(f"- `{self._t()}` {text}")

    def _t(self) -> str:
        return f"{self._clock() - self.t0:7.1f}s"

    # -- the handler -----------------------------------------------------------------------------------------
    def __call__(self, ev: Event) -> None:
        try:
            self._handle(ev)
        except Exception:  # noqa: BLE001 - the reasoning log never breaks the run
            log.debug("reasoning log failed for %s", getattr(ev, "kind", ev), exc_info=True)

    def _handle(self, ev: Event) -> None:
        if isinstance(ev, ModelCallRecord):
            self._model_call(ev)
        elif getattr(ev, "kind", "") == "commander.line":  # rsg.commander: PLAN / STEP / VERIFY / CHECK / SKIP / ABORT / CRITIC / ESCALATE / FALLBACK
            self.note(f"{getattr(ev, 'tag', '')} {getattr(ev, 'text', '')}"[:600])
        elif isinstance(ev, UsageLimitReached):
            self.usage_limit = {"role": ev.role, "provider": ev.provider, "model": ev.model, "detail": ev.detail}
            self.note(f"**USAGE LIMIT** hit by {ev.role} ({ev.model or ev.provider or '?'}): {ev.detail[:160]} -> coded fallbacks for the rest of the attempt")
        elif isinstance(ev, ArbiterDecided):
            if ev.arbiter != "llm" or ev.status != "ok":
                self.note(f"PICK [{ev.arbiter}] {ev.chosen or '-'} ({ev.status}, {ev.latency_ms:.0f} ms)")
        elif isinstance(ev, SkillStarted):
            self.note(f"RUN {ev.skill} {_params(ev.params)} (by {ev.issued_by})".rstrip())
        elif isinstance(ev, SkillFinished):
            reason = f" {ev.reason}" if ev.reason else ""
            self.note(f"END {ev.skill}: {ev.status}{reason}" + (f" ({ev.ticks_used} ticks)" if ev.ticks_used is not None else ""))
        elif isinstance(ev, DirectiveReceived):
            verdict = "accepted" if ev.accepted else "rejected"
            self.note(f"DIRECTIVE {ev.directive_id} from {ev.model_id or '?'}: {verdict}" + (f" ({ev.reason})" if ev.reason else ""))
        elif isinstance(ev, DirectiveDropped):
            self.note(f"DIRECTIVE {ev.directive_id} dropped: {ev.reason}")
        elif isinstance(ev, PhaseChanged):
            self.note(f"**PHASE** {ev.old or 'start'} -> {ev.new}" + (f": {ev.reason}" if ev.reason else ""))
        elif isinstance(ev, MilestoneReached):
            self.note(f"**MILESTONE** {ev.milestone_id} ({ev.phase})")
        elif isinstance(ev, AlarmRaised):
            self.note(f"ALARM {ev.alarm_id} -> {ev.action}" + (f": {ev.detail[:120]}" if ev.detail else ""))
        elif isinstance(ev, LoopDetected):
            self.note(f"LOOP {ev.skill} failed {ev.failures}x" + (f": {ev.detail[:120]}" if ev.detail else ""))
        elif isinstance(ev, Death):
            self.note(f"**DEATH** {ev.cause} in {ev.dimension or '?'} (recoverable {ev.recoverable})")

    def _model_call(self, ev: ModelCallRecord) -> None:
        role = ev.role or "model"
        by = self.calls.setdefault(role, {})
        by[ev.outcome or "?"] = by.get(ev.outcome or "?", 0) + 1
        self.latency_ms[role] = self.latency_ms.get(role, 0.0) + float(ev.latency_ms or 0.0)
        tok = self.tokens.setdefault(role, [0, 0])
        tok[0] += int(ev.tokens_in or 0)
        tok[1] += int(ev.tokens_out or 0)
        row = {
            "t": round(self._clock() - self.t0, 2),
            "role": role,
            "provider": ev.provider,
            "model": ev.model,
            "trigger": ev.trigger,
            "outcome": ev.outcome,
            "decision": ev.decision,
            "rationale": ev.rationale,
            "latency_ms": ev.latency_ms,
            "tokens_in": ev.tokens_in,
            "tokens_out": ev.tokens_out,
            "cache_read_tokens": ev.cache_read_tokens,
            "images": ev.images,
            "detail": ev.detail,
            "extra": ev.extra,
        }
        try:
            with open(self.jsonl, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, default=str) + "\n")
        except OSError:
            pass
        tag = ROLE_TAG.get(role, role.upper())
        img = f", {ev.images} img" if ev.images else ""
        head = f"{tag} [{ev.trigger or '-'}] {ev.model or ev.provider or '?'} {ev.latency_ms / 1000:.1f}s in {_k(ev.tokens_in)} out {_k(ev.tokens_out)}{img} -> {ev.outcome}: {ev.decision}"
        self.note(head[:400])
        if ev.rationale:
            self._line(f"  > {' '.join(ev.rationale.split())[:600]}")
        elif ev.detail and ev.outcome not in ("ok", "accepted"):
            self._line(f"  > ({ev.detail[:300]})")

    # -- the attempt record ----------------------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        return {
            "by_role": {r: {"calls": sum(v.values()), "outcomes": dict(v), "latency_s": round(self.latency_ms.get(r, 0.0) / 1000.0, 1), "tokens_in": self.tokens.get(r, [0, 0])[0], "tokens_out": self.tokens.get(r, [0, 0])[1]} for r, v in self.calls.items()},
            "usage_limit": self.usage_limit,
            "decisions_md": str(self.md),
            "model_calls_jsonl": str(self.jsonl),
        }


__all__ = ["ReasoningLog"]
