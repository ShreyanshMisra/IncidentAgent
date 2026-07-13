// In the bundled production build the frontend is served from the same origin
// as the API, so relative URLs ("") are correct. In dev, Vite runs on :5173
// and the API on :8000. An explicit VITE_API_BASE_URL always wins.
export const API_BASE =
  import.meta.env.VITE_API_BASE_URL ??
  (import.meta.env.DEV ? "http://localhost:8000" : "");
// All backend endpoints are namespaced under /api (so they never collide with
// the SPA's client-side routes).
const BASE = `${API_BASE}/api`;

const PASSCODE_KEY = "incident-agent-passcode";

export function getPasscode() {
  return localStorage.getItem(PASSCODE_KEY) || "";
}

export function setPasscode(value) {
  localStorage.setItem(PASSCODE_KEY, value);
}

/**
 * Build a URL for an SSE endpoint. EventSource can't set headers, so the demo
 * passcode (if any) rides as a query param instead.
 */
export function streamUrl(path) {
  const pass = getPasscode();
  const suffix = pass ? `?passcode=${encodeURIComponent(pass)}` : "";
  return `${BASE}${path}${suffix}`;
}

async function request(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const pass = getPasscode();
  if (pass) headers["X-Demo-Passcode"] = pass;
  const res = await fetch(`${BASE}${path}`, { ...options, headers });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail);
  }
  const contentType = res.headers.get("content-type") || "";
  return contentType.includes("application/json") ? res.json() : res.text();
}

export const api = {
  health: () => request("/health"),
  listIncidents: () => request("/incidents"),
  getIncident: (id) => request(`/incidents/${id}`),
  listTemplates: () => request("/templates"),
  createIncident: (body) =>
    request("/incidents", { method: "POST", body: JSON.stringify(body) }),
  analyzeIncident: (id) => request(`/incidents/${id}/analyze`, { method: "POST" }),
  resolveIncident: (id) => request(`/incidents/${id}/resolve`, { method: "POST" }),
  getPostmortem: (id) => request(`/incidents/${id}/postmortem`),
  resetDemo: () => request("/demo/reset", { method: "POST" }),
  demoAuth: () => request("/demo/auth", { method: "POST" }),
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
