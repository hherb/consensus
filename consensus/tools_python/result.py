"""Worker output to ``ToolResult``, and the blocked-import check (issue #169)."""

import importlib.util
import logging
from typing import Optional

from ..tools import ToolResult
from .constants import MISSING_MODULE_RE, PYTHON_MAX_OUTPUT

logger = logging.getLogger(__name__)

BLOCKED_IMPORT_HINT = (
    "Note: module '{name}' is installed on the server, but the macOS sandbox "
    "stopped the code runner from reading it. This is a server configuration "
    "problem, not a missing package: installing it again will not help. The "
    "operator should check the server log."
)


def blocked_import(error: str) -> Optional[tuple[str, str]]:
    """Return the module a run failed to import although the host has it.

    Under Seatbelt a directory the worker may not list looks empty to the
    import system, so a blocked import ends in ``ModuleNotFoundError`` like
    a missing one. The host interpreter is not sandboxed, so it can tell.

    Args:
        error: The worker's traceback text.

    Returns:
        ``(module, where the host finds it)`` if the traceback ends in a
        ``ModuleNotFoundError`` for a top-level module the host can find,
        else None.
    """
    # shortcut: top-level names only (a blocked directory hides the top-level
    # package); walk submodule_search_locations if a split namespace package
    # ever needs it. find_spec on a dotted name would import its parent here.
    match = MISSING_MODULE_RE.search(error)
    if not match:
        return None
    name = match.group(1)
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    return name, spec.origin or str(list(spec.submodule_search_locations or ()))


def format_result(result_data: dict, description: str, sandboxed: bool = False) -> ToolResult:
    """Format worker output into a ToolResult.

    Args:
        result_data: Parsed JSON from the sandbox worker.
        description: Optional description of what the code does.
        sandboxed: The worker ran under the Seatbelt profile, so a failed
            import is checked against the host (``blocked_import``).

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
        blocked = blocked_import(error) if sandboxed else None
        if blocked:
            # The origin is a host path, so it stays in the log (as in #163).
            logger.error("Seatbelt profile blocked the sandbox worker's import of "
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
