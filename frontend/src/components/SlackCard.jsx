const EMOJI = {
  ":rotating_light:": "🚨",
  ":warning:": "⚠️",
  ":information_source:": "ℹ️",
  ":white_check_mark:": "✅",
  ":fire:": "🔥",
};

function escapeHtml(text) {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

/** Minimal Slack-mrkdwn -> HTML converter for the advisory preview. */
function mrkdwnToHtml(text) {
  let html = escapeHtml(text);
  for (const [code, emoji] of Object.entries(EMOJI)) {
    html = html.replaceAll(code, emoji);
  }
  html = html
    .replace(/\*([^*\n]+)\*/g, "<strong>$1</strong>")
    .replace(/_([^_\n]+)_/g, "<em>$1</em>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>");
  // Line-level constructs: block quotes and bullets
  html = html
    .split("\n")
    .map((line) => {
      if (line.startsWith("&gt; ")) {
        return `<div class="slack-quote">${line.slice(5)}</div>`;
      }
      if (line.startsWith("• ")) {
        return `<div class="slack-bullet">${line}</div>`;
      }
      return line === "" ? "<div class='slack-gap'></div>" : `<div>${line}</div>`;
    })
    .join("");
  return html;
}

export function SlackCard({ text, timestamp }) {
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
          <svg
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
          </svg>
        </div>
        <div className="slack-body">
          <div className="slack-meta">
            <span className="slack-name">Incident Agent</span>
            <span className="slack-app-tag">APP</span>
            <span className="slack-time">{time} UTC</span>
          </div>
          <div
            className="slack-text"
            dangerouslySetInnerHTML={{ __html: mrkdwnToHtml(text) }}
          />
        </div>
      </div>
    </div>
  );
}
