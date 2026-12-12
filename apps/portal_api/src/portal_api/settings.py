from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PORTAL_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+asyncpg://portal:portal@localhost:5432/portal"
    valkey_url: str = "redis://localhost:6379/1"
    litellm_base_url: str = "http://localhost:4000"
