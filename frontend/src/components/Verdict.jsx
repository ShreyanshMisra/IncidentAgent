const LABELS = {
  cause: "Cause",
  latent: "Weakness it exposed",
  trigger: "Trigger",
  contributor: "Made it worse",
  needed: "Needed",
  no_effect: "No effect",
  not_tested: "Not tested",
  inconclusive: "Inconclusive",
};

export function Verdict({ verdict }) {
  return <span className={`verdict verdict-${verdict}`}>{LABELS[verdict] ?? verdict}</span>;
}
