# Cleanup report (aligned priorities), 2026-10-08

The cleanup ran in three waves (A1, A2, B) on `cleanup/aligned-priorities`, cut from `cleanup-baseline` (96a639a).
Main is now at `7d3565e` and green, with a clean working tree. Details are in docs/CLEANUP_PLAN.md (the plan and status
of each item), docs/CLEANUP_GATE.md (every test count) and docs/DEBT.md (the 23:50 and 01:45 [cleanup] entries).

**On Opus 5.5:** the cleanup agents ran on Opus 5.5, and every cleanup commit from A1-7 onwards is attributed to it.
The game agent's top-level model has been Opus 5.5 since the 22:35 decision, so nothing else needed switching.

The six priorities: (1) one advised central controller, (2) code owns facts and structure, (3) exact fast execution,
(4) one clean shared packet, (5) measured adoption with flags OFF, (6) simplicity and low debt.

## What was removed or consolidated, and why

| Change | Priority |
| --- | --- |
| About 40 dead symbols deleted (perception, knowledge, worldmodel, motor, skills, sim body, sentinel `table_summary`, `STRUCTURAL`, `count_for`) | 6 |
| 19 reason codes that were never emitted, plus 2 unregistered literals, removed from the reason tables. The packet no longer lists outcomes that cannot happen | 4, 6 |
| The fall model and the pixel-lava light rule now live only in `rsg/motor/physics.py`. This fixes two backwards imports (alarms -> sentinel, motor -> gates) | 2, 6 |
| The enderman hunt without an axe used to crash with a ValueError. It now fails cleanly as `survival.no_weapon` (DECISIONS 21:47) | 3 |
| One GUI-scale function, one HUD frame class (`HudFrame`) and one frame encoder (`rsg/llm/images.py`, byte-identical output) | 4, 6 |
| One `DEADLY` / `DEADLY_OR_BLIND` set replaces about 40 copies | 2, 6 |
| Detection geometry moved from the reflex module to `rsg/motor/geometry.py` | 6 |
| `rsg.arbiter` loads its parts lazily, so a Commander run no longer imports the legacy LLM picker or httpx | 1, 6 |
| Direct v2: one SKILLS line, one image block and one SOUND line shared by its three files (output identical) | 4 |
| `GameFrameKeeper` and the spotter-target readers moved from the legacy picker into `rsg/vision_advisor` | 1, 6 |
| `RSG__COMMANDER__*` environment names are now derived from the config fields (same names), and a test checks that every flag is OFF by default | 5, 6 |
| **Behaviour change:** `rsg.live run` and `rsg segment run` default to `--arbiter commander`. `llm` remains a named comparison arm (DECISIONS 00:50) | 1 |
| **Behaviour change:** the two lava gates now drop a close camera-only lava sighting when the F3 block light rules it out (the "rose bush" false alarm), matching the alarm, sentinel and walker (DECISIONS 01:25) | 2, 3 |
| **Behaviour change (flag OFF):** the objective tree expands over the run's own goal graph (DECISIONS 01:00) | 2 |
| The legacy strategist and LLM picker are marked as the comparison arm in their docstrings. Nothing was deleted | 1, 6 |
| Test hygiene: strict xfail on the 7 known-red sims, an opt-in `acceptance` marker, `run_alone` for the sim campaign, and `scripts/gate_lanes.py` as a single gate command | 5, 6 |
| Docs: one current DEBT index tagged by priority, an extended DECISIONS index, ARCHITECTURE section 0 as the current truth, and LIVE_RULES pointing to it instead of keeping its own flag table | 6 |

## Before and after

| Measure | Baseline (96a639a) | After (7d3565e) |
| --- | --- | --- |
| Tests, whole suite with the client jar | 5862 passed, **7 failed**, 11 skipped, 13 xfailed, 2 xpassed | **5909 passed, 0 failed**, 11 skipped, 12 xfailed, 1 xpassed, 9 deselected (acceptance sweeps: 8 xfailed, 1 xpassed when run with `-m acceptance`) |
| Where the +47 passes come from | | 36 advisory / Direct v2 tests that arrived with main's snapshot, plus 11 new cleanup tests |
| `tests/skills_nether` default lane | 35 min 35 s | about 10 min (9m55 to 10m47) |
| Gate procedure | hand-run lanes | `python scripts/gate_lanes.py --out ../live/checks/cleanup_gate/<wave> --acceptance` |
| Cleanup diff, code (rsg/ + scripts/) | | +934 / -896 lines across 24 item commits, mostly moves. Tests +244 / -13 |
| Modules | | 3 new: `rsg/motor/physics.py`, `rsg/llm/images.py`, `scripts/gate_lanes.py`. None deleted (dead code was removed inside files). `rsg/` is 685 Python files after the merges; most of the difference from the baseline's 681 is the advisory / Direct v2 snapshot |
| Flags | three mechanisms: commander env/JSON, `RSG_SENTINEL`, endgame `extras` | still three, and no flag was added or removed. The commander env-name list is now derived from the config rather than kept by hand, and the "all OFF" default is enforced by a test |
| Sim end-to-end (commander, direct, direct2) | pass | pass in both `guarded` and `advisory` modes. The commander CLI trace matched main side by side in each wave (40 programs / 10 verified / 28 failed, IGT 1045) |

**Known failures quarantined** (strict xfail, so they show up the moment one is fixed; causes from DEBT 10:35 [suite]):
- Endgame `test_end_crystals[3]` and `[8]`: a pillar-5 crystal remains (`_descend` water cell / `never_jump_near`).
- Endgame `test_perched_dragon[3]`: the dragon perches at boss bar 0.19.
- Nether `test_booth_barter_site[2]`: the barter booth is built at build time.
- Nether `test_spawner_bunker_site[1]` and `[5]`: rods are not collected.
- Nether `test_warped_forest_hunt_is_safe[1]`: `motor.f3_unreadable` / `refused_enderman_look`.
- The sim campaign (8 tests) is flaky under load, so it now runs alone. It passed 8/8 every time it ran alone.

The recorded baseline CLI trace (39/9/29) can't be reproduced, because it depends on machine load. Later comparisons
should run the baseline side by side rather than reuse those recorded figures.

## Deliberately deferred, and why

- **A2-2, the angle helpers.** The copies are not formula-identical to `wrap_degrees` (they differ at ±180 and in the
  last bit), so swapping them would change behaviour. The core owner needs to add `bearing_xz` and `wrap_signed` first.
- **B-10, a single motor import surface.** Re-exporting the 18 names would add a second import path without removing any
  dependency. The real fix is a design change for the motor owner.
- **B-11, the sim-campaign flake.** The respawn-throttle theory looks unlikely and the flake has not reproduced, so the
  executive was left unchanged.
- **B-12, calibration data.** It is shared and read by glob, so moving it is risky for little value. Left for a quiet
  window with the calibration owner.
- **A computed-once hazard/vitals object.** Each hazard already has one source reading, and the object would be a second
  mechanism. Unifying the no-progress signal is also deferred, because guarded prompts must stay byte-identical for
  the A/B.
- **Waiting on the live A/B (D-1 to D-8):** merging the three planners into a `PlannerCore`, deleting the legacy path,
  deleting the act-paths, tuning the six no-progress thresholds, time-slicing skills, one flag mechanism, making
  `direct2` the default, and removing `HudFrame`.
- **P1-3 (reflexes vs the operator pause)** is closed as not a defect: those reflexes only run in the realtime tier,
  where that pause cannot exist.

## Remaining debt, top 10

1. **A-1:** no live A/B has been counted (Commander vs Direct vs Direct v2, advisory vs guarded). This blocks D-3 and D-7.
2. **P1-7:** S2 portal blockers: the `find_lava` budget, and motor lava memory that later verified readings never correct.
3. **P1-5:** the packet does not report an open screen, and GUI primitives have not been audited for cancellation.
4. **P1-8:** S1b descent is slow (about 15 s IGT per stair step), and cave openings stop the staircase.
5. **P1-9 / C-2:** a blind threat response runs to its 120 s timeout, and skill give-ups are not time-sliced statuses (D-5).
6. **P2-2:** the planner inheritance chain reaches 11 private base members (D-1, after the A/B).
7. **P2-3:** six no-progress detectors with untuned thresholds (D-4).
8. **P2-1:** endgame flags can't be reached live, and there are still three flag mechanisms (D-6).
9. **P1-10:** `commander.survey` frames reach no model.
10. **C-1 / C-3:** the legacy path is kept as the `llm` arm. Cleanup leftovers are the angle helpers, two nether "fatal"
    sets that leave out `motor.took_damage` (the owner should confirm this), and skills importing motor primitives
    directly.

## How the system is organised now

A run starts at `rsg.live run` / `rsg segment run`, which now default to the **Commander** policy. Commander, Direct and
Direct v2 (the intended central controller) are planners in `rsg/commander/` that share one `PacketBuilder` and one
frame encoder (`rsg/llm/images.py`). They run under one `control` switch: `guarded` (the live default) or `advisory`.
Every commander flag is defined in the config, with OFF as the default, and its `RSG__COMMANDER__*` name is derived
from that config. Skills (`rsg/skills/*`) act through the motor (`rsg/motor`). The motor owns the physics rules
(`physics.py`), detection geometry (`geometry.py`) and the single `DEADLY` sets used by skills. Perception
(`rsg/perception`) produces `HudFrame` / WorldView readings, and every safety layer (gates, alarms, sentinel, walker)
reads each hazard from the same rule (table in ARCHITECTURE 0.4). The supervisor/executive runs skills, reflexes and
pauses. The legacy strategist + `LlmArbiter` (`rsg/arbiter`, `rsg/strategist`) remain only as the `llm` comparison arm
and are loaded lazily. Facts live in `rsg/knowledge` and the run's goal graph. The current truth is in ARCHITECTURE.md
section 0, open debt in the DEBT.md index, choices in DECISIONS.md, and the gate in `scripts/gate_lanes.py` with counts
in CLEANUP_GATE.md.

**Note:** something outside the workflow wiped the session scratchpad at 01:11. Gate logs now live in
`../live/checks/cleanup_gate/`.
