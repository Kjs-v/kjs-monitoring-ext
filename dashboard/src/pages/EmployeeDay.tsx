import { useParams, useSearchParams } from "react-router";
import { api, type TimelineEvent } from "../api";
import { can, useSession } from "../auth";
import { OpenItems } from "../components/OpenItems";
import { Screenshots } from "../components/Screenshots";
import { TimelineBar } from "../components/TimelineBar";
import { Empty, ErrorBox, Kpi, Loading, PageHeader, Section } from "../components/ui";
import { addDays, isoDate, minutes, pct, time } from "../lib/format";
import { useApi } from "../lib/useApi";

const CAT_STYLE: Record<string, string> = {
  productive: "text-green-700",
  unproductive: "text-orange-600",
  neutral: "text-slate-500",
};

export function EmployeeDay() {
  const { id = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const date = params.get("date") ?? isoDate();
  const role = useSession()!.role;
  const setDate = (d: string) => setParams({ date: d });

  const report = useApi(() => api.daily(id, date), [id, date]);
  const timeline = useApi(() => api.timeline(id, date), [id, date]);
  const shots = useApi(
    () => (can.screenshots(role) ? api.screenshots(id, date) : Promise.resolve({ screenshots: [] })),
    [id, date, role],
  );
  const r = report.data;
  const notFound = report.error && report.error.includes("not found");

  return (
    <div>
      <PageHeader
        title={r?.name ?? id}
        subtitle={
          <>
            {id}
            {r?.department && ` · ${r.department}`}
          </>
        }
        actions={
          <>
            <button className="btn-secondary" onClick={() => setDate(addDays(date, -1))}>
              ←
            </button>
            <input type="date" className="input" value={date} max={isoDate()} onChange={(e) => e.target.value && setDate(e.target.value)} />
            <button className="btn-secondary" disabled={date >= isoDate()} onClick={() => setDate(addDays(date, 1))}>
              →
            </button>
            <button className="btn-secondary" onClick={() => window.print()}>
              Print / PDF
            </button>
          </>
        }
      />
      {report.error && <ErrorBox error={notFound ? "Employee not found" : report.error} onRetry={report.reload} />}
      {!r && report.loading && <Loading />}
      {r && (
        <div className="space-y-5">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
            <Kpi label="Working time" value={minutes(r.worked_min)} hint="punched in, minus breaks" />
            <Kpi label="Active" value={minutes(r.active_min)} />
            <Kpi label="Idle" value={minutes(r.idle_min)} tone={r.idle_min > 60 ? "warn" : undefined} />
            <Kpi
              label="Productive"
              value={pct(r.productive_pct)}
              tone={r.productive_pct === null ? undefined : r.productive_pct >= 60 ? "good" : r.productive_pct >= 40 ? "warn" : "bad"}
            />
            <Kpi label="Unaccounted" value={minutes(r.unaccounted_min)} hint="no data from laptop" tone={r.unaccounted_min > 30 ? "warn" : undefined} />
            <Kpi label="Locks" value={r.lock_count} tone={r.lock_count ? "bad" : undefined} />
            <Kpi label="Screenshots" value={r.screenshot_count} />
          </div>

          {r.worked_min >= 10 && r.active_min + r.idle_min === 0 && (
            <div className="rounded border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              No activity was received from the laptop, so active and idle time are unknown (not zero). Check that the laptop is on
              and that its agent is 0.1.1 or newer in Laptops &amp; enrollment.
            </div>
          )}

          <Section title="Timeline">
            {timeline.error ? (
              <ErrorBox error={timeline.error} />
            ) : timeline.data ? (
              <TimelineBar date={date} events={timeline.data.events} locks={timeline.data.locks} />
            ) : (
              <Loading />
            )}
          </Section>

          <div className="grid gap-5 lg:grid-cols-2">
            <TopList title="Top apps" items={r.top_apps} />
            <TopList title="Top websites" items={r.top_sites} />
          </div>

          {can.screenshots(role) && (
            <Section title={`Screenshots (${new Set(shots.data?.screenshots.map((s) => s.taken_at)).size})`}>
              {shots.error ? (
                <ErrorBox error={shots.error} />
              ) : !shots.data ? (
                <Loading />
              ) : shots.data.screenshots.length === 0 ? (
                <Empty>No screenshots for this day.</Empty>
              ) : (
                <Screenshots shots={shots.data.screenshots} />
              )}
            </Section>
          )}

          {can.openItems(role) && <OpenItems key={`${id} ${date}`} employeeId={id} date={date} events={timeline.data?.events ?? []} />}

          <Section title="Activity">
            {timeline.data ? <ActivityTable events={timeline.data.events} /> : <Loading />}
          </Section>
        </div>
      )}
    </div>
  );
}

function TopList({ title, items }: { title: string; items: { name: string; minutes: number }[] }) {
  const max = Math.max(1, ...items.map((i) => i.minutes));
  return (
    <Section title={title}>
      {items.length === 0 ? (
        <Empty>No data</Empty>
      ) : (
        <ul className="space-y-2">
          {items.map((i) => (
            <li key={i.name} className="text-sm">
              <div className="flex justify-between">
                <span className="truncate pr-3">{i.name}</span>
                <span className="tabular-nums text-slate-500">{minutes(i.minutes)}</span>
              </div>
              <div className="mt-1 h-1.5 rounded bg-slate-100">
                <div className="h-1.5 rounded bg-blue-500" style={{ width: `${(i.minutes / max) * 100}%` }} />
              </div>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function Site({ event: e }: { event: TimelineEvent }) {
  if (!e.url || !/^https?:\/\//.test(e.url)) return <span className="text-blue-700">{e.domain}</span>;
  return (
    <a className="block max-w-xs truncate text-blue-700 hover:underline" href={e.url} title={e.url} target="_blank" rel="noopener noreferrer">
      {e.url.replace(/^https?:\/\/(www\.)?/, "")}
    </a>
  );
}

function ActivityTable({ events }: { events: TimelineEvent[] }) {
  if (events.length === 0) return <Empty>No activity recorded for this day.</Empty>;
  return (
    <div className="max-h-[480px] overflow-auto">
      <table className="w-full">
        <thead className="sticky top-0 bg-white">
          <tr>
            <th className="th">Time</th>
            <th className="th">Duration</th>
            <th className="th">App / site</th>
            <th className="th">Title</th>
            <th className="th">Category</th>
          </tr>
        </thead>
        <tbody>
          {events.map((e, i) => (
            <tr key={i}>
              <td className="td whitespace-nowrap text-slate-500">{time(e.started_at)}</td>
              <td className="td whitespace-nowrap tabular-nums text-slate-500">
                {minutes((Date.parse(e.ended_at) - Date.parse(e.started_at)) / 60_000)}
              </td>
              <td className="td whitespace-nowrap">
                {e.source === "web" ? <Site event={e} /> : e.app_name}
              </td>
              <td className="td max-w-md truncate text-slate-600" title={e.window_title ?? ""}>
                {e.window_title}
              </td>
              <td className={`td whitespace-nowrap ${e.is_idle ? "text-slate-400" : (CAT_STYLE[e.category ?? "neutral"] ?? "")}`}>
                {e.is_idle ? "idle" : e.category}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
