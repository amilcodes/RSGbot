"""Run-loop lesson candidates (the only lesson write the run loop may make).

Self-written notes are the riskiest knowledge carrier (Astra's never-again rule after one
creeper; Gemini's contaminated summaries), so the run loop never writes a lesson it can read
back. :class:`RunLessonRecorder` only calls :meth:`LessonStore.write_candidate`, which stores
``CANDIDATE`` lessons that expire at run end and are never retrieved (the store refuses to
return candidates); the offline reviewer (REVIEWER role, ``rsg.knowledge.promote``)
confirms, promotes or expires them between runs.

Candidates come from two places, both carrying evidence refs:

* code-observed events: a death, a loop (same call failing repeatedly), a stall at level 2
  or above, and an invariant violation, each with an ``event:<run_id>:<seq>`` ref;
* the model's ``lesson_notes``, accepted only when they cite refs listed in that call.

Every text is linted against the rejected claims, deduplicated within the run and capped
per run; each write is published as ``LessonCandidateWritten``. A failed write (store refused,
disk error, invalid lesson) is recorded in :attr:`RunLessonRecorder.skipped` and never raises:
lesson bookkeeping must not stop the strategist loop or a bus handler.
"""

from __future__ import annotations

from typing import Iterable, Literal

from pydantic import ValidationError

from rsg.core.config import Settings
from rsg.core.errors import CapabilityError, PrivilegedChannelForbidden
from rsg.core.events import (
    Death,
    Event,
    EventBus,
    InvariantViolated,
    LessonCandidateWritten,
    LoopDetected,
    StallDetected,
)
from rsg.core.knowledge import Lesson, LessonScope, LessonStore, PhaseId, RejectedClaim, lint_text_against_rejected_claims, load_rejected_claims
from rsg.core.ruleset import Channel, Ruleset

from .parse import LessonNote

LessonKind = Literal["observation", "procedure", "warning"]
DEFAULT_MAX_PER_RUN = 24
STALL_LEVEL_FOR_LESSON = 2


def evidence_ref(run_id: str, event: Event) -> str:
    return f"event:{run_id}:{event.seq}"


def _phase(value: str | None) -> tuple[PhaseId, ...]:
    if value is None:
        return ()
    try:
        return (PhaseId(value),)
    except ValueError:
        return ()


class RunLessonRecorder:
    """Writes run-loop lesson candidates through a ``LESSON_CANDIDATE_WRITE`` LessonStore."""

    def __init__(
        self,
        store: LessonStore | None,
        *,
        run_id: str,
        run_index: int | None = None,
        bus: EventBus | None = None,
        max_per_run: int = DEFAULT_MAX_PER_RUN,
        claims: Iterable[RejectedClaim] | None = None,
    ) -> None:
        self.store = store
        self.run_id = run_id
        self.run_index = run_index
        self.bus = bus
        self.max_per_run = max_per_run
        self.claims = list(claims) if claims is not None else load_rejected_claims()
        self.written: list[Lesson] = []
        self.skipped: list[str] = []
        self._seen: set[tuple[str, str]] = set()

    @classmethod
    def from_settings(
        cls, settings: Settings, ruleset: Ruleset, *, bus: EventBus | None = None, run_index: int | None = None
    ) -> "RunLessonRecorder":
        """Open ``paths.lessons_dir`` with a candidate-write token; without the grant the recorder is inert."""
        try:
            token = ruleset.require(Channel.LESSON_CANDIDATE_WRITE)
        except PrivilegedChannelForbidden:
            return cls(None, run_id=ruleset.run_id, run_index=run_index, bus=bus)
        return cls(LessonStore(settings.paths.lessons_dir, token), run_id=ruleset.run_id, run_index=run_index, bus=bus)

    @property
    def enabled(self) -> bool:
        return self.store is not None

    def attach(self, bus: EventBus) -> None:
        """Subscribe to the run's bus for code-observed candidates."""
        self.bus = self.bus or bus
        bus.subscribe(self.on_event)

    # -- sources ------------------------------------------------------------------------------------------
    def on_event(self, event: Event) -> Lesson | None:
        if event.seq is None:
            return None
        ref = evidence_ref(self.run_id, event)
        if isinstance(event, Death):
            where = event.dimension or "an unknown dimension"
            text = (
                f"Died in phase {event.phase or 'unknown'} ({where}) from {event.cause}; "
                f"{'recoverable' if event.recoverable else 'not recoverable'}. Review what preceded it."
            )
            dims = (event.dimension,) if event.dimension else ()
            return self.write(text, "warning", LessonScope(phases=_phase(event.phase), dimensions=dims), (ref,))
        if isinstance(event, LoopDetected):
            detail = f" ({event.detail})" if event.detail else ""
            text = f"Skill {event.skill} failed {event.failures} times in a row with the same call{detail}."
            return self.write(text, "observation", LessonScope(skills=(event.skill,)), (ref,))
        if isinstance(event, StallDetected) and event.level >= STALL_LEVEL_FOR_LESSON:
            text = f"No ledger progress for {event.seconds_without_progress:.0f} s in {event.phase}; stall reached level {event.level}."
            return self.write(text, "observation", LessonScope(phases=_phase(event.phase)), (ref,))
        if isinstance(event, InvariantViolated):
            text = f"Invariant {event.invariant_id} was violated ({event.severity}): {event.detail}"
            return self.write(text[:300], "warning", LessonScope(), (ref,))
        return None

    def record_notes(self, notes: Iterable[LessonNote], ref_map: dict[str, str] | None = None) -> list[Lesson]:
        """Model notes; ``ref_map`` maps in-context refs (``event:42``) to run refs."""
        out = []
        for n in notes:
            refs = tuple((ref_map or {}).get(r, f"{r}@{self.run_id}") for r in n.evidence_refs)
            scope = LessonScope(phases=(n.phase,) if n.phase is not None else (), note="model note from a strategist call")
            lesson = self.write(n.text, n.kind, scope, refs)
            if lesson is not None:
                out.append(lesson)
        return out

    # -- the write ------------------------------------------------------------------------------------------
    def write(self, text: str, kind: LessonKind, scope: LessonScope, evidence_refs: tuple[str, ...]) -> Lesson | None:
        text = " ".join(text.split())[:300]
        key = (kind, text)
        if self.store is None:
            self.skipped.append("no lesson store (LESSON_CANDIDATE_WRITE not granted)")
            return None
        if not evidence_refs:
            self.skipped.append(f"no evidence: {text[:60]}")
            return None
        if key in self._seen:
            self.skipped.append(f"duplicate: {text[:60]}")
            return None
        if len(self.written) >= self.max_per_run:
            self.skipped.append(f"over the {self.max_per_run}-candidate cap: {text[:60]}")
            return None
        hits = lint_text_against_rejected_claims(text, self.claims)
        if hits:
            self.skipped.append(f"matches rejected claims {hits}: {text[:60]}")
            return None
        try:
            lesson = self.store.write_candidate(
                text=text, kind=kind, scope=scope, evidence_refs=evidence_refs, run_id=self.run_id, run_index=self.run_index
            )
        except (PrivilegedChannelForbidden, CapabilityError) as exc:
            self.skipped.append(f"store refused: {exc}")
            return None
        except (OSError, ValidationError, ValueError) as exc:
            self.skipped.append(f"write failed ({type(exc).__name__}: {str(exc)[:120]}): {text[:60]}")
            return None
        self._seen.add(key)
        self.written.append(lesson)
        if self.bus is not None:
            self.bus.publish(LessonCandidateWritten(lesson_id=lesson.id))
        return lesson


__all__ = ["RunLessonRecorder", "evidence_ref"]
