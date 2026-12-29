"""In ``--multi-user`` a visitor's URL reaches public hosts only (#185, #186).

A visitor chooses a provider's base URL, an HTTP MCP server's URL and the
embedding endpoint, and the server connects to all three. An ``AIClient``,
``MCPHTTPToolProvider`` or ``EmbeddingClient`` built while such a request is
served checks the host on every request and connects only to the addresses it
checked; only the seeded embedding endpoint is exempt. As in
``tests/test_http_fetch_pinning.py``, the socket layer under httpcore is
replaced, so httpx, its request hooks and the connection pool run for real.
"""

import contextlib
import json
import socket

import httpx
import pytest

from consensus import http_pinning
from consensus.ai_client import DEFAULT_API_TIMEOUT, MAX_RETRIES, AIClient
from consensus.app import ConsensusApp
from consensus.mcp_http_client import DEFAULT_TIMEOUT, MCPHTTPToolProvider
from consensus.models import DEFAULT_EMBEDDING_ENDPOINT, ConfigurationError
from consensus.tools_memory import EmbeddingClient, MemoryUnavailableError
from consensus.visitor_urls import public_hosts_only
from tests.image_helpers import PUBLIC_IP, fake_dns
from tests.server_helpers import (  # noqa: F401  (fixtures)
    api, fast_hashing, multi_client, server_home, signed_in, single_client,
)
from tests.test_http_fetch_pinning import no_sleep, wire  # noqa: F401  (fixtures)

LOOPBACK = "127.0.0.1"
#: A port nothing listens on, so an unguarded client fails fast.
CLOSED_PORT = 9
COMPLETION = {"choices": [{"message": {"content": "hello"}}]}


@contextlib.contextmanager
def visitor_request():
    """Stand in for the middleware while a client is built."""
    token = public_hosts_only.set(True)
    try:
        yield
    finally:
        public_hosts_only.reset(token)


def http_reply(body: dict, close: bool = False) -> bytes:
    """A raw HTTP 200 response carrying *body* as JSON."""
    data = json.dumps(body).encode()
    head = ("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(data)}\r\n")
    if close:
        head += "Connection: close\r\n"
    return head.encode() + b"\r\n" + data


def rebinding_dns(monkeypatch) -> list[str]:
    """Answer the first lookup with a public address, later ones with loopback."""
    looked_up: list[str] = []

    def getaddrinfo(host, *args, **kwargs):
        looked_up.append(host)
        ip = PUBLIC_IP if len(looked_up) == 1 else LOOPBACK
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return looked_up


def capture_client_kwargs(monkeypatch) -> list[dict]:
    """Record what each ``httpx.AsyncClient`` is built with; it answers 500."""
    built: list[dict] = []
    real = httpx.AsyncClient

    def build(**kwargs):
        built.append(kwargs)
        return real(transport=httpx.MockTransport(
            lambda request: httpx.Response(500, request=request)))

    monkeypatch.setattr(httpx, "AsyncClient", build)
    return built


async def ask(client: AIClient) -> str:
    """Run one completion and return its text."""
    async with client:
        reply = await client.complete(
            [{"role": "user", "content": "hi"}], "some-model")
    return reply.content


# -- AIClient ---------------------------------------------------------------

async def test_a_visitors_provider_on_an_internal_host_is_refused(
        monkeypatch, wire, no_sleep):  # noqa: F811
    """The mode is the one the client was built in: the moderator caches
    clients, and a later use may run in another context."""
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    with visitor_request():
        client = AIClient(f"http://internal.test:{CLOSED_PORT}/v1", timeout=2.0)
    assert public_hosts_only.get() is False
    with pytest.raises(ConfigurationError, match="internal.test"):
        await ask(client)
    assert wire.connected == []


async def test_a_proxy_turns_off_the_pin_but_not_the_guard(
        monkeypatch, no_sleep):  # noqa: F811
    """Behind a proxy nothing is pinned, so the guard is the only check."""
    monkeypatch.setattr(http_pinning, "getproxies",
                        lambda: {"https": "http://proxy.test:3128"})
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    with visitor_request():
        client = AIClient(f"http://internal.test:{CLOSED_PORT}/v1", timeout=2.0)
    with pytest.raises(ConfigurationError, match="internal.test"):
        await ask(client)


async def test_a_visitors_provider_connects_only_to_the_checked_address(
        monkeypatch, wire, no_sleep):  # noqa: F811
    """httpx must not resolve the host again; the second answer is internal."""
    wire.replies = [http_reply(COMPLETION)]
    looked_up = rebinding_dns(monkeypatch)
    with visitor_request():
        client = AIClient(f"http://rebind.test:{CLOSED_PORT}/v1", timeout=2.0)
    assert await ask(client) == "hello"
    assert wire.connected == [(PUBLIC_IP, CLOSED_PORT)]
    assert looked_up == ["rebind.test"]


async def test_an_unresolvable_provider_host_is_retried_as_a_connection_failure(
        monkeypatch, wire, no_sleep):  # noqa: F811
    """A DNS failure is the provider's fault, as it is without the guard."""
    looked_up = fake_dns(monkeypatch, fail={"gone.test"})
    with visitor_request():
        client = AIClient("http://gone.test/v1", timeout=2.0)
    with pytest.raises(httpx.ConnectError):
        await ask(client)
    assert looked_up == ["gone.test"] * MAX_RETRIES


async def test_the_anthropic_model_listing_is_guarded_too(
        monkeypatch, wire):  # noqa: F811
    """It builds its own client, for any URL that contains Anthropic's host."""
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    with visitor_request():
        client = AIClient(
            f"http://internal.test:{CLOSED_PORT}/api.anthropic.com", timeout=2.0)
    with pytest.raises(ConfigurationError):
        await client._list_models_anthropic()
    assert wire.connected == []


def test_a_local_provider_is_not_guarded(monkeypatch):
    """Ollama and LM Studio live on localhost: no guard outside --multi-user."""
    built = capture_client_kwargs(monkeypatch)
    AIClient("http://localhost:11434/v1")._get_client()
    assert built == [{"timeout": DEFAULT_API_TIMEOUT,
                      "headers": {"Content-Type": "application/json"}}]


# -- MCPHTTPToolProvider ----------------------------------------------------

async def test_a_visitors_mcp_server_on_an_internal_host_is_refused(
        monkeypatch, wire, no_sleep):  # noqa: F811
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    with visitor_request():
        provider = MCPHTTPToolProvider(
            "x", f"http://internal.test:{CLOSED_PORT}/mcp", timeout=2.0)
    assert await provider.connect() is False
    assert "internal.test" in provider.last_error
    assert wire.connected == []


async def test_a_visitors_mcp_server_connects_only_to_the_checked_address(
        monkeypatch, wire, no_sleep):  # noqa: F811
    """The pre-check in ``_mcp_server_refusal`` resolved the name once already."""
    wire.replies = [http_reply({"jsonrpc": "2.0", "id": 1, "result": {}},
                               close=True)]
    rebinding_dns(monkeypatch)
    with visitor_request():
        provider = MCPHTTPToolProvider(
            "x", f"http://rebind.test:{CLOSED_PORT}/mcp", timeout=2.0)
    try:
        assert await provider.connect() is True
        # The "initialized" notification looked the host up again, got the
        # internal answer and was refused: no second connection.
        assert wire.connected == [(PUBLIC_IP, CLOSED_PORT)]
    finally:
        await provider.close()


async def test_a_local_mcp_server_is_not_guarded(monkeypatch, no_sleep):  # noqa: F811
    built = capture_client_kwargs(monkeypatch)
    provider = MCPHTTPToolProvider("x", "http://localhost:8000/mcp")
    assert await provider.connect() is False
    assert built == [{"timeout": DEFAULT_TIMEOUT}]


# -- EmbeddingClient (#186) -------------------------------------------------

def embedder(db, endpoint: str, visitor: bool = True) -> EmbeddingClient:
    """An ``EmbeddingClient`` for *endpoint*, built in a visitor's request or not."""
    db.set_memory_config("embedding_endpoint", endpoint)
    with visitor_request() if visitor else contextlib.nullcontext():
        return EmbeddingClient(db)


async def test_a_visitors_embedding_endpoint_on_an_internal_host_is_refused(
        tmp_db, monkeypatch, wire, no_sleep, caplog):  # noqa: F811
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    client = embedder(tmp_db, f"http://internal.test:{CLOSED_PORT}")
    assert public_hosts_only.get() is False
    with pytest.raises(MemoryUnavailableError, match="public.*internal.test"):
        await client.embed("x")
    assert wire.connected == []
    assert not [r for r in caplog.records if r.levelname == "ERROR"], (
        "a setting to fix, not an unexpected failure")


@pytest.mark.parametrize("endpoint", [
    "http://localhost:11435", "http://localhost:11434/admin",
    "http://127.0.0.1:11434", "http://x@localhost:11434",
])
async def test_only_the_seeded_endpoint_itself_is_exempt(
        tmp_db, monkeypatch, wire, no_sleep, endpoint):  # noqa: F811
    fake_dns(monkeypatch, {"localhost": LOOPBACK, LOOPBACK: LOOPBACK})
    with pytest.raises(MemoryUnavailableError, match="public"):
        await embedder(tmp_db, endpoint).embed("x")
    assert wire.connected == []


async def test_a_visitors_embedding_endpoint_connects_only_to_the_checked_address(
        tmp_db, monkeypatch, wire, no_sleep):  # noqa: F811
    wire.replies = [http_reply({"embedding": [0.5]}, close=True)]
    looked_up = rebinding_dns(monkeypatch)
    client = embedder(tmp_db, f"http://rebind.test:{CLOSED_PORT}")
    assert await client.embed("x") == [0.5]
    assert wire.connected == [(PUBLIC_IP, CLOSED_PORT)]
    assert looked_up == ["rebind.test"]


@pytest.mark.parametrize("endpoint, visitor", [
    (DEFAULT_EMBEDDING_ENDPOINT, True),        # the operator's Ollama
    (DEFAULT_EMBEDDING_ENDPOINT + "/", True),
    ("http://nas.local:11434", False),         # a local mode reaches any host
])
async def test_the_seeded_endpoint_and_local_modes_are_not_guarded(
        tmp_db, monkeypatch, no_sleep, endpoint, visitor):  # noqa: F811
    built = capture_client_kwargs(monkeypatch)
    with pytest.raises(MemoryUnavailableError):  # the fake answers 500
        await embedder(tmp_db, endpoint, visitor).embed("x")
    assert built and all(set(kwargs) == {"timeout"} for kwargs in built)


async def test_a_visitor_is_told_why_their_embedding_endpoint_is_refused(
        signed_in, monkeypatch, wire, no_sleep):  # noqa: F811
    """End to end: the Memory tab's save, and Test Connection once the name
    points elsewhere. The memory and document tools keep a client built with
    the session's app: guarded too."""
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    clients: list[EmbeddingClient] = []
    real_init = EmbeddingClient.__init__

    def record(self, db):
        real_init(self, db)
        clients.append(self)

    monkeypatch.setattr(EmbeddingClient, "__init__", record)
    await api(signed_in, "get_state")  # creates the session
    internal = {"embedding_endpoint": f"http://internal.test:{CLOSED_PORT}"}
    refused = await signed_in.put("/api/memory/config", json=internal)
    assert refused.status == 400
    error = (await refused.json())["error"]
    assert "public" in error and "internal.test" in error
    stored = await (await signed_in.get("/api/memory/config")).json()
    assert stored["embedding_endpoint"] == DEFAULT_EMBEDDING_ENDPOINT
    # The name pointed to a public host when it was saved.
    fake_dns(monkeypatch, {"internal.test": PUBLIC_IP})
    saved = await signed_in.put("/api/memory/config", json=internal)
    assert saved.status == 200, await saved.text()
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})
    tested = await signed_in.post("/api/memory/test", json={})
    reply = await tested.json()
    assert reply["ok"] is False
    assert "public" in reply["message"] and "internal.test" in reply["message"]
    assert wire.connected == []
    assert len(clients) >= 3, "memory tools, document tools, Test Connection"
    assert all(client._public_only for client in clients)


@pytest.mark.parametrize("endpoint", [
    DEFAULT_EMBEDDING_ENDPOINT, "", "http://no-such-host.test"])
async def test_a_visitor_can_save_these_embedding_endpoints(
        signed_in, monkeypatch, endpoint):  # noqa: F811
    """The seeded one, none, and one whose name does not resolve for now."""
    fake_dns(monkeypatch, {"localhost": LOOPBACK}, fail={"no-such-host.test"})
    await api(signed_in, "get_state")  # creates the session
    saved = await signed_in.put(
        "/api/memory/config", json={"embedding_endpoint": endpoint})
    assert saved.status == 200, await saved.text()


async def test_a_local_mode_saves_an_internal_embedding_endpoint(
        single_client, monkeypatch):  # noqa: F811
    fake_dns(monkeypatch, {"nas.local": "10.0.0.5"})
    saved = await single_client.put("/api/memory/config", json={
        "embedding_endpoint": "http://nas.local:11434"})
    assert saved.status == 200, await saved.text()


# -- the mode reaches the clients through the real server -------------------

async def _mode_seen_by_a_request(client, monkeypatch) -> bool:
    """Return ``public_hosts_only`` as an ``/api/`` method sees it."""
    monkeypatch.setattr(ConsensusApp, "get_inactive_entities",
                        lambda self: public_hosts_only.get())
    resp = await api(client, "get_inactive_entities")
    return (await resp.json())["result"]


async def test_a_local_request_may_reach_any_host(single_client, monkeypatch):  # noqa: F811
    assert await _mode_seen_by_a_request(single_client, monkeypatch) is False


async def test_a_multi_user_request_may_reach_public_hosts_only(
        signed_in, monkeypatch):  # noqa: F811
    assert await _mode_seen_by_a_request(signed_in, monkeypatch) is True


async def test_a_visitor_is_told_why_their_provider_is_refused(
        signed_in, monkeypatch, wire, no_sleep):  # noqa: F811
    """End to end: provider, moderator and method suggestion over the API."""
    fake_dns(monkeypatch, {"internal.test": LOOPBACK})

    async def call(method: str, **payload) -> dict:
        resp = await api(signed_in, method, payload)
        assert resp.status == 200, await resp.text()
        return (await resp.json())["result"]

    provider = await call(
        "add_provider", name="Inside",
        base_url=f"http://internal.test:{CLOSED_PORT}/v1")
    entity = await call(
        "save_entity", name="Mod", entity_type="ai",
        provider_id=int(provider["id"]), model="some-model")
    await call("add_to_discussion", entity_id=entity["id"], is_moderator=True)
    result = await call("recommend_method", topic="Is it safe?")
    assert "internal.test" in result["error"]
    assert "public" in result["error"]
    assert wire.connected == []
