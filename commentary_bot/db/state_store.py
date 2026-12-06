"""StateStore interface: MemoryStateStore (Option A) and PostgresStateStore (Option B)."""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Deque, List, Optional, Protocol, Tuple


@dataclass(frozen=True)
class PostRecord:
    """Metadata for a generated post, used for cooldowns and cross-branch memory."""

    branch: str
    focal_targets: Tuple[str, ...]
    angle: str
    message_text: str
    season_key: str
    format_style: str = ""
    posted_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class StateStore(Protocol):
    """Persistence contract shared by Option A (in-memory) and Option B (NeonDB #2)."""

    async def get_recent_posts(
        self,
        branch: Optional[str] = None,
        limit: int = 10,
    ) -> List[PostRecord]:
        """Return most recent posts (newest first), optionally filtered by branch."""
        ...

    async def record_post(self, record: PostRecord) -> None:
        """Persist a newly delivered post for anti-repetition cooldowns."""
        ...

    async def get_recent_exclusions(
        self,
        branch: str,
        n_targets: int = 2,
        n_angles: int = 2,
    ) -> Tuple[List[str], List[str]]:
        """Return recent focal targets and angles to avoid repeating."""
        ...

    async def get_last_format(self, branch: str) -> Optional[str]:
        """Return the format_style used by the most recent post in `branch`."""
        ...


class MemoryStateStore:
    """
    Option A (Phase 1): Zero-DB in-memory ring buffer for anti-repetition cooldowns.
    Resets cleanly on FadeHost restart without requiring a second NeonDB instance.
    """

    def __init__(self, maxlen: int = 50) -> None:
        self._posts: Deque[PostRecord] = deque(maxlen=maxlen)

    async def get_recent_posts(
        self,
        branch: Optional[str] = None,
        limit: int = 10,
    ) -> List[PostRecord]:
        items = list(self._posts)
        if branch is not None:
            items = [p for p in items if p.branch == branch]
        items.reverse()
        return items[:limit]

    async def record_post(self, record: PostRecord) -> None:
        self._posts.append(record)

    async def get_recent_exclusions(
        self,
        branch: str,
        n_targets: int = 2,
        n_angles: int = 2,
    ) -> Tuple[List[str], List[str]]:
        recent = await self.get_recent_posts(branch=branch, limit=max(n_targets, n_angles, 1))
        targets: List[str] = []
        angles: List[str] = []

        for post in recent[:n_targets]:
            for t in post.focal_targets:
                if t and t not in targets:
                    targets.append(t)

        for post in recent[:n_angles]:
            if post.angle and post.angle not in angles:
                angles.append(post.angle)

        return targets, angles

    async def get_last_format(self, branch: str) -> Optional[str]:
        recent = await self.get_recent_posts(branch=branch, limit=1)
        if recent and recent[0].format_style:
            return recent[0].format_style
        return None


class PostgresStateStore:
    """
    Option B (Phase 3/4): Persistent NeonDB #2 store for `season_state`, `fans`,
    `grudges`, and `post_history`. Activated when `STATE_DATABASE_URL` is configured.
    """

    def __init__(self, state_database_url: str) -> None:
        self._database_url = state_database_url

    async def get_recent_posts(
        self,
        branch: Optional[str] = None,
        limit: int = 10,
    ) -> List[PostRecord]:
        raise NotImplementedError("Option B (PostgresStateStore) will be implemented in Phase 3.")

    async def record_post(self, record: PostRecord) -> None:
        raise NotImplementedError("Option B (PostgresStateStore) will be implemented in Phase 3.")

    async def get_recent_exclusions(
        self,
        branch: str,
        n_targets: int = 2,
        n_angles: int = 2,
    ) -> Tuple[List[str], List[str]]:
        raise NotImplementedError("Option B (PostgresStateStore) will be implemented in Phase 3.")

    async def get_last_format(self, branch: str) -> Optional[str]:
        raise NotImplementedError("Option B (PostgresStateStore) will be implemented in Phase 3.")
