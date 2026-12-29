"""Tests for MCPHTTPToolProvider — MCP client over Streamable HTTP."""

import json

import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from consensus.mcp_http_client import (
    MCPHTTPToolProvider, connection_error_text,
)
from consensus.tools import ToolContext


class TestMCPHTTPInit:
    """Test HTTP provider initialization."""

    def test_init_stores_url_and_headers(self):
        provider = MCPHTTPToolProvider(
            name="test",
            url="https://mcp.example.com/mcp",
            headers={"Authorization": "Bearer tok"},
        )
        assert provider._url == "https://mcp.example.com/mcp"
        assert provider._headers["Authorization"] == "Bearer tok"
        assert provider._connected is False


class TestMCPHTTPToolDiscovery:
    """Test tool listing over HTTP."""

    @pytest.mark.asyncio
    async def test_list_tools_parses_response(self):
        provider = MCPHTTPToolProvider(name="test", url="https://example.com/mcp")
        provider._connected = True

        mock_response = {
            "tools": [{
                "name": "search",
                "description": "Search the web",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }]
        }
        provider._send_request = AsyncMock(return_value=mock_response)

        tools = await provider.list_tools()
        assert len(tools) == 1
        assert tools[0].name == "search"
        assert tools[0].parameters["required"] == ["query"]
        await provider.close()


class TestMCPHTTPToolExecution:
    """Test tool execution over HTTP."""

    @pytest.mark.asyncio
    async def test_execute_returns_result(self):
        provider = MCPHTTPToolProvider(name="test", url="https://example.com/mcp")
        provider._connected = True

        mock_result = {"content": [{"type": "text", "text": "Result text"}]}
        provider._send_request = AsyncMock(return_value=mock_result)

        ctx = ToolContext(caller_entity_id=1, discussion_id=1)
        result = await provider.execute("search", {"query": "test"}, ctx)
        assert result.content == "Result text"
        assert result.is_error is False
        await provider.close()

    @pytest.mark.asyncio
    async def test_execute_not_connected(self):
        provider = MCPHTTPToolProvider(name="test", url="https://example.com/mcp")
        provider._connected = False

        ctx = ToolContext(caller_entity_id=1, discussion_id=1)
        result = await provider.execute("search", {"query": "test"}, ctx)
        assert result.is_error is True
        assert "not connected" in result.content.lower()
        await provider.close()

    @pytest.mark.asyncio
    async def test_execute_error_result(self):
        provider = MCPHTTPToolProvider(name="test", url="https://example.com/mcp")
        provider._connected = True

        mock_result = {"content": [{"type": "text", "text": "Error"}], "isError": True}
        provider._send_request = AsyncMock(return_value=mock_result)

        ctx = ToolContext(caller_entity_id=1, discussion_id=1)
        result = await provider.execute("search", {}, ctx)
        assert result.is_error is True
        await provider.close()

    @pytest.mark.asyncio
    async def test_execute_with_progress_callback(self):
        provider = MCPHTTPToolProvider(name="test", url="https://example.com/mcp")
        provider._connected = True
        progress_events = []

        async def mock_send(method, params, timeout=None, progress_callback=None):
            if progress_callback:
                progress_callback(1, 5, "Working...")
            return {"content": [{"type": "text", "text": "Done"}]}

        provider._send_request = mock_send

        ctx = ToolContext(caller_entity_id=1, discussion_id=1)
        cb = lambda p, t, m: progress_events.append((p, t, m))
        result = await provider.execute("tool", {}, ctx, progress_callback=cb)
        assert len(progress_events) == 1
        await provider.close()


class TestMCPHTTPSessionManagement:
    """Test session ID handling for Streamable HTTP."""

    def test_session_id_initially_none(self):
        provider = MCPHTTPToolProvider(name="test", url="https://example.com/mcp")
        assert provider._session_id is None


@pytest.mark.asyncio
async def test_execute_failure_does_not_echo_the_server_url(caplog):
    """httpx puts the request URL, query string included, into its message;
    the model gets the status and class, the log the rest (#92)."""
    url = "https://mcp.example/mcp?api_key=s3cret"
    provider = MCPHTTPToolProvider(name="test", url=url)
    provider._connected = True
    request = httpx.Request("POST", url)
    provider._send_request = AsyncMock(side_effect=httpx.HTTPStatusError(
        f"Client error '401 Unauthorized' for url '{url}'", request=request,
        response=httpx.Response(401, request=request)))
    result = await provider.execute("search", {}, ToolContext(1, 1))
    assert result.is_error is True
    assert result.content == (
        "MCP tool search failed (HTTPStatusError, HTTP 401)")
    assert "s3cret" in caplog.text
    await provider.close()


@pytest.mark.parametrize("failure,reason", [
    (401, "HTTP 401"),
    # h11 quotes the offending header, credential included.
    (httpx.LocalProtocolError("Illegal header value b'Bearer s3cret'"),
     "LocalProtocolError (details in the application log)"),
])
@pytest.mark.asyncio
async def test_connect_failure_reason_carries_no_credential(
    monkeypatch, caplog, failure, reason,
):
    """The reason reaches the MCP panel; url and headers may hold keys (#160)."""
    def answer(request: httpx.Request) -> httpx.Response:
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure, request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client)
    provider = MCPHTTPToolProvider(
        name="test", url="https://mcp.example/mcp?api_key=s3cret")
    assert await provider.connect() is False
    assert provider.last_error == reason
    assert "s3cret" in caplog.text


def test_a_dropped_pipe_keeps_its_text():
    assert connection_error_text(BrokenPipeError(32, "Broken pipe")) == (
        "[Errno 32] Broken pipe")


@pytest.mark.asyncio
async def test_connect_failure_keeps_the_servers_own_error(monkeypatch):
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 1, "error": {"message": "unsupported"}})))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client)
    provider = MCPHTTPToolProvider(name="test", url="https://mcp.example/mcp")
    assert await provider.connect() is False
    assert "unsupported" in provider.last_error


async def test_a_header_that_cannot_be_sent_is_refused_without_quoting_it(caplog):
    """h11 would quote it, and a failed connect is logged with its traceback."""
    provider = MCPHTTPToolProvider(
        name="test", url="http://localhost:9/mcp",
        headers={"X-Empty": "", "Authorization": "Bearer s3cret\nX"})
    assert await provider.connect() is False
    assert "'Authorization'" in provider.last_error
    assert "cannot be sent" in provider.last_error
    assert "s3cret" not in caplog.text + provider.last_error
