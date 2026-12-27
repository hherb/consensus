# Chapter 2: Providers and Models

Before you can create AI participants, you need to configure at least one AI provider — the API endpoint that Consensus will call to generate responses.

## What is a Provider?

A provider is any service offering an OpenAI-compatible chat completions API. This includes:

- **OpenAI** — GPT-4o, o1, o3, etc.
- **Anthropic** (via proxy or compatible endpoint) — Claude models
- **Google** (via compatible endpoint) — Gemini models
- **OpenRouter** — aggregator providing access to hundreds of models
- **Local servers** — Ollama, LM Studio, llama.cpp, vLLM, etc.
- **Any OpenAI-compatible API** — Groq, Together, Mistral, DeepSeek, etc.

## Configuring a Provider

Navigate to the **Providers** tab in the setup interface.

### Adding a Provider

1. Click **"+ Add Provider"**
2. Fill in the form:

| Field | Description | Example |
|-------|-------------|---------|
| **Name** | A friendly name for this provider | "OpenAI", "Local Ollama" |
| **Base URL** | The API base URL (without `/chat/completions`) | `https://api.openai.com/v1` |
| **API Key Variable Name** | The environment variable name that holds the key | `OPENAI_API_KEY` |
| **API Key** | The actual API key value (when editing, leave blank to keep the current key) | `sk-...` |

3. Click **Save**

Name and Base URL are required. Each provider in the list shows its key status: **Session key set** (a browser-only key, see below), **Server key configured**, or **Not set**.

### Common Provider Configurations

**OpenAI:**
- Base URL: `https://api.openai.com/v1`
- Key Variable: `OPENAI_API_KEY`

**Anthropic (via OpenRouter):**
- Base URL: `https://openrouter.ai/api/v1`
- Key Variable: `OPENROUTER_API_KEY`

**Ollama (local):**
- Base URL: `http://localhost:11434/v1`
- Key Variable: leave empty (Ollama doesn't require a key)

**LM Studio (local):**
- Base URL: `http://localhost:1234/v1`
- Key Variable: leave empty

**DeepSeek:**
- Base URL: `https://api.deepseek.com/v1`
- Key Variable: `DEEPSEEK_API_KEY`

## API Key Storage

How your API key is stored depends on the mode:

- **API Key field in the provider form (desktop and single-user web mode):** The key is saved on the machine running Consensus, in `~/.consensus/.env` (readable by its owner only). It persists across restarts. In single-user web mode that is the *server's* file, so the key is used for everyone who reaches that server. On a shared (`--multi-user`) server the form has no API Key field and the server refuses to store keys: use **Set Key** instead (see [Chapter 14](14_multi_user_and_auth.md)).
- **Web mode (BYOK):** Click the **"Set Key"** button next to any provider to enter your own key. It is stored in your browser's `sessionStorage` only — it is sent along with each request but never stored on the server, and disappears when you close the tab. Open the same dialog again to replace the key or click **Remove Key**. The Set Key button does not appear in desktop mode.
- **Environment variables:** You can also set keys as environment variables before launching. The variable name you configure in the provider form tells Consensus where to look.

## Model Discovery

Once a provider is saved, its models become available when creating AI profiles. Consensus queries the provider's model list endpoint and presents them in a dropdown. You can also type a model name manually if it doesn't appear in the list. If the list cannot be loaded, the reason appears under the model field — for example a rejected API key (`HTTP 401`) or a base URL that does not answer — and you can still type a model name.

## Editing and Deleting Providers

- Click **Edit** next to a provider to change its settings. The **API Key Variable Name** field starts empty because the variable name is not sent to the browser; leave it empty to keep the current one, or type a new name to change it. A variable name must be in UPPER_SNAKE_CASE, such as `OPENAI_API_KEY`
- Use the **Delete** button to remove a provider (this does not delete entities that reference it — they will simply fail to generate until reassigned)

## MCP Servers

The Providers tab also holds an **MCP Servers** card, where you register external MCP (Model Context Protocol) servers that back expert tools. See [Chapter 15](15_mcp_integration.md).

## Next Steps

With a provider configured, you're ready to create AI participant profiles. Continue to [Chapter 3: Profiles and Entities](03_profiles_and_entities.md).
