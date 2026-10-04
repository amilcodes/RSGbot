# rsg-agent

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
