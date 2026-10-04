"""Process-level enforcement of the privileged boundary.

``install_process_guards`` is called by the runner immediately after
``install_ruleset`` and before any body, perception or model is constructed.

AGENT role in a RULESET_* mode:
  * import guard: a ``sys.meta_path`` finder refuses every module in
    :data:`AGENT_FORBIDDEN_MODULES` (StateBody / SimBody / hybrid bodies, evaluator,
    validation, training, fact importers, lesson promotion, NBT and RCON libraries).
    Modules already imported at install time are a hard error.
  * filesystem guard: a ``sys.addaudithook`` hook refuses ``open`` / ``listdir`` /
    ``scandir`` / copy / rename events under the configured game directory (saves,
    logs, mod output, options.txt ...) and any extra forbidden roots, except the
    exact client-jar path (static assets) and explicitly allowed files.
  * the installed ruleset is locked (cannot be reset).

EVALUATOR role in a RULESET_* mode:
  * import guard refuses agent internals (it has no handle into agent memory), and the
    filesystem guard refuses the agent's run-log directory until the run terminated.

Audit hooks cannot be removed, so these guards are only ever installed in real run
processes and in child interpreters spawned by tests (tests/core/test_guards.py).
"""

import importlib.abc
import os
import sys
import threading
from pathlib import Path
from typing import Iterable, Sequence

from .errors import (
    PrivilegedFileAccessForbidden,
    PrivilegedImportForbidden,
    RulesetViolation,
)
from .ruleset import ProcessRole, Ruleset, _lock_active_ruleset, active_ruleset, install_ruleset

AGENT_FORBIDDEN_MODULES: tuple[str, ...] = (
    # privileged bodies
    "rsg.bodies.state",
    "rsg.bodies.sim",
    "rsg.bodies.hybrid",
    # evaluator / validation / training / offline-only write paths
    "rsg.eval",
    "rsg.validation",
    "rsg.training",
    "rsg.knowledge.importers",
    "rsg.knowledge.promote",
    # third-party world-file / server-control libraries
    "nbtlib",
    "nbt",
    "anvil",
    "amulet",
    "mcrcon",
    "rcon",
    "aiomcrcon",
)
"""Modules the AGENT role may not import during a ruleset run (prefix match)."""

AGENT_SIDE_PACKAGES: tuple[str, ...] = (
    "rsg.core",
    "rsg.perception",
    "rsg.worldmodel",
    "rsg.bodies.pixel",
    "rsg.shell",
    "rsg.motor",
    "rsg.skills",
    "rsg.gates",
    "rsg.supervisor",
    "rsg.arbiter",
    "rsg.strategist",
    "rsg.llm",
    "rsg.knowledge",
)
"""Packages that run inside the AGENT process. Their import graph (static, any nesting
level) must not reach :data:`AGENT_FORBIDDEN_MODULES` (tests/core/test_import_boundaries.py).
``rsg.runner`` is excluded: it reaches bodies through rsg.core.registry lazily, and the
runtime import guard then refuses privileged bodies in ruleset runs."""

EVALUATOR_FORBIDDEN_MODULES: tuple[str, ...] = (
    "rsg.strategist",
    "rsg.llm",
    "rsg.supervisor",
    "rsg.worldmodel",
    "rsg.arbiter",
    "rsg.motor",
    "rsg.skills",
    "rsg.perception",
    "rsg.bodies",
)


def _matches(fullname: str, prefixes: Iterable[str]) -> str | None:
    for p in prefixes:
        if fullname == p or fullname.startswith(p + "."):
            return p
    return None


class _ForbiddenImportFinder(importlib.abc.MetaPathFinder):
    def __init__(self, prefixes: Sequence[str], reason: str) -> None:
        self.prefixes = tuple(prefixes)
        self.reason = reason

    def find_spec(self, fullname, path, target=None):  # noqa: D401 - importlib API
        hit = _matches(fullname, self.prefixes)
        if hit is not None:
            raise PrivilegedImportForbidden(
                f"import of {fullname!r} is forbidden ({self.reason}; matched {hit!r})", name=fullname
            )
        return None


_IMPORT_FINDERS: list[_ForbiddenImportFinder] = []


def install_import_guard(prefixes: Sequence[str], reason: str) -> None:
    """Refuse future imports of ``prefixes``; fail if any is already imported."""
    already = sorted(m for m in list(sys.modules) if _matches(m, prefixes))
    if already:
        raise RulesetViolation(f"forbidden modules already imported before guard install: {already}")
    finder = _ForbiddenImportFinder(prefixes, reason)
    sys.meta_path.insert(0, finder)
    _IMPORT_FINDERS.append(finder)


# --- filesystem audit guard ----------------------------------------------------------------------

_FS_STATE = threading.local()
_FS_GUARD_INSTALLED = False

_AUDITED_PATH_EVENTS = {
    "open": (0,),
    "os.listdir": (0,),
    "os.scandir": (0,),
    "os.rename": (0, 1),
    "os.remove": (0,),
    "os.rmdir": (0,),
    "os.mkdir": (0,),
    "shutil.copyfile": (0, 1),
    "shutil.copytree": (0, 1),
    "shutil.move": (0, 1),
    "sqlite3.connect": (0,),
}


def _norm(p: object) -> str | None:
    if isinstance(p, int) or p is None:
        return None
    try:
        s = os.fsdecode(p)  # type: ignore[arg-type]
    except TypeError:
        return None
    if s in ("", ":memory:"):
        return None
    return os.path.normcase(os.path.realpath(os.path.abspath(s)))


def install_fs_guard(forbidden_roots: Sequence[Path | str], allowed_files: Sequence[Path | str] = ()) -> None:
    """Install an audit hook refusing access under ``forbidden_roots`` (except ``allowed_files``)."""
    global _FS_GUARD_INSTALLED
    roots = tuple(r for r in (_norm(x) for x in forbidden_roots) if r)
    allowed = frozenset(a for a in (_norm(x) for x in allowed_files) if a)

    def _under(path: str) -> str | None:
        for r in roots:
            if path == r or path.startswith(r + os.sep):
                return r
        return None

    def hook(event: str, args: tuple) -> None:
        idxs = _AUDITED_PATH_EVENTS.get(event)
        if idxs is None:
            return
        if getattr(_FS_STATE, "busy", False):
            return
        _FS_STATE.busy = True
        try:
            for i in idxs:
                if i >= len(args):
                    continue
                p = _norm(args[i])
                if p is None or p in allowed:
                    continue
                root = _under(p)
                if root is not None:
                    raise PrivilegedFileAccessForbidden(
                        f"{event} on {p!r} is forbidden at run time (under {root!r})"
                    )
        finally:
            _FS_STATE.busy = False

    sys.addaudithook(hook)
    _FS_GUARD_INSTALLED = True


def install_process_guards(
    ruleset: Ruleset,
    *,
    forbidden_roots: Sequence[Path | str] = (),
    allowed_files: Sequence[Path | str] = (),
    agent_run_log_dir: Path | str | None = None,
) -> dict[str, object]:
    """Install the guards appropriate for ``ruleset`` and lock the installed ruleset.

    ``forbidden_roots`` should be the game directory of the 1.16.1 instance (saves, logs,
    options.txt, mod outputs) plus any server/world directories; ``allowed_files`` the
    client jar. Returns a description of what was installed (for the run manifest).
    """
    if active_ruleset() is None:
        install_ruleset(ruleset)
    elif active_ruleset() != ruleset:
        raise RulesetViolation("install_process_guards called with a ruleset other than the installed one")

    installed: dict[str, object] = {"mode": ruleset.mode.value, "role": ruleset.role.value}
    if ruleset.mode.is_ruleset and ruleset.role is ProcessRole.AGENT:
        if not forbidden_roots:
            raise RulesetViolation(
                "a ruleset AGENT process needs the game directory as a forbidden root "
                "(set paths.minecraft_dir in rsg.yaml)"
            )
        install_import_guard(AGENT_FORBIDDEN_MODULES, "AGENT role in a ruleset run")
        install_fs_guard(forbidden_roots, allowed_files)
        installed["import_guard"] = list(AGENT_FORBIDDEN_MODULES)
        installed["fs_guard_roots"] = [str(r) for r in forbidden_roots]
        installed["fs_guard_allowed"] = [str(a) for a in allowed_files]
    elif ruleset.mode.is_ruleset and ruleset.role is ProcessRole.EVALUATOR:
        install_import_guard(EVALUATOR_FORBIDDEN_MODULES, "EVALUATOR role during a ruleset run")
        if agent_run_log_dir is not None:
            install_fs_guard([agent_run_log_dir])
            installed["fs_guard_roots"] = [str(agent_run_log_dir)]
        installed["import_guard"] = list(EVALUATOR_FORBIDDEN_MODULES)
    _lock_active_ruleset()
    installed["locked"] = True
    return installed


def guards_installed() -> bool:
    return bool(_IMPORT_FINDERS) or _FS_GUARD_INSTALLED
