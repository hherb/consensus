# Chapter 6: Running a Discussion

Once you start a discussion, the interface changes to the live discussion view with three panels.

## The Interface

### Header Bar

The header shows:
- **Back button (←)** — Leaves the discussion and returns to the setup interface. The discussion does not keep running in the background: it stops advancing, but everything so far is saved, and you can open it again from the **History** tab (see [Chapter 13](13_history_and_export.md))
- **Topic title** — The discussion topic
- **Turn badge** — Shows "Turn N: [Speaker Name]" during active turns (with "(round X/Y)" when Max Rounds is set), "Paused", or "Concluded"
- **Cost badge** — Running total of API costs, shown as "Cost: $X / $limit" when a budget is set (turns orange above 80% of the budget)
- **Action buttons** — Which ones appear depends on the discussion's state:
  - *Active:* Reassign, Mediate, Pause, Conclude, Export
  - *Paused:* Resume, Conclude, Export
  - *Concluded:* **Resume Discussion**, Export. Resume Discussion reopens a concluded discussion (it comes back paused — click Resume to continue — with its round and cost budgets extended so they don't trigger again at once). This is distinct from Pause/Resume, which only suspends a live discussion

### Left Panel — Participants

Shows all participants with:
- Colour-coded avatar with initials
- Name and type (Human, AI model name)
- **MOD** badge on the moderator
- **DA** badge on the Devil's Advocate
- An animated speaking indicator on the current speaker

### Centre Panel — Chat

The main conversation thread. Messages appear in order with:
- Speaker name and avatar
- Rendered Markdown content (bold, italic, code blocks, lists, headers, etc.)
- For AI messages: model name, total token count, latency, and cost
- Tool call history shown as collapsible sections (click to expand details)
- Notices in italics or bold for events such as a participant joining or leaving, a skipped turn, or a failed synthesis
- A typing indicator while an AI is generating

At the bottom, the text input area is active when it is a human participant's turn, while the discussion is paused, and after it has concluded. A line above it says what it is for (e.g. *"Alice's turn to speak"*, *"Discussion is paused. Manage participants, then click Resume."*).

### Right Panel — Storyboard

A running timeline of moderator summaries — one per turn. This provides a high-level narrative of the discussion's progression. The final conclusion appears here with distinct styling when the discussion ends.

## Moderator Controls

### Reassign Turn

Click **Reassign** to override the normal turn order and choose who speaks next. A dialog lists everyone in the current speaking rotation — click a name and that participant's turn starts immediately. Useful when:
- A specific participant needs to respond to a point
- You want to skip ahead in the rotation
- The method's turn order needs manual adjustment

### Mediate

Click **Mediate** to trigger a moderator intervention. With an AI moderator, the moderator immediately generates a mediation message addressing the current state of the discussion. With a human moderator, a **Moderator Mediation** dialog opens for you to type it.

If an AI mediation fails, a notice in the chat says so (*"The moderator's mediation could not be generated"*), the discussion is left unchanged, and you can try again.

### Pause and Resume

- **Pause** stops the discussion. While paused, you can:
  - Add new participants from the **Add Participants** list in the left panel
  - Remove existing participants with the **✕** on their card (not the moderator)
  - Type guidance into the input box. If it is a human participant's turn, what you send is recorded as their contribution and processed after you resume; otherwise it is posted as a moderator message. Text still in the box when you click Resume is posted as moderator guidance first
  - Review the conversation so far
- **Resume** continues from where the discussion left off

Adding or removing someone posts a notice (*"-- Alice joined the discussion --"*) and takes effect in the speaking rotation straight away: a newcomer joins ahead of any devil's advocate, who always speaks last, and if the current phase is limited to some participants, the newcomer starts at the next phase. If the change cannot be saved, an error toast says *"The change was not saved: …"* and the discussion is left exactly as it was. See also [Chapter 7](07_human_participation.md#dynamic-participation).

### Conclude

Click **Conclude** to end the discussion. An AI moderator generates a **Final Synthesis** that appears in both the chat and the storyboard. (A human moderator gets no synthesis dialog — post your closing summary with Mediate before concluding if you want one on record.) The discussion status changes to "Concluded".

A discussion also concludes automatically when Max Rounds is reached (*"Max rounds reached — concluding discussion"*) or when its method has run all its phases (*"All method phases complete — concluding discussion"*).

If the synthesis cannot be generated, the discussion still concludes, a notice in the chat explains why (*"The Final Synthesis could not be generated"*), and a warning toast repeats it — reopen the discussion and conclude again once the cause is fixed. If the synthesis was generated but could not be saved, the notice says so instead: copy it from the screen before reloading.

A concluded discussion can be reopened — see [Chapter 13](13_history_and_export.md).

### Export

The **Export** dropdown offers three formats:
- **JSON** — Structured data with all metadata (messages, participants, costs, tool calls)
- **HTML** — Self-contained web page with styling, suitable for sharing or archiving
- **PDF** — Opens the HTML export in a new window with a **Print / Save as PDF** button (allow pop-ups for this to work)

## How Turns Work

1. The moderator determines who speaks next (round-robin by default, or method-specific ordering)
2. If it's an AI participant's turn, the system sends the conversation context and prompts to the AI's model
3. The AI generates a response, potentially using tools (web search, document queries, etc.)
4. The moderator summarises the turn (visible in the storyboard). With a human moderator, a **Moderator Summary** dialog opens for you to write it
5. The next participant's turn begins

If it's a human participant's turn, the input area at the bottom of the chat becomes active. See [Chapter 7](07_human_participation.md).

## Turn Indicators

While an AI is generating, you'll see:
- A typing indicator — *"[Name] is thinking"* — with "(summarizing)", "(mediating)" or "(concluding)" added for the moderator
- Tool status text while it uses tools (e.g. "Using web_search...", "web_search finished; thinking...", "web_search failed — continuing...")
- A progress bar when a tool reports how far along it is
- "Still working..." if a tool has reported no progress for a minute

In web mode these live updates arrive over a background connection that reconnects by itself. If it cannot reconnect, a warning says *"Live updates disconnected"* — reload the page to get tool progress and AI questions back.

## Cost Monitoring

The cost badge in the header updates after each AI turn. If a budget limit is set:
- The badge turns **orange** above 80% of the limit
- When the limit is reached, a **Cost Limit Reached** dialog appears offering to:
  - **Continue with New Limit** (pre-filled with double the old limit)
  - **Conclude Discussion** immediately

## Error Recovery

If an AI participant's API call fails with a temporary error (network fault, rate limit, server error), Consensus retries it automatically with exponential backoff. If the turn still fails, it is skipped: a notice is posted in the chat, a warning toast appears, and the discussion continues with the next participant.

Both say which kind of failure it was, so you know where to look:

| Kind | Toast | What it means |
|------|-------|---------------|
| **API error** | "*Name* skipped due to an API error" | The provider or the network failed — the model returned an error, timed out, or sent an unusable reply |
| **Configuration problem** | "*Name* skipped due to a configuration problem" | Something in your setup needs fixing (for example a participant with no model configured) — not a bug |
| **Internal error** | "*Name* skipped due to an internal Consensus error" | A fault in Consensus itself — please report it |

For API errors the notice includes the provider's own error message where there is one. For internal errors it names only the kind of error (for example `KeyError`), never the raw error text, which can contain file paths or credentialed URLs — the full detail is in the application log ([Chapter 1](01_getting_started.md#the-application-log)); on a shared (`--multi-user`) server only its operator can read that log, and the notice says so. If a notice itself could not be saved, it says so, and it will be gone after a reload.

If the moderator's **summary** of a turn fails, a warning toast (*"Summary generation failed: …"*) appears and the discussion stops at that point rather than running on without it; the turn is not counted as complete. Once the cause is fixed (often the moderator's provider or API key), Pause and Resume to carry on — the participant whose turn it was speaks again.
