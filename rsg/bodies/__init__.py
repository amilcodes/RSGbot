"""Bodies (core-owned package marker). Built only through rsg.core.registry:

    pixel/    M07 body_pixel   real 1.16.1 client (the only body allowed in ruleset runs)
    state/    M08 body_state   LOS-filtered Mineflayer body (rehearsal / teacher / validation)
    hybrid/   M08 body_state   Mineflayer actuator + mixed state/pixel sources (stage-two ladder)
    sim/      M09 body_sim     toy simulator (offline tests)

state, hybrid and sim are refused by the import guard in a ruleset AGENT process.
"""
