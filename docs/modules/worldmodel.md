# worldmodel (M06)

Owner of `rsg/worldmodel/` and `tests/worldmodel/`. The `WorldModel` is the single writer of `WorldView` snapshots, the `InventoryLedger` and the `CoordinateBook`, and implements `rsg.core.skill.WorldViewProvider`.

Tests: `.venv/bin/pytest tests/worldmodel -q` (138 tests: 137 offline, plus one `untested_integration` test that checks the watched lang keys against the user's 1.16.1 jar and skips unless `RSG__PATHS__CLIENT_JAR_PATH` is set). Nothing else in this module needs an external dependency, so there are no placeholders and no `@untested` code.

## Public API

| Name | Purpose |
|---|---|
| `WorldModel(ruleset, clock, bus, facts, *, config=None, milestones=None, supervisor_key=None, lang=None)` | Construct once per run. `lang` is `AssetSource.lang()` (jar or synthetic) for chat text matching. |
| `.update(observation) -> WorldView` | One perception tick (synchronous). |
| `.latest()`, `await .next_view(after_seq, timeout_s=None)` | Provider protocol. On timeout `next_view` returns the latest view; it does not raise. |
| `.inventory`, `.coords` | The ledger and the book, for `SkillContext` (skills only `propose_delta` / `propose`). |
| `.bind_supervisor(milestones, key)` | Alternative to the constructor kwargs. Once only, and only before the first `update`/`refresh`. `key` must be the ledger's writer (checked). |
| `.set_phase(phase, stage_epoch, *, key)` | Supervisor only (`key` is the supervisor's `WriterKey`, the MilestoneLedger's writer). The epoch may not decrease. Publishes `worldmodel.phase_set` and returns the re-issued view. |
| `.refresh() -> WorldView` | Re-issue the latest view with current ledgers, clock and phase (for example after the supervisor records a milestone). |
| `.digest(view=None) -> dict` | Compact state digest. Key order is `DIGEST_KEYS`. It holds no game text. `digest_json()` gives the canonical rendering. |
| `.ingest_outcome(outcome)`, `.propose_delta(delta, proposer)` | Propose `Outcome.ledger_deltas` as UNVERIFIED pending deltas. |
| `.mark_death_point_recovered(entry_id, evidence)` | Retire a death point once the items are picked up. Needs evidence the mode accepts. |
| `.diagnostics()` | Counters, plus whether dead reckoning and chat text matching are enabled. |
| `WorldModelConfig` | All engineering tunables (freshness windows, decay, radii, dedupe windows). It holds no game numbers. |
| `rsg.worldmodel.testing` | `make_rig()`, `obs()`, `f3()`, `hud()`, `inventory_screen()`, `chest_screen()`, `chat()`, `death()`, and `Rig.die(tick, cause, **kw)` / `Rig.respawn(tick, **kw)`, which feed the confirm frames the debounced edges need. Other modules can use these to drive a real WorldModel in their tests. |
| `ChatKeyResolver(keys, lang=None, kinds=(SYSTEM,))`, `ChatDeduper(tolerance_ticks, continuity_ticks, memory_ticks)` | Chat units. **Changed in review round 1:** the deduper works in IGT ticks (`new_lines(lines, now_tick)`), and the resolver only accepts the watched chat kinds. |
| `DeathTracker`, `DespawnPolicy`, `PlayerState`, `RECOVERABLE_UNCERTAIN` | The two loaded-time clocks per death point (see below). |
| `ArmorTracker` | The `worldmodel.armor_worn` producer. |

Extras published under `worldmodel.*`:

* `worldmodel.position_uncertainty`: horizontal radius in blocks (CALCULATED).
* `worldmodel.vertical_uncertainty`: vertical radius in blocks (CALCULATED), or UNKNOWN when `y` is unbounded (see Position).
* `worldmodel.fix_age_ticks`: age of the last F3 fix.
* `worldmodel.phase_clock`: `{phase, stage_epoch, started_tick}` (LEDGER), the IGT tick at which the supervisor set the current phase.
* `worldmodel.death_point`: a dict for the latest death holding `entry_id`, cause, dimension, xyz, `items_lost`, `recoverable` (True, False or `"uncertain"`), `possibly_despawned`, `despawned`, `recovered`, `clock_running`, `clock_certain`, `despawn_ticks_remaining` (pessimistic), `despawn_ticks_remaining_optimistic`, `despawn_deadline_tick` and `position_uncertainty_blocks` (DEAD_RECKONED).
* `worldmodel.armor_worn`: `{items, complete}`, the payload of `rsg.gates.signals.ArmorWorn`. While the inventory screen is open it carries the screen's provenance (PIXEL_GUI). After the screen closes, a complete read is kept as LEDGER for as long as the HUD armour points stay what they were around the read. It is dropped (absent, so unknown) on any HUD armour change, on death, or when no HUD armour baseline was seen within 40 ticks of the read. `worldmodel.mob_tracks` (also named in the gates contract) is not produced yet; the gates treat it as optional.

Observation extras in the `worldmodel.` namespace are dropped. All other extras pass through when their provenance is allowed.

Events (namespaced): `worldmodel.reading_refused`, `worldmodel.dimension_changed`, `worldmodel.portal_recorded`, `worldmodel.position_jump`, `worldmodel.death_items_despawned`, `worldmodel.proposal_resolved`, `worldmodel.phase_set`. Core events are also published: `LedgerCommitted`, `Death`, `Respawned`, `RespawnPointSet` and `RulesetViolationAttempt`.

## Design notes

**Provenance.** The model refuses readings whose provenance the mode does not allow:

* In ruleset modes that means SIM, STATE_LOS and PRIVILEGED. In rehearsal it means PRIVILEGED.
* A refused reading becomes UNAVAILABLE with a detail. One `worldmodel.reading_refused` plus one `RulesetViolationAttempt` event is published per (channel, provenance).
* A view is still produced: it does not raise.
* Coordinate entries and milestone evidence with refused provenance are filtered out of the view's snapshots. Without that filter a single bad proposal would make every later `WorldView` construction raise (see change request 3). The bad proposal itself is retired.

**Position.**

* The F3 `XYZ` reading is a fix. A `Block:`-only read is a fix at the block's centre, with radius sqrt(0.5) and reduced confidence.
* Between fixes the model dead reckons. The estimate is the anchor plus the fix-to-fix velocity extrapolated for at most 10 ticks.
* The reported radius is `r_fix + v_max*dt + |v_est|*min(dt, 10)`. This is a hard bound for any path slower than `v_max`, and a randomised test verifies it.
* `v_max` is the largest available movement-speed fact × 1.25. The model looks up `movement.sprint_jump_speed`, `movement.sprint_speed` and `boat.water_speed`; today only `boat.water_speed` exists. With no speed fact, dead reckoning is off and the position is UNKNOWN without F3 (fail closed).
* Confidence is `exp(-radius/8)`. The position becomes UNKNOWN after 600 ticks or once the radius passes 64 blocks.
* Only the horizontal velocity is extrapolated; `y` is held at the last fix.
* Vertical uncertainty: with a fall-speed fact (`movement.terminal_fall_speed`, change request 2) it is `r_fix_y + v_fall*dt`. Without one it is reported only while the last fixes showed no vertical motion (|v.y| <= 0.05 blocks/tick) and the fix is within the 10-tick horizon. Otherwise it is unbounded: the `worldmodel.vertical_uncertainty` extra is UNKNOWN and the position reading is capped at LOW_CONFIDENCE. That covers falls, boat drops, the first ticks after a single fix, and any longer F3 gap. Fall and lava-level checks (the Y<=31 Nether rule) can therefore tell when `y` may be far off. A `Block:`-only fix has a vertical radius of 1.
* Paused time does not grow the radius, because ages use IGT ticks.

**Jumps.**

* A fix that lands outside the bound plus 2 blocks is held as a candidate and reported LOW_CONFIDENCE. A second agreeing fix confirms it (pearl teleport). A fix that agrees with the old anchor discards it (OCR misread).
* A dimension change, a respawn or a loading screen accepts the fix immediately.

**Facing and dimension.** Facing is the last F3 value, with confidence halving every 40 ticks. Dimension is held until a loading screen or a death is seen. Within the F3 channel's expire window (60 ticks) the held value is OK at confidence × 0.9. After that it is STALE and its confidence halves every 600 ticks, because a one-frame portal loading screen can be missed. After 6000 ticks it is UNKNOWN. A fix in a new dimension with no loading screen seen is *tentative*: it is reported LOW_CONFIDENCE and not stored until a second fix in that dimension agrees (`dimension_confirm_fixes`). Only then is the portal pair recorded, with the first new-dimension fix as the arrival. A fix back in the old dimension discards the candidate as a misread.

**Freshness.** Each channel can carry its last good value with its original stamp for `fresh_ticks`. It is then STALE (confidence × 0.5) until `expire_ticks`, then dropped. The death channel is never carried.

**Inventory.** The model keeps a per-slot model behind the ledger, using menu slot ids from the 1.16.1 menus (see below).

* A full read needs the inventory screen with every player slot, the 2×2 crafting grid and the cursor read. It calls `commit_full`, which supersedes older pending deltas. A screen held open commits only when something changed.
* A hotbar, offhand or container player-grid read updates slots, then commits totals computed from the slot model for the changed keys only. On a crafting-table screen (and in the inventory screen's partial path), items in the crafting grid or result slot are "in flight": their keys are not partially committed until the next full read. An unreadable grid slot blocks the whole partial read. Totals include the unseen main inventory, so 12 pearls in the hotbar plus 16 in the main inventory commit as 28, not 12.
* A partial read never establishes the inventory.
* While items are on the cursor or in a crafting grid, partial commits for those keys wait for the next full read.
* Pending deltas are resolved two ways:
  * by the longest run of consecutive pending deltas that explains the observed total change;
  * by a change seen up to 200 ticks *before* the proposal (lookback).
* Death commits an empty inventory, with the death-screen reading as evidence. keepInventory is never used, so the inventory drops. The dropped counts go on the death point.

**Coordinate book.**

* **World spawn:** the first Overworld fix at or before tick 200.
* **Portals:** recorded when a new dimension's first fix arrives without a death in between, right after a loading screen or once a second fix confirms the new dimension. The last old-dimension fix and the first new-dimension fix become the linked pair. A transit from the Overworld to the End records `PORTAL_ROOM` plus an End `WAYPOINT` named `end_arrival`. A portal within 4 blocks of a known one is re-used and `uses` is incremented. A pre-transit fix older than 200 ticks gives a lower-confidence portal.
* **Bed spawn:** recorded only from the respawn message, with `confirmed_by_message=True`. The position comes from, in order: a pending BED_SPAWN proposal near the player; the F3 targeted bed or respawn-anchor block; the player position at confidence × 0.6. A new bed spawn retires the older one. The `block.minecraft.spawn.not_valid` message retires the active one.
  * If the message is read but no position can be resolved, the active bed is still retired (`active=False`, `superseded_unknown=True`, reason "respawn point moved; new position unknown"), and `RespawnPointSet(position=None)` is published. An F3 fix within 20 ticks then places the new bed at the player (`position_basis="player_position_late"`, low confidence).
  * The same key is ignored when the active bed was confirmed by it within the chat continuity window (240 ticks) and no newer BED_SPAWN proposal exists. That is the same on-screen message, not a new click, so a dedupe miss can never re-anchor the bed on wherever the player is standing.
* **Eye throws:** keyed by `throw_id`. Attributes update as the throw evolves. The entry is re-anchored when `thrown_from` arrives later.
* **Proposals:** accepted only when F3-anchored. That means a fix in the same dimension within 100 ticks, and for local kinds the proposal must lie within 8 blocks of that fix. Remote kinds (structures, estimates, hazards, waypoints) only need the anchoring fix. Duplicates merge, with per-kind radii. `STRONGHOLD_ESTIMATE` and `BED_SPAWN` are singletons and supersede older entries. These proposals are retired:
  * ASSUMED provenance;
  * world-model-only kinds (`DEATH_POINT`, `EYE_THROW`, `WORLD_SPAWN`);
  * unanchored proposals once the window passes;
  * BED_SPAWN proposals not confirmed by the message within 600 ticks.
* **Chest contents:** when a chest screen is open, its contents are attached to the nearest known `BANK_CHEST` or `SPARE_KIT_CHEST` within 6 blocks. This supports the INV-A checks.

**Death and despawn.**

* **Debounced edges.**
  * A death edge needs `death_confirm_frames` (2) consecutive fresh frames showing death, either a DEATH screen or `DeathInfo.dead=True`. A pending edge older than 40 ticks, or one interrupted by an alive frame, is dropped (`death_edges_unconfirmed`).
  * A respawn needs `respawn_confirm_frames` (2) alive frames. An alive frame is a game screen (never UNKNOWN, LOADING, TITLE or CREDITS) or `DeathInfo.dead=False`, together with a fresh HUD or F3 read. An F3 fix that cannot be the body also counts: one far from the death point or in another dimension.
  * While a death is pending or confirmed, no inventory read is applied, so one misclassified DEATH frame never empties the ledger.
  * If a new death edge comes within `death_rearm_ticks` (200) of the last death, and no F3 fix since the respawn placed the player more than 4 blocks from that death point, it is treated as the same death. The respawn is taken to have been spurious and no second `Death` is published (`death_edges_rearmed`).
* The death time is the first death frame. The position is the last accepted F3 fix (the position anchor, never a fix from before an earlier respawn) if it is at most 100 ticks old; otherwise it is the dead-reckoned estimate (DEAD_RECKONED). Either way the uncertainty is the dead-reckoning radius at the death time, stored as `position_uncertainty_blocks`, and confidence is scaled by `exp(-radius/8)`. Above `death_max_uncertainty_blocks` (64) no position is recorded, and the `Death` event has `position=None, recoverable=False`.
* The cause comes from `DeathInfo.cause`. An UNKNOWN cause within 60 ticks of the lava overlay is inferred as LAVA and marked `cause_inferred`.
* `items_lost` follows `DeathCause.items_lost` (lava, void). Such points get no timer.
* **Two loaded-time clocks per death point.** Both integrate IGT ticks under sample-and-hold, and both start with the time already spent on the death screen.
  * Pessimistic, `loaded_ticks` ("how long do I have"): runs in every case except a Nether death while the player is in the Overworld, when fact `nether.frozen_while_player_in_overworld` holds *and* the player's dimension comes from an F3 read at most 60 ticks old. A stale held dimension never freezes it. This clock drives `despawn_ticks_remaining` and `despawn_deadline_tick`, the latest safe arrival.
  * Certain, `loaded_ticks_min` ("are the items gone"): runs only while the player is dead at this death point, or alive in its dimension (from a recent F3 read) with distance plus position uncertainty plus point uncertainty within `despawn_certain_radius_blocks` (32) of the point.
  * The entry is retired and `worldmodel.death_items_despawned` published only when the certain clock reaches `items.despawn_ticks_loaded`.
  * When only the pessimistic clock has expired, the entry stays ACCEPTED with `possibly_despawned=True` and `recoverable="uncertain"`. For example, End items left while re-gearing in the Overworld stay a re-entry target (the research says End items are retrievable on re-entry).
* The despawn length comes from `items.despawn_ticks_loaded`. If that fact is missing, the deadline is `None` with a reason, and nothing is ever flagged as despawned.

**Chat.** Game text is data. The model only checks whether a line is one of the watched lang keys: `block.minecraft.set_spawn` and `block.minecraft.spawn.not_valid` (configurable). Resolution works two ways:

1. A `GameText.source == "lang:<key>"` convention set by perception.
2. Exact matching of the normalised text against the configured language table (the user's jar `en_us.json`). No strings are hard-coded.

With neither available, the line is not trusted: the model fails closed and no bed spawn is recorded. Only lines of the watched kinds (`watched_chat_kinds`, default SYSTEM) can resolve. A player CHAT line, TITLE or ACTIONBAR with the same text never confirms or clears a bed.

Lines are de-duplicated in IGT ticks, never wall time. The 1.16.1 chat HUD ages lines in client ticks and stops while the game is paused, so in a pause-stepped run a line can stay on screen across minutes of wall time. Lines with an `age_s` match by estimated appearance tick (tolerance 40 ticks). Lines without one match by continuity: the same text seen again within 240 ticks.

**Digest.**

* Top-level keys, in order: `seq, phase, stage_epoch, igt, position, dimension, facing, vitals, inventory, milestones, threats, hazards, coords, death, screen, bossbar, channels`.
* `position` includes `vertical_uncertainty_blocks` (None when unbounded).
* `milestones` is the milestone clock: `{reached: [{id, phase, tick, igt_min}] in record order, count, since_last_min, phase_started_tick, phase_elapsed_min}`.
* Nested dicts have fixed order and lists are sorted deterministically.
* Unknown values are explicit `None` with a status.
* There is no game text: no chat, death message text, boss-bar name or screen title. Threat classes are a configurable prefix list.

**Robustness.** Every sub-step of `update` (despawn, life, death, chat, eye, inventory, container, armor, proposals, portal, world spawn, pending bed) runs inside `_step`. When `config.strict` is False (the run-time default), an exception is logged and counted in `diagnostics()["stats"]["step_error.<name>"]`, and the tick still produces a view. Contract violations always raise. Tests run strict. One update with an F3 fix takes well under 1 ms on this machine; the test bound is 15 ms.

## Conventions other modules must follow

* **M03 perception_overlay (chat):** set `GameText.source = "lang:<key>"` on chat lines recognised by lang key, at least for `block.minecraft.set_spawn` and `block.minecraft.spawn.not_valid`. The world model also accepts a lang table, but the key is preferred (see change request 1). Tag these lines `ChatKind.SYSTEM`; other kinds are ignored. Set `age_s` from the chat HUD's tick age converted at 20 ticks per second, not from wall time.
* **M03/M04 (death):** report the death screen as `ScreenType.DEATH` and/or `DeathInfo.dead=True` on every frame it is up. Frames that cannot be classified should be `ScreenType.UNKNOWN`, never IN_GAME.
* **M04 perception_hud_gui (screens):** `ScreenState.slots` keys must be **1.16.1 menu slot ids**.
  * Inventory: 0 result, 1-4 crafting grid, 5-8 head/chest/legs/feet, 9-35 main, 36-44 hotbar, 45 offhand.
  * Small chest: 0-26 chest, 27-53 main, 54-62 hotbar.
  * Large chest: 0-53 chest, 54-80 main, 81-89 hotbar.
  * Crafting table: 0 result, 1-9 grid, 10-36 main, 37-45 hotbar.
  * Furnace: 0 input, 1 fuel, 2 output, 3-29 main, 30-38 hotbar.

  These are in `rsg.worldmodel.SCREEN_PLAYER_SLOTS`. A full read also needs `ScreenState.cursor` to be read. `None` means unread and blocks the full read unless `full_read_requires_cursor=False`.
* **Skills:** propose coordinates with the stamp of an F3-anchored moment and a pixel or CALCULATED provenance. ASSUMED proposals are retired. Propose BED_SPAWN before clicking the bed; the respawn message confirms it.
* **Runner:** construct the WorldModel with the supervisor's `MilestoneLedger` and `WriterKey`, and with `lang=asset_source.lang()` when the jar is configured. Binding closes at the first `update`. In ruleset modes an unbound WorldModel publishes one `RulesetViolationAttempt` alarm, or raises in strict mode. Hand `wm.inventory` and `wm.coords` to `SkillContext`. Pass `wm.digest` to the strategist scheduler as the injected callable. Either drive `GameClock.begin_loading/end_loading` itself or set `drive_loading_clock=True`.

## Core change requests

1. **`ChatLine.key: str | None = None`** (`rsg/core/observation.py`).
   * Why: perception resolves lang keys (M03 spec), but `ChatLine` cannot carry them. The `"lang:<key>"` source convention is a workaround.
   * Proposed code: in `class ChatLine`, add `key: str | None = None  # lang key resolved by perception (e.g. "block.minecraft.set_spawn")`. `ChatKeyResolver.resolve` would check `line.key` first.
2. **Movement facts** (`rsg/core/data/facts_core.yaml`, or M01 `data/facts/`).
   * Why: the dead-reckoning bound uses the fastest movement fact. Today only `boat.water_speed` (8 b/s) exists. With the walking and sprinting facts the bound stays honest when the route avoids boats, and with a fall-speed fact the vertical uncertainty can be bounded too.
   * Proposed entries (status `cited`, source `https://minecraft.wiki/w/Sprinting` / `https://minecraft.wiki/w/Walking` / `https://minecraft.wiki/w/Transportation`):
     * `movement.walk_speed` 4.317 b/s
     * `movement.sprint_speed` 5.612 b/s
     * `movement.sprint_jump_speed` about 7.127 b/s
     * `movement.terminal_fall_speed` 78.4 b/s
3. **Refuse disallowed provenance at `CoordinateBook.propose`** (`rsg/core/ledger.py`).
   * Why: `propose` accepts any provenance, and `WorldView._provenance_guard` checks every entry, including RETIRED ones. One STATE_LOS or SIM proposal in a ruleset run would therefore make every later view raise. The world model works around this by filtering the snapshot.
   * Proposed code: at the top of `CoordinateBook.propose`, add `if not provenance_allowed(self._mode, provenance): raise PrivilegedChannelForbidden(f"coordinate proposal with provenance {provenance.value} in {self._mode.value}")`. Alternatively, skip RETIRED entries in `WorldView._provenance_guard`. The same applies to `MilestoneLedger.record`: store only evidence accepted in the mode.
4. **Document the menu slot-id convention on `ScreenState.slots`** (`rsg/core/observation.py`).
   * Why: the convention is load-bearing between M04 and M06.
   * Proposed code: change the comment to `# 1.16.1 menu slot id (e.g. inventory: 36-44 hotbar, 45 offhand) -> reading`.

5. **`MilestoneLedger.is_writer(key) -> bool`** (`rsg/core/ledger.py`).
   * Why: `bind_supervisor` must verify that the key it is given writes the given ledger. Otherwise anyone holding the WorldModel could bind a fresh ledger with a self-made key and gain phase authority. Core exposes no accessor, so `_is_writer` compares the private `_writer` slot by identity. It prefers a public `is_writer` as soon as one exists.
   * Proposed code: `def is_writer(self, key: object) -> bool: return key is self._writer`.

## Review round 1: what changed

Every reviewer finding was fixed.

| Finding | Change |
|---|---|
| Death and respawn edges not debounced (major) | Confirm frames, alive evidence rules, pending-death expiry, rearm guard. Inventory reads are paused while a death is pending. |
| Chat dedupe on wall time (major) | Dedupe in IGT ticks, plus the repeat-of-active-bed guard in `respawn_point_set`. |
| Message with no position kept the old bed active (major) | The old bed is retired. Late-fix placement added. |
| Expired assumed clock treated as a fact (major) | Two clocks; retire only on the certain clock; `possibly_despawned` and `recoverable="uncertain"` added. |
| Nether freeze on a stale dimension (major) | Freeze needs an F3 dimension at most 60 ticks old. The held dimension goes STALE and decays. |
| `y` extrapolated | `y` held. |
| Crafting-table grid | Grid items are in flight. |
| Single-frame dimension misread | Candidate until a second fix confirms. |
| Death point uncertainty | `position_uncertainty_blocks` added. Old-fix confidence is reduced. A recording cap applies. |
| Milestone clock missing (two findings) | The milestone clock is in the digest. |
| `PhaseSet` never published | Published by `set_phase`. |
| Phase authority went to the first binder | Writer pairing is checked, binding closes at the first update, and an unbound ruleset run raises the alarm. |
| Chat kinds ignored | `watched_chat_kinds`. |
| Jar test missing | `untested_integration` test added. |

Where a fix differs from the reviewer's proposal:

* **Supervisor owner prefix.** The proposed `key.owner.startswith("rsg.supervisor")` check was not added. Anyone can construct `WriterKey("rsg.supervisor")`, so it proves nothing. The writer-identity check plus closing the binding at the first update is strictly stronger.
* **Recording cap.** The cap (`death_max_uncertainty_blocks`, 64) applies to both the last-fix and the dead-reckoned basis. Applying it to dead reckoning alone would have made that basis unreachable by default: at the 0.5 blocks-per-tick bound, any fix older than 100 ticks already has a radius of 50 blocks.

**API changes:**

* `ChatDeduper` now takes ticks.
* `ChatKeyResolver` gained `kinds`.
* `WorldModelConfig.chat_*_s` became `chat_*_ticks`.
* `DeathTracker.set_state` now takes a `PlayerState`.
* `DeathRecord` gained `loaded_ticks_min`, `clock_certain` and `position_uncertainty`.
* The `worldmodel.death_point` extra and the DEATH_POINT attrs gained fields, and `recoverable` may be `"uncertain"`.
* The digest `milestones` and `position` blocks gained fields.
* Tests and other modules' rigs must feed two frames to confirm a death or a respawn (`Rig.die`, `Rig.respawn`).

No other module used the changed names.

## Open questions and limits

* After a single fix (no velocity yet), any dead-reckoned position is LOW_CONFIDENCE, because vertical motion is unknown. In normal play F3 fixes arrive every frame, so this mostly affects the first ticks after a respawn or a long F3 outage.
* Equipping armour by right-clicking it from the hotbar moves it to an armour slot unseen. The hotbar read then commits a decrease of that item until the next full read. The armour extra handles this correctly by dropping its kept read on the HUD armour change.

* Main-inventory slots change unseen only through pickups that spill out of the hotbar. The next full read corrects that. Totals in between can undercount such pickups.
* A Nether portal transit loads the other side for a short time; the research notes cite about 15 s. The model does not add that time to a frozen Nether clock. This is a slight under-count, inside the conservative margin elsewhere. There is no fact for it.
* Chest-content matching attaches contents to the nearest known bank or spare-kit chest within 6 blocks. Two chests that close together can be confused.

## Live S1 change (2026-10-06)

* `DimensionFusion.reaffirm(now)`: an F3 XYZ fix accepted without a jump, a loading screen or a tentative dimension
  change, on a tick whose F3 read lacks the dimension line, restarts the held dimension's age (confidence kept). Over
  snow the overlay reader dropped the dimension line for minutes while XYZ read every frame; the held dimension went
  STALE and the Overworld skills lost their precondition. Test:
  `tests/worldmodel/test_model.py::test_continuous_xyz_keeps_the_held_dimension_current`.
