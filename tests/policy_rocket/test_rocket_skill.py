"""policy_rocket.interact offline: fakes for ROCKET-3 and SAM 2 on the simulator.

Preprocessing and goal-view alignment, the previous-action feed, params, the safety filter,
goal checks per interaction, mask rejection, re-pointing through a fake spotter, settings,
abort and registration. No torch, no weights, no game input.
"""

from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from rsg.bodies.sim.testkit import flat_world, place_player, set_block
from rsg.core.body import KeyState
from rsg.core.observation import Detection, Frame
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillRegistry
from rsg.core.units import BlockPos, Vec3
from rsg.motor import MotorConfig, register
from rsg.motor.context import MotorContext
from rsg.motor.policy.actions import PolicyAction
from rsg.policy_rocket.controller import Interaction
from rsg.policy_rocket.policy import NULL_ENV, PointTarget, env_action
from rsg.policy_rocket.preprocess import OBS_SIZE, goal_view, to_rocket_rgb
from rsg.policy_rocket.safety import RocketActionFilter, pattern_hits_forbidden, task_safety
from rsg.policy_rocket.skills import PROTECTED_SKILL_NAME, SKILL_NAME, RocketInteractParams, RocketInteractSkill
from rsg.policy_rocket.testing import FakeSegmenter, fake_rocket_policy
from rsg.policy_vpt.safety import TaskActionFilter
from rsg.policy_vpt.testing import StaticFrameSource

FOV70 = {"motor_config": MotorConfig(fov_deg=70.0)}
ATTACK = PolicyAction(keys=KeyState(attack=True))
FWD = PolicyAction(keys=KeyState(forward=True))
USE = PolicyAction(keys=KeyState(use=True))
CENTRE = (160.0, 90.0)  # StaticFrameSource frames are 320x180
LOG = {"interaction": "mine", "target_pixel": CENTRE, "blocks": ["minecraft:*_log"], "items": ["minecraft:*_log"]}


def tree_world(block="minecraft:oak_log", z=2):
    w = flat_world(seed=1, half=20)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    for dy in range(4):
        set_block(w, 0, 70 + dy, z, block)
    return w


async def run(h, params, *, policy, protected=False, budget=None, repointer=None, **extras):
    skill = RocketInteractSkill(policy, protected=protected, sleep=lambda s: None, repointer=repointer)
    extras = {"frame_source": StaticFrameSource(), **FOV70, **extras}
    out = await h.run_skill(skill, params, tick_budget=budget, **extras)
    return out, skill


# -- preprocessing --------------------------------------------------------------------------------------------------
def _frame(h=1800, w=2880, title=56, seed=0):
    rng = np.random.default_rng(seed)
    px = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    px[:title] = 0
    return Frame(frame_id=7, pixels=px, wall=0.0, meta={"title_bar_px": title})


def test_rocket_frame_is_the_minestudio_squash_of_the_content():
    f = _frame()
    out = to_rocket_rgb(f)
    ref = cv2.resize(cv2.cvtColor(f.pixels[56:], cv2.COLOR_BGR2RGB), (OBS_SIZE, OBS_SIZE), interpolation=cv2.INTER_LINEAR)
    assert out.shape == (224, 224, 3) and out.dtype == np.uint8 and np.array_equal(out, ref)


def test_goal_mask_is_cropped_with_the_image():
    f = _frame()
    mask = np.zeros(f.pixels.shape[:2], bool)
    mask[56 + 872 - 100 : 56 + 872 + 100, 1340:1540] = True  # a box centred in the content
    rgb, m, frac = goal_view(f, mask)
    assert np.array_equal(rgb, to_rocket_rgb(f))
    ys, xs = np.nonzero(m)
    assert m.dtype == np.uint8 and set(np.unique(m)) == {0, 1}
    assert abs(ys.mean() - 111.5) < 2 and abs(xs.mean() - 111.5) < 2  # still centred after cutting the title bar
    assert abs(frac - (200 * 200) / (1744 * 2880)) < 1e-6
    with pytest.raises(ValueError):
        goal_view(f, mask[:-1])


def test_previous_action_in_env_layout():
    a = PolicyAction(keys=KeyState(attack=True, forward=True), camera=(3.0, -1.0), hotbar=2)
    env = env_action(a)
    assert env["attack"] == 1 and env["forward"] == 1 and env["hotbar.3"] == 1 and env["jump"] == 0
    pitch, yaw = env["camera"]
    assert pitch == pytest.approx(-1.0, abs=0.7) and yaw == pytest.approx(3.21, abs=0.01)  # snapped to VPT's mu-law bins
    assert NULL_ENV["camera"] == [0.0, 0.0] and not any(v for k, v in NULL_ENV.items() if k != "camera")


def test_point_target_validation():
    with pytest.raises(ValueError):
        PointTarget()
    with pytest.raises(ValueError):
        PointTarget(box=(10, 10, 5, 20))
    t = PointTarget(xy=(10.0, 20.0), box=(0.0, 0.0, 30.0, 40.0))
    assert t.inside(30, 40) and not t.inside(29, 40)
    assert t.scaled(0.5).xy == (5.0, 10.0) and t.scaled(0.5).box == (0.0, 0.0, 15.0, 20.0)


# -- params -----------------------------------------------------------------------------------------------------------
def test_params_per_interaction():
    RocketInteractParams.model_validate(LOG)
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({**LOG, "target_box": [0, 0, 10, 10]})  # pixel and box
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({**LOG, "items": []})  # mine needs hotbar evidence
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({**LOG, "blocks": ["minecraft:*"]})  # would match chests and beds
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({**LOG, "blocks": ["minecraft:*_bed"]})
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({"interaction": "hunt", "target_pixel": CENTRE, "items": ["minecraft:beef"]})  # no entity
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({"interaction": "use", "target_pixel": CENTRE, "blocks": ["minecraft:crafting_table"]})  # no evidence
    with pytest.raises(ValidationError):
        RocketInteractParams.model_validate({**LOG, "target_class": "dragon"})
    RocketInteractParams.model_validate({"interaction": "approach", "target_box": [0, 0, 10, 10], "target_pos": [3, 70, 4]})
    assert pattern_hits_forbidden("minecraft:*_log") is None and pattern_hits_forbidden("minecraft:*chest") == "minecraft:chest"


# -- the mine path end to end -----------------------------------------------------------------------------------------
async def test_mine_points_once_and_succeeds_on_hotbar_evidence(harness):
    h = await harness(tree_world())
    pol, model, seg = fake_rocket_policy([ATTACK])
    out, skill = await run(h, LOG, policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "*_log: 0 -> 1" in out.evidence[0].summary
    assert len(seg.calls) == 1 and seg.calls[0]["xy"] == CENTRE and seg.calls[0]["shape"] == (180, 320)
    assert len(model.goals) == 1 and model.goals[0]["interaction"] == int(Interaction.MINE) == 2
    assert model.goals[0]["mask"].sum() > 0
    st = skill.stats
    assert st["mode"] == "realtime" and st["chunk_ticks"] == 2 and st["attack_ticks"] > 0
    assert st["rocket"]["goal"]["point_in_mask"] is True and st["rocket"]["visibility"]["n"] == st["steps"]
    assert st["fov"]["in_force"] == 70.0
    # previous-action feed: nothing on the first step, then the action that was executed
    assert model.prev[0] is None and model.prev[1] == env_action(ATTACK)
    assert h.world.player.keys == KeyState()


async def test_mine_never_hits_a_block_outside_its_patterns(harness):
    h = await harness(tree_world("minecraft:oak_planks"))
    pol, _, _ = fake_rocket_policy([ATTACK])
    out, skill = await run(h, {**LOG, "max_ticks": 40}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.budget_exhausted"
    assert skill.stats["vetoes"]["task.attack_block_not_allowed"] > 0 and skill.stats["attack_ticks"] == 0


async def test_fraction_coordinates_and_box_prompts(harness):
    h = await harness(tree_world())
    pol, _, seg = fake_rocket_policy([ATTACK])
    out, _ = await run(h, {**LOG, "target_pixel": [0.5, 0.5], "coords": "fraction"}, policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED and seg.calls[0]["xy"] == CENTRE
    h2 = await harness(tree_world())
    pol2, model2, seg2 = fake_rocket_policy([ATTACK])
    params = {k: v for k, v in LOG.items() if k != "target_pixel"}
    out2, _ = await run(h2, {**params, "target_box": [140, 70, 180, 110]}, policy=pol2)
    assert out2.status is OutcomeStatus.SUCCEEDED and seg2.calls[0]["box"] == (140.0, 70.0, 180.0, 110.0)
    assert model2.goals[0]["mask"].sum() > 0


async def test_target_outside_the_frame_and_stale_frames(harness):
    h = await harness(tree_world())
    pol, _, _ = fake_rocket_policy([ATTACK])
    out, _ = await run(h, {**LOG, "target_pixel": [400, 90]}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.target_outside_frame"
    out, _ = await run(h, {**LOG, "frame_id": 999}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.target_stale"
    out, _ = await run(h, {**LOG, "frame_id": 1}, policy=pol)  # the first grab of a fresh source is frame 1
    assert out.status is OutcomeStatus.SUCCEEDED


async def test_bad_masks_are_rejected_before_anything_moves(harness):
    h = await harness(tree_world())
    for seg, why in ((FakeSegmenter(score=0.2), "SAM score"), (FakeSegmenter(radius_frac=5.0), "covers"), (FakeSegmenter(mask_fn=lambda f, xy, box: np.zeros(f.shape[:2], bool)), "empty")):
        pol, model, _ = fake_rocket_policy([ATTACK], segmenter=seg)
        out, skill = await run(h, LOG, policy=pol)
        assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.mask_rejected" and why in out.detail
        assert model.seen == [] and skill.stats["rocket"]["goal"]["mask_score"] >= 0


# -- the other interactions -------------------------------------------------------------------------------------------
async def test_approach_succeeds_when_the_target_block_is_in_reach(harness):
    h = await harness(tree_world(z=7))
    pol, model, _ = fake_rocket_policy([FWD, USE])
    out, skill = await run(h, {"interaction": "approach", "target_pixel": CENTRE, "blocks": ["minecraft:oak_log"]}, policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "within reach" in out.evidence[0].summary and model.goals[0]["interaction"] == int(Interaction.APPROACH)
    assert skill.stats["vetoes"].get("task.use", 0) > 0  # approach never right-clicks


async def test_approach_to_a_known_position(harness):
    h = await harness(flat_world(seed=1, half=30))
    pol, _, _ = fake_rocket_policy([FWD])
    out, _ = await run(h, {"interaction": "approach", "target_pixel": CENTRE, "target_pos": [0.5, 70, 8.5], "radius": 2.0}, policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED and "blocks from" in out.evidence[0].summary


async def test_hunt_needs_the_detector(harness, monkeypatch):
    from rsg.motor.sense import Snapshot

    h = await harness(tree_world())
    pol, model, _ = fake_rocket_policy([ATTACK])
    monkeypatch.setattr(Snapshot, "detections", property(lambda self: None))  # no detector running
    hunt = {"interaction": "hunt", "target_pixel": CENTRE, "target_entity": "entity.minecraft.cow", "items": ["minecraft:beef"]}
    out, _ = await run(h, hunt, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.detections_unavailable"
    assert model.goals == []  # refused before segmenting


async def test_hunt_hits_only_the_cow_in_the_simulator(harness):
    w = flat_world(seed=1, half=20)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=27.0)  # the cow's centre near the crosshair (no entity sizes in the fact base yet: 15 degree cone)
    cow = w.spawn_mob("cow", w.player.dim, (0.5, 70.0, 2.3))
    cow.ai = lambda world: None
    h = await harness(w)
    swing = PolicyAction(keys=KeyState(attack=True))
    pol, model, _ = fake_rocket_policy([swing, PolicyAction()])  # an entity hit is one press: press, release, press ...
    out, skill = await run(h, {"interaction": "hunt", "target_pixel": CENTRE, "target_entity": "entity.minecraft.cow", "items": ["minecraft:beef"], "max_ticks": 200}, policy=pol)
    assert model.goals[0]["interaction"] == int(Interaction.HUNT) == 0
    hits = w.events("player_attack")
    assert hits and all(e.data["target"] == "cow" for e in hits) and cow.health < 10.0
    assert not any(e.data["digging"] for e in w.events("player_swing"))  # never a swing at a block
    assert skill.stats["rocket"]["vetoes"].get("attack_no_detections", 0) == 0
    # the simulator's knockback moves the cow off the crosshair and a fake policy does not follow it,
    # so the kill itself is not asserted: the goal check needs beef in the hotbar
    assert out.reason in ("core.ok", "policy.budget_exhausted")


async def test_use_opens_the_crafting_table(harness):
    w = flat_world(seed=1, half=20)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    set_block(w, 0, 71, 2, "minecraft:crafting_table")
    h = await harness(w)
    pol, model, _ = fake_rocket_policy([USE, PolicyAction()])
    out, skill = await run(h, {"interaction": "use", "target_pixel": CENTRE, "blocks": ["minecraft:crafting_table"], "screen": "crafting_table", "max_ticks": 100}, policy=pol)
    assert model.goals[0]["interaction"] == int(Interaction.USE) == 3
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail, skill.stats.get("vetoes"), skill.stats["rocket"]["vetoes"])
    assert "crafting_table screen opened" in out.evidence[0].summary


async def test_protected_targets_need_the_protected_skill(harness):
    h = await harness(tree_world())
    pol, _, _ = fake_rocket_policy([ATTACK])
    hunt = {"interaction": "hunt", "target_pixel": CENTRE, "target_entity": "entity.minecraft.villager", "items": ["minecraft:emerald"], "max_ticks": 20}
    out, _ = await run(h, hunt, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.protected_target"
    out, _ = await run(h, hunt, policy=pol, protected=True)
    assert out.reason != "policy_rocket.protected_target"
    out, _ = await run(h, {**hunt, "target_entity": "entity.minecraft.enderman"}, policy=pol, protected=True)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.refused_target"


# -- the safety filter ------------------------------------------------------------------------------------------------
def _snap(**kw):
    base = dict(f3=object(), targeted_block=BlockPos(0, 71, 2), targeted_block_id="minecraft:grass_block", detections=(), position=Vec3(0.5, 70.0, 0.5))
    base.update(kw)
    return SimpleNamespace(**base)


def _det(cls, yaw=1.0, pitch=1.0, dist=2.5):
    return Detection(cls=f"entity.minecraft.{cls}", yaw_offset_deg=yaw, pitch_offset_deg=pitch, distance_est=dist, confidence=0.9)


async def _mc(harness):
    h = await harness(flat_world(seed=1))
    ctx, lease = await h.context(SimpleNamespace(skill="t", params={}, tick_budget=10, call_id="x"))  # type: ignore[arg-type]
    return MotorContext(ctx), lease


def _filter(mc, interaction, **kw):
    inner = TaskActionFilter(mc, task_safety(interaction, blocks=tuple(kw.get("blocks", ())), target_entity=kw.get("target_entity")))
    return RocketActionFilter(mc, inner, interaction, **kw)


async def test_hunting_hits_only_the_target_with_the_detector_running(harness):
    mc, lease = await _mc(harness)
    f = _filter(mc, "hunt", target_entity="entity.minecraft.cow")
    assert f.apply(ATTACK, _snap(detections=(_det("cow"),))).keys.attack
    assert not f.apply(ATTACK, _snap(detections=None)).keys.attack  # no detector: never
    assert not f.apply(ATTACK, _snap(detections=(_det("cow", yaw=40.0),))).keys.attack  # not under the crosshair
    assert not f.apply(ATTACK, _snap(detections=(_det("cow", dist=9.0),))).keys.attack  # out of reach
    for other in ("villager", "iron_golem", "zombified_piglin", "piglin", "zombie"):
        assert not f.apply(ATTACK, _snap(detections=(_det("cow"), _det(other)))).keys.attack, other
    assert not f.apply(ATTACK, _snap(detections=(_det("cow"),), targeted_block_id="minecraft:chest", targeted_block=BlockPos(0, 71, 1))).keys.attack
    assert {"attack_no_detections", "attack_target_not_under_crosshair", "attack_other_entity_near_crosshair", "attack_forbidden_block"} <= set(f.vetoes)
    # an explicitly targeted protected mob may be hit (policy_rocket.interact_protected); other protected ones still not
    near_block = _snap(detections=(_det("cow", dist=2.5),), targeted_block=BlockPos(0, 70, 1))  # ground 1.5 blocks away, cow behind it
    assert not f.apply(ATTACK, near_block).keys.attack
    # with hitbox sizes known, a close mob counts as under the crosshair well off its centre
    from rsg.perception.detector.entity_sizes import EntitySize

    f._sizes = SimpleNamespace(size=lambda cls: EntitySize("cow", 0.9, 1.4, None, ()))
    assert f.target_extent_deg("entity.minecraft.cow", 2.0)[1] == pytest.approx(19.29, abs=0.01)
    assert f.apply(ATTACK, _snap(detections=(_det("cow", pitch=17.0, dist=2.0),))).keys.attack
    assert not f.apply(ATTACK, _snap(detections=(_det("cow", pitch=17.0, dist=3.0),))).keys.attack
    g = _filter(mc, "hunt", target_entity="entity.minecraft.villager")
    assert g.apply(ATTACK, _snap(detections=(_det("villager"),))).keys.attack
    assert not g.apply(ATTACK, _snap(detections=(_det("villager"), _det("iron_golem")))).keys.attack
    lease.release()


async def test_use_and_mine_rules(harness):
    mc, lease = await _mc(harness)
    u = _filter(mc, "use", blocks=("minecraft:crafting_table",))
    table = _snap(targeted_block_id="minecraft:crafting_table")
    assert u.apply(USE, table).keys.use
    assert not u.apply(USE, _snap(targeted_block_id="minecraft:chest")).keys.use
    assert not u.apply(USE, _snap(targeted_block_id="minecraft:crafting_table", targeted_block=BlockPos(0, 71, 9))).keys.use  # out of reach
    assert not u.apply(USE, _snap(targeted_block_id="minecraft:crafting_table", detections=(_det("cow"),))).keys.use
    assert not u.apply(ATTACK, table).keys.attack and u.vetoes["attack_during_use"] == 1
    ue = _filter(mc, "use", target_entity="entity.minecraft.cow")
    assert ue.apply(USE, _snap(detections=(_det("cow"),))).keys.use and not ue.apply(USE, _snap(detections=None)).keys.use
    m = _filter(mc, "mine", blocks=("minecraft:*_log",))
    assert m.apply(ATTACK, _snap(targeted_block_id="minecraft:oak_log")).keys.attack
    assert not m.apply(ATTACK, _snap(targeted_block_id="minecraft:oak_log", detections=(_det("villager"),))).keys.attack
    assert not m.apply(USE, _snap()).keys.use
    a = _filter(mc, "approach", blocks=("minecraft:oak_log",))
    assert a.apply(ATTACK, _snap(targeted_block_id="minecraft:tall_grass")).keys.attack and not a.apply(ATTACK, _snap(targeted_block_id="minecraft:oak_log")).keys.attack
    bad = PolicyAction(keys=KeyState(forward=True), drop=True, inventory=True, hotbar=3)
    out = m.apply(bad, _snap())
    assert not out.drop and not out.inventory and out.hotbar is None and out.keys.forward
    lease.release()


# -- re-pointing ----------------------------------------------------------------------------------------------------
class FakeSpotter:
    """Enough of rsg.vision_advisor.VisionAdvisor for re-pointing."""

    def __init__(self, answer=(150.0, 80.0)):
        self.answer = answer
        self.calls = []
        self.available = True

    def frame_for(self, frame_id):
        return None

    async def spot(self, goal, views, *, state=None, decision_key=None, view_notes=()):
        from rsg.vision_advisor.types import SpotResult, SpotStatus, SpotTarget

        self.calls.append((goal, views, decision_key))
        if self.answer is None:
            return SpotResult(SpotStatus.OK, (), "nothing")
        return SpotResult(SpotStatus.OK, (SpotTarget(goal.classes[0], 0, self.answer[0], self.answer[1], 0.9, subtype="oak"),), "a tree", frame_ids=(views[0].frame_id,), view_sizes=(views[0].size,))


def _lost_then_found(step):
    return 0.05 if step < 5 else 0.9  # lost for the first decisions only


async def test_lost_target_is_re_pointed_through_the_spotter_while_paused(harness):
    w = tree_world(z=9)
    h = await harness(w, tier=TimingTier.PAUSE)
    spotter = FakeSpotter()
    paused = []

    def script(img, step):
        paused.append(h.clock.paused)
        return (FWD, _lost_then_found(step)) if step < 40 else (ATTACK, 0.9)

    pol, model, seg = fake_rocket_policy(script, visibility=None)
    params = {**LOG, "target_class": "tree_trunk", "lost_ticks": 16, "max_ticks": 2000}
    out, skill = await run(h, params, policy=pol, vision_advisor=spotter)
    rk = skill.stats["rocket"]
    assert len(spotter.calls) == 1 and spotter.calls[0][0].classes[0].value == "tree_trunk"
    assert len(rk["repoints"]) == len(spotter.calls) and rk["repoints"][0]["xy"] == [150.0, 80.0]
    assert len(seg.calls) == 1 + len(spotter.calls) and len(model.goals) == 1 + len(spotter.calls)
    assert model.goals[1]["reset_memory"] is True and skill.stats["mode"] == "pause_chunked"
    assert all(paused[:4])  # the walking decisions (and the re-point) happen with the world paused
    assert rk["world_paused_for_goal"] and not h.clock.paused
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail, rk)


async def test_lost_target_without_a_spotter_fails_cleanly(harness):
    h = await harness(tree_world(z=9), tier=TimingTier.PAUSE)
    pol, _, _ = fake_rocket_policy([FWD], visibility=0.01)
    out, skill = await run(h, {**LOG, "target_class": "tree_trunk", "lost_ticks": 8}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy_rocket.target_lost"
    assert h.world.player.keys == KeyState() and not h.clock.paused
    spotter = FakeSpotter(answer=None)
    out, _ = await run(h, {**LOG, "target_class": "tree_trunk", "lost_ticks": 8}, policy=pol, vision_advisor=spotter)
    assert out.reason == "policy_rocket.target_lost" and len(spotter.calls) == 1
    out, skill = await run(h, {**LOG, "target_class": "tree_trunk", "lost_ticks": 8, "max_repoints": 0}, policy=pol, vision_advisor=FakeSpotter())
    assert out.reason == "policy_rocket.target_lost" and "after 0 re-points" in out.detail


async def test_no_re_pointing_in_the_realtime_tier(harness):
    h = await harness(tree_world(z=9))
    spotter = FakeSpotter()
    pol, _, _ = fake_rocket_policy([FWD], visibility=0.01)
    out, _ = await run(h, {**LOG, "target_class": "tree_trunk", "lost_ticks": 8}, policy=pol, vision_advisor=spotter)
    assert out.reason == "policy_rocket.target_lost" and spotter.calls == []


# -- settings, abort, registration ----------------------------------------------------------------------------------
async def test_fov_70_is_required_in_the_realtime_tier(harness):
    h = await harness(tree_world())
    pol, _, seg = fake_rocket_policy([ATTACK])
    skill = RocketInteractSkill(pol, sleep=lambda s: None)
    out = await h.run_skill(skill, LOG, frame_source=StaticFrameSource(), motor_config=MotorConfig(fov_deg=110.0))
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.settings_mismatch"
    out = await h.run_skill(skill, {**LOG, "settings": "ignore"}, frame_source=StaticFrameSource(), motor_config=MotorConfig(fov_deg=110.0))
    assert out.status is OutcomeStatus.SUCCEEDED and skill.stats["setup"]["fov"] == 110.0


async def test_damage_aborts_with_keys_released(harness):
    w = tree_world(z=12)
    h = await harness(w)

    def script(img, step):
        if step == 3:
            w.player.health -= 4.0
        return FWD

    pol, _, _ = fake_rocket_policy(script)
    out, _ = await run(h, {"interaction": "approach", "target_pixel": CENTRE, "blocks": ["minecraft:oak_log"]}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.aborted_damage"
    assert w.player.keys == KeyState()


async def test_frames_and_loaded_models_are_required(harness):
    from rsg.policy_rocket.policy import RocketPolicy

    h = await harness(tree_world())
    pol, _, _ = fake_rocket_policy([ATTACK])
    out = await h.run_skill(RocketInteractSkill(pol, sleep=lambda s: None), LOG, **FOV70)
    assert out.status is OutcomeStatus.UNAVAILABLE
    out = await h.run_skill(RocketInteractSkill(RocketPolicy(), sleep=lambda s: None), LOG, frame_source=StaticFrameSource(), **FOV70)
    assert out.status is OutcomeStatus.UNAVAILABLE


def test_motor_register_adds_both_skills_and_no_generic_policy_run(tmp_path):
    from rsg.policy_rocket.policy import RocketPolicy

    pol, _, _ = fake_rocket_policy([FWD])
    reg = SkillRegistry()
    names = register(reg, policy=pol)
    assert SKILL_NAME in names and PROTECTED_SKILL_NAME in names and "motor.policy_run" not in names
    plain, prot = reg.get(SKILL_NAME).spec, reg.get(PROTECTED_SKILL_NAME).spec
    assert "attack_golem" in prot.gate_tags and "attack_golem" not in plain.gate_tags and "melee" in plain.gate_tags
    assert plain.realtime_safe_idle and plain.params_model is RocketInteractParams
    rep = RocketPolicy(rocket_ckpt=tmp_path / "none.ckpt", sam_ckpt=tmp_path / "none.pt").availability()
    assert rep.availability.value == "not_configured" and "fetch" in (rep.enable_hint or "")
