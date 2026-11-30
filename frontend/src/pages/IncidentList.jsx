import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, formatTime, relativeTime } from "../api";
import { StatusBadge, SeverityBadge } from "../components/StatusBadge";
import { Skeleton } from "../components/Skeleton";

export default function IncidentList() {
  const [incidents, setIncidents] = useState(null);
  const [error, setError] = useState(null);
  const [resetting, setResetting] = useState(false);
  const navigate = useNavigate();

  const load = useCallback(() => {
    api
      .listIncidents()
      .then((rows) => {
        setIncidents(rows);
        setError(null); // a successful poll clears a transient failure
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    load();
    // Poll so incidents created out-of-band (e.g. a GitHub push webhook)
    // appear within a few seconds — but only while the tab is visible.
    let id = null;
    const startPolling = () => {
      if (id === null) id = setInterval(load, 5000);
    };
    const stopPolling = () => {
      clearInterval(id);
      id = null;
    };
    const onVisibility = () => {
      if (document.hidden) {
        stopPolling();
      } else {
        load();
        startPolling();
      }
    };
    if (!document.hidden) startPolling();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stopPolling();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [load]);

  async function resetDemo() {
    if (!window.confirm("Reset demo data? This deletes all incidents and restores the sample incidents.")) {
      return;
    }
    setResetting(true);
    setError(null);
    try {
      await api.resetDemo();
      setIncidents(null);
      load();
    } catch (e) {
      setError(e.message);
    } finally {
      setResetting(false);
    }
  }

  if (error && !incidents) {
    return (
      <div className="error-banner">
        Couldn&apos;t reach the backend: {error}.
        {import.meta.env.DEV && " Is uvicorn running on :8000?"}
      </div>
    );
  }
  const counts = (incidents ?? []).reduce(
    (acc, incident) => ({ ...acc, [incident.status]: (acc[incident.status] || 0) + 1 }),
    {},
  );

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Incidents</h1>
          <p className="page-sub">
            Simulated production alerts and what the agent made of them.
          </p>
        </div>
        <div className="page-head-actions">
          <button
            className="btn btn-ghost"
            onClick={resetDemo}
            disabled={resetting}
          >
            {resetting ? "Resetting…" : "Reset demo data"}
          </button>
          <Link className="btn btn-primary" to="/new">
            New incident
          </Link>
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}

      {!incidents ? (
        <ListSkeleton />
      ) : (
        <>
          <div className="stat-strip">
            <Stat label="Total" value={incidents.length} />
            <Stat label="Received" value={counts.open || 0} tone="open" />
            <Stat label="Diagnosed" value={counts.diagnosed || 0} tone="diagnosed" />
            <Stat label="Resolved" value={counts.resolved || 0} tone="resolved" />
          </div>

          {incidents.length === 0 ? (
            <div className="empty-state">
              <p>No incidents yet.</p>
              <Link className="btn btn-primary" to="/new">
                Trigger your first incident
              </Link>
            </div>
          ) : (
            <div className="incident-table">
              <div className="incident-row incident-row-head">
                <span>Incident</span>
                <span>Service</span>
                <span>Alert</span>
                <span>Status</span>
                <span>Detected</span>
              </div>
              {incidents.map((incident) => (
                <button
                  key={incident.id}
                  className="incident-row"
                  onClick={() => navigate(`/incidents/${incident.id}`)}
                >
                  <span className="incident-id">
                    <SeverityBadge severity={incident.severity} />
                    <code>{incident.external_id}</code>
                  </span>
                  <span className="incident-service">{incident.service}</span>
                  <span className="incident-alert" title={incident.alert}>
                    {incident.alert}
                  </span>
                  <span>
                    <StatusBadge status={liveStatus(incident)} />
                  </span>
                  <span className="incident-time" title={formatTime(incident.detected_at)}>
                    {formatTime(incident.detected_at)}
                    <small>{relativeTime(incident.detected_at)}</small>
                  </span>
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

// Overlay the live-run flags (from the SSE registry) onto the stored status so
// a run started in the detail view shows as "Analyzing"/"Resolving" here too,
// even while the user is browsing the list. Display-only — the DB status is
// still "open"/"diagnosed" until the agent finishes.
function liveStatus(incident) {
  if (incident.analysis_running) return "analyzing";
  if (incident.postmortem_running) return "resolving";
  return incident.status;
}

function ListSkeleton() {
  return (
    <>
      <div className="stat-strip">
        {[0, 1, 2, 3].map((i) => (
          <div className="stat" key={i}>
            <Skeleton w={36} h={26} />
            <Skeleton w={70} h={12} style={{ marginTop: 8 }} />
          </div>
        ))}
      </div>
      <div className="incident-table">
        <div className="incident-row incident-row-head">
          <span>Incident</span>
          <span>Service</span>
          <span>Alert</span>
          <span>Status</span>
          <span>Detected</span>
        </div>
        {[0, 1, 2, 3, 4].map((i) => (
          <div className="incident-row skeleton-row" key={i}>
            <span className="incident-id">
              <Skeleton w={42} h={19} />
              <Skeleton w={96} h={13} />
            </span>
            <Skeleton w={104} h={13} />
            <Skeleton w={`${72 - i * 9}%`} h={13} />
            <Skeleton w={82} h={22} r={999} />
            <Skeleton w={88} h={13} />
          </div>
        ))}
      </div>
    </>
  );
}

function Stat({ label, value, tone }) {
  return (
    <div className={`stat ${tone ? `stat-${tone}` : ""}`}>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}
