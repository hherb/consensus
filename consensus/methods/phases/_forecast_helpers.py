"""Shared helpers for the Superforecasting phase handlers.

Constants, the ``submit_forecast`` schema, validation, recording, free-text
extraction, and the two calculations the method rests on: pooling the panel's
probabilities and scoring each participant's past accuracy.  Every number is
computed here, never by a model.

Design: docs/superpowers/specs/2027-01-01-superforecasting-design.md
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import TYPE_CHECKING, Iterable, Optional

from ..parsing import coerce_str, extract_json_block

if TYPE_CHECKING:
    from ...models import Entity

logger = logging.getLogger(__name__)

#: Registered name of the method these helpers serve.  Shared so the
#: resolution path can refuse a discussion that records no forecasts.
FORECAST_METHOD = "superforecasting"

#: Values of ``discussions.outcome`` (migration 021).
OUTCOME_UNRESOLVED = "unresolved"
OUTCOME_YES = "yes"
OUTCOME_NO = "no"
#: The outcomes a question can be resolved to.
FORECAST_OUTCOMES: tuple[str, ...] = (OUTCOME_YES, OUTCOME_NO)

#: Bounds of a submitted probability.
PROBABILITY_MIN = 0.0
PROBABILITY_MAX = 1.0

#: A forecast of 0 or 1 has infinite log-odds, so it is pulled this far
#: from the edge before pooling.  Small enough to keep near-certainty
#: decisive, large enough to keep the pool finite.
PROBABILITY_CLAMP = 0.01

#: Brier score of a chance-level forecaster (p = 0.5), and so the score
#: assumed for a participant with no resolved question yet.
BASELINE_BRIER = 0.25

#: No participant's weight falls below this: a zero weight would drop them
#: from the pool without saying so.
WEIGHT_FLOOR = 0.1

#: JSON Schema for the submit_forecast output tool (issue #23).
FORECAST_TOOL_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "probability": {
            "type": "number",
            "minimum": PROBABILITY_MIN,
            "maximum": PROBABILITY_MAX,
            "description": ("Your probability that the answer to the "
                            "question is yes, from 0.0 to 1.0."),
        },
        "reasoning": {
            "type": "string",
            "description": ("Your reasoning: the base rate you started "
                            "from, what moved you away from it, and what "
                            "would change your mind."),
        },
    },
    "required": ["probability", "reasoning"],
}

#: Free-text fallback: a probability named as a decimal, then any
#: percentage.  Used only when no JSON payload could be read.
#: Lazy on the words between, so "the probability is .1" reads 0.1: a
#: greedy run swallows the decimal point and leaves 1.
_DECIMAL_RE = re.compile(
    r"probability[^\d\n]{0,20}?(\d*\.?\d+)", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d*\.?\d+)\s*%")


def validate_forecast_payload(payload: dict) -> str:
    """Return '' if a submit_forecast payload is usable, else an error."""
    try:
        probability = float(payload.get("probability"))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return "'probability' must be a number from 0.0 to 1.0."
    if not math.isfinite(probability):
        return "'probability' must be a finite number from 0.0 to 1.0."
    if not PROBABILITY_MIN <= probability <= PROBABILITY_MAX:
        return ("'probability' must be between 0.0 and 1.0 (it is a "
                "probability, not a percentage).")
    if not coerce_str(payload, "reasoning"):
        return "'reasoning' must contain your reasoning for this forecast."
    return ""


def record_forecast(state: dict, entity: "Entity", round_num: int,
                    probability: float) -> None:
    """Append one forecast to ``method_state['forecasts']``."""
    state.setdefault("forecasts", []).append({
        "round": round_num,
        "entity_id": entity.id,
        "entity_name": entity.name,
        "probability": probability,
    })


def final_forecasts(state: dict) -> list[dict]:
    """Each participant's latest forecast, in the order they first spoke."""
    latest: dict[int, dict] = {}
    for entry in state.get("forecasts", []):
        held = latest.get(entry["entity_id"])
        if held is None or entry["round"] >= held["round"]:
            latest[entry["entity_id"]] = entry
    return list(latest.values())


def extract_forecast(content: str) -> dict:
    """Parse a forecast out of free text; ``{}`` when there is none.

    A number is read out of prose **only when the text names one**.  Taking
    the first of several would usually record the base rate the participant
    reasoned from ("Base rates suggest 20%, I put it at 65%") or the
    forecast they are arguing against, and that number would then be pooled
    and scored as theirs.  Recording nothing is visible — the turn carries
    no forecast bar and says so — where a plausible wrong number is not.
    """
    data = extract_json_block(content)
    if isinstance(data, dict) and "probability" in data:
        try:
            probability = float(data["probability"])
        except (TypeError, ValueError, OverflowError):
            probability = math.nan
        if (math.isfinite(probability)
                and PROBABILITY_MIN <= probability <= PROBABILITY_MAX):
            return {**data, "probability": probability}
    # Divided, never multiplied by 0.01: 70 * 0.01 is 0.7000000000000001,
    # and that reaches the transcript and the pooling as the forecast.
    for pattern, divisor in ((_DECIMAL_RE, 1.0), (_PERCENT_RE, 100.0)):
        found: set[float] = set()
        for match in pattern.finditer(content):
            try:
                probability = float(match.group(1)) / divisor
            except (ValueError, OverflowError):
                continue
            if PROBABILITY_MIN <= probability <= PROBABILITY_MAX:
                found.add(probability)
        if len(found) == 1:
            probability = found.pop()
            logger.info("Extracted forecast %.2f from free text", probability)
            return {"probability": probability}
        if found:
            logger.info("Not recording a forecast: the text names %d "
                        "different probabilities", len(found))
            return {}
    return {}


def brier_score(probability: float, outcome: str) -> float:
    """Squared error of one forecast against what happened."""
    actual = 1.0 if outcome == OUTCOME_YES else 0.0
    return (probability - actual) ** 2


def build_track_record(rows: Iterable[dict],
                       entity_ids: Iterable[int]) -> dict[str, dict]:
    """Score each participant over the resolved discussions in *rows*.

    Args:
        rows: Discussion rows carrying ``method_state`` (JSON) and
            ``outcome``; anything unresolved or unreadable is skipped, so
            one damaged row cannot stop a discussion from starting.
        entity_ids: The participants to score.

    Returns:
        ``{str(entity_id): {"weight", "brier", "resolved"}}`` — the
        ``method_state["track_record"]`` entry.  Keys are strings because
        ``method_state`` round-trips through JSON, which has no integer
        keys.  ``brier`` is ``None`` for a participant with no resolved
        question, who is weighted as a chance-level forecaster.
    """
    totals: dict[int, list[float]] = {}
    for row in rows:
        if row.get("outcome") not in FORECAST_OUTCOMES:
            continue
        try:
            state = json.loads(row.get("method_state") or "{}")
        except (json.JSONDecodeError, TypeError):
            logger.warning("Skipping a forecast record whose method_state "
                           "could not be read")
            continue
        if not isinstance(state, dict):
            continue
        for entry in final_forecasts(state):
            try:
                score = brier_score(float(entry["probability"]),
                                    row["outcome"])
            except (KeyError, TypeError, ValueError):
                continue
            tally = totals.setdefault(entry["entity_id"], [0.0, 0.0])
            tally[0] += score
            tally[1] += 1

    record: dict[str, dict] = {}
    for entity_id in entity_ids:
        tally = totals.get(entity_id)
        if not tally or not tally[1]:
            record[str(entity_id)] = {
                "weight": 1.0 - BASELINE_BRIER, "brier": None, "resolved": 0}
            continue
        mean_brier = tally[0] / tally[1]
        record[str(entity_id)] = {
            "weight": max(WEIGHT_FLOOR, 1.0 - mean_brier),
            "brier": mean_brier,
            "resolved": int(tally[1]),
        }
    return record


def forecast_weight(state: dict, entity_id: int) -> float:
    """Weight of one participant, defaulting to chance level."""
    entry = state.get("track_record", {}).get(str(entity_id))
    if not isinstance(entry, dict):
        return 1.0 - BASELINE_BRIER
    try:
        weight = float(entry.get("weight"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1.0 - BASELINE_BRIER
    return weight if math.isfinite(weight) and weight > 0 else WEIGHT_FLOOR


def pooled_probability(state: dict) -> Optional[float]:
    """Pool the latest forecasts: weighted mean of their log-odds.

    The geometric mean of the odds, the standard for pooling
    probabilities — it keeps a confident minority visible where an
    arithmetic mean would average it away.  ``None`` when nobody has
    forecast yet.
    """
    entries = final_forecasts(state)
    if not entries:
        return None
    total_weight = 0.0
    total_logit = 0.0
    for entry in entries:
        probability = min(max(float(entry["probability"]), PROBABILITY_CLAMP),
                          PROBABILITY_MAX - PROBABILITY_CLAMP)
        weight = forecast_weight(state, entry["entity_id"])
        total_logit += weight * math.log(probability / (1.0 - probability))
        total_weight += weight
    if total_weight <= 0:
        return None
    return 1.0 / (1.0 + math.exp(-total_logit / total_weight))


def format_percent(probability: float) -> str:
    """Render a probability as a whole percentage."""
    return f"{probability * 100:.0f}%"


def format_forecast_summary(state: dict) -> str:
    """Render the pooled probability and every forecast behind it."""
    entries = final_forecasts(state)
    pooled = pooled_probability(state)
    if pooled is None:
        return "No forecasts have been submitted yet."
    lines = [f"**Pooled probability: {format_percent(pooled)}** "
             "(weighted by track record)", ""]
    for entry in entries:
        record = state.get("track_record", {}).get(
            str(entry["entity_id"]), {})
        brier = record.get("brier")
        resolved = record.get("resolved", 0)
        history = (f"Brier {brier:.2f} over {resolved} resolved"
                   if isinstance(brier, (int, float)) and resolved
                   else "no resolved questions yet")
        lines.append(
            f"- **{entry['entity_name']}**: "
            f"{format_percent(entry['probability'])} — weight "
            f"{forecast_weight(state, entry['entity_id']):.2f} ({history})")
    return "\n".join(lines)


def format_forecast_bar(probability: float) -> str:
    """Return the display footer appended to a forecast message."""
    return f"\n\n---\n**Forecast:** {format_percent(probability)}"
