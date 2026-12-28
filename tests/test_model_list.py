"""A failed model-list fetch says why (issue #187).

``AIClient.list_models`` used to swallow every error and return ``[]``, so a
wrong base URL, a rejected key, an outage and a refused host all read "No
models found". These drive ``app_providers.fetch_models`` with a real
``AIClient`` over an ``httpx.MockTransport``.

A transient fault is tried again first, briefly (issue #190).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from consensus import ai_client, http_retry
from consensus.app_discussion_flow.helpers import INVALID_URL_DETAIL
from consensus.app_providers import fetch_models
from consensus.http_retry import (
    GET_MAX_RETRIES, GET_RETRY_BASE_DELAY, GET_RETRY_BUDGET, retry_wait,
)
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


def _in_turn(*steps):
    """A handler that plays *steps* in order, then repeats the last one.

    ``handler.calls`` holds the requests it saw.
    """
    calls = []

    def handler(request):
        calls.append(request)
        return steps[min(len(calls), len(steps)) - 1](request)

    handler.calls = calls
    return handler


def _models(request):
    return httpx.Response(200, json={"data": [{"id": "a"}]})


def _busy(request):
    return httpx.Response(503, text="busy")


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Record the waits between attempts instead of sleeping through them."""
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return waits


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
    ours = [r for r in caplog.records if r.name == "consensus.app_providers"]
    assert [r.levelno for r in ours] == [logging.WARNING]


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


async def test_an_anthropic_listing_that_never_ends_is_cut_off(
        tmp_db, monkeypatch):
    """A server that always answers ``has_more`` is not followed for ever (#194)."""
    handler = _in_turn(lambda r: httpx.Response(
        200, json={"data": [{"id": "a"}], "has_more": True, "last_id": "a"}))
    provider_id = _provider(
        tmp_db, monkeypatch, handler, base_url="https://api.anthropic.com/v1")
    result = await _fetch(tmp_db, provider_id)
    assert result["models"] == []
    assert f"after {ai_client.MODEL_LIST_MAX_PAGES} pages" in result["error"]
    assert len(handler.calls) == ai_client.MODEL_LIST_MAX_PAGES


@pytest.mark.parametrize("base_url", [
    f"http://user:{SECRET}@localhost:abc/v1", "example.test/v1",
], ids=["bad-port", "no-scheme"])
async def test_a_mistyped_base_url_is_a_setting_to_fix(tmp_db, base_url):
    """Real httpx refuses the URL; the user is not sent to the log (#194)."""
    provider_id = tmp_db.add_provider("Typo", base_url, "TEST_KEY")
    result = await _fetch(tmp_db, provider_id)
    assert result == {"models": [], "error": INVALID_URL_DETAIL}
    assert "log" not in result["error"]


async def test_a_deleted_provider_is_an_error_not_an_empty_list(tmp_db):
    """A stale picker asks for a provider that is gone."""
    result = await _fetch(tmp_db, 9999)
    assert result["models"] == []
    assert "no longer exists" in result["error"]


@pytest.mark.parametrize("fault", [
    _busy,
    lambda r: httpx.Response(429, text="slow down"),
    _raises(httpx.ConnectError("connection refused")),
    _raises(httpx.ReadTimeout("no answer")),
    _raises(httpx.ConnectTimeout("slow")),
    _raises(httpx.ReadError("connection reset")),
    _raises(httpx.RemoteProtocolError("server disconnected")),
], ids=["503", "429", "connect-error", "timeout", "connect-timeout",
        "connection-reset", "server-disconnected"])
async def test_a_transient_fault_is_tried_again(
        tmp_db, monkeypatch, sleeps, caplog, fault):
    """One bad answer no longer reads as a failed provider (#190)."""
    handler = _in_turn(fault, _models)
    provider_id = _provider(
        tmp_db, monkeypatch, handler,
        base_url=f"https://user:{SECRET}@llm.test/v1")
    with caplog.at_level(logging.WARNING, logger="consensus.http_retry"):
        result = await _fetch(tmp_db, provider_id)

    assert result == {"models": ["a"]}
    assert sleeps == [GET_RETRY_BASE_DELAY]
    assert [r.name for r in caplog.records] == ["consensus.http_retry"]
    assert SECRET not in caplog.text


async def test_a_fault_that_stays_is_reported_after_the_last_attempt(
        tmp_db, monkeypatch, sleeps, caplog):
    """The wait doubles, and the user still gets the reason.

    The log keeps what each discarded answer said.
    """
    handler = _in_turn(_busy)
    with caplog.at_level(logging.WARNING, logger="consensus.http_retry"):
        result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert result == {"models": [], "error": "HTTP 503: busy"}
    assert len(handler.calls) == GET_MAX_RETRIES
    assert sleeps == [GET_RETRY_BASE_DELAY, 2 * GET_RETRY_BASE_DELAY]
    retries = [r.getMessage() for r in caplog.records
               if r.name == "consensus.http_retry"]
    assert len(retries) == GET_MAX_RETRIES - 1
    assert all("HTTP 503: busy" in line for line in retries)


async def test_an_unreachable_host_is_raised_after_the_last_attempt(
        tmp_db, monkeypatch, sleeps):
    handler = _in_turn(_raises(httpx.ConnectError("connection refused")))
    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert "connection refused" in result["error"]
    assert len(handler.calls) == GET_MAX_RETRIES


@pytest.mark.parametrize("reply", [
    lambda r: httpx.Response(401, text="bad key"),
    lambda r: httpx.Response(404, text="Not Found"),
    lambda r: httpx.Response(501, text="Not Implemented"),
    _raises(ConfigurationError("That host is not public.")),
    _raises(httpx.UnsupportedProtocol("no scheme")),
    _raises(httpx.LocalProtocolError("illegal header value")),
], ids=["401", "404", "501", "refused-host", "bad-url", "malformed-key"])
async def test_a_permanent_fault_is_not_tried_again(
        tmp_db, monkeypatch, sleeps, reply):
    """A rejected key or a wrong path is answered at once.

    The picker is interactive. A host that cannot be reached is not in this
    list: it is tried again, as the test above shows.
    """
    handler = _in_turn(reply)
    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert result["error"]
    assert len(handler.calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("retry_after, waits, calls", [
    ("2", [2.0], 2),
    (str(int(GET_RETRY_BUDGET) + 1), [], 1),
], ids=["honoured", "past-the-budget"])
async def test_retry_after_sets_the_wait_or_ends_the_fetch(
        tmp_db, monkeypatch, sleeps, retry_after, waits, calls):
    """A server that asks for longer than the budget is not waited for."""
    handler = _in_turn(
        lambda r: httpx.Response(
            429, text="slow down", headers={"Retry-After": retry_after}),
        _models)
    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert sleeps == waits
    assert len(handler.calls) == calls
    assert ("error" in result) == (calls == 1)


async def test_retry_after_may_be_a_date(tmp_db, monkeypatch, sleeps):
    """The header's other form (RFC 9110) is read against an aware clock."""
    asked = 3
    when = datetime.now(timezone.utc) + timedelta(seconds=asked)
    handler = _in_turn(
        lambda r: httpx.Response(429, text="slow down", headers={
            "Retry-After": format_datetime(when, usegmt=True)}),
        _models)
    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert result == {"models": ["a"]}
    assert len(sleeps) == 1 and GET_RETRY_BASE_DELAY < sleeps[0] <= asked


@pytest.mark.parametrize("fault, reason", [
    (_raises(httpx.ReadTimeout("no answer")), "no answer"),
    (_busy, "HTTP 503: busy"),
], ids=["timeout", "503"])
async def test_a_failure_that_used_up_the_budget_is_not_tried_again(
        tmp_db, monkeypatch, sleeps, fault, reason):
    """A host that hung until the timeout is not asked a second time."""
    clock = iter([0.0, GET_RETRY_BUDGET])
    monkeypatch.setattr(http_retry, "monotonic", lambda: next(clock))
    handler = _in_turn(fault, _models)
    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert result["models"] == [] and reason in result["error"]
    assert len(handler.calls) == 1
    assert sleeps == []


async def test_the_budget_counts_from_the_first_attempt(
        tmp_db, monkeypatch, sleeps):
    """Time spent on an earlier attempt is not given back to a later one."""
    clock = iter([0.0, 4.0, GET_RETRY_BUDGET, GET_RETRY_BUDGET])
    monkeypatch.setattr(http_retry, "monotonic", lambda: next(clock))
    handler = _in_turn(_busy)
    result = await _fetch(tmp_db, _provider(tmp_db, monkeypatch, handler))

    assert result == {"models": [], "error": "HTTP 503: busy"}
    assert len(handler.calls) == 2
    assert sleeps == [GET_RETRY_BASE_DELAY]


async def test_the_anthropic_listing_retries_a_page(
        tmp_db, monkeypatch, sleeps):
    """Its own client goes through the same retry."""
    handler = _in_turn(_busy, _models)
    provider_id = _provider(
        tmp_db, monkeypatch, handler, base_url="https://api.anthropic.com/v1")

    assert await _fetch(tmp_db, provider_id) == {"models": ["a"]}
    assert sleeps == [GET_RETRY_BASE_DELAY]


@pytest.mark.parametrize("attempt, elapsed, retry_after, expected", [
    (0, 0.0, None, GET_RETRY_BASE_DELAY),
    (1, 0.0, None, 2 * GET_RETRY_BASE_DELAY),
    (GET_MAX_RETRIES - 1, 0.0, None, None),
    (0, GET_RETRY_BUDGET - GET_RETRY_BASE_DELAY, None, GET_RETRY_BASE_DELAY),
    (0, GET_RETRY_BUDGET, None, None),
    (0, 0.0, 3.0, 3.0),
    (0, 0.0, GET_RETRY_BASE_DELAY / 2, GET_RETRY_BASE_DELAY),
    (0, 0.0, GET_RETRY_BUDGET + 1, None),
], ids=["first", "doubled", "none-left", "just-inside", "budget-spent",
        "server-asks-longer", "server-asks-shorter", "server-asks-too-long"])
def test_retry_wait(attempt, elapsed, retry_after, expected):
    assert retry_wait(attempt, elapsed, retry_after) == expected
