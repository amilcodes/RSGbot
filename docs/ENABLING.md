# Enabling external dependencies

Everything that needs something you must supply is built in place. Until you enable it, it raises `NotConfigured` (naming the config key, the env var and the section below) or reports an explicit UNAVAILABLE status. Nothing fabricates observations, plans or successes.

`rsg doctor` (runner module) walks this list (`rsg.core.config.ENABLEMENT`) and reports each item.

Configuration goes in `rsg.yaml` at the project root (copy `rsg.example.yaml`), or in the file named by `RSG_CONFIG`. Any field can be overridden from the environment as `RSG__SECTION__FIELD=value`. **Secrets never go in `rsg.yaml`.** The file holds only the names of the environment variables that contain them, and loading a YAML file with a key-like value fails.

| Component | Config key | Env var | Blocks until set |
|---|---|---|---|
| [Client jar](#client-jar) | `paths.client_jar_path` | `RSG__PATHS__CLIENT_JAR_PATH` | all pixel perception; jar-backed loot calculators |
| [Game directory](#game-directory) | `paths.minecraft_dir` | `RSG__PATHS__MINECRAFT_DIR` | every ruleset run (the process guards need it) |
| [OS permissions](#os-permissions) | none | none | PixelBody capture and input |
| [Anthropic strategist](#anthropic) | `models.anthropic_model` | `ANTHROPIC_API_KEY` | strategist (the supervisor falls back to scripted fallbacks) |
| [OpenAI / GPT-6 Astra](#openai-astra) | `models.openai_model` | `OPENAI_API_KEY` | Astra strategist |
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

<a id="anthropic"></a>
## Anthropic strategist

`export ANTHROPIC_API_KEY=...` (or log in with `ant auth login`; the SDK picks up the active profile). The default model is `claude-opus-5-5` with adaptive thinking (`models.anthropic_effort`, default `high`). Select it with `models.strategist_provider: anthropic`. The client is written against the `anthropic` Python SDK 1.x (installed). Live calls are untested until you enable the key. Without the key, the strategist reports UNAVAILABLE and the supervisor runs deadlines and fallbacks alone.

<a id="openai-astra"></a>
## OpenAI / GPT-6 Astra strategist

Set `models.openai_model` to the GPT-6 Astra model id once you have access, `export OPENAI_API_KEY=...`, and optionally `models.openai_base_url`. Select it with `models.strategist_provider: openai`. The client raises NotConfigured until both are present.

<a id="typesafe-jev"></a>
## TypeSafe Jev (hosted arbiter, optional)

Set `models.jev_endpoint` and `models.jev_model`, `export TYPESAFE_API_KEY=...`, and select `models.arbiter: jev`. Jev is text-only, takes 70-500 ms per call and flips about 10% of decisions on identical input. It is used only in the tactic-arbiter slot over gated options, never at the motor base. The coded scheduler stays the default and the fallback. `rsg doctor` times one round trip.

<a id="openjev"></a>
## OpenJev / DiffusionGemma (self-hosted arbiter, optional)

Run an OpenJev-compatible server (DiffusionGemma-26B-A4B as a Jev-style chooser; about 24 GB VRAM at reduced precision, or about 50 GB in the MCJev configuration). Set `models.openjev_base_url` and `models.openjev_model`, and select `models.arbiter: openjev`.

<a id="detector"></a>
## Trained detector

Train with the training module (labels projected from the privileged teacher), or supply weights. Set `models.detector_weights_path`, `models.detector_class_map_path` and `models.detector_runtime` (`onnx` or `torch`). Install the runtime separately (see [ML runtimes](#ml-runtimes)). Without weights, classical CV detectors still run (F3+B hitboxes, lava and fire, the thrown eye, crystals).

<a id="vpt-policy"></a>
## VPT weights and the realtime policy (Track B)

Download the OpenAI VPT foundation weights (MIT) and set `models.vpt_weights_path`. After fine-tuning, set `models.policy_weights_path`, and `models.idm_weights_path` for the inverse dynamics model. These are used only by the realtime tier and training. The pause tier needs none of them.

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
