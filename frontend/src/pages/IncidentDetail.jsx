import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, formatTime } from "../api";
import { StatusBadge, SeverityBadge } from "../components/StatusBadge";
import { SlackCard } from "../components/SlackCard";
import { AgentStream } from "../components/AgentStream";
import { PostmortemStream } from "../components/PostmortemStream";
import { Markdown, MarkdownInline } from "../components/Markdown";
import { Skeleton } from "../components/Skeleton";

const CONFIDENCE_LEVEL = { low: 1, medium: 2, high: 3 };

export default function IncidentDetail() {
  const { id } = useParams();
  const [incident, setIncident] = useState(null);
  const [postmortem, setPostmortem] = useState(null);
  const [working, setWorking] = useState(null); // "analyze" | "resolve" | null
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    const data = await api.getIncident(id);
    setIncident(data);
    if (data.has_postmortem) {
      setPostmortem(await api.getPostmortem(id));
    }
    // Reattach to a run still in flight from a previous visit: mounting the
    // stream component reconnects to the SSE endpoint, which replays the run's
    // buffered events and then follows it live to completion. Don't clobber a
    // run this component already started (working already set).
    setWorking((current) => {
      if (current) return current;
      if (data.analysis_running) return "analyze";
      if (data.postmortem_running) return "resolve";
      return null;
    });
    return data;
  }, [id]);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  function analyze() {
    setError(null);
    setWorking("analyze"); // AgentStream opens the SSE connection
  }

  async function onStreamDone() {
    try {
      await load();
    } catch (e) {
      setError(e.message);
    } finally {
      setWorking(null);
    }
  }

  function onStreamError(message) {
    setError(message);
    setWorking(null);
    load().catch(() => {});
  }

  function resolve() {
    setError(null);
    setWorking("resolve"); // PostmortemStream opens the SSE connection
  }

  async function onPostmortemDone() {
    try {
      await load();
    } catch (e) {
      setError(e.message);
    } finally {
      setWorking(null);
    }
  }

  function onPostmortemError(message) {
    setError(message);
    setWorking(null);
    load().catch(() => {});
  }

  if (error && !incident) return <div className="error-banner">{error}</div>;
  if (!incident) return <DetailSkeleton />;

  const diagnosis = incident.diagnosis;
  const displayStatus = working === "analyze" ? "analyzing" : incident.status;

  return (
    <div className="page">
      <Link to="/" className="back-link">
        ← All incidents
      </Link>

      <div className="detail-head">
        <div className="detail-title">
          <SeverityBadge severity={incident.severity} />
          <h1>
            <code>{incident.external_id}</code>
          </h1>
          <StatusBadge status={displayStatus} />
        </div>
        <div className="detail-meta">
          <span>
            {incident.service} · <code className="repo">{incident.repo}</code>
          </span>
          <span>Detected {formatTime(incident.detected_at)} UTC</span>
          {incident.resolved_at && (
            <span>Resolved {formatTime(incident.resolved_at)} UTC</span>
          )}
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <section className="card">
        <h2 className="card-title">Alert</h2>
        <p className="alert-text">{incident.alert}</p>
        {incident.signals.length > 0 && (
          <div className="signals">
            <div className="signals-label">Observed signals</div>
            {incident.signals.map((signal) => (
              <div key={signal} className="signal-line">
                <span className="signal-tick">▸</span> {signal}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* --- Agent section ------------------------------------------------ */}

      {working === "analyze" && (
        <AgentStream
          incidentId={id}
          onDone={onStreamDone}
          onError={onStreamError}
        />
      )}

      {!diagnosis && working !== "analyze" && (
        <section className="card card-cta">
          <div>
            <h2 className="card-title">Run the agent</h2>
            <p className="cta-sub">
              The agent will pull recent commits, search runbooks, estimate impact,
              and draft an advisory, then report back with a structured diagnosis.
            </p>
          </div>
          <button className="btn btn-primary btn-lg" onClick={analyze}>
            Analyze incident
          </button>
        </section>
      )}

      {diagnosis && working !== "analyze" && (
        <>
          <section className="card">
            <h2 className="card-title">
              Diagnosis
              <ConfidenceMeter confidence={diagnosis.confidence} />
              {incident.status !== "resolved" && (
                <button
                  className="btn btn-ghost btn-sm card-title-action"
                  onClick={analyze}
                >
                  Re-analyze
                </button>
              )}
            </h2>
            <div className="diagnosis-grid">
              <div className="diagnosis-item">
                <div className="diagnosis-label">Likely offending commit</div>
                <code className="commit-chip">{diagnosis.likely_commit}</code>
              </div>
              <div className="diagnosis-item">
                <div className="diagnosis-label">Runbook cited</div>
                <code className="runbook-chip">{diagnosis.runbook_used}</code>
              </div>
              <div className="diagnosis-item diagnosis-wide">
                <div className="diagnosis-label">Reasoning</div>
                <Markdown source={diagnosis.reasoning} className="diagnosis-reasoning" />
              </div>
              <div className="diagnosis-item diagnosis-wide">
                <div className="diagnosis-label">Estimated impact</div>
                <Markdown source={diagnosis.impact_summary} />
              </div>
              <div className="diagnosis-item diagnosis-wide">
                <div className="diagnosis-label">Suggested next steps</div>
                <ol className="next-steps">
                  {diagnosis.suggested_next_steps?.map((step) => (
                    <li key={step}>
                      <MarkdownInline source={step} />
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          </section>

          {incident.advisory_text && (
            <section>
              <h2 className="section-title">Advisory post</h2>
              <SlackCard
                text={incident.advisory_text}
                timestamp={incident.detected_at}
              />
            </section>
          )}

          {working === "resolve" && (
            <PostmortemStream
              incidentId={id}
              onDone={onPostmortemDone}
              onError={onPostmortemError}
            />
          )}

          {incident.status !== "resolved" && working !== "resolve" && (
            <section className="card card-cta">
              <div>
                <h2 className="card-title">Wrap up</h2>
                <p className="cta-sub">
                  Mark the incident resolved and have the agent draft a blameless
                  postmortem from everything above.
                </p>
              </div>
              <button className="btn btn-green btn-lg" onClick={resolve}>
                Resolve &amp; generate postmortem
              </button>
            </section>
          )}
        </>
      )}

      {postmortem && (
        <section className="card postmortem">
          <h2 className="card-title">Postmortem</h2>
          <Markdown source={postmortem} />
        </section>
      )}
    </div>
  );
}

function DetailSkeleton() {
  return (
    <div className="page">
      <Skeleton w={90} h={13} style={{ marginBottom: 22 }} />
      <div className="detail-head">
        <div className="detail-title">
          <Skeleton w={42} h={19} />
          <Skeleton w={220} h={26} />
          <Skeleton w={92} h={24} r={999} />
        </div>
        <div className="detail-meta">
          <Skeleton w={260} h={13} style={{ marginTop: 4 }} />
        </div>
      </div>
      <section className="card">
        <Skeleton w={48} h={15} style={{ marginBottom: 16 }} />
        <Skeleton w="72%" h={15} style={{ marginBottom: 18 }} />
        <Skeleton w="100%" h={96} r={8} />
      </section>
      <section className="card">
        <Skeleton w={86} h={15} style={{ marginBottom: 16 }} />
        <Skeleton w="52%" h={13} style={{ marginBottom: 10 }} />
        <Skeleton w="88%" h={13} style={{ marginBottom: 10 }} />
        <Skeleton w="64%" h={13} />
      </section>
    </div>
  );
}

function ConfidenceMeter({ confidence }) {
  const level = CONFIDENCE_LEVEL[confidence] ?? 0;
  return (
    <span className={`confidence confidence-${confidence}`}>
      {[1, 2, 3].map((i) => (
        <span key={i} className={`confidence-bar ${i <= level ? "on" : ""}`} />
      ))}
      {confidence} confidence
    </span>
  );
}
