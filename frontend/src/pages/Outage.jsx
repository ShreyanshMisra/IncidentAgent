import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, formatDate, pct } from "../api";
import { Diff } from "../components/Diff";
import { Sweep } from "../components/Limits";
import { ReplayLab } from "../components/ReplayLab";

/** The shape the replay components read, with time counted from the first point of the chart. */
function asExperiment(outage) {
  const { series } = outage.worlds.at(-1);
  const first = series[0]?.[0] ?? 0;
  const step = series.length > 1 ? series[1][0] - first : 60;
  // The last change to land is what set the outage off.
  const trigger = outage.factors.findLast((f) => f.kind !== "weakness")?.id;
  return {
    measure: outage.measure,
    full: "Everything in place",
    start: new Date(new Date(outage.start).getTime() + first * 1000).toISOString(),
    step_seconds: step,
    duration_seconds: series.length * step,
    observed: [],
    toggles: outage.factors.map((f) => f.id),
    factors: outage.factors.map((f) => ({ ...f, live: f.id === trigger ? -first : undefined })),
    worlds: outage.worlds.map((w) => ({
      ...w,
      id: w.on.join("+") || "none",
      error_pct: w.failed_pct,
      series: w.series.map(([t, v]) => [t - first, v]),
    })),
    sweep: outage.sweep && {
      ...outage.sweep,
      points: outage.sweep.points.map(([value, with_pct]) => ({ value, with_pct, holds: true })),
    },
  };
}

export default function Outage() {
  const { id } = useParams();
  const [outage, setOutage] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let current = true;
    setOutage(null);
    setError(null);
    api.getOutage(id).then(
      (data) => current && setOutage(data),
      (e) => current && setError(e.message),
    );
    return () => {
      current = false;
    };
  }, [id]);

  const experiment = useMemo(() => outage && asExperiment(outage), [outage]);
  if (error) return <p className="error">{error}</p>;
  if (!outage) return <p className="muted">Loading the outage</p>;

  const changed = outage.factors.filter((f) => f.diff);
  return (
    <>
      <p className="crumbs">
        <Link to="/outages">Real outages</Link>
      </p>
      <header className="incident-head">
        <h1>{outage.title}</h1>
        <p className="incident-detail">{outage.summary}</p>
        <dl className="facts">
          <div>
            <dt>Company</dt>
            <dd>{outage.company}</dd>
          </div>
          <div>
            <dt>Date</dt>
            <dd>{formatDate(outage.date)}</dd>
          </div>
          <div>
            <dt>Built from</dt>
            <dd>{outage.basis}</dd>
          </div>
        </dl>
      </header>

      <p className="finding">{outage.finding}</p>
      <ReplayLab key={outage.id} experiment={experiment} />

      <section className="block">
        <h2>Does it match the report?</h2>
        <div className="scroll-x">
          <table className="plain-table">
            <thead>
              <tr>
                <th scope="col">The report says</th>
                <th scope="col">Our replica</th>
              </tr>
            </thead>
            <tbody>
              {outage.facts.map((f) => (
                <tr key={f.says}>
                  <th scope="row">{f.says}</th>
                  <td className={f.ok ? "" : "tone-bad"}>
                    {f.shown}
                    {!f.ok && " (doesn't match)"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          Read the report:{" "}
          {outage.sources.map((s, i) => (
            <span key={s.url}>
              {i > 0 && ", "}
              <a href={s.url}>{s.title}</a>
            </span>
          ))}
        </p>
      </section>

      <section className="block">
        <h2>What fixes it</h2>
        <p className="lede">Each fix was applied with every other part of the outage still in place.</p>
        <div className="fixes">
          {outage.fixes.map((fix) => (
            <details key={fix.title}>
              <summary className="fix fix-short">
                <span>
                  {fix.title}
                  <small>{fix.source}</small>
                </span>
                <span>{pct(fix.failed_pct)}</span>
                <span className={fix.holds ? "tone-good" : "tone-bad"}>{fix.holds ? "Holds" : "Not enough alone"}</span>
              </summary>
              {fix.note && <p>{fix.note}</p>}
              <Diff patch={fix.diff} />
            </details>
          ))}
        </div>
      </section>

      <section className="block">
        <h2>What&apos;s real and what isn&apos;t</h2>
        <div className="limits">
          <div>
            <p>{outage.basis_detail}</p>
            <ul className="bullets">
              {outage.limits.map((l) => (
                <li key={l}>{l}</li>
              ))}
              <li>We built it knowing the answer, so it can&apos;t show we would have found the cause ourselves.</li>
            </ul>
          </div>
          {outage.sweep && <Sweep experiment={experiment} />}
        </div>
      </section>

      {changed.length > 0 && (
        <section className="block">
          <h2>The code behind each part</h2>
          {changed.map((f) => (
            <details key={f.id} className="fold">
              <summary>{f.label}</summary>
              <Diff patch={f.diff} />
            </details>
          ))}
        </section>
      )}
    </>
  );
}
