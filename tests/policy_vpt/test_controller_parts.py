"""Learned controller, pure parts: preprocessing, action decoding against the vendored VPT
code, chunking, model specs, STEVE-1 prompt resolution, the native policy with a fake model."""

import io
import pickle
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from rsg.core.body import KeyState
from rsg.core.errors import NotConfigured
from rsg.core.observation import Frame
from rsg.motor.policy.actions import PolicyAction
from rsg.policy_vpt.chunking import ChunkConfig, as_policy_chunk, expand
from rsg.policy_vpt.conditioning import CLIP_BOS, CLIP_EOS, GoalResolver, clip_token_tensor, match_visual_prompt
from rsg.policy_vpt.decode import VPT_BUTTONS, VPT_CAMERA, camera_counts, decode_factored, encode_factored, gain_matches_vpt
from rsg.policy_vpt.model import ModelSpec, guess_model_file
from rsg.policy_vpt.policy import NativeVptPolicy, UnreadableSpec, native_policy_for
from rsg.policy_vpt.preprocess import PreprocessConfig, title_bar_rows, to_agent_rgb
from rsg.policy_vpt.testing import FakeVptModel, fake_spec
from rsg.policy_vpt.vendor import ensure_vendor_path


# -- preprocessing ------------------------------------------------------------------------------------------------
def _frame(h=1800, w=2880, title=56, seed=0):
    rng = np.random.default_rng(seed)
    px = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    px[:title] = 255  # window chrome
    return px


def test_preprocess_is_vpt_resize_of_rgb_content():
    px = _frame(h=1744 + 56)
    out = to_agent_rgb(Frame(frame_id=1, pixels=px, wall=0.0, meta={"title_bar_px": 56}))
    ref = cv2.resize(cv2.cvtColor(px[56:], cv2.COLOR_BGR2RGB), (128, 128), interpolation=cv2.INTER_LINEAR)
    assert out.shape == (128, 128, 3) and out.dtype == np.uint8
    assert np.array_equal(out, ref)


def test_title_bar_from_the_declared_content_height():
    px = _frame()
    assert title_bar_rows(px, {}, PreprocessConfig(content_height=1744)) == 56
    assert title_bar_rows(px, {}, PreprocessConfig(content_height=1800)) == 0
    assert title_bar_rows(px, {}, PreprocessConfig()) == 0  # unknown: nothing is cut
    assert title_bar_rows(px, {}, PreprocessConfig(content_height=1000)) == 0  # 800 rows is no title bar
    out = to_agent_rgb(px, PreprocessConfig(content_height=1744))
    assert np.array_equal(out, to_agent_rgb(px[56:], PreprocessConfig()))


def test_crop_16_9_keeps_the_centre():
    px = _frame(h=1744, w=2880, title=0)
    out = to_agent_rgb(px, PreprocessConfig(aspect="crop_16_9"))
    y0 = (1744 - 1620) // 2
    assert np.array_equal(out, to_agent_rgb(px[y0 : y0 + 1620], PreprocessConfig()))


# -- decoding ----------------------------------------------------------------------------------------------------
def test_button_order_and_camera_match_the_vendored_vpt():
    ensure_vendor_path()
    from vpt_lib.actions import ActionTransformer, Buttons

    assert tuple(Buttons.ALL) == VPT_BUTTONS
    at = ActionTransformer(camera_binsize=2, camera_maxval=10, camera_mu=10, camera_quantization_scheme="mu_law")
    for bins in [(5, 5), (0, 10), (3, 7), (10, 0), (6, 4)]:
        deg = at.undiscretize_camera(np.asarray(bins))
        a = decode_factored({"buttons": np.zeros(20), "camera": np.asarray(bins)})
        assert a.d_pitch == pytest.approx(deg[0]) and a.d_yaw == pytest.approx(deg[1])
    assert np.allclose(VPT_CAMERA.bin_centres()[5:], [0, 0.6154, 1.6095, 3.2154, 5.8095, 10.0], atol=1e-3)


def test_every_joint_action_decodes_to_known_inputs_only():
    ensure_vendor_path()
    from vpt_lib.action_mapping import CameraHierarchicalMapping

    m = CameraHierarchicalMapping(n_camera_bins=11)
    assert len(m.BUTTONS_COMBINATIONS) == 8641  # the joint head (VPT's comments say 8461: a typo)
    idx = np.arange(len(m.BUTTONS_COMBINATIONS))
    fac = m.to_factored({"buttons": idx[:, None], "camera": np.full((idx.size, 1), 60)})
    for row_b, row_c in zip(fac["buttons"], fac["camera"]):
        a = decode_factored({"buttons": row_b, "camera": row_c})
        assert set(a.model_dump()) == {"keys", "camera", "hotbar", "drop", "swap_offhand", "inventory", "cursor_px"}
        assert not a.swap_offhand and a.cursor_px is None
        if a.inventory:
            assert a.camera == (0.0, 0.0)  # inventory excludes camera moves


def test_decode_semantics_and_round_trip():
    f = encode_factored(PolicyAction(keys=KeyState(attack=True, forward=True), camera=(3.2154, -1.6095), hotbar=2))
    a = decode_factored(f)
    assert a.keys.attack and a.keys.forward and not a.keys.back and a.hotbar == 2
    assert a.d_yaw == pytest.approx(3.2154, abs=1e-3) and a.d_pitch == pytest.approx(-1.6095, abs=1e-3)
    batch = {k: v[None] for k, v in f.items()}  # a leading batch dim of 1 is fine
    assert decode_factored(batch) == a
    with pytest.raises(ValueError):
        decode_factored({"buttons": np.zeros(19), "camera": np.zeros(2)})


def test_camera_degrees_map_to_the_calibrated_gain():
    assert gain_matches_vpt(6.666666665076962)  # calibration/m-43f02f28a97d: 0.15 deg/count
    assert not gain_matches_vpt(10.0)
    a = PolicyAction(camera=(10.0, -0.6154))
    dx, dy = camera_counts(a, 6.6667, 6.6667)
    assert dx == pytest.approx(66.667, abs=1e-2) and dy == pytest.approx(-4.103, abs=1e-2)


# -- chunking ----------------------------------------------------------------------------------------------------
def test_chunk_expansion_modes():
    a = PolicyAction(keys=KeyState(attack=True), camera=(4.0, -2.0), hotbar=3, drop=True)
    assert expand(a, ChunkConfig(1)) == [a]
    first = expand(a, ChunkConfig(4, "first"))
    assert len(first) == 4 and first[0] == a
    assert all(t.keys.attack and t.camera == (0.0, 0.0) and t.hotbar is None and not t.drop for t in first[1:])
    spread = expand(a, ChunkConfig(4, "spread"))
    assert sum(t.d_yaw for t in spread) == pytest.approx(4.0) and spread[0].hotbar == 3 and spread[1].hotbar is None
    rep = expand(a, ChunkConfig(3, "repeat"))
    assert sum(t.d_yaw for t in rep) == pytest.approx(12.0)
    assert as_policy_chunk(a, ChunkConfig(5)).ticks == 2  # PolicySkill's cap
    with pytest.raises(ValueError):
        ChunkConfig(0)
    with pytest.raises(ValueError):
        ChunkConfig(11)


# -- specs ---------------------------------------------------------------------------------------------------------
def test_model_spec_from_weights_and_yaml(tmp_path):
    vpt = tmp_path / "vpt"
    vpt.mkdir()
    (vpt / "2x.model").write_bytes(b"x")
    (vpt / "rl-from-early-game-2x.weights").write_bytes(b"x")
    s = ModelSpec.from_path(vpt / "rl-from-early-game-2x.weights")
    assert s.kind == "vpt" and s.model_file == vpt / "2x.model" and not s.missing_files()
    st = tmp_path / "steve1"
    st.mkdir()
    assert guess_model_file(st / "steve1.weights", "steve1") == vpt / "2x.model"
    spec = tmp_path / "policy_vpt.yaml"
    spec.write_text("kind: steve1\nweights: steve1/steve1.weights\nprompt: wood\nchunk_ticks: 2\ndevice: cpu\ncond_scale: 6\n")
    s = ModelSpec.from_path(spec)
    assert s.kind == "steve1" and s.prompt == "wood" and s.chunk_ticks == 2 and s.device == "cpu" and s.cond_scale == 6.0
    assert s.model_file == (vpt / "2x.model").resolve()
    bad = tmp_path / "bad.yaml"
    bad.write_text("weights: a.weights\nturbo: true\n")
    with pytest.raises(ValueError):
        ModelSpec.from_path(bad)
    assert isinstance(native_policy_for(bad), UnreadableSpec)
    with pytest.raises(NotConfigured):
        native_policy_for(bad).load()
    assert ModelSpec.is_native("x.weights") and ModelSpec.is_native("x.yaml") and not ModelSpec.is_native("x.pt")


def test_native_policy_without_files_is_not_configured():
    p = NativeVptPolicy(fake_spec())
    assert p.availability().availability.value == "not_configured"
    with pytest.raises(NotConfigured):
        p.load()


# -- STEVE-1 prompts -----------------------------------------------------------------------------------------------
def test_prompt_keywords():
    assert match_visual_prompt("wood") == "wood"
    assert match_visual_prompt("chop down the tree") == "wood"
    assert match_visual_prompt("Mine some stone") == "dig"
    assert match_visual_prompt("cross the terrain") == "explore"
    assert match_visual_prompt("build a house") is None


def _prompt_dir(tmp_path, names=("wood", "dig", "explore")):
    for i, n in enumerate(names):
        (tmp_path / f"{n}.pkl").write_bytes(pickle.dumps(np.full(512, i, dtype=np.float32)))
    return tmp_path


def test_goal_resolver_visual_prompts_and_gated_text(tmp_path):
    r = GoalResolver(prompt_dir=_prompt_dir(tmp_path))
    g = r.resolve("chop the tree")
    assert g.source == "visual:wood" and g.embedding.shape == (1, 512) and g.embedding[0, 0] == 0
    assert r.resolve("dig").embedding[0, 0] == 1
    with pytest.raises(NotConfigured) as ei:
        r.resolve("build a house")
    assert "tokenizer" in ei.value.what_to_set


def test_clip_token_layout():
    t = clip_token_tensor([5, 6, 7])
    assert t.shape == (1, 77) and t[0, 0] == CLIP_BOS and list(t[0, 1:4]) == [5, 6, 7] and t[0, 4] == CLIP_EOS and t[0, 5:].sum() == 0
    assert clip_token_tensor(list(range(100)))[0, 76] == CLIP_EOS


# -- the native policy with a fake model ---------------------------------------------------------------------------
async def test_native_policy_decides_through_preprocess_and_decoder():
    script = [PolicyAction(keys=KeyState(forward=True), camera=(1.6095, 0.0)), PolicyAction(keys=KeyState(attack=True))]
    model = FakeVptModel(script)
    p = NativeVptPolicy(fake_spec(), model=model, preprocess=PreprocessConfig(content_height=1744))
    await p.reset("policy.explore")
    d1 = await p.decide(Frame(frame_id=1, pixels=_frame(), wall=0.0))
    d2 = await p.decide(_frame()[56:])
    assert model.resets == 1 and model.firsts == [True, False]
    assert d1.action.keys.forward and d1.action.d_yaw == pytest.approx(1.6095, abs=1e-3) and d2.action.keys.attack
    assert d1.infer_ms >= 0 and np.array_equal(model.seen[0], model.seen[1])  # the title bar was cut from the first
    from rsg.motor.policy.protocol import PolicyInput

    out = await p.act(PolicyInput(observation=None, frame=Frame(frame_id=3, pixels=_frame()[56:], wall=0.0), instruction="x", step=2))  # type: ignore[arg-type]
    assert out.chunk.ticks == 1 and out.chunk.actions[0].keys.forward
    with pytest.raises(NotConfigured):
        await p.decide(None)
    p.close()


async def test_steve1_reset_sets_the_goal_from_the_instruction(tmp_path):
    model = FakeVptModel([PolicyAction()])
    p = NativeVptPolicy(fake_spec("steve1", prompt="explore"), model=model, goals=GoalResolver(prompt_dir=_prompt_dir(tmp_path)))
    await p.reset("wood")
    assert p.goal_source == "visual:wood" and model.goals[-1][0, 0] == 0
    await p.reset("motor.policy_run {}")  # no prompt in the instruction: the spec's default
    assert p.goal_source == "visual:explore"
    p.close()
