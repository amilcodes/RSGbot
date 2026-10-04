# Licensing and data-provenance rules

| Source | Licence / policy | How we use it |
|---|---|---|
| Minecraft client and server jars, assets, data pack | Mojang EULA (not redistributable) | **Never vendored.** Read at run time from the user's own jar (`JarAssetSource`). Tests use procedurally generated synthetic atlases and icons. `tests/core/test_config_assets.py` fails if `assets/minecraft/**`, `ascii.png`, `en_us.json` or a Minecraft jar appears in the repo. |
| PrismarineJS minecraft-data | MIT | Numbers for 1.16.1 (items, blocks, foods, entity sizes), imported offline into `data/facts/` with source URLs. |
| misode mcmeta `1.16.1-data` | Vanilla data-pack JSON (Mojang data) | Read from a local checkout or from the user's jar at build or run time. Only derived numbers (status `calculated`) are stored, never the raw tables. |
| Minecraft Wiki | CC BY-NC-SA 3.0, with a policy opposing training on its content | **Cite URLs; paraphrase facts in our own words; never vendor prose.** Fact notes and phase cards are written fresh. |
| Metacor speedrun guide | No licence (all rights reserved) | Learn from it; do not copy text or structure. Cite the URL for procedures. |
| Ninjabrain Bot | GPL | **Clean-room only.** `rsg.calculators.triangulation.BayesianSolver` is implemented from the published concepts (triangulation.pdf), never from its source code. |
| AltoClef | MIT | Its task decomposition and parameters may inform design; no code is copied without its licence notice. |
| cubiomes | MIT | Structure-placement rules may be cited and reimplemented. |
| OpenAI VPT weights | MIT | Optional starting point for Track B. |
| MCSR rules, MCSR Ranked API, speedrun.com API, PaceMan | Public documents and APIs | Cited for rules and evaluation reference data (`benchmarks.yaml`). |

Facts carry `source_url` (required) and a `status`. A corrupted value seen during research ("40 of 469" for pearls) is stored as a `rejected` fact and lint pattern so it can never return.
