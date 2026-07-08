"""Application configuration, loaded from environment / .env."""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Load the repo-root .env when running from backend/ or repo root.
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Anthropic ---
    anthropic_api_key: str = ""
    # Model used for the incident-analysis tool loop.
    anthropic_model: str = "claude-sonnet-4-6"

    # --- Sentry webhook mapping (optional) ---
    # Incidents created from Sentry webhooks are attributed to this
    # service/repo (must match the demo fixtures for the agent to correlate).
    sentry_service: str = "broken-checkout"
    sentry_repo: str = "acme/broken-checkout"

    # --- Slack (optional) ---
    # If set, advisory posts are also delivered to this incoming webhook.
    slack_webhook_url: str = ""

    # --- Demo access control (optional) ---
    # If set, the money-spending / mutating endpoints require this passcode
    # (via X-Demo-Passcode header or ?passcode= query param). Empty = open,
    # which is the right default for local development.
    demo_passcode: str = ""
    # If set, incoming Sentry webhooks must carry a valid HMAC signature
    # (sentry-hook-signature header) computed with this client secret.
    sentry_client_secret: str = ""

    # --- Storage ---
    # SQLite keeps the demo self-contained (no Postgres needed).
    database_url: str = "sqlite:///./incident_agent.db"

    # --- Server ---
    app_name: str = "Incident Agent"
    environment: str = "local"


settings = Settings()
