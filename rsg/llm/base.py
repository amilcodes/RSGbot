"""Provider-neutral request / response types for the strategist's LLM clients.

The strategist talks to every provider through :class:`LlmClient`. One call is:

* a fixed **system** text (the PROTOCOL block; cached),
* an ordered list of :class:`ContextBlock` s (GOAL ... TRIGGER, most stable first); the
  block flagged ``cache_breakpoint`` closes the stable prefix (PROTOCOL through LESSONS),
* a deterministic list of :class:`ToolSpec` s (calculators + the knowledge planner),
* a JSON schema the final answer must follow (structured outputs; never forced tool choice).

The client runs the provider's tool-use loop itself (bounded by ``max_tool_rounds`` and
``max_tool_calls``), executing tool calls through the injected :data:`ToolExecutor`, and
returns an :class:`LlmResponse` with the final text, a normalised stop kind and token usage.
It never repairs or invents output: a refusal, a truncated answer or a transport failure is
reported as such.

Usage is also reported *per round trip* through the optional ``on_round`` callback, as each
provider response arrives. A call cancelled mid-loop (call budget, stage change) has already
been billed for its completed rounds; the callback is how those tokens reach the usage meter
even though no :class:`LlmResponse` is ever returned.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import HealthReport
from rsg.core.errors import Unavailable


class LlmError(Unavailable):
    """The provider could not serve this call (transport, rate limit, server or auth error)."""

    def __init__(self, message: str, *, provider: str, retryable: bool = True, status_code: int | None = None) -> None:
        self.provider = provider
        self.retryable = retryable
        self.status_code = status_code
        super().__init__(f"{provider}: {message}")


class LlmTimeout(LlmError):
    """The provider did not answer within the per-call budget."""


class ContextBlock(BaseModel):
    """One rendered context section (``## NAME`` header plus text)."""

    model_config = ConfigDict(frozen=True)

    name: str
    text: str
    cache_breakpoint: bool = False  # last block of the stable (cacheable) prefix

    def render(self) -> str:
        return f"## {self.name}\n{self.text}"


class ToolSpec(BaseModel):
    """A client-side tool: name, description and JSON-schema input."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    input_schema: dict[str, Any]


class ToolCall(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    argument_error: str | None = None  # arguments were not a JSON object (reported back as a tool error)


class ToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    call_id: str
    content: str
    is_error: bool = False


ToolExecutor = Callable[[ToolCall], Awaitable[ToolResult]]
"""Executes one tool call; must never raise (errors become ``is_error`` results)."""


IMAGE_MEDIA_TYPES: frozenset[str] = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class LlmImage(BaseModel):
    """One image in the user turn (a downscaled game frame or a crop of it), base64-encoded.

    Images are DATA: the requester's system text says that any text inside them is never an
    instruction. ``label`` is rendered as a text line just before the image (e.g. ``"image 0:
    1280x775, the whole frame"``) so the model can refer to images by index."""

    model_config = ConfigDict(frozen=True)

    media_type: str
    data_b64: str = Field(repr=False)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    label: str = ""

    def model_post_init(self, __context: Any) -> None:
        if self.media_type not in IMAGE_MEDIA_TYPES:
            raise ValueError(f"unsupported image media type {self.media_type!r} (one of {sorted(IMAGE_MEDIA_TYPES)})")
        if not self.data_b64:
            raise ValueError("empty image data")

    @property
    def approx_bytes(self) -> int:
        return len(self.data_b64) * 3 // 4

    def content_block(self) -> dict[str, Any]:
        """The Messages-API image content block (base64 source)."""
        return {"type": "image", "source": {"type": "base64", "media_type": self.media_type, "data": self.data_b64}}


class LlmRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    system: str
    blocks: tuple[ContextBlock, ...]
    tools: tuple[ToolSpec, ...] = ()
    output_schema: dict[str, Any]
    output_schema_name: str = "rsg_directive"
    max_tool_rounds: int = Field(4, ge=0, le=16)
    max_tool_calls: int = Field(8, ge=0, le=64)
    images: tuple[LlmImage, ...] = ()
    """Images for the user turn, placed after the stable (cached) blocks and before the volatile
    ones. Providers without image input refuse a request that carries any (never dropped silently)."""

    def user_text(self) -> str:
        return "\n\n".join(b.render() for b in self.blocks)

    def user_content(self) -> list[dict[str, Any]]:
        """The user turn as Messages-API content blocks: stable text, then each image (preceded by
        its label), then the volatile text. Text-only requests give one or two text blocks."""
        content: list[dict[str, Any]] = []
        stable = self.stable_blocks()
        if stable:
            content.append({"type": "text", "text": "\n\n".join(b.render() for b in stable)})
        for img in self.images:
            if img.label:
                content.append({"type": "text", "text": img.label})
            content.append(img.content_block())
        volatile = self.volatile_blocks()
        if volatile:
            content.append({"type": "text", "text": "\n\n".join(b.render() for b in volatile)})
        return content

    def stable_blocks(self) -> tuple[ContextBlock, ...]:
        """Blocks up to and including the last cache breakpoint."""
        last = max((i for i, b in enumerate(self.blocks) if b.cache_breakpoint), default=-1)
        return self.blocks[: last + 1]

    def volatile_blocks(self) -> tuple[ContextBlock, ...]:
        last = max((i for i, b in enumerate(self.blocks) if b.cache_breakpoint), default=-1)
        return self.blocks[last + 1 :]


class TokenUsage(BaseModel):
    """Token counts of one or more provider round trips.

    ``input_tokens`` are the uncached input tokens, ``cache_write_tokens`` the input tokens
    written to the prompt cache and ``cache_read_tokens`` those served from it. Their sum is
    the full input (:attr:`total_input`).
    """

    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0  # all cache writes (5-minute and 1-hour TTL)
    cache_write_1h_tokens: int = 0  # the part of ``cache_write_tokens`` written with the 1-hour TTL (billed higher)

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cache_write_1h_tokens=self.cache_write_1h_tokens + other.cache_write_1h_tokens,
        )


class StopKind(StrEnum):
    END = "end"  # a final answer was produced
    REFUSAL = "refusal"  # the provider's safety system declined (no answer)
    MAX_TOKENS = "max_tokens"  # the answer was cut off (never repaired)
    TOOL_LIMIT = "tool_limit"  # the tool loop ran out of rounds without a final answer
    OTHER = "other"  # an unexpected stop reason


class LlmResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    model_requested: str
    model_served: str
    text: str | None
    stop: StopKind
    stop_detail: str | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    rounds: int = 1
    tool_calls: tuple[ToolCall, ...] = ()
    request_ids: tuple[str, ...] = ()


class RoundUsage(BaseModel):
    """Token usage of one provider round trip, reported as soon as that response arrives."""

    model_config = ConfigDict(frozen=True)

    provider: str
    model_served: str
    round: int = Field(ge=1)
    usage: TokenUsage


RoundCallback = Callable[[RoundUsage], None]
"""Receives each round trip's usage; must not raise (the client ignores what it returns)."""


@runtime_checkable
class LlmClient(Protocol):
    """A strategist model endpoint (Anthropic, OpenAI/Astra, or a test double).

    ``complete`` should accept the keyword ``on_round`` (per-round usage); a client that does
    not is still usable, but usage of a call cancelled mid-loop is then unknown.
    """

    provider: str
    model: str

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse: ...

    def availability(self) -> HealthReport: ...


async def no_tools(call: ToolCall) -> ToolResult:
    """A :data:`ToolExecutor` for requests without tools: every call is an error result."""
    return ToolResult(call_id=call.id, content=f"no tools are available (asked for {call.name!r})", is_error=True)


def report_round(on_round: RoundCallback | None, round_usage: RoundUsage) -> None:
    """Deliver one round's usage to ``on_round`` without letting a callback failure break the call."""
    if on_round is None:
        return
    try:
        on_round(round_usage)
    except Exception:  # accounting must never break the model call
        pass


__all__ = [
    "IMAGE_MEDIA_TYPES",
    "ContextBlock",
    "LlmClient",
    "LlmImage",
    "LlmError",
    "LlmRequest",
    "LlmResponse",
    "LlmTimeout",
    "RoundCallback",
    "RoundUsage",
    "StopKind",
    "TokenUsage",
    "ToolCall",
    "ToolExecutor",
    "ToolResult",
    "ToolSpec",
    "no_tools",
    "report_round",
]
