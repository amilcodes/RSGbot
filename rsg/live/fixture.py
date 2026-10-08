"""``python -m rsg.live.fixture ...``: the incident-fixture tool under its other name (see :mod:`rsg.live.incident`)."""

from __future__ import annotations

from .incident import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
