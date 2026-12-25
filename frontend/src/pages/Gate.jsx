import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, pct } from "../api";
import { Diff } from "../components/Diff";
import { useSession } from "../session";

const OWN = "own";

export default function Gate() {
  const { health } = useSession();
  const [guards, setGuards] = useState(null);
  const [changes, setChanges] = useState([]);
  const [picked, setPicked] = useState(null);
  const [error, setError] = useState(null);

  const loadGuards = useCallback(() => api.listGuards().then(setGuards), []);

  useEffect(() => {
    Promise.all([loadGuards(), api.listChanges().then(setChanges)]).catch((e) => setError(e.message));
  }, [loadGuards]);

  const guarded = new Set(guards?.map((g) => g.service));
  const change = changes.find((c) => c.id === picked);

  return (
    <>
      <div className="hero">
        <h1>Would this change bring the outage back?</h1>
        <p>
          Every outage you solve becomes a guard. A new change has to live through the same conditions before it merges.
        </p>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="gate">
        <section>
          <h2>Pick a change</h2>
          <ul className="picker">
            {changes.map((c) => (
              <li key={c.id}>
                <button type="button" aria-pressed={picked === c.id} onClick={() => setPicked(c.id)}>
                  <strong>{c.title}</strong>
                  <span className="muted">
                    {c.service}, {c.author}
                  </span>
                </button>
              </li>
            ))}
            {health?.custom_code_allowed && guards?.length > 0 && (
              <li>
                <button type="button" aria-pressed={picked === OWN} onClick={() => setPicked(OWN)}>
                  <strong>Write your own</strong>
                  <span className="muted">Edit a guarded service and try to break it</span>
                </button>
              </li>
            )}
          </ul>
        </section>

        <section className="gate-work">
          {!picked && <p className="muted">Each one looks reasonable in review. Most of them bring an outage back.</p>}
          {change && (
            <Check
              key={change.id}
              body={{ change: change.id }}
              guarded={guarded.has(change.service)}
              service={change.service}
              onChecked={loadGuards}
            >
              <h2>{change.title}</h2>
              <p>{change.description}</p>
              <Diff patch={change.diff} />
            </Check>
          )}
          {picked === OWN && <OwnChange guards={guards} onChecked={loadGuards} />}
        </section>
      </div>

      <section className="block">
        <h2>Guards</h2>
        {guards?.length === 0 && (
          <p>
            There are none yet. <Link to="/">Investigate an incident</Link> to create one.
          </p>
        )}
        <ul className="guards">
          {guards?.map((g) => (
            <li key={g.service}>
              <div>
                <strong>{g.title}</strong>
                <span className="muted">
                  {g.service}, from{" "}
                  {g.incident_id ? <Link to={`/incidents/${g.incident_id}`}>{g.incident}</Link> : g.incident}
                </span>
              </div>
              <p>
                {g.conditions.join(" ")} At most {pct(g.max_error_pct)} of requests may fail.
              </p>
              <span className="muted">
                {g.checked === 0 ? "Not used yet" : `Blocked ${g.blocked} of ${g.checked} changes`}
              </span>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

function OwnChange({ guards, onChecked }) {
  const [service, setService] = useState(guards[0].service);
  const [files, setFiles] = useState(null);
  const [path, setPath] = useState(null);
  const [edits, setEdits] = useState({});

  useEffect(() => {
    let current = true;
    api.getReplicaFiles(service).then((data) => {
      if (!current) return;
      setFiles(data.files);
      setPath(Object.keys(data.files)[0]);
      setEdits({});
    });
    return () => {
      current = false;
    };
  }, [service]);

  if (!files) return <p className="muted">Loading the code</p>;
  return (
    <Check key={service} body={{ service, files: edits }} guarded service={service} onChecked={onChecked}
      disabled={Object.keys(edits).length === 0}>
      <h2>Write your own</h2>
      <div className="own-pickers">
        <label>
          Service
          <select value={service} onChange={(e) => setService(e.target.value)}>
            {guards.map((g) => (
              <option key={g.service}>{g.service}</option>
            ))}
          </select>
        </label>
        <label>
          File
          <select value={path} onChange={(e) => setPath(e.target.value)}>
            {Object.keys(files).map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </label>
      </div>
      <textarea
        className="code-editor"
        aria-label={`Contents of ${path}`}
        rows={18}
        spellCheck={false}
        value={edits[path] ?? files[path] ?? ""}
        onChange={(e) => setEdits({ ...edits, [path]: e.target.value })}
      />
    </Check>
  );
}

function Check({ children, body, service, guarded, disabled, onChecked }) {
  const [result, setResult] = useState(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(null);

  async function run() {
    setRunning(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.checkChange(body));
      onChecked();
    } catch (e) {
      setError(e.message);
    } finally {
      setRunning(false);
    }
  }

  return (
    <>
      {children}
      {guarded ? (
        <button type="button" className="btn btn-primary" onClick={run} disabled={running || disabled}>
          {running ? "Replaying the outage" : "Check this change"}
        </button>
      ) : (
        <p>
          Nothing guards {service} yet. <Link to="/">Investigate its incident</Link> first.
        </p>
      )}
      {error && <p className="error">{error}</p>}
      {result && <Result result={result} />}
    </>
  );
}

function Result({ result }) {
  const blocked = result.verdict === "blocked";
  const failed = result.checks.find((c) => c.blocks && !c.ok);
  const why = failed?.errors_seen?.[0]?.message ?? failed?.note;
  return (
    <div className={`gate-result ${blocked ? "gate-blocked" : "gate-passed"}`} role="status">
      <h3>{blocked ? `Blocked: it would bring back ${result.incident}` : "Passed: the outage doesn't come back"}</h3>
      <table className="plain-table">
        <thead>
          <tr>
            <th scope="col">Replayed under</th>
            <th scope="col">Requests that fail</th>
            <th scope="col">Result</th>
          </tr>
        </thead>
        <tbody>
          {result.checks.map((c) => (
            <tr key={c.id}>
              <th scope="row">{c.title}</th>
              <td>{c.error_pct == null ? "Won't start" : pct(c.error_pct)}</td>
              <td className={c.ok ? "tone-good" : c.blocks ? "tone-bad" : "tone-warn"}>
                {c.ok ? "Fine" : c.blocks ? "Fails" : "Fails, doesn't block"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted">The limit is {pct(result.limit_pct)}.</p>
      {why && (
        <p>
          First error: <code className="wrap">{why}</code>
        </p>
      )}
    </div>
  );
}
