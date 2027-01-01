# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Consensus is a moderated discussion platform enabling structured multi-party dialogues between humans and AI entities. A designated moderator (human or AI) manages discussion flow, turn-taking, and synthesis. Supports both desktop (pywebview) and web (aiohttp) modes sharing the same backend.

## Commands

**This project uses `uv` for all Python package installation and environment management. Never use `pip` directly.**

```bash
# Install (all features are default dependencies; old extras are empty aliases)
uv pip install -e .
# PyPI distribution name is `consensus-app` (import/CLI stay `consensus`):
#   uv tool install consensus-app

# Run
python -m consensus            # desktop mode (default)
python -m consensus --web      # web server mode (single-user)
python -m consensus --web --multi-user  # multi-user mode (public deployment)
python -m consensus --web --port 8080
python -m consensus --debug    # --debug is passed to pywebview (desktop mode only)

# CLI entry points (pyproject.toml [project.scripts])
consensus                      # same as python -m consensus
consensus-mcp                  # Consensus as an MCP server (stdio)

# Evaluation framework (single-user web mode also serves it at /eval/)
python -m consensus.evaluation run|score|list
```

Tests live in `tests/` (see HANDOVER.md for the current count — it is recorded
in one place on purpose, because copies of the figure go stale). `pytest`,
`pytest-asyncio` and `ruff` are in the `dev` dependency group, which `uv run`
syncs automatically. `tests/test_lint.py` fails on any `ruff --select F`
finding in `consensus/` (issue #86). There is no CI test pipeline or formatter;
the repo-local `/finalcheck` skill (`.claude/skills/`) is the pre-merge pass.

## Architecture

**Dual-mode app:** Both desktop (pywebview + JS bridge) and web (aiohttp REST API) modes route through the same `ConsensusApp` orchestrator.

```
Frontend (static HTML/CSS/JS in consensus/static/)
    ↕ pywebview bridge OR aiohttp REST API
ConsensusApp (app.py) — orchestrator, state management, event emitter
    ├── app_api/ — ConsensusApp's public methods as mixins (mcp_experts,
    │     catalog, discussion, history, tool_assignments, documents, images)
    ├── app_providers.py — provider management
    ├── app_entities.py — entity CRUD
    ├── app_discussion_setup.py — discussion creation & configuration
    ├── app_discussion_roles.py — participant roles (devil's advocate)
    ├── app_discussion_rotation.py — post-start speaking rotation (#104)
    ├── app_discussion_flow/ — turn flow package (submissions, turns,
    │     method_switch, conclusion, helpers)
    ├── app_discussion_state.py — discussion state management
    ├── Moderator (moderator/) — turn flow, AI generation, summaries
    ├── DiscussionMethod (methods/) — pluggable analytical frameworks
    │     ├── PhaseHandler (methods/phase_handler.py) — composable phase ABC
    │     ├── MethodRecommender (methods/recommender.py) — LLM-based method classification
    │     └── methods/phases/ — 73 reusable handler implementations + helpers
    ├── AIClient (ai_client.py) — async OpenAI-compatible HTTP client
    ├── PricingCache (pricing.py) — model cost lookup via OpenRouter
    ├── MCPToolProvider (mcp_client.py) — MCP server communication (JSON-RPC 2.0)
    ├── DocumentRAG (tools_document/) — document ingestion, chunking, RAG Q&A
    ├── AskUser (tools_ask_user.py) — interactive user input during AI turns
    ├── ImageTools (tools_image/) — image storage, URL fetch, vision routing
    ├── PythonExec (tools_python/) — sandboxed Python code execution + package install
    └── Database (db/) — thread-safe SQLite persistence (domain-specific mixins)
```

**Key modules:**
- `app_api/` — mixins `ConsensusApp` composes (issue #61): `mcp_experts.py` (MCP servers, expert definitions, `consult_expert`), `catalog.py` (providers/entities/prompts), `discussion.py` (setup + turn lifecycle), `history.py` (load/pause/resume/reopen, ask_user input, reset), `tool_assignments.py`, `documents.py`, `images.py`; `request_keys.py` holds the per-request BYOK `ContextVar`. `app.py` keeps construction, tool registration, key resolution, the event emitter and `get_state()`
- `models.py` — dataclasses: `Entity`, `AIConfig`, `Message`, `Discussion`, `StoryboardEntry`
- `config.py` — platform-aware data dirs (macOS: `~/Library/Application Support/consensus`)
- `background.py` — `spawn_background()`: fire-and-forget asyncio tasks that keep a strong reference and log their exception (used by `tools_document/embedding.py` and `tools_memory/`)
- `error_text.py` — `public_error()`: what a catch-all shows the model, transcript or browser — a summary plus the exception class (and HTTP status), never its message, which may hold a credentialed URL or a file path; a `PublicMessageError` (e.g. `MemoryUnavailableError`) is worded by us and keeps its message (#92); `log_pointer()` follows a bare class name in flow notices and fits the mode and the program (#160, #183); `tool_load_failure()` words a tool package that failed to load
- `dbkey.py` — `scoped_key()`: scopes a row id to its database file, so process-global bookkeeping cannot collide across `--multi-user` sessions where every session's first row is id 1
- `moderator/` — `Moderator` (`core.py`: prompt lookup, AI clients, turn bookkeeping) composed of mixins: `context.py` (per-participant context strategy → OpenAI message array, images), `turn.py` (`generate_turn`: prompt selection, structured-output path, tool execution loop), `synthesis.py` (summary, conclusion, mediation); `constants.py` holds the moderator's generation settings
- `desktop/` — `DesktopBridge` (`bridge.py`) exposes async Python to JS via pywebview and runs a background event loop; its methods come from the `catalog`, `discussion` and `files` mixins; `launcher.py` holds `launch_desktop`
- `server/` — aiohttp web mode: `app_factory.py` (`create_web_app` route table + lifecycle, `launch_web`), `context.py` (`ServerContext` — all per-server state, on the app under `CTX_KEY`; handlers are module-level and read `request.app[CTX_KEY]`; `client_ip` — `X-Forwarded-For` only from `CONSENSUS_TRUSTED_PROXIES`, #201), `middleware.py` (who can read the log, public hosts only for a visitor's URLs, security headers, CORS, per-IP rate limit, CSRF — JSON or the `X-Consensus-Request` header —, auth), `routes_api.py` (the `POST /api/<method>` dispatch), `routes_auth.py`, `routes_documents.py`, `routes_images.py`, `routes_misc.py` (health, SSE, static with path traversal protection), `request_io.py` (`read_upload` lifts the 1 MiB body limit per upload route)
- `session.py` — `SessionManager` for multi-user deployments; per-session `ConsensusApp` + SQLite with TTL-based expiry
- `auth/` — Authentication package: `constants.py` (incl. `SIGN_IN_PROVIDERS`), `models.py` (`User`, `AuthToken`), `passwords.py` (PBKDF2-SHA256), `database.py` (`AuthDatabase`: users, bearer tokens, OAuth identities and states, mailed links), `oauth.py` (Authorization Code flow for GitHub, Google, LinkedIn, Apple, with retry/backoff), `mailer.py` (`CONSENSUS_SMTP_*` settings, `send_mail` with retry/backoff; optional, #139), `manager.py` (`AuthManager`: register/login, registration confirmed by a mailed link when mail is configured, password reset through one, OAuth find-or-create — only from a verified email (#128); a verified link clears a squatter's password)
- `pricing.py` — `PricingCache` for per-message cost calculation using OpenRouter pricing data; fuzzy model name matching with aliases and variant generation
- `mcp_client.py` — `MCPToolProvider` for JSON-RPC 2.0 communication with MCP server subprocesses; expert entity consultation
- `mcp_server/` — `consensus-mcp`: Consensus as an MCP server (stdio JSON-RPC 2.0) for external agents — `server.py` (class, dispatch, stdio loop), `tool_defs.py`, `validation.py` (arguments checked against `inputSchema`, numeric strings coerced, #124; unknown arguments and `null` ids refused, #146), `handlers_read.py` (list/read/search), `handlers_write.py` (memory/KG writes, `run_discussion`), `constants.py`, `errors.py` (`ToolError` → an `isError` result, #121)
- `tools_document/` — Document RAG tool provider package: `constants.py`, `errors.py` (`DocumentError`/`DocumentParseError`/`DocumentInterpretationError`/`DocumentIndexError`, each with an actionable `hint`), `parsing.py` (bytes → markdown, URL fetch, section extraction), `chunking.py`, `embedding.py` (cosine/ranking maths + background embedding pass), `schemas.py`, `validation.py` (pure `resolve_range()`/`chapter_range()`), `llm.py`, `ingestion.py` (parse → chunk → store → embed), `handlers.py` (the metadata/navigation `doc_*` handlers), `handlers_rag.py` (the `doc_ask`/`doc_summary` RAG handlers), `provider.py`
- `tools_memory/` — Institutional memory tool provider package (`memory_*`, `discussion_search`, `kg_*`): `constants.py`, `embedding.py` (`EmbeddingClient` with retry/backoff against Ollama, vector pack/rank helpers — also used by document RAG, semantic context and the MCP server), `schemas.py`, `handlers.py` (personal memory, discussion search, and `ensure_discussion_indexed()` — the one lazy-indexing entry point, keyed by `scoped_key`), `handlers_kg.py`, `provider.py`
- `tools_image/` — Image tool provider package (`constants`, `storage` (files, resize, ingestion), `fetch` (URL fetch via `http_fetch`, guarded on every redirect hop), `vision` (`is_vision_capable`, multimodal blocks — raster types only, vision LLM call), `schemas`, `handlers`, `provider`)
- `http_fetch.py` — `fetch_capped()`: the one URL-fetch policy (retry with backoff on transient faults incl. DNS failures, 408/425/429 and 5xx other than 501/505; other non-2xx permanent; `Retry-After` honoured up to `FETCH_MAX_RETRY_AFTER`; optional total `deadline`; streaming size cap; per-hop `guard`) used by document and image ingestion and `fetch_webpage`; `require_public_host()` is the SSRF guard all three pass, in every mode (#98), and returns the addresses it checked; `redact_url()` strips query/userinfo for logs (#88, #89)
- `http_retry.py` — `get_with_retry()`: a GET on the caller's own client that retries a transient fault (timeout, connection failure, 408/425/429, 5xx other than 501/505) with backoff, inside a budget of a few seconds; `AIClient.list_models` uses it (#190)
- `header_values.py` — `require_sendable()`: refuses an API key or header value no HTTP request can carry without quoting it, since h11's error holds the whole header; `AIClient`, the Brave search and `MCPHTTPToolProvider` call it before sending (#195)
- `http_pinning.py` — `pinned_transport()`: a guarded fetch connects only to the addresses the guard checked, so DNS rebinding cannot reach an internal host; TLS still verifies the name; skipped when an env/system proxy is set for any scheme (#102)
- `visitor_urls.py` — in `--multi-user` a visitor's provider base URL, HTTP MCP URL and embedding endpoint (the seeded default excepted) reach public hosts only (#185, #186): `public_hosts_only` (a `ContextVar` set per request by `visitor_urls_middleware`, read once when a client is built), `public_host_guard()`, and `visitor_client_kwargs()`, which gives `AIClient`, `MCPHTTPToolProvider` and `EmbeddingClient` the guard and the pinned transport
- `tools.py` — tool framework: `ToolProvider` ABC, `PythonToolProvider`, `ToolRegistry` (access control: private/shared/moderator-only), the tool execution loop's timeouts (`SELF_TIMED_TOOL_NAMES` for tools that budget themselves, e.g. `doc_add`); `tools_builtin.py` — web search (Brave, DuckDuckGo fallback) and `fetch_webpage`
- `ai_response.py` — pure parsing of OpenAI-compatible responses; raises `AIResponseFormatError` at the parse site so a gateway's HTTP-200 HTML body is reported as a provider fault, not our bug (#74)
- `dsml.py` — DeepSeek DSML tool calls that arrive as text in a completion
- `structured_input.py` — builds `current_input_spec`, the schema-driven form a human gets in a structured phase (#57)
- `evidence.py` — evidence-tracked phases (#28): classifies each turn as grounded (cited) or reasoning-based in code, annotates, never blocks
- `token_utils.py` — chars/4 token estimation for context budgeting
- `mcp_config.py` (MCP server definitions from JSON/TOML) and `mcp_http_client.py` (MCP Streamable HTTP transport)
- `frozen.py` — PyInstaller bundle helpers; `worker_command()` launches the sandbox worker (`python -P sandbox_worker.py`, or the bundled `consensus-worker`)
- `evaluation/` — evaluation framework (cases, conditions, runner, LLM-judge scorer, report) with its own `EvalDatabase`; CLI `python -m consensus.evaluation`, UI at `/eval/` in single-user web mode only (never mounted in `--multi-user`)
- `tools_ask_user.py` — Interactive user-input tool: AI pauses mid-turn, frontend shows input bubble, user response fed back via `asyncio.Future`
- `tools_python/` — Sandboxed Python code execution tool provider package (`constants`, `schemas`, `environment`, `process`, `read_paths`, `bubblewrap`, `execution`, `result`, `install`, `provider`): `execute_python` runs code in a subprocess (started with an allow-listed environment, so no API key reaches it, #189) with AST pre-analysis, restricted builtins/imports, resource limits (dynamic: 70% of free RAM, 70% of CPU cores), and an operating-system sandbox: `sandbox-exec` on macOS, bubblewrap on Linux when it is installed and works (#191), else a note in the result. `install_python_package` lets participants request PyPI package installation with user approval via the ask_user event pattern; `uv` runs with its own allow-listed environment (#196). Allowed modules include stdlib (math, json, re, etc.) plus scientific/ML libraries (numpy, scipy, pandas, torch, hypercomplex, etc.)
- `sandbox_worker.py` — Standalone subprocess entry point for sandboxed code execution. Applies `RLIMIT_AS`/`RLIMIT_CPU`, restricts builtins, whitelists imports, sandboxes `open()` to a temp directory, patches `io.open`/`io.FileIO`, captures stdout/stderr + last expression value (REPL-like), outputs JSON results
- `context_strategies.py` — Per-participant context loading: `ContextStrategy` enum (full/sliding_window/summary/semantic), `ContextConfig` dataclass, `load_context_messages()` (sync) and `load_context_messages_async()` (async, required for semantic strategy). Semantic strategy uses embedding-based RAG: hybrid recency window + cosine-similarity retrieval over `message_embeddings`, with lazy background indexing and graceful fallback to sliding_window. Each participant queries DB with its own strategy instead of reading from the shared in-memory message list
- `structured_output.py` — Forced tool-call turn generation for structured method phases (issue #23): phases declare an `OutputToolSpec`, the model must call it (`tool_choice`), payloads are validated by the handler's `validate_output` hook with bounded retries (`MAX_STRUCTURED_OUTPUT_ATTEMPTS`), and non-tool-capable models are rejected at discussion setup via `PricingCache.supports_tools()`
- `methods/` — Discussion method subpackage: `base.py` (`DiscussionMethod` ABC; re-exports `phase_types`), `phase_types.py` (`Phase`, `ProcessedResponse`, `OutputToolSpec`, `LINEAR_NEXT`), `phase_handler.py` (`PhaseHandler` ABC), `parsing.py` (shared parsing utilities), `recommender.py` (`MethodRecommender` — LLM-based method classification engine), 20 method classes including `triage.py` (Guided Triage meta-method), `nominal_group.py` (Nominal Group Technique), `decision_matrix.py` (Weighted Decision Matrix / MCDA), `double_crux.py` (Double Crux disagreement resolution), `tree_of_thoughts.py` (Tree of Thoughts iterative parallel exploration) `argument_mapping.py` (Argument Mapping: a tree of claims, reasons, objections and rebuttals) and `superforecasting.py` (Superforecasting: probabilities pooled in code, weighted by each participant's Brier score on questions the user has resolved), `phases/` subpackage with 73 composable handler implementations + 18 helper modules
- `db/` — Database subpackage with domain-specific mixins: `providers.py`, `entities.py`, `discussions.py`, `messages.py`, `prompts.py`, `tools.py`, `mcp.py`, `memory.py`, `documents.py`

**Database schema (SQLite, 25+ tables + auth):** `providers`, `entities` (types: human/ai/expert), `prompts`, `discussions` (includes `default_context_strategy`, `default_context_window_size`, `outcome` — a forecasting question's recorded result), `discussion_members` (includes `context_strategy`, `context_window_size` for per-entity context loading), `messages` (includes `cost` column), `storyboard_entries`, `model_pricing`, `mcp_servers`, `expert_definitions`, `tool_providers`, `entity_tools`, `discussion_tool_overrides`, `documents` (includes `summary_status`, `fidelity`, `parse_notes`), `document_chunks`, `document_chunk_embeddings`, `discussion_documents`, `images`, `discussion_images`, `message_images`, institutional memory (`entity_memories`, `entity_memory_embeddings`, `message_embeddings`, `kg_nodes`, `kg_edges`, `kg_node_embeddings`, `memory_config`). The evaluation framework keeps its own tables (`cases`, `conditions`, `eval_runs`, `eval_run_scores`, …) in `EvalDatabase`. Auth tables (in separate `auth.db` for multi-user): `users`, `auth_tokens`, `user_oauth_identities`, `oauth_states`, `pending_registrations`, `password_resets`. Seeded with default moderator/participant prompt templates on first run.

**Migrations:** Numbered SQL files in `consensus/migrations/` (e.g. `007_images.sql`) are auto-discovered and applied by `migrator.py`. The migrator uses regex `^(\d{3})_.*\.sql$` to find files, tracks applied versions in a `migrations` table, and applies each migration exactly once in version order. New migrations only need to be added as files — no registration required.

**Frontend:** Vanilla JS in `consensus/static/` organized as ES modules. Tabbed setup UI (New Discussion, Providers, Profiles, Prompts, History) and live discussion view. Uses CSS custom properties for light/dark mode.

## Key Design Decisions

- All AI calls and HTTP operations are async (`httpx.AsyncClient`). Desktop mode bridges sync/async via a background event loop thread.
- SQLite writes protected by `threading.Lock` for concurrent access from pywebview JS threads.
- `AIClient` targets any OpenAI-compatible API endpoint — provider registry allows multiple backends.
- Prompt templates stored in database, customizable per role (moderator vs participant) and task (turn, summary, conclusion, mediation).
- `Discussion` object held in memory as current session state; historical data persisted to SQLite.
- BYOK (Bring Your Own Key): In web mode, users can provide API keys via the browser UI (stored in `sessionStorage`). Keys are sent per-request and never persisted on the server. Environment-based keys remain the default fallback; in `--multi-user` only for unmodified seeded providers (`multi_user_policy.server_key_allowed`).
- Multi-user policy (`multi_user_policy.py`, pure functions): visitors share one process, its `os.environ` and `.env`, so in `--multi-user` (`ConsensusApp.multi_user`, set by `SessionManager`) provider key writes are refused, stdio MCP servers are refused, the Python tools (`execute_python`, `install_python_package`) are not registered, and provider base URLs, HTTP MCP URLs and embedding endpoints other than the seeded one must be public (`visitor_urls.py`: checked on every request, connections pinned to the checked addresses). In every mode `save_api_key` refuses non-UPPER_SNAKE_CASE names and values with line breaks.
- Multi-user mode (`--multi-user`): Each browser session gets its own `ConsensusApp` instance and SQLite database, isolated by session cookie. Sessions expire after 24h of inactivity.
- Authentication (multi-user only): Email/password registration with PBKDF2-SHA256 hashing (600k iterations). OAuth via GitHub, Google, LinkedIn, Apple. Auth tokens are SHA-256 hashed in storage, set as httpOnly cookies (never returned in response body). CSRF protection: a POST to `/api/` or `/auth/` must be `application/json` or carry the `X-Consensus-Request` header. Per-email brute-force rate limiting (5 attempts/5min). OAuth redirect URIs derived from `CONSENSUS_BASE_URL` env var (not request headers). Multiple OAuth identities per user supported via `user_oauth_identities` table.

## General coding rules that must be observed
docs/llm/golden_rules.md

## License

GNU AGPL-3.0-or-later
