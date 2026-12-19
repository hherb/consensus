# HANDOVER

_Last updated: 2026-12-18. `main` is at **v2.0.0** (released 2026-07-20)
plus everything merged since (git history; contracts below). This branch,
`claude/optimistic-goodall-06v9ml`, is a documentation-only refresh: the user
manual, README, QUICKSTART, `docs/devel/`, the MCP and deployment guides and
CLAUDE.md re-checked against the code after #62. The suite is at **4643
passing** on macOS (on Linux the two Seatbelt tests listed under Open work
fail; everything else passes)._

Briefs the next session on what is open and the conventions to keep;
per-PR detail lives in git history and `docs/superpowers/`.

## Where the project stands

| Area | State |
|------|-------|
| Discussion methods | 18 methods, all reviewed/repaired; composable `PhaseHandler` library (68 handlers) |
| Structured outputs | Forced tool calls for every structured phase; humans get a schema-driven form (#57) |
| Distribution | `consensus-app` on PyPI; notarized + stapled macOS DMG; v2.0.0 is the current stable |
| Website | `website/` — static site on Cloudflare Pages at https://consensus-ai.org/, incl. a discussion-methods catalogue (`methods.html`, PRs #82/#83; `_headers` cache-busts CSS) |
| Tests | 4643 passing (`uv run pytest`, ~90 s, offline; runs in `.venv` via the `dev` group) |
| Docs | README, QUICKSTART, user manual, `docs/devel/`, HOWTO_MCP_SERVER, DEPLOYMENT and the deployment guide re-aligned with the code (2026-12-18, after PR #62). Code bugs that audit found are under Open work |

## Flow error visibility (#71–#74, merged — keep these contracts)

Three flow paths used to swallow caught errors (narrative: PR #76).

- **Failures are classified into three kinds, not two.**
  `helpers.classify_flow_error` is the single classifier, returning
  `ERROR_KIND_PROVIDER` / `ERROR_KIND_CONFIG` / `ERROR_KIND_INTERNAL`;
  `is_provider_error` is a thin predicate over it. `internal` is the default
  bucket and only it asks the user to file a bug, so a misclassification is
  never merely cosmetic. Two rules keep it honest: catch `ConnectionError`,
  never its `OSError` base (a document tool reading a missing file also raises
  `OSError`, and that is our fault); and **type the fault where it happens** —
  `AIClient` raises `AIResponseFormatError` (`consensus/ai_response.py`) at
  its parse sites, because a gateway answering HTTP 200 with an HTML body
  otherwise surfaces as a bare `KeyError` reported to the user as our bug.
  `models.ConfigurationError` marks "this deployment is set up wrong".
  **Add new failure modes to the classifier, not to the notice wording** —
  notices live in `turns._SKIP_NOTICES` keyed by kind, and the toast wording
  in `static/turn-notices.js` is keyed by the result's `error_kind`.
- **`helpers.post_notice` is how a notice reaches the transcript.** It
  appends the in-memory `Message` first and guards `db.add_message` (a failed
  DB otherwise raised a second exception and the user saw nothing); it
  returns `(message, persisted)`, appends `UNSAVED_NOTICE_SUFFIX` on a failed
  write, and callers surface `notice_unsaved`.
- **`conclude_discussion` returns `conclusion_error`** and posts a notice;
  the discussion still concludes. `synthesis_shown` picks
  `_CONCLUSION_NOT_SAVED_NOTICE` over `_CONCLUSION_FAILURE_NOTICE`. `mediate`
  posts an equivalent notice.
- **A failed Triage recommendation is never presented as one.**
  `MethodRecommender.recommend` **raises `RecommenderError`** and callers own
  the fallback; both failure paths in `run_triage_recommender` go through
  `_record_recommender_failure`, with key resolution and client construction
  inside the `try` and a guarded `finally` close.
- **Non-UI consumers must not drop the error either.**
  `mcp_server.run_discussion` returns `conclusion_error` as its own field and
  matches the synthesis on `MessageRole.MODERATOR`, not a substring scan;
  `evaluation/runner` sets `result.error`.
- **Every new result key has a consumer.** `error_kind`, `notice_unsaved`,
  `conclusion_error` and `recommender_error` are each read by production code.
  A key that only tests read is a contract nobody honours.
- Golden rule 5 holds for these paths: retries with exponential backoff live
  one layer down in `ai_client._post_with_retry`, so the flow layer sees only
  exhausted failures.

**Testing lesson:** mock the `AIClient`, never the method under test (#72
stayed green that way). Tests: `tests/test_flow_error_*.py`.

## Document failure visibility (#78, PR #79 — keep these contracts)

Ten `tools_document/` defects shared one shape: an error became
plausible-looking content in a non-error `ToolResult`, read by the AI as
fact. Keep these before touching the package:

- **Errors are typed at the fault site** (`tools_document/errors.py`:
  `DocumentError` → `DocumentParseError` / `DocumentInterpretationError` /
  `DocumentIndexError`, each with an actionable `hint`) and become
  `ToolResult(is_error=True)` only at the handler boundary.
- **A failed summary is never persisted.** `documents.summary_status`
  (`models.SummaryStatus`: `ok`/`failed`/`pending`, migrations 015/016 —
  new versions, never edits to applied migrations).
- **Background passes go through `consensus/background.py`
  `spawn_background()`**, which keeps a strong reference and logs the
  task's exception.
- **A permanent indexing failure is reported, not "still indexing"**:
  `doc_ask` errors with the embedder's message and posts one transcript
  notice per failure streak. The marker **must be evicted** when the
  document recovers, and the failure branch **must still re-kick** the pass
  (gated by `INDEXING_RETRY_INTERVAL`) — returning early there was a
  regression only the whole-branch review caught.
- **Process-global bookkeeping is keyed by `dbkey.scoped_key(db, id)`**
  (`(db_path, id)`), never the bare id: in `--multi-user` every session's
  first row is id 1. This bit twice — in `tools_document` (#78) and again in
  `context_strategies` vs `tools_memory` (fixed in the #61 tools_memory slice).
- **A degraded extraction is persisted and shown on every read** (#81):
  `documents.fidelity` (`models.ParseFidelity`: `full`/`degraded`) and
  `parse_notes` (JSON list), migration 017; `add_document` rejects an unknown
  value or `degraded` without a note. `handlers_rag._extraction_warning` is
  the one Python wording (`static/documents.js` `_docWarnings` copies it, so
  change both): `doc_list` prints it under the entry (all three modes — the
  search mode copies fields, so add new ones there), `doc_ask` and
  `doc_summary` return it as `extraction_warning`, and `_with_warning`
  prefixes it to the text `doc_get_text`, `doc_get_chapter`, the MCP
  `read_document` and the nothing-found replies return; MCP
  `search_documents` tags each degraded hit and `list_documents` returns
  both fields. `_docWarnings` shows it and a failed summary in the Documents
  panel. Migration 018 flags the pre-#78 `'(Empty PDF)'` rows degraded,
  leaving their text and chunks alone (#80). Other rows older than 017 read
  as `full`: their parse was never recorded.
- **Retrieval has a relevance floor** (`MIN_SIMILARITY_THRESHOLD`) and
  reports embedding-dimension mismatches as errors, not silence.
- **`validation.chapter_range()` owns chapter extent**; `extract_sections`
  must keep ending at any-level headers (stored `sections_json` depends on
  it). `resolve_range()` is shared by `doc_get_text` and `doc_summary`.
- **Failed extraction raises**: scanned PDFs name OCR as the remedy (only an
  *unimportable* backend means "install a library"); binary content raises
  instead of mojibake. `fetch_url_content` retries with backoff and enforces
  `MAX_DOCUMENT_BYTES` while streaming.
- Deliberate behaviour changes: non-UTF-8 text documents and image-only
  PDFs are now rejected rather than ingested as garbage.

**Testing lesson.** Mutate the fix back and watch a test fail; two
`caplog.at_level(logging.ERROR)` checks were vacuous (the code logs at WARNING).

**Known gaps:** no test for "some rows dimension-mismatched AND the rest
below threshold" in `doc_ask`; no summary regeneration, OCR or charset
detection; `INDEXING_RETRY_INTERVAL` hardcoded at 60 s; pre-#78
`'(Empty PDF)'` documents are flagged but still answerable (#80).
Tests: `tests/test_tools_document_failures.py`, `tests/test_document_fidelity.py`
(each wiring mutation-checked), `tests/test_background.py`,
`tests/test_tools_document*.py`.

## Unexpected errors name only their class (#92 — keep this contract)

An exception's message can carry an endpoint URL with a credential in its
query string (httpx) or an internal file path (SQLite; matters in
`--multi-user`). So a catch-all that answers the model, the transcript or
the browser shows `error_text.public_error(summary, exc)` and logs the full
exception. That is `"<summary> (<ExceptionClass>)"`, plus `, HTTP <code>`
for an `httpx.HTTPStatusError`; a `PublicMessageError` — a message we word
ourselves — shows as `"<summary>: <message>"`. Repo owner's call
(2026-11-25): the same in every mode, local ones included.

- Covered: both `Tool <name> failed` fallbacks in `tools.py`, `handle_api`'s
  500 (`<method> failed (…)`), `tools_memory` `_tool_failure`, the `doc_*`
  embed and indexing failures (`last_error` reaches the transcript), the
  interpretation LLM wrapper, `doc_add`, the image, MCP (stdio and HTTP),
  `fetch_webpage`, web search and sandbox-launch catch-alls.
- `MemoryUnavailableError` is a `PublicMessageError`: `embed()` builds its
  text from `redact_url(endpoint)` and `public_error`, never `{e}`, so it
  stays actionable ("Cannot connect … (ConnectError)", "… HTTP 404"). A new
  raise site of a `PublicMessageError` must keep to that.
- Errors we word ourselves (validation 400s, auth replies, `FetchError`,
  typed `DocumentError`s with their hint) keep their text.
- **Flow errors too** (#157): `helpers.describe_internal_error` names the
  class alone unless the error is a `PublicMessageError`
  (`ConfigurationError` is one, so the setting to fix still shows), so every
  turn, summary, conclusion and Triage notice, the rotation "not saved"
  error, MCP `run_discussion` (turn loop and conclusion) and `Error: …`, and
  eval runs, auto-scoring and the LLM judge show `OperationalError`, not its
  path. A provider HTTP error still shows `HTTP <code>: <the provider's own
  message>` (`describe_turn_error`, repo owner's call). `recommend_method`,
  the memory config / connection-test routes (web and desktop), and the
  unexpected-fault branches of the image / URL fetch and MCP connection test
  go through these or `public_error` too; `RecommenderError` wraps a cause
  with `public_error`, and the judge's own reply check is a
  `JudgeReplyError` (a `PublicMessageError`), so its wording stays.

Tests: `tests/test_error_text.py`, `tests/test_tools.py` (`SECRET`),
`tests/test_flow_error_*.py`, `tests/test_app.py` (`TestRecommendMethodFailure`),
`tests/test_server_api.py`, `tests/test_tools_memory_*.py`
(`TestErrorTextIsSafe`), `tests/test_mcp_http_client.py`.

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
  every hop and a redirect can change scheme; the first such fetch logs an
  INFO line. A guard that returns no address is refused at once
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

## Sandbox worker files (#97, #163, #166 — keep this contract)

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
A blocked import inside user code still reads as `ModuleNotFoundError` (#169).
Checked on macOS 27 with the scientific stack, torch and a locally built
frozen worker; joblib still runs serially (no POSIX semaphores). Tests:
`tests/test_tools_python_seatbelt.py` (real `sandbox-exec`, skipped off
macOS; each wiring mutation-checked, the #166 ones too).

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

## Authentication and web server

The `auth/` and `server/` contracts live in
[`docs/devel/contracts.md`](docs/devel/contracts.md); read it before
touching either package.

## Open work

### File size (#61 done, keep it that way)

All sixteen oversized Python modules are split, one PR each. Contracts worth
keeping: eval — a failed LLM judgement returns 502 and never overwrites an
earlier score; `/eval/` is **not mounted in `--multi-user`**; a run with a
failed turn/summary/synthesis is `error`, not `done`. `mcp_server` — a failed
tool call is an `isError` result (#121); `run_discussion` reports
`turn_errors`, `error`, `stop_reason`; `validation.validate_arguments` checks
every call against the tool's `inputSchema` before the handler runs and coerces
numeric strings (`"5"`, repo owner's call, #124), so a new tool definition may
use only its `SUPPORTED_KEYWORDS`. A new desktop bridge method goes in a mixin
**and** in `BRIDGE_API`; moved code logs under its new module.

**Watch:** `pricing.py` (498), `app_discussion_state.py` (488) and
`tools_document/handlers_rag.py` (484): split
before the next addition. `static/discussion-actions.js` (506) and
`evaluation/static/eval.js` (645) are over the cap; split them when next
touched.

**Facade guards** (`tests/test_<name>_facade.py`) pin each package's `__all__`
by identity and AST-scan call sites (a dropped lazy re-export fails only in
production); keep them in step.

**Recipe for a split** (worked for all sixteen): (0) check coverage
(`uv run --with pytest-cov pytest -q --cov=consensus.<module> --cov-report=term-missing`;
a green suite over an untested module proves nothing) and commit a
characterization net — real `Database` (`tmp_db`), fakes only at network/GUI
edges, driving the entry point production uses — *before* a line moves, fixing
each defect it finds in its own commit (drifted duplicate logic was the usual
bug); (1) move by line range with a script that checks every moved line
reappears once; (2) fix relative-import depth, **including imports inside
function bodies**, and `__file__` paths; (3) re-export from `__init__.py` and
point test patches at the submodule that reads the name; (4)
`uvx ruff check --select F <pkg>`, full suite; (5) add the facade guard and
watch a dropped re-export fail; (6) **mutate the new wiring and watch it
fail** (coverage measures lines executed, not behaviour constrained); (7)
update every doc naming the old file *and* the content beside the name.

### Code bugs found by the 2026-12-18 docs audit (no issue filed yet)

The docs describe current behaviour, these included; fix the code, then the
docs that mention them.

- **MCP servers are never connected at run time.** `connect_mcp_server()`
  (`app_api/mcp_experts.py`) has no production caller (no `/api` dispatch
  entry, bridge method or frontend call; only tests call it), so registered
  servers' tools never reach the registry, `list_available_experts` shows
  every expert `unavailable`, and `consult_expert` always answers "not
  available". Only Test works. Noted in `docs/devel/13-mcp-expert-plugins.md`
  and user manual ch. 15.
- **Suggest Method never enables.** `static/setup.js`
  `initMethodRecommendation` / `requestRecommendation` read `$('#topic')`; the
  textarea is `#topic-input`, so the button stays disabled.
- **Editing a Devil's Advocate prompt blanks its task.** `static/prompts.js`
  sets `#prompt-task` to `system_devils_advocate` / `turn_devils_advocate`, which
  the `<select>` in `index.html` lacks, so the value saves as `''` and the
  template silently stops being used (`save_prompt` does not validate the task).
- **A user-created prompt never replaces a default** for the same
  role/target/task: `get_prompt_by_task` orders by `is_default DESC`. Possibly
  intended; ask the repo owner.
- **No live-view path to change the devil's advocate after start**: the
  backend supports it (#104), but Set DA exists only on the setup roster.
- **In web mode the provider dialog's API Key field writes the server's shared
  `~/.consensus/.env`**, so in `--multi-user` one visitor's key serves everyone
  on that server. Ask the repo owner whether that is intended.
- **Two Seatbelt tests fail off macOS** (`tests/test_tools_python_seatbelt.py`):
  `test_read_paths_cover_the_interpreter_and_package_not_the_launch_dir`
  asserts `sys.base_prefix` is readable, which a `/usr/local` interpreter (a
  root, so excluded) is not; `test_pth_paths_skip_hidden_files_and_decode_like_site`
  calls `os.chflags`, which Linux lacks. Both need a platform skip.

### Deferred follow-ups (no issue filed)

- Panel diversity: family-level model grouping (`gpt-4o` vs `gpt-4o-mini`
  count as different estimators today) and a "diversify" auto-suggest.
- ToT expansion refines in place (stable labels keep re-scoring meaningful);
  add child generation if the beam starves.
- Double Crux loop-backs re-enter `hunt_cruxes` only, never `positions`, even
  when vague positions are why hunting fails.
- MCDA free-text weights parse only `(weight: N)` / `[weight = N]`; prose
  weights silently become `DEFAULT_WEIGHT` (humans only — the AI path is
  structured). A UI hint would close it.
- #28: per-claim citation mapping; opting Adversarial Collab
  `gather_evidence` and ACH `present_evidence` into evidence tracking; richer
  source picker.
- Packaging: `make_icns.sh` needs Pillow on system python3; icons blur at
  16–32 px.
- No JS test harness: UI-only behaviour (Attach-evidence button, SSE reopen,
  the #96 tool-load notice, the #81 Documents-panel warnings) is verified by
  reading only.

### Open GitHub issues

- Need the repo owner's call: #156 whether to flag pre-017 rows holding
  U+FFFD as degraded, and whether `add_document`'s `fidelity` becomes
  required; #80 whether to drop the chunks of the flagged
  pre-#78 `'(Empty PDF)'` documents so `doc_ask` stops answering from them
  (the rows now warn; deleting stored content was left to the repo owner);
  #146 stricter `consensus-mcp` argument validation (unknown args, `null`
  identity args, numeric bounds); #139 registration reveals a taken email
  and #128 an unverified OAuth sign-up can pre-hijack an address (both want
  an email-verification design); #160 (follow-up to #157) how MCP HTTP
  connection errors and bare class-name notices should read.
  Suggested next: ask the repo owner about #160 or #146, or a ⬜ roadmap item.

### Roadmap

Nearest ⬜ items in `ROADMAP.md` are Argument Mapping, Tournament /
Superforecasting, lazy message loading.

## Conventions and gotchas for the next session

- **Structured-phase conversions must keep `process_response`.** Humans type
  free text, and the structured path falls back to it after exhausted retries.
  The real containment is each phase's give-up cap (`MAX_FRAMING_ATTEMPTS`,
  `MAX_VOTE_ROUNDS`, `phase_round` advancement).
- **Every condition-based phase (`rounds=0`) needs a give-up cap** so an
  unparseable group cannot loop forever (`MAX_*_ATTEMPTS` / `MAX_*_ROUNDS`
  constants — no magic numbers, per `docs/llm/golden_rules.md`).
- **Structured conversions include a required `reasoning` field**, rendered
  before the data display so a validated payload reads as a real contribution.
  Exceptions: `submit_beliefs` declares it optional; `submit_claims` has none.
  Dynamic-key maps (belief distributions, matrix ratings) declare
  `additionalProperties` rather than enumerating keys.
- **Never derive a phase turn order from the incoming `entity_ids` by
  filtering the current order.** Handlers receive the full roster; for
  "everyone except X", filter the roster.
- **`method_state` keys starting with `_` are internal bookkeeping**
  (`_turn_order`, `_panelist_map`, `_continuation_count`,
  `_original_max_rounds`, `_original_cost_limit`, `_phase_entries`). New
  bookkeeping that must survive a method switch has to be added to the
  preserved set in `switch_discussion_method`. `_pending_method_switch` is
  deliberately NOT preserved — a successful switch must wipe it.
- **Moderator summaries never pass through `process_response`.** To capture
  something from the moderator, give that phase `get_turn_order ->
  [moderator_id]` so the moderator takes a real turn (see
  `counterfactual_extract.py`, `distill_skeleton.py`, `frame_hypotheses.py`).
- **All beam/composite/weight/sensitivity/shift numbers are computed in code,
  never by the model.** Structured phases collect raw data; helper modules
  aggregate. It is the correctness contract for every scored method.
- **Test new flow behavior through the real pipeline.** The historical failure
  mode was unit tests feeding handlers idealized inputs the moderator never
  produces. Use `tests/test_turn_order_flow.py` /
  `tests/test_method_state_persistence.py`: drive `complete_turn` with a human
  moderator plus `moderator_summary` (no network). For structured turns, stub
  `complete_with_tools` (see `tests/test_structured_output.py`).
- **Lifecycle methods the frontend feeds to `onStateUpdate(result)` must
  return `get_state()`, never `to_dict()`** — `to_dict()` drops get_state-only
  fields such as `current_input_spec`, so the structured form vanishes after
  the transition (bit `pause`/`resume`/`reopen` during #57).
- **Human turn submissions share one precondition gate.** Both
  `submit_human_message` and `submit_human_structured_message` route through
  `_check_human_turn_preconditions`, which rejects an unknown entity, a
  **concluded** discussion, and a wrong-turn submission. Any new human submit
  entry point must go through it (issue #59). `submit_moderator_message` is
  intentionally separate — it has no turn/status gate.
- **A paused discussion still accepts free-text human input** (issue #60 — do
  not "tighten" this into an `is_active` rejection without changing the UI in
  the same commit). The composer stays open while paused and posts to
  `submit_human_message`, which records the message but deliberately skips
  `get_active_method` / `process_response` while paused: the turn does not
  advance, so the composer accepts repeated sends, and a re-run could
  double-record a vote. The contribution is processed after Resume.
  `submit_human_structured_message` keeps a full `is_active` check: a
  structured payload writes `method_state`, and its form is never mounted
  while paused.
- **Lint gate (#86):** `tests/test_lint.py` fails on any `ruff --select F`
  finding in `consensus/` (not `tests/`). `pytest-asyncio` 1.x runs in
  `asyncio_mode = auto`: write async tests as `async def`.
- **The suite is offline.** `tests/conftest.py`'s autouse `offline_pricing`
  stubs `PricingCache.refresh`; a test of the refresh itself patches the
  instance. Fake LLMs at `AIClient._post_with_retry`
  (`tests/eval_runner_helpers.py`) to run a real `ConsensusApp` end to end.
- Project rules: `uv` only (never pip), TDD (failing test first), files under
  ~500 lines (issue #61), docstrings + type hints mandatory.

## Decisions from the repo owner

- **#23 (2026-07-12): it is acceptable to require tool-capable models for
  methods with structured phases.** The regex fallback need not stay
  first-class — the design forces tool calls and surfaces a clear setup-time
  error (not a silent degrade) when a participant's model lacks tool support.
- **Open Discussion is recommendable** (2026-07-12): `_EXCLUDED_METHODS =
  {"triage"}`.
- **Evidence gating annotates, never blocks** — see
  `memory/evidence-gating-philosophy.md`.
