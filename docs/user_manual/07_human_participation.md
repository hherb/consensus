# Chapter 7: Human Participation

Humans participate in Consensus discussions alongside AI entities. This chapter covers everything about the human experience in a discussion.

## Joining a Discussion

Add a human profile to the roster during setup, just like any other entity. A human can fill any role:
- **Regular participant** — Speaks in turn order alongside AI participants
- **Moderator** — Manages the discussion flow manually (turn summaries and mediation are typed rather than AI-generated)

The devil's advocate role is for AI participants only: the setup screen offers **Set DA** on AI profiles alone.

## Speaking During Your Turn

When it's your turn to speak:

1. The turn badge shows your name
2. The text input area at the bottom of the chat becomes active
3. Type your message — Markdown formatting is supported (bold, italic, code, lists, etc.)
4. Click **Send** or press Enter (Shift+Enter for newlines)

Your message appears in the chat thread with your avatar and name. The discussion then proceeds to the next participant.

## Speaking in a Structured Phase

Fifteen of the 20 methods (see [Chapter 5](05_discussion_methods.md#structured-phases-and-tool-capable-models)) have phases whose result must be machine-readable — a probability distribution, a set of scores, a vote, a hypothesis-versus-evidence rating. In those phases AI participants are required to answer through a fixed schema rather than prose, and so are you.

When your turn falls in such a phase, the free-text box is replaced by a **form generated from that phase's schema**. You get one labelled widget per field — number inputs for probabilities and scores, checkboxes for booleans, text fields for claims, and repeatable groups for lists — with required fields enforced before you can submit. You never have to hand-write JSON. Click **Submit** to record your answer, or **Skip turn** to pass.

For deeply nested schemas that can't be laid out as a simple form (the ACH hypothesis-by-evidence matrix, for instance), the form falls back to a **guided JSON textarea** pre-filled with the correct structure, so you only fill in values.

A few things worth knowing:

- **Your input is validated the same way an AI's is.** If a value is the wrong shape or a required field is missing, you get a visible error and the turn is not recorded. Nothing is silently discarded.
- **The form comes back after interruptions.** After you resume a paused discussion, reopen a concluded one, or reload the page, the form for the current phase reappears. What you typed survives events that leave the turn with you (a mediation, for example), but values you had not yet submitted are cleared when the discussion is paused or the page is reloaded.
- **The form reflects the current phase.** As the discussion advances, the fields change to match whatever the new phase asks for.
- **No form while paused.** A paused discussion shows the plain text box instead; see [Speaking While Paused](#speaking-while-paused).

## Attaching Evidence

Some phases track where each contribution comes from. When you're speaking in one of them, an **Attach evidence** button appears next to the input box. It inserts an `[evidence: …]` marker into your message — fill in the source, such as a URL, citation, or document reference.

Consensus then classifies your turn as **grounded** (a citation is present) or **reasoning-based** (none is), annotates it in the thread, and records it in an evidence log that the moderator draws on when writing the conclusion. Pasting a bare URL into your message counts as grounding too.

This is deliberately soft: contributing without evidence is always allowed and is never rejected — it is simply labelled as reasoning rather than citation. Note also that the classification only checks that a citation is *present*. Consensus does not fetch the source or verify that it supports what you said.

## Responding to AI Questions (Ask User)

AI participants with the "ask user" tool can pause mid-turn to ask you a question. When this happens:

1. An inline input bubble appears in the chat below the AI's partial response
2. The bubble shows the AI's question
3. Type your answer and submit
4. The AI incorporates your response and continues generating

There is a 5-minute timeout on these prompts. If you don't respond in time, the AI is told you did not answer and proceeds without your input. Pausing or concluding the discussion cancels any open question.

## Consulting Experts

During a discussion, you can consult expert entities (if any are configured):

1. Click the **"Consult Expert"** button next to the message box (it appears only while a discussion is live and at least one expert is configured)
2. Select an expert from the dropdown
3. Type your query and click **Consult**
4. The expert processes your query using its MCP tools and returns a response
5. The expert's response appears in the chat, marked with an **Expert** badge

Expert consultations don't consume a regular turn — they're supplementary.

## Moderator Actions as a Human

If you're the human moderator, you have additional controls:

- **Moderator Summary** — After each turn a dialog asks you to summarise it; your summary goes into the chat and the storyboard, and the next turn begins when you submit
- **Reassign** — Choose who speaks next instead of following the default order
- **Mediate** — Type a mediation message to redirect or refocus the discussion
- **Conclude** — End the discussion. No synthesis is generated for a human moderator, so post your closing summary with Mediate first if you want one in the record

When a human is the moderator, the summaries and interventions are whatever you type rather than AI-generated.

## Speaking While Paused

The message box stays open while a discussion is paused. If it is a human participant's turn when you paused, what you send is added to the transcript in that participant's name, but it does not count as their turn: they still take it after you click **Resume**. Otherwise, what you send is posted as moderator guidance. Text you leave in the box when you click Resume is posted as moderator guidance before the discussion continues.

## Participating After Conclusion

After a discussion is concluded, a chat input area remains available (*"Type a message to continue the discussion..."*). Sending a message reopens the discussion: your message is added as a contribution from the first human participant (or from the moderator, if there is no other human), the round and cost budgets are extended by their original amounts, and turns resume from the start of the rotation. Conclude again when you are done to get a fresh synthesis.

## Dynamic Participation

Participants can join or leave mid-discussion:

- **Pause** the discussion first
- **Add** new participants from the **Add Participants** list in the sidebar. They join the turn rotation ahead of any devil's advocate, who always speaks last. If the current phase is limited to some participants (for example a moderator-only extraction step), newcomers start speaking at the next phase.
- **Remove** participants by clicking the **✕** on their card in the sidebar. The moderator cannot be removed. If the person you remove held the turn, it passes to the next participant still present.
- **Resume** to continue

Each change posts a notice in the chat (*"-- Bob left the discussion --"*). Changes are saved with the discussion, so they survive closing and reloading it. If a change cannot be saved, a toast says *"The change was not saved: …"* and nothing changes — the participant list and the speaking order stay exactly as they were. A concluded discussion's members cannot be changed — reopen it first.

## Tips for Effective Human Participation

1. **Be specific.** AI participants respond best to concrete, well-defined contributions. Vague input leads to vague responses.

2. **Challenge AI reasoning.** Don't just agree — push back on weak arguments, ask for evidence, point out what's being overlooked.

3. **Provide domain expertise.** You likely have context that the AI models don't. Share relevant facts, constraints, or experiences.

4. **Use the moderator controls.** If the discussion is going in circles, use Reassign to give a specific participant the floor, or Mediate to redirect focus.

5. **Attach documents.** If you have relevant data, papers, or documents, attach them during setup so AI participants can reference them. See [Chapter 9](09_documents_and_images.md).
