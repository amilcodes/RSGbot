# Vendored: OpenAI Video-Pre-Training (VPT) model code

- Source: https://github.com/openai/Video-Pre-Training, commit `095519fbd4ee0e9281d19f19601e45629de9ac3f` (fetched 2026-10-06), directory `lib/`.
- Licence: MIT, Copyright (c) 2022 OpenAI (`LICENSE` in this directory). `vpt_lib/tree_util.py` keeps its own Apache-2.0 header (Copyright 2018 Google LLC, copied by OpenAI from JAX).
- Not vendored: `agent.py`, `run_agent.py`, `behavioural_cloning.py`, the IDM scripts and `data_loader.py`. They need `gym`/`minerl`. rsg-agent has its own wrapper in `rsg/policy_vpt/loader.py`.

## Patches (all marked `rsg-agent patch` in the source)

| File | Change | Why |
|---|---|---|
| all | package `lib` renamed `vpt_lib` (`from lib ...` -> `from vpt_lib ...`) | avoid clashing with any other top-level `lib` on `sys.path` |
| `action_head.py`, `action_mapping.py`, `policy.py` | `from gym3.types import ...` -> `from vpt_lib.gym3_types import ...` | `gym3` would downgrade numpy/cffi in the Python 3.14 venv |
| `gym3_types.py` (new, ours) | minimal `DictType`/`TensorType`/`Discrete`/`Real`/`ValType` | stand-in for the classes above |
| `actions.py` | removed `import minerl.herobraine.hero.mc as mc`; `item_embed_id_to_name` raises `NotImplementedError` | minerl not installed; only that method used it |
| `torch_util.py` | `th.has_cuda` -> `th.cuda.is_available()`; `default_device_type()` prefers cuda > mps > cpu | `has_cuda` no longer exists in torch 2.x; Apple Silicon |
| `__init__.py` | empty, added | package marker |

Model behaviour is unchanged. VPT's README warns that torch versions newer than 1.9 "may subtly change model behaviour"; we run torch 2.14.1 and record CPU-vs-MPS agreement in the bench. There is no torch-1.9 reference to compare against.
