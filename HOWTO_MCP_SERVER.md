# How to Integrate Consensus via MCP Server

This guide walks you through connecting Consensus to an AI coding assistant
using the Model Context Protocol (MCP). We use **Claude Code in VS Code** as the
example, but the same approach works with any MCP-compatible client.

---

## What You Get

Once connected, your AI assistant gains access to 13 tools:

| Category | Tools |
|----------|-------|
| **Browse** | `list_discussions`, `read_discussion`, `list_entities`, `list_documents`, `read_document` |
| **Semantic search** | `search_discussions`, `search_memories`, `search_documents`, `query_knowledge_graph` |
| **Write** | `store_memory`, `delete_memory`, `assert_knowledge`, `run_discussion` |

Your assistant can search past discussions, recall entity memories, query the
knowledge graph, store its own persistent memories across sessions, and even
trigger full AI-moderated discussions programmatically.

---

## Prerequisites

1. **Consensus installed** with its entry point available on `$PATH`. From
   PyPI (the distribution is named `consensus-app`; the commands stay
   `consensus` and `consensus-mcp`):

   ```bash
   uv tool install consensus-app
   ```

   or from a source checkout (all features are default dependencies):

   ```bash
   cd /path/to/consensus
   uv pip install -e .
   ```

   Verify:

   ```bash
   which consensus-mcp
   # should print something like: /Users/you/.local/bin/consensus-mcp
   ```

2. **At least one AI entity configured** in Consensus (with a working provider
   and API key). The MCP server reuses your existing Consensus database — it
   needs configured entities to run discussions. It loads API keys from
   `~/.consensus/.env` at startup, like the app does.

3. **Ollama running** (optional, for semantic search). If Ollama is not
   available, the list/read tools still work — only the four semantic search
   tools fail, each with an error result (`Error: Embedding service
   unavailable: …`).

   ```bash
   ollama serve
   # Pull the embedding model Consensus uses by default
   # (configurable in the app's Settings tab):
   ollama pull nomic-embed-text-v2-moe
   ```

---

## Step 1: Verify the MCP Server Starts

Run it manually first to confirm everything works:

```bash
consensus-mcp
```

The server reads JSON-RPC from stdin and writes to stdout. It will sit waiting
for input — that is correct. Press `Ctrl-C` to exit.

If you see import errors, make sure Consensus is installed in the same Python
environment that `consensus-mcp` resolves to.

---

## Step 2: Configure Claude Code in VS Code

Claude Code discovers MCP servers from a JSON configuration file. You have two
options for where to place it:

### Option A: Project-level (recommended for team use)

Create `.mcp.json` in your project root:

```json
{
  "mcpServers": {
    "consensus": {
      "command": "consensus-mcp"
    }
  }
}
```

This file can be committed to version control so every team member gets the
integration automatically.

### Option B: User-level (available in all projects)

Register the server once for your user with the Claude Code CLI:

```bash
claude mcp add --scope user consensus -- consensus-mcp
```

### Using an absolute path

If `consensus-mcp` is not on your `$PATH` (e.g. it lives inside a virtual
environment), use the full path:

```json
{
  "mcpServers": {
    "consensus": {
      "command": "/Users/you/.local/bin/consensus-mcp"
    }
  }
}
```

### Using uv to run directly from the source tree

If you prefer not to install globally, you can invoke via `uv run`:

```json
{
  "mcpServers": {
    "consensus": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/consensus", "consensus-mcp"]
    }
  }
}
```

---

## Step 3: Restart Claude Code

After saving the configuration, restart the Claude Code extension:

1. Open the VS Code Command Palette (`Cmd+Shift+P`)
2. Type **"Claude Code: Restart"** and select it

Claude Code will launch the `consensus-mcp` process in the background.

---

## Step 4: Verify the Connection

Ask Claude Code something that would exercise the tools:

> "List my recent Consensus discussions."

Claude should call the `list_discussions` tool and return results from your
Consensus database. If it does not recognise the tools, check that:

- The config file path is correct
- `consensus-mcp` is executable and on the right `$PATH`
- You restarted Claude Code after editing the config

---

## Step 5: Using the Tools

Here are practical examples of what you can ask once connected:

### Browsing discussions

> "Show me the last 5 concluded discussions."

> "Read the full transcript of discussion 12."

### Searching by meaning

> "Search my discussions for anything related to database migration patterns."

> "What does the knowledge graph say about 'error handling'?"

### Using persistent memory

> "Remember that this project uses PostgreSQL 16 in production."

This stores a memory under the "Claude Code Agent" entity — it persists
across sessions.

> "What do you remember about this project's infrastructure?"

This searches the agent's stored memories semantically.

### Running a discussion

> "Run a Consensus discussion about whether we should migrate from REST to
> GraphQL. Use entities 2, 5, and 7."

This creates a real discussion in Consensus with your configured AI entities,
runs it to conclusion, and returns the synthesis. It defaults to 3 rounds
(`max_rounds`) and a $1.00 cost limit (`cost_limit`), and the turn loop is
cut off after 10 minutes. With no `entity_ids` it picks the first three AI
entities (never the "Claude Code Agent" entity). Human entities are
rejected.

The result is JSON. Before trusting its `conclusion`, check `turn_errors`
(turns that were skipped), `error` (why the run stopped early; empty when it
finished) and `conclusion_error` (a failed synthesis). `stop_reason` says
how a finished run ended (`max_rounds`, `cost_limit` or `method_complete`).

### Querying documents

> "Search my Consensus documents for information about authentication flows."

> "List all documents in the Consensus library."

---

## Data Location

The MCP server reads from and writes to your existing Consensus database:

| Platform | Path |
|----------|------|
| macOS | `~/Library/Application Support/consensus/consensus.db` |
| Linux | `~/.local/share/consensus/consensus.db` |
| Windows | `%APPDATA%/consensus/consensus.db` |

On Linux, `$XDG_DATA_HOME/consensus/` is used when `XDG_DATA_HOME` is set.

This is the same database used by the Consensus desktop and web apps. Any
discussions, entities, memories, or documents you have there are immediately
accessible via the MCP server.

---

## Troubleshooting

### "Tool not found" or tools not appearing

- Verify `consensus-mcp` runs without errors: `consensus-mcp < /dev/null`
- Check your config JSON is valid (no trailing commas)
- Restart Claude Code after config changes

### A tool call comes back as an error

A call the server rejects is an MCP result with `isError: true` and text
starting with `Error:`, such as a missing record or an argument that does
not match the tool's schema (`discussion_id must be an integer`). Numeric
strings such as `"5"` are accepted where a number is expected. An argument
the tool does not declare, a `null` id (omit it instead), a `limit` below 1
and a negative `max_rounds` or `cost_limit` are rejected too. An unknown tool
name is a JSON-RPC error. An unexpected fault names only the exception class,
followed by "(details in the application log)": for `consensus-mcp` that is
its stderr output, which holds the full traceback, not `consensus.log`.

### Semantic search returns errors

- Ensure Ollama is running: `curl http://localhost:11434/api/tags`
- Pull the embedding model: `ollama pull nomic-embed-text-v2-moe`
- The five list/read tools work without Ollama — only the four search tools
  require it

### "Need at least 2 AI entities configured"

When you name no `entity_ids`, `run_discussion` needs at least two AI
entities (besides the "Claude Code Agent" entity) with a configured provider
and API key. Open Consensus (desktop or web) and set up your entities
first.

### Permission or path errors

- The MCP server needs read/write access to the database directory
- If using a virtualenv, make sure the `command` in your config resolves to the
  correct environment

### Checking logs

The MCP server logs to stderr. To see its output, run it manually with input
piped in:

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}' | consensus-mcp
```

You should see a JSON response with server capabilities printed to stdout.

---

## Security Notes

- **Memory isolation**: The agent can only delete its own memories, never those
  of other entities. This is hardcoded and enforced at both the application and
  database layers.
- **Cost limits**: `run_discussion` defaults to a $1.00 cost cap and a
  10-minute turn loop. Set `cost_limit` explicitly if you need more; 0 means
  no cost cap (and `max_rounds` 0 no round cap).
- **No credentials stored**: The MCP server does not store API keys — it
  uses the providers already configured in your Consensus database, which
  reference environment variables (or `~/.consensus/.env`), not raw keys.
- **Read/write scope**: The server has full read access to your Consensus data
  and can create memories, knowledge triples, and discussions. It cannot delete
  discussions, modify entities, or change provider configurations.
