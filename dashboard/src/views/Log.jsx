import { DASH, day, number } from "../format.js";
import { Card, Table } from "../ui.jsx";

const YES_NO = { 0: "no", 1: "yes" };

/** Rows end in a note; without any notes the column only takes up room. */
function LogTable({ head, rows }) {
  const width = rows.some(row => row.at(-1)) ? head.length : head.length - 1;
  return <Table head={head.slice(0, width)} rows={rows.map(row => row.slice(0, width))} />;
}

export default function Log({ morning, evening }) {
  return (
    <div className="stack">
      <p><a href="/">Fill in the morning or evening log</a></p>
      <Card title="Mornings" note="Your ratings from 1 to 10, last 30 days">
        {morning.length ? (
          <LogTable head={["Night", "Recovery", "Energy", "Clarity", "Mood", "Score", "Notes"]}
            rows={morning.map(e => [
              e.date ? day(e.date) : DASH,
              ...[e.recovery, e.energy, e.clarity, e.mood, e.total_score].map(v => number(v)),
              e.notes ?? "",
            ])} />
        ) : <p className="note">No entries yet.</p>}
      </Card>
      <Card title="Evenings">
        {evening.length ? (
          <LogTable head={["Date", "Stress", "Last caffeine", "Exercise", "Screens off", "Notes"]}
            rows={evening.slice(0, 30).map(e => [
              day(e.date), number(e.stress), e.caffeine_last_dose ?? DASH,
              YES_NO[e.exercise] ?? DASH, e.screen_off_time ?? DASH, e.notes ?? "",
            ])} />
        ) : <p className="note">No entries yet.</p>}
      </Card>
    </div>
  );
}
