"""F3+Esc is pressed as a real combo: F3 held across a frame before and after the Esc tap.

Live finding 2026-10-06: back-to-back F3 down / Esc tap / F3 up paused the client only while the
F3 overlay was hidden; with it shown the overlay toggled and the world kept running (12/12 pauses
after the fix, 0/6 before, with the overlay shown)."""

import time

from rsg.core.clock import PauseVariant


async def test_f3_esc_holds_f3_across_the_escape_tap(make_rig):
    rig = await make_rig()
    keys = rig.body.actuator.pause_keys
    stamps: list[tuple[str, str, float]] = []
    rig.client.backend.listener = lambda kind, args: stamps.append((kind, str(args[0]) if args else "", time.monotonic()))
    t0 = time.monotonic()
    await keys.press_pause(PauseVariant.F3_ESC)
    seq = [(k, a) for k, a, _ in stamps if k in ("key_down", "key_up")]
    assert seq == [("key_down", "f3"), ("key_down", "escape"), ("key_up", "escape"), ("key_up", "f3")]
    t = {(k, a): ts for k, a, ts in stamps}
    assert t[("key_down", "escape")] - t[("key_down", "f3")] >= keys.chord_gap_s * 0.9
    assert t[("key_up", "f3")] - t[("key_up", "escape")] >= keys.chord_gap_s * 0.9
    assert time.monotonic() - t0 < 1.0
    assert not rig.client.backend.down


async def test_esc_menu_is_a_plain_tap(make_rig):
    rig = await make_rig()
    rig.client.backend.events.clear()
    await rig.body.actuator.pause_keys.press_pause(PauseVariant.ESC_MENU)
    assert [e for e in rig.client.backend.events if e[0] in ("key_down", "key_up")] == [("key_down", ("escape",)), ("key_up", ("escape",))]
