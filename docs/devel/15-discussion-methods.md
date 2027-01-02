# 15. Discussion Methods

[Back to index](programmer-manual.md) | [Previous: MCP Server](14-mcp-server.md)

---

## Overview

Consensus supports twenty discussion methods (nineteen analytical frameworks
plus the Guided Triage meta-method), each imposing a different reasoning
structure on the conversation. The method framework lives in
`consensus/methods/` and integrates with the moderator and discussion flow
without changing core engine call sites.

All structured methods are built from **composable `PhaseHandler` instances**
— self-contained units that encapsulate the full behaviour of a single phase.
Method classes are thin assemblies that declare an ordered tuple of handlers.

---

## Architecture

```
consensus/methods/
    __init__.py          — method registry (_METHODS, get_method, list_methods,
                           serialize_method_state)
    base.py              — DiscussionMethod ABC (re-exports phase_types)
    phase_types.py       — Phase, ProcessedResponse, OutputToolSpec, LINEAR_NEXT
    phase_handler.py     — PhaseHandler ABC
    parsing.py           — shared parsing and payload-validation utilities
    panel_diversity.py   — same-model panel detection for Delphi / Belief Diffusion /
                           Superforecasting (#29)
    open_discussion.py   — OpenDiscussion (no handlers, wraps default behaviour)
    key_assumptions.py   — KeyAssumptionsCheck
    premortem.py         — PremortemAnalysis
    adversarial_collab.py — AdversarialCollaboration
    red_team.py          — RedTeamBlueTeam
    ach.py               — ACH (Analysis of Competing Hypotheses)
    delphi.py            — DelphiMethod
    belief_diffusion.py  — BeliefDiffusion
    voting.py            — VotingMethod
    counterfactual.py    — CounterfactualStressTest
    recursive_decomposition.py — RecursiveDecomposition
    triage.py            — TriageMethod (Guided Triage meta-method)
    self_distillation.py — RecursiveSelfDistillation (persuasiveness vs validity)
    court_of_law.py      — CourtOfLaw (criminal or civil trial simulation)
    nominal_group.py     — NominalGroupTechnique (structured brainstorming, NGT)
    decision_matrix.py   — WeightedDecisionMatrix (multi-criteria decision analysis)
    double_crux.py       — DoubleCrux (disagreement resolution by crux-finding)
    tree_of_thoughts.py  — TreeOfThoughts (iterative parallel exploration)
    argument_mapping.py  — ArgumentMapping (tree of claims, reasons, objections)
    superforecasting.py  — Superforecasting (probabilities pooled by track record)
    recommender.py       — MethodRecommender (LLM-based method classification)
    phases/              — 73 PhaseHandler implementations + 18 helper modules
        __init__.py
        _belief_helpers.py
        _delphi_helpers.py
        _voting_helpers.py
        _counterfactual_helpers.py
        _decomposition_helpers.py
        _distillation_helpers.py
        _court_helpers.py
        _generation_giveup.py
        surface_assumptions.py, challenge_assumptions.py, assess_assumptions.py
        frame_premortem.py, premortem_imagine.py, consolidate_premortem.py
        state_positions.py, define_criteria.py, present_evidence.py, adjudicate.py
        construct.py, attack.py, revise_red_team.py, assess_red_team.py
        hypothesize.py, gather_evidence.py, evaluate_matrix.py, analyse_ach.py
        estimate.py, revise_delphi.py, synthesise_delphi.py
        frame_hypotheses.py, prior_beliefs.py, diffuse_beliefs.py, diagnose_beliefs.py
        deliberate.py, vote.py, tally.py
        counterfactual_deliberate.py, counterfactual_extract.py
        counterfactual_stress.py, counterfactual_synthesize.py
        decompose.py, analyze_subquestions.py, integrate_subquestions.py, recompose.py
        triage_intake.py, triage_recommend.py, triage_confirm.py
        deliberate_distillation.py, distill_skeleton.py
        blind_evaluate.py, synthesize_distillation.py
        arraignment.py, opening_statements.py, prosecution_case.py
        defense_case.py, closing_arguments.py
        _ngt_helpers.py
        generate_ideas.py, cluster_ideas.py, clarify_ideas.py
        allocate_points.py, rank_ideas.py
        _mcda_helpers.py, _mcda_analysis.py
        enumerate_options.py, weight_criteria.py, score_options.py
        analyse_sensitivity.py, decide.py
        _crux_helpers.py, _crux_artifact.py
        hunt_cruxes.py, identify_crux.py, poll_belief.py
        test_crux.py, resolve_crux.py
        _tot_helpers.py, _tot_analysis.py
        _argument_helpers.py, _argument_analysis.py
        propose_thoughts.py, score_thoughts.py, prune_thoughts.py
        expand_thoughts.py, synthesise_thoughts.py
        _forecast_helpers.py, forecast.py
```

---

## Key Classes

### `DiscussionMethod` (ABC)

The base class for all methods. Subclasses set class-level metadata and
either override hooks directly (traditional) or set `phase_handlers` to
delegate automatically.

```python
class DiscussionMethod(ABC):
    name: str                        # machine name, e.g. "ach"
    display_name: str                # human-readable
    description: str                 # shown in UI method selector
    default_phases: tuple[Phase, ...]  # auto-derived from phase_handlers
    phase_handlers: tuple[PhaseHandler, ...] = ()
```

**Hook methods** (all but `init_db_state` delegate to the active handler if
present):

| Hook | Called by | Purpose |
|------|-----------|---------|
| `get_system_prompt(entity, discussion)` | `moderator/turn.py` | System prompt for the current phase |
| `get_turn_prompt(entity, discussion)` | `moderator/turn.py` | Turn instruction for the current phase |
| `get_output_tool(entity, discussion)` | `moderator/turn.py`, `app_discussion_flow/submissions.py`, `structured_input.py` | Forced output tool for a structured phase (issue #23) |
| `validate_output(payload, entity, discussion)` | `structured_output.py`, `app_discussion_flow/submissions.py` | Check a structured payload; an error string triggers a bounded retry |
| `keep_valid_items(payload, entity, discussion)` | `structured_output.py` | Reduce a refused payload to its good items, if the phase sets `partial_output_key` |
| `process_structured_response(payload, entity, discussion)` | `app_discussion_flow/turns.py` + `submissions.py` | Record a validated structured payload in `method_state` |
| `get_summary_prompt(discussion, speaker, next_speaker)` | `moderator/synthesis.py` | Summary prompt override |
| `get_conclusion_prompt(discussion)` | `moderator/synthesis.py` | Final conclusion prompt |
| `filter_context_message(name, content, role, discussion)` | `moderator/context.py` | Transform context messages (e.g. anonymise for Delphi) |
| `process_response(content, entity, discussion)` | `app_discussion_flow/turns.py` + `submissions.py` | Extract structured data from responses (AI turns and human turns respectively) |
| `should_advance_phase(discussion)` | `app_discussion_flow/turns.py` | Check if current phase is complete |
| `advance_phase(discussion)` | `app_discussion_flow/turns.py` | Move to next phase |
| `on_round_complete(discussion)` | `app_discussion_flow/turns.py` | Update counters after all participants respond |
| `get_turn_order(entity_ids, discussion)` | `app_discussion_flow/helpers.py` | Custom turn ordering per phase |
| `init_state(discussion)` | `app_discussion_setup.py`, `app_discussion_flow/method_switch.py` | Initial `method_state` dict |
| `init_db_state(db, discussion)` | `app_discussion_setup.py`, `app_discussion_flow/method_switch.py` | Initial state read from stored rows, merged into the above (Superforecasting's track records, and `UNFILTERED_THROUGH_KEY`: messages up to that id skip `filter_context_message`) |

**`__init_subclass__` magic:** When a subclass sets `phase_handlers` without
explicitly defining `default_phases`, the base class auto-derives
`default_phases` from `handler.phase` for each handler. This eliminates
duplication between handler phase metadata and the method's phase list.

### `PhaseHandler` (ABC)

The building block for composable phases. Each handler is a self-contained
unit with:

```python
class PhaseHandler(ABC):
    phase: ClassVar[Phase]           # metadata (name, display_name, rounds, ...)
    partial_output_key: ClassVar[str] = ""   # payload field whose items stand alone

    # Required
    def get_system_prompt(entity, discussion) -> str
    def get_turn_prompt(entity, discussion) -> str

    # Optional (have defaults)
    def get_summary_prompt(...) -> str
    def filter_context_message(...) -> str
    def process_response(content, entity, discussion) -> ProcessedResponse
    def get_output_tool(entity, discussion) -> OutputToolSpec | None
    def validate_output(payload, entity, discussion) -> str   # "" = valid
    def validate_partial_output(payload, entity, discussion) -> str
    def process_structured_response(payload, entity, discussion) -> ProcessedResponse
    def resolve_input_schema(spec, entity, discussion) -> dict
    def init_state(discussion) -> dict
    def should_advance(discussion) -> bool
    def next_phase(discussion) -> str | None   # LINEAR_NEXT = default order
    def get_transition_message(discussion) -> str
    def get_method_complete_message(discussion) -> str
    def on_round_complete(discussion) -> None
    def get_turn_order(entity_ids, discussion) -> list[int]
```

A structured phase returns an `OutputToolSpec` from `get_output_tool`; its AI
turns are then generated as a forced tool call (`structured_output.py`,
retried up to `MAX_STRUCTURED_OUTPUT_ATTEMPTS`), and humans get a form built
from the same schema (`structured_input.py`). Keep `process_response` too:
humans may type free text, and the structured path falls back to it after
exhausted retries, unless it could keep some items (below). The last
`validate_output` error is then shown to the user, in the transcript and as a
toast, so word it for people too. `next_phase` lets a handler loop back (Double
Crux, Tree of Thoughts) instead of advancing linearly.

If the items of a payload stand alone (ideas, votes, scores), name their field in
`partial_output_key`. When every attempt was refused, the attempt with the most
good items is then recorded without its bad ones, and the turn says what is
missing. An item is good if it passes `validate_partial_output` on its own, and
what is left must pass it too: too many items, duplicates or a missing
`reasoning` still cost the whole submission. That hook is `validate_output`
unless you override it, as you must if `validate_output` demands a complete set
(`rate_claims.py`, `blind_evaluate.py`). Leave the key empty for values that
must add up (points, beliefs) and for a structure the whole group works from
(idea clusters, hypotheses to frame, a skeleton).

### `Phase` (dataclass)

```python
@dataclass
class Phase:
    name: str            # machine name, e.g. "hypothesize"
    display_name: str    # human-readable
    description: str     # shown to participants on phase transition
    rounds: int = 1      # full rounds in this phase (0 = until condition)
    allow_tools: bool = True
    track_evidence: bool = False  # opt-in evidence provenance tracking (#28)
```

`Phase`, `ProcessedResponse`, `OutputToolSpec` and `LINEAR_NEXT` live in
`phase_types.py` (split from `base.py`, issue #61); `base.py` re-exports
them, so `from .base import Phase` still works. A condition-based phase
(`rounds=0`) needs a give-up cap (`MAX_*_ATTEMPTS` / `MAX_*_ROUNDS`) so an
unparseable group cannot loop forever.

### `ProcessedResponse` (dataclass)

```python
@dataclass
class ProcessedResponse:
    display_content: str     # stored as message content
```

Handlers that extract structured data (beliefs, ratings, votes, ...)
must write it into `discussion.method_state` inside `process_response`;
the flow layer consumes only `display_content` (issue #21).

---

## Shared Parsing Utilities (`parsing.py`)

Pure functions used across multiple handlers, among them:

| Function | Purpose |
|----------|---------|
| `extract_json_block(content)` | Extract the first JSON object/array from a fenced code block |
| `extract_json_payload(content, ...)` | Extract a JSON object from free text (the human/fallback path of structured phases) |
| `check_payload_schema(payload, schema)` | Check a payload against an `OutputToolSpec` schema; returns an error string or `""` |
| `validate_string_list_payload(payload, key, min_length, ...)` | Shared `validate_output` for "list of strings" payloads |
| `coerce_str(payload, key, default)` | Read a string field from a payload |
| `parse_numbered_list(content, min_length)` | Extract items from numbered, prefixed, or bulleted lists |
| `word_overlap_similar(a, b, threshold)` / `word_overlap_ratio(a, b)` | Word-overlap check for deduplication |
| `cluster_by_similarity(...)`, `cluster_groups(...)`, `cluster_text_contributions(...)` | Group near-duplicate contributions |

---

## Method Registry

`consensus/methods/__init__.py` provides:

- `get_method(name: str) -> DiscussionMethod` — instantiate a method by name
- `list_methods() -> list[dict]` — return metadata for all registered methods

Methods register by being imported in `__init__.py` and added to the
`_METHODS` dict, which maps `method.name` to the class; `get_method` keeps
one instance per name.

`serialize_method_state(method_state)` encodes `method_state` for the DB and
**raises `ValueError`** on a value JSON cannot encode (#150) — never add a
fallback there. Store only JSON types in `method_state` (no sets). Every
save of a live discussion's state goes through
`app_discussion_flow.helpers.save_method_state` (#152), which on failure
resets the in-memory fields to what a reload would build and re-raises; so
post a notice only after the save. Keys starting with `_` are internal
bookkeeping; one that must survive a method switch has to be added to the
preserved set in `switch_discussion_method`. Contract detail:
[contracts.md](contracts.md), "Speaking rotation after start".

---

## How Methods Integrate with the Engine

1. **Setup:** `app_discussion_setup.py` calls `method.init_state(discussion)`,
   merges `method.init_db_state(db, discussion)` into the result and stores it
   in `discussion.method_state`.

2. **Turn generation:** `moderator/turn.py` calls
   `method.get_system_prompt()` and `method.get_turn_prompt()` to build
   phase-specific prompts. If these return empty strings, the standard
   DB-template prompts are used as fallback.

3. **Response processing:** `app_discussion_flow/` calls
   `method.process_response()` after each free-text turn, or
   `method.process_structured_response()` with the validated payload of a
   structured turn. The handler extracts structured data (beliefs, ratings,
   evidence) and updates `discussion.method_state`. The `display_content`
   becomes the stored message. All scores, weights and aggregates are
   computed in code (helper modules), never by the model.

4. **Phase advancement:** After each turn, `app_discussion_flow/turns.py`
   checks `method.should_advance_phase()`. If true, `method.advance_phase()` moves to
   the next phase and posts a transition message. When all phases are
   exhausted, the discussion auto-concludes.

5. **Round tracking:** `method.on_round_complete()` is called when all
   participants have spoken in a round. The base implementation increments
   `phase_round`; methods can override for custom logic (e.g. Belief Diffusion
   tracks diffusion rounds separately).

6. **Conclusion:** `method.get_conclusion_prompt()` provides method-specific
   conclusion instructions that reference accumulated state (hypotheses,
   belief trajectories, assumption assessments, etc.).

**Zero coupling to engine code:** The moderator and discussion flow modules
call method hooks through the `DiscussionMethod` interface. They have no
knowledge of `PhaseHandler` or any specific method implementation.

---

## Creating a New Method

1. **Write phase handlers** in `consensus/methods/phases/`. Each handler
   subclasses `PhaseHandler`, sets a `phase` class attribute, and implements
   `get_system_prompt()` and `get_turn_prompt()`. Override `process_response()`
   if you need to extract structured data.

2. **Create the method class** in `consensus/methods/`. Subclass
   `DiscussionMethod`, set `name`, `display_name`, `description`, and
   `phase_handlers`:

   ```python
   from .base import DiscussionMethod
   from .phases import MyPhaseAHandler, MyPhaseBHandler

   class MyMethod(DiscussionMethod):
       name = "my_method"
       display_name = "My Method"
       description = "..."
       phase_handlers = (
           MyPhaseAHandler(),
           MyPhaseBHandler(),
       )

       def get_conclusion_prompt(self, discussion):
           # reference accumulated method_state
           return "..."
   ```

3. **Register** by importing the class in `consensus/methods/__init__.py` and
   adding it to the `_METHODS` dict.

4. **Write tests** in `tests/` covering handler parsing, phase transitions,
   and integration with the method framework.

**Reusing existing handlers:** Handlers are stateless and can be shared across
methods. For example, the `SurfaceAssumptionsHandler` could serve as a first
phase in a custom analytical method.

---

## Available Methods

| Method | Handlers | Phases |
|--------|----------|--------|
| Open Discussion | *(none — uses standard moderation)* | *(no phases)* |
| Key Assumptions Check | 3 | Surface → Challenge → Assess |
| Premortem Analysis | 3 | Frame → Premortem → Consolidate |
| Adversarial Collaboration | 4 | Positions → Criteria → Evidence → Adjudicate |
| Red Team / Blue Team | 4 | Construct → Attack → Revise → Assess |
| ACH | 4 | Hypothesise → Gather Evidence → Evaluate → Analyse |
| Delphi Method | 3 | Estimate → Revise → Synthesise |
| Belief State Diffusion | 4 | Frame → Prior → Diffuse → Diagnose |
| Participant Voting | 3 | Deliberate → Vote → Tally |
| Counterfactual Stress Testing | 4 | Deliberate → Extract Claims → Stress Test → Synthesize |
| Recursive Decomposition | 4 | Decompose → Analyze Sub-questions → Integrate → Recompose |
| Guided Triage | 3 | Intake → Recommend → Confirm |
| Recursive Self-Distillation | 4 | Rich Deliberation → Skeleton Extraction → Blind Logical Evaluation → Reveal & Synthesis |
| Court of Law | 5 | Arraignment → Opening Statements → Prosecution / Plaintiff Case → Defense Case → Closing Arguments (criminal or civil mode, inferred from `prosecutor` / `plaintiff` roles; the moderator is judge) |
| Nominal Group Technique | 5 | Generate → Cluster → Clarify → Allocate → Rank |
| Weighted Decision Matrix (MCDA) | 5 | Options → Criteria & Weights → Score → Sensitivity → Decide |
| Double Crux | 6 | Positions → Hunt Cruxes → Identify Crux → Belief Poll → Test Crux → Resolve (identify loops back to hunting when no shared crux is found yet; on the factual path every party's pre-test belief is polled; a values verdict skips polling and testing) |
| Tree of Thoughts | 5 | Propose → Score → Prune → Expand → Synthesise (prune loops the score→prune→expand cycle until the ordered beam stabilises, the depth budget is spent, or the tree is degenerate) |
| Argument Mapping | 3 | Claims → Argue → Rate (arguing ends after a round that adds nothing, or after `MAX_ARGUE_ROUNDS`) |
| Superforecasting | 2 | Forecast → Update (one independent probability each, then one revision with the pooled number in view; pooling and the track-record weights are computed in code) |

---

## Method Triage & Recommendation

Consensus includes a two-tier method recommendation system:

### Tier 1: Quick Recommender (`MethodRecommender`)

A stateless LLM-based classification engine in `consensus/methods/recommender.py`.
At discussion setup time, the user provides a topic and selects an answer type
(explore, decide, forecast, identify risks, test hypothesis, resolve disagreement,
or other). The recommender sends this to an LLM along with the method catalog and
a problem-type taxonomy, then returns ranked `MethodRecommendation` objects.

**Key types:**
- `MethodRecommendation` — dataclass with `method_name`, `display_name`,
  `confidence` (0–1), `reasoning`, and `fit_factors`
- `MethodRecommender` — stateless class with `_filter_catalog()`,
  `_build_system_prompt()`, `_build_user_prompt()`, `_parse_response()`,
  and `async recommend()`
- `ANSWER_TYPES` — list of answer type strings presented to users
- `_EXCLUDED_METHODS` — methods excluded from recommendations (`{"triage"}`;
  Open Discussion is recommendable, repo owner's decision 2026-07-12)
- `RecommenderError` — what `recommend()` raises when it cannot produce a
  recommendation; callers own the fallback, and a failure is never
  presented as a recommendation

**Integration:** `ConsensusApp.recommend_method(topic, answer_type)` (async)
creates an `AIClient` using the moderator's provider config and calls
`app_discussion_setup.recommend_method`, which runs `recommend()`. When AI
participants are already on the roster it then awaits
`pricing.wait_for_refresh()` and down-ranks (never drops) methods with
structured phases if a participant's model is known to lack tool support
(`downrank_incompatible_recommendations`). A failure is returned as
`{"error": describe_flow_error(e)}` — for an internal error the exception
class and a pointer to the log (#160), never its message, unless it is a
`PublicMessageError` (#157). Exposed via the `recommend_method` API route and
desktop bridge.

**Tool-capable models:** a method with structured phases
(`requires_structured_output()`) needs every AI participant's model to
support tool calls (`structured_output.method_needs_tools`);
`start_discussion` rejects the setup otherwise, using
`PricingCache.supports_tools()` after awaiting `wait_for_refresh()` (also
for Triage, whose later switch runs the gate without waiting; see
[Cost Tracking](12-cost-tracking.md)). A model of unknown capability passes.

**Frontend:** The setup tab has radio buttons for answer type selection and a
"Suggest Method" button. Clicking a recommendation selects it in the method
dropdown.

### Tier 2: Guided Triage (`TriageMethod`)

A three-phase meta-method for ambiguous cases where the best method isn't obvious.

| Phase | Handler | Turn Order | Purpose |
|-------|---------|------------|---------|
| Intake | `TriageIntakeHandler` | Human participants only | Structured questions about problem type, decision context, uncertainty |
| Recommend | `TriageRecommendHandler` | Moderator only | Synthesizes intake, triggers async `MethodRecommender` |
| Confirm | `TriageConfirmHandler` | All participants | Reviews recommendations, moderator makes final selection |

**Method transition:** When the active method ends, `complete_turn()` calls
`handle_triage_handoff()` (`app_discussion_flow/method_switch.py`), which
detects `method_state["chosen_method"]`. When one is present it switches the
method, reinitializes method state for the chosen method, posts a system
message, and returns `{"method_switched": True}` instead of
`{"method_complete": True}`; when there is none it returns `None` and
`complete_turn()` carries on with the normal completion path.

**Async recommender wiring:** The `TriageRecommendHandler.process_response()` is
sync, so it stores `moderator_characterization` in method state. After
`process_response()` runs, `generate_ai_turn()` detects the triage recommend
phase and calls `run_triage_recommender()` (`app_discussion_flow/method_switch.py`)
to make the async `MethodRecommender` call. Results are stored in
`method_state["recommendations"]` and `method_state["recommended_method"]`;
both failure paths go through `_record_recommender_failure`, so a failed
recommendation is recorded and shown, never presented as one.

---

*This chapter reflects the codebase as of December 2026.*
