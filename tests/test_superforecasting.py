"""Superforecasting: pooling, track record, its phases, and a full run.

Design: docs/superpowers/specs/2027-01-01-superforecasting-design.md
"""

import json

import pytest

from consensus.app_discussion_flow import (
    complete_turn,
    submit_human_message,
    submit_human_structured_message,
    switch_discussion_method,
)
from consensus.app_discussion_setup import start_discussion
from consensus.methods import get_method
from consensus.methods.phases._forecast_helpers import (
    BASELINE_BRIER,
    OUTCOME_NO,
    OUTCOME_YES,
    WEIGHT_FLOOR,
    brier_score,
    build_track_record,
    extract_forecast,
    final_forecasts,
    format_forecast_summary,
    pooled_probability,
    record_forecast,
    validate_forecast_payload,
)
from consensus.models import Discussion, Entity, EntityType
from consensus.moderator import Moderator
from tests.flow_e2e_helpers import (
    db_method_state,
    run_method,
    start_method_discussion,
)

ANA = Entity(id=1, name="Ana", entity_type=EntityType.AI)
BEN = Entity(id=2, name="Ben", entity_type=EntityType.AI)
MOD = Entity(id=3, name="Mod", entity_type=EntityType.AI)

TOPIC = "Will the new rail line open before 2030?"

#: Weight of a participant with no resolved forecast.
NEUTRAL_WEIGHT = 1.0 - BASELINE_BRIER


def _discussion(phase: str = "forecast") -> Discussion:
    disc = Discussion(topic=TOPIC, discussion_method="superforecasting",
                      moderator_id=99)
    disc.method_state = get_method("superforecasting").init_state(disc)
    disc.method_state["current_phase"] = phase
    return disc


def _with_forecasts(*pairs: tuple[Entity, float], round_num: int = 0,
                    phase: str = "update") -> Discussion:
    disc = _discussion(phase)
    for entity, probability in pairs:
        record_forecast(disc.method_state, entity, round_num, probability)
    return disc


def _resolved_row(outcome: str, *pairs: tuple[Entity, float]) -> dict:
    """A resolved discussion row as the database returns it."""
    state: dict = {}
    for entity, probability in pairs:
        record_forecast(state, entity, 0, probability)
    return {"method_state": json.dumps(state), "outcome": outcome}


# ---------------------------------------------------------------------------
# Pooling
# ---------------------------------------------------------------------------

class TestPooling:
    def test_pool_of_one_is_that_forecast(self):
        assert pooled_probability(_with_forecasts((ANA, 0.7)).method_state) \
            == pytest.approx(0.7)

    def test_equal_weights_pool_the_odds_not_the_probabilities(self):
        # 0.9 and 0.5: odds 9 and 1, geometric mean 3 -> 0.75; the
        # arithmetic mean would be 0.7 and bury the confident forecast.
        state = _with_forecasts((ANA, 0.9), (BEN, 0.5)).method_state
        assert pooled_probability(state) == pytest.approx(0.75)

    def test_a_better_record_pulls_the_pool_toward_it(self):
        state = _with_forecasts((ANA, 0.9), (BEN, 0.5)).method_state
        state["track_record"] = {
            "1": {"weight": 0.9, "brier": 0.1, "resolved": 3},
            "2": {"weight": 0.2, "brier": 0.8, "resolved": 3},
        }
        pooled = pooled_probability(state)
        assert pooled > 0.75, "the accurate forecaster must count for more"
        assert pooled < 0.9

    def test_certainty_is_clamped_rather_than_infinite(self):
        state = _with_forecasts((ANA, 1.0), (BEN, 0.0)).method_state
        assert pooled_probability(state) == pytest.approx(0.5)

    def test_only_the_latest_round_counts(self):
        disc = _with_forecasts((ANA, 0.2), (BEN, 0.2))
        record_forecast(disc.method_state, ANA, 1, 0.8)
        record_forecast(disc.method_state, BEN, 1, 0.8)
        assert pooled_probability(disc.method_state) == pytest.approx(0.8)

    def test_no_forecasts_pools_nothing(self):
        assert pooled_probability(_discussion().method_state) is None

    def test_final_forecasts_keep_one_entry_per_participant(self):
        disc = _with_forecasts((ANA, 0.2), (BEN, 0.3))
        record_forecast(disc.method_state, ANA, 1, 0.4)
        assert [(f["entity_name"], f["probability"])
                for f in final_forecasts(disc.method_state)] == [
            ("Ana", 0.4), ("Ben", 0.3)]


# ---------------------------------------------------------------------------
# Track record
# ---------------------------------------------------------------------------

class TestTrackRecord:
    def test_brier_rewards_the_confident_and_right(self):
        assert brier_score(1.0, OUTCOME_YES) == 0.0
        assert brier_score(0.0, OUTCOME_YES) == 1.0
        assert brier_score(0.5, OUTCOME_NO) == 0.25
        assert brier_score(0.2, OUTCOME_NO) == pytest.approx(0.04)

    def test_an_unproven_participant_weighs_as_chance(self):
        record = build_track_record([], [ANA.id])
        assert record == {"1": {"weight": NEUTRAL_WEIGHT, "brier": None,
                                "resolved": 0}}

    def test_accuracy_over_resolved_questions_sets_the_weight(self):
        rows = [_resolved_row(OUTCOME_YES, (ANA, 0.9), (BEN, 0.2)),
                _resolved_row(OUTCOME_NO, (ANA, 0.1), (BEN, 0.8))]
        record = build_track_record(rows, [ANA.id, BEN.id])
        assert record["1"] == {"weight": pytest.approx(0.99),
                               "brier": pytest.approx(0.01), "resolved": 2}
        assert record["2"] == {"weight": pytest.approx(0.36),
                               "brier": pytest.approx(0.64), "resolved": 2}

    def test_a_hopeless_record_still_keeps_a_voice(self):
        rows = [_resolved_row(OUTCOME_YES, (ANA, 0.0))]
        assert build_track_record(rows, [ANA.id])["1"]["weight"] \
            == WEIGHT_FLOOR

    def test_unresolved_and_unreadable_rows_are_skipped(self):
        rows = [
            {"method_state": json.dumps({}), "outcome": "unresolved"},
            {"method_state": "{not json", "outcome": OUTCOME_YES},
            {"method_state": None, "outcome": OUTCOME_YES},
            _resolved_row(OUTCOME_YES, (ANA, 0.75)),
        ]
        record = build_track_record(rows, [ANA.id])
        assert record["1"]["resolved"] == 1
        assert record["1"]["brier"] == pytest.approx(0.0625)


# ---------------------------------------------------------------------------
# Submissions
# ---------------------------------------------------------------------------

class TestSubmissions:
    @pytest.mark.parametrize("payload,fault", [
        ({"probability": "high", "reasoning": "r"}, "number"),
        ({"probability": 1.4, "reasoning": "r"}, "between"),
        ({"probability": -0.2, "reasoning": "r"}, "between"),
        ({"probability": float("nan"), "reasoning": "r"}, "number"),
        ({"probability": 0.4, "reasoning": " "}, "reasoning"),
    ])
    def test_unusable_payloads_are_refused(self, payload, fault):
        assert fault in validate_forecast_payload(payload)

    def test_a_usable_payload_is_accepted(self):
        assert validate_forecast_payload(
            {"probability": 0.4, "reasoning": "Base rate is low"}) == ""

    @pytest.mark.parametrize("content,expected", [
        ('```json\n{"probability": 0.35}\n```', 0.35),
        ('My forecast: {"probability": 0.2, "reasoning": "x"}', 0.2),
        ("I put the probability at 0.65 given the base rate", 0.65),
        ("I make it 70% likely", 0.7),
        ("No number at all here", None),
        ("The probability is 140%", None),
        ("the probability is .1", 0.1),
        # Two numbers: the base rate, or the forecast being argued against,
        # must never be recorded as this participant's own.
        ("Base rates suggest 20%. I put it at 65%.", None),
        ("Ben's 90% is too high; holding at 55%.", None),
        ("The probability was 0.2, my probability now is 0.65", None),
        ("I said 40% before and I still say 40%.", 0.4),
    ])
    def test_free_text_fallback(self, content, expected):
        assert extract_forecast(content).get("probability") == expected


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def test_summary_shows_the_pool_and_every_weight():
    disc = _with_forecasts((ANA, 0.9), (BEN, 0.5))
    disc.method_state["track_record"] = {
        "1": {"weight": 0.9, "brier": 0.1, "resolved": 3},
        "2": {"weight": NEUTRAL_WEIGHT, "brier": None, "resolved": 0},
    }
    assert format_forecast_summary(disc.method_state) == (
        "**Pooled probability: 77%** (weighted by track record)\n\n"
        "- **Ana**: 90% — weight 0.90 (Brier 0.10 over 3 resolved)\n"
        "- **Ben**: 50% — weight 0.75 (no resolved questions yet)")


def test_summary_without_forecasts_says_so():
    assert "No forecasts" in format_forecast_summary(_discussion().method_state)


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------

class TestPhases:
    method = get_method("superforecasting")

    def test_phases_are_forecast_then_update(self):
        assert [p.name for p in self.method.default_phases] == [
            "forecast", "update"]

    def test_both_phases_force_a_tool_call(self):
        for phase in ("forecast", "update"):
            disc = _discussion(phase)
            spec = self.method.get_output_tool(ANA, disc)
            assert spec is not None and spec.name == "submit_forecast"
        assert self.method.requires_structured_output() is True

    def test_a_structured_turn_is_recorded_and_shown(self):
        disc = _discussion()
        shown = self.method.process_structured_response(
            {"probability": 0.3, "reasoning": "Construction is behind"},
            ANA, disc)
        assert disc.method_state["forecasts"] == [
            {"round": 0, "entity_id": 1, "entity_name": "Ana",
             "probability": 0.3}]
        assert "Construction is behind" in shown.display_content
        assert "30%" in shown.display_content

    def test_an_update_is_recorded_against_the_later_round(self):
        disc = _with_forecasts((ANA, 0.3))
        self.method.process_structured_response(
            {"probability": 0.5, "reasoning": "Ben's point on funding"},
            ANA, disc)
        assert [f["round"] for f in disc.method_state["forecasts"]] == [0, 1]
        assert final_forecasts(disc.method_state)[0]["probability"] == 0.5

    def test_a_free_text_turn_still_counts(self):
        disc = _discussion()
        shown = self.method.process_response(
            "I make it 40% — the funding is not secured.", ANA, disc)
        assert final_forecasts(disc.method_state)[0]["probability"] == 0.4
        assert "40%" in shown.display_content

    def test_an_unreadable_free_text_turn_says_nothing_was_recorded(self):
        disc = _discussion()
        shown = self.method.process_response("Hard to say.", ANA, disc)
        assert disc.method_state["forecasts"] == []
        assert shown.display_content.startswith("Hard to say.")
        assert "No forecast recorded" in shown.display_content

    def test_the_first_round_is_blind(self):
        """A forecaster must not see the numbers already submitted."""
        disc = _discussion()
        disc.entities = [MOD, ANA, BEN]
        disc.moderator_id = MOD.id
        hidden = self.method.filter_context_message(
            "Ana", "[Ana]: I make it 30%", "user", disc,
            current_entity_id=BEN.id)
        assert hidden == ""
        own = self.method.filter_context_message(
            "Ben", "My earlier note", "assistant", disc,
            current_entity_id=BEN.id)
        assert own == "My earlier note"
        for speaker in ("Mod", "System"):
            kept = self.method.filter_context_message(
                speaker, f"[{speaker}]: Your turn, Ben", "user", disc,
                current_entity_id=BEN.id)
            assert kept, f"{speaker} messages carry the question and handoffs"

    def test_the_update_round_is_not_blind(self):
        disc = _with_forecasts((ANA, 0.9), phase="update")
        disc.entities = [MOD, ANA, BEN]
        disc.moderator_id = MOD.id
        assert self.method.filter_context_message(
            "Ana", "[Ana]: I make it 90%", "user", disc,
            current_entity_id=BEN.id) == "[Ana]: I make it 90%"

    def test_the_update_phase_shows_the_pool_to_participants(self):
        disc = _with_forecasts((ANA, 0.9), (BEN, 0.5))
        prompt = self.method.get_system_prompt(ANA, disc)
        assert "75%" in prompt
        assert "Ana" in prompt and "Ben" in prompt

    def test_the_conclusion_carries_the_pooled_number(self):
        disc = _with_forecasts((ANA, 0.9), (BEN, 0.5))
        prompt = self.method.get_conclusion_prompt(disc)
        assert "**Pooled probability: 75%**" in prompt
        assert "computed" in prompt

    def test_a_conclusion_without_forecasts_invents_nothing(self):
        prompt = self.method.get_conclusion_prompt(_discussion())
        assert "Do NOT invent" in prompt

    def test_the_panel_warning_applies(self):
        assert self.method.assumes_independent_panel is True


# ---------------------------------------------------------------------------
# Full run through the real pipeline
# ---------------------------------------------------------------------------

SCRIPT = {
    "forecast": {"P1": "I make it 30% — the tunnelling is behind schedule.",
                 "P2": "The probability is 0.6 on the funding being in place."},
    "update": {"P1": "Moving up: the probability is 0.45.",
               "P2": "Holding at 55%."},
}


def _content(disc: Discussion, speaker: Entity) -> str:
    return SCRIPT[disc.method_state["current_phase"]][speaker.name]


async def test_full_run_through_the_real_pipeline(tmp_db):
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    trace, result = await run_method(
        disc, moderator, tmp_db, pricing, _content)

    assert result["method_complete"] is True
    assert [phase for phase, _ in trace] == ["forecast"] * 2 + ["update"] * 2
    saved = db_method_state(tmp_db, disc.id)
    assert [f["probability"] for f in final_forecasts(saved)] == [0.45, 0.55]
    assert "**Pooled probability: 50%**" in disc.messages[-1].content
    assert set(saved["track_record"]) == {
        str(e.id) for e in disc.entities if e.id != disc.moderator_id}


# ---------------------------------------------------------------------------
# Resolving a question, and the weights it produces next time
# ---------------------------------------------------------------------------

class TestResolution:
    """``resolve_outcome`` and what a resolved question does to later panels."""

    @staticmethod
    def _concluded(app, method: str = "superforecasting") -> int:
        """A concluded discussion of *method*, with one forecast each."""
        discussion_id = app.db.create_discussion("Will it open?", 0)
        state: dict = {}
        record_forecast(state, ANA, 0, 0.8)
        record_forecast(state, BEN, 0, 0.3)
        app.db.update_discussion(
            discussion_id, status="concluded", discussion_method=method,
            method_state=json.dumps(state))
        return discussion_id

    def test_resolving_records_the_outcome(self, app):
        discussion_id = self._concluded(app)
        result = app.resolve_outcome(discussion_id, OUTCOME_YES)
        assert result["resolved"] == OUTCOME_YES
        assert app.db.get_discussion(discussion_id)["outcome"] == OUTCOME_YES
        assert "state" in result, "the History tab re-renders from the state"

    def test_a_mistake_can_be_corrected(self, app):
        discussion_id = self._concluded(app)
        app.resolve_outcome(discussion_id, OUTCOME_YES)
        app.resolve_outcome(discussion_id, OUTCOME_NO)
        assert app.db.get_discussion(discussion_id)["outcome"] == OUTCOME_NO

    def test_an_unknown_outcome_is_refused(self, app):
        discussion_id = self._concluded(app)
        assert "error" in app.resolve_outcome(discussion_id, "maybe")
        assert app.db.get_discussion(discussion_id)["outcome"] == "unresolved"

    def test_another_method_records_no_outcome(self, app):
        discussion_id = self._concluded(app, method="open_discussion")
        assert "Superforecasting" in app.resolve_outcome(
            discussion_id, OUTCOME_YES)["error"]

    def test_a_live_discussion_is_refused(self, app):
        discussion_id = self._concluded(app)
        app.db.update_discussion(discussion_id, status="active")
        assert "concluded" in app.resolve_outcome(
            discussion_id, OUTCOME_YES)["error"]

    def test_a_missing_discussion_is_refused(self, app):
        assert "error" in app.resolve_outcome(999, OUTCOME_YES)

    def test_only_resolved_rows_reach_the_scoring(self, app):
        unresolved = self._concluded(app)
        resolved = self._concluded(app)
        app.resolve_outcome(resolved, OUTCOME_YES)
        rows = app.db.get_resolved_forecast_rows("superforecasting")
        assert len(rows) == 1 and rows[0]["outcome"] == OUTCOME_YES
        assert app.db.get_discussion(unresolved)["outcome"] == "unresolved"


async def test_a_resolved_question_weights_the_next_panel(tmp_db):
    """start_discussion looks the track record up through ``init_db_state``."""
    disc, _, _, mod, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    assert all(entry["weight"] == NEUTRAL_WEIGHT
               for entry in disc.method_state["track_record"].values())

    # P1 was right about the first question, P2 was wrong.
    state: dict = {}
    record_forecast(state, parts[0], 0, 0.9)
    record_forecast(state, parts[1], 0, 0.1)
    tmp_db.update_discussion(disc.id, status="concluded",
                             method_state=json.dumps(state),
                             outcome=OUTCOME_YES)

    # The same people, a new question: a fresh roster would be unproven.
    later = Discussion(topic="Will it snow?", entities=[mod, *parts],
                       moderator_id=mod.id,
                       discussion_method="superforecasting")
    assert start_discussion(later, tmp_db, Moderator(later, tmp_db)).get(
        "started") is True
    record = later.method_state["track_record"]
    assert record[str(parts[0].id)]["resolved"] == 1
    assert record[str(parts[0].id)]["weight"] > NEUTRAL_WEIGHT
    assert record[str(parts[1].id)]["weight"] < NEUTRAL_WEIGHT


async def test_the_real_context_hides_the_first_forecast(tmp_db):
    """End to end: the second forecaster's context carries no earlier number."""
    disc, moderator, pricing, mod, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    submit_human_message(disc, tmp_db, parts[0].id,
                         "I make it 30% — the tunnelling is behind schedule.")
    await complete_turn(disc, moderator, tmp_db, pricing,
                        get_state_fn=lambda: {},
                        moderator_summary="Noted; next please.")

    context = await moderator._build_context(
        "sys", "task", current_entity_id=parts[1].id)
    blob = " ".join(str(m["content"]) for m in context)
    assert "30%" not in blob and "tunnelling" not in blob
    assert TOPIC in blob, "the question itself must survive the filter"


async def test_a_triage_handoff_also_looks_up_the_track_record(tmp_db):
    """Switching into the method must not leave every weight at chance."""
    disc, _, _, mod, parts = start_method_discussion(
        tmp_db, "triage", n_participants=2, topic=TOPIC)
    state: dict = {}
    record_forecast(state, parts[0], 0, 0.9)
    resolved = tmp_db.create_discussion("Did it open?", mod.id)
    tmp_db.update_discussion(
        resolved, status="concluded", discussion_method="superforecasting",
        method_state=json.dumps(state), outcome=OUTCOME_YES)

    result = switch_discussion_method(disc, tmp_db, "superforecasting")
    assert "error" not in result
    record = disc.method_state["track_record"]
    assert record[str(parts[0].id)]["resolved"] == 1
    assert record[str(parts[0].id)]["weight"] > NEUTRAL_WEIGHT


class TestReopenedQuestions:
    """A reopened question scores for nobody until it is resolved again."""

    @staticmethod
    def _resolved(app) -> int:
        """A loaded, concluded, resolved question with one forecast."""
        mod_id = app.db.add_entity("Mod", "human", "#123456")
        part_id = app.db.add_entity("Ana", "human", "#123456")
        discussion_id = app.db.create_discussion("Will it open?", mod_id)
        app.db.add_discussion_member(discussion_id, mod_id, is_moderator=True)
        app.db.add_discussion_member(discussion_id, part_id, turn_position=0)
        state: dict = {}
        record_forecast(state, Entity(id=part_id, name="Ana",
                                      entity_type=EntityType.HUMAN), 0, 0.8)
        app.db.update_discussion(
            discussion_id, status="concluded",
            discussion_method="superforecasting",
            method_state=json.dumps(state))
        assert app.resolve_outcome(discussion_id, OUTCOME_YES)["resolved"]
        app.load_discussion(discussion_id)
        return discussion_id

    def test_reopening_retires_the_outcome(self, app):
        discussion_id = self._resolved(app)
        assert "error" not in app.reopen_discussion()
        assert app.db.get_discussion(discussion_id)["outcome"] == "unresolved"
        assert app.db.get_resolved_forecast_rows("superforecasting") == []

    def test_continuing_retires_the_outcome(self, app):
        discussion_id = self._resolved(app)
        app.continue_discussion("One more thing happened.")
        assert app.db.get_discussion(discussion_id)["outcome"] == "unresolved"


async def test_human_form_turn(tmp_db):
    disc, _, _, _, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    result = submit_human_structured_message(disc, tmp_db, parts[0].id, {
        "probability": 0.25, "reasoning": "Two years of works remain"})
    assert "error" not in result
    assert final_forecasts(disc.method_state)[0]["probability"] == 0.25
