import { useMemo, useState } from "react";
import { pct } from "../api";
import { ReplayChart } from "./ReplayChart";
import { Verdict } from "./Verdict";

const name = (f) => (f.kind === "commit" ? f.id : f.short);
const sentence = (s) => s[0].toUpperCase() + s.slice(1);

/**
 * The replay with a switch for every suspect. Switching one off swaps in the
 * replay that was run without it.
 */
export function ReplayLab({ experiment, compact = false }) {
  const { toggles, worlds, measure = "Requests that fail" } = experiment;
  const timed = worlds[0].series.length > 0; // some outages have a result but no timeline
  const [off, setOff] = useState(() => new Set());
  const [showAll, setShowAll] = useState(false);

  const factors = useMemo(() => {
    const order = { cause: 0, latent: 1, trigger: 2, contributor: 3 };
    return experiment.factors
      .filter((f) => toggles.includes(f.id))
      .sort((a, b) => (order[a.verdict] ?? 9) - (order[b.verdict] ?? 9));
  }, [experiment, toggles]);

  const find = (isOn) =>
    worlds.find((w) => w.on.length === toggles.filter(isOn).length && w.on.every((id) => isOn(id)));
  const happened = find(() => true);
  const chosen = find((id) => !off.has(id));
  const yMax = useMemo(
    () => Math.max(...worlds.flatMap((w) => w.series.map((p) => p[1])), ...experiment.observed.map((o) => o.error_pct)),
    [worlds, experiment],
  );

  const removed = factors.filter((f) => off.has(f.id));
  const chosenLabel =
    removed.length === factors.length ? "Without any of them" : `Without ${removed.map(name).join(" and ")}`;

  function toggle(id) {
    const next = new Set(off);
    if (!next.delete(id)) next.add(id);
    setOff(next);
  }

  const relevant = factors.filter((f) => f.verdict !== "no_effect");
  const columns = showAll ? factors : relevant;
  const rows = (showAll ? worlds : worlds.filter((w) => factors.every((f) => relevant.includes(f) || w.on.includes(f.id))))
    .slice()
    .sort((a, b) => a.on.length - b.on.length || a.error_pct - b.error_pct);

  const combinations = (
    <div className="scroll-x">
      <table className="combos">
        <thead>
          <tr>
            {columns.map((f) => (
              <th key={f.id} scope="col">
                {f.kind === "commit" ? <code>{f.id}</code> : sentence(f.short)}
              </th>
            ))}
            <th scope="col">{measure}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((w) => (
            <tr
              key={w.id}
              className={w.id === chosen.id ? "is-chosen" : ""}
              onClick={() => setOff(new Set(toggles.filter((id) => !w.on.includes(id))))}
            >
              {columns.map((f) => (
                <td key={f.id}>{w.on.includes(f.id) ? "On" : <span className="muted">Off</span>}</td>
              ))}
              <td>
                <button type="button" className="combo-result" aria-label={`Show ${pct(w.error_pct)} in the chart`}>
                  <span className={`bar ${w.fails ? "bar-fail" : ""}`} style={{ width: `${(140 * w.error_pct) / yMax}px` }} />
                  {pct(w.error_pct)}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );

  return (
    <>
      <div className="lab">
        <div className="lab-switches">
          <div className="readout" aria-live="polite">
            <strong className={chosen.fails ? "is-failing" : "is-fine"}>{pct(chosen.error_pct)}</strong>
            <span>
              {experiment.measure ?? "of requests fail"}
              <br />
              {off.size === 0 ? experiment.full ? "with everything in place" : "with everything that happened" : lowerFirst(chosenLabel)}
            </span>
          </div>
          {factors.map((f) => (
            <button
              key={f.id}
              type="button"
              role="switch"
              aria-checked={!off.has(f.id)}
              className={`switch-row verdict-${f.verdict}`}
              onClick={() => toggle(f.id)}
            >
              <span className="switch" aria-hidden="true" />
              <span className="switch-text">
                <span className="switch-name">
                  {f.kind === "commit" ? <code>{f.id}</code> : f.label}
                  {!compact && <Verdict verdict={f.verdict} />}
                </span>
                <span className="switch-detail">{f.kind === "commit" ? f.label : f.detail}</span>
              </span>
            </button>
          ))}
        </div>
        {timed ? (
          <ReplayChart
            experiment={experiment}
            happened={happened}
            chosen={chosen}
            chosenLabel={chosenLabel}
            off={off}
            yMax={yMax}
          />
        ) : (
          <div className="lab-table">{combinations}</div>
        )}
      </div>

      {!compact && timed && (
        <section className="block">
          <h2>Every combination</h2>
          <p className="lede">
            {showAll
              ? "Every switch setting was replayed. Pick a row to see it in the chart."
              : "The changes that mattered, on and off. Pick a row to see it in the chart."}
          </p>
          {combinations}
          {relevant.length < factors.length && (
            <button type="button" className="link" onClick={() => setShowAll(!showAll)}>
              {showAll ? "Show only what mattered" : `Show all ${worlds.length} combinations`}
            </button>
          )}
          <OtherCommits experiment={experiment} />
        </section>
      )}
    </>
  );
}

function OtherCommits({ experiment }) {
  const others = experiment.factors.filter((f) => !experiment.toggles.includes(f.id));
  if (others.length === 0) return null;
  return (
    <>
      <h3>Not replayed</h3>
      <ul className="plain-list">
        {others.map((f) => (
          <li key={f.id}>
            <code>{f.id}</code> {f.label}. <span className="muted">{f.reason}</span>
          </li>
        ))}
      </ul>
    </>
  );
}

const lowerFirst = (s) => s[0].toLowerCase() + s.slice(1);
