import { useCallback, useEffect, useState } from "react";
import { api } from "../api";

// The free Render instance sleeps when idle; a cold start takes ~20-30s.
const SLOW_START_MS = 1500;

/**
 * Gates the app behind the demo passcode when the backend requires one.
 *
 * On mount it asks /health whether a passcode is required; if so, it checks
 * for an existing session cookie via /demo/auth. When that fails it shows a
 * passcode form, which exchanges the passcode for an HttpOnly cookie. If the
 * backend is unreachable it renders the app anyway so the app can surface its
 * own connection error.
 */
export function AuthGate({ children }) {
  const [state, setState] = useState("checking"); // checking | ok | locked
  const [slow, setSlow] = useState(false);
  const [input, setInput] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  const verify = useCallback(async () => {
    let health;
    try {
      health = await api.health();
    } catch {
      setState("ok"); // backend down — let the app show its own error
      return;
    }
    if (!health.passcode_required) {
      setState("ok");
      return;
    }
    try {
      await api.authenticate(); // valid session cookie?
      setState("ok");
    } catch {
      setState("locked");
    }
  }, []);

  useEffect(() => {
    verify();
    const timer = setTimeout(() => setSlow(true), SLOW_START_MS);
    return () => clearTimeout(timer);
  }, [verify]);

  async function submit(e) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await api.authenticate(input.trim());
      setState("ok");
    } catch {
      setError("That passcode didn't work.");
    } finally {
      setSubmitting(false);
    }
  }

  if (state === "checking") return <WakingUp slow={slow} />;
  if (state === "ok") return children;

  return (
    <div className="auth-gate">
      <form className="auth-card" onSubmit={submit}>
        <h1>Incident Agent</h1>
        <p className="auth-sub">This demo is passcode-protected. Enter the passcode to continue.</p>
        <input
          type="password"
          autoFocus
          placeholder="Demo passcode"
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        {error && <div className="auth-error">{error}</div>}
        <button className="btn btn-primary btn-block" type="submit" disabled={submitting}>
          {submitting ? "Checking…" : "Enter"}
        </button>
      </form>
    </div>
  );
}

function WakingUp({ slow }) {
  return (
    <div className="auth-gate" role="status" aria-live="polite">
      <div className={`waking ${slow ? "waking-visible" : ""}`}>
        <span className="brand-mark waking-mark" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
          </svg>
        </span>
        <h1>Incident Agent</h1>
        {slow && (
          <>
            <p className="waking-title">
              <span className="spinner" /> Waking up the demo server…
            </p>
            <p className="auth-sub">
              It runs on a free instance that sleeps when idle. The first load
              takes about 20–30 seconds; after that it&apos;s instant.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
