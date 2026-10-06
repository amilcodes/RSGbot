# Vendored: MineDojo MineCLIP model code

- Source: https://github.com/MineDojo/MineCLIP, commit `e6c06a0245fac63dceb38bc9bd4fecd033dae735` (fetched 2026-10-06), directories `mineclip/mineclip/` and `mineclip/utils/`.
- Licence: MIT, Copyright (c) 2022 MineDojo (`LICENSE` in this directory).
- Not vendored: `mineclip/dense_reward/`, `mineclip/mineagent/`, the demo scripts and configs (they need MineDojo, gym and hydra).
- Runtime dependencies (PyPI wheels): `einops`, `x-transformers==0.27.1` (pulls `entmax`), `dm-tree`, `kornia`, `Pillow`.

## Patches (all marked `rsg-agent patch` in the source)

| File | Change | Why |
|---|---|---|
| `mineclip/__init__.py` | export only `MineCLIP` (upstream also imports `dense_reward`, `mineagent`) | those need MineDojo/gym |
| `mineclip/mineclip/tokenization.py` | removed `from transformers import ...`; `get_tokenizer()` raises | the CLIP tokenizer (Hugging Face `openai/clip-vit-base-patch16`) is not an approved download. Text prompts are disabled and the vision path is unaffected |
| `mineclip/utils/torch_utils.py` | `torch.load(..., weights_only=True)` | never unpickle arbitrary objects |
