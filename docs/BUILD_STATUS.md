# Build status (paused)

> **Latest pause (2026-10-18 ~22:40): lockstep game time and the mob fight.** Where it stopped and how to resume:
> [LOCKSTEP_AND_FIGHT.md](LOCKSTEP_AND_FIGHT.md). The rest of this file is the original module build pause of 2026-10-04.

Paused on 2026-10-04 at about 21:45 EDT so the build could wait for a usage reset. This file records exactly where everything stopped and how to resume.

## Where everything stands

| Piece | State at the stop |
|---|---|
| Research reports and notes | Done. `../reports/` and `../research_notes/` (2 reports, 12 note files) |
| Architecture and core contracts (`rsg/core`, `docs/ARCHITECTURE.md`, `docs/MODULES.md`) | Done. 117 core tests |
| Practice mod (`mods/rsg-practice`) | Done. Builds `build/libs/rsg-practice-0.1.0.jar`; 25 scenarios, 21 validation experiments, oracle, auto-labels, tick control; not yet run in a live game |
| Module build workflow (`wf_44866851-4ba`) | Stopped. 79 of its agents finished; 3 were interrupted; the runner never started |

### Modules (23)

Done means implemented, reviewed through both lenses (correctness/contracts and research fidelity/safety) and fixed. Per-module test counts, core change requests and the untested-until-enabled lists are in `docs/build/module_results.json`; each module's own notes are in `docs/modules/<id>.md`.

| Module | State at the stop |
|---|---|
| knowledge, calculators, perception_overlay, perception_hud_gui, perception_detector, worldmodel, body_pixel, body_state, body_sim, motor, gates, skills_survival, supervisor, arbiter, strategist, eval, validation, training, practice_client | Done (19) |
| skills_overworld | Implemented and reviewed; the fix pass was interrupted. Files on disk are the implemented version plus any partial fixes |
| skills_nether | Implementation interrupted. Partial code in `rsg/skills/nether/` and partial tests in `tests/skills_nether/` |
| skills_endgame | Implementation interrupted. Partial code in `rsg/skills/endgame/` (no `__init__.py` or tests yet) |
| runner (wiring, CLI, end-to-end simulated campaign) | Not started; it waits for every other module |

## Update 2026-10-05: resumed by continuation, not by cache

A plain `resumeFromRunId` relaunch was tried and stopped after about 30 seconds, before any file changed: the workflow runtime had changed how it wraps agent prompts, so none of the finished agents' cache keys matched and it began re-implementing finished modules. The prompts themselves were byte-identical. The build was instead continued with a new workflow, `rsg-continue-build` (run `wf_560f4652-43e`), that runs only the unfinished work: the `skills_overworld` fix pass (review findings saved in `docs/build/skills_overworld_review.json`), finishing `skills_nether` and `skills_endgame` from their partial files with review and fix, then the runner, then a full test run. The recipe below is kept for the record.

## How to resume (original recipe)

Resume only works inside the same Claude Code session that ran the build (session `f0df9d3a-d9e0-413e-82ea-690fc0c1405f`). Do not clear or delete that session first.

Relaunch the stopped workflow with the same script and the exact same module list, which is saved in `docs/build/implement_modules_args.json`:

- script: `~/.claude/projects/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5-rsg-agent/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/workflows/scripts/rsg-implement-modules-wf_44866851-4ba.js`
- `resumeFromRunId`: `wf_44866851-4ba`
- `args`: the contents of `docs/build/implement_modules_args.json`

The 79 finished agents replay from the run's journal at no cost. The three interrupted agents restart from the beginning and will find their partial files on disk. Then the runner module and the final full test run proceed.

If resuming is impossible (for example in a new session), run the same script fresh with only the four unfinished modules in `args` (`skills_overworld` for a review-and-fix pass, `skills_nether`, `skills_endgame`, `runner`), with dependency ids left in place; finished modules are already on disk.

## Integration work queued after the build

1. Apply the core change requests the modules filed in `docs/modules/<id>.md` (108 across 20 modules as reported in the agents' final summaries; counts per module in `docs/build/module_results.json`). Two known ones:
   - `WorldView.subtitle_seen` should strip a leading `subtitles.` (the one xfail test in `tests/perception_overlay`).
   - Agent-side refusal of the practice mod: add `rsg.practice` to the agent import denylist, and make the ruleset preflight refuse to start when the mod's marker file is in the game directory, a jar in `mods/` declares the mod id `rsg-practice`, or the window title contains "RSG PRACTICE"; create and delete the sentinel lock file around each ruleset run; have the post-run evaluator refuse worlds carrying `data/rsg_practice.json` (see `docs/PRACTICE_MOD.md`).
2. Run the full suite, then a cross-module review (interface mismatches, gate holes, research-fidelity gaps), verify findings, fix, repeat until a round finds nothing new.
3. Remove leftover temporary sweep tests if any reappear (`tests/**/test_zz_*_tmp.py`).
4. Finish `docs/ENABLING.md` with everything the user must turn on: API keys (Anthropic, OpenAI/Astra, OpenRouter/TypeSafe Jev), the OpenJev/DiffusionGemma endpoint, VPT and detector weights, the 1.16.1 client jar path, macOS Screen Recording and Accessibility permissions, ffmpeg, Mineflayer server, and the evaluation-only mods (SpeedRunIGT, Atum, State Output).

## Test suite at the stop

See the "Test run at the stop" line appended below.

**Test run at the stop (2026-10-04, after stopping):** `.venv/bin/pytest -q` gave 3 failed, 3791 passed, 19 skipped, 1 xfailed in about 10 minutes. All 3 failures come from the interrupted `skills_overworld` fix pass, which stopped half-way through its edits:

- `tests/core/test_outcome_skill.py::test_reason_codes_registered_and_unavailable_path`: reason code `portal.cobble_result` is registered twice with different descriptions in `rsg/skills/portal/`.
- `tests/skills_overworld/test_overworld_scenarios.py::test_craft_kit_from_held_materials` and `::test_craft_kit_smelts_the_iron`: `overworld.craft_kit` returns PARTIAL with "missing {'food_points': 245}" (the 245 food-point exit gate).

The 19 skips need things that are not set up yet: the user's 1.16.1 client jar, detector weights, a live server with RCON, live Jev, SpeedRunIGT records, and similar. The xfail is the `subtitles.` prefix core change request above. The resumed `skills_overworld` fix pass is expected to clear the three failures; if it does not, they are the first item of the integration pass.
