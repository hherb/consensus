# Argument Mapping — design

_Approved by the repo owner on 2026-12-31 (method, no graph view, and the
rating phase); the points marked "builder's call" were settled while building._

## Intent

Make the logical structure of a discussion explicit: which claims answer the
question, what speaks for and against each, and which objections nobody has
answered. Kialo / Argdown style. ROADMAP: "Argument Mapping".

## Approaches considered

1. Claims → Argue. Fewest model calls; says what was answered, not how strong
   an argument is.
2. **Claims → Argue → Rate (chosen).** Adds a strength signal for one more
   turn per participant.
3. Claims → [Argue → moderator tidies the map]. One moderator call more per
   round, and a model could alter what participants argued.

## Phases

| Phase | Tool | Ends |
|-------|------|------|
| `state_claims` | `submit_claims`: 1–3 `{claim, reason}` | after a round with a claim; the method aborts after `MAX_CLAIM_ROUNDS` without one |
| `argue` | `submit_moves`: 0–4 `{target, stance, text}` | after `MAX_ARGUE_ROUNDS`, or a round that adds nothing (one with no submission at all does not count) |
| `rate_claims` | `submit_claim_ratings`: every claim 1–5 | after one round |

## The map

- A tree: every item but a claim has exactly one parent, so it reads as an
  outline. An argument that bears on two items is submitted twice. No
  graphical view (non-goal).
- The model says `supports` or `opposes`; code names the kind and the label:
  claim `C`, reason `R`, objection `O` (opposes a claim or reason), rebuttal
  `B` (opposes an objection or rebuttal).
- An item that opposes **stands** while nothing standing opposes it. A claim or
  reason has an **open objection** when a standing item opposes it or one of
  the reasons under it. Computed in code, never by a model. It shows what was
  answered, not who is right, and the conclusion prompt says so.
- Ratings are averaged in code over the participants who rated the claim; the
  outline shows how many did.
- Builder's calls: a claim that repeats one on the map word for word adds only
  its reason to that claim (one "not" makes a different claim); a repeated
  argument under the same item is not added, nor the very same words for the
  other side; whatever is not added is noted in the
  message (items over the limit share one note). The conclusion prompt lists
  the unanswered objections, as a small model misread their tags.
- The outline is posted when arguing starts, when rating starts, and at the
  end, as a nested Markdown list.

## Not built

Links between branches, a graph view, blind ratings (later raters see earlier
ones, as in the Weighted Decision Matrix).
