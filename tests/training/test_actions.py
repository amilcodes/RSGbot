"""Action schema and the VPT-style codec."""

import numpy as np
import pytest
from pydantic import ValidationError

from rsg.core.body import KeyState
from rsg.core.latency import MAX_ACTION_CHUNK_TICKS
from rsg.training.actions import (
    BUTTONS,
    NULL_ACTION,
    ActionChunk,
    ActionSpace,
    CameraQuantizer,
    PolicyAction,
    chunk_actions,
    split_camera,
)


def test_button_layout_is_fixed_and_excludes_pause_keys():
    assert len(BUTTONS) == 21
    assert "esc" not in {b.lower() for b in BUTTONS}
    assert BUTTONS[:9] == ("forward", "back", "left", "right", "jump", "sneak", "sprint", "attack", "use")
    with pytest.raises(ValidationError):
        ActionSpace(buttons=("forward",))


def test_camera_quantizer_defaults_match_vpt_shape():
    q = CameraQuantizer()
    assert q.n_bins == 11 and q.zero_bin == 5
    assert int(q.encode(0.0)) == 5
    assert float(q.decode(5)) == pytest.approx(0.0)
    # extremes clip into the outer bins
    assert int(q.encode(1000.0)) == 10 and int(q.encode(-1000.0)) == 0
    assert float(q.decode(10)) == pytest.approx(10.0)
    assert float(q.decode(0)) == pytest.approx(-10.0)


def test_camera_quantizer_is_monotone_symmetric_and_foveated():
    q = CameraQuantizer()
    xs = np.linspace(-10, 10, 401)
    idx = q.encode(xs)
    assert np.all(np.diff(idx) >= 0)
    assert np.array_equal(q.encode(-xs), q.n_bins - 1 - q.encode(xs))
    centres = q.bin_centres()
    gaps = np.diff(centres)
    # finer resolution near zero than at the edges (mu-law)
    assert gaps[q.zero_bin] < gaps[-1] and gaps[q.zero_bin - 1] < gaps[0]
    # every centre re-encodes to its own bin
    assert np.array_equal(q.encode(centres), np.arange(q.n_bins))


def test_camera_quantizer_rejects_bad_grid_and_bins():
    with pytest.raises(ValidationError):
        CameraQuantizer(max_deg=10, bin_deg=3)
    with pytest.raises(ValueError):
        CameraQuantizer().decode(11)


def test_encode_decode_round_trip():
    space = ActionSpace()
    a = PolicyAction(keys=KeyState(forward=True, sprint=True, attack=True), camera=(1.0, -0.5), hotbar=3, drop=True)
    e = space.encode(a)
    assert len(e.buttons) == 21 and sum(e.buttons) == 5
    back = space.decode(e.buttons, e.camera)
    assert back.keys == a.keys and back.hotbar == 3 and back.drop and not back.inventory
    # camera is quantised but keeps sign and rough magnitude
    assert back.d_yaw > 0 and back.d_pitch < 0
    assert space.round_trip(back) == back  # idempotent once quantised


def test_decode_multiple_hotbar_buttons_picks_lowest_slot():
    space = ActionSpace()
    b = np.zeros(21, dtype=np.uint8)
    b[BUTTONS.index("hotbar.7")] = 1
    b[BUTTONS.index("hotbar.2")] = 1
    assert space.decode(b, [5, 5]).hotbar == 1
    with pytest.raises(ValueError):
        space.decode(b[:5], [5, 5])
    with pytest.raises(ValueError):
        space.decode(b, [5])


def test_batch_encode_shapes():
    space = ActionSpace()
    bs, cs = space.encode_arrays([NULL_ACTION, PolicyAction(camera=(10.0, 10.0))])
    assert bs.shape == (2, 21) and cs.shape == (2, 2)
    assert cs.tolist() == [[5, 5], [10, 10]]
    eb, ec = space.encode_arrays([])
    assert eb.shape == (0, 21) and ec.shape == (0, 2)


def test_null_action_and_validation():
    assert NULL_ACTION.is_null()
    assert not PolicyAction(camera=(0.1, 0.0)).is_null()
    assert not PolicyAction(hotbar=0).is_null()
    with pytest.raises(ValidationError):
        PolicyAction(hotbar=9)
    with pytest.raises(ValidationError):
        PolicyAction(camera=(float("nan"), 0.0))


def test_chunks_are_one_or_two_ticks():
    assert MAX_ACTION_CHUNK_TICKS == 2
    ActionChunk.of(NULL_ACTION)
    ActionChunk.of(NULL_ACTION, NULL_ACTION)
    with pytest.raises(ValidationError):
        ActionChunk.of(NULL_ACTION, NULL_ACTION, NULL_ACTION)
    with pytest.raises(ValidationError):
        ActionChunk(actions=())
    chunks = chunk_actions([NULL_ACTION] * 5, 2)
    assert [c.ticks for c in chunks] == [2, 2, 1]
    with pytest.raises(ValueError):
        chunk_actions([NULL_ACTION], 3)


def test_split_camera_respects_per_tick_limit():
    parts = split_camera(25.0, -5.0, 10.0)
    assert len(parts) == 3
    assert sum(p[0] for p in parts) == pytest.approx(25.0)
    assert all(abs(p[0]) <= 10 and abs(p[1]) <= 10 for p in parts)
    assert split_camera(0.0, 0.0, 10.0) == [(0.0, 0.0)]
    with pytest.raises(ValueError):
        split_camera(1.0, 1.0, 0.0)
