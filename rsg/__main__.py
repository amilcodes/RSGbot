"""``python -m rsg``: the same command line as the ``rsg`` console script."""

from rsg.cli import app

if __name__ == "__main__":
    app(prog_name="rsg")
