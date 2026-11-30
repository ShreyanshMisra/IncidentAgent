import DOMPurify from "dompurify";
import { useMemo } from "react";

const EMOJI = {
  ":rotating_light:": "🚨",
  ":warning:": "⚠️",
  ":large_yellow_circle:": "🟡",
  ":information_source:": "ℹ️",
  ":white_check_mark:": "✅",
  ":fire:": "🔥",
};

function escapeHtml(text) {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/**
 * Inline Slack mrkdwn for one line: `code`, *bold*, _italic_.
 *
 * Code spans are cut out first so nothing inside them is formatted, and
 * bold/italic only match at word boundaries (Slack's own rule), so
 * snake_case identifiers like auth_client.py or error_rate_pct stay intact.
 */
function inline(line) {
  return line
    .split(/(`[^`\n]+`)/g)
    .map((part) => {
      if (part.startsWith("`") && part.endsWith("`") && part.length > 1) {
        return `<code>${part.slice(1, -1)}</code>`;
      }
      return part
        .replace(/(^|[\s(])\*([^*\n]+?)\*(?=$|[\s.,;:!?)])/g, "$1<strong>$2</strong>")
        .replace(/(^|[\s(])_([^_\n]+?)_(?=$|[\s.,;:!?)])/g, "$1<em>$2</em>");
    })
    .join("");
}

/** Minimal Slack-mrkdwn -> HTML converter for the advisory preview. */
function mrkdwnToHtml(text) {
  let html = escapeHtml(text);
  for (const [code, emoji] of Object.entries(EMOJI)) {
    html = html.replaceAll(code, emoji);
  }
  html = html
    .split("\n")
    .map((line) => {
      if (line.startsWith("&gt; ")) return `<div class="slack-quote">${inline(line.slice(5))}</div>`;
      if (line.startsWith("• ")) return `<div class="slack-bullet">${inline(line)}</div>`;
      return line === "" ? "<div class='slack-gap'></div>" : `<div>${inline(line)}</div>`;
    })
    .join("");
  return DOMPurify.sanitize(html);
}

export function SlackCard({ text, timestamp }) {
  const html = useMemo(() => mrkdwnToHtml(text), [text]);
  const time = timestamp
    ? new Date(timestamp).toLocaleTimeString(undefined, {
        hour: "numeric",
        minute: "2-digit",
        timeZone: "UTC",
      })
    : "now";

  return (
    <div className="slack-card">
      <div className="slack-header">
        <span className="slack-channel"># incidents</span>
        <span className="slack-workspace">acme.slack.com</span>
      </div>
      <div className="slack-message">
        <div className="slack-avatar" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
          </svg>
        </div>
        <div className="slack-body">
          <div className="slack-meta">
            <span className="slack-name">Incident Agent</span>
            <span className="slack-app-tag">APP</span>
            <span className="slack-time">{time} UTC</span>
          </div>
          <div className="slack-text" dangerouslySetInnerHTML={{ __html: html }} />
        </div>
      </div>
    </div>
  );
}
