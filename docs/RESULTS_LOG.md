# RSG agent: what we tried and what happened

Covers 2026-10-02 to 2026-10-14. All results are live runs in Minecraft Java 1.16.1 unless marked "sim". GIFs are timelapses of
the recorded attempt video (or of the periodic frame captures when no video was recorded); each caption gives the speed-up.

## TL;DR

| Milestone | Best so far | Where |
|---|---|---|
| Spawn → stone pickaxe (S1) | **3/3 passes**, 276-379 s IGT (was 0/7 before) | 10-09, Direct v2 "pure" arm, Opus 5.5 ([4.2](#42-night-10-0809-pure-harness)) |
| Spawn → full pre-portal kit (iron pickaxe, bucket, flint and steel) | 4 of 7 full runs; fastest flint and steel at 2,320 s wall | 10-09 ([4.2](#42-night-10-0809-pure-harness)) |
| Finished (unlit) frame → Nether | **2/2**, under 50 s IGT | 10-11, FRAME_to_pearls ([4.3](#43-10-1011-safety-none-route-guide-random-spawn-with-kit)) |
| Random spawn + kit → own portal lit → Nether | **2 times**: once with coded portal skills, once by hand with basic actions only | 10-11 ([4.3](#43-10-1011-safety-none-route-guide-random-spawn-with-kit)) |
| Survive the Nether arrival | **never**: both arrivals linked to an old portal on a basalt ledge and fell | 10-11 |
| Warped forest / 12 pearls | never reached | |
| Learned motor controllers (VPT, STEVE-1, ROCKET-3) | offline only: STEVE-1 "chop a tree" aims at logs 3-4x faster than random turning but finds them no more often; ROCKET-3 reached 16/39 targets | 10-06 ([5.2](#52-learned-low-level-controllers-track-b-offline-only)) |
| Decider model | Opus 5.5 scored highest on replays (6.89 vs Fable 6.46, Direct v1 Sonnet 2.8-3.3) and made every live pass; GPT-6-Sol careful but ~19 s/step | ([5.1](#51-language-models-as-the-decider)) |
| Best hand cast since 10-13 | 9 of 10 frame blocks (Sol cast 8, Opus 1), then a lava death | 10-13 ([4.5](#45-10-13-day-portal-guide-game-2-continue-fixes)) |

**Main blockers, in order:** finding lava from a random spawn (it is almost always underground at Y 10-12); lava and fall deaths
(about half caused or made fatal by harness bugs, all since fixed); cast water flooding tight spaces and pushing the player;
decision speed (Opus about 5-8 s per step, GPT-6-Sol about 19 s, 200-800 steps per attempt).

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
portal (`1549bc4`).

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
| 10-09 | S2 v5 (Opus) | mined stone next to unseen lava; lava poured in | opened a block beside lava | model + skill | break that releases lava re-seals (`5073f1b`); guide: never dig toward lava sounds |
| 10-11 | KIT v2 (Opus) | walked off a basalt ledge on Nether arrival | arrival at an old ledge portal | world setup | old portal unlit (`1549bc4`) |
| 10-11 | KIT v3 (Opus) | coded `goto` walked into a lava pool | coded skill | harness | coded skills removed (lean mode) |
| 10-11 | KIT v6 (Opus) | slipped off a Nether ledge | sneak released with momentum | harness | 3-tick brake (`1549bc4`), crouch held always (`e1cce5b`) |
| 10-13 | Sol spawn 1 | stepped onto a hole into a lava pocket | dug toward lava sounds | model | guide rule (`b18bfb0`) |
| 10-13 | Opus continue | walked into its own lava flow | escape cut by low-health abort | harness | abort removed (`3955500`) |
| 10-13 | Opus spawn 5 | dug into a cave at a lava lake | pillar escape cancelled by threat alarm | harness | alarms are advice (`a401da7`) |
| 10-13 | Opus spawn 7 | dungeon zombies + lava channel | combat in a dungeon | model / game | open |
| 10-13 | Opus game 2 | lava poured outside the frame, fall from a walkway into lava | cast water left running (model); crouch dropped on look/place (harness) | both | crouch fix (`e1cce5b`); guide: never fetch lava while water is out |

| Stall | Cost | Fix |
|---|---|---|
| Cast water flooding 1-wide tunnels | hours across 3 attempts | guide: dig a room first, scoop water back, abandon a ruined site |
| $60 shadow-cost cap ended a run | a 2.5 h attempt | no shadow cap for the pure arms (`ad9836b`) |
| Inventory screen left open by a timed-out `reread` | 4 decisions of refused input | 5 s budget (`8b47609`) |
| Bucket filled, then poured back on the next step | several wasted lava trips | the frame after a click waits for a fresh image (`ed2178e`) |
| Pillar failing in water | trapped in its own cast | jump held until the feet clear a block (`059d9f9`) |
| Mining bare-handed with a bucket held | 33 s IGT for one block | best hotbar tool (`3baa8a2`) |

## 7. Fix log (by area)

<details><summary>Perception and input</summary>

- `92ac401` exact mod turns, frozen crosshair grid, 2 s input heartbeat, 60 fps lean profile
- `1fa6c92` detectors mask only the F3 text lines (crosshair cell 0/95 → 95/95)
- `5f77a47` portal lava read on the F3 line under the pixel reading
- `11a4452` stitched scan pictures
- `ed2178e` held use/attack marks input, so the next frame shows the result
- `8b47609` reread budget 2 → 5 s

</details>

<details><summary>Motor and actions</summary>

- `5f6f441` frozen reads under tick freeze (dig 187.8 → 56.3 ticks per block)
- `077ad86` walks stop before fire; breaks re-aim; covered faces
- `8afa7d0` centring never turns
- `1549bc4` sneak mode with a 3-tick brake
- `e391750` `pillar`, `swap_hands`, shield while moving
- `059d9f9` pillar holds jump until the feet clear a block
- `3baa8a2` mine_target picks the best tool
- `e1cce5b` crouch held through every action in sneak mode

</details>

<details><summary>Control and safety (removed, mostly)</summary>

- `a890cc8` lava gate: seen lava refuses, unseen columns only in the Nether
- `8e260b9` `b930f17` `0b0dd5c` `ac1e6d8` `ceeb358` `98f5555` `90d4191` safety cuts: deadlines, stalls, reflexes, sneak scope, crafting, advisories, budgets
- `2d5154d` `386b2ce` minimal-safety switch
- `6bbc12b` alarms are advice in the pure arm
- `28c1d99` STALLED terminal off for the pure arm
- `713586c` game time ends an attempt, not call counts or the $ cap
- `68a6b93` `1d67141` safety "none": no gates, hazard gates, damage or fall stops
- `dd3adbf` refusal warnings stay out of action results
- `3955500` no low-health abort; `a401da7` threat and damage alarms never pause or cancel
- `ad9836b` no shadow-$ cap per attempt

</details>

<details><summary>Decision layer and context</summary>

- `96a639a` Commander, Direct v1/v2, objective tree, progression context, spatial memory, sentinel (snapshot)
- `c5cd404` early-game study flags R1-R6 + F1
- `fc56a50` optional milestones never NEXT/TREE's current step
- `4014825` portal failures at a found pool say how to go on there
- `d77af91` route guide as written advice
- `2aff532` lean pure control: basic actions only
- `ec13b09` `bc8de6f` Codex session provider (GPT-6-Sol)
- `11a4452` longer run memory, Codex per-turn usage
- `426d2a3` lean contract: mine_at / mine_target stop at the break
- `0446c1a` `059d9f9` `62d4fae` `b18bfb0` `966266c` route guide: landing-block check, own currents, rooms before casting, never dig toward lava sounds, staircase cycle, step-by-step portal
- `ed2178e` contract: a bucket toggles

</details>

<details><summary>Harness and segments</summary>

- `a87c738` `75abdfa` pure and pure-fable arms
- `0e6787e` `13804c9` `eee7357` run_single `--variants`, `--wall-budget`, `--igt-budget`
- `dae468a` no model calls while the operator pause holds
- `d77af91` KIT_to_pearls; `68a6b93` CONTINUE segments; `c8b7624` carried notes
- `209de19` memory-guard override for two instances
- the cleanup waves A1, A2 and B (`79569c1` `8de80f4` `7d3565e`)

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

## 9. Open problems and next steps

- Faster lava search from a random spawn (look from height, read caves and ravines, then dig toward a seen target only).
- Get a full random-spawn → lit portal run with the 10-13 fixes (crouch, fresh frames, bucket rule, step-by-step guide).
- Survive the Nether arrival: look before moving, build a floor, crouch on ledges (crouch now actually holds).
- Warped forest + pearl trading (never reached).
- Decision latency: 200-800 steps per attempt at 5-19 s each.

## 10. Reproduce

```bash
# fresh random spawn with the pre-portal kit, Opus deciding, game 1, spawn variant 4
RSG_LIVE_FRAME_PERIOD_S=30 PYTHONPATH=. .venv/bin/python scripts/run_single.py KIT_to_pearls direct2@pure --instance 1 --n 1 --variants 4
# continue a stuck world with the model's own notes carried over
python3 ../live/overnight/carry.py <attempt dir> ../live/overnight/carry.txt
RSG_CONTINUE_NOTE=../live/overnight/carry.txt PYTHONPATH=. .venv/bin/python scripts/run_single.py CONTINUE_to_pearls direct2@pure --instance 1 --n 1 --variants 0
# GPT-6-Sol instead of Opus: arm direct2@pure-sol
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

Generated from `live/operator_log.md` and each attempt's `decisions.md`. Refused and crashed starts (setup errors) are left out.
"IGT" is in-game seconds. Policy `direct2` means Direct v2; the decider is the model on its first step. Commander and Direct v1
rows show no decider (programs and steps were Sonnet 5.5). Kit milestones (`ow.*`) are omitted because the kit already had them.

<details><summary>Show all 74 attempts</summary>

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

</details>
