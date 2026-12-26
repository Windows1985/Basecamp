import { band, clock, duration, number, percent } from "../format.js";
import { Card } from "../ui.jsx";

export const COMPONENTS = [
  { key: "architecture_score", label: "Sleep stages" },
  { key: "continuity_score", label: "Continuity" },
  { key: "breathing_score", label: "Breathing" },
  { key: "environment_score", label: "Bedroom" },
];

function ScoreRing({ score }) {
  const radius = 92, length = 2 * Math.PI * radius;
  const { name, color } = band(score);
  return (
    <div className="ring" role="img"
      aria-label={score == null ? "No recovery score" : `Recovery score ${Math.round(score)}, ${name}`}>
      <svg viewBox="0 0 196 196" fill="none" strokeWidth="4" aria-hidden="true">
        <circle cx="98" cy="98" r={radius} stroke="var(--raised)" />
        {score != null && (
          <circle cx="98" cy="98" r={radius} stroke={color} strokeLinecap="round"
            strokeDasharray={`${(length * score) / 100} ${length}`} transform="rotate(-90 98 98)" />
        )}
      </svg>
      <strong aria-hidden="true">{number(score)}</strong>
    </div>
  );
}

function ScoreTile({ label, score }) {
  return (
    <div className="tile">
      <span>{label}</span>
      <strong>{number(score)}</strong>
      {score == null
        ? <small>not measured</small>
        : <div className="meter"><i style={{ width: `${score}%`, background: band(score).color }} /></div>}
    </div>
  );
}

function Factors({ title, items, positive }) {
  if (!items.length) return null;
  return (
    <Card title={title}>
      <ul className="facts">
        {items.map(text => (
          <li key={text}>
            <b aria-hidden="true" style={{ color: positive ? "var(--good)" : "var(--poor)" }}>
              {positive ? "+" : "−"}
            </b>
            {text}
          </li>
        ))}
      </ul>
    </Card>
  );
}

export default function LastNight({ night }) {
  const f = night.features;
  const facts = [
    ["Asleep", duration(f.total_sleep_duration_hours), `${percent(f.sleep_efficiency)} of time in bed`],
    ["Deep sleep", percent(f.deep_sleep_proportion), "of sleep"],
    ["Fell asleep in", number(f.sleep_onset_latency_minutes, 0, " min"), null],
    ["Awakenings", number(f.awakening_count), null],
  ];
  return (
    <div className="stack">
      <div className="hero">
        <ScoreRing score={night.total_score} />
        <span className="band">{band(night.total_score).name}</span>
        <span className="note">
          {duration(night.duration_hours)} in bed, {clock(night.bed_entry)} to {clock(night.bed_exit)}
        </span>
        {night.total_score == null && (
          <span className="note">Too few sensors reported to score this night.</span>
        )}
      </div>

      <div className="tiles four">
        {COMPONENTS.map(c => <ScoreTile key={c.key} label={c.label} score={night[c.key]} />)}
      </div>

      <div className="cols">
        <Factors title="What helped" items={night.positives} positive />
        <Factors title="What hurt" items={night.negatives} />
      </div>

      <div className="tiles four">
        {facts.map(([label, value, detail]) => (
          <div className="tile" key={label}>
            <span>{label}</span>
            <strong>{value}</strong>
            {detail && <small>{detail}</small>}
          </div>
        ))}
      </div>
    </div>
  );
}
