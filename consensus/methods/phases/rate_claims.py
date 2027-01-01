"""Rating phase handler for Argument Mapping.

With the finished map in view, each participant rates every claim via the
forced ``submit_claim_ratings`` output tool (issue #23); a JSON object with
``ratings`` stays the human/fallback path.  Code averages the ratings.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..base import OutputToolSpec, Phase, ProcessedResponse
from ..phase_handler import PhaseHandler
from ._argument_analysis import RATING_MAX, RATING_MIN, claims, format_map
from ._argument_helpers import (
    RATINGS_TOOL_PARAMETERS,
    extract_ratings,
    record_ratings,
    validate_ratings_payload,
)

if TYPE_CHECKING:
    from ...models import Discussion, Entity

logger = logging.getLogger(__name__)


class RateClaimsHandler(PhaseHandler):
    """Phase 3: rate how well each claim holds up on the map."""

    phase = Phase(
        name="rate_claims",
        display_name="Rating",
        description=(
            "Each participant rates how well every claim holds up, given "
            f"the whole map, from {RATING_MIN} (not at all) to "
            f"{RATING_MAX} (very well)."
        ),
        rounds=1,
    )

    requires_structured_output = True
    partial_output_key = "ratings"
    # A free-text rating often gives its rationale around the JSON.
    reasoning_outside_block = True

    def get_system_prompt(self, entity: Entity,
                          discussion: Discussion) -> str:
        return (
            f"You are {entity.name}, participating in an Argument Mapping "
            "session.\n"
            f"Topic: {discussion.topic}\n\n"
            "RATING PHASE\n\n"
            "The finished map:\n"
            f"{format_map(discussion.method_state)}\n\n"
            "Rate how well EACH claim holds up on this map, from "
            f"{RATING_MIN} (not at all) to {RATING_MAX} (very well).  Weigh "
            "the arguments, not their number, and judge your own claims as "
            "strictly as the others.\n\n"
            "Submit your ratings by calling the submit_claim_ratings tool."
        )

    def get_turn_prompt(self, entity: Entity,
                        discussion: Discussion) -> str:
        return (
            f"{entity.name}, rate every claim from {RATING_MIN} to "
            f"{RATING_MAX} by calling the submit_claim_ratings tool."
        )

    def get_summary_prompt(self, discussion: Discussion,
                           speaker_name: str,
                           next_speaker_name: str) -> str:
        return (
            f"{speaker_name} has rated the claims.  In one sentence, note "
            "where they differ most from earlier ratings.  Next: "
            f"{next_speaker_name}."
        )

    def process_response(self, content: str, entity: Entity,
                         discussion: Discussion) -> ProcessedResponse:
        kept = record_ratings(discussion.method_state, entity,
                              extract_ratings(content))
        if not kept:
            logger.warning("Could not extract claim ratings from %s's "
                           "response", entity.name)
        missing = [n["label"] for n in claims(discussion.method_state)
                   if n["label"] not in kept]
        if missing and content.strip():
            content += ("\n\n*Not recorded: no usable rating for "
                        f"{', '.join(missing)}.*")
        return self._display(content, kept)

    def get_output_tool(self, entity: Entity,
                        discussion: Discussion) -> OutputToolSpec:
        return OutputToolSpec(
            name="submit_claim_ratings",
            description=("Rate how well every claim holds up on the map:\n"
                         f"{format_map(discussion.method_state)}"),
            parameters=RATINGS_TOOL_PARAMETERS,
        )

    def resolve_input_schema(self, spec: OutputToolSpec, entity: Entity,
                             discussion: Discussion) -> dict:
        """Name every claim, so the human form shows one field for each."""
        properties = spec.parameters["properties"]
        ratings = properties["ratings"]
        nodes = claims(discussion.method_state)
        return {**spec.parameters, "properties": {**properties, "ratings": {
            "type": "object",
            "description": ratings["description"],
            "properties": {
                n["label"]: {**ratings["additionalProperties"],
                             "description": n["text"]} for n in nodes},
            "required": [n["label"] for n in nodes],
        }}}

    def validate_output(self, payload: dict, entity: Entity,
                        discussion: Discussion) -> str:
        return validate_ratings_payload(discussion.method_state, payload)

    def validate_partial_output(self, payload: dict, entity: Entity,
                                discussion: Discussion) -> str:
        return validate_ratings_payload(discussion.method_state, payload,
                                        partial=True)

    def process_structured_response(self, payload: dict, entity: Entity,
                                    discussion: Discussion) -> ProcessedResponse:
        return self._display(payload["reasoning"], record_ratings(
            discussion.method_state, entity, payload["ratings"]))

    @staticmethod
    def _display(text: str, kept: dict[str, int]) -> ProcessedResponse:
        """Show the ratings that were recorded after *text*."""
        listing = "\n".join(f"- **{label}**: {value}/{RATING_MAX}"
                            for label, value in kept.items())
        return ProcessedResponse(
            display_content="\n\n".join(filter(None, [text, listing])))

    def get_transition_message(self, discussion: Discussion) -> str:
        return (f"{super().get_transition_message(discussion)}\n\n"
                f"{format_map(discussion.method_state)}")

    def get_method_complete_message(self, discussion: Discussion) -> str:
        return ("**The argument map is complete.**\n\n"
                f"{format_map(discussion.method_state)}")
