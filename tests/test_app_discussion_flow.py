"""Tests for consensus.app_discussion_flow — active discussion operations."""

import json
import logging
import time

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from consensus.app_discussion_flow import (
    calculate_discussion_cost,
    complete_turn,
    describe_turn_error,
    generate_ai_turn,
    is_pass,
    retry_method_switch,
    submit_human_message,
    submit_moderator_message,
    switch_discussion_method,
)
# Package-internal: imported from its defining submodule, not the package
# facade, which re-exports only the flow API `ConsensusApp` calls.
from consensus.app_discussion_flow.method_switch import run_triage_recommender
from consensus.methods.base import ProcessedResponse
from consensus.models import Discussion, Entity, EntityType, Message, MessageRole
from consensus.pricing import PricingCache
from consensus.structured_output import MAX_STRUCTURED_OUTPUT_ATTEMPTS

from .moderator_helpers import scripted_llm, tool_call  # noqa: F401


def _insert_model(tmp_db, model_id: str, supported: str) -> None:
    """Insert a model_pricing row with a given ``supported_parameters`` value.

    Mirrors the helper in tests/test_structured_setup_check.py.
    """
    tmp_db.conn.execute(
        "INSERT INTO model_pricing (model_id, prompt_cost, completion_cost,"
        " last_updated, input_modalities, context_length,"
        " supported_parameters) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (model_id, 0.0, 0.0, time.time(), "text", 8192, supported),
    )
    tmp_db.conn.commit()


class TestIsPass:
    """Tests for the is_pass helper function."""

    def test_pass_bracket(self):
        """Bracket notation [PASS] is recognised."""
        assert is_pass("[PASS]") is True

    def test_pass_plain(self):
        """Plain PASS is recognised."""
        assert is_pass("PASS") is True

    def test_pass_formatted(self):
        """Formatted '*Name passed this round.*' is recognised."""
        assert is_pass("*Alice passed this round.*") is True

    def test_not_pass(self):
        """Regular discussion content is not a pass."""
        assert is_pass("I think we should consider...") is False

    def test_pass_with_whitespace(self):
        """Leading/trailing whitespace does not prevent detection."""
        assert is_pass("  [PASS]  ") is True

    def test_pass_with_markdown(self):
        """Bold markdown around [PASS] is recognised."""
        assert is_pass("**[PASS]**") is True

    def test_phrase_mid_sentence_is_not_pass(self):
        """The pass phrase inside a longer contribution is not a pass."""
        assert is_pass(
            "I disagree that everyone passed this round. Here is my view: ..."
        ) is False


class TestSubmitHumanMessage:
    """Tests for submit_human_message."""

    def test_submit_message(self, tmp_db, discussion_with_entities):
        """A human whose turn it is can submit a message."""
        disc = discussion_with_entities
        did = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.id = did
        # Current speaker is at index 0 (AI entity) — switch to human (index 1)
        disc.current_turn_index = 1
        speaker = disc.current_speaker
        result = submit_human_message(disc, tmp_db, speaker.id, "Hello world")
        assert "error" not in result
        assert result["content"] == "Hello world"

    def test_wrong_turn_returns_error(self, tmp_db, discussion_with_entities):
        """Submitting when it is not the entity's turn returns an error."""
        disc = discussion_with_entities
        did = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.id = did
        # Current speaker is at index 0 — pick the other entity
        other = [e for e in disc.entities if e.id != disc.current_speaker.id][0]
        result = submit_human_message(disc, tmp_db, other.id, "Hello")
        assert "error" in result

    def test_entity_not_found(self, tmp_db, discussion_with_entities):
        """Submitting for a non-existent entity returns an error."""
        disc = discussion_with_entities
        result = submit_human_message(disc, tmp_db, 9999, "Hello")
        assert "error" in result

    def test_paused_discussion_accepts_interjection(
            self, tmp_db, discussion_with_entities):
        """A paused discussion still records a free-text interjection (#60).

        The UI keeps the composer open while paused, so this path must keep
        working; only the method post-processing is skipped (below).
        """
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.current_turn_index = 1  # human is the current speaker
        speaker = disc.current_speaker
        disc.is_active = False
        disc.status = "paused"
        result = submit_human_message(disc, tmp_db, speaker.id, "Hello world")
        assert "error" not in result
        assert result["content"] == "Hello world"

    def test_paused_interjection_skips_method_processing(
            self, tmp_db, discussion_with_entities):
        """A paused send is chat, not a method turn: ``process_response`` is
        never invoked, so repeated sends cannot double-record a vote (#60)."""
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.current_turn_index = 1
        speaker = disc.current_speaker
        disc.is_active = False
        disc.status = "paused"
        method = MagicMock()
        with patch("consensus.app_discussion_flow.submissions.get_active_method",
                   return_value=method) as get_method_mock:
            submit_human_message(disc, tmp_db, speaker.id, "I vote for A")
            submit_human_message(disc, tmp_db, speaker.id, "I vote for A")
        get_method_mock.assert_not_called()
        method.process_response.assert_not_called()

    def test_active_discussion_runs_method_processing(
            self, tmp_db, discussion_with_entities):
        """The paused skip must not leak into the normal active path (#60)."""
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.current_turn_index = 1
        speaker = disc.current_speaker
        disc.is_active = True
        disc.status = "active"
        method = MagicMock()
        method.get_output_tool.return_value = None
        method.process_response.return_value = ProcessedResponse(
            display_content="I vote for A")
        method.current_phase.return_value = None
        with patch("consensus.app_discussion_flow.submissions.get_active_method",
                   return_value=method):
            submit_human_message(disc, tmp_db, speaker.id, "I vote for A")
        method.process_response.assert_called_once()

    def test_concluded_discussion_returns_error(
            self, tmp_db, discussion_with_entities):
        """A concluded discussion rejects a human turn and records nothing (#59)."""
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.current_turn_index = 1  # human is the current speaker
        speaker = disc.current_speaker
        disc.is_active = False
        disc.status = "concluded"
        result = submit_human_message(disc, tmp_db, speaker.id, "Hello world")
        assert "error" in result
        assert disc.messages == []


class TestSubmitModeratorMessage:
    """Tests for submit_moderator_message."""

    def test_submit_moderator_message(self, tmp_db, discussion_with_entities):
        """The moderator can submit a message."""
        disc = discussion_with_entities
        did = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.id = did
        result = submit_moderator_message(disc, tmp_db, "Moderator says hello")
        assert "error" not in result

    def test_no_moderator_returns_error(self, tmp_db):
        """Submitting a moderator message with no moderator returns an error."""
        disc = Discussion()
        result = submit_moderator_message(disc, tmp_db, "Hello")
        assert "error" in result


class TestRunTriageRecommender:
    """run_triage_recommender resolves the moderator's API key via the
    resolver's DB lookup (env_var=""), not a non-existent
    ``AIConfig.api_key_env`` attribute that raises AttributeError (#59)."""

    @pytest.mark.asyncio
    async def test_resolves_key_with_empty_env_var(
            self, tmp_db, discussion_with_entities):
        disc = discussion_with_entities
        mod = disc.moderator
        assert mod.ai_config is not None
        calls = []

        def key_resolver(provider_id, env_var):
            calls.append((provider_id, env_var))
            return "resolved-key"

        with patch("consensus.methods.recommender.MethodRecommender") as MockRec, \
             patch("consensus.ai_client.AIClient") as MockClient:
            MockRec.return_value.recommend = AsyncMock(return_value=[])
            MockClient.return_value.close = AsyncMock()
            await run_triage_recommender(disc, mod, key_resolver)

        assert calls == [(mod.ai_config.provider_id, "")]


class TestCalculateDiscussionCost:
    """Tests for the calculate_discussion_cost helper."""

    def test_empty_messages(self):
        """Discussion with no messages returns 0."""
        disc = Discussion()
        assert calculate_discussion_cost(disc) == 0.0

    def test_sums_costs(self):
        """Sums cost from all messages."""
        disc = Discussion(messages=[
            Message(entity_id=1, entity_name="A", content="x",
                    role=MessageRole.PARTICIPANT, cost=0.05),
            Message(entity_id=2, entity_name="B", content="y",
                    role=MessageRole.PARTICIPANT, cost=0.10),
        ])
        assert abs(calculate_discussion_cost(disc) - 0.15) < 1e-9

    def test_none_costs_treated_as_zero(self):
        """Messages with cost=None (human messages) are treated as $0."""
        disc = Discussion(messages=[
            Message(entity_id=1, entity_name="A", content="x",
                    role=MessageRole.PARTICIPANT, cost=None),
            Message(entity_id=2, entity_name="B", content="y",
                    role=MessageRole.PARTICIPANT, cost=0.10),
        ])
        assert abs(calculate_discussion_cost(disc) - 0.10) < 1e-9


class TestCostLimitEnforcement:
    """Tests for cost limit checks in generate_ai_turn."""

    @pytest.mark.asyncio
    async def test_preflight_blocks_when_over_limit(
        self, tmp_db, discussion_with_entities
    ):
        """generate_ai_turn returns cost_limit_reached when budget exceeded."""
        disc = discussion_with_entities
        disc.cost_limit = 0.50
        # Add messages that exceed the limit
        disc.messages = [
            Message(entity_id=1, entity_name="A", content="x",
                    role=MessageRole.PARTICIPANT, cost=0.30),
            Message(entity_id=2, entity_name="B", content="y",
                    role=MessageRole.PARTICIPANT, cost=0.25),
        ]
        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = MagicMock()
        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)
        assert result["cost_limit_reached"] is True
        assert result["total_cost"] >= 0.50

    @pytest.mark.asyncio
    async def test_preflight_allows_when_under_limit(
        self, tmp_db, discussion_with_entities
    ):
        """generate_ai_turn proceeds normally when under budget."""
        disc = discussion_with_entities
        disc.cost_limit = 10.0
        disc.messages = [
            Message(entity_id=1, entity_name="A", content="x",
                    role=MessageRole.PARTICIPANT, cost=0.01),
        ]
        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = MagicMock()
        # Mock generate_turn to return a response
        mock_resp = MagicMock()
        mock_resp.content = "AI response"
        mock_resp.model = "test-model"
        mock_resp.prompt_tokens = 10
        mock_resp.completion_tokens = 20
        mock_resp.total_tokens = 30
        mock_resp.latency_ms = 100
        mock_resp.tool_calls = []
        mock_resp.warning = None
        moderator.generate_turn = AsyncMock(return_value=mock_resp)
        moderator.prompt_id = MagicMock(return_value=None)

        did = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.id = did

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)
        assert "cost_limit_reached" not in result
        assert "error" not in result

    @pytest.mark.asyncio
    async def test_structured_payload_routed(
        self, monkeypatch, tmp_db, discussion_with_entities
    ):
        """generate_ai_turn routes structured payloads to
        process_structured_response (issue #23)."""
        import consensus.methods as methods_registry
        from consensus.ai_client import AIResponse
        from consensus.methods.base import (
            DiscussionMethod, Phase, ProcessedResponse,
        )
        from consensus.methods.phase_handler import PhaseHandler
        from consensus.moderator import Moderator

        calls = {}

        class _Handler(PhaseHandler):
            phase = Phase("p", "P")
            requires_structured_output = True

            def get_system_prompt(self, entity, discussion):
                return ""

            def get_turn_prompt(self, entity, discussion):
                return ""

            def process_structured_response(self, payload, entity,
                                            discussion):
                calls["payload"] = payload
                return ProcessedResponse(display_content="structured!")

            def process_response(self, content, entity, discussion):
                calls["free_text"] = content
                return ProcessedResponse(display_content=content)

        class _M(DiscussionMethod):
            name = "_test_routing"
            display_name = "Routing"
            description = "test"
            phase_handlers = (_Handler(),)

        disc = discussion_with_entities
        disc.discussion_method = "_test_routing"
        disc.method_state = _M().init_state(disc)
        monkeypatch.setitem(methods_registry._METHODS,
                            "_test_routing", _M)
        did = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.id = did

        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = Moderator(disc, tmp_db)
        moderator.generate_turn = AsyncMock(return_value=AIResponse(
            content="", structured_output={"estimate": 3}))
        moderator.prompt_id = MagicMock(return_value=None)

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert calls["payload"] == {"estimate": 3}
        assert "free_text" not in calls
        assert result["content"] == "structured!"

    @pytest.mark.asyncio
    async def test_no_limit_when_zero(
        self, tmp_db, discussion_with_entities
    ):
        """cost_limit=0 means unlimited — no blocking even with high costs."""
        disc = discussion_with_entities
        disc.cost_limit = 0.0
        disc.messages = [
            Message(entity_id=1, entity_name="A", content="x",
                    role=MessageRole.PARTICIPANT, cost=999.99),
        ]
        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = MagicMock()
        mock_resp = MagicMock()
        mock_resp.content = "AI response"
        mock_resp.model = "test-model"
        mock_resp.prompt_tokens = 10
        mock_resp.completion_tokens = 20
        mock_resp.total_tokens = 30
        mock_resp.latency_ms = 100
        mock_resp.tool_calls = []
        mock_resp.warning = None
        moderator.generate_turn = AsyncMock(return_value=mock_resp)
        moderator.prompt_id = MagicMock(return_value=None)

        did = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.id = did

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)
        assert "cost_limit_reached" not in result


class TestStructuredOutputFlowRouting:
    """End-to-end routing of structured turns through generate_ai_turn
    (issue #23 review follow-ups)."""

    def _install_method(self, monkeypatch, disc, name):
        """Register a hybrid test method and return its call recorder.

        ``name`` must be unique per test: get_method() caches instances
        in _INSTANCES, which monkeypatch does not restore.
        """
        import consensus.methods as methods_registry
        from consensus.methods.base import (
            DiscussionMethod, Phase, ProcessedResponse,
        )
        from consensus.methods.phase_handler import PhaseHandler

        calls = {}

        class _Handler(PhaseHandler):
            phase = Phase("p", "P")
            requires_structured_output = True

            def get_system_prompt(self, entity, discussion):
                return ""

            def get_turn_prompt(self, entity, discussion):
                return ""

            def process_structured_response(self, payload, entity,
                                            discussion):
                calls["payload"] = payload
                return ProcessedResponse(display_content="structured!")

            def process_response(self, content, entity, discussion):
                calls["free_text"] = content
                return ProcessedResponse(display_content=content)

        class _M(DiscussionMethod):
            display_name = "Flow Routing"
            description = "test"
            phase_handlers = (_Handler(),)

        _M.name = name
        disc.discussion_method = name
        disc.method_state = _M().init_state(disc)
        monkeypatch.setitem(methods_registry._METHODS, name, _M)
        return calls

    def _moderator(self, disc, tmp_db, resp=None, error=None):
        from consensus.moderator import Moderator

        moderator = Moderator(disc, tmp_db)
        if error is not None:
            moderator.generate_turn = AsyncMock(side_effect=error)
        else:
            moderator.generate_turn = AsyncMock(return_value=resp)
        moderator.prompt_id = MagicMock(return_value=None)
        return moderator

    @pytest.mark.asyncio
    async def test_pass_content_beside_payload_is_not_a_pass(
        self, monkeypatch, tmp_db, discussion_with_entities
    ):
        """'PASS' as side content next to a validated tool call must not
        discard the structured payload."""
        from consensus.ai_client import AIResponse

        disc = discussion_with_entities
        calls = self._install_method(monkeypatch, disc,
                                     "_test_flow_pass")
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)

        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = self._moderator(disc, tmp_db, resp=AIResponse(
            content="PASS", structured_output={"estimate": 3}))

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert calls["payload"] == {"estimate": 3}
        assert "passed" not in result
        assert result["content"] == "structured!"

    @pytest.mark.asyncio
    async def test_fallback_free_text_routed_with_warning(
        self, monkeypatch, tmp_db, discussion_with_entities
    ):
        """Exhausted retries (structured_output=None + warning) fall back
        to process_response and surface the warning to the user."""
        from consensus.ai_client import AIResponse

        disc = discussion_with_entities
        calls = self._install_method(monkeypatch, disc,
                                     "_test_flow_fallback")
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)

        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = self._moderator(disc, tmp_db, resp=AIResponse(
            content="prose only", structured_output=None,
            warning="could not produce a valid output"))

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert calls["free_text"] == "prose only"
        assert "payload" not in calls
        assert result["warning"] == "could not produce a valid output"

    @pytest.mark.asyncio
    async def test_structured_output_error_skips_participant(
        self, monkeypatch, tmp_db, discussion_with_entities
    ):
        """A runtime StructuredOutputError posts a visible skip notice
        with the actionable message in the error field."""
        from consensus.structured_output import StructuredOutputError

        disc = discussion_with_entities
        self._install_method(monkeypatch, disc, "_test_flow_error")
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)

        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = self._moderator(disc, tmp_db, error=StructuredOutputError(
            "model-x rejected the forced tool call"))

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert result["skipped"] is True
        assert "model-x rejected the forced tool call" in result["error"]

    @pytest.mark.asyncio
    async def test_http_error_detail_shown_in_skip_notice(
        self, monkeypatch, tmp_db, discussion_with_entities
    ):
        """The provider's error body (e.g. an insufficient-balance
        rejection) must appear in the visible skip notice, not just the
        exception class name (golden rule 6)."""
        disc = discussion_with_entities
        self._install_method(monkeypatch, disc, "_test_flow_http_error")
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)

        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = self._moderator(disc, tmp_db, error=_http_status_error(
            429, '{"error":{"code":"1113","message":"Insufficient balance"}}'))

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert result["skipped"] is True
        assert "HTTP 429: Insufficient balance" in result["content"]
        assert "HTTP 429: Insufficient balance" in result["error"]


def _http_status_error(status_code: int, body: str):
    """Build a real httpx.HTTPStatusError carrying ``body``."""
    import httpx

    request = httpx.Request("POST", "https://api.example.com/chat")
    response = httpx.Response(status_code, text=body, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status_code}", request=request, response=response)


class TestEmptyTurnOutput:
    """A model that spends its whole completion budget on hidden
    reasoning returns no visible text (observed: claude-sonnet-5 at
    max_tokens=1024 in a 43k-token premortem context) — the turn must
    render an explanatory notice, never a silent empty bubble."""

    @pytest.mark.asyncio
    async def test_empty_model_output_gets_visible_notice(
        self, tmp_db, discussion_with_entities
    ):
        from consensus.ai_client import AIResponse
        from consensus.moderator import Moderator

        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = Moderator(disc, tmp_db)
        moderator.generate_turn = AsyncMock(return_value=AIResponse(
            content="   ", model="claude-sonnet-5",
            completion_tokens=1024, total_tokens=43433,
            finish_reason="length"))
        moderator.prompt_id = MagicMock(return_value=None)

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert "produced no visible output" in result["content"]
        assert "max_tokens" in result["content"]
        assert "max_tokens" in result["warning"]

    @pytest.mark.asyncio
    async def test_empty_output_without_length_cap_still_noticed(
        self, tmp_db, discussion_with_entities
    ):
        from consensus.ai_client import AIResponse
        from consensus.moderator import Moderator

        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        pricing = PricingCache(tmp_db.conn, tmp_db._lock)
        moderator = Moderator(disc, tmp_db)
        moderator.generate_turn = AsyncMock(return_value=AIResponse(
            content="", model="some-model", finish_reason="stop"))
        moderator.prompt_id = MagicMock(return_value=None)

        result = await generate_ai_turn(disc, moderator, tmp_db, pricing)

        assert "produced no visible output" in result["content"]
        assert result["warning"]


    @pytest.mark.asyncio
    @pytest.mark.parametrize("finish_reason, capped", [
        ("stop", False), ("length", True)])
    async def test_rejected_tool_calls_are_not_called_no_output(
        self, tmp_db, discussion_with_entities, scripted_llm,
        finish_reason, capped,
    ):
        """Three rejected submissions are output, and the transcript says
        why they were refused (#206). Real moderator and method."""
        from consensus.methods import get_method
        from consensus.moderator import Moderator

        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "delphi"
        disc.method_state = get_method("delphi").init_state(disc)
        scripted_llm.finish_reason = finish_reason
        scripted_llm.replies = [
            {"content": "", "tool_calls": [tool_call("submit_estimate")]}
            for _ in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS)]

        result = await generate_ai_turn(
            disc, Moderator(disc, tmp_db), tmp_db,
            PricingCache(tmp_db.conn, tmp_db._lock))

        assert "error" not in result
        assert len(scripted_llm.payloads) == MAX_STRUCTURED_OUTPUT_ATTEMPTS
        assert "no visible output" not in result["content"]
        assert "rejected" in result["content"]
        reason = scripted_llm.payloads[-1]["messages"][-1]["content"]
        reason = reason.removeprefix("Rejected: ").split(" Call ")[0]
        assert reason in result["content"]
        assert reason in result["warning"]
        assert ("max_tokens" in result["content"]) is capped
        assert disc.messages[-1].content == result["content"]


    @pytest.mark.asyncio
    async def test_rejection_is_told_when_the_text_is_used_instead(
        self, tmp_db, discussion_with_entities, scripted_llm,
    ):
        """The warning is a toast only; MCP and evaluation runs and a
        reloaded discussion have just the transcript."""
        from consensus.methods import get_method
        from consensus.moderator import Moderator

        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "delphi"
        disc.method_state = get_method("delphi").init_state(disc)
        scripted_llm.replies = [
            {"content": "My estimate follows.",
             "tool_calls": [tool_call("submit_estimate")]}
            for _ in range(MAX_STRUCTURED_OUTPUT_ATTEMPTS)]

        result = await generate_ai_turn(
            disc, Moderator(disc, tmp_db), tmp_db,
            PricingCache(tmp_db.conn, tmp_db._lock))

        assert "My estimate follows." in result["content"]
        assert "submitted output that was rejected" in result["content"]


    @pytest.mark.asyncio
    async def test_blank_turn_in_an_evidence_phase_is_noticed(
        self, tmp_db, discussion_with_entities, scripted_llm,
    ):
        """The evidence note must not pass for output."""
        from consensus.methods import get_method
        from consensus.moderator import Moderator

        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "double_crux"
        disc.method_state = get_method("double_crux").init_state(disc)
        disc.method_state["current_phase"] = "test_crux"
        scripted_llm.replies = [{"content": ""}]

        result = await generate_ai_turn(
            disc, Moderator(disc, tmp_db), tmp_db,
            PricingCache(tmp_db.conn, tmp_db._lock))

        assert "error" not in result
        assert result["content"].startswith("*")
        assert "produced no visible output" in result["content"]


class TestCompleteTurnSummaryError:
    """A failed moderator summary must return the provider's message so
    the frontend can show it — not just str(HTTPStatusError), which
    omits the response body (golden rule 6)."""

    @pytest.mark.asyncio
    async def test_summary_failure_error_carries_provider_detail(
        self, tmp_db, discussion_with_entities
    ):
        from consensus.moderator import Moderator

        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        moderator = Moderator(disc, tmp_db)
        moderator.generate_summary = AsyncMock(side_effect=_http_status_error(
            429, '{"error":{"code":"1113","message":"Insufficient balance"}}'))
        pricing = PricingCache(tmp_db.conn, tmp_db._lock)

        result = await complete_turn(
            disc, moderator, tmp_db, pricing, get_state_fn=lambda: {})

        assert "HTTP 429: Insufficient balance" in result["error"]


class TestDescribeTurnError:
    """describe_turn_error must surface the provider's message, not just
    the exception class name (golden rule 6)."""

    def test_http_error_extracts_json_error_message(self):
        exc = _http_status_error(
            429, '{"error":{"code":"1113","message":"Insufficient balance"}}')
        assert describe_turn_error(exc) == "HTTP 429: Insufficient balance"

    def test_http_error_with_string_error_field(self):
        exc = _http_status_error(401, '{"error":"Invalid API key"}')
        assert describe_turn_error(exc) == "HTTP 401: Invalid API key"

    def test_http_error_falls_back_to_raw_body(self):
        exc = _http_status_error(502, "Bad Gateway")
        assert describe_turn_error(exc) == "HTTP 502: Bad Gateway"

    def test_http_error_with_empty_body_uses_str(self):
        exc = _http_status_error(500, "")
        assert describe_turn_error(exc) == "HTTP 500"

    def test_http_error_truncates_long_body(self):
        exc = _http_status_error(400, "x" * 1000)
        detail = describe_turn_error(exc)
        assert len(detail) <= 200 + len("HTTP 400: ")

    def test_plain_exception_uses_message(self):
        assert describe_turn_error(ValueError("boom")) == "boom"

    def test_empty_message_falls_back_to_class_name(self):
        assert describe_turn_error(RuntimeError()) == "RuntimeError"


class TestSwitchDiscussionMethodToolCapability:
    """Runtime method switching must honour the same tool-capability gate
    as discussion setup (issue #23) — Triage's handoff to a chosen method
    must not bypass it."""

    def _prepare(self, disc, tmp_db):
        """Give the discussion an id and a starting method/state so a
        successful switch would have something to mutate."""
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "triage"
        disc.method_state = {"chosen_method": "delphi"}
        disc.messages = []
        return disc

    def test_blocks_structured_target_with_non_tool_capable_model(
        self, tmp_db, discussion_with_entities, monkeypatch
    ):
        """Switching into delphi (structured) with a model known to lack
        tool support returns an error and leaves method/state/messages
        untouched."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc = self._prepare(discussion_with_entities, tmp_db)
        original_state = dict(disc.method_state)

        result = switch_discussion_method(disc, tmp_db, "delphi")

        assert "error" in result
        assert "test-model" in result["error"]
        assert disc.discussion_method == "triage"
        assert disc.method_state == original_state
        assert disc.messages == []

    def test_allows_unknown_capability(
        self, tmp_db, discussion_with_entities, monkeypatch
    ):
        """No pricing data (e.g. a local model) still allows the switch."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        disc = self._prepare(discussion_with_entities, tmp_db)

        result = switch_discussion_method(disc, tmp_db, "delphi")

        assert "error" not in result
        assert disc.discussion_method == "delphi"

    def test_allows_unstructured_target_with_non_tool_capable_model(
        self, tmp_db, discussion_with_entities, monkeypatch
    ):
        """A target method with no structured phases is never blocked,
        even with a known non-tool-capable model."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc = self._prepare(discussion_with_entities, tmp_db)

        result = switch_discussion_method(disc, tmp_db, "open_discussion")

        assert "error" not in result
        assert disc.discussion_method == "open_discussion"

    def test_blocked_switch_reports_blocked_entities(
        self, tmp_db, discussion_with_entities, monkeypatch
    ):
        """The gate error carries the structured offender list the
        recovery dialog needs (spec 2026-07-17)."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc = self._prepare(discussion_with_entities, tmp_db)

        result = switch_discussion_method(disc, tmp_db, "delphi")

        assert result["blocked_entities"] == [{
            "entity_id": disc.entities[0].id,
            "name": "Alice",
            "model": "test-model",
        }]


def _make_triage_pipeline(tmp_db, sample_provider):
    """Active triage discussion at the confirm phase, driven by a
    human moderator, with one AI panel member (model 'test-model').

    Returns (discussion, moderator_entity, Moderator, PricingCache).
    Mirrors the pipeline pattern in tests/test_belief_diffusion_abort.py.
    """
    from consensus.methods import get_method
    from consensus.moderator import Moderator

    mod_id = tmp_db.add_entity("Mod", "human", "#123456")
    ai_id = tmp_db.add_entity(
        "Alice", "ai", "#ff0000", sample_provider,
        "test-model", 0.5, 512, "You are Alice.",
    )
    mod = Entity.from_db_row(tmp_db.get_entity(mod_id))
    ai = Entity.from_db_row(tmp_db.get_entity(ai_id))
    disc = Discussion(
        topic="Which method fits?",
        entities=[mod, ai],
        moderator_id=mod.id,
        turn_order=[mod.id],
        base_turn_order=[ai.id],
        current_turn_index=0,
        turn_number=5,
        is_active=True,
        status="active",
        discussion_method="triage",
    )
    disc.id = tmp_db.create_discussion(disc.topic, mod.id)
    disc.method_state = get_method("triage").init_state(disc)
    disc.method_state["current_phase"] = "confirm"
    # The confirm handler re-parses the moderator's message; the
    # recommended_method fallback keeps the choice deterministic.
    disc.method_state["chosen_method"] = "delphi"
    disc.method_state["recommended_method"] = "delphi"
    moderator = Moderator(disc, tmp_db)
    pricing = PricingCache(tmp_db.conn, tmp_db._lock)
    return disc, mod, moderator, pricing


async def _drive_turn(disc, mod, moderator, tmp_db, pricing):
    """One human-moderator turn through the real pipeline."""
    submitted = submit_human_message(
        disc, tmp_db, mod.id, "Yes, proceed with the recommendation.",
    )
    assert "error" not in submitted
    result = await complete_turn(
        disc, moderator, tmp_db, pricing,
        get_state_fn=lambda: {},
        moderator_summary="Noted.",
    )
    return result


def _blocked_notices(disc):
    """System messages announcing the blocked switch."""
    return [m for m in disc.messages
            if m.role == MessageRole.SYSTEM
            and "could not be adopted" in m.content]


class TestCompleteTurnBlockedTriageSwitch:
    """A triage switch blocked by the tool-capability gate must be loud
    AND recoverable: logged, posted into the transcript, returned as
    ``method_switch_blocked`` (never ``method_complete``), the pending
    switch persisted, and the discussion auto-paused so the user can
    fix the model and retry (spec 2026-07-17)."""

    @pytest.mark.asyncio
    async def test_blocked_switch_is_loud(
        self, tmp_db, sample_provider, monkeypatch, caplog,
    ):
        """A blocked switch returns method_switch_blocked + switch_error,
        logs a warning, and posts an explanatory system message."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc, mod, moderator, pricing = _make_triage_pipeline(
            tmp_db, sample_provider)

        with caplog.at_level(logging.WARNING,
                             logger="consensus.app_discussion_flow"):
            result = await _drive_turn(
                disc, mod, moderator, tmp_db, pricing)

        assert result.get("method_switch_blocked") is True
        assert "method_complete" not in result
        assert result["target_method"] == "delphi"
        assert "test-model" in result["switch_error"]
        assert result["blocked_entities"][0]["model"] == "test-model"
        assert disc.discussion_method == "triage"
        assert any("test-model" in rec.message for rec in caplog.records)
        notices = _blocked_notices(disc)
        assert len(notices) == 1
        assert "test-model" in notices[0].content

    @pytest.mark.asyncio
    async def test_blocked_switch_pauses_and_persists_pending(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """The discussion auto-pauses and the pending switch survives in
        the DB row, so the recovery dialog can reappear after a reload."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc, mod, moderator, pricing = _make_triage_pipeline(
            tmp_db, sample_provider)

        await _drive_turn(disc, mod, moderator, tmp_db, pricing)

        assert disc.status == "paused"
        assert disc.is_active is False
        pending = disc.method_state["_pending_method_switch"]
        assert pending["target_method"] == "delphi"
        assert "test-model" in pending["switch_error"]
        assert pending["blocked_entities"][0]["name"] == "Alice"
        stored = json.loads(
            tmp_db.get_discussion(disc.id)["method_state"])
        assert stored["_pending_method_switch"]["target_method"] == "delphi"

    @pytest.mark.asyncio
    async def test_blocked_switch_notice_posted_only_once(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """A manual resume without fixing anything re-blocks (and
        re-pauses) but must not repost the transcript notice."""
        from consensus.app_discussion_state import resume_discussion

        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc, mod, moderator, pricing = _make_triage_pipeline(
            tmp_db, sample_provider)

        result = await _drive_turn(disc, mod, moderator, tmp_db, pricing)
        assert result.get("method_switch_blocked") is True

        resume_discussion(disc, tmp_db)
        result = await complete_turn(
            disc, moderator, tmp_db, pricing,
            get_state_fn=lambda: {},
            moderator_summary="Noted.",
        )
        assert result.get("method_switch_blocked") is True
        assert disc.status == "paused"
        assert len(_blocked_notices(disc)) == 1, (
            "the blocked-switch notice was posted more than once")

    @pytest.mark.asyncio
    async def test_blocked_switch_to_different_method_posts_new_notice(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """The once-only dedup stays per target method: a later blocked
        switch to a different method is new information."""
        from consensus.app_discussion_state import resume_discussion

        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc, mod, moderator, pricing = _make_triage_pipeline(
            tmp_db, sample_provider)

        result = await _drive_turn(disc, mod, moderator, tmp_db, pricing)
        assert result.get("method_switch_blocked") is True
        assert len(_blocked_notices(disc)) == 1

        resume_discussion(disc, tmp_db)
        disc.method_state["chosen_method"] = "ach"
        disc.method_state["recommended_method"] = "ach"
        result = await complete_turn(
            disc, moderator, tmp_db, pricing,
            get_state_fn=lambda: {},
            moderator_summary="Noted.",
        )
        assert result.get("method_switch_blocked") is True
        assert result["target_method"] == "ach"
        notices = _blocked_notices(disc)
        assert len(notices) == 2
        assert "Analysis of Competing Hypotheses" in notices[1].content

    @pytest.mark.asyncio
    async def test_unknown_capability_switch_unchanged(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """No pricing data (e.g. a local model): the switch proceeds."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        disc, mod, moderator, pricing = _make_triage_pipeline(
            tmp_db, sample_provider)

        result = await _drive_turn(disc, mod, moderator, tmp_db, pricing)

        assert result.get("method_switched") is True
        assert "switch_error" not in result
        assert disc.discussion_method == "delphi"
        assert _blocked_notices(disc) == []


class TestRetryMethodSwitch:
    """retry_method_switch — blocked-switch recovery (spec 2026-07-17)."""

    async def _block(self, tmp_db, sample_provider, monkeypatch):
        """Drive a triage discussion into the blocked-paused state."""
        monkeypatch.setattr(tmp_db.pricing, "refresh", lambda: False)
        _insert_model(tmp_db, "test/test-model", "temperature,top_p")
        disc, mod, moderator, pricing = _make_triage_pipeline(
            tmp_db, sample_provider)
        result = await _drive_turn(disc, mod, moderator, tmp_db, pricing)
        assert result.get("method_switch_blocked") is True
        assert disc.status == "paused"
        return disc

    @pytest.mark.asyncio
    async def test_retry_succeeds_after_model_fix(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """Fixing the profile's model and retrying switches the method,
        refreshes the in-memory config, and resumes the discussion."""
        disc = await self._block(tmp_db, sample_provider, monkeypatch)
        _insert_model(tmp_db, "test/good-model", "temperature,tools")
        ai = next(e for e in disc.entities
                  if e.entity_type == EntityType.AI)
        tmp_db.update_entity(ai.id, model="good-model")

        result = retry_method_switch(disc, tmp_db, get_state_fn=lambda: {})

        assert result.get("method_switched") is True
        assert result["new_method"]["name"] == "delphi"
        assert disc.discussion_method == "delphi"
        assert ai.ai_config.model == "good-model"
        assert disc.status == "active"
        assert disc.is_active is True
        assert "_pending_method_switch" not in disc.method_state
        # The discussion is positioned to run under the new method:
        # delphi's first phase, rotation restarted (spec: "next turn
        # runs under the new method").
        assert disc.method_state["current_phase"] == "estimate"
        assert disc.current_turn_index == 0
        assert disc.turn_order == [ai.id]

    @pytest.mark.asyncio
    async def test_retry_still_blocked(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """Retrying without fixing anything stays paused, keeps the
        pending record fresh, and posts no duplicate notice."""
        disc = await self._block(tmp_db, sample_provider, monkeypatch)

        result = retry_method_switch(disc, tmp_db, get_state_fn=lambda: {})

        assert result.get("method_switch_blocked") is True
        assert "test-model" in result["switch_error"]
        assert disc.status == "paused"
        assert disc.discussion_method == "triage"
        pending = disc.method_state["_pending_method_switch"]
        assert pending["target_method"] == "delphi"
        assert len(_blocked_notices(disc)) == 1

    @pytest.mark.asyncio
    async def test_retry_from_resumed_discussion_repauses_on_failure(
        self, tmp_db, sample_provider, monkeypatch,
    ):
        """A failed retry after a manual resume must re-pause so turns
        cannot keep generating behind the recovery dialog."""
        from consensus.app_discussion_state import resume_discussion

        disc = await self._block(tmp_db, sample_provider, monkeypatch)
        resume_discussion(disc, tmp_db)
        assert disc.status == "active"

        result = retry_method_switch(disc, tmp_db, get_state_fn=lambda: {})

        assert result.get("method_switch_blocked") is True
        assert disc.status == "paused"

    def test_no_pending_returns_error(
        self, tmp_db, discussion_with_entities,
    ):
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "triage"

        result = retry_method_switch(disc, tmp_db, get_state_fn=lambda: {})

        assert "error" in result

    def test_non_triage_returns_error(
        self, tmp_db, discussion_with_entities,
    ):
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "delphi"
        disc.method_state["_pending_method_switch"] = {
            "target_method": "ach", "switch_error": "x",
            "blocked_entities": [],
        }

        result = retry_method_switch(disc, tmp_db, get_state_fn=lambda: {})

        assert "error" in result

    def test_concluded_returns_error(
        self, tmp_db, discussion_with_entities,
    ):
        disc = discussion_with_entities
        disc.id = tmp_db.create_discussion(disc.topic, disc.moderator_id)
        disc.discussion_method = "triage"
        disc.status = "concluded"
        disc.method_state["_pending_method_switch"] = {
            "target_method": "delphi", "switch_error": "x",
            "blocked_entities": [],
        }

        result = retry_method_switch(disc, tmp_db, get_state_fn=lambda: {})

        assert "error" in result
