const STATUS_META = {
  open: { label: "Received", className: "status-open" },
  analyzing: { label: "Analyzing", className: "status-analyzing" },
  resolving: { label: "Resolving", className: "status-analyzing" },
  diagnosed: { label: "Diagnosed", className: "status-diagnosed" },
  resolved: { label: "Resolved", className: "status-resolved" },
};

export function StatusBadge({ status }) {
  const meta = STATUS_META[status] ?? { label: status, className: "status-open" };
  return (
    <span className={`status-badge ${meta.className}`}>
      <span className="status-dot" />
      {meta.label}
    </span>
  );
}

export function SeverityBadge({ severity }) {
  const cls = severity === "SEV1" ? "sev-1" : severity === "SEV2" ? "sev-2" : "sev-other";
  return <span className={`sev-badge ${cls}`}>{severity}</span>;
}
