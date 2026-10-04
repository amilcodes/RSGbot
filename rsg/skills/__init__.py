"""Skills (core-owned package marker). Each subpackage exposes ``register(registry)``:

    survival/            M12 skills_survival   survival.*
    overworld/, portal/  M13 skills_overworld  overworld.*, portal.*
    nether/              M14 skills_nether     nether.*
    endgame/             M15 skills_endgame    endgame.*

Skills never import the supervisor, arbiter, strategist, runner or bodies.
"""
