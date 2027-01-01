# Consensus -- Programmer's Manual

*For contributors new to the codebase*

---

This manual is split into the following sections. Each links to a dedicated
document for detailed coverage.

## Contents

| # | Document | Topics |
|---|----------|--------|
| 1 | [Getting Started](01-getting-started.md) | What is Consensus, dev environment setup, repository layout |
| 2 | [Architecture](02-architecture.md) | High-level architecture, module overview (models, config, db/, ai_client, moderator, context strategies) |
| 3 | [Backend Modules](03-backend-modules.md) | Detailed guide: app.py + app_api/ mixins + app_*.py modules, server/, session.py, desktop/, shared helpers (error text, URL fetch, background tasks, scoped keys) |
| 4 | [Frontend](04-frontend.md) | ES module structure, index.html, style.css theming, API adapters, turn loop and notices |
| 5 | [Database](05-database.md) | Full schema reference (including document and image tables), seeding, migrations 001–021 |
| 6 | [Data Flow and Lifecycle](06-data-flow-and-lifecycle.md) | End-to-end turn flow, failed turns, discussion lifecycle (setup, active, paused, concluded) |
| 7 | [API Reference](07-api-reference.md) | REST API (web mode), document/image/memory endpoints, SSE events, pywebview bridge (desktop mode) |
| 8 | [Tool Use](08-tool-use.md) | Pluggable tool framework, web search, document RAG, image tools, memory, access control |
| 9 | [Prompts, Providers, and Security](09-prompts-providers-security.md) | Prompt template system, AI provider integration, BYOK, security measures |
| 10 | [Contributing](10-contributing.md) | Common tasks, conventions, patterns, debugging, known limitations |
| 11 | [Authentication](11-authentication.md) | Email/password auth, OAuth (GitHub/Google/LinkedIn/Apple), tokens, CSRF, brute-force protection |
| 12 | [Cost Tracking](12-cost-tracking.md) | PricingCache, OpenRouter integration, per-message cost, model name matching |
| 13 | [MCP Expert Plugins](13-mcp-expert-plugins.md) | MCPToolProvider, expert entities, consult_expert meta-tool, SSE progress events |
| 14 | [MCP Server](14-mcp-server.md) | ConsensusMCPServer, 13 tools for external AI agents, agent memory, run_discussion |
| 15 | [Discussion Methods](15-discussion-methods.md) | DiscussionMethod ABC, composable PhaseHandler architecture, method registry, creating new methods |
| — | [Contracts](contracts.md) | Load-bearing rules for `auth/`, `server/`, visitor URLs, URL fetches, tool-package loading, pricing downloads, the speaking rotation and the sandbox worker — keep them when touching those (other contracts: `HANDOVER.md`) |

## Quick Architecture Diagram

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
    |     Document ingestion, chunking, RAG Q&A, summarization
    |
    +-- Memory tools (tools_memory/)
    |     Entity memories, discussion search, knowledge graph (Ollama embeddings)
    |
    +-- AskUser (tools_ask_user.py)
    |     Interactive user input during AI turns (Future-based blocking)
    |
    +-- ImageTools (tools_image/)
    |     Image storage, vision-model description, multimodal context
    |
    +-- PythonExec (tools_python/ + sandbox_worker.py)
    |     Sandboxed code execution in a subprocess, package install on approval
    |
    +-- URL fetch (http_fetch.py + http_pinning.py)
    |     Shared retry/size-cap/SSRF-guard policy for documents, images, fetch_webpage
    |
    +-- DiscussionMethod (methods/)
    |     Pluggable analytical frameworks, composable PhaseHandler instances
    |     20 methods assembled from 73 reusable phase handlers
    |     Includes MethodRecommender (LLM-based method classification)
    |
    +-- ContextStrategies (context_strategies.py)
    |     Per-participant context loading from the DB
    |
    +-- PricingCache (pricing.py)
    |     Model cost lookup via OpenRouter, fuzzy name matching
    |
    +-- AIClient (ai_client.py)
    |     Async HTTP via httpx to any OpenAI-compatible endpoint
    |
    +-- Database (db/)
          Thread-safe SQLite subpackage with domain-specific mixins:
          providers, entities, prompts, discussions, messages, tools,
          MCP/experts, memory, documents, images

ConsensusMCPServer (mcp_server/)  ← external AI agents connect here
    |  stdio JSON-RPC 2.0 — invoked as `consensus-mcp`
    |
    +-- Database (db/) — direct read/search/write access
    +-- EmbeddingClient (tools_memory/embedding.py) — semantic search
    +-- ConsensusApp (app.py) — for run_discussion orchestration
```

## Key Design Principles

- **Dual-mode, single backend.** Desktop (pywebview) and web (aiohttp) modes
  funnel all logic through `ConsensusApp`.
- **Async by default.** All AI and HTTP operations are async. Desktop mode
  bridges sync/async via a background event loop thread.
- **Provider-agnostic AI.** Any OpenAI-compatible API endpoint works. The
  provider registry supports multiple backends.
- **Pluggable tool use.** AI entities can call tools (web search, document
  analysis, image description, etc.) during turn generation via an iterative
  tool execution loop.
- **Document RAG.** Documents (URL, PDF, HTML, text) can be ingested, chunked,
  and queried via RAG tools during discussions.
- **Image support.** Images can be attached to discussions for visual context.
  Vision-capable models receive them as multimodal content blocks; non-vision
  models can use the `describe_image` tool.
- **BYOK (Bring Your Own Key).** In web mode, users can provide API keys
  per-request via the browser (essential in multi-user deployments). Keys are
  never persisted server-side.
- **Soft-delete for referential integrity.** Entities referenced in past
  discussions are soft-deleted (marked inactive) rather than hard-deleted.
- **Institutional memory.** AI entities can persist observations,
  search past discussions semantically, and maintain a knowledge graph across
  sessions. Implemented as tool providers requiring an Ollama embedding service.
  A tool package that fails to load is listed in `get_state()["tool_load_failures"]`
  rather than crashing startup.
- **Participant-driven context loading.** Each AI participant loads discussion
  history from the database using a configurable strategy (full, sliding_window,
  summary, semantic, or token_window). The semantic strategy uses embedding-based RAG to
  include the most relevant older messages alongside recent ones, rather than
  relying purely on recency. Per-entity config with discussion-level defaults.
- **Interactive user input.** AI participants can pause mid-turn to request input
  from the human user via the `ask_user` tool. Uses `asyncio.Future` to block
  the tool loop until the frontend submits the response.
- **MCP expert plugins.** External tools exposed via MCP servers can be wrapped
  as consultable expert entities, extending capabilities without modifying core
  code.
- **MCP server for AI agents.** Consensus itself is an MCP server
  (`consensus-mcp`), giving external AI agents access to discussions, memories,
  the knowledge graph, and the ability to trigger full automated discussions.
- **Cost tracking.** Per-message cost calculation using OpenRouter pricing data,
  with fuzzy model name matching and automatic cache refresh.
- **Composable discussion methods.** Structured methods are assembled
  declaratively from reusable `PhaseHandler` instances. Each handler
  encapsulates prompts, response processing, state init, and advancement logic
  for one phase. New methods can be created by composing existing handlers.
  Structured phases force a tool call (`structured_output.py`), so their AI
  participants need tool-capable models; humans get a schema-driven form.
- **Errors are shown, classified and safe.** A failed turn becomes a
  transcript notice and a result tagged `error_kind` (`provider`, `config`
  or `internal`); text shown to a model, transcript or browser names the
  exception class, never its message (`error_text.public_error`). See
  `HANDOVER.md` for the contracts.
- **Guarded URL fetches.** Every user- or AI-supplied URL goes through
  `http_fetch.fetch_capped()` with the `require_public_host()` SSRF guard,
  and connections are pinned to the addresses the guard checked.

---

*This manual reflects the codebase as of December 2026. If you find it out of
date, please update it as part of your contribution.*
