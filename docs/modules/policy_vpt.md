# policy_vpt: the experimental learned movement controller (VPT / STEVE-1)

Owner paths: `rsg/policy_vpt/`, `tests/policy_vpt/`, this file. Research only. This is an experiment against the scripted motor (Track A primitives). **Nothing here has run in a live game yet.** Weights, licences and downloads are covered in [docs/LICENSING.md](../LICENSING.md).

## What it is

The controller is OpenAI's VPT network (MIT, vendored in `third_party/vpt`) or STEVE-1, a goal-conditioned VPT 2x (weights only, no licence, so its conditioning layer and prior are re-implemented in `loader.py`). It sits behind the Track B interface:

* `rsg.motor.policy.vpt.VptPolicy` delegates to `rsg.policy_vpt.policy.NativeVptPolicy` when `models.policy_weights_path` names a `.weights` checkpoint or an experiment spec (`.yaml`/`.json`). A TorchScript path keeps the old behaviour.
* `build_motor_policy` builds that policy in the realtime tier. It now also builds it in the pause tier for the native backend only, with `task_skills_only=True`.
* `rsg.motor.register` registers the policy's `task_skills()`. In the realtime tier it also registers `motor.policy_run` (the generic 20 Hz `PolicySkill`).

| File | Contents |
|---|---|
| `preprocess.py` | Turns a frame into 128x128 RGB uint8. It cuts the title bar (from `Frame.meta["title_bar_px"]`, or from the declared content height), then resizes with `cv2.INTER_LINEAR` (VPT's requirement). `aspect="squash"` (default) squashes like VPT; `"crop_16_9"` centre-crops first |
| `decode.py` | Turns VPT's factored action into a `PolicyAction`. The 20 buttons are in `Buttons.ALL` order. Hotbar N becomes `hotbar=N-1`. Camera bins are mu-law (maxval 10, binsize 2, mu 10) giving 0, ±0.62, ±1.61, ±3.22, ±5.81 and ±10 degrees per tick, in `[pitch, yaw]` order. Also contains `encode_factored`, `camera_counts` and `gain_matches_vpt` |
| `chunking.py` | `ChunkConfig(ticks=k, camera="first"/"spread"/"repeat")`: one decision is held for k ticks. One-shot inputs fire on the first tick only |
| `model.py` | `ModelSpec` (which checkpoint: kind, files, device, stochastic, `cond_scale`, prompt, seed, chunking, aspect), loaded from a `.weights` path or a spec file. `TorchVptModel` is one recurrent step that returns the factored action. `PolicyModel` is the protocol |
| `conditioning.py` | STEVE-1 goals. Published visual prompts are matched by name or keyword ("chop the tree" matches wood, "mine stone" matches dig). Text prompts go through MineCLIP text and the prior, and only work if a CLIP tokenizer is passed in (not downloaded: `NotConfigured` otherwise) |
| `policy.py` | `NativeVptPolicy`: `load`, `reset(instruction)` (resets recurrent state, sets the STEVE-1 goal), `decide(frame)` (one step in a worker thread) and `act` (the `PolicySkill` adapter, 1-2 tick chunks). `UnreadableSpec` fails closed |
| `safety.py` | `TaskSafety`, `TaskActionFilter` (per-task action filter) and `AbortWatch` (early stops) |
| `skills.py` | `LearnedTaskSkill` and the four tasks; `build_task_skills` and `register_task_skills` |
| `evaluate.py` | Offline open-loop probe on saved frames, using labelled frame groups |
| `replay.py` | Offline replay on saved live frames: `seq` (frame sequences, recurrent state carried, overlay images), `pan` (camera-only closed loop: a FOV-70 virtual camera rotated inside a FOV-110 frame by the model's own camera output, scored against a birch-bark mask, with stand-still and sign-shuffled baselines), `latency` (steady-state per-decision cost on MPS and CPU) |
| `reasons.py` | Registers `policy.settings_mismatch`, `missing_tool`, `goal_unreadable`, `aborted_damage`, `aborted_hazard`, `aborted_hostile`, `aborted_screen`, `wrong_dimension`, `budget_exhausted` |
| `testing.py` | `FakeVptModel` (scripted actions, run through the real decoder), `StaticFrameSource`, `fake_spec` |
| `bench.py`, `fetch.py`, `loader.py`, `model_file.py`, `prompts.py`, `vendor.py` | From the install step: benchmark, official-source downloader, network builders, safe unpicklers |

## Skills

| Skill | Goal check (observational evidence) | Default budget | Attack allowed on (F3 targeted block) | Tool |
|---|---|---|---|---|
| `policy.chop_tree` (`logs`) | The hotbar count of `*_log`/`*_wood` rises by `logs` (HUD) | 1200 ticks | logs, wood, leaves | an axe is selected if present |
| `policy.mine_stone` (`cobblestone`) | The hotbar count of cobblestone rises (HUD) | 1200 | stone variants, dirt, grass, gravel, sand, leaves | a pickaxe is required (`policy.missing_tool`) |
| `policy.mine_ore` (`items`, `count`) | The hotbar count of `items` rises (default coal, iron ore) | 2400 | the above plus the ores | a pickaxe is required |
| `policy.explore` (`distance`) | Horizontal F3 distance from the start reaches `distance` | 1200 | leaves and plants only | none |

Common parameters are `max_ticks` (also capped by the call's tick budget), `chunk_ticks`, `prompt` (a STEVE-1 override) and `settings` (`auto`/`switch`/`require`/`ignore`).

* **Outcomes.** SUCCEEDED requires the evidence. When the budget runs out the outcome is FAILED `policy.budget_exhausted`, or PARTIAL when some progress was seen. A broken block seen on F3 is counted in `stats["breaks_seen"]` but never counts as success. The item has to show up in the hotbar.
* **Preconditions.** The hotbar must be readable, and it must have room (an empty slot, or a non-full matching stack). A pickup into the main inventory is invisible to the HUD.
* **Overworld only.** The skill refuses elsewhere (`policy.wrong_dimension`), and it aborts if the dimension changes.
* **Settings.** VPT and STEVE-1 were trained at FOV 70, and each skill declares `required_fov = 70`. With `auto`, the pause tier switches the FOV through the options menu (`rsg.motor.fov.fov_for`, restored afterwards). The realtime tier refuses (`policy.settings_mismatch`). Every other difference from the training setup is recorded in `stats["setup"]` rather than switched:
  * F3 is open: its text covers both sides of the frame.
  * GUI scale 3 on a 2880x1744 window: the hotbar is about 3.8% of the frame height, versus 6.1% in training, and the aspect is 1.65 rather than 1.78.
  * gamma 5.
  * fast graphics.
  * no view bobbing.
* **Gate tags.** The skills declare `unsneaked_move_near_edge`, `sprint` and `look_at_enderman`. The mining skills also declare `lava_adjacent` and `tunnel_1x2_plain`. Everything else in `POLICY_ACTION_TAGS` is enforced by the filter (see below), so the gate catalog removes these skills only where those gates apply.

### Timing modes (`stats["mode"]`)

| Mode | When | How | IGT cost of inference |
|---|---|---|---|
| `realtime` | realtime tier | capture, infer, apply k ticks paced to 50 ms (exact-tick bodies: one tick per action). End-to-end latency over the 200 ms alarm drops the chunk and runs safe idle; three in a row fail with `policy.latency_alarm` | all of it |
| `pause_chunked` | pause tier | infer while paused, then resume, run k ticks (default 4), capture and pause again (`Stepper`). Frame and readings are captured before the pause menu covers the screen. After a chunk that ends with `attack` held, the world is **not** paused, because the pause releases keys and would reset mining progress | only while mining (`stats["unpaused_infer_ms"]`) |
| `tick_stepped` | practice/training runs with `extras["tick_stepper"]` (async `freeze`/`step(n)`/`unfreeze`, such as the practice mod's tick stepper minted by `rsg.training`) | frozen while thinking, then one tick stepped per action. This is how MineRL trained VPT | none |

Holding a decision for k ticks departs from how the model was trained. VPT decided every tick, and JARVIS-VLA saw 3-action chunks cut success from 0.67 to 0.20. Treat `chunk_ticks` as an experiment parameter.

### Safety wrapper

Every tick's action passes through three steps in order:

1. The Track B `ActionShield`.
2. `TaskActionFilter`.
3. The shield again.

The filter enforces these rules:

* **Never drop.**
* **No inventory, offhand swap or `use`.** So no block placing, eating, containers, boats, bartering or shelters.
* **No hotbar changes.** The tool is selected by the skill.
* **Attack only on the task's allowed blocks.** F3 must show a targeted block within block reach of the eye (the 1.16 F3 ray is 20 blocks, so a log in view is not a log in reach; `attack_target_out_of_reach`) whose id matches the task's patterns, and no protected or hostile entity can be detected near the crosshair. Within a multi-tick chunk every tick is checked against the same capture, so attack is dropped once the camera has turned more than 2.5° from that view (`attack_view_moved`). When a mining chunk leaves the world running for the next inference, only attack (and sneak) stay held; movement keys are released. Piglins, piglin brutes, zombified piglins, endermen, iron golems, wolves, villagers and end crystals are never attacked.
* **Endermen.** A camera turn that would bring a detected enderman near the crosshair is zeroed.

Esc, F-keys and chat cannot be produced: they are absent from VPT's action space and from `PolicyAction`, and the runner only calls `set_keys`, `look` and `select_slot`.

`AbortWatch` stops the skill and releases keys on any of these:

* a loss of one heart, or health below 12;
* a fall of more than 3.5 blocks between readings;
* fire, or lava within 3 blocks;
* a detected hostile within 8 blocks;
* any screen other than in-game or pause;
* death;
* a dimension change.

Cancellation, lease revocation and any pause the skill did not take stop it at the next tick, so reflexes and alarms preempt it.

**Known gap.** The entity rules read the DETECTIONS channel. Without the trained detector that channel is classical CV only. F3 in 1.16.1 does not show a targeted entity, so an entity standing between the crosshair and the targeted block cannot be ruled out. Restricting the skills to the Overworld is the mitigation.

## Enabling (experiment)

1. Weights: `python -m rsg.policy_vpt.fetch` (already done: `models/MANIFEST.json`).
2. Write a spec, `models/policy_vpt.yaml` (git-ignored, like all of `models/`):

   ```yaml
   kind: steve1                 # or vpt
   weights: steve1/steve1.weights   # vpt/rl-from-early-game-2x.weights, vpt/foundation-model-1x.weights
   prompt: wood                 # STEVE-1 default goal; each skill passes its own (wood, dig, explore)
   device: mps
   stochastic: true
   cond_scale: 7.0
   chunk_ticks: 1               # realtime; the pause tier uses max(chunk_ticks, 4)
   chunk_camera: first
   aspect: squash
   ```

3. Set `RSG__MODELS__POLICY_WEIGHTS_PATH=models/policy_vpt.yaml` (or `models.policy_weights_path` in `rsg.yaml`). The runner then registers `policy.chop_tree`, `policy.mine_stone`, `policy.mine_ore` and `policy.explore` in both tiers, plus `motor.policy_run` in the realtime tier. A bad spec, missing files or no torch publish `NotConfiguredEncountered("motor.policy")`, and the run continues without them.

## Measurements (2026-10-06, offline, no game)

**Latency.** These are MPS fp32 timings at steady state (the 128-frame memory full), measured while the Mac was heavily loaded (load average about 22). Source: `models/eval/steady_latency.json`.

| Model | p50 | p95 |
|---|---|---|
| VPT foundation 1x | 34 ms | 66 ms |
| VPT rl-from-early-game 2x | 57 ms | 83 ms |
| STEVE-1 (CFG batch of 2) | 54 ms | 68 ms |

Only 1x fits the 50 ms tick. Under that load, 2x and STEVE-1 need `pause_chunked`, `tick_stepped`, or `chunk_ticks` ≥ 2 in the realtime tier. Half precision would need the model built in fp16 (VPT's attention asserts that all its inputs share one dtype). That patch has not been made.

**Open-loop probe** (`python -m rsg.policy_vpt.evaluate`; results in `models/eval/probe_*.json`). This is not a success rate. 33 hand-labelled saved frames from the live S1 and `smoke.chop_tree` segments were used, captured at FOV 110 with F3 open. For each frame the state was reset and the same frame fed 16 times, over 2 seeds:

| Model | P(attack), log at crosshair (8 frames) | P(attack), no tree (12) | Mean yaw, tree on the left (3) | Mean yaw, tree on the right (4) |
|---|---|---|---|---|
| VPT 1x foundation | 0.13 | 0.00 | +0.27° | +0.25° |
| VPT 2x rl-from-early-game | 0.37 | 0.09 | −0.42° | −0.08° |
| STEVE-1, prompt "wood" | **0.63** | 0.04 | **−6.1°** | **+1.7°** |
| STEVE-1, prompt "dig" | 0.29 | 0.67 | −4.2° | −7.7° |

With "wood", STEVE-1 attacks logs under the crosshair and turns toward a visible tree on the left (all 3 left frames: −1.3°, −7.9°, −9.2° per tick). Right-side trees gave mixed results: of the 4 frames, 1 turned right clearly (+9.4°), 2 barely moved, and 1 turned left (−2.3°). With "dig" it pitches down about 7-9° per tick and attacks whatever is in front, which is what that prompt means. The prompt conditioning therefore works on our frames despite F3, FOV 110 and the smaller hotbar. Plain VPT shows little target-directed behaviour in this probe. The open-loop probe cannot show whether the closed loop converges: the frames do not react to the actions, the samples are small, and the frames were not at FOV 70. Use, drop, inventory and hotbar choices, which the filter would rewrite, were 0-11% of decisions.

## Offline replay on live frames (2026-10-06 afternoon, `python -m rsg.policy_vpt.replay`)

Inputs: 186 in-game periodic frames from four S1 attempts (`083416`, `075707`, `092104`, `081720`). Inventory screens and 6 frames that captured the desktop instead of the game were excluded. Each frame is labelled with the F3 "Targeted Block", read by eye from crops. Reach is the distance from the eye to that block, using the oracle position at the frame's time. Label counts: 38 log in reach, 117 ground (grass/dirt/sand/gravel), 11 leaves, 3 stone in reach, and the rest unknown or sky. The prompts resolve to STEVE-1's published visual prompts: "chop a tree" to `wood` and "mine stone" to `dig`. There is no text route without the CLIP tokenizer. Outputs, including every overlay image, are in the session scratchpad under `live/vpt_offline/`. That location is not in the repo.

**Sequences** (`seq`: recurrent state carried through each attempt's frames, 8 decisions per frame, MPS):

| Model / prompt | P(attack), log in reach | P(attack), ground | AUC of attack (log vs ground) | Camera |
|---|---|---|---|---|
| STEVE-1 "chop a tree" | 0.82 | 0.54 | 0.72 | Near-still on a log (mean \|cam\| 1.7°/tick). Elsewhere it moves about 4.5°/tick. It often pitches up toward a trunk overhead (e.g. 083416/0032, 0044) |
| STEVE-1 "mine stone" | 0.64 | 0.85 | 0.30 | Pitches down 4-9°/tick and attacks whatever is underfoot. On all 3 stone-wall frames it looks **away** from the stone, down toward the floor |
| VPT 2x (no goal) | 0.41 | 0.14 | 0.78 | Small, undirected camera moves |

Carrying the state makes STEVE-1 attack far more readily than the reset-per-frame probe above did (0.54 against 0.04 on non-tree frames). The attack rate climbs over the first few frames of each sequence. Attack therefore does not work as a log detector. In the skills, `TaskActionFilter` (F3 targeted-block gate) is what keeps it from digging grass.

**Camera closed loop** (`pan`: 10 birch frames, starting yaw −20/0/+20°, 2 seeds, 60 decisions per trial, 60 trials per condition). This is camera-only: forward and jump have no effect, the HUD is mostly out of the FOV-70 crop, and the bark mask misses shaded bark. Of the 46 trials that started off a log:

| Condition | Trials reaching a log | Median decisions to reach | Share of steps on a log | P(attack \| on log) | Angle to nearest log, start → end |
|---|---|---|---|---|---|
| STEVE-1 "chop a tree" | 0.57 | 5 | 0.36 | 0.80 | 15.1° → 6.8° |
| VPT 2x | 0.54 | 20 | 0.25 | 0.78 | 15.1° → 6.0° |
| Same camera magnitudes, random signs | 0.54 | 15 | 0.21 | 0.60 | 15.1° → 13.2° |
| STEVE-1 "mine stone" | 0.22 | 3.5 | 0.08 | 0.43 | 15.1° → 23.1° |
| Stand still | 0.00 | – | 0.00 | – | 15.1° → 15.1° |

STEVE-1 "wood" reaches a log 3-4 times faster than the direction-shuffled control and then stays on it and attacks. Clean cases: 092104/0020 (turns 20° right onto the trunk base) and 083416/0053. It reaches a log **no more often** than the shuffled control. It ignored a trunk filling the right third of the view (083416/0035, every start). In birch forest, almost any random walk eventually crosses some trunk.

**Latency per decision** (= per chunk; steady state after 130 steps, full 2880x1744 frame plus preprocessing, load average 7-8, torch's default 4 threads on CPU):

| Model | MPS p50 / p95 | CPU p50 / p95 |
|---|---|---|
| STEVE-1 (CFG batch of 2) | 46 / 53 ms | 203 / 277 ms |
| VPT 2x | 37 / 43 ms | 106 / 161 ms |
| VPT 1x | 24 / 42 ms | 46 / 65 ms |

Preprocessing takes about 2 ms. Screen capture and perception are **not** included. For STEVE-1, realtime k=1 misses the 50 ms tick at p95 even before capture, so the realtime tier needs k ≥ 2 on MPS, or k ≥ 8 on CPU (p95 inside k×50 ms).

**Wall time per minute of IGT, `pause_chunked`.** One pause/resume/capture cycle measured 1.35-1.77 s (mean 1.54 s; 6 move-pause-check steps on 2026-10-06 at 03:31). The smoke attempt agrees: 116 pauses cost 174 s of wall time beyond IGT, about 1.50 s each. Wall time per IGT minute is then 60 s + (1200/k) × (1.54 s + inference):

| k (ticks per chunk) | 4 | 8 | 20 |
|---|---|---|---|
| STEVE-1 on MPS | 536 s (≈ 9 min) | 298 s (≈ 5 min) | 155 s (≈ 2.6 min) |
| STEVE-1 on CPU | 583 s | 322 s | 165 s |

The model is under 4% of the cost. The pause cycle dominates. Chunks that end with attack held run unpaused, so mining costs IGT for capture and perception (0.25-0.96 s per capture under load, per the operator log) instead of wall time. `tick_stepped` would avoid the pause menu entirely but has not been measured. For comparison, the coded S1 attempts ran at an RTA/IGT ratio of 1.0-2.4.

## Tick-stepped live test (`rsg.policy_vpt.tick_loop`, TRAINING only)

The earlier measurements were offline and open-loop. That is not how VPT was trained. `TickLoop` runs a model the MineRL way in the live practice game:

* One model step is one game tick. The world is frozen with the practice mod's tick control (`tick.freeze`, then `tick.step_observe {n: 1, await_frame: true}` per step), so model latency costs wall time, not game time.
* The observation is the game window's own image (window-only capture), cropped to 16:9 and resized to 128x128 with `INTER_LINEAR`, then converted from BGR to RGB.
* Actions go through the mod's remote input (`input.events`), so the game never needs focus. `ActionInjector` sends only the key and button changes, taps hotbar keys, and converts camera degrees to mouse counts at the engaged `deg_per_count`. Fractions of a count carry over to the next tick. Each tick waits until the mod reports the events as applied (`input.status`: nothing queued on a later frame).
* The safety filter is the `policy.chop_tree` one (`TaskActionFilter`, attack on logs and leaves only, no use, drop, inventory or hotbar). F3 is hidden in these conditions, so the targeted block comes from a ray cast over `state.blocks` from the oracle's eye position and look angles. Every veto is counted.
* Success is the oracle's log count going up. Each trial records its game time to the first log, wall time per game second, steps per second, vetoes by reason, and a frame strip (one frame every 2 s of game time).

The driver lives in the operator scratchpad (`live/vpt_live/run_arm.py` and `fov.py`). It runs one model per process and refuses to start if free memory is under 25% or free swap is under 2 GB. It reuses the bench T1 arena: a natural trunk 3-10 blocks away, random yaw, an empty inventory, time 1000, and hostiles killed. Every arm uses the same seeds, so the setups match. `fov.py` sets the FOV through the in-game Options slider using mod input only. Each click is checked against the oracle's `screen_open` events, and the result is checked in `options.txt`.

Tests: `tests/policy_vpt/test_tick_loop.py` covers the ray cast, the detection angle signs, input diffs and the sub-count carry, success, a veto-driven timeout, error handling with key release, the input settler, and operator pause and resume.

## Tests

`tests/policy_vpt/` has 42 tests (4 in `test_replay.py`: virtual-camera geometry, the bark mask, a scripted closed-loop pan and the overlay layout):

* **Pure parts:** decoding against the vendored VPT code (all 8641 joint actions decode to known inputs only), preprocessing, chunking, specs and prompts.
* **Fake-model skills on the simulator:** goal evidence, task-filter vetoes, abort rules, the three timing modes (including "think while paused, mine without pausing"), the FOV refusal, the latency alarm, and the registration and runner hooks.
* **Real 1x weights on CPU, end to end:** skipped without torch or the weights.

## Next steps (need the Mac free; nothing is run without the user)

**Readiness (after the replay).** The code path is ready for a small live smoke test. The policy is not ready for a timed A/B against the scripted chop. At k=4 one IGT minute costs about 9 minutes of wall time, which is several times the scripted motor's ratio. The offline evidence also gives no reason to expect a higher success rate:

* STEVE-1 "wood" attacks reliably once a log is under the crosshair.
* It reaches a trunk faster than random-direction turning, but not more often.
* "dig" digs downward and does not mine stone in front of it. Use it for dig-down-to-stone, if at all.

The cheapest informative live run is `policy.chop_tree` with the trunk already within about 20° and 3 blocks: about 10 attempts at k=8 in the pause tier, recording breaks seen, filter vetoes and wall time.

1. Live A/B on the S1 segment: `policy.chop_tree` (STEVE-1 "wood", pause tier, FOV 70 switched) against the scripted chop. Run N≥10 attempts each from the same spawn positions, and record successes, IGT, wall time, vetoes, aborts and pauses.
2. The same with VPT 2x rl-from-early-game, and with `chunk_ticks` 2 and 4 in the realtime tier, to measure how much chunking hurts.
3. If STEVE-1 is useful: the fp16 build patch (latency), F3-region masking experiments, and the practice-mod `tick_stepped` mode for training-mode evaluation.
