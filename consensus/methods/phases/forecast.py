"""Forecast phase handlers for Superforecasting.

Both phases collect the same thing — one probability with its reasoning,
through the forced ``submit_forecast`` tool (issue #23) — and differ only in
what the participant sees and which round the forecast is recorded against.
``ForecastHandler`` opens blind; ``UpdateForecastHandler`` shows the pooled
number and everyone's reasoning, then takes one revision.

Design: docs/superpowers/specs/2027-01-01-superforecasting-design.md
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

from ...context_strategies import CONDENSED_TURN_PREFIX
from ..base import OutputToolSpec, Phase, ProcessedResponse
from ..phase_handler import PhaseHandler
from ._forecast_helpers import (
    FORECAST_LABEL,
    FORECAST_TOOL_PARAMETERS,
    extract_forecast,
    format_forecast_bar,
    format_forecast_summary,
    record_forecast,
    validate_forecast_payload,
)

if TYPE_CHECKING:
    from ...models import Discussion, Entity

logger = logging.getLogger(__name__)

#: Appended to a free-text turn that named no single probability.
NO_FORECAST_NOTE = (
    "\n\n---\n*No forecast recorded: state one probability, as a decimal "
    "(0.35) or a percentage (35%), and no other number.*")

#: Rounds recorded against each phase, so a revision never overwrites the
#: forecast it revises: ``final_forecasts`` keeps the highest round.
FORECAST_ROUND = 0
UPDATE_ROUND = 1


class _ForecastPhase(PhaseHandler):
    """Shared behaviour of both forecasting phases."""

    requires_structured_output = True
    #: Round the forecasts of this phase are recorded against.
    forecast_round: ClassVar[int]

    def get_output_tool(self, entity: Entity,
                        discussion: Discussion) -> OutputToolSpec:
        return OutputToolSpec(
            name="submit_forecast",
            description=("Submit your probability that the answer to the "
                         "question is yes, with your reasoning."),
            parameters=FORECAST_TOOL_PARAMETERS,
        )

    def validate_output(self, payload: dict, entity: Entity,
                        discussion: Discussion) -> str:
        return validate_forecast_payload(payload)

    def process_structured_response(self, payload: dict, entity: Entity,
                                    discussion: Discussion) -> ProcessedResponse:
        probability = float(payload["probability"])
        record_forecast(discussion.method_state, entity,
                        self.forecast_round, probability)
        return ProcessedResponse(
            display_content=str(payload["reasoning"]).strip()
            + format_forecast_bar(probability))

    def process_response(self, content: str, entity: Entity,
                         discussion: Discussion) -> ProcessedResponse:
        """Free-text fallback: read the probability out of the prose."""
        forecast = extract_forecast(content)
        if not forecast:
            # Never silently: a turn with no forecast is absent from the
            # pool, and the participant has to know to restate it.
            logger.warning("Could not extract a forecast from %s's response",
                           entity.name)
            # A blank turn stays blank: the flow then says why it is.
            return ProcessedResponse(
                display_content=(content + NO_FORECAST_NOTE
                                 if content.strip() else content))
        probability = forecast["probability"]
        record_forecast(discussion.method_state, entity,
                        self.forecast_round, probability)
        return ProcessedResponse(
            display_content=content + format_forecast_bar(probability))

    def should_advance(self, discussion: Discussion) -> bool:
        return discussion.method_state.get("phase_round", 1) > 1

    def _briefing(self, entity: Entity, discussion: Discussion) -> str:
        """The opening lines every forecasting prompt shares."""
        return (
            f"You are {entity.name}, forecasting in a Superforecasting "
            "exercise.\n"
            f"Question: {discussion.topic}\n\n"
        )


class ForecastHandler(_ForecastPhase):
    """Phase 1: an independent probability, before seeing anyone else's."""

    phase = Phase(
        name="forecast",
        display_name="Independent Forecasts",
        description=("Each participant gives their own probability that the "
                     "answer is yes, with the reasoning behind it."),
        rounds=1,
    )
    forecast_round = FORECAST_ROUND

    def init_state(self, discussion: Discussion) -> dict:
        return {"forecasts": [], "track_record": {}}

    def get_system_prompt(self, entity: Entity,
                          discussion: Discussion) -> str:
        return self._briefing(entity, discussion) + (
            "INDEPENDENT FORECAST\n\n"
            "Treat the question as a yes/no question and give the "
            "probability that the answer turns out to be yes.  Work as a "
            "superforecaster does:\n"
            "1. Start from a base rate — how often does this kind of thing "
            "happen?\n"
            "2. Break the question into the parts that have to go right\n"
            "3. Adjust the base rate for what is specific to this case, in "
            "small steps rather than one leap\n"
            "4. Say what evidence would move you, and in which direction\n\n"
            "Avoid 0 and 1, and do not round to a comfortable number: 0.37 "
            "is a better answer than 'about a third' if that is what your "
            "reasoning gives.  Do not anchor on anyone else — this forecast "
            "is your own.\n\n"
            "Submit it by calling the submit_forecast tool."
        )

    def get_turn_prompt(self, entity: Entity,
                        discussion: Discussion) -> str:
        return (
            f"It is your turn, {entity.name}.  Give your own probability by "
            "calling the submit_forecast tool, with your base rate and "
            "adjustments in the 'reasoning' field."
        )

    def get_summary_prompt(self, discussion: Discussion,
                           speaker_name: str,
                           next_speaker_name: str) -> str:
        return (
            f"{speaker_name} has submitted a forecast.  Do not comment on "
            "the number or argue with it — the forecasts are independent "
            f"until everyone has given one.  Simply invite "
            f"{next_speaker_name} to give their own forecast."
        )

    def filter_context_message(self, entity_name: str, content: str,
                               role: str,
                               discussion: Discussion, *,
                               current_entity_id: int | None = None) -> str:
        """Hide the others' forecast turns: this round is blind.

        Anonymising them, as Delphi does, would not do: here the number
        *is* the anchor, and the Brier scores that weight later panels are
        only worth having if the forecasts behind them were independent.
        A turn is known by ``FORECAST_LABEL`` or ``NO_FORECAST_NOTE``; a
        moderator who also takes turns forecasts like anyone else.  The
        "summary" context strategy's stand-in for an older turn is hidden
        whatever it condenses: it has no id, so it cannot be told apart.

        Everything else stays (#214, repo owner's call, 2027-01-02): the
        moderator's messages, and what a participant says that is nobody's
        turn — news given to continue a concluded question, or sent while it
        is paused.  That is evidence, and a number volunteered there is
        visible.  A moderator that quotes a forecast can still leak one, as
        in Delphi.  Its summary prompt tells it not to, but the Final
        Synthesis of a question concluded in this round cites every number
        and stays in view when the question is continued (#217).  The
        speaker's own earlier turns (``role == "assistant"``) stay too, and
        messages from before the method began skip this filter
        (``UNFILTERED_THROUGH_KEY``, #211) unless they were condensed.
        """
        is_turn = any(mark in content for mark in (
            FORECAST_LABEL, NO_FORECAST_NOTE, CONDENSED_TURN_PREFIX))
        return "" if is_turn and role != "assistant" else content


class UpdateForecastHandler(_ForecastPhase):
    """Phase 2: one revision, with the pooled forecast in view."""

    phase = Phase(
        name="update",
        display_name="Update Round",
        description=("With the pooled probability and everyone's reasoning "
                     "in view, each participant revises their forecast once."),
        rounds=1,
    )
    forecast_round = UPDATE_ROUND

    def get_system_prompt(self, entity: Entity,
                          discussion: Discussion) -> str:
        return self._briefing(entity, discussion) + (
            "UPDATE ROUND\n\n"
            "Where the panel stands:\n"
            f"{format_forecast_summary(discussion.method_state)}\n\n"
            "The pooled probability is a weighted average of the log-odds, "
            "computed by the platform; the weights come from each "
            "participant's accuracy on questions that have since been "
            "resolved.\n\n"
            "Revise your own forecast by calling the submit_forecast tool.  "
            "In the 'reasoning' field:\n"
            "1. Whose argument, if any, changed your mind, and by how much\n"
            "2. What you still believe that the panel does not\n"
            "3. Where you think the pooled number is wrong\n\n"
            "Moving toward the pool is not the goal — accuracy is.  Repeat "
            "your earlier probability if nothing you heard warrants a change."
        )

    def get_turn_prompt(self, entity: Entity,
                        discussion: Discussion) -> str:
        return (
            f"{entity.name}, give your revised probability by calling the "
            "submit_forecast tool, and say in the 'reasoning' field what did "
            "or did not move you."
        )

    def get_summary_prompt(self, discussion: Discussion,
                           speaker_name: str,
                           next_speaker_name: str) -> str:
        return (
            f"{speaker_name} has revised their forecast.  In one sentence, "
            "note whether they moved toward the panel or held their ground "
            f"and why.  Next: {next_speaker_name}."
        )

    def get_transition_message(self, discussion: Discussion) -> str:
        return (
            f"**Phase: {self.phase.display_name}**\n\n"
            "Every independent forecast is in.\n\n"
            f"{format_forecast_summary(discussion.method_state)}\n\n"
            "Each participant now revises once, with the panel's reasoning "
            "in view."
        )

    def get_method_complete_message(self, discussion: Discussion) -> str:
        return ("**The forecasting rounds are complete.**\n\n"
                f"{format_forecast_summary(discussion.method_state)}")
