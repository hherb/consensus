# 7. API Surface Reference

[Back to index](programmer-manual.md) | [Previous: Data Flow and Lifecycle](06-data-flow-and-lifecycle.md) | [Next: Tool Use](08-tool-use.md)

---

## REST API (Web Mode)

All dispatch calls are `POST /api/{method}` with a JSON object body; the
table lives in `server/routes_api.py` (`handle_api`). Fields marked `?` are
optional. "Full state" means `get_state()`. Most methods report a domain
failure as a successful reply whose result is `{"error": "..."}`.

### State

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `get_state` | *(none)* | Full application state |

### Providers

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `add_provider` | `name`, `base_url`, `api_key_env?`, `api_key?` | Provider dict (`api_key_env` replaced by `has_key`). `api_key_env` must be UPPER_SNAKE_CASE; `api_key` is refused in `--multi-user` |
| `update_provider` | `provider_id`, `name?`, `base_url?`, `api_key_env?`, `api_key?` | `true`. An empty `api_key_env` keeps the stored one; a changed one must be UPPER_SNAKE_CASE; `api_key` is refused in `--multi-user` |
| `delete_provider` | `provider_id` | `true` |
| `fetch_models` | `provider_id` | `{models}`: the model ID strings. When the list could not be fetched `models` is empty and `error` says why (#187) |

### Entities

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `save_entity` | `name`, `entity_type`, `avatar_color?`, `provider_id?`, `model?`, `temperature?`, `max_tokens?`, `system_prompt?`, `entity_id?` | Entity dict |
| `delete_entity` | `entity_id` | `{"deleted": true}` or `{"deactivated": true}` |
| `reactivate_entity` | `entity_id` | `true` |
| `get_inactive_entities` | *(none)* | List of entity dicts |

### Prompts

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `save_prompt` | `prompt_id?`, `name`, `role`, `target`, `task`, `content` | Prompt dict. `task` must be one of `db.prompts.PROMPT_TASKS` |
| `delete_prompt` | `prompt_id` | `true` |

### Discussion Setup

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `add_to_discussion` | `entity_id`, `is_moderator?`, `also_participant?`, `participant_role?` | Entity dict |
| `remove_from_discussion` | `entity_id` | `true` |
| `set_moderator` | `entity_id`, `also_participant?` | `true` |
| `set_participant_role` | `entity_id`, `participant_role?` (`standard`, `devils_advocate`, Court of Law roles) | Entity dict |
| `set_topic` | `topic` | `true` |
| `list_discussion_methods` | *(none)* | List of method metadata dicts |
| `set_discussion_method` | `method_name` | Method metadata dict (setup only) |
| `recommend_method` | `topic?`, `answer_type?` | `{"recommendations": [...]}` (needs an AI moderator) |
| `set_cost_limit` | `cost_limit?` | Full state |
| `set_default_context_strategy` | `strategy?`, `window_size?` | Full state |
| `set_member_context_strategy` | `entity_id`, `strategy?`, `window_size?` | Full state |

In a started (active or paused) discussion, `add_to_discussion`,
`remove_from_discussion` and `set_participant_role` change the speaking
rotation through `update_rotation()`; a failed save returns `{"error": ...}`
and leaves the discussion as it was.

### Discussion Lifecycle

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `start_discussion` | `moderator_participates?`, `max_rounds?`, `cost_limit?` | Full state |
| `submit_human_message` | `entity_id`, `content` | Message dict |
| `submit_human_structured_message` | `entity_id`, `payload` | Message dict (structured phases, #57) |
| `submit_moderator_message` | `content` | Message dict |
| `generate_ai_turn` | *(none)* | Message dict (includes `tool_calls` if any; `passed`, `warning`), `{"cost_limit_reached": true, ...}`, or a skip notice with `skipped`, `error`, `error_kind`, `notice_unsaved?` |
| `complete_turn` | `moderator_summary?` | `{next_speaker, turn_number, current_round, state}`, or a flag: `awaiting_moderator_summary`, `method_complete`, `max_rounds_reached`, `cost_limit_reached`, `method_switched`, `method_switch_blocked` |
| `reassign_turn` | `entity_id` | `{reassigned_to, state}` |
| `mediate` | `context?` | Message dict, or `{"awaiting_human_moderator": true}` |
| `conclude` | *(none)* | Full state (with `conclusion_error` if the synthesis failed) |
| `pause_discussion` | *(none)* | Full state |
| `resume_discussion` | *(none)* | Full state |
| `retry_method_switch` | *(none)* | Retries a blocked Triage handoff: `method_switched` or `method_switch_blocked` result |
| `reopen_discussion` | *(none)* | Full state (the discussion is now paused) |
| `continue_discussion` | `content` | Full state (concluded discussion reopened as active with this message) |
| `submit_user_input` | `request_id`, `content` | `{"ok": true}` (answers an `ask_user` request) |

### Tools

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `list_tools` | *(none)* | List of `{name, description, parameters, provider}` |
| `get_entity_tools` | `entity_id` | List of tool assignment dicts |
| `assign_tool` | `entity_id`, `tool_name`, `access_mode?` | `true` |
| `remove_tool` | `entity_id`, `tool_name` | `true` |
| `set_tool_override` | `discussion_id`, `entity_id`, `tool_name`, `enabled` | `true` |

### MCP Servers

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `add_mcp_server` | `name`, `description?`, `command?`, `args?`, `env?`, `transport?` (`stdio`/`http`), `url?`, `headers?` | MCP server dict |
| `get_mcp_servers` | *(none)* | List of MCP server dicts, each with `connected` and `connection_error` |
| `update_mcp_server` | `server_id`, `name?`, `description?`, `command?`, `args?`, `env?`, `enabled?`, `transport?`, `url?`, `headers?` | `null` |
| `delete_mcp_server` | `server_id` | `null` |
| `test_mcp_connection` | `server_id` | `{"success": true, "tools": [...]}` or `{"success": false, "error": "..."}` |

### Expert Definitions

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `save_expert_definition` | `entity_id`, `mcp_server_id`, `tool_name`, `description?`, `default_arguments?`, `query_param_name?`, `timeout_seconds?` (default 300) | Expert definition dict |
| `get_expert_definitions` | *(none)* | List of expert definition dicts |
| `consult_expert` | `expert_name`, `query` | `{"content": "...", "is_error": false}` |

### History / Export

| Method | JSON body fields | Returns |
|--------|-----------------|---------|
| `get_export_data` | `discussion_id` | Discussion dict (read-only) |
| `load_discussion` | `discussion_id` | Full state |
| `delete_discussions` | `discussion_ids` | `{"deleted": N, "state": ...}` (soft delete) |
| `restore_discussion` | `discussion_id` | `{"restored": bool, "state": ...}` |
| `resolve_outcome` | `discussion_id`, `outcome` (`"yes"`/`"no"`) | `{"resolved": outcome, "state": ...}`; errors on any other value, a discussion that has not concluded, and any method but Superforecasting |
| `reset` | *(none)* | `true` |

### Memory Configuration

Dedicated REST endpoints (`server/routes_documents.py`). They answer 404 when
the memory tools failed to load.

| Endpoint | Method | Body | Returns |
|----------|--------|------|---------|
| `/api/memory/config` | GET | *(none)* | `memory_config` as a `{key: value}` object |
| `/api/memory/config` | PUT | `{key: value}` (strings or numbers) | `{"ok": true}` |
| `/api/memory/test` | POST | *(none)* | `{"ok": bool, "message": "..."}` (embedding endpoint check) |

### Documents

Documents use dedicated REST endpoints (not the dispatch-style
`/api/{method}`), in `server/routes_documents.py`. They answer 404 when the
document tools failed to load; an ingestion failure is a 400 with its
`error` (typed `DocumentError`s carry an actionable hint). A document dict
carries `summary_status`, `fidelity` and `parse_notes`.

| Endpoint | Method | Body / Params | Returns |
|----------|--------|--------------|---------|
| `/api/documents/upload` | POST | Multipart: `file`, `discussion_id?`, `title?` | Document dict |
| `/api/documents/add-url` | POST | `url`, `discussion_id?`, `title?` | Document dict |
| `/api/documents/{discussion_id}` | GET | *(none)* | `{"documents": [...]}` |
| `/api/documents/{document_id}/{discussion_id}` | DELETE | *(none)* | `{"success": true}` |
| `/api/documents/{document_id}` | DELETE | *(none)* | `{"success": true}` |

### Images

Images use dedicated REST endpoints with multipart upload and file serving
(`server/routes_images.py`).

| Endpoint | Method | Body / Params | Returns |
|----------|--------|--------------|---------|
| `/api/images/upload` | POST | Multipart: `file`, `discussion_id?`, `title?` | Image dict |
| `/api/images/add-url` | POST | `url`, `discussion_id?`, `title?` | Image dict |
| `/api/images/file/{image_id}` | GET | *(none)* | Image binary (with `Cache-Control`, `Content-Disposition` and a sandboxing `Content-Security-Policy`, so an SVG cannot run script in the app's origin) |
| `/api/images/{discussion_id}` | GET | *(none)* | `{"images": [...]}` |
| `/api/images/{image_id}/{discussion_id}` | DELETE | *(none)* | `{"success": true}` |
| `/api/images/{image_id}` | DELETE | *(none)* | `{"success": true}` |

**Security:** Upload endpoints enforce a size limit (HTTP 413):
`MAX_IMAGE_BYTES` (20 MB) for images, `MAX_DOCUMENT_BYTES` (50 MB) for
documents; `read_upload()` raises the body limit for that read only, and
every other route keeps aiohttp's 1 MiB body limit. Multipart uploads must
carry the `X-Consensus-Request` header (CSRF guard). URL fetches go through
`http_fetch.fetch_capped()` with the `require_public_host()` SSRF guard on
every redirect hop and connections pinned to the checked addresses (unless a
proxy is configured). Malformed ids and bodies are 400s. Image serving
includes path traversal protection.

In `--multi-user` mode the memory, document and image routes and the SSE
stream need a signed-in user (401) and an existing session (400,
`NO_SESSION_ERROR`); they never create a session -- only `/api/{method}`
does, and it sets the `consensus_sid` cookie.

### Authentication Endpoints (multi-user mode)

Auth endpoints live under `/auth/` (not `/api/`), so the auth middleware
does not enforce sign-in on them (it only resolves the user for `/auth/me`).
They are protected by the CSRF middleware (except OAuth callbacks).

| Endpoint | Method | Body / Params | Returns |
|----------|--------|--------------|---------|
| `/auth/register` | POST | `email`, `password`, `display_name?` | `{"user": {...}}` + sets cookie. With `CONSENSUS_SMTP_HOST` set only `email` counts: 202 `{"confirmation_sent": true}`, no cookie; 429 after 3 mails in an hour to one address (`+tag` aliases included) or 30 from one client, 503 when the mail fails |
| `/auth/register/pending` | POST | `token` (from the mailed link) | `{"email"}`, the address it confirms; 400 when invalid, expired or already used, 404 without mail |
| `/auth/register/confirm` | POST | `token` (from the mailed link), `password`, `display_name?` | `{"user": {...}}` + sets cookie; 404 without mail |
| `/auth/reset` | POST | `email` | 202 `{"reset_sent": true}`, whether or not the address has an account; 429 after 3 reset mails in an hour to one address (`+tag` aliases and used links included) or 30 mails of either kind from one client, 503 when the mail fails, 404 without mail |
| `/auth/reset/pending` | POST | `token` (from the mailed link) | `{"email"}`, the account it resets; 400 when invalid, expired or already used, or the account is disabled, 404 without mail |
| `/auth/reset/confirm` | POST | `token` (from the mailed link), `password` | `{"user": {...}}` + sets cookie; every other session of the account ends; 404 without mail |
| `/auth/login` | POST | `email`, `password` | `{"user": {...}}` + sets cookie |
| `/auth/logout` | POST | *(none)* | `{"ok": true}` + clears cookie |
| `/auth/status` | GET | *(none)* | `{"auth_required", "authenticated", "user", "oauth_providers", "email_confirmation"}` |
| `/auth/me` | GET | *(none)* | `{"user": {...}}` |
| `/auth/me` | POST | `display_name?`, `avatar_url?` (strings; anything else is ignored -- email is never editable) | `{"user": {...}}` |
| `/auth/oauth/providers` | GET | *(none)* | `{"providers": [...]}` (configured OAuth providers) |
| `/auth/oauth/authorize/{provider}` | GET | *(none)* | Redirect to OAuth provider |
| `/auth/oauth/callback/{provider}` | GET/POST | `code`, `state` | Sets cookie, redirects to `/` |

**Notes:**
- Auth tokens are set as httpOnly cookies only — never in response bodies
- Login is rate-limited: 5 failed attempts per email per 5-minute window
- Profile updates (`POST /auth/me`) use an explicit field allowlist
- Without `--multi-user`, `/auth/status` reports `auth_required: false` and
  the other auth routes answer 404
- Full contracts: [Authentication](11-authentication.md) and
  [Contracts](contracts.md)

### SSE Endpoint

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/events` | GET | Server-Sent Events stream for real-time updates |

Events (`event: <name>` + a JSON `data:` line):

| Event | Data | Sent when |
|-------|------|-----------|
| `tool_progress` | `discussion_id`, `entity_name`, `tool_name`, `message` (+ `progress`, `total` from an MCP expert) | A participant calls a tool, or an expert reports progress |
| `user_input_request` | `request_id`, `discussion_id`, `entity_id`, `entity_name`, `question`, `context` | An AI calls `ask_user`, or `install_python_package` asks for approval; answer with `submit_user_input` |
| `session_expired` | `{}` | `--multi-user` only: the session was evicted; the stream then ends |

```
event: tool_progress
data: {"discussion_id": 3, "entity_name": "Analyst", "tool_name": "web_search", "message": "Using web_search..."}
```

Keepalive comments (`: keepalive`) are sent every `SSE_KEEPALIVE_SECONDS`
(30 s) to prevent connection timeout; they do not extend a session's TTL.

### Non-API Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/health` | GET | Health check: `{"status": "ok"}`, plus `active_sessions` in multi-user mode |
| `/api/events` | GET | Server-Sent Events for real-time updates |
| `/eval/...` | Various | Evaluation UI and its API -- single-user mode only, never mounted with `--multi-user` |
| `/` and `/{path}` | GET | Static file serving from `consensus/static/` (with path traversal protection) |

### Response Format

Every successful API response wraps the result:
```json
{"result": <return value>, "state": <full app state>}
```

This means the frontend always receives the latest state after any mutation.

Errors from the dispatch are `{"error": "..."}` with a status:

| Status | Cause |
|--------|-------|
| 400 | Body is not a JSON object, or the arguments cannot make a valid call (`Invalid arguments for <method>: ...`, naming the field) |
| 401 | `--multi-user` and not signed in |
| 403 | `Origin` not allowed (CORS) |
| 404 | Unknown method |
| 415 | A POST that is neither `application/json` nor carries `X-Consensus-Request` (CSRF) |
| 429 | Per-IP rate limit (`RATE_LIMIT_MAX` per `RATE_LIMIT_WINDOW`) |
| 500 | The method raised; the error names the exception class only (`<method> failed (<ExceptionClass>)`), never its message |
| 503 | `--multi-user` server at session capacity |

### BYOK Header

In web mode, the frontend sends API keys entered in the browser via the
`X-API-Keys` HTTP header as a JSON-encoded map of `provider_id -> key`:
```json
{"1": "sk-abc123", "3": "sk-ant-xyz"}
```
`handle_api` sets them for the call (a request-scoped `ContextVar`) and clears
them afterwards; they are never logged or stored.

---

## pywebview Bridge (Desktop Mode)

The `DesktopBridge` class (`desktop/`) mirrors the same methods. From
JavaScript:

```javascript
const result = await window.pywebview.api.generate_ai_turn();
const state  = await window.pywebview.api.get_state();
const tools  = await window.pywebview.api.list_tools();
```

The method names match the REST API's `/api/{method}` actions (not always
the `ConsensusApp` method behind them), with positional parameters. The
bridge handles sync-to-async conversion internally. Differences from web
mode:

- **No result/state envelope.** A bridge method returns the result itself;
  state arrives through the `onStateUpdate()` push.
- **Exceptions reject the promise** instead of becoming a 500 `{error}`, so
  frontend callers must handle both shapes.
- **Files and dedicated routes become bridge methods:** `upload_document()`
  and `upload_image()` open a native file picker; `add_document_from_url()`,
  `get_discussion_documents()`, `remove_document()`, `delete_document()`,
  `add_image_from_url()`, `get_discussion_images()`, `remove_image()`,
  `delete_image()`; `get_memory_config()`, `save_memory_config()`,
  `test_memory_connection()`; `get_export_data()`.
- **Desktop-only:** `get_image_data_url()` (base64 image for display),
  `save_file()` (native save dialog for exports), `open_evaluation()`.
- **Events** are pushed to `window.onToolProgress()` and
  `window.onUserInputRequest()` rather than over SSE.

Only the bridge's public methods are exposed (`window.expose`, not
`js_api`, #125). A new bridge method also goes into `BRIDGE_API` in
`tests/test_desktop_bridge_api.py`.

---

[Next: Tool Use](08-tool-use.md)
