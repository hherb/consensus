"""Superforecasting: pooling, track record, submissions and its phases.

Runs through the real pipeline are in ``test_superforecasting_flow.py``.

Design: docs/superpowers/specs/2027-01-01-superforecasting-design.md
"""

import json

import pytest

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

    @pytest.mark.parametrize("forecasts", [
        None, 7, {"1": 0.5}, ["x"],
        [{"probability": 0.5}],
        [{"entity_id": 1, "probability": 0.5}] * 2,
        [{"entity_id": [1], "round": 0, "probability": 0.5}],
        [{"entity_id": 1, "round": "0", "probability": 0.5}],
        [{"entity_id": 1, "round": 0}],
        [{"entity_id": 1, "round": 0, "probability": "high"}],
        [{"entity_id": 1, "round": 0, "probability": float("nan")}],
        [{"entity_id": 1, "round": 0, "probability": 5}],
        [{"entity_id": 1, "round": 0, "probability": 10 ** 400}],
    ])
    def test_a_damaged_row_neither_raises_nor_scores(self, forecasts):
        """One such row must not stop every later discussion from starting."""
        rows = [{"id": 1, "outcome": OUTCOME_YES,
                 "method_state": json.dumps({"forecasts": forecasts})},
                _resolved_row(OUTCOME_YES, (ANA, 0.75))]
        record = build_track_record(rows, [ANA.id])
        assert record["1"] == {"weight": pytest.approx(0.9375),
                               "brier": pytest.approx(0.0625), "resolved": 1}

    def test_the_final_forecast_is_the_one_scored(self):
        """A revision replaces the forecast; a skipped update keeps it."""
        state = json.loads(_resolved_row(
            OUTCOME_YES, (ANA, 0.2), (BEN, 0.3))["method_state"])
        record_forecast(state, ANA, 1, 0.9)
        record = build_track_record(
            [{"method_state": json.dumps(state), "outcome": OUTCOME_YES}],
            [ANA.id, BEN.id])
        assert record["1"]["brier"] == pytest.approx(0.01)
        assert record["2"]["brier"] == pytest.approx(0.49)
        assert record["1"]["resolved"] == record["2"]["resolved"] == 1

    def test_someone_outside_the_opening_panel_is_scored_too(self):
        """They may join later, and the lookup runs only once."""
        rows = [_resolved_row(OUTCOME_YES, (BEN, 0.9))]
        assert build_track_record(rows, [ANA.id])["2"]["resolved"] == 1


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
        # A percentage is never read as a decimal: 1% is not certainty.
        ("I put the probability at 1%.", 0.01),
        ("Probability: 0.5%", 0.005),
        ("My probability is 12.5 percent", 0.125),
        ("My probability for a Phase 1 trial success is 35%", 0.35),
        ("My forecast is 0.35", 0.35),
        ("Will it open by 2030 — 35%", 0.35),
        ("The probability is 0.65 (65%)", 0.65),
        # Both notations count together, and a range names no one number.
        ("The base-rate probability is 0.2. I put it at 65%.", None),
        ("Probability between 0.2 and 0.4, leaning 0.35", None),
        ("I'd say 60-70%", None),
        ("Somewhere between 60 and 70%", None),
        # Notations that are not understood record nothing, never 0 or 1.
        ("The probability is 1 in 20", None),
        ("The probability is about 1/3", None),
        ("The probability is 0,35", None),
        ("The probability is 0,35%", None),
        # A JSON field decides alone, fenced or not, usable or not.
        ('{"probability": 0.65, "reasoning": "The base rate is 20%."}', 0.65),
        ('{"probability": 70, "reasoning": "The base rate is 20%."}', None),
        ('```json\n{"probability": null}\n```\nBase rate 20%', None),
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

    @pytest.mark.parametrize("blank", ["", "  \n"])
    def test_a_blank_turn_stays_blank(self, blank):
        """The flow then says why there was no output (e.g. max_tokens)."""
        disc = _discussion()
        shown = self.method.process_response(blank, ANA, disc)
        assert not shown.display_content.strip()
        assert disc.method_state["forecasts"] == []

    def test_the_first_round_prompts_name_no_number(self):
        disc = _with_forecasts((ANA, 0.9), phase="forecast")
        shown = (self.method.get_system_prompt(BEN, disc)
                 + self.method.get_turn_prompt(BEN, disc))
        assert "90%" not in shown and "Pooled" not in shown
        assert "Do not comment on the number" in \
            self.method.get_summary_prompt(disc, "Ana", "Ben")

    def test_the_first_round_is_blind(self):
        """A forecaster must not see the numbers already submitted."""
        disc = _discussion()
        disc.entities = [MOD, ANA, BEN]
        disc.moderator_id = MOD.id
        turn = self.method.process_response(
            "I make it 30%", ANA, _discussion()).display_content
        form = self.method.process_structured_response(
            {"probability": 0.3, "reasoning": "Tunnelling is late."},
            ANA, _discussion()).display_content
        for shown in (turn, form):
            assert self.method.filter_context_message(
                "Ana", f"[Ana]: {shown}", "user", disc,
                current_entity_id=BEN.id) == ""
        # What is nobody's turn is evidence, not a forecast (#214).
        assert self.method.filter_context_message(
            "Ana", "[Ana]: The contract was cancelled", "user", disc,
            current_entity_id=BEN.id)
        own = self.method.filter_context_message(
            "Ben", turn, "assistant", disc, current_entity_id=BEN.id)
        assert own == turn, "a forecaster keeps their own forecast"
        assert self.method.filter_context_message(
            "Mod", "[Mod]: Your turn, Ben", "user", disc,
            current_entity_id=BEN.id), "it carries the handoffs"
        # A moderator who takes turns forecasts like anyone else.
        for turn in ("I make it 30%", "Between 30% and 40%"):
            shown = self.method.process_response(
                turn, MOD, _discussion()).display_content
            assert self.method.filter_context_message(
                "Mod", f"[Mod]: {shown}", "user", disc,
                current_entity_id=BEN.id) == ""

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

    def test_the_update_opens_with_the_pool(self):
        disc = _with_forecasts((ANA, 0.9), (BEN, 0.5))
        assert "**Pooled probability: 75%**" in \
            self.method.get_phase_transition_message(
                self.method.current_phase(disc), disc)

    def test_a_conclusion_without_forecasts_invents_nothing(self):
        prompt = self.method.get_conclusion_prompt(_discussion())
        assert "Do NOT invent" in prompt

    def test_the_panel_warning_applies(self):
        assert self.method.assumes_independent_panel is True
