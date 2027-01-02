"""Superforecasting through the real pipeline: runs, blindness, resolution.

The maths and the phases on their own are in ``test_superforecasting.py``.
Design: docs/superpowers/specs/2027-01-01-superforecasting-design.md
"""

import json
import sqlite3

import pytest

from consensus.app_discussion_flow import (
    complete_turn,
    submit_human_message,
    submit_human_structured_message,
    submit_moderator_message,
    switch_discussion_method,
)
from consensus.app_discussion_setup import start_discussion
from consensus.app_discussion_state import (
    continue_discussion,
    discussion_from_db,
    pause_discussion,
)
from consensus.methods import get_method
from consensus.methods.phases._forecast_helpers import (
    OUTCOME_NO,
    OUTCOME_YES,
    final_forecasts,
    record_forecast,
)
from consensus.models import Discussion, Entity, EntityType
from consensus.moderator import Moderator
from tests.flow_e2e_helpers import (
    db_method_state,
    make_entity,
    run_method,
    start_method_discussion,
)
from tests.test_superforecasting import ANA, BEN, NEUTRAL_WEIGHT, TOPIC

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
        listed = {row["id"]: row["outcome"]
                  for row in result["state"]["discussions_history"]}
        assert listed[discussion_id] == OUTCOME_YES, \
            "the History tab re-renders from the state"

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

    def test_a_deleted_question_scores_for_nobody(self, app):
        discussion_id = self._concluded(app)
        app.resolve_outcome(discussion_id, OUTCOME_YES)
        app.delete_discussions([discussion_id])
        assert app.db.get_resolved_forecast_rows("superforecasting") == []
        app.restore_discussion(discussion_id)
        assert len(app.db.get_resolved_forecast_rows("superforecasting")) == 1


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
    assert db_method_state(tmp_db, later.id)["track_record"] == record, \
        "a reload before the first turn must find the same weights"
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
    assert "Noted; next please." in blob, "the moderator's handoff must stay"


async def test_a_participating_moderator_is_hidden_too(tmp_db):
    """Their forecast is a turn like any other."""
    mod, ana = make_entity(tmp_db, "Mod"), make_entity(tmp_db, "Ana")
    disc = Discussion(topic=TOPIC, entities=[mod, ana], moderator_id=mod.id,
                      discussion_method="superforecasting")
    moderator = Moderator(disc, tmp_db)
    assert start_discussion(disc, tmp_db, moderator,
                            moderator_participates=True).get("started")
    assert str(mod.id) in disc.method_state["track_record"]
    assert "error" not in submit_human_message(
        disc, tmp_db, mod.id,
        "I make it 30% — the tunnelling is behind schedule.")

    context = await moderator._build_context(
        "sys", "task", current_entity_id=ana.id)
    blob = " ".join(str(m["content"]) for m in context)
    assert "30%" not in blob and "tunnelling" not in blob
    assert "[Mod]: " in blob, "the moderator's opening must stay"


def _continue_with_news(disc, db) -> None:
    db.update_discussion(disc.id, status="concluded")
    disc.status, disc.is_active = "concluded", False
    assert "error" not in continue_discussion(
        disc, db, "The council cancelled the contract yesterday.")


def _news_while_paused(disc, db) -> None:
    """Only the one whose turn it is can write while paused."""
    assert "error" not in pause_discussion(disc, db)
    assert "error" not in submit_human_message(
        disc, db, disc.current_speaker.id,
        "The council cancelled the contract yesterday.")


@pytest.mark.parametrize("tell", [_continue_with_news, _news_while_paused])
async def test_the_blind_round_hides_forecasts_and_nothing_else(tmp_db, tell):
    """News that is nobody's turn is evidence for everyone (#214)."""
    disc, moderator, pricing, _, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=3, topic=TOPIC)
    submit_human_message(disc, tmp_db, parts[0].id,
                         "I make it 30% — the tunnelling is behind schedule.")
    await complete_turn(disc, moderator, tmp_db, pricing,
                        get_state_fn=lambda: {},
                        moderator_summary="Noted; next please.")
    tell(disc, tmp_db)

    context = await moderator._build_context(
        "sys", "task", current_entity_id=parts[2].id)
    blob = " ".join(str(m["content"]) for m in context)
    assert "]: The council cancelled the contract yesterday." in blob
    assert "30%" not in blob and "tunnelling" not in blob


async def test_concluding_in_the_blind_round_hands_over_the_reasoning(tmp_db):
    """The moderator's own context is blind then, so the prompt carries it."""
    disc, *_, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    submit_human_message(disc, tmp_db, parts[0].id,
                         "I make it 30% — the tunnelling is behind schedule.")
    prompt = get_method("superforecasting").get_conclusion_prompt(disc)
    assert "the tunnelling is behind schedule" in prompt
    assert "**Pooled probability: 30%**" in prompt
    assert "before the update round" in prompt
    assert "rounds are complete" not in prompt
    assert "Reasoning that moved the panel" not in prompt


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


@pytest.mark.parametrize("reload", [False, True])
async def test_the_blind_round_shows_the_triage_intake(tmp_db, reload):
    """Facts given before the handoff are evidence, not a forecast (#211)."""
    # Message ids are shared by all discussions: they are not a count.
    other, *_, others = start_method_discussion(
        tmp_db, "open_discussion", n_participants=1, topic="Something else")
    for _ in range(5):
        submit_human_message(other, tmp_db, others[0].id, "Hm.")
    disc, moderator, pricing, _, parts = start_method_discussion(
        tmp_db, "triage", n_participants=2, topic=TOPIC)
    submit_human_message(disc, tmp_db, parts[0].id,
                         "The council cancelled the contract yesterday.")
    assert "error" not in switch_discussion_method(
        disc, tmp_db, "superforecasting")
    disc.turn_order, disc.current_turn_index = [p.id for p in parts], 0
    assert "error" not in submit_human_message(
        disc, tmp_db, parts[0].id,
        "I make it 30% — the tunnelling is behind schedule.")
    if reload:
        disc = discussion_from_db(tmp_db, disc.id)
        moderator = Moderator(disc, tmp_db)

    context = await moderator._build_context(
        "sys", "task", current_entity_id=parts[1].id)
    blob = " ".join(str(m["content"]) for m in context)
    assert "[P1]: The council cancelled the contract yesterday." in blob
    assert "30%" not in blob and "tunnelling" not in blob


async def test_a_condensed_turn_stays_hidden_after_a_handoff(tmp_db):
    """The summary strategy's stand-ins have no id to place them by."""
    disc, moderator, pricing, _, parts = start_method_discussion(
        tmp_db, "triage", n_participants=2, topic=TOPIC)
    for _ in range(3):  # lift the marker above any storyboard row id
        submit_human_message(disc, tmp_db, parts[0].id, "Intake.")
    switch_discussion_method(disc, tmp_db, "superforecasting")
    disc.turn_order, disc.current_turn_index = [p.id for p in parts], 0
    submit_human_message(disc, tmp_db, parts[0].id, "I make it 30%.")
    await complete_turn(disc, moderator, tmp_db, pricing,
                        get_state_fn=lambda: {},
                        moderator_summary="P1 says 30%.")
    for _ in range(2):
        submit_moderator_message(disc, tmp_db, "Carry on.")
    window = 2
    tmp_db.update_member_context_strategy(
        disc.id, parts[1].id, "summary", window)

    loaded = await moderator._load_context_messages(parts[1].id)
    assert any("30%" in m.content for m in loaded), "the summary is loaded"
    shown = await moderator._build_context(
        "sys", "task", current_entity_id=parts[1].id)
    assert "30%" not in str(shown)


def test_a_failed_handoff_leaves_triage_in_place(tmp_db, monkeypatch):
    """Else the discussion runs on half-switched, and a retry is refused."""
    disc, *_ = start_method_discussion(
        tmp_db, "triage", n_participants=2, topic=TOPIC)
    before = json.loads(json.dumps(disc.method_state))

    def locked(_method_name):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(tmp_db, "get_resolved_forecast_rows", locked)
    with pytest.raises(sqlite3.OperationalError):
        switch_discussion_method(disc, tmp_db, "superforecasting")
    assert disc.discussion_method == "triage"
    assert disc.method_state == before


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
