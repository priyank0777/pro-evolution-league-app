"""BaseBranch contract implemented by all commentary/banter branches."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Tuple

from commentary_bot.db.snapshot import SeasonSnapshot
from commentary_bot.db.state_store import StateStore
from commentary_bot.llm.client import GeminiClient


@dataclass(frozen=True)
class BranchResult:
    """Generated post output and metadata recorded for cooldowns."""

    text: str
    focal_targets: Tuple[str, ...]
    angle: str
    format_style: str = ""
    scratchpad: str = ""


class BaseBranch(ABC):
    """Contract shared by HaterCentral, Commentary, Pundits, and Fans."""

    name: str

    @abstractmethod
    async def generate(
        self,
        snapshot: SeasonSnapshot,
        state_store: StateStore,
        llm_client: GeminiClient,
        forced_format: Optional[str] = None,
    ) -> BranchResult:
        """Generate one Telegram-ready post grounded in `snapshot`."""
        raise NotImplementedError
