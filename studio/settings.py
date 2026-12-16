"""Studio settings, read from backend/.env."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent          # backend/


class StudioSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "pidora_studio"
    openai_api_key: str = ""
    openai_model: str = "gpt-6.2-astra"          # the AI designer chat
    openai_pro_model: str = "gpt-6.2-astra"      # screenshots -> screens, AI-drawn icons
    openai_fallback_model: str = "gpt-4.1"       # used if the account cannot use the models above
    openai_reasoning_effort: str = ""            # optional: low | medium | high (reasoning models)
    storage_dir: Path = ROOT / "storage"
    cors_origins: str = "http://localhost:3100,http://127.0.0.1:3100"
    plc_logic_enabled: bool = False              # control philosophy / ladder / SCL-ST / PLC package / logic AI
    auth_secret: str = ""                        # signs login tokens; empty = generated in storage/auth_secret
    admin_username: str = ""                     # optional: first admin created at start-up if no user exists
    admin_password: str = ""                     #           (remove from .env after the first start)

    @property
    def storage(self) -> Path:
        p = self.storage_dir if self.storage_dir.is_absolute() else (ROOT / self.storage_dir)
        p = p.resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def settings() -> StudioSettings:
    return StudioSettings()
