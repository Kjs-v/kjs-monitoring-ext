import { useState } from "react";
import { api } from "../api";
import { ErrorBox, Loading, PageHeader } from "../components/ui";
import { download, toCsv } from "../lib/csv";
import { dateTime, label } from "../lib/format";
import { useApi } from "../lib/useApi";

export function Audit() {
  const log = useApi(() => api.auditLog(1000), []);
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const rows = (log.data?.entries ?? []).filter((e) => !q || [e.actor, e.action, e.target ?? "", e.ip ?? ""].some((v) => v.toLowerCase().includes(q)));

  return (
    <div>
      <PageHeader
        title="Audit log"
        subtitle="Sign-ins, screenshot views, unlock decisions, config changes and revocations (latest 1000)"
        actions={
          <button
            className="btn-secondary"
            disabled={!rows.length}
            onClick={() =>
              download(
                "audit-log.csv",
                toCsv(
                  ["Time", "Actor", "Action", "Target", "IP", "Data"],
                  rows.map((e) => [e.at, e.actor, e.action, e.target, e.ip, e.data ? JSON.stringify(e.data) : ""]),
                ),
              )
            }
          >
            Export CSV
          </button>
        }
      />
      <input className="input mb-3 w-64" placeholder="Filter" value={query} onChange={(e) => setQuery(e.target.value)} />
      {log.error && <ErrorBox error={log.error} onRetry={log.reload} />}
      {!log.data && log.loading ? (
        <Loading />
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                {["Time", "Actor", "Action", "Target", "IP", "Details"].map((h) => (
                  <th key={h} className="th">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((e, i) => (
                <tr key={i}>
                  <td className="td whitespace-nowrap text-slate-500">{dateTime(e.at)}</td>
                  <td className="td whitespace-nowrap">{e.actor}</td>
                  <td className="td whitespace-nowrap">{label(e.action)}</td>
                  <td className="td whitespace-nowrap text-slate-600">{e.target ?? "–"}</td>
                  <td className="td whitespace-nowrap text-slate-500">{e.ip ?? "–"}</td>
                  <td className="td max-w-sm truncate font-mono text-xs text-slate-500" title={e.data ? JSON.stringify(e.data) : ""}>
                    {e.data ? JSON.stringify(e.data) : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
