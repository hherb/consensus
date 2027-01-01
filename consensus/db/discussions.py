"""Database mixin for discussion and discussion member CRUD."""

import logging
import time
from typing import Optional, Sequence

logger = logging.getLogger(__name__)

MAX_DAYS_KEEP_DELETED = 7


class DiscussionsMixin:
    """Mixin providing discussion and member database operations.

    Expects host class to provide:
        conn: sqlite3.Connection
        _lock: threading.Lock
        _execute_write(sql, params) -> sqlite3.Cursor
        _update_row(table, row_id, allowed, **kwargs) -> None
    """

    def create_discussion(self, topic: str,
                          moderator_id: int = 0) -> int:
        """Create a new discussion record. Returns the discussion ID."""
        mod_id = int(moderator_id) if moderator_id else None
        cur = self._execute_write(
            "INSERT INTO discussions (topic,moderator_id,started_at,status) "
            "VALUES (?,?,?,?)",
            (topic, mod_id, time.time(), "setup"),
        )
        return cur.lastrowid

    def get_discussions(self) -> list[dict]:
        """Return non-deleted discussions ordered by start time (newest first)."""
        return [dict(r) for r in
                self.conn.execute(
                    "SELECT * FROM discussions "
                    "WHERE deleted_at IS NULL "
                    "ORDER BY started_at DESC"
                ).fetchall()]

    def get_discussion(self, discussion_id: int) -> Optional[dict]:
        """Retrieve a single discussion by ID."""
        row = self.conn.execute(
            "SELECT * FROM discussions WHERE id=?", (discussion_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_discussion(self, discussion_id: int, **kwargs: object) -> None:
        """Update a discussion's mutable fields."""
        self._update_row(
            "discussions", discussion_id,
            allowed={"topic", "moderator_id", "status", "ended_at", "started_at",
                     "max_rounds", "discussion_method", "method_state",
                     "cost_limit", "default_context_strategy",
                     "default_context_window_size", "outcome"},
            **kwargs,
        )

    def get_resolved_forecast_rows(self, method_name: str) -> list[dict]:
        """Return resolved discussions of one method, for track-record scoring.

        Only the two columns the scoring reads (``method_state`` and
        ``outcome``), and only rows the user has resolved, so a panel's
        weights cannot be swayed by a question nobody settled.
        """
        # Imported here, not at module scope: the scoring owns the allowed
        # outcomes, and the database layer must not import the method
        # registry while that registry is still being built.
        from ..methods.phases._forecast_helpers import FORECAST_OUTCOMES
        placeholders = ",".join("?" * len(FORECAST_OUTCOMES))
        return [dict(r) for r in self.conn.execute(
            "SELECT method_state, outcome FROM discussions "
            f"WHERE discussion_method=? AND outcome IN ({placeholders}) "
            "AND deleted_at IS NULL",
            (method_name, *FORECAST_OUTCOMES),
        ).fetchall()]

    def soft_delete_discussions(self, discussion_ids: list[int]) -> int:
        """Soft-delete discussions by setting deleted_at. Returns count deleted."""
        if not discussion_ids:
            return 0
        placeholders = ",".join("?" * len(discussion_ids))
        cur = self._execute_write(
            f"UPDATE discussions SET deleted_at = ? "
            f"WHERE id IN ({placeholders}) AND deleted_at IS NULL",
            (time.time(), *discussion_ids),
        )
        return cur.rowcount

    def restore_discussion(self, discussion_id: int) -> bool:
        """Restore a soft-deleted discussion."""
        cur = self._execute_write(
            "UPDATE discussions SET deleted_at = NULL WHERE id = ? AND deleted_at IS NOT NULL",
            (discussion_id,),
        )
        return cur.rowcount > 0

    def purge_deleted_discussions(self, max_days: int = MAX_DAYS_KEEP_DELETED) -> int:
        """Hard-delete discussions soft-deleted more than max_days ago.
        Cascades to messages, discussion_members, and storyboard_entries.
        Returns count of discussions purged.

        Uses explicit lock + conn.execute (not _execute_write) to keep
        all four deletes in a single atomic transaction.
        """
        cutoff = time.time() - (max_days * 86400)
        with self._lock:
            ids = [r[0] for r in self.conn.execute(
                "SELECT id FROM discussions WHERE deleted_at IS NOT NULL AND deleted_at < ?",
                (cutoff,),
            ).fetchall()]
            if not ids:
                return 0
            placeholders = ",".join("?" * len(ids))
            self.conn.execute(f"DELETE FROM storyboard_entries WHERE discussion_id IN ({placeholders})", ids)
            self.conn.execute(f"DELETE FROM messages WHERE discussion_id IN ({placeholders})", ids)
            self.conn.execute(f"DELETE FROM discussion_members WHERE discussion_id IN ({placeholders})", ids)
            self.conn.execute(f"DELETE FROM discussions WHERE id IN ({placeholders})", ids)
            self.conn.commit()
        return len(ids)

    def add_discussion_member(self, discussion_id: int, entity_id: int,
                              is_moderator: bool = False,
                              also_participant: bool = False,
                              turn_position: Optional[int] = None,
                              participant_role: str = "standard") -> None:
        """Add or update a discussion member record.

        Uses INSERT ... ON CONFLICT DO UPDATE to preserve columns not
        listed here (e.g. context_strategy, context_window_size).
        """
        self._execute_write(
            "INSERT INTO discussion_members "
            "(discussion_id,entity_id,is_moderator,also_participant,"
            "turn_position,participant_role) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(discussion_id,entity_id) DO UPDATE SET "
            "is_moderator=excluded.is_moderator,"
            "also_participant=excluded.also_participant,"
            "turn_position=excluded.turn_position,"
            "participant_role=excluded.participant_role",
            (discussion_id, entity_id, int(is_moderator),
             int(also_participant), turn_position, participant_role),
        )

    def get_discussion_members(self, discussion_id: int) -> list[dict]:
        """Return all members of a discussion with joined entity and provider info."""
        rows = self.conn.execute(
            "SELECT dm.entity_id AS id, dm.*, e.name, e.entity_type, "
            "e.avatar_color, e.provider_id, e.model, e.temperature, "
            "e.max_tokens, e.system_prompt, p.base_url, p.api_key_env "
            "FROM discussion_members dm "
            "JOIN entities e ON dm.entity_id=e.id "
            "LEFT JOIN providers p ON e.provider_id=p.id "
            "WHERE dm.discussion_id=? "
            "ORDER BY dm.turn_position NULLS LAST, e.name",
            (discussion_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_discussion_member(self, discussion_id: int,
                              entity_id: int) -> Optional[dict]:
        """Return a single discussion member record, or None."""
        row = self.conn.execute(
            "SELECT * FROM discussion_members "
            "WHERE discussion_id=? AND entity_id=?",
            (discussion_id, entity_id),
        ).fetchone()
        return dict(row) if row else None

    def update_member_role(self, discussion_id: int, entity_id: int,
                           role: str) -> None:
        """Update the participant_role of a discussion member."""
        self._execute_write(
            "UPDATE discussion_members SET participant_role=? "
            "WHERE discussion_id=? AND entity_id=?",
            (role, discussion_id, entity_id),
        )

    def save_rotation(self, discussion_id: int, order: list[int],
                      method_state: str,
                      join: Optional[tuple[int, bool]] = None,
                      leave: Optional[int] = None,
                      roles: Sequence[tuple[int, str]] = ()) -> None:
        """Persist one rotation change in a single transaction (issue #107).

        Applies, in order: removing ``leave``'s member row; inserting the
        ``join`` member ``(entity_id, is_moderator)`` as a participant;
        setting each ``(entity_id, participant_role)`` in ``roles``;
        setting each member's ``turn_position`` to its index in ``order``;
        and writing ``method_state``.  Any failure rolls all of it back, so
        a reload never sees a joiner without a position, a ``_turn_order``
        that still names a leaver, or a devil's-advocate swap with only one
        of its two roles.  Members not in ``order`` keep their position; an
        ``order`` naming a non-member is logged as drift, with the ids.
        """
        with self._lock:
            try:
                if leave is not None:
                    self.conn.execute(
                        "DELETE FROM discussion_members "
                        "WHERE discussion_id=? AND entity_id=?",
                        (discussion_id, leave))
                if join is not None:
                    self.conn.execute(
                        "INSERT INTO discussion_members "
                        "(discussion_id,entity_id,is_moderator,"
                        "also_participant) VALUES (?,?,?,1) "
                        "ON CONFLICT(discussion_id,entity_id) DO UPDATE SET "
                        "is_moderator=excluded.is_moderator,"
                        "also_participant=1",
                        (discussion_id, join[0], int(join[1])))
                self.conn.executemany(
                    "UPDATE discussion_members SET participant_role=? "
                    "WHERE discussion_id=? AND entity_id=?",
                    [(r, discussion_id, eid) for eid, r in roles])
                cur = self.conn.executemany(
                    "UPDATE discussion_members SET turn_position=? "
                    "WHERE discussion_id=? AND entity_id=?",
                    [(pos, discussion_id, eid)
                     for pos, eid in enumerate(order)])
                if cur.rowcount != len(order):
                    members = {r[0] for r in self.conn.execute(
                        "SELECT entity_id FROM discussion_members "
                        "WHERE discussion_id=?", (discussion_id,))}
                    logger.warning(
                        "Discussion %s rotation names %d members but only "
                        "%d have a member row; missing: %s", discussion_id,
                        len(order), cur.rowcount,
                        sorted(set(order) - members))
                self.conn.execute(
                    "UPDATE discussions SET method_state=? WHERE id=?",
                    (method_state, discussion_id))
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise

    def update_member_context_strategy(self, discussion_id: int,
                                       entity_id: int,
                                       strategy: str,
                                       window_size: int = 20) -> None:
        """Update the context strategy for a discussion member."""
        self._execute_write(
            "UPDATE discussion_members "
            "SET context_strategy=?, context_window_size=? "
            "WHERE discussion_id=? AND entity_id=?",
            (strategy, window_size, discussion_id, entity_id),
        )
