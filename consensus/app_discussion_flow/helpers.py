"""Shared helpers for active-discussion flow — pass detection, error
classification and description, transcript notices, cost, and turn-order
bookkeeping.

These are the leaf of the ``app_discussion_flow`` package: they depend on
no other flow module, so submissions, turns, method switching and
conclusion can all import from here without a cycle.  Most are pure;
``post_notice`` and ``save_method_state`` are the deliberate exceptions,
since each has to keep memory and the database in step.
"""

import json
import logging
import re

import httpx

from ..app_discussion_state import discussion_from_db
from ..database import Database
from ..error_text import PublicMessageError, log_pointer
from ..methods import get_active_method, serialize_method_state
from ..models import Discussion, Entity, Message, MessageRole

logger = logging.getLogger(__name__)

# Matches the *entire* formatted pass message ("*Name passed this round.*"),
# anchored so the phrase appearing inside a longer real contribution does not
# count as a pass.
_FORMATTED_PASS_RE = re.compile(r"^.+ passed this round\.$")

#: Maximum length of the provider error body echoed into a skip notice.
_ERROR_DETAIL_LENGTH = 200


#: ``error_kind`` values attached to failed-turn results.  ``provider``
#: means the model or the network misbehaved, ``config`` means this
#: deployment is set up wrong, and ``internal`` means Consensus itself has
#: a bug.  Only the last warrants asking the user to file a report, which
#: is the whole point of separating them (issue #74).
ERROR_KIND_PROVIDER = "provider"
ERROR_KIND_CONFIG = "config"
ERROR_KIND_INTERNAL = "internal"

#: What the user reads for a base URL httpx cannot use.  The text of an
#: ``httpx.InvalidURL`` quotes the part it could not parse (a host or a
#: port), and a typo can put a credential there (issue #194).
INVALID_URL_DETAIL = (
    "the provider's base URL is not a valid URL; correct it under Providers")
#: httpx's errors for a mistyped base URL: one it cannot parse, and one
#: without ``http://`` or ``https://``.
_BAD_URL_ERRORS = (httpx.InvalidURL, httpx.UnsupportedProtocol)


def _unwrap_flow_error(e: Exception) -> Exception:
    """Return the underlying fault behind a wrapper exception.

    ``RecommenderError`` exists to give the classifier a single failure
    type, but it says nothing about *whose* fault the failure was — that
    is carried by its cause.  Classifying and describing the wrapper
    instead of the cause would report a provider outage as a Consensus
    bug and hide the provider's own error message.
    """
    from ..methods.recommender import RecommenderError

    if isinstance(e, RecommenderError) and e.__cause__ is not None:
        return e.__cause__
    return e


def classify_flow_error(e: Exception) -> str:
    """Classify a caught flow error as provider, config, or internal.

    ``generate_ai_turn`` and friends wrap large blocks that include method
    handlers, serialisation and DB writes, so a bare ``except Exception``
    cannot honestly call every failure an "API error" — a ``KeyError`` in
    a phase handler is a bug in Consensus, and telling the user their
    provider failed sends debugging the wrong way (issue #74).

    ``internal`` is the default bucket, and the classification is a
    heuristic rather than a partition: a provider fault can only be
    recognised here if it arrives as one of the listed types.  That is why
    ``AIClient`` raises :class:`~consensus.ai_response.AIResponseFormatError`
    at its parse sites — a gateway answering HTTP 200 with an HTML body
    would otherwise surface as an internal ``KeyError``.

    ``ConnectionError`` is listed rather than its ``OSError`` base on
    purpose: a tool reading a missing file also raises ``OSError``, and
    that is our problem, not the provider's.  A mistyped base URL is a
    setting (#194): ``httpx.InvalidURL`` is no ``httpx.HTTPError``, and
    ``httpx.UnsupportedProtocol`` is one, so both are checked first.

    Returns one of :data:`ERROR_KIND_PROVIDER`, :data:`ERROR_KIND_CONFIG`
    or :data:`ERROR_KIND_INTERNAL`.
    """
    from ..ai_response import AIResponseFormatError
    from ..methods.recommender import RecommenderError
    from ..models import ConfigurationError
    from ..structured_output import StructuredOutputError

    e = _unwrap_flow_error(e)
    if isinstance(e, (ConfigurationError, *_BAD_URL_ERRORS)):
        return ERROR_KIND_CONFIG
    if isinstance(
        e, (httpx.HTTPError, TimeoutError, ConnectionError,
            AIResponseFormatError, StructuredOutputError, RecommenderError),
    ):
        return ERROR_KIND_PROVIDER
    return ERROR_KIND_INTERNAL


def is_provider_error(e: Exception) -> bool:
    """Report whether ``e`` came from the provider or the network.

    Thin predicate over :func:`classify_flow_error` for the call sites
    that only need "is this our fault or theirs".
    """
    return classify_flow_error(e) == ERROR_KIND_PROVIDER


def describe_internal_error(e: Exception) -> str:
    """Return a user-facing description of a non-provider (internal) error.

    The exception type is named (issue #74), but its message only when we
    worded it ourselves (a :class:`PublicMessageError`, such as a
    ``ConfigurationError``): any other message can carry a database file
    path or a URL with a credential in it, so it stays in the log (#157),
    and the class name is followed by a pointer to that log (#160).
    A kept message is truncated on the same budget as a provider body, to
    stay readable in a transcript notice and a toast.  A mistyped base URL
    is the exception: it gets our own wording alone, without the class name
    or its message (#194).
    """
    if isinstance(e, _BAD_URL_ERRORS):
        return INVALID_URL_DETAIL
    name = type(e).__name__
    message = ""
    if isinstance(e, PublicMessageError):
        message = str(e).strip()[:_ERROR_DETAIL_LENGTH].strip()
    return f"{name}: {message}" if message else f"{name} ({log_pointer()})"


def describe_flow_error(e: Exception) -> str:
    """Describe any caught flow error, whatever its kind.

    Dispatches to :func:`describe_turn_error` for provider/network faults
    (which knows how to dig the actionable message out of an HTTP response
    body) and to :func:`describe_internal_error` otherwise.
    """
    unwrapped = _unwrap_flow_error(e)
    if is_provider_error(unwrapped):
        return describe_turn_error(unwrapped)
    return describe_internal_error(unwrapped)


def unsaved_notice_suffix() -> str:
    """Return what a notice that could not be written to the database adds.

    It tells the reader that the transcript they are looking at will not
    match the one they get back after a reload (golden rule 6).
    """
    return (
        "\n\n*(This notice could not be saved — it will disappear when the "
        f"discussion is reloaded; {log_pointer()}.)*"
    )


def post_notice(
    discussion: Discussion, db: Database, entity: Entity, content: str,
    role: MessageRole = MessageRole.SYSTEM,
) -> tuple[Message, bool]:
    """Append a notice to the transcript and persist it best-effort.

    Notices exist to make a caught error visible (golden rule 6), so the
    persistence step must never be able to suppress them: when the error
    being reported *is* a database failure, ``db.add_message`` raises too
    and would otherwise replace the user-facing notice with a second
    exception escaping the handler (issue #74).  The in-memory message is
    appended first and always returned.

    A failed write is logged *and* disclosed in the notice itself, because
    the transcript is the durable record the rest of the flow relies on:
    silently showing a notice that vanishes on the next reload would just
    move the silent failure one step later.

    Returns:
        The appended message and whether it was persisted.
    """
    msg = Message(
        entity_id=entity.id, entity_name=entity.name,
        content=content, role=role,
    )
    discussion.messages.append(msg)
    try:
        db.add_message(
            discussion.id, entity.id, content, role.value,
            turn_number=discussion.turn_number,
        )
    except Exception:
        logger.exception(
            "Could not persist the %s notice for discussion %s",
            role.value, discussion.id,
        )
        msg.content += unsaved_notice_suffix()
        return msg, False
    return msg, True


#: The fields a flow can change before its ``method_state`` save, so what
#: a failed save puts back as a reload rebuilds them (#152).  Messages stay
#: as they are: an unsaved notice is meant to stay visible.
_DB_BACKED_FIELDS = (
    "method_state", "discussion_method", "turn_order", "base_turn_order",
    "current_turn_index", "turn_number", "status", "is_active",
    "max_rounds", "cost_limit",
)


def save_method_state(discussion: Discussion, db: Database, **fields) -> None:
    """Write ``method_state`` (and any other ``fields``) to the discussion row.

    When the state holds a value JSON cannot encode, nothing is written:
    the DB-backed fields go back to what a reload would rebuild, so memory
    never claims what the database does not hold (issue #152), and the
    ``ValueError`` propagates to the flow's error reporting.  Callers must
    therefore save before they post anything that announces the change.
    If the reload itself fails, that is logged and memory is left as is;
    the ``ValueError`` is still what propagates.

    Raises:
        ValueError: ``method_state`` cannot be encoded as JSON.
    """
    try:
        encoded = serialize_method_state(discussion.method_state)
    except ValueError:
        try:
            stored = discussion_from_db(db, discussion.id)
        except Exception:
            logger.exception("Reloading discussion %s failed", discussion.id)
            stored = None
        if stored is None:
            logger.error(
                "Discussion %s: memory not restored after a failed "
                "method_state save", discussion.id)
        else:
            for name in _DB_BACKED_FIELDS:
                setattr(discussion, name, getattr(stored, name))
        raise
    db.update_discussion(discussion.id, method_state=encoded, **fields)


def describe_turn_error(e: Exception) -> str:
    """Return a user-facing description of a failed AI turn's error.

    ``str(httpx.HTTPStatusError)`` does not include the response body,
    which is where providers put the actionable message ("Insufficient
    balance", "tool_choice ... incompatible", ...) — so for HTTP errors
    the body is parsed (OpenAI-style ``{"error": {"message": ...}}``,
    with raw-snippet fallback) and prefixed with the status code.  A
    ``LocalProtocolError`` is named by class alone: h11 quotes the header
    it rejects, API key included.  Other exceptions use their message,
    falling back to the class name when empty (golden rule 6: caught
    errors must reach the UI).
    """
    if isinstance(e, httpx.HTTPStatusError):
        body = (e.response.text or "").strip()
        detail = body
        try:
            err = json.loads(body).get("error")
            if isinstance(err, dict):
                detail = err.get("message") or body
            elif isinstance(err, str):
                detail = err
        except (json.JSONDecodeError, AttributeError):
            pass
        prefix = f"HTTP {e.response.status_code}"
        detail = detail[:_ERROR_DETAIL_LENGTH].strip()
        return f"{prefix}: {detail}" if detail else prefix
    if isinstance(e, httpx.LocalProtocolError):
        return describe_internal_error(e)
    return str(e).strip() or type(e).__name__


def is_pass(content: str) -> bool:
    """Check if a participant's response is a pass (raw AI output or formatted).

    Recognises bracket notation ([PASS]), plain PASS, and the formatted
    '*Name passed this round.*' variant (which must be the whole message).
    """
    stripped = content.strip().strip("*_").strip()
    if stripped.upper() in ("[PASS]", "PASS"):
        return True
    # Match the formatted version only when it is the entire message, so a
    # participant mentioning the phrase mid-sentence is not misread as a pass.
    return bool(_FORMATTED_PASS_RE.match(stripped))


def calculate_discussion_cost(discussion: Discussion) -> float:
    """Sum the cost of all messages in the discussion."""
    return sum(m.cost or 0.0 for m in discussion.messages)


def method_roster(discussion: Discussion) -> list[int]:
    """Return the full eligible roster for method turn-order hooks.

    ``get_turn_order`` hooks must always receive the complete rotation
    roster from setup, never the current (possibly phase-narrowed) order —
    otherwise one phase's narrowing cascades into the next and can empty
    the turn order entirely (issue #13).  Falls back to the current order
    for discussions created before ``base_turn_order`` existed.
    """
    return list(discussion.base_turn_order or discussion.turn_order)


def apply_method_turn_order(
    discussion: Discussion, reset_index: bool = False,
) -> None:
    """Apply the active method's turn order for the current phase.

    Derives the order from the full roster and installs it only when it
    is non-empty and differs from the current order (resetting the turn
    index).  An empty result keeps the full roster instead — a discussion
    must never be left without speakers.

    ``reset_index=True`` restarts the rotation at index 0 even when the
    order is unchanged.  Pass it on every phase transition: condition-based
    phases can end mid-round, and a same-order successor phase would
    otherwise start at index k>0 with its first round truncated (issue #19).
    """
    roster = method_roster(discussion)
    method = get_active_method(discussion)
    new_order = roster
    if method:
        new_order = method.get_turn_order(roster, discussion) or roster
    if new_order and new_order != list(discussion.turn_order):
        discussion.turn_order = new_order
        discussion.current_turn_index = 0
        # Record the phase order in method_state so a reload restores it
        # instead of the setup roster (issue #16).  Underscore-prefixed
        # keys are internal bookkeeping, not method data.
        discussion.method_state["_turn_order"] = list(new_order)
    elif reset_index:
        discussion.current_turn_index = 0


def stamp_turn_index(discussion: Discussion) -> None:
    """Record the live turn index in method_state bookkeeping.

    ``load_discussion`` re-derives the index from the last participant
    message's position (+1), which cannot see the rotation reset a
    mid-round phase transition performs (issue #19) and would undo it
    after a crash/restart.  Stamping the index together with the turn it
    was recorded at lets a reload restore the exact live value when no
    participant has spoken since.  Underscore-prefixed keys are internal
    bookkeeping, not method data.
    """
    discussion.method_state["_turn_index"] = discussion.current_turn_index
    discussion.method_state["_turn_index_turn"] = discussion.turn_number

