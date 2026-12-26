import {
  Area, AreaChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import { clock, hoursBetween, niceTicks, number } from "./format.js";

export const SERIES = "#338ced";
const TICK = { fill: "#a3abb5", fontSize: 12 };

export function Card({ title, note, children }) {
  return (
    <section className="card">
      {title && <h2>{title}</h2>}
      {note && <p className="note">{note}</p>}
      {children}
    </section>
  );
}

export function Empty({ children }) {
  return <div className="empty">{children}</div>;
}

/** Shows the loading, error and empty states of a useApi result, else its children. */
export function Loaded({ query, empty, children }) {
  if (query.data == null && query.loading) {
    return (
      <div className="stack" aria-busy="true">
        {[180, 120, 120].map((h, i) => <div key={i} className="skeleton" style={{ height: h }} />)}
      </div>
    );
  }
  if (query.data == null && query.error) {
    return (
      <Empty>
        <p>Could not reach the Basecamp server ({query.error.message}).</p>
        <button onClick={query.reload}>Try again</button>
      </Empty>
    );
  }
  if (query.data == null || query.data.length === 0) return <Empty>{empty}</Empty>;
  return <div className={query.loading ? "reloading" : undefined}>{children(query.data)}</div>;
}

function Tip({ active, payload, label, formatX, format, unit }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="tip">
      {payload.filter(p => p.value != null).map(p => (
        <div key={p.dataKey}><strong>{format(p.value)}{unit}</strong> {p.name}</div>
      ))}
      <div>{formatX(label, payload[0].payload)}</div>
    </div>
  );
}

/** One measurement over the night. */
export function NightChart({ data, dataKey, name, unit = "", digits = 0, limit }) {
  const start = data[0].t, end = data[data.length - 1].t;
  const values = data.map(p => p[dataKey]).filter(v => v != null);
  const ticks = niceTicks(limit == null ? values : [...values, limit]);
  return (
    <ResponsiveContainer width="100%" height={150}>
      <AreaChart data={data} margin={{ top: 8, right: 4, left: 0, bottom: 0 }}>
        <CartesianGrid stroke="#1f2630" vertical={false} />
        <XAxis dataKey="t" type="number" domain={[start, end]} tick={TICK} tickLine={false}
          axisLine={{ stroke: "#39424e" }} minTickGap={24}
          ticks={hoursBetween(start, end)} tickFormatter={t => clock(t)} />
        <YAxis width={44} tick={TICK} tickLine={false} axisLine={false} ticks={ticks}
          domain={[ticks[0], ticks[ticks.length - 1]]} />
        <Tooltip content={
          <Tip formatX={t => clock(t)} format={v => number(v, digits)} unit={unit} />} />
        {limit != null && (
          <ReferenceLine y={limit} stroke="#a3abb5" strokeWidth={1.5} strokeDasharray="6 4" />
        )}
        <Area dataKey={dataKey} name={name} type="linear" stroke={SERIES} strokeWidth={2}
          fill={SERIES} fillOpacity={0.1} baseValue="dataMin" dot={false} activeDot={{ r: 4 }}
          isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

/** A 0-100 score per night, as dots, with its 7-night average as a line. */
export function ScoreChart({ data, dataKey, height = 220, target }) {
  return (
    <ResponsiveContainer width="100%" height={height}>
      <LineChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
        <CartesianGrid stroke="#1f2630" vertical={false} />
        <XAxis dataKey="label" tick={TICK} tickLine={false} axisLine={{ stroke: "#39424e" }}
          minTickGap={28} />
        <YAxis width={32} domain={[0, 100]} ticks={[0, 25, 50, 75, 100]} tick={TICK}
          tickLine={false} axisLine={false} />
        <Tooltip content={<Tip formatX={label => label} format={v => number(v)} unit="" />} />
        {target != null && (
          <ReferenceLine y={target} stroke="#a3abb5" strokeWidth={1.5} strokeDasharray="6 4" />
        )}
        <Line dataKey={dataKey} name="that night" stroke="none"
          dot={{ r: 4, fill: SERIES, stroke: "#0d1117", strokeWidth: 2, fillOpacity: 0.7 }}
          activeDot={{ r: 5, fill: SERIES }} isAnimationActive={false} />
        <Line dataKey={`${dataKey}_mean`} name="7-night average" type="linear" stroke={SERIES}
          strokeWidth={2} dot={false} activeDot={false} connectNulls isAnimationActive={false} />
      </LineChart>
    </ResponsiveContainer>
  );
}

/** rows: arrays of cells, the first one is the row's name. */
export function DataTable({ head, rows, summary = "Show as table" }) {
  return (
    <details>
      <summary>{summary}</summary>
      <Table head={head} rows={rows} />
    </details>
  );
}

export function Table({ head, rows }) {
  return (
    <div className="scroll">
      <table>
        <thead><tr>{head.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((cells, i) => (
            <tr key={i}>{cells.map((cell, j) => <td key={j}>{cell}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
