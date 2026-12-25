// In the bundled production build the frontend is served from the same origin
// as the API, so relative URLs ("") are correct. In dev, Vite runs on :5173
// and the API on :8000. An explicit VITE_API_BASE_URL always wins.
export const API_BASE =
  import.meta.env.VITE_API_BASE_URL ??
  (import.meta.env.DEV ? "http://localhost:8000" : "");
// All backend endpoints are namespaced under /api (so they never collide with
// the SPA's client-side routes).
const BASE = `${API_BASE}/api`;

// Older builds kept the passcode in localStorage; it now lives server-side as
// an HttpOnly session cookie, so drop any stale copy.
try {
  localStorage.removeItem("incident-agent-passcode");
} catch {
  /* storage unavailable */
}

/**
 * Open an SSE stream. Auth rides on the HttpOnly session cookie (EventSource
 * sends cookies; withCredentials covers the cross-port dev setup), so the
 * passcode never appears in a URL.
 */
export function openStream(path) {
  return new EventSource(`${BASE}${path}`, { withCredentials: true });
}

async function request(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const res = await fetch(`${BASE}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    const error = new Error(detail);
    error.status = res.status;
    throw error;
  }
  const contentType = res.headers.get("content-type") || "";
  return contentType.includes("application/json") ? res.json() : res.text();
}

export const api = {
  health: () => request("/health"),
  listIncidents: () => request("/incidents"),
  getIncident: (id) => request(`/incidents/${id}`),
  getEvidence: (id) => request(`/incidents/${id}/evidence`),
  getExperiment: (id) => request(`/incidents/${id}/experiment`),
  listOutages: () => request("/outages"),
  getOutage: (id) => request(`/outages/${id}`),
  listGuards: () => request("/guards"),
  listChanges: () => request("/changes"),
  getReplicaFiles: (service) => request(`/replicas/${service}/files`),
  checkChange: (body) => request("/gate", { method: "POST", body: JSON.stringify(body) }),
  listTemplates: () => request("/templates"),
  listServices: () => request("/services"),
  createIncident: (body) =>
    request("/incidents", { method: "POST", body: JSON.stringify(body) }),
  getPostmortem: (id) => request(`/incidents/${id}/postmortem`),
  resetDemo: () => request("/demo/reset", { method: "POST" }),
  /** No passcode: checks the existing session. With one: exchanges it for a cookie. */
  authenticate: (passcode) =>
    request("/demo/auth", {
      method: "POST",
      headers: passcode ? { "X-Demo-Passcode": passcode } : {},
    }),
};

export function formatTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    hour12: false,
  });
}

export function formatClock(iso, seconds = false) {
  if (!iso) return "";
  return new Date(iso).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: seconds ? "2-digit" : undefined,
    timeZone: "UTC",
    hour12: false,
  });
}

export function formatDate(iso) {
  return new Date(iso).toLocaleDateString(undefined, { dateStyle: "long", timeZone: "UTC" });
}

export function relativeTime(iso) {
  if (!iso) return "";
  const delta = Date.now() - new Date(iso).getTime();
  const mins = Math.round(delta / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

/** 9.77 -> "9.8%". Keeps one decimal so close results stay comparable. */
export function pct(value) {
  return value == null ? "–" : `${value.toFixed(1)}%`;
}
