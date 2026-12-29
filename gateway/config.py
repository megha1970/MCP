"""Gateway settings, read from environment variables (prefix ``GATEWAY_``) or ``.env``."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GATEWAY_", env_file=".env", extra="ignore")

    api_url: str = "http://127.0.0.1:4200"

    # The org family this deployment serves. One deployment per tenant family;
    # the caller picks one org inside it with select_org.
    home_org: str = "acme"

    # Demo stand-in for an interactive login (browser OAuth/PKCE in a real system).
    username: str = "alice"
    password: str = "alice-demo"

    # How often the org lock is re-checked against live grants.
    lock_revalidate_seconds: int = 60
    request_timeout_seconds: float = 10.0

    playbooks_dir: Path = Path(__file__).resolve().parent.parent / "playbooks"

    transport: str = "stdio"  # or "streamable-http"
    http_host: str = "127.0.0.1"
    http_port: int = 8080


@lru_cache
def get_settings() -> GatewaySettings:
    return GatewaySettings()
