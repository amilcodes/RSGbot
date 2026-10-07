# rsg-practice oracle protocol, version 1

This is the wire contract between the rsg-practice mod (Minecraft 1.16.1, Fabric) and Python clients. Changing anything here bumps `ModInfo.PROTOCOL_VERSION` or adds a backwards-compatible field. Architecture and threading are in [DESIGN.md](DESIGN.md).

## Contents

1. [Transport](#1-transport)
2. [Handshake and authentication](#2-handshake-and-authentication)
3. [Message frames](#3-message-frames)
4. [Errors](#4-errors)
5. [Conventions](#5-conventions)
6. [Ops](#6-ops)
7. [Event stream](#7-event-stream)
8. [Label stream](#8-label-stream)
9. [Scenario API](#9-scenario-api)
10. [Validation API and results](#10-validation-api-and-results)
11. [Tick control API](#11-tick-control-api)
12. [Versioning](#12-versioning)
13. [Python client sketch](#13-python-client-sketch)
14. [Remote input API](#14-remote-input-api)
15. [Frame export (frame socket)](#15-frame-export-frame-socket)
16. [Client control](#16-client-control)

---

## 1. Transport

* TCP on **127.0.0.1** (IPv4) only, whatever `java.net.preferIPv6Addresses` says. The port is `oracle.port` in `config/rsg-practice.json` (default **47615**). The mod binds the loopback address, and a peer whose address is not loopback is closed without a reply.
* The oracle listens only when `dev_mode: true` **and** `oracle.enabled: true` are both set in the config file at game start.
* The stream is **NDJSON**: UTF-8, one JSON object per line, terminated by `\n` (a trailing `\r` is tolerated). No line may exceed `oracle.max_line_bytes` (default 1 MiB). A longer line ends the session with `bad_request`.
* At most `oracle.max_clients` (default 4) concurrent sessions. Extra connections receive one `error` frame with code `busy` and are closed.
* Requests may be pipelined. Responses can arrive out of order, so match them by `id`. Pushes on one channel arrive in order.
* Sessions survive world changes. With no world loaded, ops that need a server answer `no_world`.

## 2. Handshake and authentication

The first line from the client must be `hello` (at most 8 KiB), completed within **5 s** of connecting; the session is closed with `unauthorized` otherwise:

```json
{"id": "1", "op": "hello", "args": {"token": "<64 hex chars>", "protocol": 1, "client": "rsg.validation.practice/0.1", "role": "validator"}}
```

* `token` comes from `oracle.token` in `config/rsg-practice.json`, or from the `RSG_PRACTICE_TOKEN` environment variable of the game process. The mod compares it in constant time and never logs it.
* `role` is informational: one of `validator`, `trainer`, `teacher`, `evaluator` or `reviewer`, mirroring `rsg.core.ruleset.ProcessRole`. It is logged and shown in `status`.

A successful reply looks like this:

```json
{"type": "response", "id": "1", "ok": true, "result": {
  "session": "s3", "protocol": 1, "mod_version": "0.1.0", "minecraft_version": "1.16.1",
  "dev_mode": true, "world_loaded": true,
  "gate": {"read": null, "mutate": null, "tick": "tick_disabled"},
  "channels": ["events", "labels", "tick", "scenario", "validate", "log"],
  "ops": ["ping", "status", "ops.list", "state.player", "..."],
  "server_wall_ms": 1791234567890, "server_mono_ns": 123456789012345
}}
```

Failure cases:

* A wrong or missing token, or any other op sent first, gets `{"type":"error","code":"unauthorized","message":"..."}` and the session is closed.
* If `protocol` has a different major version, the reply is `protocol_mismatch` and the session is closed.

`gate` gives the current refusal code per gate level, where `null` means allowed. It can change while the session is open.

## 3. Message frames

Client to mod, **request**:

```json
{"id": "<string, unique per session>", "op": "<op name>", "args": {...}}
```

Mod to client:

| `type` | Shape | When |
|---|---|---|
| `response` | `{"type":"response","id":ID,"ok":true,"result":<any JSON>}` | success |
| `response` | `{"type":"response","id":ID,"ok":false,"error":{"code":CODE,"message":TEXT,"detail":<any or null>}}` | failure |
| `progress` | `{"type":"progress","id":ID, ...}` | optional interim updates of a long op (e.g. `validate.run` sample counts) |
| `push` | `{"type":"push","ch":CHANNEL,"seq":N,"msg":{...}}` | channel message; `seq` counts per session and channel from 1 |
| `error` | `{"type":"error","code":CODE,"message":TEXT}` | session-level error (bad frame, unauthorized, slow consumer); usually followed by close |

**Session ops** are handled by the transport itself, not by `OpRegistry`. They have no gate beyond authentication:

| Op | Args | Result |
|---|---|---|
| `hello` | see section 2 | see section 2 |
| `subscribe` | `{"channels": ["events", ...], "filter": {"events": ["damage", "death"]}}` (`filter` optional; per channel, a list of `event` names for `events`, of `msg.kind` values for the other channels) | `{"subscribed": [...]}` |
| `unsubscribe` | `{"channels": [...]}` (empty or missing = all) | `{"subscribed": [...]}` |
| `clock.sync` | `{"t0_ns": <client clock>}` | `{"t0_ns": echo, "wall_ms": ..., "mono_ns": ..., "frame": <client frame counter or null>, "server_tick": <or null>}`. The client records `t1` on receipt; offset = mod_mono - (t0 + t1) / 2 |
| `bye` | `{}` | `{"bye": true}`, then close |

**Backpressure.** Each session has a send queue of `oracle.send_queue` messages (default 4096). For `labels`, the oldest label messages are dropped, and the next label message carries `"dropped": <count since last>`. For all other channels the mod sends `{"type":"error","code":"slow_consumer"}` and closes the session, because silent event loss would corrupt scoring.

## 4. Errors

| Code | Meaning |
|---|---|
| `unauthorized` | missing or wrong token, or hello not first |
| `protocol_mismatch` | client protocol major differs |
| `bad_request` | malformed JSON, missing `id`/`op`, bad args (message names the field) |
| `unknown_op` | no such op |
| `dev_mode_off` | `dev_mode` is false (gate) |
| `ruleset_run` | ruleset sentinel `rsg-ruleset-run.lock` present (gate) |
| `no_world` | no server running (gate or SERVER-thread op) |
| `cheats_disabled` | the loaded world does not allow cheats (MUTATE/TICK gate) |
| `tick_disabled` | `tick.enabled` is false (TICK gate) |
| `not_integrated` | tick control on a dedicated server (TICK gate) |
| `lan_open` | tick control or remote input while the integrated world is open to LAN (TICK / REMOTE_INPUT gate) |
| `remote_input_disabled` | `remote_input.enabled` is false (REMOTE_INPUT gate) |
| `frame_export_disabled` | `frame_export.enabled` is false (FRAME_EXPORT gate) |
| `client_quit_disabled` | `client.quit` without `allow_client_quit: true` in the config |
| `not_engaged` | an `input.*` op without the current lease of this session |
| `suspended` | remote input was suspended (operator focus or input, heartbeat lapse, release); call `input.engage` again |
| `denied` | an `input.events` key press the mod refuses (F3+C, chat, command, fullscreen keys) |
| `not_available` | feature absent in this environment (e.g. CLIENT op on a dedicated server, End not loaded) |
| `not_implemented` | op declared but not implemented yet |
| `conflict` | state does not allow it (e.g. `tick.step` while not frozen or while a menu pauses the game; scenario already starting) |
| `busy` | too many sessions, or too many concurrent long ops |
| `timeout` | handler exceeded its timeout (`oracle.request_timeout_ms`, default 5000, unless the op says otherwise) |
| `slow_consumer` | session send queue overflow on a non-label channel |
| `internal` | unexpected exception (message has the exception class and text; the game log has the stack) |

## 5. Conventions

* **Positions** `[x, y, z]` are doubles. A player or entity position is the **feet** position, as on the F3 `XYZ` line. A block position is `[x, y, z]` ints. **Boxes** are `[minX, minY, minZ, maxX, maxY, maxZ]` doubles (blocks: ints, inclusive). **Chunk** is `[cx, cz]`, with chunk-relative offsets `x & 15`.
* **Angles** use the F3 convention, the same as `rsg.core.units`. `yaw` is wrapped to (-180, 180], with 0 = south (+Z), 90 = west (-X), -90 = east (+X) and 180 = north (-Z). `pitch` runs from -90 to 90 and is positive looking down. Both are degrees and doubles.
* **Ids** are namespaced strings (`minecraft:blaze`). Dimensions are `minecraft:overworld`, `minecraft:the_nether` or `minecraft:the_end`.
* **Health and damage** are in HP (half-hearts as 1.0), as floats. Food is 0-20 and saturation is a float.
* **Time** fields:

  | Field | Meaning |
  |---|---|
  | `server_tick` | `MinecraftServer#getTicks()`, counted since server start |
  | `world_time` | overworld `getTime()`, total world ticks, persistent |
  | `day_time` | overworld `getTimeOfDay() % 24000` |
  | `igt_ticks` | the player's `minecraft:play_one_minute` statistic, in ticks (advances only while the world ticks for the player) |
  | `wall_ms` | epoch milliseconds |
  | `mono_ns` | `System.nanoTime()` of the game process |
* **Unknown** values are JSON `null`, never 0, an empty string or `[0,0,0]`. This mirrors the core's "unknown is explicit" rule.
* **Provenance.** Every reading from this protocol is privileged ground truth. Python tags it `Provenance.PRIVILEGED`.

## 6. Ops

The gate column is the `SafetyGate.Level` checked per request:

* **READ** needs `dev_mode`.
* **MUTATE** also needs a cheats-enabled world or a dedicated server.
* **TICK** also needs `tick.enabled` and an integrated server.
* **REMOTE_INPUT** needs MUTATE, `remote_input.enabled`, an integrated server that is not open to LAN, and the physical client (section 14).
* **FRAME_EXPORT** is REMOTE_INPUT with `frame_export.enabled` instead of `remote_input.enabled` (section 15). It gates the frame socket's requests, not an oracle op.

All levels refuse while the ruleset sentinel exists. The thread column is where the handler runs. `ops.list` returns the live table, including which ops are still `[NOT IMPLEMENTED]`.

| Op | Owner | Gate | Thread | Args | Result |
|---|---|---|---|---|---|
| `ping` | oracle | READ | IO | any | `{"pong":true,"echo":args,"wall_ms"}` |
| `status` | oracle | READ | IO | - | mod and config summary, gates, component status |
| `ops.list` | oracle | READ | IO | - | `[{"op","level","thread","owner","async","summary"}]` |
| `state.player` | oracle | READ | SERVER | `{"player": name?, "inventory": true}` | PlayerState |
| `state.world` | oracle | READ | SERVER | - | WorldState |
| `state.blocks` | oracle | READ | SERVER | `{"center"?: [x,y,z], "radius"?: r (<= 48), "min"?: [x,y,z], "max"?: [x,y,z], "ids"?: [...], "categories"?: [...], "limit": 4096, "dimension"?}` | `{"blocks":[{"pos","id","state":{prop:value},"category"}],"truncated":bool,"matched","unloaded_chunks","dimension","min","max"}`; never loads chunks |
| `state.entities` | oracle | READ | SERVER | `{"center"?, "radius": 64, "types"?: [...], "include_items": true, "exclude_self": true, "dimension"?}` | `{"entities":[EntityState]}` |
| `state.structures` | oracle | READ | SERVER | `{"kinds": ["bastion_remnant","fortress","stronghold",...], "bastion_type"?, "radius_chunks": 64, "max": 8, "from"?: [x,y,z], "dimension"?}` | `{"structures":[Structure]}` |
| `state.eye_target` | oracle | READ | SERVER | `{"from"?: [x,y,z]}` (default: player pos) | EyeTarget |
| `state.dragon` | oracle | READ | SERVER | - | DragonState |
| `state.snapshot` | oracle | READ | SERVER | `{"entities_radius": 32, "include": ["player","world","entities","dragon","tick","eye_target","scenario"]}` | `{"player","world","entities","dragon","tick","server_tick"}` read within one server task |
| `world.command` | oracle | MUTATE | SERVER | `{"command": "/summon ...", "as_player"?: name}` | `{"result": int, "feedback": [text...]}` (permission level 2; recorded in the world marker) |
| `scenario.list` | scenario | READ | IO | - | `[{"id","phase","title","procedure","dimension","kit","variants","set_piece","fact_ids","params"}]` |
| `scenario.start` | scenario | MUTATE | async (120 s) | `{"id", "variant": 0, "kit"?, "params"?: {...}, "wait_setup": true}` | ScenarioRecord (setup complete, `outcome: null`) |
| `scenario.status` | scenario | READ | SERVER | - | ScenarioRecord so far, or null |
| `scenario.stop` | scenario | MUTATE | SERVER | `{"reason"?}` | final ScenarioRecord (`outcome: "aborted"`) |
| `scenario.reset` | scenario | MUTATE | async (120 s) | - | new ScenarioRecord with the same id/variant/kit/params |
| `kit.list` | scenario | READ | IO | - | `[KitPreset]` |
| `kit.apply` | scenario | MUTATE | SERVER | `{"kit", "clear": true}` | `{"applied": kit, "inventory": [...]}` |
| `structures.locate` | scenario | READ | async (60 s) | same as `state.structures` | same (may load structure data; `state.structures` never does) |
| `labels.configure` | label | READ | IO | `{"every_n_frames"?, "categories"?, "max_entity_distance"?, "block_radius"?, "merge"?, "max_per_category"?, "occlusion_samples"?, "sink"?, "entity_types"?, "max_rays"?, "min_box_px"?, "include_matrix"?, "reset"?}` (applies globally, not per session; `reset: true` reverts to the config file) | effective settings |
| `labels.snapshot` | label | READ | async (10 s) | `{"categories"?}` | one LabelFrame for the next rendered frame |
| `labels.status` | label | READ | IO | - | `{"frame","fps","enabled","sink","file"}` |
| `tick.status` | tick | READ | IO | - | TickStatus |
| `tick.freeze` | tick | TICK | SERVER | - | TickStatus |
| `tick.unfreeze` | tick | TICK | SERVER | - | TickStatus |
| `tick.rate` | tick | TICK | SERVER | `{"tps": 20.0}` | TickStatus |
| `tick.step` | tick | TICK | async | `{"n": 1, "wait": true, "timeout_ms": 60000, "lockstep": true, "await_frame": false}` | StepResult (or `{"queued", "pending_steps", "server_tick"}` when `wait=false`) |
| `tick.step_observe` | tick | TICK | async | `{"n": 1, "observe": {state.snapshot args}, "timeout_ms": 60000, "lockstep": true, "await_frame": false}` | `{"step": StepResult, "snapshot": {...}}`; on snapshot failure `snapshot: null` plus `snapshot_error` |
| `validate.list` | validate | READ | IO | - | `[ExperimentDefinition + "implemented"]` |
| `validate.run` | validate | MUTATE | async (4 h) | `{"experiment": experiment id \| V-id \| fact id, "params"?: {...}, "operator"?: "agent"\|"human", "player"?: name, "wait": false}` | `{"run_id","result_path"}`; progress frames carry sample counts; the final ValidationResult is pushed on `validate` |
| `validate.status` | validate | READ | SERVER | - | `{"run_id","experiment","samples","state"}` or null |
| `validate.mark` | validate | MUTATE | SERVER | `{"key": "respawn_message_seen", "value": <any>}` | `{"marks": n}` |
| `validate.abort` | validate | MUTATE | SERVER | `{"reason"?}` | final ValidationResult (`verdict: "aborted"`) |
| `validate.results` | validate | READ | IO | `{"since_ms"?}` | `[{"run_id","experiment","validation_id","path","verdict"}]` |
| `input.engage` | input | REMOTE_INPUT | IO | `{"heartbeat_timeout_ms"?: 500, "client"?}` | `{"lease", "session", "window", "fb", "gui_scale", "mouse_sensitivity", "invert_y", "smooth_camera", "deg_per_count", "max_fps", "vsync", "focused", "screen", "fps", "frame", "heartbeat_timeout_ms"}` (section 14) |
| `input.events` | input | REMOTE_INPUT | IO | `{"lease", "seq"?, "events": [...]}` | `{"accepted", "seq", "queued"}` (section 14) |
| `input.heartbeat` | input | READ | IO | `{"lease", "held": [codes], "held_buttons": [0..7]}` | InputStatus; keys not listed are released |
| `input.release_all` | input | READ | IO | `{"reason"?}` (any session) | `{"released": [codes], "phase"}` |
| `input.disengage` | input | READ | IO | `{"lease"}` | `{"disengaged", "phase"}` |
| `input.status` | input | READ | IO | - | InputStatus plus `gate` |
| `frame.status` | frame | READ | IO | - | `{"enabled", "state", "port", "clients", "gate", "installed", "mode", "fps", "render_cost_us", "store", ...}` (section 15) |
| `client.quit` | control | READ | IO | `{"reason"?}` (needs `allow_client_quit`) | `{"quitting": true, "reason"}`; the game saves the world and exits (section 16) |

Session ops not in the table: `hello`, `subscribe`, `unsubscribe`, `clock.sync` (its `frame` is `LabelComponent.currentFrame()`, null before the first rendered frame or on a dedicated server) and `bye`.

### 6.1 State schemas

**PlayerState**

```json
{
  "name": "Dev", "uuid": "...", "dimension": "minecraft:overworld",
  "pos": [12.5, 64.0, -3.2], "eye_pos": [12.5, 65.62, -3.2], "velocity": [0.0, -0.0784, 0.0],
  "yaw": 47.3, "pitch": 12.0, "on_ground": true, "sneaking": false, "sprinting": false, "swimming": false,
  "in_lava": false, "in_water": false, "on_fire": false, "fire_ticks": 0, "fall_distance": 0.0, "air": 300,
  "health": 20.0, "max_health": 20.0, "absorption": 0.0,
  "food": 20, "saturation": 5.0, "exhaustion": 0.0,
  "armor": 2, "armor_toughness": 0.0, "xp_level": 0,
  "effects": [{"id": "minecraft:fire_resistance", "amplifier": 0, "duration_ticks": 3600, "ambient": false}],
  "selected_slot": 0, "gamemode": "survival", "sleeping": false, "blocking": false, "using_item": null,
  "attack_cooldown": 1.0,
  "spawn_point": {"pos": [10, 64, -2], "dimension": "minecraft:overworld", "forced": false} ,
  "screen": {"server_handler": "minecraft:generic_9x3"} ,
  "inventory": [
    {"slot": 0, "item": "minecraft:stone_axe", "count": 1, "damage": 3, "max_damage": 131, "nbt": null}
  ],
  "armor_slots": {"head": null, "chest": null, "legs": null, "feet": {"item": "minecraft:golden_boots", "count": 1, "damage": 0, "max_damage": 91, "nbt": null}},
  "offhand": {"item": "minecraft:shield", "count": 1, "damage": 0, "max_damage": 336, "nbt": null},
  "cursor": null
}
```

The `inventory` slot numbers follow vanilla `PlayerInventory.main`: 0-8 hotbar and 9-35 main, with empty slots omitted. Armor and offhand are reported separately. `spawn_point` is null when no bed or anchor spawn is set. `screen` is null when no container is open server-side.

**WorldState**

```json
{"server_tick": 1234, "world_time": 5678, "day_time": 5678, "igt_ticks": 5600,
 "difficulty": "easy", "difficulty_locked": false, "cheats_allowed": true, "hardcore": false,
 "weather": {"raining": false, "thundering": false},
 "seed": 123456789, "level_name": "practice", "dedicated": false, "paused": false,
 "loaded_dimensions": ["minecraft:overworld", "minecraft:the_nether"],
 "game_rules": {"doDaylightCycle": true, "doMobSpawning": true, "keepInventory": false}}
```

**EntityState**

```json
{"id": 4321, "uuid": "...", "type": "minecraft:piglin", "dimension": "minecraft:the_nether",
 "pos": [..], "velocity": [..], "yaw": 10.0, "pitch": 0.0, "head_yaw": 12.0,
 "aabb": [minX, minY, minZ, maxX, maxY, maxZ], "eye_height": 1.79,
 "health": 16.0, "max_health": 16.0, "alive": true, "on_ground": true, "custom_name": null,
 "attrs": {"baby": false, "admiring": false, "angry_at": null, "target": null, "persistent": true,
           "held": "minecraft:golden_sword", "item": null, "item_count": null}}
```

`attrs` holds type-specific fields when known:

| Entity | Fields |
|---|---|
| piglin | `baby`, `admiring`, `angry_at` |
| enderman | `angry`, `carried_block` |
| blaze | `charged` (on fire / attacking) |
| item entity | `item`, `item_count`, `age_ticks`, `thrower` |
| end crystal | `beam_target`, `shows_bottom` |
| eye of ender | `target`, `life_ticks` |
| projectiles | `owner` |
| mobs | `target` (uuid) |
| persistent mobs | `persistent` |

**Structure**

```json
{"kind": "bastion_remnant", "dimension": "minecraft:the_nether", "chunk": [12, -7],
 "start_pos": [192, 0, -112], "bounds": [176, 30, -130, 240, 90, -60],
 "bastion_type": "bridge", "start_template": "minecraft:bastion/bridge/starting_pieces/entrance_base",
 "starter_staircase_chunk": null, "portal_room": null, "distance": 245.3}
```

`bastion_type` is one of `bridge`, `housing`, `stables`, `treasure` or `unknown`. It is derived from the start piece's template id prefix: `bastion/bridge/`, `bastion/units/`, `bastion/hoglin_stable/` or `bastion/treasure/`. For a stronghold, `starter_staircase_chunk` is `[cx, cz]` and `portal_room` holds the portal room piece's bounds.

**EyeTarget**

```json
{"from": [100.5, 70.0, 20.5], "target": [1416, 0, -840], "target_chunk": [88, -53], "chunk_offset": [8, 8],
 "horizontal_distance": 1536.2, "sinks": false, "stronghold_found": true, "method": "ChunkGenerator#locateStructure(STRONGHOLD, 100, false)"}
```

`target` is exactly what vanilla's eye-of-ender logic receives. `chunk_offset` is reported, not assumed (fact V11). `sinks` is the vanilla comparison of horizontal distance against 12.

**DragonState**

```json
{"end_loaded": true, "dragon_alive": true, "uuid": "...", "phase": "holding_pattern",
 "health": 200.0, "max_health": 200.0, "pos": [..], "head_pos": [..], "head_aabb": [..],
 "crystals_alive": 10, "crystals": [{"pos": [..], "caged": false, "pillar_top_y": 79}],
 "fight": {"dragon_killed": false, "previously_killed": false, "exit_portal": null}, "perch_target": [0, 64, 0]}
```

`phase` is the snake_case name of the 1.16.1 `PhaseType`: `holding_pattern`, `strafe_player`, `landing_approach`, `landing`, `takeoff`, `sitting_flaming`, `sitting_scanning`, `sitting_attacking`, `charging_player`, `dying` or `hover`. Fields that cannot be known are null, for example when the End is not loaded.

**TickStatus**

```json
{"frozen": true, "tps": 20.0, "stepping": false, "pending_steps": 0, "server_tick": 1234, "client_tick": 1230, "gate": null}
```

**StepResult**

```json
{"stepped": 5, "server_tick": 1239, "world_time": 5683, "client_tick": 1235, "wall_ms_elapsed": 7}
```

### 6.2 Schema additions (implementation round 1, protocol stays 1)

* **PlayerState:** `igt_ticks`.
* **WorldState:** `total_day_time`, `player_count`.
* **EntityState attributes:** `caged`, `life_ticks`, `drops_item`, `phase`.
* **DragonState:** `velocity`, `yaw`, `connected_crystal`, `crystals[].id`, `fight.dragon_uuid`, `fight.crystals_alive_vanilla`.
* **EyeTarget:** `bearing_yaw`, `dimension`. The target is whatever vanilla's eye-of-ender lookup returns, with its chunk-relative offset; it is never assumed to be (8, 8).
* **Structure** (from `state.structures` / `structures.locate`): `starter_staircase`, `portal_room_facing`, `spawner_pieces`, `pieces`.
* **`state.blocks` categories:** `lava`, `water`, `fire`, `nether_portal`, `end_portal`, `chest`, `spawner`, `obsidian`, `obsidian_frame`, `end_portal_frame`, `bed`.

## 7. Event stream

Subscribe with `{"op":"subscribe","args":{"channels":["events"],"filter":{"events":["damage","death"]}}}`. Each push has this shape:

```json
{"type": "push", "ch": "events", "seq": 17, "msg": {
  "schema": "rsg-practice/event@1", "seq": 9123, "event": "damage", "side": "server",
  "wall_ms": 1791234567890, "mono_ns": 123456789012345, "server_tick": 1234, "world_time": 5678,
  "data": {...}}}
```

`msg.seq` is the mod-global event sequence number. Gaps mean events filtered out for this session, never lost events. `side` is `server` or `client`. Every `data` object that concerns the player includes `"player": {"name","uuid"}`, and entity references take the form `{"uuid","type","id"}`.

| `event` | `data` |
|---|---|
| `damage` | `target` (ref, plus `is_player`), `source` (vanilla damage-source name: `explosion.player`, `explosion`, `fireball`, `onFire`, `inFire`, `lava`, `fall`, `mob`, `player`, `arrow`, `trident`, `thrown`, `indirectMagic`, `magic`, `dragonBreath`, `drown`, `starve`, `outOfWorld`, `cactus`, `hotFloor`, `wither`, ...), `attacker` (ref or null), `direct` (ref or null; the projectile), `is_projectile`, `is_explosive`, `is_fire`, `bypasses_armor`, `amount_requested`, `health_before`, `health_after`, `absorption_before`, `absorption_after`, `health_lost`, `blocked_by_shield`, `pos`, `dimension`, `difficulty` |
| `death` | `player`, `cause` (source name), `message` (rendered death message, en_us), `attacker`, `pos`, `dimension`, `xp_level`, `items_dropped` (count), `inventory` (items at death) |
| `respawn` | `player`, `pos`, `dimension`, `alive` (true when leaving the End through the exit portal), `spawn_point_used`, `spawn_point` |
| `item_pickup` | `player`, `item`, `count`, `entity` (item entity ref), `thrower` |
| `item_drop` | `player` (or null), `item`, `count`, `pos`, `reason` (`player`, `death`, `container`) |
| `advancement` | `player`, `id`, `criterion` |
| `dimension_change` | `player`, `from`, `to`, `pos_from`, `pos_to`, `via` (`nether_portal`, `end_portal`, `end_gateway`, `command`, `other`) |
| `block_broken` | `player`, `pos`, `block`, `state`, `dimension`, `tool` |
| `block_placed` | `player`, `pos`, `block`, `state`, `dimension`, `item` |
| `screen_open` | `screen` (`inventory`, `crafting`, `furnace`, `generic_9x3`, `generic_9x6`, `game_menu`, `death`, `chat`, `options`, ... or the class simple name), `title`, `handler_type`, `slots` (side `client`) |
| `screen_close` | `screen` (side `client`) |
| `explosion` | `center`, `power`, `dimension`, `source` (`{"kind": "bed" \| "respawn_anchor" \| "end_crystal" \| "creeper" \| "ghast_fireball" \| "tnt" \| "other", "entity": ref or null}`), `creates_fire`, `destruction_type`, `affected_blocks`, `damaged` (`[{"entity": ref, "amount", "health_lost", "blocked_by_shield"}]`, collected from the damage events posted during the explosion) |
| `spawn_point_set` | `player`, `pos`, `dimension`, `forced`, `message` (translation key, e.g. `block.minecraft.set_spawn`) |
| `effect_added` / `effect_removed` | `entity` (ref), `effect`, `amplifier`, `duration_ticks` |
| `entity_killed` | `victim` (ref plus `pos`), `killer` (ref or null), `cause`, `by_player` |
| `barter` | `piglin` (ref plus `baby`), `input` (item), `outputs` (`[{"item","count"}]`) |
| `eye_thrown` | `entity` (ref), `from`, `target`, `sinks`, `outcome` (`shatter` \| `drop` \| `pending`) |
| `dragon_phase` | `from`, `to`, `health`, `crystals_alive`, `head_pos` |
| `crystal_destroyed` | `pos`, `cause`, `crystals_alive` |
| `chat` | `text` (en_us rendering), `key` (translation key or null), `overlay` (action bar) |
| `world_loaded` | `dedicated`, `cheats_allowed`, `world_marker` |
| `world_unloaded` | `{}` |

### 7.1 Payload additions (implementation round 1)

Every event about a player carries `data.player` = `{"name","uuid"}`. Entity references are `{"uuid","type","id"}`.

* **damage:** `target` (entity ref plus `is_player`), `attacker`, `direct`, `source` (the vanilla damage-source name, e.g. `fall`, `lava`, `explosion.player`), `health_lost`, `amount_raw` (before Easy/Normal scaling), `applied`, `scaled_with_difficulty`, `source_pos`, `absorption_lost`, `explosion_seq`. Not-applied attempts are posted only for players hit by an attacker or a shield block.
* **explosion:** `explosion_seq`, `damage_source`, and per damaged entity `distance`, `exposure`, `health_after`, `absorption_lost`.
* **block_broken / block_placed:** `via` (`item`, `player`, `bucket`, `flint_and_steel`, `fire_charge`).
* **respawn:** `from_dimension`, `from_pos`. **spawn_point_set:** `previous`, `cleared`, `day_time`. **chat:** `type`. **death:** `keep_inventory`, `direct`. **screen_open:** `class`, `previous`, `sync_id`.
* **dragon_phase** is produced by polling the fight once per server tick while the End main island is loaded.
* **eye_thrown** and **barter** are posted by the validate mixins (`EyeOfEnderEntityMixin`, `PiglinBrainMixin`), with extra fields; the oracle does not post them.
* Screen events have `side: "client"` and are posted on the render thread; in-process listeners must not touch server state for them.
* The `log` channel is declared but nothing publishes to it yet.

## 8. Label stream

Subscribe with `{"op":"subscribe","args":{"channels":["labels"]}}`. Labels are produced only when `dev_mode` and `labels.enabled` are on. When `labels.sink` is `file` or `both`, the same messages are also appended to `<gamedir>/rsg-practice/labels/<yyyyMMdd-HHmmss>-<pid>.jsonl`. Each push looks like this:

```json
{"type": "push", "ch": "labels", "seq": 3001, "msg": {
  "schema": "rsg-practice/labels@1",
  "frame": 18231, "wall_ms": 1791234567890, "mono_ns": 123456789012345,
  "client_tick": 9001, "tick_delta": 0.37, "server_tick": 9000,
  "fb": [2560, 1440], "window": [1280, 720], "gui_scale": 2,
  "camera": {"pos": [10.3, 65.62, 4.1], "yaw": 47.3, "pitch": 12.0, "fov": 70.0, "third_person": false},
  "screen": null, "hud_hidden": false, "paused": false, "dropped": 0,
  "boxes": [
    {"cls": "entity:minecraft:blaze", "id": 4321, "uuid": "...", "block": null, "pos": [..],
     "bbox": [812.4, 300.2, 901.7, 455.0], "bbox_clipped": [812.4, 300.2, 901.7, 455.0],
     "depth": 11.8, "vis": 0.78, "attrs": {"health": 20.0}},
    {"cls": "lava", "id": null, "uuid": null, "block": "minecraft:lava", "pos": [12, 30, 8],
     "bbox": [..], "bbox_clipped": [..], "depth": 21.0, "vis": 1.0, "attrs": {"source": true}},
    {"cls": "dragon_head", "id": 77, "uuid": "...", "block": null, "pos": [..],
     "bbox": [..], "bbox_clipped": [..], "depth": 30.2, "vis": 1.0, "attrs": {"part": "head"}}
  ]}}
```

| Field | Meaning |
|---|---|
| `frame` | counter of rendered frames since the client started (every `GameRenderer#render`, including menus and pause); not every frame is labelled (`every_n_frames`) |
| `wall_ms`, `mono_ns` | taken at the end of `GameRenderer#render` for that frame, just before the buffer swap; map them onto your capture clock with `clock.sync` |
| `fb` | framebuffer pixel size. Box coordinates are in framebuffer pixels with the origin at the top left. On HiDPI (macOS Retina) `fb` is twice `window`; scale to your capture resolution |
| `bbox` | unclipped projection; may extend past the screen. The near plane is handled by edge clipping, so a box is never mirrored |
| `bbox_clipped` | `bbox` intersected with `[0, 0, fb_w, fb_h]` |
| `depth` | distance in blocks from the camera to the box centre |
| `vis` | fraction of occlusion raycast samples that reach the box (null when `occlusion_samples` is 0). Not a pixel mask: a translucent block counts as occluding only if its raycast shape blocks |
| `cls` | `entity:<type id>`, or one of `lava`, `fire`, `nether_portal`, `end_portal`, `chest`, `spawner`, `obsidian_frame`, `end_portal_frame`, `eye_of_ender`, `end_crystal`, `dragon_head`, `bed` |
| `attrs` | per class: entity `health`, `baby`, `held`; `end_portal_frame.eye`; `lava.source`; `chest.kind` (`chest`, `trapped_chest`, `barrel`, `ender_chest`); `bed.part` (`head` or `foot`); `end_crystal.caged` |

**Frame tag (optional, `labels.frame_tag: true`).** The top-left 32x1 framebuffer pixels encode `frame & 0xFFFFFFFF` MSB-first: white = 1, black = 0, one pixel per bit at framebuffer scale. It is drawn after the HUD, so it is visible in captures, and is off by default because it contaminates frames.

### 8.1 Additions (implementation round 1)

* Box fields: `det_cls` (Python detector class name, from `rsg_practice/label_classes.json`, overridable in `config/rsg-practice/label_classes.json`), `truncated`, `near_clipped`, `depth`; `vis` is null for boxes past the per-frame ray cap (`max_rays`, default 2048, nearest boxes first).
* Message fields: `stats` (timing), `camera.pv` (projection x view, with `include_matrix`), `camera.fov_setting`, `gui_scale_setting`, `world_time`, `dimension`, `debug_hud`. `gui_scale` is the actual scale factor (a double).
* New classes: `magma`, `dragon_breath`, `dragon_part` (on by default). A special entity class (`eye_of_ender`, `end_crystal`, `dragon_breath`, `dragon_head`/`dragon_part`) replaces the generic `entity:` box, so one entity never yields two boxes.
* `dropped` is spliced into each session's copy of a label message (the shared message is never mutated).
* The file sink writes `{"schema":"labels-gap@1","dropped":n}` lines when its bounded queue had to drop messages.

## 9. Scenario API

* `scenario.start` returns after setup, which runs on the server thread and may take seconds for structure searches (timeout 120 s). The scenario channel then carries:
  * `{"kind":"scenario_started","record":{...}}`
  * `{"kind":"scenario_predicate","run_id","predicate":{...},"met":true,"server_tick"}`
  * `{"kind":"scenario_finished","record":{...}}`
* Starting a scenario while another is active aborts the active one first. At most one scenario runs per server.

**ScenarioRecord** (`rsg-practice/scenario-record@1`, also written to `<gamedir>/rsg-practice/scenarios/<run_id>.json`):

```json
{"schema": "rsg-practice/scenario-record@1", "run_id": "sc-20261004-135501-fortress.blaze_bunker-v2",
 "scenario": "fortress.blaze_bunker", "phase": "fortress", "variant": 2, "kit": "fortress",
 "params": {"approach_distance": 24, "prebuilt_bunker": false},
 "world": {"seed": 123, "level_name": "practice", "difficulty": "easy"},
 "started_at": "2026-10-04T17:55:01Z", "start_server_tick": 4000, "start_igt_ticks": 3900,
 "anchors": {"spawner": {"pos": [..], "dimension": "minecraft:the_nether"}, "player_start": {"pos": [..], "yaw": -90.0, "pitch": 0.0, "dimension": "..."}},
 "setup": {"structure": {Structure}, "generated": false, "notes": null},
 "outcome": null, "finished_at": null, "duration_ticks": null, "duration_igt_ticks": null,
 "success": [{"kind": "inventory_count", "item": "minecraft:blaze_rod", "min": 7, "met": false, "met_at_tick": null}],
 "fail": [{"kind": "event", "event": "death", "met": false, "met_at_tick": null}],
 "stats": {"deaths": 0, "damage_taken": 0.0, "events": {"damage": 0}},
 "fact_ids": ["V03", "V04", "V17"]}
```

`outcome` is one of `success`, `failure`, `timeout` or `aborted` (null while running).

### 9.1 Additions (implementation round 1)

* Scoring re-checks every 20 ticks and right after a matching event. The clock (`time_limit_s`) starts only after deferred setup steps (portal transit, dragon spawn, golem check, End terrain) have finished; while tick control has the world frozen they do not advance.
* Event predicates match the scenario player by `data.target.uuid` (damage) or `data.player.uuid` (other events); attacker filters use `data.attacker.type`; damage totals use `health_lost`.
* `scenario.list` entries also report `implemented` and `time_limit_s`.
* Records add `setup.generated` (with the edited boxes). `end.arrival` platform variants: `natural`, `open`, `gap`, `overhang`, `buried_shallow`, `buried_deep`.

## 10. Validation API and results

* `validate.run` starts one experiment. At most one experiment runs at a time, and it may use a scenario for setup.
* Semi-automatic experiments wait for the operator to act and accept `validate.mark` annotations, for example `{"key":"respawn_message_seen","value":"Respawn point set"}`.
* The validate channel carries:
  * `{"kind":"validate_started","run_id","experiment"}`
  * `{"kind":"validate_sample","run_id","sample":{...}}`
  * `{"kind":"validate_finished","run_id","result_path","result":{ValidationResult}}`

**ValidationResult** (`rsg-practice/validation-result@1`) is written to `<gamedir>/rsg-practice/validation_results/<V-id>/<run_id>.json`:

```json
{
  "schema": "rsg-practice/validation-result@1",
  "run_id": "vr-20261004-140212-v14_boat_fall",
  "experiment": "v14_boat_fall",
  "validation_id": "V14",
  "fact_ids": ["boat.fall_immunity_exceptions"],
  "mode": "automatic",
  "operator": null,
  "minecraft_version": "1.16.1",
  "mod_version": "0.1.0",
  "world": {"seed": 123, "difficulty": "easy", "level_name": "validation"},
  "params": {"height_min": 5, "height_max": 60, "step": 1, "repeats": 1, "surface": "minecraft:stone"},
  "started_at": "2026-10-04T18:02:12Z",
  "finished_at": "2026-10-04T18:09:40Z",
  "start_server_tick": 12000,
  "samples": [
    {"i": 0, "server_tick": 12040, "wall_ms": 1791234570000,
     "params": {"height": 5}, "measured": {"damage": 0.0, "boat_survived": true}, "outcome": "ok"}
  ],
  "marks": [],
  "summary": {"unsafe_heights": [12, 13, 49, 51]},
  "measured_values": {"boat.fall_immunity_exceptions": [12, 13, 49, 51]},
  "verdict": "supports",
  "notes": null
}
```

| Field | Values |
|---|---|
| `mode` | `automatic`, `semi_automatic`, `observe_only` or `not_applicable` |
| `operator` | `agent`, `human` or null |
| sample `outcome` | `ok`, `skipped`, `error` or `invalid` |
| `verdict` | `supports` (consistent with the fact's current value), `contradicts`, `inconclusive`, `aborted` or `error`. It is provisional: the Python side applies the pass criterion |
| `measured_values` | keyed by **fact id** from `validation_facts.yaml`, in the units of `facts_core.yaml` |

**Mapping to the Python overlay.** The Python validation module (VALIDATOR role, `Channel.FACT_WRITE`) builds one `rsg.core.knowledge.ValidationResult` per entry of `measured_values`, after applying `test.pass_criterion` from `validation_facts.yaml`:

| `ValidationResult` field | Source |
|---|---|
| `fact_id` | the key of the `measured_values` entry |
| `validation_id` | `validation_id` |
| `status` | `validated` or `conflicting` (the Python decision) |
| `measured_value` | the value |
| `evidence_refs` | `[<result file path>, run_id, ...]` |
| `date` | `finished_at[:10]` |
| `scenario` | `experiment` (equal to the `scenario_ref` suffix in `validation_facts.yaml`) |

Several runs, for example 5 worlds for V08, are aggregated by Python.

### 10.1 Additions (implementation round 1)

* `validate.run` accepts an experiment id, V-id or fact id plus `params`, `operator`, `player` and `wait`.
* The `validate` channel also carries `validate_mark` messages.
* Operator mark keys: `done` / `stop` (finish a semi-automatic run), `cast_start`, `caught` / `not_caught`, `pause_esc` / `pause_f3esc`.
* Each result carries `measured_values` keyed by fact id; the Python validation module reads these and the marks. V09 and V10 give no verdict (Python compares them with the F3 screen). V21 (`loot_tables`) writes Monte Carlo loot histograms with verdict `inconclusive`; Python compares them with its exact odds.

## 11. Tick control API

Tick control is TRAINING only (`Channel.SYNC_STEPPING`). It needs gate level TICK: `dev_mode`, `tick.enabled`, an integrated server, a cheats world and no sentinel. The ops behave as follows:

* `tick.freeze` takes effect at the next tick boundary. No server world tick and no client tick runs until stepped or unfrozen. Ops and commands still run while frozen.
* `tick.step {"n": N, "wait": true}` requires frozen (otherwise `conflict`) and N <= `tick.max_step`.
  * It runs N server ticks and N client ticks in lockstep (client tick k, then server tick k), as fast as possible.
  * With `wait: true`, the response arrives after the N-th server tick ends.
  * Steps from several requests queue FIFO. Each request's response reports its own last tick.
* `tick.step_observe {"n": N, "observe": {...}}` is `tick.step` with wait, followed by a `state.snapshot` taken in the same frozen state. The training loop is:
  1. Inject input (OS level, through PixelBody, or by key state).
  2. Call `tick.step_observe {n: 1}`.
  3. Read the frame and the snapshot.
* `tick.rate {"tps": T}` applies to unfrozen ticking. T must be in [`tick.min_tps`, `tick.max_tps`] (default [0.5, 200]); 20 is vanilla.
* `tick.unfreeze` restores normal ticking at the current rate. World unload, gate loss or `tick.unfreeze` fails pending steps with `{"code":"conflict","message":"aborted: ..."}`.
* While a menu pauses the integrated server (vanilla pause), `tick.step` answers `conflict`.
* Tick channel pushes have the form `{"kind": "frozen"|"unfrozen"|"stepped"|"rate"|"reset", "server_tick", "client_tick", "tps", "pending_steps", "reason"?}`. `stepped` is sent once per step request, not once per tick.

### 11.1 Additions (implementation round 1)

* Step args `lockstep` (default true; false advances the world but not the client player) and `await_frame` (wait for the first frame presented after the client applied every packet from that tick; reported as `frame`).
* StepResult adds `requested`, `lockstep`, `degraded_ticks` (ticks run server-only because the client was absent or had not drawn for over 1 s) and `frame`.
* TickStatus adds `phase`, `effective_tps`, `frame`, `client_available`, `client_paused` and counters.
* `wait=false` returns `{"queued", "pending_steps", "server_tick"}`. The `stepped` push carries the result under `step`.
* Per-request `timeout_ms` is in [100 ms, 600 s]; on timeout the remaining ticks are cancelled and the error code is `timeout`. Queue limit: 64 requests. `n > tick.max_step` answers `bad_request`.
* While frozen, Fabric server tick events do not fire, the server polls every 1 ms, and the server task queue keeps draining.

## 12. Versioning

* `protocol` is 1. Adding ops, fields, events or channels is backwards compatible: clients must ignore unknown fields. Removing or renaming anything, or changing units or conventions, bumps the protocol to 2.
* Document schemas carry their own ids: `rsg-practice/event@1`, `labels@1`, `scenario-record@1`, `validation-result@1`, `marker@1`, `world-marker@1` and `config@1`.

## 13. Python client sketch

This is illustrative only. The real client belongs in a package listed in `AGENT_FORBIDDEN_MODULES` (for example `rsg.validation.practice`) and is a `PrivilegedAdapter`.

```python
import asyncio, itertools, json

class PracticeOracleClient:  # (PrivilegedAdapter) REQUIRED_CHANNELS = (Channel.COMMANDS, Channel.MINEFLAYER_STATE_FULL)
    def __init__(self, port: int, token: str):
        self.port, self.token, self._ids = port, token, itertools.count(1)
        self._pending: dict[str, asyncio.Future] = {}
        self.pushes: asyncio.Queue = asyncio.Queue()

    async def connect(self):
        self.r, self.w = await asyncio.open_connection("127.0.0.1", self.port)
        asyncio.create_task(self._reader())
        hello = await self.call("hello", token=self.token, protocol=1, client="rsg.validation.practice", role="validator")
        assert hello["minecraft_version"] == "1.16.1"
        return hello

    async def call(self, op, **args):
        rid = str(next(self._ids))
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self.w.write((json.dumps({"id": rid, "op": op, "args": args}) + "\n").encode())
        await self.w.drain()
        msg = await fut
        if not msg["ok"]:
            raise RuntimeError(f"{op}: {msg['error']['code']}: {msg['error']['message']}")
        return msg["result"]

    async def _reader(self):
        async for line in self.r:
            msg = json.loads(line)
            if msg["type"] == "response":
                self._pending.pop(msg["id"]).set_result(msg)
            elif msg["type"] == "push":
                await self.pushes.put(msg)
            elif msg["type"] == "error":
                raise ConnectionError(msg)

# await c.call("subscribe", channels=["events", "validate"])
# await c.call("validate.run", experiment="v14_boat_fall")
```

## 14. Remote input API

Remote input is for TRAINING and practice segments only (Python `Channel.INPUT_MOD`, granted to TRAINING / TRAINER and VALIDATION / VALIDATOR; never to a ruleset AGENT). The agent still perceives only rendered pixels. Its keyboard and mouse events arrive over this socket instead of the OS event stream, and the mod applies them inside the client through the vanilla GLFW handlers (`Keyboard#onKey`, `Keyboard#onChar`, `Mouse#onMouseButton`, `Mouse#onCursorPos`, `Mouse#onMouseScroll`) at the head of the next rendered frame. Minecraft therefore does not need window focus. Design and the vanilla analysis: DESIGN.md section 12.

**Gate** `REMOTE_INPUT` (section 6) for `input.engage` and `input.events`. `input.heartbeat`, `input.release_all`, `input.disengage` and `input.status` are READ, so a release is never refused while `dev_mode` is on. The gate is re-checked every 250 ms on the render thread; losing it releases everything and pushes `disengaged` with the refusal code.

**Lease.** `input.engage` returns a 32-hex `lease` bound to the calling session. One session holds it at a time (`conflict` otherwise, while engaged). Every other `input.*` op except `release_all` and `status` must present it (`not_engaged` otherwise; compared in constant time). Engaging again from the owning session releases everything and issues a new lease.

**Phases.** `idle`: vanilla behaviour. `engaged`: events are accepted and the focus overrides are active. `suspended`: events fail with `suspended`; vanilla behaviour; call `input.engage` again.

**Events** (`input.events`, at most 1024 per request, validated as a whole before any is queued; queue limit `remote_input.max_queue`, else `busy`):

| `t` | Fields | Applied as |
|---|---|---|
| `key` | `code` (GLFW key code, 32..348, US layout), `action` `down` / `up` | `Keyboard#onKey(window, code, 0, 1/0, mods)`; the virtual key reads as pressed in `InputUtil.isKeyPressed` (modifiers, F3 combinations, shift-click). A printable key pressed while a screen is open also gets the US-layout character (`Keyboard#onChar`) |
| `button` | `button` 0 left, 1 right, 2 middle (up to 7), `action` | `Mouse#onMouseButton(window, button, 1/0, mods)` (screens, bindings, drags, the macOS Ctrl+click rule) |
| `look` | `dx`, `dy` integer mouse counts | added before vanilla's `Mouse#updateMouse` with its arithmetic: yaw/pitch change = `0.15 * g * counts`, `g = (0.6 * sensitivity + 0.2)^3 * 8`; dropped (counted) with a screen or overlay open; refused (`conflict`) with smooth camera on |
| `cursor` | `x`, `y` window content points (GLFW coordinates, origin top left, inside `[0, window)`, else `bad_request` `out_of_window`) | `Mouse#onCursorPos` (hover, slot highlight, drag) |
| `scroll` | `dy` | `Mouse#onMouseScroll(window, 0, dy)` |
| `char` | `cp` printable code point | `Keyboard#onChar` |

Refused key presses (`denied`, unless the config allows them): F3+C (`remote_input.allow_f3c`), the chat and command keys (`allow_chat`), the fullscreen key (`allow_fullscreen`). Releases are never refused.

**Heartbeat.** The owner sends `input.heartbeat {"lease", "held", "held_buttons"}` well within `heartbeat_timeout_ms` (default 500, range 250-5000; any accepted `input.events` also counts). A key or button the mod holds that `held` does not list is released (a normal key-up, counted as `reconciled`); `remote_input.max_hold_ms` (default 30 s) is the backstop for keys never re-listed. No heartbeat within the timeout: hard release, phase `suspended`, reason `heartbeat_timeout`.

**Hard release** (every virtual key and button up on the next frame, silently: no screen callbacks, no F3 toggles; queue cleared; `KeyBinding.unpressAll()`): session close (`session_closed`), heartbeat lapse, gate loss or the ruleset sentinel, world unload, the game window gaining focus (`operator_focus`) or a real key or click in the focused window (`operator_input`), `input.release_all`, `input.disengage`, re-engage, and an exception in a vanilla input handler while an event is applied (`apply_error`) or in the render-thread hook itself (`controller_error`; the game is never crashed from it). Both errors suspend; the Python backend re-engages after them like after a heartbeat lapse. Every queued event carries the release epoch it was queued in: an event polled by the render thread after a later release is dropped (`stale_dropped`), never applied after that release.

**Focus.** While engaged and unfocused: the pause menu is not opened on lost focus (`remote_input.suppress_focus_pause`; `options.txt` is untouched); `Mouse#isCursorLocked()` reads true in game so holding attack mines; real presses, cursor moves, scrolls and characters reaching the covered window are dropped (`physical_dropped`; releases pass). `isWindowFocused` itself is never faked and the cursor is never grabbed.

**InputStatus** (`input.heartbeat`, `input.status`):

```json
{"enabled": true, "client_installed": true, "phase": "engaged", "engaged": true, "session": "s3", "reason": null,
 "held": [87], "held_buttons": [], "applied_held": [87], "queued": 0, "heartbeat_timeout_ms": 500, "last_beat_age_ms": 12,
 "focused": false, "screen": null, "cursor": [427.0, 240.0], "fps": 59.8, "frame": 18231, "last_frame_age_ms": 9,
 "counters": {"events": 912, "applied": 912, "look_dropped": 0, "physical_dropped": 3, "denied": 0, "releases": 1, "reconciled": 0, "apply_errors": 0, "stale_dropped": 0}}
```

**Channel `input`** (Python: `INPUT_MOD`): `{"kind": "engaged" | "suspended" | "released" | "disengaged" | "refused", "reason", "session", "phase", "seq", "wall_ms", "held"?, "held_buttons"?}`.

**Disclosure.** The F3 tag shows `input=REMOTE` (or `input=SUSPENDED`) while engaged, and the world marker records `features_used.remote_input`, so `EVAL_POSTRUN` refuses to certify that world.

## 15. Frame export (frame socket)

Frame export is for TRAINING and practice segments only (Python `Channel.FRAME_MOD`, granted to TRAINING / TRAINER and VALIDATION / VALIDATOR; never to a ruleset AGENT, and a ruleset PixelBody refuses the `mod` capture path). The client copies its own finished frame inside the game, so a background session (section 14) keeps seeing the game while its window is fully covered: the window server stops refreshing a fully covered window's image (measured 2026-10-06: byte-identical `CGWindowListCreateImage` frames while the client rendered at 58 fps). Design: DESIGN.md section 13. The mod only ever has the game's own pixels.

**What is captured.** `MinecraftClient#render(boolean)` just before its only `Framebuffer#endWrite()`: the main framebuffer then holds exactly what the window shows next (world, hand, HUD, F3, chat, the open screen, the loading overlay, toasts, the profiler pie); vanilla only blits it unchanged and swaps afterwards. Size: the framebuffer, i.e. the window content at backing resolution (Retina: 2 px per point, e.g. 2880x1744 for a 1440x872 pt window), the same size and layout as the window image's content crop.

**Enable.** `"frame_export": {"enabled": true}` in `config/rsg-practice.json` (read at game start, no op changes it), plus `dev_mode` and `oracle.enabled` (same token). Optional keys: `port` (0 = `oracle.port + 1`, default **47616**), `max_hz` (30: highest capture rate), `linger_ms` (1500: capture keeps running after the last `frame.get`), `max_clients` (4), `pbo_slots` (3), `cpu_buffers` (3), `idle_release_ms` (10000: GPU and CPU buffers are freed after this long without demand), `allow_sync_readback` (true: without pixel buffer objects read synchronously).

**Gate** `FRAME_EXPORT` (section 6), checked for every `frame.get` / `frame.subscribe` request, for every stream frame, and every 250 ms on the render thread (refused: nothing is read). `ping`, `frame.status` and `bye` need only authentication.

**Transport.** TCP on `127.0.0.1:<frame_export port>` (loopback bind and peers only, at most `max_clients` sessions, the ruleset sentinel closes everything for good). Client to mod: NDJSON requests exactly like the oracle's (`{"id", "op", "args"}`, at most 64 KiB per line, 64 queued per session else `busy`). The first line must be `hello` with the oracle token and `protocol: 1` within 5 s (section 2 rules: constant-time compare, `unauthorized` / `protocol_mismatch` then close). Mod to client: one JSON line per message; **when a message has a top-level `"bytes": N` (N > 0), exactly N raw payload bytes follow the newline.** Requests on one session are answered in order.

The hello result: `{"session": "f1", "protocol": 1, "frame_protocol": 1, "mod_version", "minecraft_version", "gate": <FRAME_EXPORT refusal or null>, "fb": [w, h] | null, "max_hz", "formats": ["bgr", "rgb", "bgra", "gray"], "ops", "server_wall_ms", "server_mono_ns"}`.

| Op | Args | Answer |
|---|---|---|
| `frame.get` | `region`? `[x, y, w, h]` framebuffer pixels from the top-left (default: the full frame); `scale` 1..16 (integer downscale, default 1); `format` `bgr` (default) / `rgb` / `bgra` (alpha 255) / `gray`; `resample` `box` (block mean, default) / `nearest` (block centre); `max_age_ms` (200; -1 = any age); `min_frame`? (client frame counter, e.g. the `frame` of `tick.step_observe {await_frame}`); `after_seq`? ; `timeout_ms` (2000, at most 10000) | `{"type":"response","id","ok":true,"bytes":N,"result":FrameHeader}` + N bytes. The latest captured frame that covers `region` and satisfies the age / frame / seq conditions; waits for one up to `timeout_ms` (`timeout`, with the capture status as `detail`) |
| `frame.subscribe` | `hz` (0 < hz <= `max_hz`, default 10), `region`?, `scale`?, `format`?, `resample`? | `{"subscribed": true, "ch": "frames", ...}`, then pushes `{"type":"push","ch":"frames","seq":n,"bytes":N,"msg":FrameHeader + {"kind":"frame"}}` + N bytes at most `hz` times per second, only new frames, never queued (a slow reader gets fewer frames, never old ones). Gate loss: one `{"kind":"stopped","reason":code}` push (no payload) and the stream ends |
| `frame.unsubscribe` | - | `{"subscribed": false}` |
| `frame.status` | - | capture status (also oracle op `frame.status`): `installed`, `disabled` / `disabled_reason`, `gl`, `mode` (`pbo` / `sync`), `fences`, `fps` (client frames per second), `captures`, `published`, `dropped`, `busy_skips`, `forced_waits`, `render_cost_us` `{issue_ema, collect_ema, total_ema, total_last, total_max}` (render-thread microseconds per frame while capturing), `last_capture_age_ms`, `store`, `gate`, `port` |
| `ping`, `bye` | - | as on the oracle |

**FrameHeader** (payload: rows top-down, `height x width x channels` uint8, tightly packed):

```json
{"marker": "rsg-practice/frame@1", "capture_path": "mod", "seq": 812, "frame": 18231, "wall_ms": 1791234567890, "mono_ns": 123456789012345,
 "age_ms": 9, "world_time": 120345, "server_tick": 98112, "width": 2880, "height": 1744, "channels": 3, "format": "bgr",
 "layout": "rows top-down, H x W x C uint8", "region": [0, 0, 2880, 1744], "scale": 1, "resample": "box",
 "fb": [2880, 1744], "window": [1440, 872], "content_scale": 2.0, "gui_scale": 2.0, "fov": 70.0, "world_fov": 70.0,
 "paused": false, "focused": false, "screen_open": false, "readback": "pbo", "readback_us": 2100, "encode_ms": 3.4}
```

`frame` is the client rendered-frame counter (`clock.sync`, `tick.step_observe {await_frame}`), `seq` counts captured frames, `wall_ms` / `mono_ns` / `world_time` / `server_tick` are read on the render thread when the frame was captured (`server_tick` is a racy read of the integrated server's counter), `world_fov` is the last world pass's FOV (sprint and effects applied; null before one), `readback_us` is capture-to-publish time. `region` is the source rectangle actually used (`w` and `h` rounded down to whole `scale` blocks).

**Capture.** Only while someone wants frames: each `frame.get` registers its region for `linger_ms + timeout_ms`, each stream for its period; the render thread reads the union rectangle of every live want (full frame if any wants it) and captures at most `max_hz` (streams: their `hz`) times per second. `glReadPixels` (`GL_BGRA`, `GL_UNSIGNED_INT_8_8_8_8_REV`) into the next free pixel-buffer object of a ring of `pbo_slots`, plus a fence when `ARB_sync` exists; a later frame (fence signalled, else 2 frames later, forced after 6) copies the PBO into a CPU buffer and publishes it. Cropping, downscaling, channel order and the row flip happen on the frame session's thread. The first request after an idle period waits 2-3 rendered frames.

**Disclosure.** The F3 tag shows `frames=MOD` while a frame client is connected, and the world marker records `features_used.frame_export` (the first frame each session receives), so `EVAL_POSTRUN` refuses to certify that world.

## 16. Client control

Scripted restarts of the practice client; dev only, never in a ruleset run (the sentinel stops the game from starting).

* **`autoload_world`** (top-level config key, a folder name under `saves/`, e.g. `"New World"`; empty = off; `dev_mode` only). When the title screen first appears after launch and resource loading has finished, the client waits about 1 s, then opens that singleplayer world exactly as the world list's Play button does (the "Reading world data" screen, then `MinecraftClient#startIntegratedServer`). Once per launch: quitting to the title later does not reload it. A missing `saves/<name>/level.dat`, a held `session.lock` (the world is open in another game) or a `DataVersion` other than this game's (where the Play button would ask before converting or downgrading) leaves the title screen up: autoload never creates, converts or upgrades a world. The name must be a plain folder name (no separators, no `..`, no leading dot), else autoload is off. Logged at WARN (`AUTOLOAD`); `status` reports `components.control.autoload_state` (`waiting_for_title_screen`, `loading`, `loaded`, `missing`, `refused` / `refused: <why>`, `skipped`, `failed: ...`).
* **`client.quit {"reason"?}`** (oracle op, READ gate, needs `"allow_client_quit": true`; else `client_quit_disabled`). The Quit button's path on the render thread (`MinecraftClient#scheduleStop`): the loop ends, `MinecraftClient#stop` saves the world and stops the integrated server, the process exits. The response arrives before the game exits; the oracle connection then closes.
