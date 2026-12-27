"""Characterization tests for the MCP server's tool handlers and stdio loop.

Written before splitting ``consensus/mcp_server.py`` (issue #61) to cover what
``tests/test_mcp_server.py`` did not: the semantic-search handlers, document
sections, knowledge-graph neighbours, embedding failures, a full
``run_discussion`` against the fake LLM edge, and the stdin/stdout loop.

Every tool is driven through ``handle_request`` — the entry point production
uses — so the tests survive the handlers moving between modules. The only
fakes sit at network edges: the embedding client (set on the instance) and
``AIClient._post_with_retry`` (the ``llm`` fixture). The defects this net
found, and the protocol-robustness cases, live in
``tests/test_mcp_server_robustness.py``.
"""

import json

import pytest

from consensus import mcp_server
from consensus.error_text import log_pointer
from consensus.mcp_server import AGENT_ENTITY_NAME, ConsensusMCPServer
from consensus.tools_memory import _pack_embedding
from consensus.tools_memory.embedding import EmbeddingContextLengthError
from tests.document_helpers import FakeEmbedClient, patch_where_defined
from tests.eval_runner_helpers import is_synthesis, llm  # noqa: F401
from tests.mcp_server_helpers import (  # noqa: F401
    FAR, INIT, NEAR, NOTIFY, _ai_entities, _stdio, broken_embed, call, server,
)


# ---------------------------------------------------------------------------
# Read handlers
# ---------------------------------------------------------------------------

class TestReadDiscussion:
    async def test_messages_and_storyboard_can_be_left_out(self, server):
        db = server._db
        eid = _ai_entities(db, 1)[0]
        did = db.create_discussion("Topic", eid)
        db.add_message(did, eid, "hello", "participant")
        text, _ = await call(server, "read_discussion", {
            "discussion_id": did, "include_messages": False,
            "include_storyboard": False})
        data = json.loads(text)
        assert "messages" not in data
        assert "storyboard" not in data

    async def test_messages_included_by_default(self, server):
        db = server._db
        eid = _ai_entities(db, 1)[0]
        did = db.create_discussion("Topic", eid)
        db.add_message(did, eid, "hello", "participant")
        data = json.loads((await call(server, "read_discussion",
                                      {"discussion_id": did}))[0])
        assert [m["content"] for m in data["messages"]] == ["hello"]
        assert "storyboard" in data


def _add_doc(db, sections: str, markdown: str = "# A\n\nalpha") -> int:
    return db.add_document("d.md", "Doc", "sum", "text/markdown", "text",
                           None, markdown, len(markdown), sections)


class TestDocuments:
    async def test_list_documents(self, server):
        doc_id = _add_doc(server._db, "[]")
        rows = json.loads((await call(server, "list_documents", {}))[0])
        assert rows == [{"id": doc_id, "title": "Doc", "filename": "d.md",
                         "summary": "sum", "char_count": 10,
                         "fidelity": "full", "parse_notes": []}]

    async def test_section_is_read_from_its_chunks(self, server):
        db = server._db
        sections = json.dumps([{"header": "Intro", "from_char": 0,
                                "to_char": 50}])
        doc_id = _add_doc(db, sections)
        db.add_document_chunk(doc_id, 0, "first", 0, 20)
        db.add_document_chunk(doc_id, 1, "second", 20, 40)
        text, _ = await call(server, "read_document", {
            "document_id": doc_id, "section_header": "intro"})
        assert text == "first\nsecond"

    async def test_section_without_chunks(self, server):
        sections = json.dumps([{"header": "Intro", "from_char": 0,
                                "to_char": 50}])
        doc_id = _add_doc(server._db, sections)
        text, is_error = await call(server, "read_document", {
            "document_id": doc_id, "section_header": "Intro"})
        assert not is_error
        assert text == "Section found but no content."

    async def test_unknown_section_lists_the_available_ones(self, server):
        sections = json.dumps([{"header": "Intro", "from_char": 0,
                                "to_char": 5}])
        doc_id = _add_doc(server._db, sections)
        text, is_error = await call(server, "read_document", {
            "document_id": doc_id, "section_header": "Methods"})
        assert is_error
        assert text == ("Error: Section 'Methods' not found. "
                        "Available: ['Intro']")

    async def test_unparseable_sections_json_is_a_data_fault(self, server,
                                                             caplog):
        # A corrupt row is not the caller's mistake: no "not found", and a
        # traceback that points at the data.
        doc_id = _add_doc(server._db, "{not json")
        with caplog.at_level("ERROR"):
            text, is_error = await call(server, "read_document", {
                "document_id": doc_id, "section_header": "Intro"})
        assert is_error
        assert "not found" not in text
        assert any(r.exc_info for r in caplog.records)

    async def test_section_of_missing_document(self, server):
        text, is_error = await call(server, "read_document", {
            "document_id": 999, "section_header": "Intro"})
        assert is_error
        assert text == "Error: Document not found."


# ---------------------------------------------------------------------------
# Semantic search handlers
# ---------------------------------------------------------------------------

SEARCH_TOOLS = ["search_discussions", "search_memories", "search_documents",
                "query_knowledge_graph"]


class TestSearchCommon:
    @pytest.mark.parametrize("tool", SEARCH_TOOLS)
    async def test_blank_query_is_rejected(self, server, tool):
        text, is_error = await call(server, tool, {"query": "  "})
        assert is_error
        assert text == "Error: No query provided."

    @pytest.mark.parametrize("tool", SEARCH_TOOLS)
    async def test_embedding_failure_is_reported(self, broken_embed, tool):
        text, is_error = await call(broken_embed, tool, {"query": "q"})
        assert is_error
        assert text == "Error: Embedding service unavailable: ollama down"

    @pytest.mark.parametrize("tool", SEARCH_TOOLS)
    async def test_overlong_query_is_reported_as_such(self, server, tool):
        server._embed_client = FakeEmbedClient(
            error=EmbeddingContextLengthError("too long"))
        text, is_error = await call(server, tool, {"query": "q"})
        assert is_error
        assert text == "Error: Query too long for the embedding model: too long"


class TestSearchDiscussions:
    def _seed(self, db) -> None:
        eid = _ai_entities(db, 1)[0]
        for topic, content, vec in [("Climate", "near text", NEAR),
                                    ("Budget", "far text", FAR)]:
            did = db.create_discussion(topic, eid)
            mid = db.add_message(did, eid, content, "participant")
            db.set_message_embedding(str(mid), _pack_embedding(vec))

    async def test_nothing_indexed(self, server):
        text, is_error = await call(server, "search_discussions", {"query": "q"})
        assert not is_error
        assert text == "No indexed discussion messages found."

    async def test_ranks_by_similarity(self, server):
        self._seed(server._db)
        text, _ = await call(server, "search_discussions",
                             {"query": "q", "limit": 1})
        assert text == ("Found 1 relevant passages:\n\n"
                        "1. [Discussion: Climate]\n   near text")

    async def test_topic_filter(self, server):
        self._seed(server._db)
        text, _ = await call(server, "search_discussions",
                             {"query": "q", "topic_filter": "Budg"})
        assert "Budget" in text and "Climate" not in text


class TestSearchMemories:
    async def test_no_memories(self, server):
        text, is_error = await call(server, "search_memories", {"query": "q"})
        assert not is_error
        assert text == "No memories found for this entity."

    async def test_unembedded_memories_are_backfilled_and_found(self, server):
        db = server._db
        agent = server._get_agent_entity_id()
        db.add_entity_memory(memory_id="m1", entity_id=agent, content="fact")
        text, _ = await call(server, "search_memories", {"query": "q"})
        assert text == "Recalled 1 memories:\n\n1. [m1] fact"
        assert server._embed_client.calls == ["q", "fact"]

    async def test_other_entity_by_id(self, server):
        db = server._db
        other = _ai_entities(db, 1)[0]
        db.add_entity_memory(memory_id="m2", entity_id=other, content="theirs")
        text, _ = await call(server, "search_memories",
                             {"query": "q", "entity_id": other})
        assert "[m2] theirs" in text


class TestSearchDocuments:
    async def test_nothing_indexed(self, server):
        text, is_error = await call(server, "search_documents", {"query": "q"})
        assert not is_error
        assert text == "No indexed documents found."

    async def test_ranks_chunks(self, server):
        db = server._db
        doc_id = _add_doc(db, "[]")
        near = db.add_document_chunk(doc_id, 0, "near chunk", 0, 5)
        far = db.add_document_chunk(doc_id, 1, "far chunk", 5, 10)
        db.set_chunk_embedding(near, _pack_embedding(NEAR))
        db.set_chunk_embedding(far, _pack_embedding(FAR))
        text, _ = await call(server, "search_documents",
                             {"query": "q", "limit": 1})
        assert text.startswith("Found 1 relevant chunks:")
        assert "near chunk" in text and "far chunk" not in text


class TestKnowledgeGraph:
    async def test_neighbors_of_unknown_node(self, server):
        text, is_error = await call(server, "query_knowledge_graph",
                                    {"query": "X", "mode": "neighbors"})
        assert is_error
        assert text == "Error: No node found with label 'X'. Try mode='search'."

    async def test_isolated_node(self, server):
        server._db.upsert_kg_node("n1", "X", "concept", None)
        text, is_error = await call(server, "query_knowledge_graph",
                                    {"query": "X", "mode": "neighbors"})
        assert not is_error
        assert text == "Node 'X' has no connections."

    async def test_neighbors_in_both_directions(self, server):
        await call(server, "assert_knowledge",
                   {"subject": "A", "relation": "supports", "object": "B"})
        await call(server, "assert_knowledge",
                   {"subject": "C", "relation": "implies", "object": "A"})
        text, _ = await call(server, "query_knowledge_graph",
                             {"query": "A", "mode": "neighbors"})
        assert "A --[supports]--> B" in text
        assert "A <--[implies]-- C" in text

    async def test_empty_graph(self, server):
        text, is_error = await call(server, "query_knowledge_graph", {"query": "q"})
        assert not is_error
        assert text == "Knowledge graph is empty."

    async def test_semantic_search_backfills_and_describes(self, server):
        server._db.upsert_kg_node("n1", "Gravity", "concept", "pulls")
        text, _ = await call(server, "query_knowledge_graph", {"query": "q"})
        assert text == ("Knowledge graph nodes related to 'q':\n\n"
                        "1. Gravity — pulls")


# ---------------------------------------------------------------------------
# Write handlers
# ---------------------------------------------------------------------------

class TestWrites:
    async def test_memory_is_stored_when_embedding_fails(self, broken_embed,
                                                         caplog):
        text, _ = await call(broken_embed, "store_memory", {"content": "keep"})
        assert text.startswith("Memory stored (id: ")
        agent = broken_embed._get_agent_entity_id()
        rows = broken_embed._db.get_unembedded_entity_memories(agent)
        assert [content for _, content in rows] == ["keep"]
        assert "Could not embed memory" in caplog.text

    async def test_stored_memory_is_embedded(self, server):
        await call(server, "store_memory", {"content": "keep"})
        agent = server._get_agent_entity_id()
        assert server._db.get_unembedded_entity_memories(agent) == []

    async def test_assert_reuses_existing_nodes(self, server):
        for _ in range(2):
            await call(server, "assert_knowledge",
                       {"subject": "A", "relation": "r", "object": "B"})
        labels = sorted(n["label"]
                        for n in server._db.get_kg_nodes_with_embeddings())
        assert labels == ["A", "B"]

    async def test_assert_survives_embedding_failure(self, broken_embed,
                                                     caplog):
        text, _ = await call(broken_embed, "assert_knowledge",
                             {"subject": "A", "relation": "r", "object": "B"})
        assert text == "Asserted: A --[r]--> B"
        assert "Could not embed KG nodes" in caplog.text

    async def test_agent_entity_is_found_by_a_new_server(self, server,
                                                         tmp_path):
        agent = server._get_agent_entity_id()
        again = ConsensusMCPServer(server._db.db_path)
        try:
            assert again._get_agent_entity_id() == agent
        finally:
            again.close()


# ---------------------------------------------------------------------------
# run_discussion end to end (fake LLM edge)
# ---------------------------------------------------------------------------

class TestRunDiscussionFlow:
    async def test_runs_and_returns_the_synthesis(self, server, llm):
        a, b = _ai_entities(server._db)
        text, is_error = await call(server, "run_discussion",
                                    {"topic": "T", "max_rounds": 1})
        data = json.loads(text)
        assert not is_error
        assert data["conclusion"].startswith("## Final Synthesis")
        assert data["conclusion_error"] == ""
        assert data["participants"] == ["AI0", "AI1"]
        assert data["topic"] == "T"
        assert data["total_messages"] > 0
        assert any(is_synthesis(c) for c in llm.calls)

    async def test_zero_limits_are_passed_on_as_unlimited(
            self, server, monkeypatch):
        """0 must not fall back to the defaults (#146)."""
        seen = {}

        async def start(self, moderator_participates=False, max_rounds=None,
                        cost_limit=None):
            seen.update(max_rounds=max_rounds, cost_limit=cost_limit)
            return {"error": "stop here"}
        monkeypatch.setattr("consensus.app.ConsensusApp.start_discussion",
                            start)
        _ai_entities(server._db)
        await call(server, "run_discussion",
                   {"topic": "T", "max_rounds": 0, "cost_limit": 0})
        assert seen == {"max_rounds": 0, "cost_limit": 0}

    async def test_agent_entity_is_never_auto_selected(self, server, llm):
        server._get_agent_entity_id()
        _ai_entities(server._db)
        data = json.loads((await call(server, "run_discussion",
                                      {"topic": "T", "max_rounds": 1}))[0])
        assert AGENT_ENTITY_NAME not in data["participants"]

    async def test_unknown_entity(self, server):
        text, is_error = await call(server, "run_discussion",
                                    {"topic": "T", "entity_ids": [999]})
        assert is_error
        assert text == "Error: Entity 999 not found."

    async def test_failed_synthesis_is_reported(self, server, llm):
        _ai_entities(server._db)
        llm.fail_when = is_synthesis
        data = json.loads((await call(server, "run_discussion",
                                      {"topic": "T", "max_rounds": 1}))[0])
        assert data["conclusion"] == ""
        assert data["conclusion_error"]

    async def test_conclude_raising_is_reported(self, server, llm,
                                                monkeypatch):
        from consensus.app import ConsensusApp

        async def boom(self):
            raise RuntimeError("db gone")

        monkeypatch.setattr(ConsensusApp, "conclude_discussion", boom)
        _ai_entities(server._db)
        data = json.loads((await call(server, "run_discussion",
                                      {"topic": "T", "max_rounds": 1}))[0])
        # The raw text stays in the log (#157).
        assert data["conclusion_error"] == (
            "RuntimeError (details in the application log)")


# ---------------------------------------------------------------------------
# Protocol plumbing and the stdio loop
# ---------------------------------------------------------------------------

class TestToolFailure:
    async def test_handler_exception_becomes_an_error_result(self, server):
        text, is_error = await call(server, "read_discussion",
                                    {"discussion_id": "not-a-number"})
        assert is_error
        assert text.startswith("Error: ")



class TestStdioLoop:
    async def test_answers_requests_and_skips_noise(self, server,
                                                    monkeypatch):
        out = _stdio(monkeypatch, ["\n", INIT, NOTIFY])
        await server.run()
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        assert [r["id"] for r in replies] == [7]
        assert replies[0]["result"]["serverInfo"]["name"] == "consensus"

    def test_main_serves_stdin_and_closes(self, tmp_path, monkeypatch):
        db_path = str(tmp_path / "main.db")
        anchor = mcp_server.ConsensusMCPServer.__init__
        patch_where_defined(monkeypatch, anchor, "get_db_path",
                            lambda: db_path)
        patch_where_defined(monkeypatch, mcp_server.main, "load_env",
                            lambda: None)
        out = _stdio(monkeypatch, [INIT])
        mcp_server.main()
        assert json.loads(out.getvalue())["id"] == 7
        # It writes no log file, and its errors must say so (#183).
        assert log_pointer() == "details in this program's stderr output"


class TestSearchDocumentsTitle:
    async def test_hit_names_its_document(self, server):
        db = server._db
        doc_id = _add_doc(db, "[]")
        chunk = db.add_document_chunk(doc_id, 0, "near chunk", 0, 5)
        db.set_chunk_embedding(chunk, _pack_embedding(NEAR))
        text, _ = await call(server, "search_documents", {"query": "q"})
        assert "1. [Document: Doc]\n   near chunk" in text
