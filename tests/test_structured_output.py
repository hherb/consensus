"""Tests for the forced-tool-call turn generator (issue #23)."""

import json

import httpx
import pytest

from consensus.app_discussion_flow.helpers import describe_flow_error
from consensus.methods.base import OutputToolSpec
from consensus.models import AIConfig, Discussion, Entity, EntityType
from consensus.structured_output import (
    MAX_REJECTION_REASON_LENGTH,
    MAX_STRUCTURED_OUTPUT_ATTEMPTS,
    StructuredOutputError,
    generate_structured_turn,
    is_tool_support_error,
)

SPEC = OutputToolSpec(
    name="submit_estimate",
    description="Submit your estimate.",
    parameters={"type": "object",
                "properties": {"estimate": {"type": "number"}},
                "required": ["estimate"]},
)


def _entity() -> Entity:
    return Entity(id=1, name="Alice", entity_type=EntityType.AI,
                  ai_config=AIConfig(provider_id=1, model="m",
                                     base_url="http://x", temperature=0.5,
                                     max_tokens=256))


class _Method:
    """Stub method: rejects payloads missing 'estimate'."""

    def validate_output(self, payload, entity, discussion) -> str:
        if "estimate" not in payload:
            return "'estimate' is required."
        return ""

    def keep_valid_items(self, payload, entity, discussion):
        return None, []


def _tool_call(args: dict, name: str = "submit_estimate") -> dict:
    return {"id": "call_1", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _result(message: dict) -> dict:
    return {"message": message, "finish_reason": "stop", "model": "m",
            "prompt_tokens": 10, "completion_tokens": 5,
            "total_tokens": 15, "latency_ms": 7}


class _StubClient:
    """Scripted complete_with_tools; records calls."""

    def __init__(self, results):
        self._results = list(results)
        self.calls: list[dict] = []

    async def complete_with_tools(self, **kwargs):
        # Snapshot messages at call time — the generator mutates the list.
        recorded = dict(kwargs)
        recorded["messages"] = [dict(m) for m in kwargs.get("messages", [])]
        self.calls.append(recorded)
        item = self._results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _http_400(body: str = "tools not supported") -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://x/chat/completions")
    resp = httpx.Response(400, request=req, text=body)
    return httpx.HTTPStatusError("400", request=req, response=resp)


@pytest.mark.asyncio
async def test_valid_payload_first_try():
    client = _StubClient([_result(
        {"content": "", "tool_calls": [_tool_call({"estimate": 0.7})]})])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.structured_output == {"estimate": 0.7}
    assert resp.prompt_tokens == 10
    # Tool was forced
    assert client.calls[0]["tool_choice"] == {
        "type": "function", "function": {"name": "submit_estimate"}}


@pytest.mark.asyncio
async def test_validation_error_retries_with_feedback():
    client = _StubClient([
        _result({"content": "", "tool_calls": [_tool_call({})]}),
        _result({"content": "",
                 "tool_calls": [_tool_call({"estimate": 1.0})]}),
    ])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.structured_output == {"estimate": 1.0}
    # Usage accumulated over both attempts
    assert resp.prompt_tokens == 20
    # The retry conversation contains the validation error as a tool result
    second_messages = client.calls[1]["messages"]
    assert any(m.get("role") == "tool" and "'estimate' is required."
               in m.get("content", "") for m in second_messages)


@pytest.mark.asyncio
async def test_missing_tool_call_retries_as_user_feedback():
    client = _StubClient([
        _result({"content": "I think the answer is 0.7."}),
        _result({"content": "",
                 "tool_calls": [_tool_call({"estimate": 0.7})]}),
    ])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.structured_output == {"estimate": 0.7}
    second_messages = client.calls[1]["messages"]
    assert second_messages[-1]["role"] == "user"
    assert "submit_estimate" in second_messages[-1]["content"]


@pytest.mark.asyncio
async def test_attempts_exhausted_falls_back_with_warning():
    bad = {"content": "prose only", "tool_calls": [_tool_call({})]}
    client = _StubClient([_result(dict(bad, tool_calls=[_tool_call({})]))
                          for _ in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS)])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.structured_output is None
    assert resp.warning
    assert resp.content == "prose only"
    assert len(client.calls) == MAX_STRUCTURED_OUTPUT_ATTEMPTS
    # The user learns why, not only that it failed (#206)
    assert "'estimate' is required" in resp.warning
    assert resp.rejection_reason == "'estimate' is required."


@pytest.mark.asyncio
async def test_no_tool_call_at_all_is_not_a_rejection():
    """An empty completion stays distinct from a rejected one, and keeps
    the finish reason that explains it (#206)."""
    empty = dict(_result({"content": ""}), finish_reason="length")
    client = _StubClient([dict(empty, message={"content": ""})
                          for _ in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS)])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.rejection_reason == ""
    assert resp.finish_reason == "length"
    assert resp.warning


@pytest.mark.asyncio
async def test_going_silent_does_not_hide_an_earlier_rejection():
    """Refused once, then empty: still a rejected turn (#206)."""
    client = _StubClient([
        _result({"content": "", "tool_calls": [_tool_call({})]})]
        + [_result({"content": ""})
           for _ in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS - 1)])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.rejection_reason == "'estimate' is required."
    assert "'estimate' is required." in resp.warning


@pytest.mark.asyncio
async def test_long_rejection_reason_is_one_short_line():
    """A reason can quote the model's own text, whatever its length."""
    class _Quoting(_Method):
        def validate_output(self, payload, entity, discussion) -> str:
            return "Unknown label:\n" + "x" * 5000

    client = _StubClient([
        _result({"content": "", "tool_calls": [_tool_call({})]})
        for _ in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS)])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Quoting())
    assert resp.rejection_reason.startswith("Unknown label: xxx")
    assert len(resp.rejection_reason) <= MAX_REJECTION_REASON_LENGTH
    # The model still gets the whole reason
    assert "x" * 5000 in client.calls[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_http_400_raises_structured_output_error():
    client = _StubClient([_http_400()])
    entity = _entity()
    with pytest.raises(StructuredOutputError):
        await generate_structured_turn(
            client, entity.ai_config, entity, Discussion(topic="t"),
            [{"role": "user", "content": "go"}], SPEC, _Method())


@pytest.mark.asyncio
async def test_http_400_error_includes_provider_detail():
    client = _StubClient([
        _http_400("Function calling is not enabled for this model")])
    entity = _entity()
    with pytest.raises(StructuredOutputError) as excinfo:
        await generate_structured_turn(
            client, entity.ai_config, entity, Discussion(topic="t"),
            [{"role": "user", "content": "go"}], SPEC, _Method())
    assert "Function calling is not enabled" in str(excinfo.value)


@pytest.mark.asyncio
async def test_http_400_unrelated_to_tools_is_reraised(caplog):
    """A 400 with a non-tool cause (e.g. context overflow) must not be
    misreported as missing tool support — and the provider body must be
    logged, since str(HTTPStatusError) does not include it."""
    client = _StubClient([_http_400(
        "This model's maximum context length is 8192 tokens")])
    entity = _entity()
    with pytest.raises(httpx.HTTPStatusError):
        await generate_structured_turn(
            client, entity.ai_config, entity, Discussion(topic="t"),
            [{"role": "user", "content": "go"}], SPEC, _Method())
    assert "maximum context length" in caplog.text


@pytest.mark.parametrize("body", [
    "registry.ollama.ai/library/gemma3:4b does not support tools",
    '"auto" tool choice requires --enable-auto-tool-choice and '
    "--tool-call-parser to be set",
    "Function calling is not enabled for models/gemma-3",
    "This model does not support this tool_choice",
    "Unsupported parameter: 'tools' is not supported with this model.",
    "tool_choice 'specified' is incompatible with thinking enabled",
    "Thinking may not be enabled when tool_choice forces tool use.",
    "This model doesn't support function calling",
])
def test_missing_tool_support_is_recognised(body):
    assert is_tool_support_error(_http_400(body))


@pytest.mark.parametrize("status, body, expected", [
    # OpenRouter, reported online (goose #3054, mastra #2839)
    (404, "No endpoints found that support tool use. To learn more about "
          "provider routing, visit: https://openrouter.ai/docs", True),
    (422, "Tool use is not supported by this model", True),
    (404, "No endpoints found that support image input", False),
    (404, "The model 'x' does not exist", False),
    (500, "Tool use is not supported by this model", False),
])
def test_tool_support_statuses(status, body, expected):
    request = httpx.Request("POST", "http://test/v1/chat/completions")
    exc = httpx.HTTPStatusError(
        str(status), request=request,
        response=httpx.Response(status, text=body, request=request))
    assert is_tool_support_error(exc) is expected


@pytest.mark.parametrize("body", [
    '{"error": {"message": "Invalid \'tools[0].function.description\': '
    'string too long.", "code": "string_above_max_length"}}',
    "Invalid schema for function 'submit_claims': array schema missing items",
    "Invalid schema for function 'f': keyword 'oneOf' is not supported",
    "tools.0.custom.input_schema: 'oneOf' is not supported",
    "GenerateContentRequest.tools[0].function_declarations[0].parameters: "
    "unsupported type",
    "This model's maximum context length is 8192 tokens. However, your "
    "messages resulted in 9000 tokens (8000 in the messages, 1000 in the "
    "functions). Please reduce the length of the messages or functions.",
    "Failed to call a function. Please adjust your prompt.",
    "Unsupported parameter: 'max_tokens'",
    "Unsupported value: 'tools[0].function.strict' is not supported",
    "function_declarations[0].parameters: type is not supported",
])
def test_request_faults_are_not_missing_tool_support(body):
    """The advice "assign a tool-capable model" would be wrong (#207)."""
    assert not is_tool_support_error(_http_400(body))


@pytest.mark.asyncio
async def test_tool_schema_fault_reaches_the_user_as_the_provider_put_it():
    """#207, end to end: the flow's notice quotes the provider."""
    client = _StubClient([_http_400(
        '{"error": {"message": "Invalid schema for function \'x\'"}}')])
    entity = _entity()
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await generate_structured_turn(
            client, entity.ai_config, entity, Discussion(topic="t"),
            [{"role": "user", "content": "go"}], SPEC, _Method())
    assert describe_flow_error(excinfo.value) == (
        "HTTP 400: Invalid schema for function 'x'")


# ---------------------------------------------------------------------------
# Moderator integration (Task 4): structured phases route through the
# forced-tool path and skip registry tools.
# ---------------------------------------------------------------------------

import consensus.methods as methods_registry
from consensus.methods.base import DiscussionMethod, Phase, ProcessedResponse
from consensus.methods.phase_handler import PhaseHandler
from consensus.moderator import Moderator


class _EstimatePhase(PhaseHandler):
    phase = Phase("estimate", "Estimate")
    requires_structured_output = True

    def get_system_prompt(self, entity, discussion) -> str:
        return "sys"

    def get_turn_prompt(self, entity, discussion) -> str:
        return "turn"

    def get_output_tool(self, entity, discussion) -> OutputToolSpec:
        return SPEC

    def validate_output(self, payload, entity, discussion) -> str:
        return "" if "estimate" in payload else "'estimate' is required."

    def process_structured_response(self, payload, entity,
                                    discussion) -> ProcessedResponse:
        discussion.method_state.setdefault("estimates", []).append(
            {"entity_id": entity.id, "value": payload["estimate"]})
        return ProcessedResponse(
            display_content=f"Estimate: {payload['estimate']}")


class _StructuredTestMethod(DiscussionMethod):
    name = "_test_structured_turn"
    display_name = "Structured Turn Test"
    description = "test"
    phase_handlers = (_EstimatePhase(),)


@pytest.mark.asyncio
async def test_moderator_generate_turn_uses_structured_path(
        monkeypatch, tmp_db, discussion_with_entities):
    disc = discussion_with_entities
    disc.discussion_method = "_test_structured_turn"
    method = _StructuredTestMethod()
    disc.method_state = method.init_state(disc)
    monkeypatch.setitem(methods_registry._METHODS,
                        "_test_structured_turn", _StructuredTestMethod)

    moderator = Moderator(disc, tmp_db)
    ai_entity = next(e for e in disc.entities
                     if e.entity_type == EntityType.AI)
    stub = _StubClient([_result(
        {"content": "", "tool_calls": [_tool_call({"estimate": 0.4})]})])
    monkeypatch.setattr(moderator, "_get_client", lambda entity: stub)

    resp = await moderator.generate_turn(ai_entity)
    assert resp.structured_output == {"estimate": 0.4}
    # The forced tool was requested, and no registry tools were mixed in
    assert stub.calls[0]["tools"] == [SPEC.to_openai_schema()]


@pytest.mark.asyncio
async def test_dsml_tool_calls_get_user_feedback_not_tool_role():
    client = _StubClient([
        _result({"content": "thinking...", "_dsml_tool_calls": True,
                 "tool_calls": [_tool_call({})]}),
        _result({"content": "",
                 "tool_calls": [_tool_call({"estimate": 2.0})]}),
    ])
    entity = _entity()
    resp = await generate_structured_turn(
        client, entity.ai_config, entity, Discussion(topic="t"),
        [{"role": "user", "content": "go"}], SPEC, _Method())
    assert resp.structured_output == {"estimate": 2.0}
    second_messages = client.calls[1]["messages"]
    # DSML models must never see OpenAI tool_calls/tool-role messages
    assert all("tool_calls" not in m for m in second_messages)
    assert all(m.get("role") != "tool" for m in second_messages)
