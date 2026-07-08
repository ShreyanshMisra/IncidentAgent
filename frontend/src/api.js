export const API_BASE =
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";
const BASE = API_BASE;

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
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
};

export function formatTime(iso) {
  if (!iso) return "—";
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
