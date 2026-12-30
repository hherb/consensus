# 9. Prompts, Providers, and Security

[Back to index](programmer-manual.md) | [Previous: Tool Use](08-tool-use.md) | [Next: Contributing](10-contributing.md)

---

## The Prompt Template System

Prompts are stored in the `prompts` table and categorised by three axes:

| Axis | Values | Meaning |
|------|--------|---------|
| `role` | `moderator`, `participant` | Who uses this prompt |
| `target` | `ai`, `human` | Is the user AI or human? |
| `task` | `system`, `turn`, `summarize`, `mediate`, `conclude`, `open`, `guidance` | What the prompt is for |

### Default prompts seeded on first run (9 total)

| Name | Role | Target | Task |
|------|------|--------|------|
| AI Moderator -- System | moderator | ai | system |
| AI Moderator -- Summarize | moderator | ai | summarize |
| AI Moderator -- Mediate | moderator | ai | mediate |
| AI Moderator -- Conclude | moderator | ai | conclude |
| AI Moderator -- Open | moderator | ai | open |
| AI Participant -- System | participant | ai | system |
| AI Participant -- Turn | participant | ai | turn |
| Human Moderator -- Guidance | moderator | human | guidance |
| Human Participant -- Guidance | participant | human | guidance |

### Template variables

Replaced by `Moderator.resolve_prompt()`:

| Variable | Replaced with |
|----------|--------------|
| `{entity_name}` | The speaking entity's name |
| `{topic}` | The discussion topic |
| `{participants}` | Comma-separated list: "Alice (Human), GPT-4 (AI)" |
| `{speaker_name}` | The entity who just spoke (for summaries) |
| `{turn_number}` | Current turn number |
| `{context}` | Additional context (for mediation) |

### Memory tool guidance in prompts

The default AI Participant and AI Moderator system prompts include instructions
for proactive memory tool use (when memory tools are assigned):

- **Before responding:** Use `memory_recall` and `discussion_search` to check
  for relevant context from past discussions
- **After contributing:** Use `memory_store` to save key insights and positions
- **During discussion:** Use `kg_assert` to record conceptual relationships
  and `kg_query` to check established knowledge

The AI Participant turn prompt and AI Moderator conclude prompt also reference
memory tools. Since tools are only available when assigned to the entity, the
memory-related instructions are harmless for entities without memory tools —
the LLM simply has no tools to call.

### Prompt priority

If an entity has a custom `system_prompt` set in its profile, that overrides
the database template for the system prompt. Task prompts (turn, summarize,
etc.) always come from the database.

### How prompts are selected

`Moderator.resolve_prompt(role, target, task)` calls
`Database.get_prompt_by_task()`, which returns the first match ordered by
`is_default DESC`. Default prompts are preferred but user-created prompts for
the same role/target/task combination will be used if they exist.

---

## AI Provider Integration

The system is designed around the **OpenAI chat completions API** as a common
protocol. Any LLM server that implements `/v1/chat/completions` and
`/v1/models` works.

### Provider registry

Providers are stored in the `providers` table. On a fresh database
`db/providers.py` `_seed_default_providers()` inserts:
```
name             | base_url                                                | api_key_env
-----------------+---------------------------------------------------------+------------------
Ollama (Local)   | http://localhost:11434/v1                               |
Anthropic        | https://api.anthropic.com/v1                            | ANTHROPIC_API_KEY
DeepSeek         | https://api.deepseek.com                                | DEEPSEEK_API_KEY
Google Gemini    | https://generativelanguage.googleapis.com/v1beta/openai | GEMINI_API_KEY
Groq             | https://api.groq.com/openai/v1                          | GROQ_API_KEY
Kimi (Moonshot)  | https://api.moonshot.ai/v1                              | MOONSHOT_API_KEY
Mistral          | https://api.mistral.ai/v1                               | MISTRAL_API_KEY
OpenAI           | https://api.openai.com/v1                               | OPENAI_API_KEY
OpenRouter       | https://openrouter.ai/api/v1                            | OPENROUTER_API_KEY
xAI (Grok)       | https://api.x.ai/v1                                     | XAI_API_KEY
Zhipu AI (GLM)   | https://open.bigmodel.cn/api/paas/v4                    | ZHIPU_API_KEY
```

### How an entity connects to a provider

1. Entity profile has a `provider_id` (foreign key to `providers`)
2. When loading an entity, `get_entities()` does a `LEFT JOIN` with
   `providers` to include `base_url` and `api_key_env`
3. `AIConfig.from_db_row()` builds the config, calling
   `resolve_api_key(api_key_env)` to look up the actual key from `os.environ`
4. `Moderator._get_client(entity)` creates an `AIClient(base_url, api_key)`
5. `AIClient.complete()` posts to `{base_url}/chat/completions`

### BYOK (Bring Your Own Key)

In web mode (single- and multi-user), the entity-to-provider flow has an
additional layer:

1. Frontend stores user-provided keys in `sessionStorage`
2. Keys are sent as `X-API-Keys` HTTP header (JSON map: `provider_id -> key`)
3. `handle_api` (`server/routes_api.py`) extracts them with
   `extract_api_keys(request)` (`server/context.py`)
4. `ConsensusApp.set_request_api_keys()` puts them in the request-scoped
   `contextvars.ContextVar` in `app_api/request_keys.py`
5. `ConsensusApp.resolve_provider_api_key()` checks BYOK first, falls back to
   environment variables. In `--multi-user` the fallback reads the variable
   named in the provider's own row, and only when
   `multi_user_policy.server_key_allowed(base_url, api_key_env)` accepts the
   pair, i.e. the provider is an unmodified seeded one (`DEFAULT_PROVIDERS`).
   So a visitor cannot send the operator's key to a host they choose, or read
   an arbitrary environment variable as a "key"; `has_key` uses the same
   filter
6. `clear_request_api_keys()` clears them after the request completes (in a
   `finally` block)

Keys are **never** logged, cached, or written to disk on the server.

### Anthropic special handling

Anthropic's native API uses `x-api-key` header instead of `Authorization:
Bearer`. The `AIClient` detects Anthropic URLs and switches to a separate
`_list_models_anthropic()` method with the correct headers and pagination.

> **Note:** For chat completions, Anthropic is expected to be accessed through
> their OpenAI-compatible proxy, which does use Bearer auth. The special
> handling is only for model listing.

### Adding a new provider type

If a new provider needs special handling beyond the OpenAI-compatible protocol:
1. Add detection logic in `AIClient` (like `_is_anthropic()`)
2. Override the relevant method (`list_models`, `complete`, or `stream`)
3. The rest of the system (prompts, turns, summaries) works unchanged

---

## Security Considerations

These are the security measures currently in place. Contributors should
maintain these invariants:

- **API keys are never stored in the database.** Only environment variable
  names (e.g. `OPENAI_API_KEY`) are persisted. Actual keys live in
  `~/.consensus/.env` with `0600` permissions (`config.py`), or in the
  process environment.

- **Keys are never sent to the frontend.** `_provider_for_frontend()` strips
  the `api_key_env` field and replaces it with a boolean `has_key`. Because
  the edit dialog therefore never knows the variable name, `update_provider`
  treats an empty `api_key_env` as "keep the stored one".

- **Only well-formed `.env` entries are written.** `config.save_api_key`
  refuses a variable name that is not UPPER_SNAKE_CASE and a value holding a
  line break or NUL (`multi_user_policy.check_env_entry`), so a request
  cannot set some other environment variable or add a line to `.env`.

- **`--multi-user` visitors share one process.** `ConsensusApp(multi_user=True)`
  (set by `SessionManager`) refuses `api_key` on `add_provider` /
  `update_provider` (`.env` and `os.environ` are shared by every visitor),
  limits the environment-key fallback as described under BYOK, refuses every
  MCP transport but `http` (anything else launches a local command), runs
  the SSRF guard on HTTP ones, does not load the operator's MCP config file
  (a visitor could read its headers and env, or repoint the URL and be sent
  them), and registers no Python tools (`execute_python` and
  `install_python_package` would run a visitor's code and installs as the
  server). The key and MCP transport checks are pure functions in
  `consensus/multi_user_policy.py`.

- **A visitor's URL reaches public hosts only** (#185). In `--multi-user` a
  visitor chooses a provider's `base_url`, an HTTP MCP server's URL and the
  embedding endpoint. An `AIClient`, `MCPHTTPToolProvider` or
  `EmbeddingClient` built while such a request is served
  (`visitor_urls.public_hosts_only`, set for every route by
  `visitor_urls_middleware` and read once, when the client is built) runs
  `visitor_urls.public_host_guard` before every request and connects only to
  the addresses it checked, as guarded fetches do. A refused host is a
  `ConfigurationError` with our own wording; a host that does not resolve is
  an `httpx.ConnectError`, retried like any connection failure
  (`EmbeddingClient` raises a `MemoryUnavailableError` for both, without a
  retry). Local modes are not guarded: a provider on `localhost` is normal
  there. The seeded embedding endpoint, the operator's Ollama on
  `localhost`, is exempt; another one that is not public is also refused when
  it is saved (#186).

- **An API key that no HTTP header can carry is refused** (#195).
  `header_values.require_sendable()` raises a `ConfigurationError` that does
  not quote the value; httpx's own error holds the whole header, and a failed
  call is logged. `AIClient`, the Brave search and `MCPHTTPToolProvider` (its
  configured headers) call it before they send anything.

- **BYOK keys are never persisted server-side.** In multi-user mode, API keys
  sent via `X-API-Keys` headers are used for the duration of the request and
  never logged, cached, or written to disk.

- **Path traversal protection:** `server/routes_misc.py` resolves static file paths with
  `os.path.realpath()` and checks they start with the static directory prefix;
  `tools_image/storage.py` `_safe_image_path()` does the same for stored
  images.

- **Error text never carries an exception's message.** A catch-all that answers
  the browser, the transcript or a model (the `/api/<method>` 500, tool
  failures, flow notices, MCP and fetch failures) shows
  `error_text.public_error(summary, exc)` — the summary and the exception
  class, plus the HTTP status for an `httpx.HTTPStatusError` — and logs the
  full exception, because the message may hold a credentialed URL or an
  internal file path (#92, #157). Only a `PublicMessageError` (a message we
  word ourselves, such as `ConfigurationError` or `MemoryUnavailableError`)
  keeps its text. A flow error named by class alone adds
  `error_text.log_pointer()`: "details in the application log", or in
  `--multi-user`, where the visitor cannot open it, "the server operator can
  find details in the log" (#160), or in `consensus-mcp` and the evaluation
  CLIs, which write no log file, "details in this program's stderr output"
  (#183). Two exceptions keep an exception's own
  text: a provider error in a flow notice (`describe_turn_error`; not a
  `LocalProtocolError`, which quotes the API key it rejects), and an MCP
  connection failure that is a JSON-RPC error, a timeout, a dropped pipe or a
  stdio launch error. URLs in fetch errors and logs go through
  `http_fetch.redact_url()`.

- **SSRF guard on every URL fetch.** Document, image and `fetch_webpage`
  fetches go through `http_fetch.fetch_capped(..., guard=require_public_host)`
  in every mode (#98): every request, redirect hops included, is refused
  unless all of the host's addresses are public, and the connection is pinned
  to the checked addresses by `http_pinning.pinned_transport()`, so DNS
  rebinding cannot reach an internal host (TLS still verifies the name). When
  an environment or system proxy is set for any scheme, the stock transport
  is kept and the proxy resolves the name (#102). See
  [Tool Use → Image Tools → Security](08-tool-use.md#security).

- **Request validation:** `/api/<method>` binds the JSON body against the
  app method's signature before running it, so a missing or mistyped field
  is a 400 that names the field (`max_rounds must be an integer`, #134, #138)
  rather than a 500. Contract detail: [contracts.md](contracts.md).

- **Desktop bridge exposure:** `launch_desktop` registers only the bridge's
  public bound methods (`desktop.bridge.exposed_functions`) with
  `window.expose`; the bridge is never pywebview's `js_api`, whose dotted-name
  lookup would let page script reach `_app.db` (#125).

- **Served images:** `/api/images/file/<id>` sends `IMAGE_SERVE_CSP`
  (`default-src 'none'; style-src 'unsafe-inline'; sandbox`), so an SVG
  opened directly cannot run script in the app's origin (#99).

- **Security headers:** All responses include `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, and `Referrer-Policy: strict-origin-when-cross-origin`.

- **CORS origin checking:** The web server middleware rejects API requests from
  non-matching `Origin` headers. In multi-user mode, allowed origins must be
  explicitly configured via `CONSENSUS_ALLOWED_ORIGINS`.

- **Rate limiting:** Per-IP rate limiting prevents abuse (120 requests per
  60-second window by default). Behind a reverse proxy, name it in
  `CONSENSUS_TRUSTED_PROXIES`, or all visitors count as one.

- **Session security:** Session IDs are cryptographically random
  (`secrets.token_urlsafe(32)`), validated against a strict regex, and set as
  httponly cookies with `SameSite=Lax`. Sessions expire after 24h of
  inactivity.

- **HTML escaping:** `renderMarkdown()` in `static/utils.js` escapes HTML entities
  before applying Markdown formatting, preventing XSS from message content.

- **SQL injection prevention:** All database queries use parameterised
  statements (`?` placeholders). The one dynamic table name in `_update_row()`
  is validated against a whitelist (`_VALID_TABLES`).

- **Tool execution limits:** Tool calls are subject to a 30-second timeout
  (`TOOL_EXECUTION_TIMEOUT`; interactive and self-timed tools enforce their
  own) and a maximum of 5 iterations per turn. Tool results are treated as
  untrusted content. `execute_python` runs in a restricted subprocess, under
  a macOS Seatbelt profile or, on Linux, bubblewrap where available (see
  [Tool Use → Sandboxed Python Code Execution](08-tool-use.md#sandboxed-python-code-execution)).

### Authentication security (multi-user mode)

- **Password hashing:** PBKDF2-SHA256 with `PASSWORD_HASH_ITERATIONS`
  (600,000, OWASP 2023 recommendation) and 32-byte random salts, stored as
  `pbkdf2_sha256$<iterations>$<salt>$<hash>` so the cost can be raised
  later: a successful login re-hashes an older-cost hash (#127).
  Verification uses `hmac.compare_digest()` for timing-safe comparison. An
  unknown email still costs one PBKDF2 check (`burn_password_check`, #131),
  and login/registration hash in a worker thread, at most
  `PASSWORD_HASH_CONCURRENCY` at once, so they never block the event loop
  (#141). See [Authentication](11-authentication.md).

- **Token storage:** Auth tokens are generated with `secrets.token_urlsafe(32)`
  (256 bits of entropy) and stored as SHA-256 hashes — never plaintext.
  Tokens are set as httpOnly cookies only, never in response bodies.

- **CSRF protection:** A middleware rejects POST requests to `/api/` and
  `/auth/` that are neither `Content-Type: application/json` nor carry the
  `X-Consensus-Request` header (multipart uploads send it). OAuth callbacks
  are exempt (Apple uses `response_mode=form_post`).

- **Login brute-force protection:** Maximum 5 failed login attempts per email
  per 5-minute window. State is in-memory (resets on server restart).

- **Email ownership:** an OAuth sign-up or link needs an email the provider
  says is verified (#128). With `CONSENSUS_SMTP_HOST` set, a password
  registration is confirmed through a mailed link and does not reveal a taken
  address (#139). A forgotten password is reset the same way: the link works
  once, for an hour, and ends every other session of the account.

- **OAuth state tokens:** Cryptographically random, stored in the database
  with a 10-minute TTL, consumed on use (single-use).

- **OAuth redirect URI:** Derived from the `CONSENSUS_BASE_URL` environment
  variable (not request headers) to prevent host header injection attacks.

- **OAuth exchange deadline:** the code exchange runs under
  `SIGN_IN_DEADLINE_SECONDS` (45 s) and writes no user or token if it
  expires (#130).

- **Profile update allowlist:** `POST /auth/me` only accepts `display_name`
  and `avatar_url` — all other fields are silently ignored. The email is
  deliberately not editable: nothing verifies a new address, and OAuth
  links a provider-verified email to the account holding it, so an editable
  email would be an account-takeover path.

- **XSS in OAuth errors:** OAuth error pages use `html.escape()` on
  user-controlled input.

---

[Next: Contributing](10-contributing.md)
