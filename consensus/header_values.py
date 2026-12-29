"""Refuse a header value no HTTP request can carry, before httpx quotes it (#195)."""

import re

from .models import ConfigurationError

# What we send: printable ASCII with no space at either end (HTTP itself also
# allows a tab inside a value).
_SENDABLE_RE = re.compile(r"[!-~]([ -~]*[!-~])?")
UNSENDABLE = (
    "{what} cannot be sent: it holds a line break or other control character, "
    "a space at the start or end, or a character that is not plain ASCII. "
    "Set it again."
)


def require_sendable(value: str, what: str) -> None:
    """Raise unless *value* is empty or can be sent as a header value.

    The error h11 raises for such a value holds the whole header, credential
    included, and callers log errors with a traceback.

    Args:
        value: The API key or header value.
        what: What it is, to start the error message with.

    Raises:
        ConfigurationError: It cannot be sent. The message does not quote it.
    """
    if value and not _SENDABLE_RE.fullmatch(value):
        raise ConfigurationError(UNSENDABLE.format(what=what))
