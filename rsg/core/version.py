"""Version pins. Every fact, asset and data file in this project is pinned to 1.16.1."""

GAME_VERSION = "1.16.1"
"""The only Minecraft version this system targets. Facts for other versions are rejected."""

CORE_CONTRACT_VERSION = "1.0.0"
"""Bumped (by the core owner only) whenever a frozen contract in rsg.core changes."""

TICKS_PER_SECOND = 20
"""Game ticks per second at the normal tick rate. Tick-rate changes are banned at run time."""

RETIME_THRESHOLD_MINUTES = 13.0
"""MCSR top-level retime: random-seed 1.16+ runs under 13 minutes have pauses counted."""
