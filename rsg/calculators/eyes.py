"""Eye-of-ender budget, closed form.

The portal needs ``12 - K`` eyes with ``K ~ Binomial(12, 0.1)`` pre-filled frames
(``end_portal.frame_prefilled_chance``), so 28% of portals need all 12. Every locating
throw independently destroys the eye with ``eye.shatter_chance`` (0.2), so after T throws
``L ~ Binomial(T, 0.2)`` eyes are gone. The budget holds when ``E - L >= 12 - K``.
Reproduced figures: with 14 eyes the agent is still safe after 4 throws 99.2% of the time
and after 6 throws 96.5%; 16 eyes cover 8 throws at 99.7%.

When the portal room has been seen, pass the observed ``prefilled`` count and the
frame randomness disappears.
"""

from typing import Annotated

from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from .base import FactReader, calculator, clamp_probability
from .kills import binomial_pmf


def _frames(r: FactReader) -> int:
    return int(r.pending_num("end_portal.frame_count"))


def portal_need_distribution(r: FactReader) -> dict[int, float]:
    """P(eyes needed == n) for n = 0..frames."""
    frames = _frames(r)
    q = r.num("end_portal.frame_prefilled_chance")
    return {frames - k: binomial_pmf(frames, k, q) for k in range(frames + 1)}


def budget_probability(r: FactReader, eyes: int, throws: int, prefilled: int | None = None) -> float:
    """P(eyes left after ``throws`` locating throws >= eyes the portal needs)."""
    frames = _frames(r)
    shatter = r.num("eye.shatter_chance")
    if prefilled is None:
        need = portal_need_distribution(r)
    else:
        if not 0 <= prefilled <= frames:
            raise ValueError(f"prefilled must be 0..{frames}")
        need = {frames - prefilled: 1.0}
    total = 0.0
    for n_need, p_need in need.items():
        for lost in range(throws + 1):
            if eyes - lost >= n_need:
                total += p_need * binomial_pmf(throws, lost, shatter)
    return clamp_probability(total)


@calculator(
    "eyes_budget",
    "Probability that a stock of eyes of ender still fills the End portal after a number of locating throws "
    "(frames pre-filled with the fact-base chance unless 'prefilled' is observed; each throw shatters with the "
    "fact-base chance). Also the eyes-needed distribution (how often a portal needs all {{end_portal.frame_count}}).",
)
def eyes_budget(
    facts: FactBase,
    *,
    eyes: Annotated[int, Field(ge=0, le=64, description="Eyes of ender held (or craftable).")] = 14,
    throws: Annotated[int, Field(ge=0, le=64, description="Locating throws still to make.")] = 4,
    prefilled: Annotated[int | None, Field(ge=0, le=64, description="Frames already filled (of {{end_portal.frame_count}}), if the portal room was seen.")] = None,
) -> CalcResult:
    r = FactReader(facts)
    need = portal_need_distribution(r)
    frames = _frames(r)
    value = {
        "eyes": eyes,
        "throws": throws,
        "prefilled": prefilled,
        "probability": budget_probability(r, eyes, throws, prefilled),
        "p_need_all_frames": need[frames],
        "mean_eyes_needed": sum(n * p for n, p in need.items()),
        "need_distribution": {str(n): p for n, p in sorted(need.items())},
    }
    return r.result(value, "closed_form")


@calculator(
    "eyes_needed",
    "Smallest number of eyes of ender that fills the End portal with at least the given confidence after a planned "
    "number of locating throws.",
)
def eyes_needed(
    facts: FactBase,
    *,
    throws: Annotated[int, Field(ge=0, le=64, description="Locating throws planned.")] = 4,
    confidence: Annotated[float, Field(gt=0.0, lt=1.0, description="Required probability.")] = 0.99,
    prefilled: Annotated[int | None, Field(ge=0, le=64, description="Observed pre-filled frames (of {{end_portal.frame_count}}), if known.")] = None,
) -> CalcResult:
    r = FactReader(facts)
    frames = _frames(r)
    eyes = 0
    while budget_probability(r, eyes, throws, prefilled) < confidence:
        eyes += 1
        if eyes > frames + throws:
            raise ValueError("confidence unreachable")  # pragma: no cover - E = frames + throws always suffices
    value = {
        "throws": throws,
        "confidence": confidence,
        "eyes": eyes,
        "blaze_rods": -(-eyes // int(r.pending_num("recipe.blaze_powder_per_rod"))),
        "probability": budget_probability(r, eyes, throws, prefilled),
    }
    return r.result(value, "closed_form", notes="each eye needs one pearl and one blaze powder")


@calculator(
    "eyes_throws_supported",
    "Largest number of locating throws a stock of eyes supports at a confidence level.",
)
def eyes_throws_supported(
    facts: FactBase,
    *,
    eyes: Annotated[int, Field(ge=0, le=64, description="Eyes of ender held.")] = 14,
    confidence: Annotated[float, Field(gt=0.0, lt=1.0, description="Required probability.")] = 0.99,
    prefilled: Annotated[int | None, Field(ge=0, le=12)] = None,
) -> CalcResult:
    r = FactReader(facts)
    throws = -1
    while budget_probability(r, eyes, throws + 1, prefilled) >= confidence and throws < 64:
        throws += 1
    value = {"eyes": eyes, "confidence": confidence, "max_throws": throws if throws >= 0 else None}
    return r.result(value, "closed_form", notes="max_throws is null when even zero throws miss the confidence")
