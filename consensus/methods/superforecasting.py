"""Superforecasting — independent probabilities, pooled by track record.

Tetlock's tournaments rather than a consensus narrative: each participant
gives their own probability that the answer to a yes/no question is yes, sees
the pooled number and everyone's reasoning, and revises once.  The platform
pools the forecasts as a weighted mean of their log-odds, weighting each
participant by their Brier score on questions that have since been resolved.

Phases:
  1. FORECAST — independent probability with reasoning
  2. UPDATE   — one revision, with the pooled probability in view

Design: docs/superpowers/specs/2027-01-01-superforecasting-design.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..models import MessageRole
from .base import DiscussionMethod
from .phase_types import UNFILTERED_THROUGH_KEY
from .phases._forecast_helpers import (
    FORECAST_METHOD,
    build_track_record,
    final_forecasts,
    format_forecast_summary,
)
from .phases.forecast import ForecastHandler, UpdateForecastHandler

if TYPE_CHECKING:
    from ..database import Database
    from ..models import Discussion


class Superforecasting(DiscussionMethod):
    """Superforecasting — calibrated probabilities, weighted by accuracy."""

    name = FORECAST_METHOD
    display_name = "Superforecasting"
    description = (
        "Independent probabilistic forecasting.  Each participant gives "
        "their own probability that the answer is yes, then revises once "
        "after seeing the pooled forecast and everyone's reasoning.  The "
        "platform pools the probabilities and weights each participant by "
        "their accuracy on questions you have since resolved, so the answer "
        "is a calibrated probability rather than an agreed narrative.  Best "
        "for empirical yes/no questions that reality will settle."
    )
    phase_handlers = (
        ForecastHandler(),
        UpdateForecastHandler(),
    )
    assumes_independent_panel = True

    def init_db_state(self, db: "Database",
                      discussion: "Discussion") -> dict:
        """Look up each participant's track record at discussion start.

        Stored in ``method_state`` so the weights a reload or the
        conclusion shows are the ones the pooling actually used.  Also marks
        where the blind round begins: what the participants said at Triage
        intake is evidence, and the other forecasters may see it (#211).
        """
        entity_ids = (discussion.base_turn_order
                      or [e.id for e in discussion.entities])
        return {
            "track_record": build_track_record(
                db.get_resolved_forecast_rows(self.name), entity_ids),
            UNFILTERED_THROUGH_KEY: max(
                (m["id"] for m in db.get_messages(discussion.id)), default=0),
        }

    def get_conclusion_prompt(self, discussion: "Discussion") -> str:
        state = discussion.method_state
        if not final_forecasts(state):
            return (
                "The Superforecasting session ended before anyone submitted "
                "a forecast.  Say so plainly, suggest how the topic could be "
                "put as a yes/no question that a probability can answer, and "
                "stop there.  Do NOT invent forecasts or a probability."
            )
        disclosure = self.panel_composition_disclosure(discussion)
        if state.get("current_phase") == ForecastHandler.phase.name:
            # Still the blind round: the moderator's own context hides the
            # forecasts, and it would otherwise have to invent their reasoning.
            turns = "\n\n".join(
                f"[{m.entity_name}]: {m.content}" for m in discussion.messages
                if m.role == MessageRole.PARTICIPANT)
            opening = (
                "The session was concluded before the update round: these "
                "forecasts are independent, nobody has revised theirs, and "
                "not everyone may have given one.\n\n"
                f"What the participants wrote:\n\n{turns}")
            reasoning = (
                "3. **Reasoning behind the forecasts** — The arguments the "
                "participants gave.  Nobody has answered them yet, so do NOT "
                "describe anyone as persuaded\n")
        else:
            opening = "The forecasting rounds are complete."
            reasoning = (
                "3. **Reasoning that moved the panel** — Which arguments "
                "changed forecasts in the update round, and which did not\n")
        body = (
            f"{opening}\n\n"
            f"{format_forecast_summary(state)}\n\n"
            "The pooled probability and the weights were computed by the "
            "platform — a weighted mean of the log-odds, with each weight "
            "taken from that participant's accuracy on resolved questions.  "
            "Do not recompute or alter them, and do not treat the pooled "
            "number as a vote count.\n\n"
            "Provide a synthesis:\n"
            "1. **Answer** — The pooled probability, stated as the answer, "
            "with what it does and does not claim\n"
            "2. **Where the panel agrees and disagrees** — The spread of the "
            "final forecasts and what drives it\n"
            f"{reasoning}"
            "4. **What would settle it** — The evidence that would move the "
            "probability most, and in which direction\n"
            "5. **Calibration note** — How much weight the reader should "
            "put on this panel, given the track records above\n\n"
            "Refer to participants by name and cite their actual numbers."
        )
        return f"{disclosure}\n\n{body}" if disclosure else body
