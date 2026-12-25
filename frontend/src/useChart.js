import { useEffect, useRef, useState } from "react";

/** The element's width in CSS pixels, so chart text never scales with the drawing. */
export function useWidth(initial = 640) {
  const ref = useRef(null);
  const [width, setWidth] = useState(initial);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** Glide from the previous numbers to the next ones. Jumps if motion is reduced. */
export function useTween(target, ms = 420) {
  const [values, setValues] = useState(target);
  const current = useRef(target);

  useEffect(() => {
    const from = current.current;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (still || from.length !== target.length) {
      current.current = target;
      setValues(target);
      return undefined;
    }
    let frame;
    const started = performance.now();
    const step = (now) => {
      const p = Math.min(1, (now - started) / ms);
      const eased = 1 - (1 - p) ** 3;
      current.current = target.map((v, i) => from[i] + (v - from[i]) * eased);
      setValues(current.current);
      if (p < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target, ms]);

  return values;
}

/** Round axis ticks from zero to at least `max`. */
export function ticks(max, count = 4) {
  const raw = max / count;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((s) => s >= raw);
  const out = [];
  for (let v = 0; v < max + step; v += step) out.push(Number(v.toFixed(6)));
  return out;
}

const TIME_STEPS = [60, 120, 300, 600, 900, 1800, 3600, 7200];

/** Offsets of round clock times inside a window that starts at `start` (all in seconds). */
export function timeTicks(start, duration, most) {
  const step = TIME_STEPS.find((s) => duration / s <= most) ?? TIME_STEPS.at(-1);
  const out = [];
  for (let t = (step - (start % step)) % step; t <= duration; t += step) out.push(t);
  return out;
}
