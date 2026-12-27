"""A failed model-list fetch says why (issue #187).

``AIClient.list_models`` used to swallow every error and return ``[]``, so a
wrong base URL, a rejected key, an outage and a refused host all read "No
models found". These drive ``app_providers.fetch_models`` with a real
``AIClient`` over an ``httpx.MockTransport``.
"""

import logging

import httpx
import pytest

from consensus import ai_client
from consensus.app_providers import fetch_models
from consensus.models import ConfigurationError

SECRET = "sk-secret-in-a-message"


def _provider(db, monkeypatch, handler, base_url="https://llm.test/v1"):
    """Add a provider whose HTTP traffic goes to *handler*; return its id."""
    monkeypatch.setattr(
        ai_client, "visitor_client_kwargs",
        lambda public_only: {"transport": httpx.MockTransport(handler)})
    return db.add_provider("Test", base_url, "TEST_KEY")


async def _fetch(db, provider_id):
    return await fetch_models(db, provider_id, lambda pid, env: "key")


def _raises(error):
    def handler(request):
        raise error
    return handler


async def test_a_model_list_comes_back_sorted_and_without_an_error(
        tmp_db, monkeypatch):
    """The happy path carries no ``error`` key at all."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "b"}, {"id": "a"}]})

    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))
    assert result == {"models": ["a", "b"]}
    assert seen == ["https://llm.test/v1/models"]


@pytest.mark.parametrize("handler, expected", [
    (lambda r: httpx.Response(
        401, json={"error": {"message": "invalid api key"}}),
     "HTTP 401: invalid api key"),
    (lambda r: httpx.Response(404, text="Not Found"), "HTTP 404: Not Found"),
    (_raises(httpx.ConnectError("All connection attempts failed")),
     "All connection attempts failed"),
    (lambda r: httpx.Response(200, text="<html>Welcome</html>"),
     "not JSON: <html>Welcome</html>"),
    (lambda r: httpx.Response(200, json={"error": {"message": "no route"}}),
     "returned no model list: no route"),
    (lambda r: httpx.Response(200, json={"data": [{"name": "m1"}, "m2"]}),
     "no model list"),
    (lambda r: httpx.Response(200, json=[{"id": "a"}]), "JSON list"),
    (_raises(ConfigurationError("That host is not public.")),
     "ConfigurationError: That host is not public."),
], ids=["rejected-key", "wrong-path", "unreachable", "html-page",
        "error-object", "entries-without-ids", "bare-list", "refused-host"])
async def test_a_failed_fetch_says_why(
        tmp_db, monkeypatch, caplog, handler, expected):
    """Each failure reaches the caller in words, and the log."""
    provider_id = _provider(tmp_db, monkeypatch, handler)
    with caplog.at_level(logging.WARNING, logger="consensus.app_providers"):
        result = await _fetch(tmp_db, provider_id)

    assert result["models"] == []
    assert expected in result["error"]
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


async def test_an_entry_without_a_string_id_is_left_out(tmp_db, monkeypatch):
    """One odd entry does not cost the list, or break its sorting."""
    provider_id = _provider(tmp_db, monkeypatch, lambda r: httpx.Response(
        200, json={"data": [{"id": "b"}, {"id": 7}, {"name": "x"}, {"id": "a"}]}))
    assert await _fetch(tmp_db, provider_id) == {"models": ["a", "b"]}


async def test_the_log_holds_the_whole_error_body(tmp_db, monkeypatch, caplog):
    """The user sees an excerpt; the cause may sit past it. A string id logs too."""
    body = "<html>" + "x" * 500 + " upstream said: quota exhausted</html>"
    provider_id = _provider(
        tmp_db, monkeypatch, lambda r: httpx.Response(403, text=body))
    with caplog.at_level(logging.WARNING, logger="consensus.app_providers"):
        result = await _fetch(tmp_db, str(provider_id))

    assert "quota exhausted" not in result["error"]
    assert "quota exhausted" in caplog.records[0].getMessage()


async def test_an_unexpected_fault_names_its_class_not_its_message(
        tmp_db, monkeypatch):
    """Its message may hold a path or a credential (#92): log only."""
    provider_id = _provider(
        tmp_db, monkeypatch, _raises(RuntimeError(SECRET)))
    result = await _fetch(tmp_db, provider_id)
    assert result["error"].startswith("RuntimeError (")
    assert SECRET not in result["error"]


async def test_the_anthropic_listing_reports_its_failure_too(
        tmp_db, monkeypatch):
    """It has its own client and paging loop."""
    provider_id = _provider(
        tmp_db, monkeypatch,
        lambda r: httpx.Response(
            401, json={"error": {"message": "invalid x-api-key"}}),
        base_url="https://api.anthropic.com/v1")
    result = await _fetch(tmp_db, provider_id)
    assert result == {"models": [], "error": "HTTP 401: invalid x-api-key"}


async def test_the_anthropic_listing_follows_its_pages(tmp_db, monkeypatch):
    """Both pages are read, through the shared body check."""
    pages = {
        "limit=100": {"data": [{"id": "b"}], "has_more": True, "last_id": "b"},
        "limit=100&after_id=b": {"data": [{"id": "a"}], "has_more": False},
    }
    provider_id = _provider(
        tmp_db, monkeypatch,
        lambda r: httpx.Response(200, json=pages[r.url.query.decode()]),
        base_url="https://api.anthropic.com/v1")
    assert await _fetch(tmp_db, provider_id) == {"models": ["a", "b"]}


async def test_a_deleted_provider_is_an_error_not_an_empty_list(tmp_db):
    """A stale picker asks for a provider that is gone."""
    result = await _fetch(tmp_db, 9999)
    assert result["models"] == []
    assert "no longer exists" in result["error"]
