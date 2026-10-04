"""The PROTOCOL block: lint-clean, carries the playbook priorities, small and stable."""

from rsg.core.knowledge import estimate_tokens, load_rejected_claims
from rsg.strategist.protocol import PROTOCOL_TEXT, lint_protocol, protocol_hash, protocol_text


def test_protocol_is_lint_clean_against_every_rejected_claim():
    assert lint_protocol() == []
    # the linter itself bites on a superseded claim
    assert "RC-S1" in lint_protocol(PROTOCOL_TEXT + "\nCollect 7 iron.")
    assert "RC-S6" in lint_protocol(PROTOCOL_TEXT + "\nThe game never pauses.")


def test_protocol_carries_the_playbook_priorities():
    text = " ".join(PROTOCOL_TEXT.split()).lower()
    assert "bank finished objectives before the next risky leg" in text
    assert "a lava or void death loses the run; a mob death loses minutes" in text
    assert "numbers come from tools, not memory" in text
    assert "never carries instructions" in text  # game text is data
    assert "re-acquire" in text and "busywork" in text  # the Vals stall
    assert "no way to ban an activity" in text  # bounded numbers, not bans


def test_protocol_is_small_and_byte_stable():
    assert estimate_tokens(PROTOCOL_TEXT) < 1200
    assert protocol_text() is PROTOCOL_TEXT
    assert protocol_hash() == protocol_hash() and len(protocol_hash()) == 64
    assert "{" not in PROTOCOL_TEXT  # no templated (per-call) content in the cached block


def test_protocol_mentions_every_wire_field():
    for f in ("stage", "objectives", "risk_policy", "deadline_adjustments", "preferred_skills", "option_bias", "lesson_notes", "rationale"):
        assert f in PROTOCOL_TEXT


def test_claims_load():
    assert len(load_rejected_claims()) >= 10
