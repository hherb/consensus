# Chapter 16: Cost Tracking and Budgets

Every AI-generated message in Consensus has a cost — the API charges for the tokens consumed. Consensus tracks these costs in real time and provides budget controls.

## How Costs Are Calculated

Consensus uses pricing data from OpenRouter to calculate per-message costs. The pricing cache:

- Fetches the model catalogue from `https://openrouter.ai/api/v1/models` (with retries and backoff)
- Caches the data locally in the database, refreshing it if older than one week
- Uses fuzzy model name matching to find the right price (handles aliases and provider-specific naming)
- Calculates cost as: `(input_tokens × input_price) + (output_tokens × output_price)`

The same catalogue also tells Consensus which models accept images (see [Chapter 9](09_documents_and_images.md)), which support tool calling, and each model's context length (used by the Token-aware context strategy, see [Chapter 11](11_context_strategies.md)).

### Background Downloads

The catalogue is always downloaded **in the background**, never while you wait: at startup when the cache is stale or empty, and the first time a model that is not in the cache is looked up. Until the download lands, that lookup simply has no data — so the first message from a new model (or every message on a first run) may show no cost, and later messages are priced normally. Models OpenRouter does not list, such as local Ollama models, have no price and their messages show no cost.

If the download fails, Consensus logs `Failed to fetch pricing from OpenRouter` and carries on; only cost figures and capability checks are affected.

### Tool-Capability Check at Setup

Discussion methods with structured phases require every AI participant's model to support tool calling (see [Chapter 5](05_discussion_methods.md)). When you start such a discussion (or a Guided Triage one), or click **Suggest Method** with participants in the roster, while the catalogue is still downloading, Consensus waits up to 15 seconds for it before checking tool support. (Suggest Method uses the check to rank methods your panel's models cannot run lower.) A model the catalogue does not list — or that cannot be checked because the download has not finished — is allowed through rather than blocked.

## Live Cost Display

During a discussion, the **cost badge** in the header shows:
- The running total of API costs for the discussion (e.g., "Cost: $1.23")
- If a budget is set: total spent out of the limit (e.g., "Cost: $1.23 / $5.00")

The badge changes colour:
- **Normal** — up to 80% of the budget limit
- **Orange** — above 80% of the budget limit

## Per-Message Costs

Each AI message in the chat shows its individual cost alongside other metadata, e.g. `gpt-4o | 1234tok | 2150ms | $0.0042`:
- Model name
- Total token count
- Latency (time to generate)
- Cost for that specific message (omitted when the model's price is unknown)

## Setting a Budget

During discussion setup, enter a dollar amount in the **Budget ($)** field:
- The field is **pre-filled with $1.00** — it is not empty by default, so an untouched discussion stops at one dollar
- **$0** = no limit
- Any positive number up to the **$100** maximum sets a hard budget

### When the Budget Is Reached

When cumulative costs hit the limit, a **Cost Limit Reached** dialog shows what has been spent and offers two options:
1. **Continue with New Limit** — Enter a higher budget (double the old one is suggested) and continue
2. **Conclude Discussion** — End the discussion with a moderator synthesis

No further participant turns are generated once the limit is reached, until you choose an option. (Concluding still makes one AI call for the synthesis if the moderator is an AI.)

When you reopen a concluded discussion (see [Chapter 13](13_history_and_export.md)), its budget is raised by another multiple of the original so it does not stop again immediately.

## Cost in Exports

Exported discussions include:
- Per-message cost data (JSON and HTML)
- Total discussion cost in the HTML export's header

## Tips for Managing Costs

1. **Use context strategies wisely.** The `sliding_window` strategy (default) limits how many messages are sent as context, directly controlling input token costs. `full` history gets expensive fast for long discussions. See [Chapter 11](11_context_strategies.md).

2. **Set window sizes appropriately.** A window of 10 messages costs roughly half as much per turn as a window of 20.

3. **Choose models strategically.** Smaller/cheaper models work well for many participants while reserving expensive models for the moderator or key analysts.

4. **Set budgets as guardrails.** Even if you expect a discussion to be cheap, setting a budget prevents runaway costs from unexpectedly long discussions or tool-heavy turns.

5. **Monitor the cost badge.** Glance at it periodically during long discussions to ensure costs are tracking as expected.
