"""The state, teacher and hybrid bodies cannot exist in ruleset runs (capability tokens)."""

import pytest

from rsg.core.clock import GameClock
from rsg.core.config import Settings
from rsg.core.errors import CapabilityError, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.events import EventBus
from rsg.core.registry import body_factory
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, _unsafe_reset_active_ruleset_for_tests, install_ruleset
from rsg.bodies.hybrid import build_hybrid_body
from rsg.bodies.state import build_state_body
from rsg.bodies.state.client import StateBridgeClient, TeacherBridgeClient
from rsg.bodies.state.fake_bridge import FakeBridge
from rsg.bodies.state.process import BridgeProcess
from rsg.bodies.state.recorder import TeacherRecorder
from rsg.bodies.state.testing import core_facts, rehearsal_tokens, session_config_for_tests, teacher_tokens
from rsg.bodies.state.transport import MemoryTransport


@pytest.mark.parametrize("tier", [TimingTier.PAUSE, TimingTier.REALTIME])
def test_ruleset_runs_cannot_mint_bridge_tokens(tier):
    rs = install_ruleset(Ruleset.ruleset_run(tier))
    for ch in (Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL, Channel.MINEFLAYER_STATE_FULL, Channel.TEACHER_LABELS):
        with pytest.raises(PrivilegedChannelForbidden):
            rs.require(ch)


@pytest.mark.parametrize("tier", [TimingTier.PAUSE, TimingTier.REALTIME])
def test_builders_refuse_ruleset_modes(tier):
    rs = install_ruleset(Ruleset.ruleset_run(tier))
    with pytest.raises(PrivilegedChannelForbidden):
        build_state_body(Settings(), rs, GameClock(), EventBus(), transport=MemoryTransport(FakeBridge()))
    with pytest.raises(PrivilegedChannelForbidden):
        build_hybrid_body(Settings(), rs, GameClock(), EventBus(), [], transport=MemoryTransport(FakeBridge()))
    with pytest.raises(RulesetViolation):
        body_factory("state", rs)


def test_tokens_from_a_rehearsal_cannot_be_reused_under_a_ruleset_run():
    _, tokens = rehearsal_tokens()
    _unsafe_reset_active_ruleset_for_tests()
    install_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE))
    with pytest.raises((CapabilityError, PrivilegedChannelForbidden)):
        StateBridgeClient(*tokens, transport=MemoryTransport(FakeBridge()), config=session_config_for_tests())


def test_client_needs_both_tokens():
    rs, tokens = rehearsal_tokens()
    with pytest.raises(CapabilityError):
        StateBridgeClient(tokens[0], transport=MemoryTransport(FakeBridge()), config=session_config_for_tests())
    with pytest.raises(CapabilityError):
        StateBridgeClient(transport=MemoryTransport(FakeBridge()), config=session_config_for_tests())


def test_teacher_variant_needs_the_full_state_token():
    rs, tokens = rehearsal_tokens()
    with pytest.raises(PrivilegedChannelForbidden):
        rs.require(Channel.MINEFLAYER_STATE_FULL)  # rehearsal students never hold it
    with pytest.raises(CapabilityError):
        TeacherBridgeClient(*tokens, transport=MemoryTransport(FakeBridge()), config=session_config_for_tests())
    with pytest.raises(CapabilityError):
        build_state_body(Settings(), rs, GameClock(), EventBus(), *tokens, transport=MemoryTransport(FakeBridge()), teacher=True, facts=core_facts())


def test_teacher_tokens_build_the_teacher_variant():
    rs, tokens = teacher_tokens()
    body = build_state_body(Settings(), rs, GameClock(), EventBus(), *tokens, transport=MemoryTransport(FakeBridge(allow_full=True)), teacher=True, facts=core_facts())
    assert body.kind.value == "state"


def test_offline_sim_mode_is_refused_by_the_registry():
    rs = install_ruleset(Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST))
    with pytest.raises(RulesetViolation):
        build_state_body(Settings(), rs, GameClock(), EventBus(), transport=MemoryTransport(FakeBridge()))


def test_recorder_needs_teacher_labels_token(tmp_path):
    _, tokens = rehearsal_tokens()
    with pytest.raises(CapabilityError):
        TeacherRecorder(*tokens, root=tmp_path)


def test_bridge_process_privileges():
    rs, tokens = rehearsal_tokens(TimingTier.REALTIME)
    with pytest.raises(CapabilityError):
        BridgeProcess(*tokens, settings=Settings(), allow_full=True)
    with pytest.raises(CapabilityError):
        BridgeProcess(*tokens, settings=Settings(), allow_freeze=True)  # realtime rehearsal: no freeze excuse
    with pytest.raises(CapabilityError):
        BridgeProcess(*tokens, settings=Settings(), allow_commands=True)


def test_pause_tier_rehearsal_may_enable_only_the_freeze():
    _, tokens = rehearsal_tokens(TimingTier.PAUSE)
    p = BridgeProcess(*tokens, settings=Settings(), allow_freeze=True, world="fake")
    argv = p.argv()
    assert "--allow-freeze" in argv and "--allow-commands" not in argv and "--allow-full" not in argv
    assert argv[argv.index("--rcon-password-env") + 1] == "RSG_RCON_PASSWORD"  # the name, never the password
    with pytest.raises(CapabilityError):
        BridgeProcess(*tokens, settings=Settings(), allow_commands=True, world="fake")  # mirror spectate / mob caps


def test_teacher_may_start_a_full_bridge():
    rs, tokens = teacher_tokens()
    p = BridgeProcess(*tokens, rs.require(Channel.COMMANDS), settings=Settings(), allow_full=True, allow_commands=True)
    assert {"--allow-full", "--allow-commands"} <= set(p.argv())
