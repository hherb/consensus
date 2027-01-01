# Chapter 4: Setting Up a Discussion

The **New Discussion** tab is where you define what to discuss, who participates, and how the discussion should be structured.

## The Topic

Enter your discussion topic or question in the text area at the top. This can be anything from a simple question to a complex multi-faceted problem:

- *"What are the most promising applications of gene therapy in oncology?"*
- *"Should our startup pivot from B2C to B2B?"*
- *"Evaluate the evidence for and against universal basic income."*

The topic text is shown to all participants and used by the moderator to guide the discussion.

## Building the Roster

### Adding Participants

The **Discussion Participants** card lists your saved profiles. When you have more than 6, only the 6 most recently used appear and a search box lets you find the others. Click **"+ Create New Profile"** to make a new one on the spot.

Click a profile to add it to the **In This Discussion** list below.

### Minimum Requirements

A discussion needs:
- **At least 2 participants** (any combination of human and AI)
- **Exactly 1 moderator** (assigned from the roster)

The **Start Discussion** button remains disabled until these conditions are met, and its label tells you what is missing: *Need at least 2 participants*, *Designate a moderator*, or *Enter a topic*.

### Assigning Roles

Each entity in the roster has controls:

| Control | What it does |
|---------|-------------|
| **Set Mod** | Designates this entity as the discussion moderator (marked **MOD**) |
| **Set DA** / **Unset DA** | (AI only, not the moderator) Makes this entity the devil's advocate (marked **DA**): it gets a specialised prompt to challenge assumptions and identify weaknesses, always speaks last in each round, and has the web, memory and document tools added to its profile. Only one devil's advocate is allowed — setting a new one reverts the previous one |
| **Court role** | (Court of Law method only, replaces Set DA) Choose Prosecutor, Plaintiff, Defense, or No role — see [Chapter 5](05_discussion_methods.md#court-of-law) |
| **Remove** | Removes the entity from the roster |
| **Context strategy** and **window** | Per-entity override for how much history this participant sees (see [Chapter 11](11_context_strategies.md)) |

## Discussion Settings

The settings card below the roster controls the discussion parameters:

### Moderator Participation

**"Moderator also participates in discussion turns"** — When checked, the moderator speaks during regular turns in addition to providing summaries and managing flow. When unchecked (the default), the moderator only intervenes for summaries, phase transitions, and mediation.

### Max Rounds

The maximum number of complete rounds through all participants (up to 50). Set to **0** for unlimited rounds. When the limit is reached the discussion concludes automatically; it can always be concluded manually earlier.

### Budget

A cost limit in dollars, **defaulting to $1.00** (maximum $100). When the total API cost reaches this limit, a dialog appears offering to set a new limit or conclude. Set to **0** for no limit. Because the field is pre-filled rather than empty, a discussion you never adjust will stop at $1.00 — raise it up front for long runs. See [Chapter 16](16_cost_tracking.md) for details.

### Discussion Method

Select an analytical framework from the dropdown. Each method structures the discussion into phases with specific goals. The default is **Open Discussion** (free-form round-robin).

When you select a method, a description appears below the dropdown explaining how it works. See [Chapter 5](05_discussion_methods.md) for details on all 20 methods.

**Most structured methods need tool-capable models.** Every method except Open Discussion, Premortem Analysis, Red Team / Blue Team, Guided Triage and Court of Law has phases whose answers must be machine-readable, and Consensus collects those through the model's native tool calling. When you click Start Discussion, Consensus checks every AI member (the moderator included) against the model capability data it downloads from OpenRouter. If a model is known *not* to support tool calls, the discussion does not start and an error names each offending participant and model — assign a tool-capable model or pick another method. Models with no capability data (local models, for example) are allowed through. If that data is still downloading when you click Start (typically just after launch), the check waits up to about 15 seconds for it before deciding.

**Same-model warning.** Delphi Method, Belief State Diffusion and Superforecasting assume independent estimators. If all or most of your AI participants use the same model, a ⚠ warning appears under the method description (and again when the discussion starts), because a shared model's apparent convergence is largely the model agreeing with itself. Consider mixing models or providers.

### Method Recommendation

Not sure which method to use? The **method recommendation panel** helps:

1. Select the type of answer you're looking for (explore perspectives, make a decision, forecast, identify risks, test a hypothesis, resolve a disagreement, or something else)
2. Click **"Suggest Method"**
3. An LLM analyses your topic and answer type, then returns ranked recommendations with a match percentage and reasoning
4. Click a recommendation to select that method

If one of your participants' models is known to lack tool support, methods that need it are moved to the bottom of the list and marked *"⚠ Requires tool-capable models — … lacks tool support"*. They are never hidden.

Alternatively, select the **Guided Triage** method — it conducts this analysis interactively as the first phase of the discussion itself.

### Context Strategy Defaults

The **Context** dropdown sets the default strategy for all participants — Full history, Sliding window (the default), Summary + recent, Semantic (RAG), or Token-aware (auto) — and **Window** sets how many recent messages are included (3–200, default 20). Semantic is unavailable until an embedding service is configured. Individual participants can override these in the roster. See [Chapter 11](11_context_strategies.md) for an explanation of each strategy.

## Reference Materials

### Documents

Attach documents that participants can reference during the discussion:

- **+ Upload File** — Select a PDF, HTML, Markdown, or plain-text file from your computer (up to 50 MB)
- **Add URL** — Paste a URL to a web page, PDF, or text document

Documents are ingested, chunked, and made searchable. AI participants with document tools enabled can query them during the discussion. If the text could only be partly extracted, or its summary could not be generated, the confirmation and the document's entry say so with a warning. See [Chapter 9](09_documents_and_images.md).

### Images

Attach images for visual reference:

- **+ Upload Image** — PNG, JPEG, GIF, or WebP (max 20 MB)
- **Add URL** — Paste a URL to an image (SVG is also accepted this way)

Vision-capable AI models (GPT-4o, Claude 3+, Gemini) receive PNG, JPEG, GIF and WebP images directly as visual content; SVG images are stored and shown but never sent to a model as an image. Non-vision models can use the image description tool. See [Chapter 9](09_documents_and_images.md).

**URL limits.** Consensus refuses to fetch any URL whose host resolves to a private or internal address (localhost, your local network, cloud metadata addresses and the like), in every mode, including redirects. Use **Upload** for files that live on such a host.

## Starting the Discussion

Once you have a topic, at least 2 participants, and a moderator assigned, click **"Start Discussion"**. The interface switches to the live discussion view.

Continue to [Chapter 6: Running a Discussion](06_running_a_discussion.md) to learn about the live interface.
