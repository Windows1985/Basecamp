import { useState } from "react";
import { day, duration, number, rollingMean } from "../format.js";
import { Card, DataTable, ScoreChart } from "../ui.jsx";
import { COMPONENTS } from "./LastNight.jsx";

const RANGES = [30, 90, 365];

function withMeans(scores, keys) {
  const rows = scores.map(s => ({ ...s, label: day(s.date) }));
  for (const key of keys) {
    rollingMean(scores.map(s => s[key])).forEach((mean, i) => { rows[i][`${key}_mean`] = mean; });
  }
  return rows;
}

export default function Trends({ scores, latest }) {
  const [range, setRange] = useState(30);
  const keys = ["total_score", ...COMPONENTS.map(c => c.key)];
  const rows = withMeans(scores, keys).slice(-range);
  const persistent = latest?.persistent_factors ?? [];

  return (
    <div className="stack">
      <label className="note">
        Show{" "}
        <select value={range} onChange={e => setRange(Number(e.target.value))}>
          {RANGES.map(r => <option key={r} value={r}>last {r} nights</option>)}
        </select>
      </label>

      <Card title="Recovery score" note="Dots are single nights, the line is the 7-night average, dashed is where Good starts">
        <ScoreChart data={rows} dataKey="total_score" target={70} />
      </Card>

      <div className="cols">
        {COMPONENTS.map(c => (
          <Card key={c.key} title={c.label}>
            <ScoreChart data={rows} dataKey={c.key} height={140} />
          </Card>
        ))}
      </div>

      <Card title="Changing over the last week">
        {persistent.length ? (
          <ul className="facts">
            {persistent.map(f => (
              <li key={f.feature_name}>
                <b aria-hidden="true" style={{
                  color: f.direction === "improving" ? "var(--good)" : "var(--poor)",
                }}>{f.direction === "improving" ? "+" : "−"}</b>
                <span>{f.magnitude_description} <span className="note">({f.direction})</span></span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="note">
            {scores.length < 8
              ? "Needs 8 nights before it can tell a trend from an ordinary bad night."
              : "Nothing is steadily getting better or worse."}
          </p>
        )}
      </Card>

      <DataTable
        head={["Night", "Score", ...COMPONENTS.map(c => c.label), "In bed"]}
        rows={[...rows].reverse().map(r => [
          r.label, ...keys.map(k => number(r[k])), duration(r.duration_hours),
        ])} />
    </div>
  );
}
