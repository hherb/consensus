"""The Linux sandbox around the ``execute_python`` worker: bubblewrap (issue #191).

``bwrap`` starts the worker in new namespaces: no network, its own processes
only, and a file system holding nothing but the system's programs and
libraries (``/usr``) and the interpreter's directories, read-only, and the run
directory. It is used when it is installed and works; many hosts and
containers forbid unprivileged user namespaces, so an empty run finds out
first. Where it does not work the code runs as it did before, and the result
says so.
"""

import asyncio
import logging
import os
import platform
import shutil
import sys
from typing import Optional

from .constants import (
    BWRAP_PRIVATE_ROOTS, BWRAP_PROBE_TIMEOUT, BWRAP_SIGNAL_EXIT_BASE,
    BWRAP_SYSTEM_PATHS, MAX_LINKS_FOLLOWED, WORKER_DIAGNOSTIC_MAX_CHARS,
)
from .process import kill_if_running
from .read_paths import _is_same_or_ancestor, interpreter_paths, readable_paths

logger = logging.getLogger(__name__)

#: ``bwrap`` executables an empty run has succeeded under. A failure is not
#: remembered, so installing or permitting it needs no restart.
_working: set[str] = set()


def find_bwrap() -> Optional[str]:
    """Return the path of ``bwrap`` on Linux, or None if it is not installed."""
    return shutil.which("bwrap") if platform.system() == "Linux" else None


def visible_paths() -> list[str]:
    """Return the paths the worker sees read-only: the system's as spelled, then
    the interpreter's, resolved."""
    return [*BWRAP_SYSTEM_PATHS, *readable_paths(BWRAP_PRIVATE_ROOTS)]


def _is_visible(path: str, visible: list[str]) -> bool:
    """Return True if *path* is one of *visible* or lies under one."""
    return any(_is_same_or_ancestor(root, path) for root in visible)


def links_to(path: str) -> dict[str, str]:
    """Return every symbolic link followed when *path* is opened.

    Args:
        path: An absolute path.

    Returns:
        Link to target, as the link spells it. A link's own directory is
        resolved. Empty if the links form a loop.
    """
    links: dict[str, str] = {}
    followed = 0
    current, rest = "/", path.split("/")
    while rest:
        part = rest.pop(0)
        if part in ("", ".", ".."):
            current = os.path.dirname(current) if part == ".." else current
            continue
        step = os.path.join(current, part)
        if not os.path.islink(step):
            current = step
            continue
        followed += 1
        if followed > MAX_LINKS_FOLLOWED:
            return {}
        target = links[step] = os.readlink(step)
        if os.path.isabs(target):
            current = "/"
        rest = target.split("/") + rest
    return links


def hidden_entries() -> list[str]:
    """Return the ``sys.path`` entries the worker searches but cannot see.

    A module there fails to import with a plain ``ModuleNotFoundError``, as
    under Seatbelt (``read_paths.hidden_path_entries``, issue #169).
    """
    visible = visible_paths()
    return [entry for entry in sys.path[1:]
            if entry and not _is_visible(os.path.realpath(entry), visible)]


def build_command(bwrap: str, worker_cmd: list[str], sandbox_dir: str) -> list[str]:
    """Return the command that runs *worker_cmd* under bubblewrap.

    Directories are mounted under their resolved paths. The links that lead to
    them are made again, not mounted: a venv's ``python`` is a link, often to
    one in ``~/.local``, and mounting what is around it would show user data.

    Args:
        bwrap: Path of the ``bwrap`` executable.
        worker_cmd: The worker's command line; its first item is a path.
        sandbox_dir: The run directory, the only place it may write (besides
            the ``/dev`` of its own, which vanishes with it).

    Returns:
        The command as an argument list.
    """
    run_dir = os.path.realpath(sandbox_dir)
    visible = visible_paths()
    links: dict[str, str] = {}
    for path in (worker_cmd[0], sandbox_dir, *sorted(interpreter_paths())):
        links.update(links_to(os.path.abspath(path)))
    cmd = [bwrap, "--unshare-all", "--die-with-parent", "--new-session",
           "--cap-drop", "ALL"]
    for path in visible:
        cmd += ["--ro-bind-try", path, path]
    for link, target in links.items():
        if not _is_visible(link, visible):
            cmd += ["--symlink", target, link]
    return [*cmd, "--proc", "/proc", "--dev", "/dev",
            "--bind", run_dir, run_dir, "--remount-ro", "/",
            "--chdir", run_dir, "--", *worker_cmd]


async def _starts(cmd: list[str], env: dict[str, str], cwd: str) -> bool:
    """Return True if the worker starts under *cmd*, given no code to run."""
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            env=env, cwd=cwd)
        _, stderr = await asyncio.wait_for(
            process.communicate(), timeout=BWRAP_PROBE_TIMEOUT)
    except (OSError, asyncio.TimeoutError) as e:
        logger.warning("bubblewrap is installed but does not start; code runs "
                       "without an operating-system sandbox: %r", e)
        return False
    finally:
        await kill_if_running(process)
    if process.returncode != 0:
        logger.warning(
            "bubblewrap is installed but does not work here (exit code %s); "
            "code runs without an operating-system sandbox: %s",
            process.returncode,
            stderr.decode("utf-8", errors="replace")[-WORKER_DIAGNOSTIC_MAX_CHARS:])
        return False
    return True


async def sandboxed_command(
    worker_cmd: list[str], sandbox_dir: str, env: dict[str, str],
) -> Optional[list[str]]:
    """Return *worker_cmd* wrapped in bubblewrap, or None if that cannot be used.

    Args:
        worker_cmd: The worker's command line.
        sandbox_dir: The run directory.
        env: The worker's environment.

    Returns:
        The command, or None off Linux, without ``bwrap``, or where an empty
        run under it fails (logged).
    """
    bwrap = find_bwrap()
    if bwrap is None:
        return None
    cmd = build_command(bwrap, worker_cmd, sandbox_dir)
    if bwrap not in _working:
        if not await _starts(cmd, env, sandbox_dir):
            return None
        _working.add(bwrap)
    return cmd


def forget_trial() -> None:
    """Have the next run try bubblewrap again: it failed after a good trial.

    The code that was running is never started again without the sandbox, as
    it could have written bwrap's error text itself.
    """
    _working.clear()


def worker_returncode(returncode: int) -> int:
    """Return bwrap's exit code as asyncio reports the worker's own.

    Args:
        returncode: ``bwrap``'s exit code.

    Returns:
        ``-N`` for a worker killed by signal N, else *returncode*.
    """
    if returncode > BWRAP_SIGNAL_EXIT_BASE:
        return BWRAP_SIGNAL_EXIT_BASE - returncode
    return returncode
