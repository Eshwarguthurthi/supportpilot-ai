"""Settings, read from environment variables."""

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    return default if value is None else value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    db_path: Path = field(
        default_factory=lambda: Path(os.getenv("SUPPORTPILOT_DB", ROOT / "data" / "supportpilot.db"))
    )
    # auto = Claude when ANTHROPIC_API_KEY is set, otherwise the offline demo model
    llm: str = field(default_factory=lambda: os.getenv("SUPPORTPILOT_LLM", "auto"))
    model: str = field(default_factory=lambda: os.getenv("SUPPORTPILOT_MODEL", "claude-opus-5-6"))
    # Sample customers, orders and sign-ins. Turn off for real use.
    demo_data: bool = field(default_factory=lambda: _flag("SUPPORTPILOT_DEMO_DATA", True))
    # Turn on when serving over HTTPS.
    secure_cookies: bool = field(default_factory=lambda: _flag("SUPPORTPILOT_SECURE_COOKIES", False))
    messages_per_minute: int = 20
    max_tool_rounds: int = 8

    @property
    def checkpoint_path(self) -> Path:
        return self.db_path.with_name(self.db_path.stem + "-checkpoints.db")
