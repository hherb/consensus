"""Forced tool-call turn generation for structured method phases.

When a phase declares an ``OutputToolSpec``, AI turns in that phase are
generated here instead of through free-text completion: the model is
forced (via ``tool_choice``) to call the declared tool, the parsed
arguments are validated by the method's ``validate_output`` hook, and
validation errors are fed back for a bounded number of retries
(issue #23).

Failure containment: if the provider rejects the request with an
client error that says tools are not supported, a ``StructuredOutputError``
is raised so the misconfiguration is loud, never a silent degrade (owner
decision 2026-07-12).  Any other provider error propagates unchanged to
the normal per-turn error handling, which quotes the provider.  If a
tool-capable model keeps producing invalid payloads, the good items of
the submission with most of them are kept where the phase allows that
(``PhaseHandler.partial_output_key``, issue #206); else the turn falls
back to the free-text path with a user-visible warning that names the
last validation error — the phase's own give-up caps (e.g.
``MAX_FRAMING_ATTEMPTS``) then bound the damage.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Optional

import httpx

from .ai_client import AIClient, AIResponse
from .methods import get_method
from .methods.parsing import extract_json_block, item_count
from .models import EntityType

if TYPE_CHECKING:
    from .database import Database
    from .methods.base import DiscussionMethod, OutputToolSpec
    from .models import AIConfig, Discussion, Entity

logger = logging.getLogger(__name__)

#: Bounded retries for invalid structured outputs before keeping the good
#: items or falling back to the free-text parsing path.
MAX_STRUCTURED_OUTPUT_ATTEMPTS = 3

#: Maximum length of the provider error body echoed into a
#: StructuredOutputError message.
_PROVIDER_ERROR_SNIPPET_LENGTH = 200

#: Maximum length of the validation error shown to the user after the last
#: attempt; it can quote the model's own text.
MAX_REJECTION_REASON_LENGTH = 300

#: A provider's client error means "no tool support" when it mentions a tool
#: or function, says something is unsupported, and is not about one tool's
#: definition in the request (issue #207).  OpenRouter answers 404: "No
#: endpoints found that support tool use".
_TOOL_SUPPORT_STATUSES = frozenset({
    httpx.codes.BAD_REQUEST, httpx.codes.NOT_FOUND,
    httpx.codes.UNPROCESSABLE_ENTITY})
_TOOL_MENTION_RE = re.compile(r"tool|function")
_UNSUPPORTED_RE = re.compile(
    r"\bnot (?:\w+ ){0,2}(?:support|enabled)|n't support|unsupported"
    r"|incompatible|--enable-auto-tool-choice"
    r"|no endpoints found that support")
_TOOL_DEFINITION_RE = re.compile(
    r"tools?(?:\[|\.)\d|function_declarations\[|schema")


class StructuredOutputError(RuntimeError):
    """The provider/model cannot satisfy a phase's forced output tool."""


def method_needs_tools(method_name: str) -> bool:
    """True when the method has structured phases, so the tool-capability
    gate applies. False for unknown names (open_discussion has none)."""
    try:
        return get_method(method_name).requires_structured_output()
    except KeyError:
        return False


def find_tool_blocked_entities(
    discussion: "Discussion", db: "Database",
    method_name: Optional[str] = None,
) -> list[dict]:
    """List AI members whose models are known to lack tool support.

    Returns one ``{"entity_id", "name", "model"}`` dict per AI member
    (moderator included) whose model capability is known-False for the
    target method's forced output tools — the structured form the
    blocked-switch recovery dialog needs (spec 2026-07-17).  Empty when
    the target method has no structured phases, when the method name is
    unknown, or when every model is tool-capable or of unknown
    capability (None passes; the runtime path raises loudly instead —
    see module docstring).

    Args:
        discussion: The discussion whose entities are checked.
        db: Database handle providing the pricing cache.
        method_name: Target method; defaults to the discussion's
            current method (setup-time case).  Prospective switches
            must pass the target explicitly.
    """
    target = (
        method_name if method_name is not None
        else discussion.discussion_method
    )
    if not method_needs_tools(target):
        return []
    blocked: list[dict] = []
    for e in discussion.entities:
        if e.entity_type != EntityType.AI or not e.ai_config:
            continue
        supported = db.pricing.supports_tools(
            e.ai_config.model, e.ai_config.base_url)
        if supported is False:
            blocked.append({
                "entity_id": e.id,
                "name": e.name,
                "model": e.ai_config.model,
            })
    return blocked


def _format_tool_block_error(
    blocked: list[dict], method: "DiscussionMethod",
) -> str:
    """Format the tool-capability rejection message for ``blocked``.

    Pure helper shared by the setup-time gate
    (``_validate_structured_output_support``) and the runtime gate
    (``switch_discussion_method``), so a single offender scan feeds both
    the human-readable error and the structured ``blocked_entities``
    list without recomputing (golden rule 1).

    Args:
        blocked: Non-empty offender list as produced by
            ``find_tool_blocked_entities`` (each ``{"entity_id",
            "name", "model"}``).
        method: The target method whose display name is named.

    Returns the error message naming every offender.
    """
    if len(blocked) == 1:
        offender = blocked[0]
        models_clause = (
            f"{offender['name']}'s model '{offender['model']}' does "
            "not support tool calls"
        )
    else:
        listing = "; ".join(
            f"{b['name']}'s model '{b['model']}'" for b in blocked
        )
        models_clause = f"these models do not support tool calls: {listing}"
    return (
        f"The {method.display_name} method requires structured "
        f"outputs via native tool calling, but {models_clause}. "
        "Assign tool-capable models or choose a different method."
    )


def _validate_structured_output_support(
    discussion: "Discussion", db: "Database",
    method_name: Optional[str] = None,
) -> str:
    """Reject structured methods when a model is known to lack tool support.

    Structured methods force output tools at the API layer (issue #23);
    per the owner decision (2026-07-12) this must fail with a clear
    error rather than silently degrading.  All AI members are checked
    (including the moderator — some structured phases are moderator-only,
    e.g. Belief Diffusion framing).  Unknown capability (no OpenRouter
    data, e.g. local models) is allowed through: the runtime path raises
    a loud ``StructuredOutputError`` if the provider then rejects the
    forced call.

    Lives here (rather than in ``app_discussion_setup``, its original
    home) because both the setup-time gate (``start_discussion``) and
    the runtime gate (``switch_discussion_method`` in
    ``app_discussion_flow.method_switch``, used by Triage's handoff) need
    it, and ``app_discussion_setup`` already imports
    ``app_discussion_flow`` — the reverse import this would have required
    would create a cycle.
    ``app_discussion_setup`` re-exports this name for backward
    compatibility.

    This function delegates to ``find_tool_blocked_entities`` to get the
    structured list of offending entities, then formats an error message
    naming all of them.

    Args:
        discussion: The discussion whose entities are checked.
        db: Database handle providing the pricing cache.
        method_name: The method to validate against. Defaults to
            ``discussion.discussion_method`` (the setup-time case,
            where the target method has already been assigned).
            Callers that validate a *prospective* switch — where
            ``discussion.discussion_method`` still holds the old
            method — must pass the target explicitly.

    Returns "" when the discussion may proceed, else the error message.
    """
    blocked = find_tool_blocked_entities(discussion, db, method_name)
    if not blocked:
        return ""
    target = (
        method_name if method_name is not None
        else discussion.discussion_method
    )
    return _format_tool_block_error(blocked, get_method(target))


def is_tool_support_error(exc: Exception) -> bool:
    """Report whether ``exc`` is a provider saying "no tool support".

    Providers return 400 for many reasons, and a faulty tool schema or an
    overflow that counts the tokens "in the functions" mentions tools too.
    An unrecognised message is not a tool-support error: reporting a failed
    request is then right, while "assign another model" could be wrong.
    """
    if not (isinstance(exc, httpx.HTTPStatusError)
            and exc.response.status_code in _TOOL_SUPPORT_STATUSES):
        return False
    body = (exc.response.text or "").lower()
    return bool(
        _TOOL_MENTION_RE.search(body)
        and _UNSUPPORTED_RE.search(body)
        and not _TOOL_DEFINITION_RE.search(body))


def _payload_from_tool_calls(
    tool_calls: list, tool_name: str,
) -> tuple[Optional[dict], str]:
    """Extract the declared tool's arguments from a tool_calls list.

    Returns ``(payload, "")`` on success or ``(None, error)`` when the
    tool was not called or its arguments were unusable.
    """
    for tc in tool_calls or []:
        func = tc.get("function", {})
        if func.get("name") != tool_name:
            continue
        try:
            args = json.loads(func.get("arguments", "{}"))
        except json.JSONDecodeError:
            return None, f"The arguments to {tool_name} were not valid JSON."
        if not isinstance(args, dict):
            return None, f"The arguments to {tool_name} must be a JSON object."
        return args, ""
    return None, f"You must respond by calling the {tool_name} tool."


def _one_line(error: str) -> str:
    """Shorten a validation error for the user."""
    return " ".join(error.split())[:MAX_REJECTION_REASON_LENGTH]


def _partial_note(faults: list[str], gap: str) -> str:
    """Tell the user what a partly recorded submission lacks.

    Args:
        faults: The fault of each item that was dropped.
        gap: What the phase's validator says of the payload that is left;
            not empty only where the phase demands a complete set.
    """
    parts = []
    if faults:
        parts.append(f"Not recorded: {len(faults)} invalid item(s) "
                     f"(first error: {_one_line(faults[0])})")
    if gap:
        parts.append(f"Incomplete: {_one_line(gap)}")
    return "; ".join(parts)


async def generate_structured_turn(
    client: AIClient,
    cfg: "AIConfig",
    entity: "Entity",
    discussion: "Discussion",
    messages: list[dict],
    spec: "OutputToolSpec",
    method: "DiscussionMethod",
) -> AIResponse:
    """Generate a turn whose output is a forced call to ``spec``.

    Args:
        client: The entity's AI client.
        cfg: The entity's AIConfig (model, temperature, max_tokens).
        entity: The participant taking the turn.
        discussion: The active discussion (for validation context).
        messages: The prepared OpenAI message array (mutated in place
            by retry feedback).
        spec: The phase's declared output tool.
        method: The active DiscussionMethod (validate_output hook).

    Returns:
        AIResponse with ``structured_output`` set to the validated
        payload.  After exhausting retries it has a ``warning`` and either
        the good items of the attempt that held most of them, with a
        ``partial_note`` on what is missing, or ``structured_output=None``
        so the caller falls back to free-text processing, with a
        ``rejection_reason`` if the model did call a tool.

    Raises:
        StructuredOutputError: the provider rejected the forced tool
            call with a client error that says tools are not supported.
            Other HTTP errors propagate unchanged.
    """
    tools = [spec.to_openai_schema()]
    tool_choice = {"type": "function", "function": {"name": spec.name}}
    prompt_tokens = completion_tokens = latency_ms = 0
    model_used = cfg.model
    last_content = rejection_reason = ""
    partial: Optional[AIResponse] = None
    partial_size = 0
    call_had_good_items = False

    for attempt in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS):
        try:
            result = await client.complete_with_tools(
                messages=messages,
                model=cfg.model,
                tools=tools,
                tool_choice=tool_choice,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
            )
        except httpx.HTTPStatusError as exc:
            body = exc.response.text or ""
            if is_tool_support_error(exc):
                snippet = body[:_PROVIDER_ERROR_SNIPPET_LENGTH].strip()
                raise StructuredOutputError(
                    f"{cfg.model} rejected the forced tool call required "
                    f"by this phase ({spec.name}). Assign a tool-capable "
                    f"model to {entity.name} or choose a method without "
                    f"structured phases. Provider error: {snippet}"
                ) from exc
            # Other errors (context overflow, provider hiccups, ...) are
            # not a tool-capability problem — let the normal per-turn
            # error handling report them.  Log the body here: it is the
            # only diagnostic str(HTTPStatusError) does not carry.
            logger.warning(
                "Provider error %d for %s during structured turn: %s",
                exc.response.status_code, cfg.model,
                body[:_PROVIDER_ERROR_SNIPPET_LENGTH],
            )
            raise

        prompt_tokens += result["prompt_tokens"]
        completion_tokens += result["completion_tokens"]
        latency_ms += result["latency_ms"]
        model_used = result["model"]

        msg = result["message"]
        if (msg.get("content") or "").strip():
            last_content = msg["content"]
        is_dsml = msg.pop("_dsml_tool_calls", False)
        tool_calls = msg.get("tool_calls") or []

        payload, error = _payload_from_tool_calls(tool_calls, spec.name)
        if payload is not None:
            error = method.validate_output(payload, entity, discussion)
            if not error:
                return AIResponse(
                    content=msg.get("content") or "",
                    model=model_used,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    latency_ms=latency_ms,
                    structured_output=payload,
                )

        logger.warning(
            "Structured output attempt %d/%d rejected for %s (%s): %s",
            attempt + 1, MAX_STRUCTURED_OUTPUT_ATTEMPTS, entity.name,
            spec.name, error,
        )
        last_error = _one_line(error)
        if tool_calls:
            rejection_reason = last_error
        # A weak tool caller may put the corrected arguments in its text.
        candidate = (payload if payload is not None
                     else extract_json_block(msg.get("content") or ""))
        if isinstance(candidate, dict):
            kept, faults = method.keep_valid_items(
                candidate, entity, discussion)
            if kept is not None:
                call_had_good_items |= payload is not None
                size = item_count(kept)
                if size >= partial_size:
                    partial_size = size
                    partial = AIResponse(
                        content=msg.get("content") or "",
                        structured_output=kept,
                        partial_note=_partial_note(
                            faults, method.validate_output(
                                kept, entity, discussion)))
        feedback = (
            f"Rejected: {error} Call {spec.name} again with corrected "
            "arguments."
        )
        if is_dsml or not tool_calls:
            # No OpenAI-format tool call to answer — DSML models don't
            # understand tool-role messages, and a call-less assistant
            # message cannot be followed by one.
            assistant_content = (msg.get("content")
                                 or f"(Calling {spec.name}...)")
            messages.append({"role": "assistant",
                             "content": assistant_content})
            messages.append({"role": "user", "content": feedback})
        else:
            messages.append(msg)
            # Every tool call needs a matching tool-role response.
            for tc in tool_calls:
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "content": feedback,
                })

    # With good items in its text alone, the free-text path reads them.
    if partial is not None and call_had_good_items:
        resp = partial
        resp.warning = f"{entity.name}'s {spec.name} output was " + (
            f"recorded in part. {partial.partial_note}"
            if partial.partial_note else
            "taken from a text reply, as no tool call was valid.")
    else:
        resp = AIResponse(
            content=last_content, rejection_reason=rejection_reason,
            finish_reason=result.get("finish_reason") or "")
        resp.warning = (
            f"{entity.name}'s model could not produce a valid {spec.name} "
            f"output after {MAX_STRUCTURED_OUTPUT_ATTEMPTS} attempts — "
            "falling back to free-text parsing for this turn. "
            f"Last error: {rejection_reason or last_error}")
    logger.warning("%s", resp.warning)
    resp.model = model_used
    resp.prompt_tokens = prompt_tokens
    resp.completion_tokens = completion_tokens
    resp.total_tokens = prompt_tokens + completion_tokens
    resp.latency_ms = latency_ms
    return resp
