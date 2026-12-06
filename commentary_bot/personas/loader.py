"""Loads static YAML personas and (Phase 4) season-minted fans from StateStore."""

from pathlib import Path
from typing import Any, Dict

import yaml

from commentary_bot.personas.models import CooldownConfig, Persona, PersonaVoice

CATALOG_DIR = Path(__file__).resolve().parent / "catalog"


def _parse_persona(raw: Dict[str, Any]) -> Persona:
    voice_raw = raw.get("voice") or {}
    cooldown_raw = raw.get("cooldown") or {}
    return Persona(
        id=str(raw["id"]),
        name=str(raw["name"]),
        handle=str(raw.get("handle") or raw["name"]),
        branch=str(raw["branch"]),
        role=str(raw.get("role") or ""),
        voice=PersonaVoice(
            style=tuple(str(x) for x in (voice_raw.get("style") or ())),
            formatting=tuple(str(x) for x in (voice_raw.get("formatting") or ())),
        ),
        preferred_angles=tuple(str(x) for x in (raw.get("preferred_angles") or ())),
        guardrails=tuple(str(x) for x in (raw.get("guardrails") or ())),
        examples=tuple(str(x) for x in (raw.get("examples") or ())),
        cooldown=CooldownConfig(
            avoid_last_n_targets=int(cooldown_raw.get("avoid_last_n_targets", 2)),
            avoid_last_n_angles=int(cooldown_raw.get("avoid_last_n_angles", 2)),
        ),
    )


def load_persona(persona_id: str) -> Persona:
    """Load a single-persona YAML file from `personas/catalog/<persona_id>.yaml`."""
    path = CATALOG_DIR / f"{persona_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Persona catalog file not found: {path}")

    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}

    if not isinstance(data, dict) or "id" not in data:
        raise ValueError(f"Invalid single-persona YAML structure in {path}")

    return _parse_persona(data)
