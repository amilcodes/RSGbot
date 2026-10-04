"""Optional audio channel: onsets and side bearings on synthetic signals, templates, fail-closed source."""

import math

import numpy as np
import pytest

from rsg.core.availability import PLACEHOLDER_REGISTRY, Availability
from rsg.core.config import AudioConfig, Settings
from rsg.core.errors import NotConfigured
from rsg.core.observation import ReadingStatus
from rsg.core.registry import load_factory
from rsg.core.stamp import Stamp
from rsg.core.testing import ManualWall
from rsg.shell.audio import (
    UNCLASSIFIED_KEY,
    AudioTuning,
    LoopbackAudioSource,
    OnsetDetector,
    TemplateClassifier,
    audio_availability,
    audio_source_from_settings,
    log_spectrum,
    stereo_direction_deg,
)

SR = 48_000
N = int(SR * 0.05)


def tone(freq: float, amp: float, left: float = 1.0, right: float = 1.0) -> np.ndarray:
    t = np.arange(N) / SR
    s = amp * np.sin(2 * math.pi * freq * t)
    return np.stack([s * left, s * right], axis=1).astype(np.float32)


def noise(amp: float, seed: int = 0) -> np.ndarray:
    return (np.random.default_rng(seed).standard_normal((N, 2)) * amp).astype(np.float32)


def test_stereo_direction_is_a_side_not_a_direction():
    assert stereo_direction_deg(0.1, 0.1) == pytest.approx(0.0)
    assert stereo_direction_deg(0.0, 0.2) == pytest.approx(90.0)
    assert stereo_direction_deg(0.2, 0.0) == pytest.approx(-90.0)
    assert 0 < stereo_direction_deg(0.05, 0.15) < 90
    assert stereo_direction_deg(0.0001, 0.0001) is None  # too weak to say


def test_onset_detector_reports_bursts_with_their_side():
    det = OnsetDetector(AudioTuning())
    for i in range(20):
        assert det.feed(noise(0.002, i), float(i)) is None  # quiet background builds the floor
    cue = det.feed(tone(440.0, 0.3, left=0.2, right=1.0), 21.0)
    assert cue is not None and cue.cue.key == UNCLASSIFIED_KEY
    assert cue.cue.direction_deg is not None and cue.cue.direction_deg > 20  # to the right
    assert cue.cue.loudness is not None and cue.cue.loudness > -20
    assert det.feed(noise(0.002, 99), 22.0) is None


def test_template_classifier_names_only_matching_sounds(tmp_path):
    hiss = noise(0.3, 7)
    TemplateClassifier.save(tmp_path, "entity.creeper.primed", [hiss, noise(0.3, 8)])
    clf = TemplateClassifier.load_dir(tmp_path)
    hit = clf.classify(noise(0.3, 9))
    assert hit is not None and hit[0] == "entity.creeper.primed"
    assert clf.classify(tone(200.0, 0.3)) is None  # a pure tone is not a hiss
    det = OnsetDetector(AudioTuning(), clf)
    for i in range(10):
        det.feed(noise(0.001, 100 + i), float(i))
    cue = det.feed(noise(0.3, 11), 10.0)
    assert cue is not None and cue.cue.key == "entity.creeper.primed" and cue.confidence >= 0.9


def test_template_validation():
    with pytest.raises(ValueError):
        TemplateClassifier({"x": np.zeros(64)})
    with pytest.raises(ValueError):
        TemplateClassifier({"x": np.ones(10)})
    assert log_spectrum(np.zeros((0, 2), np.float32), 64).shape == (64,)


async def test_source_is_unavailable_until_capture_runs():
    src = LoopbackAudioSource("BlackHole 2ch")
    r = await src.read(None, Stamp(tick=0))
    assert r.status is ReadingStatus.UNAVAILABLE and r.value is None
    assert "LoopbackAudioSource" in "".join(PLACEHOLDER_REGISTRY)


async def test_source_reports_recent_cues_once_running():
    wall = ManualWall(100.0)
    src = LoopbackAudioSource("dev", wall=wall)
    src._stream = object()  # stands in for an open device stream
    for i in range(10):
        src.feed(noise(0.001, i))
    src.feed(tone(300.0, 0.4, left=1.0, right=0.1))
    r = await src.read(None, Stamp(tick=0))
    assert r.status is ReadingStatus.OK and len(r.value) == 1 and r.value[0].direction_deg < 0
    wall.advance(5.0)
    r = await src.read(None, Stamp(tick=0))
    assert r.value == ()


def test_factory_fails_closed():
    with pytest.raises(NotConfigured):
        audio_source_from_settings(Settings())
    with pytest.raises(NotConfigured):
        audio_source_from_settings(Settings(audio=AudioConfig(enabled=True)))
    fn = load_factory("rsg.shell.audio:audio_source_from_settings")  # the name the hybrid body loads
    with pytest.raises(NotConfigured):
        fn(Settings(audio=AudioConfig(enabled=True, device="BlackHole 2ch")))  # sounddevice is not installed here
    assert audio_availability(Settings()).availability is Availability.NOT_CONFIGURED
