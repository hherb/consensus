# 13. MCP Expert Plugins

[Back to index](programmer-manual.md) | [Previous: Cost Tracking](12-cost-tracking.md) | [Next: MCP Server](14-mcp-server.md)

---

The MCP expert plugins system allows Consensus to integrate with external tools
via the Model Context Protocol (MCP). MCP servers communicate via JSON-RPC 2.0
over two transport options: **stdio** (local subprocesses) and **Streamable
HTTP** (remote servers over HTTP+SSE). Expert entities wrap MCP tools as
consultable discussion participants. The `ConsensusApp` side (server CRUD,
connection, expert definitions and the `consult_expert` handlers) lives in
the `app_api/mcp_experts.py` mixin.

This page covers Consensus as an MCP **client**. For Consensus as an MCP
**server** that external agents call, see [MCP Server](14-mcp-server.md).

## Overview

```
ConsensusApp
    |
    +-- _mcp_providers: {server_id: MCPToolProvider | MCPHTTPToolProvider}
    |
    +-- _create_mcp_provider(server)  ← factory: returns stdio or HTTP provider
    |
    +-- _load_mcp_config()  ← loads MCP servers from JSON/TOML config at startup
    |
    +-- ToolRegistry
    |     +-- PythonToolProvider ("experts")
    |           +-- consult_expert, list_available_experts  ← registered at init
    |
    +-- Database
          +-- mcp_servers table (transport, url, headers columns for HTTP)
          +-- expert_definitions table
          +-- entities table (entity_type = 'expert')

Flow during turn generation:
    AI entity calls consult_expert(expert_name, query)
        → ConsensusApp._handle_consult_expert()
            → Finds expert entity + expert_definition
            → Takes the server's provider from _mcp_providers
              (error result if it is not connected)
            → provider.execute(tool_name, arguments), bounded by the
              expert's timeout_seconds
            → tool_progress events emitted via SSE
            → Expert response added as message to discussion
```

## MCP Transport Selection

`ConsensusApp._create_mcp_provider(server)` is a static factory method that
inspects the server record's `transport` field and returns the appropriate
provider:

- `"stdio"` → `MCPToolProvider` (local subprocess)
- `"http"` → `MCPHTTPToolProvider` (remote HTTP+SSE)

Both `test_mcp_connection()` and `connect_mcp_server()` use this factory.
`test_mcp_connection()` connects, lists the tools and closes the provider
again; a failed `connect()` leaves its reason in the provider's
`last_error`. `connect_mcp_server()` keeps the provider in `_mcp_providers`
and registers it with the `ToolRegistry`; it is a no-op success for a
server that is already connected, records a failure's reason in
`_mcp_errors`, and closes a provider that failed to connect.

### When servers connect

Registered servers connect lazily. `_ensure_mcp_servers_connected()` (on
`MCPExpertsMixin`, guarded by an `asyncio.Lock`) connects every enabled
server that is not connected yet, and is awaited by `start_discussion`,
`generate_ai_turn`, `list_available_tools`, `_handle_list_experts` and
`_handle_consult_expert`. When everything is connected it costs one
`SELECT`. Before connecting it drops connections whose server was disabled,
or edited since it connected (`update_mcp_server` is sync, because the
desktop bridge calls it off the event loop, so it only marks the server in
`_mcp_stale`). A server that failed waits `MCP_RECONNECT_INTERVAL_SECONDS`
(`app_api/constants.py`) before the next attempt, so a broken command is not
relaunched every turn; an edit or a successful Test clears the wait.
`_disconnect_mcp_server()` closes the provider and calls
`ToolRegistry.unregister_provider()`, and is what `delete_mcp_server` and
`shutdown` use. `get_mcp_servers` rows carry `connected` and
`connection_error`, which the MCP panel shows.

In `--multi-user` (`app.multi_user`), `_mcp_server_refusal()` refuses every
transport but `http` outright (any other value launches a local command) and
runs the `require_public_host` SSRF guard on an HTTP server's URL;
`add_mcp_server` and `update_mcp_server` refuse the same transports
(`multi_user_policy`). That check gives the reason before a connection is
tried; the barrier is the client itself: an `MCPHTTPToolProvider` built for a
visitor runs the guard before every request and connects only to the
addresses it checked (`consensus/visitor_urls.py`, #185), so DNS rebinding
cannot reach an internal host.

---

## MCPToolProvider (stdio)

Defined in `mcp_client.py`. Implements the `ToolProvider` ABC for
communication with MCP server subprocesses.

### Construction

```python
provider = MCPToolProvider(
    name="my_server",
    command="python",
    args=["-m", "my_mcp_server"],
    env={"API_KEY": "secret"}
)
```

### Lifecycle

1. **`connect()`** — launches the subprocess, performs the MCP `initialize`
   handshake (protocol version `2024-11-05`), sends `initialized`
   notification, starts background read loop
2. **`list_tools()`** — sends `tools/list` JSON-RPC request, returns
   `ToolDefinition` objects
3. **`execute(tool_name, arguments, context, progress_callback)`** — sends
   `tools/call` request with optional `progressToken` in `_meta`, returns
   `ToolResult`
4. **`close()`** — terminates subprocess, cancels read loop, cleans up

### JSON-RPC 2.0 protocol

All communication uses newline-delimited JSON over stdin/stdout:

**Request:**
```json
{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
 "params": {"name": "my_tool", "arguments": {"query": "test"},
            "_meta": {"progressToken": "req-1"}}}
```

**Response:**
```json
{"jsonrpc": "2.0", "id": 1,
 "result": {"content": [{"type": "text", "text": "Result here"}]}}
```

**Progress notification (server → client):**
```json
{"jsonrpc": "2.0", "method": "notifications/progress",
 "params": {"progressToken": "req-1", "progress": 50, "total": 100}}
```

### Errors

Both providers log an unexpected failure of `tools/call` and return
`public_error(f"MCP tool {tool_name} failed", exc)` as an error
`ToolResult` — the exception class (and HTTP status), never its message,
which may carry a credentialed URL (#92). An HTTP server's failed connection
(`last_error`, shown in the MCP panel) and the expected faults of
`test_mcp_connection()` go through `mcp_http_client.connection_error_text`:
an `httpx` error is its HTTP status (`HTTP 401`), or its class name and a
pointer to the log, because its message may quote the server URL or a header
(#160), while a JSON-RPC error, a timeout and a dropped pipe keep their text.
A stdio server's `last_error` is the exception's own text, such as the missing
binary. Anything else in `test_mcp_connection()` goes through `public_error`.

### Internal mechanics

- **Read loop:** `_read_loop()` runs as an `asyncio.Task`, reading
  newline-delimited JSON from stdout and dispatching via `_handle_message()`
- **Response correlation:** Pending requests stored in
  `_pending: dict[int, asyncio.Future]`, keyed by request ID
- **Progress routing:** Progress callbacks stored in
  `_progress_callbacks: dict[str, Callable]`, keyed by progress token
- **Timeout:** Requests default to 30 seconds (`DEFAULT_TIMEOUT`), raised as
  `asyncio.TimeoutError`

---

## MCPHTTPToolProvider (Streamable HTTP)

Defined in `mcp_http_client.py`. Implements the `ToolProvider` ABC for
communication with remote MCP servers over HTTP POST with optional SSE
streaming responses.

### Construction

```python
provider = MCPHTTPToolProvider(
    name="remote_server",
    url="https://mcp.example.com/mcp",
    headers={"Authorization": "Bearer token123"}
)
```

### Lifecycle

1. **`connect()`** — creates an `httpx.AsyncClient`, sends `initialize`
   JSON-RPC request (protocol version `2025-03-26`), stores `Mcp-Session-Id`
   from response headers, sends `notifications/initialized`
2. **`list_tools()`** — sends `tools/list` request, returns `ToolDefinition`
   objects
3. **`execute(tool_name, arguments, context, progress_callback)`** — sends
   `tools/call` request, handles both JSON and SSE response formats, returns
   `ToolResult`
4. **`close()`** — sends HTTP DELETE for session termination (if session
   exists), closes the `httpx.AsyncClient`

### Response handling

The provider handles two response content types:
- **`application/json`** — direct JSON-RPC response
- **`text/event-stream`** — SSE stream parsed by `_parse_sse_response()`.
  Progress notifications in the stream are forwarded to the progress callback;
  the final response with the matching request ID is extracted and returned

### Retry logic

Transient errors (HTTP 5xx, 429, `ConnectError` / `ConnectTimeout`) are
retried with exponential backoff from `RETRY_BACKOFF_BASE` (1 s, then 2 s),
for at most `MAX_RETRIES` (3) attempts in all.

### Session management

The `Mcp-Session-Id` header from the server's response is stored and sent
with all subsequent requests. On `close()`, a DELETE request is sent to
terminate the session.

---

## Config File-Based MCP Servers

Defined in `mcp_config.py`. MCP server definitions can be loaded from
JSON or TOML config files at startup, removing the need to manually register
servers through the UI.

### Config file format

**JSON:**
```json
{
    "mcp_servers": [
        {
            "name": "biomedical",
            "description": "BioMedical literature search",
            "command": "uvx",
            "args": ["bmlibrarian"],
            "env": {"BM_API_KEY": "key"}
        },
        {
            "name": "remote-tools",
            "url": "https://mcp.example.com/mcp",
            "headers": {"Authorization": "Bearer token"}
        }
    ]
}
```

**TOML:**
```toml
[[mcp_servers]]
name = "biomedical"
command = "uvx"
args = ["bmlibrarian"]

[mcp_servers.env]
BM_API_KEY = "key"
```

### Search paths (in priority order)

1. `CONSENSUS_MCP_CONFIG` environment variable
2. `./mcp_servers.json` (current working directory)
3. `~/.consensus/mcp_servers.json`
4. `~/.consensus/mcp_servers.toml`
5. Platform data directory (e.g. `~/Library/Application Support/consensus/mcp_servers.json`)

Only the first file found is used. In `--multi-user` no file is loaded
(`ConsensusApp._load_mcp_config`): the file is the operator's, and a
visitor could read a server's headers and env from their session database.

### Transport detection

Entries with a `url` field are automatically detected as HTTP transport.
Entries with only a `command` field are detected as stdio transport.

### Merge behaviour

`load_and_merge_config(db)` compares config-file servers against existing
DB records by name:
- **New servers** (name not in DB) → inserted via `db.add_mcp_server()`
- **Changed servers** (name exists, fields differ) → updated via
  `db.update_mcp_server()`
- **Unchanged servers** → left alone

All fields are compared: `command`, `description`, `args`, `env`, `enabled`,
`transport`, `url`, `headers`.

### Integration

`ConsensusApp._load_mcp_config()` is called during `__init__()`, after
all tool providers are initialised. Failures are logged but do not prevent
startup.

---

## Expert Entities

Expert entities are a new entity type (`entity_type = 'expert'`) that wrap an
MCP tool as a consultable participant in discussions.

### Data model

**`mcp_servers` table:**
| Column | Type | Purpose |
|--------|------|---------|
| `id` | INTEGER PK | Auto-increment ID |
| `name` | TEXT UNIQUE | Display name |
| `description` | TEXT | Human-readable description |
| `command` | TEXT | Executable path for stdio (e.g. `python`, `node`) |
| `args` | TEXT (JSON) | Command-line arguments array (stdio) |
| `env` | TEXT (JSON) | Environment variables object (stdio) |
| `enabled` | INTEGER | Whether the server is active |
| `transport` | TEXT | `"stdio"` or `"http"` (default: `"stdio"`) |
| `url` | TEXT | Server endpoint URL (HTTP transport) |
| `headers` | TEXT (JSON) | HTTP headers object (HTTP transport) |

**`expert_definitions` table:**
| Column | Type | Purpose |
|--------|------|---------|
| `entity_id` | INTEGER UNIQUE FK | Links to `entities.id` |
| `mcp_server_id` | INTEGER FK | Links to `mcp_servers.id` |
| `tool_name` | TEXT | Which MCP tool to call |
| `description` | TEXT | Expert's speciality description |
| `default_arguments` | TEXT (JSON) | Default args merged with query |
| `query_param_name` | TEXT | Parameter name for the query (default: `query`) |
| `timeout_seconds` | INTEGER | Per-expert timeout (default: 300) |

### Creating an expert

1. Register an MCP server via the UI or API (`add_mcp_server`)
2. Test the connection (`test_mcp_connection`) to discover available tools
3. Create an entity with `entity_type = 'expert'`
4. Link the entity to an MCP tool via `save_expert_definition`

---

## The `consult_expert` Meta-Tool

Registered on the `"experts"` `PythonToolProvider` in
`ConsensusApp._init_builtin_tools()`, together with
`list_available_experts` (no arguments; lists each expert entity as
`ready` or `unavailable` with its description). `consult_expert` is the
tool that AI participants call to consult expert entities during turn
generation; `ConsensusApp.consult_expert(expert_name, query)` calls the same
handler directly.

### Schema

```json
{
    "type": "object",
    "properties": {
        "expert_name": {
            "type": "string",
            "description": "Name of the expert to consult"
        },
        "query": {
            "type": "string",
            "description": "The question or claim to present"
        }
    },
    "required": ["expert_name", "query"]
}
```

### Execution flow (`_handle_consult_expert`)

1. Looks up the expert entity by name (case-insensitive); an unknown name
   is an error result listing the available experts
2. Retrieves the expert's `expert_definition` from the database
3. Takes the connected provider for its MCP server from `_mcp_providers`;
   if there is none, returns an error result ("MCP server for … is not
   available")
4. Builds tool arguments: merges `default_arguments` with
   `{query_param_name: query}`
5. Calls `provider.execute()` with a progress callback, under
   `asyncio.wait_for(..., timeout_seconds)`; a timeout is an error result
6. Emits `tool_progress` events (forwarded to SSE clients)
7. On success, adds the expert's response as a message in the discussion
   (`role = "participant"`, `entity_id` = expert's entity ID)
8. Returns the provider's `ToolResult`

---

## Event Emitter

`ConsensusApp` includes a lightweight event emitter for real-time
notifications:

```python
# Register a handler
app.on("tool_progress", handler_fn)

# Emit an event
app.emit("tool_progress", {"progress": 50, "total": 100, "message": "..."})
```

Used by:
- `_handle_consult_expert()` — emits `tool_progress` during MCP tool execution
- `ask_user` and `install_python_package` — emit `user_input_request`
- `server/routes_misc.py` SSE endpoint — listens for `tool_progress` and
  `user_input_request` and forwards them to connected browsers
- `desktop/bridge.py` — forwards both via `evaluate_js`

---

## SSE Progress Endpoint

`GET /api/events` provides a Server-Sent Events stream:

```
event: tool_progress
data: {"progress": 50, "total": 100, "message": "Consulting PubMed expert..."}

: keepalive
```

Implementation in `server/routes_misc.py` (`handle_events`):
1. Creates an `asyncio.Queue` per connected client
2. Registers `tool_progress` and `user_input_request` handlers that push to
   that client's queue
3. Sends keepalive comments every `SSE_KEEPALIVE_SECONDS` (30)
4. In `--multi-user`, ends the stream with a `session_expired` event once
   its session is evicted (see [contracts.md](contracts.md))
5. Cleans up queue and handler on client disconnect

The frontend connects to this endpoint and displays a progress indicator
during expert consultations.

---

## Frontend UI

The frontend adds several UI elements for MCP expert management:

- **MCP Servers tab** — manage registered MCP server configurations (add,
  edit, test connection, delete)
- **Transport selector** — radio buttons toggle between stdio (command,
  args, env fields) and HTTP (URL, headers fields) in the add/edit dialog
- **Transport badges** — server list shows "stdio" or "HTTP" badge next
  to each server name
- **Expert entity rendering** — expert entities are visually distinguished
  in the participant sidebar and message feed
- **Progress indicator** — displays real-time progress during expert
  consultations (connected via SSE)
- **Expert messages** — expert responses appear as regular discussion
  messages with expert-specific styling

---

## Tests

Tests are in `tests/test_mcp_client.py`, `tests/test_mcp_integration.py`,
`tests/test_mcp_http_client.py`, `tests/test_mcp_config.py` and
`tests/test_db_mcp.py`:

- **Stdio unit tests:** Mock subprocess communication, test JSON-RPC message
  handling, connect/list_tools/execute/close lifecycle
- **Stdio integration tests:** Full MCP stdio JSON-RPC flow with a mock MCP
  server subprocess, testing the complete request-response cycle
- **HTTP client tests:** Mock `_send_request` to test tool listing, execution,
  error handling, progress callbacks, and session management
- **Config loader tests:** JSON and TOML parsing, HTTP transport detection,
  default value application, missing-field validation, merge logic (add vs
  update vs no-op)

---

[Next: MCP Server](14-mcp-server.md)
