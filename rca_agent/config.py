"""Environment-driven configuration. No pydantic-settings dependency needed."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def _s(key: str, default: str = "") -> str:
    return os.getenv(key, default).strip()


class Settings:
    """All knobs live here; everything is overridable via .env.

    There is exactly ONE database in this project: the embedded Relate store
    at data/incident_world.rl. No servers, no connection strings.
    """

    def __init__(self) -> None:
        self.root = ROOT
        self.data_dir = Path(_s("DATA_DIR", str(ROOT / "data")))

        # LLM: empty provider => deterministic heuristic brain (dry-run, no cost).
        self.llm_provider = _s("LLM_PROVIDER").lower()
        self.llm_api_key = _s("LLM_API_KEY")
        self.llm_model = _s("LLM_MODEL")
        self.llm_base_url = _s("LLM_BASE_URL")
        try:
            self.llm_temperature = float(_s("LLM_TEMPERATURE", "0"))
        except ValueError:
            self.llm_temperature = 0.0

    @property
    def store_path(self) -> Path:
        return self.data_dir / "incident_world.rl"

    @property
    def brain_mode(self) -> str:
        return self.llm_provider or "heuristic"


settings = Settings()
