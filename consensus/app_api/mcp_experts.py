"""ConsensusApp mixin: MCP server management, expert definitions and expert consultation.

Moved from ``consensus/app.py`` (issue #61); the error paths of
``test_mcp_connection`` and ``_handle_consult_expert`` have since gained
logging. The host class is ``ConsensusApp``, which owns all state.
"""

import asyncio
import logging
import time

import httpx

from ..http_fetch import FetchError, require_public_host
from .constants import MCP_RECONNECT_INTERVAL_SECONDS
from ..models import Message, MessageRole
from ..multi_user_policy import (
    MCP_TRANSPORT_STDIO, STDIO_MCP_REFUSED, check_mcp_transport,
)
from ..tools import ToolContext, ToolResult
from ..error_text import public_error
from ..mcp_http_client import connection_error_text


logger = logging.getLogger(__name__)


class MCPExpertsMixin:
    """MCP server management, expert definitions and expert consultation.

    Expects the host class to provide: db, discussion, tool_registry,
    multi_user, _mcp_providers, _mcp_errors, _mcp_failed_at, _mcp_stale,
    _mcp_connect_lock, _notify(), emit().

    Registered servers are connected lazily by
    :meth:`_ensure_mcp_servers_connected`, which every path that needs MCP
    tools awaits first (starting a discussion, an AI turn, listing tools,
    listing or consulting experts). Before it existed nothing connected a
    server outside Test, so experts were always "unavailable".
    """

    async def _mcp_server_refusal(self, server: dict) -> str:
        """Return why this deployment will not reach *server*, or "".

        Outside ``--multi-user`` nothing is refused. There, a stdio server
        (a command this process would run) is refused outright and an HTTP
        server must resolve to public addresses only (the same SSRF guard
        document and image fetches use).

        Args:
            server: The ``mcp_servers`` row.

        Returns:
            A user-facing reason, or "" when the server may be reached.
        """
        if not self.multi_user:
            return ""
        transport = server.get("transport") or MCP_TRANSPORT_STDIO
        if transport == MCP_TRANSPORT_STDIO:
            return STDIO_MCP_REFUSED
        try:
            await asyncio.to_thread(require_public_host, server.get("url", ""))
        except FetchError as e:
            return str(e)  # FetchError messages are user-facing and redacted
        return ""

    # ------------------------------------------------------------------
    # MCP Server Management
    # ------------------------------------------------------------------

    def add_mcp_server(self, name: str, description: str, command: str,
                       args: list | None = None, env: dict | None = None,
                       transport: str = "stdio", url: str = "",
                       headers: dict | None = None) -> dict | None:
        """Register an MCP server and return its record.

        Raises:
            PolicyError: In ``--multi-user``, *transport* is stdio.
        """
        if self.multi_user:
            check_mcp_transport(transport)
        server_id = self.db.add_mcp_server(
            name, description, command, args, env,
            transport=transport, url=url, headers=headers,
        )
        self._notify()
        return self.db.get_mcp_server(server_id)

    def update_mcp_server(self, server_id: int, **kwargs) -> None:
        """Update an MCP server's configuration.

        Raises:
            PolicyError: In ``--multi-user``, the server is a stdio one (its
                command must not be editable by a visitor either).
        """
        if self.multi_user:
            server = self.db.get_mcp_server(server_id)
            if server:
                check_mcp_transport(
                    str(kwargs.get("transport") or server.get("transport") or ""))
        self.db.update_mcp_server(server_id, **kwargs)
        # Sync (the desktop bridge calls it off the event loop), so the live
        # connection is dropped by the next _ensure_mcp_servers_connected,
        # which reconnects with the new settings at once if still enabled.
        self._mcp_stale.add(server_id)
        self._mcp_failed_at.pop(server_id, None)
        self._notify()

    async def delete_mcp_server(self, server_id: int) -> None:
        """Delete an MCP server, closing any active connection."""
        await self._disconnect_mcp_server(server_id)
        self.db.delete_mcp_server(server_id)
        self._notify()

    def get_mcp_servers(self) -> list[dict]:
        """Return all registered MCP servers with their connection state.

        Each row gains ``connected`` (bool) and ``connection_error`` (the
        last failure's user-facing reason, "" when none).
        """
        return self._mcp_servers_with_state()

    def _mcp_servers_with_state(self) -> list[dict]:
        """``get_mcp_servers`` for ``get_state`` (not a second API call)."""
        return [self._with_connection_state(s) for s in self.db.get_mcp_servers()]

    def _with_connection_state(self, server: dict) -> dict:
        """Return *server* plus ``connected`` and ``connection_error``."""
        sid = server["id"]
        return {**server,
                "connected": sid in self._mcp_providers,
                "connection_error": self._mcp_errors.get(sid, "")}

    async def _disconnect_mcp_server(self, server_id: int) -> None:
        """Close *server_id*'s connection and drop its tools from the registry."""
        provider = self._mcp_providers.pop(server_id, None)
        if provider is None:
            return
        self.tool_registry.unregister_provider(provider.name)
        try:
            await provider.close()
        except Exception:
            logger.warning("Error closing MCP server %r", provider.name,
                           exc_info=True)

    async def _ensure_mcp_servers_connected(self) -> None:
        """Connect every enabled MCP server that is not connected yet.

        Drops connections whose server was edited since (``_mcp_stale``) or
        has been disabled, and skips a server that failed less than
        ``MCP_RECONNECT_INTERVAL_SECONDS`` ago. Cheap when all is connected:
        one SELECT and a dict lookup per server. A failure is logged and kept
        in ``connection_error`` for the MCP panel; it never raises.
        """
        async with self._mcp_connect_lock:
            enabled = {s["id"] for s in self.db.get_mcp_servers(enabled_only=True)}
            for sid in list(self._mcp_providers):
                if sid in self._mcp_stale or sid not in enabled:
                    await self._disconnect_mcp_server(sid)
            self._mcp_stale.clear()
            now = time.monotonic()
            changed = False
            for sid in sorted(enabled - set(self._mcp_providers)):
                failed_at = self._mcp_failed_at.get(sid)
                if (failed_at is not None
                        and now - failed_at < MCP_RECONNECT_INTERVAL_SECONDS):
                    continue
                if await self.connect_mcp_server(sid):
                    self._mcp_failed_at.pop(sid, None)
                else:
                    self._mcp_failed_at[sid] = now
                changed = True
            if changed:
                self._notify()

    @staticmethod
    def _create_mcp_provider(server: dict):
        """Create the appropriate MCP tool provider for a server record."""
        transport = server.get("transport", "stdio")
        if transport == "http":
            from ..mcp_http_client import MCPHTTPToolProvider
            return MCPHTTPToolProvider(
                name=server["name"],
                url=server.get("url", ""),
                headers=server.get("headers", {}),
            )
        from ..mcp_client import MCPToolProvider
        return MCPToolProvider(
            name=server["name"], command=server["command"],
            args=server["args"], env=server["env"],
        )

    async def test_mcp_connection(self, server_id: int) -> dict:
        """Test connectivity to an MCP server and list its tools."""
        server = self.db.get_mcp_server(server_id)
        if not server:
            return {"success": False, "error": "Server not found"}
        refusal = await self._mcp_server_refusal(server)
        if refusal:
            return {"success": False, "error": refusal}

        provider = self._create_mcp_provider(server)

        try:
            if not await provider.connect():
                # connect() has already logged the traceback.
                reason = provider.last_error
                return {"success": False,
                        "error": f"Failed to connect: {reason}" if reason
                        else "Failed to connect"}
            tools = await provider.list_tools()
            tool_info = [{"name": t.name, "description": t.description} for t in tools]
            # It works now: let the next _ensure_mcp_servers_connected retry
            # at once rather than wait out an earlier failure.
            self._mcp_failed_at.pop(server_id, None)
            return {"success": True, "tools": tool_info}
        except (OSError, RuntimeError, httpx.HTTPError) as e:
            # Expected faults (timeout, dropped pipe, JSON-RPC error); a bare
            # TimeoutError has an empty str(), hence the type-name fallback.
            logger.warning("MCP connection test failed for server %r: %r",
                           server["name"], e)
            return {"success": False, "error": connection_error_text(e)}
        except Exception as e:
            # A bug in the client, not the server: keep the traceback.
            logger.exception("MCP connection test failed unexpectedly for server %r",
                             server["name"])
            return {"success": False,
                    "error": public_error("MCP connection test failed", e)}
        finally:
            await provider.close()

    async def connect_mcp_server(self, server_id: int) -> bool:
        """Connect to an MCP server and register it as a tool provider.

        Already connected is success, without a second launch. A failure's
        reason is kept in ``_mcp_errors`` for the MCP panel.

        Returns:
            True when the server is connected and its tools registered.
        """
        server = self.db.get_mcp_server(server_id)
        if not server or not server["enabled"]:
            return False
        if server_id in self._mcp_providers:
            return True
        refusal = await self._mcp_server_refusal(server)
        if refusal:
            logger.warning("MCP server %r not connected: %s",
                           server["name"], refusal)
            self._mcp_errors[server_id] = refusal
            return False

        provider = self._create_mcp_provider(server)

        if not await provider.connect():
            reason = getattr(provider, "last_error", "") or ""
            logger.warning("MCP server %r failed to connect: %s",
                           server["name"], reason or "no reason given")
            self._mcp_errors[server_id] = (
                f"Failed to connect: {reason}" if reason else "Failed to connect")
            await provider.close()
            return False
        self._mcp_errors.pop(server_id, None)
        self._mcp_providers[server_id] = provider
        self.tool_registry.register_provider(provider)
        return True

    # ------------------------------------------------------------------
    # Expert Definitions
    # ------------------------------------------------------------------

    def save_expert_definition(self, entity_id: int, mcp_server_id: int, tool_name: str,
                               description: str = "", default_arguments: dict | None = None,
                               query_param_name: str = "query",
                               timeout_seconds: int = 300) -> dict | None:
        """Save an expert definition linking an entity to an MCP tool."""
        self.db.add_expert_definition(entity_id, mcp_server_id, tool_name,
                                       description, default_arguments,
                                       query_param_name, timeout_seconds)
        self._notify()
        return self.db.get_expert_definition(entity_id)

    def get_expert_definitions(self) -> list[dict]:
        """Return all expert definitions."""
        return self.db.get_expert_definitions()

    # ------------------------------------------------------------------
    # Consult Expert
    # ------------------------------------------------------------------

    async def _handle_list_experts(self, args: dict, context: ToolContext) -> ToolResult:
        """Tool handler: list available specialist experts."""
        await self._ensure_mcp_servers_connected()
        entities = self.db.get_entities()
        experts = [e for e in entities if e.get("entity_type") == "expert"]
        if not experts:
            return ToolResult(content="No experts are currently configured.")
        lines = []
        for e in experts:
            defn = self.db.get_expert_definition(e["id"])
            desc = defn.get("description", "") if defn else ""
            status = "ready" if defn and self._mcp_providers.get(defn["mcp_server_id"]) else "unavailable"
            entry = f"- **{e['name']}** [{status}]"
            if desc:
                entry += f": {desc}"
            lines.append(entry)
        return ToolResult(content="Available experts:\n" + "\n".join(lines))

    async def _handle_consult_expert(self, args: dict, context: ToolContext) -> ToolResult:
        """Tool handler: consult a specialist expert via its MCP server."""
        await self._ensure_mcp_servers_connected()
        expert_name = args.get("expert_name", "")
        query = args.get("query", "")

        # Find expert entity by name
        entities = self.db.get_entities()
        expert_entity = None
        for e in entities:
            if e["name"].lower() == expert_name.lower() and e.get("entity_type") == "expert":
                expert_entity = e
                break

        if not expert_entity:
            available = [e["name"] for e in entities if e.get("entity_type") == "expert"]
            return ToolResult(
                content=f"Expert '{expert_name}' not found. Available: {', '.join(available) or 'none'}",
                is_error=True,
            )

        defn = self.db.get_expert_definition(expert_entity["id"])
        if not defn:
            return ToolResult(content=f"Expert '{expert_name}' has no MCP configuration", is_error=True)

        provider = self._mcp_providers.get(defn["mcp_server_id"])
        if not provider:
            return ToolResult(content=f"MCP server for '{expert_name}' is not available", is_error=True)

        # Build arguments — use configurable param name (defaults to "query")
        tool_args = dict(defn["default_arguments"])
        param_name = defn.get("query_param_name", "query")
        tool_args[param_name] = query

        def on_progress(progress, total, message):
            self.emit("tool_progress", {
                "discussion_id": context.discussion_id,
                "entity_name": expert_entity["name"],
                "tool_name": defn["tool_name"],
                "progress": progress,
                "total": total,
                "message": message,
            })

        timeout = defn.get("timeout_seconds", 300)
        try:
            result = await asyncio.wait_for(
                provider.execute(defn["tool_name"], tool_args, context, progress_callback=on_progress),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            logger.warning("Expert %r timed out after %ss", expert_name, timeout)
            return ToolResult(content=f"Expert '{expert_name}' timed out after {timeout}s", is_error=True)

        # Add expert message to discussion
        if self.discussion and self.discussion.id and not result.is_error:
            msg = Message(
                entity_id=expert_entity["id"],
                entity_name=expert_entity["name"],
                content=result.content,
                role=MessageRole.PARTICIPANT,
                timestamp=time.time(),
            )
            self.discussion.messages.append(msg)
            self.db.add_message(
                self.discussion.id, msg.entity_id, msg.content,
                msg.role.value, turn_number=self.discussion.turn_number,
                timestamp=msg.timestamp,
            )
            self._notify()

        return result

    async def consult_expert(self, expert_name: str, query: str) -> dict:
        """Public method: consult an expert by name with a query."""
        ctx = ToolContext(
            caller_entity_id=0,
            discussion_id=self.discussion.id if self.discussion else 0,
        )
        result = await self._handle_consult_expert(
            {"expert_name": expert_name, "query": query}, ctx,
        )
        return {"content": result.content, "is_error": result.is_error}
