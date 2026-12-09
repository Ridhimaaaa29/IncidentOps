"""Application settings, timeouts, retries, and incident limits."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    groq_api_key: str = ""
    llm_model: str = "llama-3.3-70b-versatile"
    milvus_db_path: str = "./data/milvus_runbooks.db"
    checkpoint_db_path: str = "./data/incident_checkpoints.sqlite"

    # Guardrails & SLAs (Rule 3, 5, 10)
    max_remediation_cycles: int = 3
    tool_timeout_seconds: float = 10.0
    tool_max_retries: int = 2
    diagnosis_join_timeout_seconds: float = 30.0
    first_hypothesis_sla_seconds: float = 120.0
    log_max_bytes: int = 8192


settings = Settings()