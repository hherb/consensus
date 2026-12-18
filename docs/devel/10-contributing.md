# 10. Contributing

[Back to index](programmer-manual.md) | [Previous: Prompts, Providers, and Security](09-prompts-providers-security.md)

---

## Common Tasks for New Contributors

### Adding a new backend feature

1. Add the method to `ConsensusApp` via the matching `app_api/` mixin
   (logic for larger features goes in an `app_*.py` domain module)
2. Expose it in **both**:
   - `server/` -- add an entry to the `handle_api` dispatch table in
     `routes_api.py` (simple methods; the entry must have the
     `lambda: partial(app.x, …)` shape and read numbers with
     `request_io.int_field` / `float_field`, so bad input is a 400 naming
     the field — see [contracts.md](contracts.md); pin it in `DISPATCH` in
     `tests/test_server_api.py`), or a dedicated REST handler in a
     `routes_*.py` module registered in `app_factory.py` (and in
     `tests/test_server_facade.py`'s route table) for resource-oriented
     features like documents/images
   - `desktop/` -- add a method to the matching `DesktopBridge` mixin
     (`catalog.py`, `discussion.py` or `files.py`; use `_run_async()` if
     async) and to `BRIDGE_API` in `tests/test_desktop_bridge_api.py`
3. If it needs new UI, add methods to both API adapter classes in
   `static/api.js` (`DesktopAPI` and `WebAPI`), then create or update the
   relevant JS module in `static/`

### Adding a new database table or column

1. Create a numbered SQL migration file in `consensus/migrations/` (e.g.
   `008_my_feature.sql`). The migrator auto-discovers files matching
   `^(\d{3})_.*\.sql$` and applies them once each.
2. Add a CRUD mixin in `consensus/db/` (e.g. `my_feature.py`) and add it to
   the `Database` class in `db/__init__.py`
3. Expose through `ConsensusApp`, `server/`, and `desktop/` as needed

### Adding a new prompt template

Add it to the `defaults` list in `Database._seed_default_prompts()`. Note that
seeds only run when the prompts table is empty (fresh database), so existing
databases won't get new defaults automatically. Consider adding a migration
for existing users.

### Adding a new tool

1. Write a handler function (sync or async) that accepts
   `(arguments: dict, context: ToolContext)` and returns a `ToolResult`;
   word any catch-all with `error_text.public_error()`, never `str(exc)`
2. Create a `PythonToolProvider` and register the tool with
   `provider.register(ToolDefinition(...), handler)`
3. Register the provider in `ConsensusApp._init_builtin_tools()`, or, for a
   package that may fail to import, in its own `_init_*_tools()` through
   `_load_tool_package()` with an `*_available` flag listed in
   `get_state()["tool_load_failures"]`
4. Users assign the tool to entities via the Profiles tab UI

See [Tool Use](08-tool-use.md) for detailed examples.

### Modifying the frontend

The frontend JS is organised as ES modules in `static/`:
- Edit the relevant module for logic changes (e.g. `profiles.js`, `discussion.js`)
- Edit `static/api.js` to add new API adapter methods
- Edit `static/style.css` for styling changes
- Edit `static/index.html` for structural changes
- No build step needed; just refresh the browser / restart the app

### Debugging tips

- **Logs:** `config.setup_logging()` (called from `__main__.py`) logs at
  INFO to the console and to a rotating file, `<data dir>/logs/consensus.log`;
  the path is printed at startup. For DEBUG output, pass
  `level=logging.DEBUG` there.
- **Web mode with `--debug`:** The flag is accepted but not passed to
  `launch_web`, so it has no effect in web mode
- **Desktop mode with `--debug`:** Passes `debug=True` to `webview.start()`,
  which enables browser developer tools in the webview
- **Database inspection:** The SQLite file is at the path returned by
  `config.get_db_path()`. Open it with `sqlite3` or any SQLite browser.
- **AI request debugging:** `AIClient` uses Python's `logging` module with
  `logger.debug()` calls for failed requests
- **Tool debugging:** Tool execution results (including errors) are recorded in
  `ToolCallRecord` objects and stored in `messages.tool_calls_json`. Inspect
  message records in the database to see tool call history.

---

## Conventions and Patterns

### Python

- **Dataclasses for data, classes for behaviour.** Domain objects in
  `models.py` are pure data. Behaviour lives in `Moderator`, `ConsensusApp`,
  etc.
- **Async by default.** All AI-calling and HTTP code is async. Desktop mode
  bridges async to sync with `run_coroutine_threadsafe`.
- **Error returns over exceptions.** Most `ConsensusApp` methods return
  `{"error": "..."}` dicts rather than raising exceptions. Exceptions from
  the AI layer are caught and converted to error dicts.
- **Errors are shown, logged, and never leak.** Every caught error reaches
  the UI (golden rule 6) and the log. A catch-all shows
  `error_text.public_error(summary, exc)` — the exception class, never its
  message (#92); only a `PublicMessageError` keeps its own wording. Flow
  errors are classified by `app_discussion_flow.helpers.classify_flow_error`
  and posted with `helpers.post_notice` (HANDOVER.md, "Flow error
  visibility").
- **Network calls retry.** Use `http_fetch.fetch_capped` for URL fetches
  (retry with backoff, size cap, SSRF guard) and `AIClient` for LLM calls
  (`_post_with_retry`); never add a bare one-shot request.
- **Files stay under ~500 lines.** Split early into a package (issue #61):
  re-export from `__init__.py` and keep its facade guard
  (`tests/test_<name>_facade.py`) in step. HANDOVER.md has the split recipe.
- **No magic numbers.** Put them in the package's `constants.py`.
- **Thread safety via lock.** Only one write lock in `Database`. Reads are
  lock-free (SQLite WAL handles concurrent reads).
- **No type annotations on `kwargs`.** The codebase uses `**kwargs: object` for
  generic update methods.

### JavaScript

- **No framework, no build step.** The frontend is vanilla JS ES modules.
- **`$` and `$$` helpers** (in `utils.js`). `$('#id')` is
  `document.querySelector`, `$$('.class')` is `querySelectorAll`.
- **Incremental rendering.** Messages and storyboard entries track how many
  have been rendered and only add new ones. Full re-renders happen for setup
  panels.
- **API adapter pattern.** `DesktopAPI` and `WebAPI` provide the same
  interface, selected at startup based on `window.pywebview` detection.

### Tests and lint

```bash
uv run pytest                                # the whole suite, offline
uv run pytest tests/test_tools.py -q         # one file
uvx ruff check --select F consensus          # what tests/test_lint.py gates
```

`uv run` syncs the `dev` dependency group (pytest, pytest-asyncio, ruff).
`pytest-asyncio` runs in `asyncio_mode = auto`, so write async tests as
`async def`. The suite never touches the network: `tests/conftest.py`
stubs pricing downloads, and LLMs are faked at
`AIClient._post_with_retry` (see `tests/eval_runner_helpers.py`). Write the
failing test first, and mock the `AIClient`, never the method under test.

### State flow

```
Backend mutation
    --> app.get_state() builds full state dict
    --> Sent to frontend (HTTP response or evaluate_js)
    --> onStateUpdate(newState) in app.js
    --> Selective UI re-rendering
```

The frontend never has partial state. Every update receives the entire
application state.

---

## Current Limitations and Future Work

These are known gaps that represent good contribution opportunities:

- **Lint covers pyflakes only.** `tests/test_lint.py` gates
  `ruff check --select F` on `consensus/`. No formatter, wider rule set, or
  mypy, and `tests/` itself is not linted.
- **No CI test pipeline.** There are no GitHub Actions workflows; the suite
  and lint gate run locally. GitHub's CodeQL code scanning does check pull
  requests, and a high-severity alert blocks merging.
- **No streaming responses.** `AIClient.stream()` exists but is unused. The
  frontend doesn't handle streaming display.
- **SSE for progress and prompts only.** The SSE endpoint (`/api/events`)
  forwards `tool_progress` and `user_input_request` events (and, in
  `--multi-user`, a final `session_expired`). General state push via SSE or
  WebSocket is not yet implemented (the desktop mode does have push via
  `evaluate_js`).
- **Markdown rendering is basic.** The `renderMarkdown()` function handles
  common cases but doesn't cover the full CommonMark spec.
- **No internationalisation.** All UI text is hardcoded in English.

---

*This manual reflects the codebase as of December 2026. If you find it out of
date, please update it as part of your contribution.*
