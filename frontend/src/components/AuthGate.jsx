import { useCallback, useEffect, useState } from "react";
import { api, setPasscode } from "../api";

/**
 * Gates the app behind the demo passcode when the backend requires one.
 *
 * On mount it asks /health whether a passcode is required; if so, it validates
 * any stored passcode against /demo/auth. When validation fails it shows a
 * passcode form. If the backend is unreachable it renders the app anyway so
 * the app can surface its own connection error.
 */
export function AuthGate({ children }) {
  const [state, setState] = useState("checking"); // checking | ok | locked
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
      await api.demoAuth(); // validates the stored passcode, if any
      setState("ok");
    } catch {
      setState("locked");
    }
  }, []);

  useEffect(() => {
    verify();
  }, [verify]);

  async function submit(e) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    setPasscode(input.trim());
    try {
      await api.demoAuth();
      setState("ok");
    } catch {
      setError("That passcode didn't work.");
    } finally {
      setSubmitting(false);
    }
  }

  if (state === "checking") return null;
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
