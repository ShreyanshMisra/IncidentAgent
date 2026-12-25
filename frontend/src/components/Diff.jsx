const HEADER = /^(diff --git|index |---|\+\+\+|new file|deleted file)/;

function lineClass(line) {
  if (HEADER.test(line)) return "diff-head";
  if (line.startsWith("@@")) return "diff-hunk";
  if (line.startsWith("+")) return "diff-add";
  if (line.startsWith("-")) return "diff-del";
  return "";
}

export function Diff({ patch }) {
  return (
    <pre className="diff" tabIndex={0}>
      {patch
        .trimEnd()
        .split("\n")
        .filter((line) => !line.startsWith("index ") && !line.startsWith("diff --git"))
        .map((line, i) => (
          <span key={i} className={lineClass(line)}>
            {line || " "}
          </span>
        ))}
    </pre>
  );
}
