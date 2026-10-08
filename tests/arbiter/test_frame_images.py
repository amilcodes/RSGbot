"""One frame encoder (cleanup A2-4): the Commander packet and the legacy skill picker send the same bytes."""

from types import SimpleNamespace

import numpy as np

from rsg.arbiter.vision_input import encode_frame
from rsg.commander import packet
from rsg.llm.images import encode_image, prepare_frame


def _frames():
    rng = np.random.default_rng(7)
    yield rng.integers(0, 256, (720, 1280, 3), dtype=np.uint8)  # downscaled
    yield rng.integers(0, 256, (200, 320, 4), dtype=np.uint8)  # BGRA, kept at its width
    yield rng.integers(0, 256, (300, 500), dtype=np.uint8)  # gray
    yield (rng.random((240, 400, 3)) * 300).astype(np.float32)  # clipped to uint8


def test_the_packet_and_the_skill_picker_share_one_encoder() -> None:
    assert packet.prepare_frame is prepare_frame and packet.encode_bgr is encode_image


def test_the_skill_picker_frame_is_the_packet_frame_byte_for_byte() -> None:
    for f in _frames():
        for fmt in ("jpeg", "png"):
            got = encode_frame(SimpleNamespace(pixels=f), width=384, fmt=fmt, jpeg_quality=80)
            px = prepare_frame(f, 384)
            want = encode_image(px, quality=80, fmt=fmt)
            assert got is not None and want is not None
            assert (got.data_b64, got.media_type, got.width, got.height) == (want.data_b64, want.media_type, want.width, want.height)
            assert got.width == min(384, f.shape[1]) and got.label == f"image 0: {got.width}x{got.height}, the current frame"


def test_frames_that_cannot_be_sent_are_none() -> None:
    assert prepare_frame(None, 768) is None
    assert prepare_frame(np.zeros((1, 1, 3), np.uint8), 768) is None
    assert prepare_frame(np.zeros((4, 4, 2), np.uint8), 768) is None
    assert encode_frame(None) is None
