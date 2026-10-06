"""ROCKET-3 cross-view policy, re-implemented to load the released ``rocket3.ckpt`` (MIT weights).

Why a re-implementation: the code repository github.com/CraftJarvis/ROCKET-3 has **no licence
file** (only the Hugging Face checkpoint card says MIT), so, as with STEVE-1, none of its code
is copied here. This module rebuilds the architecture described in the paper (Cai et al.,
arXiv 2507.23698, Sec. 4 and Appendix D) with parameter names that match the published
checkpoint, on top of components that *are* MIT:

* OpenAI VPT's ``ResidualRecurrentBlocks`` / ``FanInInitReLULayer`` / action and value heads
  (vendored in ``third_party/vpt/vpt_lib``). MineStudio (MIT) ships a copy of the same files;
  for batch-1, step-by-step inference with no episode resets the two are numerically the same.
* ``timm`` ViT backbones (Apache-2.0), with weights coming from the checkpoint.

Architecture (shapes for one 224x224 step):

* frozen DINO ViT-B/16 encodes the current view O_t -> 14x14x768 -> 1x1 conv -> 196 x 1024;
* the same ViT encodes the goal view O_g; a ViT-tiny/16 (1 channel) encodes the goal mask M_g;
  their 14x14 maps are concatenated (768 + 192) -> 1x1 conv -> 196 x 1024;
* a 4-layer non-causal Transformer "resampler" over [n queries, 196 current, 196 goal] keeps the
  n query tokens as the per-frame view tokens;
* an interaction-type embedding (id + 1; -1 = none) follows the view tokens, then (when the
  checkpoint has ``action_embedding_layer``) a previous-action token. The released 1.5x
  checkpoint has **9 view tokens and the previous-action token: 11 tokens per step**, so the
  Transformer-XL memory is 128 steps x 11 = 1408 tokens;
* a 4-block Transformer-XL (VPT ``clipped_causal`` attention, memory = 128 steps of tokens)
  runs over the token stream; the last token of a step feeds the VPT hierarchical action head
  (8641 button combos x 121 camera bins) and value head, the view token feeds an auxiliary
  head (visibility logit, centroid xy, box).

**Goal cache.** The goal branch (ViT-B on O_g, ViT-tiny on M_g, ``updim_cross``) does not
depend on the current frame, so :meth:`Rocket3Policy.encode_goal` runs it once per instruction
and :meth:`Rocket3Policy.step` reuses the 196 goal tokens on every step. The released code
re-encodes the goal every step; :meth:`Rocket3Policy.forward` keeps that path as the reference
and tests check both give the same logits.

**fp16.** :meth:`Rocket3Policy.set_vision_dtype` casts only the vision stack (both ViTs, the
1x1 convs and the resampler) to fp16. The VPT Transformer-XL asserts fp32 inside its attention
(the same assert that blocks VPT fp16 in ``rsg.policy_vpt``), so it and the heads stay fp32.

torch / timm are imported lazily (in :func:`build_rocket3_class`).
"""

from __future__ import annotations

from typing import Any

from rsg.policy_vpt.vendor import ensure_vendor_path

BINARY_ACTION_KEYS = (
    "forward", "back", "left", "right", "inventory", "sprint", "sneak", "jump", "attack", "use",
    "hotbar_1", "hotbar_2", "hotbar_3", "hotbar_4", "hotbar_5", "hotbar_6", "hotbar_7", "hotbar_8", "hotbar_9",
)  # fmt: skip
VIEW_BACKBONE = "vit_base_patch16_224.dino"
MASK_BACKBONE = "vit_tiny_patch16_224.augreg_in21k_ft_in1k"
DEFAULT_CONFIG: dict[str, Any] = {
    "hiddim": 1024,
    "num_heads": 8,
    "num_layers": 4,
    "timesteps": 128,
    "mem_len": 128,
    "num_view_tokens": 1,
    "use_prev_action": False,
}

_CLASS = None


def build_rocket3_class():
    """Define (once) and return the ``Rocket3Policy`` nn.Module class."""
    global _CLASS
    if _CLASS is not None:
        return _CLASS

    import timm  # noqa: PLC0415
    import torch  # noqa: PLC0415
    import torch.nn.functional as F  # noqa: PLC0415
    from torch import nn  # noqa: PLC0415

    ensure_vendor_path()
    from vpt_lib.action_head import make_action_head  # noqa: PLC0415
    from vpt_lib.scaled_mse_head import ScaledMSEHead  # noqa: PLC0415
    from vpt_lib.tree_util import tree_map  # noqa: PLC0415
    from vpt_lib.util import FanInInitReLULayer, ResidualRecurrentBlocks  # noqa: PLC0415

    from rsg.policy_vpt.loader import _action_space  # noqa: PLC0415  (same VPT action space)

    class PrevActionEmbedding(nn.Module):
        """Optional previous-action token (absent from the released 1.5x checkpoint)."""

        def __init__(self, hiddim: int):
            super().__init__()
            self.camera_layer = nn.Linear(2, hiddim)
            self.binary_layers = nn.ModuleDict({f"act_{k}": nn.Embedding(2, hiddim) for k in BINARY_ACTION_KEYS})

        def forward(self, action: dict):
            out = self.camera_layer(action["camera"].float())
            for k in BINARY_ACTION_KEYS:
                out = out + self.binary_layers[f"act_{k}"](action[k.replace("_", ".")])
            return out

    class Rocket3Policy(nn.Module):
        def __init__(self, hiddim=1024, num_heads=8, num_layers=4, timesteps=128, mem_len=128, num_view_tokens=1, use_prev_action=False, temperature=1.0):
            super().__init__()
            _mapper, space = _action_space()
            # Parameter names below follow the released checkpoint's state dict.
            self.value_head = ScaledMSEHead(hiddim, 1, norm_type="ewma", norm_kwargs=None)
            self.pi_head = make_action_head(space, hiddim, temperature=temperature)
            self.view_backbone = timm.create_model(VIEW_BACKBONE, pretrained=False, features_only=True)
            cfg = timm.data.resolve_model_data_config(self.view_backbone)
            self.register_buffer("rgb_mean", torch.tensor(cfg["mean"]).view(1, 3, 1, 1) * 255.0, persistent=False)
            self.register_buffer("rgb_std", torch.tensor(cfg["std"]).view(1, 3, 1, 1) * 255.0, persistent=False)
            self.mask_backbone = timm.create_model(MASK_BACKBONE, pretrained=False, features_only=True, in_chans=1)
            view_ch = self.view_backbone.feature_info[-1]["num_chs"]
            mask_ch = self.mask_backbone.feature_info[-1]["num_chs"]
            self.updim_obs = nn.Conv2d(view_ch, hiddim, kernel_size=1, bias=False)
            self.updim_cross = nn.Conv2d(view_ch + mask_ch, hiddim, kernel_size=1, bias=False)
            self.num_view_tokens = num_view_tokens
            self.view_cls_tokens = nn.Parameter(torch.zeros(1, num_view_tokens, hiddim))
            layer = nn.TransformerEncoderLayer(d_model=hiddim, nhead=num_heads, dim_feedforward=hiddim * 2, dropout=0.1, batch_first=True)
            self.view_resampler = nn.TransformerEncoder(layer, num_layers=num_layers, enable_nested_tensor=False)
            self.interaction = nn.Embedding(10, hiddim)
            self.num_step_tokens = num_view_tokens + 1
            self.aux_view_token_index = -2
            self.use_prev_action = use_prev_action
            if use_prev_action:
                self.action_embedding_layer = PrevActionEmbedding(hiddim)
                self.num_step_tokens += 1
                self.aux_view_token_index -= 1
            self.dropout_embedding = nn.Parameter(torch.zeros(1, 1, hiddim))
            self.recurrent = ResidualRecurrentBlocks(
                hidsize=hiddim,
                timesteps=timesteps * self.num_step_tokens,
                recurrence_type="transformer",
                is_residual=True,
                use_pointwise_layer=True,
                pointwise_ratio=4,
                pointwise_use_activation=False,
                attention_mask_style="clipped_causal",
                attention_heads=num_heads,
                attention_memory_size=(mem_len + timesteps) * self.num_step_tokens,
                n_block=num_layers,
            )
            self.lastlayer = FanInInitReLULayer(hiddim, hiddim, layer_type="linear", batch_norm=False, layer_norm=True)
            self.final_ln = nn.LayerNorm(hiddim)
            self.aux_vis_head = nn.Linear(hiddim, 1 + 2 + 4)
            self.vision_dtype = torch.float32

        # ---- precision -------------------------------------------------------------------
        def vision_modules(self):
            return (self.view_backbone, self.mask_backbone, self.updim_obs, self.updim_cross, self.view_resampler)

        def set_vision_dtype(self, dtype) -> None:
            """fp16 for the vision stack only; the Transformer-XL and heads stay fp32."""
            for m in self.vision_modules():
                m.to(dtype)
            self.view_cls_tokens.data = self.view_cls_tokens.data.to(dtype)
            self.vision_dtype = dtype

        # ---- encoders --------------------------------------------------------------------
        def _rgb(self, x_bhwc):
            x = x_bhwc.permute(0, 3, 1, 2).float()
            x = (x - self.rgb_mean) / self.rgb_std
            return x.to(self.vision_dtype)

        def encode_goal(self, goal_rgb, goal_mask, obj_id):
            """goal_rgb (B,224,224,3) uint8, goal_mask (B,224,224) {0,1}, obj_id (B,) long.

            Returns ``(goal_tokens (B,196,D), event_token (B,1,D))``; run once per instruction.
            """
            g = self.view_backbone(self._rgb(goal_rgb))[-1]
            m = self.mask_backbone(goal_mask.unsqueeze(1).to(self.vision_dtype))[-1]
            goal = self.updim_cross(torch.cat([g, m], dim=1))
            goal_tokens = goal.flatten(2).transpose(1, 2)  # (B, 196, D)
            event = self.interaction(obj_id.long() + 1).unsqueeze(1)  # (B, 1, D)
            return goal_tokens, event

        def view_tokens(self, image, goal_tokens):
            """image (B,224,224,3) uint8 + cached goal tokens -> (B, n_view, D) fp32."""
            obs = self.updim_obs(self.view_backbone(self._rgb(image))[-1]).flatten(2).transpose(1, 2)
            q = self.view_cls_tokens.expand(obs.shape[0], -1, -1)
            tokens = self.view_resampler(torch.cat([q, obs, goal_tokens], dim=1))
            return tokens[:, : self.num_view_tokens].float()

        # ---- temporal --------------------------------------------------------------------
        def initial_state(self, batch_size: int = 1):
            dev = self.final_ln.weight.device
            return tree_map(lambda t: t.to(dev), self.recurrent.initial_state(batch_size))

        def _temporal(self, step_tokens, state):
            """step_tokens (B, T, n, D) fp32 -> heads; ``state`` is the Transformer-XL memory."""
            b, t, n, d = step_tokens.shape
            x = step_tokens.reshape(b, t * n, d)
            first = torch.zeros((b, t * n), dtype=torch.bool, device=x.device)
            x, state = self.recurrent(x, first, state)
            x = self.final_ln(self.lastlayer(F.relu(x, inplace=False))).reshape(b, t, n, d)
            aux = self.aux_vis_head(x[:, :, self.aux_view_token_index])
            ctrl = x[:, :, -1]
            out = {
                "pi_logits": self.pi_head(ctrl),
                "vpred": self.value_head(ctrl),
                "exist": aux[..., 0:1],
                "point": aux[..., 1:3],
                "bbox": aux[..., 3:7],
            }
            return out, state

        def _prev_action_token(self, prev_action, keep, b):
            """(B, 1, D). ``prev_action`` is a MineStudio env action dict (0/1 buttons with
            ``hotbar.N`` keys, ``camera`` = [pitch, yaw] degrees) or None; ``keep`` (B,) in {0,1}
            blends it with the learned dropout token exactly as training did (None = keep)."""
            drop = self.dropout_embedding.expand(b, 1, -1)
            if prev_action is None:
                return drop
            tok = self.action_embedding_layer(prev_action).reshape(b, 1, -1)
            if keep is None:
                return tok
            k = keep.reshape(b, 1, 1).float()
            return tok * k + drop * (1 - k)

        def step(self, image, goal, state, prev_action=None, prev_action_keep=None):
            """One control step with a cached goal. image (B,224,224,3) uint8; goal from encode_goal.

            With the released checkpoint (``use_prev_action=True``) pass the previous env
            action; ``None`` substitutes the learned "no previous action" token.
            """
            goal_tokens, event = goal
            b = image.shape[0]
            toks = [self.view_tokens(image, goal_tokens), event.float()]
            if self.use_prev_action:
                toks.append(self._prev_action_token(prev_action, prev_action_keep, b))
            return self._temporal(torch.cat(toks, dim=1).unsqueeze(1), state)

        def forward(self, input: dict, state_in=None):
            """Reference path (as released): re-encodes the goal on every step.

            ``input`` uses the MineStudio layout: ``image`` (B,T,H,W,3), ``cross_view`` dict
            with ``cross_view_image`` (B,T,H,W,3), ``cross_view_obj_mask`` (B,T,H,W),
            ``cross_view_obj_id`` (B,T).
            """
            b, t = input["image"].shape[:2]
            cv = input["cross_view"]
            flat = lambda x: x.reshape(b * t, *x.shape[2:])  # noqa: E731
            goal_tokens, event = self.encode_goal(flat(cv["cross_view_image"]), flat(cv["cross_view_obj_mask"]), flat(cv["cross_view_obj_id"]))
            toks = [self.view_tokens(flat(input["image"]), goal_tokens), event.float()]
            if self.use_prev_action:
                prev = input.get("env_prev_action")
                prev = None if prev is None else {k: flat(v) for k, v in prev.items()}
                keep = input.get("prev_action_dropout")
                toks.append(self._prev_action_token(prev, None if keep is None else flat(keep), b * t))
            step_tokens = torch.cat(toks, dim=1).reshape(b, t, self.num_step_tokens, -1)
            if state_in is None:
                state_in = self.initial_state(b)
            return self._temporal(step_tokens, state_in)

    _CLASS = Rocket3Policy
    return _CLASS
