import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, formatDate } from "../api";

export default function Outages() {
  const [outages, setOutages] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    api.listOutages().then(setOutages, (e) => setError(e.message));
  }, []);

  return (
    <>
      <div className="hero">
        <h1>Outages you remember, taken apart</h1>
        <p>
          Each one is a small system rebuilt from the company&apos;s own report. Switch off any part of the story and see
          whether it still breaks.
        </p>
      </div>
      <section className="block">
        {error && <p className="error">Couldn&apos;t load the outages: {error}</p>}
        {!outages && !error && <p className="muted">Loading outages</p>}
        <ul className="incidents">
          {outages?.map((o) => (
            <li key={o.id}>
              <Link to={`/outages/${o.id}`}>
                <span className="incident-main">
                  <strong>{o.title}</strong>
                  <span className="muted">
                    {o.company}, {formatDate(o.date)}
                  </span>
                </span>
                <span>{needed(o)}</span>
                <span className="muted">{o.basis}</span>
              </Link>
            </li>
          ))}
        </ul>
        <p className="muted outages-note">
          We built these knowing the answer. They test whether the published explanation is enough to cause the failure,
          and which parts of it matter. They don&apos;t show that we would have found the cause ourselves.
        </p>
      </section>
    </>
  );
}

function needed({ needed: count, of }) {
  if (count < of) return `${count} of ${of} parts needed`;
  return of === 2 ? "Both parts needed" : `All ${of} parts needed`;
}
