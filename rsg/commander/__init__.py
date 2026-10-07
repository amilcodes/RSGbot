"""The Commander: a frontier model writes short verified programs (docs/COMMANDER.md).

One model call (Sonnet by default, Opus on escalation) reads a grounded observation packet and the
current frame and returns a typed program of at most 5 steps in our DSL (structured output). Code
validates and compiles it to existing skills with budgets, guards and expected postconditions,
runs it under the executive, gates, supervisor and reflexes, and verifies every postcondition from
perception. Deterministic monitors interrupt at tick rate; a cheap Haiku glance checks in on
salience; a critic reviews risky steps; the coded scheduler is the fallback and comparison arm.

Modules: config, dsl, compile, memory, packet, prompts, providers, caller, meter, policy, critic,
monitor, macros, planner, arbiter, wiring, segments, simrun (offline), testing, cli.
"""

from .config import CommanderConfig, load_config
from .dsl import OPS, Program, Step, parse_program, program_wire_schema

__all__ = ["OPS", "CommanderConfig", "Program", "Step", "load_config", "parse_program", "program_wire_schema"]
