"""``execute_python``: AST pre-analysis, the Seatbelt profile, sandboxed worker launch.

The Linux counterpart of the Seatbelt profile is in ``bubblewrap``.
"""

import ast
import asyncio
import json
import logging
import os
import platform
import shutil
import tempfile
from typing import Callable, Iterable, Optional

from ..error_text import public_error
from ..frozen import worker_command
from ..sandbox_worker import shorten_paths
from ..tools import ToolContext, ToolResult
from .bubblewrap import (
    forget_trial, hidden_entries, sandboxed_command, worker_returncode,
)
from .constants import (
    BLOCKED_ATTRS, BLOCKED_BUILTINS, BLOCKED_MODULES, BWRAP_ERROR_PREFIX,
    FALLBACK_CPU_LIMIT_SECONDS,
    MIN_WALL_TIMEOUT_SECONDS, NO_BWRAP_NOTE, NO_OS_SANDBOX_NOTE,
    SANDBOX_BWRAP, SANDBOX_NONE, SANDBOX_SEATBELT, SEATBELT_PRIVATE_ROOTS,
    SEATBELT_UNSAFE_PATH_CHARS, WALL_TIMEOUT_MULTIPLIER,
    WORKER_DIAGNOSTIC_MAX_CHARS,
)
from .environment import worker_environment
from .process import kill_if_running
from .read_paths import hidden_path_entries, worker_read_paths
from .result import format_result

logger = logging.getLogger(__name__)


def _hidden_dirs(sandbox: str) -> Optional[Callable[[], list[str]]]:
    """Return the function listing the import paths *sandbox* hides, if any."""
    if sandbox == SANDBOX_SEATBELT:
        return hidden_path_entries
    if sandbox == SANDBOX_BWRAP:
        return hidden_entries
    return None


def _compute_wall_timeout() -> float:
    """Compute wall-clock timeout that scales with the sandbox CPU limit.

    Returns:
        Timeout in seconds, always >= MIN_WALL_TIMEOUT_SECONDS.
    """
    try:
        from ..sandbox_worker import _compute_cpu_time_limit
        cpu_limit = _compute_cpu_time_limit()
    except Exception as e:
        logger.warning(
            "Could not compute sandbox CPU limit (%s); assuming %ss",
            e, FALLBACK_CPU_LIMIT_SECONDS,
        )
        cpu_limit = FALLBACK_CPU_LIMIT_SECONDS
    return max(cpu_limit * WALL_TIMEOUT_MULTIPLIER, MIN_WALL_TIMEOUT_SECONDS)


def _analyze_ast(code: str) -> list[str]:
    """Analyze code AST for dangerous patterns before execution.

    Args:
        code: Python source code to analyze.

    Returns:
        List of violation descriptions. Empty list means code is safe.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"Syntax error: {e}"]

    violations: list[str] = []

    for node in ast.walk(tree):
        # Check imports
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_level = alias.name.split(".")[0]
                if top_level in BLOCKED_MODULES:
                    violations.append(
                        f"Import of '{alias.name}' is not allowed in the sandbox"
                    )

        elif isinstance(node, ast.ImportFrom):
            if node.module:
                top_level = node.module.split(".")[0]
                if top_level in BLOCKED_MODULES:
                    violations.append(
                        f"Import from '{node.module}' is not allowed in the sandbox"
                    )

        # Check dangerous function calls
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in BLOCKED_BUILTINS:
                    violations.append(
                        f"Call to '{node.func.id}()' is not allowed in the sandbox"
                    )

        # Check dangerous attribute access
        elif isinstance(node, ast.Attribute):
            if node.attr in BLOCKED_ATTRS:
                violations.append(
                    f"Access to '{node.attr}' is not allowed in the sandbox"
                )

    return violations


def _seatbelt_subpaths(paths: Iterable[str]) -> str:
    """Render *paths* as Seatbelt ``(subpath ...)`` filters.

    A path holding a quote or backslash would break out of the profile
    string, so it is left out and logged; its imports then fail visibly.

    Args:
        paths: Resolved directory paths.

    Returns:
        The filters, space-separated.
    """
    safe = []
    for path in paths:
        if SEATBELT_UNSAFE_PATH_CHARS.intersection(path):
            logger.warning("Sandbox profile skips a path it cannot quote: %r", path)
        else:
            safe.append(f'(subpath "{path}")')
    return " ".join(safe)


def _build_macos_sandbox_cmd(
    python_executable: str,
    worker_module_args: list[str],
    sandbox_dir: str,
) -> Optional[list[str]]:
    """Build a macOS sandbox-exec command if available.

    Args:
        python_executable: Path to the Python interpreter.
        worker_module_args: Arguments for the worker module.
        sandbox_dir: Path to the temporary sandbox directory.

    Returns:
        Command list wrapped with sandbox-exec, or None if not on macOS
        or sandbox-exec is not available.

    Raises:
        ValueError: *sandbox_dir* resolves to a path the profile cannot quote.
    """
    if platform.system() != "Darwin":
        return None

    # Check if sandbox-exec is available
    sandbox_exec = "/usr/bin/sandbox-exec"
    if not os.path.exists(sandbox_exec):
        return None

    # Seatbelt profile: deny network; writes only under sandbox_dir (the
    # worker's TMPDIR, so its scratch dir lands there, issue #97); no file
    # contents or listings under the user-data roots except what the
    # interpreter needs (issue #163). Stat stays allowed everywhere, so path
    # resolution works. Seatbelt matches resolved paths (/var/folders/... is
    # /private/var/...), and the re-allow must name file-read-data: a later
    # file-read* does not override an earlier file-read-data deny.
    sandbox_real = os.path.realpath(sandbox_dir)
    if SEATBELT_UNSAFE_PATH_CHARS.intersection(sandbox_real):
        raise ValueError(f"sandbox profile cannot quote the run directory {sandbox_real!r}")
    readable = _seatbelt_subpaths(worker_read_paths() + [sandbox_real])
    private = _seatbelt_subpaths(SEATBELT_PRIVATE_ROOTS)
    profile = f"""
(version 1)
(deny default)
(allow process-exec)
(allow process-fork)
(allow file-read*)
(deny file-read-data {private})
(allow file-read-data {readable})
(allow file-write* (subpath "{sandbox_real}"))
(allow file-write* (subpath "/dev/null"))
(allow file-write-data (literal "/dev/fd/1"))
(allow file-write-data (literal "/dev/fd/2"))
(allow sysctl-read)
(allow mach-lookup)
(deny network*)
""".strip()

    return [sandbox_exec, "-p", profile, python_executable] + worker_module_args


async def _run_worker(
    cmd: list[str], code: str, description: str, sandbox: str,
    env: dict[str, str], sandbox_dir: str,
) -> ToolResult:
    """Run *code* in a worker started by *cmd* and word the outcome.

    Args:
        cmd: The worker's command line, sandbox wrapper included.
        code: The code, sent to the worker on stdin.
        description: What the code does, shown with the result.
        sandbox: The operating-system sandbox in *cmd*
            (``SANDBOX_SEATBELT``, ``SANDBOX_BWRAP`` or ``SANDBOX_NONE``).
        env: The worker's environment.
        sandbox_dir: The run directory, which becomes the worker's cwd.

    Returns:
        ToolResult with execution output or error message.
    """
    # Wall-clock timeout that scales with the dynamic CPU limit
    wall_timeout = _compute_wall_timeout()
    process = None
    try:
        # Launch worker subprocess
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                # The worker calls os.getcwd(), which fails in a directory the
                # profile cannot read.
                cwd=sandbox_dir,
            )
        except Exception as e:
            logger.error("Failed to launch sandbox worker: %s", e)
            return ToolResult(
                content=public_error(
                    "Failed to start code execution environment", e),
                is_error=True,
            )

        # Send code via stdin and wait for result with timeout
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(input=code.encode("utf-8")),
                timeout=wall_timeout,
            )
        except asyncio.TimeoutError:
            logger.warning("Sandboxed code timed out after %.0fs", wall_timeout)
            return ToolResult(
                content=(
                    f"Code execution timed out after {wall_timeout:.0f} seconds. "
                    "The code may contain an infinite loop or very long computation."
                ),
                is_error=True,
            )

        returncode = process.returncode
        if sandbox == SANDBOX_BWRAP:
            returncode = worker_returncode(returncode)

        # Parse worker output
        stdout_str = stdout_bytes.decode("utf-8", errors="replace")
        stderr_str = stderr_bytes.decode("utf-8", errors="replace")

        if returncode != 0 and not stdout_str.strip():
            # Worker crashed without producing output
            logger.warning(
                "Sandbox worker exited with code %s and no output: %s",
                returncode, stderr_str[-WORKER_DIAGNOSTIC_MAX_CHARS:],
            )
            error_msg = stderr_str.strip() or f"Process exited with code {returncode}"
            if sandbox == SANDBOX_SEATBELT and "Operation not permitted" in error_msg:
                # The profile stopped the worker loading its own files; the
                # traceback holds host paths, so it stays in the log (#163).
                logger.error("Seatbelt profile blocked the sandbox worker: %s",
                             stderr_str[-WORKER_DIAGNOSTIC_MAX_CHARS:])
                error_msg = (
                    "The macOS sandbox stopped the code runner from loading "
                    "its own files. This is a server configuration problem, "
                    "not an error in your code; the operator should check the "
                    "server log."
                )
            elif sandbox == SANDBOX_BWRAP and error_msg.startswith(BWRAP_ERROR_PREFIX):
                logger.error("bubblewrap did not start the sandbox worker: %s",
                             stderr_str[-WORKER_DIAGNOSTIC_MAX_CHARS:])
                forget_trial()
                error_msg = (
                    "The Linux sandbox (bubblewrap) could not start the code "
                    "runner. This is a server configuration problem, not an "
                    "error in your code; the operator should check the server "
                    "log. The next run tries the sandbox again."
                )
            elif "MemoryError" in error_msg:
                error_msg = "Code execution exceeded the memory limit."
            elif returncode == -9:
                # RLIMIT_AS raises MemoryError; a bare SIGKILL is usually the OS
                # OOM killer, but could be any external kill.
                error_msg = (
                    "Code execution was killed by signal 9 (SIGKILL), most "
                    "likely for running out of memory."
                )
            elif returncode == -24 or "SIGXCPU" in error_msg:
                error_msg = "Code execution exceeded the CPU time limit."
            return ToolResult(content=f"Execution error: {shorten_paths(error_msg)}",
                              is_error=True)

        # Parse JSON result from worker
        try:
            result_data = json.loads(stdout_str)
        except json.JSONDecodeError:
            # Worker produced non-JSON output (crash or unexpected behavior)
            logger.warning(
                "Sandbox worker returned non-JSON output (exit code %s): %s\n%s",
                returncode, stdout_str[:WORKER_DIAGNOSTIC_MAX_CHARS],
                stderr_str[-WORKER_DIAGNOSTIC_MAX_CHARS:],
            )
            return ToolResult(
                content=(
                    "Execution error: unexpected worker output\n"
                    f"{shorten_paths(stdout_str)[:WORKER_DIAGNOSTIC_MAX_CHARS]}\n"
                    f"{shorten_paths(stderr_str)[-WORKER_DIAGNOSTIC_MAX_CHARS:]}"
                ).rstrip(),
                is_error=True,
            )

        # Format output
        return format_result(result_data, description,
                             hidden_dirs=_hidden_dirs(sandbox))

    finally:
        # Covers timeout and cancellation alike: never leave the worker running.
        await kill_if_running(process)


async def execute_python_handler(
    arguments: dict,
    context: ToolContext,
) -> ToolResult:
    """Execute Python code in a sandboxed subprocess.

    Args:
        arguments: Tool arguments with 'code' (required) and 'description' (optional).
        context: Tool execution context.

    Returns:
        ToolResult with execution output or error message.
    """
    code = arguments.get("code", "").strip()
    description = arguments.get("description", "")

    if not code:
        return ToolResult(content="No code provided.", is_error=True)

    # Layer 1: AST pre-analysis
    violations = _analyze_ast(code)
    if violations:
        violation_list = "\n".join(f"  - {v}" for v in violations)
        return ToolResult(
            content=f"Code rejected by security analysis:\n{violation_list}",
            is_error=True,
        )

    # Prepare subprocess command (frozen app bundles a dedicated worker binary)
    python_exe, worker_args = worker_command()

    # The only writable path: the worker gets it as TMPDIR, so its scratch dir
    # and any library cache that falls back to the temp dir land inside it,
    # and the operating-system sandbox confines writes to it (issue #97).
    sandbox_dir = tempfile.mkdtemp(prefix="consensus-sandbox-")
    # Allow-listed, not inherited: the app's environment holds API keys (#189).
    worker_env = worker_environment(os.environ, sandbox_dir)

    try:
        # Try macOS sandbox-exec wrapper
        try:
            sandbox_cmd = _build_macos_sandbox_cmd(python_exe, worker_args, sandbox_dir)
        except ValueError as e:
            logger.error("Cannot build the sandbox profile: %s", e)
            return ToolResult(
                content=("Code execution is unavailable: the sandbox cannot run "
                         "from a temp directory whose path holds a quote or "
                         "backslash. The operator should check the server log."),
                is_error=True,
            )

        sandbox, note = SANDBOX_SEATBELT, ""
        if not sandbox_cmd:
            sandbox = SANDBOX_BWRAP
            sandbox_cmd = await sandboxed_command(
                [python_exe, *worker_args], sandbox_dir, worker_env)
        if not sandbox_cmd:
            sandbox = SANDBOX_NONE
            sandbox_cmd = [python_exe, *worker_args]
            note = NO_BWRAP_NOTE if platform.system() == "Linux" else NO_OS_SANDBOX_NOTE
        logger.debug("Operating-system sandbox for code execution: %s", sandbox)

        result = await _run_worker(
            sandbox_cmd, code, description, sandbox, worker_env, sandbox_dir)
        if note:
            result.content += f"\n\n{note}"
        return result
    finally:
        shutil.rmtree(sandbox_dir, ignore_errors=True)
