"""``python -m rsg.knowledge lint`` / ``python -m rsg.knowledge show <fact ids>`` (see rsg.knowledge.facts.main)."""

from .facts import main

if __name__ == "__main__":  # pragma: no cover - CLI shim
    raise SystemExit(main())
