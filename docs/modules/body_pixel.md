# M07 body_pixel: implementation notes

Owner paths: `rsg/shell/`, `rsg/bodies/pixel/`, `tests/body_pixel/`.

Tests: `.venv/bin/pytest tests/body_pixel -q` (201 passed, 1 skipped live-window test, about 20 s; `test_safety_regressions.py` covers the review-round-2 fixes). No test touches the window server, the screen or the OS input stream. The end-to-end tests drive a toy client (`rsg.bodies.pixel.testing.FakeClient`). It is the input backend the body injects into, and it renders its frames with the perception modules' synthetic renderers (F3 text, HUD, pause menu, F3+Esc title, inventory, recipe book, title screen). The real `F3Source` (M03) and `ScreenSource` (M04) read those frames, so pause confirmation, F3-driven aiming, GUI geometry and the self-test run through real perception code.

## Public API

| Need | Use |
|---|---|
| The body (registry factory) | `rsg.bodies.pixel:build_pixel_body(settings, ruleset, clock, bus, *, facts=None, machine_id=None, latency=None, aim_gain=None, ...) -> PixelBody` (a `ComposedBody`). The remaining keyword arguments (`sources`, `backend`, `lister`/`window`, `focus_probe`, `grabber`, `hotkey_listener`, `tuning`, `freeze_tuning`, `known_widgets`, `sleep`) are injection points for tests and tools. |
| Kill switch to body lock | `PixelBody.bind_lock(lock)`. The runner calls it after creating `BodyLock(body)`, so the operator hotkey can preempt at OPERATOR priority. |
| FOV in force | `PixelBody.declare_fov(deg)` after the settings procedure switches between `fov_normal` and `fov_alignment`. It feeds aiming and the detector hints. |
| Cheap fresh read | `await PixelBody.observe(channels={F3, SCREEN})` |
| Pause judgement detail | `PixelBody.check_paused()` / `check_running()` return `PauseCheck(confirmed, screen, freeze, reason)`. `last_pause_check` keeps the latest. |
| Self-test | `PixelSelfTest(body, settings, ruleset, pause=pause_controller, publish=bus.publish, aim_store=AimGainStore.from_settings(settings, machine_id), calibrate_aim=False, capture_window_s=1.0).run("title" or "world" or "auto") -> SelfTestReport`; `required_checks(ruleset)`; `selftest_problems(reports, ruleset, facts=None)`; `require_selftest_pass(reports, ruleset, *, facts=None)` raises `RulesetViolation`; `combined_ok(reports, ruleset=None)`; `summarise(reports, ruleset=None, facts=None)` |
| Doctor | `rsg.bodies.pixel.doctor.doctor_checks(settings, live=False, post_test_event=False, machine_id=None) -> list[HealthReport]`; `require_permissions()` raises `NotConfigured` with instructions; `permission_reports()` |
| Aim | `rsg.bodies.pixel.aim`: `screen_aim_deltas`, `look_deltas`, `AimGain`, `AimGainStore` (`<calibration_dir>/<machine>/pixel/aim_gain_<profile key>.json`), `calibrate_aim_gain(turn, read_facing)`, `gain_from_facts` |
| Mirror-client frames (M08) | `rsg.shell.capture:frame_source_from_settings(settings, *, ruleset=None, lister=None, grabber=None, window=None, clock=None, latency=None) -> ScreenCapture` |
| Audio (M08, PixelBody) | `rsg.shell.audio:audio_source_from_settings(settings, *, machine_id=None) -> LoopbackAudioSource` (`@placeholder`) |
| Shell pieces | `rsg.shell.window` (`WindowFinder`, `GameWindow`, `content_geometry`), `rsg.shell.input` (`InputController` incl. `issue_reservation(holder)`, `focus_status()`, `supports_relative_motion`; `Reservation`; `FocusGuard`, `QuartzBackend`, `PynputBackend`, `make_backend(prefer, *, target_pid=None, allow_fallback=True)`), `rsg.shell.keys` (`KeyMap`, `chord_plan`, `PhysicalDenylist`), `rsg.shell.killswitch` (`KillSwitch`), `rsg.shell.pause` (`PauseKeys`, `FrozenFrameConfirmer`, `FreezeTuning` with `min_span_ticks`, `judge_paused`) |
| Reason codes | `pixel.*` (registered in `rsg.bodies.pixel.events`): `focus_lost`, `killed`, `window_changed`, `facing_unknown`, `look_residual`, `not_in_game`, `widget_not_visible`, `recipe_book_closed`, `cannot_close`, `cannot_pause`, `not_paused`, `hold_limit`, `drop_stack_unsafe`, `out_of_frame`, `fov_dynamic`, `screen_not_opened` |
| Events | `shell.input_aborted`, `shell.hold_watchdog`, `shell.input_refused`, `body_pixel.unexpected_pause`, `body_pixel.selftest`, `body_pixel.aim_calibrated`. The kill switch also publishes the core `OperatorKill`. |
| Other helpers | `pixel_capabilities(channels, policy, variants, *, can_turn=True)`; `PixelBody.bind_target_process()`; `PixelView.mark_turned()` / `facing_valid()` / `request_pause(variant)` / `pause_request_active()`; actuator constants `LEAVES_PAUSE_WIDGETS`, `NO_PAUSE_SCREENS`, `FOV_DYNAMIC_LOGICAL` |
| Test helpers | `rsg.shell.fakes` (`RecordingBackend`, `StaticWindowLister`, `StaticFocusProbe`, `CallableGrabber`, `ManualHotkeyListener`, `game_window`); `rsg.bodies.pixel.testing` (`FakeClient` incl. `drift_per_tick`, `SyntheticKit`, `build_fake_rig`, `gain_for`, `FAST_FREEZE`, `FAST_TUNING`) |

### API changes in review round 2

* `rsg.shell.input.reservation_token(holder)` is **removed**: it handed the same module-global object to any caller, so anything able to import `rsg.shell` could forge it. Escape reservations are now issued per controller, once per holder (`InputController.issue_reservation("pause" | "screen_close")`), at body construction; the token is identity-checked.
* `FreezeTuning.min_span_s` is now a read-only property computed from `min_span_ticks` (default 3) and `TICKS_PER_SECOND`; construct with `min_span_ticks=`.
* `require_selftest_pass` / `combined_ok` / `summarise` take the ruleset (and optionally the FactBase) into account; see the self-test section. `pixel_capabilities` gained `can_turn`; `make_backend` gained `allow_fallback`.

## How it works

### Window, capture, geometry

* **Window.** `WindowFinder` requires exactly one on-screen, layer-0 window whose title matches `input.window_title_regex`. It raises `WindowNotFound` or `AmbiguousWindow` (both `Unavailable`) otherwise. In ruleset runs a title carrying `RSG PRACTICE` (the practice mod's announcement) raises `WindowRefused`.
* **Window titles need Screen Recording.** Without it `CGWindowListCopyWindowInfo` returns empty titles, so the doctor checks windows only after that permission.
* **Geometry.**
  * Quartz bounds are points that include the title bar.
  * The content rectangle is the bounds minus the title bar. The bar height is inferred from the profile's declared window size when that is consistent, otherwise `DEFAULT_TITLE_BAR_PT = 28`. Fullscreen has no bar.
  * Frame pixels map to screen points through `WindowGeometry.frame_to_screen` (divide by the backing scale: 2 on Retina).
  * `GameWindow.verify()` re-lists windows every `verify_every` grabs (20). A window that only MOVED (same id, same pixel size) is adopted: clicks and focus follow it, and the frame is flagged `shell.relocated`. A closed or resized window raises `GeometryChanged`.
  * `PixelBody.capture()` / `observe()` then degrade to an observation in which every channel is UNAVAILABLE (`frame_id=None`), after releasing every key. The body never crashes on a lost window. A practice-mod window (`WindowRefused`) stays a hard error.
* **Capture.** mss grabs the content rectangle on a worker thread. Each frame carries:
  * the id, the monotonic wall time and the IGT tick estimate;
  * the window rectangle and the GUI scale;
  * `meta["shell.capture_ms"]`, `shell.window_id`, `shell.scale` and `shell.size_mismatch`.

  `Layer.SHELL_CAPTURE` is recorded per grab. Meta providers add the body's hints.

### Input safety (`InputController`)

* **One batch per primitive.**
  * The focus check runs BEFORE each batch: the frontmost process is the game's pid, and its frontmost layer-0 window is the verified window id.
  * Lost focus releases every held key and raises `FocusLost`. The actuator maps that to `PrimitiveResult.failure("pixel.focus_lost")`.
  * A focus probe that RAISES (window-server or NSWorkspace error) counts as focus lost everywhere (`InputController.focus_status()`). `release_all`, `enforce_max_hold` and `kill` never raise and only forget a key after trying to release it.
  * The focus check cannot be switched off for real input: `input.require_focus: false` raises `RulesetViolation` in ruleset runs, and in any mode unless the backend is injected (tests, tools).
  * Any exception inside a batch, including cancellation, releases every held key (in reverse press order) and re-raises.
  * Sleeps inside a batch are sliced. Each slice re-checks the kill switch, focus and the max-hold limit.
* **Releasing after focus loss.** Key-ups are NOT posted into the HID stream, because they would reach whichever application has focus now. They go to the game's process only (`QuartzBackend.release_to_target`, `CGEventPostToPid`) or are skipped. `PixelBody.start()` sets the backend's `target_pid` from the located window (`bind_target_process`). GLFW itself releases every key of a window that loses focus.
* **Camera turns need delta fields.** Backends declare `supports_relative_motion`. `PynputBackend.move_relative` raises `NotConfigured` (its moves carry no `kCGMouseEventDeltaX/Y`, so a captured camera would not turn while the body reported success). A body over such a backend advertises `aim_at_screen=False`, and `look`/`turn_counts` raise `NotConfigured`. Ruleset builds never fall back to pynput (`make_backend(allow_fallback=False)`).
* **Max key hold.**
  * Each held key records when it was last asserted. Re-asserting (the 20 Hz `set_keys` path) refreshes it without an event.
  * The watchdog (`run_watchdog`, started by `PixelBody.start`) releases keys nobody re-asserted within `input.max_key_hold_s` and publishes `shell.hold_watchdog`.
  * `move`, `attack` and `use` refuse durations above the limit (`pixel.hold_limit`).
* **Denylist (defence in depth below `InputPolicy`).** `PhysicalDenylist.build(policy, keymap)` refuses individual key presses that would perform a denied input under the CURRENT bindings:
  * the keys bound to chat, command, screenshot, perspective and fullscreen; F1; Enter (sends an open chat line);
  * the denied F3 combinations while F3 is held;
  * Escape without a reservation issued by this controller. Only `PauseKeys` and the actuator's chat-screen close path hold one (issued once each at build time).

  Rebinding chat moves the denial with it. Command (`left.win`/`right.win`) and Enter are refused in EVERY mode (Cmd+Q quits the client; Enter sends an open chat line).
* **Kill.** `InputController.kill()` is thread-safe and runs on the listener thread. It releases everything and refuses all further input in the process (`InputKilled`, then `pixel.killed`). If releasing fails anyway, `KillSwitch` still publishes `OperatorKill`, takes the OPERATOR lease and runs the `on_kill` callbacks; failures on the loop side are logged through a done-callback.
* **Operator pause (hotkeys: Ctrl+Alt+Shift+P = pause / resume toggle, Ctrl+Alt+Shift+K = kill switch).** See docs/ENABLING.md#operator-pause for the operator side (`rsg operator start|pause|resume|status`).
  * The flag is `~/.rsg/operator_pause.json` (`rsg.shell.operator_pause.OperatorPause`, atomic writes, unreadable = paused). `python -m rsg.shell.operator_daemon` toggles it on the hotkey (pynput `GlobalHotKeys` with the kill switch's start-up readiness wait) and sets it on real input during an agent session (a listen-only Quartz event tap; the agent's events carry `SYNTHETIC_EVENT_TAG` in `kCGEventSourceUserData`, set in `QuartzBackend._post`; pynput sessions announce an untagged-injection window in the heartbeat instead).
  * `InputController(operator_gate=...)`: `build_pixel_body` gives the real OS input `OperatorGate.default()` (injected test backends get none unless passed). While the gate is closed, `batch()` releases every held key and waits (cancellable) BEFORE its focus check, so focus is never assumed after a resume; a pause that begins mid-batch aborts it at the next press, motion or sleep slice with `OperatorPaused` (a `FocusLost`, so `pixel.focus_lost`); the input watchdog releases keys held between batches. `PixelBody.capture`/`observe` wait too (the window region would show the operator's screen).
  * `rsg.bodies.pixel.operator.OperatorPauseCoordinator` owns the transitions (runner and live director): it latches the gate, releases everything, freezes the world (oracle tick freeze when the role holds `SYNC_STEPPING`, else Escape at once while the game is frontmost plus `PauseController.pause(OPERATOR)` for the accounting; nothing when the game is not in front), and on resume activates the game (never while paused), resumes what it paused, sets `relock_pending`, re-captures, and only then opens the gate. Its own inputs run inside `OperatorGate.exempt()` (task-local).

### Actuator semantics (`PixelActuator`)

* **Turning.** `look` ABS reads the F3 facing from a fresh frame when the cached one is older than 0.25 s. It turns the shortest way, re-reads, and corrects up to 3 times to within 0.15 degrees (F3 prints 0.1 degrees). The result says `verified`, `turns` and `corrections`. A miscalibrated gain is corrected by the loop (tested with a gain about 12 % off). An F3 facing that cannot be read after a turn is `pixel.facing_unknown` (never an unverified success).
* **Facings are invalidated by turns.** Every relative move stamps `PixelView.turned_wall`. A facing counts only when its frame was CAPTURED (frame wall minus capture time) at least `turn_latency_s` (= `PixelTuning.turn_settle_s`) after the last turn: otherwise it is neither fresh for the actuator nor emitted as `perception.facing` (a detection's world bearing would be off by the whole turn). `_facing()` waits out the latency before refreshing.
* **Aiming at a pixel.** `aim_at_screen` uses `CameraModel` (vertical-FOV perspective, the same model M05 uses) with the FOV in force, the frame size and a facing read after the last turn (refreshed when needed). With the pitch unknown it assumes a level camera and says so (`assumed_level`); it never reuses a stale pitch. It refuses with `pixel.fov_dynamic` while the sprint key or the use button is held: sprinting and a drawn bow always scale the rendered FOV in 1.16.1, which has no FOV Effects option (it arrived in 1.16.2; no `options.fovEffectScale` key in the 1.16.1 jar). Sprinting that continues after the key is released and Speed / Slowness effects are not detectable here; core request 5 removes the problem.
* **The camera only turns in game.** With any screen open, mouse motion moves the cursor instead, so `look`, `aim_at_screen`, `set_keys` (non-empty), `move`, `attack`, `use`, `select_slot`, `drop` and `swap_offhand` refuse with `pixel.not_in_game`.
* **GUI clicks.**
  * `gui_click` and `click_widget` move the real cursor to the centre of `ScreenState.widgets["slot.<id>"]` (or the widget) and click; `shift` holds Shift.
  * Container clicks then park the cursor on `screen.neutral` (M04's request), so the hovered-slot tooltip does not cover the next read.
  * `click_widget` re-checks `InputPolicy.check_widget` with the M04 known-widget set, and refuses `pause_menu.back_to_game` (`InputDenied`): only the PauseController resumes.
  * Every click re-lists the window first (`GameWindow.verify`). A window the operator moved is adopted before the cursor moves; a closed one is `pixel.window_changed` and the cursor does not move; a target or park point outside the content is `pixel.out_of_frame`.
  * `recipe_book_craft(item, count)`: `count` is the number of RESULT ITEMS wanted, not the number of clicks (see "Live-run API notes" below). Never craft-all.
* **Opening and closing screens are verified.** `open_inventory` re-reads the screen (up to `screen_verify_attempts` fresh reads) and fails with `pixel.screen_not_opened` unless the inventory is shown. `close_screen` uses the inventory key for container screens (it closes them in 1.16.1) and Escape only for the chat screen, then fails with `pixel.cannot_close` unless the game view is back.
* **Chords need the game view.** `press_chord` refuses with `pixel.not_in_game` while a screen is open (the client ignores F3 combos there, and pie digits would swap the hovered slot into the hotbar). In game, pie digits 1-9 also select that hotbar slot (1.16.1 fires the hotbar binding too); the result reports `hotbar_slot_selected` so the skill can reselect.
* **Pausing.**
  * `pause` closes a container or the chat first, then presses Esc (or F3+Esc). It also presses from an unread or unknown screen and from options screens, where Escape cannot hurt, and lets the PauseController's pixel confirmation judge: an alarm pause must not depend on perception. It refuses (`pixel.cannot_pause`) only on the title, loading, death and credits screens.
  * Already paused with the requested variant: success. Paused with the OTHER variant (typically the client's own Esc menu after focus loss while F3+Esc is wanted): resume, confirm the game view, and pause with the requested variant, so the accounting names the real variant.
  * `PixelView.request_pause` timestamps every press. A request older than `pause_grace_s` (3 s) no longer explains a pause screen: an IN_GAME reading clears it, and a pause screen with the clock still running is reported as `body_pixel.unexpected_pause`.
  * `resume` presses Esc only when a pause screen is visible on a fresh frame.
  * `pause`, `resume` and `close_screen` always read a fresh frame. A cached screen up to 250 ms old is not good enough for Escape.
* **Drop-stack is refused on macOS** (`pixel.drop_stack_unsafe`). The client's drop-stack modifier there is Command, and Cmd+Q quits.

### Live-run API notes (2026-10-06, real 1.16.1 client)

The overnight run on the real client proved every motor primitive through this body and changed the following
behaviour. Callers (motor, ops tools, tests with `FakeClient`) should rely on it as written here.

* **`recipe_book_craft(item_id, count)`: `count` = result items.** That is what the sim / state bodies and
  `motor.gui.craft(item, n)` mean. A recipe click only moves one set of ingredients into the grid (a server round
  trip); nothing is crafted until the output is taken. Per round the actuator:
  1. clicks `recipe_book.recipe.<item>` and parks the cursor on `screen.neutral` (the hovered recipe button's
     tooltip covers the crafting table's output slot);
  2. re-reads the screen until the craft output slot (slot 0) is non-empty, for up to
     `PixelTuning.recipe_output_wait_s` (1.5 s; a crafting table took longer than 0.5 s live);
  3. shift-clicks the output, which crafts exactly the one batch in the grid into the inventory.

  The batch size is read off the output slot, so rounds stop once `made_seen >= count`: `count=4` sticks is ONE
  round (one batch of 4), and `count=1` stick also crafts a whole batch of 4. One click per item turned 4 sticks into
  16 and ate the planks. `detail`: `clicks`, `taken`, `made_seen`, and `stop` (empty, `"no result in the output slot
  (ingredients missing)"`, or `"output slot unreadable; one batch taken"`). Success means the clicks were made, not
  that the items exist: the caller verifies counts (motor does). On the furnace screen there is no output to take:
  `count` is the number of recipe clicks (one ingredient set each) and `taken` is 0. A closed book is refused with
  `pixel.recipe_book_closed` (motor opens it with `inventory.recipe_book_toggle` first). A recipe button missing from
  the first read after the book opened is re-read up to `screen_verify_attempts` times before
  `pixel.widget_not_visible`.
* **`park_cursor`.** `PixelActuator.park_cursor(screen_state) -> bool` moves the real cursor onto `screen.neutral`
  without clicking (False when the screen has no neutral spot, it lies outside the window, or
  `PixelTuning.park_cursor` is False). The client centres the released cursor when a screen opens; in the 1.16.1
  inventory that is main slot 13 (crafting table: slot 14), whose hover highlight and tooltip made the slot
  unreadable. It is called:
  * by `open_inventory` after the screen is verified (`detail["parked"]`);
  * by `PixelBody.capture()` on the first capture of any container screen the CLIENT opened (a block use: crafting
    table, furnace, chest). `PixelView.cursor_centred` marks a cursor the client centred and the body has not moved;
    after parking, `capture()` captures again, so the observation returned is the parked one;
  * after every container click (`gui_click`, the recipe clicks and the output take), inside the same input batch.

  `PixelTuning.park_cursor=False` switches all of it off (tools that want to see the hover state).
* **Capture after render: `key_settle_s`, `turn_settle_s`.** A frame captured too soon after input shows the state
  before it (live: the HUD kept the old selected slot for up to ~70 ms after a hotbar tap; an inventory read right
  after a click showed the pre-click slot; the first capture ~10 ms after a mouse move read the pre-turn F3 facing,
  so `look_to` "converged" on stale reads). The body therefore records when it last sent input and delays the next
  grab:
  * `PixelView.mark_turned()` (every relative mouse move) with `PixelView.turn_latency_s` =
    `PixelTuning.turn_settle_s` (0.08 s);
  * `PixelView.mark_input()` (every tapped key through `_tap_logical`: hotbar selection, inventory, drop,
    swap-offhand; and every GUI click) with `PixelView.input_latency_s` = `PixelTuning.key_settle_s` (0.1 s);
  * `PixelView.render_ready_at()` is the latest of `turned_wall + turn_latency_s` and `input_wall + input_latency_s`;
    `PixelBody.capture()` and `observe()` sleep until then before grabbing. The wait is at most 0.1 s and only right
    after input; captures with no recent input are not delayed.

  Tools that grab frames themselves (ops scripts, the self-test's own probes) bypass this wait and must sleep
  `key_settle_s` / `turn_settle_s` after their input. `FAST_TUNING` (tests) sets both to 0.
* **`relock_pending` and the +1/-1 relock primer.** The client swallows the first mouse-motion event after it
  (re)locks the cursor (`Mouse.lockCursor` sets `hasResolutionChanged`, and `onCursorPos` only re-bases on the next
  event). Live, every turn right after a pause/resume and the first turn of a session was lost whole.
  `PixelActuator.relock_pending` is True at construction and is set again by `open_inventory`, `close_screen`,
  `pause`, `resume`, `note_cursor_released()` (which `PixelBody` calls on every capture whose screen is not
  `IN_GAME`), so any screen in between counts. The next `turn_counts` (every `look`, `aim_at_screen` and the aim
  calibration) first sends `move_relative(+1, 0)`, sleeps `PixelTuning.relock_primer_gap_s` (0.025 s), sends
  `move_relative(-1, 0)`, sleeps again, clears the flag, and then sends the real counts in the same batch. The pair
  is absorbed by the client's re-base; at worst it nets one count of yaw, which closed-loop `look` corrects.
  Calibration code that reads the facing before and after a `turn_counts` call can rely on the primer netting zero.

### Pause confirmation (`shell/pause.py`)

A pause is confirmed only when BOTH hold:

1. The SCREEN reading shows the expected pause screen: `PAUSE_MENU` for the Esc menu, `PAUSE_F3ESC` for F3+Esc.
2. The frozen-frame test passes. It takes 3 or more frames and keeps grabbing until they span at least `min_span_ticks` = 3 game ticks (0.15 s, from `TICKS_PER_SECOND`; bounded by `max_sample_frames`), so it decides however fast the capture is. It compares 4x4-block luminance, and masks the F3 column and HUD rectangles. Without rectangles it masks any F3-ink-coloured block instead. No block may change by more than 10 grey levels in more than 0.2 % of the unmasked view.

A menu over a running world (open to LAN, multiplayer) is NOT a pause. A static scene with no menu is NOT a pause. Running is confirmed by `IN_GAME`. Without a frame (window gone or changed) `check_paused` / `check_running` answer "not confirmed" (`reason` starts with `no frame:`) after releasing every key, so `confirm_paused` always returns a bool.

### Self-test (`bodies/pixel/selftest.py`)

There are two phases: `title` before world load, `world` after.

| Check | Phase | Required | What passes |
|---|---|---|---|
| `window` | both | yes | One game window, and the frame size equals the profile's `window_width x window_height` |
| `font_atlas` | both | yes | The font page loads from the jar and covers the F3 characters (`NOT_CONFIGURED` without a jar) |
| `settings` | title (or the world phase through the Esc menu, pause tier) | yes | M04's `settings_plan` navigated with `click_widget`; `SettingsVerification.ok` |
| `f3_read` | world | yes | A live frame parses to position, facing and dimension |
| `aim_gain` | world | yes | A calibrated gain exists, or `calibrate_aim=True` calibrates and saves one now |
| `input_latency` | world | yes | N mouse counts change the F3 facing (end-to-end latency in `metrics.latency_ms`). The opposite counts return it to the start reading (the F3 round trip). |
| `capture_rate` | world | realtime tier (advisory in the pause tier) | About 1 s (`capture_window_s`) of back-to-back grabs reaches `MIN_CAPTURE_FPS` = 20 |
| `pause_freeze` | world | pause tier only | `PauseController.self_test()` with the chosen variant, plus a longer sample while paused: pause screen shown, world frozen, and the F3 position read at the start and the end of the sample, BOTH inside the pause, unchanged. Behind the Esc menu F3 is unreadable: the frames decide and `position_unchanged` is None. |

**The start gate derives what must pass from the ruleset, never from the reports** (`selftest_problems`):

* every check in `required_checks(ruleset)` = `BASE_REQUIRED_CHECKS` (window, font_atlas, settings, f3_read, aim_gain, input_latency) plus `pause_freeze` in the pause tier or `capture_rate` in the realtime tier, passed in some report;
* every report made under the run's timing tier (a realtime report, where the pause check is skipped, cannot open a pause-tier run);
* at least one world-phase report (a title-only report never opens a run);
* in the pause tier, the passing pause check made with a variant `pause_variants_for(ruleset, facts)` allows. Pass the run's FactBase as `facts=` once V20 is validated; without it only the Esc menu is accepted.

`require_selftest_pass` raises `RulesetViolation` listing the problems in both ruleset tiers, and is a no-op outside ruleset runs. `combined_ok(reports)` without a ruleset only summarises what the given reports marked required.

### Capabilities

| Capability | Value |
|---|---|
| `kind` | `PIXEL` |
| `has_frames`, `real_cursor_gui`, `recipe_book` | True |
| `aim_at_screen` | True with a backend that can turn a captured camera (Quartz); False otherwise |
| `exact_ticks`, `sync_stepping` | False |
| `pause_variants` | `{ESC_MENU}`, plus `F3_ESC` once `validation.pause_frame_f3esc` is validated, and also in VALIDATION mode (deviation: V20 itself is measured there). Empty in the realtime tier (`can_pause=False`). |
| `chords` | Every `Chord` except the pause chords, and except the policy's denied chords when it enforces (`F3_C` stays when the ruleset declares `f3c_clipboard`) |

### Frame hints (requests from M04 / M05)

`PixelView.frame_meta()` goes into every frame:

* `cursor_px`, only while a GUI screen holds the released cursor. The client centres the cursor when a screen opens; the body tracks it after every move.
* `perception.fov_deg`, from the body's declared FOV, never assumed.
* `perception.facing`, `perception.position` and `perception.dimension`, from the previous frame's F3 (one frame of lag). The facing is left out after a turn until a frame captured after the turn was read; the position is left out while movement keys (forward, back, left, right, jump) are held.
* `perception.sneaking`, from the held sneak key.
* `perception.debug_screen`, from F3 visibility.
* `perception.scene_visible`: in game or F3+Esc.
* `perception.hitboxes_on`, toggled with F3+B when its initial state is known.
* `perception.exclude_rects`: the HUD strip, plus both F3 columns only while the F3 state is unknown (the detectors measure the F3 line boxes in each frame; `PixelView.hint_exclusion_rects`). The freeze test still ignores both F3 columns (`PixelView.exclusion_rects`).

Detector colour calibration loads from `<calibration_dir>/<machine>/pixel/colours.json` when present (`ColourBook.from_mapping` format).

## Untested until enabled (marked `@untested` / `@placeholder`)

* `QuartzWindowLister`, `QuartzFocusProbe` and `QuartzBackend` (including `CGEventPostToPid` releases), `PynputBackend`, `MssGrabber`, `PynputHotkeyListener`, `quartz_event_probe`. They need macOS with Screen Recording and Accessibility granted, and a running 1.16.1 client.
* `LoopbackAudioSource._open` (sounddevice and a loopback device; `@placeholder` class, UNAVAILABLE until `audio.enabled` and `audio.device` are set and the stream opens).
* `tests/body_pixel/test_live_window.py` (`untested_integration`, `RSG_LIVE_PIXEL=1`): doctor, capture and the world-phase self-test against a live client in VALIDATION mode.

The real permission probes (`CGPreflightScreenCaptureAccess`, `AXIsProcessTrusted`) are side-effect free. One test calls them and asserts only that they return reports.

## Calibration and validation needed (practice mod / M20)

1. **Aim gain** per machine and profile: `rsg selftest --calibrate-aim`, which is `PixelSelfTest(calibrate_aim=True)`. Linearity is checked (residual at most 0.3 degrees) to catch mouse acceleration.
2. **Injected relative motion.** Whether a captured GLFW cursor on macOS reads the `kCGMouseEventDeltaX/Y` fields of injected events 1:1 is unverified. The calibration absorbs any constant scale; non-linearity fails it.
3. **FreezeTuning thresholds** (10 grey levels, 0.2 %, 3 frames over 3 ticks) need measuring against real capture noise, water and lava animation, and clouds. Validation scenario V20 measures freezes for both variants.
4. **F3 and HUD exclusion rectangles** are conservative defaults (24 and 18 lines). The F3 line counts could come from M03's band reader.
5. **Title-bar height** on macOS versions other than the one assumed (28 pt).
6. **Pie-chart digits.** The `pie+N` chords press the digit keys. In 1.16.1 these also select hotbar slots (`Keyboard.onKey` handles the pie digit and the hotbar binding still fires); `press_chord` reports `hotbar_slot_selected`, and skills should reselect the slot after a pie-chart walk. Verify on the practice mod.
8. **Capture rate** on the target machine (`capture_rate` check; 20+ fps required in the realtime tier).
7. **Escape on the death screen** is never pressed: death is handled with `click_widget("death.respawn")`.

## Requests to other modules

* **M22 runner.**
  * After `BodyLock(body)`, call `body.bind_lock(lock)` and subscribe to `OperatorKill` to end the run.
  * Run `PixelSelfTest(...).run("title")` before world load and `run("world")` after it, then `require_selftest_pass([title, world], ruleset, facts=factbase)`.
  * Call `rsg.bodies.pixel.doctor.doctor_checks(settings, machine_id=...)` from `rsg doctor`.
  * Wire `rsg selftest --calibrate-aim` to `PixelSelfTest(calibrate_aim=True, aim_store=AimGainStore.from_settings(settings, machine_id))`.
  * Pass the run's `LatencyMonitor` as `latency=`.
* **M13 / M15 (FOV 30 alignment).** Switching the FOV option is a slider drag on the options screen, which is not a Body primitive. Until one exists (see core request 3), the runner or supervisor switches the FOV through the settings screens and calls `PixelBody.declare_fov`.
* **M06 worldmodel / M16 supervisor.** `body_pixel.unexpected_pause` means the client paused itself (focus loss; the profile keeps `pause_on_lost_focus`). Resume through the PauseController once focus is back (see core request 2).

## Core change requests

1. **Mouse-sensitivity facts** (`rsg/core/data/facts_core.yaml`).
   * *Why:* the provisional aim gain (`gain_from_facts`) needs the client's mouse curve, and the rule is that game numbers come from FactBase. Without these facts aiming needs a calibrated gain, which is the fail-closed path in use today.
   * *Proposal:*

   ```yaml
     - id: client.mouse.turn_degrees_per_unit
       title: Camera rotation per mouse-turn unit (Entity.turn scale) in 1.16.1
       value: 0.15
       unit: degrees
       version: "1.16.1"
       source_url: https://minecraft.wiki/w/Options#Controls
       status: untested
       notes: Per-count rotation = (sensitivity * 0.6 + 0.2)^3 * 8 * 0.15 degrees; verified by the pixel aim calibration.
     - id: client.mouse.sensitivity_curve
       title: Mouse sensitivity curve coefficients in 1.16.1 (rotation unit = (s * scale + offset)^power * multiplier)
       value: {scale: 0.6, offset: 0.2, power: 3, multiplier: 8.0}
       version: "1.16.1"
       source_url: https://minecraft.wiki/w/Options#Controls
       status: untested
   ```

2. **External pauses** (`rsg/core/clock.py`).
   * *Why:* with `pause_on_lost_focus: true` the client pauses itself when focus leaves. The world is then frozen, but `GameClock` keeps integrating IGT, and only the PauseController may change the paused state.
   * *Proposal:* add `PauseController.adopt_external_pause(reason: PauseReason = PauseReason.OPERATOR) -> None`. When `confirm_paused()` holds, it marks the clock paused and opens an accountant record with variant `ESC_MENU`, so the supervisor can account for the pause and resume normally.
3. **Option changes as a primitive** (`rsg/core/body.py`, optional).
   * *Proposal:* `Actuator.set_option(widget_id: str, value: float | str) -> PrimitiveResult` for slider and cycle buttons on option screens (FOV 70 and 30). The PixelBody would drag the slider through `ScreenState` geometry and verify with M04's `SettingsChecker`.
   * *Status (FOV):* done without a new primitive: `click_widget("options.fov.<value>")` clicks the slider at that value's position inside `options.fov` (`rsg.perception.gui.sliders`), and `rsg.motor.primitives.settings.set_fov` verifies it from the slider label (`ScreenState.values`).
4. **Document `Frame.meta["cursor_px"]`** in the `Frame` docstring as frame pixels set by pixel bodies after every cursor move (the same request as M04). This module sets it.
5. **Static FOV is declared and verified** (`rsg/core/config.py` `ClientSettingsProfile`, and M04's settings plan / `SettingsChecker`).
   * *Why:* in 1.16.1 the rendered FOV is the FOV option times the player's FOV modifier (sprint about x1.15, bow draw down to about x0.85, Speed / Slowness; clamped to 0.1-1.5, x60/70 under water). 1.16.1 has NO FOV Effects slider (`options.fovEffectScale` arrived in 1.16.2), so the modifier cannot be turned off; it closes half the remaining gap per tick and freezes while paused (stop sprinting about 7 ticks before an alignment pause). View bobbing offsets the camera (`view_bobbing: false` in both client profiles, written and verified since 2026-10-06). `aim_at_screen` and the detector's camera model assume the option IS the rendered FOV. Today the body only refuses screen aiming while sprint / use are held (`pixel.fov_dynamic`), which misses continued sprinting and potion effects.
   * *Status:* `view_bobbing` is in `ClientSettingsProfile` and verified by `SettingsChecker`; a `fov_effects` field is impossible in 1.16.1, so `pixel.fov_dynamic` stays.
6. **Import boundary for the shell** (`tests/core/test_import_boundaries.py`).
   * *Why:* agent-layer code must not reach OS input directly. Escape reservations are now per-controller capabilities, but nothing stops a skill from importing `rsg.shell.input` and building its own `InputController` around a backend.
   * *Proposal:* add `"rsg.shell"` to the banned tuples of `rsg.skills`, `rsg.motor`, `rsg.gates` and `rsg.worldmodel` in `FORBIDDEN_EDGES`.

## Live S1 changes (2026-10-06, rsg.live segment harness)

* `PixelBody.auto_resume_unexpected` (default off): a pause screen while the clock runs and no pause request is active is
  resumed after `auto_resume_delay_s` (0.6 s) once re-observed; `auto_resumes` counts them. The live director turns it
  on. Cause: under CPU load an aim-check F3+Esc pause sometimes took effect after its confirmation had given up, and the
  world stayed frozen behind the controller (S1 attempt 1: minutes). Test: `test_safety_regressions.py`.
* `BodyFactView` / `body_fact_view`: the detector sources get the run's fact base plus the motor's cited player numbers
  it lacks (`player.eye_height` 1.62, `player.sneak_eye_height` 1.27, width, height). Without them every classical hazard
  reading had no ground distances, so the motor could not verify lava-free columns (flammable placements and break lava
  checks refused). Perception accepts the motor id `player.sneak_eye_height` as an alias.
* The director declares F3+B hitboxes off (`view.hitboxes_on = False`) when the first capture shows no hitbox line
  pattern: the classical hitbox extractor (~120 ms of ~250 ms per 2880x1744 capture) is then skipped.
* `rsg/shell/pause.py judge_paused`: with the F3+Esc pause screen read, a per-pair changed fraction of at most
  `ANIMATED_TEXTURE_MAX_FRACTION` (0.08) counts as frozen. Water, lava and seagrass keep animating behind the pause
  screen; a river in view changed ~3% of the frame between paused frames and every think pause failed "the world moves"
  (S1 attempt 9). The Esc menu keeps the strict test (a menu over a running LAN world stays refused). Test:
  `tests/body_pixel/test_pause.py::test_animated_water_behind_the_pause_screen_still_counts_as_paused`.
