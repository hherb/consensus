"""Error text that is safe to show to a model, a transcript or a browser (#92).

An exception's own message can carry an endpoint URL with a credential in its
query string (httpx) or an internal file path (SQLite, which matters in
``--multi-user``). Callers log the exception in full and show only this.
"""

import contextvars

import httpx

#: Whether the log belongs to someone other than the reader. Set by the
#: web server's middleware: a ``--multi-user`` visitor cannot open its log.
operator_holds_log: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "operator_holds_log", default=False,
)


#: Whether this program has no log file: ``consensus-mcp`` and the evaluation
#: CLIs only call ``logging.basicConfig``, which writes to stderr (#183).
logs_to_stderr: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "logs_to_stderr", default=False,
)


def log_pointer() -> str:
    """Say where the details of an error are, for whoever reads it (#160)."""
    if operator_holds_log.get():
        return "the server operator can find details in the log"
    if logs_to_stderr.get():
        return "details in this program's stderr output"
    return "details in the application log"


def tool_load_failure(package: str) -> str:
    """Say that a tool package failed to load and where the cause is (#96).

    Args:
        package: The package's label, e.g. "Memory" or "Document".
    """
    return f"{package} tools failed to load ({log_pointer()})"


class PublicMessageError(Exception):
    """An error whose message we word ourselves, safe to show as it is.

    Raise sites must keep it that way: no raw exception text, and any URL
    passed through ``http_fetch.redact_url``.
    """


def public_error(summary: str, exc: BaseException) -> str:
    """Return *summary* plus what of *exc* is safe to show.

    A :class:`PublicMessageError` keeps its message. Anything else is named
    by class alone, plus the HTTP status of an ``httpx.HTTPStatusError``
    (its message embeds the request URL, so it is never used).

    Args:
        summary: What failed, in our own words (e.g. "Failed to store memory").
        exc: The caught exception.

    Returns:
        ``"<summary>: <message>"`` for a :class:`PublicMessageError`, else
        ``"<summary> (<ExceptionClass>)"`` or
        ``"<summary> (HTTPStatusError, HTTP <code>)"``.
    """
    if isinstance(exc, PublicMessageError):
        return f"{summary}: {exc}"
    name = type(exc).__name__
    if isinstance(exc, httpx.HTTPStatusError):
        return f"{summary} ({name}, HTTP {exc.response.status_code})"
    return f"{summary} ({name})"
