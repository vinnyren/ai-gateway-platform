from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PORTAL_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/portal"
    valkey_url: str = "redis://localhost:6379/1"

    litellm_base_url: str = "http://localhost:4000"
    litellm_master_key: SecretStr = SecretStr("")

    # Keycloak staff realm（ADR-0011）
    oidc_issuer: str = "http://localhost:8080/realms/staff"
    oidc_audience: str = "portal"
    oidc_jwks_url: str = "http://localhost:8080/realms/staff/protocol/openid-connect/certs"
