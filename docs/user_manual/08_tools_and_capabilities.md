# Chapter 8: Tools and Capabilities

AI participants can use tools during their turns — capabilities that go beyond pure text generation. Tools are assigned per-entity in the Profiles tab (see [Chapter 3](03_profiles_and_entities.md#tool-assignments)). If a whole tool package failed to load, the Profiles tab names it in a warning and its tools are missing from the list.

## Web Search

Enables AI participants to search the internet and fetch web pages.

**Tools provided:**
- `web_search(query, num_results)` — Searches using Brave Search API (primary) or DuckDuckGo (fallback). Returns titles, URLs, and snippets — 5 results by default, up to 10.
- `fetch_webpage(url, max_chars)` — Fetches a URL and extracts readable text content (up to 8000 characters by default). Transient failures are retried, but the whole fetch must finish within 20 seconds.

**Setup:** For Brave Search, set the `BRAVE_SEARCH_API_KEY` environment variable. DuckDuckGo works without any key but has lower quality results.

**Private addresses are off limits.** `fetch_webpage` — like `doc_add` and `add_image_url` below — refuses any URL whose host resolves to a private or internal address (localhost, your local network, link-local and cloud-metadata addresses), in every mode. The check is repeated on every redirect, and (unless a proxy is configured) the connection goes only to the address that was checked, so a public URL cannot be turned into a request to an internal machine.

**When to enable:** When participants need current information, need to fact-check claims, or the topic requires real-world data not in the model's training data.

## Ask User (Interactive Input)

Allows AI participants to pause mid-turn and ask the human user a question.

**Tools provided:**
- `ask_user(question, context)` — Pauses generation, shows an inline input bubble in the chat, waits for user response (5-minute timeout; pausing or concluding the discussion cancels it).

**When to enable:** When you want AI participants to be able to clarify ambiguities, request additional information, or check assumptions with the user during their turn.

## Document Tools

Provides AI participants with access to documents attached to the discussion and across the document library. See [Chapter 9](09_documents_and_images.md) for document management details.

**Tools provided:**
- `doc_add(url/text/filename, title)` — Add a new document. One call has 3 minutes in total to fetch, parse, summarise and store it
- `doc_list(full_library, query)` — List discussion documents or search the full library
- `doc_get_length(document_id)` — Get document size
- `doc_get_text(document_id, from_char, to_char)` — Read a specific range
- `doc_get_sections(document_id)` — List markdown headers with offsets
- `doc_get_chapter(document_id, header)` — Read a specific section
- `doc_ask(document_id, question)` — RAG-powered Q&A with citations
- `doc_summary(document_id, from_char, to_char)` — Map-reduce summarisation

**When to enable:** When the discussion involves specific documents, papers, reports, or data that participants should be able to reference.

## Sandboxed Python Execution

Allows AI participants to write and execute Python code in a secure sandbox. Not available on a shared (`--multi-user`) server, where the code would run on a machine every visitor shares.

**Tools provided:**
- `execute_python(code, description)` — Run Python code in a subprocess with restricted access. REPL-like: the value of the last expression is captured and returned.
- `install_python_package(package_name, reason)` — Request installation of a PyPI package. The request appears in the chat as a question showing the exact `uv pip install` command; type **yes** to approve or **no** to deny (5 minutes to answer). Not available in the bundled macOS app.

**Available libraries:** Standard library modules (math, statistics, collections, itertools, json, re, datetime, csv, etc.) plus scientific and ML libraries when installed (numpy, scipy, pandas, matplotlib, torch, etc.). Imports outside this allowed list are refused even if the package is installed.

**Security:** Code is checked before it runs (modules such as `os`, `subprocess` and `socket` and functions such as `eval` are refused), then runs in a separate process with:
- No network access
- No system commands
- File I/O limited to a temporary directory created for that run
- Resource limits: 70% of free RAM, 70% of CPU cores, and a wall-clock timeout
- Only the environment variables Python and the numerical libraries need, so the API keys Consensus has loaded are not passed to it
- On macOS, an additional operating-system sandbox (`sandbox-exec`) that blocks the network, lets the code write only inside its run directory, and stops it reading files in user-data locations (home folders, external volumes, temp folders, Homebrew service data) beyond what Python itself needs
- On Linux, the same kind of sandbox when `bubblewrap` is installed and allowed to run (`apt install bubblewrap`): no network, and nothing visible but the system's programs and libraries, Python and the run directory. Graphics cards are not visible to the code either

On Windows, and on Linux without a working bubblewrap, there is no operating-system sandbox; each result then ends with a note that says so.

If the macOS sandbox stops the code runner from loading its own files, the tool reports a server configuration problem rather than an error in the code; the details are in the application log.

**When to enable:** When participants need to perform calculations, data analysis, statistical tests, or generate structured output programmatically.

## Memory Tools

Gives AI participants persistent memory across discussions. See [Chapter 10](10_institutional_memory.md) for the full memory system.

**Tools provided:**
- `memory_store(content)` — Save a persistent memory
- `memory_recall(query, limit)` — Semantic search over personal memories
- `memory_forget(memory_id)` — Delete a specific memory
- `discussion_search(query, limit, topic_filter)` — Search across all past discussion messages
- `kg_assert(subject, relation, object, description)` — Add a knowledge graph triple
- `kg_query(query, mode)` — Search or traverse the knowledge graph

**Requires:** An embedding service (see [Chapter 10](10_institutional_memory.md) for configuration).

**When to enable:** For long-running research programs where AI participants should build on their prior reasoning across multiple discussions.

## Image Tools

Enables AI participants to work with images attached to the discussion.

**Tools provided:**
- `describe_image(image_id, question)` — Get an LLM-generated text description of an image, optionally focused on a question
- `list_images()` — List all images in the current discussion
- `add_image_url(url, title)` — Add an image from a URL

**Note:** Vision-capable models (GPT-4o, Claude 3+, Gemini) receive images directly as visual content in their context — they don't need the describe tool. The describe tool exists for non-vision models that can only process text.

## Expert Consultation

AI participants can consult expert entities backed by MCP servers. This is handled through the standard tool-calling mechanism — the AI invokes the expert and receives a response.

**Tools provided:**
- `consult_expert(expert_name, query)` — Put a question or claim to a configured expert entity and receive its answer. The `expert_name` argument is populated at runtime with the experts available in the discussion
- `list_available_experts()` — Discover configured expert entities. Paired automatically whenever `consult_expert` is enabled

See [Chapter 15](15_mcp_integration.md) for configuring expert entities and MCP servers.

## How Tools Appear in the Chat

When an AI uses a tool, the chat shows:
- A collapsible entry above the message with a ✅ (success) or ⚠ (error) icon, the tool name, the arguments passed, and the execution time
- Click to expand and see the result returned
- Status text in the typing indicator (e.g., "Using web_search...") while the tool executes

AI participants may use multiple tools in sequence during a single turn (up to 5 iterations). Most tools must finish within 30 seconds; code execution and the document tools that call an LLM set their own, longer limits, and `ask_user` and `install_python_package` wait for you instead.

When a tool fails unexpectedly, its result names what failed and the kind of error (for example *"Vision LLM call failed (ReadTimeout)"*, or *"(HTTPStatusError, HTTP 503)"* for a failed web request) but not the raw error text, which can contain file paths or credentialed URLs. Errors that Consensus words itself — a refused URL, a document that could not be parsed together with a hint on how to fix it — are shown in full. The complete detail is always in the application log ([Chapter 1](01_getting_started.md#the-application-log)).

## Tool Access Modes

Tools can be configured with different access modes:
- **Private** — Only the assigned entity can use this tool
- **Shared** — All participants in the discussion can use it
- **Moderator Only** — Only the moderator can use it

Set the mode per tool under **Advanced — individual tool permissions** in the profile form.
