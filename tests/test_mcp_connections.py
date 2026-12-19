"""Registered MCP servers are connected when something needs their tools.

Before this, ``connect_mcp_server`` had no production caller: only Test
ever reached a server, so expert tools never entered the registry and
``list_experts`` showed every expert as unavailable.
"""

import pytest

from consensus.app import ConsensusApp
from consensus.tools import ToolDefinition

from .test_app_characterization import FakeMCPProvider


class Launcher:
    """Hands out a fresh fake per connection attempt and counts them."""

    def __init__(self, connects: bool = True, last_error: str = "") -> None:
        self.connects = connects
        self.last_error = last_error
        self.made: list[FakeMCPProvider] = []

    def __call__(self, server: dict) -> FakeMCPProvider:
        tool = ToolDefinition(name=f"{server['name']}_search", description="",
                              parameters={"type": "object"},
                              provider_name=server["name"])
        fake = FakeMCPProvider(name=server["name"], connects=self.connects,
                               tools=[tool], last_error=self.last_error)
        self.made.append(fake)
        return fake


@pytest.fixture
def launcher(monkeypatch):
    launcher = Launcher()
    monkeypatch.setattr(ConsensusApp, "_create_mcp_provider",
                        staticmethod(launcher))
    return launcher


async def test_enabled_servers_connect_when_tools_are_listed(app, launcher):
    app.add_mcp_server("lit", "", "lit-server")
    off = app.add_mcp_server("off", "", "off-server")
    app.update_mcp_server(off["id"], enabled=False)

    tools = await app.list_available_tools()

    assert [t["name"] for t in tools if t["provider"] == "lit"] == ["lit_search"]
    assert [f.name for f in launcher.made] == ["lit"]
    rows = {s["name"]: s for s in app.get_mcp_servers()}
    assert rows["lit"]["connected"] is True
    assert rows["off"]["connected"] is False


async def test_a_second_call_does_not_relaunch(app, launcher):
    app.add_mcp_server("lit", "", "lit-server")
    await app._ensure_mcp_servers_connected()
    await app._ensure_mcp_servers_connected()
    assert len(launcher.made) == 1


async def test_experts_become_ready(app, launcher):
    server = app.add_mcp_server("pubmed", "", "pubmed-server")
    expert = app.save_entity("Librarian", "expert")
    app.save_expert_definition(expert["id"], server["id"], "search")
    result = await app._handle_list_experts({}, None)
    assert "**Librarian** [ready]" in result.content


async def test_starting_a_discussion_and_a_turn_connect(app, launcher, monkeypatch):
    calls = []

    async def spy(self):
        calls.append(1)
    monkeypatch.setattr(ConsensusApp, "_ensure_mcp_servers_connected", spy)
    await app.start_discussion()
    await app.generate_ai_turn()
    assert len(calls) == 2


async def test_disabling_or_editing_drops_the_old_connection(app, launcher):
    server = app.add_mcp_server("lit", "", "lit-server")
    await app._ensure_mcp_servers_connected()
    first = launcher.made[0]

    app.update_mcp_server(server["id"], command="lit-server-v2")
    await app._ensure_mcp_servers_connected()
    assert first.closed
    assert len(launcher.made) == 2
    assert app.tool_registry._providers["lit"] is launcher.made[1]

    app.update_mcp_server(server["id"], enabled=False)
    await app._ensure_mcp_servers_connected()
    assert launcher.made[1].closed
    assert "lit" not in app.tool_registry._providers
    assert server["id"] not in app._mcp_providers


async def test_deleting_a_server_removes_its_tools(app, launcher):
    server = app.add_mcp_server("lit", "", "lit-server")
    await app._ensure_mcp_servers_connected()
    await app.delete_mcp_server(server["id"])
    assert "lit" not in app.tool_registry._providers
    assert not [t for t in await app.list_available_tools()
                if t["provider"] == "lit"]
    assert len(launcher.made) == 1, "a deleted server is not relaunched"


async def test_a_failure_is_shown_and_not_retried_at_once(app, monkeypatch):
    launcher = Launcher(connects=False, last_error="command not found")
    monkeypatch.setattr(ConsensusApp, "_create_mcp_provider",
                        staticmethod(launcher))
    server = app.add_mcp_server("broken", "", "nope")

    await app._ensure_mcp_servers_connected()
    await app._ensure_mcp_servers_connected()
    assert len(launcher.made) == 1, "a failed server must not relaunch every turn"
    assert launcher.made[0].closed
    row = app.get_mcp_servers()[0]
    assert row["connected"] is False
    assert row["connection_error"] == "Failed to connect: command not found"

    monkeypatch.setattr(
        "consensus.app_api.mcp_experts.MCP_RECONNECT_INTERVAL_SECONDS", 0.0)
    launcher.connects = True
    await app._ensure_mcp_servers_connected()
    assert app.get_mcp_servers()[0]["connected"] is True
    assert app.get_mcp_servers()[0]["connection_error"] == ""
    assert server["id"] in app._mcp_providers


async def test_editing_a_failed_server_retries_at_once(app, monkeypatch):
    launcher = Launcher(connects=False)
    monkeypatch.setattr(ConsensusApp, "_create_mcp_provider",
                        staticmethod(launcher))
    server = app.add_mcp_server("broken", "", "nope")
    await app._ensure_mcp_servers_connected()
    launcher.connects = True
    app.update_mcp_server(server["id"], command="fixed")
    await app._ensure_mcp_servers_connected()
    assert server["id"] in app._mcp_providers


async def test_multi_user_never_launches_a_stdio_server(tmp_path, launcher):
    app = ConsensusApp(db_path=str(tmp_path / "visitor.db"), multi_user=True)
    sid = app.db.add_mcp_server("old", "", "/bin/echo", [], {})
    await app._ensure_mcp_servers_connected()
    assert launcher.made == []
    assert "local command" in app.get_mcp_servers()[0]["connection_error"]
    assert sid not in app._mcp_providers
