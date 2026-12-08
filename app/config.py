"""Runtime configuration, read from environment variables (never hardcode keys)."""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _opt_float(value: str | None) -> float | None:
    if value is None or value.strip() == "":
        return None
    return float(value)


@dataclass(frozen=True)
class Settings:
    database_url: str
    llm_provider: str
    llm_model: str
    anthropic_api_key: str
    openai_api_key: str
    openai_base_url: str
    llm_temperature: float | None
    llm_max_retries: int
    llm_timeout: float
    llm_concurrency: int
    campaigns_file: str


def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv(
            "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/campaigns"
        ),
        llm_provider=os.getenv("LLM_PROVIDER", "auto").strip().lower(),
        llm_model=os.getenv("LLM_MODEL", "").strip(),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        # Any OpenAI-compatible endpoint: xAI Grok, Groq, OpenRouter, Ollama... Empty = api.openai.com
        openai_base_url=os.getenv("OPENAI_BASE_URL", "").strip(),
        llm_temperature=_opt_float(os.getenv("LLM_TEMPERATURE", "0")),
        llm_max_retries=int(os.getenv("LLM_MAX_RETRIES", "2")),
        llm_timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "30")),
        llm_concurrency=max(1, int(os.getenv("LLM_CONCURRENCY", "4"))),
        campaigns_file=os.getenv("CAMPAIGNS_FILE", "data/campaigns_raw.json"),
    )
