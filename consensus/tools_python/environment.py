"""The environment the sandbox worker is started with (issue #189)."""

from collections.abc import Mapping

from .constants import WORKER_ENV_NAMES, WORKER_ENV_PREFIXES


def worker_environment(env: Mapping[str, str], sandbox_dir: str) -> dict[str, str]:
    """Return the worker's environment: an allow-list of ``env``, plus its run dir.

    The app's environment holds whatever ``.env`` loaded, provider API keys
    included, and the worker needs none of it. Off macOS no operating-system
    sandbox stands between the code it runs and its environment, so only the
    variables an interpreter and the numerical libraries read are passed on.

    Args:
        env: The application's environment (``os.environ``).
        sandbox_dir: The run's only writable directory. It becomes ``TMPDIR``,
            so scratch files and library caches land in it (issue #97), and
            ``MPLCONFIGDIR``, as matplotlib otherwise warns that
            ``~/.matplotlib`` is read-only.

    Returns:
        A new dict; ``env`` is not changed.
    """
    kept = {
        name: value for name, value in env.items()
        if name.upper() in WORKER_ENV_NAMES
        or name.upper().startswith(WORKER_ENV_PREFIXES)
    }
    return {**kept, "TMPDIR": sandbox_dir, "MPLCONFIGDIR": sandbox_dir}
