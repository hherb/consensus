"""The environments the sandbox worker (issue #189) and uv (#196) start with."""

import logging
from collections.abc import Mapping

from .constants import (
    INSTALL_ENV_NAMES, INSTALL_ENV_PREFIXES, INSTALL_INDEX_CREDENTIAL_RE,
    WORKER_ENV_NAMES, WORKER_ENV_PREFIXES, WORKER_ENV_SECRET_WORDS,
)

logger = logging.getLogger(__name__)


def _is_passed_on(
    name: str,
    names: frozenset[str] = WORKER_ENV_NAMES,
    prefixes: tuple[str, ...] = WORKER_ENV_PREFIXES,
) -> bool:
    """Return True if a child process inherits the variable called *name*.

    A listed name passes. A listed prefix passes unless the name reads as a
    credential, since a provider's key variable can be named anything.
    """
    upper = name.upper()
    if upper in names:
        return True
    return upper.startswith(prefixes) and not any(
        word in upper for word in WORKER_ENV_SECRET_WORDS)


def install_environment(env: Mapping[str, str]) -> dict[str, str]:
    """Return the environment ``uv pip install`` runs with: an allow-list.

    Installing from an sdist runs the package's build code, so uv gets the
    worker's variables plus the proxy, certificate, index and compiler
    settings it needs, and none of the provider API keys (issue #196). The
    names left out are logged at debug level, for when an install misses one;
    a uv setting among them at info level, which reaches the log file.

    Args:
        env: The application's environment (``os.environ``).

    Returns:
        A new dict; ``env`` is not changed.
    """
    kept = {
        name: value for name, value in env.items()
        if _is_passed_on(name, WORKER_ENV_NAMES | INSTALL_ENV_NAMES,
                         WORKER_ENV_PREFIXES + INSTALL_ENV_PREFIXES)
        or INSTALL_INDEX_CREDENTIAL_RE.match(name.upper())
    }
    left_out = sorted(set(env) - set(kept))
    logger.debug("Not passed to uv: %s", ", ".join(left_out))
    withheld = [
        name for name in left_out if name.upper().startswith(INSTALL_ENV_PREFIXES)]
    if withheld:
        logger.info(
            "uv settings not passed to uv pip install, as their names read as "
            "credentials: %s", ", ".join(withheld))
    return kept


def worker_environment(env: Mapping[str, str], sandbox_dir: str) -> dict[str, str]:
    """Return the worker's environment: an allow-list of ``env``, plus its run dir.

    The app's environment holds whatever ``.env`` loaded, provider API keys
    included, and the worker needs none of it. So on every platform only the
    variables an interpreter and the numerical libraries read are passed on;
    where no operating-system sandbox applies (Windows, Linux without a
    working bubblewrap) nothing else would stop the code it runs from sending
    a key out. The names left out are logged at debug level, for when a
    library misses a setting.

    Args:
        env: The application's environment (``os.environ``).
        sandbox_dir: The run's only writable directory. It becomes ``TMPDIR``,
            so scratch files and library caches land in it (issue #97), and
            ``MPLCONFIGDIR``, as matplotlib otherwise warns that
            ``~/.matplotlib`` is read-only.

    Returns:
        A new dict; ``env`` is not changed.
    """
    kept = {name: value for name, value in env.items() if _is_passed_on(name)}
    logger.debug("Not passed to the sandbox worker: %s",
                 ", ".join(sorted(set(env) - set(kept))))
    return {**kept, "TMPDIR": sandbox_dir, "MPLCONFIGDIR": sandbox_dir}
