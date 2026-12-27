# Chapter 1: Getting Started

## Requirements

- Python 3.11 or later
- [uv](https://docs.astral.sh/uv/) package manager (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- At least one AI provider API key (OpenAI, Anthropic, a local Ollama instance, or any OpenAI-compatible endpoint)

## Installation

All features (desktop, web, documents, memory, images) are installed by
default — there are no extras to choose between.

### As a CLI tool (recommended for users)

```bash
# Install from PyPI — makes the `consensus` command available globally
uv tool install consensus-app
```

The PyPI package is named `consensus-app` (the name `consensus` was taken),
but the command it installs is plainly `consensus`.

### macOS app

macOS users can instead download the notarized `Consensus-<version>.dmg` from
the [releases page](https://github.com/hherb/consensus/releases) and drag
Consensus into Applications. The bundled app cannot install extra Python
packages for the code-execution tool (see [Chapter 8](08_tools_and_capabilities.md));
install from PyPI if you need that.

### Linux desktop mode

Desktop mode on Linux needs the GTK development libraries so PyGObject can
build inside the uv environment. Install them before Consensus:

```bash
sudo apt install libgirepository-2.0-dev libcairo2-dev pkg-config python3-dev gir1.2-gtk-3.0 gir1.2-webkit2-4.1
```

On Ubuntu 22.04 or older, use `libgirepository1.0-dev` instead of
`libgirepository-2.0-dev`. Web mode needs none of this.

### For development

```bash
git clone https://github.com/hherb/consensus.git
cd consensus
uv tool install -e .          # editable global command
# or: uv pip install -e .     # editable, into the active venv
```

> **Note:** Use `uv` for every install, development ones included. The old
> extras (`[all]`, `[desktop]`, `[web]`, …) still parse but are now empty
> aliases — plain installs already include everything.

## Launch Modes

### Desktop Mode (default)

```bash
consensus
# or
python -m consensus
```

Opens a native application window using pywebview. This is the simplest way to use Consensus for personal use — no browser required, no server to manage.

### Web Server Mode (single user)

```bash
consensus --web
# or with options
consensus --web --port 8080 --host 127.0.0.1
```

Starts an aiohttp web server. Open your browser to `http://127.0.0.1:8080`. All browser tabs share the same application instance.

### Multi-User Mode

```bash
consensus --web --multi-user
```

Each browser session gets its own isolated application instance and database. Intended for shared or public deployments. See [Chapter 14](14_multi_user_and_auth.md) for authentication setup.

### MCP Server Mode

```bash
consensus-mcp
```

Runs Consensus as an MCP (Model Context Protocol) server over stdio, allowing external AI agents like Claude Code to drive discussions programmatically. See [Chapter 15](15_mcp_integration.md).

## Command-Line Options

| Option | Description |
|--------|-------------|
| `--web` | Run as a web server instead of desktop |
| `--multi-user` | Enable per-session isolation (requires `--web`) |
| `--port PORT` | Server port (default: 8080) |
| `--host HOST` | Bind address (default: 127.0.0.1) |
| `--debug` | Enable debug mode. **Desktop mode only** — the flag is accepted but has no effect with `--web`, and there is no auto-reload |

## Data Storage

Consensus stores its data in platform-standard locations:

| Platform | Location |
|----------|----------|
| macOS | `~/Library/Application Support/consensus/` |
| Linux | `~/.local/share/consensus/` (or `$XDG_DATA_HOME/consensus/`) |
| Windows | `%APPDATA%/consensus/` |

This directory contains:
- The SQLite database (`consensus.db`), including its migration history
- Uploaded images (`images/` subdirectory)
- The application log (`logs/consensus.log`, rotated at 5 MB with 3 old copies kept)
- In multi-user mode, one database per browser session (`sessions/` subdirectory) and the account database (`auth.db`)

API keys are stored separately in `~/.consensus/.env`, readable by your user only (file permissions 0600).

### The Application Log

When Consensus starts it prints `Logging to <path>` — the full path of its log
file. Whenever an error message in the app says *"details in the application
log"*, this is the file to open: it holds the full detail (including the raw
error text) that the interface deliberately leaves out.

## First Run

When you first launch Consensus, the application:

1. Creates the database with all required tables
2. Seeds default prompt templates for moderator and participant roles
3. Opens the setup interface

You will see a tabbed interface with: **New Discussion**, **Providers**, **Profiles**, **Prompts**, **Memory**, and **History**.

The header also has an **Evaluation** link that opens the evaluation dashboard. It is not available in multi-user mode.

Your first step should be configuring at least one AI provider. Continue to [Chapter 2: Providers and Models](02_providers_and_models.md).
