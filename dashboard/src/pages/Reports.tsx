import { useMemo } from "react";
import { Link, useSearchParams } from "react-router";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { Empty, ErrorBox, Kpi, Loading, PageHeader, Section } from "../components/ui";
import { download, toCsv } from "../lib/csv";
import { addDays, isoDate, minutes, pct } from "../lib/format";
import { useApi } from "../lib/useApi";

const PRESETS: [string, number][] = [
  ["Last 7 days", 6],
  ["Last 30 days", 29],
  ["Last 90 days", 89],
];

export function Reports() {
  const [params, setParams] = useSearchParams();
  const today = isoDate();
  const employee = params.get("employee") ?? "";
  const from = params.get("from") ?? addDays(today, -6);
  const to = params.get("to") ?? today;
  const set = (patch: Record<string, string>) => setParams({ employee, from, to, ...patch });

  const people = useApi(() => api.employees(), []);
  const report = useApi(
    () => (employee ? api.range(employee, from, to) : Promise.resolve(undefined)),
    [employee, from, to],
  );
  const r = report.data;

  const chart = useMemo(
    () =>
      (r?.days ?? []).map((d) => ({
        date: d.date.slice(5),
        Productive: Math.round(d.productive_min),
        Neutral: Math.round(d.neutral_min),
        Unproductive: Math.round(d.unproductive_min),
        Idle: Math.round(d.idle_min),
      })),
    [r],
  );

  function exportCsv() {
    if (!r) return;
    const csv = toCsv(
      ["Date", "Employee ID", "Name", "Worked (min)", "Active", "Idle", "Productive", "Neutral", "Unproductive", "Productive %", "Unaccounted", "Locks", "Screenshots", "Top apps", "Top sites"],
      r.days.map((d) => [
        d.date,
        r.employee_id,
        r.name,
        d.worked_min,
        d.active_min,
        d.idle_min,
        d.productive_min,
        d.neutral_min,
        d.unproductive_min,
        d.productive_pct,
        d.unaccounted_min,
        d.lock_count,
        d.screenshot_count,
        d.top_apps.map((a) => `${a.name} (${Math.round(a.minutes)}m)`).join("; "),
        d.top_sites.map((a) => `${a.name} (${Math.round(a.minutes)}m)`).join("; "),
      ]),
    );
    download(`report-${r.employee_id}-${r.from}-to-${r.to}.csv`, csv);
  }

  return (
    <div>
      <PageHeader
        title="Reports"
        subtitle="Daily totals for one employee over up to 92 days"
        actions={
          r && (
            <>
              <button className="btn-secondary" onClick={exportCsv}>
                Export Excel (CSV)
              </button>
              <button className="btn-secondary" onClick={() => window.print()}>
                Print / PDF
              </button>
            </>
          )
        }
      />
      <div className="no-print card mb-5 flex flex-wrap items-end gap-3 p-4">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Employee</div>
          <select className="input w-64" value={employee} onChange={(e) => set({ employee: e.target.value })}>
            <option value="">Choose…</option>
            {people.data?.employees.map((e) => (
              <option key={e.employee_id} value={e.employee_id}>
                {e.name} ({e.employee_id})
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          <div className="mb-1 text-slate-600">From</div>
          <input type="date" className="input" value={from} max={to} onChange={(e) => e.target.value && set({ from: e.target.value })} />
        </label>
        <label className="text-sm">
          <div className="mb-1 text-slate-600">To</div>
          <input type="date" className="input" value={to} max={today} onChange={(e) => e.target.value && set({ to: e.target.value })} />
        </label>
        {PRESETS.map(([l, d]) => (
          <button key={l} className="btn-secondary" onClick={() => set({ from: addDays(today, -d), to: today })}>
            {l}
          </button>
        ))}
      </div>

      {!employee && <Empty>Choose an employee to see the report.</Empty>}
      {report.error && <ErrorBox error={report.error} onRetry={report.reload} />}
      {employee && !r && report.loading && <Loading />}
      {r && (
        <div className="space-y-5">
          <div className="text-sm text-slate-600">
            <Link className="font-medium text-blue-700 hover:underline" to={`/employee/${encodeURIComponent(r.employee_id)}?date=${r.to}`}>
              {r.name}
            </Link>{" "}
            · {r.from} to {r.to}
          </div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            <Kpi label="Working time" value={minutes(r.totals.worked_min)} />
            <Kpi label="Active" value={minutes(r.totals.active_min)} />
            <Kpi label="Idle" value={minutes(r.totals.idle_min)} />
            <Kpi label="Productive" value={pct(r.totals.productive_pct)} />
            <Kpi label="Locks" value={r.totals.lock_count} tone={r.totals.lock_count ? "bad" : undefined} />
            <Kpi label="Unaccounted" value={minutes(r.totals.unaccounted_min)} />
          </div>
          <Section title="Minutes per day">
            <div className="h-72">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chart} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#e2e8f0" />
                  <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                  <YAxis tick={{ fontSize: 11 }} />
                  <Tooltip formatter={(v) => minutes(Number(v))} />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                  <Bar dataKey="Productive" stackId="a" fill="#16a34a" />
                  <Bar dataKey="Neutral" stackId="a" fill="#60a5fa" />
                  <Bar dataKey="Unproductive" stackId="a" fill="#f97316" />
                  <Bar dataKey="Idle" stackId="a" fill="#d1d5db" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </Section>
          <Section title="Days">
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr>
                    {["Date", "Worked", "Active", "Idle", "Productive", "Unproductive", "Prod. %", "Locks", "Shots"].map((h) => (
                      <th key={h} className="th">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {r.days.map((d) => (
                    <tr key={d.date} className="hover:bg-slate-50">
                      <td className="td">
                        <Link className="text-blue-700 hover:underline" to={`/employee/${encodeURIComponent(r.employee_id)}?date=${d.date}`}>
                          {d.date}
                        </Link>
                      </td>
                      <td className="td tabular-nums">{minutes(d.worked_min)}</td>
                      <td className="td tabular-nums">{minutes(d.active_min)}</td>
                      <td className="td tabular-nums">{minutes(d.idle_min)}</td>
                      <td className="td tabular-nums">{minutes(d.productive_min)}</td>
                      <td className="td tabular-nums">{minutes(d.unproductive_min)}</td>
                      <td className="td tabular-nums">{pct(d.productive_pct)}</td>
                      <td className={`td tabular-nums ${d.lock_count ? "text-red-600" : ""}`}>{d.lock_count}</td>
                      <td className="td tabular-nums">{d.screenshot_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>
        </div>
      )}
    </div>
  );
}
