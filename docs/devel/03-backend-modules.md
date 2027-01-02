# 3. Backend Modules

[Back to index](programmer-manual.md) | [Previous: Architecture](02-architecture.md) | [Next: Frontend](04-frontend.md)

---

## `app.py` -- The Orchestrator

`ConsensusApp` is the **central controller**. Both the web server and the
desktop bridge delegate to this class. It owns the `Database`, the current
`Discussion`, the `Moderator`, and the `ToolRegistry`.

**Module decomposition:** `ConsensusApp` methods are split across domain modules
to keep file sizes manageable:
- `app_providers.py` — provider management
- `app_entities.py` — entity CRUD
- `app_discussion_setup.py` — discussion creation & configuration
- `app_discussion_roles.py` — participant roles: single devil's advocate,
  its auto-assigned tools and last place in the turn order
- `app_discussion_rotation.py` — `update_rotation()`: every mid-discussion
  membership or role change goes through it, so `turn_order`,
  `base_turn_order`, the `_turn_order`/`_turn_index` bookkeeping and
  `discussion_members.turn_position` stay in step (issue #104); the
  writes are one transaction (#107), and a failed save restores the
  in-memory discussion from `snapshot_rotation()` and returns an error
  (#147)
- `app_discussion_flow/` — turn flow package: `submissions.py` (human and
  moderator message submission), `turns.py` (AI generation, turn
  completion, reassignment), `method_switch.py` (the Triage handoff and
  its recovery path), `conclusion.py` (mediation, final synthesis) and
  `helpers.py` (pass detection, error classification and description,
  `post_notice`, `save_method_state`, cost, turn order).
  The package re-exports the public API, so
  `from consensus.app_discussion_flow import complete_turn` works unchanged
- `app_discussion_state.py` — load (`discussion_from_db`), pause, resume,
  reopen, continue, export, delete/restore, reset

These modules contain standalone functions that `ConsensusApp` delegates to.

**Mixins (`app_api/`, issue #61):** `ConsensusApp`'s public methods are
grouped into mixin classes it inherits from, the same way `Database`
composes the `db/` mixins: `mcp_experts.py` (MCP servers, expert
definitions, `consult_expert`), `catalog.py` (providers, entities,
prompts), `discussion.py` (roster/topic/method/context-strategy setup and
the turn lifecycle), `history.py` (load, pause/resume/reopen, ask_user
input, reset), `tool_assignments.py`, `documents.py` and `images.py`.
`app.py` itself keeps construction, tool registration, BYOK key
resolution, the event emitter and `get_state()`. The mixins own no
state; each docstring lists the attributes it expects from the host.

**Initialisation** (abridged from `app.py`):
```python
class ConsensusApp(MCPExpertsMixin, CatalogMixin, DiscussionMixin, HistoryMixin,
                   ToolAssignmentsMixin, DocumentsMixin, ImagesMixin):
    def __init__(self, db_path=""):
        self.db = Database(db_path or get_db_path())  # db.pricing is the PricingCache
        self._refresh_pricing_if_needed()
        self.db.purge_deleted_discussions()
        self.discussion = Discussion()
        self.tool_registry = ToolRegistry(db=self.db)
        self.moderator = Moderator(self.discussion, self.db, key_resolver=...,
                                   tool_registry=self.tool_registry, progress_callback=...)
        self._on_update = None          # callback for push-based state updates
        self._event_listeners = {}      # lightweight event emitter
        self._mcp_providers = {}        # active MCP server connections
        self._pending_user_inputs = {}  # ask_user futures awaiting the human
        self.memory_available = False   # ... and documents_/images_/
                                        # python_tools_available: set by _init_*_tools
        self._init_builtin_tools()      # web search; consult_expert / list_available_experts
        self._init_interactive_tools()  # ask_user
        self._init_memory_tools()       # memory tools
        self._init_document_tools()     # document RAG
        self._init_image_tools()        # image tools
        self._init_python_tools()       # execute_python, install_python_package
        self._load_mcp_config()         # load MCP servers from config files (mcp_config.py)
```

**Tool packages that fail to load (#96):** the four `_init_*_tools` methods
go through `_load_tool_package(label, build)`, which catches an exception
from the package's import and construction only, logs it, and leaves the
matching `*_available` flag `False`. `get_state()["tool_load_failures"]`
lists those labels and the Profiles tab shows them, so a broken install is
reported rather than crashing startup or silently dropping tools. The
pricing cache refreshes in a background thread when stale; lookups never
download inline (see [contracts.md](contracts.md), "Pricing downloads").

**Update callback:** `set_update_callback(callback)` registers a function
that receives the full state dict whenever something changes. The desktop
bridge uses this to push state to the webview via `evaluate_js`. The web
server doesn't use it -- it returns state in each HTTP response instead.

**Event emitter:** `on(event, handler)`, `off(event, handler)` and
`emit(event, data)` provide a lightweight pub/sub system for real-time
notifications. Two events exist: `tool_progress` (tool-loop and expert
progress) and `user_input_request` (`ask_user` and
`install_python_package` approval). The SSE endpoint and the desktop bridge
forward both to the frontend.

**Shutdown:** `shutdown()` closes every MCP provider connection; the web
server calls it on cleanup.

**`get_state()`** assembles the complete frontend state:
`self.discussion.to_dict()` plus:

| Key | Contents |
|-----|----------|
| `providers`, `saved_entities`, `prompts`, `discussions_history` | Catalog data for the setup tabs (provider keys stripped, see BYOK) |
| `tool_providers`, `mcp_servers`, `experts` | Registered tool providers, MCP servers, expert definitions |
| `discussion_images` | Images of the discussion (or those pending during setup) |
| `member_context_configs`, `embedding_available` | Per-member context strategy and whether semantic context can work |
| `tool_load_failures` | Labels of tool packages that failed to load (#96) |
| `log_pointer` | `error_text.log_pointer()` for this reader; ends the tool-load notice (#183) |
| `track_evidence_phase` | Whether the current phase tracks evidence (gates "Attach evidence") |
| `current_input_spec` | Form spec for a human speaker in a structured phase (#57), else `None` |
| `panel_advisory` | Same-model panel warning for methods that assume independent estimators |
| `pending_method_switch` | A blocked Triage handoff awaiting the recovery dialog |
| `pending_user_input` | An open `ask_user` request (so a reload can show it again) |

Lifecycle methods whose result the frontend passes to `onStateUpdate()`
return `get_state()`, never `discussion.to_dict()`, which lacks these keys.

### Method groups

| Group | Methods |
|-------|---------|
| **Provider management** | `add_provider`, `update_provider`, `delete_provider`, `get_providers`, `fetch_models` |
| **Entity management** | `save_entity`, `delete_entity`, `reactivate_entity`, `get_entities`, `get_inactive_entities` |
| **Prompt management** | `save_prompt`, `delete_prompt`, `get_prompts` |
| **Discussion setup** | `add_to_discussion`, `remove_from_discussion`, `set_moderator`, `set_participant_role`, `set_topic`, `set_cost_limit`, `list_discussion_methods`, `set_discussion_method`, `recommend_method`, `set_default_context_strategy`, `set_member_context_strategy` |
| **Discussion lifecycle** | `start_discussion`, `submit_human_message`, `submit_human_structured_message`, `submit_moderator_message`, `generate_ai_turn`, `complete_turn`, `reassign_turn`, `retry_method_switch`, `continue_discussion`, `mediate`, `conclude_discussion`, `pause_discussion`, `resume_discussion`, `reopen_discussion` |
| **Interactive input** | `submit_user_input`, `cancel_user_input` (answers to an AI's `ask_user` call) |
| **Tool management** | `list_available_tools` (async), `get_entity_tools`, `assign_tool_to_entity`, `remove_entity_tool`, `set_discussion_tool_override` |
| **MCP server management** | `add_mcp_server`, `get_mcp_servers`, `update_mcp_server`, `delete_mcp_server`, `test_mcp_connection`, `connect_mcp_server` |
| **Expert definitions** | `save_expert_definition`, `get_expert_definitions`, `consult_expert` |
| **Document management** | `add_document`, `add_document_from_url`, `get_discussion_documents`, `remove_document`, `delete_document` |
| **Image management** | `add_image`, `add_image_from_url`, `get_discussion_images`, `remove_discussion_image`, `get_image_data`, `delete_image` |
| **Cost tracking** | Automatic via `PricingCache` during message generation |
| **Events** | `on`, `off`, `emit` — lightweight pub/sub for real-time updates |
| **Lifecycle of the app** | `set_update_callback`, `shutdown` |
| **BYOK** | `set_request_api_keys`, `clear_request_api_keys`, `resolve_provider_api_key` |
| **History / export** | `load_discussion`, `get_export_data`, `delete_discussions`, `restore_discussion`, `resolve_outcome`, `reset` |

### Entity soft-delete

`delete_entity()` implements smart deletion:
- If the entity is **not** referenced in any past discussion: hard-delete from DB
- If the entity **is** referenced: soft-delete (set `active=0`) to preserve
  foreign key integrity
- Returns `{"deleted": true}` or `{"deactivated": true}` to inform the UI

`reactivate_entity()` reverses a soft-delete. `get_inactive_entities()` returns
all deactivated profiles for the reactivation UI.

### Pause and resume

- `pause_discussion()` -- cancels pending `ask_user` requests, sets status to
  `paused` and posts a `-- Discussion paused --` system message. A paused
  discussion still records free-text human messages (issue #60) but does not
  advance the turn.
- `resume_discussion()` -- restores status to `active` and posts a system
  message; if the round or cost budget is exhausted it raises both
  (`_increase_budgets`) so the discussion can go on.
- `reopen_discussion()` -- moves a `concluded` discussion to `paused` (with
  raised budgets), so participants can be managed before resuming.
- `continue_discussion(content)` -- reopens a `concluded` discussion as
  `active` with a new human contribution. Both give a method whose last phase
  is finished one more full round, and announce its new result if the method
  has a completion message (#212).

Participants can be added or removed, and roles changed, in a started
discussion; every such change goes through
`app_discussion_rotation.update_rotation()` (see [contracts.md](contracts.md),
"Speaking rotation after start").

### BYOK (Bring Your Own Key)

In web mode, API keys can be provided per-request (essential in multi-user
deployments, where a key set on the server serves only the unmodified built-in
providers):
- `set_request_api_keys(keys_dict)` -- stores keys in a `contextvars.ContextVar`
  (request-scoped, no cross-request leakage)
- `clear_request_api_keys()` -- clears the context var after the request
- `resolve_provider_api_key(provider_id)` -- checks BYOK keys first, falls
  back to environment variables

**Security:** `_provider_for_frontend()` strips the `api_key_env` field from
provider data before sending it to the frontend, replacing it with a boolean
`has_key` flag.

---

## `server/` -- Web Mode (aiohttp)

`launch_web(host, port, multi_user)` (`app_factory.py`) loads `.env`, builds
the app with `create_web_app()` and serves it until interrupted.
`create_web_app()` is also what the route tests drive (`tests/test_server_*`
through aiohttp's `TestClient`).

| Module | Contents |
|--------|----------|
| `app_factory.py` | `create_web_app()` (route table, `/eval/` mount, `on_startup`/`on_cleanup`), `launch_web()` |
| `context.py` | `ServerContext` (all per-server state), `CTX_KEY`, `build_context()`, `get_app_for_request()`, `session_app()`, cookie/token/BYOK-header helpers, `client_ip()` (the key of the per-client limits; `load_trusted_proxies()`, `resolve_client()`), `prune_stale()` |
| `middleware.py` | The middleware stack (`MIDDLEWARES`) |
| `routes_api.py` | `handle_api()`: the `POST /api/{method}` dispatch |
| `routes_auth.py` | `/auth/*`: password sign-in, profile, OAuth |
| `routes_documents.py` | `/api/memory/*`, `/api/documents/*` |
| `routes_images.py` | `/api/images/*` |
| `routes_misc.py` | `/health`, `/api/events` (SSE), static files |
| `request_io.py` | `read_json_object()`, `non_string_field()`, `read_upload()` |
| `constants.py` | Limits, cookie/header names, `IMAGE_SERVE_CSP` |

Handlers are module-level functions; the state they share (the shared app or
`SessionManager`, `AuthManager`, allowed origins, limiter tables) is one
`ServerContext` stored on the aiohttp app, read with `request.app[CTX_KEY]`.
Tests patch a setting in the submodule that reads it (e.g.
`middleware.RATE_LIMIT_MAX`, `routes_auth.LOGIN_RATE_LIMIT_MAX`).

### Single-user vs multi-user

When `multi_user=False` (default), a single `ConsensusApp` is shared by all
clients (suitable for local/desktop use). When `multi_user=True`, each browser
session gets its own `ConsensusApp` via `SessionManager`, identified by a
`consensus_sid` cookie, and `/api/*` requires a signed-in user.

### Middleware stack (applied in order)

| Middleware | Purpose |
|------------|---------|
| `log_reader_middleware` | Sets `error_text.operator_holds_log`: in `--multi-user` an error points the visitor to the server operator, not to a log they cannot open (#160) |
| `visitor_urls_middleware` | Sets `visitor_urls.public_hosts_only`: in `--multi-user` the AI, MCP HTTP and embedding clients built for the request reach public hosts only (#185, #186) |
| `security_headers_middleware` | Adds `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` |
| `cors_middleware` | Rejects `/api/` requests from an unknown `Origin`. The local origin (`http://host:port`) and `CONSENSUS_ALLOWED_ORIGINS` are allowed |
| `rate_limit_middleware` | Per-client limit (`RATE_LIMIT_MAX` = 120 per `RATE_LIMIT_WINDOW` = 60 s) on `/api/`, keyed on `context.client_ip()`, never on a client-supplied cookie |
| `csrf_middleware` | A `POST` to `/api/` or `/auth/` must be `application/json` **or** carry the `X-Consensus-Request` header (`CSRF_HEADER`, sent by the frontend on multipart uploads). A cross-site form can send neither. Excludes `/auth/oauth/callback/` (Apple's `form_post`) |
| `auth_middleware` | In multi-user mode, enforces authentication on `/api/*` and resolves the user for `/auth/me`. Token from `Authorization: Bearer` (wins) or the `consensus_auth` cookie; the user goes in `request["auth_user"]` |

### BYOK request flow

The frontend may send API keys via an `X-API-Keys` header (JSON-encoded map
of `provider_id -> key`). `handle_api`:
1. Extracts keys via `extract_api_keys(request)` (malformed header → none)
2. Sets keys via `app.set_request_api_keys()` before the call
3. Clears keys via `app.clear_request_api_keys()` in a `finally` block

Keys are never logged or persisted.

### API routing

All API calls are `POST /api/{method}` where `{method}` maps to a key in the
`handlers` dict in `handle_api()`, whose lambdas build a `functools.partial`
of a `ConsensusApp` method with arguments (and defaults) from the JSON body.
The call is checked against the method's signature before it runs, so a
missing key, an unconvertible or overflowing number, or a keyword argument a
fixed-signature method does not take is a 400 (`Invalid arguments for
<method>: ...`; a `**kwargs` method such as `update_provider` ignores unknown
keys); an exception raised inside the method is logged and is a 500 whose
error names only the exception class (`error_text.public_error`, #92 -- the
message may hold a credentialed URL or a file path). A body that is not a
JSON object is a 400; an unknown method is a 404; a `--multi-user` server at
session capacity answers 503. `tests/test_server_api.py` pins every entry's
forwarded arguments, and its `DISPATCH` must name exactly the table's keys.

If a handler returns a coroutine (e.g., `generate_ai_turn`), it is awaited.

**Response format:** Every successful API response wraps the result:
```json
{"result": <return value>, "state": <full app state>}
```

This means the frontend always receives the latest state after any mutation.

The memory/document/image routes and the SSE stream start with
`session_app(request)`, which returns the request's app or the response to
send instead: 401 without a signed-in user, 400 (`NO_SESSION_ERROR`) when
`--multi-user` has no live session for the cookie. They never create a
session (`SessionManager.lookup()`), because they cannot set its cookie.
Uploads go through `read_upload()`, which lifts aiohttp's 1 MiB body limit to
`MAX_DOCUMENT_BYTES` / `MAX_IMAGE_BYTES` for that read only; malformed ids and
bodies are 400s.

### Session cookies

In multi-user mode, every `/api/{method}` reply that has a session (errors
included; the capacity 503 has none) sets a `consensus_sid` cookie (httponly,
SameSite=Lax, `Secure` when `CONSENSUS_ALLOWED_ORIGINS` is set); it is the
only route that creates a session. A malformed incoming id is replaced. The
frontend opens the SSE stream only after its first `get_state` call, so a
first visit's stream joins the session that call created. At the next
keepalive after its session is evicted, the stream sends `session_expired`
(the page shows a notice) and ends. If a dispatch call has already re-created
the session, EventSource's reconnect joins it; otherwise the reconnect gets
the no-session 400 and closes, and the frontend calls `get_state` (creating
the next session) and reopens it, with exponential backoff and a notice after
`SSE_REOPEN_MAX_ATTEMPTS` failures. Keepalives do not extend the session's
TTL. Migrations re-run for a database file deleted by eviction and re-created
at the same path.

### Authentication (multi-user mode)

When `multi_user=True`, `build_context()` creates an `AuthManager` with a
dedicated `auth.db` database. Auth endpoints are registered under `/auth/*`
(separate from `/api/*`).

- **Login rate limiting:** Per-email brute-force protection (5 failed attempts
  per 5-minute window). State is in-memory, resets on restart, and stale
  entries are pruned once per window.
- **Token handling:** Auth tokens are set as httpOnly cookies only — never
  returned in JSON response bodies.
- **Profile updates:** `handle_auth_update_profile` accepts only
  `display_name` and `avatar_url`. Email is never editable (see the
  Authentication doc).
- **OAuth redirect URI:** Derived from `CONSENSUS_BASE_URL` env var (not
  request headers) to prevent host header injection.

For full auth endpoint reference, see [Authentication](11-authentication.md).

### SSE endpoint

`GET /api/events` provides a Server-Sent Events stream for real-time updates:
- Content-Type: `text/event-stream`
- Emits `tool_progress` (MCP/tool progress) and `user_input_request`
  (ask_user, package-install approval) events, and in `--multi-user` a final
  `session_expired` event once the session has been evicted
- Keepalive comments every `SSE_KEEPALIVE_SECONDS` (30 s)
- Queue-based event dispatch per connected client
- Graceful cleanup on client disconnect

The SSE endpoint subscribes with `ConsensusApp.on(...)` and unsubscribes when
the client goes away.

### Non-API endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/health` | GET | Health check (returns `{"status": "ok"}` or `{"status": "ok", "active_sessions": N}` in multi-user mode) |
| `/api/events` | GET | Server-Sent Events stream for real-time progress updates |
| `/auth/*` | Various | Authentication endpoints (register, login, logout, OAuth). See [Authentication](11-authentication.md) |
| `/eval/` | Various | Evaluation UI — single-user only, never mounted in multi-user mode |

---

## `auth/` -- Authentication

The auth package (`constants`, `models`, `passwords`, `database`, `oauth`,
`mailer`, `manager`) provides email/password registration, optionally
confirmed by email and with password reset by email, and OAuth sign-in
(GitHub, Google, LinkedIn, Apple). It is only used in multi-user web mode.

**Key classes:**
- `AuthDatabase` — SQLite persistence for users, tokens, OAuth state, OAuth
  identities and mailed links (separate `auth.db` file)
- `AuthManager` — high-level API: register (or request and confirm a
  registration by email), reset a password by email, login, logout, OAuth
  callback
- `User` — dataclass with `to_dict()` (excludes `password_hash`)

**Security highlights:**
- PBKDF2-SHA256 with 600k iterations for password hashing; the hash records
  its cost (`pbkdf2_sha256$<iterations>$<salt>$<hash>`) and is upgraded on
  login when the configured cost rises. Hashing runs off the event loop
- `hmac.compare_digest()` for timing-safe password verification
- `secrets.token_urlsafe(32)` for token generation
- SHA-256 hashed token storage
- Multiple OAuth identities per user via `user_oauth_identities` table

For full details, see [Authentication](11-authentication.md).

---

## `session.py` -- Multi-User Session Management

`SessionManager` manages per-user `ConsensusApp` instances for multi-user
deployments.

**Key design:**
- Each session gets its own `ConsensusApp` and SQLite database file stored in a
  configurable directory (`CONSENSUS_SESSION_DIR` env var or
  `<data_dir>/sessions/`)
- Sessions are identified by cryptographically random URL-safe tokens
  (validated by regex: `^[A-Za-z0-9_-]{20,64}$`)
- Sessions expire after `DEFAULT_SESSION_TTL` (24 hours) of inactivity
- Maximum concurrent sessions capped at `DEFAULT_MAX_SESSIONS` (100)
- A background asyncio task runs cleanup every 5 minutes, removing expired
  sessions and their SQLite files

**Key methods:**

| Method | Purpose |
|--------|---------|
| `get_app(session_id)` | Async. Returns the `ConsensusApp` for a session (creates if new), or `None` if at capacity |
| `lookup(session_id, touch=True)` | Returns an existing session's app without creating one (memory/document/image routes and SSE) |
| `is_valid_session_id(sid)` | Validates session ID format |
| `active_count` | Property: number of live sessions (reported by `/health`) |
| `start_cleanup_loop()` | Starts the periodic background cleanup task (`CLEANUP_INTERVAL`, 300 s) |
| `stop()` | Async. Stops the cleanup loop and closes every session's app |

---

## `desktop/` -- Desktop Mode (pywebview)

The desktop mode uses pywebview to render the same HTML/CSS/JS in a native
window. The key challenge is bridging pywebview's synchronous JS-to-Python
calls with the async application methods.

**`DesktopBridge`** (`desktop/bridge.py`) is the JS API. Every public
method (no leading underscore), inherited ones included, is registered
with `window.expose` (`exposed_functions()`) and becomes callable from
JavaScript as
`window.pywebview.api.<method_name>(...)`. The class holds the event-loop
plumbing, `get_state` and state pushes, image data URLs and the evaluation
server; the rest come from one mixin per UI area: `catalog.py` (providers,
entities, prompts, tools, MCP servers, experts, memory config),
`discussion.py` (setup, turn lifecycle, history) and `files.py` (documents,
images, export, native file dialogs). The bridge is deliberately not
passed as `js_api`: pywebview dispatches a `js_api` call by walking the
dotted name with `getattr`, private names included, so page script could
reach `_app.db` (#125). `tests/test_desktop_bridge_api.py` pins the exposed
set against the frontend's `pywebview.api` calls and drives pywebview's
real dispatcher to check that private paths do not resolve.

**Async bridging:** A background `asyncio` event loop runs in a daemon thread.
Async methods are submitted with `asyncio.run_coroutine_threadsafe()` and
blocked on with `future.result(timeout=180)`.

```python
def _run_async(self, coro):
    future = asyncio.run_coroutine_threadsafe(coro, self._loop)
    return future.result(timeout=ASYNC_BRIDGE_TIMEOUT)
```

**Push-based updates:** `_push_state()` calls `window.evaluate_js()` to
invoke `onStateUpdate(state)` in the frontend whenever state changes.
`tool_progress` and `user_input_request` events are pushed the same way to
`window.onToolProgress` / `window.onUserInputRequest`.

**Tool bridge methods:** `DesktopBridge` includes methods for tool management:
`list_tools()`, `get_entity_tools()`, `assign_tool()`, `remove_tool()`,
`set_tool_override()`. They forward to `ConsensusApp.list_available_tools()`,
`get_entity_tools()`, `assign_tool_to_entity()`, `remove_entity_tool()` and
`set_discussion_tool_override()`.

**MCP/Expert bridge methods:** `DesktopBridge` exposes MCP server and expert
management: `get_mcp_servers()`, `add_mcp_server()`, `update_mcp_server()`,
`delete_mcp_server()`, `test_mcp_connection()`, `save_expert_definition()`,
`get_expert_definitions()`, `consult_expert()`. Async methods (delete, test,
consult) are wrapped in `_run_async()`.

**Document bridge methods:** `upload_document()` (opens a file picker),
`add_document_from_url()`, `get_discussion_documents()`, `remove_document()`,
`delete_document()`.

**Image bridge methods:** `upload_image()` (opens a file picker for
PNG/JPEG/GIF/WebP), `add_image_from_url()`, `get_discussion_images()`,
`remove_image()`, `delete_image()`, and `get_image_data_url()` (a base64
data URL, since the webview cannot fetch `/api/images/file/...`).

**Other bridge methods:** `get_memory_config()`, `save_memory_config()`,
`test_memory_connection()` (the web mode's `/api/memory/*` routes),
`get_export_data()` and `save_file()` (native save dialog for exports), and
`open_evaluation()` (starts the evaluation UI on a local port and opens it in
the browser).

**`launch_desktop()`** (`desktop/launcher.py`) creates the pywebview window (1280x800, min 900x600)
pointing at `static/index.html`, wires up the bridge, and starts the webview
event loop.

---

## Shared helper modules

Small modules several packages rely on. The contracts each one carries are
in `HANDOVER.md`; keep them when you touch a caller.

| Module | What it provides |
|--------|------------------|
| `error_text.py` | `public_error(summary, exc)` -- the text a catch-all shows a model, transcript or browser: `"<summary> (<ExceptionClass>)"` (plus `, HTTP <code>` for an `httpx.HTTPStatusError`), never the exception's message, which may hold a credentialed URL or a file path. `PublicMessageError` marks an error we word ourselves (e.g. `ConfigurationError`, `MemoryUnavailableError`); it shows as `"<summary>: <message>"`. Log the full exception, show this (#92). `log_pointer()` says who can find those details: the local user, in `--multi-user` the server operator (`operator_holds_log`, set for every route by `server.middleware.log_reader_middleware`, #160), or stderr in a program without a log file (`logs_to_stderr`, set by `consensus-mcp` and the evaluation CLIs, #183). `tool_load_failure(package)` words a tool package that failed to load |
| `background.py` | `spawn_background(coro, description)` -- fire-and-forget asyncio task that keeps a strong reference and logs its exception. Use it for every background pass (document embedding, memory indexing) |
| `dbkey.py` | `scoped_key(db, row_id)` -> `(db_path, row_id)`. Process-global bookkeeping (in-flight markers, failure records) must be keyed by it: in `--multi-user` every session's first row is id 1 |
| `http_fetch.py` | `fetch_capped(url, *, max_bytes, timeout, guard, deadline, ...)` -- the one URL-fetch policy: retries transient faults (timeouts, DNS, 408/425/429, most 5xx) with exponential backoff, honours `Retry-After` up to `FETCH_MAX_RETRY_AFTER`, enforces a streaming size cap and an optional total deadline, and runs `guard` on every redirect hop. `require_public_host(url)` is the SSRF guard (all document, image and `fetch_webpage` fetches pass it, in every mode); `redact_url()` strips query and userinfo for logs. Raises `FetchRejected` / `FetchTooLarge` / `FetchUnavailable` (all `FetchError`) |
| `http_retry.py` | `get_with_retry(client, url)` -- a GET on the caller's own client for a request a user is waiting on: a timeout, a connection that failed or dropped (`TRANSIENT_ERRORS`) or a transient status (`http_fetch.is_retryable_status`) is tried again, `GET_MAX_RETRIES` attempts in all, with exponential backoff or the server's longer `Retry-After`; no retry starts once the wait would end past `GET_RETRY_BUDGET`. The budget does not bound the last attempt: the client's timeout does. The response or exception comes back unchanged. The pure `retry_wait()` holds the policy. Used by `AIClient.list_models` (#190) |
| `http_pinning.py` | `pinned_transport(pins)` -- an httpx transport whose connections go only to the addresses the guard checked, so DNS rebinding cannot reach an internal host; TLS still verifies the hostname. Not used when an env/system proxy is configured (#102) |
| `visitor_urls.py` | What a `--multi-user` visitor's URL may reach (#185, #186): `public_hosts_only` (a `ContextVar` the server sets per request), `public_host_guard(url)` (`require_public_host`, raising `ConfigurationError` for a refused host and `httpx.ConnectError` for one that does not resolve) and `visitor_client_kwargs(public_only)`, the `httpx.AsyncClient` arguments `AIClient`, `MCPHTTPToolProvider` and `EmbeddingClient` (bar the seeded endpoint) add |
| `header_values.py` | `require_sendable(value, what)` -- refuses an API key or header value no HTTP request can carry, without quoting it; h11's own error holds the whole header (#195) |
| `ai_response.py` | Pure parsing of completion bodies; `AIResponseFormatError` types a provider's unusable HTTP 200 body at the parse site |
| `structured_output.py` / `structured_input.py` | Forced tool-call generation for structured phases (bounded validation retries; non-tool-capable models rejected at setup) / the form spec (`current_input_spec`) for a human in such a phase |
| `evidence.py` | Evidence-tracked phases (#28): classifies each turn as grounded (tool-sourced or inline citation) or reasoning-based, logs it in `method_state["evidence_log"]` and annotates, never rejects |
| `token_utils.py` | `estimate_tokens()` and friends (chars/4) for the `token_window` context strategy |
| `mcp_config.py` | Loads MCP server definitions from JSON/TOML config files at startup and merges them into the `mcp_servers` table |
| `frozen.py` | `is_frozen()` and `worker_command()` -- how to launch `sandbox_worker.py` from a checkout or a PyInstaller bundle |

### Failed turns and notices

`app_discussion_flow.helpers.classify_flow_error(exc)` sorts every flow
failure into `provider`, `config` or `internal` (only `internal` asks the user
to file a bug). A failed AI turn posts a transcript notice through
`helpers.post_notice()` (the in-memory message first, then a guarded DB
write) and returns `skipped`, `error`, `error_kind` and, if the notice could
not be saved, `notice_unsaved`. `conclude_discussion` returns
`conclusion_error` and still concludes. Add new failure modes to the
classifier, not to the notice wording. Details: `HANDOVER.md`, "Flow error
visibility".

---

## `__main__.py` -- Entry Point

Calls `load_env()` to load `~/.consensus/.env` and `setup_logging()`, parses
command-line arguments (`--web`, `--host`, `--port`, `--multi-user`,
`--debug`), and dispatches to either `launch_web(host, port, multi_user)` or
`launch_desktop(debug)`. Prints a helpful error if `aiohttp` or `pywebview`
cannot be imported (a broken install; both are regular dependencies).
`consensus-mcp` is a separate entry point (`mcp_server:main`, see
[MCP Server](14-mcp-server.md)).

---

[Next: Frontend](04-frontend.md)
