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

    Default database: the embedded Relate store at data/incident_world.rl
    (the synthetic world used for scored evals). Point STORE_PATH at any
    other .rl file to open that instead - e.g. the real-repo snapshot:

        STORE_PATH=data/real_repo.rl python server/main.py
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
        """Primary store. STORE_PATH overrides the default synthetic world;
        relative paths resolve against the project root."""
        override = _s("STORE_PATH")
        if override:
            path = Path(override)
            return path if path.is_absolute() else ROOT / path
        return self.data_dir / "incident_world.rl"

    @property
    def brain_mode(self) -> str:
        return self.llm_provider or "heuristic"


settings = Settings()
