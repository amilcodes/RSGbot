# RSGbot

An LLM agent that plays **Minecraft Java 1.16.1 Random Seed Glitchless** from rendered pixels with keyboard and mouse.
Claude Opus 5.5 decides every step; GPT-6-Sol (through Codex), Fable, Sonnet, and learned controllers (VPT, STEVE-1,
ROCKET-3) were tried as alternatives.

- **Results and everything tried:** [docs/RESULTS_LOG.md](docs/RESULTS_LOG.md): tables, GIFs, model comparisons, deaths and fixes, every attempt.
- **Run recordings:** the [recordings release](../../releases/tag/recordings): every recorded attempt video and the timelapses.
- **Best so far:** wood → stone tools 3/3; a random spawn with the pre-portal kit lit its own Nether portal twice
  (once by hand with basic actions only); no Nether arrival survived yet.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 420, "nodeSpacing": 40, "rankSpacing": 38}} }%%
flowchart TB
    GAME["`🎮 **Minecraft 1.16.1 + rsg-practice mod**
frames out · remote input in · world frozen while the model thinks`"]
    PERC["`👁 **Perception** · pixels only
F3 OCR · HUD + hotbar icons · inventory / GUI
hazard pixels · sound subtitles · instant 360° scan`"]
    MEM["`🧠 **State + memory**
world model · landmarks · spatial MAP
failure index · chapter summaries + pinned notes`"]
    PACK["`📋 **Context packet** · every step
frame + stitched scans · F3 numbers · inventory
NEXT · TREE · MAP · SOUND · EFFECTS · route guide`"]
    DEC["`🤖 **Decision** · one conversation per attempt
Direct v2 · Claude Opus 5.5
GPT-6-Sol via Codex as a comparison arm`"]
    ACT["`🕹 **Lean actions** · 1-4 per step
look · move · sneak · pillar · mine_at · use
hotbar · click_slot · scan · reread`"]
    MOT["`⚙️ **Motor primitives**
exact ticks · exact turns · keys + mouse`"]

    GAME ==> PERC ==> MEM ==> PACK ==> DEC ==> ACT ==> MOT
    MOT == "remote input" ==> GAME

    WATCH["`⚠️ **Watchers**
alarms · stall / loop · sentinel`"] -. "advice only" .-> PACK
    TRACKB["`🧪 **Track B** · offline only
VPT · STEVE-1 · ROCKET-3 + SAM 2`"] -. "alternative motor" .-> MOT
    ORA["`🔒 **Oracle**
sets up scenarios, scores attempts
never visible to the agent`"] -. "judges" .-> GAME

    classDef game fill:#e8f5e9,stroke:#2e7d32,stroke-width:2px,color:#1b5e20
    classDef perc fill:#e3f2fd,stroke:#1565c0,stroke-width:2px,color:#0d47a1
    classDef mem fill:#f3e5f5,stroke:#6a1b9a,stroke-width:2px,color:#4a148c
    classDef ctx fill:#fff8e1,stroke:#f9a825,stroke-width:2px,color:#5d4037
    classDef dec fill:#ffebee,stroke:#c62828,stroke-width:2px,color:#b71c1c
    classDef act fill:#e0f2f1,stroke:#00695c,stroke-width:2px,color:#004d40
    classDef side fill:#fafafa,stroke:#9e9e9e,color:#424242,stroke-dasharray:5 3
    class GAME game
    class PERC perc
    class MEM mem
    class PACK ctx
    class DEC dec
    class ACT,MOT act
    class WATCH,TRACKB,ORA side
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
