import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { can, useSession } from "../auth";
import { Empty, ErrorBox, Loading, PageHeader } from "../components/ui";
import { ALERT_LABEL, ago, dateTime } from "../lib/format";
import { useApi } from "../lib/useApi";

const TONE: Record<string, string> = {
  "agent.tampered": "border-l-red-500",
  "lock.rejected": "border-l-red-400",
  "crm.sync_failed": "border-l-red-500",
  "extension.silent": "border-l-red-500",
  "browser.other": "border-l-amber-400",
  "agent.offline": "border-l-amber-400",
  "lock.escalated": "border-l-amber-400",
  "lock.requested": "border-l-blue-400",
};

export function Alerts() {
  const [openOnly, setOpenOnly] = useState(true);
  const list = useApi(() => api.alerts(openOnly), [openOnly], 30_000);
  const role = useSession()!.role;
  const [busy, setBusy] = useState<number | null>(null);

  async function resolve(id: number) {
    setBusy(id);
    try {
      await api.resolveAlert(id);
      list.reload();
    } finally {
      setBusy(null);
    }
  }

  return (
    <div>
      <PageHeader
        title="Alerts"
        actions={
          <label className="flex items-center gap-2 text-sm text-slate-600">
            <input type="checkbox" checked={openOnly} onChange={(e) => setOpenOnly(e.target.checked)} /> Open only
          </label>
        }
      />
      {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
      {!list.data && list.loading && <Loading />}
      {list.data?.alerts.length === 0 && <Empty>No alerts.</Empty>}
      <div className="space-y-2">
        {list.data?.alerts.map((a) => (
          <div key={a.id} className={`card flex items-center justify-between gap-4 border-l-4 px-4 py-3 ${TONE[a.type] ?? "border-l-slate-300"}`}>
            <div className="min-w-0">
              <div className="font-medium">{ALERT_LABEL[a.type] ?? a.type}</div>
              <div className="text-sm text-slate-500">
                {a.employee_id ? (
                  <Link className="text-blue-700 hover:underline" to={`/employee/${encodeURIComponent(a.employee_id)}`}>
                    {a.name ?? a.employee_id}
                  </Link>
                ) : (
                  "System"
                )}{" "}
                · {ago(a.created_at)} ({dateTime(a.created_at)}){a.resolved_at && ` · resolved ${ago(a.resolved_at)}`}
              </div>
            </div>
            {!a.resolved_at && can.resolveAlerts(role) && (
              <button className="btn-secondary" disabled={busy === a.id} onClick={() => resolve(a.id)}>
                Resolve
              </button>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
