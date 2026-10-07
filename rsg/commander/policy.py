"""EscalationPolicy (docs/COMMANDER.md 8): which model plans this time.

Sonnet (role ``commander``) by default. Opus (role ``escalation``) on: a phase start, the second
consecutive failed program on the same objective, a death / respawn / invariant violation, a
program that asked to escalate or had confidence < 0.5, a glance ``escalate``, two critic vetoes
on one step, the first entry into a new risk zone, and the global no-progress watchdog ([R2]).
De-escalation: after one Opus program verifies in a phase, plans go back to Sonnet. Budget-aware:
past 70% of the shadow budget, Opus only for deaths and phase starts.
"""

from __future__ import annotations

from dataclasses import dataclass

ALWAYS_ESCALATE = frozenset({"phase_change", "start_phase", "death", "no_progress_global", "failure", "opus_dimension"})
ESCALATE = frozenset({"glance_escalate", "critic_vetoes", "invariant", "low_confidence", "model_asked", "risk_zone", "repeat_failure"})


@dataclass(frozen=True)
class RoleChoice:
    role: str  # commander | escalation
    reason: str


@dataclass
class EscalationPolicy:
    enabled: bool = True
    phase_start: bool = True
    opus_verified_in_phase: bool = False

    def pick(self, trigger: str, *, flags: set[str] | frozenset[str] = frozenset(), budget_level: float = 0.0) -> RoleChoice:
        if not self.enabled:
            return RoleChoice("commander", "escalation off")
        want = (set(flags) | {trigger}) & (ALWAYS_ESCALATE | ESCALATE)
        if trigger == "start" and self.phase_start:
            want.add("start_phase")
        if not want:
            return RoleChoice("commander", "default")
        if budget_level >= 0.7 and not (want & {"death", "phase_change", "start_phase", "opus_dimension"}):
            return RoleChoice("commander", f"budget {budget_level:.0%}: Opus only for deaths and phase starts ({', '.join(sorted(want))})")
        if self.opus_verified_in_phase and not (want & ALWAYS_ESCALATE):
            return RoleChoice("commander", f"de-escalated (an Opus program verified this phase; {', '.join(sorted(want))})")
        return RoleChoice("escalation", ", ".join(sorted(want)))


__all__ = ["EscalationPolicy", "RoleChoice"]
