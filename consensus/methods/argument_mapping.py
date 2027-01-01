"""Argument Mapping — a shared map of claims, reasons and objections.

Makes the structure of a discussion explicit, Kialo / Argdown style: which
claims answer the question, what speaks for and against each, and which
objections nobody has answered.

Phases:
  1. CLAIMS — Everyone states claims, each with its strongest reason
  2. ARGUE  — Reasons, objections and rebuttals on labelled items
  3. RATE   — Everyone rates how well each claim holds up

The map, its open objections and the mean ratings are computed in code
(design: docs/superpowers/specs/2026-12-31-argument-mapping-design.md).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import DiscussionMethod
from .phases._argument_analysis import (
    claims,
    format_map,
    mean_ratings,
    unanswered,
)
from .phases.argue import ArgueHandler
from .phases.rate_claims import RateClaimsHandler
from .phases.state_claims import StateClaimsHandler

if TYPE_CHECKING:
    from ..models import Discussion


class ArgumentMapping(DiscussionMethod):
    """Argument Mapping — claims, reasons, objections, rebuttals."""

    name = "argument_mapping"
    display_name = "Argument Mapping"
    description = (
        "Builds a shared map of the arguments.  Participants state claims "
        "that answer the topic, then attach reasons, objections and "
        "rebuttals to labelled items, and finally rate how well each claim "
        "holds up.  The platform draws the map as an outline and marks the "
        "objections nobody has answered.  Best for contested questions "
        "with many arguments, where the structure of the case matters more "
        "than a quick verdict."
    )
    phase_handlers = (
        StateClaimsHandler(),
        ArgueHandler(),
        RateClaimsHandler(),
    )

    def get_conclusion_prompt(self, discussion: Discussion) -> str:
        state = discussion.method_state
        if not claims(state):
            return (
                "The Argument Mapping session ended before anyone put a "
                "claim on the map.  Say so plainly, suggest how the topic "
                "could be put as a question that claims can answer, and "
                "stop there.  Do NOT invent claims, arguments or ratings."
            )
        ratings = (
            "The number after a claim is its mean rating, and from how many "
            "participants." if mean_ratings(state) else
            "Nobody rated the claims, so give no ranking of them.")
        return (
            "The argument map as it stands:\n\n"
            f"{format_map(state)}\n\n"
            "Unanswered objections: "
            f"{', '.join(unanswered(state)) or 'none'}.\n\n"
            "The structure, the tags and the numbers were computed from the "
            "participants' turns: do not alter them.  [open objection] and "
            "[unanswered] say only that nobody answered an objection, not "
            f"that it is right.  {ratings}\n\n"
            "Provide a synthesis that refers to items by label:\n"
            "1. **Answer** — What the map supports as the answer to the "
            "topic, and how firmly\n"
            "2. **Case for and against** — For each claim, the arguments "
            "that carry it and the ones that damage it\n"
            "3. **Open objections** — The unanswered objections listed above, "
            "no others, and what would settle them\n"
            "4. **Gaps** — Claims nobody challenged, and arguments the map "
            "lacks\n"
            "5. **Next steps**"
        )
