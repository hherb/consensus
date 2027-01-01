"""Shared helpers for the Argument Mapping phase handlers.

Constants, JSON Schemas, payload validators, recording and free-text
extraction.  The map lives in ``method_state["argument_nodes"]``: a flat
list of nodes, each naming its one parent, so it is a forest with the
claims as roots.  What code reads off the map — which objections stand, the
mean ratings, the outline — lives in ``_argument_analysis.py``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..parsing import (
    extract_json_payload,
    parse_numbered_list,
    word_overlap_similar,
)
from ._argument_analysis import (
    CLAIM,
    OBJECTION,
    RATING_MAX,
    RATING_MIN,
    REASON,
    REBUTTAL,
    claims,
)

if TYPE_CHECKING:
    from ...models import Entity

#: Most claims one participant may submit per turn.
MAX_CLAIMS_PER_TURN = 3
#: Most reasons, objections and rebuttals one participant may add per turn.
MAX_MOVES_PER_TURN = 4
#: Give up after this many rounds without a single claim.
MAX_CLAIM_ROUNDS = 3
#: Arguing ends after this many rounds, even if the map still grows.
MAX_ARGUE_ROUNDS = 3
#: Shortest text that counts as a claim or an argument.
MIN_TEXT_LENGTH = 10
#: Word overlap above which two texts say the same thing.
SIMILARITY_THRESHOLD = 0.7

SUPPORTS = "supports"
OPPOSES = "opposes"

_LABEL_PREFIX = {CLAIM: "C", REASON: "R", OBJECTION: "O", REBUTTAL: "B"}
_VERB = {REASON: "supports", OBJECTION: "objects to", REBUTTAL: "rebuts"}

#: A free-text move: "opposes C1: ...".  Tolerates a bullet or number, bold,
#: and the author's name after the label, as the outline shows it.
_MOVE_LINE_RE = re.compile(
    r"^[^\w\n]*(?:\d+[.)][^\w\n]*)?"
    r"(supports|opposes)[^\w\n]+([CROB]\d+)"
    r"[^\w\n(:\-–—]*(?:\([^)\n]*\)[^\w\n:\-–—]*)?"
    r"[:\-–—](?:\*+(?=\s))?[^\S\n]*(.+)$",
    re.IGNORECASE | re.MULTILINE)

#: JSON Schema for the submit_claims output tool (issue #23 pattern).
CLAIMS_TOOL_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array", "minItems": 1, "maxItems": MAX_CLAIMS_PER_TURN,
            "items": {
                "type": "object",
                "properties": {
                    "claim": {
                        "type": "string",
                        "description": ("One self-contained statement that "
                                        "answers the topic."),
                    },
                    "reason": {
                        "type": "string",
                        "description": "The strongest reason for the claim.",
                    },
                },
                "required": ["claim", "reason"],
            },
        },
        "reasoning": {
            "type": "string",
            "description": "Why these are the claims worth arguing about.",
        },
    },
    "required": ["claims", "reasoning"],
}

#: JSON Schema for the submit_moves output tool.  ``moves`` is optional:
#: having nothing to add is a valid turn, and ends the phase once a whole
#: round adds nothing.
MOVES_TOOL_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "moves": {
            "type": "array", "maxItems": MAX_MOVES_PER_TURN,
            "description": ("The arguments you add to the map.  Leave it "
                            "out if you have nothing new."),
            "items": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": ("Label of the item you respond to, "
                                        "e.g. C1, R2, O1 or B1."),
                    },
                    "stance": {
                        "type": "string", "enum": [SUPPORTS, OPPOSES],
                        "description": ("Whether your argument speaks for "
                                        "or against that item."),
                    },
                    "text": {
                        "type": "string",
                        "description": "One argument, complete in itself.",
                    },
                },
                "required": ["target", "stance", "text"],
            },
        },
        "reasoning": {
            "type": "string",
            "description": ("What these arguments change about the map, or "
                            "why you have nothing to add."),
        },
    },
    "required": ["reasoning"],
}

#: JSON Schema for the submit_claim_ratings output tool.  Claim labels are
#: only known at runtime; the handler's ``resolve_input_schema`` names them.
RATINGS_TOOL_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "ratings": {
            "type": "object",
            "description": ("Map of each claim label (C1, C2, ...) to how "
                            "well the claim holds up on the map: "
                            f"{RATING_MIN} (not at all) to {RATING_MAX} "
                            "(very well)."),
            "additionalProperties": {
                "type": "integer",
                "minimum": RATING_MIN, "maximum": RATING_MAX,
            },
        },
        "reasoning": {
            "type": "string",
            "description": ("Which arguments decided your highest and your "
                            "lowest rating."),
        },
    },
    "required": ["ratings", "reasoning"],
}


def _clean(value: object) -> str:
    """Return *value* as one line without a trailing period; '' if no text."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).rstrip(".")


def _is_rating(value: object) -> bool:
    """True for a whole number within the rating bounds (never a bool)."""
    return (isinstance(value, int) and not isinstance(value, bool)
            and RATING_MIN <= value <= RATING_MAX)


def _reasoning_error(payload: dict) -> str:
    """Return '' if the payload's ``reasoning`` holds text, else an error."""
    return "" if _clean(payload.get("reasoning")) else (
        "'reasoning' must not be empty.")


# ----------------------------------------------------------------------
# Validation (forced tool call and human form)
# ----------------------------------------------------------------------

def validate_claims_payload(payload: dict) -> str:
    """Return '' if a submit_claims payload is usable, else an error."""
    items = payload.get("claims")
    if not isinstance(items, list) or not items:
        return "'claims' must be a non-empty array of {claim, reason}."
    if len(items) > MAX_CLAIMS_PER_TURN:
        return f"Submit at most {MAX_CLAIMS_PER_TURN} claims."
    for item in items:
        for key in ("claim", "reason"):
            text = item.get(key) if isinstance(item, dict) else None
            if len(_clean(text)) < MIN_TEXT_LENGTH:
                return (f"Each '{key}' must be a full statement of at least "
                        f"{MIN_TEXT_LENGTH} characters (got: {text!r}).")
    return _reasoning_error(payload)


def _move_error(state: dict, move: object) -> str:
    """Return '' if one move can go on the map, else what is wrong."""
    if not isinstance(move, dict):
        return "a move must be an object with target, stance and text"
    labels = [n["label"] for n in state["argument_nodes"]]
    if move.get("target") not in labels:
        return (f"there is no item {move.get('target')!r} on the map; "
                f"valid labels: {', '.join(labels)}")
    if move.get("stance") not in (SUPPORTS, OPPOSES):
        return f"'stance' must be '{SUPPORTS}' or '{OPPOSES}'"
    if len(_clean(move.get("text"))) < MIN_TEXT_LENGTH:
        return (f"'text' must be a full argument of at least "
                f"{MIN_TEXT_LENGTH} characters (got: {move.get('text')!r})")
    return ""


def validate_moves_payload(state: dict, payload: dict) -> str:
    """Return '' if a submit_moves payload is usable, else an error."""
    moves = payload.get("moves")
    if moves is None:
        stray = sorted(payload.keys() - {"moves", "reasoning"})
        if stray:
            return ("Put your arguments in 'moves', an array of {target, "
                    f"stance, text}}, not in {', '.join(stray)}.")
        moves = []
    if not isinstance(moves, list):
        return "'moves' must be an array of {target, stance, text}."
    if len(moves) > MAX_MOVES_PER_TURN:
        return f"Submit at most {MAX_MOVES_PER_TURN} moves."
    for number, move in enumerate(moves, 1):
        error = _move_error(state, move)
        if error:
            return f"Move {number}: {error}."
    return _reasoning_error(payload)


def validate_ratings_payload(state: dict, payload: dict,
                             partial: bool = False) -> str:
    """Return '' if a payload rates every claim and nothing else.

    With *partial*, claims may be left unrated.
    """
    ratings = payload.get("ratings")
    labels = [n["label"] for n in claims(state)]
    missing = ([] if partial or not isinstance(ratings, dict)
               else [label for label in labels if label not in ratings])
    if (not isinstance(ratings, dict) or set(ratings) - set(labels)
            or missing):
        return ("'ratings' must rate every claim and nothing else: "
                f"{', '.join(labels)}."
                + (f" Missing: {', '.join(missing)}." if missing else ""))
    for label, value in ratings.items():
        if not _is_rating(value):
            return (f"The rating for {label} must be a whole number from "
                    f"{RATING_MIN} to {RATING_MAX} (got: {value!r}).")
    return _reasoning_error(payload)


# ----------------------------------------------------------------------
# Recording (shared by the structured and the free-text path)
# ----------------------------------------------------------------------

def _repeated(state: dict, kind: str, parent: str, text: str) -> str:
    """Label of the node under *parent* that already says *text*, or ''.

    Similar words repeat an argument only when both take the same side, since
    one "not" turns it around.  A claim has no side to compare, so it takes
    the very same words, which always repeat an item.
    """
    return next((n["label"] for n in state["argument_nodes"]
                 if n["parent"] == parent
                 and (n["text"].casefold() == text.casefold()
                      or n["kind"] == kind != CLAIM and word_overlap_similar(
                          text, n["text"], threshold=SIMILARITY_THRESHOLD))),
                "")


def _add_node(state: dict, entity: Entity, kind: str, parent: str,
              text: str) -> dict:
    """Append a node with the next free label of its kind."""
    nodes = state["argument_nodes"]
    number = sum(n["kind"] == kind for n in nodes) + 1
    node = {
        "label": f"{_LABEL_PREFIX[kind]}{number}",
        "kind": kind,
        "parent": parent,
        "text": text,
        "entity_id": entity.id,
        "entity_name": entity.name,
        "phase": state.get("current_phase", ""),
        "round": state.get("phase_round", 1),
    }
    nodes.append(node)
    return node


def _surplus_note(items: list, limit: int) -> list[str]:
    """A note when *items* is longer than one turn may add."""
    return ([f"only the first {limit} count per turn"]
            if len(items) > limit else [])


def record_claims(state: dict, entity: Entity,
                  items: list) -> tuple[list[dict], list[str]]:
    """Add claims, each with its reason, to the map.

    A claim that repeats one on the map is not added again; its reason goes
    under the existing claim.  A free-text item may be the bare claim.

    Returns:
        The nodes added, and notes on what was not.
    """
    accepted: list[dict] = []
    notes: list[str] = []
    for item in items[:MAX_CLAIMS_PER_TURN]:
        if not isinstance(item, dict):
            item = {"claim": item}
        text = _clean(item.get("claim"))
        if len(text) < MIN_TEXT_LENGTH:
            notes.append(f"a claim needs at least {MIN_TEXT_LENGTH} "
                         "characters")
            continue
        label = _repeated(state, CLAIM, "", text)
        if label:
            notes.append(f"“{text}” is already on the map as {label}")
        else:
            node = _add_node(state, entity, CLAIM, "", text)
            label = node["label"]
            accepted.append(node)
        reason = _clean(item.get("reason"))
        if not reason:
            continue  # a free-text claim without a reason
        repeated = _repeated(state, REASON, label, reason)
        if len(reason) < MIN_TEXT_LENGTH:
            notes.append(f"the reason for {label} needs at least "
                         f"{MIN_TEXT_LENGTH} characters")
        elif repeated:
            notes.append(f"“{reason}” is already on the map as {repeated}")
        else:
            accepted.append(_add_node(state, entity, REASON, label, reason))
    return accepted, notes + _surplus_note(items, MAX_CLAIMS_PER_TURN)


def record_moves(state: dict, entity: Entity,
                 items: list) -> tuple[list[dict], list[str]]:
    """Add reasons, objections and rebuttals to the map.

    The participant says what an argument supports or opposes; the kind
    follows from the target.

    Returns:
        The nodes added, and notes on what was not.
    """
    accepted: list[dict] = []
    notes: list[str] = []
    for move in items[:MAX_MOVES_PER_TURN]:
        error = _move_error(state, move)
        if error:
            notes.append(error)
            continue
        parent, text = move["target"], _clean(move["text"])
        parent_kind = next(n["kind"] for n in state["argument_nodes"]
                           if n["label"] == parent)
        if move["stance"] == SUPPORTS:
            kind = REASON
        else:
            kind = (OBJECTION if parent_kind in (CLAIM, REASON)
                    else REBUTTAL)
        repeated = _repeated(state, kind, parent, text)
        if repeated:
            notes.append(f"“{text}” is already on the map as {repeated}")
            continue
        accepted.append(_add_node(state, entity, kind, parent, text))
    return accepted, notes + _surplus_note(items, MAX_MOVES_PER_TURN)


def record_ratings(state: dict, entity: Entity,
                   ratings: dict) -> dict[str, int]:
    """Store one participant's usable claim ratings and return them.

    Free text may carry unknown labels, quoted numbers or values out of
    range; only a whole number for a claim on the map is kept.
    """
    kept: dict[str, int] = {}
    for node in claims(state):
        value = ratings.get(node["label"])
        if isinstance(value, str) and value.strip().isdecimal():
            value = int(value)
        if _is_rating(value):
            kept[node["label"]] = value
    if kept:
        state.setdefault("claim_ratings", {})[str(entity.id)] = kept
    return kept


# ----------------------------------------------------------------------
# Free-text extraction (human / fallback path)
# ----------------------------------------------------------------------

def extract_claims(content: str) -> list:
    """Parse claims from a JSON payload, else from a numbered list."""
    data = extract_json_payload(content, "claims")
    if isinstance(data, list):
        return data
    return [{"claim": text}
            for text in parse_numbered_list(content, MIN_TEXT_LENGTH)]


def extract_moves(content: str) -> list:
    """Parse moves from a JSON payload, else from "opposes C1: ..." lines."""
    data = extract_json_payload(content, "moves")
    if isinstance(data, list):
        return data
    return [{"target": target.upper(), "stance": stance.lower(),
             "text": text.strip()}
            for stance, target, text in _MOVE_LINE_RE.findall(content)]


def extract_ratings(content: str) -> dict:
    """Parse a ratings mapping from a JSON payload; ``{}`` when absent."""
    data = extract_json_payload(content, "ratings")
    return data if isinstance(data, dict) else {}


# ----------------------------------------------------------------------
# Turn display
# ----------------------------------------------------------------------

def format_unread(content: str) -> str:
    """Render a turn whose text held nothing for the map, saying so.

    An empty turn stays empty: the flow explains that one itself.
    """
    return format_turn(content, [], [
        "nothing in this message could be read as an item for the map"
    ]) if content.strip() else ""


def format_turn(text: str, added: list[dict], notes: list[str]) -> str:
    """Render a turn: its text, the labels it added, and what was not added."""
    listing = "\n".join(
        f"- **{n['label']}** "
        + (f"{_VERB[n['kind']]} {n['parent']}: " if n["parent"] else "")
        + n["text"]
        for n in added)
    left_out = "\n".join(f"*Not added: {note}.*" for note in notes)
    return "\n\n".join(filter(None, [text.strip(), listing, left_out]))
