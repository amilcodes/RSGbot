# Open-weight learned Minecraft control policies: 2026 update (as of 2026-10-06)

This note updates `learned_pixel_agents_prior_art.md` (2026-10-03). It covers only policies or controllers that take pixels and emit keyboard/mouse (or VPT-style low-level) actions and that could sit under an LLM planner, with emphasis on January 2026 onward. Planner-only and API (Mineflayer) systems are in the earlier notes.

Source-quality legend:
- **[V]**: I read it today from the primary source (paper HTML/abstract, model card, repo code, Hugging Face API metadata).
- **[M]**: I measured it today on this Mac (Apple M4, 10-core GPU, 16 GB unified memory, torch 2.14.1 with MPS, project venv).
- **[3P]**: a third party's own measurement or experiment, read from their repo today. It is single-source and not peer reviewed. The main one is `spottenn/minecraft-pixels-agent`, a curated snapshot published 2026-10-06 with pre-registered experiments on a stock 1.16.5 client.
- **[EST]**: my own estimate or arithmetic, not a published number.

---

## 0. Answers first

### (1) Has any learned pixel policy, alone or under an LLM planner, reached the Nether or the End, or killed the dragon from pixels?
**No for learned open-weight policies, and no system of any kind has reached the End or killed the dragon from pixels.**
- No paper, model card or repo reports a learned pixels-to-keyboard/mouse policy entering the Nether, alone or under a planner. The furthest learned native-interface results are still in the diamond tier:
  - VPT RL: diamond pickaxe 2.5%.
  - Dreamer 4: diamonds 0.7%, closed weights.
  - ROCKET-1 under GPT-4o/Molmo: diamond 25%, obsidian 50%.
  - MineEvolve over STEVE-1: diamond group 17.06% (2026). [V; details in §2 and §4]
- The only systems that reached the Nether from pixels are **frontier LLMs doing computer use with no learned motor policy** in the loop that mattered:
  - GPT-6 Astra (Vals AI): a nether fortress, 6 blaze rods and 3 pearls in one 141-hour run with keepInventory ON (see `vals_ai_astra_minecraft_run.md`).
  - Claude Opus 5.5 (spottenn harness): entered the Nether in 5 of 27 four-hour runs on unmodified 1.16.5, found a fortress once, and never got a blaze rod. [3P]
- In that same harness, giving the planner a learned controller changed nothing measurable:
  - JARVIS-VLA 7B as an optional controller: 7 paired seeds gave 1 ahead, 4 ties, 2 behind, with 71 vs 71 deaths.
  - STEVE-1 "hands": reached the early milestones 3-10x faster, but ended no higher on the ladder after 2 hours. [3P]
- All dragon kills found are API/Mineflayer or scripted bots (earlier notes).

### (2) Best open base controller today for short instructed tasks, especially pointing-instructed ones
**ROCKET-3-1.5x** (CraftJarvis/PKU; MIT weights; checkpoint updated 2026-09-28) is the best fit when the instruction is a target mask.

**Interface**
- Input: one RGB goal view plus a binary object mask plus an interaction type (hunt / mine / interact / approach ...). The goal view can be a frame the spotter just saw.
- An LLM spotter gives a pixel or box, SAM 2 turns it into a mask **once per instruction**, and the 20 Hz policy does the rest. ROCKET-1 instead needs a fresh mask on every frame. [V]

**Evidence it follows the mask**
- Paper: RL raises average success on its cross-view interaction suite from 7% to 28%, and reaches 48% on the hardest "target not visible" group. [V]
- Third-party live-client bench on vanilla 1.16.5 [3P]:
  - zombie at the side: 16/16;
  - zombie out of view: 7/8 (JARVIS-VLA got 3/8);
  - approach a block behind the player: 5/8;
  - it attacked the masked pig rather than an approaching zombie in 10/10 trials;
  - 20 steps/s on an RTX 2070 Super.

**Limits**
- No GUI or crafting behaviour, and no text goals.
- It drifts on distant targets.
- The weak link is turning a label into a mask: off-the-shelf open-vocabulary detectors put the named target as their top box in only 37-61% of frames [3P]. That is exactly why an LLM spotter that outputs pixels or boxes pairs well with it.

**Alternatives by instruction type**
- Text goals:
  - STEVE-1: "chop a tree" 9/10 and "dig down" 7/10 on a real vanilla client [3P]. It has **no licence**.
  - JARVIS-VLA / OpenHA: MIT, but 7B and slow. In the third-party live test, crafting with the inventory open succeeded once in 27 trials. [3P]
- GUI crafting: the only open model with strong published GUI numbers is GameWAM (Apache-2.0, about 6B). It needs an H100/H200-class GPU and four simulator state signals (§2.6).

### (3) VPT's catches (details in §6)
- **Horizon.** Memory is a 128-frame attention window, about 6.4 s.
- **Instructions.** The foundation and RL models take no goal input at all.
- **Data.** 1.16-era Overworld early-game video at 128x128, with default settings and MineRL camera semantics.
- **Reliability.** The best released RL model makes a diamond pickaxe in 2.5% of 10-minute episodes. VPT scores 6% on MCU embodied atomic tasks.
- **Sizes.** The released 1x/2x weights are 71M and 249M parameters [M]; "0.5B" in the paper is the 3x model.

---

## 1. What changed since January 2026 (timeline, open-weight relevance)

| Date | Item | Open weights? | Relevance |
|---|---|---|---|
| 2025-07-31 paper; HF checkpoint created 2025-10-24, updated 2026-09-28; repo pushed 2026-09-24 | ROCKET-3 (CraftJarvis) | Yes, MIT, `CraftJarvis/ROCKET-3-1.5x` (750 MB) | Best mask/point-instructed controller (§2.1) |
| 2025-11-15 | OpenHA RL variants: `GroundingHA-RL`, `MotionHA-RL`, `TextHA-RL`, `CrossAgent-qwen2vl-7b` plus several `*_coa_*` checkpoints | Weights uploaded but gated (manual/auto approval). No licence field. | 7B text/point VLAs (§2.3) |
| 2025-12-10 (rev. 2026-06-04; CVPR 2026 Highlight) | CrossHA / "Training One Model to Master Cross-Level Agentic Actions" | Code in OpenHA repo; checkpoint gated | Claims 54.6% across MCU tasks (§2.3) |
| 2026-01-04 | NitroGen paper (arXiv 2601.02427) | Yes, NVIDIA **non-commercial** | Gamepad only; wrong action space for Minecraft (§2.8) |
| 2026-01-08 | Open Pixel2Play (Open-P2P), arXiv 2601.04575 | Yes: HF card says MIT, paper says CC BY-NC-ND 4.0 | 150M-1.2B, text-conditioned, keyboard and mouse; Minecraft in its training mix but no Minecraft evaluation (§2.7) |
| 2026-01-15 | Generalist-IDM-1B (D2E) | Yes, Apache-2.0 | Inverse dynamics model for labelling keyboard/mouse from video. A tool, not a controller. |
| 2026-02-02 | MAIN-VLA | No weights found | 7B; MCU 32.8 / 34.4 / 39.2 per GROW's table |
| 2026-03-02 | Optimus-3-v2 (`iLearn-Lab/Optimus-3-v2`) | Yes, licence "other", 19.45 GB | Planner+policy MoE. The released GUI demo crafts with **scripted** workers (§2.5). |
| 2026-03-13 | MineEvolve | Code only | Long-horizon planner over STEVE-1. Diamond group 17.06% at best (§4). |
| 2026-05-18 | GROW | **No weights or code link** | MCU 59.6 / 68.4 / 49.0 (claimed state of the art) |
| 2026-07 (HN post about 2026-07-15) | Pantograph Pan (about 500k h of Minecraft video, goal-image conditioned) | **No.** Founders are "considering" a public API. | Closed reference point |
| 2026-07-29 | ActSWM | No release statement | Latent world model plus CEM planning over a 14-binary-dimension action space at 128x128. Torch 20/20, stone 19/20, pillar 17/20. Short tasks only. |
| 2026-08-25 (v2 2026-09-10) | GameWAM; weights 2026-09-09 | Yes, Apache-2.0, `Yunncheng/gamewam-models` (12.2 GB Minecraft checkpoint) | Strongest open MCU numbers, **including GUI**; needs H200-class GPU (§2.6) |
| 2026-09-07/15 | EmberJin `Minecraft-Agent-Qwen3.5-9B-Stage3` / CoT variants | Yes, Apache-2.0 | Hobby 9B text-action VLA: 24.9% on its own easy non-GUI set, 0% GUI (§2.9) |
| 2026-09-28 | MineStudio `v2.0.0` branch created | Code only (no PyPI release; PyPI latest is still 1.1.6 from 2025-06-24) | Contents not inspected |
| 2026-10-06 | `spottenn/minecraft-pixels-agent` | MIT code (no new weights) | Independent live-client tests of STEVE-1, JARVIS-VLA and ROCKET-3 under a Claude director (§3) |

**Not open (verified absence or explicit statement):**
- Game-TARS: built on proprietary Seed-VL-1.5; ByteDance says it may reproduce it on an open model.
- Lumine: no ByteDance weights found.
- SIMA 2: research preview only.
- Dreamer 4: only unofficial reimplementations, for DMControl rather than Minecraft.
- GROW, MAIN-VLA and Pan: no weights.

Sources:
- [Game-TARS HF page](https://huggingface.co/papers/2510.23691)
- [nicklashansen/dreamer4](https://github.com/nicklashansen/dreamer4)
- [HN thread on Pan](https://news.ycombinator.com/item?id=48923412)

---

## 2. Candidate cards

### 2.1 ROCKET-3-1.5x (CraftJarvis / PKU) — recommended pointing-instructed controller
**Release, weights and licence**
- Paper arXiv 2507.23698, submitted 2025-07-31.
- HF checkpoint `CraftJarvis/ROCKET-3-1.5x`: MIT, single `rocket3.ckpt` of 749.9 MB, created 2025-10-24, last modified 2026-09-28.
- GitHub `CraftJarvis/ROCKET-3`: created 2025-07-31, pushed 2026-09-24, no licence file in the repo metadata. [V]
- [HF card](https://huggingface.co/CraftJarvis/ROCKET-3-1.5x); [repo](https://github.com/CraftJarvis/ROCKET-3); [paper](https://arxiv.org/abs/2507.23698); [project page](https://craftjarvis.github.io/ROCKET-3/)

**Size**
- Not stated on the card or in the paper's tables.
- 750 MB in fp32 implies about 187M parameters. My shape-matched proxy counts 185.9M [M].
- The third-party tester also reports "the released checkpoint (187 M) is not the paper's 0.3 B model" [3P].

**Architecture** [V, from `rocket3/policy.py`]
- Frozen DINO ViT-B/16 RGB encoder applied to both the current view and the goal view (224x224).
- Trainable ViT-tiny/16 encoder for the goal mask.
- 4-layer non-causal resampler, hidden size 1024.
- 4-layer Transformer-XL with `timesteps=128`, `mem_len=128`.
- VPT-style hierarchical action head.
- Auxiliary heads predict target visibility, centroid and box.

**Action space and version**
- MineStudio/VPT action dict: binary `forward, back, left, right, inventory, sprint, sneak, jump, attack, use, hotbar_1..9` plus `camera`, sampled through `pi_head` as `buttons` / `camera`. [V]
- Minecraft 1.16.5 (MineStudio / MCP-Reborn); observations are 640x360 resized to 224. [V]
- **No trained GUI or crafting behaviour.** The `inventory` key exists, but no training task uses the GUI. [V paper task list; 3P "ROCKET-3 has no GUI actions"]

**How it is instructed**
- `cross_view_image` plus `cross_view_obj_mask` plus `cross_view_obj_id` (interaction type). [V]
- Type ids per the MineStudio ROCKET demo: Hunt 0, Mine 2, Use/Interact 3, Craft 4, Switch 5, Approach 6. The released RL config uses id 2 for block targets. [V: [rocket_gradio.py](https://github.com/CraftJarvis/MineStudio/blob/master/minestudio/tutorials/inference/evaluate_rocket/rocket_gradio.py), [training.py](https://github.com/CraftJarvis/ROCKET-3/blob/main/rocket3/training.py)]
- The goal view may come from another camera, or from an earlier frame of the agent's own view. The mask is needed **once**, not per frame.
- No text input.

**Measured results**
- Paper [V]:
  - average interaction success 7% → 28% after RL;
  - archery <1% → 28%;
  - 48% on the third and hardest group (target instance not visible);
  - +41% on real-world ball finding;
  - zero-shot transfer to DMLab, Unreal and a robot car.
- Third party, live vanilla 1.16.5, exact masks from frame differences [3P]:
  - R1 zombie at side: 16/16 (JARVIS-VLA 64/80);
  - R2 zombie out of view, player can die: 7/8 (JARVIS-VLA 3/8);
  - R3 approach a block behind the player: 5/8 (centre 4/4, offset 1/4);
  - mask-following: masked mob hit first in 10/10 (pig, with a zombie approaching) and 19/20 (two zombies, left/right).
  - [analysis.md](https://github.com/spottenn/minecraft-pixels-agent/blob/main/experiments/2026-10-03-rocket3-bench/analysis.md)
- Label → mask through open-vocabulary detectors failed its pre-registered bar [3P]:
  - OWLv2-B with HUD filters: top-1 37-61% depending on threshold, with false goals on other mobs or blocks.
  - Detection, not the policy, was the bottleneck.

**Milestones.** Not evaluated on tech-tree or long-horizon runs. No Nether/End.

**Speed and hardware**
- Third-party RTX 2070 Super: 33-36 ms/step fp32 (about 26 ms model time with CUDA graphs), 0.86 GB, closed loop at 20.0 steps/s. [3P]
- Paper rollout workers ran on 3090s. [V]

**Apple M4 / MPS**
- The real checkpoint was not run (it needs `minestudio`, `timm==1.0.20`, `einops`, and a download).
- Shape-matched random-weight proxy on this Mac [M]:
  - 114.5 ms per step (8.7 Hz) when both views are re-encoded every step, as the released code does;
  - 58.8 ms (17 Hz) when the goal-view and mask encodings are cached;
  - 44.9 ms (22 Hz) in fp16 with caching.
- Treat about 15-20 Hz as achievable on an M4 with a small code change (cache the goal tokens). [EST]

**Integration effort: moderate**
- `load_rocket3_policy()` accepts a bare state dict with `weights_only=True`, and a CPU smoke test exists. [V]
- The policy subclasses `minestudio.models.base_policy.MinePolicy` and imports MineStudio utilities, so `minestudio==1.1.6` must be installed. That pins OpenCV 4.8.0.74, which PyPI has withdrawn. MineStudio merged Apple Silicon support in June 2025 (PR #18). [V]
- Harness work:
  - point/box → SAM 2 mask;
  - map the hierarchical action to keys and mouse deltas (same as VPT; the rsg-agent repo already vendors `vpt_lib.action_mapping`);
  - keep the recurrent state;
  - decide termination (the visibility head helps).
- A third party built exactly this service for a live client (setup under 0.8 s per goal, loop at 20 Hz). [3P]

### 2.2 ROCKET-1 and ROCKET-2 (CraftJarvis) — same family, older
**ROCKET-1** [V]
- Weights: `phython96/ROCKET-1` (MIT, 475 MB) and `CraftJarvis/MineStudio_ROCKET-1.12w_EMA`.
- EfficientNet-B0 on RGB plus mask (4 channels), TransformerXL, VPT action head.
- Needs a **per-frame** mask (SAM-2 tracking).
- MineStudio ships a Gradio demo where the user clicks points → SAM → mask → ROCKET-1, which is the pointing interface in its purest form.
- Results:
  - ROCKET-1 paper: 82% (Molmo prompts) / 95% (human prompts) on a 12-task interaction benchmark; hierarchical diamond 0.25, obsidian 0.50.
  - Alone on MCU embodied tasks: 18.9% (OpenHA table).
- Sources: [MineStudio docs](https://github.com/CraftJarvis/MineStudio/blob/master/docs/source/models/baseline-rocket1.rst), [OpenHA](https://arxiv.org/html/2509.13347v1)

**ROCKET-2** [V]
- Weights: `phython96/ROCKET-2-1x-22w` and `-1.5x-17w` (MIT, 1.2 GB), March 2025.
- Cross-view goal with one segmentation; the goal view resets every 90 steps in its evaluation.
- "3x to 6x faster inference" than ROCKET-1. Matches or beats ROCKET-1's peak on the 12-task benchmark.
- Ablation: 65% → 94% with the visibility and cross-view consistency losses.
- Stated failures:
  - prediction drift on distant targets ("only exposed to sequences of up to 128 steps");
  - stops one step short;
  - action jitter that hurts block placement.
- [ROCKET-2](https://arxiv.org/html/2503.02505v2)

**Takeaway.** ROCKET-3 is ROCKET-2 plus large-scale multi-task PPO, so it supersedes ROCKET-2 for control. ROCKET-1 is only preferable if per-frame masks are cheap.

### 2.3 OpenHA family and CrossHA (CraftJarvis) — 7B Qwen2-VL VLAs, text or point outputs
**Weights** [V]
- MIT, about 16.6 GB each in bf16:
  - `minecraft-openha-qwen2vl-7b-2509` (4,147 downloads);
  - `minecraft-pointha-qwen2vl-7b-2509`;
  - `minecraft-motionha-qwen2vl-7b-2509`;
  - `minecraft-textvla-qwen2vl-7b-2509`.
- `Minecraft-Motion_policy-2509` (920 MB, no card).
- November 2025 RL checkpoints `GroundingHA-RL`, `MotionHA-RL`, `TextHA-RL`, `CrossAgent-qwen2vl-7b`: gated, no licence field.
- Code: [OpenHA](https://github.com/CraftJarvis/OpenHA), MIT, last commits 2026-05-10 ("add_mix_prompt").

**Output modes** (from the README) [V]
- `text_action`, e.g. `move(dx='4.0', dy='-1.0') and keyDown(...)`.
- `grounding_action`, e.g. `move_camera <|object_ref_start|>empty slot<|object_ref_end|><|point_start|>(881,558)<|point_end|>`, i.e. **a pixel point**.
- `motion_action`.
- Chain-of-action combinations of these.
- GroundingHA hands the point to SAM2 and ROCKET-1 ("For grounding-HA integration with ROCKET-1, you need a slightly modified SAM2").

**Results** (OpenHA Table 3, MCU 1.16.5) [V]

| Model | Embodied | GUI | Combat |
|---|---|---|---|
| GroundingHA | 37.1 | 6.7 | 26.5 |
| MotionHA | 27.4 | 0.0 | 4.3 |
| TextVLA | 27.0 | 25.8 | 10.0 |
| OpenHA all-in-one | 30.1 | 32.5 | 31.9 |
| JARVIS-VLA | 30.0 | 25.1 | 18.5 |
| VPT | 6.0 | — | — |
| STEVE-1 | 8.0 | — | — |
| ROCKET-1 | 18.9 | — | — |

- Lesson: point grounding helps embodied and combat tasks and fails at GUI work.
- Earlier-reported speeds: hierarchical 3.75-5.61 FPS, unified chain-of-action about 1 FPS (prior note).

**CrossHA** [V, via paper summary]
- Qwen2-VL-7B; raw / motion / grounding / language actions with per-step interface selection; SFT plus multi-turn GRPO.
- Claimed ASR: mine 40.0, kill 45.1, craft 78.8, all tasks 54.6, versus OpenHA 31.5, JARVIS-VLA 24.5 and Game-TARS 42.2 (the authors' runs).
- No FPS reported.
- [arXiv 2512.09706](https://arxiv.org/abs/2512.09706)

**M4.** Does not fit in 16 GB unified memory at bf16 (16.6 GB of weights). It needs 4-bit quantization through llama.cpp or MLX. [V size; EST feasibility]

### 2.4 JARVIS-VLA (CraftJarvis)
- **Weights:** `CraftJarvis/JarvisVLA-Qwen2-VL-7B`, MIT, March 2025. [V]
- **Action space:** native keyboard and mouse, with GUI crafting through the mouse.
- **Paper results:** mine 0.95, kill 0.93, craft 0.77, smelt 0.70 (atomic tasks, prerequisites staged).
- **Paper speed:** 8-21 FPS on an RTX 3090 with vLLM (prior note).
- **Third-party live 1.16.5 tests**, 4-bit through llama.cpp on an RTX 2070 Super at about **2.3 actions/s** (a tenth of the training rate) [3P]:
  - in-view zombie: 64/80;
  - side attack: 3/8 (0/4 from the left, because it never turns);
  - craft planks/table/sticks with the inventory open: **1/27**;
  - as the sole controller for 4 hours: reached a crafting table, then trapped itself in a 1x1 shaft.
  - [findings](https://github.com/spottenn/minecraft-pixels-agent/blob/main/findings/2026-10-01-pixels-only-minecraft-director.md)
- **M4:** same memory constraint as §2.3. Expect well under the 2070S's 2.3 actions/s; my guess is about 0.5-1.5 actions/s at 4-bit on a base M4 GPU. Not measured. [EST]

### 2.5 Optimus-3 / Optimus-3-v2 (HIT Shenzhen)
**Weights and licence** [V]
- `iLearn-Lab/Optimus-3-v2`: licence "other", 19.45 GB, created 2026-03-02.
- Preview weights (2025-06): `Optimus-3`, `-ActionHead` (2.7 GB), `-Task-Router`.
- Repo: MIT. README says a GPU server with ≥28-32 GB VRAM. The README links `MinecraftOptimus/Optimus-3-v2`; the weights resolved under `iLearn-Lab` via the HF API.

**What it is**
- One Qwen2.5-VL-based MoE doing planning, captioning, grounding, embodied QA, reflection and action, with a VPT-based action head.
- New in 2026: the OptimusM4 dataset and the MineSys2 benchmark.

**Crafting is scripted, not learned** [V]
- The released interactive server (`gui_server.py`) runs crafting and smelting with MineStudio's `CraftWorker` / `SmeltWorker` / `EquipWorker`.
- `CraftWorker` moves the cursor to hard-coded slot coordinates and reads `self.info['inventory']`, the simulator's privileged inventory.
- This resolves a gap in the prior note: Optimus-3's demo does not craft with a learned GUI policy.

**Instruction:** text only, not pointing.

**Judgement:** not a practical base controller on a Mac.

### 2.6 GameWAM (Fudan / LIGHTSPEED / Tsinghua-SZ) — strongest open MCU numbers, including GUI
**Release and weights** [V]
- Paper arXiv 2608.26200: v1 2026-08-25, v2 2026-09-10.
- Weights `Yunncheng/gamewam-models`: Apache-2.0, created 2026-09-09, 12.2 GB Minecraft checkpoint plus a ViZDoom checkpoint.
- Code: `yunncheng/GameWAM`, Apache-2.0.

**Model** [V]
- Wan2.2-TI2V-5B video expert (5.0B) plus a 1.0B ActionDiT.
- 224x224 input; predicts 16 actions and commits 8, then replans ("block-cycle").
- 22-dimensional keyboard/mouse action with a per-step gameplay/GUI mode head, so it **crafts in the GUI**.
- Trained on event-anchored VPT data, regular VPT data and scripted GUI trajectories; MineStudio 1.1.6; 8xH200.

**Not pure pixels** [V]
- It also takes a 15-dimensional proprioceptive vector: `pitch, sin_yaw, cos_yaw, cursor_u, cursor_v, hotbar_0..8 one-hot, is_gui_open`.
- On a live client these would come from F3 OCR, harness cursor tracking and HUD/GUI detection.
- [state.py](https://github.com/yunncheng/GameWAM/blob/main/src/gamewam/envs/minecraft/observations/state.py)

**Instruction:** task text (cached text embeddings). Not pointing.

**Results** (authors' runs; huge standard deviations, e.g. 47.5 ± 36.0) [V]

| Model | MCU Mini avg ASR | MCU All avg ASR |
|---|---|---|
| GameWAM | 50.7% | 46.6% |
| JARVIS-VLA | 24.9% | 24.5% |
| OpenHA | 36.8% | 31.5% |
| Game-TARS | — | 42.5% |

- GameWAM uses about 138 steps per task against 287-406 for the baselines.
- Documented failure mode "LASI": low-frequency components of the action source steer camera motion.

**Speed:** 12.51 Hz on one H200 (decoupled mode). [V: [project page](https://yunncheng.github.io/GameWAM/)]

**M4:** impractical. A 6B video DiT in bf16 needs about 12 GB for weights alone. Expect far below 1 Hz if it runs at all. [EST]

### 2.7 Open Pixel2Play (Open-P2P; elefant-ai / Player2)
**Release, weights and licence** [V]
- arXiv 2601.04575 (January 2026).
- HF `elefantai/open-p2p`: 150M / 300M / 600M / 1.2B checkpoints, 29 GB in total because optimizer state is included.
- Card licence MIT; the paper states CC BY-NC-ND 4.0. Conflicting, so treat it as non-commercial.

**Model** [V]
- 192x192 frames at 20 FPS.
- Actions are up to 4 simultaneous keys plus mouse x/y plus 2 buttons, decoded autoregressively.
- Optional text instruction through EmbeddingGemma.
- Trained on 8,300+ hours across 42 games, Minecraft included; Minecraft's share is not given.

**Results:** no Minecraft evaluation. Evaluations are Godot toy environments and human preference on DOOM, Quake and Roblox. The authors say it follows only simple instructions similar to its training ones.

**Speed:** RTX 5090 at 80 / 64 / 62 / 40 FPS for 150M / 300M / 600M / 1.2B. The real-time path targets Windows plus their "Recap" capture tool.

**M4:** 150M-300M should exceed 20 Hz on MPS, judging from my VPT-1x measurement (71M at about 33 Hz). Not measured. [EST]

**Use:** an initialization to fine-tune on Minecraft. Not an off-the-shelf controller.

### 2.8 NitroGen (NVIDIA et al.)
- **Release and licence:** paper arXiv 2601.02427 (2026-01-04). Weights `nvidia/NitroGen` (ng.pt, 1.97 GB), NVIDIA OneWay **Noncommercial** licence. [V]
- **Interface:** gamepad output only; the model card says it is "less effective on games that rely heavily on mouse and keyboard".
- **Verdict:** not suitable as a Minecraft keyboard/mouse controller without retraining the action head.

### 2.9 Community 2026 uploads (low evidential value)
**`EmberJin/Minecraft-Agent-Qwen3.5-9B-Stage3`** (Apache-2.0, 18.8 GB, September 2026) [V card]
- Text-action VLA trained on 200k+ trajectories (6M frames, 640x360).
- On its own 202-task non-GUI "easy-ng" set it scores 24.9% with a 29-frame window.
- "GUI tasks ... all text-action models score 0%."

**No cards or evaluations:** `madokalif/minecraft-vla-stage1-dit-groot` (Qwen2-VL-7B plus a 2.4 GB DiT expert; "no benchmark numbers are claimed"), `unjustify/minestudio-gemma4-*` LoRAs (768 samples), `sdffewe/minecraft-combat-*`. [V]

### 2.10 VPT and STEVE-1 (baselines; already in the rsg-agent repo)
- **VPT** (MIT):
  - released widths 1x / 2x / 3x;
  - BC and RL fine-tunes: early-game, house, diamond pickaxe;
  - MineStudio mirrors, including an undocumented `MineStudio_VPT.rl_for_build_portal_2x` used by a tutorial that **gives 64 obsidian by command**, plus a staged MCU task "build_nether_portal" (obsidian and flint and steel given). No success rate published. [V]
- **STEVE-1** (GitHub repo has **no licence**; the project manifest marks it "all rights reserved; private research only"):
  - VPT-2x plus a MineCLIP goal embedding, text or visual goals, classifier-free guidance at scale 6 (batch 2).
  - Third-party live vanilla 1.16.5 client on a 4-core CPU at 6.7 Hz: chop a tree 9/10, dig down 7/10, random 0/6.
  - Paragraph-style goals collapsed its attack rate; caption-style goals raised logs mined 6.5x.
  - [3P: [feasibility analysis](https://github.com/spottenn/minecraft-pixels-agent/blob/main/experiments/2026-09-20-pixels-only-hands-feasibility/analysis.md)]
- **MCU atomic tasks:** VPT 6.0%, STEVE-1 8.0% embodied (OpenHA table). [V]
- **2026 use:** MineEvolve still uses STEVE-1 as its controller. Diamond-group success over STEVE-1 is 17.06% with the best planner (wood 98.71, stone 93.48, iron 55.83, gold 13.79, redstone 31.24, armor 27.63). [V via paper summary, [arXiv 2603.13131](https://arxiv.org/abs/2603.13131)]

---

## 3. LLM planner + learned controller: 2026 live-client evidence

**Harness** [3P, all from `spottenn/minecraft-pixels-agent`]
- Stock 1.16.5 client, real 20 ticks/s, easy difficulty, keepInventory off.
- The director sees pixels and audio only and acts through keyboard/mouse tools, but may write its own scripts (F3 OCR, mining routines, subtitle readers).

**Director alone (Claude Opus 5.5), 27 four-hour runs**
- Median furthest milestone: flint and steel.
- Nether in 5 runs (at 83, 103, 178, 187 and 227 minutes); all five used water/lava-bucket portal casting.
- One fortress, no blaze rods.
- Median 9 deaths per run.
- After the first 17 runs, the next 10 runs reached the Nether in none.
- Four directors on the same seed spanned rungs 10-14.

**Adding JARVIS-VLA**
- No measurable effect.
- Directors used it for under 2% of wall time and mostly wrote their own scripts.

**Adding STEVE-1 hands (Sonnet 5)**
- Early milestones 3-10x faster.
- No higher ladder after 2 hours; the first death (usually night 1) set the ceiling.

**ROCKET-3 as a controller service**
- Benched (§2.1) but not yet run under a director at snapshot time.

**Inference.** In 2026 the learned low-level layer is not what limits planner+controller runs in the real game. Deaths, recovery, and the planner's own variance and latency are. Learned controllers help mostly on speed for short local acts (chop, dig, hit). [EST]

---

## 4. Nether / End / dragon from pixels: consolidated record (2026-10-06)

| System | Interface | Furthest | Source quality |
|---|---|---|---|
| VPT RL (2022) | learned, native keyboard/mouse, GUI | diamond pickaxe 2.5% | [V] paper |
| Dreamer 4 (2025, closed) | learned, native, GUI | diamonds 0.7% | [V] paper |
| ROCKET-1 + GPT-4o / Molmo / SAM-2 | learned controller, LLM planner | diamond 25%, obsidian 50% | [V] paper |
| MineEvolve + STEVE-1 (2026) | learned controller, LLM planner (crafting interface not confirmed) | diamond group 17.06% | [V] summary |
| Optimus-3 (2025/26) | learned plus scripted craft/smelt | diamond group 15% | [V] |
| MineStudio "build nether portal" | staged; obsidian given | no published rate | [V] code |
| Claude Opus 5.5 director (2026-09/10) | frontier LLM computer use, pixels only | Nether 5/27, fortress 1/27, 0 blaze rods | [3P] |
| GPT-6 Astra (Vals, 2026-09) | frontier LLM computer use, pixels, keepInventory ON | fortress, 6 blaze rods, 3 pearls, no End (141 h) | [PRIMARY X posts] in `vals_ai_astra_minecraft_run.md` |
| Any system | pixels | **End entry or dragon kill: none found** | searches of arXiv, HF, GitHub, web |

---

## 5. Apple Silicon M4 measurements (this machine)

**Setup**
- Apple M4, 10-core GPU, 16 GB.
- `rsg-agent/.venv`: Python 3.14.7, torch 2.14.1, MPS.
- Batch 1; recurrent state carried; 20 warm-up steps, then 60-120 timed steps.
- Includes sampling the action and copying it to the CPU, with an MPS sync per step.
- **The machine was loaded** during the runs: a Minecraft Java client was running at 60-90% CPU, plus Chrome and several other Python processes. That is close to the real deployment case but adds variance.
- Weights were the local files in `rsg-agent/models/` (downloaded earlier today by the project).
- Scripts: `bench_vpt.py` and `bench_rocket_proxy.py` in the session scratchpad.

| Model | Params | Device | Median ms/step (runs) | Hz at median | p90 ms |
|---|---|---|---|---|---|
| VPT foundation 1x | 71.0M | MPS fp32 | 30.8, 28.9 | 32-35 | 42-71 |
| VPT foundation 1x | 71.0M | CPU | 80.6 | 12.4 | 195 |
| VPT rl-from-early-game 2x | 248.5M | MPS fp32 | 64.4, 48.0, 74.1 | 13.5-20.8 | 68-163 |
| VPT 2x | 248.5M | CPU | 175.3 | 5.7 | 335 |
| STEVE-1 (2x + guidance, batch 2) | 249.5M | MPS fp32 | 88.7 | 11.3 | 148 |
| ROCKET-3-shaped proxy, goal re-encoded each step | 185.9M | MPS fp32 | 114.5 | 8.7 | 164 |
| ROCKET-3-shaped proxy, goal tokens cached | 185.9M | MPS fp32 | 58.8 | 17.0 | 65 |
| ROCKET-3-shaped proxy, goal cached | 185.9M | MPS fp16 | 44.9 | 22.3 | 50 |

**Notes**
- **fp16 for VPT failed.** Both `.half()` and autocast hit dtype asserts in `vpt_lib`'s attention memory and image preprocessing. A code patch would be needed; untested.
- **The ROCKET-3 row is a proxy.** It uses random weights with matching shapes: ViT-B/16 on 2 images, ViT-tiny on the mask, a 4-layer 1024-wide resampler over 393 tokens, and 4 temporal blocks attending to a 256-token cache. The real checkpoint was not loaded.

**7B VLAs on this Mac** (JARVIS-VLA, OpenHA, CrossHA, MAIN-VLA)
- bf16 weights are 16.6 GB, more than the 16 GB of unified memory, so 4-bit is mandatory.
- The third-party 2070S got 2.3 actions/s. I would expect roughly 0.5-1.5 actions/s here. [EST, not measured; measuring needs an MLX or llama.cpp download of about 5 GB]

**Inference**
- On this M4, VPT-1x and a goal-cached ROCKET-3 can run at or near the 20 Hz game tick while Minecraft runs.
- VPT-2x and STEVE-1 run at about 11-20 Hz and would need fp16 patches or frame skipping.
- STEVE-1 at 6.7 Hz still worked for chop and dig in the third-party test.

---

## 6. VPT: the catches (question 3)

### Horizon and memory
- The released `.model` configs use a transformer with `timesteps=128`, `attention_memory_size=256` and 4 recurrence layers [M: read from `rsg-agent/models/vpt/*.model`]. The effective window is about 128 frames, roughly 6.4 s at 20 Hz [EST arithmetic].
- There is no explicit long-term memory. Anything beyond a few seconds (where the tree was, what was in the chest) is lost.
- Successors in the same TrXL family show drift past 128 steps (ROCKET-2's stated failure). [V]

### Instruction following
- The foundation and RL models take **no goal input**. Behaviour is fixed by which fine-tune you load: early-game BC, house BC, or RL toward a diamond pickaxe.
- A planner can only start, stop or swap checkpoints. It cannot say "this tree", "go there" or "stop mining".
- STEVE-1 adds text and visual goals through MineCLIP, with caveats:
  - guidance is needed and doubles the cost;
  - long goals collapse behaviour [3P];
  - JARVIS-1, Optimus-1 and WISE all name STEVE-1 as their bottleneck. [V, prior note]

### Data domain
- 1.16-era Minecraft: about 70k h of filtered YouTube video plus about 2k h of contractor play.
- Contractors played windowed at 720p, downsampled to 360p at 20 Hz, with the options screen disabled. Default brightness and render settings are implied.
- The policy sees 128x128. [V: [VPT README](https://github.com/openai/Video-Pre-Training)]
- Labeled tasks are early game, house building and the diamond pickaxe. There are no Nether or End labels.
- The action semantics are MineRL's:
  - 11x11 foveated camera bins, at most about ±10° per step;
  - the camera moves the cursor inside the GUI;
  - hotbar keys and an inventory toggle.
- Implications for a live client:
  - it must match FOV, GUI scale, mouse sensitivity and the 16:9 crop, or behaviour shifts;
  - small things (distant ores, GUI item icons) are hard to see at 128x128;
  - the README warns that even a newer PyTorch "might subtly change model behaviour". [V]

### Reliability
- RL model in 10-minute episodes: 80% iron pickaxe, about 20% diamonds, 2.5% diamond pickaxe. [V, prior note]
- MCU atomic tasks: 6.0% embodied.
- The released 2x RL config samples at `temperature: 2.0` [M: config]. Behaviour is stochastic, so repeated calls differ.
- Typical failure modes, from a live-client STEVE-1 test [3P]:
  - attacking leaves or grass;
  - digging a pit beside the player;
  - drowning;
  - hotbar "tics".
- VPT never turns down an action. There is no "done" or "can't" signal; termination must come from outside (pixels, stats or a timer).

### Size and compute
- Released 1x = **71.0M** and 2x = **248.5M** parameters [M].
- The paper's "0.5B foundation model" is the 3x width (not loaded here). This reconciles the 0.5B vs 248M conflict in the prior note.
- On this M4: 1x at about 30 ms per step, 2x at about 48-74 ms (§5).

### Licence and code
- Weights and code are MIT.
- The `torch==1.9` pin is obsolete; rsg-agent already patched `vpt_lib` for current torch. [V]

---

## 7. Integration with a Python harness (capture frames + inject keys/mouse)

Effort is ranked lowest to highest. "Map" means converting the model's action into OS-level key and mouse events.

**1. VPT / STEVE-1 — low (already done in `rsg-agent/rsg/policy_vpt/`)**
- Preprocess: resize a 16:9 frame to 128x128 RGB (INTER_LINEAR).
- Map: `CameraHierarchicalMapping` gives 20 buttons plus camera bins; convert camera degrees to mouse pixels with a calibrated gain. The third party measured +200 px = +30.0° yaw at their settings.
- Hold or release keys per step.
- STEVE-1 also needs MineCLIP text or visual embeddings.

**2. ROCKET-3 / ROCKET-2 — moderate**
- Same action mapping as VPT.
- Plus SAM 2 (point/box → mask, once per goal) and a goal-token cache.
- Plus `minestudio` / `timm` pins.
- A one-off goal setup cost: the third party measured under 0.8 s on a 2070S; SAM 2 cost on an M4 is not measured.
- The point/box should come from the LLM spotter, not an open-vocabulary detector (§2.1).

**3. ROCKET-1 — moderate-high**
- Needs a SAM-2 video tracker running every frame (or every few frames) to keep the mask current. ROCKET-2's authors report ROCKET-1 needed Molmo every 3 frames for peak results.

**4. JARVIS-VLA / OpenHA / CrossHA / EmberJin — moderate**
- Serve through vLLM or llama.cpp and parse text action tokens into keys and mouse moves.
- 640x360 input plus history frames.
- 0.5-2 actions/s on consumer hardware, so they are only suitable as slow sub-goal layers, not as the 20 Hz loop.

**5. GameWAM — high**
- 6B on CUDA only.
- Needs a live pitch/yaw/cursor/hotbar/GUI-open state vector.
- Block-cycle execution of 8 actions.

**6. Open-P2P — high**
- Windows "Recap" runtime.
- Needs the Gemma tokenizer and EmbeddingGemma for text.
- No Minecraft evaluation; would need fine-tuning.

---

## 8. Conflicts and gaps

**Conflicting numbers**
- Game-TARS's MCU numbers differ by source:

  | Source | Embodied | GUI | Combat | All |
  |---|---|---|---|---|
  | Game-TARS paper | 72.0 | 55.4 | 66.1 | — |
  | GROW's table | 50.4 | 39.1 | 38.1 | — |
  | CrossHA's table | — | — | — | 42.2 |
  | GameWAM's table | — | — | — | 42.5 |

  Every "state of the art" claim (GROW, CrossHA, GameWAM) uses the authors' own runs on differing MCU subsets. None is cross-validated.
- ROCKET-3 size: the paper says ROCKET-2 is "0.3B". The released ROCKET-3-1.5x is about 187M (file size, my proxy count, and the third party). Which model produced the paper's numbers is unclear.

**Not verified or not found**
- Pantograph's Pan blog could not be fetched (blocked by a network filter); its details here come from the HN founder post only.
- SAM 2 latency on an M4 (needed for point → mask) and the real ROCKET-3 checkpoint on MPS were not measured. Both are cheap follow-ups if the ~750 MB checkpoint download and a SAM 2.1-tiny download are approved.
- MineStudio's `v2.0.0` branch (created 2026-09-28) was not inspected.
- Third-party evidence (`spottenn/minecraft-pixels-agent`) is a fresh, single-author snapshot (0 stars, published 2026-10-06) with small samples. Its bench masks came from frame differences, an upper bound on what a spotter would produce.
- I found no open-weight model trained or evaluated on Nether/End play, and no public dataset of Nether/End play with keyboard/mouse labels.
