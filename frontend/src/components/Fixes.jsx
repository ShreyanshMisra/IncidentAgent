import { pct } from "../api";
import { Diff } from "./Diff";

function advice(fix) {
  if (!fix.holds) return ["Doesn't fix it", "bad"];
  return fix.stress_holds ? ["Holds", "good"] : ["Only holds for now", "warn"];
}

export function Fixes({ experiment }) {
  const { fixes, stress } = experiment;
  return (
    <section className="block">
      <h2>What fixes it</h2>
      <p className="lede">Each fix was applied to the code and put through the same outage, then a worse one.</p>
      <div className="fixes">
        <div className="fix fix-head" aria-hidden="true">
          <span>Change</span>
          <span>Same outage</span>
          <span>{stress}</span>
          <span>Result</span>
        </div>
        {fixes.map((fix) => {
          const [label, tone] = advice(fix);
          return (
            <details key={fix.id}>
              <summary className="fix">
                <span>
                  {fix.title}
                  <small>{sentence(fix.source)}</small>
                </span>
                <span data-label="Same outage">{pct(fix.error_pct)}</span>
                <span data-label={stress}>{pct(fix.stress_pct)}</span>
                <span className={`tone-${tone}`}>{label}</span>
              </summary>
              <Diff patch={fix.diff} />
            </details>
          );
        })}
      </div>
    </section>
  );
}

const sentence = (s) => s[0].toUpperCase() + s.slice(1);
