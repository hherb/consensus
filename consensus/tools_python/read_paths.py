"""The directories the sandbox worker's interpreter reads, for either OS sandbox."""

import contextlib
import locale
import logging
import os
import site
import stat
import sys
from pathlib import Path
from typing import Iterable

from ..frozen import is_frozen
from .constants import SEATBELT_PRIVATE_ROOTS

logger = logging.getLogger(__name__)


def interpreter_paths() -> set[str]:
    """Return the paths the sandbox worker's interpreter reads, as spelled.

    The worker runs this interpreter with this ``site`` setup, so it needs
    the prefixes and every ``sys.path`` entry (``consensus`` is in
    site-packages or, installed editable, in its finder's ``MAPPING``). The
    parent's ``sys.path[0]`` (the launch directory or script directory) is
    left out: the non-frozen worker runs with ``-P``, so it has none. A
    frozen app needs its bundle's ``Contents`` directory; otherwise the
    worker script's own directory is added. Editable namespace packages and
    ``.pth`` files written after startup (``install_python_package``) are
    included too, and so are the directories in ``LD_LIBRARY_PATH``, which
    the worker inherits.

    Returns:
        The paths that exist, not resolved.
    """
    paths = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
    paths.update(sys.path[1:])
    paths.update(filter(os.path.isabs, os.environ.get(
        "LD_LIBRARY_PATH", "").split(os.pathsep)))
    # setuptools editable installs map a package to its source dir in a finder.
    for name, module in list(sys.modules.items()):
        if name.startswith("__editable__"):
            paths.update(getattr(module, "MAPPING", {}).values())
            for dirs in getattr(module, "NAMESPACES", {}).values():
                paths.update(dirs)
    # A package installed since startup may have added a .pth (issue #166).
    for site_dir in site.getsitepackages():
        paths.update(pth_paths(site_dir))
    if is_frozen():
        paths.add(str(Path(sys.executable).resolve().parents[1]))
    else:
        # The worker runs by path (frozen.worker_command), so its directory.
        paths.add(str(Path(__file__).resolve().parents[1]))
    return {p for p in paths if p and os.path.exists(p)}


def readable_paths(private_roots: Iterable[str]) -> list[str]:
    """Return the directories an operating-system sandbox lets the worker read.

    Left out are the parent's cwd, wherever it sits in ``sys.path``, and any
    path that is or contains ``$HOME`` or one of *private_roots* (logged),
    since allowing it would undo the sandbox.

    Args:
        private_roots: Directories holding user data on this platform.

    Returns:
        ``interpreter_paths`` without those: sorted, de-duplicated real paths.
    """
    real = {os.path.realpath(p) for p in interpreter_paths()}
    with contextlib.suppress(FileNotFoundError):  # the cwd was deleted
        real.discard(os.path.realpath(os.getcwd()))
    covered = [os.path.realpath(Path.home()), *private_roots]
    broad = {p for p in real if any(_is_same_or_ancestor(p, c) for c in covered)}
    for path in sorted(broad):
        logger.warning("The sandbox will not allow reads under %r: it covers "
                       "the home directory or a user-data root", path)
    return sorted(real - broad)


def worker_read_paths() -> list[str]:
    """Return the directories the Seatbelt profile lets the worker read."""
    return readable_paths(SEATBELT_PRIVATE_ROOTS)


def hidden_path_entries() -> list[str]:
    """Return the ``sys.path`` entries the worker searches but may not read.

    The worker's path is the parent's ``sys.path[1:]`` (see
    ``interpreter_paths``). The profile hides an entry under a
    ``SEATBELT_PRIVATE_ROOTS`` root that no re-allowed directory holds: the
    launch directory when it is on ``PYTHONPATH``, or an entry that is or
    contains ``$HOME``. A module there fails to import in the worker with a
    plain ``ModuleNotFoundError`` (``result.blocked_import``, issue #169).

    Returns:
        The entries, as ``sys.path`` spells them.
    """
    readable = worker_read_paths()

    def inside(path: str, roots: Iterable[str]) -> bool:
        """Return True if *path* is one of *roots* or lies under one."""
        return any(_is_same_or_ancestor(root, path) for root in roots)

    return [entry for entry in sys.path[1:]
            if entry and inside(os.path.realpath(entry), SEATBELT_PRIVATE_ROOTS)
            and not inside(os.path.realpath(entry), readable)]


def pth_paths(site_dir: str) -> list[str]:
    """Return the directories the ``.pth`` files in *site_dir* add.

    Mirrors ``site.addsitedir`` and ``site.addpackage``: names starting with
    ``.`` and files flagged hidden are skipped, content is decoded as
    ``utf-8-sig`` with a locale fallback, and blank lines, ``#`` comments and
    lines starting with ``import`` are skipped; other lines are paths
    relative to *site_dir*. Existence is checked by the caller.

    Args:
        site_dir: A site-packages directory.

    Returns:
        The paths, unresolved; empty if *site_dir* cannot be listed.
    """
    try:
        names = sorted(n for n in os.listdir(site_dir)
                       if n.endswith(".pth") and not n.startswith("."))
    except FileNotFoundError:
        return []
    except OSError as e:
        logger.warning("Sandbox profile skips .pth files in %s: %s", site_dir, e)
        return []
    paths = []
    for name in names:
        full = os.path.join(site_dir, name)
        try:
            if getattr(os.lstat(full), "st_flags", 0) & stat.UF_HIDDEN:
                continue
            with open(full, "rb") as f:
                raw = f.read()
        except OSError as e:
            logger.warning("Sandbox profile skips unreadable %s: %s; imports from "
                           "the paths it adds will fail", full, e)
            continue
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode(locale.getencoding(), errors="replace")
        for line in text.splitlines():
            line = line.rstrip()
            if line and not line.startswith(("#", "import ", "import\t")):
                paths.append(os.path.join(site_dir, line))
    return paths


def _is_same_or_ancestor(path: str, other: str) -> bool:
    """Return True if *path* is *other* or one of its parent directories."""
    return other == path or other.startswith(path.rstrip(os.sep) + os.sep)
