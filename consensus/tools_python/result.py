"""Worker output to ``ToolResult``, and the blocked-import check (issue #169)."""

import logging
from importlib.machinery import PathFinder
from typing import Callable, Iterable, Optional

from ..tools import ToolResult
from .constants import MISSING_MODULE_RE, PYTHON_MAX_OUTPUT

logger = logging.getLogger(__name__)

BLOCKED_IMPORT_HINT = (
    "Note: module '{name}' is installed on the server, but the operating-"
    "system sandbox stopped the code runner from reading it. This is a server "
    "configuration problem, not a missing package: installing it again will "
    "not help. The operator should check the server log."
)


def blocked_import(
    error: str, hidden_dirs: Callable[[], Iterable[str]],
) -> Optional[tuple[str, str]]:
    """Return the module a run failed to import because the sandbox hid it.

    A directory the worker may not list (Seatbelt) or see (bubblewrap)
    looks empty to the import system, so a blocked import ends in
    ``ModuleNotFoundError`` like a missing one. The host is not
    sandboxed, so it looks in the path entries the worker searches but
    may not read. Looking only there keeps a module the worker never had
    (one on the host's ``sys.path[0]``, or missing from a frozen
    worker's own bundle), or a hand-raised error naming an installed
    module, from being reported as blocked.

    Args:
        error: The worker's traceback text.
        hidden_dirs: Returns those path entries
            (``read_paths.hidden_path_entries`` or
            ``bubblewrap.hidden_entries``); called only for a traceback
            that ends in a failed top-level import.

    Returns:
        ``(module, where the host finds it)`` if the traceback ends in a
        ``ModuleNotFoundError`` for a top-level module in one of those
        entries, else None.
    """
    # shortcut: top-level names only (a hidden directory hides the top-level
    # package); walk submodule_search_locations if a split namespace package
    # ever needs it.
    match = MISSING_MODULE_RE.search(error)
    if not match:
        return None
    name = match.group(1)
    try:
        spec = PathFinder.find_spec(name, list(hidden_dirs()))
    except Exception:
        # Best effort: a check that fails must not cost the run its result.
        logger.warning("Cannot check whether the sandbox hid module %r", name,
                       exc_info=True)
        return None
    if spec is None:
        return None
    return name, spec.origin or str(list(spec.submodule_search_locations or ()))


def format_result(
    result_data: dict, description: str,
    hidden_dirs: Optional[Callable[[], Iterable[str]]] = None,
) -> ToolResult:
    """Format worker output into a ToolResult.

    Args:
        result_data: Parsed JSON from the sandbox worker.
        description: Optional description of what the code does.
        hidden_dirs: Given when the worker ran in an operating-system
            sandbox, so a failed import is checked against the path entries
            it hides (``blocked_import``).

    Returns:
        Formatted ToolResult.
    """
    parts: list[str] = []

    # Add description if provided
    if description:
        parts.append(f"[{description}]")

    # Check for execution errors
    error = result_data.get("error")
    if error:
        parts.append(f"Error:\n{error}")
        blocked = blocked_import(error, hidden_dirs) if hidden_dirs else None
        if blocked:
            # The origin is a host path, so it stays in the log (as in #163).
            logger.error("The OS sandbox blocked the worker's import of "
                         "%r, which the host finds at %s", *blocked)
            parts.append(BLOCKED_IMPORT_HINT.format(name=blocked[0]))

    # Add stdout output
    stdout = result_data.get("stdout", "")
    if stdout:
        parts.append(f"Output:\n{stdout}")

    # Add last expression value
    last_expr = result_data.get("last_expr")
    if last_expr is not None:
        parts.append(f"Result: {last_expr}")

    # Add stderr if present (warnings, etc.)
    stderr = result_data.get("stderr", "")
    if stderr and not error:
        parts.append(f"Warnings:\n{stderr}")

    content = "\n\n".join(parts) if parts else "(no output)"

    # Truncate if too long
    if len(content) > PYTHON_MAX_OUTPUT:
        content = content[:PYTHON_MAX_OUTPUT] + f"\n\n[Output truncated at {PYTHON_MAX_OUTPUT} characters]"

    is_error = bool(error)
    metadata = {}
    if description:
        metadata["description"] = description

    return ToolResult(content=content, is_error=is_error, metadata=metadata)
