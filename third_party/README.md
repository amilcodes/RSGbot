# third_party

Vendored, patched code with permissive licences, loaded lazily by `rsg.policy_vpt` (`rsg/policy_vpt/vendor.py` puts these directories on `sys.path`). Each directory has the upstream `LICENSE` and a `PATCHES.md` that records the source commit and every change we made.

- `vpt/`: OpenAI Video-Pre-Training model code (MIT; `tree_util.py` is Apache-2.0).
- `mineclip/`: MineDojo MineCLIP model code (MIT).

STEVE-1 (github.com/Shalev-Lifshitz/STEVE-1) has **no licence**, so none of its code is here. `rsg/policy_vpt/loader.py` re-implements its conditioning layer and prior from the paper's description. Its weights are used only for private research and are never committed or redistributed.

Model weights are never stored here. They live in the git-ignored `models/` directory, are fetched by `python -m rsg.policy_vpt.fetch`, and are listed with sha256 in `models/MANIFEST.json`.

ROCKET-3 (github.com/CraftJarvis/ROCKET-3) also has **no licence file** (its Hugging Face checkpoint is MIT), so none of its code is here either. `rsg/policy_rocket/model.py` rebuilds the architecture on top of `vpt/`. SAM 2 (Apache-2.0) is installed as a package from the official repo, not vendored.
