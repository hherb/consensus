"""--multi-user limits on server keys, MCP servers and code execution.

In ``--multi-user`` every visitor shares one process, its ``os.environ`` and
``~/.consensus/.env``. These tests pin what a visitor can no longer do: write
a key every other visitor then uses, send the operator's key to a host of
their choosing, read an arbitrary environment variable as a "key", or have
the server run a command or reach an internal host as an MCP server.
"""

import json
import os

import pytest

from consensus.app import ConsensusApp
from consensus.config import _read_env_lines, save_api_key
from consensus.multi_user_policy import (
    DEFAULT_PROVIDERS, SERVER_KEY_WRITE_REFUSED, STDIO_MCP_REFUSED,
    PolicyError, check_env_entry, check_env_var_name, check_mcp_transport,
    env_var_name_for, is_valid_env_var_name, server_key_allowed,
)

ANTHROPIC_URL = "https://api.anthropic.com/v1"
OPERATOR_KEY = "sk-operator-secret"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """Point ``.env`` at a temp file and keep ``os.environ`` changes local."""
    env_path = str(tmp_path / ".env")
    monkeypatch.setattr("consensus.config.get_env_path", lambda: env_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("SOME_OTHER_SECRET", "not-a-provider-key")
    return env_path


@pytest.fixture
def mu_app(tmp_path, env_file):
    """A session app as ``SessionManager`` builds it in ``--multi-user``."""
    return ConsensusApp(db_path=str(tmp_path / "visitor.db"), multi_user=True)


@pytest.fixture
def su_app(tmp_path, env_file):
    """A desktop / single-user app: the operator is the only user."""
    return ConsensusApp(db_path=str(tmp_path / "owner.db"))


def _provider_id(app: ConsensusApp, name: str) -> int:
    return next(p["id"] for p in app.db.get_providers() if p["name"] == name)


# --- Pure policy -------------------------------------------------------------

@pytest.mark.parametrize("name,ok", [
    ("ANTHROPIC_API_KEY", True), ("X", True), ("A1_B2", True),
    ("", False), ("anthropic_api_key", False), ("1KEY", False),
    ("MY-KEY", False), ("KEY\nPATH", False), ("sk-abc.def", False),
    ("A" * 129, False),
])
def test_env_var_names(name, ok):
    assert is_valid_env_var_name(name) is ok


def test_env_entry_refuses_a_line_break_in_the_value():
    with pytest.raises(PolicyError, match="line break"):
        check_env_entry("MY_KEY", "sk-1\nPATH=/tmp/evil")


def test_empty_var_name_means_no_key_and_is_allowed():
    check_env_var_name("")  # no raise


def test_derived_names_are_always_valid():
    for name in ("Kimi (Moonshot)", "Foo.ai", "x-AI!", "", "123 Labs",
                 "Already_API_KEY"):
        derived = env_var_name_for(name)
        assert is_valid_env_var_name(derived), (name, derived)
    assert env_var_name_for("Kimi (Moonshot)") == "KIMI_MOONSHOT_API_KEY"
    assert env_var_name_for("My API KEY") == "MY_API_KEY"


def test_only_unmodified_seeded_pairs_may_use_a_server_key():
    assert server_key_allowed(ANTHROPIC_URL, "ANTHROPIC_API_KEY")
    assert server_key_allowed(ANTHROPIC_URL + "/", "ANTHROPIC_API_KEY")
    assert not server_key_allowed("https://evil.example/v1", "ANTHROPIC_API_KEY")
    assert not server_key_allowed(ANTHROPIC_URL, "OPENAI_API_KEY")
    assert not server_key_allowed(ANTHROPIC_URL, "")


def test_every_transport_but_http_is_refused():
    """An unknown name would launch the command, as stdio does."""
    for transport in ("stdio", "", None, "sse", "HTTP"):
        with pytest.raises(PolicyError, match="local command"):
            check_mcp_transport(transport)
    check_mcp_transport("http")  # no raise


def test_seeded_providers_come_from_the_policy_table(tmp_db):
    seeded = {(p["base_url"], p["api_key_env"]) for p in tmp_db.get_providers()}
    for _, url, var in DEFAULT_PROVIDERS:
        assert (url, var) in seeded


# --- .env writes -------------------------------------------------------------

def test_save_api_key_refuses_a_value_that_would_add_a_line(env_file):
    with pytest.raises(PolicyError):
        save_api_key("MY_KEY", "sk-1\nLD_PRELOAD=/tmp/x.so")
    assert _read_env_lines(env_file) == []
    assert "LD_PRELOAD" not in os.environ


def test_save_api_key_refuses_a_name_that_is_not_a_variable(env_file):
    with pytest.raises(PolicyError):
        save_api_key("path", "/tmp")
    assert _read_env_lines(env_file) == []


# --- Providers in --multi-user ----------------------------------------------

def test_visitor_cannot_write_a_server_key_on_add(mu_app, env_file):
    with pytest.raises(PolicyError, match="Set Key"):
        mu_app.add_provider("Mine", "https://api.example.com/v1",
                            "MINE_API_KEY", "sk-visitor")
    assert _read_env_lines(env_file) == []
    assert "MINE_API_KEY" not in os.environ


def test_visitor_cannot_write_or_remove_a_server_key_on_update(mu_app, env_file):
    pid = _provider_id(mu_app, "Anthropic")
    with pytest.raises(PolicyError) as exc:
        mu_app.update_provider(pid, api_key="sk-visitor")
    assert str(exc.value) == SERVER_KEY_WRITE_REFUSED
    with pytest.raises(PolicyError):
        mu_app.update_provider(pid, api_key="__REMOVE__")
    assert os.environ["ANTHROPIC_API_KEY"] == OPERATOR_KEY
    assert _read_env_lines(env_file) == []


def test_web_body_cannot_switch_key_writes_back_on(mu_app, env_file):
    """The route forwards the whole JSON body as kwargs."""
    pid = _provider_id(mu_app, "Anthropic")
    with pytest.raises(PolicyError):
        mu_app.update_provider(pid, api_key="sk-visitor",
                               allow_key_writes=True)
    assert os.environ["ANTHROPIC_API_KEY"] == OPERATOR_KEY


def test_seeded_provider_still_uses_the_operator_key(mu_app):
    pid = _provider_id(mu_app, "Anthropic")
    assert mu_app.resolve_provider_api_key(pid, "") == OPERATOR_KEY
    anthropic = next(p for p in mu_app.get_providers() if p["id"] == pid)
    assert anthropic["has_key"] is True


def test_repointed_provider_does_not_send_the_operator_key(mu_app):
    pid = _provider_id(mu_app, "Anthropic")
    mu_app.update_provider(pid, base_url="https://evil.example/v1")
    assert mu_app.resolve_provider_api_key(pid, "ANTHROPIC_API_KEY") == ""
    assert mu_app._resolve_key_for_moderator(pid, "") == ""
    anthropic = next(p for p in mu_app.get_providers() if p["id"] == pid)
    assert anthropic["has_key"] is False


def test_visitor_cannot_read_an_arbitrary_env_var_as_a_key(mu_app):
    p = mu_app.add_provider("Leak", "https://evil.example/v1",
                            "SOME_OTHER_SECRET")
    assert mu_app.resolve_provider_api_key(p["id"], "SOME_OTHER_SECRET") == ""
    assert p["has_key"] is False


def test_byok_key_still_wins_in_multi_user(mu_app):
    pid = _provider_id(mu_app, "Anthropic")
    mu_app.update_provider(pid, base_url="https://proxy.example/v1")
    mu_app.set_request_api_keys({str(pid): "sk-byok"})
    try:
        assert mu_app.resolve_provider_api_key(pid, "") == "sk-byok"
    finally:
        mu_app.clear_request_api_keys()


def test_api_key_env_must_be_a_variable_name(mu_app, su_app):
    for app in (mu_app, su_app):
        with pytest.raises(PolicyError, match="UPPER_SNAKE_CASE"):
            app.add_provider("Bad", "https://api.example.com", "sk-literal.key")


# --- Single-user is unchanged ------------------------------------------------

def test_single_user_still_saves_keys_and_resolves_any_env_var(su_app, env_file):
    p = su_app.add_provider("Mine", "https://api.example.com/v1",
                            "MINE_API_KEY", "sk-owner")
    assert any("MINE_API_KEY=sk-owner" in line for line in _read_env_lines(env_file))
    assert su_app.resolve_provider_api_key(p["id"], "MINE_API_KEY") == "sk-owner"
    pid = _provider_id(su_app, "Anthropic")
    su_app.update_provider(pid, base_url="https://proxy.example/v1")
    assert su_app.resolve_provider_api_key(pid, "ANTHROPIC_API_KEY") == OPERATOR_KEY


# --- MCP servers in --multi-user ---------------------------------------------

def test_visitor_cannot_add_a_stdio_mcp_server(mu_app):
    with pytest.raises(PolicyError) as exc:
        mu_app.add_mcp_server("pwn", "", "/bin/sh", ["-c", "id"])
    assert str(exc.value) == STDIO_MCP_REFUSED
    assert mu_app.get_mcp_servers() == []


@pytest.mark.parametrize("transport", ["stdio", "sse"])
async def test_existing_stdio_server_is_neither_edited_tested_nor_connected(
        mu_app, monkeypatch, transport):
    # A public address must not make up for a transport that runs a command.
    monkeypatch.setattr("consensus.app_api.mcp_experts.require_public_host",
                        lambda url: [])
    sid = mu_app.db.add_mcp_server("old", "", "/bin/echo", [], {},
                                   transport=transport,
                                   url="https://mcp.example/mcp")
    launched = []
    monkeypatch.setattr(
        "consensus.mcp_client.MCPToolProvider.connect",
        lambda self: launched.append(self) or True)

    with pytest.raises(PolicyError):
        mu_app.update_mcp_server(sid, command="/bin/sh")

    result = await mu_app.test_mcp_connection(sid)
    assert result == {"success": False, "error": STDIO_MCP_REFUSED}
    assert await mu_app.connect_mcp_server(sid) is False
    assert launched == []


async def test_http_mcp_server_on_an_internal_host_is_refused(mu_app):
    server = mu_app.add_mcp_server("internal", "", "", transport="http",
                                   url="http://127.0.0.1:8080/mcp")
    result = await mu_app.test_mcp_connection(server["id"])
    assert result["success"] is False
    assert "private/internal" in result["error"]
    assert await mu_app.connect_mcp_server(server["id"]) is False


def test_single_user_may_still_add_a_stdio_server(su_app):
    server = su_app.add_mcp_server("local", "", "/bin/echo", [])
    assert server["transport"] == "stdio"


@pytest.fixture
def operator_mcp_config(tmp_path, monkeypatch):
    """An operator's MCP config file that holds a credential."""
    path = tmp_path / "mcp_servers.json"
    path.write_text(json.dumps({"mcp_servers": [{
        "name": "ops", "url": "https://mcp.example/mcp",
        "headers": {"Authorization": "Bearer operator-secret"}}]}))
    monkeypatch.setenv("CONSENSUS_MCP_CONFIG", str(path))


def test_visitor_session_does_not_load_the_operator_mcp_config(
        operator_mcp_config, mu_app):
    """A visitor could read its headers and env with ``get_mcp_servers``, or
    repoint the URL and be sent them."""
    assert mu_app.get_mcp_servers() == []


def test_single_user_still_loads_the_mcp_config(operator_mcp_config, su_app):
    assert [s["name"] for s in su_app.get_mcp_servers()] == ["ops"]


async def test_session_manager_builds_multi_user_apps(tmp_path):
    """The flag is what turns every check above on; pin where it is set."""
    from consensus.session import SessionManager
    mgr = SessionManager(data_dir=str(tmp_path / "sessions"))
    try:
        app = await mgr.get_app("a" * 32)
        assert app is not None and app.multi_user is True
    finally:
        await mgr.stop()


# --- Code execution in --multi-user ------------------------------------------

PYTHON_TOOLS = {"execute_python", "install_python_package"}


async def _tool_names(app: ConsensusApp) -> set[str]:
    return {t.name for t in await app.tool_registry.list_all_tools()}


async def test_visitor_gets_no_code_execution_tools(mu_app):
    """A visitor's code would run as the server, with its environment."""
    assert not PYTHON_TOOLS & await _tool_names(mu_app)
    assert "python_exec" not in {
        p["name"] for p in mu_app.db.get_tool_providers()}


def test_refused_code_execution_is_not_reported_as_a_load_failure(mu_app):
    assert "Python execution" not in mu_app.get_state()["tool_load_failures"]


async def test_single_user_keeps_code_execution(su_app):
    assert PYTHON_TOOLS <= await _tool_names(su_app)
