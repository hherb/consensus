"""What code reads off an argument map: no model takes part in this.

Pure functions over ``method_state``: which items stand, which claims have
an open objection, the mean claim ratings, and the outline.
"""

from __future__ import annotations

from statistics import fmean

#: Node kinds, as stored on each node and shown in the outline.
CLAIM = "claim"
REASON = "reason"
OBJECTION = "objection"
REBUTTAL = "rebuttal"

#: Inclusive bounds of a claim rating.
RATING_MIN = 1
RATING_MAX = 5

#: Spaces per outline level (Markdown's nested-list indent).
OUTLINE_INDENT = 4


def claims(state: dict) -> list[dict]:
    """Return the claims on the map, in the order they were made."""
    return [n for n in state.get("argument_nodes", []) if n["kind"] == CLAIM]


def _children(state: dict, label: str) -> list[dict]:
    """Return the items attached to *label*, oldest first."""
    return [n for n in state.get("argument_nodes", [])
            if n["parent"] == label]


def stands(state: dict, label: str) -> bool:
    """True while nothing that itself stands opposes the item directly."""
    return not any(n["kind"] != REASON and stands(state, n["label"])
                   for n in _children(state, label))


def has_open_objection(state: dict, label: str) -> bool:
    """True if a standing item opposes this one or a reason under it."""
    return not stands(state, label) or any(
        n["kind"] == REASON and has_open_objection(state, n["label"])
        for n in _children(state, label))


def unanswered(state: dict) -> list[str]:
    """Return the labels of the objections that stand, oldest first."""
    return [n["label"] for n in state.get("argument_nodes", [])
            if n["kind"] == OBJECTION and stands(state, n["label"])]


def _ratings_by_claim(state: dict) -> dict[str, list[int]]:
    """Return the ratings each rated claim received."""
    by_claim: dict[str, list[int]] = {}
    for ratings in state.get("claim_ratings", {}).values():
        for label, value in ratings.items():
            by_claim.setdefault(label, []).append(value)
    return by_claim


def mean_ratings(state: dict) -> dict[str, float]:
    """Return each rated claim's mean over the participants who rated it."""
    return {label: fmean(values)
            for label, values in _ratings_by_claim(state).items()}


def _tag(state: dict, node: dict, ratings: dict[str, list[int]]) -> str:
    """Return the bracketed status shown after an item, or ''."""
    label, kind = node["label"], node["kind"]
    if kind == CLAIM:
        tag = "open objection" if has_open_objection(state, label) else "stands"
        if label in ratings:
            values = ratings[label]
            tag += f", {fmean(values):.1f}/{RATING_MAX} from {len(values)}"
        elif ratings:
            tag += ", not rated"
        return f" [{tag}]"
    if kind == REASON and has_open_objection(state, label):
        return " [open objection]"
    if kind == OBJECTION and stands(state, label):
        return " [unanswered]"
    return ""


def format_map(state: dict) -> str:
    """Render the map as a nested Markdown list, one claim per top item."""
    ratings = _ratings_by_claim(state)
    lines: list[str] = []

    def add(node: dict, depth: int) -> None:
        kind = "" if node["kind"] == CLAIM else f"{node['kind'].title()}: "
        lines.append(
            f"{' ' * OUTLINE_INDENT * depth}- **{node['label']}** "
            f"({node['entity_name']}) {kind}{node['text']}"
            f"{_tag(state, node, ratings)}")
        for child in _children(state, node["label"]):
            add(child, depth + 1)

    for claim in claims(state):
        add(claim, 0)
    return "\n".join(lines)
