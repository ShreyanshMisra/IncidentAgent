"""Advisory post generation (Slack-style mrkdwn text).

Formatting is pure Python — no API call. If SLACK_WEBHOOK_URL is set, the
post is also delivered to Slack, but the demo works fully without it.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request

from .config import settings
from .models import Incident
from .timeutil import iso_z

logger = logging.getLogger(__name__)

_SEVERITY_EMOJI = {
    "SEV1": ":rotating_light:",
    "SEV2": ":warning:",
    "SEV3": ":large_yellow_circle:",
}


def _to_mrkdwn(text: str) -> str:
    """Markdown (what the model writes) -> Slack mrkdwn: **bold** -> *bold*."""
    return re.sub(r"\*\*([^*\n]+)\*\*", r"*\1*", text)


def _quote(text: str) -> str:
    """Block-quote every line, so multi-line reasoning stays in the quote."""
    lines = [line for line in _to_mrkdwn(text.strip()).splitlines() if line.strip()]
    return "\n".join(f"> {line}" for line in lines) or "> (no reasoning provided)"


def format_advisory_post(diagnosis: dict, incident: Incident) -> str:
    """Render the diagnosis as a Slack-style (mrkdwn) advisory message."""
    emoji = _SEVERITY_EMOJI.get(incident.severity, ":information_source:")
    steps = "\n".join(
        f"• {_to_mrkdwn(step)}" for step in diagnosis.get("suggested_next_steps", [])
    )
    commit = diagnosis.get("likely_commit", "unknown")
    cause = (
        "no offending commit identified (likely not a deploy)"
        if commit == "unknown"
        else f"commit `{commit}`"
    )

    return (
        f"{emoji} *{incident.severity} · {incident.external_id}: {incident.service}*\n"
        f"\n"
        f"*Alert:* {incident.alert}\n"
        f"*Detected:* {iso_z(incident.detected_at)}\n"
        f"\n"
        f"*Likely cause:* {cause} "
        f"(confidence: {diagnosis.get('confidence', 'unknown')})\n"
        f"{_quote(diagnosis.get('reasoning', ''))}\n"
        f"\n"
        f"*Estimated impact:* {_to_mrkdwn(diagnosis.get('impact_summary', 'n/a'))}\n"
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
