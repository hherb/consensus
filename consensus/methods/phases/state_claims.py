"""Claim phase handler for Argument Mapping.

Each participant puts the claims that answer the topic on the map, each with
its strongest reason, via the forced ``submit_claims`` output tool (issue
#23); a numbered list stays the human/fallback path.  Without a single claim
after ``MAX_CLAIM_ROUNDS`` the method ends early: there is nothing to argue
about.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..base import OutputToolSpec, Phase, ProcessedResponse
from ..phase_handler import PhaseHandler
from ._argument_helpers import (
    CLAIMS_TOOL_PARAMETERS,
    MAX_CLAIM_ROUNDS,
    MAX_CLAIMS_PER_TURN,
    extract_claims,
    format_turn,
    format_unread,
    record_claims,
    validate_claims_payload,
)
from ._generation_giveup import GenerationGiveUpMixin

if TYPE_CHECKING:
    from ...models import Discussion, Entity

logger = logging.getLogger(__name__)


class StateClaimsHandler(GenerationGiveUpMixin, PhaseHandler):
    """Phase 1: put the claims, each with a reason, on the map."""

    phase = Phase(
        name="state_claims",
        display_name="Claims",
        description=(
            "Each participant states the claims that answer the topic, "
            "each with its strongest reason."
        ),
        rounds=1,
    )

    # Give-up containment (shared GenerationGiveUpMixin shape).
    giveup_state_key = "argument_nodes"
    giveup_max_rounds = MAX_CLAIM_ROUNDS
    giveup_generation_label = "Claim collection"
    giveup_collected_noun = "claim"
    giveup_method_short = "Argument Mapping"
    giveup_method_title = "Argument Mapping"
    giveup_usable_noun = "claims"
    giveup_skipped_phases = "the arguing and rating phases"
    giveup_rephrase_as = "a question that claims can answer"

    requires_structured_output = True
    partial_output_key = "claims"

    def init_state(self, discussion: Discussion) -> dict:
        return {"argument_nodes": [], "claim_ratings": {}}

    def get_system_prompt(self, entity: Entity,
                          discussion: Discussion) -> str:
        return (
            f"You are {entity.name}, participating in an Argument Mapping "
            "session — the group builds a shared map of claims, reasons, "
            "objections and rebuttals.\n"
            f"Topic: {discussion.topic}\n\n"
            "CLAIM PHASE\n\n"
            f"State 1-{MAX_CLAIMS_PER_TURN} claims that answer the topic.  "
            "Each claim is one self-contained statement someone could "
            "dispute, not a theme or a question, and comes with the one "
            "reason that supports it best.  Do not repeat a claim that is "
            "already on the map, and do not argue against others yet.\n\n"
            "Submit them by calling the submit_claims tool."
        )

    def get_turn_prompt(self, entity: Entity,
                        discussion: Discussion) -> str:
        return (
            f"It is your turn, {entity.name}.  State 1-"
            f"{MAX_CLAIMS_PER_TURN} claims that answer the topic, each with "
            "its strongest reason, by calling the submit_claims tool."
        )

    def get_summary_prompt(self, discussion: Discussion,
                           speaker_name: str,
                           next_speaker_name: str) -> str:
        return (
            f"{speaker_name} has put claims on the argument map.  In one or "
            "two sentences, say how they differ from the claims already "
            "there; do not evaluate them.  Next: "
            f"{next_speaker_name}."
        )

    def process_response(self, content: str, entity: Entity,
                         discussion: Discussion) -> ProcessedResponse:
        items = extract_claims(content)
        if not items:
            logger.warning("Could not extract claims from %s's response",
                           entity.name)
            return ProcessedResponse(display_content=format_unread(content))
        return self._record(items, content, entity, discussion)

    def get_output_tool(self, entity: Entity,
                        discussion: Discussion) -> OutputToolSpec:
        return OutputToolSpec(
            name="submit_claims",
            description=("Submit the claims that answer the topic, each "
                         "with its strongest reason."),
            parameters=CLAIMS_TOOL_PARAMETERS,
        )

    def validate_output(self, payload: dict, entity: Entity,
                        discussion: Discussion) -> str:
        return validate_claims_payload(payload)

    def process_structured_response(self, payload: dict, entity: Entity,
                                    discussion: Discussion) -> ProcessedResponse:
        return self._record(payload["claims"], payload["reasoning"], entity,
                            discussion)

    @staticmethod
    def _record(items: list, text: str, entity: Entity,
                discussion: Discussion) -> ProcessedResponse:
        """Put *items* on the map and show what was added after *text*."""
        accepted, notes = record_claims(discussion.method_state, entity, items)
        if not accepted:
            logger.warning("%s added no claim to the map", entity.name)
        return ProcessedResponse(
            display_content=format_turn(text, accepted, notes))
