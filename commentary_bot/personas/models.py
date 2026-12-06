"""Unified Persona, PanelConfig, and Grudge dataclasses."""

from dataclasses import dataclass, field
from typing import Tuple


@dataclass(frozen=True)
class PersonaVoice:
    """Tone, phrasing, and formatting instructions for a persona."""

    style: Tuple[str, ...] = ()
    formatting: Tuple[str, ...] = ()


@dataclass(frozen=True)
class CooldownConfig:
    """Anti-repetition window for targets and angles."""

    avoid_last_n_targets: int = 2
    avoid_last_n_angles: int = 2


@dataclass(frozen=True)
class Persona:
    """Unified persona definition loaded from YAML (static) or StateStore (fans)."""

    id: str
    name: str
    handle: str
    branch: str
    role: str
    voice: PersonaVoice = field(default_factory=PersonaVoice)
    preferred_angles: Tuple[str, ...] = ()
    guardrails: Tuple[str, ...] = ()
    examples: Tuple[str, ...] = ()
    cooldown: CooldownConfig = field(default_factory=CooldownConfig)


@dataclass(frozen=True)
class Grudge:
    """Phase 3/4 persistent grudge held by a fan or pundit against a player or team."""

    season_key: str
    holder_type: str  # 'fan' | 'pundit'
    holder_id: str
    target_type: str  # 'player' | 'team'
    target_id: int
    target_name: str
    grudge_kind: str
    heat_score: int
    origin_reason: str
    status: str = "active"  # 'active' | 'dropped'
