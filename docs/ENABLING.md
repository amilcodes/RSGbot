# Enabling external dependencies

Everything that needs something you must supply is built in place. Until you enable it, it raises `NotConfigured` (naming the config key, the env var and the section below) or reports an explicit UNAVAILABLE status. Nothing fabricates observations, plans or successes.

`rsg doctor` (runner module) walks this list (`rsg.core.config.ENABLEMENT`) and reports each item.

**Live attempts default to the Commander** (`rsg.live run` / `rsg segment run` without `--arbiter` run `--arbiter commander`, docs/COMMANDER.md; DECISIONS 2026-10-08 00:50 [cleanup]; docs/ARCHITECTURE.md 0.2 lists the policies). What follows describes the runner stack's own defaults (`rsg run`, and `--arbiter llm`, the legacy comparison arm).

**Claude is the default top level of the runner stack.** With no model settings at all, a run uses Claude through your Claude Code login (Max plan, no API key) in three roles: the strategist (`claude-opus-5-5`, effort `high`, `models.strategist_provider: claude_code`), the skill picker at every decision (`models.arbiter: llm`, `claude-sonnet-5-5`, fed the current frame and the spotter's targets) and the vision spotter (`vision.*`), which looks at the frozen frame and selects targets. Code executes the skills, enforces gates, invariants and reflexes, and verifies outcomes. The coded scheduler and the scripted fallbacks decide only when a model errs, times out or hits the plan's usage limit (after a usage limit, for the rest of the attempt). Set up the login once ([Claude Code](#claude-code)); without it every role reports NOT_CONFIGURED and the coded stack runs alone. The coded arm stays available for comparison: `models.arbiter: coded` and `models.knowledge_mode: none` (live segments: `--arbiter coded --knowledge none`).

Configuration goes in `rsg.yaml` at the project root (copy `rsg.example.yaml`), or in the file named by `RSG_CONFIG`. Any field can be overridden from the environment as `RSG__SECTION__FIELD=value`. **Secrets never go in `rsg.yaml`.** The file holds only the names of the environment variables that contain them, and loading a YAML file with a key-like value fails.

| Component | Config key | Env var | Blocks until set |
|---|---|---|---|
| [Client jar](#client-jar) | `paths.client_jar_path` | `RSG__PATHS__CLIENT_JAR_PATH` | all pixel perception; jar-backed loot calculators |
| [Game directory](#game-directory) | `paths.minecraft_dir` | `RSG__PATHS__MINECRAFT_DIR` | every ruleset run (the process guards need it) |
| [OS permissions](#os-permissions) | none | none | PixelBody capture and input |
| [Anthropic strategist](#anthropic) | `models.anthropic_model` | `ANTHROPIC_API_KEY` | strategist (the supervisor falls back to scripted fallbacks) |
| [Claude Code (default)](#claude-code) | `models.strategist_provider: claude_code` (default), `models.claude_code_model` | none (uses `claude auth login`) | the default Claude strategist, skill picker and vision spotter through your Claude subscription |
| [OpenAI / GPT-6 Astra](#openai-astra) | `models.openai_model` | `OPENAI_API_KEY` | Astra strategist |
| [LLM arbiter (default)](#llm-arbiter) | `models.arbiter: llm` (default), `models.llm_arbiter.*` | that of the provider (none for `claude_code`) | the Claude skill picker (the coded scheduler is its fallback and the comparison arm) |
| [Vision spotter (default)](#vision) | `vision.*` | that of the provider (none for `claude_code`) | Claude looking at the frame: spotter targets and the frame in every skill pick |
| [TypeSafe Jev](#typesafe-jev) | `models.jev_endpoint` | `TYPESAFE_API_KEY` | JevArbiter (the coded scheduler stays the default) |
| [OpenJev / DiffusionGemma](#openjev) | `models.openjev_base_url` | none | OpenJevArbiter |
| [Detector](#detector) | `models.detector_weights_path`, `models.detector_class_map_path` | `RSG__MODELS__DETECTOR_WEIGHTS_PATH` | learned detections (classical CV still runs) |
| [VPT / realtime policy](#vpt-policy) | `models.vpt_weights_path`, `models.policy_weights_path`, `models.idm_weights_path` | none | Track B learned policy and training |
| [Mineflayer bridge](#mineflayer-bridge) | `bridge.*` | none | StateBody, HybridBody, teacher, validation |
| [Local 1.16.1 server](#local-server) | `bridge.server_jar_path`, `bridge.server_dir` | `RSG_RCON_PASSWORD` | rehearsal, teacher data, validation world |
| [Evaluator mods](#evaluator-mods) | `eval.speedrunigt_records_dir`, `eval.state_output_path` | none | official IGT and live world state in the evaluator |
| [Game data corpora](#game-data) | `paths.mc_data_dir`, `paths.mcmeta_dir` | none | fact importers (offline) |
| [Audio](#audio) | `audio.enabled`, `audio.device` | none | the optional audio channel |
| [ML runtimes](#ml-runtimes) | none | none | anything marked `@untested` that imports torch or onnxruntime |

<a id="client-jar"></a>
## Client jar (`paths.client_jar_path`)

Point this at **your own** Minecraft Java 1.16.1 client jar, typically `~/.minecraft/versions/1.16.1/1.16.1.jar`, or the equivalent inside a MultiMC / Prism instance. The jar is read at run time and never copied into this repository:

* `assets/minecraft/textures/font/ascii.png` and the glyph widths, for F3, chat, subtitle and count OCR;
* item and block textures, for hotbar, inventory and container icons;
* `assets/minecraft/lang/en_us.json`, for subtitle, death-message and "Respawn point set" strings, so nothing relies on recalled text;
* `data/minecraft/loot_tables/**` and `data/minecraft/recipes/**`, the 1.16.1 data pack, for loot and recipe calculators.

`rsg doctor` checks that the jar exists, that `version.json` says `1.16.1`, and that the font page and `en_us.json` are present. A jar from another version raises `AssetVersionMismatch`. Tests never need the jar: they use `SyntheticAssetSource`.

<a id="game-directory"></a>
## Game directory and client profile (`paths.minecraft_dir`)

This is the game directory of the 1.16.1 instance the agent will play. In a ruleset run it becomes a **forbidden root** for the agent process: the filesystem audit guard refuses any read of saves, logs, options.txt or mod output, and allow-lists only the client jar. A ruleset run refuses to start without it.

Set up the client profile before the run (runner practice). The shell verifies these settings **through the options screens (pixels)**, never by reading files:

* language `en_us`, difficulty Easy, F3 open, subtitles ON, brightness / gamma 5.0 (set in options.txt before launch, as runners do), entity distance 500%, auto-jump OFF;
* FOV 70 for play (alignment and sweeps switch to 30 through the options screen), raw input ON;
* GUI scale 2 at 1280x720 windowed (or whatever you declare in `client`). Calibration is keyed by these settings;
* render distance: declare it in `client.render_distance`, because the entity-counter and pie-chart thresholds depend on it;
* `pause_on_lost_focus` ON (F3+P is never pressed);
* non-default key bindings go in `client.key_bindings`.

For evaluation only, the instance may also carry the evaluator mods (see [Evaluator mods](#evaluator-mods)). No mod may expose state to the agent.

<a id="os-permissions"></a>
## OS permissions (macOS)

Grant **Screen Recording** (frame capture via mss/Quartz) and **Accessibility** (keyboard and mouse injection via Quartz/pynput) to the terminal or Python executable that runs `rsg`: System Settings, then Privacy & Security. `rsg doctor` checks both (`CGPreflightScreenCaptureAccess`, `AXIsProcessTrusted`) and runs one test capture and one no-op key event. The operator kill-switch hotkey (`input.kill_switch_hotkey`, default ctrl+alt+shift+K) also needs Accessibility.

<a id="operator-pause"></a>
## Operator pause (sharing the Mac with a live run)

| Hotkey | What it does |
|---|---|
| **Ctrl+Alt+Shift+P** | Pause / resume the agent (toggle). Held keys are released at once, no input is sent while paused, Minecraft is never brought to the front while paused, and an attempt does not start while paused. On resume the run re-activates Minecraft, unpauses the world, re-primes the mouse, takes a fresh capture and continues the same attempt. |
| **Ctrl+Alt+Shift+K** | The kill switch: stops all agent input for the rest of the process (handled by the agent process; nothing resumes it). |

Start the hotkey daemon once per login session: `rsg operator start` (it opens a Terminal window, without stealing focus, running `python -m rsg.shell.operator_daemon`; Terminal holds Input Monitoring). `rsg operator stop` ends it. One instance per user (lock `~/.rsg/operator_daemon.pid`). A macOS notification (`osascript display notification`) shows every change.

While an agent session is active (its heartbeat `~/.rsg/agent_session.json` is younger than 5 s), any **real** keyboard or mouse input also pauses it (reason `user_input`): a key or modifier press, a click, the scroll wheel, or a mouse movement of more than 6 points within a second. The agent's own events carry a tag in `kCGEventSourceUserData` and are ignored. After a hotkey resume, input is ignored for 2 s. `--no-auto-pause` keeps the hotkey only.

Without the daemon: `rsg operator pause`, `rsg operator resume`, `rsg operator status` (the flag is `~/.rsg/operator_pause.json`; `RSG_OPERATOR_DIR` moves the directory). The ops toolbox refuses `activate` and `launcher.py open` while paused.

How the world is frozen: a live segment attempt runs as VALIDATION / VALIDATOR, which is not granted `SYNC_STEPPING` (tick control is TRAINING only), so the practice oracle's tick freeze is not used there (the attempt records why). The in-game pause is pressed instead, but only while Minecraft is still frontmost. With `pauseOnLostFocus:false` in the practice profile, a pause that starts after you already switched apps cannot freeze the world: input stops, and the IGT the world ran meanwhile is not charged to the attempt's IGT budget. Press the hotkey **before** switching apps to get a frozen world. Paused wall time is excluded from the wall budget, the frozen-world watchdog does not run while paused, and the Terminal job timeout of `rsg segment run` is extended by the pause.

<a id="anthropic"></a>
## Anthropic strategist

`export ANTHROPIC_API_KEY=...` (or log in with `ant auth login`; the SDK picks up the active profile). The default model is `claude-opus-5-5` with adaptive thinking (`models.anthropic_effort`, default `high`). Select it with `models.strategist_provider: anthropic` (the default provider is `claude_code`). The client is written against the `anthropic` Python SDK 1.x (installed). Live calls are untested until you enable the key. Without the key, the strategist reports UNAVAILABLE and the supervisor runs deadlines and fallbacks alone.

<a id="claude-code"></a>
## Claude Code: the default strategist, skill picker and vision provider (subscription login, no API key)

Runs Claude on your Claude Pro/Max subscription through the Claude Code CLI instead of an API key. This is the default provider (`models.strategist_provider: claude_code`); the skill picker (`models.llm_arbiter.provider`) and the vision spotter (`vision.provider`) use it too unless set otherwise.

1. Install Claude Code (`claude` on PATH; on this machine `/opt/homebrew/bin/claude`) and run `claude auth login` with your claude.ai account. `claude auth status` must print `"loggedIn": true` (`authMethod` `claude.ai` means subscription billing).
2. Install the official Agent SDK into the venv: `.venv/bin/pip install claude-agent-sdk`. It drives the CLI and serves the calculator tools in-process.
3. Nothing to select (`models.strategist_provider: claude_code` is the default). Optional: `models.claude_code_model` (default `claude-opus-5-5`; `claude-fable-5-1` and `claude-sonnet-5-5` also work), `models.claude_code_effort` (default `high`), `models.claude_code_cli_path` (default: `claude` on PATH, then the SDK's bundled CLI), `models.claude_code_timeout_s` (default 90 s per attempt) and `models.claude_code_max_retries` (default 1). From the environment: `RSG__MODELS__STRATEGIST_PROVIDER=claude_code`.

How each call runs (`rsg.llm.claude_code_client.ClaudeCodeClient`): one fresh headless CLI session per call with no session saved to disk, no settings, hooks, CLAUDE.md, skills or auto-memory loaded, an empty temp working directory, and no built-in tools (no file, shell or web access). The only tools are the strategist calculators (`mcp__rsg__*`) and the Directive schema is enforced as structured output. `ANTHROPIC_API_KEY` is blanked for the CLI so the login is used (the per-call log records `api_key_source: none` when it is).

Accounting: tokens are metered per round as usual, and cost is recorded as $0 because subscription calls have no per-token charge. The CLI's API-equivalent estimate, durations, turns and the plan's rate-limit status (five-hour and weekly utilization) are kept per call in `ClaudeCodeClient.call_log` and logged on `rsg.llm.claude_code`. Calls count against your plan's usage limits. When a limit is hit, the call fails as UNAVAILABLE (429): the attempt's shared `rsg.llm.limits.UsageLimitLatch` trips (event `llm.usage_limit`, recorded as `usage_limit` in the attempt row), and every model role (strategist, skill picker, vision spotter) uses its coded fallback for the rest of the attempt. Nothing is retried in a loop.

Strategist cadence (`models.strategist_cadence`): in the pause tier the strategist thinks with the world paused between decision cycles at startup, every phase change, deadline, fallback, death, invariant, stall, alarm (`on_alarm`; one call per alarm episode, `alarm_cooldown_s` 60), failed skill (`on_failure`) and every `every_n_decisions` (default 10) decisions. The 10-30 s period timer (`period_s`) runs in the pause tier only with `periodic_in_pause_tier: true` (default off since 2026-10-06; the realtime tier always has it). Each call's budget inside a think pause is `pause_budget_s` (default 100 s; Opus at high effort needs tens of seconds). Every call is logged (`rsg.strategist` log line and an `llm.model_call` event with model, latency, tokens, the directive and its rationale).

Latency: a call starts a CLI process (about 1 to 3 s) and then thinks, so it rarely fits the 3 to 5 s realtime call budget. Use it in the pause tier with a think-pause budget (`models.strategist_cadence.pause_budget_s`, i.e. `SchedulerConfig.pause_tier_call_budget_s`, up to 120 s). Without the SDK, the CLI or a login, the client raises NotConfigured and the strategist reports UNAVAILABLE. This path is for your own local runs on your own login. Anthropic does not allow third-party products to offer claude.ai login or subscription rate limits to their users without approval, so do not ship it to other people.

<a id="openai-astra"></a>
## OpenAI / GPT-6 Astra strategist

Set `models.openai_model` to the GPT-6 Astra model id once you have access, `export OPENAI_API_KEY=...`, and optionally `models.openai_base_url`. Select it with `models.strategist_provider: openai`. The client raises NotConfigured until both are present.

<a id="typesafe-jev"></a>
## TypeSafe Jev (hosted arbiter, optional)

Set `models.jev_endpoint` and `models.jev_model`, `export TYPESAFE_API_KEY=...`, and select `models.arbiter: jev`. Jev is text-only, takes 70-500 ms per call and flips about 10% of decisions on identical input. It is used only in the tactic-arbiter slot over gated options, never at the motor base. The coded scheduler stays the default and the fallback. `rsg doctor` times one round trip.

<a id="openjev"></a>
## OpenJev / DiffusionGemma (self-hosted arbiter, optional)

Run an OpenJev-compatible server (DiffusionGemma-26B-A4B as a Jev-style chooser; about 24 GB VRAM at reduced precision, or about 50 GB in the MCJev configuration). Set `models.openjev_base_url` and `models.openjev_model`, and select `models.arbiter: openjev`.

<a id="llm-arbiter"></a>
## LLM arbiter (the runner stack's default skill picker, pause tier; the `llm` comparison arm)

`models.arbiter: llm` (the default) makes Claude choose the skill at every arbiter decision (`rsg.arbiter.llm_arbiter.LlmArbiter`). In the pause tier the executive pauses the world while it thinks. The model sees a compact stable-first text state (goal, the current phase card, phase, milestones, places, the directive, the inventory, the gated options with keys, ids, params and short descriptions, recent choices, the current readings), the current in-game frame downscaled to `vision.frame_width` (`models.llm_arbiter.include_frame`, default on; a pause or GUI screen never replaces it) and the vision spotter's latest targets (SCREEN block), and must answer `{"choice": "aK", "rationale": "..."}` with one of the offered keys. `models.arbiter: coded` is the comparison arm.

1. Pick a provider: `models.llm_arbiter.provider` (default: `models.strategist_provider`). `claude_code` runs the calls through your Claude Code login with no API key (set it up as in [Claude Code strategist](#claude-code)); `anthropic` and `openai` use their keys. Other providers can be added from code with `rsg.arbiter.register_llm_provider(name, factory)` or passed to `build_arbiter(..., llm_client=...)`.
2. Optional: `models.llm_arbiter.model` (default `claude-sonnet-5-5`, the fast picker; `claude-opus-5-5` for the strongest picks; null: the provider's own model setting; a `claude-*` id is ignored for a non-Claude provider), `effort` (default `low`), `timeout_s` (default 30), `consult_on` (default `[every]`; also `ambiguous`, `after_failure`, `alarm`, in any combination) and `ambiguity_margin` (default 0.5).
3. It is selected by default (`models.arbiter: llm`); `RSG__MODELS__ARBITER=coded` selects the coded comparison arm.

Safety and fallback: the coded scheduler's screen runs first, so forced options and safety rules (fire, creeper, low health, hunger) are decided by code with no model call, and fights below the retreat threshold never reach the model. Motor and reflex options are never put to it. An answer that is not one of the offered keys, cannot be parsed, is refused or truncated, or arrives after `timeout_s` is logged (`arbiter.llm_decision`, and `arbiter.invalid_answer` for bad answers) and the coded scheduler's pick is issued instead. After three provider failures in a row the coded scheduler decides alone for five decisions, then the model is tried again. A plan usage limit is different: it trips the shared latch and the coded scheduler decides for the rest of the attempt (`usage_limit`, then `skipped_usage_limit`). Every consulted decision also publishes an `llm.model_call` event (model, latency, tokens, choice, rationale).

<a id="vision"></a>
## Vision spotter (default; Claude looks at the frame)

`vision.enabled` (default true): Claude looks at the actual frame while the game is paused and selects targets (trees, ores, structures, mobs, hazards) for the skills to aim at, instead of blind crosshair sweeps; the same downscaled frame and the spotter's latest targets go into every skill pick. Settings: `vision.provider` (default: `models.strategist_provider`), `vision.model` (default `claude-sonnet-5-5`), `vision.effort` (default `low`), `vision.max_calls_per_decision` (default 2), `vision.frame_width` (default 768 px; aspect kept), `vision.image_format` (`jpeg` or `png`), `vision.jpeg_quality` and `vision.timeout_s`. The runner exposes these, the newest in-game frame (`frame_keeper`) and the shared usage-limit latch (`usage_limit`) to skills through the skill context extras; the spotter publishes itself as `context_extras["vision_spotter"]` (`latest_targets()`). Code still executes, gates and verifies every action; on a model error, timeout or usage limit the skills fall back to their coded scans. The provider must accept images (`LlmRequest.images`); one that does not refuses the request and the picker continues text-only.

Realtime tier: the arbiter refuses to build (`NotConfigured`) unless `models.llm_arbiter.allow_realtime: true`. Even then a model call takes seconds, so only reflexes cover the gap.

Cost: with `consult_on: [every]` there is one model call per arbiter decision, typically hundreds per run. `claude_code` calls count against your plan's usage limits. `ambiguous` (only near-ties of the coded default), `after_failure` and `alarm` call the model far less often.

<a id="detector"></a>
## Trained detector

Train with the training module (labels projected from the privileged teacher), or supply weights. Set `models.detector_weights_path`, `models.detector_class_map_path` and `models.detector_runtime` (`onnx` or `torch`). Install the runtime separately (see [ML runtimes](#ml-runtimes)). Without weights, classical CV detectors still run (F3+B hitboxes, lava and fire, the thrown eye, crystals).

<a id="vpt-policy"></a>
## VPT weights and the realtime policy (Track B)

Download the OpenAI VPT foundation weights (MIT) and set `models.vpt_weights_path`. After fine-tuning, set `models.policy_weights_path`, and `models.idm_weights_path` for the inverse dynamics model. These are used only by the realtime tier and training. The pause tier needs none of them.

**Experiment (research only):** `models.policy_weights_path` may also point at an OpenAI VPT / STEVE-1 `.weights` file or at an experiment spec such as `models/policy_vpt.yaml`. The original networks then run through `rsg.policy_vpt`, and the learned task skills `policy.chop_tree`, `policy.mine_stone`, `policy.mine_ore` and `policy.explore` are registered in both tiers (pause tier: chunked, with inference while paused). Fetch the weights with `python -m rsg.policy_vpt.fetch` and install the `vpt` extra. See [docs/modules/policy_vpt.md](modules/policy_vpt.md).

<a id="mineflayer-bridge"></a>
## Mineflayer bridge

Requires Node 18 or newer (Node 26 is present). Run `cd bridge/mineflayer && npm install`, which pins a mineflayer version that supports 1.16.1. The bridge listens on `bridge.bridge_host:bridge.bridge_port`. It is privileged infrastructure for rehearsal, teacher and validation runs, and it can never be constructed in a ruleset run (capability tokens plus the import guard).

<a id="local-server"></a>
## Local 1.16.1 server (rehearsal, teacher, validation)

Supply the official 1.16.1 server jar yourself (`bridge.server_jar_path`, `bridge.server_dir`). **You** accept the Minecraft EULA by editing `eula.txt`; the software never does it for you. Set `online-mode=false`, `difficulty=easy`, `enable-rcon=true`, and `rcon.password` to the value of `RSG_RCON_PASSWORD`. Commands and RCON are used only by the VALIDATION, TEACHER and EVALUATOR roles. Pause-tier rehearsal can freeze ticks through Carpet (`/tick freeze`) issued by the bridge; this is untested.

<a id="evaluator-mods"></a>
## Evaluator mods (read by the evaluator process only)

The MCSR legal mods supply the evaluator: Atum (world creation with a blank seed box), SpeedRunIGT (rule-conformant timing, `record.json`) and State Output (`wpstateout.txt`). Set `eval.speedrunigt_records_dir` and `eval.state_output_path`, and optionally `eval.video_dir` / `eval.obs_websocket_url` for video. These files are read **only** by the separate EVALUATOR process, and world files and the seed only after the run ends (EVAL_POSTRUN). The agent process cannot read them: the game directory is a forbidden root. Without them, attempt records carry the agent's own IGT estimate, labelled as such.

<a id="game-data"></a>
## Game data corpora (offline fact import)

* PrismarineJS **minecraft-data** (MIT): clone it and set `paths.mc_data_dir`. Used for items, blocks, foods and entity sizes for 1.16.1.
* misode **mcmeta**, tag `1.16.1-data`: set `paths.mcmeta_dir`. Used for loot tables, recipes and tags.
* Alternatively the importers read the data pack from your client jar.

The importers run offline in a REVIEWER process (`Channel.FACT_WRITE`) and write `data/facts/*.yaml`, version-pinned and sourced. See `docs/LICENSING.md`.

<a id="audio"></a>
## Audio (optional)

Set `audio.enabled: true` and `audio.device` to a loopback capture device (for example BlackHole on macOS). Audio is a human-analogous channel. Subtitles cover the same cues and are on by default.

<a id="ml-runtimes"></a>
## ML runtimes (torch / onnxruntime)

They are not installed by default: `pip install -e .[ml]` inside `.venv`. Every module imports them lazily inside functions, and any code path that uses them is marked `@untested` until you run it with real weights.

## What still runs with nothing enabled

* All unit tests, using SimBody, synthetic atlases and fakes.
* Offline sim runs (`rsg run --mode offline --body sim`).
* The calculators. Jar-backed loot simulations are skipped.
* `rsg ruleset` and `rsg doctor`.

A ruleset run with nothing enabled ends with status NOT_CONFIGURED, zero milestones credited, and a `NotConfiguredEncountered` event per missing dependency.
