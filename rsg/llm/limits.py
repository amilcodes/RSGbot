"""Plan usage limits: detect them once, then stop calling models for the rest of the attempt.

Claude through the Claude Code login (Max plan) answers a call over the plan's five-hour or
weekly allowance with a 429 (``ClaudeCodeClient`` raises ``LlmError(status_code=429, "plan usage
limit reached ...")``); the API clients raise 429 for rate limits too. Retrying is pointless
until the window resets, so every model role of an attempt (strategist, skill picker, vision
spotter) shares one :class:`UsageLimitLatch`:

* the first role that sees a limit trips it (:meth:`UsageLimitLatch.trip`), which publishes
  :class:`UsageLimitReached` once;
* every role checks :attr:`UsageLimitLatch.tripped` before a call and, when tripped, uses its
  coded fallback (coded scheduler, scripted fallbacks, coded scans) without calling the model.

There is no retry loop anywhere: a tripped latch is never reset within the attempt.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, ClassVar

from rsg.core.events import Event

_LIMIT_TEXT = re.compile(
    r"usage limit|limit reached|\(429\)|resets at|quota exceeded|out of (?:usage|credits)",
    re.IGNORECASE,
)
"""Plan-limit wording (ClaudeCodeClient: "plan usage limit reached (429); resets at ..."). Note that
:func:`is_usage_limit` also counts ANY error with ``status_code == 429``: with an API-key provider
(anthropic / openai: "rate limited (429)") a transient rate limit therefore trips the latch too and
the attempt continues coded. A text without a limit phrase or 429 is not a usage limit."""


def is_usage_limit(error: BaseException | str | None) -> bool:
    """True for a provider error (or its text) that says the plan / rate limit was hit."""
    if error is None:
        return False
    status = getattr(error, "status_code", None)
    if status == 429:
        return True
    text = error if isinstance(error, str) else str(error)
    return bool(_LIMIT_TEXT.search(text or ""))


class UsageLimitReached(Event):
    """A model role hit the plan's usage limit; every model role uses its coded fallback from now on."""

    kind: ClassVar[str] = "llm.usage_limit"
    role: str  # strategist | arbiter | vision
    provider: str | None = None
    model: str | None = None
    detail: str = ""


class UsageLimitLatch:
    """Shared by the model roles of one attempt; once tripped it stays tripped."""

    def __init__(self, publish: Callable[[Event], Any] | None = None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._publish = publish
        self._clock = clock
        self.tripped = False
        self.role: str | None = None
        self.provider: str | None = None
        self.model: str | None = None
        self.detail: str = ""
        self.at: float | None = None
        self.skipped: dict[str, int] = {}  # calls not made because of the limit, by role

    def trip(self, role: str, detail: str, *, provider: str | None = None, model: str | None = None) -> bool:
        """Record the limit (first caller wins); True when this call tripped it."""
        if self.tripped:
            return False
        self.tripped = True
        self.role, self.provider, self.model, self.detail, self.at = role, provider, model, detail[:300], self._clock()
        if self._publish is not None:
            try:
                self._publish(UsageLimitReached(role=role, provider=provider, model=model, detail=self.detail))
            except Exception:  # noqa: BLE001 - recording the limit must not break the caller
                pass
        return True

    def check(self, role: str, error: BaseException | str | None, *, provider: str | None = None, model: str | None = None) -> bool:
        """Trip on a usage-limit error; True when ``error`` is one (whether or not it tripped the latch now)."""
        if not is_usage_limit(error):
            return False
        self.trip(role, str(error), provider=provider, model=model)
        return True

    def note_skip(self, role: str) -> None:
        self.skipped[role] = self.skipped.get(role, 0) + 1

    def record(self) -> dict[str, Any] | None:
        """The attempt record's ``usage_limit`` entry (None when no limit was hit)."""
        if not self.tripped:
            return None
        return {"role": self.role, "provider": self.provider, "model": self.model, "detail": self.detail, "calls_skipped": dict(self.skipped)}


__all__ = ["UsageLimitLatch", "UsageLimitReached", "is_usage_limit"]
