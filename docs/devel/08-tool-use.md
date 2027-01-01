# 8. Tool Use Architecture

[Back to index](programmer-manual.md) | [Previous: API Reference](07-api-reference.md) | [Next: Prompts, Providers, and Security](09-prompts-providers-security.md)

---

Consensus supports **pluggable tool use** during AI turn generation. When an
AI entity has tools assigned, the moderator's generation loop allows the LLM
to call tools iteratively before producing its final text response.

## Overview

```
ConsensusApp
    |
    +-- ToolRegistry (tools.py)
    |     |
    |     +-- PythonToolProvider ("builtin")
    |     |     |
    |     |     +-- web_search, fetch_webpage (tools_builtin.py)
    |     |
    |     +-- PythonToolProvider ("experts")  [registered in app.py]
    |     |     |
    |     |     +-- consult_expert, list_available_experts
    |     |           (handlers in app_api/mcp_experts.py)
    |     |
    |     +-- PythonToolProvider ("interactive")
    |     |     |
    |     |     +-- ask_user (tools_ask_user.py)
    |     |
    |     +-- PythonToolProvider ("documents")  [tools_document/]
    |     |     |
    |     |     +-- doc_add, doc_list, doc_get_length, doc_get_text
    |     |     +-- doc_get_sections, doc_get_chapter, doc_ask, doc_summary
    |     |
    |     +-- PythonToolProvider ("images")     [tools_image/]
    |     |     |
    |     |     +-- describe_image, list_images, add_image_url
    |     |
    |     +-- PythonToolProvider ("python_exec")  [tools_python/]
    |     |     |
    |     |     +-- execute_python (tools_python/execution.py → sandbox_worker.py subprocess)
    |     |     +-- install_python_package (tools_python/install.py, user-approval flow)
    |     |
    |     +-- PythonToolProvider ("memory")     [tools_memory/]
    |     |     |
    |     |     +-- memory_store, memory_recall, memory_forget
    |     |     +-- discussion_search
    |     |     +-- kg_assert, kg_query
    |     |
    |     +-- MCPToolProvider (mcp_client.py)   [stdio MCP servers]
    |     |     |
    |     |     +-- Tools discovered dynamically via MCP tools/list
    |     |
    |     +-- MCPHTTPToolProvider (mcp_http_client.py)  [HTTP MCP servers]
    |           |
    |           +-- Tools discovered dynamically via MCP tools/list
    |
    +-- Moderator (moderator/)
          |
          +-- generate_turn() tool execution loop
          |     |
          |     +-- AIClient.complete_with_tools()
          |     +-- ToolRegistry.execute()
          |
          +-- _build_multimodal_context()
                Injects discussion images as base64 content blocks
                for vision-capable models
```

The four packaged providers (memory, documents, images, python_exec) are
loaded through `ConsensusApp._load_tool_package()`; see
[Tool packages that fail to load](#tool-packages-that-fail-to-load).

## Core Concepts

### ToolDefinition

Schema wrapper for a tool in OpenAI function-calling format:

| Field | Type | Purpose |
|-------|------|---------|
| `name` | `str` | Unique tool identifier |
| `description` | `str` | Human-readable description (sent to LLM) |
| `parameters` | `dict` | JSON Schema for the tool's arguments |
| `provider_name` | `str` | Which provider offers this tool |

`to_openai_schema()` converts to the format expected by the OpenAI API:
```python
{
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Search the web...",
        "parameters": { ... }
    }
}
```

### ToolResult

Returned from tool execution:
- `content` -- the result text
- `is_error` -- whether execution failed
- `metadata` -- optional dict (e.g. search engine used)

When a handler raises, the provider and the registry log the full exception
but return only `error_text.public_error("Tool <name> failed", exc)` —
the summary plus the exception class (and the HTTP status for an
`httpx.HTTPStatusError`), never its message, which may hold a credentialed
URL or a file path (#92). Errors a handler words itself (validation
messages, `FetchError`, typed `DocumentError`s with their hint) keep their
text. Follow the same rule in a new handler's catch-all.

### ToolCallRecord

Persistent record of a single tool invocation:
- `tool_name` -- which tool was called
- `arguments` -- dict of arguments
- `result` -- the result text
- `is_error` -- error flag
- `latency_ms` -- execution time

Serialised to JSON (`to_dict()` / `from_dict()`) and stored in
`messages.tool_calls_json`.

### ToolContext

Execution context passed to tool handlers:
- `caller_entity_id` -- who is calling the tool
- `discussion_id` -- which discussion
- `access_mode` -- `private`, `shared`, or `moderator_only`

---

## ToolProvider (Abstract Base Class)

All tool providers implement:

```python
class ToolProvider(ABC):
    name: str

    async def list_tools(self) -> list[ToolDefinition]: ...
    async def execute(self, tool_name, arguments, context,
                      progress_callback=None) -> ToolResult: ...
    async def close(self): ...  # optional cleanup
```

The `progress_callback` parameter (added for MCP progress support) has the
signature `callback(progress: int, total: int, message: str)`. It is used by
`MCPToolProvider` to forward progress notifications from MCP servers. Python
tool providers can ignore it.

### PythonToolProvider

Wraps in-process Python callables (sync or async):

```python
provider = PythonToolProvider("my_tools")
provider.register(
    ToolDefinition(name="my_tool", ...),
    my_handler_fn,
)
```

`register()` stamps the provider's name into the definition's
`provider_name`.

Handlers receive `(arguments: dict, context: ToolContext)` and return either a
`ToolResult` or a plain string (auto-wrapped).

### MCPToolProvider (stdio)

Communicates with local MCP servers via JSON-RPC 2.0 over stdin/stdout
subprocesses. Defined in `mcp_client.py`.

```python
provider = MCPToolProvider(
    name="my_mcp_server",
    command="python",
    args=["-m", "my_mcp_server"],
    env={"API_KEY": "..."}
)
await provider.connect()  # launches subprocess, performs MCP handshake
tools = await provider.list_tools()  # calls tools/list
result = await provider.execute("my_tool", {"arg": "val"}, context, progress_callback)
await provider.close()  # terminates subprocess
```

**Key design:**
- Subprocess lifecycle: `connect()` launches the process, performs an
  `initialize` handshake (MCP protocol version `2024-11-05`), and starts a
  background read loop for incoming JSON-RPC messages
- Request/response correlation via sequential integer IDs
- Progress notifications tied to requests via `progressToken` in `_meta`
- Default timeout: 30 seconds per request (configurable)
- `close()` terminates the subprocess and cleans up resources

### MCPHTTPToolProvider (Streamable HTTP)

Communicates with remote MCP servers via JSON-RPC 2.0 over HTTP POST with
optional SSE streaming responses. Defined in `mcp_http_client.py`.

```python
provider = MCPHTTPToolProvider(
    name="remote_server",
    url="https://mcp.example.com/mcp",
    headers={"Authorization": "Bearer token"}
)
await provider.connect()  # HTTP initialize + session setup
tools = await provider.list_tools()  # calls tools/list
result = await provider.execute("my_tool", {"arg": "val"}, context, progress_callback)
await provider.close()  # session termination + client cleanup
```

**Key design:**
- Session management via `Mcp-Session-Id` header
- Handles both JSON and SSE response content types
- Retry with exponential backoff for 5xx, 429, and connection errors
- Progress notifications extracted from SSE stream events

For full details, see [MCP Expert Plugins](13-mcp-expert-plugins.md).

---

## ToolRegistry

Central aggregation point with access control:

```python
registry = ToolRegistry(db)
registry.register_provider(provider)
```

### Key methods

| Method | Purpose |
|--------|---------|
| `register_provider(provider)` | Add a tool provider |
| `list_all_tools()` | Return all tools from all providers |
| `get_tools_for_entity(entity_id, discussion_id, moderator_id)` | Get tools available to an entity (checks assignments, overrides, shared tools) |
| `execute(tool_name, arguments, caller_entity_id, discussion_id, moderator_id)` | Execute a tool with access control and timeout |

### Access control model

Tools are assigned to entities with one of three access modes:

| Mode | Behaviour |
|------|-----------|
| `private` | Only the assigned entity can use the tool |
| `shared` | All entities in the discussion can use the tool |
| `moderator_only` | Only the moderator can use the tool |

Access is checked during `get_tools_for_entity()`:
1. Entity's own assigned tools (enabled)
2. Shared tools from other entities in the discussion
3. Discussion-level overrides (can disable a tool for a specific discussion)
4. Moderator-only tools restricted to moderator entity

### Safety limits

- **Execution timeout:** 30 seconds per tool call (`TOOL_EXECUTION_TIMEOUT`)
- **Interactive tools bypass:** Tools listed in `INTERACTIVE_TOOL_NAMES`
  (`ask_user`, `install_python_package`) are exempt from the 30-second timeout
  and manage their own timeout internally (5 minutes for `ask_user`)
- **Self-timed tools bypass:** Tools in `SELF_TIMED_TOOL_NAMES`
  (`execute_python`, `doc_add`, `doc_ask`, `doc_summary`) enforce their own
  limit instead; `doc_add` stops after `DOC_ADD_DEADLINE` (180 s), because its
  summary call alone may take `LLM_TIMEOUT`, and stores nothing then (#102)
- **Iteration cap:** Maximum 5 tool call rounds per turn (`MAX_TOOL_ITERATIONS`)
- On the final iteration, tool definitions are removed from the API call to
  force the LLM to produce a text response

---

## Built-in Web Search Tools

Defined in `tools_builtin.py`. Created via `create_web_search_provider()`,
which registers two tools on the `"builtin"` provider:

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `web_search` | Search the web | `query: str`, `num_results?: int` |
| `fetch_webpage` | Fetch a URL and return its readable text (extracted with `trafilatura`) | `url: str`, `max_chars?: int` (default `WEB_FETCH_MAX_CHARS`, 8000) |

`fetch_webpage` goes through `http_fetch.fetch_capped` with
`guard=require_public_host` and `deadline=TOOL_FETCH_DEADLINE`, like the
image and document URL fetches (see [Image Tools → Security](#security)).

### Search engines

1. **Brave Search** (primary) -- requires `BRAVE_SEARCH_API_KEY` environment
   variable. Uses the Brave Search API with `X-Subscription-Token` header.
2. **DuckDuckGo** (fallback) -- no API key required. Parses DuckDuckGo HTML
   search results.

### `web_search` schema

```json
{
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The search query"
        },
        "num_results": {
            "type": "integer",
            "description": "Number of results (1-10)",
            "default": 5
        }
    },
    "required": ["query"]
}
```

### How it works

1. `ConsensusApp._init_builtin_tools()` calls `create_web_search_provider()`
2. The provider is registered with the `ToolRegistry`
3. Users assign `web_search` / `fetch_webpage` to entities via the Profiles tab
4. During `generate_turn()`, the LLM can call `web_search` to look up
   information, then `fetch_webpage` to read a result in full
5. Results are formatted and fed back into the context
6. The LLM produces its final response incorporating the search results

---

## Tool Execution Flow

During `Moderator.generate_turn(entity)`:

```
1. Get available tools for entity
   registry.get_tools_for_entity(entity_id, discussion_id, moderator_id)
       |
       v
2. Convert to OpenAI tool schemas
   [tool.to_openai_schema() for tool in tools]
       |
       v
3. Call LLM with tools
   client.complete_with_tools(messages, model, tools=schemas, ...)
       |
       v
4. Check response
   If finish_reason == "tool_calls":
       |
       +-- For each tool_call in response:
       |     |
       |     +-- Parse function name + arguments
       |     +-- registry.execute(name, args, entity_id, ...)
       |     +-- Record ToolCallRecord (name, args, result, latency)
       |     +-- Append tool result message to context
       |
       +-- Loop back to step 3 (up to MAX_TOOL_ITERATIONS)
       |
   If finish_reason != "tool_calls" or final iteration:
       |
       +-- Extract text content
       +-- Return AIResponse with all tool_calls records
```

---

## Database Tables

Tool data is stored in three tables:
- `tool_providers` -- registered providers (name, type, config)
- `entity_tools` -- tool-to-entity assignments with access mode
- `discussion_tool_overrides` -- per-discussion enable/disable overrides

See [Database](05-database.md) for full schema.

---

## Institutional Memory Tools

Defined in the `tools_memory/` package (`constants`, `embedding`, `schemas`,
`handlers` for personal memory and discussion search, `handlers_kg` for the
knowledge graph, `provider`). Created via `create_memory_provider(db)` and
registered in `ConsensusApp._init_memory_tools()`, which needs `sqlite-vec`
(a default dependency) to import; it needs an Ollama embedding service at
runtime.

### Architecture

```
ConsensusApp._init_memory_tools()
    |
    +-- create_memory_provider(db)
          |
          +-- EmbeddingClient (async httpx to Ollama /api/embeddings)
          +-- 6 tool handlers (memory_store, memory_recall, memory_forget,
          |                     discussion_search, kg_assert, kg_query)
          +-- PythonToolProvider("memory")
```

### Tools

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `memory_store` | Store an observation/position to entity's long-term memory | `content: str` |
| `memory_recall` | Semantic search over entity's personal memories | `query: str`, `limit?: int` |
| `memory_forget` | Delete a specific memory by ID | `memory_id: str` |
| `discussion_search` | Semantic search across all past discussion messages | `query: str`, `limit?: int`, `topic_filter?: str` |
| `kg_assert` | Assert a knowledge triple (subject→relation→object) | `subject: str`, `relation: str`, `object: str`, `description?: str` |
| `kg_query` | Query the knowledge graph | `query: str`, `mode?: "search"\|"neighbors"` |

### How models use memory

Memory tools are **not prompted by the system at invocation time** — they are
presented to the LLM as standard OpenAI function definitions via
`complete_with_tools()`. The LLM autonomously decides when to call them based
on the tool descriptions and conversation context.

However, the **default prompt templates** actively encourage memory use. The
AI Participant system prompt instructs models to:
- Use `memory_recall` and `discussion_search` before responding
- Use `memory_store` to save key insights after contributing
- Use `kg_assert` to record conceptual relationships
- Use `kg_query` to check established knowledge

The AI Moderator system prompt similarly encourages memory use for synthesis
and cross-discussion context.

### Embedding pipeline

- **Backend:** Ollama HTTP API (`/api/embeddings`)
- **Default model:** `nomic-embed-text-v2-moe:latest`
- **Configurable:** Endpoint and model are stored in the `memory_config` DB
  table and editable via the Settings tab in the UI
- **Embedding storage:** Binary blobs in `entity_memory_embeddings`,
  `message_embeddings`, and `kg_node_embeddings` tables
- **Similarity search:** Cosine similarity over packed float vectors
- **Lazy indexing:** Past discussion messages are embedded on first
  `discussion_search` call by `handlers.ensure_discussion_indexed()` — the
  one lazy-indexing entry point, also used by the semantic context strategy —
  as a background task started with `background.spawn_background()` and
  keyed by `dbkey.scoped_key(db, id)`, so `--multi-user` sessions never
  share bookkeeping

### Graceful degradation

If the embedding service is unreachable:
- Tool handlers return `ToolResult(is_error=True)` with an informative message.
  `EmbeddingClient.embed()` raises `MemoryUnavailableError` (a
  `PublicMessageError`), worded from the redacted endpoint and the exception
  class ("Cannot connect to embedding service at … (ConnectError)"), never
  the raw exception text
- The entity's turn continues without memory access
- The discussion never crashes due to memory unavailability

### Entity scoping

`memory_store`, `memory_recall`, and `memory_forget` are automatically scoped
to the calling entity via `ToolContext.caller_entity_id`. An entity can only
access its own memories — no cross-entity memory leakage.

---

## Document RAG Tools

Defined in the `tools_document/` package (`provider.py` assembles the
metadata/navigation handlers in `handlers.py` and the `doc_ask` /
`doc_summary` RAG handlers in `handlers_rag.py` with the schemas in
`schemas.py`; parse failures are typed in `errors.py`). Created via
`create_document_provider(db, app)`
and registered in `ConsensusApp._init_document_tools()`, which needs
`sqlite-vec` to import. Its dependencies (`sqlite-vec`, `pdfplumber`,
`trafilatura`) install by default. It imports `tools_memory`, so a broken
memory package lists both as failed to load.

### Architecture

```
ConsensusApp._init_document_tools()
    |
    +-- create_document_provider(db, app)
          |
          +-- EmbeddingClient (via app's configured embedding service)
          +-- 8 tool handlers
          +-- PythonToolProvider("documents")
```

### Tools

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `doc_add` | Add a document from a URL or from inline text | `url?: str`, `text?: str`, `title?: str`, `filename?: str` |
| `doc_list` | List discussion documents, or search the whole library | `full_library?: bool`, `query?: str` |
| `doc_get_length` | Get character count of a document | `document_id: int` |
| `doc_get_text` | Get a slice of document text by character range | `document_id: int`, `from_char: int`, `to_char: int` |
| `doc_get_sections` | Get section headers with character offsets | `document_id: int` |
| `doc_get_chapter` | Get a named section's text, including all of its subsections | `document_id: int`, `header: str` |
| `doc_ask` | RAG-based Q&A over a document's chunks | `document_id: int`, `question: str` |
| `doc_summary` | Map-reduce summarization of a document or range | `document_id: int`, `from_char?: int`, `to_char?: int` |

These names come from `consensus/tools_document/schemas.py`; `to_char` accepts
`-1` for "end of document". `doc_list` ignores `query` unless `full_library`
is true. Ranges are validated by `validation.resolve_range()`: a negative
offset other than `-1`, a start past the end, or a start at or after the end
returns an error rather than the empty slice `markdown[500:100]` used to
produce.

`doc_ask` applies `MIN_SIMILARITY_THRESHOLD` (`constants.py`) to the ranked
chunks: nothing scoring above it is reported as "no relevant passage" rather
than answered from a low-relevance match. It also distinguishes that case
from a re-index requirement — chunks embedded with a since-changed embedding
model are detected by a dimension mismatch and reported as needing
re-indexing, and when only *some* chunks mismatch the answer still comes
back, carrying an `incomplete_retrieval` note so a partial document is not
mistaken for the whole one.

When the background embedding pass itself has failed, `doc_ask` surfaces the
embedder's own error message and posts a notice to the discussion transcript
— **once per failure streak, not once per document lifetime**: the marker is
evicted on both healthy paths, so a document that fails, recovers and fails
again is announced again. It also schedules a fresh indexing attempt at most
every `INDEXING_RETRY_INTERVAL`, so a transient embedder outage repairs
itself without the user re-adding the document.

`doc_add` is self-timed: the whole call (fetch, parse, summary) runs under
`DOC_ADD_DEADLINE` (180 s), with the URL fetch itself bounded by
`TOOL_FETCH_DEADLINE`. Storage never awaits, so a call cut off before it
stores leaves nothing behind; once stored, a document is not cancelled.
Parsing runs in `asyncio.to_thread`, so a large PDF does not stall the
event loop.

A degraded extraction (HTML read by stripping its tags, or text that is not
valid UTF-8 and so lost characters, #193) is recorded on the document
(`fidelity` = `degraded` plus `parse_notes`, migration 017) and shown on
every read: `doc_list` prints it under the entry, `doc_ask` and
`doc_summary` return it as `extraction_warning`, and `doc_get_text` /
`doc_get_chapter` prefix it to the text (`handlers_rag._extraction_warning`
is the one wording; the Documents panel copies it in
`static/documents.js`). A scanned PDF or binary content raises a
`DocumentParseError` naming the remedy instead of storing garbage. Contract
detail: HANDOVER.md, "Document failure visibility".

### Document ingestion pipeline

1. Content is fetched (URL, via `fetch_capped`, capped at
   `MAX_DOCUMENT_BYTES` while streaming) or received (upload/paste)
2. Text is extracted: `trafilatura` for HTML, `pdfplumber` for PDF, raw for text
3. Text is chunked into overlapping segments (`DEFAULT_CHUNK_SIZE` 500 chars,
   `DEFAULT_CHUNK_OVERLAP` 100, in `tools_document/constants.py`; the size is a
   target, not a bound — a longer paragraph is emitted whole)
4. Chunks are embedded via the configured embedding service
5. Embeddings are stored in `document_chunk_embeddings` for RAG retrieval
6. `doc_ask` performs similarity search, retrieves top-k chunks, and sends them
   to the LLM with the user's question

---

## Image Tools

Defined in the `tools_image/` package (`constants`, `storage`, `fetch`,
`vision`, `schemas`, `handlers`, `provider`). Created via
`create_image_provider(db, app)` and registered in
`ConsensusApp._init_image_tools()`. Pillow (a default dependency) is used for
image dimension detection and resizing; without it images are stored as-is.

### Tools

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `describe_image` | Get a detailed description of an image using a vision-capable model | `image_id: int`, `question?: str` |
| `list_images` | List all images attached to the current discussion | *(none)* |
| `add_image_url` | Add an image from a URL to the discussion | `url: str`, `title?: str` |

### Vision model detection

`is_vision_capable(model, pricing_cache, base_url)` first asks the
OpenRouter-backed pricing cache whether the model accepts image input, and
falls back to matching the name against known patterns (GPT-4o, Claude 3,
Gemini, LLaVA, Pixtral, Qwen-VL, etc.) when the model is unknown. This determines
whether the moderator injects images as multimodal content blocks or whether
the `describe_image` tool should be used instead.

### Multimodal context

When a discussion has attached images and the current entity's model is
vision-capable, `Moderator._build_multimodal_context()` injects images as
base64 `image_url` content blocks in the message context. Only PNG, JPEG,
GIF and WebP are sent (`VISION_IMAGE_TYPES`); an SVG is listed by title but
never sent, because providers reject it and would fail the whole turn. Non-vision models
can use the `describe_image` tool to get a text description: it uses the
caller's model if vision-capable, else the moderator's if that one is, else
still tries the caller's (capability detection can miss a model); SVGs are
refused.

### Security

- **Path traversal protection:** `_safe_image_path()` validates that resolved
  paths stay within the images directory using `os.path.realpath()`
- **SSRF protection:** `http_fetch.require_public_host()` refuses any host
  with an address that is not public (private, loopback, link-local,
  reserved, CGNAT, multicast, and IPv4 hidden in NAT64 or IPv4-compatible
  IPv6); a host with several records is refused if any one is internal. It
  runs on **every request, redirect hops included**, as an httpx request
  hook, and guards document and `fetch_webpage` fetches too, in every mode
  (#98). The guard returns the addresses it checked and the connection is
  pinned to them (`consensus/http_pinning.py`), so a DNS answer that changes
  after the check (rebinding) is never connected to; TLS still verifies the
  hostname. When an environment or system proxy is set for any scheme, the
  stock transport is kept and the proxy resolves the name (#102)
- **Retry and size cap:** URL fetches go through the shared
  `consensus/http_fetch.py` (`fetch_capped`, also used by document
  ingestion and `fetch_webpage`). Timeouts, transport errors, DNS failures,
  408/425/429 and 5xx other than 501/505 are retried with backoff, waiting
  at least what a `Retry-After` header asks (a wait past
  `FETCH_MAX_RETRY_AFTER` or the deadline gives up at once); any
  other non-2xx is permanent; the body is capped while it streams. Tool
  calls pass `deadline=TOOL_FETCH_DEADLINE`, so the fetch's own error
  arrives before the generic tool timeout. URLs in its messages and logs
  are passed through `redact_url()`
- **Content validation:** raster bytes Pillow cannot decode are refused at
  ingestion rather than stored (a response without Content-Type is assumed
  PNG and must prove it)
- **Serving:** `/api/images/file/<id>` sends `IMAGE_SERVE_CSP`
  (`default-src 'none'; style-src 'unsafe-inline'; sandbox`), so an SVG
  opened directly cannot run script in the app's origin (#99)
- **Size limits:** 20 MB maximum for both uploads and URL fetches
- **MIME validation:** Only PNG, JPEG, GIF, WebP, SVG accepted
- **Auto-resize:** Images larger than 2048px in either dimension are
  thumbnailed down and re-encoded in their own format (requires Pillow)
- **Failures are errors:** a failed vision call returns an error result and is
  never cached as the image's description

---

## Interactive User Input Tool (ask_user)

Defined in `tools_ask_user.py`. Created via `create_ask_user_provider(app)` and
registered in `ConsensusApp._init_interactive_tools()`. No optional dependencies
required.

### Architecture

```
ConsensusApp._init_interactive_tools()
    |
    +-- create_ask_user_provider(app)
          |
          +-- ask_user handler (async, Future-based blocking)
          +-- PythonToolProvider("interactive")
```

### How it works

1. AI calls `ask_user(question="...", context="...")`
2. Handler creates an `asyncio.Future`, stores it in `app._pending_user_inputs`
3. Handler emits `"user_input_request"` event with `{request_id, entity_name, question, context}`
4. Event reaches frontend via SSE (web) or `evaluate_js` (desktop)
5. Frontend removes the typing indicator and renders an inline input bubble
6. User types an answer and clicks Submit
7. Frontend calls `api.submitUserInput(requestId, content)`
8. Backend resolves the Future with the user's answer
9. Handler returns `ToolResult(content=answer)` — the moderator's tool loop continues

### Timeout and cancellation

- **Timeout:** 5 minutes (`ASK_USER_TIMEOUT = 300`). If exceeded, returns an error ToolResult.
- **Cancellation:** `app._cancel_pending_user_inputs()` cancels all pending futures.
  Called automatically when discussions are paused or concluded.
- **Reconnection:** `get_state()` includes `pending_user_input` data so the frontend
  can re-render the input bubble after a page reload.

### Interactive tool timeout bypass

The `ask_user` tool is listed in `INTERACTIVE_TOOL_NAMES` (in `tools.py`).
`ToolRegistry.execute()` checks this set and skips `asyncio.wait_for()` for
these tools, allowing them to manage their own timeout internally.

### Frontend components

- **`ask-user.js`** — handles `user_input_request` events, renders the input bubble,
  submits responses via `api.submitUserInput()`
- **`app.js`** — wires `onUserInputRequest` for both pywebview and SSE modes
- **`api.js`** — `submitUserInput()` method on both `DesktopAPI` and `WebAPI`
- **`style.css`** — `.user-input-request` styles with dashed border and subtle pulse animation

### Schema

```json
{
    "type": "object",
    "properties": {
        "question": {
            "type": "string",
            "description": "The question or request to present to the human user"
        },
        "context": {
            "type": "string",
            "description": "Optional additional context explaining why the input is needed"
        }
    },
    "required": ["question"]
}
```

### Backend endpoints

| Mode | Method | Details |
|------|--------|---------|
| Desktop | `window.pywebview.api.submit_user_input(request_id, content)` | Direct bridge call |
| Web | `POST /api/submit_user_input` `{request_id, content}` | Via dispatch table |

### Event flow

| Event | Desktop | Web |
|-------|---------|-----|
| `user_input_request` | `DesktopBridge._push_user_input_request()` → `evaluate_js("onUserInputRequest(...)")` | SSE `event: user_input_request` |

---

## Sandboxed Python Code Execution

Defined in the `tools_python/` package (`constants`, `schemas`, `environment`,
`process`, `read_paths`, `bubblewrap`, `execution`, `result`, `install`,
`provider`) and `sandbox_worker.py`. Created via
`create_python_provider(app)` and registered in
`ConsensusApp._init_python_tools()`. No optional dependencies required — uses
only Python stdlib.

### Architecture

```
ConsensusApp._init_python_tools()
    |
    +-- create_python_provider(app)
          |
          +-- execute_python handler (async, subprocess-based)
          +-- install_python_package handler (async, Future-based approval)
          +-- PythonToolProvider("python_exec")
                    |
                    +-- sandbox_worker.py (standalone subprocess)
                          |
                          +-- RLIMIT_AS (70% free RAM)
                          +-- RLIMIT_CPU (70% of cores × 30s)
                          +-- restricted builtins
                          +-- whitelisted import hook
                          +-- sandboxed open() + patched io.open
                          +-- REPL-like last-expression capture
```

### Security layers

| Layer | Mechanism | Scope |
|-------|-----------|-------|
| **1. AST pre-analysis** | `_analyze_ast()` walks the AST before execution | Rejects blocked imports, `exec()`/`eval()`/`compile()` calls, dangerous dunder access (`__subclasses__`, `__globals__`, `__builtins__`, etc.) |
| **2. Subprocess isolation** | Code runs in a separate process via `asyncio.create_subprocess_exec`, launched by `frozen.worker_command()`: `python -P <path>/sandbox_worker.py` (the worker is stdlib-only and imports nothing from `consensus`; `-P` keeps the package dir off its `sys.path`), or the bundled `consensus-worker` in a frozen app | Process crash or OOM kill cannot affect the host. The worker starts with `environment.worker_environment()`: an allow-list (`WORKER_ENV_NAMES` / `WORKER_ENV_PREFIXES` in `constants.py`; a name under a prefix that holds a word in `WORKER_ENV_SECRET_WORDS` is dropped) of the app's environment plus `TMPDIR` and `MPLCONFIGDIR`, so the API keys from `.env` do not reach it (#189) |
| **3. Restricted builtins** | `_make_safe_builtins()` removes `BLOCKED_BUILTINS` | No `exec`, `eval`, `compile`, `__import__`, `breakpoint`, `exit`, `quit`, `input`, `help`, `globals`, `locals`, `vars`, `getattr`, `setattr`, `delattr`, `memoryview` |
| **4. Import whitelist** | `_make_restricted_import()` only allows `ALLOWED_MODULES` | Blocks `os`, `sys`, `subprocess`, `socket`, `shutil`, `ctypes`, etc. |
| **5. File I/O sandbox** | `_make_sandboxed_open()` restricts `open()` to temp dir; `io.open`/`io.FileIO` patched | No filesystem access outside the per-execution temp directory |
| **6. Resource limits** | `RLIMIT_AS` (memory) and `RLIMIT_CPU` (CPU time) via `resource.setrlimit()` | Dynamic: 70% of free RAM, 70% of CPU cores × 30s base. Floors: 256 MB, 10s |
| **7. Wall-clock timeout** | `asyncio.wait_for()` with `CPU_limit × 1.5` (min 30s) | Kills runaway processes even if RLIMIT_CPU isn't reached |
| **8. macOS sandbox-exec** | Optional Seatbelt profile denying network; writes allowed only under the per-run sandbox dir (the worker's `TMPDIR`, `MPLCONFIGDIR` and cwd, named in the profile by its resolved `/private/var/...` path, #97); no file reads or listings under `SEATBELT_PRIVATE_ROOTS` (`/Users`, `/Volumes`, the temp roots, and Homebrew's `/opt/homebrew/var` and `/usr/local/var`, #166) except `worker_read_paths()` (interpreter prefixes, `sys.path[1:]`, editable-install and `.pth` paths — so a package installed since startup imports —, a frozen bundle's `Contents`; never the parent's cwd or `sys.path[0]`, nor an entry that is or contains `$HOME` or a root) and the run dir, re-allowed with `file-read-data` because a later `file-read*` does not override that deny; `stat` allowed everywhere (#163). A run dir the profile cannot quote refuses the run. An import the profile blocks ends in `ModuleNotFoundError`; when `result.blocked_import` finds that module in a path entry the worker searches but the profile hides (`hidden_path_entries()`), `result.format_result` adds a note that it is a sandbox fault, not a missing package, and logs where the module is (#169). On every platform, tracebacks, warnings and a crashed worker's output reach the model through `sandbox_worker.shorten_paths()`, which cuts `sys.path` entries and interpreter prefixes out of them; a crashed worker's output is logged with full paths, up to `WORKER_DIAGNOSTIC_MAX_CHARS` per stream (#179) | OS-level enforcement on macOS. Contract detail: docs/devel/contracts.md, "Sandbox worker" |
| **9. Linux bubblewrap** | `bubblewrap.sandboxed_command()` wraps the worker in `bwrap --unshare-all` with read-only binds of `BWRAP_SYSTEM_PATHS` and the interpreter's own directories (`visible_paths()`, from the same `read_paths.readable_paths()` the Seatbelt profile uses), the symlinks that lead to them made again (`links_to()`), and a writable bind of the run dir. An empty run of the same command must succeed first; a success is remembered for the process, a failure is logged and tried again on the next run; so is a real run that `bwrap` itself fails (`forget_trial()`), which returns a worded error and is never repeated without the sandbox. `result.blocked_import` looks in `hidden_entries()` here. A signal that killed the worker arrives as `128 + N` and is turned back by `worker_returncode()` | OS-level enforcement on Linux where `bwrap` is installed and may create namespaces. Otherwise, and on Windows, the run goes ahead and its result ends with `NO_BWRAP_NOTE` / `NO_OS_SANDBOX_NOTE` (#191) |

### Tools

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `execute_python` | Execute Python code in a sandboxed subprocess | `code: str`, `description?: str` |
| `install_python_package` | Request PyPI package installation with user approval | `package_name: str`, `reason: str` |

### Allowed modules

**Standard library:** math, cmath, statistics, decimal, fractions, numbers,
random, collections, itertools, functools, operator, copy, json, csv, struct,
re, string, textwrap, difflib, unicodedata, datetime, time, calendar, hashlib,
base64, uuid, zlib, bisect, heapq, array, pprint, dataclasses, typing, enum,
abc, contextlib, io (StringIO/BytesIO only), html

**Scientific/ML (if installed):** numpy, scipy, pandas, sklearn, torch,
torchvision, torchaudio, tensorflow, keras, jax, flax, sympy, mpmath,
matplotlib, seaborn, plotly, hypercomplex, networkx, igraph, PIL, cv2, astropy,
Bio, shapely, pyproj, pint, uncertainties, regex

### Package installation flow

1. AI calls `install_python_package(package_name="hypercomplex", reason="...")`
2. Handler validates package name against strict regex (prevents command injection)
3. Handler checks `importlib.metadata.version(<package>)` (skips if installed)
4. Handler emits `user_input_request` event via `app._pending_user_inputs` (same pattern as `ask_user`)
5. Frontend shows approval prompt with package name, reason, and exact `uv pip install` command
6. User approves or denies
7. On approval, handler runs `uv pip install --python sys.executable <package>` with a 2-minute timeout (killed on timeout). `--python` matters: without it uv installs into whatever venv `VIRTUAL_ENV` or the working directory resolves to. uv runs with `environment.install_environment()`: the worker's allow-list plus proxy, certificate, index (`UV_*`) and compiler settings, so a package's build code sees no provider API key (#196)
8. Returns success/failure as ToolResult

### Dynamic resource limits

Resource limits are computed at execution time from the host system, not
hardcoded:

```python
MEMORY_FRACTION = 0.70    # 70% of available (free) memory
CPU_FRACTION = 0.70       # 70% of CPU cores
MIN_MEMORY_BYTES = 256 MB # Floor for constrained systems
MIN_CPU_TIME_SECONDS = 10 # Floor for single-core systems
```

Memory detection order: `psutil.virtual_memory().available` → macOS `vm_stat`
(free + inactive pages) → Linux `/proc/meminfo` `MemAvailable` → 8 GB fallback.

---

## Adding a New Tool

To add a custom tool:

1. Create a handler function:
   ```python
   async def my_handler(arguments: dict, context: ToolContext) -> ToolResult:
       result = do_something(arguments["param"])
       return ToolResult(content=str(result))
   ```

2. Create a provider and register the tool:
   ```python
   provider = PythonToolProvider("my_provider")
   provider.register(
       ToolDefinition(
           name="my_tool",
           description="Does something useful",
           parameters={"type": "object", "properties": {...}, "required": [...]},
       ),
       my_handler,
   )
   ```

3. Register the provider in `ConsensusApp._init_builtin_tools()`:
   ```python
   self.tool_registry.register_provider(provider)
   ```

   A package that may fail to import or construct should instead get its
   own `_init_*_tools()` that calls `_load_tool_package(label, build)`, an
   `*_available` flag, and an entry in `get_state()["tool_load_failures"]`
   (see below).

4. Assign the tool to entities via the UI or database

5. Word the handler's catch-all with `error_text.public_error()`, never
   `str(exc)`.

---

## Tool packages that fail to load

`ConsensusApp` sets `memory_available`, `documents_available`,
`images_available` and `python_tools_available` in its `_init_*_tools()`.
All four go through `_load_tool_package(label, build)`, which catches
`Exception` from the package's import and construction only, logs it as a
warning and returns `False`, so a broken install is reported rather than
crashing startup. The DB record (`add_tool_provider`) comes before
registration and is not caught, so a DB fault propagates instead of
leaving live tools behind a "failed to load" flag (#102).

`get_state()["tool_load_failures"]` lists the labels (`Memory`,
`Document`, `Image`, `Python execution`) of the packages whose flag is
`False`; `static/profiles.js` `_toolLoadNotice()` shows them above the
profile tool list, because their tools would otherwise just be absent (#96).
A new tool package adds its flag to that list. The one exception is
`--multi-user`: `_init_python_tools()` returns before `_load_tool_package`,
so the Python tools are absent on purpose and not listed as a failure.

---

[Next: Prompts, Providers, and Security](09-prompts-providers-security.md)
