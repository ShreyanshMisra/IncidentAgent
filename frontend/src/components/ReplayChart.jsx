import { useMemo, useState } from "react";
import { formatClock, pct } from "../api";
import { ticks, timeTicks, useTween, useWidth } from "../useChart";

const ROW = 17; // one row of event labels
const CHAR = 7; // width of one label character, near enough for avoiding overlap

/**
 * Error rate over the incident window. The red line is the replay with
 * everything that happened. The blue dashed line is the chosen combination.
 * Rings are what production monitoring recorded.
 */
export function ReplayChart({ experiment, happened, chosen, chosenLabel, off, yMax }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState(null);
  const height = width > 560 ? 380 : 280;
  const same = !chosen || chosen.id === happened.id;
  const target = useMemo(() => (chosen ?? happened).series.map((p) => p[1]), [chosen, happened]);
  const line = useTween(target);

  const { duration_seconds: duration, start } = experiment;
  const startMs = new Date(start).getTime();
  const clock = (t, seconds = false) => formatClock(new Date(startMs + t * 1000).toISOString(), seconds);

  const pad = { left: 44, right: 14, bottom: 26 };
  const x = (t) => pad.left + (t / duration) * (width - pad.left - pad.right);
  const events = layoutEvents(experiment, x, width - pad.right);
  const top = 10 + ROW * (1 + Math.max(-1, ...events.map((e) => e.row)));
  const yTicks = ticks(yMax);
  const yTop = yTicks[yTicks.length - 1];
  const y = (v) => top + (1 - v / yTop) * (height - top - pad.bottom);
  const path = (points) => points.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join("");

  const times = happened.series.map((p) => p[0] + experiment.step_seconds / 2);
  const observed = experiment.observed ?? [];
  const interval = observed.length > 1 ? observed[1].t - observed[0].t : 300;

  function track(e) {
    const box = e.currentTarget.getBoundingClientRect();
    const t = ((e.clientX - box.left - pad.left) / (width - pad.left - pad.right)) * duration;
    const i = Math.round((t - times[0]) / experiment.step_seconds);
    setHover(Math.max(0, Math.min(times.length - 1, i)));
  }

  return (
    <figure className="replay-chart" ref={ref}>
      <figcaption className="legend">
        <span>
          <i className="key key-happened" /> {experiment.full ?? "What happened"}
        </span>
        <span className={same ? "legend-idle" : ""}>
          <i className="key key-chosen" /> {same ? "Switch something off to compare" : chosenLabel}
        </span>
        {observed.length > 0 && (
          <span>
            <i className="key key-recorded" /> Recorded by monitoring, {interval < 60 ? `${interval}-second` : `${interval / 60}-minute`} average
          </span>
        )}
      </figcaption>
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={`Error rate over the incident. ${experiment.full ?? "What happened"}: ${pct(happened.error_pct)}. ${
          same ? "" : `${chosenLabel}: ${pct(chosen.error_pct)}.`
        }`}
        onPointerMove={track}
        onPointerLeave={() => setHover(null)}
      >
        {yTicks.map((v) => (
          <g key={v}>
            <line className="grid" x1={pad.left} x2={width - pad.right} y1={y(v)} y2={y(v)} />
            <text className="tick" x={pad.left - 8} y={y(v) + 4} textAnchor="end">
              {v}%
            </text>
          </g>
        ))}
        {timeTicks(startMs / 1000, duration, width < 480 ? 4 : 8).map((t) => (
          <text key={t} className="tick" x={x(t)} y={height - 6} textAnchor={t === 0 ? "start" : t === duration ? "end" : "middle"}>
            {clock(t)}
          </text>
        ))}
        {events.map((e) => (
          <g key={e.id} className={`event event-${e.verdict} ${off.has(e.id) ? "event-off" : ""}`}>
            <line x1={x(e.live)} x2={x(e.live)} y1={8 + e.row * ROW} y2={height - pad.bottom} />
            <text x={x(e.live) + (e.flip ? -5 : 5)} y={17 + e.row * ROW} textAnchor={e.flip ? "end" : "start"}>
              {e.text}
            </text>
          </g>
        ))}
        {hover != null && (
          <line className="crosshair" x1={x(times[hover])} x2={x(times[hover])} y1={top} y2={height - pad.bottom} />
        )}
        <path className="line-happened" d={path(happened.series.map((p, i) => [times[i], p[1]]))} />
        {!same && <path className="line-chosen" d={path(line.map((v, i) => [times[i], v]))} />}
        {observed.map((p) => (
          <circle key={p.t} className="recorded" cx={x(p.t + interval / 2)} cy={y(p.error_pct)} r="4.5" />
        ))}
      </svg>
      {hover != null && (
        <div
          className="tooltip"
          style={x(times[hover]) > width / 2 ? { right: width - x(times[hover]) + 10 } : { left: x(times[hover]) + 10 }}
        >
          <strong>{clock(happened.series[hover][0], experiment.step_seconds % 60 !== 0)}</strong>
          <span>{experiment.full ?? "What happened"}: {pct(happened.series[hover][1])}</span>
          {!same && <span>{chosenLabel}: {pct(chosen.series[hover]?.[1])}</span>}
        </div>
      )}
    </figure>
  );
}

/** Labels for what went live in the window, stacked so they never overlap. */
function layoutEvents(experiment, x, right) {
  const rows = [];
  return experiment.factors
    .filter((f) => experiment.toggles.includes(f.id) && f.live >= 0 && f.live < experiment.duration_seconds)
    .sort((a, b) => a.live - b.live)
    .map((f) => {
      const text = f.short ?? f.id;
      const size = text.length * CHAR + 12;
      const flip = x(f.live) + size > right;
      const from = flip ? x(f.live) - size : x(f.live);
      let row = rows.findIndex((end) => end <= from);
      if (row < 0) row = rows.length;
      rows[row] = from + size;
      return { id: f.id, live: f.live, verdict: f.verdict, text, flip, row };
    });
}
