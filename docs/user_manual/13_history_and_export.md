# Chapter 13: History and Export

The **History** tab lets you review, resume, and export past discussions.

## Viewing History

The history list shows all past discussions with:
- **Topic** — The discussion question/topic
- **Date** — When the discussion was started ("Not started" for one that never began)
- **Status** — active, paused, or concluded

## Resuming Discussions

### Active or Paused Discussions

Click **Resume** on any active or paused discussion to return to the live discussion view. The discussion continues exactly where you left off.

### Concluded Discussions

A concluded discussion has two buttons:

- **View** opens it in the discussion view.
- **Resume** reopens it. The discussion is set to **paused**, a "-- Discussion reopened --" marker is added to the transcript, and its round limit and budget (if set) are raised by another multiple of the original — so a discussion that stopped at its limit does not stop again at once. If its discussion method had finished, its last phase runs for one more round: in most methods everyone speaks once more, in some only the moderator does. Superforecasting and Argument Mapping then announce their new result (the pooled forecast, the argument map). You can then add or remove participants and click **Resume** in the discussion view to continue. This is useful when new information emerges or the group needs to revisit a conclusion.

You can also type a message in the chat area of a concluded discussion to continue informally — see [Chapter 7](07_human_participation.md).

## Recording What Actually Happened

A concluded **Superforecasting** discussion (see [Chapter 5](05_discussion_methods.md#superforecasting)) asks *Did it happen?* in its history row. Click **Yes** or **No** once reality has settled the question.

The outcome is scored against every participant's final forecast, and that score weights their forecasts in later Superforecasting discussions: a participant who has been accurate counts for more in the pooled probability. Until you resolve a question it changes nobody's weight. The row then shows what you recorded; if you clicked the wrong one, **Change to yes** or **Change to no** corrects it. **Resuming a resolved question clears its outcome** — a forecast made once the answer is known would score perfectly — so resolve it again when it concludes. No other method records an outcome.

## Exporting Discussions

Click the **Export ▾** dropdown on any discussion (in the history list or in the discussion header) and choose a format:

### JSON Export

A structured data file containing:
- Discussion metadata (ID, topic, status, turn number, timestamps)
- All participants with name, type, model, avatar colour
- All messages with speaker, role, content, timestamp, AI metadata (model, tokens, latency, cost), and tool call records
- The complete storyboard (moderator summaries)

Best for: programmatic analysis, importing into other tools, data archiving.

### HTML Export

A self-contained HTML file with embedded CSS that can be opened in any browser:
- Light and dark mode support (follows system preference)
- Print-optimised CSS for saving as PDF via the browser's print dialog
- Collapsible tool call details
- Full message thread with participant styling and colour-coded avatars
- Cost and metadata information

Best for: sharing with others, creating a readable archive, printing.

### PDF Export

- In **desktop mode**: Replaces the page with the export HTML and shows a print toolbar
- In **web mode**: Opens the HTML export in a new browser tab for printing via the browser's print dialog

Best for: formal documentation, reports, offline archiving.

## Deleting Discussions

- Select discussions using the checkboxes in the history list
- Use **Select All** to check all discussions
- Click **"Delete selected (N)"** (it appears once at least one discussion is checked) to soft-delete

An **Undo** toast notification appears for 6 seconds after deletion, allowing immediate recovery. Deleted discussions are hidden from the list at once and permanently purged when Consensus next starts more than 7 days later; there is no UI to restore them after the toast is gone.
