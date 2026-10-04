"""Strategist directives and the bounded risk policy.

The strategist emits a :class:`Directive`: route stage, objectives, risk-policy updates,
deadline adjustments and preferred options. The directive changes BOTH the option set
(objectives / preferred skills / biases feed the option generator; gates still filter)
AND reflex thresholds (risk policy) - otherwise the planner would be a narrator.

Rules enforced here:
* every risk setting is a number with bounds fixed in core (``Field(ge=, le=)``); a model
  can tune but cannot ban (there is no boolean "never do X" field) and cannot loosen a
  value past a safety floor taken from the playbook (e.g. creeper retreat >= 7 blocks,
  pause alarm on a health drop of at most 4 HP within 1 s);
* ``extra="forbid"``: a directive cannot carry fields that delete deadlines, gates or
  invariants;
* deadline adjustments are validated by the supervisor against each DeadlineSpec's
  declared bounds (rsg.core.knowledge.DeadlineSpec.bounds); fixed deadlines have none;
* a directive produced for an earlier stage epoch is stale and is dropped.
"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import StaleDirective
from .stamp import Stamp


class RiskPolicy(BaseModel):
    """Reflex / gate thresholds. Defaults are the playbook's; bounds are fixed in core."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    retreat_health_hp: float = Field(10.0, ge=6.0, le=16.0)  # retreat & eat below this
    pre_fight_min_hunger: int = Field(18, ge=18, le=20)  # top up before any fight (regen needs >= 18)
    creeper_retreat_blocks: float = Field(7.0, ge=7.0, le=12.0)  # fuse cancels at 7 blocks
    edge_sneak_margin_blocks: float = Field(2.0, ge=2.0, le=4.0)  # sneak within this of any edge
    lava_avoid_margin_blocks: float = Field(2.0, ge=2.0, le=5.0)
    max_voluntary_drop_blocks: int = Field(3, ge=0, le=3)  # fall damage starts above 3 blocks
    max_hostiles_engaged: int = Field(1, ge=0, le=2)
    max_charging_blazes_without_fire_res: int = Field(1, ge=0, le=1)  # 2 charging, no potion -> break LOS
    alarm_health_drop_hp: float = Field(4.0, ge=2.0, le=4.0)  # pause/reflex alarm: drop of >= X ...
    alarm_window_s: float = Field(1.0, ge=0.5, le=1.0)  # ... within this window
    min_perception_confidence: float = Field(0.8, ge=0.6, le=0.95)
    ghast_exposure_max_s: float = Field(3.0, ge=0.0, le=6.0)  # ghast fires once per 3 s with line of sight
    corpse_run_margin_s: float = Field(60.0, ge=30.0, le=180.0)  # margin before the 5-minute despawn
    structure_look_max_s: float = Field(20.0, ge=5.0, le=40.0)  # one look from high ground at spawn

    def apply(self, update: "RiskPolicyUpdate | None") -> "RiskPolicy":
        if update is None:
            return self
        changes = {k: v for k, v in update.model_dump().items() if v is not None}
        return RiskPolicy(**{**self.model_dump(), **changes})

    @classmethod
    def bounds(cls) -> dict[str, tuple[float | None, float | None]]:
        out: dict[str, tuple[float | None, float | None]] = {}
        for name, f in cls.model_fields.items():
            lo = hi = None
            for m in f.metadata:
                lo = getattr(m, "ge", lo)
                hi = getattr(m, "le", hi)
            out[name] = (lo, hi)
        return out


class RiskPolicyUpdate(BaseModel):
    """Partial update; same bounds as RiskPolicy (validated on apply and here)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    retreat_health_hp: float | None = Field(None, ge=6.0, le=16.0)
    pre_fight_min_hunger: int | None = Field(None, ge=18, le=20)
    creeper_retreat_blocks: float | None = Field(None, ge=7.0, le=12.0)
    edge_sneak_margin_blocks: float | None = Field(None, ge=2.0, le=4.0)
    lava_avoid_margin_blocks: float | None = Field(None, ge=2.0, le=5.0)
    max_voluntary_drop_blocks: int | None = Field(None, ge=0, le=3)
    max_hostiles_engaged: int | None = Field(None, ge=0, le=2)
    max_charging_blazes_without_fire_res: int | None = Field(None, ge=0, le=1)
    alarm_health_drop_hp: float | None = Field(None, ge=2.0, le=4.0)
    alarm_window_s: float | None = Field(None, ge=0.5, le=1.0)
    min_perception_confidence: float | None = Field(None, ge=0.6, le=0.95)
    ghast_exposure_max_s: float | None = Field(None, ge=0.0, le=6.0)
    corpse_run_margin_s: float | None = Field(None, ge=30.0, le=180.0)
    structure_look_max_s: float | None = Field(None, ge=5.0, le=40.0)


class ObjectiveSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["milestone", "item_target", "skill", "explore", "route"]
    target: str  # milestone id, item id, skill name, area label or route id
    params: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(5, ge=0, le=10)


class DeadlineAdjustment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    deadline_id: str
    threshold: float  # validated against DeadlineSpec.bounds by the supervisor


class Directive(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    directive_id: str = Field(default_factory=lambda: "d-" + uuid.uuid4().hex[:12])
    model_id: str
    based_on_stage_epoch: int = Field(ge=0)
    stage: str  # PhaseId value the strategist believes is current
    objectives: tuple[ObjectiveSpec, ...] = Field(default=(), max_length=5)
    risk_policy: RiskPolicyUpdate | None = None
    deadline_adjustments: tuple[DeadlineAdjustment, ...] = ()
    preferred_skills: tuple[str, ...] = Field(default=(), max_length=8)  # must be among offered options
    option_bias: dict[str, float] = Field(default_factory=dict)  # skill -> bias in [-1, 1]
    rationale: str = Field(default="", max_length=800)
    issued_at: Stamp | None = None

    @field_validator("option_bias")
    @classmethod
    def _bias_bounds(cls, v: dict[str, float]) -> dict[str, float]:
        for k, b in v.items():
            if not -1.0 <= b <= 1.0:
                raise ValueError(f"option_bias[{k!r}] must be within [-1, 1]")
        return v

    def is_stale(self, current_stage_epoch: int) -> bool:
        return self.based_on_stage_epoch != current_stage_epoch

    def require_fresh(self, current_stage_epoch: int) -> "Directive":
        if self.is_stale(current_stage_epoch):
            raise StaleDirective(
                f"directive {self.directive_id} was for stage epoch {self.based_on_stage_epoch}, now {current_stage_epoch}"
            )
        return self
