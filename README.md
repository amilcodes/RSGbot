# RSGbot

An LLM agent that plays **Minecraft Java 1.16.1 Random Seed Glitchless** from rendered pixels with keyboard and mouse.
Claude Opus 5.5 decided most runs; Claude Fable 5.1 piloted the 10-16 Nether loop; GPT-6.1-Sol (high, and medium
since 11-16) and GPT-6.1-Terra pilot through Codex. GPT-6-Sol, GPT-6-Astra, Sonnet, and learned controllers (VPT,
STEVE-1, ROCKET-3) were tried as alternatives.

- **Results and everything tried:** [docs/RESULTS_LOG.md](docs/RESULTS_LOG.md): tables, GIFs, model comparisons, deaths and fixes, every attempt.
- **Run recordings:** the [`recordings` branch](../../tree/recordings): every recorded attempt video and the timelapses,
  kept off `main` so the code stays light (`git clone --single-branch` skips them).
- **Best so far:** wood → stone tools 3/3; a random spawn with the pre-portal kit lit its own Nether portal twice
  (once by hand with basic actions only). From a Nether start it survived up to 27 min and once reached a bastion
  234 blocks away (it died entering it). Bartering with wandering piglins in the nether wastes gave 15 pearls and 2 fire
  resistance potions from 48 ingots in 271 s IGT (10-17). In fresh warped-forest worlds (10-17) the boat trap got ender
  pearls from endermen: 2 in one run (Fable), alive at the time limit with no damage taken. Blaze rods: 4 of 7 in a
  fortress with fire resistance (10-20); without it, the first 2 came on 10-28 (below). **From a fresh vanilla world, Opus 5.5 reached the Nether
  with the full kit** (portal lit at 67 min IGT, 10-21), then made gold boots, mined 10 gold ingots, took 1 ender pearl
  and found a nether fortress with the pie-ray (10-22, on a cloud machine). **From a village spawn (RSGZ-9, 10-24), the
  run reached the Nether, a fortress's underside and its first 2 blaze rods + 1 ender pearl** (10-28; the spawner found
  by two pie bearings from tunnels), later lost in the lava sea; on 11-16 GPT-6.1-Sol medium played 14 live hours with
  no death and is back in the Nether. **The End:** landing-phase bed blasts kill the dragon on the bench (70/70
  oracle-timed); live, sight-timed strikes did up to 152 in one landing (the dragon to 74 of 200), with no live kill yet. Lockstep game time makes
  each action cost exactly its ticks; actions still run 3-6x slower than real time
  ([docs/PACE_2026-11-16.md](docs/PACE_2026-11-16.md)).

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

| Folder | What is in it |
|---|---|
| `rsg/` | The agent: perception, world model, decision layer (`commander/`), motor, skills, live harness, learned-policy experiments (`policy_vpt/`, `policy_rocket/`, `training/`) |
| `mods/rsg-practice/` | Fabric practice mod: oracle (setup and scoring only), tick freeze, background input, frame export |
| `tests/` | Unit, simulator and contract tests |
| `docs/` | Design, decisions, debt, the results log and its GIFs |
| `research/` | Design research done before the build (reports and notes) |
| `live/` | Operations: night reports, overnight tools, operator log, each attempt's decision log, spec and summary |
| `results/` | Measured results that are not code (learned-policy benches, probes, latency) |

**History:** commits are dated when the work happened.
- **Reconstructed commits:** the 10-04 and 10-07 snapshots are split into per-module commits, dated by file creation time and marked "Reconstructed".
- **Added files:** research notes, `live/` and `results/` files are added at their creation or last-change times.
- **Commit hashes** quoted in messages and docs point at this history.

## rsg-agent (the package)

An AI system for **Minecraft: Java Edition 1.16.1 Random Seed Glitchless**. It plays through the real game client: rendered pixels in (F3 overlay, pie chart, hitboxes, subtitles, HUD, GUIs), keyboard and mouse out. Each run uses a random, unseen, unfiltered seed, with no resets, on Easy, under a declared AI ruleset.

* `docs/ARCHITECTURE.md`: the design contract (tiers, authority and precedence, ruleset, privileged boundary, layers, bodies, pause regime, supervisor, strategist, training tracks, evaluation).
* `docs/MODULES.md`: the implementation plan (22 modules with disjoint ownership, name contracts, acceptance tests).
* `docs/ENABLING.md`: every external dependency and how to enable it.
* `docs/LICENSING.md`: data-provenance and licence rules.
* `rsg/core/`: the frozen contracts. `rsg/core/data/`: version-pinned facts, the phase table, the 21 validation facts, the gate catalog, invariants, alarms, rejected claims and benchmarks.

```bash
.venv/bin/pytest tests/core -q     # core contract and fidelity tests
.venv/bin/pytest -q                # everything
```
