# Aligned-priorities cleanup plan

Consolidated from the five audits of 2026-10-07 19:50-20:30 (decision-layer, safety-layers,
perception-knowledge, motor-skills, harness-tests-docs), all taken read-only at `cleanup-baseline`
(= main `96a639a`, worktree at `ce362bf`). One plan, three buckets:

- **Wave A** (now): pure, low/medium-risk cleanups in files no running workflow owns. Split into
  A1 (test hygiene, dead code, one dependency fix: tiny diff, fast gate) and A2 (structural
  de-duplication: bigger mechanical diffs, full gate). Each is its own merge window.
- **Wave B** (after the advisory-control / direct-v2 snapshot is merged into this branch, or after a
  DECISIONS entry): default arbiter, flag shape, safety-layer consolidation into advisories, the
  legacy strategist / LlmArbiter quarantine, docs consolidation.
- **Deferred**: high risk, or needs live A/B evidence (planner composition, deleting act-paths or the
  legacy path, threshold tuning, skill time-slicing audit).

The six priorities each item is ranked against (from today's direction): (1) one advised central
controller, (2) code owns facts and structure, (3) exact fast execution, (4) one clean shared packet,
(5) measured adoption, flags OFF, (6) simplicity and low debt.

## Ground rules (apply to every item)

- Edits only in the worktree `../rsg-agent-cleanup` on `cleanup/aligned-priorities`; main is touched
  only inside an announced merge window (docs/CLEANUP_GATE.md, "How the gate is run").
- Before each wave: re-read `../live/notes.md` for `[...] landed` notes; anything overlapping an owned
  file waits. Ownership as of 20:30 (main's uncommitted diff; main HEAD == `cleanup-baseline`):
  - direct-v2: `rsg/commander/direct2*`, `tests/commander/test_direct2.py`, `docs/DIRECT_V2.md`
  - advisory-control (LANDED 19:50, uncommitted): `rsg/commander/{advisory,arbiter,compile,config,
    direct,memory,planner,sound,testing,wiring}.py`, `rsg/supervisor/executive.py`,
    `rsg/supervisor/sentinel/hook.py`, `rsg/knowledge/objective_tree.py` (1 line),
    `rsg/live/parallel.py`, `rsg/llm/claude_session.py`, `docs/{ADVISORY_CONTROL,SYSTEM_DESIGN,
    ARCHITECTURE}.md`
  - clean-restart (stopped, still owner): `rsg/live/*`, scenario configs, `docs/LIVE_RULES.md`
  - everyone appends to `docs/DEBT.md` and `docs/DECISIONS.md`
  - **Free**: `rsg/{motor,skills,bodies,gates,perception,worldmodel,knowledge (except
    objective_tree.py),calculators,arbiter,strategist,runner,core,supervisor (except executive.py,
    sentinel/hook.py),eval,practice,training,validation}`, `rsg/commander/{packet,tree_hook,
    replay,direct_replay,monitor,cli}.py` (not in main's diff; every `direct2*` file is
    direct-v2's), `pyproject.toml`, all tests except `tests/commander/test_direct2.py`.
- One commit per item (or per mechanical sub-step), message ends with
  `Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>`. No push (no remote).
- Behaviour changes need a DECISIONS entry written in the worktree (`docs/DECISIONS.md`, appended in
  time order, tagged `[cleanup]`); pure cleanups need none but need the gate. Merge conflicts in
  DEBT.md / DECISIONS.md are resolved by keeping both sides in time order.
- Gate before every merge request (docs/CLEANUP_GATE.md): full suite split by directory (3 lanes +
  `tests/skills_nether` alone + `tests/integration` alone last), jar re-run for touched jar-gated
  directories, the four sim e2e runs (plus the advisory control mode for each policy once the
  advisory snapshot is in the branch), no failure outside the baseline list, commander CLI trace
  numbers unchanged for pure cleanups. Record counts in CLEANUP_GATE.md "Wave gates".
- Rollback, always available: in the worktree `git revert <item commit>`; after a merge,
  `git revert -m 1 <merge commit>` in main (then re-run the touched directories). Never leave main red.
- Never print or store a game command line; no game input; `calibration/`, `models/`, run data are
  read-only symlinks in the worktree.

Test command form (from the worktree root):
`"../rsg-agent/.venv/bin/python" -m pytest tests/<dir> -q -rfE -p no:cacheprovider`, with
`RSG__PATHS__CLIENT_JAR_PATH` set for the jar re-run. Check once per session that
`python -c "import rsg; print(rsg.__file__)"` prints the worktree path.

---

## Wave A1: test hygiene, dead code, one dependency fix (do now, merge window 1)

Order matters: A1-1 and A1-2 first so every later gate run is shorter and green.

### A1-1  Quarantine the 7 known-red deterministic sims as strict xfail (HT-01)
- Files: `tests/skills_endgame/test_scenarios.py:285` (`test_end_crystals` seeds 8, 3), `:321`
  (`test_perched_dragon` seed 3); `tests/skills_nether/test_scenarios.py:53`
  (`test_booth_barter_site` seed 2), `:75` (`test_spawner_bunker_site` seeds 1, 5), `:184`
  (`test_warped_forest_hunt_is_safe` seed 1).
- Steps: (1) per failing seed, replace the plain seed with
  `pytest.param(seed, marks=pytest.mark.xfail(strict=True, reason="DEBT 10:35 [suite]: <cause>"))`
  quoting the diagnosed cause (endgame: `_descend` water cell / `never_jump_near`; nether: build-time
  booth, rods not collected, `motor.f3_unreadable`, `refused_enderman_look`); (2) do not touch the
  passing seeds; (3) note in CLEANUP_GATE.md that the baseline comparison becomes 0 failed /
  +7 xfailed.
- Tests before: baseline (7 failed). After: `tests/skills_endgame`, `tests/skills_nether`
  (expect 0 failed, 7 more xfailed; a strict xpass means a fix landed: remove that mark).
- Rollback: revert the commit. Pure cleanup, no decision.

### A1-2  Opt-in marker for the ten bunker acceptance sweeps (HT-02)
- Files: `tests/skills_nether/test_scenarios.py:93-99` (`test_spawner_bunker_acceptance_sweep`),
  `pyproject.toml` `[tool.pytest.ini_options]` (markers + `addopts`).
- Steps: (1) register `acceptance: multi-seed acceptance sweep, opt-in with -m acceptance`;
  (2) add `pytest.mark.acceptance` to the sweep; (3) append `-m "not acceptance"` to `addopts`;
  (4) document the opt-in line in CLEANUP_GATE.md (`-m acceptance` runs them; the gate runs them once
  per wave in the nether lane, counts recorded separately).
- Tests before/after: `tests/skills_nether` (default run: xfailed 13 -> 3, xpassed 2 -> 0, wall
  35 min -> under 10); `pytest -m acceptance tests/skills_nether` once to prove they still collect.
- Rollback: revert. Pure.

### A1-3  Dead symbols and dead functions (PK-1, MS-03, SL dead code)
- Files (delete the definition and nothing else):
  - perception/knowledge/worldmodel (PK-1, 19 of the 20; `objective_tree.py STRUCTURAL` goes to
    B-9): `rsg/knowledge/importers/__init__.py:239 dedupe_sorted`; `rsg/knowledge/schema.py:82
    food_effect_fact_id, :86 acquire_fact_id, :312 parse_value`; `rsg/perception/detector/boxes.py:64
    int_box, :69 box_center`; `rsg/perception/detector/entity_sizes.py:34 PLAYER_EYE_FACT`;
    `rsg/perception/gui/widgets.py:419 is_number`; `rsg/perception/hud/bars.py:117 VARIANTS`;
    `rsg/perception/hud/icon_bench.py:43 OUTCOMES` and the unused `np` import at `:36`;
    `rsg/perception/hud/sprites.py:243 opaque_mask, :247 rgb_of`;
    `rsg/perception/vision/crystals.py:99 crystal_mask_debug`; `rsg/perception/vision/frame_ops.py:70
    center_rect`; `rsg/perception/vision/gui_mask.py:44 TEXT_GREY`;
    `rsg/perception/vision/hitboxes.py:77 SIDES, :889 box_distance`; `rsg/worldmodel/spatial.py:58
    FLAGS, :59 BLOCKING_FLAGS`.
  - motor/skills (MS-03): `rsg/motor/primitives/move.py:881 _sneak_reason`; `rsg/motor/reasons.py`
    `motor_reason`/`reflex_reason`/`policy_reason`; `rsg/motor/sense.py:339,343 provenance_of,
    slot_matches`; `rsg/skills/endgame/crystals.py still_there`; `rsg/skills/portal/ops.py
    elapsed_ok, pitch_down`; `rsg/bodies/sim/threat_scenarios.py _yaw_toward`;
    `rsg/motor/context.py:66,71 MotorConfig.walk_jump_ticks, gui_poll_ticks`.
  - supervisor: `rsg/supervisor/sentinel/table.py table_summary` (exported, 0 callers: drop from the
    export list too), `rsg/supervisor/testing.py ExecRig` (0 uses outside).
  - decision layer: `rsg/commander/memory.py CommanderMemory.count_for` is the only dead symbol
    there, but memory.py is advisory-owned -> B-9.
- Steps: (1) re-run the one-mention check per name (`grep -rnw <name> rsg tests docs scripts bridge
  mods`) right before deleting: an audit is 1-2 h old; (2) delete; (3) `python -m compileall rsg`
  smoke; (4) directory suites.
- Tests after: `tests/{perception_detector,perception_hud_gui,perception_overlay,knowledge,
  worldmodel,motor,skills_endgame,skills_portal (in skills_survival/overworld dirs),body_sim,
  supervisor,core}`; jar re-run for the perception / knowledge / worldmodel / supervisor dirs.
- Rollback: revert (one commit per package). Pure.

### A1-4  Dead and unregistered reason-code literals (MS-02)
- Files: `rsg/skills/overworld/common.py:449` (`motor.target_unreached` in `APPROACH_DIG_REASONS`),
  `rsg/motor/primitives/move.py:729` (`motor.unknown` in the GaitReport), `rsg/motor/reasons.py`
  (`refused_unsafe_drop`, `no_frames`, `policy_done` never emitted), per-package `reasons.py` codes
  with no emitter: survival `nothing_to_bank, sleep_unverified, threat_unlocalised`; overworld
  `plan_unavailable, structure_far, survey_time_box`; nether `approach_exposed, lava_sea_level`;
  endgame `dfs_depth_limit, estimate_unconfident, eye_shattered, fov_unchanged, not_in_stronghold,
  not_on_platform, opening_not_stronghold, too_many_throws`.
- Steps: (1) for each code grep `rsg tests docs` for the literal; keep any that a docs/modules reason
  table or `tests/core/test_outcome_skill.py` pins and instead delete its table row + doc row
  together; (2) `motor.unknown` in the GaitReport: either register it or map it to an existing code
  (`motor.no_progress`), whichever the report's one reader expects (read `move.py` around :729 first);
  (3) delete the rest.
- Tests after: `tests/core`, `tests/motor`, all four `tests/skills_*`.
- Rollback: revert. Pure (the reason tables are inputs to the packet; removing never-emitted rows
  changes no run).

### A1-5  Neutral home for the physics / pixel-lava refutation helpers (SL-01)
- Files: `rsg/supervisor/alarms.py:400,482` (imports `pixel_lava_refuted`, `fall_is_harmless` from
  the OFF-flag sentinel package), `rsg/supervisor/sentinel/signals.py` (the definitions:
  `pixel_lava_refuted`, `fall_damage_hp`, `fall_is_harmless`, `fall_distance_at_speed`,
  `GRAVITY_BPT2`, `DRAG`, `FALL_FREE_BLOCKS`, ...), `rsg/motor/primitives/blocks.py:79` (imports
  `light_refutes_pixel_lava` from `rsg/gates/policy.py`: motor -> gates inversion).
- Steps: (1) create `rsg/motor/physics.py` (motor is the lowest of the four consumers; chosen so
  gates, alarms and the sentinel import downward) holding the constants, the fall helpers and both
  lava-refutation predicates; (2) `rsg/gates/policy.py` and `rsg/supervisor/sentinel/signals.py`
  re-export the moved names for one wave (`from rsg.motor.physics import ... # re-export`), so no
  caller changes in the same commit; (3) second commit: point `alarms.py`, `blocks.py` and the
  sentinel at `rsg.motor.physics` and drop the re-exports; (4) run
  `tests/core/test_import_boundaries.py` after each commit: if it rejects motor as the home, fall
  back to `rsg/worldmodel/physics.py` (facts) and re-run.
- Tests before/after: `tests/supervisor/test_harmless_falls_and_lava_light.py`,
  `tests/supervisor/test_alarms.py`, `tests/supervisor/test_sentinel*.py`,
  `tests/motor/test_lava_light.py`, `tests/gates`, `tests/core` (boundaries), then the full dirs
  `tests/{supervisor,motor,gates}`.
- Rollback: revert the two commits in reverse order. Pure (~150 lines moved, formulas untouched).

### A1-6  Latent crash: unregistered `survival.no_tool` in the nether enderman hunt (MS-01)
- File: `rsg/skills/nether/endermen.py:410`.
- Steps: (1) write the test first (`tests/skills_nether`: hunt with no axe -> FAILED outcome, reason
  registered, no `ValueError`); (2) raise `SkillFailure("overworld.no_tool", ...)` if the nether
  package does not have its own `no_tool`, else register `nether.no_tool` in
  `rsg/skills/nether/reasons.py` and use it; (3) one-line DECISIONS entry `[cleanup]` (behaviour:
  ValueError -> clean FAILED the model can read; priority 1).
- Tests after: the new test, `tests/skills_nether` (non-acceptance), `tests/core`.
- Rollback: revert. Behaviour change (bug fix) -> DECISIONS entry.

### A1-7  Investigate the flaky `tests/integration/test_sim_campaign.py` (HT-03, evidence only)
- Files read: `tests/integration/test_sim_campaign.py:29` (`wall_timeout_s=900`),
  `rsg/runner/sim_campaign.py:396`, `rsg/supervisor/executive.py:839` (`_respawn` throttle;
  advisory-owned, read only).
- Steps: (1) run the 3 tests alone twice with `--durations=0` and the load average logged; (2) if the
  failing attempt's wall time approaches 900 s, the fix is in the runner half (IGT-based or
  load-scaled limit, or `max_steps` in the test config) -> do it in A2 as a test/harness change;
  (3) if the cause is the respawn throttle, record it and move the fix to B-11.
- Tests: the 3 tests alone, `tests/runner`. No code change in A1.

### A1 gate and merge
- Gate: full suite as in CLEANUP_GATE.md (now cheaper: no acceptance sweeps, 0 failed expected),
  jar re-run of the 11 jar-gated directories, the four sim e2e runs; commander CLI trace numbers must
  equal the baseline (39 programs, 9 verified, 29 failed, tiers 38/9/68/3).
- Record in CLEANUP_GATE.md "Wave gates: A1". Then request merge window 1 (notes.md), snapshot
  main, `git merge --no-ff cleanup/aligned-priorities`, run `tests/{supervisor,motor,gates,core,
  skills_nether,skills_endgame}` in main, append `[cleanup] merged wave A1`.
- After the merge: in the worktree `git merge main` to pick up "Snapshot before merging cleanup wave
  1" (brings advisory + direct2 into the branch; precondition for Wave B).

---

## Wave A2: structural de-duplication in free files (merge window 2)

All pure; all files free; bigger mechanical diffs, so each gets the full gate including the sim e2e
runs. Order: smallest blast radius first.

### A2-1  One `auto_gui_scale`, one general `gui_grid` (PK-4)
- **Done `3e3535d`.**
- Files: `rsg/perception/vision/gui_mask.py:129` (duplicate `auto_gui_scale`; canonical is
  `rsg/perception/text/ink.py:179`, 8 callers), `rsg/perception/vision/__init__.py:23` (re-export),
  `rsg/perception/gui/widgets.py:72` (`gui_grid` strided view, 5 callers in `gui/classifier.py`;
  the general one is `rsg/perception/fast.py:52`).
- Steps: (1) gui_mask imports ink's `auto_gui_scale`; keep the `vision/__init__` re-export pointing at
  ink's for one wave; (2) rename widgets' view to `gui_grid_view` (it is a cheaper, different
  contract: no copy, no resample) and update the 5 callers; (3) grep tests for both names.
- Tests after: `tests/perception_detector/test_live_false_positives.py`,
  `tests/perception_overlay/test_text.py`, `tests/body_pixel/test_capture_motor.py`, then
  `tests/{perception_detector,perception_hud_gui,perception_overlay,body_pixel}` with the jar.
- Rollback: revert. Pure.

### A2-2  Duplicate angle helpers -> `rsg.core.units` (PK-2)
- **Not done (DEBT 23:50 [cleanup]):** the `%`-based `wrap` copies and `core.units.wrap_degrees` differ at +-180 and
  in the last bit, so the swap is not pure; the bearing copies would need new package dependencies. Waits for
  `core.units.bearing_xz` / `wrap_signed` from the core owner.
- Files: `rsg/worldmodel/spatial.py:157 bearing, :162 direction, :167 wrap` (14 `wrap(` calls in 6
  files); `rsg/calculators/ballistics.py:239 bearing`; `rsg/calculators/pie_ray.py:39 _yaw_to,
  :43 _wrap`; `rsg/calculators/triangulation.py:165 _wrap_deg_array` (numpy: keep);
  `rsg/commander/sound.py:74 _wrap` (advisory-owned: B-9); `rsg/runner/calibration_gate.py:175
  _wrap`; `rsg/skills/endgame/geometry.py:40 bearing_to`. Canonical: `rsg/core/units.py:50
  wrap_degrees` (175 calls), `:208 yaw_to` (Vec3 form).
- Steps: (1) every `_wrap`/`wrap` copy becomes a direct call to `wrap_degrees` (formula-identical;
  check each copy's range convention, [-180,180) vs (-180,180], before swapping and add a one-line
  test where a copy differs); (2) `bearing`: `rsg/core` is frozen/one-owner, so do NOT add
  `bearing_xz` to core in this wave; instead make `rsg/worldmodel/spatial.py:bearing` the single
  xz-float definition and have `ballistics.py`, `pie_ray.py`, `endgame/geometry.py` and
  `calibration_gate.py` import it **only if** `tests/core/test_import_boundaries.py` allows those
  packages to import `rsg.worldmodel`; where it does not, leave that copy and file a one-line DEBT
  note proposing `core.units.bearing_xz` to the core owner; (3) delete the copies that were replaced.
- Tests before/after: `tests/worldmodel/test_spatial.py`, `tests/calculators/test_bot_advantages.py`,
  `tests/calculators/test_triangulation.py`, `tests/core` (boundaries), then
  `tests/{worldmodel,calculators,runner,skills_endgame}`.
- Rollback: revert. Pure (identical math; the range check in step 1 is what keeps it pure).

### A2-3  One `FrameGeometry` (PK-3)
- **Done `9576208`** (rename + one-wave alias; the `.geometry` bridge property of step 3 was not needed by any caller).
- Files: `rsg/perception/overlay/geometry.py:39 FrameGeometry(x,y,w,h,scale,source)` (overlay/base.py)
  vs `rsg/perception/hud/context.py:45 FrameGeometry(pixels,scale,sw,sh,origin_px)` (hud/reader.py,
  gui/{classifier,containers,screen,recipe_book}.py, bodies/pixel/testing.py).
- Steps: (1) rename the hud one to `HudFrame` (it carries pixels), keep a
  `FrameGeometry = HudFrame` alias in `hud/context.py` for one wave with a comment; (2) update the 6
  importers to the new name; (3) add a `HudFrame.geometry -> overlay FrameGeometry` property so a
  reader can hand one to the other (same fields: origin, size, scale); (4) grep tests for the alias;
  drop the alias in Wave B.
- Tests after: `tests/perception_overlay` (10 files), `tests/perception_hud_gui` (13 files),
  `tests/body_pixel`, all with the jar.
- Rollback: revert. Pure if field semantics are unchanged (they are: same origin/scale meaning).

### A2-4  One frame/image encoder, free half (DL-03 wave A)
- **Done `99cc4fd`**, home `rsg/llm/images.py` (next to `LlmImage`; byte-identical, probe + test). Step 2
  (`GameFrameKeeper` out of the arbiter package) moved to B-2.
- Files: `rsg/commander/packet.py:171,184` (`encode_bgr`, `prepare_frame`),
  `rsg/arbiter/vision_input.py:68` (`encode_frame`, same `cv2.imencode` JPEG q=80; packet.py:277
  imports its private `_get`), `rsg/commander/replay.py`, `rsg/commander/direct_replay.py`
  (0 tests). The direct2 trio (`direct2.py:107 _thumb`, `direct2_replay.py:30,43`,
  `direct2_seqreplay.py:138,154,158` + the duplicated `_sound`, `_skills_line`,
  `_effects`/`_act_lines`) is direct-v2's -> B-2.
- Steps: (1) create `rsg/perception/encode.py` with `encode_bgr(frame, quality=80, max_width=None)
  -> bytes`, `jpeg_b64`, `prepare_frame` and `image_block` (the Claude image content dict); keep
  width/quality parameters byte-identical to the packet's; (2) also move `GameFrameKeeper`,
  `spotter_targets` and the `_get` helper out of `rsg/arbiter/vision_input.py` into
  `rsg/perception/frames.py` (shared by `rsg/runner/stack.py:328` and `packet.py:277`; the arbiter
  module re-exports them for one wave); (3) switch packet.py, replay.py, direct_replay.py to the new
  module; (4) add `tests/perception_overlay/test_encode.py`: the same frame encodes to the same bytes
  through the old and new paths (write it before step 3 against the old functions, keep it after);
  (5) `tests/core/test_import_boundaries.py` decides whether commander/runner -> perception is
  allowed (it is today for packet.py); if `rsg.perception` cannot host it, use `rsg/commander/
  frames.py` (free file) instead.
- Tests after: the new encode test, `tests/commander` (except test_direct2.py is unaffected),
  `tests/arbiter`, `tests/runner`, `tests/perception_overlay`, the four sim e2e runs.
- Rollback: revert the commits in reverse order. Pure.

### A2-5  Lazy exports in `rsg/arbiter/__init__.py` and the stale llm docstring (DL-02 pure part)
- **Done `eedaaa2`.**
- Files: `rsg/arbiter/__init__.py` (13 eager `from .x import` lines: every Commander run loads
  `llm_arbiter`, `wire` (httpx), `text_state`, `decision_model`), `rsg/llm/__init__.py:1`
  (docstring says "provider clients for the strategist": shared by the Commander).
- Steps: (1) convert the package `__init__` to a module-level `__getattr__` lazy export table keeping
  every current name importable (`from rsg.arbiter import X` keeps working); (2) check
  `rsg/core/registry.py:32` and `rsg/runner/doctor.py:119-148` which import by name; (3) fix the
  docstring; (4) prove it: `python -c "import rsg.commander.arbiter, sys; assert
  'rsg.arbiter.wire' not in sys.modules"`.
- Tests after: `tests/arbiter`, `tests/strategist`, `tests/commander`, `tests/runner`, `tests/core`
  (registry/guards), sim e2e for commander.
- Rollback: revert. Pure.

### A2-6  Geometry out of the reflex module (MS-05 first half)
- **Done `72d2af4`** (into the existing `rsg/motor/geometry.py`).
- Files: `rsg/motor/reflexes/skills.py` (`estimate_position`, `bearing_of`, `nearest`,
  `horizontal_gap`, `cell_gap`, `look_back`, `retreat_from`) and the 10 skill importers
  (`rsg/skills/portal/scan.py:19`, `overworld/{survey:28,endermen:35,structures:31,common:34}.py`,
  `endgame/common.py:18`, `nether/endermen.py:42`, `survival/{eat:28-29,defence:34}.py`).
- Steps: (1) create `rsg/motor/geometry.py` with the pure detection geometry (`estimate_position`,
  `bearing_of`, `nearest`, `horizontal_gap`, `cell_gap`); `reflexes/skills.py` imports them from
  there and re-exports for one wave; (2) `look_back` / `retreat_from` are actions, they stay in
  reflexes; (3) switch the 10 importers; (4) `overworld/structures.py` calling the
  `breath_avoidance` reflex directly stays as is in this wave (it becomes an advisory question in
  B-5); (5) the 20 imports of `rsg.motor.primitives.{blocks,move,aim,gui}` internals
  (`lava_near`, `assess_hazards`, `guard_use_target`, `layout_for`, `aim_at_block`, `probe_cell`,
  `enderman_in_crosshair`, `vertical_fov`) are listed, not moved: publishing a skills-facing surface
  from `rsg.motor` is MS-16 (audit truncated; re-derive its list at wave start) -> B-10.
- Tests after: `tests/motor`, all four `tests/skills_*`, `tests/body_sim`.
- Rollback: revert. Pure.

### A2-7  One `DEADLY` / `DEADLY_OR_BLIND` instead of 29 copies (MS-04)
- **Done `a026a55`** in one mechanical commit (each copy replaced by the constant with the identical set; no
  `raise_if_deadly` helper); differing nether sets left (DEBT 23:50 [cleanup]).
- Files: `rsg/skills/portal/skills.py:79` (4-code tuple), `rsg/skills/overworld/common.py:43` and
  `vision.py:47` (frozensets), and 26 inline `("core.death", "motor.took_damage", "motor.fell")`
  tuples across 16 skill files (endgame/arrival 3, survival/chests 3, survival/sealing 3,
  endgame/portal_room 2, endgame/travel 2, overworld/kit 2, survival/common 2, one each in crystals,
  dragon, eyes, stronghold, triangulate, nether/search, survey, fight, threats).
- Steps: (1) in `rsg/skills/survival/base.py` beside `SkillFailure.from_motor` add
  `DEADLY = ("core.death", "motor.took_damage", "motor.fell")` and
  `DEADLY_OR_BLIND = DEADLY + ("motor.f3_unreadable",)` plus `raise_if_deadly(result, *, blind=False)`;
  (2) replace the three named constants with imports (keep their names as aliases for one wave);
  (3) replace the 26 inline tuples one file per commit, matching the 3-code vs 4-code semantics
  exactly (grep `f3_unreadable` within 3 lines of each tuple before choosing); (4) run the owning
  skill directory after each file.
- Tests after: all four `tests/skills_*` (~550 tests through these branches), `tests/body_sim`.
- Rollback: revert per file. Pure; the only risk is step 3's 3/4-code split, which the per-file
  commits keep reviewable.

### A2-8  HT-03 fix, if A1-7 placed the cause in the runner half
- **Dropped (A1-7 evidence, CLEANUP_GATE.md "Wave A1"):** the campaign fixture runs in 62-85 s against
  the 900 s wall limit; the stall verdict counts IGT ticks, so the cause is the executive's wall-clock
  paths (the respawn throttle) -> B-11.
- Files: `tests/integration/test_sim_campaign.py:29`, `rsg/runner/sim_campaign.py:396`.
- Steps: apply the chosen limit (IGT-based or `max_steps`); keep the test serial; record the measured
  wall times in CLEANUP_GATE.md.
- Tests: the 3 tests alone twice, `tests/runner`. Pure if only the harness timeout changes; a
  DECISIONS entry if the campaign driver's behaviour changes.

### A2 gate and merge
- Full gate incl. jar re-run of every jar-gated directory (perception, bodies, calculators, knowledge,
  supervisor, worldmodel, skills_survival are all touched) and the four sim e2e runs; commander CLI
  trace numbers equal to A1's. Record "Wave gates: A2". Merge window 2 as for A1; then
  `git merge main` into the worktree again.

---

## Wave B: after the advisory / direct-v2 snapshot is in the branch, or after a decision

Precondition B-0: the worktree has merged main's "Snapshot before merging cleanup wave 1" (so
`rsg/commander/advisory.py`, `commander.control`, the five direct2 hook lines and the executive /
sentinel `advisory_control` paths are present), `tests/commander/test_advisory.py` passes here, and
the gate's sim e2e table has been extended with `control: advisory` for commander, direct and direct2
(CLEANUP_GATE.md says this is to be added once the mode exists). Re-check notes.md for a direct-v2
"landed" note before touching `direct2*`.

### B-1  Default policy and defaults that lie (DL-01, HT-07, DEBT P1-2) -> DECISION
- Files: `rsg/core/config.py:275` (`models.arbiter` default `"llm"`), `:489` (ENABLEMENT text),
  `rsg/live/__main__.py:198` (`--arbiter` default), `:23-28` (docstring), `rsg/cli.py:231`
  (`segment run` default), `rsg/live/bench.py:1253` (choices `llm|coded` only), `rsg.example.yaml:58`,
  `rsg/commander/cli.py:95` (`--escalation` default `opus` vs Fable since 14:40, DEBT 16:30),
  docs `ENABLING.md` (19 legacy mentions), `MODULES.md` (27). Tests pinning the old default:
  `tests/core/test_config_assets.py:24`, `tests/live/test_segment_harness.py:363,365,372`,
  `tests/arbiter/test_factory.py:27` (docstring).
- Decision needed (user / steward): default `commander` now (the steward's 07:45 recommendation),
  `direct2` after the A/B. `llm` stays a named arm (`--arbiter llm`), never silently removed.
- Steps: (1) write the DECISIONS entry first with the chosen default and the reason; (2) change
  `core/config.py` default + Literal doc, `cli.py`, `live/__main__.py` (clean-restart owns `rsg/live`:
  post a `[cleanup]` note and wait for its "ok" or its "stopped for the night" to stand), `bench.py`
  choices add `commander|direct|direct2`, `commander/cli.py --escalation` to the Fable model id,
  `rsg.example.yaml`; (3) update the 4 pinned tests; (4) docs ENABLING / MODULES: "default" lines
  only (the big rewrite is B-7).
- Tests before/after: `tests/core`, `tests/live`, `tests/arbiter/test_factory.py`, `tests/commander`,
  `tests/runner`, the sim e2e runs (the CLI default changes which policy `python -m rsg ...` runs:
  re-record the trace numbers in the gate under the new default and keep the old command with
  `--arbiter llm` as a second row).
- Rollback: revert; the old default is one line.

### B-2  One encoder, direct2 half (DL-03 wave B)
- Files: `rsg/commander/direct2.py:107 _thumb`, `direct2_replay.py:30,43,47,57`,
  `direct2_seqreplay.py:82,138,154,158,172,177`, `direct2.py:449 _skills_line`.
- Steps: after the snapshot merge, switch the trio to `rsg/perception/encode.py` from A2-4; fold the
  two `_sound`, two `_skills_line`, `_effects`/`_act_lines` into one module (`direct2_lines.py` or
  the existing `direct2_actions.py`), byte-identical output (write the equality test first:
  old vs new lines on a recorded packet).
- Tests: `tests/commander/test_direct2.py` (29 + the 94 lines direct-v2 added), seqreplay tests,
  direct2 sim e2e in both control modes.
- Rollback: revert. Pure.

### B-3  Config and flag shape (DL-05, DEBT P2-1 part)
- Files: `rsg/commander/config.py:244-258` (`env_overrides` hand-lists 8 flag branches: a new flag
  needs 3 edits), `:20` (config imports `rsg.worldmodel.spatial`: layering inversion), `direct2.py:64-`
  (audit truncated here: re-derive the direct2 flag list at wave start).
- Steps: (1) replace the hand-list with one generic walk over the dataclass fields (name ->
  `RSG__COMMANDER__<FIELD>` env, typed by the field annotation), keeping every existing env name
  as-is (write the table of current names first and assert each still parses); (2) move whatever
  `config.py` needs from `worldmodel.spatial` behind a string/enum so config no longer imports a
  model package; (3) keep all flags OFF by default (priority 5), assert it in a test that
  instantiates the default config and checks every `bool` flag is False except the documented ones.
- Tests: `tests/commander` (config tests), `tests/core/test_import_boundaries.py`, sim e2e.
- Rollback: revert. Pure unless a flag's env name changes (then it is a DECISIONS entry; avoid).

### B-4  Gate lava predicates apply the pixel-lava refutation (SL-02) -> DECISION
- Files: `rsg/gates/predicates.py:506 lava_behind`, `:552 lava_within_reach`; helper from A1-5
  (`rsg.motor.physics.pixel_lava_refuted` / `light_refutes_pixel_lava`).
- Why a decision: it loosens a fail-closed safety input (a rose bush no longer removes fight/portal
  options), bounded by the same light rule the motor and alarms already trust (light <= 4 within
  2.5 b).
- Steps: (1) DECISIONS entry; (2) apply the refutation at danger level inside the two predicates
  (same inputs the alarm uses); (3) tests: a refuted-pixel scene keeps the fight option, a true lava
  scene still removes it, light missing -> unchanged (fail closed).
- Tests: `tests/gates` (263), `tests/supervisor` (options), sim e2e.
- Rollback: revert (one predicate each).

### B-5  Safety layers: one fact source per hazard, acting paths become advisories (SL catalogue)
- Scope (after the advisory snapshot): the overlaps the audit measured: lava evaluated by 5 code
  paths (alarm `_hazard`, sentinel `lava_signals`, gates `lava_within_reach`/`lava_behind`, motor
  `lava_near`/`lava_check`, skills `lava_near` x4), low health by 7 (`alarm.low_health`,
  `alarm.health_drop`, `alarm.hit_taken`, INV-E, sentinel LOW_HEALTH, gate risk penalty, StepWatch
  `health_below`), no-progress by 6 (AntiStall, LoopDetector, Commander watchdog, Direct loop breaker,
  StepWatch `no_progress`, `motor.no_progress`; DEBT P2-3), falls by 3.
- Priority 2 + 6 shape: code owns the fact (one `HazardFacts` / `Vitals` reading computed once per
  tick from the shared packet inputs: F3, HUD, pixels, light), every consumer reads that reading;
  each mechanism keeps its own threshold and its own advisory text; act-paths stay behind
  `commander.control: guarded` (unchanged) and the flagged class C interlocks (drowning, lava,
  confirmed fall) stay as they are. Nothing is deleted in this wave (deletion is Deferred, after
  the A/B).
- Steps (one commit per hazard): (1) lava: route the 5 evaluators through one function in
  `rsg/motor/physics.py` / `rsg/motor/hazards.py` (A1-5 + B-4 are the first two steps of this);
  (2) low health: one `vitals` reading in the supervisor context that alarms, INV-E, the sentinel
  and StepWatch read (the gate risk penalty keeps its own number); (3) falls: alarm + sentinel +
  motor drop rules read `fall_is_harmless` from one place (A1-5 did the move); (4) no-progress:
  document the 6 detectors and their thresholds in one table in ADVISORY_CONTROL.md; unify the
  *signal* (steps/IGT/position since last effect) into the packet's progression block, leave each
  detector's threshold and action alone (tuning is Deferred); (5) DEBT P1-3: `_run_reflex` /
  `_run_skill_reflex` call `_ensure_running` without the operator-pause check; `PauseController.
  reason` is private: add the check (infrastructure safety, priority 1's "operator pause may act on
  its own") with a DECISIONS line.
- Owned files involved: `rsg/supervisor/executive.py`, `sentinel/hook.py`, `commander/monitor.py`
  (free), `commander/planner.py`, `direct.py` (advisory-owned) -> only after B-0.
- Tests: `tests/supervisor` (319), `tests/gates`, `tests/motor`, `tests/commander/test_advisory.py`,
  sim e2e in both control modes for all three policies; the threat sweep
  (`tests/supervisor/test_threat_sweep.py`) must keep its baseline numbers.
- Rollback: per-hazard commit revert. Steps 1-4 are pure (same readings, computed once); step 5 and
  any threshold change need DECISIONS.

### B-6  Quarantine the legacy top level (DL-02 remainder), do not delete
- Files: `rsg/arbiter/{llm_arbiter,text_state,wire,decision_model,jev,openjev,random_arbiter}.py`,
  `rsg/strategist/*`, `rsg/runner/stack.py:384-396,462+` (the strategist loop runs only with
  `--arbiter llm`), `rsg/runner/sim_campaign.py:356-365` (`scripted_llm` arm = `tests/integration`
  harness), `rsg/core/registry.py:32`, `rsg/core/guards.py:72,82`, `rsg/runner/doctor.py:119-148`,
  `rsg/eval/ablations.py`, the `Settings.models.arbiter` Literal.
- Steps: (1) docs: ARCHITECTURE 0.2 marks `llm` as the comparison arm, not a controller; package
  docstrings in `rsg/arbiter` and `rsg/strategist` say "legacy comparison arm; kept for
  `--arbiter llm` and the sim-campaign integration harness"; (2) no code deletion; (3) a DEBT entry
  listing the deletion blast radius (the file list above) so the Deferred item has its checklist.
- Tests: `tests/arbiter`, `tests/strategist`, `tests/integration` alone. Docs only + docstrings: pure.

### B-7  Docs consolidation (HT-04, HT-05, HT-06)
- Files: `docs/DEBT.md:5-53` (priority index frozen at 07:45: P0-2 says 40 failing, now 7 -> 0 after
  A1-1; P0-3 superseded by the parallel A/B (DECISIONS 16:30); P1-1 fixed 10:05/10:35; P3-4 = A1-1;
  still open: P1-2 (B-1), P1-3 (B-5 step 5), P1-5, P2-1 (B-3), P2-2 (Deferred DL-04));
  `docs/DECISIONS.md:5-44` (index covers 16 of 51 entries); `docs/ARCHITECTURE.md:14-90` (0.2 table
  has no `direct2` row and `llm` as "CLI default"; 0.3 defaults; 0.5 "40 failing tests");
  `docs/LIVE_RULES.md:116-127` ("Flags as of 13:40" table duplicating 0.3; clean-restart owns the
  file: replace the table with a pointer only); `docs/ENABLING.md`, `docs/MODULES.md` (legacy
  default mentions).
- Steps: (1) after the snapshot merge (every workflow appended to DEBT/DECISIONS), refresh the DEBT
  index: add a status column, re-rank against the six priorities, leave per-track entries untouched;
  (2) DECISIONS index: add the 35 missing rows grouped by flag / status (pending A/B, adopted, fixed);
  (3) ARCHITECTURE 0.2/0.3/0.5: Direct v2 = the one advised central controller, Commander = the
  alternative policy, coded = fallback, `llm` = comparison arm; defaults per B-1; 0.5 points at
  CLEANUP_GATE.md; sections 1-18 untouched; SYSTEM_DESIGN.md (advisory's) referenced, not merged;
  (4) LIVE_RULES flags table -> one line pointing at ARCHITECTURE 0.3.
- Tests: none (docs); `tests/core` if any doc-asserting test exists (grep `ARCHITECTURE` in tests).
- Rollback: revert. Docs only; 0.3 rides on B-1's DECISIONS entry.

### B-8  `GoalGraph.default()` loads a fact base that can differ from the run's (PK-5) -> DECISION
- Files: `rsg/commander/tree_hook.py:167` (`GoalGraph.default()` = `load_fact_base()` from the global
  `Settings.load()`), `rsg/knowledge/goal_graph.py:519,562,569`, vs `rsg/supervisor/context.py:84`
  and `rsg/skills/overworld/kit.py:68` (`GoalGraph(run facts)`).
- Steps: (1) DECISIONS entry (priority 2: structure built from one source); (2) `tree_hook` takes the
  run's `FactBase` (the ProgressionHook already receives settings), `default()` stays for CLIs;
  (3) test: an `RSG__` fact override seen by the supervisor is seen by the tree.
- Tests: `tests/knowledge/test_objective_tree.py` (31), `test_goal_graph.py` (34), the commander tree
  tests, direct2 `end_to_end_tree` sim e2e. Flag `commander.objective_tree` is OFF, so no live effect.
- Rollback: revert.

### B-9  Leftovers blocked only by ownership
- `rsg/knowledge/objective_tree.py:55 STRUCTURAL` (dead; after the advisory 1-line edit merges),
  `rsg/commander/memory.py CommanderMemory.count_for` (dead), `rsg/commander/sound.py:74 _wrap`
  (-> `wrap_degrees`), drop the one-wave aliases/re-exports left by A1-5, A2-1, A2-3, A2-4, A2-5,
  A2-6, A2-7. Pure; directory suites of each.

### B-10  Skills-facing surface of `rsg.motor` (MS-05 second half / MS-16; audit truncated)
- Re-derive at wave start: the 20 skill imports of `rsg.motor.primitives.{blocks,move,aim,gui}`
  internals. Publish the ones skills legitimately need from `rsg/motor/__init__.py` (or
  `rsg/motor/api.py`), keep primitives private. Pure; `tests/motor` + all `tests/skills_*`.

### B-11  HT-03 if the cause is the respawn throttle in `rsg/supervisor/executive.py:839`
- After B-0; IGT-based throttle or test-configurable; DECISIONS entry if the executive's live
  behaviour changes. Tests: the 3 integration tests alone, `tests/supervisor`.

### B-12  Calibration data sprawl and orphaned records (PK-6; audit truncated)
- `calibration/` is a read-only symlink in the worktree, so this is executed in main inside a merge
  window, data only: re-derive the orphan list (records no loader reads) at that time, move them to
  `calibration/attic/` rather than deleting, and run the jar-gated directories in main afterwards.
  Rollback: move back. Pure.

### Wave B status (2026-10-08, see docs/CLEANUP_GATE.md "Wave B")
- Done: B-1 (CLI default `commander`; DECISIONS 00:50), B-2 (a: one SKILLS / image / SOUND helper in the direct2 trio;
  b: `GameFrameKeeper` and the spotter-target readers in `rsg/vision_advisor`), B-3 (env names derived from the
  fields; flags-OFF test; the `SpatialConfig` import stays), B-4 (DECISIONS 01:25), B-5 (fact-source table in
  ARCHITECTURE 0.4; P1-3 closed as not a defect), B-6 (docstrings), B-7 (DEBT index refreshed, DECISIONS index extended,
  ARCHITECTURE 0.2-0.5, LIVE_RULES pointer, ENABLING / MODULES default lines), B-8 (DECISIONS 01:00), B-9, test
  hygiene (`scripts/gate_lanes.py`, `run_alone` marker).
- Not done, with reasons in DEBT 2026-10-08 01:45 [cleanup]: B-10, B-11, B-12, the computed-once hazard object of B-5.

### B gate and merge
- Full gate + jar re-run + sim e2e for commander / direct / direct2 in **both** control modes
  (`guarded`, `advisory`); `tests/integration` alone; commander trace numbers re-recorded under B-1's
  default. Merge window 3 (or one per sub-wave if B-1 lands first: B-1 + B-7 can go as "B-early",
  B-2..B-6 as "B-late").

---

## Deferred: high risk or needs live A/B evidence

| Item | What | Why deferred | Precondition to pull in |
|---|---|---|---|
| D-1 (DL-04, DEBT P2-2) | Replace `Direct2Planner -> DirectPlanner -> CommanderPlanner` (11 private base members reached, 3 PacketBuilders built, prefix/schema assembly repeated 4x, `plan` overridden with `# type: ignore`) with a composed `PlannerCore` (memory, compiler, packet builder, hooks, meter, prefix) used by the three policies | Size L, high risk; all three files owned by advisory / direct-v2 and in flux; needs the sim e2e for three policies in both control modes | both workflows idle for a day; the A/B has picked the default policy (then the other two shrink) |
| D-2 (DL-02 deletion) | Delete the legacy strategist / LlmArbiter path (`rsg/arbiter` legacy modules, `rsg/strategist`, stack.py loop, `scripted_llm` campaign arm, registry/guards/doctor/ablations references, the `llm` Literal) | Removes the comparison arm and the runner's integration harness; DECISIONS item | an arm passes a stage on the scoreboard; `tests/integration` re-homed on a commander/direct2 scripted arm |
| D-3 (ADVISORY_CONTROL.md sec. 1) | Delete the reflex / guard / invariant act-paths that the A/B shows the advised model never needs (`_run_reflex`, `_restrict`, `_pre_fight_top_up`, `ForcedOverride`, `DEFAULT_STALL_FALLBACKS`, coded takeover, Direct loop breaker) | Which ones is an A/B outcome; `guarded` is still the live default | live A/B `advisory-pure` vs `advisory+interlocks` vs `guarded` on the stage scoreboard, decision logged |
| D-4 (DEBT P2-3) | One no-progress detector with tuned thresholds instead of six | thresholds need live data; B-5 step 4 only unifies the signal | scoreboard data from >= 3 attempts per arm |
| D-5 (MS catalogue #10) | Audit the skill-internal give-ups (32 `MotorAbort` sites, ~103 `refuse`, 32 `deadline`, ~108 `budget` mentions, `threat_response.py` 1,230 lines with its own step budget) into time-sliced skills that return status (priority 3) | large, behaviour-changing, overlaps advisory's time-slicing | advisory time-slicing adopted; one skill at a time with a DECISIONS entry each |
| D-6 (DEBT P2-1) | One flag mechanism (env `RSG_SENTINEL`, `--commander-config` JSON, `SkillContext.extras["endgame_config"]`) | needs the flag-shape decision (B-3) and live plumbing (clean-restart) | B-3 landed; clean-restart active |
| D-7 (B-1 second step) | Default `direct2` | A/B evidence | stage scoreboard, DECISIONS |
| D-8 (PK-3 follow-up) | Make the gui stack consume the overlay `FrameGeometry` directly and delete `HudFrame` | medium risk across 13 hud/gui test files for no runtime gain | after A2-3 has soaked one live day |

---

## Summary table

| Wave | Items | Diff size | Owned files touched | Decisions needed | Gate |
|---|---|---|---|---|---|
| A1 | HT-01, HT-02, PK-1 (19/20), MS-03, MS-02, SL dead code, SL-01, MS-01, HT-03 (investigate) | ~500 lines, mostly deletions | none | 1 (MS-01 bug fix, one line) | full suite (now cheaper), jar re-run, 4 sim e2e |
| A2 | PK-4, PK-2, PK-3, DL-03 free half, DL-02 lazy exports, MS-05 geometry, MS-04 DEADLY, HT-03 fix (runner half) | ~1,200 lines, mechanical | none | 0 (HT-03 only if the driver changes) | full suite, jar re-run, 4 sim e2e |
| B | DL-01/HT-07 default, DL-03 direct2 half, DL-05 flags, SL-02, SL consolidation, DL-02 quarantine docs, HT-04/05/06 docs, PK-5, leftovers, MS-16, HT-03 exec half, PK-6 data | ~1,500 lines + docs | advisory + direct-v2 + clean-restart (after their snapshot) | B-1, B-4, B-5 step 5, B-8 (+ B-3/B-11 conditional) | full suite, jar re-run, sim e2e x3 policies x2 control modes |
| Deferred | DL-04, legacy deletion, act-path deletion, P2-3 thresholds, skill time-slicing, P2-1, direct2 default, HudFrame removal | - | - | all | live A/B evidence first |
