import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { PasscodeForm } from "../components/Session";
import { useSession } from "../session";

const EMPTY = { service: "", repo: "", alert: "", severity: "SEV2", signals: "" };

export default function NewIncident() {
  const { access } = useSession();
  const navigate = useNavigate();
  const [templates, setTemplates] = useState([]);
  const [catalog, setCatalog] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState(EMPTY);

  useEffect(() => {
    api.listTemplates().then(setTemplates, (e) => setError(e.message));
    api.listServices().then(setCatalog, () => {});
  }, []);

  async function create(body) {
    setBusy(true);
    setError(null);
    try {
      const incident = await api.createIncident(body);
      navigate(`/incidents/${incident.id}`);
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  }

  const field = (key) => ({
    value: form[key],
    onChange: (e) => setForm({ ...form, [key]: e.target.value }),
  });

  return (
    <>
      <h1>New incident</h1>
      {error && <p className="error">{error}</p>}

      <section className="block">
        <h2>Start a sample</h2>
        <ul className="incidents">
          {templates.map((t) => (
            <li key={t.external_id}>
              <button type="button" disabled={busy} onClick={() => create({ template: t.external_id })}>
                <span className="incident-main">
                  <strong>{t.alert}</strong>
                  <span className="muted">{t.service}</span>
                </span>
                <span className="incident-found">Start</span>
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="block">
        <h2>Describe your own</h2>
        {!access ? (
          <PasscodeForm>
            Custom incidents are visible to everyone here, so they need the demo passcode. It also lets Claude run your
            investigations.
          </PasscodeForm>
        ) : (
          <form
            className="custom-form"
            onSubmit={(e) => {
              e.preventDefault();
              create({ ...form, signals: form.signals.split("\n").map((s) => s.trim()).filter(Boolean) });
            }}
          >
            <p className="muted">
              Only the sample services can be replayed. For anything else, commits are read from the public GitHub repo
              and the cause can only be guessed from timing.
            </p>
            <div className="form-row">
              <label>
                Service
                <input required list="services" {...field("service")} />
              </label>
              <label>
                Repository
                <input required list="repos" placeholder="owner/name" {...field("repo")} />
              </label>
              <label>
                Severity
                <select {...field("severity")}>
                  <option>SEV1</option>
                  <option>SEV2</option>
                  <option>SEV3</option>
                </select>
              </label>
            </div>
            <label>
              Alert
              <input required {...field("alert")} />
            </label>
            <label>
              What you&apos;ve noticed, one per line
              <textarea rows={3} {...field("signals")} />
            </label>
            <button className="btn btn-primary" disabled={busy} type="submit">
              Create incident
            </button>
            <datalist id="services">
              {Object.keys(catalog?.services ?? {}).map((s) => (
                <option key={s} value={s} />
              ))}
            </datalist>
            <datalist id="repos">
              {(catalog?.fixture_repos ?? []).map((s) => (
                <option key={s} value={s} />
              ))}
            </datalist>
          </form>
        )}
      </section>
    </>
  );
}
