"""Registration confirmed by email, through the real routes and SMTP (#139)."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from consensus import server
from consensus.auth import (
    AuthManager, MIN_PASSWORD_LENGTH, database, mailer)
from consensus.auth.constants import (
    CONFIRMATION_MAX_PER_ADDRESS, CONFIRMATION_TTL_HOURS, CONFIRMATION_WINDOW)
from consensus.models import ConfigurationError
from consensus.server import create_web_app, routes_auth
from consensus.server.context import CTX_KEY
from tests.server_helpers import (  # noqa: F401  (fixtures)
    TEST_EMAIL, TEST_PASSWORD, api, auth_cookie, fast_hashing, make_client,
    multi_client, server_home,
)
from tests.smtp_helpers import smtp_server  # noqa: F401  (fixture)

BASE_URL = "https://consensus.example.com"


@pytest.fixture
async def mail_client(server_home, fast_hashing, smtp_server,  # noqa: F811
                      monkeypatch):
    """A ``--multi-user`` server that mails through the stub server."""
    monkeypatch.setattr(mailer, "MAIL_RETRY_BASE_DELAY", 0)
    for name, value in {
            "HOST": "127.0.0.1", "PORT": str(smtp_server.port),
            "SECURITY": "none", "FROM": "noreply@example.com"}.items():
        monkeypatch.setenv(f"CONSENSUS_SMTP_{name}", value)
    monkeypatch.setenv("CONSENSUS_BASE_URL", BASE_URL)
    client = await make_client(multi_user=True)
    yield client
    await client.close()


def auth_manager(client) -> AuthManager:
    return client.app[CTX_KEY].auth_mgr


async def pending(client, token):
    return await client.post("/auth/register/pending", json={"token": token})


async def ask(client, email=TEST_EMAIL, headers=None, **extra):
    return await client.post("/auth/register", json={"email": email} | extra,
                             headers=headers)


async def confirm(client, token, password=TEST_PASSWORD, name="Alice"):
    return await client.post("/auth/register/confirm", json={
        "token": token, "password": password, "display_name": name})


async def test_the_link_creates_the_account_and_signs_in(
        mail_client, smtp_server):  # noqa: F811
    resp = await ask(mail_client, email=" ALICE@Example.com ")
    assert resp.status == 202
    assert await resp.json() == {"confirmation_sent": True}
    assert not auth_cookie(mail_client)
    [(recipients, message)] = smtp_server.mails
    assert recipients == [TEST_EMAIL]
    assert f"{BASE_URL}/#confirm=" in message.get_content()
    # Nothing exists until the link is used.
    assert auth_manager(mail_client).db.get_user_by_email(TEST_EMAIL) is None

    resp = await confirm(mail_client, smtp_server.last_token())
    assert resp.status == 200
    user = (await resp.json())["user"]
    assert (user["email"], user["display_name"]) == (TEST_EMAIL, "Alice")
    assert resp.cookies[server.AUTH_COOKIE]["httponly"]
    assert (await api(mail_client, "get_state")).status == 200


async def test_a_password_sent_with_the_request_is_never_used(
        mail_client, smtp_server):  # noqa: F811
    # Whoever asks may not own the address: its owner opening the link must
    # not activate the stranger's password.
    await ask(mail_client, password="the-attackers-password")
    await confirm(mail_client, smtp_server.last_token())
    resp = await mail_client.post("/auth/login", json={
        "email": TEST_EMAIL, "password": "the-attackers-password"})
    assert resp.status == 401


async def test_a_taken_address_gets_the_same_reply_and_a_notice(
        mail_client, smtp_server):  # noqa: F811
    await ask(mail_client)
    await confirm(mail_client, smtp_server.last_token())
    mail_client.session.cookie_jar.clear()

    new = await ask(mail_client, email="new@example.com")
    taken = await ask(mail_client)
    assert (taken.status, await taken.text()) == (new.status,
                                                  await new.text())
    recipients, message = smtp_server.mails[-1]
    assert recipients == [TEST_EMAIL]
    assert "already" in message["Subject"]
    assert "#confirm=" not in message.get_content()


@pytest.mark.parametrize("taken", [False, True])
async def test_mails_per_address_are_limited(
        mail_client, smtp_server, monkeypatch, taken):  # noqa: F811
    if taken:
        auth_manager(mail_client).db.create_user(email=TEST_EMAIL)
    for _ in range(CONFIRMATION_MAX_PER_ADDRESS):
        assert (await ask(mail_client)).status == 202
    assert (await ask(mail_client)).status == 429
    assert len(smtp_server.mails) == CONFIRMATION_MAX_PER_ADDRESS
    assert (await ask(mail_client, email="bob@example.com")).status == 202

    later = time.time() + CONFIRMATION_WINDOW + 1
    monkeypatch.setattr(database.time, "time", lambda: later)
    assert (await ask(mail_client)).status == 202


@pytest.mark.parametrize("email", [
    "", "not-an-email", "a@", "a@example.com, b@example.com",
    "a@example.com\r\nBcc: b@example.com", "a@["])
async def test_an_address_that_is_not_one_address_is_a_400(
        mail_client, smtp_server, email):  # noqa: F811
    resp = await ask(mail_client, email=email)
    assert resp.status == 400
    assert (await resp.json()) == {"error": "Valid email address required"}
    assert smtp_server.mails == []


async def test_a_failed_mail_is_reported_and_does_not_count(
        mail_client, smtp_server):  # noqa: F811
    smtp_server.refusals = ["550 relaying denied"] * (
        CONFIRMATION_MAX_PER_ADDRESS + 1)
    for _ in range(CONFIRMATION_MAX_PER_ADDRESS + 1):
        resp = await ask(mail_client)
        assert resp.status == 503
        error = (await resp.json())["error"]
        assert "Could not send" in error
        assert "relaying" not in error
    assert (await ask(mail_client)).status == 202


async def test_a_mail_that_may_have_arrived_counts_and_its_link_works(
        mail_client, smtp_server):  # noqa: F811
    smtp_server.drop_after_data = True
    for _ in range(CONFIRMATION_MAX_PER_ADDRESS):
        resp = await ask(mail_client)
        assert resp.status == 503
        assert "Check your inbox" in (await resp.json())["error"]
    assert (await ask(mail_client)).status == 429
    assert len(smtp_server.mails) == CONFIRMATION_MAX_PER_ADDRESS
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200


async def test_a_failed_cleanup_still_reports_the_mail_error(
        mail_client, smtp_server, monkeypatch, caplog):  # noqa: F811
    def locked(token):
        raise sqlite3.OperationalError("database is locked")

    smtp_server.refusals = ["550 no"]
    monkeypatch.setattr(auth_manager(mail_client).db,
                        "delete_pending_registration", locked)
    assert (await ask(mail_client)).status == 503
    assert "database is locked" in caplog.text


async def test_mails_per_client_are_limited(
        mail_client, smtp_server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes_auth, "MAIL_RATE_LIMIT_MAX", 2)
    window = routes_auth.MAIL_RATE_LIMIT_WINDOW
    start = time.time()
    monkeypatch.setattr(database.time, "time", lambda: start)
    assert (await ask(mail_client, email="v0@example.com")).status == 202
    monkeypatch.setattr(database.time, "time", lambda: start + window / 2)
    assert (await ask(mail_client, email="v1@example.com")).status == 202
    resp = await ask(mail_client, email="v2@example.com")
    assert resp.status == 429
    assert "error" in await resp.json()
    assert len(smtp_server.mails) == 2

    # Only the first request has left the window: room for one more.
    monkeypatch.setattr(database.time, "time", lambda: start + window + 1)
    assert (await ask(mail_client, email="v2@example.com")).status == 202
    # No header of the caller's gets it a count of its own.
    resp = await ask(mail_client, email="v3@example.com",
                     headers={"X-Forwarded-For": "203.0.113.9",
                              "X-Real-IP": "203.0.113.9"})
    assert resp.status == 429


async def test_aliases_of_one_inbox_share_its_limit(
        mail_client, smtp_server):  # noqa: F811
    for n in range(CONFIRMATION_MAX_PER_ADDRESS):
        alias = f"alice+{n}@example.com"
        assert (await ask(mail_client, email=alias)).status == 202
        # The mail goes to the address as it was typed.
        assert smtp_server.mails[-1][0] == [alias]
    for email in (TEST_EMAIL, "alice+a+b@example.com"):
        assert (await ask(mail_client, email=email)).status == 429, email
    for email in ("alice@example.org", "+0@example.com", "+1@example.com",
                  "+2@example.com", "+3@example.com"):
        assert (await ask(mail_client, email=email)).status == 202, email


async def test_an_alias_is_an_account_of_its_own(
        mail_client, smtp_server):  # noqa: F811
    # On some servers a+b@ and a@ are two people: only the limit joins them.
    alias = "alice+x@example.com"
    auth_manager(mail_client).db.create_user(email=TEST_EMAIL)
    await ask(mail_client, email=alias)
    token = smtp_server.last_token()
    assert await (await pending(mail_client, token)).json() == {"email": alias}
    resp = await confirm(mail_client, token)
    assert resp.status == 200
    assert (await resp.json())["user"]["email"] == alias


async def test_visitors_behind_a_trusted_proxy_are_counted_apart(
        server_home, mail_client, smtp_server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes_auth, "MAIL_RATE_LIMIT_MAX", 1)
    monkeypatch.setenv("CONSENSUS_TRUSTED_PROXIES", "127.0.0.1")
    client = await make_client(multi_user=True)
    try:
        statuses = [(await ask(client, email=f"v{n}@example.com",
                               headers=[("X-Forwarded-For", line)
                                        for line in lines])).status
                    for n, lines in enumerate([
                        ["203.0.113.9"], ["203.0.113.10"],
                        # What the visitor sent itself comes first.
                        ["198.51.100.1, 203.0.113.9"],
                        ["198.51.100.2", "203.0.113.9"]])]
    finally:
        await client.close()
    assert statuses == [202, 202, 429, 429]


async def test_an_open_link_tells_its_address(
        mail_client, smtp_server):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    resp = await pending(mail_client, token)
    assert (resp.status, await resp.json()) == (200, {"email": TEST_EMAIL})
    # Looking does not use the link up.
    assert (await confirm(mail_client, token)).status == 200


async def test_a_dead_link_is_reported_before_a_password_is_typed(
        mail_client, smtp_server, monkeypatch):  # noqa: F811
    await ask(mail_client)
    assert (await pending(mail_client, "made-up")).status == 400
    assert (await pending(mail_client, 123)).status == 400
    assert (await mail_client.post(
        "/auth/register/pending", data="{",
        headers={"Content-Type": "application/json"})).status == 400
    later = time.time() + CONFIRMATION_TTL_HOURS * 3600 + 1
    monkeypatch.setattr(database.time, "time", lambda: later)
    resp = await pending(mail_client, smtp_server.last_token())
    assert resp.status == 400
    assert "invalid or has expired" in (await resp.json())["error"]


async def test_a_used_link_says_so_before_a_password_is_typed(
        mail_client, smtp_server):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    await confirm(mail_client, token)
    resp = await pending(mail_client, token)
    assert resp.status == 400
    assert "already has an account" in (await resp.json())["error"]


def test_the_auth_script_looks_up_ids_that_exist():
    # There is no JS test harness; a renamed id would break the form.
    static = Path(server.__file__).resolve().parents[1] / "static"
    ids = set(re.findall(r"\$\('#([\w-]+)'\)",
                         (static / "auth.js").read_text()))
    html = (static / "index.html").read_text()
    assert {"confirm-btn", "confirm-email"} <= ids
    assert [i for i in sorted(ids) if f'id="{i}"' not in html] == []


async def test_an_unknown_token_is_a_400(mail_client):
    resp = await confirm(mail_client, "made-up")
    assert resp.status == 400
    assert "invalid or has expired" in (await resp.json())["error"]


async def test_an_expired_link_is_a_400(
        mail_client, smtp_server, monkeypatch):  # noqa: F811
    await ask(mail_client)
    later = time.time() + CONFIRMATION_TTL_HOURS * 3600 + 1
    monkeypatch.setattr(database.time, "time", lambda: later)
    resp = await confirm(mail_client, smtp_server.last_token())
    assert resp.status == 400
    assert "invalid or has expired" in (await resp.json())["error"]


async def test_other_requests_prune_only_expired_links(
        mail_client, smtp_server, monkeypatch):  # noqa: F811
    def rows() -> list[tuple]:
        return [tuple(row) for row in auth_manager(mail_client).db.conn.execute(
            "SELECT email, token_hash FROM pending_registrations")]

    start, ttl = time.time(), CONFIRMATION_TTL_HOURS * 3600
    monkeypatch.setattr(database.time, "time", lambda: start)
    await ask(mail_client)
    token = smtp_server.last_token()
    [(_, stored)] = rows()
    assert token not in stored  # only its hash is

    monkeypatch.setattr(database.time, "time", lambda: start + ttl - 60)
    await ask(mail_client, email="bob@example.com")
    assert (await confirm(mail_client, token)).status == 200

    monkeypatch.setattr(database.time, "time", lambda: start + ttl + 1)
    await ask(mail_client, email="carol@example.com")
    assert [email for email, _ in rows()] == ["bob@example.com",
                                              "carol@example.com"]


async def test_confirming_hashes_off_the_event_loop(
        mail_client, smtp_server, monkeypatch):  # noqa: F811
    seen = []
    original = AuthManager.confirm_registration

    def record(self, **kwargs):
        seen.append(threading.get_ident())
        return original(self, **kwargs)

    monkeypatch.setattr(AuthManager, "confirm_registration", record)
    await ask(mail_client)
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200
    assert len(seen) == 1 and threading.get_ident() not in seen


async def test_a_token_that_is_no_string_is_a_400(mail_client):
    assert (await confirm(mail_client, 123)).status == 400


async def test_a_short_password_does_not_use_up_the_link(
        mail_client, smtp_server):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    short = "x" * (MIN_PASSWORD_LENGTH - 1)
    assert (await confirm(mail_client, token, password=short)).status == 400
    assert (await confirm(mail_client, token)).status == 200


async def test_a_link_cannot_change_an_existing_account(
        mail_client, smtp_server):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    assert (await confirm(mail_client, token)).status == 200
    resp = await confirm(mail_client, token, password="another-password")
    assert resp.status == 400
    assert "Please sign in" in (await resp.json())["error"]
    login = await mail_client.post("/auth/login", json={
        "email": TEST_EMAIL, "password": TEST_PASSWORD})
    assert login.status == 200


async def test_status_tells_the_frontend(mail_client):
    body = await (await mail_client.get("/auth/status")).json()
    assert body["email_confirmation"] is True


async def test_without_smtp_nothing_changes(multi_client):  # noqa: F811
    body = await (await multi_client.get("/auth/status")).json()
    assert body["email_confirmation"] is False
    assert (await confirm(multi_client, "x")).status == 404
    assert (await pending(multi_client, "x")).status == 404
    resp = await ask(multi_client, password=TEST_PASSWORD)
    assert resp.status == 200


def test_a_bad_mail_setting_stops_the_start(
        server_home, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CONSENSUS_SMTP_HOST", "smtp.example.com")
    with pytest.raises(ConfigurationError, match="CONSENSUS_SMTP_FROM"):
        create_web_app(multi_user=True)


def test_starting_without_smtp_warns(server_home, caplog):  # noqa: F811
    create_web_app(multi_user=True)
    assert "CONSENSUS_SMTP_HOST" in caplog.text
