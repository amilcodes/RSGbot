"""RoleClients: one LlmClient per Commander role (commander, escalation, glance, critic, critic_opus).

* ``claude_code`` (default): the user's Claude Max login through the Claude Code CLI
  (:class:`rsg.llm.claude_code_client.ClaudeCodeClient`), one stateless CLI call per request,
  no retries (the coded scheduler is the retry), $0 billed within plan limits.
* ``anthropic``: the official ``anthropic`` SDK (:class:`CommanderAnthropicClient`): single shot,
  no tools, structured output via ``output_config.format``, prompt caching with a per-role TTL
  (1h for the sparse Opus calls, 5m otherwise), no thinking / effort / fallbacks for Haiku 4.5,
  ``max_retries=0``. **Built only when** ``RSG__COMMANDER__API_ENABLED`` is truthy AND the key
  variable is set; otherwise NotConfigured. Nothing in this package spends API money by default.

Clients are built lazily on first use, so offline tests and the sim never touch a CLI or a key.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Mapping

from rsg.core.errors import NotConfigured
from rsg.llm.base import LlmClient

from .config import CommanderConfig, RoleModel

COMPONENT = "commander.providers"
ROLES = ("commander", "escalation", "glance", "critic", "critic_opus")  # plus "direct2" (Direct v2's session provider)


def role_model(cfg: CommanderConfig, role: str) -> RoleModel | None:
    if role == "direct2":  # Direct v2's persistent session (rsg/commander/direct2.py): its own model / effort / step timeout
        d2 = cfg.direct2
        return RoleModel(model=d2.model, effort=d2.effort, timeout_s=min(600.0, float(d2.step_timeout_s)))
    if role == "commander":
        return cfg.commander
    if role in ("escalation", "critic_opus"):
        return cfg.escalation or (cfg.commander if role == "escalation" else cfg.critic)
    if role == "glance":
        return cfg.glance
    if role == "critic":
        return cfg.critic
    raise KeyError(role)


def _claude_code(settings: Any, ruleset: Any, rm: RoleModel) -> LlmClient:
    from rsg.llm.claude_code_client import ClaudeCodeClient

    s = settings.model_copy(deep=True)
    s.models.claude_code_model = rm.model
    s.models.claude_code_effort = rm.effort or "low"  # ignored for Haiku (no effort / thinking)
    s.models.claude_code_timeout_s = float(rm.timeout_s)
    s.models.claude_code_max_retries = 0
    return ClaudeCodeClient.from_settings(s, ruleset)


def _anthropic(cfg: CommanderConfig, rm: RoleModel, role: str, env: Mapping[str, str]) -> LlmClient:
    if not cfg.api_enabled:
        raise NotConfigured(COMPONENT, "the Anthropic API provider is off: set RSG__COMMANDER__API_ENABLED=1 (and approve a budget) to use it", config_key="commander.api_enabled")
    key = env.get(cfg.api_key_env)
    if not key:
        raise NotConfigured(COMPONENT, f"export {cfg.api_key_env} to use the Anthropic API provider", config_key="commander.api_key_env")
    import anthropic

    from rsg.llm.anthropic_client import AnthropicClientConfig

    haiku = rm.model.startswith("claude-haiku-")
    acfg = AnthropicClientConfig(
        model=rm.model,
        effort=rm.effort or "low",
        max_tokens=16000,
        fallbacks=None if haiku else "default",
        cache_ttl="1h" if role in ("escalation", "critic_opus") else "5m",
        request_timeout_s=float(rm.timeout_s),
        max_retries=0,
    )
    sdk = anthropic.AsyncAnthropic(api_key=key, timeout=acfg.request_timeout_s, max_retries=0)
    return CommanderAnthropicClient(sdk, acfg)


def _anthropic_client_cls() -> type:
    from rsg.llm.anthropic_client import AnthropicClient

    class _Client(AnthropicClient):  # type: ignore[misc, valid-type]
        """Single-shot Commander calls; Haiku 4.5 takes no thinking, no effort and no fallbacks."""

        def build_params(self, request: Any, messages: list[dict[str, Any]], *, final_round: bool) -> dict[str, Any]:
            params = super().build_params(request, messages, final_round=final_round)
            if self.config.model.startswith("claude-haiku-"):
                params.pop("thinking", None)
                params.get("output_config", {}).pop("effort", None)
                params.pop("fallbacks", None)
                params.pop("betas", None)
            return params

    return _Client


def CommanderAnthropicClient(sdk: Any, config: Any) -> LlmClient:  # noqa: N802 - a factory named like the class it builds
    return _anthropic_client_cls()(sdk, config)


ClientFactory = Callable[[str, RoleModel], LlmClient]


class RoleClients:
    """Lazy per-role clients. ``clients`` (tests, scripted fakes) take precedence over building."""

    def __init__(self, cfg: CommanderConfig, settings: Any = None, ruleset: Any = None, *, clients: Mapping[str, LlmClient] | None = None, factory: ClientFactory | None = None, env: Mapping[str, str] | None = None) -> None:
        self.cfg = cfg
        self.settings = settings
        self.ruleset = ruleset
        self._clients: dict[str, LlmClient] = dict(clients or {})
        self._factory = factory
        self._env = os.environ if env is None else env
        self.errors: dict[str, str] = {}

    def model(self, role: str) -> str | None:
        c = self._clients.get(role)
        if c is not None:
            return getattr(c, "model", None)
        rm = role_model(self.cfg, role)
        return None if rm is None else rm.model

    def timeout(self, role: str) -> float:
        rm = role_model(self.cfg, role)
        return 60.0 if rm is None else float(rm.timeout_s)

    def get(self, role: str) -> LlmClient:
        if role in self._clients:
            return self._clients[role]
        if role == "critic_opus" and "escalation" in self._clients and role_model(self.cfg, "critic_opus") == role_model(self.cfg, "escalation"):
            return self._clients["escalation"]
        rm = role_model(self.cfg, role)
        if rm is None:
            raise NotConfigured(COMPONENT, f"role {role} is off in this configuration")
        if role in self.errors:
            raise NotConfigured(COMPONENT, self.errors[role])
        try:
            if self._factory is not None:
                client = self._factory(role, rm)
            elif role == "direct2" and self.cfg.direct2.session_provider == "codex":
                # the OpenAI Codex CLI on the user's ChatGPT login (rsg/llm/codex_session.py)
                from rsg.llm.codex_session import CodexSessionProvider

                client = CodexSessionProvider.from_settings(self.settings, self.ruleset, model=rm.model, effort=rm.effort or "high")  # type: ignore[assignment]
            elif role == "direct2":
                # a session provider, not a one-shot client: Claude Code only (the Max login); scripted runs pass one in
                if self.cfg.provider != "claude_code":
                    raise NotConfigured(COMPONENT, f"Direct v2's persistent session needs provider claude_code (got {self.cfg.provider})")
                if self.settings is None:
                    raise NotConfigured(COMPONENT, "claude_code needs settings")
                from rsg.llm.claude_session import ClaudeSessionProvider

                client = ClaudeSessionProvider.from_settings(self.settings, self.ruleset, model=rm.model, effort=rm.effort or "medium")  # type: ignore[assignment]
            elif self.cfg.provider == "anthropic":
                client = _anthropic(self.cfg, rm, role, self._env)
            elif self.cfg.provider == "claude_code":
                if self.settings is None or self.ruleset is None:
                    raise NotConfigured(COMPONENT, "claude_code needs settings and a ruleset")
                client = _claude_code(self.settings, self.ruleset, rm)
            else:
                raise NotConfigured(COMPONENT, f"provider {self.cfg.provider!r} has no client builder here (scripted clients are passed in)")
        except NotConfigured as exc:
            self.errors[role] = str(exc)
            raise
        self._clients[role] = client
        return client

    def has(self, role: str) -> bool:
        try:
            self.get(role)
            return True
        except NotConfigured:
            return False


__all__ = ["ROLES", "CommanderAnthropicClient", "RoleClients", "role_model"]
