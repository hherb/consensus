"""Core data models for the consensus discussion system."""

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
import os
import time

from .error_text import PublicMessageError

# Default configuration values
DEFAULT_BASE_URL = "http://localhost:11434/v1"
DEFAULT_MODEL = "llama3"
DEFAULT_TEMPERATURE = 0.7
DEFAULT_MAX_TOKENS = 4096
DEFAULT_AVATAR_COLOR = "#3b82f6"

# Embedding / institutional memory defaults
DEFAULT_EMBEDDING_BACKEND = "ollama"
DEFAULT_EMBEDDING_MODEL = "nomic-embed-text-v2-moe:latest"
DEFAULT_EMBEDDING_ENDPOINT = "http://localhost:11434"

class ConfigurationError(PublicMessageError, ValueError):
    """This deployment is set up wrong — not a bug, and not the provider.

    Carved out of ``ValueError`` so the flow layer can tell a missing API
    key or an unassigned model from a genuine fault in Consensus, and show
    the user the setting to fix instead of asking them to file a bug
    report (issue #74).  Subclasses ``ValueError`` so existing handlers
    and tests that catch it keep working.
    """


ENTITY_COLORS = [
    "#3b82f6", "#ef4444", "#22c55e", "#f59e0b",
    "#8b5cf6", "#ec4899", "#06b6d4", "#f97316",
]


def resolve_api_key(env_var: str) -> str:
    """Resolve an API key by looking up the env var name in os.environ."""
    if not env_var:
        return ""
    return os.environ.get(env_var, "")


class EntityType(Enum):
    """Types of discussion participants."""
    HUMAN = "human"
    AI = "ai"
    EXPERT = "expert"


class MessageRole(Enum):
    """Roles a message can have in a discussion."""
    PARTICIPANT = "participant"
    MODERATOR = "moderator"
    SYSTEM = "system"


class SummaryStatus(str, Enum):
    """Why a document's ``summary`` column holds what it holds (issue #78).

    ``OK`` the summary was generated (or the row predates the column),
    ``FAILED`` generation was attempted and raised, ``PENDING`` it was never
    attempted — no AI entity to borrow a provider from, or opted out.

    Defined here rather than in ``tools_document.constants`` so the ``db``
    layer can validate writes against it without importing a tool package,
    which is what left the literal ``"ok"`` duplicated in three places.
    """
    OK = "ok"
    FAILED = "failed"
    PENDING = "pending"


class ParseFidelity(str, Enum):
    """How faithfully a document's stored text reflects its source (#81).

    ``FULL`` a real extractor produced the text (or the row predates the
    column, bar the rows migrations 018 and 020 flag: ``'(Empty PDF)'``
    and text holding U+FFFD), ``DEGRADED`` a fallback did or the bytes were
    not valid UTF-8 and lost characters (#193), and ``documents.parse_notes``
    says why. Here, beside ``SummaryStatus``, so the ``db`` layer can
    validate it.
    """
    FULL = "full"
    DEGRADED = "degraded"


@dataclass
class AIConfig:
    """Configuration for an AI entity, resolved from DB + environment."""
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_MODEL
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    system_prompt: str = ""
    provider_id: int = 0

    def to_dict(self) -> dict:
        """Serialize AI configuration to a dictionary."""
        return {
            "base_url": self.base_url,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "system_prompt": self.system_prompt,
            "provider_id": self.provider_id,
        }

    @classmethod
    def from_db_row(cls, row: dict) -> "AIConfig":
        """Build AIConfig from a joined entity+provider DB row."""
        api_key = resolve_api_key(row.get("api_key_env") or "")
        temp = row.get("temperature")
        tokens = row.get("max_tokens")
        return cls(
            base_url=row.get("base_url") or DEFAULT_BASE_URL,
            api_key=api_key,
            model=row.get("model") or DEFAULT_MODEL,
            temperature=temp if temp is not None else DEFAULT_TEMPERATURE,
            max_tokens=tokens if tokens is not None else DEFAULT_MAX_TOKENS,
            system_prompt=row.get("system_prompt") or "",
            provider_id=row.get("provider_id") or 0,
        )


@dataclass
class Entity:
    """A participant in the discussion."""
    name: str
    entity_type: EntityType
    ai_config: Optional[AIConfig] = None
    id: int = 0
    avatar_color: str = ""

    def __post_init__(self):
        if not self.avatar_color:
            self.avatar_color = ENTITY_COLORS[hash(self.id) % len(ENTITY_COLORS)]

    def to_dict(self) -> dict:
        """Serialize entity to a dictionary."""
        d = {
            "id": self.id,
            "name": self.name,
            "entity_type": self.entity_type.value,
            "avatar_color": self.avatar_color,
        }
        if self.ai_config:
            d["ai_config"] = self.ai_config.to_dict()
        return d

    @classmethod
    def from_db_row(cls, row: dict) -> "Entity":
        """Build an Entity from a database row dictionary."""
        etype = EntityType(row["entity_type"])
        ai_config = AIConfig.from_db_row(row) if etype in (EntityType.AI, EntityType.EXPERT) else None
        return cls(
            name=row["name"],
            entity_type=etype,
            ai_config=ai_config,
            id=row["id"],
            avatar_color=row.get("avatar_color") or "",
        )


@dataclass
class Message:
    """A single message in the discussion."""
    entity_id: int
    entity_name: str
    content: str
    role: MessageRole = MessageRole.PARTICIPANT
    timestamp: float = field(default_factory=time.time)
    id: int = 0
    # AI metadata (populated only for AI-generated messages)
    model_used: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: int = 0
    cost: Optional[float] = None
    # Tool call records (JSON-serialized list of ToolCallRecord dicts)
    tool_calls_json: str = ""
    # Image IDs attached to this message (populated from message_images table)
    image_ids: list[int] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Serialize message to a dictionary."""
        d = {
            "id": self.id,
            "entity_id": self.entity_id,
            "entity_name": self.entity_name,
            "content": self.content,
            "role": self.role.value,
            "timestamp": self.timestamp,
        }
        if self.model_used:
            d["model_used"] = self.model_used
            d["prompt_tokens"] = self.prompt_tokens
            d["completion_tokens"] = self.completion_tokens
            d["total_tokens"] = self.total_tokens
            d["latency_ms"] = self.latency_ms
            if self.cost is not None:
                d["cost"] = round(self.cost, 6)
        if self.tool_calls_json:
            try:
                d["tool_calls"] = json.loads(self.tool_calls_json)
            except json.JSONDecodeError:
                d["tool_calls"] = []
        if self.image_ids:
            d["image_ids"] = self.image_ids
        return d

    @classmethod
    def from_db_row(cls, row: dict) -> "Message":
        """Build a Message from a database row dictionary."""
        return cls(
            entity_id=row["entity_id"],
            entity_name=row.get("entity_name", ""),
            content=row["content"],
            role=MessageRole(row["role"]),
            timestamp=row["timestamp"],
            id=row["id"],
            model_used=row.get("model_used") or "",
            prompt_tokens=row.get("prompt_tokens") or 0,
            completion_tokens=row.get("completion_tokens") or 0,
            total_tokens=row.get("total_tokens") or 0,
            latency_ms=row.get("latency_ms") or 0,
            cost=row.get("cost"),
            tool_calls_json=row.get("tool_calls_json") or "",
        )


@dataclass
class StoryboardEntry:
    """A moderator's summary/synthesis after a turn."""
    turn_number: int
    summary: str
    speaker_name: str
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Serialize storyboard entry to a dictionary."""
        return {
            "turn_number": self.turn_number,
            "summary": self.summary,
            "speaker_name": self.speaker_name,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_db_row(cls, row: dict) -> "StoryboardEntry":
        """Build a StoryboardEntry from a database row dictionary."""
        return cls(
            turn_number=row["turn_number"],
            summary=row["summary"],
            speaker_name=row.get("speaker_name") or "",
            timestamp=row["timestamp"],
        )


@dataclass
class Discussion:
    """The overall discussion state (in-memory working copy)."""
    id: int = 0
    topic: str = ""
    entities: list[Entity] = field(default_factory=list)
    moderator_id: Optional[int] = None
    messages: list[Message] = field(default_factory=list)
    storyboard: list[StoryboardEntry] = field(default_factory=list)
    turn_order: list[int] = field(default_factory=list)
    # Full eligible rotation roster from setup (never narrowed by phases).
    # Method get_turn_order hooks derive per-phase orders from this, so one
    # phase's narrowing cannot cascade into the next (issue #13).
    base_turn_order: list[int] = field(default_factory=list)
    current_turn_index: int = 0
    turn_number: int = 0
    max_rounds: int = 0  # 0 = unlimited
    is_active: bool = False
    status: str = "setup"
    member_roles: dict[int, str] = field(default_factory=dict)
    # Image IDs added during setup (before discussion has a DB ID)
    pending_image_ids: list[int] = field(default_factory=list)
    # Discussion method (e.g. "open_discussion", "belief_diffusion", "ach")
    discussion_method: str = "open_discussion"
    # Method-specific state (phases, hypotheses, belief history, etc.)
    method_state: dict = field(default_factory=dict)
    # Cost limit in USD (0 = unlimited)
    cost_limit: float = 0.0
    # Default context strategy for participants in this discussion
    default_context_strategy: str = "sliding_window"
    default_context_window_size: int = 20
    # Per-entity context strategy overrides (entity_id -> {strategy, window_size})
    member_context_configs: dict[int, dict] = field(default_factory=dict)

    @property
    def current_round(self) -> int:
        """Current round number (1-based). A round = all participants speak once."""
        if not self.turn_order:
            return 0
        return (self.turn_number - 1) // len(self.turn_order) + 1

    @property
    def moderator(self) -> Optional[Entity]:
        """Return the designated moderator entity, or None."""
        for e in self.entities:
            if e.id == self.moderator_id:
                return e
        return None

    @property
    def current_speaker(self) -> Optional[Entity]:
        """Return the entity whose turn it is to speak, or None."""
        if not self.turn_order:
            return None
        idx = self.current_turn_index % len(self.turn_order)
        speaker_id = self.turn_order[idx]
        return self.get_entity(speaker_id)

    def get_entity(self, entity_id: int) -> Optional[Entity]:
        """Look up an entity by ID within this discussion."""
        for e in self.entities:
            if e.id == entity_id:
                return e
        return None

    def to_dict(self) -> dict:
        """Serialize the full discussion state to a dictionary."""
        return {
            "id": self.id,
            "topic": self.topic,
            "entities": [e.to_dict() for e in self.entities],
            "moderator_id": self.moderator_id,
            "messages": [m.to_dict() for m in self.messages],
            "storyboard": [s.to_dict() for s in self.storyboard],
            "turn_order": self.turn_order,
            "current_turn_index": self.current_turn_index,
            "turn_number": self.turn_number,
            "max_rounds": self.max_rounds,
            "current_round": self.current_round,
            "is_active": self.is_active,
            "status": self.status,
            "is_paused": self.status == "paused",
            "current_speaker_id": (
                self.current_speaker.id if self.current_speaker else None
            ),
            "member_roles": {
                str(k): v for k, v in self.member_roles.items()
            },
            "discussion_method": self.discussion_method,
            "method_state": self.method_state,
            "cost_limit": self.cost_limit,
            "default_context_strategy": self.default_context_strategy,
            "default_context_window_size": self.default_context_window_size,
        }
