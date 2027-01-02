"""A reopened or reloaded discussion resumes at the turn it stopped at (#215).

A notice posted once a turn has closed (phase transition, pause, conclusion)
is stored under the upcoming turn's number.  Restoring the turn number from
the highest stored one therefore skipped that turn, and ``max_rounds`` counts
rounds by turn number: the speaker at the end of the round lost their turn.
"""

from unittest.mock import AsyncMock

import pytest

from consensus.app_discussion_flow import (
    complete_turn,
    conclude_discussion,
    generate_ai_turn,
    submit_human_message,
)
from consensus.app_discussion_state import (
    discussion_from_db,
    pause_discussion,
    reopen_discussion,
    resume_discussion,
)
from consensus.models import AIConfig, EntityType
from tests.flow_e2e_helpers import MAX_E2E_TURNS, start_method_discussion

TOPIC = "Will the new metro line open before the end of 2028?"


async def _take_turn(disc, moderator, db, pricing) -> dict:
    """The current speaker forecasts and the moderator closes the turn."""
    submitted = submit_human_message(
        disc, db, disc.current_speaker.id, "The probability is 30%.")
    assert "error" not in submitted, submitted
    result = await complete_turn(
        disc, moderator, db, pricing, get_state_fn=lambda: {},
        moderator_summary="Summary of the turn.")
    assert "error" not in result, result
    return result


async def _speakers_until_stopped(disc, moderator, db, pricing) -> list[str]:
    """Who spoke before the round limit or the method's end stopped it."""
    spoke: list[str] = []
    for _ in range(MAX_E2E_TURNS):
        spoke.append(disc.current_speaker.name)
        result = await _take_turn(disc, moderator, db, pricing)
        if result.get("max_rounds_reached") or result.get("method_complete"):
            return spoke
    pytest.fail(f"never stopped; spoke={spoke}")


async def _stopped_by_the_limit(db):
    """Two forecasters, one round allowed: stopped after P2, then concluded."""
    disc, moderator, pricing, _, _ = start_method_discussion(
        db, "superforecasting", n_participants=2, topic=TOPIC)
    disc.max_rounds = 1
    assert await _speakers_until_stopped(
        disc, moderator, db, pricing) == ["P1", "P2"]
    await conclude_discussion(disc, moderator, db, pricing)
    return disc, moderator, pricing


async def test_a_reopened_discussion_gets_its_whole_extra_round(tmp_db):
    disc, moderator, pricing = await _stopped_by_the_limit(tmp_db)
    turn_before = disc.turn_number

    assert "error" not in reopen_discussion(disc, tmp_db)
    assert "error" not in resume_discussion(disc, tmp_db)

    assert disc.turn_number == turn_before
    assert await _speakers_until_stopped(
        disc, moderator, tmp_db, pricing) == ["P1", "P2"]


async def test_reopening_a_loaded_discussion_finds_the_same_turn(tmp_db):
    """From the History tab: a concluded discussion loads with no turn number."""
    disc, _, _ = await _stopped_by_the_limit(tmp_db)
    loaded = discussion_from_db(tmp_db, disc.id)

    assert "error" not in reopen_discussion(loaded, tmp_db)

    assert loaded.turn_number == disc.turn_number


async def test_a_reload_keeps_the_turn_number(tmp_db):
    """The pause notice is stored under the turn that P2 has yet to take."""
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    await _take_turn(disc, moderator, tmp_db, pricing)
    assert "error" not in pause_discussion(disc, tmp_db)

    loaded = discussion_from_db(tmp_db, disc.id)

    assert loaded.turn_number == disc.turn_number == 2
    assert loaded.current_speaker.name == "P2"


async def test_a_skipped_ai_turn_counts_as_a_turn(tmp_db):
    """Its notice is stored with the participant role, so the turn is taken."""
    disc, moderator, pricing, _, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=2, topic=TOPIC)
    parts[0].entity_type, parts[0].ai_config = EntityType.AI, AIConfig()
    moderator.generate_turn = AsyncMock(side_effect=RuntimeError("boom"))
    skipped = await generate_ai_turn(disc, moderator, tmp_db, pricing)
    assert skipped["skipped"] is True
    await complete_turn(disc, moderator, tmp_db, pricing,
                        get_state_fn=lambda: {}, moderator_summary="Skipped.")

    loaded = discussion_from_db(tmp_db, disc.id)

    assert loaded.turn_number == disc.turn_number == 2
    assert loaded.current_speaker.name == "P2"


async def test_an_experts_answer_is_nobodys_turn(tmp_db):
    """Asked between two turns, it is stored under the turn P2 has yet to take.

    The consultation itself needs an MCP server (`app_api/mcp_experts.py`);
    this stores the row it stores.
    """
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "superforecasting", n_participants=3, topic=TOPIC)
    await _take_turn(disc, moderator, tmp_db, pricing)
    expert = tmp_db.add_entity("Oracle", "expert")
    tmp_db.add_message(disc.id, expert, "The contract was cancelled.",
                       "participant", turn_number=disc.turn_number)

    loaded = discussion_from_db(tmp_db, disc.id)

    assert loaded.turn_number == disc.turn_number == 2
    assert loaded.current_speaker.name == "P2"
