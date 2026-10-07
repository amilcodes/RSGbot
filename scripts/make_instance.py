"""Make practice instance N from instance 1 (reads instance 1's game directory only).

    .venv/bin/python scripts/make_instance.py --n 2 --profile practice_lean [--window 1496x900] [--force]

Copies mods, config and the autoload world to ``~/Library/Application Support/minecraft-rsg-practice-N``,
writes the settings profile into its options.txt, moves its mod to oracle port 47615 + 10 (N - 1) /
frames + 1, and writes ``<live>/instanceN_launcher_entry.json`` and ``<live>/INSTANCEN_SETUP.md`` (the
launcher steps for the user). Prints a JSON summary; the oracle token is never printed.
See :mod:`rsg.practice.make_instance`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def default_window_pt() -> tuple[int, int]:
    """Instance 1's declared window (rsg.live.profile: 2992x1800 px = 1496x900 pt on Retina)."""
    from rsg.live.profile import PRACTICE_PROFILE_ENV

    return int(PRACTICE_PROFILE_ENV["RSG__CLIENT__WINDOW_WIDTH"]) // 2, int(PRACTICE_PROFILE_ENV["RSG__CLIENT__WINDOW_HEIGHT"]) // 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, required=True, help="instance number (>= 2)")
    ap.add_argument("--profile", default="practice_lean", choices=["practice", "practice_lean"])
    ap.add_argument("--window", default=None, help="launcher resolution in points, WxH (default: instance 1's declared 1496x900; 'none' leaves it unset)")
    ap.add_argument("--world", default=None, help="world folder (default: the mod's autoload_world)")
    ap.add_argument("--force", action="store_true", help="refresh an existing instance N (its world is re-copied; refused while its game runs)")
    a = ap.parse_args(argv)

    from rsg.live.paths import live_paths
    from rsg.practice.make_instance import MakeInstanceError, make_instance

    if a.window is None:
        window = default_window_pt()
    elif a.window.lower() == "none":
        window = None
    else:
        w, h = a.window.lower().split("x")
        window = (int(w), int(h))
    try:
        out = make_instance(a.n, a.profile, live_dir=live_paths().root, world=a.world, window_pt=window, force=a.force)
    except MakeInstanceError as exc:
        print(json.dumps({"ok": False, "refused": str(exc)}))
        return 2
    print(json.dumps({"ok": True, **out}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
