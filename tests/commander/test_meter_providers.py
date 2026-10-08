"""Cost meter (shadow pricing, budgets), providers (API off by default, Haiku params), config."""

import pytest

from rsg.commander.config import CommanderConfig, load_config
from rsg.commander.meter import CommanderMeter, cost_profile, image_tokens
from rsg.commander.providers import CommanderAnthropicClient, RoleClients
from rsg.core.errors import NotConfigured
from rsg.llm.base import ContextBlock, LlmRequest, TokenUsage


def test_shadow_pricing_and_billing():
    m = CommanderMeter(CommanderConfig())
    u = TokenUsage(input_tokens=2042, output_tokens=700, cache_read_tokens=6800)
    shadow = m.record("commander", "claude_code", "claude-sonnet-5-5", u, 4.0, "ok")
    assert shadow == pytest.approx((2042 * 2 + 700 * 10 + 6800 * 0.2) / 1e6)  # the design's $0.0124 Sonnet call
    assert m.billed_usd == 0.0  # the Max plan bills nothing
    h = m.record("glance", "anthropic", "claude-haiku-4-5", TokenUsage(input_tokens=1350, output_tokens=60), 1.0, "ok")
    assert h == pytest.approx((1350 * 1 + 60 * 5) / 1e6) and m.billed_usd == pytest.approx(h)
    s = m.summary()
    assert s["calls_by_model"]["commander:claude-sonnet-5-5"]["shadow_estimated"] is True
    assert image_tokens(768, 432) == 442


def test_budgets_scale_with_the_segment():
    cfg = CommanderConfig(igt_budget_s=600.0)
    assert cfg.max_calls("commander") == 7 and cfg.max_calls("glance") == 20
    assert cfg.budget_usd() == pytest.approx(5.0 / 6)
    m = CommanderMeter(cfg)
    for _ in range(7):
        m.record("commander", "claude_code", "claude-sonnet-5-5", None, 1.0, "ok")
    ok, why = m.allow("commander")
    assert not ok and "call budget" in why
    m.record("escalation", "claude_code", "claude-opus-5-5", TokenUsage(output_tokens=60000), 1.0, "ok")
    assert m.level() >= 1.0 and not m.allow("glance")[0]


def test_cost_profile_matches_the_design():
    # 2026-10-07: the top-level role (escalation + irreversible critic) moved from Opus 5.5 to
    # Opus 5.5 at the user's request (DECISIONS 22:35 [models]; Fable 5.1 14:40-22:35 was ~$4.5); the default profile
    # is ~$2.8 at API prices (the Max login bills $0 within plan limits).
    p = cost_profile(60, "default")
    assert 2.0 < p["usd_per_attempt"] < 5.5
    assert p["rows"]["escalation"]["usd_per_call"] > cost_profile(60, "default")["rows"]["commander"]["usd_per_call"]


def test_opus_is_the_top_level_model_and_fable_stays_priced():
    """DECISIONS 22:35 [models]: Opus 5.5 is the top-level model again (escalation and Direct v2); Fable stays selectable."""
    from rsg.commander.config import FABLE, OPUS
    from rsg.commander.meter import COMMANDER_PRICES

    cfg = CommanderConfig()
    assert cfg.escalation is not None and cfg.escalation.model == OPUS == "claude-opus-5-5"
    assert cfg.direct2.model == OPUS
    assert OPUS in COMMANDER_PRICES and FABLE in COMMANDER_PRICES
    m = CommanderMeter(cfg)
    assert m.record("escalation", "claude_code", FABLE, TokenUsage(input_tokens=1000, output_tokens=100), 1.0, "ok") > 0


def test_api_provider_is_off_unless_enabled_and_keyed():
    rc = RoleClients(CommanderConfig(provider="anthropic"), env={"ANTHROPIC_API_KEY": "sk-test"})
    with pytest.raises(NotConfigured, match="API_ENABLED"):
        rc.get("commander")
    rc2 = RoleClients(CommanderConfig(provider="anthropic", api_enabled=True), env={})
    with pytest.raises(NotConfigured, match="ANTHROPIC_API_KEY"):
        rc2.get("glance")
    rc3 = RoleClients(CommanderConfig(provider="anthropic", api_enabled=True), env={"ANTHROPIC_API_KEY": "sk-test"})
    c = rc3.get("glance")  # built, never called
    assert c.model == "claude-haiku-4-5" and c.config.max_retries == 0 and c.config.fallbacks is None
    assert rc3.get("escalation").config.cache_ttl == "1h" and rc3.get("commander").config.cache_ttl == "5m"


def test_haiku_requests_carry_no_thinking_effort_or_fallbacks():
    from rsg.llm.anthropic_client import AnthropicClientConfig

    req = LlmRequest(system="s", blocks=(ContextBlock(name="X", text="y"),), output_schema={"type": "object"})
    h = CommanderAnthropicClient(object(), AnthropicClientConfig(model="claude-haiku-4-5", effort="low", fallbacks=None))
    p = h.build_params(req, [h.first_user_message(req)], final_round=True)
    assert "thinking" not in p and "effort" not in p["output_config"] and "fallbacks" not in p
    assert p["output_config"]["format"]["type"] == "json_schema"
    s = CommanderAnthropicClient(object(), AnthropicClientConfig(model="claude-sonnet-5-5", effort="low"))
    ps = s.build_params(req, [s.first_user_message(req)], final_round=True)
    assert ps["thinking"] == {"type": "adaptive"} and ps["output_config"]["effort"] == "low" and ps["fallbacks"] == "default"


def test_claude_code_options_omit_effort_and_disable_thinking_for_haiku():
    from rsg.llm.claude_code_client import AuthStatus, ClaudeCodeClient, ClaudeCodeClientConfig, _CallState

    class _SDK:
        def ClaudeAgentOptions(self, **kw):  # noqa: N802
            return kw

    req = LlmRequest(system="s", blocks=(ContextBlock(name="X", text="y"),), output_schema={"type": "object"})
    auth = AuthStatus(logged_in=True, auth_method="claude.ai")
    for model, has in (("claude-haiku-4-5", False), ("claude-sonnet-5-5", True)):
        c = ClaudeCodeClient(ClaudeCodeClientConfig(model=model), cli_path="/bin/true", auth=auth, sdk=_SDK(), query_fn=lambda **k: None)
        opts = c.build_options(req, None, _CallState("claude_code", model, None))
        assert ("effort" in opts) is has
        assert opts["thinking"] == ({"type": "adaptive"} if has else {"type": "disabled"})


def test_config_env_overrides(tmp_path):
    cfg = load_config(tmp_path / "missing.yaml", env={"RSG__COMMANDER__API_ENABLED": "1", "RSG__COMMANDER__JSON": '{"checkin": {"cadence_s": 4}}'})
    assert cfg.api_enabled and cfg.checkin.cadence_s == 4
    assert load_config(tmp_path / "missing.yaml", env={}).provider == "claude_code"
