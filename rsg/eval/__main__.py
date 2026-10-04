"""``python -m rsg.eval during|postrun``: the evaluator processes (see rsg.eval.process)."""

from .process import main

if __name__ == "__main__":
    raise SystemExit(main())
