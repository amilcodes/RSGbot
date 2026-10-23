# RSG agent: what we tried and what happened

Covers 2026-10-02 to 2026-10-22. All results are live runs in Minecraft Java 1.16.1 unless marked "sim". GIFs are timelapses of
the recorded attempt video (or of the periodic frame captures when no video was recorded); each caption gives the speed-up.

## TL;DR

| Milestone | Best so far | Where |
|---|---|---|
| Spawn → stone pickaxe (S1) | **3/3 passes**, 276-379 s IGT (was 0/7 before) | 10-09, Direct v2 "pure" arm, Opus 5.5 ([4.2](#42-night-10-0809-pure-harness)) |
| Spawn → full pre-portal kit (iron pickaxe, bucket, flint and steel) | 4 of 7 full runs; fastest flint and steel at 2,320 s wall | 10-09 ([4.2](#42-night-10-0809-pure-harness)) |
| Finished (unlit) frame → Nether | **2/2**, under 50 s IGT | 10-11, FRAME_to_pearls ([4.3](#43-10-1011-safety-none-route-guide-random-spawn-with-kit)) |
| Random spawn + kit → own portal lit → Nether | **2 times**: once with coded portal skills, once by hand with basic actions only | 10-11 ([4.3](#43-10-1011-safety-none-route-guide-random-spawn-with-kit)) |
| Survive the Nether arrival | **yes, since 10-15**: GPT-6-Astra 22 min alive (paused), Opus 5.5 27 min, Fable 5.1 up to 12.6 min; in fresh vanilla worlds (mobs on) up to 10 min | 10-15/16 ([4.6](#46-10-1415-pool-portal-to-the-nether-nether-starts-pie-ray-gpt-6-astra), [4.7](#47-10-16-fable-51-nether-loop-the-bastion-then-legal-fresh-worlds)) |
| Nether arrival → bastion | **once**: Fable 5.1, 234 blocks of tunnels, stairs and a void bridge (~1 h wall), then died entering a hall of angry piglins | 10-16 ([4.7](#47-10-16-fable-51-nether-loop-the-bastion-then-legal-fresh-worlds)) |
| Gold → pearls by bartering | **15 pearls + 2 fire resistance potions** from 48 ingots in 271 s IGT, no deaths (Fable 5.1, W11: kit with 64 gold, wandering piglins in the nether wastes); with the gold mined first, 4 ingots at best (G5) | 10-17 ([4.9](#49-10-17-day-bartering-in-the-nether-wastes-then-mining-the-gold)) |
| Pie-ray (Shift+F3 profiler) | presence works live: chests listed 125-167 blocks out, a fortress spawner listed from the arrival; since 10-22 a bearing to ~±15° (the block-entity draw window) and a position from two scans ~25-40 blocks off at ~90 blocks; 9-12 s IGT per scan ([PIE_RAY.md](PIE_RAY.md)) | 10-15/16, 10-22 |
| Pearls from endermen (warped forest, natural mobs) | **2 pearls in one run** (Fable 5.1, P14: two boat-trap kills, no damage taken, alive at the 1800 s budget); the first pearl came at 532 s IGT (P3) | 10-17 ([4.8](#48-night-10-17-warped-forest-pearls-and-spawner-rods-set-pieces-fresh-vanilla-worlds)) |
| Blaze rods without fire resistance | none: 14 spawner runs, all dead within 90 s (fire, knockback, blazes over the open cell) | 10-17 ([4.8](#48-night-10-17-warped-forest-pearls-and-spawner-rods-set-pieces-fresh-vanilla-worlds)) |
| Blaze rods with fire resistance (fortress set piece) | **4 of 7** (FortF-5, GPT-6-Astra), then dead at 276 s IGT: two blazes' melee knocked the player off the platform | 10-20 ([4.11](#411-10-1920-fixes-from-the-astra-runs-and-the-first-blaze-rods)) |
| Mob fights (sword + shield, `fight`) | lockstep benches with a scripted aim: zombies mostly killed in 55-160 ticks, skeletons ~3 of 7, spiders poor; the first frontier-pilot fight drew the right box, then the tracker lost the zombie at point-blank; 10-22: a clean skeleton bench killed it 2 of 2 (4 swings, 4 hits); live, skeleton deaths at a fortress, with fixes since (a profiler chart left open hid F3's Targeted Entity; the shield stayed down beyond 4 blocks) | 10-18 ([4.10](#410-10-18-from-scratch-astra-runs-lockstep-game-time-and-the-fight-action)), 10-22 ([4.13](#413-10-22-the-cloud-machine-rsg-9-in-the-nether-the-pie-ray-and-the-fortress)) |
| From-scratch RSG, deaths allowed | **Opus 5.5, fresh vanilla world (RSG-9) → Nether with the full kit**: portal lit at 67 min IGT, 1 death; then gold boots. Carried on (10-22, on a cloud machine, restores after fixes): up to 10 gold ingots + 24 nuggets, 1 ender pearl, a nether fortress found. GPT-6-Astra runs (10-18/19): no portal | 10-21/22 ([4.12](#412-10-21-opus-55-from-a-fresh-world-to-the-nether-with-the-full-kit-rsg-9), [4.13](#413-10-22-the-cloud-machine-rsg-9-in-the-nether-the-pie-ray-and-the-fortress)) |
| 13 pearls or 7 blaze rods in one run | never | |
| Learned motor controllers (VPT, STEVE-1, ROCKET-3) | offline only: STEVE-1 "chop a tree" aims at logs 3-4x faster than random turning but finds them no more often; ROCKET-3 reached 16/39 targets | 10-06 ([5.2](#52-learned-low-level-controllers-track-b-offline-only)) |
| Decider model | Opus 5.5 scored highest on replays (6.89 vs Fable 6.46, Direct v1 Sonnet 2.8-3.3) and made every live pass; GPT-6-Sol careful but ~19 s/step; Fable 5.1 piloted the 10-16 Nether loop (~10-15 s/step) | ([5.1](#51-language-models-as-the-decider)) |
| Best hand cast since 10-13 | 9 of 10 frame blocks (Sol cast 8, Opus 1), then a lava death | 10-13 ([4.5](#45-10-13-day-portal-guide-game-2-continue-fixes)) |

**Main blockers, in order:** finding lava from a random spawn (it is almost always underground at Y 10-12); lava and fall deaths
(about half caused or made fatal by harness bugs, all since fixed); cast water flooding tight spaces and pushing the player;
decision speed (Opus about 5-8 s per step, GPT-6-Sol about 19 s, 200-800 steps per attempt).

**Since 10-17 (set pieces):**
- Pearls: each action takes seconds of game time while a provoked enderman hits for 4-6, so only a calm enderman can be trapped safely; endermen hidden by forest walls; frame "lava" on orange plants.
- Rods: building cover under blaze fire (knockback, fire at the feet, an open top).
- Both: every body command is a ~0.2 s round trip while the world runs.

**Since 10-18 (lockstep and fights):**
- Lockstep game time removes the leak: a look costs 0 ticks, a 20-tick move 20, a hit 1 (`commander.lockstep`, opt-in).
- Fights: the SAM tracker loses the mob at point-blank, on knockback and to look-alikes (green leaves for a zombie).
- Full runs stop at the supervisor's 90-minute IGT cap whatever the segment budget.

**Since 10-21 (Opus from scratch, then a cloud machine):**
- A fresh world to the Nether with the full kit works (RSG-9). In the Nether the deaths were lava breaches in tunnels, falls (a fight's walk-in, crouch drift, a shaft) and fortress skeletons; each was traced, fixed and covered by a sim test, and the run restored to a checkpoint before the mistake.
- The model left the plan when its tools ran out: with no pickaxe it bridged over a fortress instead of tunnelling under it. Bridges over a fortress are now refused in code.
- Pace: about 12 min of game time per wall hour (the world waits while Opus decides, ~6-25 s a step).

**Main blockers since 10-16 (Nether, real worlds):** Nether travel speed (a 16-block tunnel took ~7 min wall; the bastion
234 blocks out took ~1 h); in fresh vanilla worlds (mobs on) deaths within 1-10 min to lava flows, falls and ranged mobs; no
combat skill yet; perception that ran the game while reading (pie_scan 26 s IGT each), fixed but not yet measured live.

## 1. Setup

- **Goal:** beat Minecraft Java 1.16.1 Random Seed Glitchless (any%) with a frontier LLM in control: pixels in, keyboard and mouse out.
  The agent never reads game memory or files.
- **Practice runs** (everything so far) use our Fabric practice mod (`mods/rsg-practice`, ~23k lines of Java):
  - an **oracle** that sets up scenarios and judges attempts (never visible to the agent);
  - **tick freeze** while the model thinks (thinking costs wall time, not game time);
  - **background input** under a lease, plus **frame export**.
  A practice run can never count as a ruleset run.
- **Machine:** one Mac running two game instances side by side (`i1`, `i2`), each with its own ports and evidence folder.
- **Models**, via subscriptions only (no API keys):
  - Claude Opus 5.5, Fable 5.1 and Sonnet 5.5 through the Claude Max login (Claude Code SDK);
  - GPT-6-Sol (reasoning effort high) through the ChatGPT login (Codex CLI).
- **Code:** `rsg-agent` (~223k lines of Python, 454 test files; the last full suite run had 2,139 passing) and 194 commits since the 10-04 snapshot.
- **Evidence per attempt** (outside the repo, `live/attempts/<game>/<segment>/<attempt>/`):
  - `decisions.md` (every model step: what it saw, why, the actions, what they did);
  - `oracle.jsonl` (ground truth, for scoring only);
  - `frames/`, `video.mp4` and `summary.json`.

## 2. Architecture (as of 10-14)

**Full system, as it runs today.** Thick arrows are the decision loop; dashed ones are side channels.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 470, "nodeSpacing": 28, "rankSpacing": 44}} }%%
flowchart TB
    GAME["`🎮 **Game** · *mods/rsg-practice*
Minecraft 1.16.1 practice client × 2 instances
frame export · leased remote input
tick freeze while the model thinks`"]

    BODY["`🖐 **Body** · *rsg/bodies/pixel · rsg/shell*
frame grabber · fresh frame after every input
input controller · heartbeat · max key hold
operator pause · kill switch`"]

    PERC["`👁 **Perception** · *rsg/perception*
F3 OCR · HUD + hotbar icons · inventory / GUI reader
hazard pixels · sound subtitles
instant 360° scan → stitched 2×2 grids`"]

    STATE["`🧠 **State + memory** · *rsg/worldmodel*
world model: one fused snapshot per tick
landmarks · spatial MAP · failure index
chapter summaries · pinned and carry notes`"]

    KNOW["`📚 **Knowledge** · *rsg/knowledge*
1.16.1 facts · recipe goal graph
NEXT ladder · objective TREE
route guide · ~4,300 words`"]

    SUP["`⚠️ **Supervisor** · *rsg/supervisor*
alarms: lava · fire · hostile · health
stall / loop / stuck detectors · sentinel
advice only in the pure arm`"]

    PACK["`📋 **Context packet** · *rsg/commander/packet*
frame + stitched scans · F3 · vitals · inventory
NEXT · TREE · MAP · SOUND · EFFECTS · ADVISORIES`"]

    DEC["`🤖 **Decision** · *rsg/commander/direct2*
Direct v2: one conversation per attempt
Claude Opus 5.5 · Claude Code SDK · Max login
GPT-6-Sol · Codex CLI · ChatGPT login
chapters ≤ 30 steps / 150k tokens`"]

    TRK["`🧪 **Learned controllers** · offline only
*rsg/policy_vpt · rsg/policy_rocket*
VPT · STEVE-1 + MineCLIP · ROCKET-3 + SAM 2`"]

    ACT["`🕹 **Actions + motor** · *rsg/commander/direct_skill · rsg/motor*
look · move · sneak · pillar · mine_at · use · hotbar · click_slot · scan
exact ticks · exact turns · crouch held in sneak mode
EFFECTS: what each action changed`"]

    HAR["`🧾 **Harness + evaluation** · *rsg/live · live/*
segments: S1 · KIT_to_pearls · CONTINUE
oracle scoring · watcher · carry notes
evidence: decisions.md · oracle.jsonl · frames · video`"]

    GAME <== "frames ↓ · keys + mouse ↑" ==> BODY
    BODY ==> PERC
    PERC ==> STATE
    PERC -.-> SUP
    STATE ==> PACK
    KNOW ==> PACK
    SUP -. "advisories" .-> PACK
    PACK ==> DEC
    DEC == "1-4 actions per step" ==> ACT
    ACT == "key and mouse events" ==> BODY
    ACT -. "EFFECTS" .-> STATE
    TRK -. "alternative motor" .-> ACT
    GAME -. "true state · scoring only<br/>never seen by the agent" .-> HAR
    DEC -. "every step logged" .-> HAR

    classDef game fill:#e8f5e9,stroke:#2e7d32,stroke-width:2px,color:#1b5e20
    classDef body fill:#eceff1,stroke:#546e7a,stroke-width:2px,color:#263238
    classDef perc fill:#e3f2fd,stroke:#1565c0,stroke-width:2px,color:#0d47a1
    classDef state fill:#f3e5f5,stroke:#6a1b9a,stroke-width:2px,color:#4a148c
    classDef know fill:#ede7f6,stroke:#4527a0,stroke-width:2px,color:#311b92
    classDef sup fill:#fff3e0,stroke:#ef6c00,stroke-width:2px,color:#e65100
    classDef ctx fill:#fff8e1,stroke:#f9a825,stroke-width:2px,color:#5d4037
    classDef dec fill:#ffebee,stroke:#c62828,stroke-width:2px,color:#b71c1c
    classDef act fill:#e0f2f1,stroke:#00695c,stroke-width:2px,color:#004d40
    classDef off fill:#fafafa,stroke:#9e9e9e,color:#616161,stroke-dasharray:5 3
    classDef har fill:#f1f8e9,stroke:#558b2f,stroke-width:2px,color:#33691e
    class GAME game
    class BODY body
    class PERC perc
    class STATE state
    class KNOW know
    class SUP sup
    class PACK ctx
    class DEC dec
    class ACT act
    class TRK off
    class HAR har
```

**How control evolved** (each step removed code that overrode the model, or gave it better information instead):

```mermaid
flowchart LR
    A["Legacy<br/>strategist + skill picker<br/>10-04"] --> B["Commander<br/>1-5 step programs<br/>10-06"]
    B --> C["Direct v1<br/>stateless per step<br/>10-06"]
    C --> D["Direct v2<br/>one persistent session<br/>10-07"]
    D --> E["Advisory control<br/>watchers advise, never override<br/>10-07"]
    E --> F["Pure arm<br/>no interlocks, minimal safety<br/>10-09"]
    F --> G["Safety none<br/>+ route guide<br/>10-10/11"]
    G --> H["Lean<br/>basic actions only<br/>10-11 → now"]
    classDef old fill:#eceff1,stroke:#90a4ae,color:#37474f
    classDef now fill:#ffebee,stroke:#c62828,color:#b71c1c
    class A,B,C,D,E,F,G old
    class H now
```

| Layer | Current setting ("lean pure" arm `direct2@pure`) |
|---|---|
| Decision policy | **Direct v2**: one persistent conversation per attempt (chapters of ≤30 steps / 150k tokens / 80 images, each closed by a model-written summary). Opus 5.5 by default; `direct2@pure-sol` uses GPT-6-Sol through Codex. |
| Actions (lean) | `look`, `look_at`, `move`, `sneak`, `pillar`, `swap_hands`, `attack`, `mine_target`, `mine_at`, `use`, `hotbar`, `inventory`, `click_slot`, `drop`, `wait_ticks`, `scan`, `reread`. No coded skills (no `build_portal`, `goto`, `gather`). |
| Context given to the model | Progression ladder (NEXT), objective tree (TREE), spatial map (MAP), sound subtitles, EFFECTS (what the last actions changed), and a ~4,300-word **route guide** (`rsg/knowledge/data/route_guide.md`): route, how to dig, lava rules, the portal recipe, Nether movement. |
| Vision | The current frame plus **stitched scans**: 4 or 8 directions in 2x2 grids of 720 px tiles, labelled with compass, yaw and pitch, with the current facing framed (about 1,555 tokens per picture). |
| Safety | **None.** No gates, refusals, health aborts or alarm cancels. Alarms are advice in the next packet. Only death ends a call. |
| Harness | Segments (start state + goal), scenarios and kits, CONTINUE segments that resume a stuck world with the model's own notes, a watcher for stalls, deaths and pauses, and an operator pause that freezes both games. |

![What the model sees: a stitched 2x2 scan](media/results/00_model_view_stitched_scan.jpg)

## 3. Approaches tried (chronological)

```mermaid
timeline
    title RSGbot, 2026-10-03 to 10-14
    10-03 to 10-04 : Research reports and notes : 23-module build and the practice mod
    10-05 : Continuation build
    10-06 : First live runs (coded, S1 0 of 11) : Micro-bench harness : VPT, STEVE-1, ROCKET-3 installed and tested offline
    10-07 : Commander vs Direct v1 night (0 of 20) : Reboot wipes the run data : Direct v2, advisory control, cleanup
    10-08 : Early-game study (R1-R6) : Pure-harness arm
    10-09 : S1 3 of 3 : Full pre-portal kit : Coded portal skill fails live : Fable vs Opus
    10-10 to 10-11 : Safety none and the route guide : Portal lit twice, both Nether arrivals fatal : Lean control : GPT-6-Sol arm
    10-12 : Stitched scans and longer memory
    10-13 : Opus and Sol overnight : Step-by-step portal guide : 9 of 10 frame blocks
```

| # | Dates | Approach | Idea | Result | Status |
|---|---|---|---|---|---|
| 1 | 10-02 → 10-05 | **Module build** (23 modules) + legacy policy | Claude strategist + skill picker + vision spotter over coded skills (gather, descend, portal, nether, endgame) | Built and unit-tested; first live use exposed perception and motor bugs | Legacy arm only |
| 2 | 10-06 | **Learned controllers (Track B)** + micro-bench: VPT, STEVE-1, ROCKET-3 + SAM 2 as the motor, the LLM still deciding | A pretrained Minecraft policy could move more naturally than scripted loops | Offline only: STEVE-1 "chop a tree" reaches logs 3-4x faster than random turning but no more often; ROCKET-3 reached 16/39 targets; never run live ([section 5.2](#52-learned-low-level-controllers-track-b-offline-only)) | Parked |
| 3 | 10-06/07 | **Commander** (model writes 1-5 step programs, code compiles and verifies) vs **Direct v1** (stateless per-step Sonnet, Opus on escalation) | Compare program-level vs step-level control | **0/20 stage passes**; best stone pickaxe at 915 s IGT (Direct) | Superseded |
| 4 | 10-07 | **Direct v2** (one persistent Opus conversation) + NEXT, TREE, MAP, advisory control, clean spawn anchors; cleanup waves (5,909 tests green) | The model keeps its own memory, gets more context, and is never overridden | Replay score 3.3 → 7.2/10 vs Direct v1; Opus beat Fable on replay (6.89 vs 6.46) | **Kept** (core) |
| 5 | 10-08 | **Early-game study** R1-R6 + F1 incident fixtures, plus a study of another team's Opus dragon-kill project | Receipts, resumable skills, progress-based stopping, any-stance collect loop, pending drops, layered stuck detection; every live failure becomes a sim fixture | Sim: leaf-blocked tree 1/20 → 19/20 with collect_loop; R1 adopted | Partly kept |
| 6 | 10-08/09 | **"Pure harness"**: advisory control, no interlocks, minimal motor safety | Safeguards were blocking more than they saved | **S1 0/7 → 3/3**; full kit reached; coded portal skill never finished live | **Kept** |
| 7 | 10-09 | **Portal skill hardening** (site search, trench reads, scoop stands, frame repair) | Make `build_portal` robust to live layouts | Sim 0/8 → 4/4 → Nether; live S2 0 of 15, failing on new layouts each time | **Abandoned** for #9 |
| 8 | 10-09 | **Fable 5.1 vs Opus 5.5** (`pure-fable` arm) | Model comparison | Fable: 0 portal progress in 2 full runs + 3 CONTINUE runs | Opus kept |
| 9 | 10-10/11 | **Safety "none"**; **route guide** as written advice; KIT_to_pearls (random spawn + kit); CONTINUE segments | Advice instead of code | FRAME 2/2 into the Nether; KIT: own portal lit **twice** (with skills, then by hand); both died on arrival | **Kept** |
| 10 | 10-11 | **Lean pure control**: basic actions only, no coded skills or picks; sneak mode, `pillar`, shield | The model built a portal by hand where the 1,000-line skill failed | Hand-built frame 10/10 and lit on 10-11 | **Kept** (current) |
| 11 | 10-11 → 10-13 | **GPT-6-Sol via Codex** as a second decider | Second frontier model, same harness | Careful but slow (~19 s/step); best 5/10 frame blocks overnight, 8/10 by the time it was stopped | Comparison arm |
| 12 | 10-12 | **Stitched scans**; longer memory (summary 6,000 chars, notes 3,000) | Fewer image tokens per look; longer horizon | ~1,555 tokens per 4-view picture; fewer restarts | Kept |
| 13 | 10-13 night | **Overnight, two models, full permissions**: watcher → general fix → continue the stuck world | Tight fix loop on live failures | 11 attempts, 4 deaths, no portal; about 10 general fixes | Fixes kept |
| 14 | 10-13 day | **Step-by-step portal guide** modelled on a speedrun guide; stale-frame / bucket / sneak fixes | Better written recipe; fix the harness, not the strategy | Game 2 reached 9/10 frame blocks, then died; fresh KIT run paused at Y 12 | Current |

## 4. Results by session

### 4.0 10-06: first live runs (coded scheduler and the legacy LLM policy)

- **`smoke.chop_tree`:** passed on the 3rd try at 93 s IGT after two harness fixes (F3 pause chord, scan without pausing).
- **S1 wood → stone: 11 attempts, 0 passes.** Every link of the chain ran live at least once (logs, recipe-book planks,
  table, sticks, wooden pickaxe at 191-264 s, staircase to stone, 6 cobblestone at 495 s), never all within 600 s.
- **Blockers:**
  - F3 misreads (an "empty" fluid read as fluid, the dimension line lost over snow);
  - pause-confirmation loops;
  - a 72-look crosshair scan costing about 30-90 s;
  - slow staircase steps (20-60 s each);
  - leaf-blocked trunks.
- **The same day:** the learned controllers were installed and tested offline ([section 5.2](#52-learned-low-level-controllers-track-b-offline-only)).
- **No video:** all of this was lost with `/tmp` in the 10-07 reboot.

### 4.1 Night 10-06/07: Commander vs Direct v1 (pre-reboot)

20 attempts, **0 passes**: S1 0/7, S1b 0/4, S2 0/5, S4 0/2.
- **Best single run:** log 29 s → table 83 s → wooden pickaxe 103 s → stone pickaxe 915 s (Direct).
- **Blockers:** unreadable inventory icons (granite, worn tools) blocked every craft; F3 text unreadable on snow; the camera
  would not settle at steep angles; "no progress" guards cut working actions.
- **No video:** a kernel panic on 10-07 13:03 wiped `/tmp`, which held all evidence. Live data has lived in `live/` since then.

### 4.2 Night 10-08/09: pure harness

| Run | Before | After |
|---|---|---|
| S1 wood → stone tools | never passed (best 915 s IGT) | **3/3** (379, 276, 341 s IGT) |
| FULL_to_nether, full kit | never | reached in attempts 2, 3, 4; flint and steel at 2,320 s wall |
| Lava found | never | 5 of 15 S2 attempts |
| Portal | never | coded skill failed live: `pour_failed`, `no_site`, `lava_exposed` |

**What unblocked S1** (16 fixes, each with a regression test):
- **Gates and guards:** the lava gate no longer refuses crafting tables on open plains; a broken block counts as tunnel progress; deadlines, stalls and advisories never cut a working action.
- **Motor and input:** exact mod turns (0.0° error); the input heartbeat went from 500 ms to 2 s (it was releasing the held attack mid-log); a 60 fps lean graphics profile.
- **Perception:** the F3 mask now covers only the text lines (verified view 4% → 29%).
- **Speed:** frozen reads while digging (sim 188 → 56 ticks per block).
- **Safety:** a minimal-safety switch.

Full runs always started at spawn v4, and no run found lava near it (25 min of tunnelling at Y 11).

![S1 pass, 10-09, 25x](media/results/01_s1_wood_to_stone_pass_1009.gif)
*S1 pass (Opus, 379 s IGT): logs → table → wooden pickaxe → cobblestone → stone pickaxe. 25x.*

![Coded portal skill at a lava pool, 10-09, 120x](media/results/02_s2_coded_portal_skill_1009.gif)
*S2_portal (Opus choosing coded portal skills): finds the pool, prepares the site, and never finishes a frame (`no_site` / pour reads). 120x.*

### 4.3 10-10/11: safety none, route guide, random spawn with kit

| Segment | Result |
|---|---|
| CONTINUE_to_nether (Fable, 3 runs) | no portal |
| FRAME_to_pearls (start at a built, unlit frame) | **2/2 lit and entered** in 36-47 s IGT |
| KIT_to_pearls v2 (Opus + coded portal skills) | **lit and entered** (about 1,800 s IGT); **died**: walked off a basalt ledge on arrival |
| KIT_to_pearls v3 | died: the coded `goto` walked it off a ledge into a lava pool |
| KIT_to_pearls v6 (Opus, basic actions only) | cast 10/10 by hand underground (Y 39-44), **lit and entered**; **died**: slipped off a Nether ledge when sneak released |
| Sol first runs (v0, v7) | short smoke tests of the Codex provider |

**Both Nether arrivals** linked to an old portal on a basalt-delta ledge at (-18, 81, -16). KIT_to_pearls now unlights that
portal (`a4561d7`).

![Portal with coded skills → Nether → fall, 10-11, 14x](media/results/03_skills_portal_lit_nether_fall_1011.gif)
*v2: underground water/lava cast with coded skills, portal lit, arrival on a basalt ledge, fall. 14x.*

![Lava death via coded goto, 10-11, 3x](media/results/04_lava_death_1011.gif)
*v3: the coded `goto` walked the player off a ledge into lava; the water bucket ray passed through the lava. 3x.*

![Hand-cast portal → Nether → fall, 10-11, 15x](media/results/05_handcast_portal_nether_fall_1011.gif)
*v6, basic actions only: lava bucket into the last frame cell, interior cleared, lit with flint and steel, arrival, fall. 15x.*

### 4.4 Night 10-13: Opus (game 1) + GPT-6-Sol (game 2), lean pure control, full permissions

| Game | Model | Start | Result | IGT | Decisions |
|---|---|---|---|---|---|
| i1 | Opus 5.5 | spawn 3 | stalled in its own cast water; continued | 12 min | 376 |
| i1 | Opus 5.5 | continue | ended by the old $60 shadow cap after 2.5 h fighting a flooded frame | 38 min | 823 |
| i1 | Opus 5.5 | spawn 6 | stalled in a flooded 1-wide tunnel; continued | 10 min | 280 |
| i1 | Opus 5.5 | continue | **died**: walked into its own lava flow; escape cut by a health abort | 3 min | 121 |
| i1 | Opus 5.5 | spawn 5 | **died**: dug into a cave at a lava lake; pillar cut by the threat alarm | 3 min | 61 |
| i1 | Opus 5.5 | spawn 7 | **died**: 4 dungeon zombies pushed it into a lava channel | 35 min | 783 |
| i2 | GPT-6-Sol | spawn 1 | **died**: stepped onto a hole it had dug into a lava pocket | 6 min | 209 |
| i2 | GPT-6-Sol | spawn 2 | 4 h real-time cap mid-cast (~19 s per decision) | 25 min | 743 |
| i2 | GPT-6-Sol | continue x3 | 5/10 frame blocks cast and verified (8/10 by the time it was stopped) | 18 min | 622 |

Every attempt found lava only underground (Y 9-12). The fixes from this night are listed in section 6.

![Sol: hole into a lava pocket](media/results/06_night1013_sol_lava_hole.gif)
![Opus: walked into its own lava flow](media/results/07_night1013_opus_own_lava_flow.gif)
![Opus: dug into a cave at a lava lake](media/results/08_night1013_opus_cave_lava_lake.gif)
![Opus: dungeon zombies + lava channel](media/results/09_night1013_opus_zombies_lava_channel.gif)
*The four deaths: each clip is a timelapse of the attempt, then its last seconds at 1.5x.*

![Sol casting timelapse, 400x](media/results/10_sol_cast_timelapse_1013.gif)
*GPT-6-Sol's 2.5 h casting session in a cave (continue run), 400x: water floods, lava pours, obsidian slowly accumulates.*

### 4.5 10-13 day: portal guide, game-2 continue, fixes

- **Portal guide:** a numbered, step-by-step method went into the route guide, modelled on a speedrun guide the user shared:
  - a flat shore level with the lava, with a back wall built on the rim;
  - a 1-deep trench for the bottom row;
  - top and front diagrams of all 10 cells, plus a fixed cast order;
  - water first, then lava, then scoop the water back (water never touches the pool);
  - lava trips from 2 blocks back, crouched, never while cast water is out.
- **Game 2 continue (Opus 5.5 on Sol's world):** the frame was missing only its top 2 blocks.
  1. Opus cast T2, reaching 9/10.
  2. For T1 it left its cast water running; the current pushed it as it poured, and the lava landed outside the frame.
  3. It bridged over the spilled lava, crouched. At the end of the walkway it looked down to place a block, stood up
     (the harness dropped crouch on non-move actions), slid 0.2 blocks off the edge and fell 2 blocks into lava.
- **Fresh KIT run (Opus, spawn v4):**
  - a pillar look from the treetops found no lava;
  - a 15-block fall cost 11 HP;
  - it then reached Y 12 by staircase and tunnelled sideways, checking each floor block;
  - paused by the user after 340 decisions / 874 s IGT, at full health, kit intact, no lava found yet.

![Game 2: 9/10, spilled lava, walkway, death](media/results/11_opus_9of10_walkway_lava_death_1013.gif)
*Frame captures, about 5 per second of GIF: the stray lava cascade in front of the frame, the walkway, the fall into lava.*

![Latest KIT run, frames](media/results/12_latest_kit_run_paused_1013.gif)
*Latest run (frame captures): birch forest spawn, treetop pillar, hillside fall, river, mountain, staircase to Y 12.*

### 4.6 10-14/15: pool portal to the Nether, Nether starts, pie-ray, GPT-6-Astra

- **Pool portal (Opus 5.5, 10-14):** from a start beside a surface lava pool (POOL_to_pearls) it built and lit a portal and
  went through; in the Nether it slid off the edge of its own pillar into lava (993 s IGT).
- **Body and actions (10-15):**
  - the crouch is now pinned (held across actions and decisions);
  - moves press their keys for exactly the ticks asked and let go before every read;
  - `bridge` and a timed `pillar` joined the lean actions.
- **Nether starts:** NETHER_to_pearls starts at a fresh Nether arrival with the pre-portal kit; every kit run now wears gold
  boots.
- **Pie-ray** (`pie_scan`, the speedrunners' Shift+F3 profiler chart):
  - the reader works over the world (1.16.1 draws the chart background transparent, so the legend is read by its shadow);
  - tick > level > entities > blockEntities lists ticking chests and spawners within ~175 blocks (render distance 12);
  - a per-direction render-share sweep exists but is opt-in: its peak also followed striders.
- **Tooling:** a terminal game launcher (`python -m rsg.live.gamelaunch`, offline, no clicks) and a new-world tool
  (`scripts/new_world.py`).
- **Runs:**
  - GPT-6-Astra (Codex CLI) continued a world in the Nether to the 4 h wall budget (1310 s IGT, alive);
  - then NETHER_to_pearls v7, paused alive at 1320 s IGT and saved;
  - Opus 5.5 tunnelled at Y 33 beside the lava sea, mined a block that held back lava and died at 1619 s IGT.

![Pool portal build](media/results/13_pool_portal_build_1014.gif)
*10-14, Opus: the pool-side portal build.*

![Pool portal lit, Nether, death](media/results/14_pool_portal_lit_nether_death_1014.gif)
*10-14, Opus: the portal lit, the Nether, the slide off the pillar into lava.*

### 4.7 10-16: Fable 5.1 Nether loop, the bastion, then legal fresh worlds

**Loop.** Fable 5.1 piloted NETHER_to_pearls. After each run the failure was fixed generally; a stuck run continued in
place on the new code (NETHER_continue, the model's own notes carried over). Runs 1-11 used PieTest-3/4, cloned from the
practice template, which (found later) had mob spawning and the daylight cycle off.

| Runs | What happened | Fix |
|---|---|---|
| 1-4 | falls: an uncrouched step off the arrival ledge, a sprint off a cliff, a jump off a shelf, a sprint-jump over a rise | start crouched; a standing walk checks the ground ahead |
| 5 | walked into a lavafall's flow, stood in it until dead | back out on lava / fire contact |
| 5-8 | crouched travel at ~1 block per decision; walls of netherrack dug by hand at ~2 blocks per decision; run 8 dug straight up into a lava pocket | travel standing in probed sprints; `tunnel n=` (16 blocks per decision, lava checked and sealed) and `stairs dy=` (never digs overhead) |
| 7c | `tunnel` started at a bridge end walked into the void | floor check under its own cell |
| 9 (757 s, ~200 blocks) | sprinted into netherrack fires and burned; the fire back-out never fired | a HUD property read as a method; walks stop before fire / lava seen in the frame |
| 10 → 10b → 10c | **reached the PieTest-4 bastion** (234 blocks; tunnels, stairs, a void bridge, spare pickaxes crafted); mined gold ore; tunnelled through the rampart (gilded blackstone angers piglins) into a hall of angry piglins; one 30-tick move walked on while hit 20 → 4 | a new hit ends a move; route guide on bastion gold, bartering, brutes and anger |
| 10 | the pie_scan text said "~110 blocks" (true ~175 at render distance 12), which turned the run away from the bastion | text fixed |
| barter practice | bartering works (10 pearls from ~38 ingots), then ~100 decisions of blind inventory clicks | the model sees inventory / crafting screens; `reread` lists slot ids |
| 11 | the 2-wide trench tunnel wore out three pickaxes; the game later thrashed (swap 27/28 GB after 8 h up) | the lean tunnel is a 1x2 cut that digs with the cheapest pickaxe; game relaunched |

**Rods first, legal worlds (runs 12-16).** The user asked for blaze rods first (a safe blaze-spawner farm), a fresh world
for every run, and then a real world.
- **Worlds:** new seeds (Rods-N), screened offline for a fortress start 110-165 blocks from the Nether origin.
  `scripts/nether_structures.py` reproduces the game's fortress / bastion placement, and the agent never sees it.
- **Rules:** vanilla game rules on Easy (`scripts/new_world.py` now writes them over the template's). Segment: NETHER_to_rods.
- **Run 13 (69 s):** pie_scan listed the fortress spawner at once. A tunnel then broke into open ground and walked into a lava
  flow. Fix: tunnel / stairs stop on a hit or lava contact and back out.
- **Run 14 (63 s):** a soul sand valley arrival, a skeleton and a ghast, and no sword. One probed move used 337 ticks of game
  time because its looks ran the game. Fixes: direct camera turns; "craft the sword first" in the goal text.
- **Run 15 (602 s):**
  - tunnels, a 7-block bridge over a crevasse, and stairs into a cavern;
  - then a walk fell 10 blocks, because the look-ahead read the far wall of a cut as ground.
  - Fix: the look-ahead now checks the path block by block, and a look counts as ground only where it meets a block's top
    face. In a simulated random-terrain sweep this cut unsafe falls from 11/40 to 0/40, and 0/60.
- **Run 16:** in progress.

**Where game time went** (all 10-16 runs, 107 min IGT):

| Action | Share of IGT |
|---|---|
| tunnel | 27 % |
| move | 23 % |
| pie_scan | 14 % (26 s each) |
| mining | 10 % |
| bridge | 6 % |
| scan | 5 % |

The model's thinking costs no game time (the world is frozen meanwhile). pie_scan now reads its chart with the world
frozen; that has not been measured live yet.

![Fable: arrival to the bastion](media/results/15_fable_to_the_bastion_1016.gif)
*Runs 10 → 10b → 10c (about 50x): the arrival, tunnels and stairs, the bastion, gold ore, the hall of angry piglins.*

![Barter practice](media/results/16_barter_practice_1016.gif)
*Barter practice set piece (about 30x, then 75x): gold dropped to piglins, 10 pearls, then the blind inventory clicks.*

![Early Nether deaths](media/results/17_fable_early_nether_deaths_1016.gif)
*Runs 7-8 (about 40x): the first live tunnel, a ledge, a 45-block fall from a bridge end, lava down a shaft dug straight up.*

### 4.8 Night 10-17: warped-forest pearls and spawner rods (set pieces, fresh vanilla worlds)

**Ask.** The user (01:20, full permission):
- Prove 12-13 pearls (warped forest, a boat at the enderman's feet) or 6-7 blaze rods (fortress, no fire
  resistance), in separate runs, two games at a time.
- Spawning in the biome is allowed, on fresh worlds; Fable or Opus pilots.

**Setup.**
- `WARPED_to_pearls`: `pearls.warped_enderman_cell` with natural endermen only (none summoned), the kit plus 2 oak
  boats, 1800 s IGT.
- `FORTRESS_to_rods`: `fortress.blaze_bunker`, 1200 s.
- Every run used a new seed with vanilla rules on Easy (`scripts/new_world.py`).

| Track | Runs | Best |
|---|---|---|
| Pearls | P1-P14 (Fable 5.1; Opus 5.5 on the second game from P9) | **2 pearls in one run** (P14, Fable, health 20 throughout); first pearl P3 (532 s IGT). Trap kills in P3, P4, P8 and P14 (twice) |
| Rods | R1-R14 (Opus 5.5, then Fable 5.1 from R9) | none: every run died within 90 s |

**Pearls, run by run.**
- **P1 (Warped-1):**
  - The mod's first standing spot was a pocket under a lavafall with 1-wide corridors. A boat needs ~1.5 blocks:
    four would not place.
  - Fable dug a 2-high cell and killed an enderman, but the axe knocked it into lava (no pearl).
  - A ghast fireball later blew it off a bridge into lava (1432 s).
- **From P3:** the start (`open_floor`) moves to the most open nylium within 48 blocks, 10+ blocks from lava. From
  P8 it is ranked by natural endermen within 24 blocks, after a 45 s wait for spawning.
- **P3 (Warped-3): the first pearl.** Fable provoked one, put the boat at its feet when it came within 3 blocks, it
  sat in the boat, and axe hits from 1-2 blocks killed it. It then provoked a second one, scanned while it hit from
  behind, and died (619 s).
- **P4:** a provoked enderman took it to 1 HP, but the boat caught it. Fable sheltered, ate to 20, opened the wall
  and killed it (no drop). Then it left the endermen for a fortress across a lava lake; stopped.
- **P5-P7:** all died to provoked endermen (hits of 4-6 while each action takes seconds). P7 provoked one on purpose
  because the route guide still said "provoke it" while the goal said not to. Other errors along the way: boats
  aimed 5-6+ blocks off, a boat aimed at the enderman's legs (a use on an entity places nothing), and an "eat" click
  that boarded its own boat.
- **P8 (Warped-8): the calm trap works.**
  - With no provoking, Fable walked up to a calm enderman with the view low and put the boat on the ground in front;
    the enderman boarded and died to the axe ("Item plops").
  - Fable never walked over the drop. It kept hitting "a second boated enderman", broke the boat, and the freed
    enderman killed it.
- **P9 (Opus):** a 60-tick walk at a level view took 34 s IGT and 20 → 3; the hit check came only after each
  walking stretch.
- **P10-P11:** orange-tipped warped fungus read as lava 0.4 blocks away, and the move gate stopped every move at 0
  ticks; stopped.
- **P12:** the boat landed 1.5+ blocks from an enderman on a ledge and never caught it; the look up at the ledge
  angered it. Fix: the boat goes on the ground ONE block from its feet. A boat cannot overlap a mob, but it pulls in a
  mob within ~0.2 blocks of its edge at once.
- **P14 (Warped-12, Fable): 2 pearls, the night's best, health 20 throughout.**
  - A calm enderman was boated and killed; Fable came back for its pearl later.
  - An angry second one was trapped by the spare boat, placed one block from its feet, and killed; its pearl was
    picked up and the boat recovered.
  - Later boats would not place on narrow ledges (a boat needs ~1.4 blocks of clear floor).
  - Alive at the 1800 s IGT budget, without a point of damage taken.
- **P13 (Opus, WarpedB-4):** 29 min IGT without a kill. It saw few endermen, failed boat placements with the
  crosshair on warped roots, lost a boat in a 1-wide gap, and died near the end (1754 s).

**Rods, run by run.**
- **R1-R4 (24, then 10 blocks from the spawner):** dead at 28, 57, 18 and 10 s.
  - "Walking with the shield up" never blocked: the move let go of use at each look-ahead read, and a shield blocks
    only after 5 ticks held.
  - `shelter` took 227 ticks under fire.
  - R4 was burning before its first decision.
- **R5-R10 (20 blocks out):** each died on the way in, or in a cell built short of the spawner. R10 got stuck in its
  own start cell over a brick step. R5 was ended by the stall watchdog.
- **R11-R14 (6 blocks out, Fable):**
  - R12 was knocked 5 blocks down during the build.
  - R11 and R13 burned under blazes hovering over the open cell ("open roof lets them shoot in").
  - R14 fought two blazes in the open before sheltering: two axe hits landed, no kill.
  - The oracle's new `blocking` field shows the shield does rise when held.
- Rods paused for the night at 06:45; both games then ran pearls.

**Live timing, measured with the oracle's server ticks.**
- Every body command is a ~0.2 s round trip while the world runs, so per-block placement and per-look ray checks cost
  far more game time than in the sim:
  - shelter: 227 → ~73 → ~31 ticks a block, then one turn and a 4-tick wait with use held;
  - a 60-tick sprint's look-ahead: 700+ ticks before the coarse-first looks.
- The skills' clock counted every unpaused wall second as 20 ticks (the pixel body has no tick counter), so budgets
  ran out early. It now counts server ticks from the director's samples (`SampledTickSource`).

**Fixes (main ones):**

| Area | Fix | Commit |
|---|---|---|
| shield | held through a move's reads and between `hit` clicks; with an axe and an offhand shield `use` is a plain key hold | `44ecd9b`, `e34ede2` |
| shelter | read-free sweep with use held, crouched (knockback stops at a ledge), centring by checked 1-tick nudges, a roof (a jump puts a third block on the back wall, the roof goes on its inner face) | `4fbbe83`, `13f21fa`, `e28128a`, `3c64619`, `8c26851` |
| clock | server ticks from the oracle samples; the stall watchdog judges 0.15 over 300 s | `e34ede2`, `56430a9` |
| look-ahead | four coarse looks first (full profile on anomalies); ground plants are ground; frame lava on ray-verified ground dropped; a frame lava reading on the path gets one F3 look before it blocks a move; a hit during the looks ends the move; the view rests ≥10° down | `8e63164`, `54c9efc`, `74a9125`, `a64b301`, `b9c3aa4` |
| pearls start | `open_floor`: densest nylium, most open spot 10+ from lava, ranked by endermen within 24 blocks after a 45 s spawn wait | `3c1db2e`, `0fc2c3e`, `1ef3dcb`, `63c572d` |
| pearls plan + guide | pearls only; never provoke; boat on the ground beside its feet (not its legs), within 5 blocks of the eye (beyond is refused with the distance); scan slightly down; pick the drop up first; hit at the chest from ~2.5 blocks | `43381a7`, `5366c57`, `6f3af40`, `758252f`, `4702d02`, `46bf983` |
| waits | a new hit ends a wait as it ends a move | `d238565` |
| launch | `gamelaunch --wait` read `world_loaded` at the wrong level and always waited 600 s; `next_run.sh` waits for the in-game screen | `2eb3459` |

Timelapses (live/videos/overnight_2026-10-17; the `recordings` branch):
- `pearls_run14_two_pearls.mp4`: the two traps and both pearls (92 s).
- `pearls_run3_first_pearl.mp4`: the trap and the first pearl (86 s).
- `pearls_run8_calm_trap.mp4`: the calm trap and kill (49 s).

### 4.9 10-17 day: bartering in the nether wastes, then mining the gold

**Ask.** The user wanted bartering with wandering piglins outside bastions, on real seeds, in "a decent spot in the plain
nether biome". Then (16:40), no gold in the kit: mine it safely, craft ingots, barter, and defend with the shield and axe.

**Setup.**
- `WASTES_to_pearls`: the kit plus 64 gold ingots; BiomeStart moves the player onto open netherrack in the nearest nether
  wastes, waits 45 s for spawning and stands it beside the largest piglin group (none with brutes or hoglins within 16).
- `WASTES_gold_to_pearls`: the same start with a crafting table instead of gold, 3600 s IGT, and a plan for mining (no
  piglin within ~16 blocks), crafting, trading and defending.
- Fresh vanilla worlds, Fable 5.1.

| Run | Result |
|---|---|
| W1-W3, W5, W6 | start problems: teleported into netherrack before generation finished; a lava cavern at the located point; slow `/locatebiome`; the game window kept focus |
| W4 | 6 pearls from 25 ingots, alive at 1800 s |
| W7, W8, W10 | stuck on a ledge; a ghast (shelter on a slope); lost the piglins |
| W9 | 4 pearls + the first fire resistance potion from 23 ingots, then a magma cube killed it backing off crouched |
| **W11 (Wastes-7)** | **PASSED: 15 pearls and 2 splash fire resistance from 48 ingots in 271 s IGT, no deaths** |
| G1 | the model saw only 300 characters of the plan and skipped nether gold ore |
| G2, G6 | died at 10 s; died at 431 s to ghast fireballs at an open start |
| G3, G4 | crashed at import (an operator edit mid-launch); no roofed floor at setup |
| G5 (WastesB-8) | alive at 2306 s: mined 9+ nether gold ore, 4 ingots, 0 pearls; drifted to a fortress; the iron pickaxe broke |

**Fixes:** the biome start waits for generation and searches the whole height of several located areas (`9b91d4b`,
`bc86c29`, `838b058`); start beside piglins (`3ece0d6`); plan lines for ghasts, steps and magma cubes (`5e9344e`,
`4493f36`, `af0a963`); `drop n=` (`1318e3c`); gold from nuggets and the gold-mining segment (`b6c8bad`); the plan
reaches the model whole (it was cut to 300 characters) and the audit fixes (`a7fbe63`, `77dbc0e`); a roofed start
preferred, not required (`063a83a`, `2009e86`).

### 4.10 10-18: from-scratch Astra runs, lockstep game time and the fight action

Full record: [LOCKSTEP_AND_FIGHT.md](LOCKSTEP_AND_FIGHT.md).

**From-scratch runs** (`FULL_rsg_lives`: fresh world, deaths do not end the attempt, GPT-6-Astra over the user's Codex
login). Both ended on the supervisor's 90-minute IGT cap (`timeout_cap`), not the segment's 4 h budget:

| Game | Result |
|---|---|
| RSG-1 | 5393 s IGT, 3 deaths, alive; iron pickaxe, water bucket, flint and steel, shield, boat, furnace; no portal; 893 decisions, 6.1 h wall |
| RSGB-1 | 5390 s IGT, 3 deaths; ocean spawn, almost empty inventory, swimming at the end; 732 decisions, 5.6 h wall |

None of the clipped fights in these runs dealt damage, and actions spent far more game time than they needed.

**Lockstep game time** (`39105a7`, `3c9ab9d`, `c2f62b8`): the world stays frozen and time passes only through
`tick.step`, after an input barrier. Measured through the whole stack:

| Action | Ticks |
|---|---|
| look, scan | 0 |
| wait N | N |
| use / attack | 1 |
| move 20 (look-ahead included) | 20 |
| hit ×3, gap 12 | 25 |
| inventory click | 1-4 |

**The fight action** (`437320c` to `fbc192f`): a per-tick loop in lockstep (2-tick steps) that tracks the mob with SAM 2,
keeps the crosshair on it, walks in with the shield up within 4 blocks, swings when the weapon has recharged, and hands
back to the pilot when the mob is lost or something out of view hits the player. The pilot names the mob with
`fight box=U0/V0/U1/V1`.

| Bench (stone sword + shield, one mob, scripted aim) | Result |
|---|---|
| Zombie (24 trials, code changing) | from the box-prompt fix on, most ended after 4-5 hurt flashes in 55-160 ticks with 0-2 HP lost; two "cannot close in" |
| Skeleton (17) | about 3 kills in the last 7; it backs off and shoots ("cannot close in" at 6-8 blocks) or the track is lost |
| Spider (4) | poor: 22-31 swings for 0-1 seen hurt flash, 9-15 HP lost (one oracle-confirmed kill) |
| Zombie, Astra pilot (1) | the box was right; the track held to point-blank, then moved onto the leaves overhead and aimed at the sky (12 swings, 2 hurt flashes, 20 → 16 HP) |

Paused there by the user. Next: an aim band so the track cannot climb into leaves or sky, then the piloted benches and a
night in the open.

Videos (live/videos/rsg_astra_2026-10-18; the `recordings` branch): both games' timelapses and 5 real-speed fight clips.

### 4.11 10-19/20: fixes from the Astra runs, and the first blaze rods

**From-scratch Astra runs** (`FULL_rsg_lives`, GPT-6-Astra): RSG-2 played 1,817 actions (~26 min IGT, one lava death) and then sat
frozen on a focus pause until it was stopped. RSG-3 to RSG-8 were short checks stopped for fixes: lockstep reads after a turn
wait one tick (`2a102bd`), plants count as ground in the look-ahead (`6f24621`), and fights and hits swing only while F3 names
an entity under the crosshair (`6e523b0`; the user saw swings at the grass).

**Fortress with fire resistance** (`FORTRESS_rods_fireres`: a fresh vanilla world, a real fortress, ~6 blocks from a blaze
spawner, 8 min of fire resistance plus one potion, GPT-6-Astra):

| Game | Result |
|---|---|
| FortF-1, FortF-2 | stopped early: the disk at 527 MB (swap), then 47 swings held back (the swing gate read the crosshair before the aim turn; `7e7c8bc`) |
| FortF-3 | dead at 41 s IGT: two blazes in melee, ~3.5 HP/s through fire resistance (`98f2e92`: re-anchor on F3, step back under melee) |
| FortF-4 | stopped by a focus pause; 0 rods, ~45 swings held behind the balcony fence (`9d4c406`: hand back with the reason) |
| FortF-5 | **4 of 7 rods** in 20 fights, then dead at 276 s IGT: a "move; use ticks=100" decided right after a hit ran on through two blazes' melee (16 → 7) and the knockback took it off the platform (`d2fe987`) |

### 4.12 10-21: Opus 5.5 from a fresh world to the Nether with the full kit (RSG-9)

`FULL_rsg_nether_gold` (`f473d2c`): a fresh vanilla world (RSG-9, seed 3734618829051467594, Easy), Opus 5.5 under lockstep,
deaths allowed; the goal: the Nether with the full kit (wood and stone tools, iron pickaxe, water bucket, flint and steel, shield,
bed, boat, 64 cobblestone, food), then gold mined safely there. Checkpoints of the world every 15 minutes.

- The overworld kit, then a portal lit at **67 min IGT** (its own cast), and through it with the full kit: the first from-scratch run
  to reach the Nether.
- In the Nether: gold boots made and worn, then a stalled tunnel left a head block; the model broke it with a raw `attack` and a
  pocket of lava poured onto the player (17 → 0). Gold before it: 4 ingots, 38 nuggets and the boots.
- The attempt ended alive at 5,396 s IGT on the supervisor's 90-minute cap, which overrode the segment's 4 h budget (`291c0f9`).

### 4.13 10-22: the cloud machine, RSG-9 in the Nether, the pie-ray, and the fortress

**A cloud machine.** The harness moved to a friend's EC2 instance (8 vCPU, no GPU: Mesa llvmpipe at 6-60 fps, Xvfb, 1280×720 at
GUI scale 2): Linux support (`09d8a89`), frame and turn settles in client frames (`7a70ed4`, `d987cb7`), the low-fps input
guard on macOS only (`82eb624`). The Claude sessions run on the user's Mac through a bridge (an allow-listed `claude` over an ssh
reverse tunnel; `f5f0406`, `78aa515`, `024efdf`, `bcbad36`). A monitor pane showed CPU, processes and the live frame.

**RSG-9 carried on** (Opus 5.5) from its checkpoints, restored only after a real fix, with the attempt's own notes carried into the
goal (`300ffd8`). Its deaths and what changed:

| Death | Cause | Fix |
|---|---|---|
| lava, tunnelling (twice) | a source in the wall beside a cell the tunnel had just opened ran down the corridor | the walls beside open cells probed when the feet's light rises (`fb88f21`, `3403bb6`) |
| fall, 24 blocks | a fight walked toward a magma cube below and off a crevice edge | a walk-in toward a lower mob is crouched (`6394010`) |
| fall, 18 blocks | a crouched move left drift; opening the inventory let go of the crouch | an 8-tick brake (`e439b0e`) |
| fall, 25 blocks | an 8-tick step into a 1×1 hole taken for a 3-block drop | every forward move looks along its path (`4cfa6a4`) |
| lava (twice, one save) | a source beside the 2nd lead cell flowed in before the checks after the lead; the hit cancelled the tunnel; escape moves stopped at each fire tick | light read after every break, retreat to an open side, damage memory for escapes (`e133044`, `2999bda`) |
| wither, at a fortress | no pickaxe, so it walked the fortress roof; blaze fire, a wither skeleton, no food | goal: tools and food first (`7ecda46`) |
| skeleton, at a fortress (twice) | it bridged over the fortress; the fight made 0 swings (a profiler chart left open hid F3's Targeted Entity) and kept the shield down beyond 4 blocks | chart closed (`7fff1de`); shield up against archers (`31dbd59`); bridges over a fortress refused (`19bd588`) |
| zombie at night (twice) | one `mine_at` break went on through the hits and knockback, 20 → 0 | the break runs under the dig watcher (`4ede01c`) |

**Best stretch:** 2 h 40 min without a death (attempt 122335): 10 gold ingots and 20 nuggets, and **1 ender pearl**: the model tried the
boat trap the user suggested on a calm enderman in a warped forest (`3c8674b`); it never sat in the boat, the fight that followed
ended with the enderman dead and the pearl picked up. The tunnel's new lava stop fired live (cell plugged, a step back, 20 HP).

**The pie-ray** ([PIE_RAY.md](PIE_RAY.md)): presence works on every arrival (an automatic scan); a bearing from the block-entity draw
window, ~±15° against the save's block entities; two scans cross to a position ~25-40 blocks off at ~90 blocks. The scan lets the
world run only for the presence read, behind a wall-clock watchdog (`b52912e`); 9-12 s IGT. The render-distance boost to 16
stalled the CPU renderer three times and is off on this machine.

**The fortress.** pie_scan and a second bearing found it; then the user set the next leg: **approach it from under, mine up to the
spawner from below, and take pearls from warped-forest endermen** instead of long mining (`FULL_rsg_nether_rods_pearls`, `e76af91`:
12 pearls and 7 rods). The run is in that leg now, rebuilding its tools in the Overworld after the deaths above.

Videos (the `recordings` branch): `timelapse_rsg9_night.mp4` (2:24, the gold hunt, the pearl and the fortress) and
`timelapse_rsg9_r11.mp4` (1:34, the tunnel under, the lost pickaxe, the fortress death and the Overworld rebuild).

## 5. Alternative models and learned controllers

Three kinds of experiment ran alongside the live work:

1. **Which language model decides.** Sonnet, Haiku, Fable, Opus and GPT-6-Sol were all tried.
2. **Learned low-level controllers** ("Track B"). Pretrained Minecraft policies (VPT, STEVE-1, ROCKET-3) were tried as a
   replacement for the scripted motor, while the LLM still decides.
3. **Other learned or measured components**, built and measured offline.

```mermaid
flowchart TB
    LLM["LLM decides what to do<br/>(Claude / GPT)"] --> Q{"Who moves<br/>the body?"}
    Q -->|"A · scripted motor (used live)"| S["Exact turns, walks, breaks<br/>aim 0.3° · walk 0.25 block"]
    Q -->|"B · VPT (offline only)"| V["Imitates human play<br/>no goal input"]
    Q -->|"C · STEVE-1 (offline only)"| ST["VPT + goal prompt<br/>'chop a tree' / 'mine stone'"]
    Q -->|"D · ROCKET-3 + SAM 2 (offline only)"| R["Claude points at a pixel<br/>SAM 2 masks it · ROCKET-3 acts on it"]
    classDef live fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20
    classDef off fill:#fff3e0,stroke:#ef6c00,color:#e65100
    class S live
    class V,ST,R off
```

### 5.1 Language models as the decider

| Model | Where it decided | Offline evidence (replays of saved decision points, graded blind by Opus, 1-10) | Live evidence | Verdict |
|---|---|---|---|---|
| **Sonnet 5.5** | Commander programs and critic; Direct v1 (stateless, every step); the vision spotter | Direct v1 as run live: **2.8-3.3** | 10-06/07 night: 0/20 stage passes (with Opus on escalation) | Replaced |
| **Haiku 4.5** | Commander "glances" (cheap frame checks between steps) | - | Part of the 10-06/07 Commander arm | Dropped with the Commander |
| **Fable 5.1** | Direct v2 on 10-07 (14:40-22:35); `pure-fable` arm 10-09/10 | Same packets, stateless: **4.2-4.7**; one persistent session: **5.6-6.6**, then **6.95-7.2** with the tuned prompt; advisory-control replay: 6.46 guarded / 6.60 advisory | 2 full runs: full kit reached, no lava found, no portal (one ended by the old $ cap at 2,630 s IGT); 3 CONTINUE runs and 1 S2 run: no portal | Opus preferred |
| **Opus 5.5** | Direct v2 since 10-07 22:35 (default) | Same advisory replay: **6.89** guarded / **6.79** advisory, ahead of Fable in both | Every pass and both lit portals so far; 5-8 s per decision | **Default** |
| **GPT-6-Sol** (Codex CLI, ChatGPT login, effort high) | `pure-sol` arm, 10-11 to 10-13 | - | About 19 s per decision; 2 random-spawn runs (1 lava death, 1 hit the 4 h real-time cap mid-cast); 3 continue runs took a frame from 0 to 8/10 obsidian | Comparison arm |

**What the replays showed** (`docs/DECISIONS.md` 10-07 19:00 [direct2-replay]):
- The gap between live Direct v1 and a strong model was mostly the harness. Stateless calls repeated failed approaches;
  for example, v1 used `gather` in 10-15 of 41 steps where v2 used it 0-1 times.
- One persistent conversation plus a tuned prompt more than doubled the score.

**Context on/off replay** (10-08, 20 saved points where the agent wandered or repeated a failure, 120 calls). This compared the progression ladder (NEXT) off and on:

| Measure | NEXT off | NEXT on |
|---|---|---|
| Picks the right next milestone | 35/40 | **40/40** |
| Good tactic | 37/80 (46%) | **68/80 (85%)** |
| Repeats a failing action | 17/40 | **2/40** |
| Wanders | 7/40 | **1/40** |

### 5.2 Learned low-level controllers (Track B): offline only

**Idea:** keep the LLM deciding *what* to do, and let a pretrained Minecraft policy do the fiddly *how* (approach a
trunk, chop, mine). Everything below was measured offline on the Mac (M-series, MPS) on saved frames from our own live
runs. **None of these models ever drove a live attempt.**

| Model | Source | Size | Licence / how it is used | Steering |
|---|---|---|---|---|
| VPT foundation 1x | OpenAI, 2022 | 71M params | MIT; vendored in `third_party/vpt` | None (just plays) |
| VPT rl-from-early-game 2x | OpenAI | 248M params | MIT | None |
| STEVE-1 | 2023 | VPT 2x + goal prior | No licence: private research only; the conditioning layer is re-implemented | Visual goal prompts ("wood", "dig"); text needs the CLIP tokenizer, which was not downloaded |
| MineCLIP | MineDojo | 605 MB weights | MIT | STEVE-1's goal embeddings |
| ROCKET-3-1.5x + SAM 2.1-tiny | CraftJarvis 2026, Meta | 187M + SAM tiny | Checkpoint MIT; code has no licence, so the model was rebuilt from the paper, matching upstream outputs to ~1e-5 | Claude picks a pixel, SAM 2 masks the object, ROCKET-3 hunts / mines / uses / approaches it |

**Latency per decision** (MPS fp32, steady state, Mac under load; `results/learned_policies/`):

| Model | p50 | p95 | Fits the 50 ms game tick? |
|---|---|---|---|
| VPT 1x | 34 ms | 66 ms | Yes (only one that does) |
| VPT 2x | 57 ms | 83 ms | No |
| STEVE-1 (CFG batch of 2) | 54 ms | 68 ms | No |
| ROCKET-3 (goal cached / re-encoded each step) | 78 / 105 ms | 132 / 123 ms | No |

**Open-loop probe:** 33 hand-labelled live frames, each fed 16 times and reset, over 2 seeds.

| Model | P(attack), log under crosshair | P(attack), no tree | Turn toward a tree on the left | Turn toward a tree on the right |
|---|---|---|---|---|
| VPT 1x | 0.13 | 0.00 | +0.27° | +0.25° |
| VPT 2x | 0.37 | 0.09 | −0.42° | −0.08° |
| **STEVE-1 "wood"** | **0.63** | 0.04 | **−6.1°** (correct) | +1.7° (mixed) |
| STEVE-1 "dig" | 0.29 | 0.67 | −4.2° | −7.7° (pitches down, digs) |

**Sequence replay:** 186 live frames from four S1 attempts, with recurrent state carried through each attempt.

| Model / prompt | P(attack), log in reach | P(attack), ground | Attack AUC (log vs ground) | Camera |
|---|---|---|---|---|
| STEVE-1 "chop a tree" | 0.82 | 0.54 | 0.72 | Nearly still on a log; often pitches up toward the trunk |
| STEVE-1 "mine stone" | 0.64 | 0.85 | 0.30 | Pitches down and digs; looks *away* from stone walls |
| VPT 2x | 0.41 | 0.14 | 0.78 | Small, undirected moves |

**Camera closed loop:** a virtual FOV-70 camera inside saved frames, the model turning it. 60 trials per condition.

| Condition | Reached a log | Median decisions | Time on a log | Angle to log, start → end |
|---|---|---|---|---|
| STEVE-1 "chop a tree" | 0.57 | **5** | **0.36** | 15.1° → 6.8° |
| VPT 2x | 0.54 | 20 | 0.25 | 15.1° → 6.0° |
| Random-sign control | 0.54 | 15 | 0.21 | 15.1° → 13.2° |
| STEVE-1 "mine stone" | 0.22 | 3.5 | 0.08 | 15.1° → 23.1° |
| Stand still | 0.00 | - | 0.00 | 15.1° → 15.1° |

**ROCKET-3 aiming test** (saved frames, aiming only): it reached **16 of 39** targets and held the attack on only **4**.
It is weakest at exactly the find-and-aim part the scripted motor already does to 0.3°.

**Wall-time cost** of running them in the pause tier: about 1.5 s of pause, resume and capture per chunk dominates
inference. With k game ticks per decision, one minute of game time costs about 9 min of real time at k=4, 5 min at k=8
and 2.6 min at k=20. The coded runs managed 1.0-2.4x real time.

**Verdict and what never ran:**
- **Best result:** STEVE-1 "chop a tree" reaches a log 3-4x faster than random turning and attacks it reliably, but it
  does **not reach logs more often** than random turning. "Mine stone" digs straight down. Plain VPT barely steers.
  ROCKET-3 is a decent finisher, not a finder.
- **Planned role:** a *finisher* (the LLM picks the target, the scripted motor walks and aims, the model mines). The
  fair live test was built: `rsg/policy_vpt/tick_loop.py` runs one model step per game tick at FOV 70 with no F3, and
  gives 10 chop tries each to STEVE-1, VPT 2x and VPT 1x. The ROCKET bench was built too (`rsg bench run T1 --executor rocket`).
- **Neither live test ever ran.** The Mac had too little free memory with the game open; the 10-07 reboot then wiped
  the test driver; after that the project moved to LLM control with written guidance.
- **Weights stay local** (VPT 2.1 GB, STEVE-1 961 MB, MineCLIP 605 MB, ROCKET-3 715 MB, SAM 2.1 149 MB) and are not
  in the repo. The code (`rsg/policy_vpt`, `rsg/policy_rocket`), tests and the result JSONs are.

### 5.3 Other components built and measured offline (not adopted)

| Component | What it does | Measured result | Status |
|---|---|---|---|
| Learned hazard detector | YOLO-style detector for lava, fire and fireballs, trained on practice-mod labels (`rsg/training/detector_train.py`) | Never trained: the Mac ran out of memory with the game open | Pixel rules used instead: false lava/fire detections on 49 live frames went from 588 regions to 0, and the F3-mask fix raised the checked view from 4% to 29% |
| Training tooling | Inverse-dynamics labelling (IDM), DAgger, VPT fine-tuning losses, a tick-stepped environment, label projection | Unit-tested; no training run | Parked |
| Danger sentinel | Instant coded first aid (water clutch, step back), then freeze and tell the model | Sim ledge falls of 6-30 blocks: **9/13 landed unhurt** with it, **0/13** (3 deaths) without | Not adopted (safety moved to advice) |
| Precise stronghold finder | Exact yaw from mouse counts + sub-pixel eye-of-ender tracking | Sim: exact stronghold chunk from 2 throws **100%** vs 82.5% | Needs a mouse-sensitivity change; never run live |
| Coded long-range search | Spiral / frontier search for structures and biomes | Toy worlds: fortress **53% vs 28%**, village **61% vs 35%** | Never run live |
| Spatial memory (MAP) | Compact explored-area map + loop detector | Tuned on 135 saved attempts: section 220 → ≤73 tokens; stuck episodes caught 2/4 → 3/4 | On in the pure arm |

### 5.4 Prior art studied

- **Design research** (`research/`, 3 reports and 20 notes, 10-03 to 10-06): other Minecraft agents and their claims
  (for example, press reports of Vals AI's 141-hour GPT-6 "Astra" run, which got 6 blaze rods and 3 pearls and found a
  warped forest), learned pixel agents (VPT, STEVE-1, ROCKET), scripted bots (Baritone, AltoClef), the RSG speedrun
  route and safe-completion strategies.
- **Mine-AI-MCP study** (10-08, `docs/research/MINE_AI_MCP.md`): another team's Opus 5 dragon kill. It is not a valid run
  under our rules (chosen seed, Mineflayer reading loaded chunks, 1.21.4). Lessons adopted: resumable skills,
  progress-based stopping, layered stuck detection, and turning every live failure into a sim fixture.

## 6. Deaths and stalls

| When | Attempt | What happened | Root cause | Harness or model | Status |
|---|---|---|---|---|---|
| 10-09 | S2 v5 (Opus) | mined stone next to unseen lava; lava poured in | opened a block beside lava | model + skill | break that releases lava re-seals (`af7736d`); guide: never dig toward lava sounds |
| 10-11 | KIT v2 (Opus) | walked off a basalt ledge on Nether arrival | arrival at an old ledge portal | world setup | old portal unlit (`a4561d7`) |
| 10-11 | KIT v3 (Opus) | coded `goto` walked into a lava pool | coded skill | harness | coded skills removed (lean mode) |
| 10-11 | KIT v6 (Opus) | slipped off a Nether ledge | sneak released with momentum | harness | 3-tick brake (`a4561d7`), crouch held always (`79da861`) |
| 10-13 | Sol spawn 1 | stepped onto a hole into a lava pocket | dug toward lava sounds | model | guide rule (`7dc9858`) |
| 10-13 | Opus continue | walked into its own lava flow | escape cut by low-health abort | harness | abort removed (`3955500`) |
| 10-13 | Opus spawn 5 | dug into a cave at a lava lake | pillar escape cancelled by threat alarm | harness | alarms are advice (`30bb52d`) |
| 10-13 | Opus spawn 7 | dungeon zombies + lava channel | combat in a dungeon | model / game | open |
| 10-13 | Opus game 2 | lava poured outside the frame, fall from a walkway into lava | cast water left running (model); crouch dropped on look/place (harness) | both | crouch fix (`79da861`); guide: never fetch lava while water is out |
| 10-14 | POOL v1 (Opus) | slid off the edge of its own pillar into lava, after entering the Nether | standing at a column edge | model | crouch pinned (`9db961f`, `7aa06c3`) |
| 10-15 | NETHER PieTest-1 (Opus) | mined a block holding back lava at Y 33 | dig beside the lava sea | model | `tunnel` / `stairs` with lava checks and sealing (`ce00ac2`, `3ddf03c`) |
| 10-16 | Fable runs 1-4 | falls: ledge, cliff, a jump off a shelf, a sprint-jump over a rise | walks on ground judged from frames | harness | look-ahead (`84f6a46`, `a84b9ab`; block by block `81b6220`) |
| 10-16 | Fable run 5 | stood in a lavafall's spreading flow | nothing reacted during the move | harness | lava back-out (`d88deb2`, `0a58eca`) |
| 10-16 | Fable run 7c | `tunnel` centred into the void at a bridge end | tunnel bug | harness | floor check (`6666486`) |
| 10-16 | Fable run 8 | dug straight up into a lava pocket | climbing by digging overhead | model | guide + `stairs` (`36b8848`, `3ddf03c`) |
| 10-16 | Fable run 9 | walked into netherrack fires and burned | fire is invisible to F3; the back-out never fired | harness | fire / lava stop, HUD fix (`0a58eca`) |
| 10-16 | Fable run 10c | hit by angry piglins in a bastion hall during one move | anger from gilded blackstone; no stop on a hit | both | a hit ends a move (`4bc0d26`); guide |
| 10-16 | Fable run 13 (vanilla) | a tunnel walked into a lava flow | digs had no damage stop | harness | dig guard (`4646007`) |
| 10-16 | Fable run 14 (vanilla) | skeleton and ghast, no sword | combat; a probed move ran the game 17 s | both | direct turns (`8188825`); sword first |
| 10-16 | Fable run 15 (vanilla) | a 10-block fall, then died at the bottom | look-ahead read a far wall as ground | harness | block-by-block look-ahead (`81b6220`) |
| 10-17 | pearls P1 (Fable) | the one kill knocked into lava; later a ghast blew it off a bridge into lava | a start among lava and 1-wide corridors | world setup + model | open-floor start (`3c1db2e`, `0fc2c3e`) |
| 10-17 | pearls P3, P5-P7, P9 | hit to death by provoked endermen (4-6 a blow while each action takes seconds) | provoking on purpose (the route guide said to); scans and walks that did not stop on a hit | both | never provoke (`5366c57`, `4702d02`); hits end waits and look-ahead walks (`d238565`, `b9c3aa4`) |
| 10-17 | pearls P8 | freed a boated enderman by breaking the boat with its hits | aim on the boat | model | hit at the chest from ~2.5 blocks (`46bf983`) |
| 10-17 | rods R1-R4 | blaze fire in the open on the way to the spawner | the shield never rose during a move; a 227-tick shelter | harness | shield held (`44ecd9b`); shelter sweep (`4fbbe83`, `e28128a`) |
| 10-17 | rods R5-R14 | blaze fire: knocked off the cell, fire at the feet, blazes over the open top, fights in the open | building cover under fire | both | crouched sweep (`3c64619`), roof (`8c26851`); rods paused |
| 10-20 | FortF-3 (Astra) | two blazes in melee through fire resistance | the track slid onto the fire overlay | harness | re-anchor on F3, step back under melee (`98f2e92`) |
| 10-20 | FortF-5 (Astra) | knocked off the platform by blazes after 4 rods | a hurt-response call ran on, 16 → 7 | harness | stops after 6 more health lost (`d2fe987`) |
| 10-21 | RSG-9 (Opus) | lava poured from a head block it attacked | a stalled tunnel left a head block | harness + model | tunnel cuts 3 ahead; a held attack that opens lava seals it (`11da98b`) |
| 10-22 | RSG-9 r2-r3 (Opus) | lava ran down the tunnel from a wall source (×2) | wall lava beside an opened cell | harness | wall probes, light rise (`fb88f21`, `3403bb6`) |
| 10-22 | RSG-9 r4 (Opus) | fight walked off a crevice edge, 24 blocks | walk-in toward a lower mob | harness | crouched walk-in (`6394010`) |
| 10-22 | RSG-9 r5 (Opus) | slid off a corner after the inventory opened, 18 blocks | 3-tick crouch brake | harness | 8 ticks (`e439b0e`) |
| 10-22 | RSG-9 r6 (Opus) | stepped into a 25-block shaft | short moves not looked along | harness + model | every forward move probed (`4cfa6a4`) |
| 10-22 | RSG-9 r8-r9 (Opus) | lava breach beside the 2nd lead cell (×2, one save) | checks only after the lead; the hit cancelled the tunnel; escapes cut | harness | `e133044`, `2999bda` |
| 10-22 | RSG-9 r10 (Opus) | wither and fire on a fortress roof | no pickaxe, so over the top | model | goal order (`7ecda46`) |
| 10-22 | RSG-9 r11 (Opus) | skeleton at the fortress after a bridge over it | chart left open (0 swings); shield down at 5 blocks | harness + model | `7fff1de`, `31dbd59`, `19bd588` |
| 10-22 | RSG-9 r11 (Opus) | zombie at night while chopping (×2) | one break ran through the hits | harness + model | `4ede01c`; goal: shelter at night (`5e5cf26`) |

| Stall | Cost | Fix |
|---|---|---|
| Cast water flooding 1-wide tunnels | hours across 3 attempts | guide: dig a room first, scoop water back, abandon a ruined site |
| $60 shadow-cost cap ended a run | a 2.5 h attempt | no shadow cap for the pure arms (`d6d76af`) |
| Inventory screen left open by a timed-out `reread` | 4 decisions of refused input | 5 s budget (`302d0f4`) |
| Bucket filled, then poured back on the next step | several wasted lava trips | the frame after a click waits for a fresh image (`0b41262`) |
| Pillar failing in water | trapped in its own cast | jump held until the feet clear a block (`5c4094c`) |
| Mining bare-handed with a bucket held | 33 s IGT for one block | best hotbar tool (`11a9f98`) |
| Crouch kept on in the Nether: ~1 block per decision | runs 5-6 (10-16) | travel standing in probed sprints (`b47b3fa`) |
| Netherrack dug by hand, ~2 blocks per decision | runs 6-8 | `tunnel` / `stairs` actions (`43cee14`, `3ddf03c`) |
| pie_scan: 26 s of game time each, 14 % of all IGT | every 10-16 run | frozen chart reads (`2987d0b`) |
| Blind inventory clicks (~100 decisions) | barter practice | container screens shown (`6d5951c`); slot ids (`c983c34`) |
| Pickaxes worn out by the trench tunnel | run 11 | 1x2 cut, cheapest pickaxe (`ce00ac2`, `9fb5031`) |
| Game thrashing after 8 h up (swap 27/28 GB) | run 11b | relaunch the game |
| Every launch waited the full 600 s (`world_loaded` read at the wrong level) | ~10 min per run (10-17) | `2eb3459`; wait for the in-game screen |
| Frame "lava" on orange warped fungus stopped every move at 0 ticks | pearls P10-P11 | one F3 look before a lava reading blocks a move (`a64b301`) |
| Look-ahead: a 60-tick sprint used 700+ ticks of game time | every probed walk | coarse looks first, ground plants are ground (`8e63164`, `54c9efc`) |
| Skill budgets ran out on a wall-time clock (a 45-tick walk over 661) | rods R7 and others | clock from server ticks (`e34ede2`) |
| A pie_scan boosted to render distance 16 stalled the CPU renderer ("no frame") | 3 attempts (10-22) | boost only at a known 30+ fps, off on the cloud machine; wall-clock watchdog (`94b06ec`, `b52912e`) |
| The 90-minute ruleset cap ended a 4 h segment alive | RSG-9 (10-21) | segments end on their own budget (`291c0f9`) |
| A profiler chart left open hid F3's Targeted Entity for hours | 10-22 | read F3's own "Pie [shift]" line; closed before every action (`7fff1de`) |
| An attempt ran with no model (the bridge's ssh tunnel reconnected at launch) | 10-22 | the login probe retries (`bcbad36`) |
| Checkpoints held only the last autosave (`save-all` needs op level 4) | 10-22 | copy on each autosave (live/overnight/checkpoint_world.sh) |

## 7. Fix log (by area)

<details><summary>Perception and input</summary>

- `abff0fd` exact mod turns, frozen crosshair grid, 2 s input heartbeat, 60 fps lean profile
- `c464b79` detectors mask only the F3 text lines (crosshair cell 0/95 → 95/95)
- `a721463` portal lava read on the F3 line under the pixel reading
- `497f79d` stitched scan pictures
- `0b41262` held use/attack marks input, so the next frame shows the result
- `302d0f4` reread budget 2 → 5 s

</details>

<details><summary>Motor and actions</summary>

- `40aba98` frozen reads under tick freeze (dig 187.8 → 56.3 ticks per block)
- `94cc07c` walks stop before fire; breaks re-aim; covered faces
- `7383af6` centring never turns
- `a4561d7` sneak mode with a 3-tick brake
- `1899cd8` `pillar`, `swap_hands`, shield while moving
- `5c4094c` pillar holds jump until the feet clear a block
- `11a9f98` mine_target picks the best tool
- `79da861` crouch held through every action in sneak mode

</details>

<details><summary>Control and safety (removed, mostly)</summary>

- `1fd042f` lava gate: seen lava refuses, unseen columns only in the Nether
- `917b34a` `c10da20` `5443f26` `2a74053` `8e0f245` `ee7d880` `b737eb5` safety cuts: deadlines, stalls, reflexes, sneak scope, crafting, advisories, budgets
- `0546c1d` `c80bc2f` minimal-safety switch
- `a78891a` alarms are advice in the pure arm
- `9da3133` STALLED terminal off for the pure arm
- `9a0e30a` game time ends an attempt, not call counts or the $ cap
- `ca2d93f` `6d66054` safety "none": no gates, hazard gates, damage or fall stops
- `2018df6` refusal warnings stay out of action results
- `3955500` no low-health abort; `30bb52d` threat and damage alarms never pause or cancel
- `d6d76af` no shadow-$ cap per attempt

</details>

<details><summary>Decision layer and context</summary>

- `fd6475b` Commander, Direct v1/v2, objective tree, progression context, spatial memory, sentinel (snapshot)
- `e774105` early-game study flags R1-R6 + F1
- `05e0054` optional milestones never NEXT/TREE's current step
- `4014825` portal failures at a found pool say how to go on there
- `2eeec8d` route guide as written advice
- `6a7c117` lean pure control: basic actions only
- `2b06b3f` `32d0321` Codex session provider (GPT-6-Sol)
- `497f79d` longer run memory, Codex per-turn usage
- `6d52899` lean contract: mine_at / mine_target stop at the break
- `29bcabc` `5c4094c` `163b7f6` `7dc9858` `99062aa` route guide: landing-block check, own currents, rooms before casting, never dig toward lava sounds, staircase cycle, step-by-step portal
- `0b41262` contract: a bucket toggles

</details>

<details><summary>Harness and segments</summary>

- `2f64a6c` `4b445d7` pure and pure-fable arms
- `3435193` `675f984` `1861735` run_single `--variants`, `--wall-budget`, `--igt-budget`
- `e660098` no model calls while the operator pause holds
- `2eeec8d` KIT_to_pearls; `ca2d93f` CONTINUE segments; `b16b953` carried notes
- `a210f3f` memory-guard override for two instances
- the cleanup waves A1, A2 and B (`ad57cd5` `da866d1` `14a8174`)

</details>

<details><summary>Nether (10-14 to 10-16)</summary>

- `9db961f` `7aa06c3` pinned crouch (held across actions and decisions; screen clicks let go of it)
- `66bed6c` `245e958` exact moves; `bridge`; timed `pillar`; NETHER_to_pearls; gold boots in the kit
- `cac41e6` `6f9d664` `58c70f1` `1cf97d5` pie_scan (the pie-ray) as a lean action; terminal launcher; new worlds
- `14d1f2b` the Nether starts crouched; IN THE AIR after a fall
- `84f6a46` `b5a0a98` `a84b9ab` `9a74f58` `24c3087` `8188825` `81b6220` the walking look-ahead, now block by block with top-face hits
- `d88deb2` `0a58eca` lava / fire back-out, walks stop before seen fire or lava
- `43cee14` `94d5c2c` `6666486` `e5536d3` `ce00ac2` `9fb5031` `tunnel` (1x2 cut, holes filled, floor checked, cheapest pickaxe)
- `3ddf03c` `36b8848` `stairs`, never dig straight up
- `9c3ab9f` axis actions refuse a diagonal facing
- `4bc0d26` `4646007` a new hit ends a move or a dig; digs back out of lava
- `c983c34` `6d5951c` `reread` lists slot ids; the model sees container screens
- `c915b49` `ee0699b` `6103751` pie_scan range ~175 blocks; route guide: bastion gold, bartering, brutes, gilded blackstone
- `2987d0b` pie_scan reads the chart with the world frozen
- `5305add` `5278c53` `ed2ae3b` NETHER_continue; NETHER_to_rods + the offline structure locator; vanilla rules in new worlds

</details>

<details><summary>Lockstep, fights, the cloud machine and RSG-9 (10-19 to 10-22)</summary>

- `2a102bd` `6f24621` lockstep reads a tick after a turn; plants in the look-ahead
- `6e523b0` `5f44ca5` `7e7c8bc` `98f2e92` `9d4c406` fights: swing only on F3's Targeted Entity, real mob sizes, re-read after the aim, re-anchor, hand back with the reason
- `d2fe987` a hurt response stops after 6 more health lost
- `5c03c72` a run ends with its record under 2 GB free disk
- `f473d2c` `300ffd8` `291c0f9` FULL_rsg_nether_gold; continue form with carry notes; segments end on their own budget
- `09d8a89` `9bf4c4d` `7a70ed4` `d987cb7` `82eb624` Linux and the cloud machine (frame settles, fresh frames after input)
- `f5f0406` `78aa515` `024efdf` `bcbad36` the Claude bridge
- `11da98b` `fb88f21` `3403bb6` `2999bda` tunnel lava: 3-cell lead, wall probes, light read after every break, plug and retreat to an open side
- `e133044` lava escapes: damage memory, a dig hit backs out, only lava ahead refuses a move while hurt
- `6394010` `e439b0e` `4cfa6a4` falls: crouched walk-in to a lower mob, 8-tick crouch brake, every forward move probed
- `60545d6` `1b54843` `2035083` `21c00f1` `39e2d79` `b852813` `97d2820` `b52912e` pie_scan under lockstep: presence, the draw-window bearing, timeouts, cleanup, watchdog
- `94b06ec` `fcd8c5b` `2173935` render-distance boost only at a known 30+ fps (off on the cloud machine)
- `e4cfa8f` hotbar from the full read at GUI scale 2
- `460de62` the world left frozen when an attempt ends
- `7fff1de` profiler chart closed before every action
- `31dbd59` `19bd588` `4ede01c` shield up against archers; no bridges over a fortress; breaks watched for hits
- `3c8674b` `e76af91` `7ecda46` `5e5cf26` goals: boat-trap pearls; rods from under the fortress; tools and food first; nights in shelter

</details>

## 8. Lessons

1. **Interventions hurt more than they helped.** The first S1 passes came when guards, gates and interrupts were removed.
   Several deaths on 10-11 and 10-13 were survivable moments made fatal by an abort, a cancel or a released key.
2. **Small verbs + written recipes beat big coded skills.** The ~1,000-line `build_portal` failed on each new layout.
   The model built and lit a portal with basic actions and a written recipe.
3. **The harness must not lie about the body.** Two silent mismatches caused real damage:
   - stale frames after a click made the model undo its own bucket fill;
   - "sneak on" did not actually hold crouch outside moves.
   The model reasons correctly from what it is shown, so the fix is accurate feedback, not more rules.
4. **Finding lava is the real time sink.** A surface pool was never seen from a random spawn. Underground lava lakes (Y 10-12)
   are found by tunnelling, which is slow and risky.
5. **Water handling is the weakest skill.** Both models leave cast water running, then get pushed by it.
6. **Models differ in pace, not insight.** GPT-6-Sol is careful and slow (~19 s/step, 4 h for 25 min IGT). Opus is faster (5-8 s) and takes more risks near lava.
7. **Pretrained Minecraft policies did not transfer offline.** VPT-family models were trained at FOV 70, no F3, one action
   per tick and a small window; on our frames only STEVE-1 "chop a tree" showed useful aiming, and only as a finisher.
   The live fair test was built but never run.
8. **Notes and continuation matter.** CONTINUE runs resumed with the model's own last steps and notes (`overnight/carry.py`)
   pick up where the stuck run left off.
9. **A clean world is part of the experiment.** Runs 1-11 on 10-16 used worlds with mob spawning off (inherited from a
   template) and reused worlds where later runs found earlier tunnels. Every run now gets a fresh world with vanilla rules.
10. **Per-action checks beat advice for hazards the model cannot see.** Fable judged drops and fire from frames and was
   often wrong. Checks inside the actions (ground look-ahead, lava / fire stops, a hit ends a move) removed whole classes
   of deaths, as long as the checks themselves were tested on random terrain.
11. **Game time is spent between commands, not in thinking.** The world is frozen while the model thinks, but every body
   command is a ~0.2 s round trip while the world runs. A routine that looks, reads and clicks per block, or per probe
   pitch, costs 10-30x its sim tick count live (shelter 227 ticks; a look-ahead 700+ ticks a sprint). Measure with the
   server's ticks (the oracle), not a wall-time clock, and design actions as few long presses.
12. **The safe tactic is the one that never fights.** In the warped forest every pearls death came from a provoked
   enderman; the calm trap (walk up without looking at its head, boat on the ground beside it) killed without a hit
   taken. Guidance has to agree everywhere: a route-guide line saying "provoke it" outweighed the goal saying not to.

## 9. Open problems and next steps

- Combat: the `fight` action works on benches for zombies, less for skeletons and spiders; the tracker loses the mob at
  point-blank and to look-alikes, and has no ranged answer (ghasts, skeletons that back off). Next: an aim band, then
  piloted benches and a night in the open ([LOCKSTEP_AND_FIGHT.md](LOCKSTEP_AND_FIGHT.md)).
- The supervisor's 90-minute IGT cap ends full runs early; raise it or take it from the segment.
- Pearls: repeat the calm trap many times in one run (pick up every drop, keep the boats); fewer commands per action
  (one press per action, not look-read-click loops) so a provoked enderman gets fewer free hits.
- Blaze rods: cover that holds under fire (the roofed, crouched shelter is new and untested live past R14); an
  approach under cover (tunnel or shield up the whole way); fighting from a cell next to the spawner.
- Bartering from mined gold (W11 shows 48 ingots give 15 pearls; mining has reached 4 ingots).
- Travel speed: the tunnel still reads the screen after every block with the game running (~26 s wall per block).
- Verify live: frozen pie_scan reads, the block-by-block look-ahead, the dig guard.
- A behind view without turning (F5 front camera) instead of most 8-way scans.
- From a random spawn: faster lava search; a full random-spawn → lit portal run.

## 10. Reproduce

```bash
# fresh random spawn with the pre-portal kit, Opus deciding, game 1, spawn variant 4
RSG_LIVE_FRAME_PERIOD_S=30 PYTHONPATH=. .venv/bin/python scripts/run_single.py KIT_to_pearls direct2@pure --instance 1 --n 1 --variants 4
# continue a stuck world with the model's own notes carried over
python3 ../live/overnight/carry.py <attempt dir> ../live/overnight/carry.txt
RSG_CONTINUE_NOTE=../live/overnight/carry.txt PYTHONPATH=. .venv/bin/python scripts/run_single.py CONTINUE_to_pearls direct2@pure --instance 1 --n 1 --variants 0
# GPT-6-Sol instead of Opus: arm direct2@pure-sol
# Nether, rods first, Fable piloting, on a fresh screened world (vanilla rules)
.venv/bin/python scripts/nether_structures.py --screen 2000 --near 165 --far 110       # seeds with a fortress near the origin
.venv/bin/python scripts/new_world.py "$GAME_DIR" PieTest-4 Rods-9 --seed <seed>         # vanilla rules written
PYTHONPATH=. .venv/bin/python -m rsg.live.gamelaunch --instance 1 --world Rods-9 --wait 600
PYTHONPATH=. .venv/bin/python scripts/run_single.py NETHER_to_rods direct2@pure-fable --instance 1 --n 1 --variants 0
# watch for death / stall / pause / end
python3 -I ../live/overnight/watch.py ../live/attempts/i1 --attempt <attempt dir> --stuck-ticks 2400
# pause / resume both games
PYTHONPATH=. .venv/bin/python -m rsg operator pause
PYTHONPATH=. .venv/bin/python -m rsg operator resume
```

More detail:
- [DECISIONS.md](DECISIONS.md): why each change was made.
- [DEBT.md](DEBT.md): what is knowingly left.
- [SYSTEM_OVERVIEW.md](SYSTEM_OVERVIEW.md) and [DIRECT_V2.md](DIRECT_V2.md): how the system works.
- Night reports (outside the repo): `live/night/MORNING_REPORT.md` (10-07), `NIGHT_2026-10-09.md` and `NIGHT_2026-10-13.md`.

## Appendix: every attempt

Generated from `live/operator_log.md` and each attempt's `decisions.md` (`scripts/results_appendix.py`; attempts stopped before they wrote an end record show "not finalized"). Refused and crashed starts (setup errors) are left out. Rows from 10-22 ran on the cloud machine (times converted to the Mac's EDT).
"IGT" is in-game seconds. Policy `direct2` means Direct v2; the decider is the model on its first step. Commander and Direct v1
rows show no decider (programs and steps were Sonnet 5.5). Kit milestones (`ow.*`) are omitted because the kit already had them.

<details><summary>Show all 158 attempts</summary>

| ended | segment | game | policy | decider | spawn | outcome | IGT s | deaths | decisions | portal milestones |
|---|---|---|---|---|---|---|---|---|---|---|
| 2026-10-07 15:55 | S1_wood_to_stone | i1 | commander | - | - | failed (stalled stall level 3: no ledger progress for 603 s  | 524 | 0 | 0 |  |
| 2026-10-07 16:11 | S1_wood_to_stone | i1 | direct | - | - | timeout (IGT budget 600s used (600.4s)) | 600 | 0 | 0 |  |
| 2026-10-07 16:42 | S1_wood_to_stone | i1 | commander | - | - | timeout (IGT budget 600s used (600.3s)) | 600 | 0 | 0 |  |
| 2026-10-07 16:47 | smoke.chop_tree | i2 | coded | - | v0 | timeout (IGT budget 60s used (60.5s)) | 61 | 0 | 0 |  |
| 2026-10-07 16:49 | S1_wood_to_stone | i1 | direct | fable 5.1 | v1 | aborted (stopped by operator) | 232 | 0 | 9 |  |
| 2026-10-08 22:45 | S1_wood_to_stone | i2 | commander | - | v0 | timeout (IGT budget 600s used (600.5s)) | 601 | 0 | 0 |  |
| 2026-10-08 22:45 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 600s used (600.9s)) | 601 | 0 | 38 |  |
| 2026-10-08 22:54 | S1_wood_to_stone | i1 | commander | - | v1 | aborted (stopped by operator) | 335 | 0 | 0 |  |
| 2026-10-08 22:54 | S1_wood_to_stone | i2 | direct2 | opus 5.5 | v1 | aborted (stopped by operator) | 326 | 0 | 27 |  |
| 2026-10-08 22:55 | S1_wood_to_stone | i1 | commander | - | v3 | aborted (stopped by operator) | 8 | 0 | 0 |  |
| 2026-10-08 23:02 | smoke.motor_scan | i2 | coded | - | v0 | failed (smoke scan: 4v: wall 0.67s (max 0.773), turn 0.497s, | 5 | 0 | 0 |  |
| 2026-10-08 23:13 | smoke.motor_scan | i1 | coded | - | v0 | failed (smoke scan: 4v: wall 0.412s (max 0.532), turn 0.327s | 4 | 0 | 0 |  |
| 2026-10-08 23:30 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 600s used (600.4s)) | 600 | 0 | 41 |  |
| 2026-10-08 23:54 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v1 | timeout (IGT budget 600s used (600.0s)) | 600 | 0 | 80 |  |
| 2026-10-09 00:10 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v3 | timeout (IGT budget 600s used (600.8s)) | 601 | 0 | 40 |  |
| 2026-10-09 00:31 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v0 | passed (exit gate held: >= 1 of minecraft:stone_pickaxe AND  | 379 | 0 | 27 |  |
| 2026-10-09 00:38 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v1 | passed (exit gate held: >= 1 of minecraft:stone_pickaxe AND  | 276 | 0 | 20 |  |
| 2026-10-09 00:50 | S1_wood_to_stone | i1 | direct2 | opus 5.5 | v2 | passed (exit gate held: >= 1 of minecraft:stone_pickaxe AND  | 341 | 0 | 30 |  |
| 2026-10-09 01:36 | FULL_to_nether | i1 | direct2 | opus 5.5 | v4 | wall_timeout (wall budget 2700s used (IGT 942.5s)) | 943 | 0 | 195 |  |
| 2026-10-09 02:42 | FULL_to_nether | i1 | direct2 | opus 5.5 | v4 | timeout (IGT budget 1800s used (1800.0s)) | 1800 | 0 | 241 |  |
| 2026-10-09 04:35 | FULL_to_nether | i1 | direct2 | opus 5.5 | v4 | timeout (IGT budget 3600s used (3600.7s)) | 3601 | 0 | 433 |  |
| 2026-10-09 04:42 | S2_portal | i1 | direct2 | opus 5.5 | v0 | aborted (stopped by operator) | 180 | 0 | 16 |  |
| 2026-10-09 04:49 | S2_portal | i1 | direct2 | opus 5.5 | v0 | aborted (stopped by operator) | 203 | 0 | 19 |  |
| 2026-10-09 05:42 | FULL_to_nether | i1 | direct2 | opus 5.5 | v4 | aborted (stopped by operator) | 1463 | 0 | 128 |  |
| 2026-10-09 05:55 | S2_portal | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 300s used (300.5s)) | 300 | 0 | 24 |  |
| 2026-10-09 06:04 | S2_portal | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 300s used (300.6s)) | 301 | 0 | 18 | portal.lava_found |
| 2026-10-09 06:09 | S2_portal | i1 | direct2 | opus 5.5 | v0 | aborted (stopped by operator) | 170 | 0 | 7 |  |
| 2026-10-09 06:18 | S2_portal | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 300s used (300.8s)) | 301 | 0 | 5 |  |
| 2026-10-09 06:25 | S2_portal | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 300s used (300.9s)) | 301 | 0 | 6 |  |
| 2026-10-09 06:44 | S2_portal | i1 | direct2 | opus 5.5 | v0 | timeout (IGT budget 300s used (300.3s)) | 300 | 0 | 41 | portal.lava_found |
| 2026-10-09 06:57 | S2_portal | i1 | direct2 | opus 5.5 | v0 | failed (stalled stall level 3: no ledger progress for 452 s  | 476 | 0 | 17 |  |
| 2026-10-09 07:14 | S2_portal | i1 | direct2 | opus 5.5 | v0 | failed (stalled stall level 3: no ledger progress for 453 s  | 496 | 0 | 29 |  |
| 2026-10-09 08:06 | FULL_to_nether | i1 | direct2 | opus 5.5 | v4 | aborted (stopped by operator) | 1671 | 0 | 97 |  |
| 2026-10-09 09:00 | S2_portal | i1 | direct2 | opus 5.5 | v1 | timeout (IGT budget 600s used (600.5s)) | 601 | 0 | 181 | portal.lava_found |
| 2026-10-09 10:56 | S2_portal | i1 | direct2 | opus 5.5 | v1 | aborted (stopped by operator) | 562 | 0 | 38 | portal.lava_found |
| 2026-10-09 11:19 | S2_portal | i1 | direct2 | opus 5.5 | v2 | timeout (IGT budget 600s used (600.8s)) | 601 | 0 | 23 | portal.lava_found |
| 2026-10-09 11:49 | S2_portal | i1 | direct2 | fable 5.1 | v3 | timeout (IGT budget 600s used (600.5s)) | 601 | 0 | 45 |  |
| 2026-10-09 11:51 | S2_portal | i1 | direct2 | opus 5.5 | v5 | failed (death) | 33 | 1 | 8 |  |
| 2026-10-09 14:30 | FULL_to_nether | i1 | direct2 | fable 5.1 | v4 | failed (not_configured infra:budget: shadow budget spent: sh | 2630 | 0 | 367 |  |
| 2026-10-09 22:19 | FULL_to_nether | i1 | direct2 | fable 5.1 | v4 | timeout (IGT budget 3600s used (3600.2s)) | 3600 | 0 | 309 |  |
| 2026-10-10 12:49 | CONTINUE_to_nether | i1 | direct2 | fable 5.1 | v0 | timeout (IGT budget 1800s used (1800.9s)) | 1801 | 0 | 310 |  |
| 2026-10-11 01:21 | CONTINUE_to_nether | i1 | direct2 | fable 5.1 | v0 | aborted (stopped by operator) | 295 | 0 | 23 |  |
| 2026-10-11 01:29 | CONTINUE_to_nether | i1 | direct2 | fable 5.1 | v0 | aborted (stopped by operator) | 223 | 0 | 16 |  |
| 2026-10-11 01:34 | FRAME_to_pearls | i1 | direct2 | opus 5.5 | v0 | aborted (stopped by operator) | 47 | 0 | 12 | portal.entered_nether |
| 2026-10-11 01:36 | FRAME_to_pearls | i1 | direct2 | opus 5.5 | v1 | aborted (stopped by operator) | 36 | 0 | 13 | portal.entered_nether |
| 2026-10-11 05:27 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v1 | timeout (IGT budget 2400s used (2400.8s)) | 2401 | 0 | 215 |  |
| 2026-10-11 08:02 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v2 | failed (death) | 1816 | 1 | 236 | portal.entered_nether, portal.lit |
| 2026-10-11 09:50 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v3 | failed (death) | 1286 | 1 | 95 |  |
| 2026-10-11 14:34 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v5 | aborted (stopped by operator) | 1406 | 0 | 79 |  |
| 2026-10-11 18:15 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v6 | failed (death) | 1507 | 1 | 770 | portal.entered_nether |
| 2026-10-11 19:09 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v7 | aborted (stopped by operator) | 1 | 0 | 2 |  |
| 2026-10-11 20:13 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v7 | aborted (stopped by operator) | 1316 | 0 | 297 |  |
| 2026-10-11 20:23 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v0 | aborted (stopped by operator) | 80 | 0 | 48 |  |
| 2026-10-11 20:31 | KIT_to_pearls | i1 | direct2 | GPT-6-Sol | v0 | aborted (stopped by operator) | 17 | 0 | 22 |  |
| 2026-10-11 20:33 | KIT_to_pearls | i1 | direct2 | GPT-6-Sol | v7 | aborted (stopped by operator) | 19 | 0 | 4 |  |
| 2026-10-11 20:39 | KIT_to_pearls | i1 | direct2 | GPT-6-Sol | v0 | aborted (stopped by operator) | 24 | 0 | 26 |  |
| 2026-10-11 20:41 | KIT_to_pearls | i1 | direct2 | GPT-6-Sol | v7 | aborted (stopped by operator) | 17 | 0 | 4 |  |
| 2026-10-13 00:48 | KIT_to_pearls | i1 | direct2 | GPT-6-Sol | v0 | failed (timeout_cap IGT cap of 90 minutes reached) | 238 | 0 | 257 |  |
| 2026-10-13 01:51 | KIT_to_pearls | i2 | direct2 | GPT-6-Sol | v1 | failed (death) | 365 | 1 | 209 |  |
| 2026-10-13 02:07 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v3 | aborted (stopped by operator) | 741 | 0 | 376 |  |
| 2026-10-13 04:49 | CONTINUE_to_pearls | i1 | direct2 | opus 5.5 | v0 | failed (not_configured infra:budget: shadow budget spent: sh | 2262 | 0 | 823 |  |
| 2026-10-13 05:43 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v6 | aborted (stopped by operator) | 590 | 0 | 280 |  |
| 2026-10-13 05:52 | KIT_to_pearls | i2 | direct2 | GPT-6-Sol | v2 | wall_timeout (wall budget 14400s used (IGT 1492.3s)) | 1492 | 0 | 743 |  |
| 2026-10-13 06:08 | CONTINUE_to_pearls | i1 | direct2 | opus 5.5 | v0 | failed (death) | 181 | 1 | 121 |  |
| 2026-10-13 06:23 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v5 | failed (death) | 201 | 1 | 61 |  |
| 2026-10-13 06:25 | CONTINUE_to_pearls | i2 | direct2 | GPT-6-Sol | v0 | aborted (stopped by operator) | 139 | 0 | 99 |  |
| 2026-10-13 08:49 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v7 | failed (death) | 2074 | 1 | 783 |  |
| 2026-10-13 08:59 | CONTINUE_to_pearls | i2 | direct2 | GPT-6-Sol | v0 | aborted (stopped by operator) | 875 | 0 | 482 |  |
| 2026-10-13 09:52 | CONTINUE_to_pearls | i2 | direct2 | GPT-6-Sol | v0 | aborted (stopped by operator) | 63 | 0 | 41 |  |
| 2026-10-13 09:52 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v1 | aborted (stopped by operator) | 332 | 0 | 122 |  |
| 2026-10-13 15:48 | CONTINUE_to_pearls | i1 | direct2 | - | v0 | aborted (stopped by operator) |  | 0 | 0 |  |
| 2026-10-13 15:48 | CONTINUE_to_pearls | i2 | direct2 | - | v0 | aborted (stopped by operator) |  | 0 | 0 |  |
| 2026-10-13 16:15 | CONTINUE_to_pearls | i2 | direct2 | opus 5.5 | v0 | failed (death) | 256 | 1 | 99 |  |
| 2026-10-13 17:56 | KIT_to_pearls | i1 | direct2 | opus 5.5 | v4 | paused by the operator at Y 12 (run process later ended with the app session) | 874 | 0 | 340 |  |
| 2026-10-14 17:37 | POOL_to_pearls | i1 | direct2 | opus 5.5 | v1 | failed (death) | 993 | 1 | 394 | portal.entered_nether |
| 2026-10-15 12:13 | POOL_to_pearls | i1 | direct2 | gpt-6 astra | v3 | aborted (interrupted (CancelledError)) | 202 | 0 | 89 |  |
| 2026-10-15 16:14 | CONTINUE_to_pearls | i1 | direct2 | gpt-6 astra | v0 | wall_timeout (wall budget 14400s used (IGT 1310.15s)) | 1310 | 0 | 667 | portal.entered_nether, portal.respawn_set |
| 2026-10-15 17:50 | NETHER_to_pearls | i1 | direct2 | gpt-6 astra | v7 | stopped by operator (not finalized) |  | 0 | 72 | portal.entered_nether |
| 2026-10-15 20:17 | NETHER_to_pearls | i1 | direct2 | gpt-6 astra | v7 | stopped by operator (not finalized) |  | 0 | 274 | portal.entered_nether |
| 2026-10-15 22:40 | NETHER_to_pearls | i1 | direct2 | opus 5.5 | v1 | failed (death) | 1619 | 1 | 304 | portal.entered_nether |
| 2026-10-16 01:04 | NETHER_to_pearls | i1 | direct2 | gpt-6 astra | v1 | stopped by operator (not finalized) |  | 0 | 312 | portal.entered_nether |
| 2026-10-16 01:21 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | aborted (interrupted (CancelledError)) | 24 | 0 | 3 | portal.entered_nether |
| 2026-10-16 01:26 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | failed (death) | 36 | 1 | 5 | portal.entered_nether |
| 2026-10-16 01:28 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | aborted (interrupted (CancelledError)) | 42 | 0 | 4 | portal.entered_nether |
| 2026-10-16 01:31 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | failed (death) | 46 | 1 | 7 | portal.entered_nether |
| 2026-10-16 01:42 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v3 | failed (death) | 64 | 1 | 8 | portal.entered_nether |
| 2026-10-16 02:32 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v3 | failed (death) | 578 | 1 | 84 | portal.entered_nether |
| 2026-10-16 02:42 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | failed (death) | 56 | 1 | 4 | portal.entered_nether |
| 2026-10-16 03:29 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | failed (death) | 569 | 1 | 95 | portal.entered_nether |
| 2026-10-16 04:07 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | aborted (interrupted (CancelledError)) | 434 | 0 | 64 | portal.entered_nether |
| 2026-10-16 04:28 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | aborted (interrupted (CancelledError)) | 297 | 0 | 47 | portal.entered_nether |
| 2026-10-16 04:41 | NETHER_continue | i1 | direct2 | fable 5.1 | v0 | stopped by operator (not finalized) |  | 0 | 31 | portal.entered_nether |
| 2026-10-16 04:55 | NETHER_continue | i1 | direct2 | fable 5.1 | v0 | failed (death) | 139 | 1 | 16 | portal.entered_nether |
| 2026-10-16 05:34 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | failed (death) | 341 | 1 | 33 | portal.entered_nether |
| 2026-10-16 06:27 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | failed (death) | 757 | 1 | 64 | portal.entered_nether |
| 2026-10-16 07:04 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | aborted (interrupted (CancelledError)) | 519 | 0 | 26 | portal.entered_nether |
| 2026-10-16 07:36 | NETHER_continue | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 472 | 0 | 58 | portal.entered_nether |
| 2026-10-16 07:52 | NETHER_continue | i1 | direct2 | fable 5.1 | v0 | failed (death) | 266 | 1 | 21 | portal.entered_nether |
| 2026-10-16 08:33 | S4a_bastion_gold_barter | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 687 | 0 | 152 | portal.entered_nether |
| 2026-10-16 10:15 | NETHER_to_pearls | i1 | direct2 | fable 5.1 | v1 | stopped by operator (not finalized) |  | 0 | 118 | portal.entered_nether |
| 2026-10-16 10:40 | NETHER_continue | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 494 | 0 | 24 | portal.entered_nether |
| 2026-10-16 10:48 | NETHER_continue | i1 | direct2 | fable 5.1 | v0 | stopped by operator (not finalized) |  | 0 | 4 | portal.entered_nether |
| 2026-10-16 11:11 | NETHER_to_rods | i1 | direct2 | fable 5.1 | v0 | stopped by operator (not finalized) |  | 0 | 9 | portal.entered_nether |
| 2026-10-16 11:32 | NETHER_to_rods | i1 | direct2 | fable 5.1 | v0 | failed (death) | 69 | 1 | 7 | portal.entered_nether |
| 2026-10-16 11:51 | NETHER_to_rods | i1 | direct2 | fable 5.1 | v0 | failed (death) | 63 | 1 | 11 | portal.entered_nether |
| 2026-10-16 12:42 | NETHER_to_rods | i1 | direct2 | fable 5.1 | v0 | failed (death) | 602 | 1 | 28 | portal.entered_nether |

| 2026-10-16 13:54 | NETHER_to_rods | i1 | direct2 | fable 5.1 | v0 | failed (death) | 737 | 1 | 77 | portal.entered_nether |
| 2026-10-17 01:56 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 28 | 1 | 11 | portal.entered_nether |
| 2026-10-17 02:13 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 57 | 1 | 9 | portal.entered_nether |
| 2026-10-17 02:31 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 18 | 1 | 3 | portal.entered_nether |
| 2026-10-17 03:03 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 10 | 1 | 1 | portal.entered_nether |
| 2026-10-17 03:05 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 1432 | 1 | 132 | portal.entered_nether |
| 2026-10-17 03:27 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | stuck (stall watchdog, since relaxed) | 15 | 0 | 5 | portal.entered_nether |
| 2026-10-17 03:29 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | stopped by the operator | 54 | 0 | 7 | portal.entered_nether |
| 2026-10-17 03:54 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 26 | 1 | 4 | portal.entered_nether |
| 2026-10-17 04:12 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 62 | 1 | 7 | portal.entered_nether |
| 2026-10-17 04:14 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 619 | 1 | 75 | portal.entered_nether |
| 2026-10-17 04:47 | FORTRESS_to_rods | i2 | direct2 | opus 5.5 | v0 | failed (death) | 32 | 1 | 2 | portal.entered_nether |
| 2026-10-17 04:55 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | stopped by the operator | 479 | 0 | 51 | portal.entered_nether |
| 2026-10-17 05:07 | FORTRESS_to_rods | i2 | direct2 | fable 5.1 | v0 | failed (death) | 75 | 1 | 8 | portal.entered_nether |
| 2026-10-17 05:34 | FORTRESS_to_rods | i2 | direct2 | fable 5.1 | v0 | failed (death) | 80 | 1 | 9 | portal.entered_nether |
| 2026-10-17 05:43 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 603 | 1 | 67 | portal.entered_nether |
| 2026-10-17 05:49 | FORTRESS_to_rods | i2 | direct2 | fable 5.1 | v0 | failed (death) | 32 | 1 | 7 | portal.entered_nether |
| 2026-10-17 06:03 | FORTRESS_to_rods | i2 | direct2 | fable 5.1 | v0 | failed (death) | 18 | 1 | 2 | portal.entered_nether |
| 2026-10-17 06:08 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 146 | 1 | 18 | portal.entered_nether |
| 2026-10-17 06:19 | FORTRESS_to_rods | i2 | direct2 | fable 5.1 | v0 | failed (death) | 51 | 1 | 7 | portal.entered_nether |
| 2026-10-17 06:24 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 23 | 2 | 6 | portal.entered_nether |
| 2026-10-17 06:36 | FORTRESS_to_rods | i2 | direct2 | fable 5.1 | v0 | failed (death) | 37 | 1 | 6 | portal.entered_nether |
| 2026-10-17 06:52 | WARPED_to_pearls | i2 | direct2 | opus 5.5 | v0 | failed (death) | 38 | 1 | 2 | portal.entered_nether |
| 2026-10-17 06:56 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 126 | 1 | 12 | portal.entered_nether |
| 2026-10-17 07:49 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | stopped by the operator | 379 | 0 | 30 | portal.entered_nether |
| 2026-10-17 07:49 | WARPED_to_pearls | i2 | direct2 | opus 5.5 | v0 | stopped by the operator | 422 | 0 | 32 | portal.entered_nether |
| 2026-10-17 07:58 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 133 | 1 | 12 | portal.entered_nether |
| 2026-10-17 09:25 | WARPED_to_pearls | i2 | direct2 | opus 5.5 | v0 | failed (death) | 1754 | 1 | 176 | portal.entered_nether |
| 2026-10-17 09:33 | WARPED_to_pearls | i1 | direct2 | fable 5.1 | v0 | timeout (IGT budget 1800s used (1800.3s)) | 1800 | 0 | 139 | portal.entered_nether |
| 2026-10-17 11:15 | WASTES_to_pearls | i2 | direct2 | fable 5.1 | v0 | failed (death) | 7 | 1 | 1 | portal.entered_nether |
| 2026-10-17 11:19 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 1 | 0 | 1 | portal.entered_nether |
| 2026-10-17 11:31 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 5 | 0 | 2 | portal.entered_nether |
| 2026-10-17 11:49 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 97 | 0 | 10 | portal.entered_nether |
| 2026-10-17 14:10 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | stopped by operator (not finalized) |  | 0 | 10 | portal.entered_nether |
| 2026-10-17 14:21 | WASTES_to_pearls | i2 | direct2 | fable 5.1 | v0 | timeout (IGT budget 1800s used (1800.3s)) | 1800 | 0 | 180 | portal.entered_nether |
| 2026-10-17 14:37 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 234 | 0 | 32 | portal.entered_nether |
| 2026-10-17 15:09 | WASTES_to_pearls | i2 | direct2 | fable 5.1 | v0 | failed (death) | 842 | 1 | 64 | portal.entered_nether |
| 2026-10-17 15:56 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 1434 | 1 | 111 | portal.entered_nether |
| 2026-10-17 16:23 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | passed (exit gate held: >= 12 of minecraft:ender_pearl) | 271 | 0 | 27 | portal.entered_nether |
| 2026-10-17 16:23 | WASTES_to_pearls | i2 | direct2 | fable 5.1 | v0 | failed (death) | 1185 | 1 | 86 | portal.entered_nether |
| 2026-10-17 16:40 | WASTES_to_pearls | i1 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 17 | 0 | 2 | portal.entered_nether |
| 2026-10-17 16:40 | WASTES_to_pearls | i2 | direct2 | fable 5.1 | v0 | aborted (interrupted (CancelledError)) | 141 | 0 | 8 | portal.entered_nether |
| 2026-10-17 16:46 | WASTES_gold_to_pearls | i2 | direct2 | fable 5.1 | v0 | failed (death) | 10 | 1 | 1 | portal.entered_nether |
| 2026-10-17 17:21 | WASTES_gold_to_pearls | i1 | direct2 | fable 5.1 | v0 | game_unavailable (oracle unreachable for 10 samples: PracticeNotEnabled: practice.oracle is not configured: session: the practice mod answered 'not_running' (127.0.0.1:47615: ConnectionRefusedError; the practice instan) | 572 | 0 | 36 | portal.entered_nether |
| 2026-10-17 17:56 | WASTES_gold_to_pearls | i1 | direct2 | fable 5.1 | v0 | failed (death) | 431 | 1 | 41 | portal.entered_nether |
| 2026-10-17 23:41 | WASTES_gold_to_pearls | i2 | direct2 | fable 5.1 | v0 | failed (the stack ended: not_configured every perception channel is unavailable: no frame: unreachable: no frame socket on 127.0.0.1:47626 ([Errno 61] Connection refused); the mod needs dev_mode, oracle.enabl) | 2325 | 0 | 286 | portal.entered_nether |
| 2026-10-18 07:18 | FULL_rsg_lives | i2 | direct2 | gpt-6 astra | v0 | failed (the stack ended: timeout_cap IGT cap of 90 minutes reached) | 5390 | 3 | 732 |  |
| 2026-10-18 07:49 | FULL_rsg_lives | i1 | direct2 | gpt-6 astra | v0 | failed (the stack ended: timeout_cap IGT cap of 90 minutes reached) | 5393 | 3 | 893 |  |
| 2026-10-20 02:48 | FULL_rsg_lives | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 1554 | 1 | 1338 |  |
| 2026-10-20 09:48 | FULL_rsg_lives | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 30 | 0 | 18 |  |
| 2026-10-20 11:11 | FULL_rsg_lives | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 247 | 0 | 150 |  |
| 2026-10-20 11:39 | FULL_rsg_lives | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 176 | 0 | 35 |  |
| 2026-10-20 17:39 | FORTRESS_rods_fireres | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 44 | 0 | 11 | pearls.pearls_12, pearls.pearls_14, portal.entered_nether |
| 2026-10-20 18:07 | FORTRESS_rods_fireres | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 18 | 0 | 14 | pearls.pearls_12, pearls.pearls_14, portal.entered_nether |
| 2026-10-20 18:22 | FORTRESS_rods_fireres | i1 | direct2 | gpt-6 astra | v0 | failed (death) | 26 | 1 | 13 | pearls.pearls_12, pearls.pearls_14, portal.entered_nether |
| 2026-10-20 19:03 | FORTRESS_rods_fireres | i1 | direct2 | gpt-6 astra | v0 | aborted (interrupted (CancelledError)) | 73 | 0 | 23 | pearls.pearls_12, pearls.pearls_14, portal.entered_nether |
| 2026-10-20 20:27 | FORTRESS_rods_fireres | i1 | direct2 | gpt-6 astra | v0 | failed (death) | 258 | 1 | 125 | pearls.pearls_12, pearls.pearls_14, portal.entered_nether |
| 2026-10-21 10:46 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | failed (the stack ended: timeout_cap IGT cap of 90 minutes reached) | 5396 | 1 | 1548 | portal.entered_nether |
| 2026-10-22 01:01 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 12 |  |
| 2026-10-22 01:13 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 39 |  |
| 2026-10-22 02:32 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (CancelledError)) | 590 | 4 | 253 |  |
| 2026-10-22 03:13 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | failed (the stack ended: not_configured every perception channel is unavailable: no frame: timeout: no frame matching the request within 3000 ms (capture starts on the first request and needs 2-3 rendered fra) | 653 | 0 | 102 | portal.entered_nether |
| 2026-10-22 03:21 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 6 | portal.entered_nether |
| 2026-10-22 03:54 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | failed (the stack ended: not_configured every perception channel is unavailable: no frame: timeout: no frame matching the request within 3000 ms (capture starts on the first request and needs 2-3 rendered fra) | 406 | 0 | 36 | portal.entered_nether |
| 2026-10-22 04:25 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 40 | portal.entered_nether |
| 2026-10-22 04:44 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | failed (the stack ended: not_configured every perception channel is unavailable: no frame: timeout: no frame matching the request within 3000 ms (capture starts on the first request and needs 2-3 rendered fra) | 153 | 0 | 23 | portal.entered_nether |
| 2026-10-22 06:39 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (CancelledError)) | 1241 | 2 | 210 | portal.entered_nether |
| 2026-10-22 07:17 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 83 | portal.entered_nether |
| 2026-10-22 07:39 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 65 | portal.entered_nether |
| 2026-10-22 07:59 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 59 | portal.entered_nether |
| 2026-10-22 08:22 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (CancelledError)) | 219 | 1 | 77 | portal.entered_nether |
| 2026-10-22 11:07 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | failed (the stack ended: not_configured every perception channel is unavailable: no frame: timeout: no frame matching the request within 3000 ms (capture starts on the first request and needs 2-3 rendered fra) | 2185 | 0 | 407 | portal.entered_nether |
| 2026-10-22 13:37 | FULL_rsg_nether_gold | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (SystemExit)) | 1764 | 2 | 338 | portal.entered_nether |
| 2026-10-22 13:54 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 59 | portal.entered_nether |
| 2026-10-22 14:35 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (CancelledError)) | 162 | 1 | 54 | portal.entered_nether |
| 2026-10-22 14:38 | FULL_rsg_nether_rods_pearls | i1 | direct2 | - | v0 | stuck (world frozen for 90s (oracle IGT not advancing, oracle paused=False) while the agent believed it running) | 0 | 0 | 0 | portal.entered_nether |
| 2026-10-22 15:29 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (CancelledError)) | 423 | 1 | 112 | portal.entered_nether |
| 2026-10-22 18:38 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 442 | portal.entered_nether |
| 2026-10-22 19:01 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 63 |  |
| 2026-10-22 19:13 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | aborted (interrupted (CancelledError)) | 82 | 2 | 38 |  |
| 2026-10-22 19:15 | FULL_rsg_nether_rods_pearls | i1 | direct2 | opus 5.5 | v0 | stopped by operator (not finalized) |  | 0 | 3 |  |
</details>
