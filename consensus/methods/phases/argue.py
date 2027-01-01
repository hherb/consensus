"""Argue phase handler for Argument Mapping.

Participants respond to labelled items on the map with arguments that support
or oppose them, via the forced ``submit_moves`` output tool (issue #23);
``opposes C1: ...`` lines stay the human/fallback path.  Whether an argument
is a reason, an objection or a rebuttal follows from its target.  The phase
ends after a round that adds nothing, or after ``MAX_ARGUE_ROUNDS``.  A round
in which nobody submitted anything (failed or passed turns) is not such a
round: it says nothing about whether the map is finished.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..base import OutputToolSpec, Phase, ProcessedResponse
from ..phase_handler import PhaseHandler
from ._argument_analysis import format_map
from ._argument_helpers import (
    MAX_ARGUE_ROUNDS,
    MAX_MOVES_PER_TURN,
    MOVES_TOOL_PARAMETERS,
    extract_moves,
    format_turn,
    format_unread,
    record_moves,
    validate_moves_payload,
)

if TYPE_CHECKING:
    from ...models import Discussion, Entity

logger = logging.getLogger(__name__)

#: ``method_state`` key: the last round in which a submission was read.
HEARD_ROUND_KEY = "_argue_heard_round"


class ArgueHandler(PhaseHandler):
    """Phase 2: attach reasons, objections and rebuttals to the map."""

    phase = Phase(
        name="argue",
        display_name="Arguing",
        description=(
            "Participants add reasons, objections and rebuttals to the "
            "labelled items on the map, until a round adds nothing new "
            f"(at most {MAX_ARGUE_ROUNDS} rounds)."
        ),
        rounds=0,
    )

    requires_structured_output = True
    partial_output_key = "moves"

    def get_system_prompt(self, entity: Entity,
                          discussion: Discussion) -> str:
        return (
            f"You are {entity.name}, participating in an Argument Mapping "
            "session.\n"
            f"Topic: {discussion.topic}\n\n"
            "ARGUE PHASE\n\n"
            "The map so far:\n"
            f"{format_map(discussion.method_state)}\n\n"
            "Improve the map, whoever's claim it helps.  Look first at "
            "items marked [unanswered] or [open objection], then at claims "
            "nobody has challenged.  Each argument responds to exactly one "
            "item, named by its label, and either supports or opposes it.  "
            "Make one point per argument, do not repeat what is on the map, "
            "and leave an objection unanswered rather than answer it "
            f"badly.  Add at most {MAX_MOVES_PER_TURN} arguments; none if "
            "you have nothing new.\n\n"
            "Submit them by calling the submit_moves tool."
        )

    def get_turn_prompt(self, entity: Entity,
                        discussion: Discussion) -> str:
        return (
            f"It is your turn, {entity.name}.  Add up to "
            f"{MAX_MOVES_PER_TURN} arguments to the map by calling the "
            "submit_moves tool, or leave 'moves' out if you have nothing "
            "new."
        )

    def get_summary_prompt(self, discussion: Discussion,
                           speaker_name: str,
                           next_speaker_name: str) -> str:
        return (
            "The argument map now reads:\n"
            f"{format_map(discussion.method_state)}\n\n"
            f"{speaker_name} has just spoken.  In one or two sentences, "
            "name the objection that most needs an answer now; do not judge "
            f"who is right and do not repeat the map.  Next: "
            f"{next_speaker_name}."
        )

    def process_response(self, content: str, entity: Entity,
                         discussion: Discussion) -> ProcessedResponse:
        items = extract_moves(content)
        if not items:
            logger.warning("Could not extract arguments from %s's response",
                           entity.name)
            return ProcessedResponse(display_content=format_unread(content))
        return self._record(items, content, entity, discussion)

    def get_output_tool(self, entity: Entity,
                        discussion: Discussion) -> OutputToolSpec:
        return OutputToolSpec(
            name="submit_moves",
            description=("Add arguments to the map, each supporting or "
                         "opposing one labelled item.\nThe map:\n"
                         f"{format_map(discussion.method_state)}"),
            parameters=MOVES_TOOL_PARAMETERS,
        )

    def validate_output(self, payload: dict, entity: Entity,
                        discussion: Discussion) -> str:
        return validate_moves_payload(discussion.method_state, payload)

    def process_structured_response(self, payload: dict, entity: Entity,
                                    discussion: Discussion) -> ProcessedResponse:
        state = discussion.method_state
        state[HEARD_ROUND_KEY] = state.get("phase_round", 1)
        return self._record(payload.get("moves") or [], payload["reasoning"],
                            entity, discussion)

    @staticmethod
    def _record(items: list, text: str, entity: Entity,
                discussion: Discussion) -> ProcessedResponse:
        """Put *items* on the map and show what was added after *text*."""
        return ProcessedResponse(display_content=format_turn(
            text, *record_moves(discussion.method_state, entity, items)))

    def should_advance(self, discussion: Discussion) -> bool:
        """Advance once a round with a submission added nothing, or at the cap.
        """
        state = discussion.method_state
        last_round = state.get("phase_round", 1) - 1
        if last_round >= MAX_ARGUE_ROUNDS:
            return True
        return state.get(HEARD_ROUND_KEY) == last_round and not any(
            n["phase"] == self.phase.name and n["round"] == last_round
            for n in state["argument_nodes"])

    def get_transition_message(self, discussion: Discussion) -> str:
        return (f"{super().get_transition_message(discussion)}\n\n"
                f"{format_map(discussion.method_state)}")
