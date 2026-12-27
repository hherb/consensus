"""Tests for ``consensus.error_text`` — error text safe to show (#92)."""

from pathlib import Path

import httpx

import consensus
from consensus.error_text import (
    PublicMessageError, log_pointer, logs_to_stderr, operator_holds_log,
    public_error, tool_load_failure,
)

#: Text an exception may carry that must never reach the model or the UI.
SECRET = "http://u:pw@embed.local/api?token=s3cret"


def test_an_arbitrary_exception_is_named_by_class_only():
    assert public_error("Lookup failed", RuntimeError(SECRET)) == (
        "Lookup failed (RuntimeError)")


def test_an_http_status_error_adds_its_status_but_not_its_url():
    request = httpx.Request("GET", SECRET)
    exc = httpx.HTTPStatusError(
        str(SECRET), request=request,
        response=httpx.Response(401, request=request))
    assert public_error("Fetch failed", exc) == (
        "Fetch failed (HTTPStatusError, HTTP 401)")


def test_a_message_we_wrote_ourselves_is_shown():
    class Ours(PublicMessageError):
        pass
    assert public_error("Search failed", Ours("the index is empty")) == (
        "Search failed: the index is empty")


def test_log_pointer_fits_who_can_read_the_log():
    """A ``--multi-user`` visitor cannot open the server's log (#160)."""
    assert log_pointer() == "details in the application log"
    token = operator_holds_log.set(True)
    try:
        assert log_pointer() == (
            "the server operator can find details in the log")
    finally:
        operator_holds_log.reset(token)


def test_a_program_without_a_log_file_points_at_stderr():
    """``consensus-mcp`` and the evaluation CLIs write no log file (#183)."""
    token = logs_to_stderr.set(True)
    try:
        assert log_pointer() == "details in this program's stderr output"
    finally:
        logs_to_stderr.reset(token)


def test_every_program_that_logs_to_stderr_says_so():
    """A new CLI that calls ``basicConfig`` must set ``logs_to_stderr`` too."""
    package = Path(consensus.__file__).parent
    silent = [
        str(path.relative_to(package)) for path in package.rglob("*.py")
        if "logging.basicConfig(" in (text := path.read_text(encoding="utf-8"))
        and "logs_to_stderr.set(True)" not in text
    ]
    assert silent == []


def test_tool_load_failure_names_the_package_and_the_log():
    assert tool_load_failure("Memory") == (
        "Memory tools failed to load (details in the application log)")
