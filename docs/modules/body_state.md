# M08 body_state: implementation notes

The line-of-sight Mineflayer StateBody, the teacher variant and recorder, and the HybridBody for the stage-two perception ladder. Everything here is privileged: it needs capability tokens that `Ruleset.require` refuses in ruleset runs, and the import guard refuses `rsg.bodies.state|hybrid` in a ruleset AGENT process.

## What is built

| Path | Contents |
|---|---|
| `bridge/mineflayer/package.json`, `package-lock.json` | mineflayer 4.39.0 (pinned), ws 8.22.0, vec3 0.1.10. **Node 22+** (mineflayer 4.39's engines field). `npm install` creates `node_modules/` (gitignored). |
| `bridge/mineflayer/bridge.mjs` | WebSocket JSON-RPC 2.0 server, one session at a time. stdout carries exactly one line, the readiness handshake (`{"event":"listening","port":...}`); `console.log` from dependencies is redirected to stderr. Flags: `--host --port --server-host --server-port --username --render-distance --registries --allow-full --allow-freeze --allow-commands --rcon-host --rcon-port --rcon-password-env --world mineflayer|fake`. On socket close it releases every input and lifts a freeze the session left behind. |
| `bridge/mineflayer/lib/los.mjs` | Line-of-sight geometry: voxel DDA raycast, frustum tests, entity visibility (9 sample points), the visible-surface ray grid. Pure. |
| `bridge/mineflayer/lib/f3.mjs` | `E: a/b`, client light, day (with the day length from the session config), targeted block and fluid. |
| `bridge/mineflayer/lib/camera.mjs` | Per-tick camera slew with velocity and acceleration caps, settling within half a sensitivity step of a quantised camera. |
| `bridge/mineflayer/lib/snapshot.mjs` | Protocol-v1 snapshots, the profiler pie tree, ticking block-entity naming. |
| `bridge/mineflayer/lib/core.mjs` | `BridgeCore`: every RPC handler, held buttons, hold continuation, cursor-path pacing, verified freeze with a watchdog and player-hazard refusal, session end, streaming, the denylists, `useDecision` / `itemUsesOnBlock` / `playerTickHazard` (pure). |
| `bridge/mineflayer/lib/rcon.mjs`, `infra.mjs` | Minimal Source-RCON client; Carpet freeze / mob-cap / spectate commands and their feedback parsers. |
| `bridge/mineflayer/lib/adapter.mjs`, `metadata.mjs` | `MineflayerAdapter` over a real bot (untested live), plus the 1.16.1 entity-metadata indices. |
| `bridge/mineflayer/lib/fakeworld.mjs` | `FakeWorld` test double (`--world fake`), with freeze fault hooks and a quantised camera like `bot.look`. |
| `bridge/mineflayer/test/*.test.mjs` | 90 `node --test` tests: LOS fixture cases, core RPCs over FakeWorld, the adapter over a stub bot and stub RCON, the RCON client against an in-process TCP server, rpc/camera/f3 helpers. |
| `bridge/mineflayer/test/fixtures/los_cases.json` | Shared LOS fixture used by both the JS and Python tests. `test/dump_los.mjs` prints random cases for the cross-language check. |
| `rsg/bodies/state/` | `protocol.py`, `transport.py`, `client.py`, `convert.py`, `projection.py`, `los.py` (Python mirror), `sources.py`, `actuator.py`, `ticks.py`, `cursor.py`, `subtitles.py`, `parity.py`, `recorder.py`, `process.py`, `constants.py`, `fake_bridge.py` (in-process test double), `testing.py`, `__init__.py` (`build_state_body`). |
| `rsg/bodies/hybrid/` | `build_hybrid_body` (mirror kinds), lazy pixel-source families, `ladder.py` (statistical ladder). |
| `tests/body_state/` | 194 tests: 193 pass, 1 is skipped (`untested_integration`, live server). They include the Node suite, the Python client and a full StateBody against the real `bridge.mjs --world fake` over a WebSocket, an M21 `EpisodeReader` round trip of a recorded episode, and an M03 F3-parser round trip of state F3 payloads. |

## Public API (for dependents)

* `rsg.bodies.state.build_state_body(settings, ruleset, clock, bus, *tokens, transport=None, teacher=False, facts=None, tuning=None, tick_source=None, freeze=False, subtitles=None) -> ComposedBody` (unchanged signature).
  * Tokens: `MINEFLAYER_STATE_LOS` and `INPUT_PROTOCOL`. Teacher mode also needs `MINEFLAYER_STATE_FULL`.
  * `await body.start()` connects and **returns only once the bridge has reported a world tick** (`Unavailable` after `StateBodyTuning.spawn_timeout_s`, and the session is released), then runs post-connect hooks (mirror attach).
* `rsg.bodies.hybrid.build_hybrid_body(settings, ruleset, clock, bus, pixel_channels, *tokens, transport=None, pixel_sources=None, frame_source=None, facts=None, tuning=None, tick_source=None, freeze=False, subtitles=None, mirror_player=None, mirror="spectate") -> ComposedBody`. **New keyword `mirror`** (see Hybrid body).
* `rsg.bodies.state.parts_of(body) -> StateParts` (`client`, `actuator`, `hub`, `sources`, `geometry`, `facts`, `tuning`, `freeze`).
* `BridgeTickSource`: `current_tick()` is `WireSnapshot.server_tick`, the world age of the last server time packet (exact samples, never interpolated; see Clock).
* `StateBridgeClient` / `TeacherBridgeClient` (`PrivilegedAdapter`): `connect()` (cleans up fully on any failure), `call`, `latest`, `wait_snapshot`, `pull_snapshot`, `add_listener`, `availability`, `privileged_labels`.
* `BridgeProcess(*tokens, settings, world="mineflayer"|"fake", allow_full=False, allow_freeze=False, allow_commands=False, port=None)`. **New keyword `allow_freeze`**; `allow_commands` no longer covers the freeze and always needs a COMMANDS token. `bridge_doctor(settings)` serves `rsg doctor`.
* `TeacherRecorder(teacher_labels_token, root=..., episode_id=None, geometry=None, label_every=1, frame_every=1, mirror="spectate", body_kind="state", scenario_id=None, notes="")` with `attach(client, actuator)`, `record_frame(frame) -> bool`, `pump_frames(source, stop)`, `begin_segment(tag)` / `end_segment(tag)`, `close(complete=True, **summary)`. **The on-disk format is now M21's `rsg-training/episode@1`** (was `rsg.teacher_episode` v1). `read_teacher_episode(path) -> TeacherEpisode(manifest, steps, teacher, labels, actions, recording)`; `teacher_state(snapshot)` gives the M21 `TeacherState` JSON. `EPISODE_FORMAT` is kept as an alias of `EPISODE_SCHEMA`.
* `rsg.bodies.state.parity`: `PIXEL_UNOBSERVABLE`, `SERVER_ONLY`, `HUD_INVENTORY_ONLY`, `STATE_CANNOT_PRODUCE`, `must_be_none`, `parity_violations`, `none_fields`, `significant_none_fields`, `payload_type_ok`.
* `rsg.bodies.hybrid`: `ladder_plan`, `RungResult`, `rung_holds(baseline, rung, tolerance_points=3.0, *, min_attempts=30, confidence=0.95)`, `evaluate_ladder(..., min_attempts=, confidence=)`, `drop_interval`, `wilson_interval`, `LADDER_ORDER`, `SPECTATE_LADDER_ORDER`, `MIRROR_GUI_CHANNELS`, `SPECTATOR_VISIBLE`, `PIXEL_SWAPPABLE`.
* Reason codes (namespace `state`): `state.action_failed`, `state.look_unsettled`, `state.no_view`.

## Protocol v1 (Python `protocol.py` <-> JS `snapshot.mjs` / `core.mjs`)

Requests: `hello`, `status`, `subscribe`, `unsubscribe`, `snapshot`, `look`, `set_controls`, `move`, `attack`, `use`, `select_slot`, `drop`, `swap_offhand`, `open_inventory`, `close_screen`, `window_click`, `click_widget`, `craft`, `chord`, `release_all`, `wait_ticks`, `freeze`, `mirror_attach`. After `subscribe`, the bridge streams `snapshot` notifications **from the next tick** (the reply pushes none; the Python FakeBridge behaves the same).

* `hello` carries `protocol`, `mode` (`los`/`full`) and the session config: camera intrinsics, LOS budget, render constants, F3 targeted range and day length, camera slew limits and the camera quantum, display windows, player geometry, reach, item-use cooldown and block-break cooldown, world y range, render-distance bounds and the time-packet interval, the freeze watchdog and the pie refresh period. Every game number comes from the FactBase (`fact_num`, `PROPOSED_FACTS`) or a core constant (`DAY_LENGTH_TICKS`); the bridge holds no game literals of its own. The reply adds `frozen` (server state at connect).
* Snapshots add `server_tick` (exact world age of the last time packet) beside `tick` (interpolated, orders snapshots).
* Units on the wire are Mineflayer's (radians, yaw 0 = north counter-clockwise, pitch up-positive); conversion happens only in `convert.py` and `actuator.py`.
* `WireSnapshot` / `HelloResult` use `extra=forbid`; the end-to-end tests validate real Node output.
* `full` snapshots add a separate `privileged` object; a `los` client refuses them (`RulesetViolationAttempt`, `privileged_leaks`). `--allow-full` only for a FULL-token holder.
* Error mapping: -32000 not ready -> `Unavailable`; -32001 -> `NotConfigured`; -32002 -> `PrivilegedChannelForbidden` (hello) / `InputDenied`; -32003 / -32004 -> `BridgeActionFailed`; invalid params / request / method -> `ContractViolation`; anything else (handler errors, -32603) -> `BridgeError`. **At the actuator every `BridgeError` becomes `PrimitiveResult.failure("state.action_failed", detail={code, message, unexpected})`**; only `NotConfigured`, `InputDenied` and `ContractViolation` propagate.

## The line-of-sight filter and F3 equivalence

* **Entities**: frustum (vertical FOV = options FOV) AND `Entity.shouldRender` distance AND one of 9 sample points with a clear voxel ray. Opaque blocks and lava stop rays; glass, leaves, plants, torches and the spawner cage pass; water and fire pass but are recorded. Unloaded voxels fail closed.
* **Blocks** come only from a `grid_w x grid_h` ray grid inside the FOV, nearest-hit deduplicated, budgeted; rays below the world bottom (`world.min_y`) are void rays.
* **F3 `E: a/b`**: `a` is frustum- and distance-culled with no LOS test (a test pins the hidden zombie being counted); `b` is every client entity.
* **F3 precision**: XYZ `%.3f / %.5f / %.3f`, facing `%.1f`, half-up like Java; Block = floor(XYZ); the 1.16.1 Chunk line; client light `max(sky, block)`; targeted block / fluid with `f3.targeted_block_range`.
* **One overlay line, both fields or none**: `Local Difficulty: a // b (Day d)` is one line, so `day` is reported only together with `local_difficulty` (bridge and converter). A protocol client cannot compute single-player local difficulty (it needs the chunk's server-side inhabited time), so both are None on the state body (`STATE_CANNOT_PRODUCE`).
* **Spawn counts (`SC:` line, `bastion_signal()`)**: integrated-server only (`SERVER_ONLY`). With `--allow-commands` and RCON the bridge emulates it (`adapter.serverF3`, @untested): Carpet `spawn mobcaps <dim>` once a second, parsed to M03's keys (`monster`, `creature`, `ambient`, `water_creature`, `water_ambient`, `misc`, `water`), dropped when stale (3 s) or from another dimension. `spawn_chunks` is filled only when the feedback states a chunk count, never derived from a cap. Without the provider both are None and `bastion_signal()` is None. With it, check parity with `single_player=True`.
* **Pie chart**: Shift+F3, then `pie+N`, walks the **core profiler path** `root > tick > level > entities > {regular, blockEntities}` (the same tree as `rsg.core.observation.PieChart` and the sim body: `root: tick, gameRenderer, sound`; `tick: level, connection`; `level: entities, chunkSource, tickPending`). `blockEntities` lists the types of **ticking block entities in every loaded chunk**, whatever the camera faces (spawner cages tick client-side), refreshed every `pie_refresh_ticks`; non-ticking block entities (signs, beds, banners, barrels, end portals) never appear. A spawner is `mob_spawner` (M03's `spawner_signal`). Entry order is fixed (no timings); percentages and colours are None.
* **HUD**: hearts rounded up, air as bubbles, saturation never, effect timers only on the inventory screen, the main inventory only while the inventory screen is open.
* **Subtitles**: synthesised from heard sounds with the jar's `sounds.json` / `en_us.json` (never vendored); SubtitlesHud arrow rules; numeric sound ids need the server's `registries.json`.
* **Eye tracking**: `thrown_from` and `aligned_facing` are at F3 precision (XYZ 3/5/3 decimals, facing 0.1 degree half-up), what a pixel reader triangulates from. EyeTracker thresholds live in `StateBodyTuning` (`eye_trend_samples`, `eye_vanish_ticks`, `eye_near_blocks`).
* **Hazards**: the DROP threshold is the conservative reading of `fall.damage_formula`: the larger of the cited `floor(d - 3)` and the fact note's planning reading `ceil(d - 3)`, so drops of 3.5 blocks are reported.
* **Parity tests**: every payload has its `CHANNEL_PAYLOAD` type; the None set of a rich scenario equals pixel-unobservable + server-only + state-cannot-produce + situational; `parity_violations` is empty; and the state F3 payload, rendered to the lines a vanilla client prints and parsed by M03's own `parse_f3`, has the same significant None set (three provider cases).

## Actions (keyboard and mouse semantics)

* `look`: slewed (12 deg/tick, 2.4 deg/tick^2 by default). The camera goes through `bot.look`, which, like a mouse at 100% sensitivity, moves only in whole 0.15 degree steps and ignores a sub-step change; the slew therefore settles within half a step (`look_quantum_deg`), instead of chasing a residual until `max_ticks`. FakeWorld quantises the same way. The look result reports the camera's actual angles.
* `aim_at_screen`: inverts the pinhole model.
* `attack(hold_ticks)` / held via `set_keys`: hits a targeted entity once; while held it keeps breaking the block under the crosshair, with `player.block_break_cooldown_ticks` between blocks.
* `use(hold_ticks)` / held via `set_keys`: the vanilla right-click precedence (`useDecision`, shared by the adapter and FakeWorld):
  1. entity under the crosshair: interact (vehicles mount: boat, minecart, strider, horses, pig; villagers, traders, frames and stands take the click); for other entities the click also falls through to the held item (approximation: the server's answer is not visible first);
  2. block: an interactive block unless sneaking with an item; else place a held block; else the item's use-on-block (`itemUsesOnBlock`: flint and steel / fire charge, ender eye into an **empty** end portal frame, bone meal on fertilisable blocks, hoe / shovel / axe conversions, minecarts on rails, leads on fences, spawn eggs, end crystals), sent as `block_place` with the face (`activateBlock`);
  3. otherwise use the item (`use_item`): so an ender eye aimed at the ground or a filled frame is thrown, as in vanilla.

  While held, use repeats every `player.item_use_cooldown_ticks` unless an item is in use (eating, drinking, bow).
* `set_keys(keys)`: holds exactly `keys` until the next call, **including `attack` and `use`** (`set_controls {controls, buttons}`), as on the pixel body. `release_all` lets everything go.
* `drop`, `swap_offhand`: vanilla `block_dig` status 4/3/6 packets.
* `gui_click`, `click_widget`: planned cursor path (vanilla layouts, Fitts' law, minimum jerk); the bridge clicks when the path ends; observers receive the path.
* `recipe_book_craft(item, count)`: `count` single `craft_recipe_request`s (`makeAll=false`), waiting for the window update between them; craft-all only with the protocol's `all` flag. The crafted amount is read from the next screen, never assumed.
* Denied chords and widgets are refused in every mode (a test checks the JS lists equal core's).

## Pause-tier rehearsal: the freeze

`pause` / `resume` freeze the server through **Carpet `tick freeze on|off` over RCON** (@untested live). The body declares `can_pause` only with `freeze=True`.

* **Verified, idempotent, never fabricated.** Each change is read back with `tick freeze status`; the bridge reports frozen only after the server confirmed it, otherwise ACTION_FAILED (the actuator returns `state.action_failed`, `query_paused` stays False, `PauseController.pause` raises `Unavailable`). A resume on a running world sends no command. `freeze_supported` is true only after a successful startup probe of `tick freeze status` with `--allow-freeze`; a server found frozen at startup is reported (`hello.frozen`, `status.frozen`).
* **Watchdog.** While frozen, the world age from the server's time packets must not advance by more than `freeze_watchdog_ticks` (40, one packet interval of slack for RCON / game-connection reordering); otherwise the bridge drops the pause (`status.frozen=false`, `freeze_lost=true`) and `confirm_paused` fails.
* **Carpet's freeze is NOT the single-player Esc pause.** It stops world and entity ticking, but the server keeps running the player's own tick and network checks: fire, drowning, effect timers (poison, wither), starvation, natural regeneration and the floating / flight check. Therefore:
  * the bridge disables the bot's physics before freezing (no movement packets, so no falls are simulated) and keeps ticking itself from a 50 ms timer;
  * `BridgeCore.freeze` **refuses to report a pause** while the player is burning, in lava, underwater, airborne, starving, poisoned or withered (`playerTickHazard`), before sending any command; the agent's safety layer has to resolve that state first;
  * M20 should validate: health and air stay constant while frozen with the player on fire or in water (expected to fail, which is why the refusal exists), and age stops.
  A whole-server freeze (the rsg-practice mod's `tick.freeze` skips the whole server tick) would remove these caveats; it is gated to TRAINING in that mod, so it is not used for rehearsal.
* **Session end.** When the controlling socket closes (client crash included), the bridge releases inputs and lifts a freeze it applied.
* **Prerequisites.** Server: Carpet (for `/tick` and `/spawn mobcaps`), `enable-rcon=true`, `rcon.password`, RCON port reachable. The password is read by the bridge from the environment variable named by `bridge.rcon_password_env` (`RSG_RCON_PASSWORD`), inherited from the launching process; Python never reads it. Commands run with RCON (operator) permission; **the bot account needs no op** and nothing goes through its chat.
* **Flags and tokens.** `--allow-freeze` enables only the freeze (`BridgeProcess(allow_freeze=True)`: a COMMANDS or RCON token, or a pause-tier REHEARSAL whose pause actuator it is). `--allow-commands` enables the mob-cap query and the mirror's spectate and needs a COMMANDS token in every mode.

## Clock

`BridgeTickSource.current_tick()` is the world age of the last server time packet. With the Mineflayer world the server sends one every `server.time_packet_interval_ticks` (20), so IGT is made of exact samples that lag by up to one second (precision about +-1 s, never ahead of the server). The fake worlds carry the exact age every tick. `body.start()` returns only once such a sample exists, so `clock.start()` right after it anchors exactly (a test checks `clock._start_tick` against the real Node bridge).

## Fail-closed perception

* Never connected: `NotConfigured` -> UNAVAILABLE readings.
* Connection lost: **UNAVAILABLE**, although the last snapshot is still held; a stale `pause_menu` can never confirm a pause, nor a stale `in_game` a resume.
* Snapshot older than `snapshot_stale_s` (1 s): STALE with lowered confidence; older than `snapshot_max_age_s` (5 s): UNAVAILABLE.

## Teacher episodes (M21 `rsg-training/episode@1`)

Written as plain JSON in M21's layout (no import of `rsg.training`); a test loads a recorded FakeBridge episode with `rsg.training.episodes.EpisodeReader`, validates it and reads student samples and frames.

* `manifest.json` (written last, `complete`): `source="teacher_los"` (the teacher acts on line-of-sight state), `teacher={name: "rsg.bodies.state", los_restricted: true}`, run mode and ruleset hash (from the active ruleset or the TEACHER_LABELS token), `body_kind`, camera intrinsics (`vfov_deg` = options FOV, GUI scale), segments from `begin_segment` / `end_segment`, notes (mirror kind, extension files).
* `steps.jsonl`: one EpisodeStep per snapshot; step 0 is the state at attach. `executed == target` (by `teacher`): held keys (set_keys keys, a running move's keys, and `attack` / `use` for the whole duration of a timed hold), the camera delta to the next step (F3 degrees, clockwise / down positive), `hotbar`, `drop`, `swap_offhand`, `inventory` (open / close) presses, the GUI cursor in frame pixels while a screen is open, and the in-step cursor-path samples.
* `teacher.jsonl`: `{"index", "state": TeacherState}` every `label_every` steps: PRIVILEGED (full session; every entity, with `extras["rsg.state.los_entity_ids"]`, saturation, inventory, effects, world age) or STATE_LOS (LOS session, `los_filtered=true`).
* `labels.jsonl`: empty; detector labels are projected later from `teacher.jsonl` by M21's label projection and never mixed with state.
* `frames/`: mirror-client frames offered with `record_frame` / `pump_frames` (every `frame_every`-th kept) are attached to the next step; frames whose size differs from the camera are skipped and counted (`frames_wrong_size`). Frames from a `/spectate` mirror lack the bot's HUD, GUI and cursor; the manifest notes say so.
* Extensions M21 ignores: `actions.jsonl` (every actuator call, result, cursor path) and `recording.json` (bridge hello, GUI geometry, mirror kind, counts, outcome).

Recording needs a `TEACHER_LABELS` token (TEACHER and TRAINING only) and is refused for ruleset-mode tokens.

## Hybrid body

Pixel channels are loaded lazily by family: `rsg.perception.overlay:overlay_sources_from_settings` (M03: F3, pie, subtitles, chat, boss bar, death), `rsg.perception.detector:build_detector_sources` (M05: detections, hazards, eye track), `rsg.perception.hud:hud_gui_sources_from_settings` (M04, requested name: HUD, screen), `rsg.shell.audio:audio_source_from_settings` (M07). Mirror frames come from `rsg.shell.capture:frame_source_from_settings` (M07) or `frame_source=`. Each missing piece raises `NotConfigured`; pixel sources must carry PIXEL_* provenance.

**Mirror kinds.** A `/spectate` mirror (`mirror="spectate"`, default; `mirror_player=` attaches it after the first tick: `gamemode spectator <mirror>` then `spectate <bot> <mirror>` over RCON, needs `--allow-commands`) renders the bot's view, F3, pie chart, sounds, chat and boss bars, but a spectating 1.16.1 client draws the spectator HUD (no hearts, hunger or hotbar), never the bot's inventory, containers or cursor, and not its death screen. So HUD, SCREEN and DEATH raise `NotConfigured("hybrid.mirror_protocol")` for it, and its ladder is `SPECTATE_LADDER_ORDER`. Chat seen by a spectator lacks bot-only action-bar messages (a known gap of that rung). The research's read-only **protocol mirror** (an offline client fed the bot's own packets, showing its HUD, screens and cursor) is `mirror="protocol"`; it is not built, so it needs an injected `frame_source=`, otherwise `NotConfigured("hybrid.mirror_protocol")`.

**Ladder statistics.** `rung_holds` compares the completion drop `baseline - rung` with a Newcombe hybrid-score interval (from Wilson intervals) at `confidence` (0.95): it holds when the whole interval is within `tolerance_points` (3), fails when the whole interval is beyond, and is inconclusive (None) otherwise or below `min_attempts` (30) per arm; `evaluate_ladder` then asks for more runs at that rung. At these defaults a 100-run rung is inconclusive unless the difference is large; campaign size, tolerance and confidence are the ladder runner's choice (M19 / M22).

## Untested (needs things this repo does not have)

* A live offline-mode 1.16.1 server: `MineflayerAdapter` (stub bot only; mineflayer 4.39's matrix lists 1.16.5, minecraft-data has 1.16.1 protocol 736), `BridgeProcess(world="mineflayer")` (@untested), `test_live_server_smoke` (`untested_integration`, `RSG_TEST_LIVE_SERVER=host:port`).
* Carpet 1.16 command feedback wording (`tick freeze status`, `spawn mobcaps`): the parsers are conservative (unknown wording -> unsupported / no counts), but the exact strings are unpinned. The freeze's effect on the player tick (see above) needs M20 validation.
* RCON against a real server (the client is tested only against an in-process fake RCON server).
* Entity-metadata indices (`metadata.mjs`), hint tags only.
* Recipe-book `craft_recipe_request`, the window-update wait between requests.
* Right-click entity interaction (`mount` / `activateEntity`) and the use-on-block item list against the server's answers.
* Vanilla GUI layouts (`cursor.py`) against real frames.
* Hybrid HUD/GUI, audio and mirror-capture loaders (@untested, entry points not built), and the spectate mirror itself.

## Deviations and open questions

* **Fewer fields than pixels**: no pie percentages, no fps / `raw_lines`, no local difficulty or day, no `spawn_chunks` from Carpet mob caps, no dragon-head hitbox (Mineflayer does not model the dragon's parts).
* **Entity right-click fall-through** is approximated by a list of entities that consume the click.
* **Attack cooldown** reads 1.0 until the first swing the bridge sees.
* **Chunk width 16** stays a literal in the bridge's render-distance-to-blocks conversion (as in core's `>> 4` chunk maths).

## Core change requests

1. **Facts** (`rsg/core/data/facts_core.yaml`): add the numbers `rsg/bodies/state/constants.py` declares as `PROPOSED_FACTS` (`fact_num()` already prefers the FactBase), each `status: cited`, `version: "1.16.1"`:

   | Fact id | Value | Unit | Source |
   |---|---|---|---|
   | `f3.targeted_block_range` | 20 | blocks | https://minecraft.wiki/w/Debug_screen |
   | `render.entity_base_distance` | 64 | blocks | https://minecraft.wiki/w/Options#Video_settings |
   | `render.block_entity_distance` | 64 | blocks | https://minecraft.wiki/w/Block_entity |
   | `hud.subtitle_display_s` | 3 | s | https://minecraft.wiki/w/Subtitles |
   | `hud.chat_display_s` | 10 | s | https://minecraft.wiki/w/Chat |
   | `hud.actionbar_display_s` | 3 | s | https://minecraft.wiki/w/Commands/title |
   | `hud.title_display_s` | 5 | s | https://minecraft.wiki/w/Commands/title |
   | `player.max_air_ticks` | 300 | ticks | https://minecraft.wiki/w/Drowning |
   | `hud.air_bubbles` | 10 | bubbles | https://minecraft.wiki/w/Heads-up_display |
   | `player.eye_height` | 1.62 | blocks | https://minecraft.wiki/w/Player |
   | `player.eye_height_sneaking` | 1.27 | blocks | https://minecraft.wiki/w/Sneaking |
   | `player.block_reach` | 4.5 | blocks | https://minecraft.wiki/w/Player#Reach |
   | `player.entity_reach` | 3.0 | blocks | https://minecraft.wiki/w/Player#Reach |
   | `player.item_use_cooldown_ticks` | 4 | ticks | https://minecraft.wiki/w/Controls#Use_item |
   | `player.block_break_cooldown_ticks` | 5 | ticks | https://minecraft.wiki/w/Breaking#Speed |
   | `world.min_y` | 0 | block y | https://minecraft.wiki/w/Altitude |
   | `world.max_y` | 255 | block y | https://minecraft.wiki/w/Altitude |
   | `options.render_distance_min` | 2 | chunks | https://minecraft.wiki/w/Options#Video_settings |
   | `options.render_distance_max` | 32 | chunks | https://minecraft.wiki/w/Options#Video_settings |
   | `server.time_packet_interval_ticks` | 20 | ticks | https://minecraft.wiki/w/Java_Edition_protocol#Update_Time |
   | `subtitles.front_cone_cos` | 0.5 | cosine | https://minecraft.wiki/w/Subtitles |

   (`daycycle.ticks_per_day` is not requested: the core constant `rsg.core.units.DAY_LENGTH_TICKS` is used.)
2. **Late-bound tick source.** `GameClock.bind_tick_source(tick_source)` (raise `RulesetViolation` once started), so the runner can build the clock before the body:
   ```python
   def bind_tick_source(self, tick_source: TickSource) -> None:
       if self.started:
           raise RulesetViolation("bind the tick source before the clock starts")
       self._tick_source = tick_source
   ```
   Workaround today: build `BridgeTickSource()` first, pass it to `GameClock(tick_source=...)` and `build_state_body(..., tick_source=...)`, start the clock after `body.start()`.
3. **Parity tables to core.** Move `PIXEL_UNOBSERVABLE`, `SERVER_ONLY`, `HUD_INVENTORY_ONLY`, `STATE_CANNOT_PRODUCE`, `must_be_none`, `significant_none_fields` from `rsg/bodies/state/parity.py` into `rsg/core/parity.py` (depends only on `rsg.core.observation` and `rsg.core.stamp`), so M03 / M07 tests assert the same None sets. Until then `tests/body_state/test_parity.py` round-trips state F3 payloads through M03's parser.
4. **`BridgeConfig` keys** (the runner then needs no extra keywords): `mirror_player: str | None = None`; `mirror_kind: Literal["spectate", "protocol"] = "spectate"`; `freeze_for_pause: bool = False` (maps to `build_state_body(freeze=...)` and `BridgeProcess(allow_freeze=...)`); `registries_path: Path | None = None`.
5. **Docs (`docs/ENABLING.md#mineflayer-bridge` and `#local-server`)**: say **Node 22+** (mineflayer 4.39's engines; ENABLING says 18+); list the server prerequisites: Carpet for 1.16.1 (tick freeze for pause-tier rehearsal, mob caps for the F3 spawn line), `enable-rcon=true` and `rcon.password` = `$RSG_RCON_PASSWORD`; say that the bridge issues these commands **over RCON** (never the bot's chat; the bot needs no op), that `--allow-freeze` is the only command flag a pause-tier REHEARSAL gets, and that Carpet's freeze keeps the player ticking (the bridge refuses a pause while burning, drowning, airborne, starving, poisoned or withered).

## Requests to other modules

* **M04 perception_hud_gui**: provide `rsg.perception.hud:hud_gui_sources_from_settings(settings, *, facts=None) -> list[ObservationSource]` (HUD, SCREEN), or tell M08 the entry point. Note that HUD / SCREEN swaps need the protocol mirror.
* **M07 body_pixel / shell**: provide `rsg.shell.capture:frame_source_from_settings(settings) -> FrameSource` and `rsg.shell.audio:audio_source_from_settings(settings) -> ObservationSource`; adopt the parity tables once they move to core.
* **M21 training**: the recorder now writes `rsg-training/episode@1` directly (round-trip tested against `EpisodeReader`). Please keep new manifest / step fields optional, or tell M08. `teacher.jsonl` states carry `extras["rsg.state.*"]` keys.
* **M20 validation**: validate the metadata indices, GUI layouts against frames, `E: a/b` against the overlay, subtitle direction, Carpet `tick freeze status` / `spawn mobcaps` feedback wording, and the freeze's effect on the player tick (health / air while frozen on fire / in water). Use `BridgeProcess(..., allow_freeze=True, allow_commands=True)` with a COMMANDS token.
* **M19 / M22**: choose the ladder's campaign size, tolerance and confidence (`evaluate_ladder(..., min_attempts=, confidence=)`); with 3 points at 95 % and completion near 90 %, a rung with no real drop needs roughly 800 attempts per arm to pass, and one with a half-point drop about 1000.
* **M22 runner**: build `BridgeTickSource` before the clock and pass it to the body; `await body.start()` (returns with a world tick) then `clock.start()`; launch with `BridgeProcess(allow_freeze=freeze_for_pause)`; `teacher=True` plus `TeacherRecorder` in TEACHER mode; `freeze=True` only with Carpet and RCON configured.
