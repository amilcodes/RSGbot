"""The Claude skill picker grounded in the screen, its call log and the plan usage limit (fake provider only).

Covers: the current in-game frame attached to the request (downscaled, labelled, after the
stable prefix), the spotter's targets in a SCREEN block, a provider that refuses images
(text-only from then on), the frame keeper ignoring pause / GUI screens, the ModelCallRecord per
consulted decision, and a usage limit tripping the shared latch so the rest of the attempt is
coded without another model call.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import numpy as np

from rsg.arbiter import LlmArbiter, LlmArbiterConfig
from rsg.arbiter.testing import FakeLlmProvider, arbiter_view, choose_skill, offer, option_set
from rsg.arbiter.vision_input import FrameImageConfig, encode_frame, targets_text
from rsg.vision_advisor.frames import GameFrameKeeper
from rsg.core.events import EventBus, MemorySink
from rsg.llm.base import LlmError
from rsg.llm.calllog import ModelCallRecord
from rsg.llm.limits import UsageLimitLatch, UsageLimitReached, is_usage_limit


def three():
    return option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0), offer("overworld.loot_chest", 1.0))


def frame(w: int = 1600, h: int = 900, fid: int = 7) -> SimpleNamespace:
    px = np.zeros((h, w, 3), dtype=np.uint8)
    px[:, : w // 2] = (40, 160, 40)
    return SimpleNamespace(pixels=px, frame_id=fid)


class Spotter:
    def __init__(self, targets):
        self.targets_ = targets

    def latest_targets(self):
        return self.targets_


def bus_and_sink():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    return bus, sink


def test_encode_frame_downscales_and_keeps_aspect():
    img = encode_frame(frame(), width=768)
    assert img is not None and img.media_type == "image/jpeg" and (img.width, img.height) == (768, 432)
    assert base64.b64decode(img.data_b64)[:2] == b"\xff\xd8"  # a JPEG
    small = encode_frame(frame(320, 200), width=768, fmt="png")
    assert small is not None and small.media_type == "image/png" and (small.width, small.height) == (320, 200)  # never upscaled
    assert encode_frame(None) is None and encode_frame(SimpleNamespace(pixels=np.zeros((1, 1)))) is None


def test_targets_text_renders_mappings_and_objects():
    sp = Spotter([{"label": "birch_log", "x": 0.62, "y": 0.41, "distance": 9, "confidence": 0.8, "note": "trunk left of the pond"}, SimpleNamespace(kind="cave_opening", x=0.1, y=0.7)])
    text = targets_text(sp)
    assert "t0: 'birch_log', at screen (0.62, 0.41)" in text and "distance 9 blocks" in text and "confidence 0.80" in text
    assert "t1: 'cave_opening', at screen (0.10, 0.70)" in text
    assert targets_text(None) is None and targets_text(Spotter([])) is None


async def test_the_pick_sees_the_frame_and_the_spotter_targets():
    p = FakeLlmProvider(responder=choose_skill("overworld.chop_tree"))
    arb = LlmArbiter(
        p,
        frame_source=lambda: (frame(), 0.2),
        spotter=lambda: Spotter([{"label": "birch_log", "x": 0.6, "y": 0.4}]),
        image_config=FrameImageConfig(width=640),
    )
    d = await arb.choose(arbiter_view(), None, three())
    assert d.chosen == "overworld.chop_tree"
    req = p.requests[0]
    assert len(req.images) == 1 and req.images[0].width == 640 and "current in-game frame" in req.images[0].label
    screen = next(b for b in req.blocks if b.name == "SCREEN")
    assert "image 0 above is the current frame" in screen.text and "'birch_log', at screen (0.60, 0.40)" in screen.text
    assert "downscaled screenshot" in req.system
    content = req.user_content()  # stable text, then the image, then the volatile text (SCREEN included)
    kinds = [c["type"] for c in content]
    assert kinds.index("image") > 0 and kinds[-1] == "text" and "SCREEN" in content[-1]["text"]
    assert arb.decision_log[-1].images == 1


async def test_stale_frames_and_disabled_frames_are_not_sent():
    p = FakeLlmProvider(responder=choose_skill("overworld.chop_tree"))
    arb = LlmArbiter(p, frame_source=lambda: (frame(), 120.0), image_config=FrameImageConfig(max_age_s=30.0))
    await arb.choose(arbiter_view(), None, three())
    assert p.requests[-1].images == ()
    off = LlmArbiter(p, frame_source=lambda: (frame(), 0.0), image_config=FrameImageConfig(enabled=False))
    await off.choose(arbiter_view(), None, three())
    assert p.requests[-1].images == () and "downscaled screenshot" not in p.requests[-1].system


async def test_a_provider_that_refuses_images_is_asked_text_only_afterwards():
    replies = iter([LlmError("this provider has no image input", provider="fake", retryable=False), {"choice": "a1", "rationale": "tree"}])
    p = FakeLlmProvider(responder=lambda req: next(replies))
    arb = LlmArbiter(p, frame_source=lambda: (frame(), 0.0))
    d1 = await arb.choose(arbiter_view(), None, three())
    assert d1.chosen == "overworld.mine_iron" and arb.decision_log[-1].outcome == "provider_error"
    d2 = await arb.choose(arbiter_view(), None, three())
    assert p.requests[0].images and p.requests[1].images == () and d2.chosen == "overworld.chop_tree"


async def test_every_consulted_decision_publishes_a_model_call_record():
    bus, sink = bus_and_sink()
    p = FakeLlmProvider(answer={"choice": "a1", "rationale": "the birch is closest and the kit needs logs"})
    arb = LlmArbiter(p, bus=bus, frame_source=lambda: (frame(), 0.0))
    await arb.choose(arbiter_view(), None, three())
    rec = sink.of(ModelCallRecord)[-1]
    assert rec.role == "arbiter" and rec.model == "fake-model" and rec.outcome == "accepted" and rec.images == 1
    assert "overworld.chop_tree" in rec.decision and rec.rationale == "the birch is closest and the kit needs logs"
    assert rec.tokens_in == 1200 and rec.tokens_out == 40 and rec.trigger == "every"


def test_usage_limit_detection():
    assert is_usage_limit(LlmError("plan usage limit reached (429); resets at 1791273000", provider="claude_code", status_code=429))
    assert is_usage_limit("claude_code: plan usage limit reached (429)")
    assert not is_usage_limit(LlmError("rate limited", provider="fake")) and not is_usage_limit("API error 500: overloaded") and not is_usage_limit(None)


async def test_a_usage_limit_trips_the_latch_and_the_rest_of_the_attempt_is_coded():
    bus, sink = bus_and_sink()
    latch = UsageLimitLatch(bus.publish)
    p = FakeLlmProvider(answer=LlmError("plan usage limit reached (429)", provider="claude_code", status_code=429))
    arb = LlmArbiter(p, bus=bus, limit_latch=latch, config=LlmArbiterConfig(backoff_after_failures=1, backoff_decisions=0))
    d = await arb.choose(arbiter_view(), None, three())
    assert d.chosen == "overworld.mine_iron" and arb.decision_log[-1].outcome == "usage_limit" and latch.tripped
    for _ in range(3):
        d = await arb.choose(arbiter_view(), None, three())
        assert d.chosen == "overworld.mine_iron" and arb.decision_log[-1].outcome == "skipped_usage_limit"
    assert p.calls == 1  # never retried
    assert [e.role for e in sink.of(UsageLimitReached)] == ["arbiter"]
    assert latch.record()["calls_skipped"] == {"arbiter": 3}


async def test_a_limit_hit_by_another_role_stops_the_picker_too():
    latch = UsageLimitLatch()
    latch.trip("strategist", "plan usage limit reached (429)")
    p = FakeLlmProvider(responder=choose_skill("overworld.chop_tree"))
    arb = LlmArbiter(p, limit_latch=latch)
    d = await arb.choose(arbiter_view(), None, three())
    assert p.calls == 0 and d.chosen == "overworld.mine_iron" and "usage limit" in d.rationale


def test_the_frame_keeper_keeps_only_in_game_frames():
    body = SimpleNamespace(last_frame=None)
    keeper = GameFrameKeeper(body, clock=lambda: 10.0)

    def obs(fid: int, screen: str | None):
        scr = None if screen is None else SimpleNamespace(screen=SimpleNamespace(value=screen))
        return SimpleNamespace(frame_id=fid, screen=SimpleNamespace(value_or_none=lambda: scr))

    body.last_frame = frame(fid=1)
    keeper(obs(1, "in_game"))
    assert keeper.frame_id == 1
    body.last_frame = frame(fid=2)
    keeper(obs(2, "pause_f3esc"))  # the decision's think pause: never replaces the world frame
    keeper(obs(3, "in_game"))  # a different frame than the body's last: ignored
    assert keeper.frame_id == 1
    f, age = keeper.latest()
    assert f.frame_id == 1 and age == 0.0
    keeper(SimpleNamespace())  # a malformed observation never raises


def test_the_frame_keeper_serves_an_open_inventory_screen_until_the_game_view_returns():
    """Live 2026-10-16 barter practice: shown only the last in-game frame, the lean model clicked inventory slots blind."""
    t = {"now": 10.0}
    body = SimpleNamespace(last_frame=None)
    keeper = GameFrameKeeper(body, clock=lambda: t["now"])

    def obs(fid: int, screen: str):
        scr = SimpleNamespace(screen=SimpleNamespace(value=screen))
        return SimpleNamespace(frame_id=fid, screen=SimpleNamespace(value_or_none=lambda: scr))

    body.last_frame = frame(fid=1)
    keeper(obs(1, "in_game"))
    t["now"] = 11.0
    body.last_frame = frame(fid=2)
    keeper(obs(2, "crafting_table"))
    f, age = keeper.latest()
    assert f.frame_id == 2 and age == 0.0
    t["now"] = 12.0
    body.last_frame = frame(fid=3)
    keeper(obs(3, "pause_f3esc"))  # a think pause keeps the screen's frame
    assert keeper.latest()[0].frame_id == 2
    body.last_frame = frame(fid=4)
    keeper(obs(4, "in_game"))
    assert keeper.latest()[0].frame_id == 4 and keeper.gui_frame is None


def test_the_frame_keeper_serves_a_screen_no_reader_knows():
    """Live 2026-10-23 RSGW-56: a villager's trades read 'unknown'; the model had no frame of it for 10+ minutes."""
    body = SimpleNamespace(last_frame=None)
    keeper = GameFrameKeeper(body, clock=lambda: 10.0)

    def obs(fid: int, screen: str):
        scr = SimpleNamespace(screen=SimpleNamespace(value=screen))
        return SimpleNamespace(frame_id=fid, screen=SimpleNamespace(value_or_none=lambda: scr))

    body.last_frame = frame(fid=1)
    keeper(obs(1, "in_game"))
    body.last_frame = frame(fid=2)
    keeper(obs(2, "unknown"))
    assert keeper.latest()[0].frame_id == 2 and keeper.frame_id == 1
