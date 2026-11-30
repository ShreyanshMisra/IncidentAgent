import { formatClock } from "../api";
import { Markdown } from "./Markdown";

/**
 * Everything the agent saw, as persisted with the diagnosis: a metrics chart
 * with onset/deploy markers, the candidate commits (culprit highlighted, diffs
 * expandable), the cited runbook, the impact math, grounding rejections, and
 * the raw tool trace. Lets a reviewer verify each claim after the fact.
 */
export function EvidencePanel({ evidence, diagnosis }) {
  const calls = evidence.tool_calls ?? [];
  const lastOk = (name) => [...calls].reverse().find((c) => c.name === name && !c.is_error);

  const metrics = lastOk("get_service_metrics")?.output;
  const commits = dedupeCommits(calls);
  const culprit = commits.find((c) => c.hash === diagnosis.likely_commit);
  const runbookHits = calls
    .filter((c) => c.name === "search_runbooks" && !c.is_error)
    .flatMap((c) => c.output);
  const cited = runbookHits.find((r) => r.runbook === diagnosis.runbook_used);
  const impact = lastOk("estimate_impact")?.output;

  return (
    <section className="card evidence">
      <h2 className="card-title">Evidence</h2>
      <RunStats evidence={evidence} />

      {metrics?.points?.length > 0 && (
        <EvidenceBlock title="Error rate around the incident">
          <MetricsChart metrics={metrics} deployAt={culprit?.timestamp} deployHash={culprit?.hash} />
        </EvidenceBlock>
      )}

      {commits.length > 0 && (
        <EvidenceBlock title={`Candidate commits (${commits.length})`}>
          <CommitsTable commits={commits} culprit={diagnosis.likely_commit} onset={evidence.symptom_onset} />
        </EvidenceBlock>
      )}

      {runbookHits.length > 0 && (
        <EvidenceBlock title="Runbooks matched">
          <div className="runbook-hits">
            {dedupeBy(runbookHits, (r) => r.runbook).map((r) => (
              <span
                key={r.runbook}
                className={`runbook-hit ${r.runbook === diagnosis.runbook_used ? "runbook-hit-cited" : ""}`}
              >
                {r.runbook} <small>{r.score}</small>
              </span>
            ))}
          </div>
          {cited && (
            <details className="evidence-details">
              <summary>Read the cited runbook: {cited.runbook}</summary>
              <Markdown source={cited.content} className="runbook-body" />
            </details>
          )}
        </EvidenceBlock>
      )}

      {impact && (
        <EvidenceBlock title="Impact math">
          <ul className="impact-math">
            {Object.entries(impact.math).map(([label, line]) => (
              <li key={label}>
                <span>{label.replaceAll("_", " ")}</span>
                <code>{line}</code>
              </li>
            ))}
          </ul>
          {impact.note && <p className="evidence-note">{impact.note}</p>}
        </EvidenceBlock>
      )}

      {evidence.validation_rejections?.length > 0 && (
        <EvidenceBlock title="Grounding checks">
          {evidence.validation_rejections.map((r, i) => (
            <div key={i} className="rejection">
              <strong>{r.auto_corrected ? "Auto-corrected" : `Submission ${i + 1} rejected`}:</strong>
              <ul>
                {r.problems.map((p, j) => (
                  <li key={j}>{p}</li>
                ))}
              </ul>
            </div>
          ))}
        </EvidenceBlock>
      )}

      <EvidenceBlock title={`Raw tool trace (${calls.length} calls)`}>
        <ol className="tool-trace">
          {calls.map((call) => (
            <li key={call.id} className={call.is_error ? "trace-error" : ""}>
              <details>
                <summary>
                  <code>{call.name}</code>
                  <span className="trace-input">{compactInput(call.input)}</span>
                  {call.is_error && <span className="trace-badge">error</span>}
                  {call.duration_ms != null && <span className="trace-ms">{call.duration_ms} ms</span>}
                </summary>
                <pre>{JSON.stringify(call.input, null, 2)}</pre>
                <pre>{typeof call.output === "string" ? call.output : JSON.stringify(call.output, null, 2)}</pre>
              </details>
            </li>
          ))}
        </ol>
      </EvidenceBlock>
    </section>
  );
}

function EvidenceBlock({ title, children }) {
  return (
    <div className="evidence-block">
      <div className="diagnosis-label">{title}</div>
      {children}
    </div>
  );
}

function RunStats({ evidence }) {
  if (evidence.precomputed) {
    return (
      <p className="evidence-note evidence-precomputed">
        <span className="trace-badge">sample</span> {evidence.note}
      </p>
    );
  }
  const u = evidence.usage ?? {};
  const prompt = (u.input_tokens ?? 0) + (u.cache_read_input_tokens ?? 0) + (u.cache_creation_input_tokens ?? 0);
  const hit = prompt ? Math.round((100 * (u.cache_read_input_tokens ?? 0)) / prompt) : 0;
  const stats = [
    ["Model", evidence.model],
    ["Duration", evidence.duration_ms != null ? `${(evidence.duration_ms / 1000).toFixed(1)}s` : "–"],
    ["Turns", evidence.iterations],
    ["Tokens in / out", `${prompt.toLocaleString()} / ${(u.output_tokens ?? 0).toLocaleString()}`],
    ["Prompt cache hits", `${hit}%`],
  ];
  return (
    <>
      <dl className="run-stats">
        {stats.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      {evidence.fallback && (
        <p className="evidence-note evidence-warn">
          The agent did not submit a diagnosis in its turn budget; the diagnosis above is a
          low-confidence placeholder.
        </p>
      )}
    </>
  );
}

const W = 640;
const H = 150;
const PAD = { top: 14, right: 12, bottom: 24, left: 36 };

function MetricsChart({ metrics, deployAt, deployHash }) {
  const points = metrics.points.filter((p) => typeof p.error_rate_pct === "number");
  if (points.length < 2) return null;
  const t = (iso) => new Date(iso).getTime();
  const t0 = t(points[0].timestamp);
  const t1 = t(points[points.length - 1].timestamp);
  const maxY = Math.max(...points.map((p) => p.error_rate_pct), metrics.baseline?.error_rate_pct ?? 0) * 1.15 || 1;
  const x = (ms) => PAD.left + ((ms - t0) / (t1 - t0)) * (W - PAD.left - PAD.right);
  const y = (v) => PAD.top + (1 - v / maxY) * (H - PAD.top - PAD.bottom);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(t(p.timestamp)).toFixed(1)},${y(p.error_rate_pct).toFixed(1)}`).join(" ");
  const area = `${path} L${x(t1).toFixed(1)},${y(0)} L${x(t0).toFixed(1)},${y(0)} Z`;
  const onset = metrics.symptom_onset;
  const deployMs = deployAt ? t(deployAt) : null;
  const deployVisible = deployMs != null && deployMs >= t0 && deployMs <= t1;
  const baseline = metrics.baseline?.error_rate_pct;

  return (
    <figure className="metrics-chart">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Error rate over time with onset and deploy markers">
        {[0, maxY / 2, maxY].map((v) => (
          <g key={v}>
            <line x1={PAD.left} x2={W - PAD.right} y1={y(v)} y2={y(v)} className="chart-grid" />
            <text x={PAD.left - 6} y={y(v) + 3} className="chart-axis" textAnchor="end">
              {v.toFixed(v < 10 ? 1 : 0)}%
            </text>
          </g>
        ))}
        {baseline != null && (
          <line x1={PAD.left} x2={W - PAD.right} y1={y(baseline)} y2={y(baseline)} className="chart-baseline" />
        )}
        <path d={area} className="chart-area" />
        <path d={path} className="chart-line" />
        {points.map((p) => (
          <circle key={p.timestamp} cx={x(t(p.timestamp))} cy={y(p.error_rate_pct)} r="2.5" className="chart-dot" />
        ))}
        {deployVisible && (
          <Marker x={x(deployMs)} label={`deploy ${deployHash}`} className="chart-deploy" anchor="end" />
        )}
        {onset && <Marker x={x(t(onset.timestamp))} label={`onset ${formatClock(onset.timestamp)}`} className="chart-onset" />}
        <text x={PAD.left} y={H - 6} className="chart-axis">{formatClock(points[0].timestamp)}</text>
        <text x={W - PAD.right} y={H - 6} className="chart-axis" textAnchor="end">
          {formatClock(points[points.length - 1].timestamp)} UTC
        </text>
      </svg>
      <figcaption>
        <span className="legend legend-line">error rate</span>
        {baseline != null && <span className="legend legend-baseline">baseline {baseline}%</span>}
        {onset && <span className="legend legend-onset">symptom onset</span>}
        {deployVisible && <span className="legend legend-deploy">cited deploy</span>}
        {deployMs != null && !deployVisible && (
          <span className="legend">cited deploy at {formatClock(deployAt)} is outside the window</span>
        )}
      </figcaption>
    </figure>
  );
}

function Marker({ x, label, className, anchor = "start" }) {
  return (
    <g className={className}>
      <line x1={x} x2={x} y1={PAD.top - 4} y2={H - PAD.bottom} />
      <text x={anchor === "end" ? x - 4 : x + 4} y={PAD.top + 6} textAnchor={anchor}>
        {label}
      </text>
    </g>
  );
}

function CommitsTable({ commits, culprit, onset }) {
  const onsetMs = onset ? new Date(onset).getTime() : null;
  return (
    <div className="commits-table">
      {commits.map((c) => {
        const after = onsetMs != null && new Date(c.timestamp).getTime() > onsetMs;
        return (
          <details key={c.hash} className={`commit-row ${c.hash === culprit ? "commit-culprit" : ""}`}>
            <summary>
              <code className="commit-hash">{c.hash}</code>
              <span className="commit-time">{formatClock(c.timestamp)}</span>
              <span className="commit-msg">{c.message}</span>
              {c.hash === culprit && <span className="trace-badge badge-culprit">cited</span>}
              {after && <span className="trace-badge">after onset</span>}
            </summary>
            <div className="commit-files">{(c.files_changed ?? []).join(", ") || "no file list"}</div>
            {c.patch ? <DiffView patch={c.patch} /> : <div className="evidence-note">No diff available.</div>}
          </details>
        );
      })}
    </div>
  );
}

function DiffView({ patch }) {
  return (
    <pre className="diff">
      {patch.split("\n").map((line, i) => {
        const cls = line.startsWith("+") && !line.startsWith("+++")
          ? "diff-add"
          : line.startsWith("-") && !line.startsWith("---")
            ? "diff-del"
            : line.startsWith("@@") || line.startsWith("diff --git")
              ? "diff-hunk"
              : "";
        return (
          <span key={i} className={cls}>
            {line}
            {"\n"}
          </span>
        );
      })}
    </pre>
  );
}

function dedupeBy(items, key) {
  const seen = new Set();
  return items.filter((item) => {
    const k = key(item);
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
}

function dedupeCommits(calls) {
  const commits = calls
    .filter((c) => c.name === "get_recent_commits" && !c.is_error && Array.isArray(c.output))
    .flatMap((c) => c.output);
  return dedupeBy(commits, (c) => c.hash).sort(
    (a, b) => new Date(b.timestamp) - new Date(a.timestamp),
  );
}

function compactInput(input) {
  const text = Object.values(input ?? {})
    .map((v) => (typeof v === "string" ? v : JSON.stringify(v)))
    .join(" · ");
  return text.length > 90 ? `${text.slice(0, 90)}…` : text;
}
