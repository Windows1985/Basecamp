import { Card } from "../ui.jsx";

function agreement(r) {
  if (r == null) return null;
  const strength = r >= 0.6 ? "closely" : r >= 0.3 ? "loosely" : "hardly";
  return `The score ${strength} follows how recovered you say you feel (correlation ${r.toFixed(2)}).`;
}

function Findings({ items }) {
  return (
    <ul className="facts">
      {items.map(f => (
        <li key={f.text}>
          <span>{f.text} <span className="note">({f.nights} nights)</span></span>
        </li>
      ))}
    </ul>
  );
}

export default function Insights({ data }) {
  const { nights, nights_needed: needed, findings, score_agreement: r } = data;
  // findings are sorted by strength, so the first of each factor is its strongest
  const strongest = findings.filter((f, i) => findings.findIndex(g => g.factor === f.factor) === i);
  const rest = findings.filter(f => !strongest.includes(f));
  return (
    <div className="stack">
      <Card title="What goes together with your nights"
        note="Links between your evening log, the bedroom and your sleep. They show what tends to happen together, not what causes it.">
        {findings.length ? (
          <>
            <Findings items={strongest} />
            {rest.length > 0 && (
              <details>
                <summary>{rest.length} more about the same habits</summary>
                <Findings items={rest} />
              </details>
            )}
          </>
        ) : (
          <p className="note">
            {nights < needed
              ? `${nights} of ${needed} nights so far. Fill in the evening log to make them count.`
              : "No reliable link found yet. That is a result too: what you logged makes no clear difference."}
          </p>
        )}
      </Card>
      {r != null && <Card title="Can you trust the score?"><p>{agreement(r)}</p></Card>}
    </div>
  );
}
