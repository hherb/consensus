# Chapter 15: MCP Integration

MCP (Model Context Protocol) is a standard for connecting AI models to external tools and data sources. Consensus integrates with MCP in two ways: as a **client** (connecting to external MCP servers) and as a **server** (exposing its capabilities to external AI agents).

## Consensus as MCP Client

### Configuring MCP Servers

Navigate to the **Providers** tab and scroll to the **MCP Servers** section.

Click **"+ Add MCP Server"** and choose a transport:

#### Stdio Transport (Local Process)

For MCP servers that run as local processes:

| Field | Description | Example |
|-------|-------------|---------|
| **Name** | A friendly name | "File System Tools" |
| **Description** | What this server provides | "Access to local file system" |
| **Command** | The executable to run | `npx`, `python`, `uvx` |
| **Arguments (comma-separated)** | Command arguments | `-y, @modelcontextprotocol/server-filesystem, /path` |
| **Environment Variables** | KEY=VALUE pairs (one per line) | `HOME=/Users/me` |

#### HTTP Transport (Remote Server)

For MCP servers accessible over the network:

| Field | Description | Example |
|-------|-------------|---------|
| **Name** | A friendly name | "Remote Research Tools" |
| **Description** | What this server provides | "Academic paper search" |
| **Server URL** | The HTTP endpoint (Streamable HTTP) | `https://mcp.example.com/mcp` |
| **HTTP Headers** | KEY=VALUE pairs (one per line) | `Authorization=Bearer token123` |

Each server in the list has **Test**, **Enable**/**Disable**, **Edit** and **Delete** buttons. **Test** connects to the server and lists the tools it offers.

Enabled servers connect the first time something needs their tools: starting a discussion, an AI turn, opening the tool list in Profiles, or listing or consulting experts. Once connected, a server shows **Connected** in the list. If it fails to connect, the list shows the reason under it, and Consensus waits a minute before trying again; editing the server or a successful **Test** makes it try again at once. Disabling, editing or deleting a server closes its old connection.

> **On a shared (`--multi-user`) server:** servers that run a local command (stdio) are disabled, and an HTTP server must have a public address. See [Chapter 14](14_multi_user_and_auth.md).

### MCP Configuration Files

MCP servers can also be loaded from a configuration file at startup. Consensus checks these locations in order and uses **only the first file it finds**:

1. Path specified in the `CONSENSUS_MCP_CONFIG` environment variable
2. `./mcp_servers.json` in the current directory
3. `~/.consensus/mcp_servers.json`, then `~/.consensus/mcp_servers.toml`
4. `mcp_servers.json`, then `mcp_servers.toml`, in the platform data directory

A JSON file holds `{"mcp_servers": [ ... ]}`; a TOML file uses `[[mcp_servers]]` tables. Each entry needs a `name` and either a `command` (stdio, with optional `args` and `env`) or a `url` (HTTP, with optional `headers`); `description` and `enabled` are optional. Servers not yet in the database are added, and changed ones are updated. A shared (`--multi-user`) server does not load a configuration file.

### Expert Entities

Expert entities are a special integration of MCP. An expert is an AI entity backed by an MCP server — it has access to the server's tools and can be consulted during discussions.

**Creating an expert is not yet possible through the UI.** The entity Type dropdown offers only Human and AI, and no screen currently calls the expert-definition API. The capability is fully implemented server-side — an expert is an entity linked to one tool on a registered MCP server via `save_expert_definition(entity_id, mcp_server_id, tool_name, …)`, exposed on both the desktop bridge and the REST API — but for now you must call it directly rather than clicking through the app.

Once an expert exists, it appears in discussion state and can be consulted in two ways:
- AI participants can call `list_available_experts` to see which experts exist (each marked *ready* or *unavailable*) and `consult_expert` to ask one
- Human users can click the **"Consult Expert"** button in the chat

A consultation sends the query to the expert's MCP tool; a successful answer is added to the discussion as the expert's message. An expert is *unavailable* only while its MCP server is disabled or failing to connect.

## Consensus as MCP Server

The `consensus-mcp` entry point exposes Consensus as an MCP server over stdio, allowing external AI agents (like Claude Code) to drive discussions programmatically.

```bash
consensus-mcp
```

It uses the same database as the desktop app and single-user web mode (the platform data directory), and registers its own agent entity, **"Claude Code Agent"**, whose memories it stores.

### Available Tools

**Read-only tools:**

| Tool | Description |
|------|-------------|
| `list_discussions` | List discussions, optionally filtered by status |
| `read_discussion` | Get a full discussion transcript with messages and storyboard |
| `list_entities` | List saved entity profiles, optionally filtered by type |
| `list_documents` | List all documents in the library, with each one's extraction fidelity and notes |
| `read_document` | Read a document's full text or a specific section (prefixed with a warning if the extraction was degraded) |
| `search_discussions` | Semantic search across all past discussion messages |
| `search_memories` | Search an entity's persistent memories (default: the agent's own) |
| `search_documents` | Semantic search over all documents (hits from a degraded extraction are tagged) |
| `query_knowledge_graph` | Search or traverse the knowledge graph |

**Write tools:**

| Tool | Description |
|------|-------------|
| `store_memory` | Save a persistent memory for the agent |
| `delete_memory` | Delete a memory (own memories only) |
| `assert_knowledge` | Add a knowledge graph triple |
| `run_discussion` | Run a full automated discussion and return the conclusion |

The search tools need the embedding service configured in the Memory tab (see [Chapter 10](10_institutional_memory.md)); the list and read tools work without it.

### Arguments and Errors

- **Arguments are checked** against each tool's input schema before the tool runs: a missing required argument or a value of the wrong type is rejected with a message naming it. Numbers sent as strings (`"5"`) are accepted. An argument the tool does not have, a `limit` below 1 and a negative `max_rounds` or `cost_limit` are rejected. An explicit `null` for an optional argument counts as "not given", except for an id (`entity_id`, `entity_ids`, `moderator_id`): leave it out instead.
- **A tool that fails returns an error result** (`isError: true`, text starting `Error:`) rather than a protocol error, so the calling agent sees what went wrong. Unexpected failures name only the kind of error, never internal details such as file paths. An unknown tool name or malformed parameters are JSON-RPC errors.

### `run_discussion`

`run_discussion` takes a `topic` and optionally `entity_ids` (AI entities; if omitted, up to three are picked automatically), `moderator_id`, `max_rounds` (default 3) and `cost_limit` in USD (default 1.00); 0 lifts either limit. It runs the AI turns (for at most 10 minutes), concludes the discussion, and returns JSON with:

| Field | Meaning |
|-------|---------|
| `discussion_id`, `topic`, `participants` | What was run |
| `conclusion` | The moderator's final synthesis (empty if none was produced) |
| `conclusion_error` | Why the conclusion failed, if it did |
| `error` | Why the run stopped early (a failed turn, a timeout, …), if it did |
| `turn_errors` | Turns that failed and were skipped, as `"<name>: <error>"` |
| `stop_reason` | `max_rounds`, `cost_limit` or `method_complete` when the run ended normally |
| `total_messages`, `total_cost`, `rounds_completed` | Run statistics |

Check `error`, `turn_errors` and `conclusion_error` before relying on `conclusion`: the discussion is concluded even when the run stopped early.

### Using with Claude Code

Add the Consensus MCP server to your Claude Code configuration:

```json
{
  "mcpServers": {
    "consensus": {
      "command": "consensus-mcp",
      "args": []
    }
  }
}
```

Claude Code can then run discussions, search past conversations, and use the knowledge graph as part of its workflow.
