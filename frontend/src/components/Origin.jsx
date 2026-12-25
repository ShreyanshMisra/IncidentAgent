import { pct } from "../api";

const range = ([low, high]) => (pct(low) === pct(high) ? pct(low) : `${pct(low)} to ${pct(high)}`);

/** For a replica built from recordings: what it came from, and what the real service then did. */
export function Origin({ origin }) {
  const { validation } = origin;
  return (
    <section className="block">
      <h2>Where this replica came from</h2>
      <p className="lede">
        No one wrote it by hand. It was built from the service&apos;s git history and{" "}
        {origin.spans.toLocaleString()} OpenTelemetry spans covering {origin.requests.toLocaleString()} requests.
      </p>
      {validation && (
        <>
          <h3>Replay against the real service</h3>
          <p>{validation.about}</p>
          <div className="scroll-x">
            <table className="plain-table">
              <thead>
                <tr>
                  <th scope="col">Setup</th>
                  <th scope="col">Replay</th>
                  <th scope="col">Real service</th>
                </tr>
              </thead>
              <tbody>
                {validation.rows.map((row) => (
                  <tr key={row.label}>
                    <th scope="row">
                      {row.label}
                      {row.unseen && " *"}
                    </th>
                    <td>{range(row.predicted)}</td>
                    <td>{row.measured.map(pct).join(" and ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted">* {validation.unseen_note} A range covers several sets of traffic.</p>
        </>
      )}
    </section>
  );
}
