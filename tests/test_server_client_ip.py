"""Whose request the per-client limits count: ``CONSENSUS_TRUSTED_PROXIES``
and ``X-Forwarded-For`` (#201)."""

from __future__ import annotations

import pytest

from consensus.models import ConfigurationError
from consensus.server import create_web_app, middleware
from consensus.server.context import load_trusted_proxies, resolve_client
from tests.server_helpers import (  # noqa: F401  (fixture)
    api, make_client, server_home,
)

PROXIES = "127.0.0.1, ::1, 10.0.0.0/8"


@pytest.fixture
def trusted(monkeypatch):
    """The networks parsed from ``PROXIES``."""
    monkeypatch.setenv("CONSENSUS_TRUSTED_PROXIES", PROXIES)
    return load_trusted_proxies()


@pytest.mark.parametrize("peer, forwarded, client", [
    # No proxy of ours: whatever the caller sends is ignored.
    ("203.0.113.9", ["198.51.100.1"], "203.0.113.9"),
    ("127.0.0.1", ["203.0.113.9"], "203.0.113.9"),
    ("::1", ["203.0.113.9"], "203.0.113.9"),
    ("::ffff:127.0.0.1", ["::ffff:203.0.113.9"], "203.0.113.9"),
    # Entries left of the first unknown hop were sent by the caller.
    ("127.0.0.1", ["198.51.100.1, 203.0.113.9"], "203.0.113.9"),
    ("127.0.0.1", ["198.51.100.1", "203.0.113.9"], "203.0.113.9"),
    # Two proxies of ours in a row.
    ("127.0.0.1", ["198.51.100.1, 203.0.113.9, 10.1.2.3"], "203.0.113.9"),
    # Nothing usable: the last hop known for sure.
    ("127.0.0.1", [], "127.0.0.1"),
    ("127.0.0.1", ["203.0.113.9, unknown"], "127.0.0.1"),
    ("127.0.0.1", ["203.0.113.9:51234"], "127.0.0.1"),
    ("127.0.0.1", ["203.0.113.9, junk, 10.1.2.3"], "10.1.2.3"),
    ("127.0.0.1", ["10.9.9.9, 10.1.2.3"], "10.9.9.9"),
    ("unknown", ["203.0.113.9"], "unknown"),
    # One IPv6 visitor holds a whole /64 and could rotate through it.
    ("127.0.0.1", ["2001:db8:1:2:aaaa::1"], "2001:db8:1:2::/64"),
    ("2001:db8:1:2:bbbb::1", [], "2001:db8:1:2::/64"),
])
def test_the_client_is_the_first_hop_we_do_not_run(
        trusted, peer, forwarded, client):
    assert resolve_client(peer, forwarded, trusted) == client


def test_without_the_setting_no_header_counts(monkeypatch):
    monkeypatch.delenv("CONSENSUS_TRUSTED_PROXIES", raising=False)
    assert load_trusted_proxies() == ()
    assert resolve_client("127.0.0.1", ["203.0.113.9"], ()) == "127.0.0.1"


@pytest.mark.parametrize("value", [
    "localhost", "10.0.0.1/8", "10.0.0.0/99",
    # Everybody a proxy: the caller could claim any address.
    "0.0.0.0/0", "::/0",
    # Peers are compared as plain IPv4, so this would never match.
    "::ffff:127.0.0.1",
])
def test_a_bad_setting_stops_the_start(
        server_home, monkeypatch, value):  # noqa: F811
    monkeypatch.setenv("CONSENSUS_TRUSTED_PROXIES", f"127.0.0.1,{value}")
    with pytest.raises(ConfigurationError, match="CONSENSUS_TRUSTED_PROXIES"):
        create_web_app()


async def test_the_api_limit_counts_visitors_apart(
        server_home, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CONSENSUS_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.setattr(middleware, "RATE_LIMIT_MAX", 1)
    client = await make_client(multi_user=False)
    try:
        statuses = [(await api(client, "list_discussion_methods",
                               headers={"X-Forwarded-For": ip})).status
                    for ip in ("203.0.113.9", "203.0.113.10", "203.0.113.9")]
    finally:
        await client.close()
    assert statuses == [200, 200, 429]


@pytest.mark.parametrize("setting, forwarded, warned", [
    ("", None, False),  # no proxy in sight
    ("", "203.0.113.9", True),  # the proxy is not named
    ("10.0.0.1", "203.0.113.9", True),  # another one is
    ("127.0.0.1", None, True),  # the proxy does not send the header
    ("127.0.0.1", "203.0.113.9:51234", True),  # or no plain address
    ("127.0.0.1", "203.0.113.9", False),
])
async def test_a_proxy_that_hides_its_visitors_is_logged_once(
        server_home, monkeypatch, caplog,  # noqa: F811
        setting, forwarded, warned):
    monkeypatch.setenv("CONSENSUS_TRUSTED_PROXIES", setting)
    client = await make_client(multi_user=False)
    try:
        for _ in range(2):
            await api(client, "list_discussion_methods", headers={
                "X-Forwarded-For": forwarded} if forwarded else {})
    finally:
        await client.close()
    logged = [r.getMessage() for r in caplog.records
              if "CONSENSUS_TRUSTED_PROXIES" in r.getMessage()]
    assert len(logged) == warned
    assert all("127.0.0.1" in message for message in logged)
