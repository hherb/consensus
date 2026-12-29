"""URLs a ``--multi-user`` visitor supplies reach public hosts only (#185).

A visitor chooses a provider's base URL, an HTTP MCP server's URL and the
embedding endpoint, and the server then connects to them. Without a check
each could name an internal host (``127.0.0.1``, a cloud metadata address, a name that
resolves to a private one), which is an SSRF. So a client built for such a
URL while a visitor's request is served runs :func:`public_host_guard`
before every request and connects only to the addresses it checked, as
guarded document and image fetches do (#102). The seeded embedding endpoint,
the operator's own Ollama on ``localhost``, is the one exception (#186).

Local modes are untouched: an Ollama or LM Studio provider on ``localhost``
is the normal case there.
"""

import contextvars
from typing import Any

import httpx

from .http_fetch import (
    FetchRejected, FetchUnavailable, guarded_client_kwargs,
    require_public_host,
)
from .models import ConfigurationError

#: True while a ``--multi-user`` visitor's request is served; set for every
#: route by ``server.middleware.visitor_urls_middleware``. A client reads it
#: once, when it is built, because it may be cached and used from another
#: context later.
public_hosts_only: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "public_hosts_only", default=False,
)

HOST_REFUSED = (
    "On this shared server a provider, MCP server or embedding endpoint must "
    "be on a public host. {reason}."
)


def public_host_guard(url: str) -> list[str]:
    """Check a visitor's URL and return the addresses it may reach.

    ``require_public_host`` with its errors turned into the ones the AI and
    MCP clients already handle.

    Args:
        url: The request URL about to be sent.

    Returns:
        The host's public addresses.

    Raises:
        ConfigurationError: The host is not public or the URL has none; a
            setting for the visitor to fix, shown in our own words.
        httpx.ConnectError: The host does not resolve; retried and reported
            as a connection failure, as it is without the guard.
    """
    try:
        return require_public_host(url)
    except FetchUnavailable as e:
        raise httpx.ConnectError(str(e)) from e
    except FetchRejected as e:
        raise ConfigurationError(HOST_REFUSED.format(reason=e)) from e


def visitor_client_kwargs(public_only: bool) -> dict[str, Any]:
    """Keyword arguments for an ``httpx.AsyncClient`` of a user-supplied URL.

    Args:
        public_only: ``public_hosts_only`` as it was when the owner of the
            client was built.

    Returns:
        Nothing outside ``--multi-user``; there, the guard and the pinned
        transport. Call it once per ``httpx.AsyncClient``.
    """
    return guarded_client_kwargs(public_host_guard) if public_only else {}
