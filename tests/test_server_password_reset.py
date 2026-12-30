"""Password reset by a mailed link, through the real routes and SMTP."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time

import pytest

from consensus import server
from consensus.auth import AuthManager, MIN_PASSWORD_LENGTH, database
from consensus.auth.constants import (
    CONFIRMATION_MAX_PER_ADDRESS, CONFIRMATION_WINDOW,
    PASSWORD_RESET_TTL_MINUTES)
from consensus.server import routes_auth
from tests.server_helpers import (  # noqa: F401  (fixtures)
    TEST_EMAIL, TEST_PASSWORD, api, auth_cookie, fast_hashing, multi_client,
    server_home,
)
from tests.smtp_helpers import (  # noqa: F401  (fixtures)
    BASE_URL, auth_manager, mail_client, smtp_server)

NEW_PASSWORD = "a-brand-new-password"


@pytest.fixture
def account(mail_client):  # noqa: F811
    """A password account, as registered before mail was configured."""
    return auth_manager(mail_client).db.create_user(
        email=TEST_EMAIL, password=TEST_PASSWORD, display_name="Alice")


async def ask(client, email=TEST_EMAIL):
    return await client.post("/auth/reset", json={"email": email})


async def pending(client, token):
    return await client.post("/auth/reset/pending", json={"token": token})


async def confirm(client, token, password=NEW_PASSWORD):
    return await client.post("/auth/reset/confirm", json={
        "token": token, "password": password})


async def login(client, password, email=TEST_EMAIL):
    return await client.post("/auth/login", json={
        "email": email, "password": password})


async def test_the_link_sets_the_password_and_signs_in(
        mail_client, smtp_server, account):  # noqa: F811
    resp = await ask(mail_client, email=" ALICE@Example.com ")
    assert (resp.status, await resp.json()) == (202, {"reset_sent": True})
    assert not auth_cookie(mail_client)
    [(recipients, message)] = smtp_server.mails
    assert recipients == [TEST_EMAIL]
    assert f"{BASE_URL}/#reset=" in message.get_content()
    token = smtp_server.last_token()
    resp = await pending(mail_client, token)
    assert (resp.status, await resp.json()) == (200, {"email": TEST_EMAIL})
    # Neither the mail nor a look at the link changes anything.
    assert (await login(mail_client, TEST_PASSWORD)).status == 200
    mail_client.session.cookie_jar.clear()

    resp = await confirm(mail_client, token)
    assert resp.status == 200
    user = (await resp.json())["user"]
    assert (user["id"], user["display_name"]) == (account.id, "Alice")
    assert resp.cookies[server.AUTH_COOKIE]["httponly"]
    assert (await api(mail_client, "get_state")).status == 200
    assert (await login(mail_client, TEST_PASSWORD)).status == 401
    assert (await login(mail_client, NEW_PASSWORD)).status == 200


async def test_a_reset_ends_every_other_session(
        mail_client, smtp_server, account):  # noqa: F811
    # Whoever knew the old password may be signed in, such as someone who
    # registered the address before mail was configured.
    manager = auth_manager(mail_client)
    old = manager.db.create_token(account.id)
    await ask(mail_client)
    assert manager.get_current_user(old)
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200
    assert manager.get_current_user(old) is None


async def test_a_reset_leaves_other_accounts_alone(
        mail_client, smtp_server, account):  # noqa: F811
    bob = "bob@example.com"
    manager = auth_manager(mail_client)
    other = manager.db.create_user(email=bob, password="bobs-own-password")
    session = manager.db.create_token(other.id)
    await ask(mail_client, bob)
    link = smtp_server.last_token()
    await ask(mail_client)
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200
    assert manager.get_current_user(session)
    assert (await login(mail_client, "bobs-own-password", bob)).status == 200
    assert (await pending(mail_client, link)).status == 200


async def test_a_link_used_twice_at_once_works_once(
        mail_client, smtp_server, account, monkeypatch):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    # Both requests have looked the link up before either one uses it.
    both = threading.Barrier(2, timeout=5)
    original = database.hash_password

    def hash_together(password):
        both.wait()
        return original(password)

    monkeypatch.setattr(database, "hash_password", hash_together)
    replies = await asyncio.gather(
        confirm(mail_client, token),
        confirm(mail_client, token, "yet-another-one"))
    assert sorted(resp.status for resp in replies) == [200, 400]


async def test_a_reset_uses_up_every_link_of_the_account(
        mail_client, smtp_server, account):  # noqa: F811
    await ask(mail_client)
    first = smtp_server.last_token()
    await ask(mail_client)
    second = smtp_server.last_token()
    assert (await confirm(mail_client, second)).status == 200
    for token in (first, second):
        for resp in (await pending(mail_client, token),
                     await confirm(mail_client, token, "yet-another-one")):
            assert resp.status == 400
            assert "already used" in (await resp.json())["error"]
    assert (await login(mail_client, NEW_PASSWORD)).status == 200


async def test_an_account_without_a_password_can_get_one(
        mail_client, smtp_server):  # noqa: F811
    db = auth_manager(mail_client).db
    db.create_user(email=TEST_EMAIL, oauth_provider="github", oauth_id="1")
    await ask(mail_client)
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200
    assert (await login(mail_client, NEW_PASSWORD)).status == 200
    assert db.get_user_by_oauth("github", "1")


async def test_an_unknown_address_gets_the_same_reply_and_a_notice(
        mail_client, smtp_server, account):  # noqa: F811
    known = await ask(mail_client)
    unknown = await ask(mail_client, email="new@example.com")
    assert (unknown.status, await unknown.text()) == (known.status,
                                                      await known.text())
    recipients, message = smtp_server.mails[-1]
    assert recipients == ["new@example.com"]
    assert "#reset=" not in message.get_content()


async def test_a_disabled_account_stays_disabled(
        mail_client, smtp_server, account):  # noqa: F811
    db = auth_manager(mail_client).db

    def set_active(active: int) -> None:
        db.conn.execute("UPDATE users SET is_active = ?", (active,))
        db.conn.commit()

    await ask(mail_client)
    token = smtp_server.last_token()
    set_active(0)
    assert (await pending(mail_client, token)).status == 400
    assert (await confirm(mail_client, token)).status == 400
    # The same when it is disabled after the link was looked up.
    assert db.reset_password(token, NEW_PASSWORD) is None
    assert (await ask(mail_client)).status == 202
    assert "#reset=" not in smtp_server.mails[-1][1].get_content()
    set_active(1)
    assert (await login(mail_client, TEST_PASSWORD)).status == 200


@pytest.mark.parametrize("known", [False, True])
async def test_mails_per_address_are_limited(
        mail_client, smtp_server, known, caplog):  # noqa: F811
    if known:
        auth_manager(mail_client).db.create_user(email=TEST_EMAIL)
    for _ in range(CONFIRMATION_MAX_PER_ADDRESS):
        assert (await ask(mail_client)).status == 202
    assert (await ask(mail_client)).status == 429
    assert (await ask(mail_client, "alice+x@example.com")).status == 429
    assert len(smtp_server.mails) == CONFIRMATION_MAX_PER_ADDRESS
    # The log names the client, never the address.
    assert "hourly limit" in caplog.text
    assert TEST_EMAIL not in caplog.text
    # Reset mails do not use up the registration mails, or the reverse.
    resp = await mail_client.post("/auth/register", json={"email": TEST_EMAIL})
    assert resp.status == 202


async def test_a_used_link_still_counts(
        mail_client, smtp_server, account):  # noqa: F811
    # An address without an account cannot use a link: a limit that ended
    # early would tell that there is one.
    for _ in range(CONFIRMATION_MAX_PER_ADDRESS):
        await ask(mail_client)
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200
    assert (await ask(mail_client)).status == 429


async def test_the_limit_ends_and_old_rows_go(
        mail_client, smtp_server, account, monkeypatch):  # noqa: F811
    start = time.time()
    monkeypatch.setattr(database.time, "time", lambda: start)
    for _ in range(CONFIRMATION_MAX_PER_ADDRESS):
        await ask(mail_client)
    assert (await ask(mail_client)).status == 429
    monkeypatch.setattr(database.time, "time",
                        lambda: start + CONFIRMATION_WINDOW + 1)
    assert (await ask(mail_client)).status == 202
    [(rows,)] = auth_manager(mail_client).db.conn.execute(
        "SELECT COUNT(*) FROM password_resets")
    assert rows == 1


async def test_both_kinds_of_mail_share_the_limit_per_client(
        mail_client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes_auth, "MAIL_RATE_LIMIT_MAX", 1)
    resp = await mail_client.post("/auth/register", json={"email": TEST_EMAIL})
    assert resp.status == 202
    assert (await ask(mail_client)).status == 429


async def test_a_registration_link_resets_nothing(
        mail_client, smtp_server):  # noqa: F811
    await mail_client.post("/auth/register", json={"email": TEST_EMAIL})
    token = smtp_server.last_token()
    # With an account, only the kind of the link is left to refuse it.
    db = auth_manager(mail_client).db
    db.create_user(email=TEST_EMAIL, password=TEST_PASSWORD)
    assert (await pending(mail_client, token)).status == 400
    assert (await confirm(mail_client, token)).status == 400
    assert db.reset_password(token, NEW_PASSWORD) is None


async def test_a_reset_link_registers_nothing(
        mail_client, smtp_server, account):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    # Without the account, only the kind of the link is left to refuse it.
    db = auth_manager(mail_client).db
    db.conn.execute("DELETE FROM users")
    db.conn.commit()
    for route in ("pending", "confirm"):
        resp = await mail_client.post(f"/auth/register/{route}", json={
            "token": token, "password": NEW_PASSWORD})
        assert resp.status == 400
    assert db.get_user_by_email(TEST_EMAIL) is None


async def test_an_expired_link_is_a_400(
        mail_client, smtp_server, account, monkeypatch):  # noqa: F811
    start, ttl = time.time(), PASSWORD_RESET_TTL_MINUTES * 60
    monkeypatch.setattr(database.time, "time", lambda: start)
    await ask(mail_client)
    token = smtp_server.last_token()
    monkeypatch.setattr(database.time, "time", lambda: start + ttl - 1)
    assert (await pending(mail_client, token)).status == 200
    monkeypatch.setattr(database.time, "time", lambda: start + ttl + 1)
    for resp in (await pending(mail_client, token),
                 await confirm(mail_client, token)):
        assert resp.status == 400
        assert "expired" in (await resp.json())["error"]
    # The same when it expires after it was looked up.
    assert auth_manager(mail_client).db.reset_password(
        token, NEW_PASSWORD) is None


async def test_only_the_hash_of_a_token_is_stored(
        mail_client, smtp_server, account):  # noqa: F811
    await ask(mail_client)
    [row] = auth_manager(mail_client).db.conn.execute(
        "SELECT * FROM password_resets")
    assert smtp_server.last_token() not in tuple(row)


async def test_a_short_password_does_not_use_up_the_link(
        mail_client, smtp_server, account):  # noqa: F811
    await ask(mail_client)
    token = smtp_server.last_token()
    short = "x" * (MIN_PASSWORD_LENGTH - 1)
    resp = await confirm(mail_client, token, short)
    assert resp.status == 400
    assert "at least" in (await resp.json())["error"]
    assert (await confirm(mail_client, token)).status == 200


@pytest.mark.parametrize("write", [
    "UPDATE ON users", "DELETE ON auth_tokens", "UPDATE ON password_resets",
    "INSERT ON auth_tokens"])
async def test_a_failed_reset_changes_nothing(
        mail_client, smtp_server, account, write):  # noqa: F811
    # The new session included: a reset reported as failed must not have
    # changed the password and used up the link.
    manager = auth_manager(mail_client)
    db = manager.db
    old = db.create_token(account.id)
    await ask(mail_client)
    db.conn.execute(f"CREATE TRIGGER fail BEFORE {write} "
                    "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.Error):
        manager.reset_password(smtp_server.last_token(), NEW_PASSWORD)
    db.conn.execute("DROP TRIGGER fail")
    assert db.validate_token(old)
    assert (await login(mail_client, TEST_PASSWORD)).status == 200
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200


async def test_a_failed_mail_is_reported_and_does_not_count(
        mail_client, smtp_server, account, caplog):  # noqa: F811
    tries = CONFIRMATION_MAX_PER_ADDRESS + 1
    smtp_server.refusals = ["550 relaying denied"] * tries
    for _ in range(tries):
        resp = await ask(mail_client)
        assert resp.status == 503
        assert "Could not send" in (await resp.json())["error"]
    assert "reset_sent" in caplog.text  # which kind of mail failed
    assert (await ask(mail_client)).status == 202


async def test_a_reset_hashes_off_the_event_loop(
        mail_client, smtp_server, account, monkeypatch):  # noqa: F811
    seen = []
    original = AuthManager.reset_password

    def record(self, **kwargs):
        seen.append(threading.get_ident())
        return original(self, **kwargs)

    monkeypatch.setattr(AuthManager, "reset_password", record)
    await ask(mail_client)
    assert (await confirm(mail_client, smtp_server.last_token())).status == 200
    assert len(seen) == 1 and threading.get_ident() not in seen


@pytest.mark.parametrize("route,field", [
    ("", "email"), ("/pending", "token"), ("/confirm", "token"),
    ("/confirm", "password")])
async def test_a_malformed_body_is_a_400(
        mail_client, route, field):  # noqa: F811
    # The other fields are fine, so only this one is left to refuse.
    fields = json.dumps({"token": "x", "password": NEW_PASSWORD, field: 1})
    for body in ({"data": "{"}, {"data": fields}):
        resp = await mail_client.post(
            f"/auth/reset{route}",
            headers={"Content-Type": "application/json"}, **body)
        assert resp.status == 400
    assert field in (await resp.json())["error"]
    if field == "email":
        assert (await ask(mail_client, "not-an-email")).status == 400


async def test_without_smtp_there_is_no_reset(multi_client):  # noqa: F811
    for resp in (await ask(multi_client), await pending(multi_client, "x"),
                 await confirm(multi_client, "x")):
        assert resp.status == 404
