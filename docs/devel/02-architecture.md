# 2. Architecture

[Back to index](programmer-manual.md) | [Previous: Getting Started](01-getting-started.md) | [Next: Backend Modules](03-backend-modules.md)

---

## High-Level Architecture

```
Frontend (static/ — vanilla JS ES modules)
    |
    | pywebview JS bridge       OR       aiohttp REST API
    | (desktop/:DesktopBridge)            (server/)
    |
    v
ConsensusApp (app.py + app_api/ mixins + app_*.py domain modules)
    |  Central orchestrator: state management, validation, DB writes, event emitter
    |
    +-- Moderator (moderator/)
    |     Turn flow, prompt resolution, AI generation, tool execution loop,
    |     multimodal context (images for vision-capable models)
    |
    +-- ToolRegistry (tools.py)
    |     Pluggable tool providers, access control, execution with timeout
    |
    +-- MCPToolProvider (mcp_client.py)
    |     JSON-RPC 2.0 over stdio (local MCP server subprocesses)
    |
    +-- MCPHTTPToolProvider (mcp_http_client.py)
    |     JSON-RPC 2.0 over Streamable HTTP+SSE (remote MCP servers)
    |
    +-- DocumentRAG (tools_document/)
    |     Document ingestion (URL/text/PDF/HTML), chunking, RAG Q&A,
    |     section navigation, map-reduce summarization
    |
    +-- Memory tools (tools_memory/)
    |     Entity memories, discussion search, knowledge graph, EmbeddingClient
    |
    +-- ImageTools (tools_image/)
    |     Image storage, vision-model description, multimodal context blocks
    |
    +-- AskUser (tools_ask_user.py) / PythonExec (tools_python/)
    |     Mid-turn human input; sandboxed code execution + package install
    |
    +-- URL fetch (http_fetch.py, http_pinning.py)
    |     Retry/backoff, size cap, SSRF guard, connections pinned to checked IPs
    |
    +-- DiscussionMethod (methods/)
    |     Pluggable analytical frameworks via composable PhaseHandler instances
    |     19 methods assembled from 71 reusable handlers in methods/phases/
    |     Structured phases use forced tool calls (structured_output.py)
    |
    +-- ContextStrategies (context_strategies.py)
    |     Per-participant DB context loading
    |     (full / sliding_window / summary / semantic / token_window)
    |
    +-- PricingCache (pricing.py)
    |     Model cost lookup via OpenRouter, fuzzy name matching, SQLite cache
    |
    +-- AIClient (ai_client.py)
    |     Async HTTP via httpx to any OpenAI-compatible endpoint
    |
    +-- Database (db/)
    |     Thread-safe SQLite subpackage with domain-specific mixins:
    |     providers, entities, prompts, discussions, messages, tools,
    |     MCP/experts, memory, documents, images
    |
    +-- AuthManager (auth/) [multi-user mode only]
          Email/password + OAuth auth, token management,
          AuthDatabase (separate auth.db)
```

**Key principle:** Both UI modes (desktop and web) funnel everything through
`ConsensusApp`. If you are adding backend functionality, add it to the matching
`app_api/` mixin (with logic in an `app_*.py` domain module) and expose it through both `server/`
(the `handle_api` dispatch table) and the matching `desktop/` bridge mixin,
adding the bridge method to `BRIDGE_API` in `tests/test_desktop_bridge_api.py`.

### Data ownership

- **In-memory state:** `ConsensusApp.discussion` (a `Discussion` dataclass)
  holds the current working copy of the active discussion -- entities, messages,
  storyboard, turn order, etc.
- **Persistent state:** Everything that should survive restarts lives in the
  SQLite database. The `Discussion` object is rebuilt from DB rows when loading
  a past discussion.
- **AI context:** Loaded directly from the database per-participant turn via
  `context_strategies.py`, not from the in-memory `Discussion.messages` list.
  This decoupling enables arbitrarily long discussions without memory pressure
  and allows each participant to use a different context strategy.

---

## Module-by-Module Guide (Core)

### `models.py` -- Data Structures

All domain objects are plain Python `dataclass`es with no framework
dependencies. They provide:

- `to_dict()` -- serialise to a plain `dict` (for JSON transport to the
  frontend)
- `from_db_row(row: dict)` -- class method to construct from a SQLite row
  (`AIConfig`, `Entity`, `Message`, `StoryboardEntry`; a `Discussion` is
  rebuilt by `app_discussion_state.discussion_from_db()`)

**`EntityType`** and **`MessageRole`** are `Enum` classes:
```python
class EntityType(Enum):
    HUMAN = "human"
    AI = "ai"
    EXPERT = "expert"  # MCP-backed expert entity

class MessageRole(Enum):
    PARTICIPANT = "participant"
    MODERATOR = "moderator"
    SYSTEM = "system"
```

**Core dataclasses:**

| Class | Purpose | Key fields |
|-------|---------|------------|
| `AIConfig` | AI model settings for an entity | `base_url`, `api_key`, `model`, `temperature`, `max_tokens`, `system_prompt`, `provider_id` |
| `Entity` | A discussion participant | `name`, `entity_type`, `ai_config`, `id`, `avatar_color` |
| `Message` | A single message in a discussion | `entity_id`, `entity_name`, `content`, `role`, `timestamp`, `id`, plus AI metadata (`model_used`, tokens, latency, `cost`), `tool_calls_json`, `image_ids` |
| `StoryboardEntry` | A moderator summary after a turn | `turn_number`, `summary`, `speaker_name`, `timestamp` |
| `Discussion` | Full in-memory discussion state | `id`, `topic`, `entities`, `moderator_id`, `messages`, `storyboard`, `turn_order`, `base_turn_order` (full roster the method derives phase orders from), `current_turn_index`, `turn_number`, `max_rounds`, `cost_limit`, `is_active`, `status`, `member_roles`, `discussion_method`, `method_state`, `default_context_strategy`, `default_context_window_size`, `member_context_configs`, `pending_image_ids` |

The `Discussion` class has three important computed properties:

- `moderator` -- returns the `Entity` whose `id` matches `moderator_id`
- `current_speaker` -- returns the entity at `turn_order[current_turn_index]`
- `current_round` -- the round the discussion is in (checked against
  `max_rounds`)

**Other types in `models.py`:**

- `SummaryStatus` (`ok` / `failed` / `pending`) and `ParseFidelity`
  (`full` / `degraded`) -- `str` enums for the `documents.summary_status` and
  `documents.fidelity` columns, defined here so the `db` layer can validate
  writes without importing a tool package
- `ConfigurationError` -- "this deployment is set up wrong" (missing API key,
  unassigned model). A `PublicMessageError` and a `ValueError`, so the flow
  layer classifies it as `config` and shows its message

**`resolve_api_key(env_var)`** looks up an environment variable name and
returns its value. API keys are *never* stored directly in the database; only
the env var name (e.g. `OPENAI_API_KEY`) is persisted.

**Tool call support:** The `Message` dataclass includes a `tool_calls_json`
field (default `""`) that stores a JSON-serialised list of `ToolCallRecord`
dicts. `to_dict()` parses this and includes a `tool_calls` array in the
output.

---

### `config.py` -- Paths and API Key Management

Handles platform-specific paths and secure API key storage.

**Platform data directories:**
- macOS: `~/Library/Application Support/consensus/`
- Linux: `$XDG_DATA_HOME/consensus/` (default: `~/.local/share/consensus/`)
- Windows: `%APPDATA%/consensus/`

**Key functions:**

| Function | Purpose |
|----------|---------|
| `get_data_dir()` | Returns the platform data directory (creates if needed) |
| `get_db_path()` | Returns `<data_dir>/consensus.db` |
| `get_images_dir()` | Returns `<data_dir>/images/` (uploaded and fetched image files) |
| `setup_logging(log_dir, level)` | Console plus rotating-file logging to `<data_dir>/logs/consensus.log` (idempotent); returns the log path |
| `get_env_path()` | Returns `~/.consensus/.env` |
| `load_env()` | Loads `~/.consensus/.env` into `os.environ` using `python-dotenv` |
| `save_api_key(env_var, key_value)` | Writes/updates a key in `~/.consensus/.env` and sets it in `os.environ`; raises `multi_user_policy.PolicyError` for a name that is not UPPER_SNAKE_CASE or a value with a line break |
| `remove_api_key(env_var)` | Removes a key from `.env` and `os.environ` |
| `has_api_key(env_var)` | Checks whether the env var is currently set |

The `.env` file is written with `0600` permissions (owner read/write only).

---

### `db/` -- SQLite Persistence (Subpackage)

`Database` is a **thread-safe SQLite wrapper** composed from domain-specific
mixins (`ProvidersMixin`, `EntitiesMixin`, `DiscussionsMixin`, etc.). All write
operations are serialised through a `threading.Lock` to prevent concurrent
write failures when called from pywebview's JS bridge threads.

The `db/` subpackage splits CRUD operations by domain:
- `providers.py`, `entities.py`, `discussions.py`, `messages.py`, `prompts.py`
- `tools.py`, `mcp.py`, `memory.py`, `documents.py`, `images.py`

**Construction:** Opens (or creates) the database, enables WAL mode and
foreign keys, loads the `sqlite_vec` extension if it imports, runs the SQL
migrations (which create every table), attaches a `PricingCache` as
`db.pricing`, then seeds default prompts, providers, memory config and the
devil's-advocate prompts and applies provider data fixes.

```python
db = Database("/path/to/consensus.db")
```

**Write serialisation pattern:**
```python
def _execute_write(self, sql, params=()):
    with self._lock:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur
```

Single-statement writes (`add_entity`, `add_message`, etc.) go through
`_execute_write`. A change that spans several statements takes `self._lock`
itself and commits or rolls back once -- e.g. `save_rotation()` (one speaking
rotation change, issue #107). Most read methods access `self.conn` directly
(SQLite WAL mode allows concurrent readers).

**Migrations:** Numbered SQL files in `consensus/migrations/` are
auto-discovered by `migrator.py` (regex `^(\d{3})_.*\.sql$`) and applied once
each in version order. No manual registration is required.

For full schema details, see [Database](05-database.md).

---

### `ai_client.py` -- LLM Communication

`AIClient` is an async HTTP client that speaks the **OpenAI chat completions
API** using `httpx.AsyncClient`.

**Key design decisions:**
- The client lazily creates and reuses a single `httpx.AsyncClient` for
  connection pooling
- It works as an async context manager (`async with AIClient(...) as client:`)
- Anthropic's API uses a different auth header (`x-api-key`) and model listing
  format, handled by `_is_anthropic()` and `_list_models_anthropic()`
- Default timeout is 120 seconds (`DEFAULT_API_TIMEOUT`)
- Every POST goes through `_post_with_retry()`: timeouts, connection errors
  and `RETRYABLE_STATUS_CODES` (429, 5xx gateway errors) are retried up to
  `MAX_RETRIES` (3) with exponential backoff; a 400 naming an optional
  sampling parameter the model rejects (`DROPPABLE_PARAMS`, e.g.
  `temperature`) drops it and retries once without using a retry slot
- An API key no HTTP header can carry (a line break, a non-ASCII character)
  is a `ConfigurationError` before anything is sent: httpx's own error would
  quote it into the log (#195)
- Response bodies are parsed by `ai_response.py`; an HTTP 200 whose body is
  not a usable completion (HTML from a gateway, `{"error": ...}` instead of
  `choices`) raises `AIResponseFormatError`, so the flow layer reports a
  provider fault rather than a Consensus bug

**Methods:**

| Method | Purpose |
|--------|---------|
| `list_models()` | GET `{base_url}/models`, returns sorted list of model IDs; raises on a failed request or a body without a model list (#187), after retrying a transient fault briefly (`http_retry.get_with_retry`, #190) |
| `complete(messages, model, temperature, max_tokens)` | POST to `/chat/completions`, returns `AIResponse` with content + usage metadata |
| `complete_with_tools(messages, model, tools, tool_choice, temperature, max_tokens)` | POST with tool definitions, returns raw message dict with `tool_calls` array; `tool_choice` forces a specific tool (structured phases) |
| `stream(messages, model, temperature, max_tokens)` | Streaming POST, yields content chunks via Server-Sent Events (SSE) |

**`AIResponse`** is a dataclass bundling the response text with token counts
and latency:
```python
@dataclass
class AIResponse:
    content: str
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: int = 0
    tool_calls: list = field(default_factory=list)   # list[ToolCallRecord]
    warning: str = ""                     # shown to the user as a toast
    structured_output: Optional[dict] = None  # forced-tool-call payload
    rejection_reason: str = ""            # why the last forced call was refused
    partial_note: str = ""                # what a partly kept payload lacks
    finish_reason: str = ""               # "length" = budget exhausted
```

The `complete_with_tools()` method returns a dict (not `AIResponse`) containing
the full message object from the API, including any `tool_calls` array, plus
metadata (`finish_reason`, `model`, token counts, `latency_ms`). This is used
by the moderator's tool execution loop.

The `stream()` method is defined but not currently used by the application --
all generation currently uses `complete()` or `complete_with_tools()`.

---

### `moderator/` -- Discussion Logic

`Moderator` (`moderator/core.py`) manages everything related to
**discussion flow and AI generation**. It defines prompt resolution, AI
client caching and turn bookkeeping itself, and composes three mixins:
`context.py` (context building), `turn.py` (`generate_turn` and the tool
execution loop) and `synthesis.py` (summary, conclusion, mediation). It
holds a reference to the current `Discussion`, the `Database`, and
optionally a `ToolRegistry`.

**Prompt resolution:** `resolve_prompt(role, target, task, **variables)` looks
up a prompt template from the database and fills in template variables using
simple string replacement:
```python
template.replace("{entity_name}", str(val))
```

Template variables include: `{entity_name}`, `{topic}`, `{participants}`,
`{speaker_name}`, `{turn_number}`, `{context}`.

**Context building:** `_build_context(system_prompt, task, current_entity_id)`
constructs the message list sent to the AI in OpenAI message format
(`_build_multimodal_context()` does the same with image blocks when the
discussion has images and the model is vision-capable):
1. A `system` message with the system prompt
2. Discussion history messages loaded from DB per participant's strategy
3. A `user` message containing the task prompt

Context is loaded from the database per-participant using the
`context_strategies.py` module. Each entity can use a different strategy:
- **full** — all messages (for short discussions)
- **sliding_window** — last N messages (default: 20, matches legacy behaviour)
- **summary** — storyboard summaries for older turns + last N full messages
- **semantic** — embedding-based RAG: a recency window (last N/4 messages, minimum 3) plus the most semantically relevant older messages found via cosine similarity over `message_embeddings`. Requires `EmbeddingClient` (Ollama). Falls back to `sliding_window` when embeddings are unavailable. Uses `load_context_messages_async()` since embedding queries are async. Lazy indexing goes through `tools_memory.ensure_discussion_indexed()`
- **token_window** — fills the model's context window by estimated tokens (`token_utils.estimate_tokens`, chars/4) rather than message count, after the system prompt, task and output budget; needs the model's `context_length` from the pricing cache and falls back to `sliding_window` without it

Configuration is stored in `discussion_members.context_strategy` and
`discussion_members.context_window_size`, with discussion-level defaults in
`discussions.default_context_strategy` and
`discussions.default_context_window_size`.

**AI client caching:** `_get_client(entity)` maintains a dict of `AIClient`
instances keyed by entity ID, so a client is created once per entity and
reused; it is recreated when the resolved API key changes (per-request BYOK
keys). An entity without an AI configuration raises `ConfigurationError`.

**Core methods:**

| Method | Purpose |
|--------|---------|
| `generate_turn(entity)` | Generate an AI participant's contribution (with tool execution loop) |
| `generate_summary()` | Generate a moderator summary after a turn |
| `generate_conclusion()` | Generate a final discussion synthesis |
| `mediate(context)` | Generate a moderator mediation intervention |
| `get_human_guidance(role)` | Return guidance text for a human moderator/participant |
| `peek_next_speaker()` | Return the next speaker without advancing |
| `advance_turn()` | Increment `current_turn_index`, bump `turn_number`, return next speaker |
| `reassign_turn(entity_id)` | Jump to a specific entity in the turn order |
| `prompt_id(role, target, task)` | Prompt row ID, recorded on each message |
| `close()` | Close all cached AI clients |

**Tool execution loop (in `generate_turn()`):**

If the active method's current phase declares an output tool
(`get_output_tool()`), the turn goes to `structured_output.generate_structured_turn()`
instead: the model is forced to call that tool, the payload is validated by
the method, and the result carries `structured_output`. Registry tools are not
offered on those turns.

Otherwise, when a `ToolRegistry` is available, `generate_turn()` enters an
iterative loop:
1. Gets tools available to the entity via `ToolRegistry.get_tools_for_entity()`
2. Converts tool definitions to OpenAI function-calling schemas
3. Calls `complete_with_tools()` with tool definitions
4. If the model returns `tool_calls`:
   - Executes each tool via `ToolRegistry.execute()` (timeout
     `TOOL_EXECUTION_TIMEOUT`, except interactive and self-timed tools)
   - Reports progress through the `progress_callback` (the app's
     `tool_progress` event)
   - Records a `ToolCallRecord` per call (name, arguments, result, latency)
   - Appends tool results to the message context
   - Loops back (up to `MAX_TOOL_ITERATIONS` = 5, in `tools.py`)
5. On the final iteration, tools are removed to force a text response; if
   there is still no text, one plain completion is requested
6. All `ToolCallRecord` objects are collected in the returned `AIResponse`

**Temperature settings:** Participant turns use the entity's configured
temperature. Moderator actions (summary, conclusion, mediation) use a fixed
`MODERATOR_TEMPERATURE = 0.5` for more consistent output.

---

[Next: Backend Modules](03-backend-modules.md)
