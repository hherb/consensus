# Built-in Tools Reference

Consensus provides a set of built-in tools that AI participants can use during discussions. Tools are assigned to entities via the **Profiles** tab and are invoked autonomously by the LLM during turn generation via OpenAI-compatible function calling.

This document lists every built-in tool, its parameters, behavior, and configuration requirements. For the underlying architecture (ToolRegistry, access control, execution flow), see [docs/devel/08-tool-use.md](devel/08-tool-use.md).

---

## Table of Contents

- [Web Search](#web-search)
- [Fetch Webpage](#fetch-webpage)
- [Consult Expert](#consult-expert)
- [Ask User](#ask-user)
- [Execute Python](#execute-python)
- [Install Python Package](#install-python-package)
- [Document Tools](#document-tools)
- [Image Tools](#image-tools)
- [Memory Tools](#memory-tools)
- [Tool Assignment](#tool-assignment)

---

## Web Search

**Provider:** `builtin` · **Module:** `tools_builtin.py` · **No optional dependencies**

Search the web for current information using Brave Search API (primary) or DuckDuckGo (fallback).

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `query` | string | yes | — | The search query |
| `num_results` | integer | no | 5 | Number of results to return (1–10) |

**Configuration:**
- Set `BRAVE_SEARCH_API_KEY` environment variable for Brave Search (higher quality)
- Without the key, falls back to DuckDuckGo HTML scraping (no key required)

**Output:** Numbered list of results with title, URL, and snippet.

---

## Fetch Webpage

**Provider:** `builtin` · **Module:** `tools_builtin.py` · **Uses:** `trafilatura` (default dependency)

Fetch a URL and extract its readable text content. Use after `web_search` to read the full content of a found page.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `url` | string | yes | — | The URL of the web page to fetch |
| `max_chars` | integer | no | 8000 | Maximum characters to return |

**Output:** Extracted readable text from the page, truncated to `max_chars`.

The fetch goes through `consensus/http_fetch.py`: transient faults are retried with backoff (a `Retry-After` up to 30 s is honoured; a longer one gives up at once), the HTML is capped at 10 MB while it streams, the whole fetch is bounded below the tool timeout, and hosts that resolve to private, loopback, link-local or other non-public addresses are refused on every redirect hop (in every mode, desktop included). The connection is pinned to the addresses the guard checked, so DNS rebinding cannot redirect it to an internal host (TLS is still verified against the hostname); when an HTTP(S) proxy is configured through the environment or system settings, the proxy resolves the name instead. An unexpected failure is reported by exception class only, never its message, which may contain a credentialed URL.

---

## Consult Expert

**Provider:** `experts` · **Module:** `app_api/mcp_experts.py` (registered in `app.py`) · **Requires:** configured MCP server + expert entity

Consult a specialist expert entity for authoritative analysis. Expert entities wrap MCP tool servers as consultable participants. The same provider registers `list_available_experts` (no parameters), which lists the expert entities, each marked `ready` or `unavailable`.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `expert_name` | string | yes | — | Name of the expert entity to consult |
| `query` | string | yes | — | The question or claim to present to the expert |

**Output:** The expert's analysis response, added to the discussion as the expert's message. The call times out after the expert definition's `timeout_seconds` (default 300).

An expert is `ready` once its MCP server is connected. Enabled servers connect when a discussion starts, before each AI turn, and when tools or experts are listed, so an expert shows `unavailable` only while its server is disabled or failing to connect (the MCP panel shows the reason).

See [MCP Expert Plugins](devel/13-mcp-expert-plugins.md) for setup details.

---

## Ask User

**Provider:** `interactive` · **Module:** `tools_ask_user.py` · **No optional dependencies**

Pause the AI's turn to request input from the human user. The frontend displays an inline input bubble. The AI's tool loop blocks (via `asyncio.Future`) until the user responds or the 5-minute timeout (`ASK_USER_TIMEOUT`) expires.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `question` | string | yes | — | The question or request to present to the human user |
| `context` | string | no | — | Additional context explaining why the input is needed |

**Behavior:**
- An inline input bubble appears in the message flow
- The user types a response and clicks Submit
- The AI continues its turn incorporating the user's answer
- Times out after 5 minutes with an informative error
- Reconnection-safe: pending requests survive page reloads

---

## Execute Python

**Provider:** `python_exec` · **Module:** `tools_python/` + `sandbox_worker.py` · **No optional dependencies**

Execute Python code in a secure, sandboxed subprocess. Designed for calculations, data analysis, string processing, ML experiments, and any computation that benefits from running actual code.

Not available in `--multi-user`, and neither is [Install Python Package](#install-python-package): the code and the installs would run as the server, which every visitor shares.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `code` | string | yes | — | Python code to execute |
| `description` | string | no | — | Brief description of what the code does (included in output) |

### Output format

The result contains these parts, in this order, each only when it has content (or `(no output)` if none do):

1. **`[description]`** — the `description` argument, if given
2. **Error** — traceback if the code raises (including `SystemExit`; output printed before it is kept), without the runner's own frames and with library paths shortened (`numpy/linalg/_linalg.py`), so it does not show where things are installed on the host
3. **Output** — anything written to stdout via `print()`
4. **Result** — the `repr()` of the last expression value (REPL-like behavior, similar to a Jupyter cell)
5. **Warnings** — anything written to stderr, shown only when there is no error

The combined text is truncated at 50,000 characters (`PYTHON_MAX_OUTPUT`).

### Security sandbox

Code is executed in an isolated subprocess with multiple defense layers:

| Layer | What it does |
|-------|-------------|
| **AST pre-analysis** | Rejects blocked imports (`os`, `subprocess`, `socket`, etc.), dangerous calls (`exec()`, `eval()`, `compile()`), and dunder access (`__subclasses__`, `__globals__`, etc.) *before* any execution |
| **Subprocess isolation** | Code runs in a separate process — crashes, OOM kills, or infinite loops cannot affect the main application |
| **Minimal environment** | The process starts with an allow-list of environment variables (`PATH`, `HOME`, locale, the `PYTHON*` and virtual-environment settings, and the thread and device settings of the numerical libraries such as `OMP_*` and `CUDA_*`), not the application's environment, so the API keys loaded from `.env` are not in it ([#189](https://github.com/hherb/consensus/issues/189)). A variable under one of those prefixes whose name reads as a credential (`KEY`, `TOKEN`, `SECRET`, `PASSWORD`) is left out too. The list is `WORKER_ENV_NAMES` / `WORKER_ENV_PREFIXES` / `WORKER_ENV_SECRET_WORDS` in `tools_python/constants.py` |
| **Restricted builtins** | Dangerous functions removed: `exec`, `eval`, `compile`, `__import__`, `breakpoint`, `getattr`, `setattr`, `delattr`, `memoryview`, `exit`, `quit`, `input`, `help`, `globals`, `locals`, `vars` |
| **Whitelisted imports** | Only modules in `ALLOWED_MODULES` can be imported; all others raise `ImportError` |
| **Sandboxed file I/O** | `open()` only allows paths inside a per-execution temp directory; `io.open` and `io.FileIO` are patched to enforce the same restriction |
| **Memory limit** | `RLIMIT_AS` set to 70% of available (free) system RAM (minimum 256 MB) |
| **CPU time limit** | `RLIMIT_CPU` set to `num_cores × 30s × 0.70` (minimum 10s) |
| **Wall-clock timeout** | Process killed after `CPU_limit × 1.5` seconds (minimum 30s); also killed if the turn is cancelled |
| **macOS sandbox-exec** | On macOS, wraps the subprocess with a Seatbelt profile that denies network access and allows writes only under the per-execution directory, which the worker gets as `TMPDIR` (so library caches land there too, and are deleted with it). Under `/Users`, `/Volumes`, `/private/tmp`, `/private/var/tmp`, `/private/var/folders` and Homebrew's data dirs (`/opt/homebrew/var`, `/usr/local/var`) it can read no file or listing except the interpreter's own directories (prefixes, `sys.path`, editable-install sources and namespace dirs, paths added by `.pth` files, the worker script's directory, the app bundle) and its run directory, so your home folder, other temp files, external drives and local service data (Postgres, Redis, ...) stay unreadable unless they are on the interpreter's import path (an import-path entry that is or contains your home folder is never re-allowed) ([#97](https://github.com/hherb/consensus/issues/97), [#163](https://github.com/hherb/consensus/issues/163), [#166](https://github.com/hherb/consensus/issues/166)). If the profile stops an import of a module that is on the import path, in a directory it does not re-allow, the error says it is a sandbox configuration problem, not a missing package ([#169](https://github.com/hherb/consensus/issues/169)) |
| **Linux bubblewrap** | On Linux, when [`bwrap`](https://github.com/containers/bubblewrap) is installed (`apt install bubblewrap`, `dnf install bubblewrap`) and may create namespaces, the process runs in its own: no network, no other processes, and a file system that holds only the system's programs and libraries (all of `/usr`, `/usr/local` included), a few lookup files from `/etc`, and the interpreter's and `LD_LIBRARY_PATH`'s directories, read-only, plus the writable per-execution directory. GPU devices are not in it, so CUDA is unavailable there; nor are the targets of a virtual environment whose files are links into a cache (`UV_LINK_MODE=symlink`), so its packages fail to import. The first run tries it out; if that fails (many containers and some distributions forbid unprivileged user namespaces) the reason is in the application log ([#191](https://github.com/hherb/consensus/issues/191)) |
| **No operating-system sandbox** | On Windows, and on Linux without a working bubblewrap, only the other layers apply, and the result of each run says so |

### Allowed modules

All of the following are available for `import`. Standard library modules are always present; scientific/ML libraries require prior installation (see [Install Python Package](#install-python-package)).

**Standard library:**

| Category | Modules |
|----------|---------|
| Math & numerics | `math`, `cmath`, `statistics`, `decimal`, `fractions`, `numbers`, `random` |
| Data structures | `collections`, `itertools`, `functools`, `operator`, `copy` |
| Serialization | `json`, `csv`, `struct` |
| Text processing | `re`, `string`, `textwrap`, `difflib`, `unicodedata` |
| Date & time | `datetime`, `time`, `calendar` |
| Hashing & encoding | `hashlib`, `base64`, `uuid`, `zlib` |
| Containers & algorithms | `bisect`, `heapq`, `array` |
| Formatting & types | `pprint`, `dataclasses`, `typing`, `enum`, `abc`, `contextlib`, `io` (StringIO/BytesIO only), `html` |

**Scientific / ML (if installed):**

| Category | Modules |
|----------|---------|
| Numerical computing | `numpy`, `scipy`, `sympy`, `mpmath` |
| Data analysis | `pandas` |
| Machine learning | `sklearn` / `scikit_learn`, `torch`, `torchvision`, `torchaudio`, `tensorflow`, `keras`, `jax`, `flax` |
| Visualization | `matplotlib`, `seaborn`, `plotly` |
| Specialized math | `hypercomplex` |
| Graphs & networks | `networkx`, `igraph` |
| Computer vision | `PIL` / `pillow`, `cv2` |
| Domain-specific | `astropy`, `Bio` / `biopython`, `shapely`, `pyproj`, `pint`, `uncertainties`, `regex` |

### Blocked modules

The following are always blocked at both AST analysis and runtime:

`os`, `sys`, `subprocess`, `shutil`, `pathlib`, `socket`, `http`, `urllib`,
`requests`, `httpx`, `ctypes`, `multiprocessing`, `threading`, `signal`,
`importlib`, `pickle`, `shelve`, `marshal`, `code`, `codeop`, `compileall`,
`py_compile`, `webbrowser`, `antigravity`, `turtle`, `tkinter`, `xml`, `lxml`,
`resource`, `gc`, `inspect`, `dis`, `pty`, `fcntl`, `termios`, `tty`,
`select`, `selectors`, `mmap`, `asyncio`, `concurrent`

### Examples

**Simple calculation:**
```
code: "import math\nmath.sqrt(144)"
→ Result: 12.0
```

**Data analysis:**
```
code: """
data = [23, 45, 67, 12, 89, 34, 56]
import statistics
print(f"Mean: {statistics.mean(data):.1f}")
print(f"Stdev: {statistics.stdev(data):.1f}")
sorted(data)
"""
→ Output:
  Mean: 46.6
  Stdev: 25.7

  Result: [12, 23, 34, 45, 56, 67, 89]
```

**Machine learning (requires torch):**
```
code: """
import torch
x = torch.randn(3, 3)
eigenvalues = torch.linalg.eigvalsh(x @ x.T)
eigenvalues
"""
→ Result: tensor([0.0234, 1.2456, 5.6789])
```

---

## Install Python Package

**Provider:** `python_exec` · **Module:** `tools_python/install.py` · **Requires:** `uv` on PATH

Request installation of a Python package from PyPI. The user is prompted to approve before installation proceeds. Use this when `execute_python` fails due to a missing library.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `package_name` | string | yes | — | PyPI package name (e.g. `numpy`, `hypercomplex`, `torch`) |
| `reason` | string | yes | — | Explanation of why the package is needed (shown to user) |

### Behavior

1. **Validation** — package name is checked against a strict regex (`^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$`) to prevent command injection
2. **Already-installed check** — looks up the distribution with `importlib.metadata.version(<package>)` in a subprocess (so `pillow`, `scikit-learn` etc. are found despite differing import names); returns immediately if it succeeds
3. **User approval** — emits a `user_input_request` event (same mechanism as `ask_user`); the frontend shows a prompt with the package name, reason, and the exact `uv pip install` command that will run. Unanswered after 5 minutes (`INSTALL_APPROVAL_TIMEOUT`), the request is treated as not approved
4. **Installation** — on user approval ("yes"/"y"/"approve"/"ok"), runs `uv pip install --python <interpreter> <package>` — targeting the interpreter Consensus runs on, which is the one the sandbox worker imports from — with a 2-minute timeout (a timed-out or cancelled install is killed). "no"/"n"/"deny" is a denial; any other reply is reported to the participant as *not a clear approval* and nothing is installed
5. **Result** — returns success or failure as a ToolResult

Not available in the bundled desktop app (DMG): there the tool returns an error pointing to the PyPI install (`uv tool install consensus-app`).

### Security

- Package names with shell metacharacters (`;`, `&&`, `$()`, backticks, spaces, slashes) are rejected. No shell is involved anyway: `uv` is launched with an argument list (`create_subprocess_exec`)
- The user must explicitly approve each installation — AI participants cannot install packages silently
- Installation uses `uv pip install` (never `pip` directly, per project convention)

---

## Document Tools

**Provider:** `documents` · **Module:** `tools_document/` · **Requires:** Ollama embedding service for `doc_ask` and `doc_list(full_library=true)`; the other tools work without it

Tools for ingesting, navigating, and querying reference documents during discussions. Summaries and `doc_ask` answers are generated with the calling participant's own model.

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `doc_add` | Add a document from a URL or from inline text | `url?`, `text?`, `title?`, `filename?` |
| `doc_list` | List discussion documents, or search the whole library | `full_library?` (needs `query`), `query?` |
| `doc_get_length` | Get character count of a document | `document_id` |
| `doc_get_text` | Get a slice of document text by character range | `document_id`, `from_char`, `to_char` |
| `doc_get_sections` | Get section headers with character offsets | `document_id` |
| `doc_get_chapter` | Get a named section's text, including all of its subsections | `document_id`, `header` |
| `doc_ask` | RAG-based Q&A: retrieve relevant chunks, LLM-generated answer with citations | `document_id`, `question` |
| `doc_summary` | Map-reduce summarization of a document or range | `document_id`, `from_char?`, `to_char?` |

Parameter names are defined in `consensus/tools_document/schemas.py` — check
there before wiring a client, and `to_char` accepts `-1` for "end of document".
Ranges are validated: a negative offset other than `-1`, a start past the end
of the document, or a start at or after the end returns an error rather than
an empty slice.

`doc_ask` only answers from chunks that score above a relevance threshold; if
none do, it says so rather than guessing. If chunks were indexed with a
different embedding model, it reports that a re-index is required instead of
returning a stale or misleading answer — and if only *some* chunks are
affected it still answers, but flags the retrieval as incomplete. If indexing
failed outright it instead reports the embedding service's own error message
and retries in the background once the service recovers.

`doc_add` is self-timed: one call (fetch, parse, summary and storage) may take
at most 180 s (`DOC_ADD_DEADLINE`, longer than the registry's generic tool
timeout because the summary call alone may take 120 s). A call cut off before
storage stores nothing; once stored, the document is kept.

URL documents are fetched with the same policy as images and `fetch_webpage`:
retry with backoff (honouring `Retry-After`), a 50 MB cap enforced while
streaming, and refusal of non-public addresses (localhost and intranet
included) on every redirect hop, with the connection pinned to the checked
addresses.

Supports PDF (via pdfplumber), HTML (via trafilatura), and plain
text/Markdown. What cannot be read faithfully is rejected or marked:

- **Scanned or image-only PDFs are rejected** with a hint naming OCR. No text
  is extracted from page images.
- **Text files should be UTF-8.** Other encodings are not detected: characters
  that do not decode are replaced and the document is marked `degraded`. A
  file with a NUL byte or more than 10% unreadable characters is rejected as
  binary.
- **HTML that readability extraction cannot handle** falls back to
  tag-stripping, is marked `degraded`, and says so in the result — the text
  may contain navigation or cookie banners rather than the article.

A degraded extraction is persisted (`documents.fidelity`, `parse_notes`) and
shown on every read, as `Degraded extraction: <notes>`: `doc_list` prints it
under the entry, `doc_ask` and `doc_summary` return it as
`extraction_warning`, and `doc_get_text`, `doc_get_chapter` and the
nothing-found replies prefix it to their text. A summary that could not be
generated is recorded as failed (`summary_status`) and listed as
`(summary unavailable — generation failed)`, never stored as the summary.

---

## Image Tools

**Provider:** `images` · **Module:** `tools_image/` · **Uses:** Pillow (default dependency) for resizing

Tools for working with images in discussions. Vision-capable models receive images as multimodal content blocks automatically; non-vision models use `describe_image` to get text descriptions.

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `describe_image` | Get a detailed description using a vision model: the caller's own model if it accepts images, else the moderator's if that one does, else the caller's anyway | `image_id`, `question?` |
| `list_images` | List all images attached to the discussion | — |
| `add_image_url` | Add an image from a URL to the discussion | `url`, `title?` |

Security: path traversal protection, SSRF protection (blocks non-public addresses on every redirect hop), retry with backoff, 20 MB size limit enforced while streaming, MIME validation (raster bytes must decode with Pillow), auto-resize for large images. SVGs are stored and listed but never sent to vision models (`describe_image` refuses them). Served images carry a CSP that blocks script.

---

## Memory Tools

**Provider:** `memory` · **Module:** `tools_memory/` · **Requires:** Ollama embedding service (`POST <endpoint>/api/embeddings`, configured in the Memory tab)

Long-term personal memory and knowledge graph for AI participants. Each entity maintains its own private memory, scoped by entity ID.

| Tool | Description | Key Parameters |
|------|-------------|----------------|
| `memory_store` | Store an observation, position, or insight | `content` |
| `memory_recall` | Semantic search over personal memories | `query`, `limit?` |
| `memory_forget` | Delete a specific memory by ID | `memory_id` |
| `discussion_search` | Semantic search across all past discussion messages | `query`, `limit?`, `topic_filter?` |
| `kg_assert` | Assert a knowledge triple (subject → relation → object) | `subject`, `relation`, `object`, `description?` |
| `kg_query` | Query the knowledge graph | `query`, `mode?` ("search", "neighbors") |

Default prompt templates encourage AI participants to recall past context before responding and store key insights after contributing.

When the embedding service is unreachable the tools return a `MemoryUnavailableError` message that names the redacted endpoint and the failure class (and HTTP status), e.g. `Cannot connect to embedding service at http://localhost:11434 (ConnectError)` — never the raw exception text. Timeouts and 5xx responses are retried with backoff first.

---

## Tool Assignment

Tools are assigned to AI entities via the **Profiles** tab in the UI. Each assignment has an **access mode**:

| Mode | Behavior |
|------|----------|
| `private` | Only the assigned entity can use the tool |
| `shared` | All entities in the discussion can use the tool |
| `moderator_only` | Only the moderator can use the tool |

Per-discussion overrides can disable specific tools for a particular discussion.

### Always-registered providers

| Provider | Tools | Dependencies |
|----------|-------|-------------|
| `builtin` | `web_search`, `fetch_webpage` | None (DuckDuckGo fallback); `BRAVE_SEARCH_API_KEY` for Brave Search |
| `experts` | `consult_expert`, `list_available_experts` | MCP server + expert entity |
| `interactive` | `ask_user` | None |

### Tool packages

These are default dependencies and normally load at startup. Each loads
through `ConsensusApp._load_tool_package`: if one fails to import or
construct (a broken install), it is left out, the failure is logged, and
`get_state()["tool_load_failures"]` lists it, which the Profiles tab shows as
a notice above the tool list ("… tools failed to load; see the application
log for the cause").

| Provider | Tools | Dependencies |
|----------|-------|-------------|
| `documents` | `doc_add`, `doc_list`, `doc_get_length`, `doc_get_text`, `doc_get_sections`, `doc_get_chapter`, `doc_ask`, `doc_summary` | `sqlite-vec`; Ollama embedding service for retrieval |
| `images` | `describe_image`, `list_images`, `add_image_url` | Pillow (default dependency) |
| `memory` | `memory_store`, `memory_recall`, `memory_forget`, `discussion_search`, `kg_assert`, `kg_query` | `sqlite-vec`; Ollama embedding service |
| `python_exec` | `execute_python`, `install_python_package` | None (`uv` on PATH for package install) |

Tools of enabled MCP servers are added to this list once the server
connects, which happens the first time a discussion, an AI turn or a tool
list needs them (see [Consult Expert](#consult-expert)).
