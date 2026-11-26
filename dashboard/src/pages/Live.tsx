import { useMemo, useState } from "react";
import { Link } from "react-router";
import { api, type LiveEmployee } from "../api";
import { ErrorBox, Kpi, Loading, PageHeader, StateBadge } from "../components/ui";
import { ago, STATE_LABEL } from "../lib/format";
import { useApi } from "../lib/useApi";

/** WORKING but no heartbeat → "OFFLINE" (laptop should be on but is silent). */
export function displayState(e: LiveEmployee): string {
  if (e.status === "WORKING" && !e.online) return "OFFLINE";
  return e.status;
}

const ORDER = ["LOCKED", "OFFLINE", "WORKING", "BREAK", "OFF_DUTY", "NO_DEVICE"];

export function Live() {
  const live = useApi(() => api.liveStatus(), [], 15_000);
  const [query, setQuery] = useState("");
  const [dept, setDept] = useState("");
  const [state, setState] = useState("");

  const employees = live.data?.employees ?? [];
  const departments = useMemo(() => [...new Set(employees.map((e) => e.department).filter(Boolean))].sort() as string[], [employees]);
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const e of employees) c[displayState(e)] = (c[displayState(e)] ?? 0) + 1;
    return c;
  }, [employees]);

  const shown = employees
    .filter((e) => !dept || e.department === dept)
    .filter((e) => !state || displayState(e) === state)
    .filter((e) => {
      const q = query.trim().toLowerCase();
      return !q || e.name.toLowerCase().includes(q) || e.employee_id.toLowerCase().includes(q) || e.devices.some((d) => d.hostname.toLowerCase().includes(q));
    })
    .sort((a, b) => ORDER.indexOf(displayState(a)) - ORDER.indexOf(displayState(b)) || a.name.localeCompare(b.name));

  return (
    <div>
      <PageHeader title="Live status" subtitle={`${employees.length} employees · refreshes every 15 s`} />
      <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {(["WORKING", "BREAK", "LOCKED", "OFFLINE", "OFF_DUTY"] as const).map((s) => (
          <button key={s} className="text-left" onClick={() => setState(state === s ? "" : s)}>
            <Kpi
              label={STATE_LABEL[s]}
              value={counts[s] ?? 0}
              tone={s === "WORKING" ? "good" : s === "LOCKED" ? "bad" : s === "OFFLINE" || s === "BREAK" ? "warn" : undefined}
              hint={state === s ? "filter on – click to clear" : s === "OFFLINE" ? "working, laptop not reporting" : undefined}
            />
          </button>
        ))}
      </div>
      <div className="mb-3 flex flex-wrap gap-2">
        <input className="input w-64" placeholder="Search name, id or laptop" value={query} onChange={(e) => setQuery(e.target.value)} />
        <select className="input" value={dept} onChange={(e) => setDept(e.target.value)}>
          <option value="">All departments</option>
          {departments.map((d) => (
            <option key={d}>{d}</option>
          ))}
        </select>
      </div>
      {live.error && <ErrorBox error={live.error} onRetry={live.reload} />}
      {!live.data && live.loading ? (
        <Loading />
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <th className="th">Employee</th>
                <th className="th">Department</th>
                <th className="th">Status</th>
                <th className="th">Laptop</th>
                <th className="th">Last seen</th>
                <th className="th">Last screenshot</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((e) => {
                const d = e.devices[0];
                return (
                  <tr key={e.employee_id} className="hover:bg-slate-50">
                    <td className="td">
                      <Link to={`/employee/${encodeURIComponent(e.employee_id)}`} className="font-medium text-blue-700 hover:underline">
                        {e.name}
                      </Link>
                      <div className="text-xs text-slate-400">{e.employee_id}</div>
                    </td>
                    <td className="td text-slate-600">{e.department ?? "–"}</td>
                    <td className="td">
                      <StateBadge state={displayState(e)} />
                    </td>
                    <td className="td text-slate-600">
                      {d ? (
                        <span className="inline-flex items-center gap-1.5">
                          <span className={`h-2 w-2 rounded-full ${d.online ? "bg-green-500" : "bg-slate-300"}`} title={d.online ? "online" : "offline"} />
                          {d.hostname}
                          {e.devices.length > 1 && <span className="text-xs text-slate-400">+{e.devices.length - 1}</span>}
                        </span>
                      ) : (
                        "–"
                      )}
                    </td>
                    <td className="td text-slate-600">{d ? ago(d.last_seen_at) : "–"}</td>
                    <td className="td text-slate-600">{d ? ago(d.last_screenshot_at) : "–"}</td>
                  </tr>
                );
              })}
              {shown.length === 0 && (
                <tr>
                  <td className="td py-8 text-center text-slate-400" colSpan={6}>
                    No employees match.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
