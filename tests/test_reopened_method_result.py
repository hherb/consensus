"""A reopened discussion runs a full round and announces its result (#212).

Before, ``_complete_message_posted`` and the spent round counter survived the
reopen: the method counted as finished after the first new turn, and its new
result was never announced.
"""

from unittest.mock import AsyncMock

import pytest

from consensus.ai_client import AIResponse
from consensus.app_discussion_flow import (
    complete_turn,
    conclude_discussion,
    submit_human_message,
)
from consensus.app_discussion_setup import start_discussion
from consensus.app_discussion_state import (
    continue_discussion,
    discussion_from_db,
    pause_discussion,
    reopen_discussion,
    resume_discussion,
)
from consensus.models import AIConfig, Discussion, EntityType
from consensus.moderator import Moderator
from consensus.pricing import PricingCache
from tests.flow_e2e_helpers import (
    db_method_state,
    make_entity,
    run_method,
    start_method_discussion,
)

TOPIC = "Will the new metro line open before the end of 2028?"


def _announcements(disc, title: str) -> list[str]:
    """Every completion message in the transcript, oldest first."""
    return [m.content for m in disc.messages if title in m.content]


def _reopen(disc, db) -> None:
    assert "error" not in reopen_discussion(disc, db)
    assert "error" not in resume_discussion(disc, db)


def _continue(disc, db) -> None:
    assert "error" not in continue_discussion(disc, db, "News came in.")


async def _forecast_once(db):
    """A concluded two-person question, pooled at 30%."""
    disc, moderator, pricing, _, _ = start_method_discussion(
        db, "superforecasting", n_participants=2, topic=TOPIC)
    await run_method(disc, moderator, db, pricing,
                     lambda *_: "The probability is 30%.")
    await conclude_discussion(disc, moderator, db, pricing)
    return disc, moderator, pricing


@pytest.mark.parametrize("restart", [_reopen, _continue])
async def test_the_new_pool_is_announced_after_a_full_round(tmp_db, restart):
    disc, moderator, pricing = await _forecast_once(tmp_db)
    restart(disc, tmp_db)

    trace, _ = await run_method(disc, moderator, tmp_db, pricing,
                                lambda *_: "The probability is 90%.")

    assert trace == [("update", "P1"), ("update", "P2")], \
        "everyone revises before the method counts as finished"
    told = _announcements(disc, "The forecasting rounds are complete")
    assert len(told) == 2
    assert "**Pooled probability: 30%**" in told[0]
    assert "**Pooled probability: 90%**" in told[1]


@pytest.mark.parametrize("restart", [_reopen, _continue])
async def test_the_restart_survives_a_reload(tmp_db, restart):
    """The user's own "continue" message must not pass for P1's turn."""
    disc, _, pricing = await _forecast_once(tmp_db)
    restart(disc, tmp_db)
    assert db_method_state(tmp_db, disc.id)["phase_round"] == 1

    later = discussion_from_db(tmp_db, disc.id)
    trace, _ = await run_method(later, Moderator(later, tmp_db), tmp_db,
                                pricing, lambda *_: "The probability is 90%.")
    assert trace == [("update", "P1"), ("update", "P2")]


async def test_a_reload_after_the_first_new_turn_moves_on(tmp_db):
    """P1 has answered, the turn is not yet closed: P2 is next."""
    disc, *_ = await _forecast_once(tmp_db)
    _continue(disc, tmp_db)
    submit_human_message(disc, tmp_db, disc.current_speaker.id,
                         "The probability is 90%.")
    assert discussion_from_db(tmp_db, disc.id).current_speaker.name == "P2"


async def test_it_works_a_second_time(tmp_db):
    disc, moderator, pricing = await _forecast_once(tmp_db)
    for percent in (60, 90):
        _reopen(disc, tmp_db)
        await run_method(disc, moderator, tmp_db, pricing,
                         lambda *_, p=percent: f"The probability is {p}%.")
        await conclude_discussion(disc, moderator, tmp_db, pricing)
    told = _announcements(disc, "The forecasting rounds are complete")
    assert len(told) == 3 and "90%**" in told[-1]


async def test_argument_mapping_announces_its_new_ratings(tmp_db):
    script = {
        "state_claims": "1. {} expects it to open after the deadline",
        "argue": "[PASS]",
        "rate_claims": '{"ratings": {"C1": 2, "C2": 2}}',
    }
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "argument_mapping", n_participants=2, topic=TOPIC)

    def content(disc, speaker):
        phase = disc.method_state["current_phase"]
        return script[phase].replace("{}", speaker.name)

    await run_method(disc, moderator, tmp_db, pricing, content)
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    _reopen(disc, tmp_db)
    script["rate_claims"] = '{"ratings": {"C1": 5, "C2": 5}}'
    trace, _ = await run_method(disc, moderator, tmp_db, pricing, content)

    assert [phase for phase, _ in trace] == ["rate_claims"] * 2
    told = _announcements(disc, "The argument map is complete")
    assert len(told) == 2 and told[0] != told[1]


async def test_a_phase_concluded_midway_keeps_its_round(tmp_db):
    """Only a finished phase is set back; this one still has two rounds to go."""
    disc, moderator, pricing, _, parts = start_method_discussion(
        tmp_db, "red_team", n_participants=2, topic=TOPIC)
    disc.method_state.update(current_phase="attack", phase_round=1)
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    _reopen(disc, tmp_db)
    assert disc.method_state["phase_round"] == 1


async def test_a_phase_concluded_while_retrying_keeps_its_round(tmp_db):
    """``state_claims`` retries past its one round; that is not finished."""
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "argument_mapping", n_participants=2, topic=TOPIC)
    disc.method_state["phase_round"] = 3
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    _reopen(disc, tmp_db)
    assert disc.method_state["phase_round"] == 3


async def test_double_crux_hears_everyone_again(tmp_db):
    """Resolutions from before the reopen must not end the new round."""
    disc, moderator, pricing, _, parts = start_method_discussion(
        tmp_db, "double_crux", n_participants=2, topic=TOPIC)
    disc.method_state.update(
        current_phase="resolve", phase_round=2,
        resolutions=[{"entity_id": p.id, "entity_name": p.name,
                      "stance": "unchanged", "position": "As before",
                      "crux_belief": None, "reasoning": "r"} for p in parts])
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    _reopen(disc, tmp_db)

    trace, _ = await run_method(
        disc, moderator, tmp_db, pricing,
        lambda *_: '```json\n{"stance": "updated", "position": "Persuaded after all", '
                   '"reasoning": "r"}\n```')
    assert trace == [("resolve", "P1"), ("resolve", "P2")]
    assert {r["position"] for r in disc.method_state["resolutions"]} == {
        "Persuaded after all"}


async def test_court_hears_both_sides_again(tmp_db):
    mod, *parts = [make_entity(tmp_db, name) for name in ("Mod", "P1", "P2")]
    disc = Discussion(
        topic=TOPIC, entities=[mod, *parts], moderator_id=mod.id,
        discussion_method="court_of_law",
        member_roles={parts[0].id: "prosecutor", parts[1].id: "defense"})
    moderator = Moderator(disc, tmp_db)
    assert start_discussion(disc, tmp_db, moderator).get("started")
    pricing = PricingCache(tmp_db.conn, tmp_db._lock)
    disc.method_state.update(current_phase="closing_arguments", phase_round=3)
    disc.method_state["closing_huddle"]["sub_state"] = "done"
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    _reopen(disc, tmp_db)

    trace, _ = await run_method(disc, moderator, tmp_db, pricing,
                                lambda *_: "My closing argument.")
    assert trace == [("closing_arguments", "P1"), ("closing_arguments", "P2")]


async def test_a_message_sent_while_paused_is_nobodys_turn(tmp_db):
    """As with "continue": a reload must not skip the first speaker."""
    disc, *_ = await _forecast_once(tmp_db)
    assert "error" not in reopen_discussion(disc, tmp_db)
    for _ in range(2):  # a second message must not move the turn either
        submit_human_message(disc, tmp_db, disc.current_speaker.id, "News.")
        disc = discussion_from_db(tmp_db, disc.id)
        assert disc.current_speaker.name == "P1"


@pytest.mark.parametrize("method", ["open_discussion", "superforecasting"])
def test_a_message_sent_while_paused_before_any_turn(tmp_db, method):
    disc, *_ = start_method_discussion(
        tmp_db, method, n_participants=2, topic=TOPIC)
    pause_discussion(disc, tmp_db)
    submit_human_message(disc, tmp_db, disc.current_speaker.id, "News.")
    loaded = discussion_from_db(tmp_db, disc.id)
    assert loaded.current_speaker.name == "P1"
    assert loaded.turn_number == disc.turn_number == 1


@pytest.mark.parametrize("ai_moderator", [False, True])
@pytest.mark.parametrize("restart", [_reopen, _continue])
async def test_a_reopen_midway_starts_with_the_first_speaker(
        tmp_db, restart, ai_moderator):
    """Also after a reload, whatever notices were stored since P1 spoke."""
    disc, moderator, pricing, mod, parts = start_method_discussion(
        tmp_db, "superforecasting", n_participants=3, topic=TOPIC)
    submit_human_message(disc, tmp_db, parts[0].id, "I make it 30%.")
    await complete_turn(disc, moderator, tmp_db, pricing,
                        get_state_fn=lambda: {}, moderator_summary="S.")
    if ai_moderator:
        mod.entity_type, mod.ai_config = EntityType.AI, AIConfig()
        moderator.generate_conclusion = AsyncMock(
            return_value=AIResponse(content="Done."))
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    restart(disc, tmp_db)
    assert disc.current_speaker.name == "P1"
    assert discussion_from_db(tmp_db, disc.id).current_speaker.name == "P1"


async def test_reopening_clears_the_end_and_says_so(tmp_db):
    disc, *_ = await _forecast_once(tmp_db)
    assert tmp_db.get_discussion(disc.id)["ended_at"]
    reopen_discussion(disc, tmp_db)
    assert disc.is_active is False
    assert tmp_db.get_discussion(disc.id)["ended_at"] is None
    notice = "-- Discussion reopened --"
    assert disc.messages[-1].content == notice
    assert tmp_db.get_messages(disc.id)[-1]["content"] == notice


async def test_an_aborted_method_gets_another_try(tmp_db):
    """Belief Diffusion gives up on framing; one more failure says so again."""
    disc, moderator, pricing, _, _ = start_method_discussion(
        tmp_db, "belief_diffusion", n_participants=2, topic=TOPIC)
    await run_method(disc, moderator, tmp_db, pricing, lambda *_: "Hmm.")
    await conclude_discussion(disc, moderator, tmp_db, pricing)
    _reopen(disc, tmp_db)

    submit_human_message(disc, tmp_db, disc.current_speaker.id, "Hmm.")
    result = await complete_turn(disc, moderator, tmp_db, pricing,
                                 get_state_fn=lambda: {},
                                 moderator_summary="Summary.")
    assert result["method_complete"] is True
    assert len(_announcements(disc, "Belief Diffusion ended early")) == 2
