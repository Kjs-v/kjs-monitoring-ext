import { useMemo, useState } from "react";
import { api, type OpenItem, type TimelineEvent } from "../api";
import { minutes, time } from "../lib/format";
import { groupItems, type OpenGroup } from "../lib/openitems";
import { useApi } from "../lib/useApi";
import { Empty, ErrorBox, Loading, Section } from "./ui";

const KINDS: [OpenItem["kind"] | "", string][] = [["", "Everything"], ["tab", "Websites"], ["window", "Apps"], ["program", "Background programs"]];
const iso = (ms: number) => new Date(ms).toISOString();

/** Everything that was open that day. Loaded only when asked for: every look is written to the audit log. */
export function OpenItems({ employeeId, date, events }: { employeeId: string; date: string; events: TimelineEvent[] }) {
  const [shown, setShown] = useState(false);
  return (
    <Section title="Open apps and tabs">
      {shown ? (
        <Loaded employeeId={employeeId} date={date} events={events} />
      ) : (
        <button className="btn-secondary" onClick={() => setShown(true)}>
          Show (recorded in the audit log)
        </button>
      )}
    </Section>
  );
}

function Loaded({ employeeId, date, events }: { employeeId: string; date: string; events: TimelineEvent[] }) {
  const [kind, setKind] = useState<OpenItem["kind"] | "">("");
  const [system, setSystem] = useState(false);
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const res = useApi(() => api.openItems(employeeId, date, kind, q, system), [employeeId, date, kind, q, system]);
  const groups = useMemo(() => groupItems(res.data?.items ?? [], events), [res.data, events]);
  return (
    <div className="space-y-3">
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setQ(typed.trim());
        }}
      >
        <select className="input" aria-label="Kind" value={kind} onChange={(e) => setKind(e.target.value as OpenItem["kind"] | "")}>
          {KINDS.map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </select>
        <input className="input" aria-label="Search" placeholder="Search, e.g. youtube" maxLength={200} value={typed} onChange={(e) => setTyped(e.target.value)} />
        <button className="btn-secondary">Search</button>
        <label className="flex items-center gap-1 text-sm text-slate-600">
          <input type="checkbox" checked={system} onChange={(e) => setSystem(e.target.checked)} /> Windows' own programs too
        </label>
      </form>
      <p className="text-xs text-slate-500">Open is not the same as used: only “used” counts as activity.</p>
      {res.error ? (
        <ErrorBox error={res.error} onRetry={res.reload} />
      ) : !res.data ? (
        <Loading />
      ) : groups.length === 0 ? (
        <Empty>Nothing recorded.</Empty>
      ) : (
        <>
          {res.data.cut && <p className="text-sm text-amber-700">Too many to show: only the latest are listed. Search or pick a kind.</p>}
          <div className="max-h-[480px] overflow-auto">
            <table className="w-full">
              <thead className="sticky top-0 bg-white">
                <tr>
                  <th className="th">App / site</th>
                  <th className="th">First</th>
                  <th className="th">Last</th>
                  <th className="th">Open</th>
                  <th className="th">Used</th>
                  <th className="th">Sound</th>
                </tr>
              </thead>
              <tbody>
                {groups.map((g) => (
                  <Row key={g.key} g={g} />
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

function Row({ g }: { g: OpenGroup }) {
  const [more, setMore] = useState(false);
  return (
    <>
      <tr>
        <td className="td">
          <button className="text-left text-blue-700 hover:underline" aria-expanded={more} onClick={() => setMore(!more)}>
            {g.name} {g.titles.length > 1 && <span className="text-slate-400">({g.titles.length})</span>}
          </button>
          {g.kind === "program" && <span className="ml-2 text-xs text-slate-400">{g.system ? "Windows" : "background"}</span>}
        </td>
        <td className="td whitespace-nowrap text-slate-500">{time(iso(g.first))}</td>
        <td className="td whitespace-nowrap text-slate-500">{time(iso(g.last))}</td>
        <td className="td whitespace-nowrap tabular-nums">{minutes(g.openMs / 60_000)}</td>
        <td className="td whitespace-nowrap font-medium tabular-nums">{g.kind === "program" ? "–" : minutes(g.usedMs / 60_000)}</td>
        <td className="td whitespace-nowrap tabular-nums">{g.soundSec > 0 ? minutes(g.soundSec / 60) : ""}</td>
      </tr>
      {more &&
        g.titles.slice(0, 200).map((t, i) => (
          <tr key={i} className="bg-slate-50">
            <td className="td max-w-md truncate pl-6 text-slate-600" title={t.title ?? ""}>
              {t.title || t.url || "(no title)"}
            </td>
            <td className="td whitespace-nowrap text-slate-500">{time(t.started_at)}</td>
            <td className="td whitespace-nowrap text-slate-500">{time(t.ended_at)}</td>
            <td className="td whitespace-nowrap tabular-nums">{minutes((Date.parse(t.ended_at) - Date.parse(t.started_at)) / 60_000)}</td>
            <td className="td" />
            <td className="td whitespace-nowrap tabular-nums">{t.sound_sec > 0 ? minutes(t.sound_sec / 60) : ""}</td>
          </tr>
        ))}
    </>
  );
}
