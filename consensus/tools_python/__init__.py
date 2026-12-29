"""Python code execution tool provider for Consensus.

Provides a sandboxed Python execution environment for AI participants
to write and run code during discussions. Uses multi-layered security:

1. AST pre-analysis — rejects dangerous imports/calls before execution
2. Subprocess isolation — code runs in a separate process
3. Resource limits — RLIMIT_AS (memory), RLIMIT_CPU (CPU time)
4. Restricted builtins and import whitelist in the worker process
5. Optional macOS sandbox-exec: no network; writes only to the per-run
   directory (#97); no reads under the user-data roots except the
   interpreter's own directories and the run directory (#163)
6. On Linux, bubblewrap when it is installed and works: no network; only the
   system's programs and libraries, the interpreter and the run directory
   exist (#191)

Also provides an install_python_package tool that lets participants
request library installation with user approval.

The package is split by concern (issue #61): ``constants``, ``schemas``,
``environment``, ``process``, ``read_paths`` (what the worker may read),
``bubblewrap``, ``execution`` (``execute_python``), ``result`` (worker output
to ``ToolResult``), ``install`` (``install_python_package``) and ``provider``.
Production code imports only the name below; tests import private helpers
from their submodule.
"""

from .provider import create_python_provider

__all__ = ["create_python_provider"]
