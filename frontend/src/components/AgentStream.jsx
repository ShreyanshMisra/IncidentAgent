import { useEffect, useRef, useState } from "react";
import { openStream } from "../api";
import { Markdown } from "./Markdown";

const TOOL_LABELS = {
  get_service_metrics: "Reading metrics",
  get_recent_commits: "Reading recent commits",
  replay_incident: "Replaying the outage",
  test_fix: "Testing a fix",
  search_runbooks: "Searching runbooks",
  estimate_impact: "Estimating impact",
  submit_diagnosis: "Writing up the cause",
};

function toolDetail(tool, input) {
  if (!input) return null;
  if (tool === "get_service_metrics") return input.service;
  if (tool === "get_recent_commits")
    return `${input.repo}, last ${Math.round(input.window_minutes / 60)} hours`;
  if (tool === "replay_incident") return input.service;
  if (tool === "test_fix") return input.title;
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
      return [];
    case "text":
      if (last?.kind === "text") next[next.length - 1] = { ...last, text: last.text + event.text };
      else next.push({ kind: "text", text: event.text });
      return next;
    case "notice":
      next.push({ kind: "meta", text: event.text });
      return next;
    case "lab_progress": {
      const i = next.findLastIndex((e) => e.kind === "tool" && e.state === "running");
      if (i >= 0) next[i] = { ...next[i], summary: `${event.done} of ${event.total} replays` };
      return next;
    }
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
      const summary = `Rejected: ${event.problems.join(" ")}`;
      if (i >= 0) next[i] = { ...next[i], state: "error", summary };
      return next;
    }
    case "diagnosis": {
      const i = event.id ? byId(event.id) : -1;
      const summary = event.fallback ? "The model didn't finish, so this uses what it had found" : "Done";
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
        onError("Couldn't start the investigation. You may have hit the hourly limit. Try again later.");
      }
    };

    return () => source.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incidentId]);

  useEffect(() => {
    feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight, behavior: "smooth" });
  }, [entries]);

  return (
    <section className="block" aria-live="polite">
      <h2>Investigating</h2>
      <div className="feed" ref={feedRef}>
        {entries.length === 0 && <p className="muted">Starting</p>}
        {entries.map((entry, i) => {
          const key = entry.id ?? `${entry.kind}-${i}`;
          if (entry.kind === "meta") return <p key={key} className="muted">{entry.text}</p>;
          if (entry.kind === "text") return <Markdown key={key} source={entry.text} />;
          return (
            <div key={key} className={`feed-tool feed-${entry.state}`}>
              <strong>{entry.label}</strong>
              {entry.detail && <span className="muted"> {entry.detail}</span>}
              {entry.summary && <p>{entry.summary}</p>}
            </div>
          );
        })}
      </div>
    </section>
  );
}
