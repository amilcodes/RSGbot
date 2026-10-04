"""world.command lines mapped onto the capability channels the client enforces."""

import pytest

from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.ruleset import Channel
from rsg.practice.command_policy import GATED_CHANNELS, required_channels, tokenize

S, T, L, F = Channel.SEED, Channel.SYNC_STEPPING, Channel.TEACHER_LABELS, Channel.MINEFLAYER_STATE_FULL


@pytest.mark.parametrize(
    ("command", "need"),
    [
        ("/time set day", set()),
        ("say run seed", set()),  # "run" only matters inside execute
        ("seed", {S}),
        ("/SEED", {S}),
        ("execute at @s run seed", {S}),
        ("execute as @a[name=run] at @s run rsgp labels once", {L}),
        ("execute as run run rsgp tick step 3", {T}),
        ("execute if entity @s run execute as @p run seed", {S}),
        ("rsgp", set()),  # help
        ("rsgp tick", {F}),  # bare tick = status
        ("rsgp tick status", {F}),
        ("rsgp tick freeze", {T}),
        ("rsgp tick rate 40", {T}),
        ("rsgp labels status", {L}),
        ("rsgp oracle sessions", {F}),
        ("rsgp scenario start fortress.blaze_bunker --variant 2", set()),
        ("rsgp validate run v14_boat_fall {\"height_min\": 5}", set()),
        ("function practice:all", set(GATED_CHANNELS)),
        ("execute as @p run function practice:all", set(GATED_CHANNELS)),
    ],
)
def test_required_channels(command, need):
    assert set(required_channels(command)) == need


def test_unknown_rsgp_subcommand_is_refused():
    with pytest.raises(PrivilegedChannelForbidden):
        required_channels("/rsgp warp 9")
    with pytest.raises(PrivilegedChannelForbidden):
        required_channels("execute run rsgp warp 9")


def test_tokenize_tolerates_quotes():
    assert tokenize('/rsgp scenario start "a b"') == ["rsgp", "scenario", "start", "a b"]
    assert tokenize('say "unbalanced') == ["say", '"unbalanced']
