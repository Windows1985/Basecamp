export const DASH = "—";

// Same limits as the glow LED and the bedside screen (GLOW_* in server/config.py)
const BANDS = [
  { min: 70, name: "Good", color: "var(--good)" },
  { min: 40, name: "Fair", color: "var(--fair)" },
  { min: 0, name: "Poor", color: "var(--poor)" },
];
const NO_BAND = { name: "No score", color: "var(--text-2)" };

export function band(score) {
  return score == null ? NO_BAND : BANDS.find(b => score >= b.min) ?? BANDS[2];
}

export function number(value, digits = 0, unit = "") {
  return value == null ? DASH : `${value.toFixed(digits)}${unit}`;
}

export function percent(share) {
  return share == null ? DASH : `${Math.round(share * 100)}%`;
}

export function duration(hours) {
  if (hours == null) return DASH;
  const minutes = Math.round(hours * 60);
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`;
}

export function clock(iso) {
  if (!iso) return DASH;
  return new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}

// date is YYYY-MM-DD. new Date("2026-06-09") would be midnight UTC, which is still
// the day before in the Americas.
export function day(date, options = { day: "numeric", month: "short" }) {
  if (!date) return DASH;
  const [y, m, d] = date.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-GB", options);
}

/** Average rows into fixed time steps; a step without a reading stays null, as a gap. */
export function bucket(rows, keys, minutes = 5) {
  const step = minutes * 60_000;
  const buckets = new Map();
  for (const row of rows) {
    const t = Math.floor(Date.parse(row.timestamp) / step) * step;
    if (!buckets.has(t)) buckets.set(t, []);
    buckets.get(t).push(row);
  }
  if (!buckets.size) return [];
  const times = [...buckets.keys()];
  const out = [];
  for (let t = Math.min(...times); t <= Math.max(...times); t += step) {
    const point = { t };
    for (const key of keys) {
      const values = (buckets.get(t) ?? []).map(r => r[key]).filter(v => v != null);
      point[key] = values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
    }
    out.push(point);
  }
  return out;
}

/** Whole hours (ms) between two times. */
export function hoursBetween(start, end) {
  const first = new Date(start);
  first.setMinutes(0, 0, 0);
  const marks = [];
  for (let t = first.getTime() + 3_600_000; t < end; t += 3_600_000) marks.push(t);
  return marks;
}

/** Trailing mean over `size` entries, ignoring nulls. */
export function rollingMean(values, size = 7) {
  return values.map((_, i) => {
    const slice = values.slice(Math.max(0, i - size + 1), i + 1).filter(v => v != null);
    return slice.length >= Math.min(size, 3) ? slice.reduce((a, b) => a + b, 0) / slice.length : null;
  });
}

/** At most five round tick values covering all of `values`. */
export function niceTicks(values) {
  const low = Math.min(...values);
  let high = Math.max(...values);
  if (high === low) high += Math.abs(low) * 0.05 || 1;
  const range = high - low;
  const power = 10 ** Math.floor(Math.log10(range / 4));
  const step = [1, 2, 2.5, 5, 10].map(m => m * power).find(s => Math.ceil(high / s) - Math.floor(low / s) <= 4)
    ?? 20 * power;
  const ticks = [];
  for (let i = Math.floor(low / step); i <= Math.ceil(high / step); i++) {
    ticks.push(Number((i * step).toPrecision(6)));
  }
  return ticks;
}
