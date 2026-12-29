"""Backend settings, read from environment variables (prefix ``BACKEND_``) or ``.env``."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class BackendSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BACKEND_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 4200

    # HS256 keeps the demo self-contained. A real deployment would verify
    # RS256 tokens from an identity provider against its JWKS instead.
    jwt_secret: str = "dev-only-insecure-secret-change-me-in-any-real-env"
    jwt_issuer: str = "mcp-tenant-gateway"
    jwt_audience: str = "tenant-api"
    token_ttl_seconds: int = 900

    # How long a user's resolved org grants are cached before being re-read.
    access_cache_ttl_seconds: int = 60

    # When set, org locks live in Redis so they survive restarts and are shared
    # across replicas. When unset, an in-process store is used.
    redis_url: str | None = None

    # Dev-only routes that let you revoke a grant during a live demo.
    enable_admin_routes: bool = True


@lru_cache
def get_settings() -> BackendSettings:
    return BackendSettings()
