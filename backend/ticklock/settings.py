"""Process configuration from the environment.

Secrets come only from the server's protected environment (an env file written
from AWS SSM Parameter Store, readable by root only) or, in CI, GitHub secrets.
Runtime trading settings (presets, thresholds) live in the database instead —
see ticklock.config_schema — so they can be versioned and reverted.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", env_file=None, extra="ignore")

    # Names people see (D49). Internal identifiers (package, env vars, paths, keys) keep "ticklock".
    app_name: str = Field("PolyCracker", alias="APP_NAME")
    engine_name: str = Field("CrackerBot", alias="ENGINE_NAME")
    owner_name: str = Field("Captain Polly", alias="OWNER_NAME")
    environment: str = Field("dev", alias="TICKLOCK_ENV")          # dev | test | prod
    git_commit: str = Field("unknown", alias="TICKLOCK_GIT_COMMIT")
    repo_url: str = Field("https://github.com/spoolinyou/Poly-bot", alias="TICKLOCK_REPO_URL")
    public_url: str = Field("http://localhost:5173", alias="TICKLOCK_PUBLIC_URL")

    database_url: str = Field("postgresql+asyncpg://ticklock:ticklock@localhost:5432/ticklock",
                              alias="DATABASE_URL")
    redis_url: str = Field("redis://localhost:6379/0", alias="REDIS_URL")

    # Venue
    polymarket_key_id: SecretStr | None = Field(None, alias="POLYMARKET_KEY_ID")
    polymarket_secret_key: SecretStr | None = Field(None, alias="POLYMARKET_SECRET_KEY")
    venue_api_base: str = Field("https://api.polymarket.us", alias="VENUE_API_BASE")
    venue_gateway_base: str = Field("https://gateway.polymarket.us", alias="VENUE_GATEWAY_BASE")
    # "fixtures" replays recorded responses (tests, offline smoke); "live" talks to the venue.
    venue_mode: Literal["live", "fixtures"] = Field("live", alias="VENUE_MODE")
    venue_fixtures_dir: str = Field("", alias="VENUE_FIXTURES_DIR")   # default: tests/fixtures/venue
    paper_bankroll_usd: float = Field(1000.0, alias="PAPER_BANKROLL_USD")

    # Edge / origin protection (see DECISIONS D6)
    origin_secret_cloudfront: SecretStr | None = Field(None, alias="ORIGIN_SECRET_CLOUDFRONT")
    origin_secret_worker: SecretStr | None = Field(None, alias="ORIGIN_SECRET_WORKER")

    # Auth
    session_secret: SecretStr = Field(SecretStr("dev-only-not-secret"), alias="SESSION_SECRET")
    owner_email: str = Field("", alias="OWNER_EMAIL")
    cookie_secure: bool = Field(True, alias="COOKIE_SECURE")

    # Optional services
    anthropic_api_key: SecretStr | None = Field(None, alias="ANTHROPIC_API_KEY")
    smtp_host: str = Field("", alias="SMTP_HOST")
    smtp_port: int = Field(587, alias="SMTP_PORT")
    smtp_username: str = Field("", alias="SMTP_USERNAME")
    smtp_password: SecretStr | None = Field(None, alias="SMTP_PASSWORD")
    smtp_from: str = Field("", alias="SMTP_FROM")
    stripe_secret_key: SecretStr | None = Field(None, alias="STRIPE_SECRET_KEY")
    stripe_publishable_key: str = Field("", alias="STRIPE_PUBLISHABLE_KEY")
    stripe_webhook_secret: SecretStr | None = Field(None, alias="STRIPE_WEBHOOK_SECRET")
    stripe_api_base: str = Field("https://api.stripe.com", alias="STRIPE_API_BASE")
    github_token: SecretStr | None = Field(None, alias="TICKLOCK_GH_TOKEN")
    github_repo: str = Field("spoolinyou/Poly-bot", alias="GITHUB_REPOSITORY")

    uploads_dir: str = Field("/var/lib/ticklock/uploads", alias="UPLOADS_DIR")
    data_dir: str = Field("/var/lib/ticklock/data", alias="DATA_DIR")

    @model_validator(mode="after")
    def _fixtures_never_in_prod(self) -> Settings:
        # Fixtures mode drops the signer, so the kill switch and dead-man couldn't cancel real orders.
        if self.venue_mode == "fixtures" and self.environment == "prod":
            raise ValueError("VENUE_MODE=fixtures is refused with TICKLOCK_ENV=prod")
        return self

    def secret_values(self) -> list[str]:
        """Key material to redact from logs, whatever the venue mode."""
        return [v.get_secret_value() for v in (self.polymarket_key_id, self.polymarket_secret_key)
                if v is not None and v.get_secret_value()]

    @property
    def has_venue_keys(self) -> bool:
        if self.venue_mode == "fixtures":
            return False            # fixtures mode never signs anything, even if keys are present
        return bool(self.polymarket_key_id and self.polymarket_secret_key
                    and self.polymarket_key_id.get_secret_value()
                    and self.polymarket_secret_key.get_secret_value())

    @property
    def is_prod(self) -> bool:
        return self.environment == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()
