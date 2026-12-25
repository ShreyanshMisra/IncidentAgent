import { useState } from "react";
import { openStream, pct } from "../api";
import { ticks, useWidth } from "../useChart";

const SCALE = { "%": 100, ms: 1000 };

/** Everything a sceptic would ask: does it match, does it repeat, where does it stop being true. */
export function Limits({ experiment }) {
  const { fidelity, robustness, assumptions, sweep } = experiment;
  return (
    <section className="block">
      <h2>Should you believe it?</h2>
      <p className="lede">
        This is a simulation of the service, not production. Here is how well it matches, and where it stops matching.
      </p>
      <div className="limits">
        <div>
          <h3>Against what monitoring recorded</h3>
          <table className="plain-table">
            <thead>
              <tr>
                <th scope="col">Check</th>
                <th scope="col">Recorded</th>
                <th scope="col">Replayed</th>
              </tr>
            </thead>
            <tbody>
              {fidelity.checks.map((c) => (
                <tr key={c.name}>
                  <th scope="row">{c.name}</th>
                  <td>{c.recorded}</td>
                  <td className={c.ok ? "" : "tone-bad"}>
                    {c.replayed}
                    {!c.ok && " (doesn't match)"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {robustness && (
            <p>
              Repeated with {robustness.of} different sets of traffic, the result held {robustness.held} times.
            </p>
          )}
          <h3>What it assumes</h3>
          <ul className="bullets">
            {assumptions.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        </div>
        {sweep && <Sweep experiment={experiment} />}
      </div>
      <Receipt experiment={experiment} />
    </section>
  );
}

export function Sweep({ experiment }) {
  const { sweep, factors, threshold_pct: threshold } = experiment;
  const [ref, width] = useWidth(420);
  const factor = factors.find((f) => f.id === sweep.compare);
  const label = factor?.kind === "commit" ? factor.id : factor?.short; // none: no commit is to blame
  const show = (v) => `${Number((v * (SCALE[sweep.unit] ?? 1)).toPrecision(3))}${sweep.unit}`;

  const pad = { left: 44, right: 22, top: 10, bottom: 26 };
  const height = 220;
  const points = sweep.points;
  const yTicks = ticks(Math.max(...points.flatMap((p) => [p.with_pct, p.without_pct ?? 0])));
  const x = (i) => pad.left + (i / (points.length - 1)) * (width - pad.left - pad.right);
  const y = (v) => pad.top + (1 - v / yTicks[yTicks.length - 1]) * (height - pad.top - pad.bottom);
  const path = (key) => points.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p[key])}`).join("");
  const broken = points.filter((p) => !p.holds);

  return (
    <div>
      <h3>{sweep.label}</h3>
      <figure ref={ref} className="sweep">
        {!label && sweep.measure && <figcaption className="legend">{sweep.measure}</figcaption>}
        {label && (
          <figcaption className="legend">
            <span>
              <i className="key key-happened" /> With {label}
            </span>
            <span>
              <i className="key key-chosen" /> Without it
            </span>
          </figcaption>
        )}
        <svg width={width} height={height} role="img" aria-label={`Error rate ${label ? `with and without ${label}, ` : ""}by ${sweep.label.toLowerCase()}`}>
          {yTicks.map((v) => (
            <g key={v}>
              <line className="grid" x1={pad.left} x2={width - pad.right} y1={y(v)} y2={y(v)} />
              <text className="tick" x={pad.left - 8} y={y(v) + 4} textAnchor="end">
                {v}%
              </text>
            </g>
          ))}
          {points.map((p, i) => (
            <text
              key={p.value}
              className={`tick ${p.value === sweep.actual ? "tick-actual" : ""}`}
              x={x(i)}
              y={height - 6}
              textAnchor="middle"
            >
              {show(p.value)}
            </text>
          ))}
          {label && <path className="line-chosen" d={path("without_pct")} />}
          <path className="line-happened" d={path("with_pct")} />
          {points.map((p, i) => (
            <circle key={p.value} className="dot-happened" cx={x(i)} cy={y(p.with_pct)} r="4">
              <title>{`${show(p.value)}: ${pct(p.with_pct)}${label ? ` with, ${pct(p.without_pct)} without` : ""}`}</title>
            </circle>
          ))}
        </svg>
      </figure>
      <p>
        {sweep.note ? sweep.note : broken.length === 0
          ? `The result held at every value tried. The incident was at ${show(sweep.actual)}.`
          : `The incident was at ${show(sweep.actual)}. At ${list(broken.map((p) => show(p.value)))}, ${label ? `taking out ${label} doesn't decide whether the service fails` : `fewer than ${pct(threshold)} of requests fail, too few to count as this outage`}.`}
      </p>
    </div>
  );
}

function list(items) {
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} or ${items[items.length - 1]}`;
}

function Receipt({ experiment }) {
  const { receipt } = experiment;
  const [run, setRun] = useState(null); // null | {done,total} | {matches} | {error}

  function rerun() {
    setRun({ done: 0, total: receipt.replays });
    const source = openStream(`/incidents/${experiment.incidentId}/experiment/rerun`);
    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      if (event.type === "lab_progress") setRun({ done: event.done, total: event.total });
      if (event.type === "rerun") setRun(event);
      if (event.type === "error") setRun({ error: event.message });
      if (event.type === "done" || event.type === "error") source.close();
    };
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED) setRun({ error: "Couldn't start the replays. Try again in a minute." });
    };
  }

  const running = run && run.done !== undefined;
  return (
    <div className="receipt">
      <div>
        <h3>Run it yourself</h3>
        <p>
          {receipt.replays.toLocaleString()} replays, {receipt.requests.toLocaleString()} simulated requests, same result
          every time. Fingerprint <code>{receipt.hash.slice(0, 12)}</code>.
        </p>
      </div>
      <button type="button" className="btn" onClick={rerun} disabled={running}>
        {running ? `Replaying ${run.done} of ${run.total}` : "Run every replay again"}
      </button>
      {run?.matches === true && (
        <p className="tone-good" role="status">
          Every number came out the same. Fingerprint <code>{run.got.slice(0, 12)}</code>.
        </p>
      )}
      {run?.matches === false && (
        <p className="tone-bad" role="status">
          The results differ: <code>{run.got.slice(0, 12)}</code>.
        </p>
      )}
      {run?.error && <p className="tone-bad">{run.error}</p>}
    </div>
  );
}
