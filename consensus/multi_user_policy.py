"""What a ``--multi-user`` visitor may do with server-side keys and MCP servers.

In ``--multi-user`` every signed-up visitor gets their own ``ConsensusApp``
and SQLite file, but they all share one process, its ``os.environ`` and its
``~/.consensus/.env``. Three things therefore stay with the operator:

* **Writing a key.** A key typed into the provider dialog would land in the
  shared ``.env`` and serve every visitor. Visitors use BYOK instead.
* **Using the operator's keys.** An environment key is only resolved for a
  provider whose base URL and variable name are exactly one of the seeded
  defaults, so a visitor cannot point ``ANTHROPIC_API_KEY`` at their own host,
  or name an arbitrary environment variable, and read it off the wire.
* **Launching processes.** A stdio MCP server is a command the server runs;
  an HTTP one is a URL the server connects to. Visitors get neither stdio nor
  a non-public host. ``execute_python`` and ``install_python_package`` run a
  visitor's code and installs as the server, with its environment, so a
  session app does not register them (``ConsensusApp._init_python_tools``).
  The operator's MCP config file is not loaded into a session either
  (``ConsensusApp._load_mcp_config``): its headers and env would be the
  visitor's to read, or to send to a URL of their own.

A provider's base URL and the embedding endpoint are the visitor's to choose,
but the server connects to public hosts only (the seeded endpoint aside);
``visitor_urls`` holds that check, since it needs DNS.

Everything here is a pure function over plain values, so the policy is
testable without an app, a database or a network.
"""

import re

from .error_text import PublicMessageError

#: An environment variable name we will write: UPPER_SNAKE_CASE, as in
#: ``ANTHROPIC_API_KEY``. Anything else (a literal key, a dotted name, a
#: newline) is refused before it can reach ``.env``.
ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")

#: Characters that would end a ``.env`` line early and smuggle in another.
_ENV_VALUE_FORBIDDEN = ("\n", "\r", "\x00")

#: The providers seeded into every new database: (name, base_url, env var).
#: ``db/providers.py`` seeds from this table, and in ``--multi-user`` it is
#: also the allow-list of (base_url, env var) pairs that may use a server key.
DEFAULT_PROVIDERS: tuple[tuple[str, str, str], ...] = (
    ("Anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    ("DeepSeek", "https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
     "GEMINI_API_KEY"),
    ("Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    ("Kimi (Moonshot)", "https://api.moonshot.ai/v1", "MOONSHOT_API_KEY"),
    ("Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    ("OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY"),
    ("OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    ("xAI (Grok)", "https://api.x.ai/v1", "XAI_API_KEY"),
    ("Zhipu AI (GLM)", "https://open.bigmodel.cn/api/paas/v4", "ZHIPU_API_KEY"),
)

#: The one MCP transport that launches no local process.
MCP_TRANSPORT_HTTP = "http"

SERVER_KEY_WRITE_REFUSED = (
    "On this shared server, API keys are not saved on the server. "
    "Use Set Key on the provider instead: your key stays in this browser."
)
STDIO_MCP_REFUSED = (
    "On this shared server, MCP servers that run a local command are "
    "disabled. Use an HTTP MCP server with a public URL."
)


class PolicyError(PublicMessageError, ValueError):
    """A request this deployment refuses; the message is shown as it is."""


def is_valid_env_var_name(name: str) -> bool:
    """Return True if *name* is an environment variable name we will write.

    Args:
        name: The candidate name, e.g. ``"ANTHROPIC_API_KEY"``.

    Returns:
        True for UPPER_SNAKE_CASE names of at most 128 characters.
    """
    return bool(ENV_VAR_NAME_RE.match(name))


def check_env_entry(name: str, value: str) -> None:
    """Refuse a ``.env`` entry that could corrupt the file or the environment.

    Args:
        name: Environment variable name.
        value: The key to store under it.

    Raises:
        PolicyError: *name* is not UPPER_SNAKE_CASE, or *value* holds a line
            break or NUL that would add a line to ``.env``.
    """
    if not is_valid_env_var_name(name):
        raise PolicyError(
            "API Key Variable Name must be in UPPER_SNAKE_CASE, "
            "for example ANTHROPIC_API_KEY.")
    if any(c in value for c in _ENV_VALUE_FORBIDDEN):
        raise PolicyError("An API key cannot contain a line break.")


def check_env_var_name(name: str) -> None:
    """Refuse an ``api_key_env`` that is not empty and not a variable name.

    Args:
        name: The provider's ``api_key_env`` as entered ("" means no key).

    Raises:
        PolicyError: *name* is not empty and not UPPER_SNAKE_CASE.
    """
    if name and not is_valid_env_var_name(name):
        raise PolicyError(
            "API Key Variable Name must be in UPPER_SNAKE_CASE, "
            "for example ANTHROPIC_API_KEY.")


def env_var_name_for(provider_name: str) -> str:
    """Derive an environment variable name from a provider's display name.

    Used when a legacy database held a literal key in ``api_key_env``.

    Args:
        provider_name: e.g. ``"Kimi (Moonshot)"``.

    Returns:
        A valid name such as ``"KIMI_MOONSHOT_API_KEY"``.
    """
    stem = re.sub(r"[^A-Z0-9]+", "_", provider_name.upper()).strip("_")
    if stem.endswith("_API_KEY"):
        stem = stem[: -len("_API_KEY")]
    name = f"{stem}_API_KEY" if stem else "PROVIDER_API_KEY"
    if not name[0].isalpha():
        name = f"P_{name}"
    return name[:128]


def _normalize_url(url: str) -> str:
    """Compare base URLs without case or a trailing slash mattering."""
    return (url or "").strip().rstrip("/").lower()


def server_key_allowed(base_url: str, env_var: str) -> bool:
    """Return True if a ``--multi-user`` visitor may use the server's key.

    Only an unmodified seeded provider qualifies: its base URL and variable
    name must both match one row of :data:`DEFAULT_PROVIDERS`.

    Args:
        base_url: The provider's base URL as stored.
        env_var: The provider's ``api_key_env`` as stored.

    Returns:
        True when the pair is one the operator's keys are meant for.
    """
    if not env_var:
        return False
    target = _normalize_url(base_url)
    return any(_normalize_url(url) == target and var == env_var
               for _, url, var in DEFAULT_PROVIDERS)


def check_mcp_transport(transport: str) -> None:
    """Refuse an MCP server that would run a local command.

    Args:
        transport: The server record's transport (``"stdio"`` or ``"http"``).

    Raises:
        PolicyError: *transport* launches a process, as every value but
            ``"http"`` does (``_create_mcp_provider``).
    """
    if transport != MCP_TRANSPORT_HTTP:
        raise PolicyError(STDIO_MCP_REFUSED)
