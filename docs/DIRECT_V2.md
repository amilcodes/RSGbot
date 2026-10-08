# Direct v2: one persistent Fable conversation per attempt (`--arbiter direct2`)

Status: **built 2026-10-07 17:40 (section 7), OFF by default; not yet run live.** Designed 17:00. It is a policy mode of the Commander framework. It uses the
shared packet builder, skills, gates, meter and call log, and is adopted only through the live A/B in section 6.
Decision record: docs/DECISIONS.md "[direct2]". Debt: docs/DEBT.md "[direct2]". v1 is docs/DIRECT.md.

## 0. Why: what went wrong in the Direct run the user watched

Attempt `live/attempts/S1_wood_to_stone/20261007-155613-direct` (S1, spawn v1, 595 s of game time, 0 logs) was read
call by call. The model did not fail; it was hardly in the loop:

| Finding | Evidence |
|---|---|
| **Every call was a stranger.** The `claude_code` provider starts a fresh CLI process per call, with no history. Memory was an 800-char note, the last 8 actions, landmarks and an AVOID list | 33 calls, all stateless |
| **The weaker model made the moves.** 28 of 33 decisions came from Sonnet 5.5 at effort low. Fable 5.1 made only the 5 escalations | #30: Sonnet called a dirt wall a "huge tree trunk" and acted on it |
| **The `gather` skill ate the attempt.** 268 s of 595 s of game time went to 9 `gather` calls, which produced 0 logs: 3 hit the 60 s timeout and one was aborted after 20 s of no progress. `walk_bearing` took another 68 s | #27 saw a trunk at cell e1 (frame 027, about 6 blocks away) and handed it to `gather`, which walked elsewhere for 60 s. This is "the tree error" |
| **Camera turns are slow and scans fail.** 21 single `look` / `look_at` calls cost 18.7 s of game time; one 40-degree pitch change took 42 ticks. Both `look_around` calls ran 5 s each and timed out with nothing to show | the "two seconds to look four ways" |
| **Inputs were missing.** Sound never reached the packet, although subtitles were on screen ("< Splashing" in frame 027). Detections always read "seen: nothing detected" (no detector weights). NEXT / TREE progression context was off. The inventory had no hotbar map | packet of call 030 |

So no, this is not what Direct with a frontier model should do. v2 fixes the plumbing:

* the strongest model on every step, with a memory of its own;
* actions that interact with exactly the block the model points at, so it no longer needs a skill that searches on
  its own;
* scans that cost no game time;
* sound, and a clean inventory, as inputs.

## 1. The session: one conversation per attempt

**Mechanism.** This was checked in the installed `claude-agent-sdk` 0.2.163 source and CLI 2.1.291, then measured.

* `ClaudeSDKClient` in streaming-input mode is opened once per attempt (connect takes 0.9 s). Each step is one user
  turn: `client.query(<one stream-json user message>)`, then `receive_response()` up to its `ResultMessage`.
* The options are the same as today's `ClaudeCodeClient.build_options`: `tools=[]`, `setting_sources=[]`,
  `permission_mode="dontAsk"`, `verbatim_prompts=True`, `--no-session-persistence`, `--disable-slash-commands`, an empty
  private cwd, and `cli_env(force_subscription=True)` (the Max login). Model `claude-fable-5-1`, thinking `adaptive`,
  and `output_format` set to the v2 answer schema. `output_format` applies to every turn; each `ResultMessage`
  carries `structured_output`.
* **Images ride in the turn** as base64 `image` content blocks, the same as `_user_message_stream` today. They stay in
  context and can be recalled. In the probe, turn 8 correctly named the centre block of the turn-1 frame ("sand") and
  the decision number from turn 2's packet (#28).
* **Thinking.** It is adaptive and the effort is fixed per session: the SDK has `set_model` but no per-turn effort
  control. The stream returns only `thinking_tokens` estimates, never the thinking text. Reasoning that must survive
  the turn therefore goes in the answer (`reasoning`, `plan`), which stays in the conversation.
* **Context and caching.** `get_context_usage()` reports a 1,000,000-token window for Fable, with autocompact on at
  967,000. Prompt caching is automatic: from turn 2 on, uncached input was 4 tokens per turn, the earlier context was
  a cache read, and only the new turn was a cache write.
* **One asyncio owner.** The SDK client must be used from the async context that connected it, because it holds an
  anyio task group. A `SessionActor` task owns the client. The planner sends `(content, deadline)` over a queue and
  awaits a future inside the existing think pause (`_think`), so the world stays frozen during the call.
* **One model.** Fable decides every step. There is no Sonnet step model and no Opus/Fable escalation role in v2. The
  old escalation triggers become a `REFLECT` flag on the step text, from the same triggers (stuck, loop, damage, new
  dimension). Risky skill actions need no sign-off, because the top model already chose them. The coded safety screen,
  sentinel, gates and reflexes are unchanged.

**Measured per step** (probe on the saved packets and frames of 155613-direct; Max login; no game input; numbers in
`DECISIONS [direct2]`). A step adds about **4.5k tokens** to the context: the packet delta (about 3k), the frame at
1280 px (about 1.3k), a 320 px thumbnail and an answer of about 600 tokens. Latency is **7.2-13.1 s at effort medium** (7 turns)
and **p50 8.0 s, range 6.1-12.8 s at effort low** (33 turns, up to 147k of context; section 4).

**Context budget: chapters.** Old turns cannot be edited inside a CLI session; neither the CLI nor the SDK can shrink
an old image or drop a turn. So the budget is kept by **rotating sessions**:

* A **chapter** is one session of at most `chapter_steps = 30` steps or `chapter_tokens = 150k` of context
  (`get_context_usage().totalTokens`, read after each turn), whichever comes first. Inside a chapter every frame stays
  at full size; cache reads make that cheap.
* **The last turn of a chapter carries a SUMMARY request.** The model fills `summary` (at most 1500 chars) with the
  sub-goal, what it tried and how it went, places with F3 coordinates, what to do next and what to avoid. It is
  measured at 14 s at 147k of context (866 output tokens), and the summary carried the right sub-goal, coordinates
  and failures.
* **Episodic memory is held by code.** It is the "story so far": the model's latest summary, which rewrites the
  previous one, plus the last 3 chapter summaries verbatim. Next to it go the code facts: landmarks, the TREE or NEXT
  block, the inventory, skill reliability, the AVOID list and, when on, MAP.
* **The new session's first turn (SEED)** is the system prompt, then the story so far, then the code facts, then the
  last `K = 6` steps as text (packet delta, answer, EFFECTS), each with its frame as a 320 px thumbnail, then the
  current full packet and the 1280 px frame. That is about 20k tokens.
* The CLI's own autocompact stays on as a last resort. A `compact_boundary` system message is logged and forces a
  rotation at the next step.

**Recovery.** No resume is needed: code keeps every packet, answer and summary (`commander.jsonl`, plus the calls
folder below), so a broken session is replaced by a SEED session.

| Failure | Handling |
|---|---|
| CLI process death / `CLIConnectionError` / `ProcessError` | Start a new session from SEED (it uses the last summary that exists; when no summary exists yet, the last K steps alone) and re-ask the same step |
| `ResultMessage.is_error` with `api_error_status` 429 / 5xx / 529 | One retry after 2 s in the same session, then SEED restart |
| Step timeout (`step_timeout_s = 90`) | `client.interrupt()`, wait 5 s for the result, then kill the process and SEED-restart |
| `error_max_structured_output_retries` or an invalid answer | One repair turn in the same session (errors listed), then the coded scheduler for that step, as today |
| Usage limit (`UsageLimitLatch`) | Coded scheduler for the rest of the attempt, as today (`infra:usage_limit`) |
| More than 3 restarts in an attempt | v1 Direct (stateless, same packet) for the rest of the attempt, recorded as `infra:session` |

## 2. Inputs (one user turn per step)

Order inside the turn, with stable text first:

1. a `STEP n` header (IGT, trigger, `REFLECT` when set);
2. the EFFECTS line;
3. the packet delta;
4. SOUND;
5. the earlier frames;
6. image 0, the current frame.

* **Packet.** Each block is built by the shared `PacketBuilder`. Step 1 and every SEED send all blocks. Later steps
  send only the blocks whose text changed and list the others as `[BLOCK] unchanged`. PHASE_CARD is sent only in SEED
  and on a phase change.
  * **Progression context is on** in v2. It is TREE when `commander.objective_tree` is adopted by the context A/B on
    instance 2, NEXT otherwise (the flag is `direct2.context: next|tree`, default `next`). TREE turns on the tree ops
    in the schema.
  * MAP is sent when `spatial_memory` is on.
  * **Skill reliability:** one line per skill kind, from the progression skill record (`note_actions`), e.g.
    `gather 0/4 ok (timeout x3, no_progress x1)`.
* **INVENTORY as clean counts.** The total count per item, plus the hotbar map and the held slot, plus the exit gate.
  Example: `oak_log 3, dirt 2 | hotbar 1 oak_log x3, 2 dirt x2, 3-9 empty; held 3 (empty) | gate stone_pickaxe 0/1,
  stone_axe 0/1`.
* **SOUND** (new, flag-gated block in `packet.py`; v1 and the Commander are unchanged). Pixel perception's
  `rsg/perception/overlay/subtitles.py` already decodes each line's text, direction and age.
  * A code-side ring keeps every line seen on any frame since the previous step. Subtitles expire in about 3 s, and a
    step lasts longer than that.
  * Lines are deduplicated by text. The age is computed at packet time, and left / right / ahead is turned into a
    bearing range from the facing at capture.
  * Lines that `alarms.yaml` lists as hostile are marked `hostile`.
  * Example: `SOUND: "Zombie groans" (hostile; left or behind-left: bearing -150..-30; 2 s ago) | "Splashing" (ahead: bearing
    -60..60; 0 s ago)`. No arrow means inside the overlay's front cone (about 60 degrees); `<` / `>` cover the side and
    behind (corrected 19:20 [direct2] review). It says
    `nothing heard since the last step` when nothing was heard, and `unavailable` when subtitles are off.
  * This replaces the 4 undated "heard" lines of `_game_text` in v2.
* **EFFECTS line**, computed by code from `DirectPlanner.effects` with new fields. For each action of the last batch it
  gives:
  * movement (distance and dy) and the facing change;
  * the targeted block before and after, and the blocks broken (coordinates);
  * the inventory change and the health change;
  * IGT used, and any refusal or abort reason in words.
  * Example: `mine_at cell:e2 -> broke spruce_leaves at -768 66 690, then spruce_log; inventory spruce_log +1; 1.3 s`.
  The model's earlier answers are already in the conversation, so the 8-action history list is dropped.
* **Frames.** The current frame is sent at 1280 px with the code-drawn grid and marks (image 0). One earlier frame
  goes as a 320 px thumbnail when the last batch moved at least 1 block or turned at least 30 degrees. After a `scan`,
  every view goes as a 384 px thumbnail labelled with its absolute yaw and pitch, at most 8. A turn holds at most 9
  images. v2 has its own call path, so the caller's `MAX_IMAGES = 2` stays for the other modes.

## 3. Outputs

The answer schema is `observation`, `reasoning` (at most 400 chars: why, and what the next frame should show), `plan`,
`actions` (1-4), `notes` (pinned facts, optional), `summary` (only when requested) and `tree` (with TREE).
`escalate` is removed.

**Action vocabulary.** It is the v1 Direct vocabulary (primitives and every Commander skill op, compiled by the same
`StepCompiler`), plus three block-interaction actions:

| Action | What code does | Ends |
|---|---|---|
| `mine_at(target=px:U/V \| cell:e2 \| mark:C, expect=item?, max_blocks=3)` | Aims exactly at the pixel (`FrameGeometry.angles`) and reads the F3 targeted block (position and id). The block must be in reach (4.5 b) and pass the motor's rules: not underfoot or overhead, no lava next to it. Code picks the best hotbar tool and holds attack until the block at that position changes, checked against the F3 targeted-block coordinates. If the targeted block is not `expect` and is soft (leaves, grass, dirt, sand, gravel, snow), code breaks it and re-aims, up to `max_blocks` | OK when `expect` (or the first block, without `expect`) is broken; FAILED with `target is <id>, not <expect>` / `out of reach (d b)` / `hard block` |
| `clear_path_to(target=px \| cell \| mark \| bearing:YAW, expect=item, max_blocks=6)` | Aims at the target and repeats: if the targeted block is `expect` and in reach, done; if a soft obstacle is in reach, it is broken; if nothing is in reach, code walks 1 block toward the target's bearing (hazard-gated) and re-aims | OK when `expect` is in reach under the crosshair, ready for `mine_at`. Reports the blocks broken and the distance left |
| `scan(views=4 \| 8, pitch=0)` | **The instant frozen sweep.** Code turns and grabs a frame per view in a split second, restores the facing, and only then analyses. The views come back as thumbnails on the next turn | Target: 0 game ticks with ticks frozen (mouse look applies while frozen, PRACTICE_MOD.md), and at most 2 ticks per view unfrozen |

* **`scan` is coordinated with the `motor-fixes` workflow.** That workflow owns `rsg/motor/primitives/{move,blocks,aim}.py`,
  the survey skill and the sentinel's fall and lava rules. v2 calls its sweep API; it does not write its own. The
  expected contract is `instant_sweep(mc, yaws, pitch) -> [(yaw, pitch, frame, f3)]`, restoring the facing. Until that
  lands, `scan` compiles to `commander.survey` and the EFFECTS line says so.
* **`look` and `look_at` need the same fast aim.** v2 adds no aim code; the EFFECTS line reports the ticks per turn,
  which is the check.
* **The tree loop becomes:** `clear_path_to cell:e1 expect=#logs`, then `mine_at ... expect=#logs`, then `look` up 1
  block and `mine_at` again. The model sees every log arrive in EFFECTS. `gather` stays available, with its reliability
  shown, and gets `budget_s` default 20 s instead of up to 300 s. The model can stop a skill that does not pay off.
* **Gates are unchanged.** These stay as they are:
  * the hazard gate on `move` and the new walking step;
  * release on damage;
  * the drop refusal;
  * the coded safety screen and the sentinel;
  * the IGT no-progress watchdog;
  * the loop breaker (6 no-effect decisions give the coded scheduler 3 decisions).

## 4. Cadence and cost

The world is frozen while Fable thinks, so latency costs wall time only.

* **Decisions per attempt.** v1 made 3.3 decisions per IGT minute, with skills holding the clock. v2, which uses
  primitives more, is planned at **8-12 per IGT minute**, about 80-120 decisions for a 10-minute S1 attempt.
* **Wall time.** At about 9 s per step, thinking adds 12-18 min to the 10 IGT minutes: about 25 min wall per S1
  attempt (v1 Direct: 12-21 min).
* **Tokens.** About 4.5k new tokens per step. With rotation at 30 steps / 150k, an attempt has 3-4 chapters, a context
  peak of about 150k, about 10M cache-read tokens, about 0.6M cache-write tokens and about 80k output tokens.
* **Shadow cost.** At Fable's meter prices that is about **$14 per attempt** (reads $2.5, writes $7.5, output $4),
  under the $60 per-attempt cap. A single 120-step session without rotation would read about 30M tokens. Rotation is
  for attention and crash radius, not for money.
* **The 33-step probe** (section 1; effort low, one session, no rotation) went to 147k of context. Latency rose only
  slightly: a mean of 7.6 s over the first 10 steps and 8.9 s over the last 10. The SUMMARY turn took 14 s. At step 34
  the model still correctly recalled the centre block of the step-1 frame. So `chapter_steps = 30` / `chapter_tokens =
  150k` is not forced by latency. It bounds stale-frame clutter and what a crash loses.
* **Effort default: `medium`.** Medium was 7.2-13.1 s against low's p50 of 8.0 s, about 1-2 s per step, and every
  step matters.
  `direct2.effort: low` is a config switch, not an arm.
* **Recorded in `summary.json` under `commander.direct2`:** tokens per step (input, cache read and write, output),
  context peak, chapters, restarts, summary turns, latency p50 / p90, and the decisions and think-wall per IGT minute.

## 5. Build plan (no existing behaviour changes with the flag off)

* `rsg/llm/claude_session.py`: `SessionActor` over `ClaudeSDKClient`, sharing the options with `ClaudeCodeClient`
  (factor `build_options` into a function). It provides turn, interrupt, context usage, restart and usage metering, and
  logs every turn to the calls folder (`commander/calls/NNN/{request.json, frame_*.jpg, response.json}`, with the
  `session_id` and chapter).
* `rsg/commander/direct2.py`: `Direct2Planner(DirectPlanner)`. It overrides the decision step (`_decide`, `_ask`, the
  packet delta, and the SEED / rotation logic) and inherits the queue, compile, gates, records and breakers.
* `rsg/commander/direct2_actions.py`: the v2 schema and the `mine_at` / `clear_path_to` / `scan` specs.
  `direct_skill.py` gains the two block actions. They use the motor's `break_block` and aim. The aim internals belong to
  motor-fixes.
* `packet.py`: the SOUND block and the clean INVENTORY line, behind `direct2` only.
* `config.py`: `Direct2Config` (`chapter_steps`, `chapter_tokens`, `keep_steps`, `effort`, `step_timeout_s`,
  `max_restarts`, `context`, `thumb_px`).
* `rsg/live/__main__.py` gets the `--arbiter direct2` choice. The `in ("commander", "direct")` checks in
  `rsg/live/{agent,director,parallel}.py` become one `POLICY_ARBITERS` set.
* **Tests** (`tests/commander/test_direct2.py`, scripted fake session, no CLI):
  * delta packets;
  * rotation at the step and token limits;
  * SEED content;
  * restart on each failure kind;
  * the SOUND ring (expiry, dedupe, bearing);
  * `mine_at` / `clear_path_to` against SimBody;
  * flag off is byte-identical for v1 and the Commander.
* **Offline gate before any live run.** `direct_replay` is extended to chain a session over the saved frames of the
  Direct attempts. Measured: tokens and latency per step and a rotation, plus whether visible trunks get `clear_path_to`
  / `mine_at` instead of `gather`. On frame 027 and 033 it must target the trunk.

## 6. How v2 will be judged

* **Live A/B, after the motor-fixes land**, so that every arm runs the same motor. S1, then S1b. Arms: `direct2`, `direct`
  (v1) and `commander`, with at least 3 valid attempts each, on the same variants. Rounds are paired, and the A/B
  runner rotates the instances.
* **Adopt `direct2` for a stage** if it passes more often, or, at equal passes, reaches the milestones sooner in game
  time:
  * S1: log, wooden pickaxe, cobblestone, stone pickaxe;
  * S1b: iron ore, bucket.
* **Secondary measures:** wall time, tokens and shadow $ per IGT minute, restarts, and how often `gather` and `scan`
  are used.
* An invalid or infra attempt (session restarts above the cap, usage limit) is listed and not counted.

## 7. Build (2026-10-07 17:40)

Built as designed, behind `--arbiter direct2` (`commander.granularity: direct2`), OFF by default. No game input was sent;
nothing in the Commander or v1 Direct changes with the flag off (the v1 / Commander test suites pass unchanged, and a test
checks that their packet, prompt, schema and registry carry none of the v2 parts).

| File | What |
|---|---|
| `rsg/llm/claude_session.py` | `SessionActor` (one `ClaudeSDKClient` per session, owned by its own task; turns over a queue; timeout -> interrupt, 5 s grace, then the process is dropped; reports `crash` / `timeout` / `api` / `usage_limit` / `invalid`; context usage after every turn) and `ClaudeSessionProvider` (auth / CLI checks as the stateless client) |
| `rsg/llm/claude_code_client.py` | `isolated_option_kwargs()`: the option set both clients share (factored out of `build_options`, same options) |
| `rsg/commander/direct2.py` | `Direct2Planner(DirectPlanner)`: chapters, SUMMARY request, SEED turns, recovery table of section 1, delta packets, EFFECTS, thumbnails, the call log (`commander/calls/NNN` with chapter / session turn / seed flags), `summary.json["commander"]["direct2"]`; `direct2_config()` |
| `rsg/commander/direct2_actions.py` | the v2 schema (`observation, reasoning, plan, actions 1-4, notes, summary[, tree]`), parser, `mine_at` / `clear_path_to` / `scan` specs, the v2 system prompt (`DIRECT2_SYSTEM`), gather's 20 s default |
| `rsg/commander/direct2_skill.py` | `direct.block` (mine_at / clear_path_to) and `direct.scan`, registered only for direct2 |
| `rsg/commander/sound.py` | `SoundRing` and the SOUND block (flag `commander.sound_block`, shared) |
| `rsg/commander/packet.py` | `PacketContext.sound_text` / `clean_inventory` (both off by default): SOUND block, clean INVENTORY with the hotbar map |
| `rsg/commander/config.py` | `Direct2Config`, `granularity: direct2`, `sound_block`, `clean_inventory` |
| `rsg/commander/{wiring,providers,simrun,testing}.py` | the factory branch, the `direct2` role (session provider on claude_code only), session close at the end of a sim run, the scripted SDK client |
| `rsg/live/{agent,director,parallel,__main__}.py` | `--arbiter direct2`; `POLICY_ARBITERS`; the director closes the session with the attempt; `infra:session` marks the attempt |
| `rsg/commander/direct2_replay.py` | the offline gate: saved Direct calls chained through one real v2 session |

**Deviations from sections 1-5.**
* The block actions live in a new `direct2_skill.py`, not in `direct_skill.py`, and are registered only for direct2: v1's
  OFFERED line must not change.
* `scan`: `direct.scan` looks up motor-fixes' `instant_sweep` (in `rsg.motor.primitives.aim`, `rsg.motor.sweep`,
  `rsg.motor`). It landed at 18:20 in `rsg/motor/sweep.py` and is now used ("by instant_sweep" in EFFECTS, with its game
  ticks); the `motor.look_to` sweep stays only as the fallback when the import fails.
* A v2 answer may hold 4 actions; runs of more than 3 primitives are split into two `direct.prims` calls.
* `clear_path_to` walks with the same hazard gate as `direct.prims` moves (one 5-tick step, one jump-step retry when
  blocked); it does not use the motor walker (owned by motor-fixes).
* After a fall back to v1 (restart cap or no session provider) the planner switches to v1's prompt and schema too, and the
  attempt's `commander.infra` is `session`, so the director marks it `infra:session` (listed, not counted).

**Tests** (`tests/commander/test_direct2.py`, 32, about 40 s, no CLI): session continuity over a scripted SDK client
(turns accumulate in one conversation, images attached, context and cache reads grow, isolated options), every failure
kind, the SOUND ring (dedupe, age, bearing, hostile, unavailable), the clean INVENTORY, the v2 parser / schema / prompt,
target resolution, tool choice; on SimBody: mine_at breaks leaves in front of a trunk then the log, a pixel resolves to
the block it shows, out of reach says clear_path_to, clear_path_to walks and breaks leaves until the trunk is in reach,
stops at a hard block, scan restores the facing; the planner end to end on SimBody (one conversation, deltas, EFFECTS,
thumbnails, NEXT + SOUND + clean INVENTORY, scan views, the call log; SUMMARY request and rotation with a SEED turn;
compaction forces rotation; crash -> SEED re-ask; API error retried once then reseeded; hang -> timeout; restart cap ->
v1 with `infra:session`; repair turn in the same session; no provider -> v1); the scripted tree loop end to end
(clear_path_to through leaves, mine_at the log, EFFECTS reports both); the offline live director with `--arbiter direct2`;
flags off unchanged.

**Real calls** (`live/checks/direct2_build/direct2_replay_medium.json`; Fable 5.1, effort medium, Max login, one session,
saved calls 026, 027, 028, a memory check, 033 of 155613-direct; no game input):

| Turn | Latency | Uncached / cache read / cache write / out | Context | Actions |
|---|---|---|---|---|
| 026 | 7.5 s | 2 / 0 / 11,675 / 543 | 12.0k | look level, scan 8 |
| 027 | 10.6 s | 4 / 11,675 / 3,540 / 768 | 15.5k | look_at g3, jump-walk onto the bank, **clear_path_to cell:c1 expect=#logs** (v1 Sonnet: `gather`) |
| 028 | 6.5 s | 4 / 15,215 / 3,917 / 489 | 19.4k | look level, jump-swim out, scan 8 |
| memory check | 6.0 s | 4 / 19,132 / 643 / 431 | 19.8k | recalled its step-027 actions word for word and the e1 cell of that frame (oak trunk on the cliff top), "read from the conversation, not guessed" |
| 033 | 16.8 s | 8 / 43,259 / 4,444 / 1,080 | 24.2k | mine_at the dirt wall at eye level, look up, mine_at the next dirt, jump forward: stairs up toward the oaks at c1/d1 (v1 Sonnet: look_at c1) |

Connect 0.7 s; p50 7.5 s, max 16.8 s; a step adds about 3.5-4.4k cache-write tokens and 0.5-1.1k output. Gate: 027
passes (the visible trunk gets `clear_path_to`, not `gather`). 033 is partial: no `gather`, but it digs a staircase
through the dirt wall toward the trees rather than `clear_path_to` the trunk at b1/c1 (which would break the same dirt
and step). Either plan is reasonable from that frame; re-check on the live A/B.

**Live.** One attempt: `python -m rsg.live run S1_wood_to_stone --arbiter direct2 --mode training --background
--instance N --knowledge none` (effort low: add `--commander-config '{"direct2":{"effort":"low"}}'`). The A/B:
`rsg segment ab S1_wood_to_stone --arms direct2,direct --instances 1,2 --n 4` (then `direct2,commander`). Motor-fixes reported its fixes landed at 18:20 (live/notes.md);
the first TRAINING attempt should confirm in run.log that frozen sweeps apply ("vision ring:" / "instant sweep:" lines).

## 8. Sequence replay A/B (2026-10-07 19:00)

Offline only: no game input. Tool: `rsg/commander/direct2_seqreplay.py`. Evidence: `live/checks/direct2_seqreplay/{base,tuned1,tuned2}/` (answers per arm and sequence, blind grades, `report_*.json`) and the prompts used (`system_base.txt`, `system_tuned1.txt`, `system_tuned2.txt`).

**Method.**
* Four sequences of consecutive saved decision points from the two Direct attempts that saved their calls:
  * A: 155613 calls 002-012, the snowy-peak descent.
  * B: 155613 calls 013-021, terrace to valley.
  * C: 155613 calls 022-033, the river and tree loop the user watched.
  * D: 164411-i1 calls 001-009, a snowy peak with a gather loop.
* No saved Direct calls contain a craft loop: no Direct attempt saved with calls has ever got a log, and the night's FULL_to_nether files are gone (only its reports remain).
* The world cannot react offline, so every arm is fed the recorded outcome after each step. v2 turns say that the recorded actions ran instead of its own.
* Arms:
  * `v1s`: the saved request verbatim, stateless, Sonnet 5.5 at effort low (as live).
  * `v1f`: the same request to Fable 5.1, stateless.
  * `v2`: one Fable session, with turns built as the live planner builds them.
  * `c`: one chapter change before step 6, with a SUMMARY request and then a SEED turn.
  * `e`: a chapter change every 4 steps.
  * `t` / `t2`: the tuned prompts.
* Grading: Opus 5.5 at effort high, blind (shuffled letters; `reasoning` and `notes` hidden). It sees the sequence so far with thumbnails, the current packet and the frame. Each step scores 0-2 on memory, no_repeat, action_fit and milestone, plus overall 1-10. Every arm in a table is graded in the same call.

**Results** (overall 1-10, mean of 41 steps; the three gradings are separate runs, so compare within a row):

| Grading | v1s (Sonnet, stateless) | v1f (Fable, stateless) | v2 | v2c | v2t | v2tc | v2t2 | v2tc2 | v2te2 |
|---|---|---|---|---|---|---|---|---|---|
| base | 3.34 | 4.71 | 6.56 | 7.07 | | | | | |
| tuned1 | 3.24 | 4.20 | 5.61 | 6.27 | 6.24 | 7.15 | | | |
| tuned2 | 2.80 | | | | 6.17 | 6.73 | **6.95** | **7.22** | 6.76 |

Sub-scores in the tuned1 grading (memory / no_repeat / action_fit / milestone):
* v1s: 0.66 / 0.85 / 0.39 / 0.73
* v1f: 1.12 / 0.93 / 0.78 / 1.02
* v2: 1.32 / 1.73 / 1.15 / 1.24
* v2tc: 1.76 / 1.98 / 1.73 / 1.63

How often each arm used `gather` in 41 steps: v1s 10, v1f 15, every v2 arm 0-1.

Latency p50:
* v1s: 4.7 s
* v1f: 12.3 s
* v2: 7.3 s
* v2t2: 7.9 s
* v2tc2: 8.4 s

**Reading.**
* About a third of v1's gap is the model: Sonnet to Fable, stateless, adds +1.0 to +1.4.
* The rest is the persistent session and the v2 inputs and actions: a further +1.4 to +2.6.
* v1's characteristic errors are all repeats of something the sequence already showed:
  * gather after 2-3 timeouts or falls (C027, C033, D003);
  * walk_bearing 117 after it fell 8.7 blocks (A006);
  * the sneak that just did nothing (B013);
  * look_around after it timed out (C028).

**Compaction.** A chapter change never hurt. After the change, the rotated arm beat the unrotated one in 24 of 42 step pairs and lost 12 (tuned1). With the tuned2 prompt the gap shrank to within the noise (about ±0.4, measured as the spread between identical arms on steps 1-4). Rotating every 4 steps was not better than rotating once. Part of the long session's handicap is a replay artifact: its own plans, which never ran, stay in its context. `chapter_steps` stays at 30, and the SEED and SUMMARY formats stay as they are. The summaries are good: sub-goal, F3 places, what failed and why, and the next steps.

**Bug found and fixed: `target=crosshair`.**
* px, cell and mark targets resolve to absolute angles from image 0 when the answer arrives.
* So the pattern the prompt's own examples taught failed:
  * "clear_path_to X; mine_at px:<centre>" re-aimed at the OLD centre after the walk. It is right only when X sat on the centre ray.
  * "look dpitch=-30; mine_at px:<centre>" swung the view back down: the sim negative control mined nothing above the first log.
* `mine_at` / `clear_path_to` now take `target=crosshair`, which keeps the facing the earlier actions left (`BlockParams.yaw` None, filled from F3 when the action starts). A sim test covers clearing the leaves, mining the log and the next log up, in one answer then the next.
* The examples and the reference now teach this.

**Prompt tuning** (DIRECT2_CONTRACT):
* the target semantics, and crosshair;
* clear_path_to reaches at most about 12 steps: approach a far target first;
* the F3 yaw compass, and "look_at its cell instead of computing a bearing";
* scan instead of look_around, and one scan is enough;
* approach beats a blind walk_bearing for a visible target;
* make every step count: no lone small look or wait.

tuned2 vs the build prompt: +0.8 to +1.3 in the same grading. Crosshair is used in 23 of 41 steps and the old centre-px pattern in 0. One answer out of 123 tuned answers failed to parse.

**Watch on the live A/B.** tuned2 leans on `approach` (24 of 41 steps). In the Commander attempts, approach failed on `motor.drop_ahead`; motor-fixes' 3-5 block drops should help. Check `approach` in SKILLS on the first direct2 attempts.

## 9. Adversarial review (2026-10-07 19:20)

Offline only: no game input, nothing committed. Scope: session leaks, context growth, chapter rotation, recovery from
CLI / SDK errors and usage limits, answer parsing, image limits, SOUND honesty, the new actions' safety, cost per step.

**Fixed** (tests in `tests/commander/test_direct2.py`, section "adversarial review"):
* **Image / byte caps per session.** Every turn re-sends the whole conversation, so images pile up (image 0, the
  previous-frame thumbnail, up to 8 scan views per turn). Nothing bounded them but the 30-step / 150k-token chapter, and
  a request over the Messages API's image or size limit fails with a 400 that costs a restart. A chapter now also ends
  (SUMMARY REQUEST, then SEED) before `direct2.chapter_images` (80) images or `direct2.chapter_mb` (20) MB of base64.
* **Context estimate.** When `get_context_usage` gives nothing, the turn's own prompt size (input + cache read + cache
  write + output) stands in, so the 150k chapter cap still applies.
* **Rejected requests (400 / 413).** The request is in the conversation after the rejection, so every later turn would
  repeat it. The planner restarts from a lean SEED: no thumbnails, image 0 only. No same-session API retry is spent.
* **Login / billing (401 / 402 / 403).** No restart (they never help): v1 Direct at once, marked `infra:session`.
* **Usage limits.** The session classifies the plan limit by its text or a rejected rate-limit event, even without a
  status, as the stateless client does. A 429 that persists after the one retry is the plan limit: the latch trips and
  the attempt ends `infra:usage_limit`. Before, it restarted up to 4 CLI processes, then fell to v1.
* **Error kinds without a status.** The CLI sometimes names the error only on the assistant message
  (`authentication_failed`, `invalid_request`, `rate_limit` ...). These now map to their status as in the stateless
  client. Before, they looked transient and were retried and restarted.
* **Restart budget.** `max_restarts` now counts restarts within `direct2.restart_window_steps` (20) decisions, not the
  whole attempt. A broken CLI still falls back within one step. A 300-step attempt with four scattered timeouts no
  longer becomes `infra:session`, which the A/B excludes.
* **CLI gave up on structured output.** It now gets the documented repair turn in the same session, not a coded pick.
* **Summaries.** A `summary` the model fills unasked is ignored (`ignored_summaries`), so it cannot push the real
  chapter summaries out of the story. The summary of a SUMMARY REQUEST turn is kept even when that turn's actions were
  rejected.
* **SOUND bearings.** No arrow was called "ahead or behind", and an arrow was given as yaw +-30..150. The 1.16 overlay
  draws no arrow only inside its front cone (cos > 0.5, the state body's `subtitles.front_cone_cos`), and an arrow for
  side AND behind. Now: ahead = yaw +-60; left = yaw -180..-60; right = yaw +60..180; `both` = direction unclear.
* The fire-and-forget close in the v1 fallback keeps a task reference.

**Checked, no change.**
* **Honesty.** SOUND reads pixel subtitles only (`rsg/perception/overlay/subtitles.py`; keys come from the rendered text
  through the language table). Age comes from the grey fade, direction from the arrow. The state body's synthesized
  subtitles are offline only.
* **Safety.** `mine_at` / `clear_path_to` break through `motor.break_block`. It always refuses underfoot and overhead
  cells, and it refuses piglin-guarded blocks (gold block, gilded blackstone, nether gold ore, chests, barrels, shulker
  boxes) outside the Overworld and the End, including an unknown dimension. The skill cannot pass `allow_guarded`.
  Lava and falling blocks are checked there too. `clear_path_to` steps are hazard-gated as `direct.prims` moves are.
* **Leaks.** One planner, session provider and CLI process per attempt. The director calls `handle.aclose()` after the
  record, which also stops the SOUND watcher. The session actor disconnects (ends the process) on crash, timeout and
  close.
* **Parsing.** Structured output only; over-long text is cut with a warning, everything else is an error and gets
  the repair turn.
* **Cost / latency.** About 7-8 s p50 per step in the replay. Cache reads grow with the chapter: about 75k tokens per
  step on average at the 150k cap. That is $0 on the Max login, but it counts toward the plan's usage.
