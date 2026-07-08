"""Advisory post generation (Slack-style mrkdwn text).

Formatting is pure Python — no API call. If SLACK_WEBHOOK_URL is set, the
post is also delivered to Slack, but the demo works fully without it.
"""
from __future__ import annotations

import json
import logging
import urllib.request

from .config import settings
from .models import Incident

logger = logging.getLogger(__name__)

_SEVERITY_EMOJI = {
    "SEV1": ":rotating_light:",
    "SEV2": ":warning:",
    "SEV3": ":large_yellow_circle:",
}


def format_advisory_post(diagnosis: dict, incident: Incident) -> str:
    """Render the diagnosis as a Slack-style (mrkdwn) advisory message."""
    emoji = _SEVERITY_EMOJI.get(incident.severity, ":information_source:")
    steps = "\n".join(f"• {step}" for step in diagnosis.get("suggested_next_steps", []))

    return (
        f"{emoji} *{incident.severity} — {incident.external_id}: {incident.service}*\n"
        f"\n"
        f"*Alert:* {incident.alert}\n"
        f"*Detected:* {incident.detected_at.isoformat()}Z\n"
        f"\n"
        f"*Likely cause:* commit `{diagnosis.get('likely_commit', 'unknown')}` "
        f"(confidence: {diagnosis.get('confidence', 'unknown')})\n"
        f"> {diagnosis.get('reasoning', '').strip()}\n"
        f"\n"
        f"*Estimated impact:* {diagnosis.get('impact_summary', 'n/a')}\n"
        f"\n"
        f"*Runbook:* `{diagnosis.get('runbook_used', 'n/a')}`\n"
        f"*Suggested next steps:*\n"
        f"{steps or '• (none provided)'}\n"
        f"\n"
        f"_Posted automatically by Incident Agent._"
    )


def post_to_slack(text: str) -> bool:
    """Deliver the advisory to Slack if a webhook is configured. Best-effort."""
    if not settings.slack_webhook_url:
        return False
    payload = json.dumps({"text": text}).encode()
    request = urllib.request.Request(
        settings.slack_webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return 200 <= response.status < 300
    except Exception:
        logger.warning("Slack webhook delivery failed", exc_info=True)
        return False
