# 6. Data Flow and Discussion Lifecycle

[Back to index](programmer-manual.md) | [Previous: Database](05-database.md) | [Next: API Reference](07-api-reference.md)

---

## Data Flow: A Turn From End to End

Here is what happens when an AI participant takes a turn in web mode:

```
1. Frontend (discussion-actions.js)
   processCurrentTurn() detects current speaker is AI
       |
       v
2. Frontend calls api.generateAiTurn()
   WebAPI._post('generate_ai_turn', {})
       |
       v
3. server/routes_api.py: handle_api() dispatches to
   app.generate_ai_turn()
       |
       v
4. app_api/discussion.py: ConsensusApp.generate_ai_turn()
   - Delegates to app_discussion_flow/turns.py: generate_ai_turn(
     discussion, moderator, db, pricing, key_resolver)
   - turns.py checks the discussion is active, the speaker is AI and the
     cost limit is not reached, then calls
     moderator.generate_turn(entity, participant_role)
       |
       v
5. moderator/turn.py: Moderator.generate_turn(entity)
   - Picks the system and turn prompts: the active method's prompts first,
     then the entity's own system prompt, then the DB templates
     (devil's-advocate variants for that role)
   - Builds context from the DB with the participant's context strategy
     (multimodal blocks for a vision-capable model when the discussion
     has images)
   - Gets/creates an AIClient for this entity
   - Structured phase? -> structured_output.generate_structured_turn():
     forced tool call, validated payload in resp.structured_output (or
     its good items, if every attempt was refused and the phase allows it)
   - Otherwise gets available tools via tool_registry.get_tools_for_entity()
     and enters the tool execution loop:
     a. Calls client.complete_with_tools(messages, model, tools, ...)
     b. If model returns tool_calls:
        - Executes each tool via tool_registry.execute()
        - Emits tool_progress events
        - Records ToolCallRecord (name, args, result, latency)
        - Appends tool results to context
        - Loops back (up to MAX_TOOL_ITERATIONS = 5)
     c. If no tool_calls or final iteration: exits loop
   - Returns AIResponse(content, model, tokens, latency, tool_calls,
     structured_output, warning, rejection_reason, partial_note,
     finish_reason)
       |
       v
6. Back in app_discussion_flow/turns.py:
   - Detects a pass; otherwise runs the method's process_response (or
     process_structured_response) and, in evidence-tracked phases,
     evidence.record_and_annotate_evidence()
   - In Triage's recommend phase, runs the MethodRecommender
   - Saves method_state via helpers.save_method_state()
   - Replaces empty output with a visible notice (never a blank bubble)
   - Calculates cost via PricingCache, creates a Message, serialises
     tool_calls to tool_calls_json, appends it in memory and persists it
     via db.add_message(...)
   - Returns the message dict (+ passed / warning); the app_api mixin
     then calls self._notify(), which triggers the state push
       |
       v
7. server/routes_api.py: wraps result + full state in JSON response
       |
       v
8. Frontend receives response:
   - onStateUpdate(json.state) re-renders messages
   - Tool calls shown inline (collapsible)
   - Proceeds to call api.completeTurn()
       |
       v
9. app_api/discussion.py: ConsensusApp.complete_turn()
   delegates to app_discussion_flow/turns.py: complete_turn(), which:
   - If the participant passed: records a one-line moderator note
   - If moderator is AI: generates summary via moderator.generate_summary()
   - If moderator is human: uses the submitted summary, or returns
     awaiting_moderator_summary
   - Stores the summary as a message + storyboard entry
   - Calls moderator.advance_turn(); the method may change phase and
     derive a new turn order
   - Returns next speaker info + full state, or a terminal flag:
     method_complete, max_rounds_reached, cost_limit_reached,
     method_switched / method_switch_blocked (Triage handoff)
       |
       v
10. Frontend: if next speaker is also AI, loops back to step 1
```

### When a turn fails

If anything in steps 5–6 raises, `generate_ai_turn` does not fail the
request. It classifies the exception (`helpers.classify_flow_error`:
`provider`, `config` or `internal`), posts a skip notice to the transcript
with `helpers.post_notice()`, and returns the notice message with
`skipped: true`, `error`, `error_kind` and, if the notice could not be
saved, `notice_unsaved`. The frontend toasts it (`turn-notices.js`) and goes
on to `complete_turn`. Only a provider HTTP error shows the provider's own
message; any other unexpected error names its exception class only. A failed
summary in `complete_turn` returns `{error}` and stops the loop. Retries
with backoff happen one layer down, in `AIClient`, so the flow layer only
sees exhausted failures. Contracts: `HANDOVER.md`, "Flow error visibility"
and "Unexpected errors name only their class".

In desktop mode, steps 2-7 go through `DesktopBridge._run_async()` instead of
HTTP, but the `ConsensusApp` logic is identical.

---

## The Discussion Lifecycle

A discussion moves through these states:

```
   setup  -->  active  ------->  concluded
                 ^  |               |    |
                 |  v      (reopen) |    | (continue)
               paused  <------------+    |
                 ^                       |
                 |                       v
                 +-------------------  active
```

### Setup Phase

1. User creates entity profiles (Profiles tab) and configures providers
   (Providers tab)
2. User enters a topic
3. User adds entities to the discussion, designates one as moderator
4. User optionally assigns tools to entities (Profiles tab)
5. User clicks "Start Discussion"

`start_discussion()`:
- Validates: topic set, >=2 participants, moderator designated, every
  entity still exists, and the method's own roles (Court of Law needs a
  prosecutor or plaintiff and a defense)
- For a method with structured phases, rejects AI models known to lack tool
  support (issue #23). It is async because, for such a method or Triage, it
  first waits (bounded) for an in-flight model-catalogue download, which
  holds that capability data (issue #118)
- Creates a DB `discussions` record and sets it `active`
- Builds the turn order (all participants except moderator, unless moderator
  also participates; a devil's advocate goes last) and stores
  `discussion_members` records with turn positions; `base_turn_order` keeps
  the full roster
- Persists `max_rounds`, `cost_limit` and the context strategy defaults and
  overrides chosen during setup
- Initialises the method's state and applies its first phase's turn order;
  if that fails, the new row is soft-deleted and the error re-raised
- Links images uploaded during setup
- Posts the moderator's opening message (the "open" prompt template, plus
  notes on the round and cost limits)
- Sets `discussion.is_active = True`

### Active Phase

The discussion runs in turns:
1. The current speaker takes their turn (human types, AI generates)
2. AI speakers may use tools during generation (web search, etc.)
3. After each turn, the moderator provides a summary (AI generates, or human
   types)
4. The summary is stored as a storyboard entry
5. Turn advances to the next speaker in order

Special actions during the active phase:
- **Reassign turn** -- jump to a different speaker
- **Mediate** -- moderator intervenes (AI generates mediation text, or human
  types)
- **Pause** -- temporarily suspend the discussion
- **Add/remove participants, change roles** -- go through
  `app_discussion_rotation.update_rotation()`, which keeps `turn_order`,
  `base_turn_order`, `method_state` and `discussion_members.turn_position`
  in step and writes them in one transaction; a failed save restores the
  in-memory discussion and returns `{error}`. The moderator and the current
  speaker cannot be removed. See [contracts.md](contracts.md), "Speaking
  rotation after start"
- **Method switch** -- Triage hands over to the recommended method; if the
  tool-capability gate blocks it, the discussion pauses and
  `pending_method_switch` drives the recovery dialog
  (`retry_method_switch`)
- **Conclude** -- end the discussion (also triggered by the frontend when
  `max_rounds_reached` or `method_complete` comes back)

### Paused Phase

`pause_discussion()`:
- Cancels any pending `ask_user` request
- Sets `discussion.status` to `paused` (`is_active = False`), in memory and
  in the DB
- Posts a system message: "-- Discussion paused --"

While paused:
- Participants can be added or removed (through `update_rotation`)
- No AI turns are generated and the turn does not advance
- A human's free-text message is still recorded (issue #60), but the method
  does not process it: the speaker still takes their turn after Resume, also
  when the discussion was reloaded in between. Structured input is refused

`resume_discussion()`:
- Raises the round and cost budgets if either is exhausted
  (`_increase_budgets`)
- Restores status to `active`
- Posts a system message: "-- Discussion resumed --"

### Concluded Phase

`conclude_discussion()`:
- Cancels any pending `ask_user` request
- If the moderator is AI, generates a final synthesis (conclusion prompt)
  and stores it as a "Final Synthesis" moderator message and a storyboard
  entry
- Sets `discussion.is_active = False`
- Updates the DB record to `status='concluded'`, sets `ended_at`
- Returns the full state; if the synthesis failed or could not be saved, a
  transcript notice is posted and the state carries `conclusion_error` --
  the discussion still concludes

### Reopening a Concluded Discussion

`reopen_discussion()` moves a concluded discussion to **paused** (with raised
round and cost budgets), so the user can manage participants before
resuming; turns, summaries and a new conclusion follow as usual.
`continue_discussion(content)` instead reopens it straight to **active** with
the user's new message as a participant contribution. Both reset a recorded
`outcome` to `unresolved`, and both let a method whose last phase has used up
its rounds run that phase for one more full round (`_restart_finished_phase`,
#212). A method with a completion message (Superforecasting, Argument Mapping)
then announces its new result.

### Loading Past Discussions

`load_discussion(discussion_id)` reconstructs the full `Discussion` object
from DB rows (`app_discussion_state.discussion_from_db`: members, roles,
messages, storyboard, turn order, method state) and replaces the current
in-memory state together with a new `Moderator`. If the discussion was still
active or paused, it can be continued.

Discussions deleted from the History tab are soft-deleted
(`delete_discussions`), can be restored (`restore_discussion`), and are
purged at startup after seven days.

### Resetting

`reset()` replaces `self.discussion` with a fresh `Discussion()` and creates
a new `Moderator`. This returns to the setup phase in the UI.

---

[Next: API Reference](07-api-reference.md)
