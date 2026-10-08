"""rsg.llm (M18): model provider clients, shared by the Commander / Direct, the strategist and the legacy skill picker.

* :mod:`.base` - provider-neutral request / response types and the :class:`LlmClient` protocol.
* :mod:`.anthropic_client` - Claude (default ``claude-opus-5-5``, alternative
  ``claude-fable-5-1``): Messages API, adaptive thinking with effort, prompt caching on the
  stable prefix, structured outputs for the Directive schema, refusal handling with
  server-side fallbacks. NotConfigured without ``ANTHROPIC_API_KEY``.
* :mod:`.claude_code_client` - Claude through the user's Claude Code login (subscription, no
  API key) via the Claude Agent SDK: one stateless headless CLI session per call, calculator
  tools as in-process MCP tools, structured Directive output, $0 cost with tokens metered.
  NotConfigured without ``claude-agent-sdk``, the ``claude`` CLI or a logged-in ``claude auth status``.
* :mod:`.openai_client` - GPT-6 Astra via the Responses API. NotConfigured without
  ``models.openai_model`` and ``OPENAI_API_KEY``.
* :mod:`.images` - the one frame downscale and encoder for every model image.
* :mod:`.pricing` / :mod:`.usage` - list prices and the per-run ``LlmUsage`` meter.
* :mod:`.testing` - scripted client and wire fixtures (tests only).

The two API-key clients are ``@placeholder``/``@untested``: built in place, exercised here only
through mocked HTTP transports.
"""

from .base import (
    ContextBlock,
    LlmClient,
    LlmError,
    LlmImage,
    LlmRequest,
    LlmResponse,
    LlmTimeout,
    StopKind,
    TokenUsage,
    ToolCall,
    ToolExecutor,
    ToolResult,
    ToolSpec,
    no_tools,
)
from .pricing import PRICES, ModelPrice, cost_usd, price_for
from .usage import UsageMeter

__all__ = [
    "PRICES",
    "ContextBlock",
    "LlmClient",
    "LlmError",
    "LlmImage",
    "LlmRequest",
    "LlmResponse",
    "LlmTimeout",
    "ModelPrice",
    "StopKind",
    "TokenUsage",
    "ToolCall",
    "ToolExecutor",
    "ToolResult",
    "ToolSpec",
    "UsageMeter",
    "cost_usd",
    "no_tools",
    "price_for",
]
