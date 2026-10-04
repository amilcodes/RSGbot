"""rsg-agent: an AI system for Minecraft Java 1.16.1 Random Seed Glitchless.

Package map (see docs/ARCHITECTURE.md and docs/MODULES.md):

    rsg.core         frozen contracts: ruleset, units, clock/pause, body protocol,
                     observations, world view, ledgers, outcomes, directives,
                     gates/arbiter/strategist interfaces, knowledge schemas, config
    rsg.perception   overlay / HUD / GUI parsers and the detector (pixel channels)
    rsg.worldmodel   single writer of WorldView snapshots and ledgers
    rsg.bodies       PixelBody (real client), StateBody (Mineflayer), SimBody, hybrids
    rsg.motor        slow verified primitives, reflexes, realtime policy runtime
    rsg.skills       set-piece skills per phase plus cross-phase survival skills
    rsg.gates        hard-safety gate registry and option generator
    rsg.supervisor   milestone clock, deadlines, invariants, alarms, executive loop
    rsg.arbiter      coded scheduler (default), Jev/OpenJev (optional), random (ablation)
    rsg.strategist   context assembler, LLM clients, directives
    rsg.runner       wiring and CLI
    rsg.eval         campaigns, evaluator process, post-run oracle, verify-run
    rsg.validation   validation world, fact scenarios, set-piece scenarios, drills
    rsg.training     teacher distillation, detector/IDM/policy training (Track B)
"""

__version__ = "0.1.0"
