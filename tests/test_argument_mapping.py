"""Argument Mapping: the map, its phases, and a full run (2026-12-31 design)."""

import json

import pytest

from consensus.app_discussion_flow import submit_human_structured_message
from consensus.methods import get_method
from consensus.methods.parsing import check_payload_schema
from consensus.methods.phases._argument_analysis import (
    format_map,
    has_open_objection,
    mean_ratings,
    stands,
)
from consensus.methods.phases._argument_helpers import (
    MAX_ARGUE_ROUNDS,
    MAX_CLAIM_ROUNDS,
    MAX_CLAIMS_PER_TURN,
    MAX_MOVES_PER_TURN,
    extract_moves,
    record_claims,
    record_moves,
    record_ratings,
)
from consensus.models import Discussion, Entity, EntityType
from consensus.structured_input import build_input_spec
from tests.flow_e2e_helpers import (
    db_method_state,
    run_method,
    start_method_discussion,
)

ANA = Entity(id=1, name="Ana", entity_type=EntityType.AI)
BEN = Entity(id=2, name="Ben", entity_type=EntityType.AI)

FOUR_DAYS = "Move everyone to a four-day week"
FLEXIBLE = "Keep five days but add flexible hours"


def _discussion(phase: str = "state_claims") -> Discussion:
    disc = Discussion(topic="How should we organise the working week?",
                      discussion_method="argument_mapping", moderator_id=99)
    disc.method_state = get_method("argument_mapping").init_state(disc)
    disc.method_state["current_phase"] = phase
    return disc


def _with_claims(phase: str = "argue") -> Discussion:
    """C1 (Ana, with reason R1) and C2 (Ben, with reason R2) on the map."""
    disc = _discussion()
    record_claims(disc.method_state, ANA, [
        {"claim": FOUR_DAYS, "reason": "Trials kept output steady"}])
    record_claims(disc.method_state, BEN, [
        {"claim": FLEXIBLE, "reason": "No contract has to change"}])
    disc.method_state["current_phase"] = phase
    return disc


def _move(target: str, stance: str, text: str) -> dict:
    return {"target": target, "stance": stance, "text": text}


def _nodes(disc: Discussion) -> dict[str, dict]:
    return {n["label"]: n for n in disc.method_state["argument_nodes"]}


class TestMap:
    def test_code_names_the_kind(self):
        disc = _with_claims()
        state = disc.method_state
        record_moves(state, BEN, [
            _move("C1", "opposes", "Support needs cover on five days"),
            _move("C1", "supports", "It makes hiring much easier")])
        record_moves(state, ANA, [
            _move("O1", "opposes", "Stagger the free days by team")])
        record_moves(state, BEN, [
            _move("B1", "opposes", "The teams are far too small for that")])
        assert [(n["label"], n["parent"]) for n in state["argument_nodes"]
                ] == [("C1", ""), ("R1", "C1"), ("C2", ""), ("R2", "C2"),
                      ("O1", "C1"), ("R3", "C1"), ("B1", "O1"), ("B2", "B1")]

    def test_rebuttal_closes_an_objection_and_its_rebuttal_reopens_it(self):
        state = _with_claims().method_state
        record_moves(state, BEN, [
            _move("C1", "opposes", "Support needs cover on five days")])
        assert stands(state, "O1") and has_open_objection(state, "C1")
        record_moves(state, ANA, [
            _move("O1", "opposes", "Stagger the free days by team")])
        assert not stands(state, "O1")
        assert not has_open_objection(state, "C1")
        record_moves(state, BEN, [
            _move("B1", "opposes", "The teams are far too small for that")])
        assert stands(state, "O1") and has_open_objection(state, "C1")

    def test_objection_to_a_reason_leaves_the_claim_open(self):
        state = _with_claims().method_state
        record_moves(state, BEN, [
            _move("R1", "opposes", "The trial firms were self-selected")])
        assert has_open_objection(state, "R1")
        assert has_open_objection(state, "C1")
        assert not has_open_objection(state, "C2")

    def test_outline(self):
        state = _with_claims().method_state
        record_moves(state, BEN, [
            _move("R1", "opposes", "The trial firms\n- were self-selected"),
            _move("C1", "opposes", "Support needs cover on five days")])
        record_moves(state, ANA, [
            _move("O2", "opposes", "Stagger the free days by team")])
        record_ratings(state, ANA, {"C1": 5, "C2": 2})
        record_ratings(state, BEN, {"C1": 2, "C2": 2})
        assert format_map(state) == (
            f"- **C1** (Ana) {FOUR_DAYS} [open objection, 3.5/5]\n"
            "    - **R1** (Ana) Reason: Trials kept output steady "
            "[open objection]\n"
            "        - **O1** (Ben) Objection: The trial firms - were "
            "self-selected [unanswered]\n"
            "    - **O2** (Ben) Objection: Support needs cover on five "
            "days\n"
            "        - **B1** (Ana) Rebuttal: Stagger the free days by "
            "team\n"
            f"- **C2** (Ben) {FLEXIBLE} [stands, 2.0/5]\n"
            "    - **R2** (Ben) Reason: No contract has to change")

    def test_repeated_claim_adds_only_its_reason(self):
        state = _with_claims().method_state
        accepted, notes = record_claims(state, BEN, [
            {"claim": FOUR_DAYS + ".", "reason": "Sick leave went down"}])
        assert [(n["label"], n["parent"]) for n in accepted] == [("R3", "C1")]
        assert "C1" in notes[0]

    def test_a_reason_left_out_is_named(self):
        state = _with_claims().method_state
        accepted, notes = record_claims(state, BEN, [
            {"claim": FOUR_DAYS, "reason": "Trials kept output steady"},
            {"claim": "Close the office on every Friday", "reason": "why"},
            {"claim": "Let each team choose its own hours"}])
        assert [n["label"] for n in accepted] == ["C3", "C4"]
        assert len(notes) == 3
        assert "C1" in notes[0] and "R1" in notes[1] and "C3" in notes[2]

    def test_what_is_not_added_is_named(self):
        state = _with_claims().method_state
        text = "Support needs cover on five days"
        accepted, notes = record_moves(state, BEN, [
            _move("C1", "opposes", text), _move("C1", "opposes", text),
            _move("C9", "opposes", text)])
        assert [n["label"] for n in accepted] == ["O1"]
        assert len(notes) == 2
        assert "O1" in notes[0] and "C9" in notes[1]
        accepted, notes = record_moves(state, BEN, [
            _move("C1", "maybe", text), _move("C1", "supports", "short"),
            "junk"])
        assert accepted == [] and len(notes) == 3

    def test_same_words_cannot_speak_for_and_against(self):
        state = _with_claims().method_state
        text = "Support needs cover on five days"
        record_moves(state, BEN, [_move("C1", "opposes", text)])
        accepted, notes = record_moves(state, ANA, [
            _move("C1", "supports", text),
            _move("C1", "supports", "Support needs no cover on five days")])
        assert [n["text"] for n in accepted] == [
            "Support needs no cover on five days"]
        assert "O1" in notes[0]

    def test_surplus_items_are_named(self):
        state = _with_claims().method_state
        moves = [_move("C1", "supports", f"alpha{i} beta{i} gamma{i}")
                 for i in range(MAX_MOVES_PER_TURN + 2)]
        accepted, notes = record_moves(state, ANA, moves)
        assert len(accepted) == MAX_MOVES_PER_TURN and len(notes) == 1

    def test_ratings_keep_only_usable_cells(self):
        state = _with_claims().method_state
        assert record_ratings(state, ANA, {
            "C1": "4", "C2": True, "R1": 3, "C9": 3}) == {"C1": 4}
        assert record_ratings(state, BEN, {"C1": 9, "C2": 2.5}) == {}
        assert mean_ratings(state) == {"C1": 4.0}
        json.dumps(state)


class TestFreeText:
    def test_lines(self):
        assert extract_moves(
            "I think:\n- opposes c1: Support needs cover on five days\n"
            "Supports **R2** - It is quick to do\nC1: ignored") == [
                _move("C1", "opposes", "Support needs cover on five days"),
                _move("R2", "supports", "It is quick to do")]

    def test_json_block(self):
        move = _move("C1", "opposes", "Support needs cover on five days")
        block = "```json\n" + json.dumps({"moves": [move]}) + "\n```"
        assert extract_moves(block) == [move]


class TestPhases:
    method = get_method("argument_mapping")

    def _error(self, disc: Discussion, payload: dict) -> str:
        """The gate a payload passes: the schema, then the handler."""
        spec = self.method.get_output_tool(ANA, disc)
        return (check_payload_schema(payload, spec.parameters)
                or self.method.validate_output(payload, ANA, disc))

    def test_every_phase_is_structured(self):
        assert self.method.requires_structured_output()
        assert all(h.requires_structured_output
                   for h in self.method.phase_handlers)

    def test_claims_payload(self):
        disc = _discussion()
        good = {"claim": FOUR_DAYS, "reason": "Trials kept output steady"}
        assert self._error(disc, {"claims": [good], "reasoning": "x"}) == ""
        for claims in ([], [good] * (MAX_CLAIMS_PER_TURN + 1),
                       [{**good, "claim": "short"}],
                       [{**good, "reason": ""}]):
            assert self._error(disc, {"claims": claims, "reasoning": "x"})
        assert self._error(disc, {"claims": [good], "reasoning": " "})

    def test_moves_payload(self):
        disc = _with_claims()
        good = _move("C1", "opposes", "Support needs cover on five days")
        assert self._error(disc, {"moves": [good], "reasoning": "x"}) == ""
        assert self._error(disc, {"moves": [], "reasoning": "x"}) == ""
        assert self._error(disc, {"reasoning": "nothing to add"}) == ""
        error = self._error(disc, {
            "moves": [{**good, "target": "C9"}], "reasoning": "x"})
        assert "C9" in error and "C1, R1, C2, R2" in error
        for moves in ([good] * (MAX_MOVES_PER_TURN + 1),
                      [{**good, "stance": "maybe"}],
                      [{**good, "text": "short"}]):
            assert self._error(disc, {"moves": moves, "reasoning": "x"})

    def test_ratings_payload_covers_every_claim(self):
        disc = _with_claims("rate_claims")
        assert self._error(disc, {
            "ratings": {"C1": 1, "C2": 5}, "reasoning": "x"}) == ""
        for ratings in ({"C1": 1}, {"C1": 1, "C2": 6},
                        {"C1": 1, "C2": 2.5}, {"C1": 1, "C2": 2, "R1": 3}):
            assert self._error(disc, {"ratings": ratings, "reasoning": "x"})

    def test_human_form_lists_every_claim(self):
        disc = _with_claims("rate_claims")
        spec = build_input_spec(self.method, ANA, disc)
        ratings = spec["schema"]["properties"]["ratings"]
        assert spec["renderable"] is True
        assert ratings["required"] == ["C1", "C2"]
        assert FOUR_DAYS in ratings["properties"]["C1"]["description"]

    def test_argue_prompt_shows_the_map(self):
        disc = _with_claims()
        assert format_map(disc.method_state) in self.method.get_system_prompt(
            ANA, disc)

    def test_structured_turn_shows_labels_and_what_was_left_out(self):
        disc = _with_claims()
        text = "Support needs cover on five days"
        shown = self.method.process_structured_response(
            {"moves": [_move("C1", "opposes", text)] * 2,
             "reasoning": "Cover matters"}, BEN, disc).display_content
        assert shown.startswith("Cover matters\n\n- **O1** objects to C1")
        assert "Not added" in shown

    def test_argue_ends_after_an_idle_round(self):
        disc = _with_claims()
        state = disc.method_state
        assert not self.method.should_advance_phase(disc)
        record_moves(state, BEN, [
            _move("C1", "opposes", "Support needs cover on five days")])
        state["phase_round"] = 2
        assert not self.method.should_advance_phase(disc)
        state["phase_round"] = 3
        assert self.method.should_advance_phase(disc)

    def test_claims_do_not_count_as_a_first_round_of_arguing(self):
        disc = _with_claims()
        disc.method_state["phase_round"] = 2
        assert self.method.should_advance_phase(disc)

    def test_argue_is_capped(self):
        disc = _with_claims()
        state = disc.method_state
        for i in range(1, MAX_ARGUE_ROUNDS + 1):
            state["phase_round"] = i
            assert not self.method.should_advance_phase(disc)
            record_moves(state, BEN, [
                _move("C1", "opposes", f"alpha{i} beta{i} gamma{i}")])
        state["phase_round"] = MAX_ARGUE_ROUNDS + 1
        assert self.method.should_advance_phase(disc)

    def test_no_claims_ends_the_method(self):
        disc = _discussion()
        disc.method_state["phase_round"] = MAX_CLAIM_ROUNDS + 1
        assert self.method.should_advance_phase(disc)
        assert self.method.advance_phase(disc) is None
        assert "ended early" in self.method.get_method_complete_message(disc)
        assert "Do NOT invent" in self.method.get_conclusion_prompt(disc)


#: Scripted free text, keyed on phase, then ``phase_round``, then speaker.
SCRIPT = {
    "state_claims": {1: {
        "P1": f"1. {FOUR_DAYS}",
        "P2": f"1. {FLEXIBLE}"}},
    "argue": {
        1: {"P1": "supports C1: Trials kept output steady",
            "P2": "opposes C1: Support needs cover on five days"},
        2: {"P1": "opposes O1: Stagger the free days by team",
            "P2": "PASS"},
        3: {"P1": "PASS", "P2": "PASS"}},
    "rate_claims": {1: {
        "P1": '{"ratings": {"C1": 5, "C2": 2}}',
        "P2": '{"ratings": {"C1": 4, "C2": 3}}'}},
}


def _content(disc: Discussion, speaker: Entity) -> str:
    state = disc.method_state
    return SCRIPT[state["current_phase"]][state["phase_round"]][speaker.name]


async def test_full_run_through_the_real_pipeline(tmp_db):
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "argument_mapping", n_participants=2,
        topic="How should we organise the working week?")
    trace, result = await run_method(
        disc, moderator, tmp_db, pricing, _content)

    assert result["method_complete"] is True
    assert [phase for phase, _ in trace] == (
        ["state_claims"] * 2 + ["argue"] * 6 + ["rate_claims"] * 2)
    final = (f"- **C1** (P1) {FOUR_DAYS} [stands, 4.5/5]\n"
             "    - **R1** (P1) Reason: Trials kept output steady\n"
             "    - **O1** (P2) Objection: Support needs cover on five days\n"
             "        - **B1** (P1) Rebuttal: Stagger the free days by team\n"
             f"- **C2** (P2) {FLEXIBLE} [stands, 2.5/5]")
    assert final in disc.messages[-1].content
    assert final in get_method("argument_mapping").get_conclusion_prompt(disc)
    started = f"- **C1** (P1) {FOUR_DAYS} [stands]\n- **C2** (P2)"
    assert sum(started in m.content for m in disc.messages) == 1
    saved = db_method_state(tmp_db, disc.id)
    assert format_map(saved) == final


async def test_human_form_turn(tmp_db):
    disc, _, _, _, parts = start_method_discussion(
        tmp_db, "argument_mapping", n_participants=2, topic="Working week?")
    result = submit_human_structured_message(disc, tmp_db, parts[0].id, {
        "claims": [{"claim": FOUR_DAYS, "reason": "Trials went well"}],
        "reasoning": "Why not"})
    assert "error" not in result
    assert list(_nodes(disc)) == ["C1", "R1"]


def test_conclusion_lists_the_unanswered_objections():
    disc = _with_claims()
    prompt = get_method("argument_mapping").get_conclusion_prompt
    assert "Unanswered objections: none." in prompt(disc)
    record_moves(disc.method_state, BEN, [
        _move("C1", "opposes", "Support needs cover on five days"),
        _move("R1", "opposes", "The trial firms were self-selected")])
    record_moves(disc.method_state, ANA, [
        _move("O1", "opposes", "Stagger the free days by team")])
    assert "Unanswered objections: O2." in prompt(disc)


@pytest.mark.parametrize("phase", ["argue", "rate_claims"])
def test_unfinished_method_concludes_honestly(phase):
    disc = _with_claims(phase)
    prompt = get_method("argument_mapping").get_conclusion_prompt(disc)
    assert format_map(disc.method_state) in prompt
    assert "nobody rated" in prompt.lower()
