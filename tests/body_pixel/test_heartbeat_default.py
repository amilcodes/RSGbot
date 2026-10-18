"""Live background input tolerates short agent stalls: the mod's heartbeat timeout defaults to 5 s (067074c; 2 s from
2026-10-08: at 500 ms, 12 lapses per attempt released held attack mid-log under load)."""

from rsg.shell.mod_input import DEFAULT_HEARTBEAT_S, DEFAULT_HEARTBEAT_TIMEOUT_MS


def test_heartbeat_timeout_tolerates_stalls_and_beats_stay_well_inside_it():
    assert DEFAULT_HEARTBEAT_TIMEOUT_MS == 5000
    assert DEFAULT_HEARTBEAT_S < DEFAULT_HEARTBEAT_TIMEOUT_MS / 1000.0 / 4
