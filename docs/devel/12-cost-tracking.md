# 12. Cost Tracking

[Back to index](programmer-manual.md) | [Previous: Authentication](11-authentication.md) | [Next: MCP Expert Plugins](13-mcp-expert-plugins.md)

---

Consensus tracks the cost of each AI-generated message using pricing data
fetched from OpenRouter. This allows users to see per-message and
per-discussion cost totals in the UI.

## Overview

```
ConsensusApp
    |
    +-- PricingCache (pricing.py)
    |     |
    |     +-- model_pricing table (SQLite cache)
    |     +-- OpenRouter API (https://openrouter.ai/api/v1/models)
    |
    +-- app_discussion_flow (turns.py, conclusion.py)
          |
          +-- Moderator.generate_turn() → AIResponse (prompt_tokens, completion_tokens)
          +-- PricingCache.calculate_cost_with_refresh(model, base_url, tokens)
          +-- Message.cost stored in database
```

## PricingCache

Defined in `pricing.py`. Manages a local SQLite cache of model pricing data
from OpenRouter.

### Construction

```python
pricing = PricingCache(conn=db.conn, lock=db._lock)
```

Takes a SQLite connection and threading lock (shared with `Database` for
write serialisation).

### Key methods

| Method | Purpose |
|--------|---------|
| `refresh()` | Fetch all model pricing from OpenRouter API (via `http_fetch.fetch_capped`, so with retry and backoff), update SQLite cache. Returns `True` on success. Runs its own event loop (`asyncio.run`), so call it only from a thread with no running loop |
| `refresh_in_background()` | Run `refresh()` in a daemon thread unless a download is already in flight |
| `wait_for_refresh()` | *async*: join the download in flight, off the event loop, for at most `CAPABILITY_WAIT_SECONDS` |
| `lookup(model_name, base_url)` | Find pricing for a model. Returns `(prompt_cost, completion_cost)` or `None` |
| `calculate_cost(model_name, base_url, prompt_tokens, completion_tokens)` | Calculate USD cost for a message. Returns `float` or `None` |
| `calculate_cost_with_refresh(...)` | `calculate_cost`, plus a background refresh (once per model) when the model is unknown. What the turn and conclusion flow call |
| `has_input_modality(model_name, modality, base_url)` | Whether the model accepts e.g. `"image"` input (used by vision detection); `None` if unknown |
| `get_context_length(model_name, base_url)` | Context window in tokens, or `None` |
| `supports_tools(model_name, base_url)` | Whether OpenRouter lists `tools` in the model's supported parameters; `None` if unknown (used by the structured-output setup gate) |
| `needs_refresh_for_model(model_name)` | Check if the model is missing from cache |

Every lookup that misses (`calculate_cost_with_refresh`, `has_input_modality`,
`get_context_length`, `supports_tools`) calls `_refresh_for_unknown_model()`,
which starts a background download; none of them downloads inline.

### Cache behaviour

- Pricing data is stored in the `model_pricing` SQLite table
- Cache auto-refreshes when older than 7 days (`PRICING_MAX_AGE_SECONDS`,
  checked by `_needs_refresh()`); a download is capped at
  `PRICING_MAX_BYTES` and `PRICING_FETCH_TIMEOUT`. `refresh()` returns
  `False` on a fetch failure, an unreadable or empty catalogue, or a DB
  failure
- `ConsensusApp` triggers a refresh check on startup
- Every download runs in a background thread (issue #115). Lookups are
  reached from the event loop, and in `--multi-user` mode a `ConsensusApp`
  (with an empty pricing table) is built inside a request handler for each
  new visitor. A lookup never waits for a download: a model the cache does
  not know (or, on a cache from before migration 014, a model with no
  capability data) starts one background refresh. That lookup returns
  `None`; lookups after the download lands see the data. Each unknown model
  starts at most one refresh per cache, counted only once a download starts
  for it, and at most one download thread runs per cache (per
  `ConsensusApp`). Malformed catalogue entries are skipped.
- Until a download lands, `supports_tools` returns `None`, which the
  tool-capability gate lets through. So the method recommender, and
  `start_discussion` for a method with structured phases or Triage (whose
  later method switch runs the gate without waiting), first
  `await pricing.wait_for_refresh()` (so `ConsensusApp.start_discussion` is
  async; the desktop bridge wraps it in `_run_async`): it joins the download in flight, off
  the event loop, for at most `CAPABILITY_WAIT_SECONDS` (15 s), then the
  gate scans whatever is cached (issue #118). Startup also downloads when
  the cache has no capability data (from before migration 014), so that
  case has a download to wait for

### Model name matching

OpenRouter uses a `provider/model` naming convention (e.g.
`anthropic/claude-opus-4-6`), while Consensus stores just the model name
from each provider's API (e.g. `claude-opus-4-6`). `PricingCache.lookup()`
uses several strategies to find a match:

1. **Direct lookup** — exact match against `model_pricing.model_id`
2. **Provider prefix** — prepend a provider prefix derived from the API
   `base_url` (e.g. `https://api.anthropic.com/v1` → `anthropic/`)
3. **Model aliases** — a static map of known name differences (e.g.
   `deepseek-reasoner` → `deepseek/deepseek-r1`)
4. **Version variants** — try hyphen↔dot conversions for version numbers
   (e.g. `claude-3.5-sonnet` ↔ `claude-3-5-sonnet`)
5. **Date suffix stripping** — remove trailing date suffixes like
   `-20250605` and retry matching

Helper functions:
- `_strip_date_suffix(name)` — remove `YYYYMMDD` date suffixes
- `_version_variants(name)` — generate hyphen/dot version permutations
- `_parse_cost(value)` — handle string or number cost formats from the API
- `_provider_from_url(base_url)` — map API base URLs to OpenRouter provider
  prefixes

---

## Database Schema

```sql
model_pricing (
    model_id             TEXT PRIMARY KEY,
    prompt_cost          REAL NOT NULL DEFAULT 0,
    completion_cost      REAL NOT NULL DEFAULT 0,
    last_updated         REAL NOT NULL DEFAULT 0,
    input_modalities     TEXT DEFAULT 'text',   -- migration 009
    context_length       INTEGER,               -- migration 012
    supported_parameters TEXT DEFAULT ''        -- migration 014
)
```

The `messages` table has a `cost REAL` column added by migration
`003_cost_tracking.sql`; `discussions.cost_limit` (migration
`010_cost_limit.sql`) holds the optional per-discussion budget.

---

## Integration Points

### Message generation

After the moderator returns an `AIResponse`, the turn flow
(`app_discussion_flow/turns.py`; summaries and the conclusion in
`conclusion.py`) prices it:
```python
cost = pricing.calculate_cost_with_refresh(
    resp.model,
    current.ai_config.base_url if current.ai_config else "",
    resp.prompt_tokens,
    resp.completion_tokens,
)
```

The cost is stored in `Message.cost` and persisted to the database. An
unknown model gets `None` (shown as no cost) and starts a background
refresh, so later messages from it are priced.

### Cost limit

When `discussion.cost_limit` is above zero, `generate_ai_turn` checks the
discussion's total (`calculate_discussion_cost`) before a turn and
`complete_turn` checks it after one; at or over the limit they return
`cost_limit_reached` with `total_cost` and `cost_limit` instead of running
another paid turn. `set_cost_limit()` changes it on a live discussion.
Resuming a discussion whose budget is exhausted raises it
(`app_discussion_state._increase_budgets`): the original limit is kept in
`method_state["_original_cost_limit"]` (preserved across a method switch)
and multiplied by the continuation count, and the change is saved through
`helpers.save_method_state`.

### Frontend display

The frontend displays:
- **Per-message cost** — shown in the message metadata alongside token counts
  and latency
- **Discussion cost total** — sum of all message costs, displayed in the
  discussion header area

---

## Environment Variables

No additional environment variables are required. Pricing data is fetched from
the public OpenRouter API endpoint without authentication.

---

[Next: MCP Expert Plugins](13-mcp-expert-plugins.md)
