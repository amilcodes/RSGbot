# Lockstep game time and the mob fight (paused 2026-10-18)

The user paused the work on 2026-10-18 at about 22:40 EDT. Nothing is running.

This file records, for the work of 2026-10-17 and 2026-10-18:
- what was built and why;
- what every experiment showed;
- exactly where the work stopped;
- how to pick it back up.

Paths starting `../live/` are in the live workspace beside this repo (see docs/LIVE_RULES.md).
In RSGbot, the commit hashes are RSGbot's, and the copied evidence (attempt logs, notes, operator log, bench files) is under `live/` at the repo root.

## 1. Where it stopped (read this first)

### Code and machine state

**Code**
- Last code commit: `fbc192f` ("fight: the pilot names the mob with a box (SAM box prompt), and fight hands back when it loses the mob or is hit from out of view").
- The working tree was clean before this doc. The full list of commits is in section 7.

**Instance 1**
- World: RSG-1, now a bench world. Its FULL run ended, and benches have since run commands in it.
- Benches build their arena around the player.
- Gamerules left set:
  - `doMobSpawning false`;
  - `mobGriefing false`, set by the frame collector.
- The collector also gave effects (resistance, regeneration, saturation). They were cleared with `/effect clear @a` before the last bench.
- The game is unfrozen (`tick.unfreeze`) and every input is released (`input.release_all`).

**Instance 2**
- The game was quit (`client.quit`) to free memory for the fight benches. Relaunch it to the title screen when needed.

**Machine**
- About 8.8 GB of disk is free, and swap is heavy (15/16 GB at one point).
- The memory guard refuses benches unless `RSG_GUARD_SWAP_GROWTH_DISK_GB=3` is set.

### The last experiment: the first model-piloted fight with the pilot-box design

Run details:
- Segment `BENCH_fight_zombie`, arm `pure-astra-lockstep` (gpt-6-astra over the user's Codex login; no Claude calls).
- Attempt `../live/attempts/i1/BENCH_fight_zombie/20261018-223428-direct2-i1`, log `../live/logs/pilot-zombie1.log`.
- The operator stopped it after two decisions, when the user paused.

What happened:
- **DECIDE #1.**
  - Astra saw the zombie and answered `fight box=584/338/664/473 ticks=160 style=shield flee_hp=10`.
  - That was a correct, tight box on the zombie. *The frontier model can name the mob.*
- **ACT #1.**
  - 12 swings, 2 with a hurt flash on the mob. Ended at the tick cap (160).
  - Health 20 -> 16.
  - Facing went from 0/4 to 88/**-87**: the fight ended looking straight up.
- **The debug frames** (`../live/bench/fightdbg/0000.png` to `0086.png`; contact sheet `../live/bench/pilot_zombie1_contact.jpg`):
  - The box start was right, and the track held the zombie from 1.5 to 2.7 blocks through about tick 47.
  - By tick 74 the track had moved onto the **tree leaves above the arena**, and the aim followed it up into the night sky.
  - At tick 130 the zombie was visible at the bottom edge of the view, but the track stayed on the leaves until the cap.
- **DECIDE #2.** Astra noticed ("ended aimed almost straight upward … the zombie is out of view") and looked back down with `look dyaw=-70 dpitch=90`. The run was stopped there.

Diagnosis:
- The pilot's part works.
- The failure is in the tracker:
  - at point-blank range it loses the green zombie;
  - it re-acquires on green leaves (the hue/saturation histogram of a zombie matches oak leaves);
  - fight has no rule that hands back when its aim leaves the band where a ground mob can be.

### First steps on resume (in order)

1. **Fix the leaf/sky lock** in `rsg/commander/fight.py`:
   - (a) **Aim band.** A mob on the ground within a few blocks is never far above eye level. If the tracked aim point would pitch the view more than about 30 degrees up while the mob was level (or below) at the start, treat the track as lost, and end with a hand-back such as "gone (the track went up into the trees/sky; look and fight again with a new box)". This is the general fix; it applies in live worlds too.
   - (b) **Reacquisition.** `_reacquire` and `_like_last` should reject candidates above the horizon line implied by the pitch when the last good track was below it.
   - (c) **Test.** Add a unit test with a fake tracker whose track climbs.
2. **Remove the confound from the bench arena.** In `rsg/live/spec.py` `_fight_bench`, clear the air above the floor high enough (about y+20 over a radius of 12) that no trees overhang the fight. The live game keeps its trees; that is why the guard in step 1 is the real fix.
3. **Re-run the piloted benches** (section 6, step 5): zombie, then skeleton, then spider. Then run `BENCH_night_survival` (a whole night in the open with natural spawning).
4. **Only then** put fight into real runs (FULL_rsg_lives with a `*-lockstep` arm). First decide about the 90-minute IGT cap (section 5).

## 2. Why this work happened (the user's asks, in order)

1. **2026-10-17: the gold-mining wastes runs.**
   - "why would we start with gold?" led to `WASTES_gold_to_pearls`: no gold in the kit; mine nether gold ore safely, craft ingots, barter, and defend with the shield and axe.
   - "fix that truncation yikes, do an audit": the plan had reached the model cut to 300 characters.
2. **2026-10-18 ~00:00: two from-scratch RSG runs** on fresh worlds, piloted by Astra (Codex subscription), with deaths not ending the run (`FULL_rsg_lives`).
3. **"time leaking".** Everything the agent did could be done much faster in IGT. This led to the TAS research and the lockstep harness ("lets really hillclimb to tickspeed harness").
4. **"i want IGT to be counted as IGT".**
   - It is: IGT is the server tick counter (SampledTickSource).
   - The leak was ticks spent in harness waits, not miscounting.
5. **"our agent should essentially be able to smoothly fight a mob".** This led to the fight action:
   - a per-tick loop in lockstep, aimed from pixels;
   - "get mob pvp to a good state".
6. **"why tf are we fighting a skelly without a bow".** RSG has no bow; sword and shield is the only option, and the route guide now says when to fight and when not to.
7. **"looking up and not even trying to look at the attacker".** This led to the tracking fixes and the hand-back when hit from out of view.
8. **"we not beating a witch bro … training our own model seems like a big jump … wire in a strong enough general frontier model".**
   - Witches are out of scope.
   - The detector (MobNet) is paused.
   - New design: **the pilot (a frontier model) names the mob with a box; SAM 2 tracks it per tick; fight hands back to the pilot when it loses the mob.**

## 3. What was built

### 3.1 Lockstep (TAS-style) game time

**Problem.** Think pauses already froze the world, but every body action still let real time run in the game:
- look-ahead probe waits (`mc.wait(1)` / `mc.wait(2)` in `_probe_look`);
- the post-action `mc.wait(2)` settle;
- the pixel body's relock primer and cursor settles;
- input pacing sleeps;
- the real time of each motor call (frame capture, perception).

A turn that should cost 0 ticks (a look) cost several, and a fight could not be timed to the 13-tick sword cooldown.

**Design.**
- The world stays frozen for the whole attempt.
- Game time passes only through `tick.step(n)` with `lockstep:true, await_frame:true`, so the step waits for the rendered frame of the last tick.
- Before every step, an input barrier: flush the posted input events, then poll `input.status` until `queued == 0`, so keys pressed "now" are held during the stepped ticks.

**Files.**
- `rsg/live/lockstep.py`:
  - `LockstepTicker`: `barrier()`, `pass_ticks(n)` in chunks of `max_step`, `ticks_for(seconds)` (at least 1), and a per-step trace when `RSG_LOCKSTEP_TRACE=1` (ticks, caller frames, time).
  - `LockstepSession`: its own `PracticeOracleClient` with tick control (a `tick.step` blocks its own session), `freezer.freeze("lockstep")`, sets `controller.ticker`, and installs the extra `lockstep` in both `agent.executive.context_extras` and `agent.stack.context_extras`. `stop()` undoes everything.
- `rsg/shell/input.py`:
  - `InputController.ticker`.
  - `InputBatch.sleep(seconds, game=True)` steps ticks when a ticker is set. `game=False` means pacing only, costing no game time.
- `rsg/bodies/pixel/actuator.py`: `wait_ticks` goes through the ticker; the relock primer and cursor settles use `game=False`.
- `rsg/motor/context.py`:
  - `ctx.lockstep`.
  - `_lockstep_read_tick()`: a motor read with keys held and no tick since the last read steps 1 tick, so a read never spins forever on a frozen world.
- `rsg/commander/direct_skill.py`: skips the look-ahead waits and the post-action settle in lockstep, via `getattr(mc, "lockstep", None)`.
- `rsg/live/director.py`:
  - `_start_lockstep(agent)` after the video starts; `_stop_lockstep()` in `finally`.
  - A `lockstep` record in the summary.
  - The slow-ratio stall check is off in lockstep.
- `rsg/supervisor/executive.py` `_respawn`: in lockstep, step 20 ticks before clicking Respawn (the death screen's buttons only activate after 20 ticks) and 5 after.
- `rsg/commander/config.py`: `lockstep: bool = False`.
- `rsg/live/parallel.py`: arms `pure-lockstep`, `pure-fable-lockstep` and `pure-astra-lockstep`.

**Mod facts measured live** (`scripts/bench_lockstep.py`, `scripts/bench_attack_debug.py`; `../live/bench/lockstep_bench.png`):
- A turn while frozen costs 0 ticks. The exported frame lags the render counter, so `await_frame` is needed.
- F5 (third-person) costs 1 tick per toggle.
- The input heartbeat must list held keys **by GLFW code** and held mouse buttons, or the mod releases them. A bench bug sent "w" and lost attack this way.
- `tick.step` blocks the session that sent it, hence the separate session.

**Verified** through the whole stack with `scripts/bench_action_mix.py --lockstep on` and `RSG_LOCKSTEP_TRACE=1`, positions checked by the oracle:

| Action | Ticks |
|---|---|
| look, scan | 0 |
| wait N | N |
| use / attack (1 tick) | 1 |
| move 20 (look-ahead included) | 20 |
| hit ×3, gap 12 | 25 |
| inventory click | 1–4 |

**How to use it:**
- `commander.lockstep: true`, or any `*-lockstep` arm.
- Only in TRAINING with the tick freeze.
- Off by default; no other arm changed.

### 3.2 The fight action (`rsg/commander/fight.py`)

A lean action, `fight target=… | box=U0/V0/U1/V1 ticks=20..600 style=shield|aggressive flee_hp=0..19`, with a budget of 800 ticks.

**The loop** (2-tick steps in lockstep):
- **Read.** Each step reads the motor frame (`snap_motor()` plus `body.last_motor_frame`, falling back to `snap()` plus `last_frame`) and the FOV from `body.fov_deg`.
- **Track.** SAM runs through `asyncio.to_thread`; on the event loop it starved the input heartbeat.
- **Aim.** It turns the crosshair onto the track's aim point with `body.look(dyaw, dpitch, REL)`:
  - 33% down the box;
  - 50% when the box is wider than tall (spiders).
- **Distance.** Estimated from the box height (MOB_HEIGHT 1.9), or from the width for wide boxes (MOB_WIDTH 1.4).
- **Movement.** It walks in when farther than REACH (2.9) and backs off when closer than CLOSE (1.6).
- **Shield.** Up (`use`) only within SHIELD_NEAR (4 blocks), or when not walking.
- **Swings.** Only when the weapon has recharged (COOLDOWN: swords 13 ticks, axes 25, hand 5): attack for 1 tick, then release.
- **Guards:**
  - `gate(keys, mob_dist)` uses the hazard reads; lava "ahead" at the mob's own distance is ignored, because the hurt flash reads as lava.
  - Point-blank: when the mask fills the view or touches the edge, distance counts as 1.2 and blind swings continue for up to 40 ticks (BLIND_LOOKS 20).
  - Kiting: "cannot close in" when it never reaches the mob for STALL_TICKS (60); the timer resets whenever in reach.
  - Jump guard: a track that jumps more than JUMP_BLOCKS (3) away is dropped.
  - MAX_CHASE: 20 blocks.
- **Ends** (each is a note the pilot reads):
  - "no mob under the crosshair (look_at it, or give target=)";
  - "gone (dead, or lost: last seen …; look and fight again with a new box if it is alive)";
  - "hit by something not in view (health a -> b); look around (scan) and fight it with a box";
  - "low health";
  - "out of reach";
  - "cannot close in";
  - "gone (the track jumped away)";
  - "tick cap".
- **Note format.** `log.text()`, e.g. "fight: 6 swings (5 with a hurt flash on the mob), 82 ticks; ended: …; health 20 -> 20; mob ~2.7 blocks away at the end".

**SamTracker** (SAM 2.1 tiny via `rsg/policy_rocket/loader.build_sam2_predictor`):
- **Frame.** Resized to 768 px wide; the prompt scale is set after the resize (a bug fixed in `4e7bd40`).
- **Start.**
  - A **box prompt** when the pilot gave one; else a point at the crosshair.
  - If nothing mob-shaped appears, a small ring of point prompts.
  - Picks the largest *compact* candidate, so a spider's floor is never the start.
- **Update.**
  - The box prompt from the last track first, then 6 points around the last aim point.
  - Stops at the first candidate similar enough (< 0.6 distance).
  - Masks are cut to the main connected piece after a morphological closing (kernel w/160), which bridges skeleton gaps.
- **Shape rules.**
  - Share of the frame and height limits relative to the last track.
  - An aspect ratio within 0.5–2× of the start's.
  - Overlay filter (F3 text) and speck filter.
- **Reacquisition.**
  - A hue/saturation histogram learnt from the track (EMA 0.8/0.2).
  - cv2 back-projection blobs, then SAM on the blob, accepted at Bhattacharyya < 0.55.
  - **This is what locked onto the leaves.**
- **Threading.** One `threading.Lock` around all SAM use. Two threads loading SAM at once raised a TorchScript KeyError.
- **Warm-up.** `warm_fight()` loads SAM on the first lockstep body call.
- **Debugging.** `RSG_FIGHT_DEBUG=<dir>` writes every look's frame with the box and aim.

**Pilot wiring:**
- `rsg/commander/direct.py` `_prim_dict`: `box=U0/V0/U1/V1` (image-0 pixels) compiles to the box centre's yaw/pitch (`geom.angles`) plus `box_w`/`box_h` as fractions of the frame. `target=` reuses the look_at resolution.
- `rsg/commander/dsl.py`: Arg kind `"box"`.
- `rsg/commander/direct_skill.py` `_fight`: `look_abs` to the yaw/pitch, then `run_fight(..., start_box=(box_w, box_h))`.
- `rsg/commander/direct_actions.py` / `direct2_actions.py`: the `fight` PrimSpec and its place in LEAN_ACTIONS.
- `rsg/core/bodylock.py`: `LeasedBody.last_frame` / `last_motor_frame` / `fov_deg`.
- `rsg/bodies/pixel/body.py`: `last_motor_frame` is set in `capture_motor`.
- `rsg/knowledge/data/route_guide.md`: the MONSTERS section says to fight one zombie, skeleton or spider with `fight` (weapon held), and not creepers, endermen or groups.

**Tests:**
- `tests/commander/test_fight.py` (10): walk-in with the shield, the gate, the cap, distance and cooldowns, prompt placement at any frame size, kiting, the jump guard, point-blank swings, box start, and the out-of-view hand-back.
- `tests/live/test_lockstep.py` (6).

### 3.3 Bench tooling

**Segments** (`rsg/live/spec.py`):
- `_fight_bench(mob, dist)`:
  - no spawning, midnight, clear weather;
  - kills every non-player within 60;
  - a stone floor with air above it;
  - `/clear`, then a stone sword in the main hand and a shield in the offhand;
  - instant health and saturation;
  - summons the mob `dist` blocks south with `PersistenceRequired`, not a baby;
  - faces the player at it.
- `BENCH_fight_zombie` (6 blocks), `BENCH_fight_skeleton` (8), `BENCH_fight_spider` (6): IGT budget 30.
- `BENCH_night_survival`: spawning on, time 13500, sword, shield, beef and cobblestone, IGT 300.
- `FULL_rsg_lives`:
  - the `continue` setup on a fresh world;
  - `ExitGate(..., fail_on_death=False)`;
  - IGT 4 h, wall 24 h.

**Scripts:**
- `scripts/bench_action_mix.py`: a scripted pilot (injects `commander_clients` with a FakeSessionScript).
  - Mixes: `all`, `walk`, `fight`. The fight mix aims from the oracle, then fights, then waits 40 ticks.
  - `--lockstep on|off`, `--segment`, `--igt-budget`.
  - `--report <attempt>` gives the exact per-action tick attribution from the trace.
  - The fight score comes from an oracle poller that reads mob health and the kill tick.
- `scripts/bench_night.py`: a real arm pilots (`--arm pure-astra-lockstep`, `--segment BENCH_night_survival` or `BENCH_fight_<mob>`).
  - The oracle poller is score only; the agent never sees it.
  - It counts hostile kills within 12 blocks, deaths and the minimum health, and writes `night_score.json`.
- `scripts/bench_respawn.py <inst>`: Tab, Enter on a leftover death screen.
- `../live/bench/fight_series.sh SEG...`: scripted fight benches in a row, with an unfreeze and the respawn step before each. Each result is appended as a line to `../live/bench/fight_series.jsonl`.
- `scripts/collect_mob_frames.py` and `rsg/perception/mobnet.py`: **paused** (section 4.4).

## 4. Experiments and results

### 4.1 2026-10-17: gold-mining wastes runs (WASTES_gold_to_pearls, Fable pilot)

| Run | World | Result |
|---|---|---|
| G1 | Wastes-9, i1 | stopped at ~6 min IGT: the model saw only 300 characters of the plan and skipped nether gold ore; 0 gold |
| G2 | WastesB-6, i2 | died at 10 s IGT |
| G3 | WastesB-7, i2 | crashed at import: an operator edit had a syntax error in `packet.py` for a few seconds |
| G4 | Wastes-10, i1 | setup failed: no roofed floor within 6 blocks (the roof became preferred, not required: `2009e86`) |
| G5 | WastesB-8, i2 | alive at 2306 s IGT when stopped: mined 9+ nether gold ore, crafted 4 ingots (3 left + 37 nuggets), 0 pearls; drifted to a fortress; the iron pickaxe broke |
| G6 | Wastes-10, i1 | died at 431 s IGT to ghast fireballs at an open start, cutting warped stems for a boat; 0 gold |

The audit fixes from these runs (`a7fbe63`, `77dbc0e`):
- the plan reaches the model whole (GOAL block, 6000 characters, "follow the plan" first);
- OK body notes are shown;
- action notes are 600 characters;
- move budgets are 6 × ticks;
- the start search runs in spectator mode with `@a`;
- route-guide fixes (piglin anger rules; crimson and warped planks make no boat).

### 4.2 2026-10-18: two from-scratch RSG runs, Astra (FULL_rsg_lives, before lockstep)

| Game | World | Result |
|---|---|---|
| 1 | RSG-1 (i1) | ended "timeout_cap" at 5392 s IGT. 3 deaths, alive at the end; overworld kit (iron pickaxe, water bucket, flint and steel, shield, boat, furnace), no portal; 898 Astra calls, 6.1 h wall |
| 2 | RSGB-1 (i2) | ended "timeout_cap" at 5390 s IGT. 3 deaths; ocean spawn, almost empty inventory, swimming east at the end; 739 calls, 5.6 h wall |

- Both ended on the **supervisor's 90-minute IGT cap**, not the segment's 4 h budget (section 5).
- Timelapses and real-speed fight clips are in `../live/videos/rsg_astra_2026-10-18/`. None of the clipped fights dealt damage, which led to the lockstep and fight work.

### 4.3 Fight benches with the scripted pilot (oracle-aimed; code changed between trials)

**Zombie (24 attempts).**
- Early trials (17:30–18:20), before the prompt fixes, ended at once ("gone" after 2 ticks), or swung 15–19 times with almost no hits and fell to low health.
- From 20:40 (box prompt first, correct scale), most trials ended "gone" after 4–5 hurt flashes in 55–160 ticks with 0–2 HP lost. A stone sword kills a zombie in 4 hits.
- Where the oracle scored: `220141` was killed at tick 110 (6 swings, 5 flashes).
- Two trials ended "cannot close in" at about 4–5 blocks, and one (`221103`) ended "gone" without a swing.

**Skeleton (17 attempts).** Roughly 3 kills in the last 7.
- `221429` was killed at tick 111, but the fight kept swinging until the cap (it did not notice the death).
- Failures:
  - "cannot close in" at 6–8 blocks (the skeleton backs off and shoots);
  - "gone" after 1–2 flashes (lost track);
  - a 30-block chase of a wrong track before the jump guard.

**Spider (4 attempts).** Poor.
- 22–31 swings for 0–1 visible hurt flash.
- `220721` killed the spider at tick 274 by the oracle, though only 1 flash was seen (the flash count undercounts on spiders).
- Lost 9–15 HP.

**The common failures:**
- tracker drift and fragments (skeleton parts, the floor around a spider);
- losing the mob at point-blank or on knockback;
- attackers out of view.

Each is partly addressed in `25c5ded`, `6be0d04`, `54c4325` and `fbc192f`. None is solved.

Per-attempt fight notes are in each attempt's `decisions.md`. Scored lines are in `../live/bench/fight_series.jsonl`.

### 4.4 The detector track (paused by the user's choice)

- `scripts/collect_mob_frames.py` labels frames with the mod's own projected entity boxes (`labels.configure` / `labels.snapshot`: `bbox_clipped`, `vis`, `det_cls`, `fb`).
  - Output so far: `../live/datasets/mobs_test` (12 frames) and `../live/datasets/mobs_v1` (91 frames).
- `rsg/perception/mobnet.py`: a CenterNet-style ResNet-50 detector, built from cached ImageNet weights, **never trained**.
- Paused because the user prefers a frontier model to naming the mob over training our own.
- `ultralytics` is **not installed**; installing it needs the user's permission.
- Witches are out of scope for fighting.

### 4.5 The piloted fight

See section 1. One trial so far: the box was right, and the tracker drifted to the leaves at point-blank.

## 5. Open issues (not fixed)

**Tracker**
- Leaf/sky lock (section 1).
- Point-blank loss.
- Knockback jumps.
- Fragments.
- Hurt-flash undercount on spiders.
- No detection that the mob died while the fight keeps swinging.

**The 90-minute IGT cap**
- `RuleSet.igt_cap_minutes` (`rsg/core/ruleset.py`, default from `default_igt_cap_minutes(tier)`; enforced by the supervisor) ends any attempt at 5400 s IGT, whatever the segment's budget.
- FULL runs need the cap raised or taken from the segment.

**Other**
- **Real time per fight look:** about 0.8 s with memory OK, 7–30 s while swapping. In lockstep this costs only wall time, not IGT.
- **The FOV verify refused once** (measured 102 vs declared 110) right after the collector had run (mobs and effects in view). Clearing them and restarting passed.
- **The vision spotter** is configured as claude-sonnet-5-5 in the Astra arms, but no calls were observed. Check before relying on it; the user is short on Claude usage.
- **`pie_scan`** is slow and unreliable.
- **RSGbot** has not been synced with any commit since 2026-10-17 (RSGbot main `9e72d5e`, recordings `848d226`). Sync without any AI attribution.
- **`scripts/bench_action_mix.py`** injects its pilot by patching `DirectorOptions`, so it breaks if that constructor changes.

## 6. How to resume (commands, from `rsg-agent/`)

**Common environment for live benches:**

```
export RSG__PATHS__CLIENT_JAR_PATH="$HOME/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar"
export RSG_GUARD_SWAP_GROWTH_DISK_GB=3     # the memory guard refuses otherwise (low disk, heavy swap)
export RSG_LIVE_FRAME_PERIOD_S=30
export RSG_FIGHT_DEBUG=$PWD/../live/bench/fightdbg   # optional: one PNG per fight look
```

1. **Check nothing is running and reset instance 1:**
   - `pgrep -fl "bench_night|bench_action_mix|fight_series|collect_mob"`
   - `.venv/bin/python -m rsg.practice.oracle_cli call tick.unfreeze '{}' --instance 1 --mutate`
   - `PYTHONPATH=. .venv/bin/python scripts/bench_respawn.py 1`
   - If the FOV verify refuses:
     - `.venv/bin/python -m rsg.practice.oracle_cli cmd "execute as @a at @a run kill @e[type=!minecraft:player,distance=..100]" --instance 1`
     - `.venv/bin/python -m rsg.practice.oracle_cli cmd "/effect clear @a" --instance 1`
2. **Unit tests:**
   - `.venv/bin/python -m pytest -q -p no:cacheprovider tests/commander/test_fight.py tests/live/test_lockstep.py tests/commander/test_lean_control.py tests/commander/test_study_flags_off.py`
3. **Lockstep action bench:**
   - `RSG_LOCKSTEP_TRACE=1 PYTHONPATH=. .venv/bin/python scripts/bench_action_mix.py --instance 1 --lockstep on --mix walk --igt-budget 25`
   - Then `--report <attempt dir>`.
4. **Scripted fight series:**
   - `../live/bench/fight_series.sh BENCH_fight_zombie BENCH_fight_skeleton BENCH_fight_spider`
   - Results go to `../live/bench/fight_series.jsonl`.
5. **Piloted fight bench (Astra over Codex):**
   - `PYTHONPATH=. .venv/bin/python scripts/bench_night.py --instance 1 --arm pure-astra-lockstep --segment BENCH_fight_zombie --igt-budget 30`
   - For a night: `--segment BENCH_night_survival --igt-budget 300`.
   - Read the attempt's `decisions.md` and `night_score.json`.
6. **Live runs with lockstep** (from `../live/`):
   - `overnight/next_run.sh <inst> <fresh world> <SEGMENT> direct2@pure-astra-lockstep 0`
   - The 90-minute cap still applies.

**Standing rules that still hold:**
- one agent at a time;
- fresh vanilla worlds for real runs (bench worlds are only for benches);
- no AI attribution in commits or PRs;
- never print the game's command line;
- live evidence in `../live`, never `/tmp`.

## 7. Commits (2026-10-17 to 2026-10-18)

| Commit | Change |
|---|---|
| `3ece0d6`, `5e9344e`, `4493f36`, `af0a963` | Wastes start beside piglins; plan fixes (ghasts, steps, magma cubes) |
| `b6c8bad`, `131f7f1` | WASTES_gold_to_pearls; decisions |
| `063a83a`, `2009e86` | Wastes start roof: required, then preferred |
| `a7fbe63` | The plan and action notes reach the model whole |
| `77dbc0e` | Audit fixes: plan first, move budgets, spectator start search, route guide facts |
| `d5b7a9a` | FULL_rsg_lives |
| `c6912a4` | Lockstep micro-bench scripts |
| `39105a7` | Lockstep game time (flag, arms) |
| `3c9ab9d` | Lockstep: turns, settles and pacing cost no ticks; exact trace |
| `c2f62b8` | Lockstep ticker in the executive's extras; walk mix |
| `437320c` | fight loop with SAM tracking, lean action, fight bench |
| `4e7bd40` | fight: prompt position fix, box prompt first; bench tail waits |
| `910ed35` | fight: shield down from afar, chase limits, jump guard, lava at the mob ignored |
| `c4cd9a8` | Route guide: fight advice |
| `36d4929` | fight: start ring search, spiders by width; bench no spawns, aiming pilot, respawn step |
| `25c5ded` | fight: point-blank swings, relative size limits; spider and night benches |
| `6be0d04` | fight: colour reacquisition, kiting reset, spider centre aim |
| `54c4325` | fight: mask gap bridging, edge point-blank, compact starts |
| `728ef4a` | Mob frame collector (paused) |
| `fbc192f` | fight: pilot box and hand-back |
