# The rsg-practice mod

`mods/rsg-practice` is a Fabric mod for Minecraft Java 1.16.1. It lets us test, train and score the agent on any part of the game without playing a full run. With it you can:

* drop into a practice scenario for any phase of the playbook;
* read ground truth (state, structures, eye target, dragon) and an event stream over a localhost socket;
* stream detector labels aligned to rendered frames;
* freeze and step ticks for training;
* run the validation-fact experiments.

> **Never load it in a ruleset run.** The mod is a privileged channel: it exposes unfiltered game state, changes the game on command and can stop time. All three are banned by the declared ruleset (`rsg.core.ruleset.DECLARED_BANS`: no commands, no tick or time manipulation, no mods that expose game state). A run made with the mod present cannot be certified. Keep a separate game instance for practice, or remove the jar and the marker file before a ruleset run.

Design: [`mods/rsg-practice/DESIGN.md`](../mods/rsg-practice/DESIGN.md). Wire protocol: [`mods/rsg-practice/PROTOCOL.md`](../mods/rsg-practice/PROTOCOL.md).

## Status (2026-10-04, implementation round 1)

Every component is implemented, and `./gradlew build` (Loom 1.17.21, Gradle 9.5.1, on openjdk 23) produces a Java 8 jar (class major 52). Every op in PROTOCOL.md has a real handler.

Verified so far:

* config, markers, the ruleset-sentinel hard stop, the F3 tag and window title;
* the oracle socket layer against a running dev server (auth, busy, oversize lines, pipelining, subscribe filters, `clock.sync`);
* all 9 server-side mixin target classes load with the mixins applied on a dev server;
* a static audit of every mixin in the built jar against the 1.16.1 intermediary game jar (115 checks, 0 errors after the frame-export round of 2026-10-06);
* the label projection against the game's own matrices in a test harness.

**Not yet run in a live game:** anything that needs a loaded world (scenarios, state ops, events, experiments) and anything client-side (labels, lockstep stepping, screen events). The dev server stops at the Mojang EULA, which only the user can accept, and `runClient` has not been started. The first in-game session should start with `/rsgp status`, then one scenario per phase and `/rsgp validate v14` (boat fall, quick and fully automatic).

## Install (practice instance only)

1. Create a **separate** 1.16.1 instance (MultiMC or Prism, or a separate `--gameDir`) with Fabric Loader 0.19.5 (any loader 0.11 or newer works) and Fabric API `0.18.0+build.387-1.16.1`.
2. Build the mod with `cd mods/rsg-practice && ./gradlew build`, then copy `build/libs/rsg-practice-0.1.0.jar` into the instance's `mods/` folder.
3. Start the game once. The mod writes:
   * `config/rsg-practice.json`, with everything off and a random oracle token;
   * `rsg-practice.marker.json` in the game directory.

   The F3 screen shows `RSG PRACTICE 0.1.0 [inactive]` after the vanilla lines, and the window title ends in `| RSG PRACTICE`.

## Enable the dev flag

Edit `config/rsg-practice.json`, then restart the game. The file is read at startup only.

```json
{
  "dev_mode": true,
  "oracle": {"enabled": true, "port": 47615, "token": "<generated, keep secret>"},
  "labels": {"enabled": false, "every_n_frames": 1, "sink": "stream"},
  "tick":   {"enabled": false, "min_tps": 0.5, "max_tps": 200.0, "max_step": 1200}
}
```

* `dev_mode` is the master switch. When it is off, only the announcement, the markers and `/rsgp status` work.
* `oracle.enabled` opens `127.0.0.1:<port>` (IPv4 loopback only). Clients authenticate with `oracle.token`, or the game process's `RSG_PRACTICE_TOKEN` env var overrides it. The `hello` line must arrive complete within 5 s and be at most 8 KiB, or the connection is closed.
* `labels.enabled` turns on frame labels. They are produced only while a client subscribes, or when `sink` is `file` or `both`.
* `tick.enabled` allows freeze, step and rate. Use it in TRAINING setups only. It also lets V15 (corner hits) run at 100 TPS instead of taking about 15 minutes.
* Practice worlds must be created with **Allow Cheats: ON**. Every gameplay-changing feature refuses in worlds without cheats.
* `hud_watermark: true` draws a small red tag on the HUD. It is off by default because it would appear in training frames.

## Commands

All gameplay-changing commands need permission level 2 (cheats) and `dev_mode`.

| Command | Does |
|---|---|
| `/rsgp status` | version, config summary, gate state, component status (always available) |
| `/rsgp list` / `/rsgp scenario list` | list scenarios |
| `/rsgp scenario start <id> [--variant n] [--kit preset] [--param k=v ...]` | set up a scenario (Easy, time, kit, effects, place). `/rsgp scenario <id>` is shorthand; `--seed-variant n` is an alias of `--variant`; `--param` values are parsed as JSON |
| `/rsgp scenario status \| stop \| reset` | inspect, abort or restart the active scenario |
| `/rsgp kit list` / `/rsgp kit apply <preset> [--keep]` | kit presets (`--keep` keeps the current inventory) |
| `/rsgp locate <bastion_remnant\|fortress\|stronghold\|...> [--type bridge] [--max n] [--radius chunks] [--dim nether]` | structure starts with bastion type, stronghold starter staircase and portal room |
| `/rsgp player reset [--clear] [--kit preset]` | heal and reset the player |
| `/rsgp difficulty <level>` / `/rsgp time <ticks\|day\|noon\|dusk\|night\|midnight>` | world settings |
| `/rsgp oracle status \| sessions \| eye` | oracle state, connected sessions, the vanilla eye target from your position |
| `/rsgp labels status \| once` | label status; `once` labels the next frame into `<output>/labels/once-<frame>.json` |
| `/rsgp tick status \| freeze \| unfreeze \| reset \| step [n] \| rate <tps>` | tick control (TRAINING only; works while frozen, typed in chat) |
| `/rsgp validate <fact-id\|V-id\|experiment\|all> [json-params]` | run an experiment (`all` queues every automatic one in V order) |
| `/rsgp validate list \| status \| results \| abort \| run <experiment> [json] \| mark <key> [value]` | experiment control; `mark done` finishes a semi-automatic run |

Every gameplay change made by a command is recorded in the world marker.

Scenario notes:

* The scenario clock starts only after deferred setup (portal transit, dragon spawn, golem check, End terrain) finishes. Do not freeze ticks during setup, or `scenario.start` times out.
* The lava-pool search, fortress spawner scan and stronghold room scan generate chunks on the server thread; the game freezes for several seconds during their setup.
* `end.arrival` variants: `natural`, `open`, `gap`, `overhang`, `buried_shallow`, `buried_deep`.
* `recovery.death` supports the overworld only (causes fall, generic, magic).
* **Scenarios do not clean up after themselves.** Experiments undo their changes; scenarios do not. Every variant-0 site is world spawn (`Place.variantOrigin`), so the lava pool `portal.lava_pool_cast` generates, the portal `nether.*` builds, the death bed and the shelters all pile up there and around it, and an attempt's chopped trees and crafting tables stay where it played. `spawn.structureless` variants only avoid fluids underfoot and three structure kinds. For fresh starts the Python side uses audited spawn anchors with a per-attempt site restore (`docs/ANCHORS.md`). The S2 portal segment clears its own residue (`ScenarioSetup.residue_*`).

The scenario ids are:

* Spawns: `spawn.structureless`, `spawn.village_golem`, `spawn.shipwreck_treasure`, `spawn.ruined_portal`.
* Portal and Nether: `portal.lava_pool_cast`, `portal.cave_lava_cast`, `nether.arrival`, `nether.structure_search`.
* Bastions and pearls: `bastion.bridge`, `bastion.housing`, `bastion.stables`, `bastion.treasure`, `pearls.barter_booth`, `pearls.warped_enderman_cell`.
* Fortress: `fortress.blaze_bunker`, `fortress.blaze_bunker_fire_res`.
* Eyes and stronghold: `exit.eye_triangulation`, `stronghold.entry`, `stronghold.portal_room`.
* The End: `end.arrival`, `end.crystals_intact`, `end.dragon_perch`.
* Survival: `recovery.death`, `survival.night_shelter`, `survival.creeper_ambush`.

Add or override scenarios and kits with JSON files in `config/rsg-practice/scenarios/` and `config/rsg-practice/kits/`.

## Labels

Turn on with `"labels": {"enabled": true}` (plus `dev_mode`). Labels are produced only while something listens: a subscribed oracle session, `sink: "file"` or `"both"` (JSONL under `<output>/labels/`), the debug overlay, or a pending `labels.snapshot` / `/rsgp labels once`.

* Config keys: `every_n_frames`, `max_entity_distance` (64), `block_radius` (24), `categories`, `max_per_category` (256), `merge` (`none` or `component`), `occlusion_samples` (9), `sink`, `debug_draw`, `frame_tag`. `labels.configure` can also set `entity_types`, `max_rays` (default 2048 occlusion rays per frame), `min_box_px` and `include_matrix`; it applies to everyone, and `{"reset": true}` reverts to the file.
* Default categories now include `magma`, `dragon_breath` and `dragon_part`.
* Every box carries `det_cls`, the Python detector's class name. The map is `rsg_practice/label_classes.json` in the jar; override it with `config/rsg-practice/label_classes.json`.
* **`frame_tag` and `debug_draw` put marks on captured frames.** Leave both off for training data unless you need exact frame matching (frame tag) or are debugging boxes.
* If the per-frame cost is too high (the Nether, with lots of lava), raise `every_n_frames` or lower `max_rays`.

## Training harness notes

* Set `"tick": {"enabled": true}` in `config/rsg-practice.json` (read at startup only).
* Run the client with uncapped FPS and vsync off: each lockstep tick needs at least one rendered frame (two with `await_frame`).
* Set `pauseOnLostFocus:false` in `options.txt`; a pause menu blocks stepping (`conflict`).
* Use `tick.step_observe {"n": 1, "await_frame": true}` when the captured frame must match the snapshot exactly. Without it, other mobs on screen can lag server ground truth by up to 3 ticks (vanilla interpolation).
* While frozen, GUI clicks, typing into an already open chat and mouse look still apply immediately. Key bindings that the client handles in its tick (opening chat or the inventory, hotbar keys) wait for the next stepped tick, so to get out of a freeze by hand use the oracle (`tick.unfreeze`), or Esc, then Save and Quit (unloading the world resets tick control).
* Tick control refuses (`lan_open`) while the world is open to LAN, because it would freeze the other players too.
* The client's tick counter is only overridden while it plays in this game's own integrated world. On the title screen, in loading screens or on a remote server it ticks normally, whatever state the controller is in.

## Background play (remote input; training / practice only)

The agent can keep playing the practice instance while you use the Mac: its keyboard and mouse events go to the mod over the oracle and are applied inside the client, so Minecraft does not need focus. It still sees only the game's rendered pixels (the window's own image, never what covers it). Design: `mods/rsg-practice/DESIGN.md` section 12; wire API: `PROTOCOL.md` section 14.

1. Install a jar built with the remote-input component (2026-10-06 or later) while the game is closed.
2. Add to `config/rsg-practice.json` (read at startup only), then start the game:

   ```json
   "remote_input": {"enabled": true}
   ```

   Optional keys: `heartbeat_timeout_ms` (500), `max_hold_ms` (30000), `suppress_focus_pause` (true), `suspend_on_focus_gain` (true), `suspend_on_physical_input` (true), `allow_chat` / `allow_f3c` / `allow_fullscreen` (false).
3. In the game: vsync off, a fixed max framerate, windowed (never fullscreen or minimized), on the Space you are working in, with a corner of it left visible (a fully covered window can be throttled by App Nap; the agent then stops sending input and says why).
4. Run a live segment with `python -m rsg.live run SEGMENT --background` (the harness never brings the game to the front), or build a PixelBody with `input_path="mod"` and a `rsg.shell.mod_input.ModInputBackend` (TRAINING / VALIDATION processes only: `Channel.INPUT_MOD`).
   Micro-bench batches: `rsg bench run T1 --n 3 --background --mode training` (or `python -m rsg.live.bench run ... --background --mode training` inside Terminal). `--mode training` runs the batch as TRAINING / TRAINER, so the arena's oracle client holds `SYNC_STEPPING`: think pauses then freeze ticks (`tick.freeze`, confirmed by `tick.status`) instead of opening the pause menu, and operator pauses freeze ticks too (one owner-counted freezer, `rsg.live.operator.TickFreezePauser`). Rows and the dashboard record `input_path`, `mode` and `think_pause`.

While it plays: Ctrl+Alt+Shift+P still pauses and resumes the agent and Ctrl+Alt+Shift+K is still the kill switch (in this mode it also releases everything in the mod and ends the engagement; nothing re-engages it in that process); your typing in other applications does NOT pause it (the operator daemon only auto-pauses OS-input sessions). Clicking into the game window or pressing a key in it suspends remote input at once (every key released) and sets the operator pause; Ctrl+Alt+Shift+P resumes. A background attempt does not start while another process's OS-input agent session is live (its session heartbeat is fresh): the two would drive the same game. The F3 tag shows `input=REMOTE`, and the world marker records `remote_input`, so such worlds and attempts are never ruleset evidence (attempt records carry `input_path: "mod"`).

### Frames while the window is covered (frame export)

The window's own image stops updating while the window is fully covered (measured 2026-10-06: identical frames for 10 s at 58 fps), so without frame export the agent is blind whenever your windows cover the game. With it, the mod copies each finished frame inside the client (everything the window shows: world, HUD, F3, chat, screens) and the agent reads that copy over a second localhost socket with the same token. Design: `mods/rsg-practice/DESIGN.md` section 13; wire: `PROTOCOL.md` section 15.

1. Add to `config/rsg-practice.json` (read at startup only), next to `remote_input`:

   ```json
   "frame_export": {"enabled": true}
   ```

   Optional keys: `port` (default `oracle.port + 1` = 47616), `max_hz` (30), `linger_ms` (1500), `max_clients` (4), `pbo_slots` (3), `cpu_buffers` (3), `idle_release_ms` (10000), `allow_sync_readback` (true).
2. Start the game; the log says `frame export listening on 127.0.0.1:47616` and, at the first request, `frame export readback ready: mode=pbo ...`. While an agent reads frames the F3 tag shows `frames=MOD`, and the world marker records `frame_export`.
3. `--background` runs pick it up by themselves (`capture_path: "mod"` in the attempt record; without the key they fall back to the window image and log a warning). Check it once with the game uncovered and paused: `python -m rsg.shell.mod_frames compare --out /tmp/cmp` (same size, offset 0, small difference), `python -m rsg.shell.mod_frames bench --hz 20 --seconds 10` (fps and render-thread cost while full frames are read).

### Scripted restarts

* `"autoload_world": "New World"` (a folder under `saves/`; `dev_mode` only): when the title screen first appears after launch, the client opens that world by itself, so a restart needs only the launcher's Play click. Once per launch; the log says `AUTOLOAD`. It stays on the title screen (and logs why) if the world is missing, open in another game, or from another game version.
* `"allow_client_quit": true` enables the oracle op `client.quit` (saves the world and quits the game like the Quit button).

## Validation experiments to know about

* **V02** shielded samples use an unarmoured husk stand-in, because a real client drops a shield the server raises within a tick. The result also reports the Easy-difficulty player equivalent.
* **V08** kills the player once (instant respawn is turned on for the run) and the daytime bed click moves the spawn point; both are restored afterwards.
* **V15** runs 3 cell layouts for 5 minutes of game time each: about 15 minutes at 20 TPS, about 3 minutes when `tick.enabled` lets it run at 100 TPS.
* **V14** uses the real player as the boat rider; if the game is paused, the drop stalls until the time limit.
* **V05** perch mode needs a live dragon, which may also attack the player.
* Every experiment undoes its changes (blocks, entities, difficulty, game rules, time, weather, tick rate, player state) afterwards, including after an abort. Restoring time of day also resets the day counter.
* Semi-automatic runs use the operator mark keys `done`/`stop`, `cast_start`, `caught`/`not_caught`, `pause_esc`/`pause_f3esc`.

## How the Python side uses it

All clients run in non-ruleset modes and are `PrivilegedAdapter`s, so a ruleset AGENT cannot construct them. Every reading they produce is tagged `Provenance.PRIVILEGED`.

| Python process (mode / role) | Uses | Channels it needs (`rsg.core.ruleset.Channel`) |
|---|---|---|
| validation harness (VALIDATION / VALIDATOR) | `validate.*`, `scenario.*`, `state.*`, events | `COMMANDS`, `MINEFLAYER_STATE_FULL`, then `FACT_WRITE` for the overlay |
| set-piece scoring, B3 (VALIDATION / VALIDATOR) | `scenario.start`, then the PixelBody agent plays, then `scenario_finished` | `COMMANDS`, `MINEFLAYER_STATE_FULL` |
| detector data (TEACHER / TEACHER) | `labels` channel, `clock.sync`, screen capture | `TEACHER_LABELS`, `FRAME` |
| training loop (TRAINING / TRAINER) | `tick.freeze`, then `tick.step_observe` per action | `SYNC_STEPPING` plus the above |
| background input (TRAINING / TRAINER, VALIDATION / VALIDATOR) | `input.*` (`rsg.shell.mod_input`, live `--background`) | `INPUT_MOD`, `MINEFLAYER_STATE_FULL` (the client's base token) |
| background capture (TRAINING / TRAINER, VALIDATION / VALIDATOR) | the frame socket (`rsg.shell.mod_frames.ModFrameGrabber`, live `--background`), `frame.status` | `FRAME_MOD` |
| post-run evaluator (EVAL_POSTRUN) | none at run time; it checks the markers | `WORLD_FILES` |

Validation results land in `<gamedir>/rsg-practice/validation_results/<V-id>/<run_id>.json`, keyed by fact id. The Python validation module applies each fact's pass criterion and writes the `ValidationResult` overlay into `data/validation_results/`. The mod never writes into the Python data tree.

### Python changes requested from the core owner

The mod's own documents are the only files its implementers may edit, so these Python-side changes are proposals:

1. **Ruleset preflight refusal.** Before a `RULESET_*` run, while the runner may still look at the instance configuration (before the filesystem guard is installed), refuse to start if any of these hold:
   * `<gamedir>/rsg-practice.marker.json` exists;
   * a `mods/*.jar` contains a `fabric.mod.json` whose `id` is `rsg-practice`;
   * the game window's title contains `RSG PRACTICE`.
2. **Sentinel.** The runner should create `<gamedir>/rsg-ruleset-run.lock` before launching or attaching to the game and delete it after the run. If the mod is somehow present, the game then refuses to start.
3. **Evaluator.** In `EVAL_POSTRUN`, refuse to certify a world that contains `data/rsg_practice.json`.
4. **Validation module.** Read `measured_values` (keyed by fact id) and the operator marks from each `validation-result@1` file. V09 and V10 carry no verdict: compare their ground truth with what the F3 reader saw.
5. **Import guard.** Put the Python client under a package in `AGENT_FORBIDDEN_MODULES`, for example `rsg.validation.practice` and `rsg.training.practice`. Optionally add a dedicated `Channel.PRACTICE_ORACLE` instead of reusing `MINEFLAYER_STATE_FULL`.

## Why it must never be loaded in a ruleset run

* It exposes the world state that the agent is supposed to infer from pixels: positions, structures, the eye target, the dragon and entity hitboxes.
* It runs commands and changes the world.
* It can freeze or step ticks.

Each of these is banned by the declared ruleset and would invalidate every number we publish. Several layers stop it:

* The mod announces itself (F3 tag and window title).
* It leaves marker files in the game directory and in every world it opens. The world marker's `features_used` records each gameplay-changing feature before it changes anything (so a scenario or kit that fails half-way is still recorded), with at most 64 distinct details per feature; further ones fold into one `"(more)"` entry.
* It refuses to start the game while the ruleset sentinel exists.
* Every feature is off unless `dev_mode` is set and the world allows cheats, which a ruleset world does not.

To return an instance to ruleset use:

1. Remove the jar from `mods/`.
2. Delete `rsg-practice.marker.json`.
3. Use a freshly created world. Worlds opened with the mod carry `data/rsg_practice.json` and cannot be certified.
