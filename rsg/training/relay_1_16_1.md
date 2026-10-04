# A synchronous-stepping relay for Minecraft 1.16.1 (design)

Status: design only. The Python side is `rsg/training/relay.py`; both backends there raise `NotConfigured`. Training only (`RunMode.TRAINING`, `Channel.SYNC_STEPPING`). Never load the relay in a ruleset instance: it stops time and exposes state, both banned by `DECLARED_BANS`.

## Why it is needed

Learning a 20 Hz policy needs an environment that waits for the learner. MineRL and MineStudio provide that for 1.16.5 (MCP-Reborn), and MCio for 1.21.3. Nothing does it for 1.16.1, the version this project plays. A large policy (0.5-2B parameters), a teacher query and a DAgger relabel each take longer than one 50 ms tick, so without stepping the data is recorded at the wrong game state.

## What exists today

The rsg-practice mod (`mods/rsg-practice`, PROTOCOL.md section 11) already freezes and steps client and server ticks in lockstep and can snapshot privileged state in the same frozen state (`tick.freeze`, `tick.step`, `tick.step_observe`). `rsg.training.stepping.PracticeTickStepper` wraps it. Input still enters through OS events (PixelBody) and frames through screen capture. That works, but it has three costs the relay removes:

1. OS capture and injection need the window focused and in front, so one machine runs one environment.
2. Frames come from a desktop capture, so their timing is matched by clock sync or the frame tag rather than produced by the step itself.
3. Key events queued while frozen reach the client on the next client tick. That is correct, but it depends on the mod's client-tick gate and is hard to verify from outside.

## Relay design

A Fabric 1.16.1 client mod (separate from rsg-practice, or a component of it) with one loopback socket and one request type, `step`:

```
step {
  actions: [ {keys: {...}, camera: [d_yaw, d_pitch], hotbar, drop, swap_offhand, inventory, cursor: [x, y] | null} ] (1-2 ticks),
  observe: {frame: true, size: [w, h], snapshot: {...state.snapshot args...}}
}
-> {stepped: n, server_tick, client_tick, frame: <raw RGB bytes or PNG>, snapshot: {...}}
```

Per tick k of the request:

1. **Input in-band.** Mixins on `Keyboard`/`Mouse` (key-binding state and cursor delta) apply the tick's action exactly as a physical key or mouse event would. They go through the same `KeyBinding` objects, so vanilla movement, attack cooldown and GUI handling are unchanged. Camera deltas convert to the client's rotation in degrees with no mouse-sensitivity scaling, the same F3 convention as `rsg.core.units`. While a screen is open, the cursor moves to `cursor` and attack and use are the mouse buttons, as for a human.
2. **One client tick, then one server tick.** This reuses the rsg-practice tick controller's lockstep and the vanilla integrated-server task queue, which keeps draining while frozen.
3. After the last tick: **render one frame** with `tickDelta = 1.0`, read the framebuffer back (`glReadPixels` on the main framebuffer, flipped to top-left origin) and downscale to `size` on the render thread.
4. **Snapshot** privileged state in the same frozen state (teacher and scorer only, tagged PRIVILEGED on the Python side).

Correctness rules:

* Exactly N ticks per request. A menu that pauses the integrated server answers `conflict`, as `tick.step` does.
* Inputs persist across ticks only as held keys. Single presses (hotbar, drop, inventory) fire once.
* The frame returned is the one rendered after the last tick, so frame and action are paired by construction.
* View bobbing, FOV effects and the HUD render exactly as in vanilla. Training frames must match ruleset frames (same `ClientSettingsProfile`).
* No world change, command or cheat beyond tick control and input. Scenario setup stays in rsg-practice (`scenario.*`, COMMANDS channel).

## OS-level stepping (rejected as the main path)

Without a mod, the only stop is the pause menu. Esc, or F3+Esc once validation fact V20 holds, stops the integrated server. Resuming for "one tick" means releasing the pause, sleeping about 50 ms and pausing again, which drifts by one or more ticks per step and shows the pause menu in the frame (Esc variant). It is good enough for coarse rollouts at reduced speed and unusable for per-tick action labels. `OsLevelStepper` documents this and stays disabled.

## Python side

* `Relay116Stepper(SyncStepperAdapter)` implements `SyncStepper` (`status`, `freeze`, `unfreeze`, `step`, `step_observe`) plus `step_frames(actions) -> (StepResult, Frame, snapshot)`. Only `TrainingMode.sync_stepper` can construct it, because it needs a SYNC_STEPPING token.
* `SteppedEnv` gains a `frames=` source backed by the relay's readback, so `Transition.frame` comes from the step itself.
* Acceptance (once built): 10,000 single-tick steps with zero tick drift (`server_tick` advances by exactly n each time); frame hash equal to an OS capture of the same frozen frame up to scaling; held keys and camera deltas reproduce the logged F3 position and facing across a scripted 200-tick path.
