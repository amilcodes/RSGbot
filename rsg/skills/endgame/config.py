"""Planning and control parameters of the endgame skills (``SkillContext.extras["endgame_config"]``).

These are tuning values and playbook policy (baseline lengths, throw budgets, search depth,
stand-off distances), never game numbers: those come from :class:`~.facts.EndgameFacts`.
Where a value mirrors core data (the DFS depth limit is the ``stronghold.branch_depth``
deadline's ``max_rooms``), the supervisor still owns the deadline; the skill only stops
itself at the same depth so it does not wander past it between supervisor ticks.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.gates.policy import GatePolicy

CONFIG_EXTRA_KEY = "endgame_config"
_JUMP_GUARD_DEFAULT = float(GatePolicy.model_fields["dragon_jump_guard_blocks"].default)


class EndgameConfig(BaseModel):
    """Tuning of the endgame set pieces."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # -- eyes ------------------------------------------------------------------------------
    eyes_target: int = Field(14, ge=1, le=64)
    """Eyes to craft for triangulation (playbook: 14)."""
    eyes_target_following: int = Field(16, ge=1, le=64)
    """Eyes to craft when the eyes will be followed (playbook: 16)."""
    eye_budget_confidence: float = Field(0.9, gt=0.0, lt=1.0)
    """Before another throw, the eyes held must still fill the portal with this probability after
    the throw shatters with the fact chance (eyes calculator); 0.9 allows throws down to 12 eyes."""
    eye_budget_max_loss: float = Field(0.1, ge=0.0, le=1.0)
    """...or when the throw lowers that probability by at most this much (eyes calculator)."""
    alignment_fov: int = Field(30, ge=30, le=110)
    """FOV used while aligning on the hovering eye (the client profile's alignment FOV)."""
    normal_fov: int | None = Field(None, ge=30, le=110)
    """FOV restored after the alignment; None: the run's client profile ``fov_normal`` (110, Quake Pro)."""
    throw_pitch_deg: float = Field(0.0, ge=-60.0, le=30.0)
    """Camera pitch when throwing: level, so a sinking eye (just below eye level) and a rising one both start in view."""
    watch_after_align_ticks: int = Field(140, ge=0, le=400)
    """After the alignment, keep watching the eye this long for its behaviour and its end."""
    pickup_dropped_eyes: bool = True
    """Walk to a dropped eye and pick it up (each lost eye costs the budget)."""
    eye_pickup_radius_blocks: float = Field(6.0, gt=0.0)

    # -- triangulation -----------------------------------------------------------------------
    baseline_blocks: float = Field(300.0, ge=50.0, le=800.0)
    """Walk this far across the bearing before the second throw (playbook: ~300)."""
    min_baseline_blocks: float = Field(120.0, ge=20.0)
    """A shorter baseline (terrain stopped the walk) is still used, down to this."""
    confirm_within_blocks: float = Field(150.0, ge=20.0, le=400.0)
    """The third throw is made within this distance of the estimate (playbook: ~150)."""
    max_throws: int = Field(5, ge=2, le=12)
    """Throws per measurement (playbook: 3-5)."""
    solver_sigma_deg: float = Field(0.3, gt=0.0, le=5.0)
    """Honest 1-sigma aim error of an aligned yaw (calibrate per machine; the solver never goes below it)."""
    solver_outlier_prob: float = Field(0.02, ge=0.0, lt=0.5)

    # -- precise eye (docs/BOT_ADVANTAGES.md item 1; OFF until the A/B on exit.eye_triangulation) --
    precise_eye: bool = False
    """Measure each throw with the exact yaw ledger + sub-pixel sprite (rsg.skills.endgame.precise_eye);
    needs the lattice sensitivity 0.058765005 in the client profile, else it notes why and stays off."""
    precise_min_sigma_deg: float = Field(0.002, gt=0.0, le=1.0)
    """Solver floor on a precise throw's sigma (an F3-aligned throw keeps its own, larger sigma)."""
    precise_max_sigma_deg: float = Field(0.05, gt=0.0, le=1.0)
    """A throw counts as precise for the short-baseline plan only below this sigma."""
    precise_baseline_blocks: float = Field(30.0, ge=5.0, le=300.0)
    """Sidestep between two precise throws (Monte Carlo: 30 blocks pins the chunk from 1000 blocks)."""
    precise_centre_tol_deg: float = Field(1.0, gt=0.0, le=10.0)
    """Turn by exact counts to bring the eye within this of the crosshair before measuring."""
    precise_frames: int = Field(3, ge=1, le=10)
    precise_f3c: bool = False
    """Anchor the ledger with one F3+C read (needs calculator_mode f3c_clipboard); else F3 probes."""
    confident_probability: float = Field(0.9, gt=0.0, lt=1.0)
    """Posterior probability of the best chunk needed to walk to its dig spot."""
    follow_leg_blocks: float = Field(250.0, ge=100.0, le=400.0)
    """``endgame.follow_eye``: one throw per this many blocks (playbook: 200-300)."""
    follow_max_throws: int = Field(10, ge=2, le=20)

    # -- overland travel -------------------------------------------------------------------
    travel_segment_blocks: float = Field(20.0, gt=2.0)
    travel_detour_blocks: float = Field(6.0, gt=0.0)
    travel_max_detours: int = Field(10, ge=0)
    travel_max_clears: int = Field(80, ge=0)
    """Obstacles (trees, steps) cleared by breaking through them, per travel."""
    travel_drop_hp_budget: float = Field(2.0, ge=0.0, le=6.0)
    """A drop costing at most this much (planning fall damage) may be taken when nothing else works."""
    travel_max_legs: int = Field(2000, ge=10)

    # -- digging ---------------------------------------------------------------------------
    dig_max_steps: int = Field(140, ge=8)
    """Two-column staircase steps before the dig gives up (Y 70 to bedrock is about 65)."""
    max_opening_drop_blocks: int = Field(24, ge=1)
    """A deeper opening is not entered (a water bucket save is unreliable beyond this)."""
    entry_drop_max_damage_hp: float = Field(4.0, ge=0.0, le=4.0)
    """Planning fall damage an opening may cost without water on the landing block (operator
    set; never a call parameter). A drop costing more is entered only onto poured water."""
    stone_brick_ids: tuple[str, ...] = ("minecraft:stone_bricks", "minecraft:mossy_stone_bricks", "minecraft:cracked_stone_bricks", "minecraft:infested_stone_bricks", "minecraft:infested_mossy_stone_bricks", "minecraft:infested_cracked_stone_bricks")
    bedrock_id: str = "minecraft:bedrock"

    # -- stronghold search -----------------------------------------------------------------
    dfs_max_depth: int = Field(10, ge=1, le=40)
    """Depth limit in rooms (the ``stronghold.branch_depth`` deadline uses 10)."""
    scan_step_deg: float = Field(10.0, ge=2.0, le=45.0)
    scan_pitch_deg: float = Field(8.0, ge=-30.0, le=45.0)
    """Pitch of the room range scan (slightly down: the rays meet the walls at body height)."""
    doorway_min_extra_blocks: float = Field(2.0, gt=0.0)
    """A scan ray this much longer than the wall distance around it marks an opening."""
    mark_exits: bool = True
    """Place a marker block beside each explored doorway (the tutorials' 'block off explored exits')."""
    max_rooms_visited: int = Field(60, ge=1)
    use_pie_chart: bool = False
    """Use a Shift+F3 spawner reading only to break ties between exits (V10; off until calibrated)."""
    five_way_interior_blocks: tuple[float, float] = (6.0, 12.0)
    """Interior extent band (both axes, wall to wall) of a five-way crossing; a room with three
    or more exits outside it is a large room or a junction, never a five-way (heuristic)."""
    five_way_upper_pitch_deg: float = Field(-28.0, ge=-60.0, le=0.0)
    """Pitch of the second (upward) range scan that looks for a five-way's raised-level openings."""

    # -- portal room -----------------------------------------------------------------------
    portal_room_sweep_pitches: tuple[float, ...] = (20.0, 45.0, 5.0)
    frame_match_deg: float = Field(6.0, gt=0.0, le=20.0)
    """A frame detection within this angle of a frame cell's centre describes that cell."""
    cover_lava: bool = True
    """Place blocks into the lava under the portal before filling the frames (playbook step 2)."""

    # -- End arrival -----------------------------------------------------------------------
    arrival_target_fraction: float = Field(0.75, gt=0.2, lt=1.0)
    """Walk in to this fraction of the ring radius from the fountain."""
    bridge_max_blocks: int = Field(48, ge=4)
    staircase_max_steps: int = Field(40, ge=2)

    # -- crystals --------------------------------------------------------------------------
    ballistics_v2: bool = False
    """Aim arrows with rsg.calculators.ballistics (spike-height snap, spread-aware best pitch, P(hit));
    OFF until the A/B on end.crystals_intact (docs/BOT_ADVANTAGES.md item 3)."""
    min_projectiles: int = Field(32, ge=1)
    """Arrows or snowballs needed before starting (playbook: at least 32)."""
    fountain_exclusion_blocks: float = Field(20.0, ge=0.0)
    """Shoot from farther than this from the fountain (playbook: more than 20)."""
    station_ring_margin_blocks: float = Field(6.0, ge=2.0)
    """Shooting stations stand this far inside the pillar ring."""
    shot_retries: int = Field(4, ge=1)
    """Shots per crystal before moving to another position."""
    fireball_watch_ticks: int = Field(120, ge=0)
    """After a crystal falls, watch this long for the answering fireball's cloud before stepping."""
    crystal_explosion_margin_hp: float = Field(4.0, ge=0.0)
    """Shoot only from where a crystal explosion leaves this much health (explosion calculator)."""
    crystal_max_damage_hp: float = Field(4.0, ge=0.0, le=20.0)
    """...and costs at most this much (the back-off from a climbed tower's own crystal)."""
    caged_standoff_blocks: float = Field(3.0, ge=1.0, le=8.0)
    """The bridge from a caged top runs at least this far back from the cage window."""
    climb_min_blocks: int = Field(24, ge=4)
    """``endgame.caged_crystal`` needs at least this many building blocks to start a climb."""
    climb_bridge_blocks: int = Field(12, ge=2)
    """...of which this many are kept back for the bridge at the top (the climb stops short)."""
    climb_dodge_blocks: int = Field(6, ge=4)
    """The bridge at the top is at least this long: its two ends are the dodge spots for the
    fireball each fallen crystal draws (farther apart than the cloud's radius plus a margin)."""
    climb_top_margin_blocks: int = Field(3, ge=0, le=6)
    """The climb stops (fails) once the feet would rise this far above the highest caged top
    (fact ``end.pillars.caged_tops_y``), or above the tallest top when hidden towers are climbed."""
    climb_hidden_towers: bool = False
    """Also climb towers whose crystal was never seen from the ground (separately reviewed
    opt-in, default off). Needed only where crystals over the widest tops cannot be seen from
    the ground, as in the simulator (body_sim request 3b); in 1.16.1 the crystal stands on a
    bedrock block above the top and is shot from the ground."""

    # -- dragon ----------------------------------------------------------------------------
    watch_distance_blocks: tuple[float, float] = (9.0, 16.0)
    """``first_perch_watch``: stand this far from the fountain (inside 20, out of the bowl)."""
    watch_max_ticks: int = Field(12000, ge=100)
    watch_open_sidesteps: int = Field(2, ge=0, le=6)
    """Side-steps tried to reach open sky at the watch distance before ``endgame.watch_position``."""
    melee_stance_side_blocks: float = Field(2.0, gt=0.5, le=4.0)
    """Melee stance: this far beside the perched head's axis (the breath cloud forms in front)."""
    melee_stance_back_blocks: float = Field(1.0, ge=0.0, le=2.0)
    """...and this far back toward the body (still within reach of the head)."""
    breath_margin_blocks: float = Field(0.5, ge=0.0)
    """Step out of a breath cloud when within its radius plus this margin."""
    max_failed_escapes: int = Field(4, ge=1, le=20)
    """Breath escapes that may fail in a row (walled in under a cloud) before the skill stops
    with ``endgame.breath_blocked`` instead of standing in the cloud."""
    dragon_jump_guard_blocks: float = Field(_JUMP_GUARD_DEFAULT, ge=_JUMP_GUARD_DEFAULT)
    """No jump while a dragon may be this close (``gate.dragon.never_jump_near``; the gate
    policy's ``dragon_jump_guard_blocks``, never smaller)."""
    retreat_health_hp: float = Field(8.0, ge=2.0, le=16.0)
    """Leave the fountain to eat at or below this health."""
    resume_health_hp: float = Field(14.0, ge=4.0, le=20.0)
    """...and come back once regeneration has brought it back to this."""
    recover_max_ticks: int = Field(900, ge=0)
    """Longest wait for that regeneration during the crystal stage before going on anyway."""
    cooldown_full: float = Field(0.95, gt=0.0, le=1.0)
    """Swing only when the HUD attack-cooldown indicator reads at least this."""
    perch_wait_ticks: int = Field(6000, ge=100)
    exit_wait_ticks: int = Field(600, ge=40)
    """After the death animation starts, wait this long for the exit portal blocks."""
    bed_min_health_hp: float = Field(10.0, ge=2.0)
    """No perch bed below this health (each shielded bed still costs about half a heart)."""


    @classmethod
    def from_extras(cls, extras: dict[str, Any]) -> "EndgameConfig":
        """The config in ``extras["endgame_config"]`` (a model or a dict), else the defaults."""
        raw = extras.get(CONFIG_EXTRA_KEY)
        if isinstance(raw, EndgameConfig):
            return raw
        if isinstance(raw, dict):
            return cls.model_validate(raw)
        return cls()


__all__ = ["CONFIG_EXTRA_KEY", "EndgameConfig"]
