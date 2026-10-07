# Validation overlays

This directory holds the fact status overlays written by the validation world (`rsg.validation`,
VALIDATION role, `FACT_WRITE` token). One file per validation fact, `<V-id>.yaml`, with a `results`
list of `rsg.core.knowledge.ValidationResult` rows; `FactBase.load` and
`rsg.knowledge.load_fact_base` apply every `*.yaml` here at load time.

It shipped empty until the first 1.16.1 runs. Since 2026-10-06 it holds the overlays ingested from
version-verified rsg-practice runs; they are validated facts and apply in every fact base
(docs/DECISIONS.md 2026-10-07 [suite]); facts without a row keep their recorded status and gates keep
using the conservative values. Never edit or add rows by hand;
run `python -m rsg.validation run <V-id> --write` (live) or
`python -m rsg.validation ingest <rsg-practice results dir> --write`.

Rows are only ever written from runs measured on a verified Minecraft 1.16.1 world (the run's
`minecraft_version` / `version_source`). A `conflicting` row is written only for a fact that has a
conservative value; a contradicted fact without one is recorded as `validated` with the measured
worst case (see docs/modules/validation.md, "Decision policy").
