"""Keeping the good items of a refused structured submission (issue #206)."""

import json

import pytest

from consensus.app_discussion_flow import generate_ai_turn
from consensus.methods import get_method
from consensus.methods.parsing import keep_valid_items
from consensus.methods.phases._tot_helpers import DIMENSIONS
from consensus.models import Discussion, Entity, EntityType
from consensus.moderator import Moderator
from consensus.pricing import PricingCache
from consensus.structured_output import MAX_STRUCTURED_OUTPUT_ATTEMPTS

from .moderator_helpers import (  # noqa: F401
    COMPLETION_TOKENS, PROMPT_TOKENS, scripted_llm, tool_call,
)

LONG = "a statement that is long enough to count as substantive"
ENTITY = Entity(id=1, name="Ana", entity_type=EntityType.AI)
#: Values no validator may choke on, whatever it expects.
JUNK = [None, 7, True, "", [], {}, [["x"]], {"x": ["y"]}]
#: json.loads reads 1e999 as infinity, and accepts an int no float can hold.
HUGE = [float("inf"), 10 ** 400]


def _claim_nodes() -> dict:
    return {"argument_nodes": [
        {"label": f"C{i}", "kind": "claim", "parent": "", "text": f"{LONG} {i}",
         "entity_id": 2, "entity_name": "Ben"} for i in (1, 2)]}


_OPTIONS = {"options": [{"id": i, "text": f"{LONG} {i}"} for i in (1, 2)],
            "criteria": [{"id": i, "name": f"cost {i}", "weight": 3}
                         for i in (1, 2)]}
_THOUGHTS = {"thoughts": [
    {"id": i, "text": f"{LONG} {i}", "entity_id": 2, "entity_name": "Ben"}
    for i in (1, 2)]}
_MATRIX = {"hypotheses": ["one", "two"],
           "evidence": [{"id": i, "text": LONG} for i in (1, 2)]}
_SKELETON = {"skeleton": {
    "premises": [{"id": "P1", "text": "p"}],
    "inferences": [{"id": "I1", "from": ["P1"], "text": "i"}],
    "conclusions": [{"id": "C1", "from": ["I1"], "text": "c"}]}}
_MOTIONS = {"motions": [{"id": i, "text": LONG, "proposer": "Ben",
                         "proposed_by": "Ben"} for i in (1, 2)], "votes": []}
_DIMS = dict.fromkeys(DIMENSIONS, 4)

#: (method, phase, state, payload field, submitted, expected, items dropped)
CASES = [
    ("argument_mapping", "state_claims", {}, "claims",
     [{"claim": LONG, "reason": LONG}, {"claim": "x", "reason": LONG}],
     [{"claim": LONG, "reason": LONG}], 1),
    ("argument_mapping", "argue", _claim_nodes(), "moves",
     [{"target": "C9", "stance": "supports", "text": LONG},
      {"target": "C1", "stance": "supports", "text": LONG}],
     [{"target": "C1", "stance": "supports", "text": LONG}], 1),
    # A full set of ratings is demanded first, yet one bad or stray rating
    # must not cost the others.
    ("argument_mapping", "rate_claims", _claim_nodes(), "ratings",
     {"C1": 4, "C2": "high", "C7": 2}, {"C1": 4}, 2),
    ("self_distillation", "blind_evaluate", _SKELETON, "scores",
     [{"inference_id": "I1", "score": 4}, {"inference_id": "C1", "score": 99}],
     [{"inference_id": "I1", "score": 4}], 1),
    ("double_crux", "hunt_cruxes", {}, "cruxes",
     [{"claim": LONG, "belief": 0.5, "why_pivotal": "y"},
      {"claim": LONG, "belief": 5, "why_pivotal": "y"}],
     [{"claim": LONG, "belief": 0.5, "why_pivotal": "y"}], 1),
    ("decision_matrix", "criteria", {}, "criteria",
     [{"name": "running cost", "weight": 3}, {"name": "comfort",
                                              "weight": 99}],
     [{"name": "running cost", "weight": 3}], 1),
    ("decision_matrix", "score", _OPTIONS, "scores",
     {"O1": {"C1": 4, "C2": 99, "C8": 1}, "O2": {"C1": 2}, "O9": {"C1": 3}},
     {"O1": {"C1": 4}, "O2": {"C1": 2}}, 3),
    ("tree_of_thoughts", "score", _THOUGHTS, "scores",
     {"T1": _DIMS, "T2": {**_DIMS, DIMENSIONS[0]: 99}}, {"T1": _DIMS}, 1),
    ("tree_of_thoughts", "expand", _THOUGHTS, "expansions",
     [{"thought_id": 1, "refinement": LONG}, {"thought_id": 9,
                                              "refinement": LONG}],
     [{"thought_id": 1, "refinement": LONG}], 1),
    ("ach", "evaluate", _MATRIX, "ratings",
     {"H1": {"E1": "+", "E9": "+"}}, {"H1": {"E1": "+"}}, 1),
    ("voting", "vote", _MOTIONS, "votes",
     [{"motion_id": 1, "vote": "for", "rationale": "r"},
      {"motion_id": 2, "vote": "maybe"}],
     [{"motion_id": 1, "vote": "for", "rationale": "r"}], 1),
]
#: Phases that take a plain list of strings.
STRING_LISTS = [
    "generate_ideas", "enumerate_options", "define_criteria", "hypothesize",
    "surface_assumptions", "decompose", "propose_thoughts",
]


def _all_handlers():
    from consensus.methods import _METHODS
    return {(name, h.phase.name): h for name in _METHODS
            for h in getattr(get_method(name), "phase_handlers", ())}


HANDLERS = _all_handlers()
PARTIAL = {k: h for k, h in HANDLERS.items() if h.partial_output_key}


def _discussion(method: str, phase: str, state: dict) -> Discussion:
    """A discussion of *method* placed in *phase* with *state* recorded."""
    disc = Discussion(topic="t", entities=[ENTITY], turn_order=[1],
                      discussion_method=method)
    disc.method_state = get_method(method).init_state(disc)
    disc.method_state.update(json.loads(json.dumps(state)))
    disc.method_state["current_phase"] = phase
    return disc


def _payload(field: str, items) -> dict:
    return {field: items, "reasoning": "because", "overall": 4}


@pytest.mark.parametrize(
    "method, phase, state, field, submitted, expected, dropped", CASES,
    ids=[f"{c[0]}-{c[1]}" for c in CASES])
def test_good_items_survive(method, phase, state, field, submitted, expected,
                            dropped):
    disc = _discussion(method, phase, state)
    m = get_method(method)
    payload = _payload(field, submitted)
    assert m.validate_output(payload, ENTITY, disc), "not a refused payload"

    kept, faults = m.keep_valid_items(payload, ENTITY, disc)

    assert kept == {**payload, field: expected}
    assert len(faults) == dropped and all(faults)
    # The phase can record and show what is left
    shown = m.process_structured_response(kept, ENTITY, disc)
    assert shown.display_content.strip()


@pytest.mark.parametrize("key", PARTIAL, ids="-".join)
def test_all_bad_or_junk_items_keep_nothing(key):
    """Every item is now looked at, not only the first bad one."""
    handler = PARTIAL[key]
    disc = _discussion(*key, {**_OPTIONS, **_MATRIX, **_THOUGHTS, **_SKELETON,
                              **_MOTIONS, **_claim_nodes()})
    for items in (JUNK, {str(i): j for i, j in enumerate(JUNK)},
                  {"H1": {"E1": []}, "O1": {"C1": []}, "C1": {}, "T1": {}},
                  [{"target": [], "motion_id": [], "thought_id": {},
                    "inference_id": [], "claim": [], "name": []}]):
        payload = _payload(handler.partial_output_key, items)
        assert get_method(key[0]).keep_valid_items(
            payload, ENTITY, disc) == (None, [])


@pytest.mark.parametrize("number", HUGE, ids=["inf", "int"])
@pytest.mark.parametrize("case", CASES, ids=[f"{c[0]}-{c[1]}" for c in CASES])
def test_a_number_out_of_range_is_a_bad_item_not_a_crash(case, number):
    method, phase, state, field, submitted, _, _ = case
    disc = _discussion(method, phase, state)

    def poisoned(value, key):
        """*value* with every number replaced, or only the one at *key*."""
        if isinstance(value, dict):
            return {k: number if k == key else poisoned(v, key)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [poisoned(v, key) for v in value]
        return number if key is None and type(value) in (int, float) else value

    for key in (None, "score", "belief", "weight", "motion_id", "thought_id"):
        payload = _payload(field, poisoned(submitted, key))
        get_method(method).keep_valid_items(payload, ENTITY, disc)
    payload = {**_payload(field, submitted), "overall": number}
    get_method(method).keep_valid_items(payload, ENTITY, disc)


def test_string_list_phases_keep_the_good_strings():
    found = set()
    for (method, phase), handler in PARTIAL.items():
        module = type(handler).__module__.rsplit(".", 1)[1]
        if module not in STRING_LISTS:
            continue
        found.add(module)
        kept, faults = get_method(method).keep_valid_items(
            _payload(handler.partial_output_key, [LONG, "x", LONG + " too"]),
            ENTITY, _discussion(method, phase, {}))
        assert kept[handler.partial_output_key] == [LONG, LONG + " too"]
        assert len(faults) == 1
    assert found == set(STRING_LISTS)


def test_phases_that_must_be_whole_declare_no_items():
    """Sums and the moderator's shared structures are refused whole."""
    whole = {"allocate_points", "prior_beliefs", "diffuse_beliefs",
             "cluster_ideas", "frame_hypotheses", "distill_skeleton",
             "identify_crux"}

    def modules(handlers):
        return {type(h).__module__.rsplit(".", 1)[1]
                for h in handlers.values()}
    assert whole <= modules(HANDLERS)
    assert not whole & modules(PARTIAL)


def _even(payload: dict) -> str:
    """Accept up to two distinct even numbers, with a reason."""
    xs = payload["xs"]
    if not xs or any(x % 2 for x in xs):
        return "odd"
    if len(xs) > 2 or len(set(xs)) < len(xs):
        return "bad set"
    return "" if payload.get("why") else "no why"


@pytest.mark.parametrize("payload", [
    {"xs": [2, 4, 6], "why": "w"},       # too many: no single item is bad
    {"xs": [1, 2, 2], "why": "w"},       # what is left is still a bad set
    {"xs": [1, 2]},                      # the fault is outside the items
    {"xs": [1, 3], "why": "w"},          # nothing good
    {"why": "w"}, {"xs": "24", "why": "w"},  # no items at all
])
def test_a_fault_of_the_whole_keeps_nothing(payload):
    assert keep_valid_items(payload, "xs", _even) == (None, [])


def _script_calls(scripted_llm, tool, replies):
    scripted_llm.replies = [
        {"content": "", "tool_calls": [tool_call(tool, json.dumps(p))]}
        for p in replies]


def _script_claims(scripted_llm, replies):
    _script_calls(scripted_llm, "submit_claims", replies)


async def _claims_turn(tmp_db, disc):
    """Run the real turn in Argument Mapping's claims phase."""
    return await _turn(tmp_db, disc, "argument_mapping", "state_claims", {})


async def _turn(tmp_db, disc, method, phase, state):
    """Run the real turn of *method* in *phase* with *state* recorded."""
    disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
    disc.discussion_method = method
    disc.method_state = get_method(method).init_state(disc)
    disc.method_state.update(json.loads(json.dumps(state)))
    disc.method_state["current_phase"] = phase
    return await generate_ai_turn(
        disc, Moderator(disc, tmp_db), tmp_db,
        PricingCache(tmp_db.conn, tmp_db._lock))


GOOD = {"claim": "Trams move more people per lane than cars",
        "reason": "Each vehicle carries far more passengers"}
BAD = {"claim": "no", "reason": "too short a claim to be used"}
OTHER = {"claim": "Cars reach places that no tram line serves",
         "reason": "Rails are not laid to every village"}


async def test_turn_records_the_good_items_and_says_what_was_dropped(
        tmp_db, discussion_with_entities, scripted_llm):
    _script_claims(scripted_llm, [{"claims": [GOOD, BAD], "reasoning": "r"}]
                 * MAX_STRUCTURED_OUTPUT_ATTEMPTS)
    disc = discussion_with_entities
    result = await _claims_turn(tmp_db, disc)

    # The model gets every chance to repair the whole submission first
    assert len(scripted_llm.payloads) == MAX_STRUCTURED_OUTPUT_ATTEMPTS
    texts = [n["text"] for n in disc.method_state["argument_nodes"]]
    assert texts == [GOOD["claim"], GOOD["reason"]]
    assert GOOD["claim"] in result["content"]
    assert "Not recorded: 1 invalid item" in result["content"]
    assert "at least" in result["content"]  # the validator's reason
    assert "1 invalid item" in result["warning"]
    assert "free-text" not in result["warning"]
    # Every attempt is paid for
    assert result["prompt_tokens"] == (
        PROMPT_TOKENS * MAX_STRUCTURED_OUTPUT_ATTEMPTS)
    assert result["completion_tokens"] == (
        COMPLETION_TOKENS * MAX_STRUCTURED_OUTPUT_ATTEMPTS)
    assert result["model_used"]


async def test_a_repaired_submission_is_recorded_whole(
        tmp_db, discussion_with_entities, scripted_llm):
    _script_claims(scripted_llm, [{"claims": [GOOD, BAD], "reasoning": "r"},
                                {"claims": [GOOD, OTHER], "reasoning": "r"}])
    result = await _claims_turn(tmp_db, discussion_with_entities)
    assert OTHER["claim"] in result["content"]
    assert "Not recorded" not in result["content"]
    assert "warning" not in result


async def test_good_items_of_an_earlier_attempt_are_not_lost(
        tmp_db, discussion_with_entities, scripted_llm):
    """A model that gives up in prose does not undo its own submission."""
    _script_claims(scripted_llm, [{"claims": [GOOD, BAD], "reasoning": "r"}])
    scripted_llm.replies += [{"content": "I give up."}] * 2
    result = await _claims_turn(tmp_db, discussion_with_entities)
    assert GOOD["claim"] in result["content"]
    assert "Not recorded: 1 invalid item" in result["content"]
    # The reason is that of the item dropped, not of the last reply
    assert "at least" in result["content"]
    assert "You must respond by calling" not in result["content"]


@pytest.mark.parametrize("order", [(0, 1, 2), (1, 0, 2), (0, 2, 1)])
async def test_the_attempt_with_most_good_items_is_kept(
        tmp_db, discussion_with_entities, scripted_llm, order):
    attempts = [[GOOD, BAD], [GOOD, OTHER, BAD], [BAD]]
    _script_claims(scripted_llm, [
        {"claims": attempts[i], "reasoning": "r"} for i in order])
    result = await _claims_turn(tmp_db, discussion_with_entities)
    assert GOOD["claim"] in result["content"]
    assert OTHER["claim"] in result["content"]


@pytest.mark.parametrize("calls_first", [True, False])
async def test_a_fuller_answer_given_as_text_is_not_lost(
        tmp_db, discussion_with_entities, scripted_llm, calls_first):
    """Weak tool callers put the corrected arguments in the message."""
    _script_claims(scripted_llm, [{"claims": [GOOD, BAD], "reasoning": "r"}])
    text = {"content": "Corrected:\n```json\n" + json.dumps(
        {"claims": [GOOD, OTHER], "reasoning": "r"}) + "\n```"}
    scripted_llm.replies.insert(1 if calls_first else 0, text)
    scripted_llm.replies.append({"content": ""})
    disc = discussion_with_entities
    result = await _claims_turn(tmp_db, disc)
    texts = [n["text"] for n in disc.method_state["argument_nodes"]]
    assert GOOD["claim"] in texts and OTHER["claim"] in texts
    assert "Not recorded" not in result["content"]
    assert "text reply" in result["warning"]


@pytest.mark.parametrize("method, phase, state, tool, payload, missing", [
    ("argument_mapping", "rate_claims", _claim_nodes(),
     "submit_claim_ratings", {"ratings": {"C1": 4}}, "C2"),
    ("self_distillation", "blind_evaluate", _SKELETON,
     "submit_validity_scores",
     {"scores": [{"inference_id": "I1", "score": 4}], "overall": 4}, "C1"),
])
async def test_a_set_that_only_lacks_items_is_called_incomplete(
        tmp_db, discussion_with_entities, scripted_llm, method, phase, state,
        tool, payload, missing):
    _script_calls(scripted_llm, tool, [{**payload, "reasoning": "r"}]
                  * MAX_STRUCTURED_OUTPUT_ATTEMPTS)
    result = await _turn(tmp_db, discussion_with_entities, method, phase,
                         state)
    for text in (result["content"], result["warning"]):
        assert "Incomplete: " in text
        assert missing in text.split("Missing: ")[1]
        assert "invalid item" not in text


async def test_a_bad_and_a_missing_item_are_both_reported(
        tmp_db, discussion_with_entities, scripted_llm):
    """The fault named is the dropped item's own."""
    _script_calls(scripted_llm, "submit_claim_ratings",
                  [{"ratings": {"C1": "high", "C2": 4}, "reasoning": "r"}]
                  * MAX_STRUCTURED_OUTPUT_ATTEMPTS)
    state = _claim_nodes()
    state["argument_nodes"].append(
        {**state["argument_nodes"][0], "label": "C3", "text": LONG + " 3"})
    result = await _turn(tmp_db, discussion_with_entities,
                         "argument_mapping", "rate_claims", state)
    assert "Not recorded: 1 invalid item(s)" in result["content"]
    assert "'high'" in result["content"]
    assert "Missing: C1, C3." in result["content"]


def test_rescore_table_shows_only_this_submission():
    """A dropped score must not show the one from the pass before."""
    old = {"1": {"T1": dict.fromkeys(DIMENSIONS, 2),
                 "T2": dict.fromkeys(DIMENSIONS, 2)}}
    disc = _discussion("tree_of_thoughts", "score",
                       {**_THOUGHTS, "thought_scores": old})
    shown = get_method("tree_of_thoughts").process_structured_response(
        _payload("scores", {"T1": _DIMS}), ENTITY, disc).display_content
    assert "T1:" in shown
    assert "T2:" not in shown
