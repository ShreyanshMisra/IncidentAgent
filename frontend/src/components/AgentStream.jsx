import { useEffect, useRef, useState } from "react";
import { openStream } from "../api";
import { Markdown } from "./Markdown";

const TOOL_LABELS = {
  get_service_metrics: "Pulling service metrics",
  get_recent_commits: "Checking recent commits",
  search_runbooks: "Searching runbooks",
  estimate_impact: "Estimating user impact",
  submit_diagnosis: "Writing up the diagnosis",
};

function toolDetail(tool, input) {
  if (!input) return null;
  if (tool === "get_service_metrics") return input.service;
  if (tool === "get_recent_commits")
    return `${input.repo} · last ${input.window_minutes} min`;
  if (tool === "search_runbooks") return `“${input.query}”`;
  if (tool === "estimate_impact")
    return `${input.service} · ${(input.error_rate * 100).toFixed(1)}% vs ${(
      input.baseline_error_rate * 100
    ).toFixed(1)}% baseline · ${input.window_minutes} min window`;
  return null;
}

/** Apply one SSE event to the feed. Tool entries are keyed by tool_use id. */
function reduce(entries, event) {
  const next = [...entries];
  const last = next[next.length - 1];
  const byId = (id) => next.findIndex((e) => e.kind === "tool" && e.id === id);

  switch (event.type) {
    case "start":
      // A (re)started stream replays from the beginning: start clean so a
      // reconnect never duplicates entries.
      return [{ kind: "meta", text: `Agent started (${event.model}) on ${event.incident}` }];
    case "text":
      if (last?.kind === "text") next[next.length - 1] = { ...last, text: last.text + event.text };
      else next.push({ kind: "text", text: event.text });
      return next;
    case "notice":
      next.push({ kind: "meta", text: event.text });
      return next;
    case "tool_call_started":
      if (byId(event.id) < 0)
        next.push({
          kind: "tool",
          id: event.id,
          tool: event.tool,
          label: TOOL_LABELS[event.tool] ?? event.tool,
          detail: null,
          summary: null,
          state: "running",
        });
      return next;
    case "tool_call": {
      const i = byId(event.id);
      if (i >= 0) next[i] = { ...next[i], detail: toolDetail(event.tool, event.input) };
      return next;
    }
    case "tool_result": {
      const i = byId(event.id);
      if (i >= 0)
        next[i] = { ...next[i], state: event.is_error ? "error" : "done", summary: event.summary };
      return next;
    }
    case "diagnosis_rejected": {
      const i = byId(event.id);
      const summary = `rejected by grounding check: ${event.problems.join(" ")}`;
      if (i >= 0) next[i] = { ...next[i], state: "error", summary };
      return next;
    }
    case "diagnosis": {
      const i = event.id ? byId(event.id) : -1;
      const summary = event.fallback ? "no diagnosis submitted; stored a low-confidence placeholder" : "diagnosis ready";
      if (i >= 0) next[i] = { ...next[i], state: "done", summary };
      else next.push({ kind: "meta", text: summary });
      return next;
    }
    default:
      return entries;
  }
}

/**
 * Live "agent at work" feed, driven by real events from the backend SSE
 * stream (which relays the Claude API response stream's tool calls).
 */
export function AgentStream({ incidentId, onDone, onError }) {
  const [entries, setEntries] = useState([]);
  const feedRef = useRef(null);
  const doneRef = useRef(false);

  useEffect(() => {
    doneRef.current = false;
    const source = openStream(`/incidents/${incidentId}/analyze/stream`);

    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      if (event.type === "done" || event.type === "error") {
        doneRef.current = true;
        source.close();
        if (event.type === "done") onDone();
        else onError(event.message);
        return;
      }
      setEntries((prev) => reduce(prev, event));
    };

    source.onerror = () => {
      // EventSource auto-reconnects with Last-Event-ID and the backend resumes
      // after it, so transient drops self-heal. Only surface terminal failures
      // (e.g. a 429 rate limit or 401, which close the stream).
      if (!doneRef.current && source.readyState === EventSource.CLOSED) {
        onError("Couldn't start the agent (rate limit, auth, or server unavailable).");
      }
    };

    return () => source.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incidentId]);

  useEffect(() => {
    feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight, behavior: "smooth" });
  }, [entries]);

  return (
    <div className="agent-working">
      <div className="agent-working-title">
        <span className="pulse-ring" />
        Agent is investigating · live
      </div>
      <div className="agent-feed" ref={feedRef}>
        {entries.length === 0 && <div className="agent-feed-waiting">connecting to agent…</div>}
        {entries.map((entry, i) => {
          const key = entry.id ?? `${entry.kind}-${i}`;
          if (entry.kind === "meta")
            return (
              <div key={key} className="feed-meta">
                {entry.text}
              </div>
            );
          if (entry.kind === "text") return <Markdown key={key} source={entry.text} className="feed-text" />;
          return (
            <div key={key} className={`feed-tool feed-tool-${entry.state}`}>
              <span className="agent-step-icon">
                {entry.state === "running" ? <span className="spinner" /> : entry.state === "error" ? "✕" : "✓"}
              </span>
              <div className="feed-tool-body">
                <div className="feed-tool-label">
                  {entry.label}
                  {entry.detail && <span className="feed-tool-detail"> · {entry.detail}</span>}
                </div>
                {entry.summary && <div className="feed-tool-summary">{entry.summary}</div>}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
