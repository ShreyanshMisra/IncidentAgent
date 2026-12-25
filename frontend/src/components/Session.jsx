import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { SessionContext, useSession } from "../session";

// The free Render instance sleeps when idle; a cold start takes ~20-30s.
const SLOW_START_MS = 1500;

/**
 * Loads what the server can do, and shows a waiting screen during a cold start.
 *
 * The passcode doesn't lock the app. Browsing, replays and investigations
 * without a model are open to everyone; the passcode adds Claude, custom
 * incidents and the reset button.
 */
export function Session({ children }) {
  const [health, setHealth] = useState(undefined); // undefined: loading, null: unreachable
  const [access, setAccess] = useState(false);
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), SLOW_START_MS);
    api
      .health()
      .then(async (h) => {
        const ok = !h.passcode_required || (await api.authenticate().then(() => true, () => false));
        setAccess(ok);
        setHealth(h);
      })
      .catch(() => setHealth(null)); // each page shows its own connection error
    return () => clearTimeout(timer);
  }, []);

  const unlock = useCallback(async (passcode) => {
    await api.authenticate(passcode);
    setAccess(true);
  }, []);

  if (health === undefined) {
    return (
      <div className="waking" role="status">
        {slow && (
          <>
            <h1>Waking the server</h1>
            <p>It sleeps when nobody is using it. This takes about 30 seconds.</p>
          </>
        )}
      </div>
    );
  }
  return <SessionContext.Provider value={{ health, access, unlock }}>{children}</SessionContext.Provider>;
}

export function PasscodeForm({ children }) {
  const { unlock } = useSession();
  const [value, setValue] = useState("");
  const [error, setError] = useState(null);

  async function submit(e) {
    e.preventDefault();
    setError(null);
    try {
      await unlock(value.trim());
    } catch (err) {
      setError(err.status === 401 ? "That passcode didn't work." : err.message);
    }
  }

  return (
    <form className="passcode" onSubmit={submit}>
      <p>{children}</p>
      <div className="passcode-row">
        <label>
          Passcode
          <input type="password" required value={value} onChange={(e) => setValue(e.target.value)} />
        </label>
        <button className="btn" type="submit">
          Unlock
        </button>
      </div>
      {error && <p className="field-error">{error}</p>}
    </form>
  );
}
