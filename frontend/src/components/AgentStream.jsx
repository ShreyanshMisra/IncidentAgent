import { useEffect, useRef, useState } from "react";
import { streamUrl } from "../api";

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

/**
 * Live "agent at work" feed, driven by real events from the backend SSE
 * stream (which relays the Claude API response stream's tool calls).
 */
export function AgentStream({ incidentId, onDone, onError }) {
  const [entries, setEntries] = useState([]);
  const feedRef = useRef(null);
  const doneRef = useRef(false);

  useEffect(() => {
    const source = new EventSource(
      streamUrl(`/incidents/${incidentId}/analyze/stream`),
    );

    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      setEntries((prev) => {
        const next = [...prev];
        const last = next[next.length - 1];
        switch (event.type) {
          case "start":
            next.push({
              kind: "meta",
              text: `Agent started (${event.model}) on ${event.incident}`,
            });
            break;
          case "text":
            if (last?.kind === "text") {
              next[next.length - 1] = { ...last, text: last.text + event.text };
            } else {
              next.push({ kind: "text", text: event.text });
            }
            break;
          case "tool_call_started":
            next.push({
              kind: "tool",
              tool: event.tool,
              label: TOOL_LABELS[event.tool] ?? event.tool,
              detail: null,
              summary: null,
              state: "running",
            });
            break;
          case "tool_call": {
            const i = next.findLastIndex(
              (e) => e.kind === "tool" && e.tool === event.tool && e.state === "running",
            );
            if (i >= 0)
              next[i] = { ...next[i], detail: toolDetail(event.tool, event.input) };
            break;
          }
          case "tool_result": {
            const i = next.findLastIndex(
              (e) => e.kind === "tool" && e.tool === event.tool && e.state === "running",
            );
            if (i >= 0)
              next[i] = {
                ...next[i],
                state: event.is_error ? "error" : "done",
                summary: event.summary,
              };
            break;
          }
          case "diagnosis": {
            const i = next.findLastIndex(
              (e) => e.kind === "tool" && e.tool === "submit_diagnosis",
            );
            if (i >= 0) next[i] = { ...next[i], state: "done", summary: "diagnosis ready" };
            break;
          }
          case "done":
            doneRef.current = true;
            source.close();
            onDone();
            break;
          case "error":
            doneRef.current = true;
            source.close();
            onError(event.message);
            break;
          default:
            break;
        }
        return next;
      });
    };

    source.onerror = () => {
      if (!doneRef.current) {
        // EventSource auto-reconnects; the backend replays the run's events,
        // so transient drops self-heal. Only surface terminal failures.
        if (source.readyState === EventSource.CLOSED) {
          onError("Stream connection lost");
        }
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
        Agent is investigating — live
      </div>
      <div className="agent-feed" ref={feedRef}>
        {entries.length === 0 && (
          <div className="agent-feed-waiting">connecting to agent…</div>
        )}
        {entries.map((entry, i) => {
          if (entry.kind === "meta")
            return (
              <div key={i} className="feed-meta">
                {entry.text}
              </div>
            );
          if (entry.kind === "text")
            return (
              <div key={i} className="feed-text">
                {entry.text}
              </div>
            );
          return (
            <div key={i} className={`feed-tool feed-tool-${entry.state}`}>
              <span className="agent-step-icon">
                {entry.state === "running" ? (
                  <span className="spinner" />
                ) : entry.state === "error" ? (
                  "✕"
                ) : (
                  "✓"
                )}
              </span>
              <div className="feed-tool-body">
                <div className="feed-tool-label">
                  {entry.label}
                  {entry.detail && <span className="feed-tool-detail"> — {entry.detail}</span>}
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
