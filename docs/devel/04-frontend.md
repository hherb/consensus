# 4. Frontend (HTML / CSS / JS)

[Back to index](programmer-manual.md) | [Previous: Backend Modules](03-backend-modules.md) | [Next: Database](05-database.md)

---

The frontend is a **single-page application** built with vanilla JavaScript
organised as **ES modules** -- no frameworks, no build step, no npm.

## Module Structure

The frontend JS has been split from a monolithic `app.js` into focused modules:

| Module | Purpose |
|--------|---------|
| `app.js` | Entry point (`bootstrap()`), event wiring, tab switching, SSE stream with reopen/backoff |
| `api.js` | `initApi()`, `DesktopAPI` / `WebAPI` adapter classes, call watchdog timeouts |
| `state.js` | Global `state` object, `onStateUpdate()`, render callbacks, `processing` flag |
| `utils.js` | `$`, `$$`, `escHtml`, `renderMarkdown`, `showToast` and toast durations |
| `setup.js` | New Discussion tab rendering |
| `providers.js` | Providers tab |
| `profiles.js` | Profiles tab (entity editor, tool assignment) |
| `prompts.js` | Prompts tab |
| `history.js` | History tab |
| `discussion.js` | Active discussion view (sidebar, messages, storyboard, input area) |
| `discussion-actions.js` | Start, send, the AI turn loop (`processCurrentTurn`), pause/resume/reopen, conclude, reassign, mediate, cost-limit dialog |
| `turn-notices.js` | Pure wording for a skipped-turn toast, keyed by the backend's `error_kind` |
| `structured-form.js` | Schema-driven form for a human turn in a structured phase (#57) |
| `method-switch.js` | Recovery dialog for a Triage handoff blocked by the tool-capability gate |
| `model-list.js` | Fetches a provider's model list for both model pickers and prints, under the picker, why it could not be loaded (#187); drops the answer of a fetch a newer one has replaced (#194) |
| `ask-user.js` | Inline input bubble for an AI's `ask_user` request (and package-install approval) |
| `documents.js` | Document panel (upload, URL add, list, remove) |
| `images.js` | Image panel (upload, URL add, grid, lightbox) |
| `experts.js` | MCP expert consultation dialog |
| `mcp.js` | MCP server management dialog |
| `memory.js` | Memory configuration settings |
| `export.js` | JSON/HTML/PDF export |
| `auth.js` | Authentication UI (login/register/OAuth) |
| `byok.js` | BYOK key management UI |

## `index.html` -- Page Structure

Two top-level `<section>` elements, toggled with the `.hidden` class:

- **`#setup-phase`** -- shown before a discussion starts. Contains a tab bar
  with tabs:
  - *New Discussion* -- topic input, entity picker and roster (roles,
    per-member context strategy), discussion method selector with "Suggest
    Method", context strategy default, round/cost limits, document panel,
    image panel, start button
  - *Providers* -- manage API provider endpoints (and BYOK keys in web mode)
  - *Profiles* -- manage entity profiles (human/AI/expert), including tool
    assignments
  - *Prompts* -- edit prompt templates
  - *Memory* -- memory system configuration (Ollama endpoint, model)
  - *History* -- browse, load, export, delete and restore past discussions

- **`#discussion-phase`** -- shown during an active discussion. A header
  with the turn and cost badges and the Reassign, Mediate, Pause / Resume,
  Resume Discussion (reopen), Conclude and Export controls, then a
  three-column grid:
  - Left: participant sidebar with speaking indicator, plus an "Add
    Participants" panel while paused
  - Centre: message feed + input area (with "Consult Expert" and "Attach
    evidence" buttons when they apply)
  - Right: storyboard panel (running summaries)

- **`#auth-phase`** -- login/register screen (multi-user mode only).

Nine `.dialog-overlay` modals live in `index.html`: provider, profile
(entity), prompt, moderator input (summary or mediation), BYOK key, MCP
server, turn reassignment, blocked method switch and cost limit reached.
`experts.js` builds the expert consultation dialog and `images.js` the image
lightbox at runtime.

## `style.css` -- Theming and Layout

**Dark/light theme:** CSS custom properties in `:root` define dark mode
colours. A `@media (prefers-color-scheme: light)` block overrides them for
light mode. The theme follows the OS preference automatically.

**Layout:** The discussion phase uses CSS Grid with three columns
(`200px 1fr 260px`). Responsive breakpoint at 900px collapses to a single
column.

**No external dependencies.** All styling is self-contained.

## API Adapters (`api.js`)

Two classes (`DesktopAPI` and `WebAPI`) provide the same interface but
communicate differently:
- `DesktopAPI` calls `window.pywebview.api.<method>()` (synchronous Python bridge)
- `WebAPI` uses `fetch('/api/<method>', ...)` (HTTP POST with JSON, or
  multipart for file uploads)

`initApi(authCallbacks)` selects the adapter at startup:
```javascript
if (window.pywebview) {
    installBridgeWatchdog();
    api = new DesktopAPI();
} else {
    api = new WebAPI(authCallbacks);
}
```

Both adapters expose methods for tool management, document management
(`uploadDocument()`, `addDocumentFromUrl()`, `getDiscussionDocuments()`),
image management (`uploadImage()`, `addImageFromUrl()`,
`getDiscussionImages()`), memory configuration, MCP servers and experts, and
all other app methods.

**Watchdog:** a lost pywebview promise or dropped HTTP response must become
an error, not an eternal await. Calls listed in `GENERATION_CALLS`
(`generate_ai_turn`, `complete_turn`, `conclude`, uploads, ...) time out
after `GENERATION_TIMEOUT_MS` (30 min), everything else after
`DEFAULT_CALL_TIMEOUT_MS` (2 min). Desktop wraps the bridge in a `Proxy`;
`WebAPI._post()` uses an `AbortController`.

**`WebAPI._post(method, data)`** sends JSON (multipart uploads carry the
`X-Consensus-Request` header the CSRF guard accepts instead), adds the BYOK
`X-API-Keys` header, feeds `json.state` to `onStateUpdate()` and returns
`json.result`. A non-2xx reply is toasted and returned as `{error}`.
`DesktopAPI` returns what the bridge returns; an exception inside a bridge
method arrives as a **rejected promise**, so callers must handle both shapes.

## Global State (`state.js`)

A single `state` object holds the full application state, updated by
`onStateUpdate(newState)`. The state module manages render callbacks and
exports helper functions like `getEntity()`.

### `onStateUpdate(newState)`

Called whenever the backend pushes new state (desktop mode) or after each API
response (web mode). It merges the new state, re-renders all UI panels, and
manages the setup/discussion phase transitions.

### Key rendering functions

| Function | Module | Renders |
|----------|--------|---------|
| `renderProviders()` | `providers.js` | Provider list in the Providers tab |
| `renderProfiles()` | `profiles.js` | Entity profile list in the Profiles tab |
| `renderPrompts()` | `prompts.js` | Prompt template list in the Prompts tab |
| `renderHistory()` | `history.js` | Discussion history list in the History tab |
| `renderSetupTab()` | `setup.js` | New Discussion tab (topic, entities, method) |
| `renderDocumentPanel()` | `documents.js` | Document list, upload, URL input |
| `renderImagePanel()` | `images.js` | Image grid, upload, URL input |
| `renderDiscussion()` | `discussion.js` | Whole discussion view: sidebar, new messages (incremental), new storyboard entries (incremental), input area / structured form |

### Discussion automation

When the current speaker is AI, the frontend automatically calls
`api.generateAiTurn()` followed by `api.completeTurn()`. This is handled in
`processCurrentTurn()` (`discussion-actions.js`), which loops for
consecutive AI speakers and stops on:

- a human speaker (an AI moderator summarises in `completeTurnFlow()`; a
  human moderator gets the moderator dialog);
- an error from either call -- including a rejected desktop promise, which
  must be treated as a stop or the loop repeats paid turns;
- the flags `handleTurnLimitFlags()` checks on the `complete_turn` result:
  `max_rounds_reached` and `method_complete` (both conclude),
  `cost_limit_reached` (cost-limit dialog) and `method_switch_blocked`
  (opens the `method-switch.js` recovery dialog).

A turn the backend skipped returns `skipped` with an `error_kind`
(`provider`, `config` or `internal`); `turn-notices.js`
`skipToastMessage()` words the toast by kind, so the UI does not blame the
provider for a Consensus bug or Consensus for a missing API key. The
transcript notice itself comes from the backend.

### Structured input form

When `state.current_input_spec` is set (a human participant's turn in a
structured phase), `discussion.js` renders `structured-form.js` in place of
the plain composer: one widget per JSON-schema property, or a guided-JSON
textarea when the schema is not renderable. Submit and skip go through
`submit_human_structured_message`. A paused discussion keeps the plain
composer open for free text (issue #60), but never mounts the form.

### ask_user requests

`ask-user.js` handles the `user_input_request` event (SSE in web mode,
`window.onUserInputRequest` in desktop mode, or `state.pending_user_input`
after a reload) with an inline input bubble and answers through
`submit_user_input`.

### Server-Sent Events (web mode)

`app.js` opens `EventSource('/api/events')` after the first `get_state`
call, so a first visit's stream joins the session that call created. It
listens for `tool_progress`, `user_input_request` and `session_expired` (a
notice). If the stream closes with an error status it calls `get_state` and
reopens it with exponential backoff (`SSE_REOPEN_DELAY_MS`), showing a
notice after `SSE_REOPEN_MAX_ATTEMPTS` failures.

### Tool call display

Messages that include tool calls render an inline collapsible section showing
each tool invocation, its arguments, and the result. This allows users to
inspect the AI's tool usage during turn generation.

### Entity profile tool assignment

The Profiles tab includes a tool assignment interface within the entity editor.
Users can:
- View available tools
- Assign tools to entities with an access mode (`private`, `shared`,
  `moderator_only`)
- Remove tool assignments

Tool packages that failed to load (`state.tool_load_failures`) are named
above the tool list (`_toolLoadNotice()`), since their tools are otherwise
just absent. The notice ends with `state.log_pointer`, the backend's wording
of where the cause is.

### Markdown rendering

`renderMarkdown()` converts a subset of Markdown to HTML (headers, bold,
italic, code blocks, lists). HTML is escaped first to prevent XSS.

### Document panel (`documents.js`)

The New Discussion tab includes a "Reference Documents" card where users can
attach documents for AI participants to analyse via RAG tools. Supports:
- File upload (PDF, HTML, TXT) via native file picker (desktop) or `<input>`
- URL ingestion (fetches and extracts text)
- List of attached documents with remove buttons; `_docWarnings()` shows a
  degraded extraction (`fidelity`/`parse_notes`) and a failed summary on each
  entry, worded as `tools_document/handlers_rag._extraction_warning` (change
  both together)

### Image panel (`images.js`)

The New Discussion tab includes a "Reference Images" card where users can
attach images for visual context. Supports:
- File upload (PNG, JPEG, GIF, WebP) via native file picker (desktop) or `<input>`
- URL ingestion (fetches image with SSRF protection)
- Thumbnail grid with lightbox (click to enlarge)
- Remove buttons per image
- Inline message images (`renderMessageImages()` appends thumbnails to messages
  that have `image_ids`)

### Export

The frontend handles JSON, HTML, and PDF export (`export.js`). The live
discussion exports the current state; a History entry is exported from
`get_export_data`. Desktop saves files through the bridge's `save_file()`
dialog. PDF export renders the export HTML and prints it (`window.print()`;
desktop shows a toolbar with a "Print / Save as PDF" button).

### BYOK UI

In web mode, the frontend provides a "Set Key" button for each
provider. Keys are stored in `sessionStorage` (never persisted) and sent via
the `X-API-Keys` HTTP header on each request.

### Pause/resume UI

The discussion view includes Pause and Resume buttons in the control panel.
While paused, a participant management panel appears allowing the user to add
or remove entities from the discussion; a failed rotation save comes back as
`{error}` and is toasted. The composer stays open while paused: a human's
free-text message is recorded but the turn does not advance until Resume
(issue #60). A concluded discussion shows "Resume Discussion"
(`reopen_discussion`), which reopens it as paused.

### Entity soft-delete UI

The Profiles tab shows dimmed styling for inactive (soft-deleted) profiles with
a Reactivate button. Delete confirmation dialogs include informative toast
messages explaining whether the entity was hard-deleted or deactivated.

### Authentication UI (multi-user mode)

In multi-user web mode, the frontend manages authentication state through two
globals:

- `authUser` — the current authenticated user object, or `null`
- `authRequired` — whether the server requires authentication

**Bootstrap flow:**
1. `bootstrap()` creates the API adapter
2. In web mode, calls `checkAuthStatus()` which fetches `/auth/status`
3. If `authRequired && !authUser`, or the page was opened from a mailed link
   (`#confirm=<token>` or `#reset=<token>`), shows the login screen or the form
   that finishes the registration or the password reset
4. Otherwise, initialises the app normally

**UI elements:**
- **`#auth-phase`** — login/register forms with a toggle between them, and the
  form a mailed link opens
- **`#user-bar`** — top bar showing the authenticated user's display name and a
  sign-out button
- **OAuth buttons** — rendered dynamically based on configured providers
  returned from `/auth/status`

**401 handling:** `WebAPI._post()` intercepts HTTP 401 responses and redirects
to the login screen automatically.

**Listener guard:** A `_authListenersAttached` flag prevents duplicate event
listeners when toggling between `showAuthPhase()` and `showAppPhase()`.

---

[Next: Database](05-database.md)
