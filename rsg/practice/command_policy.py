"""Which capability a ``world.command`` line needs beyond ``COMMANDS``.

``world.command`` runs any command at permission level 2, ``/rsgp ...`` included, so a client
holding only ``COMMANDS`` could otherwise reach what the op table reserves for other tokens:
``/rsgp tick freeze`` (``SYNC_STEPPING``, TRAINING only), ``/rsgp labels once``
(``TEACHER_LABELS``) or the vanilla ``/seed`` (``SEED``). :func:`required_channels` maps a
command line onto the channels the client already enforces for the matching typed ops:

==============================  ===========================================================
command                         extra channel
==============================  ===========================================================
``seed``                        ``SEED``
``rsgp tick status``            ``MINEFLAYER_STATE_FULL`` (read only)
``rsgp tick <anything else>``   ``SYNC_STEPPING``
``rsgp labels ...``             ``TEACHER_LABELS``
``rsgp oracle ...``             ``MINEFLAYER_STATE_FULL``
other known ``rsgp`` commands   none (``COMMANDS`` covers scenario, kit, validate ...)
unknown ``rsgp`` subcommands    refused (fail closed: a newer mod build may gate them)
``function`` / ``schedule``     every gated channel (a function body cannot be inspected)
``execute ... run <cmd>``       the channels of every possible ``<cmd>`` (checked
                                recursively at every ``run`` token, so an entity or
                                score named ``run`` cannot hide the real command)
==============================  ===========================================================

Brigadier in 1.16.1 has no namespaced command aliases, and ``execute run`` takes the inner
command without a slash; a leading ``/`` is tolerated anyway.
"""

from __future__ import annotations

import shlex

from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.ruleset import Channel

RSGP_ROOT = "rsgp"

RSGP_COMMANDS_ONLY: frozenset[str] = frozenset(
    {"status", "help", "list", "scenario", "kit", "locate", "player", "difficulty", "time", "validate"}
)
"""``/rsgp`` subcommands that ``COMMANDS`` alone covers (the matching ops need COMMANDS or STATE_FULL)."""

OPAQUE_COMMANDS: frozenset[str] = frozenset({"function", "schedule"})
"""Vanilla commands that run other commands the client cannot see (data pack functions)."""

GATED_CHANNELS: frozenset[Channel] = frozenset({Channel.SYNC_STEPPING, Channel.TEACHER_LABELS, Channel.SEED})
"""Channels a ``world.command`` line could otherwise reach without holding them."""

MAX_DEPTH = 16


def tokenize(command: str) -> list[str]:
    """Split a command line like brigadier's argument reader (quotes kept together, best effort)."""
    line = command.strip()
    if line.startswith("/"):
        line = line[1:]
    try:
        return shlex.split(line, posix=True)
    except ValueError:  # unbalanced quotes: fall back to whitespace (more tokens = more checks)
        return line.split()


def required_channels(command: str) -> frozenset[Channel]:
    """Channels (beyond ``COMMANDS``) the client must hold to send ``command`` through ``world.command``.

    Raises ``PrivilegedChannelForbidden`` for an ``/rsgp`` subcommand this client does not
    know, so a mod build with new gated subcommands is never reached through a side door.
    """
    return _required(tokenize(command), 0)


def _required(tokens: list[str], depth: int) -> frozenset[Channel]:
    if not tokens:
        return frozenset()
    if depth > MAX_DEPTH:
        raise PrivilegedChannelForbidden(f"command nests execute ... run more than {MAX_DEPTH} levels")
    head = tokens[0].lower().lstrip("/")
    if head == "execute":
        need: set[Channel] = set()
        for i, tok in enumerate(tokens[1:], start=1):
            if tok.lower() == "run":
                need |= _required(tokens[i + 1 :], depth + 1)
        return frozenset(need)
    if head == "seed":
        return frozenset({Channel.SEED})
    if head in OPAQUE_COMMANDS:
        return GATED_CHANNELS
    if head != RSGP_ROOT:
        return frozenset()
    sub = tokens[1].lower() if len(tokens) > 1 else "help"
    if sub == "tick":
        action = tokens[2].lower() if len(tokens) > 2 else "status"
        return frozenset({Channel.MINEFLAYER_STATE_FULL}) if action == "status" else frozenset({Channel.SYNC_STEPPING})
    if sub == "labels":
        return frozenset({Channel.TEACHER_LABELS})
    if sub == "oracle":
        return frozenset({Channel.MINEFLAYER_STATE_FULL})
    if sub in RSGP_COMMANDS_ONLY:
        return frozenset()
    raise PrivilegedChannelForbidden(f"/rsgp {sub} is not a subcommand this client knows; use the typed op instead")

