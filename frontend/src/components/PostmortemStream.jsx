import { useEffect, useRef, useState } from "react";
import { streamUrl } from "../api";
import { Markdown } from "./Markdown";

/**
 * Streams the postmortem draft from the backend SSE endpoint and renders it as
 * live Markdown while the agent writes it. Mirrors AgentStream's idempotent
 * reconnect behaviour (the backend replays an in-flight run's events).
 */
export function PostmortemStream({ incidentId, onDone, onError }) {
  const [markdown, setMarkdown] = useState("");
  const [started, setStarted] = useState(false);
  const bodyRef = useRef(null);
  const doneRef = useRef(false);

  useEffect(() => {
    const source = new EventSource(
      streamUrl(`/incidents/${incidentId}/resolve/stream`),
    );

    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      switch (event.type) {
        case "start":
          setStarted(true);
          break;
        case "text":
          setMarkdown((prev) => prev + event.text);
          break;
        case "postmortem":
          // Authoritative full draft — replace the accumulated deltas.
          setMarkdown(event.markdown);
          break;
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
    };

    source.onerror = () => {
      if (!doneRef.current && source.readyState === EventSource.CLOSED) {
        onError("Stream connection lost");
      }
    };

    return () => source.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incidentId]);

  useEffect(() => {
    bodyRef.current?.scrollTo({
      top: bodyRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [markdown]);

  return (
    <section className="card postmortem">
      <h2 className="card-title">
        <span className="pulse-ring" />
        Agent is drafting the postmortem · live
      </h2>
      <div ref={bodyRef} className="postmortem-stream-body">
        {markdown ? (
          <Markdown source={markdown} />
        ) : (
          <div className="agent-feed-waiting">
            {started ? "writing…" : "connecting to agent…"}
          </div>
        )}
      </div>
    </section>
  );
}
