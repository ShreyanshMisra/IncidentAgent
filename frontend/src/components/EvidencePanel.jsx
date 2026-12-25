import { formatClock } from "../api";
import { Diff } from "./Diff";
import { Markdown } from "./Markdown";

/** Everything the investigation saw, as stored with the diagnosis. */
export function EvidencePanel({ evidence, diagnosis }) {
  const calls = evidence.tool_calls ?? [];
  const outputs = (name) => calls.filter((c) => c.name === name && !c.is_error).map((c) => c.output);

  const commits = unique(outputs("get_recent_commits").filter(Array.isArray).flat(), (c) => c.hash).sort(
    (a, b) => new Date(b.timestamp) - new Date(a.timestamp),
  );
  const runbook = outputs("search_runbooks")
    .flat()
    .find((r) => r.runbook === diagnosis.runbook_used);
  const impact = outputs("estimate_impact").at(-1);

  return (
    <>
      <p className="muted">{ranBy(evidence)}</p>
      {evidence.validation_rejections?.length > 0 && (
        <details className="fold">
          <summary>Answers rejected by the checks ({evidence.validation_rejections.length})</summary>
          <ul className="bullets">
            {evidence.validation_rejections.flatMap((r) => r.problems).map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </details>
      )}
      {commits.length > 0 && (
        <details className="fold">
          <summary>Recent commits ({commits.length})</summary>
          {commits.map((c) => (
            <details key={c.hash} className="commit">
              <summary>
                <code>{c.hash}</code> {c.message} <span className="muted">{formatClock(c.timestamp)}</span>
              </summary>
              {c.patch ? <Diff patch={c.patch} /> : <p className="muted">No diff available.</p>}
            </details>
          ))}
        </details>
      )}
      {runbook && (
        <details className="fold">
          <summary>Runbook: {runbook.runbook}</summary>
          <Markdown source={runbook.content} />
        </details>
      )}
      {impact && (
        <details className="fold">
          <summary>How the impact was worked out</summary>
          <ul className="plain-list">
            {Object.values(impact.math).map((line) => (
              <li key={line}>
                <code className="wrap">{line}</code>
              </li>
            ))}
          </ul>
          {impact.note && <p className="muted">{impact.note}</p>}
        </details>
      )}
      <details className="fold">
        <summary>Raw tool calls ({calls.length})</summary>
        {calls.map((call) => (
          <details key={call.id} className="commit">
            <summary>
              <code>{call.name}</code> {call.is_error && <span className="tone-bad">failed</span>}
            </summary>
            <pre className="raw" tabIndex={0}>
              {JSON.stringify({ input: call.input, output: call.output }, null, 2)}
            </pre>
          </details>
        ))}
      </details>
    </>
  );
}

function ranBy(evidence) {
  if (evidence.precomputed) return evidence.note;
  const ms = evidence.duration_ms;
  const seconds = ms < 1000 ? "under a second" : `${(ms / 1000).toFixed(1)} seconds`;
  if (evidence.engine === "replay") return `Done in ${seconds} without an AI model.`;
  const u = evidence.usage ?? {};
  const read = (u.input_tokens ?? 0) + (u.cache_read_input_tokens ?? 0) + (u.cache_creation_input_tokens ?? 0);
  return `Done by ${evidence.model} in ${seconds}, reading ${read.toLocaleString()} tokens and writing ${(
    u.output_tokens ?? 0
  ).toLocaleString()}.`;
}

function unique(items, key) {
  return [...new Map(items.map((item) => [key(item), item])).values()];
}
