# 5. Database Schema

[Back to index](programmer-manual.md) | [Previous: Frontend](04-frontend.md) | [Next: Data Flow and Lifecycle](06-data-flow-and-lifecycle.md)

---

All data is stored in a single SQLite database file (in `--multi-user`
mode, one file per browser session, plus a separate `auth.db`). The
`Database` class (`db/__init__.py`) manages schema creation, seeding, and
migrations automatically on construction.

Row ids are unique only within one file, so process-global bookkeeping keyed
by a row id must use `dbkey.scoped_key(db, row_id)` (`(db_path, row_id)`):
in `--multi-user` every session's first document and first discussion are
id 1.

## Core Tables

The schema is built entirely by the numbered SQL migrations (see
[Migrations](#migrations)); the blocks below show each table as it stands
after migration 020, abridged (foreign keys inline, `CHECK` lists shortened).

```sql
-- Applied migrations (created by migrator.py)
migrations (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    applied_at  REAL NOT NULL
)

-- AI API providers (e.g. OpenAI, Ollama, Anthropic)
providers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    base_url    TEXT NOT NULL,
    api_key_env TEXT NOT NULL DEFAULT '',   -- env var name, NOT the key
    created_at  REAL NOT NULL
)

-- Participant profiles
entities (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    entity_type     TEXT NOT NULL DEFAULT 'ai' CHECK('human','ai','expert'),
    avatar_color    TEXT NOT NULL DEFAULT '#3b82f6',
    provider_id     INTEGER REFERENCES providers(id) ON DELETE SET NULL,
    model           TEXT,
    temperature     REAL DEFAULT 0.7,
    max_tokens      INTEGER DEFAULT 1024,
    system_prompt   TEXT DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    active          INTEGER NOT NULL DEFAULT 1   -- soft-delete flag
)

-- Customisable prompt templates
prompts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    role        TEXT NOT NULL CHECK('moderator','participant'),
    target      TEXT NOT NULL CHECK('ai','human'),
    task        TEXT NOT NULL,  -- system, turn, summarize, mediate, conclude, open,
                                -- guidance, system_devils_advocate, turn_devils_advocate
    content     TEXT NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
)

-- Discussion records
discussions (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    topic                       TEXT NOT NULL,
    moderator_id                INTEGER REFERENCES entities(id),
    started_at                  REAL,
    ended_at                    REAL,
    status                      TEXT NOT NULL DEFAULT 'setup'
                                CHECK('setup','active','paused','concluded'),
    deleted_at                  REAL,             -- soft delete (History tab)
    max_rounds                  INTEGER NOT NULL DEFAULT 0,      -- 002; 0 = unlimited
    discussion_method           TEXT NOT NULL DEFAULT 'open_discussion',  -- 006
    method_state                TEXT DEFAULT '{}',  -- 006; JSON, see below
    cost_limit                  REAL NOT NULL DEFAULT 0.0,       -- 010; 0 = none
    default_context_strategy    TEXT NOT NULL DEFAULT 'sliding_window',  -- 011
    default_context_window_size INTEGER NOT NULL DEFAULT 20,     -- 011
    outcome                     TEXT NOT NULL DEFAULT 'unresolved'  -- 021;
                                -- or 'yes'/'no': what happened to a
                                -- Superforecasting question, once the user
                                -- resolves it.  Values live in Python
                                -- (methods/phases/_forecast_helpers.py)
)

-- Which entities take part in which discussion (rebuilt by 013)
discussion_members (
    discussion_id       INTEGER NOT NULL REFERENCES discussions(id),
    entity_id           INTEGER NOT NULL REFERENCES entities(id),
    is_moderator        INTEGER NOT NULL DEFAULT 0,
    also_participant    INTEGER NOT NULL DEFAULT 0,
    turn_position       INTEGER,           -- NULL = not in turn rotation
    participant_role    TEXT NOT NULL DEFAULT 'standard',  -- or devils_advocate;
                                           -- Court of Law: prosecutor, plaintiff, defense
    context_strategy    TEXT DEFAULT NULL, -- NULL = use the discussion default
    context_window_size INTEGER DEFAULT NULL,
    PRIMARY KEY (discussion_id, entity_id)
)

-- All messages
messages (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    discussion_id     INTEGER NOT NULL REFERENCES discussions(id),
    entity_id         INTEGER NOT NULL REFERENCES entities(id),
    content           TEXT NOT NULL,
    role              TEXT NOT NULL CHECK('participant','moderator','system'),
    turn_number       INTEGER,
    timestamp         REAL NOT NULL,
    -- AI metadata (NULL for human messages)
    model_used        TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    total_tokens      INTEGER,
    latency_ms        INTEGER,
    temperature_used  REAL,
    prompt_id         INTEGER,
    tool_calls_json   TEXT,             -- JSON array of ToolCallRecord dicts
    cost              REAL              -- 003; USD cost (NULL for human messages)
)

-- Moderator summaries, indexed by turn
storyboard_entries (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    discussion_id       INTEGER NOT NULL REFERENCES discussions(id),
    turn_number         INTEGER NOT NULL,
    summary             TEXT NOT NULL,
    speaker_entity_id   INTEGER REFERENCES entities(id),
    timestamp           REAL NOT NULL
)
```

All timestamps are Unix epoch floats (`time.time()`).

`discussions.method_state` holds the active method's state as JSON, written
through `serialize_method_state` (which raises on a value JSON cannot encode)
and, for a live discussion, through `app_discussion_flow.helpers.save_method_state`.
Keys starting with `_` are internal bookkeeping (`_turn_order`, `_turn_index`,
...). The speaking rotation of a started discussion is kept in four places
-- `turn_order`, `base_turn_order`, `method_state` and
`discussion_members.turn_position` -- and `db.save_rotation()` writes one
change to all of them in a single transaction (issues #104, #107).

Soft-deleted discussions (`deleted_at` set) are purged, with their messages,
members and storyboard, after `MAX_DAYS_KEEP_DELETED` (7) days by
`purge_deleted_discussions()`, which `ConsensusApp` runs at startup.

## Tool Tables

These tables manage the pluggable tool system. Created by the baseline
migration (`001_baseline.sql`).

```sql
-- Registered tool providers (a row per loaded tool package)
tool_providers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    type        TEXT NOT NULL CHECK('python','mcp'),
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL
)

-- Which tools are assigned to which entities
entity_tools (
    entity_id    INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    tool_name    TEXT NOT NULL,
    access_mode  TEXT NOT NULL DEFAULT 'private'
                 CHECK('private','shared','moderator_only'),
    enabled      INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (entity_id, tool_name)
)

-- Per-discussion overrides for tool availability
discussion_tool_overrides (
    discussion_id  INTEGER NOT NULL REFERENCES discussions(id) ON DELETE CASCADE,
    entity_id      INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    tool_name      TEXT NOT NULL,
    enabled        INTEGER NOT NULL,
    PRIMARY KEY (discussion_id, entity_id, tool_name)
)
```

## Cost Tracking Tables

These tables support per-message cost tracking and the model capability
checks. Created by migration `003_cost_tracking.sql` and extended by 009, 012
and 014.

```sql
-- Cached model pricing and capabilities from OpenRouter
model_pricing (
    model_id             TEXT PRIMARY KEY,
    prompt_cost          REAL NOT NULL DEFAULT 0,   -- cost per token (prompt)
    completion_cost      REAL NOT NULL DEFAULT 0,   -- cost per token (completion)
    last_updated         REAL NOT NULL DEFAULT 0,   -- Unix epoch of last refresh
    input_modalities     TEXT DEFAULT 'text',       -- 009; e.g. 'text,image' (vision)
    context_length       INTEGER,                   -- 012; for token_window context
    supported_parameters TEXT DEFAULT ''            -- 014; '' = unknown; 'tools' gates
                                                    -- structured methods (#23)
)
```

The `messages.cost` column (added by migration 003) stores the calculated
USD cost per AI message. The cache refreshes in a background thread when it
is stale or predates migration 014; see [Cost Tracking](12-cost-tracking.md).

## MCP Server and Expert Tables

These tables support the MCP expert plugins system. Created via migration
`004_mcp_experts.sql`, with HTTP transport columns added by
`008_mcp_transport.sql`.

```sql
-- Registered MCP server configurations
mcp_servers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    command     TEXT NOT NULL,              -- executable path for stdio (e.g. "python", "node")
    args        TEXT NOT NULL DEFAULT '[]', -- JSON array of command-line arguments (stdio)
    env         TEXT NOT NULL DEFAULT '{}', -- JSON object of environment variables (stdio)
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    transport   TEXT NOT NULL DEFAULT 'stdio', -- 008; 'stdio' or 'http'
    url         TEXT NOT NULL DEFAULT '',       -- 008; endpoint URL (HTTP transport)
    headers     TEXT NOT NULL DEFAULT '{}'      -- 008; JSON object of HTTP headers
)

-- Expert definitions: maps entities to MCP tools
expert_definitions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id           INTEGER NOT NULL UNIQUE REFERENCES entities(id),
    mcp_server_id       INTEGER NOT NULL REFERENCES mcp_servers(id),
    tool_name           TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    default_arguments   TEXT NOT NULL DEFAULT '{}', -- JSON object of default args
    query_param_name    TEXT NOT NULL DEFAULT 'query',
    timeout_seconds     INTEGER NOT NULL DEFAULT 300
)
```

Migration 004 also rebuilds `entities` to add `'expert'` to the
`entity_type` CHECK constraint (SQLite cannot alter a constraint in place).
MCP servers can also come from JSON/TOML config files, merged into
`mcp_servers` at startup by `mcp_config.py`.

## Memory Tables

These tables support the institutional memory system. The baseline migration
(`001_baseline.sql`) always creates them, and they need no extension. The
memory and document *tools* need `sqlite_vec` (a regular dependency); if
their package fails to load, the app lists it in
`get_state()["tool_load_failures"]` instead.

```sql
-- Per-entity long-term memories (observations, positions, reflections)
entity_memories (
    id            TEXT PRIMARY KEY,
    entity_id     INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    content       TEXT NOT NULL,
    discussion_id INTEGER REFERENCES discussions(id),  -- provenance; NULL = manual
    created_at    REAL NOT NULL
)

-- Embedding vectors stored separately from content
entity_memory_embeddings (
    memory_id     TEXT PRIMARY KEY REFERENCES entity_memories(id) ON DELETE CASCADE,
    embedding     BLOB NOT NULL    -- packed float32 array
)

-- Index of which messages have been embedded (lazy indexing; also used by
-- the semantic context strategy)
message_embeddings (
    message_id    TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    embedding     BLOB NOT NULL,
    indexed_at    REAL NOT NULL
)

-- Knowledge graph nodes
kg_nodes (
    id            TEXT PRIMARY KEY,
    label         TEXT NOT NULL UNIQUE,
    node_type     TEXT NOT NULL DEFAULT 'concept',  -- concept|position|claim|entity_ref
    description   TEXT,
    created_at    REAL NOT NULL
)

-- Knowledge graph node embeddings
kg_node_embeddings (
    node_id       TEXT PRIMARY KEY REFERENCES kg_nodes(id) ON DELETE CASCADE,
    embedding     BLOB NOT NULL
)

-- Knowledge graph edges (relationships between concepts)
kg_edges (
    id            TEXT PRIMARY KEY,
    source_id     TEXT NOT NULL REFERENCES kg_nodes(id),
    target_id     TEXT NOT NULL REFERENCES kg_nodes(id),
    relation      TEXT NOT NULL,  -- supports|contradicts|implies|is_a|relates_to|etc.
    weight        REAL NOT NULL DEFAULT 1.0,
    discussion_id INTEGER REFERENCES discussions(id),
    created_at    REAL NOT NULL
)

-- Memory subsystem configuration (embedding_backend, embedding_model,
-- embedding_endpoint; seeded with Ollama defaults)
memory_config (
    key           TEXT PRIMARY KEY,
    value         TEXT NOT NULL
)
```

## Document Tables

These tables support the Document RAG system. Created via migration
`005_documents.sql`; `summary_status` added by 015 (backfilled by 016),
`fidelity` and `parse_notes` by 017 (backfilled by 018 and 020; 019 deletes
the chunks of the rows 018 flagged).

```sql
-- Ingested documents
documents (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    summary         TEXT NOT NULL DEFAULT '',     -- only a real summary, never an error
    mime_type       TEXT NOT NULL DEFAULT 'text/plain',
    source_type     TEXT NOT NULL CHECK('upload', 'url', 'text'),
    source_url      TEXT,
    markdown        TEXT NOT NULL,                -- full parsed text
    char_count      INTEGER NOT NULL DEFAULT 0,
    sections_json   TEXT NOT NULL DEFAULT '[]',   -- extracted section headers
    created_at      REAL NOT NULL,
    summary_status  TEXT NOT NULL DEFAULT 'ok',   -- 015; ok | failed | pending
    fidelity        TEXT NOT NULL DEFAULT 'full', -- 017; full | degraded
    parse_notes     TEXT NOT NULL DEFAULT '[]'    -- 017; JSON list: why degraded
)

-- Text chunks for RAG retrieval
document_chunks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id     INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index     INTEGER NOT NULL,
    content         TEXT NOT NULL,
    from_char       INTEGER NOT NULL,
    to_char         INTEGER NOT NULL,
    section_header  TEXT,
    UNIQUE(document_id, chunk_index)
)

-- Chunk embeddings for similarity search
document_chunk_embeddings (
    chunk_id        INTEGER PRIMARY KEY REFERENCES document_chunks(id) ON DELETE CASCADE,
    embedding       BLOB NOT NULL
)

-- Many-to-many: documents attached to discussions
discussion_documents (
    discussion_id   INTEGER NOT NULL REFERENCES discussions(id) ON DELETE CASCADE,
    document_id     INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    added_at        REAL NOT NULL,
    PRIMARY KEY (discussion_id, document_id)
)
```

`summary_status` and `fidelity` take the values of `models.SummaryStatus` and
`models.ParseFidelity`; `add_document()` rejects an unknown value and a
`degraded` row without a note. A degraded extraction is warned about on every
read (see `HANDOVER.md`, "Document failure visibility").

## Image Tables

These tables support image storage and multimodal context. Created via
migration `007_images.sql`.

```sql
-- Stored images
images (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    filename           TEXT NOT NULL,
    original_filename  TEXT NOT NULL DEFAULT '',
    title              TEXT NOT NULL DEFAULT '',
    description        TEXT NOT NULL DEFAULT '',
    mime_type          TEXT NOT NULL DEFAULT 'image/png',
    width              INTEGER,
    height             INTEGER,
    file_size          INTEGER NOT NULL DEFAULT 0,
    storage_path       TEXT NOT NULL,
    source_type        TEXT NOT NULL CHECK('upload', 'url', 'ai_generated'),
    source_url         TEXT,
    uploader_entity_id INTEGER,
    created_at         REAL NOT NULL
)

-- Many-to-many: images attached to discussions
discussion_images (
    discussion_id INTEGER NOT NULL REFERENCES discussions(id) ON DELETE CASCADE,
    image_id      INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    added_at      REAL NOT NULL,
    PRIMARY KEY (discussion_id, image_id)
)

-- Many-to-many: images attached to messages
message_images (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    image_id   INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    PRIMARY KEY (message_id, image_id)
)
```

Image files are stored on disk in `<data_dir>/images/` with UUID-prefixed
filenames. The `storage_path` column stores the filename relative to the
images directory.

## Auth Tables (multi-user mode)

In multi-user mode (`--web --multi-user`), authentication data lives in a
**separate** `auth.db` file, managed by `AuthDatabase` in
`auth/database.py`. This keeps auth data isolated from per-session
discussion databases.

```sql
-- User accounts
users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL DEFAULT '',
    password_hash   TEXT NOT NULL DEFAULT '',  -- pbkdf2_sha256$<iterations>$<salt>$<hash>
                                               -- (legacy: salt$hash); '' for OAuth-only users
    oauth_provider  TEXT NOT NULL DEFAULT '',  -- sign-up / latest identity
    oauth_id        TEXT NOT NULL DEFAULT '',
    avatar_url      TEXT NOT NULL DEFAULT '',
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      REAL NOT NULL,
    last_login      REAL NOT NULL DEFAULT 0
)
-- UNIQUE INDEX idx_users_oauth ON users(oauth_provider, oauth_id)
--     WHERE oauth_provider != ''

-- Hashed auth tokens
auth_tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,  -- SHA-256 of the raw token
    expires_at  REAL NOT NULL,
    created_at  REAL NOT NULL
)

-- Multiple OAuth identities per user
user_oauth_identities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider    TEXT NOT NULL,
    oauth_id    TEXT NOT NULL,
    avatar_url  TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    UNIQUE(provider, oauth_id)
)

-- CSRF state tokens for OAuth flow (10-minute TTL, single-use)
oauth_states (
    state       TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,
    redirect_uri TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
)

-- Registrations waiting for their mailed link (24-hour TTL)
pending_registrations (
    token_hash  TEXT PRIMARY KEY,  -- SHA-256 of the token in the link
    email       TEXT NOT NULL,
    created_at  REAL NOT NULL
)

-- Password reset links (60-minute TTL; a reset uses up the account's links)
password_resets (
    token_hash  TEXT PRIMARY KEY,  -- SHA-256 of the token in the link
    email       TEXT NOT NULL,
    created_at  REAL NOT NULL
)
```

An OAuth sign-up stores its identity only in the `users` columns
`oauth_provider` and `oauth_id`. The first `link_oauth()` copies that identity
into `user_oauth_identities`, which holds every linked provider from then on.
`get_user_by_oauth()` checks `user_oauth_identities` first and falls back to
the `users` columns, so lookups need both.

---

## Seeding

On first run, the database is seeded with default data:

### Default providers (11)

`_seed_default_providers()` (`db/providers.py`) inserts these into an empty
`providers` table:

| Name | Base URL | API Key Env |
|------|----------|-------------|
| Ollama (Local) | `http://localhost:11434/v1` | *(none)* |
| Anthropic | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |
| DeepSeek | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| Groq | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| Kimi (Moonshot) | `https://api.moonshot.ai/v1` | `MOONSHOT_API_KEY` |
| Mistral | `https://api.mistral.ai/v1` | `MISTRAL_API_KEY` |
| OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| OpenRouter | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| xAI (Grok) | `https://api.x.ai/v1` | `XAI_API_KEY` |
| Zhipu AI (GLM) | `https://open.bigmodel.cn/api/paas/v4` | `ZHIPU_API_KEY` |

### Default prompts (9 + 2)

| Name | Role | Target | Task |
|------|------|--------|------|
| AI Moderator – System | moderator | ai | system |
| AI Moderator – Summarize | moderator | ai | summarize |
| AI Moderator – Mediate | moderator | ai | mediate |
| AI Moderator – Conclude | moderator | ai | conclude |
| AI Moderator – Open | moderator | ai | open |
| AI Participant – System | participant | ai | system |
| AI Participant – Turn | participant | ai | turn |
| Human Moderator – Guidance | moderator | human | guidance |
| Human Participant – Guidance | participant | human | guidance |
| Devil's Advocate – System | participant | ai | system_devils_advocate |
| Devil's Advocate – Turn | participant | ai | turn_devils_advocate |

The first nine are seeded only into an empty `prompts` table
(`_seed_default_prompts()`); the two devil's-advocate templates are added by
`_seed_devils_advocate_prompts()` whenever no `system_devils_advocate` prompt
exists, so older databases get them too.

### Other seed data

- `memory_config` gets `embedding_backend`, `embedding_model` and
  `embedding_endpoint` defaults (Ollama on `localhost:11434`) with
  `INSERT OR IGNORE`, so user changes are kept.
- `_migrate_providers()` runs on every construction: it fixes old DeepSeek
  and Moonshot base URLs, adds any default provider an older database lacks,
  and moves literal API keys found in `api_key_env` into `~/.consensus/.env`.

---

## Migrations

Migrations are handled by `migrator.py`, which auto-discovers numbered SQL
files in `consensus/migrations/` using the regex `^(\d{3})_.*\.sql$`. Each
migration is applied exactly once (tracked in the `migrations` table) in
version order, each in its own `executescript` under the write lock. New
migrations only need to be added as files — no registration required.

Rules:

- **Never edit a migration that may already have been applied**; add a new
  version instead (016 and 018–020 are backfills written that way).
- `run_migrations()` skips a database path it has already migrated in this
  process, unless the file has lost its `migrations` table -- a
  `--multi-user` session database deleted on eviction and re-created at the
  same path is migrated again.
- A pre-migration-system database (it has the legacy `schema_version` table)
  is stamped as having applied `001_baseline.sql`, and the old table is
  dropped.

### Migration files (`consensus/migrations/`)

| File | Purpose |
|------|---------|
| `001_baseline.sql` | Baseline schema: providers, entities, prompts, discussions, members, messages, storyboard, tool tables, memory tables |
| `002_max_rounds.sql` | Adds `discussions.max_rounds` |
| `003_cost_tracking.sql` | Creates `model_pricing`; adds `messages.cost` |
| `004_mcp_experts.sql` | Creates `mcp_servers` and `expert_definitions`; rebuilds `entities` to allow `entity_type = 'expert'` |
| `005_documents.sql` | Creates `documents`, `document_chunks`, `document_chunk_embeddings`, `discussion_documents` |
| `006_discussion_methods.sql` | Adds `discussions.discussion_method` and `discussions.method_state` |
| `007_images.sql` | Creates `images`, `discussion_images`, `message_images` |
| `008_mcp_transport.sql` | Adds `transport`, `url`, `headers` to `mcp_servers` (HTTP transport) |
| `009_model_modalities.sql` | Adds `model_pricing.input_modalities` (vision detection) |
| `010_cost_limit.sql` | Adds `discussions.cost_limit` |
| `011_context_strategy.sql` | Adds per-member `context_strategy` / `context_window_size` and the discussion-level defaults |
| `012_model_context_length.sql` | Adds `model_pricing.context_length` |
| `013_context_strategy_nullable.sql` | Rebuilds `discussion_members` with nullable context overrides, so NULL inherits the discussion default |
| `014_supported_parameters.sql` | Adds `model_pricing.supported_parameters` (tool-capability gate, #23) |
| `015_document_summary_status.sql` | Adds `documents.summary_status` (#78) |
| `016_backfill_failed_summaries.sql` | Marks pre-#78 summaries that hold an LLM error as `failed` and clears them |
| `017_document_fidelity.sql` | Adds `documents.fidelity` and `documents.parse_notes` (#81) |
| `018_flag_empty_pdf_documents.sql` | Flags pre-#78 `'(Empty PDF)'` documents as `degraded` (#80), keeping their text and chunks |
| `019_drop_empty_pdf_chunks.sql` | Deletes the chunks and embeddings of those `'(Empty PDF)'` documents, so `doc_ask` and the library search retrieve nothing from them (#80); the row, its text and its warning stay |
| `020_flag_replacement_char_documents.sql` | Flags documents stored before 017 whose text holds U+FFFD as `degraded`, with a note (#156) |
| `021_forecast_outcome.sql` | Adds `discussions.outcome` (Superforecasting) |

`ALTER TABLE ... ADD COLUMN` is not idempotent in SQLite, so the version
tracking, not the SQL, is what keeps a migration from running twice.

---

## CRUD Methods

The `Database` class provides methods grouped by table (the provider,
entity, prompt, message and memory mixins follow the same pattern and are
omitted here):

### Discussion CRUD (`db/discussions.py`)

| Method | Purpose |
|--------|---------|
| `create_discussion(topic, moderator_id)` | Insert a discussion (status `setup`), returns ID |
| `get_discussions()` / `get_discussion(discussion_id)` | List (not soft-deleted) / fetch one |
| `update_discussion(discussion_id, **kwargs)` | Update allowed columns (status, method state, limits, context defaults, ...) |
| `soft_delete_discussions(ids)` / `restore_discussion(id)` | Set / clear `deleted_at` |
| `purge_deleted_discussions(max_days)` | Hard-delete old soft-deleted discussions and their rows, in one transaction |
| `get_resolved_forecast_rows(method_name)` | `id`, `method_state` and `outcome` of one method's resolved discussions (not soft-deleted), for track-record scoring |
| `add_discussion_member(...)`, `get_discussion_members(id)`, `get_discussion_member(id, entity_id)` | Membership rows |
| `update_member_role(...)`, `update_member_context_strategy(...)` | Per-member role / context override |
| `save_rotation(discussion_id, order, method_state, join=, leave=, roles=)` | One speaking-rotation change (join or leave, roles, every `turn_position`, `method_state`) in a single transaction; rolls back on any failure (#107). Called only by `app_discussion_rotation.update_rotation()` |

### Tool provider CRUD

| Method | Purpose |
|--------|---------|
| `add_tool_provider(name, type, config_json)` | Register a tool provider, returns ID |
| `get_tool_providers()` | List all providers |
| `delete_tool_provider(provider_id)` | Remove a provider |

### Entity-tool assignment CRUD

| Method | Purpose |
|--------|---------|
| `add_entity_tool(entity_id, tool_name, access_mode)` | Assign a tool to an entity |
| `remove_entity_tool(entity_id, tool_name)` | Remove assignment |
| `get_entity_tools(entity_id)` | List enabled tools for an entity |
| `get_entity_tool(entity_id, tool_name)` | Get single assignment |
| `get_shared_tools_for_discussion(discussion_id)` | List shared-mode tools for all members |

### MCP server CRUD

| Method | Purpose |
|--------|---------|
| `add_mcp_server(name, description, command, args, env, enabled, transport, url, headers)` | Register an MCP server, returns ID |
| `get_mcp_server(server_id)` | Get one server |
| `get_mcp_servers(enabled_only=False)` | List MCP servers |
| `update_mcp_server(server_id, **kwargs)` | Update server configuration |
| `delete_mcp_server(server_id)` | Remove a server and its expert definitions |

### Expert definition CRUD

| Method | Purpose |
|--------|---------|
| `add_expert_definition(entity_id, mcp_server_id, tool_name, description, default_arguments, query_param_name, timeout_seconds)` | Link an entity to an MCP tool, returns ID (`ConsensusApp.save_expert_definition` wraps it) |
| `get_expert_definitions()` | List all expert definitions (JOINs with `mcp_servers`) |
| `get_expert_definition(entity_id)` | Get expert config for a specific entity |
| `delete_expert_definition(entity_id)` | Remove an entity's expert definition |

### Discussion tool overrides

| Method | Purpose |
|--------|---------|
| `set_discussion_tool_override(discussion_id, entity_id, tool_name, enabled)` | Enable/disable tool per-discussion per-entity |
| `get_discussion_tool_overrides(discussion_id, entity_id)` | List overrides |

### Document CRUD (`db/documents.py`)

| Method | Purpose |
|--------|---------|
| `add_document(filename, title, summary, mime_type, source_type, source_url, markdown, char_count, sections_json, summary_status, fidelity, parse_notes)` | Insert a document record, returns ID; validates `summary_status` and `fidelity` |
| `get_document(doc_id)` / `get_document_markdown(doc_id)` / `get_all_documents()` | Read a document, its text, or the library |
| `update_document_summary(doc_id, summary, summary_status)` | Replace summary and status together |
| `delete_document(doc_id)` | Delete document and its chunks |
| `add_document_chunk(document_id, chunk_index, content, from_char, to_char, section_header)` | Add a text chunk |
| `get_document_chunks(id)`, `get_chunks_in_range(...)`, `delete_document_chunk(id)` | Chunk reads and removal |
| `set_chunk_embedding(chunk_id, embedding)`, `get_chunks_with_embeddings(id)`, `get_all_chunks_with_embeddings()`, `count_unembedded_chunks(id)` | Embedding pass and retrieval |
| `add_discussion_document(discussion_id, document_id)` | Associate document with discussion |
| `remove_discussion_document(discussion_id, document_id)` | Remove association |
| `get_discussion_documents(discussion_id)` / `is_document_in_discussion(...)` | List documents for a discussion / check one |

### Image CRUD (`db/images.py`)

| Method | Purpose |
|--------|---------|
| `add_image(filename, original_filename, ...)` | Insert image record, returns ID |
| `get_image(image_id)` | Return image dict |
| `update_image_description(image_id, description)` | Update cached description |
| `update_image_title(image_id, title)` | Update title |
| `delete_image(image_id)` | Delete image record |
| `get_all_images()` | List all images (library) |
| `add_discussion_image(discussion_id, image_id)` | Associate image with discussion |
| `remove_discussion_image(discussion_id, image_id)` | Remove association |
| `get_discussion_images(discussion_id)` | List images for a discussion |
| `add_message_image(message_id, image_id)` | Associate image with message |
| `get_message_images(message_id)` | List images for a message |

---

[Next: Data Flow and Lifecycle](06-data-flow-and-lifecycle.md)
