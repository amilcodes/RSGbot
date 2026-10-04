"""Inverse dynamics: windows, example weighting, decoding, video labelling, metrics, placeholders."""

import importlib.util

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from rsg.core.body import KeyState
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.training.actions import BUTTONS, ActionSpace, PolicyAction
from rsg.training.episodes import ActionSource, EpisodeReader, EpisodeSource, EpisodeWriter, SegmentTag, SegmentWeights
from rsg.training.idm import (
    IdmExample,
    IdmModel,
    IdmPrediction,
    IdmTrainConfig,
    IdmVideoLabeler,
    IdmWindow,
    TorchIdmModel,
    VideoFrames,
    camera_r2,
    idm_input,
    decode_prediction,
    iter_windows,
    keypress_accuracy,
    train_idm,
    training_examples,
    window_indices,
)
from rsg.training.testing import make_manifest

W, H = 32, 18
SPACE = ActionSpace()
NB = SPACE.camera.n_bins


def _onehot(i: int) -> tuple[float, ...]:
    v = [0.0] * NB
    v[i] = 1.0
    return tuple(v)


def test_windows_are_non_causal_and_clamped():
    w = IdmWindow(before=2, after=3)
    assert w.length == 6
    assert window_indices(10, 0, w).tolist() == [0, 0, 0, 1, 2, 3]
    assert window_indices(10, 9, w).tolist() == [7, 8, 9, 9, 9, 9]
    assert window_indices(10, 5, w).tolist() == [3, 4, 5, 6, 7, 8]
    assert [c for c, _ in iter_windows(7, w, stride=3)] == [0, 3, 6]
    with pytest.raises(IndexError):
        window_indices(10, 10, w)
    with pytest.raises(ValueError):
        window_indices(0, 0, w)
    with pytest.raises(ValueError):
        list(iter_windows(5, w, stride=0))


def _episode(root, eid, source, n=8, **kw):
    m = make_manifest(eid, source=source, width=W, height=H, **kw)
    with EpisodeWriter(root, m) as wr:
        wr.begin_segment(SegmentTag.FORTRESS)
        for i in range(n):
            if i == 4:
                wr.end_segment(SegmentTag.FORTRESS)
            a = PolicyAction(keys=KeyState(attack=True)) if i % 2 else PolicyAction()
            by = ActionSource.HUMAN if source is EpisodeSource.HUMAN_INPUT_LOGGED else ActionSource.IDM
            wr.add_step(pixels=np.zeros((H, W, 3), np.uint8), tick=i, target=a, target_by=by)
    return EpisodeReader(root / eid)


def test_training_examples_weight_segments_and_null_actions(tmp_path):
    human = _episode(tmp_path, "human-1", EpisodeSource.HUMAN_INPUT_LOGGED)
    idm = _episode(tmp_path, "idm-1", EpisodeSource.IDM_LABELLED)
    ex = training_examples([human, idm], SegmentWeights(), null_weight=0.1)
    assert {e.episode_id for e in ex} == {"human-1"}  # IDM guesses never train the IDM
    w = {e.step: e.weight for e in ex}
    assert w[1] == 3.0 and w[0] == pytest.approx(0.3) and w[5] == 1.0 and w[4] == pytest.approx(0.1)
    assert len(training_examples([human], SegmentWeights(), null_weight=0.0)) == 4


def test_decode_prediction_and_confidence():
    bp = [0.0] * len(BUTTONS)
    bp[BUTTONS.index("forward")] = 0.9
    bp[BUTTONS.index("hotbar.3")] = 0.8
    pred = IdmPrediction(button_probs=tuple(bp), camera_probs=(_onehot(7), _onehot(5)))
    lab = decode_prediction(pred, SPACE, index=4)
    assert lab.index == 4 and lab.action.keys.forward and lab.action.hotbar == 2
    assert lab.action.d_yaw > 0 and lab.action.d_pitch == pytest.approx(0.0)
    assert lab.confidence == pytest.approx(0.8)
    soft = tuple(0.6 if i == 7 else 0.4 / (NB - 1) for i in range(NB))
    assert decode_prediction(IdmPrediction(button_probs=tuple(bp), camera_probs=(soft, _onehot(5))), SPACE).confidence == pytest.approx(0.6)
    with pytest.raises(ValueError):
        decode_prediction(IdmPrediction(button_probs=(0.5,), camera_probs=(_onehot(5), _onehot(5))), SPACE)
    with pytest.raises(ValueError):
        decode_prediction(IdmPrediction(button_probs=tuple(bp), camera_probs=((0.5,) * NB, _onehot(5))), SPACE)
    with pytest.raises(ValueError):
        decode_prediction(IdmPrediction(button_probs=tuple([1.5] + bp[1:]), camera_probs=(_onehot(5), _onehot(5))), SPACE)


class BrightnessIdm:
    """Toy IDM: 'attack' iff the centre frame is bright; yaw bin from the next frame's brightness."""

    window = IdmWindow(before=1, after=1)

    def predict(self, frames: np.ndarray) -> IdmPrediction:
        assert frames.shape[0] == 3
        centre = float(frames[1].mean()) / 255.0
        bp = [0.02] * len(BUTTONS)
        bp[BUTTONS.index("attack")] = centre
        return IdmPrediction(button_probs=tuple(bp), camera_probs=(_onehot(min(NB - 1, int(frames[2].mean()) // 25)), _onehot(5)))


def test_video_labeler_writes_idm_episode_with_confidence_gate(tmp_path):
    model = BrightnessIdm()
    assert isinstance(model, IdmModel)
    levels = [0, 250, 255, 128, 5]
    frames = np.stack([np.full((H, W, 3), v, np.uint8) for v in levels])
    labeler = IdmVideoLabeler(model, min_confidence=0.9)
    labels = labeler.label(frames)
    assert [lb.action.keys.attack for lb in labels] == [False, True, True, True, False]
    with EpisodeWriter(tmp_path, make_manifest("vod-1", source=EpisodeSource.IDM_LABELLED, width=W, height=H)) as w:
        kept = labeler.write_episode(frames, labels, w, times_s=[i * 0.05 for i in range(len(frames))])
    assert kept == 4  # the 128-level frame is a coin flip (confidence ~0.5) and gets no target
    r = EpisodeReader(tmp_path / "vod-1")
    steps = r.steps()
    assert all(s.tick is None for s in steps)  # video has no game ticks; none are invented
    assert [s.frame.wall_s for s in steps] == pytest.approx([0.0, 0.05, 0.1, 0.15, 0.2])
    assert steps[3].target is None and steps[3].target_by is ActionSource.NONE
    assert steps[1].target_by is ActionSource.IDM and steps[1].target_confidence >= 0.9
    with pytest.raises(ValueError):
        labeler.label(np.zeros((3, H, W), np.uint8))
    with EpisodeWriter(tmp_path, make_manifest("wrong", source=EpisodeSource.HUMAN_INPUT_LOGGED, width=W, height=H)) as w:
        with pytest.raises(ValueError):
            labeler.write_episode(frames, labels, w)
    with EpisodeWriter(tmp_path, make_manifest("vod-2", source=EpisodeSource.IDM_LABELLED, width=W, height=H)) as w:
        with pytest.raises(ValueError):
            labeler.write_episode(frames, labels, w, times_s=[0.0])


def test_video_frames_reads_a_local_file(tmp_path):
    path = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 20.0, (64, 36))
    if not writer.isOpened():
        pytest.skip("OpenCV build has no MJPG writer")
    for v in (10, 120, 240):
        writer.write(np.full((36, 64, 3), v, np.uint8))
    writer.release()
    vf = VideoFrames(path, size=(32, 18))
    arr, times = vf.read_all()
    assert arr.shape == (3, 18, 32, 3) and times == pytest.approx([0.0, 0.05, 0.1])
    assert [int(round(f.mean() / 10)) for f in arr] == [1, 12, 24]
    assert vf.read_all(limit=2)[0].shape[0] == 2 and vf.source_fps() == pytest.approx(20.0)
    with pytest.raises(FileNotFoundError):
        VideoFrames(tmp_path / "missing.mp4")
    with pytest.raises(ValueError):
        VideoFrames(path, target_fps=0)


def test_video_is_resampled_to_the_tick_rate(tmp_path):
    path = tmp_path / "speedrun60.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 60.0, (32, 24))
    if not writer.isOpened():
        pytest.skip("OpenCV build has no MJPG writer")
    for i in range(60):  # one second at 60 fps; the blue level encodes the frame index
        writer.write(np.full((24, 32, 3), (i * 4, 0, 0), np.uint8))
    writer.release()
    frames, times = VideoFrames(path).read_all()
    assert len(frames) == 20 and times == pytest.approx(np.arange(20) / 20.0)
    assert [int(round(f[..., 0].mean() / 4)) for f in frames] == list(range(0, 60, 3))  # every third frame
    assert len(VideoFrames(path, target_fps=None).read_all()[0]) == 60
    with pytest.raises(ValueError):
        VideoFrames(path, target_fps=120.0).read_all()  # cannot upsample
    labeler = IdmVideoLabeler(BrightnessIdm())
    with pytest.raises(ValueError):
        labeler.label_video(VideoFrames(path, target_fps=None))
    f20, t20, labels = labeler.label_video(VideoFrames(path), limit=5)
    assert len(f20) == len(t20) == len(labels) == 5


def test_torch_idm_input_matches_training_resize():
    window = np.zeros((3, 72, 128, 3), np.uint8)
    assert idm_input(window, (64, 36)).shape == (3, 36, 64, 3)
    assert idm_input(window, (128, 72)) is window
    with pytest.raises(ValueError):
        idm_input(np.zeros((72, 128, 3), np.uint8), (64, 36))


def test_metrics():
    t = np.array([[1, 0, 1], [0, 0, 1]])
    assert keypress_accuracy(t, t) == 1.0
    assert keypress_accuracy(np.array([[1, 1, 1], [0, 0, 1]]), t) == pytest.approx(5 / 6)
    with pytest.raises(ValueError):
        keypress_accuracy(t[:1], t)
    true = np.array([[1.0, -2.0], [0.5, 3.0], [-1.0, 0.0]])
    assert camera_r2(true, true) == 1.0
    assert camera_r2(np.zeros_like(true), true) < 0.1
    assert camera_r2(np.zeros(2), np.zeros(2)) == 1.0
    with pytest.raises(ValueError):
        camera_r2(np.zeros(1), np.zeros(1))


def test_heavy_parts_fail_closed(tmp_path):
    with pytest.raises(NotConfigured) as exc:
        TorchIdmModel(Settings())
    assert exc.value.config_key == "models.idm_weights_path"
    weights = tmp_path / "idm.pt"
    weights.write_bytes(b"x")
    s = Settings.model_validate({"models": {"idm_weights_path": str(weights)}})
    if importlib.util.find_spec("torch") is None:
        with pytest.raises(NotConfigured):
            TorchIdmModel(s)
        with pytest.raises(NotConfigured):
            train_idm([IdmExample(episode_id="e", step=0, weight=1.0)], [], IdmTrainConfig(out_path=tmp_path / "o.pt"))
    with pytest.raises(ValidationError):
        IdmTrainConfig(batch_size=0)
