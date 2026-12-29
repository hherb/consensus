# 1. Getting Started

[Back to index](programmer-manual.md)

---

## What Is Consensus?

Consensus is a **moderated discussion platform** that enables structured
multi-party dialogues between humans and AI entities. A designated moderator
(human or AI) manages the discussion flow: controlling turn order, summarising
each turn, mediating conflicts, and producing a final synthesis when the
discussion concludes.

The application runs in three modes sharing a single backend:

- **Desktop mode** -- a native window via pywebview
- **Web mode** -- an aiohttp HTTP server accessible from any browser (single-user)
- **Multi-user mode** -- web mode with per-session isolation, BYOK API keys,
  rate limiting, and security hardening (for public deployment)

All modes serve the same vanilla HTML/CSS/JS frontend and route all logic
through the same `ConsensusApp` orchestrator class.

---

## Dev Environment Setup

### Prerequisites

- Python 3.11 or later
- [uv](https://docs.astral.sh/uv/) for all package and environment
  management (the project never uses `pip` directly)
- (Optional) A local Ollama instance for zero-cost AI testing

### Installation

```bash
git clone https://github.com/hherb/consensus.git
cd consensus

# Editable install — all features are included by default
uv pip install -e .
# or: uv tool install -e .     # editable global command
```

The released package is on PyPI as `consensus-app` (the import name and
CLI stay `consensus`): `uv tool install consensus-app`.

All features (desktop, web, documents, memory, images) are installed by
default — `pywebview`, `aiohttp`, and the rest are all regular dependencies
now. The old extras (`[all]`, `[desktop]`, `[web]`, …) still parse but are
empty aliases kept only for backward compatibility.

### Running

```bash
# Desktop mode (default)
python -m consensus

# Web mode
python -m consensus --web
python -m consensus --web --port 9090 --debug

# Multi-user mode (public deployment)
python -m consensus --web --multi-user
python -m consensus --web --multi-user --host 0.0.0.0 --port 8080

# Via the installed entry points
consensus
consensus --web
consensus --web --multi-user
consensus-mcp                  # Consensus as an MCP server (stdio), see MCP Server
```

`--debug` opens the webview developer tools in desktop mode. Logs go to the
console and to a rotating file under `<data dir>/logs/consensus.log`
(`config.setup_logging()`); the path is printed at startup.

### Setting up an AI provider for testing

The quickest way to test is with a local Ollama instance (no API key needed).
The application ships with Ollama pre-configured as a default provider. If you
want to use a cloud provider, set the appropriate environment variable:

```bash
export OPENAI_API_KEY="sk-..."
export ANTHROPIC_API_KEY="sk-ant-..."
```

Or use the UI's Providers tab to enter keys, which are saved to
`~/.consensus/.env` with `0600` permissions.

### Tests

Run `uv run pytest`: it syncs the `dev` dependency group (`pytest`,
`pytest-asyncio`, `ruff`) into the project venv and runs the whole suite.
`tests/test_lint.py` doubles as the lint gate and fails on any
`ruff check --select F` finding in `consensus/`. There is no CI test pipeline;
GitHub CodeQL code scanning is the only check that runs on pull requests.

---

## Repository Layout

```
consensus/
  __init__.py              Package marker; defines __version__
  __main__.py              CLI entry point (argparse, logging, mode selection)
  models.py                Dataclasses (Entity, AIConfig, Message, Discussion, ...),
                           enums (EntityType, MessageRole, SummaryStatus,
                           ParseFidelity) and ConfigurationError
  config.py                Platform paths, logging setup, .env loading, API key helpers
  ai_client.py             Async OpenAI-compatible HTTP client (httpx, retry/backoff)
  ai_response.py           Pure response parsing; raises AIResponseFormatError on a
                           malformed provider body
  dsml.py                  DeepSeek DSML tool calls written as text
  moderator/               Moderator: core, context, turn (tool loop), synthesis
  app.py                   ConsensusApp orchestrator (construction, tool loading,
                           BYOK keys, event emitter, get_state)
  app_api/                 ConsensusApp's public methods, grouped as mixins
  app_providers.py         Provider management (extracted from app.py)
  app_entities.py          Entity CRUD (extracted from app.py)
  app_discussion_setup.py  Discussion creation & configuration
  app_discussion_roles.py  Participant roles (devil's advocate)
  app_discussion_rotation.py  Post-start speaking rotation (update_rotation)
  app_discussion_flow/     Turn flow package (submissions, turns,
                           method_switch, conclusion, helpers)
  app_discussion_state.py  Load, pause/resume/reopen/continue, export, delete
  context_strategies.py    Per-participant context loading (full, sliding_window,
                           summary, semantic, token_window)
  structured_output.py     Forced tool-call turns for structured method phases
  structured_input.py      Human input spec (form schema) for structured phases
  evidence.py              Evidence tracking: classifies a turn as grounded or not
  token_utils.py           Chars/4 token estimates for token-aware windowing
  server/                  aiohttp web server (app_factory, context, middleware,
                           routes_api/auth/documents/images/misc, request_io)
  session.py               Multi-user session manager (per-session app + SQLite)
  auth/                    Authentication package (email/password, OAuth)
  desktop/                 pywebview launcher and JS-Python bridge (bridge,
                           catalog/discussion/files mixins, launcher)
  error_text.py            public_error() — error text safe to show (class name,
                           never the message) and PublicMessageError
  background.py            spawn_background() — fire-and-forget asyncio tasks that
                           keep a strong reference and log their exception
  dbkey.py                 scoped_key() — scopes a row id to its database file so
                           process-global state cannot collide across sessions
  http_fetch.py            fetch_capped(): the one URL-fetch policy (retry/backoff,
                           Retry-After, deadline, size cap, SSRF guard)
  http_retry.py            get_with_retry(): a GET that retries a transient fault
                           briefly; used for the provider model list (#190)
  http_pinning.py          Connects a guarded fetch only to the addresses its SSRF
                           guard checked (DNS rebinding)
  visitor_urls.py          In --multi-user, a visitor's provider, MCP or
                           embedding URL reaches public hosts only
  header_values.py         Refuses an API key no HTTP header can carry, unquoted
  tools.py                 Pluggable tool framework (ToolProvider, ToolRegistry)
  tools_builtin.py         Built-in web search (Brave + DuckDuckGo) and fetch_webpage
  tools_ask_user.py        ask_user: an AI pauses mid-turn for human input
  tools_document/          Document RAG tool provider package (constants, errors,
                           parsing, chunking, embedding, schemas, validation, llm,
                           ingestion, handlers, handlers_rag, provider)
  tools_image/             Image tool provider package (constants, storage, fetch,
                           vision, schemas, handlers, provider)
  tools_memory/            Institutional memory tool provider package (constants,
                           embedding, schemas, handlers, handlers_kg, provider)
  tools_python/            Sandboxed Python execution package (constants, schemas,
                           environment, process, read_paths, bubblewrap,
                           execution, result, install, provider)
  sandbox_worker.py        Subprocess entry point for sandboxed code (stdlib only)
  frozen.py                PyInstaller helpers (is_frozen, worker_command)
  mcp_client.py            MCPToolProvider — JSON-RPC 2.0 over stdio to MCP servers
  mcp_http_client.py       MCPHTTPToolProvider — MCP over Streamable HTTP (+SSE)
  mcp_config.py            Loads MCP server definitions from JSON/TOML config files
  mcp_server/              consensus-mcp: Consensus as an MCP server for external agents
  pricing.py               PricingCache — model cost/capability lookup via OpenRouter
  methods/                 Discussion methods: base.py, phase_types.py,
                           phase_handler.py, recommender.py, 18 method modules,
                           phases/ (68 composable handlers + helper modules)
  evaluation/              Evaluation framework and /eval/ UI (single-user only)
  migrator.py              Auto-discovers and applies numbered SQL migrations
  database.py              Backwards-compatible import of db.Database
  db/                      Database subpackage with domain-specific mixins:
    __init__.py               Database class (composes all mixins)
    providers.py              Provider CRUD + default provider seeding
    entities.py               Entity CRUD
    discussions.py            Discussions, members, save_rotation()
    messages.py               Messages and storyboard
    prompts.py                Prompt CRUD + default prompt seeding
    tools.py                  Tool provider/assignment CRUD
    mcp.py                    MCP server/expert CRUD
    memory.py                 Memory config, memories, message embeddings, KG
    documents.py              Document/chunk CRUD
    images.py                 Image storage/association CRUD
  migrations/              Numbered SQL migrations 001-020 (auto-discovered)
  static/                  Frontend — vanilla JS ES modules (see Frontend)
    index.html               Single-page HTML (auth, setup and discussion views)
    style.css                All styling (dark/light themes via CSS custom properties)
    app.js                   Application entry point, event wiring, SSE
    api.js                   DesktopAPI / WebAPI adapter classes (with call watchdog)
    state.js                 Global state management
    utils.js                 DOM helpers, escaping, markdown rendering, toasts
    setup.js                 New Discussion tab rendering
    providers.js             Providers tab
    profiles.js              Profiles tab (entity editor, tool assignment)
    prompts.js               Prompts tab
    history.js               History tab
    discussion.js            Active discussion view (messages, storyboard)
    discussion-actions.js    Discussion control actions and the AI turn loop
    turn-notices.js          Wording for skipped-turn toasts (by error_kind)
    structured-form.js       Schema-driven form for structured human turns
    method-switch.js         Recovery dialog for a blocked Triage handoff
    model-list.js            Model list fetch for the pickers; shows why it failed
    ask-user.js              Inline input bubble for ask_user requests
    documents.js             Document panel (upload, URL, list)
    images.js                Image panel (upload, URL, grid, lightbox)
    experts.js               MCP expert consultation UI
    mcp.js                   MCP server management UI
    memory.js                Memory configuration UI
    export.js                JSON/HTML/PDF export
    auth.js                  Authentication UI (login/register/OAuth)
    byok.js                  BYOK key management UI
tests/                     pytest suite (offline; see HANDOVER.md)
docs/
  devel/                   Developer documentation (you are here)
  user_manual/             End-user manual
  llm/                     Coding rules (golden_rules.md) and moderator notes
  plans/, superpowers/     Design documents and plans for specific features
packaging/, scripts/       macOS app bundle / DMG and PyPI release scripts
website/                   Static project website (consensus-ai.org)
pyproject.toml             Build config, dependencies, entry points
CLAUDE.md                  Instructions for AI coding assistants
HANDOVER.md                Current state, open work and contracts to keep
README.md                  User-facing project overview
QUICKSTART.md              Quick start guide for end users
ROADMAP.md                 Planned features
DEPLOYMENT.md              Oracle Cloud Free Tier deployment plan
```

---

[Next: Architecture](02-architecture.md)
