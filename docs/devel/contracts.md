# Contracts to keep: authentication, web server, visitor URLs, model list, URL fetches, tool loading, pricing, rotation, the sandbox worker

Moved verbatim from `HANDOVER.md` (2026-11-25; tool loading and pricing on
2026-12-25; the speaking rotation on 2026-12-27; the model list on 2026-12-28;
URL fetches on 2026-12-29; the sandbox worker on 2027-01-01) to keep the
handover short; the #185 visitor URLs section, with its #187 bullet, the #194
rules of the model list and the #128 and #139 rules of authentication were
written here. Each rule was found by a characterization net during the #61
split or in the follow-up issues named; keep them when touching
`consensus/auth/`, `consensus/server/`, `consensus/http_fetch.py`,
`consensus/http_pinning.py`, `doc_add` in `consensus/tools_document/`,
`ConsensusApp._init_*_tools`, `consensus/pricing.py`,
`consensus/static/model-list.js`, `consensus/http_retry.py`,
`consensus/app_discussion_rotation.py`, the method-state helpers in
`consensus/app_discussion_flow/`, `consensus/tools_python/`,
`consensus/sandbox_worker.py`, `consensus/frozen.py` or `consensus.spec`.

## Authentication (`auth/`, #61 slice 15 — keep these contracts)

The characterization net found eight defects, each fixed in its own commit
before the move. Keep these when touching `consensus/auth/`:

- **Email is never user-editable.** `update_user` allows only
  `display_name`/`avatar_url`. Nothing verifies a changed address, and OAuth
  auto-links a provider-verified email to the account holding it, so an
  edit (or any future "change email" feature without verification) is an
  account-takeover path.
- **A verified OAuth link to a password account clears the password and
  revokes every session**, in the same transaction as the link
  (`link_oauth(..., lock_out_password=True)`). Without mail, registration
  does not verify the email, so the password may belong to a squatter. Repo
  owner's decision (2026-11-15). `users` does not record how an address was
  verified, so a password confirmed by email is cleared too.
- **An unverified provider email neither links nor signs up** (#128, repo
  owner's call, 2026-12-29). `oauth_callback` refuses it before it looks the
  address up, so the refusal reads the same for a taken address. An identity
  that already has an account still signs in; accounts made from an unverified
  email before #128 were left as they are. A reply without `email_verified`
  counts as unverified.
- **With `CONSENSUS_SMTP_HOST` set, registration is confirmed by email**
  (#139, repo owner's call: optional, unconfirmed as before without it, with a
  startup warning). `/auth/register` then uses only the email and answers a new
  and a taken address alike: the same 202, one mail each, one row in
  `pending_registrations` each, so the per-address limit
  (`CONFIRMATION_MAX_PER_ADDRESS` per `CONFIRMATION_WINDOW`) and the 503 of a
  failed mail tell nothing either. **Keep both paths doing the same work.**
  - The limit counts by `database.inbox_key`, which drops a `+tag` (#201).
    **Never store, look up or mail that key**: on some servers `a+b@` and `a@`
    are two people. Gmail's dots still count apart.
  - **The password is chosen when the link is opened**, never when the mail is
    requested: whoever asks may not own the address, and its owner opening the
    link must not activate a stranger's password.
  - The link is built from `CONSENSUS_BASE_URL`, never from the request's host,
    and carries the token in the fragment, which reaches no server log. Opening
    it changes nothing until the form is sent, so a mail scanner cannot use it
    up.
  - The form shows the address, as whoever opens the link may not be who asked
    for it, and cannot be sent before it does (#202). The address comes from
    `POST /auth/register/pending`, never from the URL, where the maker of the
    link could forge it.
  - `load_mail_settings` raises `ConfigurationError` for a setting that is
    missing, malformed or contradicts another, and the server does not start:
    falling back to unconfirmed registration would undo what the operator
    asked for. It never contacts the SMTP server.
  - `is_mailable` accepts exactly one plain ASCII address; `smtplib` takes its
    recipients from the `To` header, so a list would mail them all. It refuses
    `[` and `"` before parsing: the stdlib parser crashes on some such
    addresses and reads another recipient from others.
  - `send_mail` retries network faults and 4xx replies within
    `MAIL_DEADLINE_SECONDS`; the user sees a `MailError`, the log the server's
    reply. It sends on its own pool of `MAIL_CONCURRENCY` threads, and the wait
    for one counts towards the deadline.
  - **A mail that may have arrived is not sent again, and keeps its row**
    (`MailError.maybe_sent`: the reply was lost, or the deadline passed, which
    does not stop the thread). Dropping the row would mail dead links and,
    with a slow server, switch the per-address limit off. For the same reason
    nothing after the server's acceptance (the reply to QUIT) is a failure.
  - `/auth/register` is outside the `/api/` limiter, so with mail on it has
    its own: `MAIL_RATE_LIMIT_MAX` per `MAIL_RATE_LIMIT_WINDOW` and client
    (`context.client_ip`, below). `/auth/reset` shares that count.
- **Password reset by email** (only with `CONSENSUS_SMTP_HOST`; the routes are
  a 404 without it) uses the same machinery, `AuthManager._mail_link` and the
  `*_mail_link` methods of `AuthDatabase`, so every rule above holds for it.
  The two kinds of link live in separate tables, and a token of one is refused
  by the other's routes. What differs:
  - An address without an *active* account gets a notice instead of a link; the
    reply is the same.
  - `AuthDatabase.reset_password` sets the hash, revokes **every** session,
    uses up all the account's reset links and issues the new session in one
    transaction: whoever knew the old password, such as a squatter from before
    mail was configured, is out, and a reset reported as failed changed
    nothing. A disabled account is neither reset nor enabled.
  - **Used links keep their rows** (`token_hash` prefixed with `used:`), so
    they still count towards the per-address limit. Deleting them would end
    the limit early, only for an address with an account, which would tell
    that there is one.
  - OAuth identities stay linked, also one made from an unverified email before
    #128 (those accounts were left as they are).
  - An OAuth-only account can get a password this way: the link proves the
    address, which is all a registration proves.
  - Three requests an hour for `+tag` variants of an address keep its owner
    from getting a link, as they do for a registration (the price of #201).
- **An OAuth reply without an email *or* provider user id is refused** —
  an empty id would match another empty-id account via the legacy columns.
  Ids go through `oauth._provider_id`, so a JSON `null` id stays empty
  rather than becoming the shared string `"None"`.
- **`link_oauth` preserves the legacy-column identity** in
  `user_oauth_identities` before overwriting it, in one transaction.
- **Provider requests go through `oauth._send_with_retry`** (shared
  `http_fetch` retry policy, golden rule 5). A GitHub email-lookup failure is
  logged, means "unverified" and sets `email_lookup_failed`, so the user is
  told to retry rather than to use another sign-in method.
- Providers are offered only with both client ID and secret set.
- **No `oauth` in names that reach a log call** (`SIGN_IN_PROVIDERS`,
  `SIGN_IN_MAX_RETRIES`, …): CodeQL's password heuristic matches `oauth` and
  raised high-severity clear-text-logging alerts that block merging (PR #129).
  Check with `gh codeql database analyze` on the
  `Security/CWE-312/CleartextLogging.ql` query.
- `create_token` / `store_oauth_state` prune expired rows (nothing else
  does); `login` checks the password before saying "disabled".
- **Password hashes record their cost** (#127):
  `pbkdf2_sha256$<iterations>$<salt>$<hash>`; `verify_password` uses the
  stored count, and the legacy `salt$hash` means
  `LEGACY_PASSWORD_HASH_ITERATIONS` (600k, never change it). After a
  successful login of an active user, `login` re-hashes when `needs_rehash`
  says so, so raising `PASSWORD_HASH_ITERATIONS` is now safe. The re-hash is
  a compare-and-swap (`change_password(..., expected=)`), so it cannot undo
  a concurrent OAuth lock-out, and a failed write is logged, never a failed
  login. An unreadable stored hash fails with a warning. An older build
  cannot read the new format (downgrade locks password users out).
- **Unknown emails cost a wrong password** (#131): no user or no password
  → `burn_password_check`, exactly one current-cost PBKDF2 against an
  all-zero dummy hash. Until a raised count has reached every user, a
  dormant account's old cheaper hash is still distinguishable. Registration
  reveals a taken email only when no mail is configured (#139).
- **Login and registration hash off the event loop** (#141):
  `routes_auth._hash_off_loop` runs `AuthManager.login` / `register` /
  `confirm_registration` / `reset_password` via `asyncio.to_thread`, at most
  `PASSWORD_HASH_CONCURRENCY` at once (`ServerContext.password_slots`), so a
  burst cannot take the default executor that DNS lookups share. Because the
  rate-limit check and the result are now split by an await, **the handler
  counts an attempt before hashing** and removes it on success. `AuthDatabase`
  reads go through `_query_one` under the write lock, so a worker-thread read
  never lands inside `link_oauth`'s transaction on the shared connection.
  Login issues its token with `create_token(password_hash=...)`, one statement
  that requires the verified hash and `is_active`, so an OAuth lock-out or a
  disable during the verify leaves no session; the rehash runs after it.
- **An OAuth exchange has a deadline** (#130): `oauth_callback` wraps
  `exchange_oauth_code` in `asyncio.timeout(SIGN_IN_DEADLINE_SECONDS)` (45 s,
  under nginx's default 60 s `proxy_read_timeout`). On expiry it logs and
  raises "did not answer in time" before any user or token is written.

Tests: `tests/test_auth_db.py`, `_manager.py`, `_oauth_exchange.py`,
`_oauth.py` (100% coverage; providers faked at the httpx transport via
`tests/auth_helpers.install_routes`, which scripts retries with a list), and
the guard `tests/test_auth_facade.py`. Patch through the defining module
(`auth_helpers.module_of`); `fast_hashing` lowers PBKDF2 rounds. Mail:
`tests/test_auth_mailer.py`, `tests/test_server_registration_mail.py` and
`tests/test_server_password_reset.py` drive the real `smtplib` against
`tests/smtp_helpers.StubSMTPServer`; the TLS modes only against a fake client.

## Web server (`server/`, #61 slice 16 — keep these contracts)

`create_web_app(host, port, multi_user)` builds the aiohttp app;
`launch_web` serves it. All per-server state is one `ServerContext` on the
app under `CTX_KEY`; handlers are module-level and read
`request.app[CTX_KEY]`. The net (`tests/test_server_*.py`, fixtures in
`tests/server_helpers.py`, which point `HOME` at a temp dir) drives the real
middleware through aiohttp's `TestClient` (sessions and SSE in
`tests/test_server_sessions.py`); it found the defects below.

- **A POST to `/api/` or `/auth/` must be JSON or carry `X-Consensus-Request`**
  (`CSRF_HEADER`). Multipart uploads send the header (`UPLOAD_HEADERS` in
  `static/api.js`); everything else sends JSON. Before this, uploads, logout
  (the token was never revoked; a reload signed the user back in) and the
  embedding test all got 415. `test_frontend_posts_pass_the_csrf_guard`
  scans `static/*.js` — a new bare `fetch` POST fails it.
- **Uploads read through `request_io.read_upload`**, which lifts aiohttp's
  1 MiB default body limit to `MAX_DOCUMENT_BYTES` / `MAX_IMAGE_BYTES` for
  that read only (everything else stays at 1 MiB). Those constants are
  imported *inside* the handlers, like `app._init_*_tools`, so a broken
  optional backend cannot stop the server from starting.
- **`context.client_ip` is the key of every per-client limit** (#201). It
  reads `X-Forwarded-For` only on a connection from a network in
  `CONSENSUS_TRUSTED_PROXIES`, and from the right, up to the first hop that is
  not one of them: what stands further left is the caller's own claim. An
  entry that is no IP address ends the walk at the last known hop. An IPv6
  client counts by its /64 (`CLIENT_IPV6_PREFIX`), as one visitor can use any
  address in it. A setting that is malformed or cannot work (`0.0.0.0/0`, an
  IPv4-mapped address) stops the start. When a proxy seems to be in between
  and the request still counts under the connecting address (proxy not named,
  no header, an `ip:port` entry), all its visitors share one count, and
  `client_ip` logs a warning, once per server. It names the peer only, never
  the header, which is the caller's text. Tests:
  `tests/test_server_client_ip.py`; the Caddy lines of the deployment guide
  were checked against Caddy 2.11.9, with a local peer in Cloudflare's place.
- **`auth_middleware` resolves the user for `/auth/me`** too (enforces only
  on `/api/*`); before, both `/auth/me` routes were always 401.
- Bodies go through `read_json_object` (non-object → 400, `/api/<method>`
  included; an oversized body stays a 413); malformed ids and
  `discussion_id`s are 400s, as are non-string credentials, profile fields
  and add-url titles (`request_io.non_string_field`). `CAPACITY_ERROR` is the
  one capacity message.
- **`/api/<method>` entries build a `functools.partial`; they never call**
  (#134). `handle_api` binds it against the method's signature before
  running it, so a missing key, an unconvertible or overflowing number, or a
  kwarg a fixed-signature method does not take (`**kwargs` methods such as
  `update_provider` ignore unknown keys) is a 400 `Invalid arguments for
  <method>: …`, while the same exception types raised *inside* the app method
  stay a logged 500. A new entry must follow the `lambda: partial(app.x, …)`
  shape. `DISPATCH` cases are bound against the real method signatures.
  Every JSON body number (here and in the add-url routes) goes through
  `request_io.int_field` / `float_field`, never bare `int()` / `float()`, so
  the 400 names the field and its type (`max_rounds must be an integer`).
- **The desktop bridge is never pywebview's `js_api`** (#125).
  `launch_desktop` registers `exposed_functions(bridge)` (its public bound
  methods) with `window.expose`. pywebview resolves a `js_api` call by
  walking the dotted name with plain `getattr`, private names and dunders
  included, so with the bridge as `js_api` page script could call
  `_app.db.<anything>` or `get_state.__self__._app` (a leading underscore and
  `_serializable = False` only hide a name from the generated
  `pywebview.api` object). Exposed functions are found by exact name.
  `TestDispatch` in `tests/test_desktop_bridge_api.py` drives pywebview's
  real `js_bridge_call` to prove the private paths do not resolve.
- **Only `POST /api/<method>` creates a `--multi-user` session** (#132,
  repo owner's choice). It sets the cookie on every reply that has a
  session, errors included (the capacity 503 has none). Every other `/api/`
  route goes through `session_app()`, which uses `SessionManager.lookup()`
  (never creates) and answers 401 or 400 `NO_SESSION_ERROR`.
- **The SSE stream ends once its session is evicted** (#135): each keepalive
  tick checks `lookup(sid, touch=False) is app_instance`. `touch=False`
  matters: an open tab alone must not keep a session alive. The stream sends
  `session_expired` (the page shows a notice) before it ends. If a dispatch
  call has already re-created the session, the reconnect joins it; otherwise
  it gets the 400 and closes, and `static/app.js` reacts to `CLOSED` by
  calling `get_state` (which creates the next session) and reopening, with
  exponential backoff from `SSE_REOPEN_DELAY_MS` and a notice after
  `SSE_REOPEN_MAX_ATTEMPTS` (verified by reading only; there is no JS
  harness). An in-page sign-in reloads the page, so `init()` and the stream
  run for the signed-in user.
- **`run_migrations` re-checks the file**: its per-path guard skips only when
  the `migrations` table is still there. Eviction deletes a session's DB and
  a returning cookie re-creates it at the same path; it used to come back
  schema-less (`no such table: prompts` on every call).
- **PUT/DELETE carry no CSRF check by design**: a cross-site form cannot send
  them, and a cross-origin fetch needs a preflight the server never grants
  (`test_preflight_is_never_granted` pins the other half).
- `SessionManager` expiry and `stop()` share `_close_app()` (expiry used to
  skip `app.shutdown()`, leaking MCP subprocesses). Expiry deletes the DB
  under the lock but closes apps after releasing it (`_close_apps`): an MCP
  shutdown can take seconds. Session ids in logs are truncated.
  `login_attempts` / `rate_limits` are pruned by `prune_stale()`.
- Tests patch a setting where it is read (`middleware.RATE_LIMIT_MAX`,
  `routes_auth.LOGIN_RATE_LIMIT_*`, `routes_misc.SSE_KEEPALIVE_SECONDS`).
  `tests/test_server_api.py` `DISPATCH` pins every `/api/<method>` entry's
  forwarded arguments and must name exactly the table's keys (read by AST);
  `tests/test_server_facade.py` pins `__all__`, the one consumer
  (`__main__.py`) and every route → handler. **A new route goes in
  `app_factory.py` and that table; a new dispatch entry in `DISPATCH`.**

## A visitor's URLs reach public hosts only (#185, #186 — keep this contract)

In `--multi-user` a visitor chooses a provider's base URL, an HTTP MCP
server's URL and the embedding endpoint, and the server connects to all
three. `consensus/visitor_urls.py` keeps those connections to public hosts:

- **The mode is a `ContextVar`, `public_hosts_only`**, set for every route by
  `visitor_urls_middleware` (true when the server has a `SessionManager`). No
  call site passes it: six places outside `evaluation/` build an `AIClient`,
  and a seventh would forget.
- **A client reads it once, in `__init__`**, never per request: the moderator
  caches `AIClient`s and an MCP provider outlives the request that built it.
  So **build such a client inside the request** (or a task started from it,
  which copies the context). One built at start-up or in a thread pool that
  does not copy the context is unguarded.
- **The guard is the barrier, not a pre-check.** `visitor_client_kwargs()`
  gives the `httpx.AsyncClient` a request hook (`public_host_guard`, on every
  request) and the pinned transport of #102, so the name is not resolved a
  second time. Call it once per `httpx.AsyncClient`: closing a client closes
  its transport. `_mcp_server_refusal` still checks first, to give the reason
  before a connection is tried.
- **Errors keep their kind.** A refused host is a `ConfigurationError` (a
  setting to fix, worded by us, shown as it is; `connection_error_text` keeps
  a `PublicMessageError`'s text). A host that does not resolve is an
  `httpx.ConnectError`: both clients retry it and it reads as a provider
  fault, as without the guard.
- Local modes are not guarded (Ollama and LM Studio are on `localhost`).
  Behind an env/system proxy the guard runs but nothing is pinned (#102).
  The guard resolves the name on the server, as every guarded fetch does, so
  a `--multi-user` server needs working DNS even when a proxy carries its
  traffic.
- **The embedding endpoint has one exemption** (#186, repo owner's call): the
  seeded `DEFAULT_EMBEDDING_ENDPOINT` itself, the operator's Ollama on
  `localhost`, compared as a whole string (a trailing slash aside), so another
  port, path or spelling of that host is refused (`must_be_public()`).
  `EmbeddingClient` follows the rules above, except that both errors reach the
  caller as a `MemoryUnavailableError` (a refused host with the guard's
  wording) and a host that does not resolve is not retried. The Memory tab's
  save refuses such an endpoint too, since most uses fall back or run in the
  background; a name that does not resolve is saved. An operator cannot set
  another internal endpoint for all sessions; that would take a setting.
- **A refused host shows in the model picker** (#187): `AIClient.list_models`
  raises, `app_providers.fetch_models` returns `{"models": [], "error": ...}`
  worded by `describe_flow_error`, and `static/model-list.js` prints the
  reason under both pickers. The same goes for a rejected key, a wrong base
  URL, an outage and a list whose entries carry no string `id`; the log gets
  the whole error body. Tests: `tests/test_model_list.py`.

Tests: `tests/test_visitor_urls.py` (real httpx and httpcore over a mock
socket backend; the mode through the real middleware; each wiring
mutation-checked).

## The model list and its pickers (#187, #190, #194 — keep these contracts)

**A failed model-list fetch says why** (#187): `AIClient.list_models` raises
(never add a catch-all there), `app_providers.fetch_models` returns
`{"models": [...]}` plus, on a failure, an `error` worded by
`describe_flow_error`, and `static/model-list.js` prints it under both model
pickers. **A transient fault is retried first** (#190):
`http_retry.get_with_retry` makes `GET_MAX_RETRIES` attempts with backoff (or
the server's longer `Retry-After`) and starts no retry whose wait would end
past `GET_RETRY_BUDGET` (10 s), because the user is waiting at the picker. The
budget bounds the waiting, not the last attempt, which may still run to the
client's timeout (120 s); the Anthropic listing gets it per page. Transient
means `TRANSIENT_ERRORS` (a timeout, a connection that failed or dropped) and
the statuses of `http_fetch.is_retryable_status`. So a host that hangs until
the timeout is asked once, a rejected key or a 404 is answered at once, and a
host that cannot be reached is tried three times (about 1.5 s more). Do not
widen `TRANSIENT_ERRORS` to `httpx.TransportError`: a URL without a scheme
would be retried. The log line of a retry carries the discarded answer's body.
It returns the response or raises the exception unchanged; use it for another
interactive GET instead of copying `_post_with_retry`. The Anthropic listing
reads at most `MODEL_LIST_MAX_PAGES` pages, then raises `AIResponseFormatError`
(#194).

**A model picker shows only the answer to its newest fetch** (#194):
`model-list.js` `fetchModelList` returns `null` when a newer fetch or
`resetModelList` has taken the picker over, and the caller must then leave the
select alone. A new picker fetches through `fetchModelList`, calls
`resetModelList` when it is cleared without a new fetch, and uses
`emptyModelListOption(failed)`, so a failed fetch reads "Could not load
models", never "No models found" above its own failure note. Tests:
`tests/test_model_list.py` (mutation-checked); the #187 and #194 UI was
checked in a browser against a stub provider (#194 with the guard removed too).

## Tool packages that fail to load (#96 — keep this contract)

`ConsensusApp` sets `memory_available`, `documents_available`,
`images_available` and `python_tools_available` in its `_init_*_tools`;
`get_state()["tool_load_failures"]` lists the labels of those that are
`False`, and `static/profiles.js` `_toolLoadNotice()` renders it above the
profile tool list (their tools are otherwise just absent). A new tool
package adds its flag to that tuple. All four `_init_*_tools` go through
`_load_tool_package`, which catches `Exception` from import and construction
only, so a faulty package is listed rather than crashing startup. The DB
record comes before registration and is not caught (#102), so a DB fault
propagates rather than leaving live tools behind a "failed to load" flag.
Document tools import `tools_memory`, so a broken memory package lists both.
Tests: `tests/test_app_characterization.py` (`tool_package` / `tool_load` /
`tool_provider`).

**Visitors get no code execution.** In `--multi-user`, `_init_python_tools`
registers nothing: `execute_python` and `install_python_package` would run a
visitor's code and installs as the server, with its environment, and an
operating-system sandbox is not there on every host (bubblewrap on Linux is
used only when it works, #191). It is off on purpose, so `get_state()`
does not list it as a failure. Keep it so until the operating system isolates
each run (no network, an empty environment, its own file system): the checks
written in Python are not a barrier against a visitor. Tests:
`tests/test_multi_user_policy.py` (`code_execution`).

## Pricing downloads (#115, #118 — keep this contract)

`PricingCache` lookups (`calculate_cost_with_refresh`, `has_input_modality`,
`get_context_length`, `supports_tools`) are reached from the event loop.
`SessionManager` also builds a `ConsensusApp`, with an empty pricing table,
inside a request handler for every new `--multi-user` visitor. So **no lookup
downloads inline.** Startup with a stale cache or one with no capability data
(empty, or from before migration 014), and a lookup of an unknown model, call
`refresh_in_background()`, which runs at most one download thread per cache
(per `ConsensusApp`). The lookup that triggered it returns `None`; later
lookups see the data. A model counts as tried only once a download starts for
it. `refresh()` goes through `http_fetch.fetch_capped` (retry/backoff) inside
`asyncio.run` in that thread; it returns `False` on a fetch failure, an
unreadable or empty catalogue, or a DB failure; malformed entries are skipped.

**The tool-capability gate waits for the download in flight** (#118):
`ConsensusApp.start_discussion` (**async**; desktop wraps it in
`_run_async`) and `recommend_method` first `await
pricing.wait_for_refresh()` (at most `CAPABILITY_WAIT_SECONDS`, 15 s),
for starts the gate applies to (`method_needs_tools`) plus Triage. An
unknown model in a populated cache still passes on its first setup. Tests:
`tests/test_pricing_background.py`, `_capability_wait.py` (**join the
download thread before closing the DB** — otherwise it segfaults).

## Speaking rotation after start (#104 — keep this contract)

`app_discussion_rotation.update_rotation(discussion, db, restore, add=, remove=)`
is the only code that changes the rotation of a started discussion;
`add_to_discussion`, `remove_from_discussion` and `set_participant_role` all
route through it (`reorder_da_in_turn_order` is gone). It keeps four copies in
step — `turn_order`, `base_turn_order`, `method_state` `_turn_order` /
`_turn_index`, and `discussion_members.turn_position`. **All the DB writes of
one change are one transaction** (#107): `update_rotation` hands
`db.save_rotation` the joiner's insert or the leaver's delete, every role (so
a devil's-advocate swap commits both, and `revert_other_devils_advocates`
changes memory only), the positions and `method_state`, and it rolls back on
any failure; callers must not write the member row or role themselves. **A
failed save leaves memory as it was** (#147): callers take
`restore = snapshot_rotation(discussion)` *before* their first edit and pass
it in; on failure `update_rotation` calls it, logs, and returns an error
string the caller returns as `{"error": ...}` (the setup UI toasts it). Side
effects outside the rotation (devil's-advocate tools via `assign_da_tools`,
the join/leave notice via `post_notice`) run only after a successful save, and
a failure there is a transcript notice, never an error for the saved change. A
position update that matches fewer rows than the order names is logged as
drift. Rules: the devil's advocate is last in both orders; a reorder never
changes whose turn it is (`carry_turn_index`; a departed holder passes the
turn to the next remaining member); the `_turn_index` stamp is re-pointed at
the carried live index, not dropped, so a reload still restores a #19
mid-round reset; a joiner enters the current phase only when that phase runs
the whole roster — a narrowed phase (moderator-only, red team) is left alone
until the method next derives the order (normally the next transition); a
removal that would empty the current phase falls back to the roster, as
`apply_method_turn_order` does. Only a **live** (active/paused) discussion
persists any of this (`LIVE_STATUSES`): edits to a concluded discussion still
in memory come from the setup screen after a refresh and are input for the
next `start_discussion`, so they stay in memory and never rewrite the
concluded record. Removing a non-member is an error. Tests:
`tests/test_app_discussion_rotation.py` (each rule mutation-checked).

**`serialize_method_state` raises `ValueError`** on a value JSON cannot
encode (#150); it used to return `"{}"`, which its callers committed over
the stored state. Never add a fallback there: the rotation rollback,
`generate_ai_turn`'s internal-error notice and the API's 500 → `{error}`
(desktop: a rejected promise, which `completeTurnFlow` must treat as a
stop, or the auto-run loop repeats paid turns) are what report it. Store
only JSON types in `method_state` (no sets).

**Every live-discussion save goes through `helpers.save_method_state`**
(#152), incl. `_increase_budgets`; rotation keeps its own rollback, and a
`start_discussion` whose method init or save raises anything soft-deletes
its row, clears `method_state` and keeps setup images pending. On a
`ValueError` the helper writes nothing, resets `_DB_BACKED_FIELDS` (state,
method, orders, turn position, status, budgets) to what
`app_discussion_state.discussion_from_db` (a reload) builds, and re-raises
(a failed reload is logged, never raised over it); messages stay, so an
unsaved notice stays visible. So **post your own notice only after the
save**: `complete_turn` and the blocked Triage handoff do;
`generate_ai_turn` saves once, after the recommender. (The successful
handoff and retry save after `switch_discussion_method` has already
announced and saved the switch.) Tests:
`tests/test_method_state_save_failure.py` (mutation-checked for every site
but the retry's blocked re-pause, whose record is JSON-safe).

## URL fetches and tool loading (#102 — keep these contracts)

- **A guarded fetch connects only to the addresses its guard checked.** A
  `guard` returns the addresses a request may reach
  (`require_public_host` returns every checked one); `_guard_hook` records
  them under the request's `raw_host`, which is the very string httpcore
  passes to `connect_tcp`, and `http_pinning.PinnedBackend` connects only to
  those and refuses an unchecked host. httpcore takes the TLS SNI name from
  the origin, so certificates are still verified against the hostname. httpx
  takes no network backend, so `pinned_transport` rebuilds the transport's
  `_pool` (private; `tests/test_http_fetch_pinning.py` drives real
  httpx/httpcore over a mock socket backend and fails if it stops
  connecting). **When `getproxies()` has a proxy for any scheme (`http`,
  `https` or `all`), the stock transport is kept** — repo owner's call:
  env/system proxies keep working and the proxy resolves the name. Any
  scheme counts because a transport switches off httpx's env proxies for
  every hop and a redirect can change scheme; the first such fetch logs a
  warning. A guard that returns no address is refused at once
  (`FetchRejected`), not retried. `install_transport` in tests drops the
  pinned transport for its `MockTransport`.
- **`Retry-After` sets the wait** (never below our own backoff); a wait past
  `FETCH_MAX_RETRY_AFTER` (30 s) or the deadline's time left gives up at once
  ("after 1 attempt: HTTP 429 (retry after 60s)"). `max_retries < 1` is a
  `ValueError`.
- **`doc_add` is self-timed** (`DOC_ADD_DEADLINE`, 180 s; in
  `SELF_TIMED_TOOL_NAMES`): its summary call alone may take `LLM_TIMEOUT`.
  Storage never awaits, so a timed-out call stores nothing. `ingest_document`
  parses in `asyncio.to_thread`, so a large PDF no longer stalls the loop.

Tests: `tests/test_http_fetch.py`, `_pinning.py`, `_guard.py`,
`tests/test_tools_document_doc_add_budget.py` (the real fetch and
`ingest_document`, cut off in the fetch, parse or summary, store nothing;
once stored, a document is not cancelled, #162),
`tests/test_app_characterization.py` (`failed_provider_record`); each new
branch was mutation-checked.

## Sandbox worker (#97, #163, #166, #169, #179, #189, #191, #196 — keep this contract)

**On Linux the worker runs under bubblewrap when that works** (#191, repo
owner's call): `tools_python/bubblewrap.py` shows it only `BWRAP_SYSTEM_PATHS`,
the interpreter's directories (`read_paths.readable_paths()`, shared with
Seatbelt) and the run dir, the last two under resolved paths. The symlinks
leading there are made again (`links_to()`): uv's venv `python` names its base
through a link that no `sys` path mentions, and **mounting a link's parent
would show user data** (`~/.local`). An empty run of the same command must
succeed first, as `bwrap` is often installed where user namespaces are
forbidden; only a success is remembered, until a real run ends in bwrap's own
error (`forget_trial()`), and then the next run tries again. **Never let the
failure of a real run** start the code again without the sandbox: that code
could write bwrap's error text itself. Without bwrap, and on Windows, the code
runs as before and every result ends with `NO_BWRAP_NOTE` /
`NO_OS_SANDBOX_NOTE`. The directories in `LD_LIBRARY_PATH` are shown too, as
the worker inherits it (never `$HOME` or a private root). A venv whose files
link into uv's cache (`UV_LINK_MODE=symlink`) does not work under it: the cache
is not shown. GPU devices are not bound, so CUDA is unavailable under it.
Checked in a Debian 13 arm64 VM (bwrap 0.12, uv, system and `~/.local/bin`
interpreters, numpy, namespaces forbidden); not with torch or a GPU, nor on
x86-64, NixOS or Windows. Tests: `tests/test_tools_python_bubblewrap.py`;
`conftest.no_bubblewrap` hides `bwrap` from every other test, as the trial
would take a fake worker's turn.

**The worker's environment is an allow-list** (#189):
`tools_python/environment.worker_environment()` passes on only
`WORKER_ENV_NAMES` and `WORKER_ENV_PREFIXES` (`constants.py`; compared
upper-cased), so the API keys from `.env` do not reach the code. A provider's
key variable is free text, so a name under a prefix is still dropped when it
holds a word in `WORKER_ENV_SECRET_WORDS` (`PYTHON_GATEWAY_API_KEY`); a key
stored under a prefix name with none of those words would pass. The names left
out are logged at debug level. A library that needs another variable gets it
added there; never add a prefix that could cover a credential (`HF_` has
`HF_TOKEN`). Checked with numpy, matplotlib and torch on macOS, unfrozen,
and with numpy on Linux; not in a frozen build, nor on Windows.

**`uv pip install` gets an allow-list too** (#196), since an sdist build runs
the package's code: `install_environment()` passes the worker's list plus
`INSTALL_ENV_NAMES` (temp dirs, proxy, certificates, `NETRC`, compiler
settings, the `ProgramFiles` variables setuptools finds Visual C++ by) and the
`UV_` prefix, under the same secret-word rule. Not `PIP_`: uv does not read
pip's variables, so `PIP_INDEX_URL` would only show its credential to the
build code. A uv setting whose name holds a secret word is listed by name
(`UV_KEYRING_PROVIDER`, `UV_CREDENTIALS_DIR`); the one pattern is
`INSTALL_INDEX_CREDENTIAL_RE`, uv's own `UV_INDEX_<NAME>_USERNAME` /
`_PASSWORD`. A proxy or index URL may hold a credential; uv needs it. A `UV_`
name that is held back is logged at info level, the rest at debug level. An
install that misses a variable (`JAVA_HOME`, `SSH_AUTH_SOCK` are not passed)
gets it added there. Checked with a real `uv pip install --dry-run` on macOS;
not with a private index, a keyring, a proxy, an sdist that compiles, or on
Windows.

The handler's per-run dir is the worker's `TMPDIR`, `MPLCONFIGDIR` and `cwd`
(its `os.getcwd()` fails in an unreadable dir). The Seatbelt profile names
paths by `realpath` (it matches `/private/var/...`, never `/var/...`):
writes only to the run dir; `(deny file-read-data …)` over
`SEATBELT_PRIVATE_ROOTS`, then `(allow file-read-data …)` for
`worker_read_paths()` (prefixes, `sys.path[1:]`, editable `MAPPING`s and
`NAMESPACES`, the path lines of every `.pth` in `site.getsitepackages()`,
parsed as `site` does (dot-named and `UF_HIDDEN` files skipped, `utf-8-sig`)
— so a package `install_python_package` added since startup imports —, a
frozen bundle's `Contents`, else the worker script's own dir) and the run dir.
`SEATBELT_PRIVATE_ROOTS` includes Homebrew's `/opt/homebrew/var` and
`/usr/local/var` (repo owner's call, #166); `/Library` and `/Applications`
stay readable. The unfrozen worker runs as `python -P <path>/sandbox_worker.py`
(`frozen.worker_command`): it imports nothing from `consensus`, so it starts
from an uninstalled checkout too, and `-P` keeps the package dir off its
`sys.path`. Keep the worker stdlib-only. The re-allow **must name
`file-read-data`**; a later `file-read*` does not override it. The parent's
`sys.path[0]` and cwd stay out (either may be `$HOME` or the repo with its
`.env`), and so does any entry that is or contains `$HOME` or a root (logged).
A run dir the profile cannot quote refuses the run; a worker the profile
blocks returns a worded error and logs the traceback (it holds host paths).
A blocked import inside user code ends in `ModuleNotFoundError` (the import
system reads an unlistable directory as empty), so under the profile
`result.blocked_import` looks, from the host, for the top-level module in
`hidden_path_entries()`: the `sys.path[1:]` entries under a root that
nothing re-allows (the cwd on `PYTHONPATH`, an entry that covers `$HOME`);
under bubblewrap in `bubblewrap.hidden_entries()`, those that are not mounted.
A hit adds a "not a missing package" note to the result and an ERROR with
the module's location to the log (a host path, so log only, #169). **Search
only those entries**: "the host finds it" alone also fires for a module on
the host's `sys.path[0]`, one a frozen worker's bundle lacks, and a
hand-raised error. A dotted name is not checked. Not covered: an editable
install made by hand while the app runs — its finder is in neither the
profile nor the host until a restart.
**No host path reaches the model by our doing** (#179): `_format_error` drops
the worker's own frames from the whole exception chain, and
`sandbox_worker.shorten_paths` cuts every `sys.path` entry and interpreter
prefix from tracebacks, captured stderr and a crashed worker's output (repo
owner's call: library frames stay, shortened). New worker text for the model
goes through it; only a crashed worker's output is logged, with full paths.
It is hygiene, not a barrier: user code can still print `numpy.__file__`.
Not checked in a frozen build. Tests: `tests/test_tools_python_host_paths.py`.
The rest was checked on macOS 27 with the scientific stack, torch and a
locally built frozen worker; `site.getsitepackages()` exists in a PyInstaller
6.22 frozen app (probe build); joblib still runs serially (no POSIX
semaphores). The frozen worker has its own archive: `consensus.spec` names
every whitelisted stdlib module for it (v2.0.0 shipped without `uuid`; fixed
from the next DMG, checked with a worker-only probe build). Tests:
`tests/test_tools_python_seatbelt.py` (real `sandbox-exec`, skipped off
macOS), `tests/test_tools_python_blocked_import.py` (fake worker, plus one
real-Seatbelt run) and `tests/test_tools_python_environment.py`; each wiring
mutation-checked, #166 and #169 too.
