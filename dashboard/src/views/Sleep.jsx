import { useState } from "react";
import { bucket, clock, duration, hoursBetween, number, percent } from "../format.js";
import { Card, DataTable, Empty, NightChart, Table } from "../ui.jsx";

// One hue from light to dark, because the stages are ordered by depth
const STAGES = [
  { key: "WAKE", label: "Awake", color: "#cce3fd" },
  { key: "REM", label: "REM", color: "#84b9f3" },
  { key: "LIGHT", label: "Light", color: "#338ced" },
  { key: "DEEP", label: "Deep", color: "#1b64be" },
];

const SENSORS = [
  { key: "co2_ppm", label: "CO₂", unit: " ppm", limit: 1000, note: "Dashed line: stay below 1000 ppm" },
  { key: "temperature", label: "Temperature", unit: "°C", digits: 1 },
  { key: "humidity", label: "Humidity", unit: "%" },
  { key: "voc_index", label: "Air quality (VOC index)", unit: "", limit: 150, note: "100 is your usual air. Dashed line: 150, clearly worse than usual" },
];

function Hypnogram({ stages }) {
  const [at, setAt] = useState(null);
  const runs = stages.map(r => ({ ...r, start: Date.parse(r.start), end: Date.parse(r.end) }));
  const start = runs[0].start, end = runs[runs.length - 1].end;
  const x = t => `${((t - start) / (end - start)) * 100}%`;
  const hovered = at && runs.find(r => at >= r.start && at < r.end);

  function onMove(event) {
    const box = event.currentTarget.getBoundingClientRect();
    const share = (event.clientX - box.left) / box.width;
    setAt(share < 0 || share > 1 ? null : start + share * (end - start));
  }

  return (
    <>
      <p className="readout note">
        {hovered
          ? `${clock(at)}: ${STAGES.find(s => s.key === hovered.stage).label}, `
            + `${clock(hovered.start)} to ${clock(hovered.end)}`
          : "Move over the chart to read a time"}
      </p>
      <div className="lanes" onPointerMove={onMove} onPointerDown={onMove}
        onPointerLeave={() => setAt(null)} role="img"
        aria-label="Sleep stages through the night; the totals are in the table below">
        {STAGES.map(stage => (
          <div className="lane" key={stage.key}>
            <span>{stage.label}</span>
            {runs.filter(r => r.stage === stage.key).map(r => (
              <i key={r.start} style={{
                left: x(r.start), width: `calc(${x(start + r.end - r.start)})`, background: stage.color,
              }} />
            ))}
          </div>
        ))}
        {at && <div className="cursor" style={{ left: x(at) }} />}
      </div>
      <div className="hours" aria-hidden="true">
        {hoursBetween(start, end).filter((_, i) => i % 2 === 0).map(t => (
          <span key={t} style={{ left: x(t) }}>{clock(t)}</span>
        ))}
      </div>
    </>
  );
}

function stageRows(stages) {
  const hours = Object.fromEntries(STAGES.map(s => [s.key, 0]));
  for (const r of stages) hours[r.stage] += (Date.parse(r.end) - Date.parse(r.start)) / 3_600_000;
  const asleep = hours.REM + hours.LIGHT + hours.DEEP;
  return STAGES.map(s => [
    s.label, duration(hours[s.key]),
    s.key === "WAKE" || !asleep ? "" : percent(hours[s.key] / asleep),
  ]);
}

function hourlyRows(sensors) {
  return bucket(sensors, SENSORS.map(s => s.key), 60).map(row => [
    clock(row.t), ...SENSORS.map(s => number(row[s.key], s.digits ?? 0)),
  ]);
}

export default function Sleep({ night }) {
  const sensors = bucket(night.sensors, SENSORS.map(s => s.key));
  const breathing = bucket(night.csi, ["br"]);
  const lowSignal = night.low_confidence_pct;
  if (!night.stages.length && !sensors.length) return <Empty>No detailed data for this night.</Empty>;

  return (
    <div className="stack">
      {night.stages.length > 0 && (
        <Card title="Sleep stages">
          <Hypnogram stages={night.stages} />
          <Table head={["Stage", "Time", "Of sleep"]} rows={stageRows(night.stages)} />
          <p className="note" style={{ margin: "12px 0 0" }}>
            REM is an estimate: light sleep with irregular breathing and little movement.
          </p>
        </Card>
      )}

      <div className="cols">
        {breathing.some(p => p.br != null) && (
          <Card title="Breathing" note={lowSignal > 0
            ? `Breaths per minute. Signal too weak in ${Math.round(lowSignal)}% of the night.`
            : "Breaths per minute"}>
            <NightChart data={breathing} dataKey="br" name="breaths/min" digits={1} />
          </Card>
        )}
        {SENSORS.filter(s => sensors.some(p => p[s.key] != null)).map(s => (
          <Card key={s.key} title={s.label} note={s.note}>
            <NightChart data={sensors} dataKey={s.key} name={s.label} unit={s.unit}
              digits={s.digits} limit={s.limit} />
          </Card>
        ))}
      </div>

      {sensors.length > 0 && (
        <DataTable summary="Bedroom by the hour, as a table"
          head={["Hour", "CO₂ ppm", "°C", "Humidity %", "VOC"]} rows={hourlyRows(night.sensors)} />
      )}
    </div>
  );
}
