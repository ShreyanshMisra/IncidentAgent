import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, formatTime } from "../api";
import { ReplayLab } from "../components/ReplayLab";
import { Status } from "../components/StatusBadge";
import { useSession } from "../session";

const POLL_MS = 5000;
// The incident with the clearest story: neither half fails alone.
const SHOWCASE = "INC-2026-0714";

export default function IncidentList() {
  const [incidents, setIncidents] = useState(null);
  const [showcase, setShowcase] = useState(null);
  const [error, setError] = useState(null);
  const [resetting, setResetting] = useState(false);
  const { access } = useSession();

  const load = useCallback(
    () =>
      api
        .listIncidents()
        .then((rows) => {
          setIncidents(rows);
          setError(null);
        })
        .catch((e) => setError(e.message)),
    [],
  );

  useEffect(() => {
    load();
    // Incidents can also arrive from a webhook.
    const timer = setInterval(() => !document.hidden && load(), POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const showcaseId = incidents?.find((i) => i.external_id === SHOWCASE)?.id;
  useEffect(() => {
    if (showcaseId) api.getExperiment(showcaseId).then(setShowcase, () => {});
  }, [showcaseId]);

  async function reset() {
    if (!window.confirm("Delete every incident and guard, and bring back the samples?")) return;
    setResetting(true);
    try {
      await api.resetDemo();
      await load();
    } catch (e) {
      setError(e.message);
    } finally {
      setResetting(false);
    }
  }

  return (
    <>
      <div className="hero">
        <h1>Which commit broke production? Take it out and see.</h1>
        <p>
          Incident Agent replays an outage with and without each suspect commit, then tests the fix the same way. This is
          a checkout outage. Switch off <code>a1b2c3d</code>.
        </p>
      </div>
      {showcase && (
        <section className="showcase">
          <ReplayLab experiment={showcase} compact />
          <p className="showcase-more">
            <Link to={`/incidents/${showcaseId}`}>Read the full investigation</Link>
          </p>
        </section>
      )}

      <section className="block">
        <div className="block-head">
          <h2>Incidents</h2>
          {access && (
            <button type="button" className="link" onClick={reset} disabled={resetting}>
              {resetting ? "Resetting" : "Reset the samples"}
            </button>
          )}
        </div>
        {error && <p className="error">Couldn&apos;t load incidents: {error}</p>}
        {!incidents && !error && <p className="muted">Loading incidents</p>}
        {incidents?.length === 0 && (
          <p>
            There are no incidents. <Link to="/new">Start one</Link>.
          </p>
        )}
        <ul className="incidents">
          {incidents?.map((incident) => (
            <li key={incident.id}>
              <Link to={`/incidents/${incident.id}`}>
                <span className="incident-main">
                  <strong>{incident.alert}</strong>
                  <span className="muted">
                    {incident.service}, {formatTime(incident.detected_at)} UTC
                  </span>
                </span>
                <span className="incident-found">{finding(incident)}</span>
                <Status incident={incident} />
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

function finding({ diagnosis }) {
  if (!diagnosis) return null;
  if (diagnosis.likely_commit === "unknown") return "No commit to blame";
  return (
    <>
      Caused by <code>{diagnosis.likely_commit}</code>
    </>
  );
}
