/** Shimmering placeholder block for loading states. */
export function Skeleton({ w, h = 14, r, style }) {
  return (
    <span
      className="skeleton"
      style={{ width: w, height: h, borderRadius: r, ...style }}
      aria-hidden="true"
    />
  );
}
