# Quickstart

Get Consensus running in under five minutes.

## Prerequisites

- **Python 3.11+**
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)** — fast Python package manager
- An OpenAI-compatible API endpoint (OpenAI, Ollama, LMStudio, vLLM, etc.)

### Linux system dependencies (desktop mode only)

Desktop mode uses [pywebview](https://pywebview.flowrl.com/), which requires GTK and GObject Introspection libraries. On Debian/Ubuntu:

```bash
sudo apt install libgirepository-2.0-dev libcairo2-dev pkg-config python3-dev gir1.2-gtk-3.0 gir1.2-webkit2-4.1
```

These are the **development headers** needed to compile PyGObject inside the uv virtual environment. The `python3-gi` system package alone is not sufficient because `uv tool install` uses an isolated environment.

> **Ubuntu 22.04 or older:** Use `libgirepository1.0-dev` instead of `libgirepository-2.0-dev`.

> **Headless servers (DGX, cloud VMs, WSL without GUI):** Skip these dependencies and use **web mode** instead (`consensus --web`). No system GUI libraries are needed for web mode.

If you want to use local AI models, install [Ollama](https://ollama.com) and pull a model:

```bash
ollama pull llama3
```

## Install

```bash
uv tool install consensus-app
```

This places the `consensus` command in `~/.local/bin/` so it works from anywhere.

> **Note:** The PyPI *distribution* is named `consensus-app` (the name `consensus` was taken), but the command and the import package are plainly `consensus`.

macOS users can instead download the `Consensus-<version>.dmg` from the [releases page](https://github.com/hherb/consensus/releases) and drag Consensus into Applications.

### From source

```bash
git clone https://github.com/hherb/consensus.git
cd consensus
uv tool install -e .          # editable global command
```

**Every feature — desktop, web, documents, memory, images, code execution — installs by default.** The old extras (`[all]`, `[desktop]`, `[web]`, `[memory]`, …) still parse so existing commands don't break, but they are empty and install nothing extra.

## Run

### Desktop mode (default)

```bash
consensus
```

A native window opens with the full UI.

### Web mode

```bash
consensus --web
consensus --web --port 9090
```

Then open http://127.0.0.1:8080 (or your chosen port) in your browser.

### Multi-user mode (public deployment)

```bash
consensus --web --multi-user
consensus --web --multi-user --host 0.0.0.0 --port 8080
```

Each browser session gets its own isolated app instance and database. Users provide their own API keys via the browser UI (BYOK).

**Options:**

| Flag            | Default       | Description                                    |
|-----------------|---------------|------------------------------------------------|
| `--web`         | off           | Run as web server                              |
| `--host`        | `127.0.0.1`  | Bind address for web mode                      |
| `--port`        | `8080`        | Port for web mode                              |
| `--multi-user`  | off           | Per-session isolation for public deployment    |
| `--debug`       | off           | Enable debug mode (desktop mode only)          |

## First-time setup

The app creates a SQLite database on first run. No manual database setup is needed.

**Database location:**
- macOS: `~/Library/Application Support/consensus/consensus.db`
- Linux: `~/.local/share/consensus/consensus.db`
- Windows: `%APPDATA%/consensus/consensus.db`

### 1. Check your provider

The **Providers** tab comes pre-filled with common endpoints — Ollama (Local), Anthropic, DeepSeek, Google Gemini, Groq, Kimi (Moonshot), Mistral, OpenAI, OpenRouter, xAI (Grok) and Zhipu AI (GLM). Edit one, or click **+ Add Provider** for any other OpenAI-compatible endpoint:

| Field                  | Example (Ollama)               | Example (OpenAI)                    |
|------------------------|--------------------------------|-------------------------------------|
| Name                   | `Ollama (Local)`               | `OpenAI`                            |
| Base URL               | `http://localhost:11434/v1`    | `https://api.openai.com/v1`         |
| API Key Variable Name  | *(leave empty)*                | `OPENAI_API_KEY`                    |

The **API Key Variable Name** field is the name of an environment variable containing your API key. Set it before launching:

```bash
export OPENAI_API_KEY="sk-..."
consensus --web
```

### 2. Create entity profiles

Go to **Profiles** tab and create participants. Each entity is either **Human** or **AI**.

For AI entities, select the provider you created and specify the model name (e.g. `llama3`, `gpt-4o`).

### 3. Set up a discussion

Go to **New Discussion** tab:

1. Add at least 2 entities to the discussion
2. Designate one as **moderator** (click "Set Mod")
3. Enter a discussion topic
4. Click **Start Discussion**

### 3b. Choose a discussion method (optional)

The default is **Open Discussion** (freeform turn-taking). Eighteen structured methods are available in the setup panel — a representative selection:

| Method | Purpose |
|--------|---------|
| **Delphi** | Anonymous multi-round estimation with convergence |
| **Red Team / Blue Team** | Adversarial stress-testing of proposals |
| **Court of Law** | Full adversarial trial with opposing teams and a judge's verdict |
| **Premortem** | "Assume this failed — why?" risk analysis |
| **ACH** | Analysis of Competing Hypotheses |
| **Key Assumptions Check** | Surface and challenge hidden assumptions |
| **Adversarial Collaboration** | Structured disagreement toward resolution |
| **Double Crux** | Find the factual belief actually driving a disagreement |
| **Belief Diffusion** | Track how opinions shift through discussion |
| **Nominal Group Technique** | Generate and prioritise options rather than critique a position |
| **Weighted Decision Matrix** | Score options against weighted criteria to reach a decision |
| **Tree of Thoughts** | Propose, score, and prune solution approaches iteratively |
| **Argument Mapping** | Map claims, reasons, and objections, and see what went unanswered |
| **Superforecasting** | A calibrated probability for a yes/no question, weighted by past accuracy |
| **Voting** | Formal vote to reach a decision |
| **Guided Triage** | Not sure which to use? This interviews you and picks one |

See [Chapter 5 of the user manual](docs/user_manual/05_discussion_methods.md) for all 20 in detail.

### 3c. Attach images or documents (optional)

- **Images:** Upload or paste a URL in the **Reference Images** card of the New Discussion tab. Vision-capable models see them directly; others can use the `describe_image` tool.
- **Documents:** Upload PDFs, HTML, Markdown, or UTF-8 plain text, or add one by URL, in the **Reference Documents** card. AI participants can search, quote, and answer questions about document content via RAG tools. Scanned (image-only) PDFs are rejected — run OCR on them first — and a page whose text could only be roughly extracted is flagged with a warning. Add participants first, so an AI can write each document's summary.
- URLs pointing at private or internal addresses (`localhost`, intranet hosts) are refused, for documents and images alike.

### 4. Discuss

- **AI participants** generate responses automatically when it's their turn
- **Human participants** type messages when prompted
- The **moderator** summarizes after each turn and can mediate conflicts
- **Pause** the discussion at any time and **resume** it later
- **Add or remove participants** mid-discussion
- Click **Conclude** to end the discussion and generate a final synthesis
- **Resume** a concluded discussion to continue the conversation

## AI Tools

AI participants can use tools during their turns. Assign tools per-entity in the **Profiles** tab under the Tools section.

### Built-in tools

| Tool | Requires | Description |
|------|----------|-------------|
| **web_search** | `BRAVE_SEARCH_API_KEY` env var (falls back to DuckDuckGo) | Search the web for current information |
| **fetch_webpage** | — | Extract content from a URL |
| **describe_image** | The caller's or the moderator's model must accept images | Get AI-generated description of an attached image |
| **list_images** | — | List images attached to the discussion |
| **add_image_url** | — | Add an image from a URL mid-discussion |
| **ask_user** | A human user present | Pause and request input from the human user mid-turn |
| **doc_add** / **doc_ask** | Embedding model (Ollama) for `doc_ask` | Ingest and query reference documents via RAG |
| **doc_list** / **doc_summary** / **doc_get_sections** / **doc_get_chapter** / **doc_get_text** / **doc_get_length** | — (library search via `doc_list` needs embeddings) | Browse and summarise documents by section or character range |
| **execute_python** | — | Run Python in a sandboxed subprocess (calculations, data analysis) |
| **install_python_package** | Your approval at run time | Install a missing PyPI package |
| **consult_expert** / **list_available_experts** | An expert entity configured | Get specialist analysis from an expert entity (not yet usable, see below) |

Memory and knowledge-graph tools are covered in the next section.

### MCP servers (external tools)

You can register [Model Context Protocol](https://modelcontextprotocol.io/) servers:

1. Go to **Providers → MCP Servers**
2. Click **+ Add MCP Server** and add a server (stdio command or HTTP URL)
3. Click **Test** to verify connectivity and see the server's tools

> **Not yet available:** registered servers are not connected while a discussion runs, so their tools do not show up in the Profiles tab and experts backed by them cannot be consulted yet. See [Chapter 15 of the user manual](docs/user_manual/15_mcp_integration.md).

MCP servers can also be auto-loaded from a config file. The app searches these paths on startup and uses the first one found:
- the file named by the `CONSENSUS_MCP_CONFIG` environment variable
- `./mcp_servers.json` (current directory)
- `~/.consensus/mcp_servers.json` or `~/.consensus/mcp_servers.toml`
- Platform data dir (e.g. `~/Library/Application Support/consensus/mcp_servers.json` on macOS)

## Exporting Discussions

From the discussion view or the **History** tab, export in three formats:

- **JSON** — Structured data with full metadata, tool calls, and storyboard
- **HTML** — Self-contained styled document (dark/light mode aware)
- **PDF** — Opens the HTML export in a print dialog

Exports include per-message AI metadata (model, tokens, latency, cost) and tool call records.

## Cost Tracking

Message costs are calculated automatically using OpenRouter pricing data. Per-message costs appear in the discussion view, the running total (and budget, $1.00 by default) in the discussion header, and the total in HTML exports. The pricing catalogue is downloaded in the background and refreshed weekly, so the first messages of a new model may show no cost; local models have no price.

## Enabling Institutional Memory (Optional)

AI participants can remember insights across discussions using persistent memory, semantic search, and a knowledge graph. This requires an embedding model.

### 1. Set up an embedding model

Memory uses [Ollama](https://ollama.com) for text embeddings. Install Ollama and pull an embedding model:

```bash
ollama pull nomic-embed-text-v2-moe
```

### 2. Assign memory tools to entities

Go to the **Profiles** tab, select an AI entity, and enable the memory tools in the Tools section:
- **memory_store** / **memory_recall** / **memory_forget** — personal long-term memory
- **discussion_search** — semantic search across all past discussions
- **kg_assert** / **kg_query** — knowledge graph (concept relationships)

### 3. How models use memory

Models **choose autonomously** when to use memory tools — no manual prompting needed. The default prompt templates encourage proactive memory use:
- Before responding, models check for relevant memories from past discussions
- After contributing, they store key insights for future reference
- They build a knowledge graph of conceptual relationships as they discuss

You can configure the embedding endpoint and model in the **Memory** tab (click **Test Connection** to check it). The endpoint must speak Ollama's embeddings API.

## Authentication (multi-user mode)

When running with `--multi-user`, users must register and log in:

- **Email/password** registration with secure PBKDF2-SHA256 hashing
- **OAuth** sign-in via GitHub, Google, LinkedIn, or Apple (configure via environment variables — see [Chapter 14 of the user manual](docs/user_manual/14_multi_user_and_auth.md))
- Each browser session gets an isolated database — no data is shared between users. The database is deleted after 24 hours of inactivity and is not tied to the account, so export what you want to keep
- Behind a reverse proxy, set `CONSENSUS_ALLOWED_ORIGINS` (and `CONSENSUS_BASE_URL` for OAuth and mailed links) to your public URL, and `CONSENSUS_TRUSTED_PROXIES` to the proxy's IP address (e.g. `127.0.0.1`), or all visitors share one rate limit — see [DEPLOYMENT.md](DEPLOYMENT.md)
- **BYOK:** Users provide their own API keys via the browser UI. Keys are stored in `sessionStorage` and sent per-request — never persisted on the server.

## Tips

- The moderator can be either human or AI. An AI moderator generates summaries automatically; a human moderator is prompted to type summaries.
- Check the **Storyboard** panel (right side) for a running summary of the discussion.
- You can **reassign turns** to any participant at any time.
- **Export** discussions as JSON, HTML, or PDF from the discussion view or History tab.
- The **Prompts** tab lets you customize the system prompts and instructions for AI moderators and participants.
- Past discussions are saved and can be reviewed from the **History** tab.
- Discussion methods can be changed per-discussion — experiment with Delphi for estimation tasks, Red Team for stress-testing proposals, etc.

## Troubleshooting

**"Web mode requires aiohttp"** or **"Desktop mode requires pywebview"** — the dependency is missing from your environment. Both ship by default, so this usually means a partial or interrupted install. Reinstall:
```bash
uv tool install consensus-app --force
# from source: uv tool install -e . --force
```
Adding an extra like `.[web]` will not help — the extras are empty aliases kept only for backward compatibility.

**AI responses fail** — Verify your provider is running and reachable. For Ollama:
```bash
curl http://localhost:11434/v1/models
```

**"You must have either QT or GTK" / "No module named 'gi'"** — Desktop mode needs GTK dev libraries so PyGObject can be compiled inside the uv venv. Install them (see [Prerequisites](#linux-system-dependencies-desktop-mode-only)), then reinstall:
```bash
sudo apt install libgirepository-2.0-dev libcairo2-dev pkg-config python3-dev gir1.2-gtk-3.0 gir1.2-webkit2-4.1
uv tool install -e . --force
```
Or use web mode instead:
```bash
consensus --web
```

**Headless server / no display** — On servers without a GUI (DGX, cloud VMs, WSL), always use web mode:
```bash
consensus --web --host 0.0.0.0
```

**"Failed to fetch pricing from OpenRouter"** — Non-fatal warning. Pricing data is used for cost tracking and for model capability checks (vision, tool support, context length); the download runs in the background and never blocks the app. Check your network/DNS if you need cost estimates.

**Blank window in desktop mode** — Usually caused by WebKit failing to use GPU-accelerated rendering (common on DGX, VMs, containers, or when the user lacks GPU permissions). The app sets `WEBKIT_DISABLE_DMABUF_RENDERER=1` automatically on Linux, but if you still see a blank window try:
```bash
WEBKIT_DISABLE_COMPOSITING_MODE=1 consensus
```
Or use web mode instead: `consensus --web`
