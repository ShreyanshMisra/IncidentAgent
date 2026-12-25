import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, formatTime } from "../api";
import { AgentStream } from "../components/AgentStream";
import { EvidencePanel } from "../components/EvidencePanel";
import { Fixes } from "../components/Fixes";
import { Limits } from "../components/Limits";
import { Markdown, MarkdownInline } from "../components/Markdown";
import { Origin } from "../components/Origin";
import { PostmortemStream } from "../components/PostmortemStream";
import { ReplayLab } from "../components/ReplayLab";
import { SlackCard } from "../components/SlackCard";
import { Status } from "../components/StatusBadge";
import { useSession } from "../session";

export default function IncidentDetail() {
  const { id } = useParams();
  const { health, access } = useSession();
  const [incident, setIncident] = useState(null);
  const [evidence, setEvidence] = useState(null);
  const [experiment, setExperiment] = useState(null);
  const [postmortem, setPostmortem] = useState(null);
  const [working, setWorking] = useState(null); // "analyze" | "resolve" | null
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    const data = await api.getIncident(id);
    const [ev, exp, pm] = await Promise.all([
      data.has_evidence ? api.getEvidence(id) : null,
      data.diagnosis ? api.getExperiment(id).catch(() => null) : null, // 404: no replica
      data.has_postmortem ? api.getPostmortem(id) : null,
    ]);
    setIncident(data);
    setEvidence(ev);
    setExperiment(exp && { ...exp, incidentId: data.id });
    setPostmortem(pm);
    // Reattach to a run still in flight from an earlier visit. The stream
    // replays its events, then follows it live.
    setWorking(
      (current) =>
        current ?? (data.analysis_running ? "analyze" : data.postmortem_running ? "resolve" : null),
    );
  }, [id]);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  function start(kind) {
    setError(null);
    setWorking(kind); // the stream component opens the connection
  }

  async function onDone() {
    await load().catch((e) => setError(e.message));
    setWorking(null);
  }

  function onError(message) {
    setError(message);
    setWorking(null);
    load().catch(() => {});
  }

  if (!incident) return error ? <p className="error">{error}</p> : <p className="muted">Loading the incident</p>;

  const diagnosis = working === "analyze" ? null : incident.diagnosis;
  const usesModel = health?.engine === "claude" && access;
  const reproduced = experiment?.status === "reproduced";

  return (
    <>
      <p className="crumbs">
        <Link to="/">Incidents</Link>
      </p>
      <header className="incident-head">
        <h1>{diagnosis && reproduced ? experiment.headline.title : incident.alert}</h1>
        {diagnosis && reproduced && <p className="incident-detail">{experiment.headline.detail}</p>}
        <dl className="facts">
          <div>
            <dt>Status</dt>
            <dd>
              <Status incident={{ ...incident, analysis_running: working === "analyze", postmortem_running: working === "resolve" }} />
            </dd>
          </div>
          <div>
            <dt>Service</dt>
            <dd>{incident.service}</dd>
          </div>
          <div>
            <dt>Detected</dt>
            <dd>{formatTime(incident.detected_at)} UTC</dd>
          </div>
          <div>
            <dt>Severity</dt>
            <dd>{incident.severity}</dd>
          </div>
          {diagnosis && (
            <div>
              <dt>Confidence</dt>
              <dd>{sentence(diagnosis.confidence)}</dd>
            </div>
          )}
        </dl>
      </header>

      {error && <p className="error">{error}</p>}

      {!diagnosis && (
        <section className="block">
          <h2>What we know</h2>
          <ul className="bullets">
            {incident.signals.length === 0 && <li>Only the alert itself.</li>}
            {incident.signals.map((signal) => (
              <li key={signal}>{signal}</li>
            ))}
          </ul>
        </section>
      )}

      {working === "analyze" && <AgentStream incidentId={id} onDone={onDone} onError={onError} />}

      {!diagnosis && working !== "analyze" && (
        <div className="cta">
          <button type="button" className="btn btn-primary" onClick={() => start("analyze")}>
            Investigate
          </button>
          <p className="muted">
            {usesModel
              ? "Claude pulls the metrics and commits, replays the outage and writes up the cause."
              : "Pulls the metrics and commits, replays the outage and writes up the cause. No AI model is used."}
          </p>
        </div>
      )}

      {diagnosis && (
        <>
          {experiment && <ReplayLab experiment={experiment} />}
          {experiment && <Fixes experiment={experiment} />}

          <section className="block">
            <h2>What to do now</h2>
            <ol className="steps">
              {diagnosis.suggested_next_steps?.map((step) => (
                <li key={step}>
                  <MarkdownInline source={step} />
                </li>
              ))}
            </ol>
            <h3>Impact</h3>
            <Markdown source={diagnosis.impact_summary} />
            {reproduced && (
              <p>
                This outage now guards <strong>{incident.service}</strong>.{" "}
                <Link to="/gate">Try a change against it</Link>.
              </p>
            )}
          </section>

          {experiment?.origin && <Origin origin={experiment.origin} />}
          {experiment && <Limits experiment={experiment} />}

          <section className="block">
            <div className="block-head">
              <h2>Investigation</h2>
              {incident.status !== "resolved" && !working && (
                <button type="button" className="link" onClick={() => start("analyze")}>
                  Investigate again
                </button>
              )}
            </div>
            <Markdown source={diagnosis.reasoning} className="reasoning" />
            {evidence && <EvidencePanel evidence={evidence} diagnosis={diagnosis} />}
            {incident.advisory_text && (
              <details className="fold">
                <summary>Message for Slack</summary>
                <SlackCard text={incident.advisory_text} timestamp={incident.diagnosed_at ?? incident.detected_at} />
              </details>
            )}
          </section>

          {working === "resolve" && <PostmortemStream incidentId={id} onDone={onDone} onError={onError} />}

          {incident.status !== "resolved" && !working && (
            <div className="cta">
              <button type="button" className="btn btn-primary" onClick={() => start("resolve")}>
                Mark resolved and write the postmortem
              </button>
            </div>
          )}
        </>
      )}

      {postmortem && working !== "resolve" && (
        <section className="block postmortem">
          <Markdown source={postmortem} />
        </section>
      )}
    </>
  );
}

const sentence = (s) => s[0].toUpperCase() + s.slice(1);
