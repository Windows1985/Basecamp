import { useEffect, useState } from "react";
import { useApi } from "./api.js";
import { day } from "./format.js";
import { Loaded } from "./ui.jsx";
import Insights from "./views/Insights.jsx";
import LastNight from "./views/LastNight.jsx";
import Log from "./views/Log.jsx";
import Sleep from "./views/Sleep.jsx";
import Trends from "./views/Trends.jsx";

const TABS = [
  ["night", "Night"], ["sleep", "Sleep"], ["trends", "Trends"], ["insights", "Insights"], ["log", "Log"],
];
const NO_NIGHTS = "No scored nights yet. The first one appears the morning after a recorded night.";

/** The open tab lives in the URL hash, so back and reload work. */
function useTab() {
  const read = () => {
    const key = window.location.hash.slice(1);
    return TABS.some(([k]) => k === key) ? key : TABS[0][0];
  };
  const [tab, setTab] = useState(read);
  useEffect(() => {
    const onChange = () => { setTab(read()); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return tab;
}

function NightPicker({ nights, selected, onSelect }) {
  const index = nights.findIndex(n => n.session_id === selected);
  const step = by => onSelect(nights[index + by].session_id);
  return (
    <nav className="night" aria-label="Choose a night">
      <button aria-label="Previous night" disabled={index <= 0} onClick={() => step(-1)}>‹</button>
      <select aria-label="Night" value={selected} onChange={e => onSelect(Number(e.target.value))}>
        {[...nights].reverse().map(n => (
          <option key={n.session_id} value={n.session_id}>
            {day(n.date, { weekday: "short", day: "numeric", month: "short", year: "numeric" })}
          </option>
        ))}
      </select>
      <button aria-label="Next night" disabled={index >= nights.length - 1}
        onClick={() => step(1)}>›</button>
    </nav>
  );
}

function HealthBanner() {
  const { data } = useApi("/health");
  if (!data || data.ok) return null;
  const silent = data.services.filter(s => !s.ok).map(s => s.name);
  return (
    <p className="banner" role="status">
      Not reporting: {silent.join(", ")}. Tonight may not be recorded in full.
    </p>
  );
}

function OneNight({ nights, View }) {
  const newest = nights[nights.length - 1].session_id;
  const [picked, setPicked] = useState(null);     // null follows the newest night
  const selected = picked ?? newest;
  const query = useApi(`/sessions/${selected}`);
  return (
    <>
      <NightPicker nights={nights} selected={selected}
        onSelect={id => setPicked(id === newest ? null : id)} />
      <Loaded query={query} empty="This night has no score.">
        {night => <View night={night} />}
      </Loaded>
    </>
  );
}

function TrendsTab({ nights }) {
  const latest = useApi("/latest");
  return <Trends scores={nights} latest={latest.data} />;
}

function InsightsTab() {
  const query = useApi("/insights");
  return <Loaded query={query} empty={NO_NIGHTS}>{data => <Insights data={data} />}</Loaded>;
}

function LogTab() {
  const morning = useApi("/history");
  const evening = useApi("/log/evening/history");
  const both = {
    data: morning.data && evening.data && { morning: morning.data, evening: evening.data },
    error: morning.error ?? evening.error,
    loading: morning.loading || evening.loading,
    reload: () => { morning.reload(); evening.reload(); },
  };
  return <Loaded query={both} empty="">{data => <Log {...data} />}</Loaded>;
}

export default function App() {
  const tab = useTab();
  const scores = useApi("/scores");
  return (
    <>
      <main className="app">
        <HealthBanner />
        {tab === "insights" && <InsightsTab />}
        {tab === "log" && <LogTab />}
        {["night", "sleep", "trends"].includes(tab) && (
          <Loaded query={scores} empty={NO_NIGHTS}>
            {nights => tab === "trends"
              ? <TrendsTab nights={nights} />
              : <OneNight nights={nights} View={tab === "night" ? LastNight : Sleep} />}
          </Loaded>
        )}
      </main>
      <nav className="tabs" aria-label="Views">
        {TABS.map(([key, label]) => (
          <button key={key} aria-current={tab === key ? "page" : undefined}
            onClick={() => { window.location.hash = key; }}>{label}</button>
        ))}
      </nav>
    </>
  );
}
