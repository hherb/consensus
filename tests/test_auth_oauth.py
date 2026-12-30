"""Tests for OAuth account-linking safety in AuthManager.oauth_callback.

Regression coverage for the account-takeover risk where an OAuth login was
linked to an existing account purely by matching email, without checking
that the provider had verified that email.
"""

from __future__ import annotations

import pytest

from consensus.auth import AuthManager
from consensus.auth.oauth import _coerce_verified
from tests.auth_helpers import (  # noqa: F401
    auth_db,
    fast_hashing,
    manager,
    module_of,
)


def _patch_exchange(monkeypatch, userinfo):
    async def fake_exchange(provider, code, redirect_uri):
        return userinfo

    # Patch where AuthManager looks the name up, not a re-exporting facade.
    monkeypatch.setattr(module_of(AuthManager), "exchange_oauth_code",
                        fake_exchange)


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False),
    ("true", True), ("TRUE", True), ("false", False),
    ("", False), (None, False), (1, True), (0, False),
])
def test_coerce_verified(value, expected):
    assert _coerce_verified(value) is expected


def test_oauth_state_is_single_use(manager):
    # Consuming a state must atomically delete it so it cannot be replayed.
    manager.db.store_oauth_state("state-1", "google", "https://x/cb")
    first = manager.db.consume_oauth_state("state-1")
    second = manager.db.consume_oauth_state("state-1")
    assert first == {"provider": "google", "redirect_uri": "https://x/cb"}
    assert second is None


@pytest.mark.asyncio
async def test_unverified_email_does_not_link_existing_account(manager, monkeypatch):
    # Pre-existing password account.
    manager.db.create_user(email="victim@example.com", password="pw")
    _patch_exchange(monkeypatch, {
        "email": "victim@example.com",
        "name": "Attacker",
        "avatar_url": "",
        "oauth_id": "attacker-123",
        "email_verified": False,
    })
    with pytest.raises(ValueError):
        await manager.oauth_callback("google", "code", "https://x/cb")
    # No OAuth identity was linked to the victim.
    assert manager.db.get_user_by_oauth("google", "attacker-123") is None


@pytest.mark.asyncio
async def test_verified_email_links_existing_account(manager, monkeypatch):
    user = manager.db.create_user(email="real@example.com", password="pw")
    _patch_exchange(monkeypatch, {
        "email": "real@example.com",
        "name": "Real",
        "avatar_url": "",
        "oauth_id": "real-456",
        "email_verified": True,
    })
    linked_user, token = await manager.oauth_callback("google", "code", "https://x/cb")
    assert linked_user.id == user.id
    assert token
    assert manager.db.get_user_by_oauth("google", "real-456").id == user.id


@pytest.mark.asyncio
async def test_unverified_email_creates_no_account(manager, monkeypatch):
    # Whoever holds the unverified provider account could otherwise squat the
    # address and keep access once its owner signs in elsewhere (#128).
    _patch_exchange(monkeypatch, {
        "email": "new@example.com",
        "name": "New",
        "avatar_url": "",
        "oauth_id": "new-789",
        "email_verified": False,
    })
    with pytest.raises(ValueError, match="did not confirm"):
        await manager.oauth_callback("google", "code", "https://x/cb")
    assert manager.db.get_user_by_email("new@example.com") is None


@pytest.mark.asyncio
async def test_unverified_refusal_does_not_reveal_an_account(
        manager, monkeypatch):
    # The same words whether or not the address has an account (#139).
    replies = []
    for existing in (False, True):
        if existing:
            manager.db.create_user(email="a@example.com", password="pw")
        _patch_exchange(monkeypatch, {
            "email": "a@example.com", "oauth_id": "x-1",
            "email_verified": False,
        })
        with pytest.raises(ValueError) as exc:
            await manager.oauth_callback("google", "code", "https://x/cb")
        replies.append(str(exc.value))
    assert replies[0] == replies[1]


@pytest.mark.asyncio
async def test_a_known_identity_signs_in_even_if_unverified(
        manager, monkeypatch):
    # Accounts made before #128 keep working.
    user = manager.db.create_user(email="old@example.com",
                                  oauth_provider="google", oauth_id="old-1")
    _patch_exchange(monkeypatch, {
        "email": "old@example.com", "oauth_id": "old-1",
        "email_verified": False,
    })
    signed_in, token = await manager.oauth_callback(
        "google", "code", "https://x/cb")
    assert signed_in.id == user.id
    assert token
