# HANDOVER

_Last updated: 2027-01-02. `main` is at **v2.0.0** (released 2026-07-20) plus
everything merged since (git history; contracts below), up to PR #213 and the
PR for #214 and #215. The suite is at **5384 passed, 9 skipped** on macOS;
last run on Linux before PR #200: 4925 passed, 12 skipped with a working
bubblewrap (each skips the other's sandbox tests)._

## Where the project stands

| Area | State |
|------|-------|
| Discussion methods | 20 methods; composable `PhaseHandler` library (73 handlers) |
| Structured outputs | Forced tool calls for every structured phase; humans get a schema-driven form (#57) |
| Distribution | `consensus-app` on PyPI; notarized + stapled macOS DMG; v2.0.0 is the current stable |
| Website | `website/` — static site on Cloudflare Pages at https://consensus-ai.org/, incl. a discussion-methods catalogue (`methods.html`, PRs #82/#83; `_headers` cache-busts CSS). It describes the released v2.0.0 (18 methods); **add Argument Mapping and Superforecasting when the next version ships** (`index.html`: 18 → 20 twice, +13 → +15; `methods.html`: the count and two cards) |
| Tests | 5384 passed, 9 skipped on macOS (`uv run pytest`, ~90 s; `uv run --with pytest-xdist pytest -n 10`, ~30 s; offline; runs in `.venv` via the `dev` group) |
| Docs | README, QUICKSTART, user manual, `docs/devel/`, HOWTO_MCP_SERVER, DEPLOYMENT and the deployment guide re-aligned with the code (2026-12-18); what that audit left open is under Open work |

## Flow error visibility (#71–#74, merged — keep these contracts)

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
  `models.ConfigurationError` marks "this deployment is set up wrong"; a
  mistyped base URL is the same kind (`httpx.InvalidURL`, and
  `httpx.UnsupportedProtocol` for one without a scheme), and
  `INVALID_URL_DETAIL` words it, because the text of an `InvalidURL` quotes
  the part it could not parse, which a typo can make a credential (#194).
  **Add new failure modes to the classifier, not to the notice wording** —
  notices live in `turns._SKIP_NOTICES` keyed by kind, and the toast wording
  in `static/turn-notices.js` is keyed by the result's `error_kind`.
- **`helpers.post_notice` is how a notice reaches the transcript.** It appends
  the in-memory `Message` first and guards `db.add_message` (a failed DB
  otherwise raised a second exception and the user saw nothing); it returns
  `(message, persisted)`, appends `unsaved_notice_suffix()` on a failed write,
  and callers surface `notice_unsaved`.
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
- **"No tool support" needs the provider to say so** (#207):
  `structured_output.is_tool_support_error` wants a 400, 404 (OpenRouter) or
  422 that mentions tools, says "unsupported" and is not about a tool's
  definition. Anything else keeps the provider's text in a structured phase;
  the plain tool loop uses the same check, but otherwise names only the error
  class and HTTP status and points to the log.
- **A rejected submission is not an empty turn** (#206):
  `AIResponse.rejection_reason` holds the last validation error, for the
  transcript notice; the toast names it as well. In phases that set
  `partial_output_key` the attempt with the most good items is kept after the
  last one failed (repo owner's call, 2027-01-01), and `partial_note` says what
  it lacks; `docs/devel/15-discussion-methods.md` has the rule.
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
  panel. Migration 018 flags the pre-#78 `'(Empty PDF)'` rows degraded and
  019 deletes their chunks and embeddings, so `doc_ask` and the library
  search find nothing to answer from; the row, its text and its warning stay
  (#80). 020 flags rows stored before 017 whose text holds U+FFFD (#156).
  Other rows older than 017 read as `full`: their parse was never recorded.
  Text that is not valid UTF-8 is decoded with `errors="replace"` and stored
  as `degraded` with `LOSSY_DECODE_NOTE` (#193, repo owner's call: flag it,
  guess no charset); U+FFFD already in valid UTF-8 stays `full`. Text that
  lost characters between 017 and #193 was stored as `full` and is not flagged.
- **Retrieval has a relevance floor** (`MIN_SIMILARITY_THRESHOLD`) and
  reports embedding-dimension mismatches as errors, not silence.
- **`validation.chapter_range()` owns chapter extent**; `extract_sections`
  must keep ending at any-level headers (stored `sections_json` depends on
  it). `resolve_range()` is shared by `doc_get_text` and `doc_summary`.
- **Failed extraction raises**: scanned PDFs name OCR as the remedy (only an
  *unimportable* backend means "install a library"); binary content raises
  instead of mojibake. `fetch_url_content` retries with backoff and enforces
  `MAX_DOCUMENT_BYTES` while streaming.
- Deliberate behaviour changes: text that decodes to more than 10% U+FFFD
  and image-only PDFs are now rejected rather than ingested as garbage.

**Testing lesson.** Mutate the fix back and watch a test fail; two
`caplog.at_level(logging.ERROR)` checks were vacuous (the code logs at WARNING).

**Known gaps:** no test for "some rows dimension-mismatched AND the rest
below threshold" in `doc_ask`; no summary regeneration, OCR or charset
detection; `INDEXING_RETRY_INTERVAL` hardcoded at 60 s.
Tests: `tests/test_tools_document*.py`, `tests/test_document_fidelity.py`
(each wiring mutation-checked), `tests/test_background.py`.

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
- **Flow errors too** (#157): `helpers.describe_internal_error` names the class
  alone unless the error is a `PublicMessageError` (`ConfigurationError` is
  one, so the setting to fix still shows), so every turn, summary, conclusion
  and Triage notice, the rotation "not saved" error, MCP `run_discussion` (turn
  loop and conclusion) and `Error: …`, and eval runs, auto-scoring and the LLM
  judge show `OperationalError`, not its path. A provider HTTP error still
  shows `HTTP <code>: <the provider's own message>` (`describe_turn_error`,
  repo owner's call). `recommend_method`, the memory config / connection-test
  routes (web and desktop), and the unexpected-fault branches of the image /
  URL fetch and MCP connection test go through these or `public_error` too; an
  MCP HTTP connection failure goes through
  `mcp_http_client.connection_error_text` (httpx errors: HTTP status, or class
  and log pointer; JSON-RPC errors keep their text, #160), a stdio server's
  `last_error` stays raw (missing binary); `describe_turn_error` names an
  `httpx.LocalProtocolError` by class, as h11 quotes the API key it rejects
  (and the log would hold it with the traceback, so `AIClient._check_api_key`
  refuses such a key first, #195);
  `RecommenderError` wraps a cause with `public_error`, and the judge's own
  reply check is a `JudgeReplyError` (a `PublicMessageError`), so its wording
  stays.
- **A bare class name is followed by `error_text.log_pointer()`** (#160, repo
  owner's call): "details in the application log"; in `--multi-user` "the
  server operator can find details in the log" (`operator_holds_log`, set for
  every route by `log_reader_middleware`); in `consensus-mcp` and the eval
  CLIs, which write no log file, "details in this program's stderr output"
  (`logs_to_stderr`, #183: a new program that only calls `basicConfig` must
  set it, and a test scans for that). `tool_load_failure()` words a tool
  package that failed to load; `get_state()` `log_pointer` ends the Profiles
  notice.

Tests: `tests/test_error_text.py`, `tests/test_tools.py` (`SECRET`),
`tests/test_flow_error_*.py`, `tests/test_app.py` (`TestRecommendMethodFailure`),
`tests/test_server_api.py`, `tests/test_tools_memory_*.py`
(`TestErrorTextIsSafe`), `tests/test_mcp_http_client.py`.

## Sandbox worker (#97, #163, #166, #169, #179, #189, #191, #196)

The sandboxed Python worker's contract (#97, #163, #166, #169, #179, #189,
#191, #196 — bubblewrap on Linux, the Seatbelt profile on macOS, the
environment allow-lists for the worker and for `uv pip install`, blocked
imports, and what of the host must never reach the model) lives in
[`docs/devel/contracts.md`](docs/devel/contracts.md); read it before
touching `tools_python/`, `sandbox_worker.py`, `frozen.py` or
`consensus.spec`.

## Speaking rotation and `method_state` saves (#104, #107, #147, #150, #152)

`app_discussion_rotation.update_rotation` is the only code that changes the
rotation of a started discussion; `serialize_method_state` raises on a value
JSON cannot encode (never add a fallback); every live-discussion save goes
through `helpers.save_method_state`. The full contract is in
[`docs/devel/contracts.md`](docs/devel/contracts.md); read it before touching
the rotation, roles, or a `method_state` write.

## Authentication, web server, URL fetches, visitor URLs, model list, tool loading, pricing

The `auth/` and `server/` contracts (incl. registration confirmed by email,
#139, #202, password reset by email, no account from an unverified provider
email, #128, and the per-client limits behind `CONSENSUS_TRUSTED_PROXIES`,
#201), URL fetches pinned to the checked addresses (#102), the
public-hosts-only rule for a `--multi-user` visitor's provider, MCP and
embedding URLs (#185, #186), the model list and its pickers (#187, #190,
#194), tool packages that fail to load (#96) and pricing downloads (#115,
#118) live in
[`docs/devel/contracts.md`](docs/devel/contracts.md); read it before touching
`auth/`, `server/`, `http_fetch.py`, `http_pinning.py`, `doc_add` in
`tools_document/`, `ConsensusApp._init_*_tools`, `pricing.py`,
`static/model-list.js`, `http_retry.py`, or code that builds an `AIClient`.

## Superforecasting (2027-01-01 — keep these contracts)

Design: `docs/superpowers/specs/2027-01-01-superforecasting-design.md`.

- **Every number is computed in code** (`methods/phases/_forecast_helpers.py`),
  never by a model: the pool is a weighted mean of the forecasts' log-odds (a
  forecast of 0 or 1 is clamped by `PROBABILITY_CLAMP` first, or its log-odds
  are infinite), and each weight is `max(WEIGHT_FLOOR, 1 − mean Brier)` over
  that participant's **final** forecast in every resolved Superforecasting
  discussion. `WEIGHT_FLOOR` is never 0: a zero weight drops a participant
  from the pool without saying so. A participant with no resolved question
  weighs `1 − BASELINE_BRIER` (chance level), so an unproven panel is uniform.
- **`init_db_state` is the one method hook that sees the `Database`**
  (`methods/base.py`), called by `start_discussion` **and by
  `switch_discussion_method`** — a Triage handoff that skipped it would flatten
  every weight to chance level and say "no resolved questions yet" to everyone,
  with nothing failing. Weights are looked up there once and stored in
  `method_state["track_record"]`, keyed by **`str(entity_id)`** —
  `method_state` round-trips through JSON, which has no integer keys — so a
  reload and the conclusion show the weights the pooling actually used. It
  holds everyone with a record, not only the opening panel, so a participant
  added later keeps theirs. Damaged rows and entries are skipped
  (`_is_forecast`): one must not stop a discussion from starting. A switch
  builds the new state **before** assigning it, so a failed lookup leaves
  Triage in place, to be retried.
- **Only a resolved question counts.** `discussions.outcome` (migration 021) is
  `unresolved`/`yes`/`no`; `db.get_resolved_forecast_rows` filters on it, and
  `app.resolve_outcome` refuses any other value, a discussion that has not
  concluded, and any method but Superforecasting. Resolving again with the
  other value is how a mistake is corrected (repo owner's call, 2027-01-01).
  The History tab asks "Did it happen?" on a concluded row and then offers
  the other value (`static/history.js` `outcomeHtml`, run in Node by
  `tests/test_history_outcome.py`; the click itself checked by hand).
- **The first round is blind, and hides forecasts only** (#214):
  `ForecastHandler.filter_context_message` returns `""` for the others'
  forecast turns, a participating moderator's included, and the context
  builder skips them. A turn is known by `FORECAST_LABEL` or
  `NO_FORECAST_NOTE`, so **keep one of the two in every turn** — one without
  either is shown to everyone. The "summary" strategy's stand-in for an older
  turn (`context_strategies.CONDENSED_TURN_PREFIX`) has id 0 and is hidden
  whatever it condenses. Everything else stays: the moderator's messages,
  notices, and what a participant says that is nobody's turn (news given to
  continue, or sent while paused), a number volunteered there included. The
  moderator is blind too, so `get_conclusion_prompt` quotes the turns itself
  when the discussion is concluded in that round; that Final Synthesis cites
  every number and stays in view if the question is then continued (#217).
  What was said **before a Triage handoff** skips the filter (#211), unless it
  was condensed: `init_db_state` stores the last message id under
  `UNFILTERED_THROUGH_KEY`, and a later method that hides turns but should
  show the Triage intake sets the same key.
- A forecast arrives through the forced `submit_forecast` tool; the free-text
  fallback (`extract_forecast`) takes a JSON `probability` field, and failing
  that a decimal or a percentage, **only when the text names one**, both
  notations counted together — the first of several is usually the base rate it
  reasoned from or the forecast it argues against, and that number would be
  pooled and scored as the participant's own; the turn gets `NO_FORECAST_NOTE`
  instead. A bare integer is never read ("1%" and "1 in 20" are not certainty).
  It **divides** by 100: `70 * 0.01` is 0.7000000000000001, and that reaches
  the transcript as the forecast.
- **Reopening or continuing a resolved question retires its outcome**
  (`app_discussion_state`, both paths out of `concluded`): the discussion stays
  in the `update` phase, so the next turn would replace the scored forecast
  with one made knowing the answer. The user resolves it again when it
  concludes again.
- **A reopened method runs one more full round, then announces its new result**
  (#212, every method; `_restart_finished_phase`): a finished phase is set back
  to its last round and `_complete_message_posted` is cleared. Before, the
  method counted as finished after one turn. A phase concluded midway keeps its
  round, also while it retries past its `rounds`. **A last phase's
  `should_advance` must not be true before a full round has run**, whatever
  `method_state` already holds: Double Crux's `resolve` and the Court's closing
  arguments check `phase_round` for this. A phase that gave up after its
  retries gets all of them again. A participant message that is nobody's turn
  (given to `continue_discussion`, or sent while paused) is stored under the
  turn **before**, next to a fresh `stamp_turn_index`, or a reload takes it for
  the speaker's turn and skips them; the stamp holds until a participant
  speaks, whatever notices are stored in between. **The turn number is
  restored from the speakers' messages only** (#215, `_next_turn_number` and
  `db.get_last_turn_taken`, on reopen and on reload): a notice posted once a
  turn has closed, or an expert's answer, is stored under the upcoming turn,
  and counting it cost the round's last speaker their turn under
  `max_rounds`. The notice for a skipped AI turn has the participant role and
  counts. A discussion concluded mid-round and reopened still ends its last
  round early (#218). Tests: `tests/test_reopened_method_result.py`,
  `tests/test_turn_number_restore.py` (mutation-checked).
- Not built: see the Superforecasting row in `ROADMAP.md`.

Tests: `tests/test_superforecasting.py` (maths and phases) and
`tests/test_superforecasting_flow.py` (real pipeline; the wiring
mutation-checked: drop the `init_db_state` call, ignore the weights in the
pool, or drop the concluded-status check, and a test fails).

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
use only its `SUPPORTED_KEYWORDS`. Undeclared arguments, values below `minimum`
and a `null` for a `*_id` / `*_ids` argument (name a new one to match) are
refused; `max_rounds` / `cost_limit` 0 = unlimited (repo owner's calls, #146).
A new desktop bridge method goes in a mixin **and** in `BRIDGE_API`; moved
code logs under its new module.

**Watch:** `methods/base.py` (499), `pricing.py` (498),
`app_discussion_state.py` (484) and `tools_document/handlers_rag.py` (484):
split before the next addition. `auth/database.py` (471), `static/auth.js`
(470) and `server/routes_auth.py` (465) are getting close.
`static/discussion-actions.js` (506) and `evaluation/static/eval.js` (645)
are over the cap; split them when next touched.

**Facade guards** (`tests/test_<name>_facade.py`) pin each package's `__all__`
by identity and AST-scan call sites (a dropped lazy re-export fails only in
production); keep them in step.

**Recipe for a split** (worked for all sixteen): (0) check coverage
(`uv run --with pytest-cov pytest -q --cov=consensus.<module> --cov-report=term-missing`)
and commit a characterization net — real `Database` (`tmp_db`), fakes only at
network/GUI edges, driving the production entry point — *before* a line moves,
fixing each defect it finds in its own commit; (1) move by line range with a
script that checks every moved line reappears once; (2) fix relative-import
depth, **including imports inside function bodies**, and `__file__` paths; (3)
re-export from `__init__.py` and point test patches at the submodule that
reads the name; (4) `uvx ruff check --select F <pkg>`, full suite; (5) add the
facade guard; (6) **mutate the new wiring and watch it fail**; (7) update every
doc naming the old file.

### Left over from the 2026-12-18 docs audit (no issue filed yet)

- **No live-view path to change the devil's advocate after start**: the
  backend supports it (#104), but Set DA exists only on the setup roster.

### Deferred follow-ups (no issue filed)

- The mail limit still counts Gmail's dotted variants of one inbox apart; the
  per-client limit bounds them (#201 closed the `+tag` case).
- Mail was checked against a local stub only, not a real SMTP server over
  STARTTLS or TLS.
- Panel diversity: family-level model grouping (`gpt-4o` vs `gpt-4o-mini`
  count as different estimators today) and a "diversify" auto-suggest.
- ToT expansion refines in place; add child generation if the beam starves.
- Double Crux loop-backs re-enter `hunt_cruxes` only, never `positions`, even
  when vague positions are why hunting fails.
- MCDA free-text weights parse only `(weight: N)` / `[weight = N]`; prose
  weights silently become `DEFAULT_WEIGHT` (humans only — the AI path is
  structured). A UI hint would close it.
- #28: per-claim citation mapping; opting Adversarial Collab
  `gather_evidence` and ACH `present_evidence` into evidence tracking; richer
  source picker.
- Packaging: `make_icns.sh` needs Pillow on system python3; icons blur small.
- Argument Mapping: raters see earlier ratings (as in MCDA); no links between
  branches and no graph view. Run with one 3B local model so far.
- Superforecasting: not run against a real model yet (scripted pipeline test
  only); a participant's track record is per database, so it is empty in every
  `--multi-user` session, and family-level model grouping (above) applies to
  its panel warning too.
- No DOM test harness: UI-only behaviour (Attach-evidence button, SSE reopen,
  the #96 and #81 notices) is verified by hand only. A module with few
  dependencies can be tested in Node, as `tests/test_render_markdown.py` and
  `tests/test_structured_form.py` do (skipped without Node).

### Open GitHub issues

- **#217** — Superforecasting: the Final Synthesis of a question concluded in
  the blind round cites every forecast, and stays in view when the question is
  continued. Needs the repo owner's call: hide it in that round or not.
- **#218** — a discussion concluded mid-round and reopened ends its last round
  early: the rotation restarts, but rounds are counted by turn number.
- #214 and #215 close when their PR (#216) is merged. Suggested next after
  these: a ⬜ item in `ROADMAP.md` (lazy message loading, Adversarial
  Decomposition, the counterfactual dependency graph), or the live-view
  devil's-advocate gap.

## Conventions and gotchas for the next session

- **Structured-phase conversions must keep `process_response`.** Humans type
  free text, and the structured path falls back to it after exhausted retries
  that left no good items.
  The real containment is each phase's give-up cap (`MAX_FRAMING_ATTEMPTS`,
  `MAX_VOTE_ROUNDS`, `phase_round` advancement).
- **Every condition-based phase (`rounds=0`) needs a give-up cap** so an
  unparseable group cannot loop forever (`MAX_*_ATTEMPTS` / `MAX_*_ROUNDS`
  constants — no magic numbers, per `docs/llm/golden_rules.md`).
- **A tool description over 1024 characters reaches the model as its first
  line only** (`MAX_TOOL_DESCRIPTION`; OpenAI answers a longer one with HTTP
  400). The human form shows all of it, so any list in it must also be in the
  system prompt.
- **Structured conversions include a required `reasoning` field**, rendered
  before the data display so a validated payload reads as a real contribution.
  Exceptions: `submit_beliefs` declares it optional; the `submit_claims` of
  Counterfactual Stress Testing has none (Argument Mapping's requires it).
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
- **Lint gate (#86):** any `ruff --select F` finding in `consensus/` fails.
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
- **#139, #128 (2026-12-29):** email confirmation is optional
  (`CONSENSUS_SMTP_*`), and an unverified provider email opens no account.
- **#156 (2026-12-27):** `add_document` keeps its `fidelity` default.
- **Prompts (2026-12-31):** the newest user-created prompt for a
  role/target/task replaces the default.
- **Server keys (2026-12-31):** in `--multi-user` a provider key set on the
  server keeps serving visitors who use the unmodified built-in provider.
- **Argument Mapping (2026-12-31):** Claims → Argue → Rate, no graph view;
  design in `docs/superpowers/specs/2026-12-31-argument-mapping-design.md`.
- **Superforecasting (2027-01-01):** track-record weighting, on yes/no
  questions the user resolves by hand in the History tab (design: see above).
- **#211, #214 (2027-01-02):** the blind forecasting round shows what was said
  before a Triage handoff, and after it hides forecast turns only.
