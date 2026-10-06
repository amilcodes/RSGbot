"""Hearing (subtitle keys against the jar, key normalisation, text fallback) and check six (the arrow
model, the hypothesis, and the paused look-around on SimBody under both arrow geometries)."""

import json
import os
import zipfile

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.core.body import LookMode
from rsg.core.observation import Detection, Subtitle, SubtitleDirection
from rsg.core.outcome import Outcome
from rsg.core.ruleset import TimingTier
from rsg.core.units import Dimension, wrap_degrees
from rsg.skills.survival import SurvivalSkill
from rsg.skills.survival.base import make_spec
from rsg.skills.survival.checksix import Hypothesis, LocStatus, ThreatCue, bin_centre, check_six, consistent, newest_health, relative, side_margin_for, usable_pitch
from rsg.skills.survival.hearing import MOB_SOUNDS, class_of_detection, class_of_key, detections_of, heard, jar_keys, normalise_key

OW = Dimension.OVERWORLD


# --- hearing ----------------------------------------------------------------------------------------------------------


def test_every_hearing_key_exists_in_the_1_16_1_jar():
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar or not os.path.exists(jar):
        pytest.skip("RSG__PATHS__CLIENT_JAR_PATH not set")
    with zipfile.ZipFile(jar) as z:
        lang = json.loads(z.read("assets/minecraft/lang/en_us.json"))
    missing = sorted(k for k in jar_keys() if k not in lang)
    assert missing == []


def test_key_forms_and_classes():
    assert normalise_key("subtitles.entity.zombie.ambient") == normalise_key("entity.zombie.ambient") == "entity.zombie.ambient"
    assert class_of_key("subtitles.entity.skeleton.shoot") == ("skeleton", "attack")
    assert class_of_key("entity.magma_cube.jump") == ("magma_cube", "presence")
    assert class_of_key("entity.zombie.death") == ("zombie", "death")
    assert class_of_detection("entity.minecraft.cave_spider") == "spider"
    assert class_of_detection("entity.minecraft.zombified_piglin") == "zombified_piglin"
    assert class_of_detection("entity.minecraft.zombie_villager") == "zombie_villager"
    dets = (Detection(cls="entity.minecraft.zombified_piglin", confidence=1.0), Detection(cls="entity.minecraft.zombie", confidence=1.0))
    assert [d.cls for d in detections_of(dets, ("zombie",))] == ["entity.minecraft.zombie"]  # not the zombified piglin


def test_heard_reads_every_key_form_and_falls_back_to_text_only_for_a_none_key():
    subs = (
        Subtitle(text="x", key="subtitles.entity.zombie.ambient", age_s=0.5),
        Subtitle(text="Zombie groans", key=None, age_s=0.1),
        Subtitle(text="y", key="entity.zombie.hurt", age_s=0.2),
    )
    assert len(heard(subs, "zombie")) == 1  # the None key needs the language table
    assert len(heard(subs, "zombie", lang={"subtitles.entity.zombie.ambient": "Zombie groans"})) == 2
    assert len(heard(subs, "zombie", kinds=("hurt",))) == 1
    assert heard(subs, "zombie", max_age_s=0.3, lang={"subtitles.entity.zombie.ambient": "Zombie groans"})[0].text == "Zombie groans"
    assert MOB_SOUNDS["stray"].attack == ("entity.skeleton.shoot",)  # strays shoot with the skeleton's line


# --- the arrow model --------------------------------------------------------------------------------------------------


def test_union_arrow_model():
    # facing south (yaw 0): east (yaw -90) is on the left, west (yaw 90) on the right
    assert relative(0.0, -90.0) == 90.0 and relative(0.0, 90.0) == -90.0
    assert consistent(SubtitleDirection.NONE, 0.0) and consistent(SubtitleDirection.NONE, 55.0) and consistent(SubtitleDirection.BOTH, 180.0)
    assert not consistent(SubtitleDirection.NONE, 90.0)
    assert consistent(SubtitleDirection.LEFT, 90.0) and consistent(SubtitleDirection.LEFT, 179.0) and not consistent(SubtitleDirection.LEFT, -90.0)
    assert consistent(SubtitleDirection.RIGHT, -170.0) and not consistent(SubtitleDirection.RIGHT, 20.0)
    # both geometries: vanilla gives behind an arrow, the legacy sim gives it none; both are kept
    assert consistent(SubtitleDirection.LEFT, 170.0) and consistent(SubtitleDirection.NONE, 170.0)


def test_side_arrows_of_climbers_and_pitched_reads():
    """The vanilla overlay's cone is 3-D: a creeper on a ledge or a spider on the wall can show a side arrow
    only a few degrees off the look; an arrow read with the look pitched far up or down is not used."""
    assert not consistent(SubtitleDirection.LEFT, 10.0)  # a level zombie: at least 30 off the look
    assert consistent(SubtitleDirection.LEFT, 10.0, side_margin_for("creeper"))
    assert side_margin_for("zombie") == 30.0 and side_margin_for(None) == 0.0 and side_margin_for("spider") == 0.0
    assert usable_pitch(None) and usable_pitch(10.0) and not usable_pitch(45.0) and not usable_pitch(-40.0)


def test_newest_cue_health_is_the_reference():
    cues = [ThreatCue(mob_class="zombie", health=20.0, tick=10), ThreatCue(mob_class="skeleton", health=14.0, tick=90)]
    assert newest_health(cues, 11.0) == 14.0  # not the older, higher reading (a fall since would read as contact)
    assert newest_health([ThreatCue(mob_class="zombie", health=20.0)], 11.0) == 11.0  # undated: the health now


def test_hypothesis_narrows_and_never_empties():
    h = Hypothesis()
    h.intersect_arrow(SubtitleDirection.LEFT, 0.0)  # somewhere left (east-ish) of a south-facing player
    b, arc = h.centre()
    assert arc < 180.0 and b is not None and -180.0 <= b <= 0.0
    h.intersect_arrow(SubtitleDirection.NONE, -90.0)  # facing east, no arrow: ahead (east) or behind (west)
    b2, arc2 = h.centre()
    assert arc2 <= arc and abs(wrap_degrees(b2 + 90.0)) <= 60.0
    before = list(h.allowed)
    h.intersect_arrow(SubtitleDirection.RIGHT, -90.0)  # contradiction: kept, never emptied
    assert h.allowed == before or any(h.allowed)
    h2 = Hypothesis()
    h2.look(0.0, 40.0, clear=False)  # unknown detections: looked at, nothing removed
    assert all(h2.allowed) and h2.unlooked_gain(0.0, 40.0) == 0
    h2.look(180.0, 40.0, clear=True)
    assert not any(h2.allowed[i] for i in range(36) if abs(wrap_degrees(bin_centre(i) - 180.0)) <= 40.0)


# --- check six on SimBody -------------------------------------------------------------------------------------------


def _probe_skill(cues, record, **kw):
    async def body(run, _p):
        loc = await check_six(run, cues, **kw)
        record.append(loc)
        run.add_evidence(loc.evidence)
        return run.succeeded(loc.summary())

    return SurvivalSkill(make_spec("survival.test_check_six", "test", None, 600, 2000), body)


def _tunnel(seed: int, model: str, *, blind: bool = False):
    cfg = {"subtitle_arrow_model": model}
    if blind:
        cfg["perception_dropout"] = {"detections": 1.0}
    w = tk.flat_world(seed=seed, day_time=18000, **cfg)
    tk.fill(w, -4, 70, -20, 4, 74, 20, "minecraft:stone")
    tk.fill(w, 0, 70, -20, 0, 71, 20, "minecraft:air")
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    z = w.spawn_mob("zombie", OW, (0.5, 70.0, -8.5), persistent=True)
    return w, z


def _record_looks(w):
    turns = []
    orig = w.action_look

    def look(yaw, pitch, mode):
        if mode is LookMode.REL:
            turns.append(yaw)
        return orig(yaw, pitch, mode)

    w.action_look = look
    return turns


@pytest.mark.parametrize("seed", range(6))
async def test_check_six_finds_the_zombie_behind_in_paused_steps(make_harness, run_skill, seed):
    model = ("axes_30", "front_cone_60")[seed % 2]
    w, z = _tunnel(seed, model)
    h = await make_harness(w)
    turns = _record_looks(w)
    arrow = SubtitleDirection.BOTH if model == "axes_30" else SubtitleDirection.LEFT if seed % 4 == 1 else SubtitleDirection.RIGHT
    rec = []
    out = await run_skill(h, _probe_skill([ThreatCue(mob_class="zombie", arrow=arrow, yaw=0.0, health=20.0)], rec))
    loc = rec[0]
    assert out.status.value == "succeeded"
    assert loc.status is LocStatus.LOCALISED and loc.cls == "zombie" and loc.distance is not None
    assert abs(wrap_degrees(loc.bearing_deg - 180.0)) <= 15.0
    assert turns and max(abs(t) for t in turns) <= 90.0 + 1e-6  # never more than 90 degrees per step
    assert loc.steps <= 6 and loc.pauses >= 1  # move-pause-check in the pause tier
    assert abs(wrap_degrees(w.player.yaw - 180.0)) <= 20.0  # ends facing the threat


async def test_check_six_realtime_does_not_pause(make_harness, run_skill):
    w, _ = _tunnel(3, "axes_30")
    h = await make_harness(w, tier=TimingTier.REALTIME)
    rec = []
    await run_skill(h, _probe_skill([ThreatCue(mob_class="zombie", arrow=SubtitleDirection.BOTH, yaw=0.0)], rec, mode="realtime"))
    assert rec[0].status is LocStatus.LOCALISED and rec[0].pauses == 0


async def test_unknown_detections_are_never_clear(make_harness, run_skill):
    w, _ = _tunnel(5, "axes_30", blind=True)
    h = await make_harness(w)
    rec = []
    await run_skill(h, _probe_skill([ThreatCue(mob_class="zombie", arrow=SubtitleDirection.BOTH, yaw=0.0)], rec))
    loc = rec[0]
    assert loc.status is not LocStatus.LOCALISED and not loc.detections_known
    # nothing was ruled out by looking: the hypothesis still holds the whole no-arrow set
    assert loc.arc_deg >= 120.0


async def test_nothing_heard_through_rock_is_unlocalised_with_known_detections(make_harness, run_skill):
    w = tk.flat_world(seed=2, day_time=18000)
    tk.fill(w, -4, 70, -20, 4, 74, 20, "minecraft:stone")
    tk.fill(w, 0, 70, -20, 0, 71, 20, "minecraft:air")
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    w.spawn_mob("zombie", OW, (3.5, 70.0, 0.5), persistent=True)  # inside the rock to the east... (in a pocket)
    tk.fill(w, 3, 70, 0, 3, 71, 0, "minecraft:air")
    h = await make_harness(w)
    rec = []
    await run_skill(h, _probe_skill([ThreatCue(mob_class="zombie", arrow=SubtitleDirection.LEFT, yaw=0.0)], rec))
    loc = rec[0]
    assert loc.status is not LocStatus.LOCALISED and loc.detections_known


async def test_a_cue_read_pitched_does_not_narrow_the_search(make_harness, run_skill):
    """A LEFT arrow read while looking 45 degrees down (bridging, mining) says little about the bearing."""
    arcs = {}
    for pitch in (0.0, 45.0):
        w, _ = _tunnel(5, "axes_30", blind=True)
        h = await make_harness(w)
        rec = []
        await run_skill(h, _probe_skill([ThreatCue(mob_class="zombie", arrow=SubtitleDirection.LEFT, yaw=0.0, pitch=pitch)], rec, max_steps=1))
        arcs[pitch] = rec[0].arc_deg
    assert arcs[45.0] > arcs[0.0]


async def test_cleared_all_only_when_every_allowed_direction_was_seen_clear(make_harness, run_skill):
    """T15 ("heard through the walls") needs every direction looked at; a spent step budget is not that."""

    def world():
        w = tk.flat_world(seed=2, day_time=18000)
        tk.fill(w, -4, 70, -20, 4, 74, 20, "minecraft:stone")
        tk.fill(w, 0, 70, -20, 0, 71, 20, "minecraft:air")
        tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
        w.spawn_mob("zombie", OW, (3.5, 70.0, 0.5), persistent=True)  # behind rock
        tk.fill(w, 3, 70, 0, 3, 71, 0, "minecraft:air")
        return w

    rec = []
    h = await make_harness(world())
    await run_skill(h, _probe_skill([ThreatCue(mob_class="zombie", arrow=SubtitleDirection.NONE, yaw=0.0)], rec))
    assert rec[0].status is LocStatus.UNLOCALISED and rec[0].cleared_all
    rec2 = []
    h2 = await make_harness(world())
    await run_skill(h2, _probe_skill([ThreatCue(mob_class="zombie", arrow=SubtitleDirection.NONE, yaw=0.0)], rec2, max_steps=1))
    assert not rec2[0].cleared_all
