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
    # "auto": use the model when a key is set, the visitor may spend, and budget
    # remains; otherwise investigate without one. "claude" and "replay" pin it.
    analysis_engine: str = "auto"
    # Per-request timeout (seconds) and retry count for the shared client.
    anthropic_timeout_seconds: float = 60.0
    anthropic_max_retries: int = 2

    # --- Sentry webhook mapping (optional) ---
    # Incidents created from Sentry webhooks are attributed to this
    # service/repo (must match the demo fixtures for the agent to correlate).
    sentry_service: str = "broken-checkout"
    sentry_repo: str = "acme/broken-checkout"
    # Incoming Sentry webhooks must carry a valid HMAC signature
    # (sentry-hook-signature header) computed with this client secret.
    # Required in production: the webhook returns 503 when it's unset.
    sentry_client_secret: str = ""

    # --- GitHub webhook / commit source (optional) ---
    # Incidents created from GitHub push webhooks are attributed to this
    # service (must match the live-checkout entries in metrics/traffic so the
    # agent can correlate). The repo is taken from the push payload itself.
    github_service: str = "live-checkout"
    # Incoming GitHub webhooks must carry a valid HMAC signature
    # (X-Hub-Signature-256 header) computed with this secret. Required in
    # production: the webhook returns 503 when it's unset.
    github_webhook_secret: str = ""
    # Optional PAT for the GitHub commits API (private repos / higher rate
    # limits). Public repos work unauthenticated, which is fine for the demo.
    github_token: str = ""
    # Seconds to cache GitHub API responses (commit lists / commit details).
    github_cache_ttl_seconds: int = 60

    # --- Slack (optional) ---
    # If set, advisory posts are also delivered to this incoming webhook.
    slack_webhook_url: str = ""

    # --- Demo access control & spend limits ---
    # If set, the money-spending / mutating endpoints require this passcode.
    # The browser exchanges it once (X-Demo-Passcode header on POST
    # /api/demo/auth) for a short-lived HttpOnly session cookie, so it never
    # rides in a URL. Empty = open, the right default for local development.
    demo_passcode: str = ""
    demo_session_hours: int = 12
    # Model-spending runs (analyses + postmortems) allowed per client IP per
    # hour, and across all clients per UTC day. 0 disables a limit.
    runs_per_ip_per_hour: int = 6
    runs_per_day: int = 60
    # Incident creates / demo resets per client IP per hour.
    mutations_per_ip_per_hour: int = 30

    # --- Replay lab ---
    # Lets visitors and the model run their own code changes in the simulator.
    # It is locked down but is not a security boundary, so it's off in
    # production unless set explicitly.
    lab_allow_custom_code: bool | None = None

    # --- Storage ---
    # SQLite keeps the demo self-contained (no Postgres needed).
    database_url: str = "sqlite:///./incident_agent.db"

    # --- Server ---
    app_name: str = "Incident Agent"
    environment: str = "local"

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @property
    def custom_code_allowed(self) -> bool:
        if self.lab_allow_custom_code is not None:
            return self.lab_allow_custom_code
        return not self.is_production


settings = Settings()
