"""STEVE-1 goal conditioning: a prompt -> the 512-d MineCLIP goal embedding.

Two routes, tried in order:

1. **Visual prompts** (always available). STEVE-1 ships eleven MineCLIP video embeddings
   (``models/steve1/visual_prompt_embeds``: wood, dig, dirt, explore, leaves, seeds, flower,
   sky, swim, underwater, inventory). A prompt that names one, or contains one of its
   keywords ("chop the tree" -> wood, "mine stone" -> dig), uses it directly.
2. **Text prompts** (STEVE-1's text route): MineCLIP's text encoder, then STEVE-1's
   text-to-visual prior (a CVAE decoder, :func:`rsg.policy_vpt.loader.build_prior`). MineCLIP
   tokenises with the CLIP BPE tokenizer (Hugging Face ``openai/clip-vit-base-patch16``),
   which is **not an approved download**, so this route needs a tokenizer callable passed in
   (``text -> list[int]`` of BPE ids without BOS/EOS). Without one, a prompt that matches no
   visual prompt raises :class:`~rsg.core.errors.NotConfigured` with that hint. Nothing is
   guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from rsg.core.errors import NotConfigured

from .prompts import PROMPT_DIR, available_prompts, load_visual_prompt
from .vendor import MODELS_DIR

COMPONENT = "policy_vpt.text_prompts"
TOKENIZER_HINT = (
    "STEVE-1 text prompts need the CLIP BPE tokenizer (openai/clip-vit-base-patch16 on Hugging Face), "
    "which is not an approved download; use a visual prompt (wood, dig, dirt, explore, leaves, seeds, flower, "
    "sky, swim, underwater, inventory) or approve the tokenizer and pass it to GoalResolver(tokenizer=...)"
)

PROMPT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "wood": ("wood", "tree", "log", "chop", "timber", "trunk"),
    "dig": ("dig", "mine", "stone", "ore", "cobble", "pickaxe", "coal", "iron"),
    "dirt": ("dirt",),
    "explore": ("explore", "walk", "travel", "wander", "roam", "cross"),
    "leaves": ("leaves", "leaf"),
    "seeds": ("seed", "grass"),
    "flower": ("flower",),
    "sky": ("sky",),
    "swim": ("swim",),
    "underwater": ("underwater",),
    "inventory": ("inventory",),
}
"""Keyword -> published visual prompt. Order matters: the first prompt with a matching keyword wins."""

CLIP_BOS, CLIP_EOS, CLIP_CONTEXT = 49406, 49407, 77


def match_visual_prompt(text: str, names: list[str] | None = None) -> str | None:
    """The published visual prompt a text names (exactly, or by keyword), else None."""
    names = names if names is not None else list(PROMPT_KEYWORDS)
    t = text.strip().lower()
    if t in names:
        return t
    words = set(re.findall(r"[a-z]+", t))
    for name, keys in PROMPT_KEYWORDS.items():
        if name not in names:
            continue
        if any(k in words or any(w.startswith(k) for w in words) for k in keys):
            return name
    return None


@dataclass(frozen=True)
class Goal:
    embedding: np.ndarray  # (1, 512) float32
    source: str  # "visual:<name>" or "text:<prompt>"


def clip_token_tensor(ids: list[int]) -> np.ndarray:
    """BOS + ids (truncated) + EOS, zero-padded to CLIP's 77-token context (MineCLIP's layout)."""
    body = [int(i) for i in ids][: CLIP_CONTEXT - 2]
    out = np.zeros((1, CLIP_CONTEXT), dtype=np.int64)
    out[0, 0] = CLIP_BOS
    out[0, 1 : len(body) + 1] = body
    out[0, len(body) + 1] = CLIP_EOS
    return out


class GoalResolver:
    """Resolve prompts to STEVE-1 goal embeddings (cached per prompt)."""

    def __init__(
        self,
        *,
        prompt_dir: Path = PROMPT_DIR,
        tokenizer: Callable[[str], list[int]] | None = None,
        mineclip_file: Path = MODELS_DIR / "mineclip" / "attn.pth",
        prior_file: Path = MODELS_DIR / "steve1" / "steve1_prior.pt",
        device: str | None = None,
        deterministic_prior: bool = False,
    ) -> None:
        self.prompt_dir = prompt_dir
        self.tokenizer = tokenizer
        self.mineclip_file = mineclip_file
        self.prior_file = prior_file
        self.device = device
        self.deterministic_prior = deterministic_prior
        self._cache: dict[str, Goal] = {}
        self._mineclip: Any = None
        self._prior: Any = None

    def names(self) -> list[str]:
        return available_prompts(self.prompt_dir)

    def resolve(self, prompt: str) -> Goal:
        key = prompt.strip().lower()
        if key in self._cache:
            return self._cache[key]
        name = match_visual_prompt(key, self.names())
        if name is not None:
            goal = Goal(load_visual_prompt(name, self.prompt_dir), f"visual:{name}")
        else:
            goal = Goal(self._text_embedding(prompt), f"text:{prompt.strip()[:80]}")
        self._cache[key] = goal
        return goal

    def _text_embedding(self, prompt: str) -> np.ndarray:
        if self.tokenizer is None:
            raise NotConfigured(COMPONENT, f"no visual prompt matches {prompt!r}; {TOKENIZER_HINT}")
        import torch  # noqa: PLC0415

        from .loader import build_mineclip, build_prior  # noqa: PLC0415

        if self._mineclip is None:
            self._mineclip, _ = build_mineclip(self.mineclip_file, self.device)
            self._prior, _ = build_prior(self.prior_file, self.device)
        dev = next(self._mineclip.parameters()).device
        tokens = torch.from_numpy(clip_token_tensor(self.tokenizer(prompt))).to(dev)
        with torch.no_grad():
            text = self._mineclip.encode_text(tokens)
            visual = self._prior(text.float(), deterministic=self.deterministic_prior)
        return visual.float().cpu().numpy().reshape(1, -1).astype(np.float32)
