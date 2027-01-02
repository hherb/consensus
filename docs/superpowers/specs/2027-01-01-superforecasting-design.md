# Superforecasting — design

_Approved by the repo owner on 2027-01-01 (the method, and yes/no questions
the user resolves by hand); the points marked "builder's call" were settled
while building._

## Intent

Answer an empirical yes/no question with a calibrated probability rather than
an agreed narrative, and let a participant's past accuracy count for something.
Tetlock's tournaments. ROADMAP: "Tournament / Superforecasting".

## What distinguishes it from Delphi

Delphi hides who said what and iterates until the spread closes; it weights
nobody — code reports the mean, median and spread. Superforecasting keeps
names visible, runs exactly one update round, and **pools the forecasts in
code**, weighting each participant by the accuracy of their past forecasts.

## Phases

| Phase | Tool | Ends |
|-------|------|------|
| `forecast` | `submit_forecast`: `{probability, reasoning}` | after one round |
| `update` | the same tool, with the pooled number and everyone's reasoning in view | after one round |

## The numbers, all computed in code

- **Pooling** is a weighted mean of the log-odds (the geometric mean of the
  odds), the standard for probability pooling: it keeps a confident minority
  visible instead of averaging it away. A forecast of 0 or 1 is clamped to
  `PROBABILITY_CLAMP` first, since its log-odds are infinite.
- **Track record** is the Brier score `(p − outcome)²` of each participant's
  final forecast in every resolved Superforecasting discussion in this
  database, averaged. `weight = max(WEIGHT_FLOOR, 1 − mean Brier)`. A
  participant with no resolved forecast gets `1 − BASELINE_BRIER` (0.75), what
  a chance-level forecaster scores, so an unproven participant is neither
  favoured nor silenced; with nobody resolved yet, everyone weighs the same.
- Weights are looked up **once, when the method starts** (`init_db_state`, the
  one hook that sees the database — called by `start_discussion` and by
  `switch_discussion_method`, so a Triage handoff does not silently flatten
  them) and stored in `method_state`, so a reload and the conclusion show the
  weights the pooling actually used. Everyone with a record is stored, not only
  the opening panel: a participant added later keeps theirs.
- Builder's calls: `WEIGHT_FLOOR` is 0.1, never 0 — a zero weight would drop a
  participant from the pool without saying so; and the record counts the
  *final* forecast of a discussion, not the first, because the update round is
  the forecast the group stands behind.

## Independence

The first round is **blind**: `ForecastHandler.filter_context_message` hides
the other participants' forecast turns, those of a moderator who also takes
turns included. Delphi-style anonymisation would not do here — the number is
the anchor, not the name — and the Brier scores that weight later panels are
only worth having if the forecasts behind them were independent. A moderator
that quotes a forecast can still leak one, as in Delphi. Its summary prompt
tells it not to, but the Final Synthesis of a question concluded in this round
cites every number and stays in view when the question is continued (#217).
Only an AI's context is filtered: a human reads the transcript. The update
round hides nothing: that is the point of it.

After a Triage handoff, what the participants said before it stays visible
(#211, repo owner's call, 2027-01-02): those are facts to forecast from, not
forecasts. `init_db_state` stores the id of the last message before the method
began (`UNFILTERED_THROUGH_KEY`), and the context builder filters only what
came later, and what the "summary" context strategy condensed: a stand-in has
id 0. A probability someone volunteers at intake is therefore visible.

Only forecasts are hidden (#214, repo owner's call, 2027-01-02). A turn is
known by the forecast line or the "No forecast recorded" note. A blank turn, a
pass and the notice for a skipped turn carry neither, and hold no number. The
stand-in the "summary" context strategy makes of an older turn is hidden
whatever it condenses, since it cannot be told apart. What a participant says
that is nobody's turn — news given to continue a concluded question, or sent
while it is paused — is evidence and stays visible, and so is a number
volunteered there.

The moderator is as blind as the panel until the update round, so a discussion
concluded before it gets its own conclusion prompt, which quotes the
participants' turns and says that nobody has revised.

A forecast in prose is read only when the text names **one** probability,
decimals and percentages counted together. "Base rates suggest 20%, I put it at
65%" records nothing and says so in the turn, because recording the base rate
as the forecast would pool and score a number the participant never gave.

## Resolving a question

`discussions.outcome` (migration 021) is `unresolved` / `yes` / `no`. The
History tab offers Yes and No on a concluded Superforecasting discussion, and
afterwards shows the recorded outcome with a button that corrects it to the
other value. `app.resolve_outcome` refuses anything else, a discussion
that has not concluded, and any other method. Reopening or continuing a
resolved question retires its outcome: a forecast made once the answer is
known would otherwise replace the scored one and score perfectly.

## Not built

Numeric (non-binary) questions, several outcomes per question, resolution
dates, a calibration curve or any other display of a participant's record
beyond the weight line in the pooled table, and extremizing the pool.
