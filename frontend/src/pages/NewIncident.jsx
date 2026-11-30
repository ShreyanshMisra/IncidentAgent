import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { SeverityBadge } from "../components/StatusBadge";
import { Skeleton } from "../components/Skeleton";

export default function NewIncident() {
  const [templates, setTemplates] = useState(null);
  const [catalog, setCatalog] = useState(null);
  const [error, setError] = useState(null);
  const [firing, setFiring] = useState(null); // template id or "custom"
  const navigate = useNavigate();

  const [custom, setCustom] = useState({
    service: "",
    repo: "",
    alert: "",
    severity: "SEV2",
    signals: "",
  });

  useEffect(() => {
    api.listTemplates().then(setTemplates).catch((e) => setError(e.message));
    api.listServices().then(setCatalog).catch(() => {});
  }, []);

  const serviceInfo = catalog?.services?.[custom.service.trim()];
  const repo = custom.repo.trim();
  const repoIsFixture = catalog?.fixture_repos?.includes(repo);

  async function fire(body, key) {
    setFiring(key);
    setError(null);
    try {
      const incident = await api.createIncident(body);
      navigate(`/incidents/${incident.id}`);
    } catch (e) {
      setError(e.message);
      setFiring(null);
    }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Trigger an incident</h1>
          <p className="page-sub">
            Fire a simulated production alert. The agent takes it from there.
          </p>
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <h2 className="section-title">Sample incidents</h2>
      <div className="template-grid">
        {!templates &&
          [0, 1, 2, 3].map((i) => (
            <div className="template-card" key={i}>
              <div className="template-head">
                <Skeleton w={42} h={19} />
                <Skeleton w={120} h={13} />
              </div>
              <Skeleton w="90%" h={14} />
              <Skeleton w="70%" h={14} />
              <Skeleton w="82%" h={11} style={{ marginTop: 6 }} />
              <Skeleton w="64%" h={11} />
              <Skeleton w="100%" h={38} r={8} style={{ marginTop: 6 }} />
            </div>
          ))}
        {templates?.map((template) => (
          <div key={template.external_id} className="template-card">
            <div className="template-head">
              <SeverityBadge severity={template.severity} />
              <span className="template-service">{template.service}</span>
            </div>
            <p className="template-alert">{template.alert}</p>
            <ul className="template-signals">
              {template.signals.slice(0, 3).map((signal, i) => (
                <li key={i}>{signal}</li>
              ))}
            </ul>
            <button
              className="btn btn-primary btn-block"
              disabled={firing !== null}
              onClick={() =>
                fire({ template: template.external_id }, template.external_id)
              }
            >
              {firing === template.external_id ? "Firing…" : "Trigger incident"}
            </button>
          </div>
        ))}
      </div>

      <h2 className="section-title">Custom incident</h2>
      <form
        className="custom-form"
        onSubmit={(e) => {
          e.preventDefault();
          fire(
            {
              service: custom.service,
              repo: custom.repo,
              alert: custom.alert,
              severity: custom.severity,
              signals: custom.signals
                .split("\n")
                .map((s) => s.trim())
                .filter(Boolean),
            },
            "custom",
          );
        }}
      >
        <div className="form-row">
          <label>
            Service
            <input
              required
              list="known-services"
              placeholder="checkout-service"
              value={custom.service}
              onChange={(e) => setCustom({ ...custom, service: e.target.value })}
            />
            <datalist id="known-services">
              {Object.keys(catalog?.services ?? {}).map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
            {custom.service.trim() && catalog && (
              <span className="field-hint">
                {serviceInfo
                  ? [
                      serviceInfo.has_metrics ? "✓ metrics" : "✕ no metrics",
                      serviceInfo.has_traffic ? "✓ traffic/impact" : "✕ no traffic data",
                    ].join(" · ")
                  : "✕ no metrics or traffic data — the agent will report missing evidence"}
              </span>
            )}
          </label>
          <label>
            Repository
            <input
              required
              list="known-repos"
              placeholder="acme/checkout-service"
              value={custom.repo}
              onChange={(e) => setCustom({ ...custom, repo: e.target.value })}
            />
            <datalist id="known-repos">
              {(catalog?.fixture_repos ?? []).map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
            {repo && catalog && (
              <span className="field-hint">
                {repoIsFixture
                  ? "✓ fixture commits with diffs"
                  : "↗ read live from the GitHub API (public repos)"}
              </span>
            )}
          </label>
          <label>
            Severity
            <select
              value={custom.severity}
              onChange={(e) => setCustom({ ...custom, severity: e.target.value })}
            >
              <option>SEV1</option>
              <option>SEV2</option>
              <option>SEV3</option>
            </select>
          </label>
        </div>
        <label>
          Alert
          <input
            required
            placeholder="Elevated 5xx rate on /api/checkout (12.4% over 5 min)"
            value={custom.alert}
            onChange={(e) => setCustom({ ...custom, alert: e.target.value })}
          />
        </label>
        <label>
          Signals <span className="hint">(one per line)</span>
          <textarea
            rows={3}
            placeholder={"p95 latency 380ms -> 4200ms\nconnection pool overflow"}
            value={custom.signals}
            onChange={(e) => setCustom({ ...custom, signals: e.target.value })}
          />
        </label>
        <div className="form-note">
          Metrics and traffic are simulated per service; pick a service from the list
          for full evidence. Repositories outside the fixtures are read live from
          GitHub, so a real public repo works too.
        </div>
        <button className="btn btn-primary" disabled={firing !== null} type="submit">
          {firing === "custom" ? "Firing…" : "Trigger custom incident"}
        </button>
      </form>
    </div>
  );
}
