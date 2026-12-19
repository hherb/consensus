"""Constants for the ``ConsensusApp`` mixins in ``app_api``."""

#: After an MCP server fails to connect, wait this long before
#: ``_ensure_mcp_servers_connected`` launches or dials it again, so a broken
#: server is not relaunched on every turn. Editing the server or a
#: successful Test clears the wait.
MCP_RECONNECT_INTERVAL_SECONDS = 60.0
