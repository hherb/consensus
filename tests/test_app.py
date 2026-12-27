"""Tests for consensus.app — discussion lifecycle, entity management, state."""

import asyncio
import json
from unittest.mock import AsyncMock, patch, MagicMock

import pytest

from consensus.app import ConsensusApp
from consensus.models import (
    Discussion, Entity, EntityType, Message, MessageRole,
)
from consensus.ai_client import AIResponse


@pytest.fixture
def app(tmp_path):
    """Create a ConsensusApp with a temporary database."""
    db_path = str(tmp_path / "app_test.db")
    return ConsensusApp(db_path=db_path)


@pytest.fixture
def app_with_entities(app):
    """Create an app with a provider, moderator, and two participants."""
    pid = app.db.add_provider("Local", "http://localhost:11434/v1", "")
    mod_id = app.db.add_entity("Moderator", "ai", "#aaa", pid, "llama3", 0.5, 512, "")
    p1_id = app.db.add_entity("Alice", "ai", "#bbb", pid, "llama3", 0.7, 1024, "")
    p2_id = app.db.add_entity("Bob", "human", "#ccc")

    app.add_to_discussion(mod_id, is_moderator=True)
    app.add_to_discussion(p1_id)
    app.add_to_discussion(p2_id)
    app.set_topic("Should AI be regulated?")
    return app, mod_id, p1_id, p2_id


# --- State management ---

class TestRecommendMethodKeyResolution:
    """recommend_method resolves the moderator's API key via the resolver's
    DB lookup, not a non-existent ``AIConfig.api_key_env`` attribute that
    raises AttributeError at runtime (#59)."""

    @pytest.mark.asyncio
    async def test_resolves_key_without_api_key_env_attribute(
            self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        calls = []
        real_resolver = app._resolve_key_for_moderator

        def spy(provider_id, env_var):
            calls.append((provider_id, env_var))
            return real_resolver(provider_id, env_var)

        app._resolve_key_for_moderator = spy
        with patch("consensus.app_discussion_setup.recommend_method",
                   new=AsyncMock(return_value=[])), \
             patch("consensus.ai_client.AIClient") as MockClient:
            MockClient.return_value.close = AsyncMock()
            result = await app.recommend_method("topic", "")
        assert result == {"recommendations": []}
        # Pin the contract, not just the absence of an AttributeError: the
        # empty env var is what makes the resolver fall back to its DB lookup.
        mod = app.discussion.moderator
        assert calls == [(mod.ai_config.provider_id, "")]


class TestRecommendMethodFailure:
    """A failed recommendation shows no raw exception text (#157)."""

    @staticmethod
    async def _recommend_failing_with(app, cause):
        from consensus.methods.recommender import RecommenderError

        async def fail(*args, **kwargs):
            raise RecommenderError("wrapped") from cause

        with patch("consensus.app_discussion_setup.recommend_method",
                   new=fail):
            return await app.recommend_method("topic", "")

    @pytest.mark.asyncio
    async def test_provider_error_keeps_its_body_not_its_url(
            self, app_with_entities):
        import httpx
        app = app_with_entities[0]
        request = httpx.Request("POST", "https://api.example.com/v1?key=SECRET")
        response = httpx.Response(
            401, text='{"error":{"message":"Invalid key"}}', request=request)
        cause = httpx.HTTPStatusError("401 for https://api.example.com/v1?key=SECRET",
                                      request=request, response=response)
        result = await self._recommend_failing_with(app, cause)
        assert result == {"error": "HTTP 401: Invalid key"}

    @pytest.mark.asyncio
    async def test_internal_error_names_only_its_class(self, app_with_entities):
        import sqlite3
        app = app_with_entities[0]
        cause = sqlite3.OperationalError("unable to open /srv/s/abc.db")
        result = await self._recommend_failing_with(app, cause)
        assert result == {
            "error": "OperationalError (details in the application log)"}


class TestGetState:
    def test_initial_state(self, app):
        state = app.get_state()
        assert state["topic"] == ""
        assert state["entities"] == []
        assert state["is_active"] is False
        assert "providers" in state
        assert "prompts" in state


class TestPendingMethodSwitchState:
    """get_state exposes a pending blocked method switch so the
    recovery dialog survives reload/reconnect (spec 2026-07-17)."""

    _PENDING = {
        "target_method": "delphi",
        "switch_error": "model lacks tool support",
        "blocked_entities": [
            {"entity_id": 2, "name": "Alice", "model": "llama3"},
        ],
    }

    def test_exposed_while_pending(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        app.discussion.discussion_method = "triage"
        app.discussion.method_state["_pending_method_switch"] = dict(
            self._PENDING)

        pending = app.get_state()["pending_method_switch"]

        assert pending["target_method"] == "delphi"
        assert pending["blocked_entities"][0]["name"] == "Alice"

    def test_none_when_absent(self, app_with_entities):
        app, *_ = app_with_entities
        app.discussion.discussion_method = "triage"

        assert app.get_state()["pending_method_switch"] is None

    def test_none_for_non_triage_method(self, app_with_entities):
        """A stale record under a non-triage method is not exposed —
        after a successful switch there is nothing to recover."""
        app, *_ = app_with_entities
        app.discussion.discussion_method = "delphi"
        app.discussion.method_state["_pending_method_switch"] = dict(
            self._PENDING)

        assert app.get_state()["pending_method_switch"] is None

    def test_none_when_concluded(self, app_with_entities):
        """A concluded discussion must not resurface the recovery
        dialog after reload (final-review finding #1)."""
        app, *_ = app_with_entities
        app.discussion.discussion_method = "triage"
        app.discussion.status = "concluded"
        app.discussion.method_state["_pending_method_switch"] = dict(
            self._PENDING)

        assert app.get_state()["pending_method_switch"] is None


# --- Entity management ---

class TestEntityManagement:
    def test_save_and_retrieve_entity(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        result = app.save_entity("TestBot", "ai", provider_id=pid, model="m")
        assert result is not None
        assert result["name"] == "TestBot"

    def test_update_entity(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        result = app.save_entity("Bot", "ai", provider_id=pid)
        eid = result["id"]
        updated = app.save_entity("Bot2", "ai", entity_id=eid, provider_id=pid)
        assert updated["name"] == "Bot2"

    def test_delete_entity(self, app):
        eid = app.db.add_entity("Temp", "human", "#000")
        result = app.delete_entity(eid)
        entities = app.get_entities()
        assert eid not in [e["id"] for e in entities]


# --- Discussion setup ---

class TestDiscussionSetup:
    def test_add_to_discussion(self, app):
        eid = app.db.add_entity("Alice", "human", "#000")
        result = app.add_to_discussion(eid)
        assert result["name"] == "Alice"
        assert len(app.discussion.entities) == 1

    def test_add_duplicate_to_discussion(self, app):
        eid = app.db.add_entity("Alice", "human", "#000")
        app.add_to_discussion(eid)
        result = app.add_to_discussion(eid)
        assert "error" in result

    def test_add_nonexistent_entity(self, app):
        result = app.add_to_discussion(99999)
        assert "error" in result

    def test_add_as_moderator(self, app):
        eid = app.db.add_entity("Mod", "human", "#000")
        app.add_to_discussion(eid, is_moderator=True)
        assert app.discussion.moderator_id == eid

    def test_remove_from_discussion(self, app):
        eid = app.db.add_entity("Alice", "human", "#000")
        app.add_to_discussion(eid)
        result = app.remove_from_discussion(eid)
        assert result is True
        assert len(app.discussion.entities) == 0

    def test_remove_clears_moderator_id(self, app):
        eid = app.db.add_entity("Mod", "human", "#000")
        app.add_to_discussion(eid, is_moderator=True)
        app.remove_from_discussion(eid)
        assert app.discussion.moderator_id is None

    def test_set_topic(self, app):
        app.set_topic("New Topic")
        assert app.discussion.topic == "New Topic"


# --- Discussion lifecycle ---

class TestStartDiscussion:
    async def test_start_requires_topic(self, app):
        result = await app.start_discussion()
        assert "error" in result
        assert "topic" in result["error"].lower()

    async def test_start_requires_participants(self, app):
        app.set_topic("Test")
        result = await app.start_discussion()
        assert "error" in result
        assert "2 participants" in result["error"]

    async def test_start_requires_moderator(self, app):
        app.set_topic("Test")
        e1 = app.db.add_entity("A", "human", "#000")
        e2 = app.db.add_entity("B", "human", "#111")
        app.add_to_discussion(e1)
        app.add_to_discussion(e2)
        result = await app.start_discussion()
        assert "error" in result
        assert "moderator" in result["error"].lower()

    async def test_start_successful(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        result = await app.start_discussion()
        assert "error" not in result
        assert app.discussion.is_active is True
        assert app.discussion.status == "active"
        assert app.discussion.id > 0
        assert len(app.discussion.messages) == 1  # opening message
        assert app.discussion.turn_number == 1

    async def test_moderator_excluded_from_turn_order_by_default(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion(moderator_participates=False)
        assert mod_id not in app.discussion.turn_order
        assert p1_id in app.discussion.turn_order
        assert p2_id in app.discussion.turn_order

    async def test_moderator_included_when_participates(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion(moderator_participates=True)
        assert mod_id in app.discussion.turn_order


class TestSubmitHumanMessage:
    async def test_submit_on_turn(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        # First speaker should be p1 (Alice, AI) not Bob
        # Advance past AI to get to human
        app.discussion.current_turn_index = app.discussion.turn_order.index(p2_id)
        result = app.submit_human_message(p2_id, "Hello from Bob!")
        assert "error" not in result
        assert result["content"] == "Hello from Bob!"

    async def test_submit_not_on_turn(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        # p2 tries to speak when it's p1's turn
        if app.discussion.current_speaker.id != p2_id:
            result = app.submit_human_message(p2_id, "Out of turn!")
            assert "error" in result

    async def test_submit_unknown_entity(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        result = app.submit_human_message(99999, "Ghost!")
        assert "error" in result


class TestPauseResume:
    async def test_pause_active_discussion(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        result = app.pause_discussion()
        assert "error" not in result
        assert app.discussion.status == "paused"
        assert app.discussion.is_active is False

    async def test_pause_already_paused(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        app.pause_discussion()
        result = app.pause_discussion()
        assert "error" in result

    async def test_resume_paused_discussion(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        app.pause_discussion()
        result = app.resume_discussion()
        assert "error" not in result
        assert app.discussion.status == "active"
        assert app.discussion.is_active is True

    async def test_resume_not_paused(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        result = app.resume_discussion()
        assert "error" in result


class TestRetryMethodSwitchWrapper:
    """ConsensusApp.retry_method_switch delegates and refreshes state."""

    def test_error_without_pending(self, app_with_entities):
        app, *_ = app_with_entities
        result = app.retry_method_switch()
        assert "error" in result


class TestConcludeDiscussion:
    @pytest.mark.asyncio
    async def test_conclude_marks_discussion_done(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        # Mock AI conclusion generation
        with patch.object(app.moderator, 'generate_conclusion',
                          new_callable=AsyncMock,
                          return_value=AIResponse(content="Final thoughts.")):
            result = await app.conclude_discussion()
        assert app.discussion.status == "concluded"
        assert app.discussion.is_active is False


class TestReset:
    async def test_reset_clears_state(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        app.reset()
        assert app.discussion.topic == ""
        assert app.discussion.entities == []
        assert app.discussion.is_active is False


class TestReopenDiscussion:
    @pytest.mark.asyncio
    async def test_reopen_concluded(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        with patch.object(app.moderator, 'generate_conclusion',
                          new_callable=AsyncMock,
                          return_value=AIResponse(content="Done.")):
            await app.conclude_discussion()

        result = app.reopen_discussion()
        assert "error" not in result
        assert app.discussion.status == "paused"

    async def test_reopen_not_concluded(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        result = app.reopen_discussion()
        assert "error" in result

    @pytest.mark.asyncio
    async def test_continue_concluded(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        original_max = app.discussion.max_rounds
        with patch.object(app.moderator, 'generate_conclusion',
                          new_callable=AsyncMock,
                          return_value=AIResponse(content="Done.")):
            await app.conclude_discussion()
        assert app.discussion.status == "concluded"

        result = app.continue_discussion("Let's explore this further")
        assert "error" not in result
        assert app.discussion.status == "active"
        assert app.discussion.is_active is True
        # User message should be in messages
        user_msgs = [m for m in app.discussion.messages
                     if m.content == "Let's explore this further"]
        assert len(user_msgs) == 1
        assert user_msgs[0].role == MessageRole.PARTICIPANT
        # If max_rounds was set, it should have increased
        if original_max > 0:
            assert app.discussion.max_rounds == original_max * 2

    @pytest.mark.asyncio
    async def test_continue_budget_scales_correctly(self, app_with_entities):
        """Budget should scale as original * n, not compound."""
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        original_max = app.discussion.max_rounds

        for i in range(3):
            with patch.object(app.moderator, 'generate_conclusion',
                              new_callable=AsyncMock,
                              return_value=AIResponse(content="Done.")):
                await app.conclude_discussion()
            app.continue_discussion(f"Continue round {i + 1}")

        if original_max > 0:
            # After 3 continuations: original * 4 (count starts at 1, increments each time)
            assert app.discussion.max_rounds == original_max * 4

    async def test_continue_not_concluded(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        result = app.continue_discussion("More please")
        assert "error" in result

    async def test_continue_empty_content(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        app.discussion.status = "concluded"
        result = app.continue_discussion("")
        assert "error" in result
        result = app.continue_discussion("   ")
        assert "error" in result


# --- Add/remove during active discussion ---

class TestLiveDiscussionManagement:
    async def test_add_entity_during_active_discussion(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        new_id = app.db.add_entity("Eve", "human", "#999")
        result = app.add_to_discussion(new_id)
        assert "error" not in result
        assert new_id in app.discussion.turn_order
        # Should have a system join message
        join_msgs = [m for m in app.discussion.messages
                     if "joined" in m.content]
        assert len(join_msgs) == 1

    async def test_cannot_remove_moderator_during_active(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        result = app.remove_from_discussion(mod_id)
        assert "error" in result

    async def test_remove_participant_during_active(self, app_with_entities):
        app, mod_id, p1_id, p2_id = app_with_entities
        await app.start_discussion()
        # Remove a participant who is NOT current speaker
        current = app.discussion.current_speaker
        remove_id = p2_id if current.id != p2_id else p1_id
        result = app.remove_from_discussion(remove_id)
        if isinstance(result, dict) and "error" in result:
            # Could be current speaker - that's also valid behavior
            pass
        else:
            assert result is True
            assert remove_id not in app.discussion.turn_order


# --- Turn index adjustment on removal ---

class TestTurnIndexAdjustment:
    async def test_removal_adjusts_turn_index(self, app):
        """Removing an entity before the current index keeps the speaker."""
        mod = app.db.add_entity("M", "human", "#333")
        e1 = app.db.add_entity("A", "human", "#000")
        e2 = app.db.add_entity("B", "human", "#111")
        e3 = app.db.add_entity("C", "human", "#222")
        app.set_topic("t")
        app.add_to_discussion(mod, is_moderator=True)
        for eid in (e1, e2, e3):
            app.add_to_discussion(eid)
        await app.start_discussion()
        assert app.discussion.turn_order == [e1, e2, e3]
        app.discussion.current_turn_index = 2  # pointing to e3

        app.remove_from_discussion(e1)  # remove before current index
        assert app.discussion.current_turn_index == 1
        assert app.discussion.current_speaker.id == e3


# --- BYOK key resolution ---

class TestBYOKResolution:
    def test_byok_key_takes_precedence(self, app):
        pid = app.db.add_provider("P", "http://x", "SOME_ENV_VAR")
        ConsensusApp.set_request_api_keys({str(pid): "byok-key-123"})
        key = app.resolve_provider_api_key(pid, "SOME_ENV_VAR")
        assert key == "byok-key-123"
        ConsensusApp.clear_request_api_keys()

    def test_env_var_fallback(self, app, monkeypatch):
        monkeypatch.setenv("MY_KEY", "env-key-456")
        pid = app.db.add_provider("P", "http://x", "MY_KEY")
        key = app.resolve_provider_api_key(pid, "MY_KEY")
        assert key == "env-key-456"

    def test_clear_removes_byok(self, app):
        ConsensusApp.set_request_api_keys({"1": "temp-key"})
        ConsensusApp.clear_request_api_keys()
        key = app.resolve_provider_api_key(1, "")
        assert key == ""


# --- Update callback ---

class TestUpdateCallback:
    def test_notify_calls_callback(self, app):
        calls = []
        app.set_update_callback(lambda state: calls.append(state))
        app.set_topic("Test")
        assert len(calls) == 1
        assert calls[0]["topic"] == "Test"


# --- Provider management ---

# --- Event emitter ---

class TestEventEmitter:
    def test_emit_calls_subscriber(self, app):
        received = []
        app.on("tool_progress", lambda data: received.append(data))
        app.emit("tool_progress", {"message": "Searching..."})
        assert len(received) == 1
        assert received[0]["message"] == "Searching..."

    def test_multiple_subscribers(self, app):
        a, b = [], []
        app.on("tool_progress", lambda d: a.append(d))
        app.on("tool_progress", lambda d: b.append(d))
        app.emit("tool_progress", {"x": 1})
        assert len(a) == 1 and len(b) == 1

    def test_off_removes_subscriber(self, app):
        received = []
        cb = lambda d: received.append(d)
        app.on("tool_progress", cb)
        app.off("tool_progress", cb)
        app.emit("tool_progress", {"x": 1})
        assert len(received) == 0

    def test_emit_unknown_event_no_error(self, app):
        app.emit("nonexistent", {})  # should not raise


# --- Provider management ---

class TestProviderManagement:
    def test_provider_redacts_api_key_env(self, app):
        pid = app.db.add_provider("P", "http://x", "SECRET_KEY")
        providers = app.get_providers()
        for p in providers:
            if p["id"] == pid:
                assert "api_key_env" not in p
                assert "has_key" in p
                break


# --- MCP Server Management ---

class TestMCPServerManagement:
    def test_add_mcp_server(self, app):
        result = app.add_mcp_server("Test Server", "Desc", "echo", ["hello"])
        assert result is not None
        assert result["name"] == "Test Server"
        assert result["command"] == "echo"
        assert result["args"] == ["hello"]

    def test_get_mcp_servers(self, app):
        app.add_mcp_server("S1", "D1", "cmd1")
        app.add_mcp_server("S2", "D2", "cmd2")
        assert len(app.get_mcp_servers()) == 2

    def test_update_mcp_server(self, app):
        result = app.add_mcp_server("Original", "Desc", "cmd")
        app.update_mcp_server(result["id"], name="Updated")
        servers = app.get_mcp_servers()
        assert any(s["name"] == "Updated" for s in servers)

    @pytest.mark.asyncio
    async def test_delete_mcp_server(self, app):
        result = app.add_mcp_server("ToDelete", "Desc", "cmd")
        await app.delete_mcp_server(result["id"])
        assert len(app.get_mcp_servers()) == 0

    def test_save_expert_definition(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        eid = app.db.add_entity("Expert1", "expert", "#000", pid, "m")
        srv = app.add_mcp_server("MCP1", "Desc", "cmd")
        result = app.save_expert_definition(eid, srv["id"], "analyze",
                                            "Expert analysis", {"depth": "deep"}, 120)
        assert result is not None
        assert result["tool_name"] == "analyze"
        assert result["default_arguments"] == {"depth": "deep"}

    def test_get_expert_definitions(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        eid = app.db.add_entity("Expert1", "expert", "#000", pid, "m")
        srv = app.add_mcp_server("MCP1", "Desc", "cmd")
        app.save_expert_definition(eid, srv["id"], "analyze")
        defs = app.get_expert_definitions()
        assert len(defs) == 1


# --- Consult Expert ---

class TestConsultExpert:
    @pytest.mark.asyncio
    async def test_consult_expert_tool_registered(self, app):
        tools = await app.tool_registry.list_all_tools()
        names = [t.name for t in tools]
        assert "consult_expert" in names

    @pytest.mark.asyncio
    async def test_consult_expert_unknown_expert(self, app):
        result = await app.consult_expert("nonexistent", "test query")
        assert result["is_error"] is True
        assert "not found" in result["content"].lower()

    @pytest.mark.asyncio
    async def test_consult_expert_no_mcp_config(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        app.db.add_entity("DrSmith", "expert", "#000", pid, "m")
        result = await app.consult_expert("DrSmith", "test query")
        assert result["is_error"] is True
        assert "no mcp configuration" in result["content"].lower()

    @pytest.mark.asyncio
    async def test_consult_expert_server_not_connected(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        eid = app.db.add_entity("DrSmith", "expert", "#000", pid, "m")
        srv = app.add_mcp_server("MCP1", "Desc", "cmd")
        app.save_expert_definition(eid, srv["id"], "analyze")
        result = await app.consult_expert("DrSmith", "test query")
        assert result["is_error"] is True
        assert "not available" in result["content"].lower()

    @pytest.mark.asyncio
    async def test_consult_expert_success(self, app):
        pid = app.db.add_provider("P", "http://x", "")
        eid = app.db.add_entity("DrSmith", "expert", "#000", pid, "m")
        srv = app.add_mcp_server("MCP1", "Desc", "cmd")
        app.save_expert_definition(eid, srv["id"], "analyze", default_arguments={"depth": "deep"})

        # Mock the MCP provider
        from consensus.tools import ToolResult
        mock_provider = AsyncMock()
        mock_provider.execute = AsyncMock(return_value=ToolResult(content="Expert analysis result"))
        app._mcp_providers[srv["id"]] = mock_provider

        result = await app.consult_expert("DrSmith", "Is the sky blue?")
        assert result["is_error"] is False
        assert "Expert analysis result" in result["content"]
        mock_provider.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_consult_expert_persists_message_in_active_discussion(self, app):
        """A successful expert consultation in a persisted discussion records
        the expert message via the real Database API (``add_message``), not a
        non-existent ``save_message`` method that raises AttributeError (#59)."""
        pid = app.db.add_provider("P", "http://x", "")
        eid = app.db.add_entity("DrSmith", "expert", "#000", pid, "m")
        srv = app.add_mcp_server("MCP1", "Desc", "cmd")
        app.save_expert_definition(eid, srv["id"], "analyze")

        from consensus.tools import ToolResult
        mock_provider = AsyncMock()
        mock_provider.execute = AsyncMock(
            return_value=ToolResult(content="Expert analysis result"))
        app._mcp_providers[srv["id"]] = mock_provider

        # A persisted, id-bearing discussion so the save branch executes.
        app.discussion.id = app.db.create_discussion("topic", eid)
        result = await app.consult_expert("DrSmith", "Is the sky blue?")

        assert result["is_error"] is False
        msgs = app.db.get_messages(app.discussion.id)
        assert any("Expert analysis result" in m["content"] for m in msgs)


class TestAddDocument:
    """The human upload path must report parse failures, not raise them.

    ``ingest_document`` raises a typed ``DocumentError`` for a scanned PDF,
    a .docx or a JPEG (issue #78). ``add_document`` had no handler, so the
    exception escaped the aiohttp request handler as an HTTP 500 and the
    Documents panel showed "Upload failed (500)" — losing the whole hint
    apparatus on the one path a human actually uses (golden rule 6).
    """

    @pytest.mark.asyncio
    async def test_unparseable_upload_returns_an_error_dict(self, app, caplog):
        """A binary upload comes back as {"error": ...}, hint included."""
        app.documents_available = True

        with caplog.at_level("WARNING"):
            result = await app.add_document(
                filename="photo.jpg",
                content_bytes=b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64,
                mime_type="image/jpeg",
            )

        assert "error" in result
        assert "binary" in result["error"]
        # str(DocumentError) appends the hint, which is the actionable half.
        assert "only PDF, HTML, plain text and markdown" in result["error"]
        assert "photo.jpg" in caplog.text

    @pytest.mark.asyncio
    async def test_scanned_pdf_upload_returns_the_ocr_hint(self, app):
        """The flagship #78 message reaches the human uploader too."""
        from tests.document_helpers import image_only_pdf_bytes

        app.documents_available = True
        result = await app.add_document(
            filename="scan.pdf", content_bytes=image_only_pdf_bytes(),
            mime_type="application/pdf",
        )

        assert "OCR the file before adding it" in result["error"]

    @pytest.mark.asyncio
    async def test_a_parseable_upload_still_succeeds(self, app):
        """The guard must not swallow the success path."""
        app.documents_available = True
        result = await app.add_document(
            filename="notes.md", content_bytes=b"# Notes\n\nBody text.",
            mime_type="text/markdown",
        )

        assert "error" not in result
        assert result["document_id"] > 0


class TestInterpretationEntityResolution:
    """Summary generation must borrow a real entity's provider config.

    ``add_document`` passed ``caller_entity_id=0``. SQLite rowids start at
    1, so ``get_entity(0)`` never resolved: *every* human upload raised
    ``DocumentInterpretationError``, was caught, and stored
    ``summary_status='failed'`` while still reporting success to the
    uploader. Issue #78 stopped the error text being *persisted* but left
    the cause in place (whole-branch review).
    """

    def test_no_discussion_yields_no_entity(self, app):
        """Nothing to borrow from is reported as 0, not as entity 0."""
        assert app._interpretation_entity_id(0) == 0

    def test_ai_moderator_is_preferred(self, app_with_entities):
        """The moderator drives interpretation when it is an AI."""
        app, mod_id, _p1, _p2 = app_with_entities
        assert app._interpretation_entity_id(app.discussion.id) == mod_id

    def test_falls_back_to_an_ai_participant(self, app):
        """A human moderator still leaves an AI provider to borrow."""
        pid = app.db.add_provider("Local", "http://localhost:11434/v1", "")
        human_mod = app.db.add_entity("Human", "human", "#ccc")
        ai_id = app.db.add_entity(
            "Ada", "ai", "#bbb", pid, "llama3", 0.7, 1024, "")
        app.add_to_discussion(human_mod, is_moderator=True)
        app.add_to_discussion(ai_id)
        app.set_topic("T")
        assert app._interpretation_entity_id(app.discussion.id) == ai_id

    def test_all_human_discussion_yields_no_entity(self, app):
        """No AI entity means no provider — 0, so the caller skips."""
        human_mod = app.db.add_entity("Human", "human", "#ccc")
        app.add_to_discussion(human_mod, is_moderator=True)
        app.set_topic("T")
        assert app._interpretation_entity_id(app.discussion.id) == 0

    @pytest.mark.asyncio
    async def test_upload_without_an_ai_entity_records_pending(self, app):
        """'pending' (nobody tried) rather than 'failed' (tried, broke)."""
        app.documents_available = True
        human_mod = app.db.add_entity("Human", "human", "#ccc")
        app.add_to_discussion(human_mod, is_moderator=True)
        app.set_topic("T")

        result = await app.add_document(
            filename="notes.md", content_bytes=b"# Notes\n\nBody text.",
            mime_type="text/markdown",
        )
        assert "error" not in result
        assert result["summary_status"] == "pending"

    @pytest.mark.asyncio
    async def test_upload_with_an_ai_moderator_generates_a_summary(
        self, app_with_entities, monkeypatch,
    ):
        """The summary path is reached at all — it never used to be."""
        from consensus.tools_document import ingestion
        from tests.document_helpers import patch_where_defined

        app, _mod, _p1, _p2 = app_with_entities
        app.documents_available = True

        async def fake_llm(*args, **kwargs):
            return "A real summary."

        # Patch in the module that calls it, not the one that defines it:
        # ingestion holds its own `from .llm import ...` binding.
        patch_where_defined(
            monkeypatch, ingestion.ingest_document,
            "_call_interpretation_llm", fake_llm,
        )

        result = await app.add_document(
            filename="notes.md", content_bytes=b"# Notes\n\nBody text.",
            mime_type="text/markdown",
        )
        assert result["summary_status"] == "ok"
        assert result["summary"] == "A real summary."
