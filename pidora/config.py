"""Settings loaded from .env (pydantic-settings)."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    pidora_env: str = "dev"
    storage_dir: Path = PROJECT_ROOT / "storage"
    database_url: str = "postgresql+psycopg://pidora:pidora@localhost:5432/pidora"
    broker_url: str = "redis://localhost:6379/0"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"   # fast on CPU; falls back to any installed model
    ollama_ctx: int = 4096
    ollama_keep_alive: str = "60m"
    tesseract_cmd: str = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

    @property
    def storage_path(self) -> Path:
        p = self.storage_dir
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
