# Chapter 12: Prompt Templates

Prompt templates control the instructions given to AI participants and moderators. Consensus comes with sensible defaults, but you can customise them to change how AI entities behave.

## Understanding Prompt Templates

Navigate to the **Prompts** tab to see and manage templates. Each entry shows its name (the seeded templates carry a **DEFAULT** badge) and its role / target / task, with **Edit** and **Delete** buttons. Each template has:

| Field | Description |
|-------|-------------|
| **Name** | A descriptive name for the template |
| **Role** | Who uses it: **Moderator** or **Participant** |
| **Target** | What type of entity: **AI** or **Human** (human prompts are used as guidance text shown in the UI) |
| **Task** | When it's used (see below) |
| **Prompt Template** | The actual prompt text, with template variables |

## Task Types

| Task | When it's used |
|------|---------------|
| **System** | The system message sent at the start of every AI interaction. Defines the entity's role and behaviour |
| **Turn** | Instructions for generating a discussion turn response |
| **Summarize** | Instructions for the moderator when writing turn summaries (storyboard entries) |
| **Mediate** | Instructions for the moderator when mediating a dispute or redirecting the discussion |
| **Conclude** | Instructions for the moderator when generating the final discussion synthesis |
| **Open** | Instructions for the moderator's opening message |
| **Guidance** | Contextual guidance shown to human participants (displayed in the UI, not sent to AI) |
| **System (Devil's Advocate)** (`system_devils_advocate`) | The system message for a participant assigned the Devil's Advocate role — this is what makes that role behave differently |
| **Turn (Devil's Advocate)** (`turn_devils_advocate`) | Turn instructions for the Devil's Advocate, directing them to challenge assumptions and probe for weaknesses |

The **Task** dropdown in the edit dialog lists all nine tasks, so the Devil's Advocate templates can be edited like any other. A prompt can only be saved under one of these tasks, because a template under any other task would never be used.

## Template Variables

Prompt templates can include variables that are replaced with actual values at runtime:

| Variable | Replaced with |
|----------|-------------|
| `{entity_name}` | The participant's display name |
| `{topic}` | The discussion topic text |
| `{participants}` | A formatted list of all participants in the discussion |
| `{speaker_name}` | The name of the current speaker |
| `{turn_number}` | The current turn number |
| `{next_speaker_name}` | The name of the participant due to speak next (summary template) |
| `{context}` | The conversation history (formatted according to context strategy) |

Not every variable is available in every template: `{entity_name}`, `{topic}` and `{participants}` are filled in most templates, the others only where they apply. Substitution is a simple text replacement. A variable that the calling code doesn't supply is **not** an error — it stays in the prompt as literal text and the model sees it verbatim. If a model starts referring to something like "{topic}", check for a typo in the variable name.

## Customising Templates

### Editing Defaults

Click **Edit** on a template to change it. Templates are looked up each time they are used, so a change takes effect from the next AI call — including in discussions already under way. If you added a template for the same role / target / task, only the newest one is used, so edit that one; the others are marked **NOT IN USE** in the list.

### Per-Entity System Prompt Override

For more targeted customisation, use the **System Prompt** field in an entity's profile (see [Chapter 3](03_profiles_and_entities.md)). This completely replaces the participant system prompt template (including the Devil's Advocate one) for that specific entity, without changing the global templates.

### Creating New Templates

Click **"+ Add Prompt"** to create a new template. For each role / target / task combination Consensus uses **one** template: the newest one you added, or the seeded **DEFAULT** one if you added none. Your template therefore replaces the default for its combination in every discussion, and deleting it brings back the one you added before it, or the default if there is none. Up to and including v2.0.0 the default always won, so a template you added back then takes effect once you update. Uses include:
- Domain-specific moderator behaviour (e.g., a medical discussion moderator that enforces evidence standards)
- Alternative participant styles (e.g., a template that emphasises quantitative reasoning)
- Specialised summary formats (e.g., structured summaries with explicit claims and evidence)

### Templates and Discussion Methods

The participant templates drive **Open Discussion**. The structured discussion methods (see [Chapter 5](05_discussion_methods.md)) give each phase its own system and turn instructions, and those take precedence over both the templates and an entity's own system prompt while the phase is active. A method phase may also supply its own summary instructions; where it does not, the **Summarize** template is used.

## Tips

- **Keep system prompts focused.** Overly long system prompts consume tokens on every turn without proportional benefit.
- **Test changes incrementally.** Modify one template at a time and run a short discussion to see the effect.
- **Use entity-level overrides for personas.** The global templates define general behaviour; use the entity's custom system prompt for specific expertise and personality.
