const STATUS = {
  open: ["Not investigated", "open"],
  analyzing: ["Investigating", "live"],
  resolving: ["Writing postmortem", "live"],
  diagnosed: ["Diagnosed", "diagnosed"],
  resolved: ["Resolved", "resolved"],
};

/** The stored status, overlaid with any run still in flight. */
export function Status({ incident }) {
  const key = incident.analysis_running ? "analyzing" : incident.postmortem_running ? "resolving" : incident.status;
  const [label, tone] = STATUS[key] ?? [key, "open"];
  return <span className={`status status-${tone}`}>{label}</span>;
}
