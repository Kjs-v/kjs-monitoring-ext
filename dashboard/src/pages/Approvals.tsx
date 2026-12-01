import { useState } from "react";
import { Link } from "react-router";
import { api, type UnlockRequest } from "../api";
import { Empty, ErrorBox, Loading, Modal, PageHeader } from "../components/ui";
import { ago, dateTime, label, minutes, time } from "../lib/format";
import { useApi } from "../lib/useApi";

type Tab = "pending" | "approved" | "rejected";

export function Approvals() {
  const [tab, setTab] = useState<Tab>("pending");
  const list = useApi(() => api.unlockRequests(tab), [tab], tab === "pending" ? 10_000 : undefined);
  const [deciding, setDeciding] = useState<{ req: UnlockRequest; decision: "approved" | "rejected" } | null>(null);

  return (
    <div>
      <PageHeader title="Unlock requests" subtitle="Laptops locked after being closed or not used for too long. Approving unlocks the laptop within seconds." />
      <div className="mb-4 flex gap-1">
        {(["pending", "approved", "rejected"] as Tab[]).map((t) => (
          <button key={t} className={t === tab ? "btn-primary" : "btn-secondary"} onClick={() => setTab(t)}>
            {label(t)}
          </button>
        ))}
      </div>
      {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
      {!list.data && list.loading && <Loading />}
      {list.data && list.data.requests.length === 0 && <Empty>{tab === "pending" ? "No pending requests." : "Nothing here yet."}</Empty>}
      <div className="space-y-3">
        {list.data?.requests.map((r) => (
          <div key={r.id} className="card flex flex-wrap items-start justify-between gap-4 p-4">
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <Link to={`/employee/${encodeURIComponent(r.employee_id)}`} className="font-semibold text-blue-700 hover:underline">
                  {r.name}
                </Link>
                <span className="text-sm text-slate-500">
                  {r.employee_id}
                  {r.department && ` · ${r.department}`} · {r.hostname}
                </span>
                {r.escalated && <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-800">escalated</span>}
              </div>
              <div className="text-sm text-slate-700">
                Laptop closed or idle {time(r.closed_at)} – {time(r.reopened_at)} (
                {minutes((Date.parse(r.reopened_at) - Date.parse(r.closed_at)) / 60_000)}) ·{" "}
                <span className="font-medium">{minutes(r.working_gap_min)} of working time</span>
              </div>
              <div className="text-sm">
                <span className="font-medium">Reason:</span> {label(r.reason_code)}
                {r.reason_text && <span className="text-slate-600"> — “{r.reason_text}”</span>}
              </div>
              <div className="text-xs text-slate-400">
                Requested {ago(r.requested_at)}
                {r.decided_at && ` · ${r.decision} ${dateTime(r.decided_at)}`}
                {r.comment && ` · comment: ${r.comment}`}
              </div>
            </div>
            {tab === "pending" && (
              <div className="flex gap-2">
                <button className="btn-success" onClick={() => setDeciding({ req: r, decision: "approved" })}>
                  Approve
                </button>
                <button className="btn-danger" onClick={() => setDeciding({ req: r, decision: "rejected" })}>
                  Reject
                </button>
              </div>
            )}
          </div>
        ))}
      </div>
      {deciding && (
        <DecisionDialog
          {...deciding}
          onClose={() => setDeciding(null)}
          onDone={() => {
            setDeciding(null);
            list.reload();
          }}
        />
      )}
    </div>
  );
}

function DecisionDialog({
  req,
  decision,
  onClose,
  onDone,
}: {
  req: UnlockRequest;
  decision: "approved" | "rejected";
  onClose: () => void;
  onDone: () => void;
}) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const approve = decision === "approved";

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await api.decide(req.id, decision, comment.trim());
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed");
      setBusy(false);
    }
  }

  return (
    <Modal title={`${approve ? "Approve" : "Reject"} unlock for ${req.name}`} onClose={onClose}>
      <p className="mb-3 text-sm text-slate-600">
        {approve
          ? "The laptop unlocks immediately."
          : "The laptop stays locked. The employee sees your comment and can send a new request."}
      </p>
      <label className="block text-sm">
        <span className="text-slate-600">Comment {approve ? "(optional)" : "(shown to the employee)"}</span>
        <textarea className="input mt-1 h-20 w-full" maxLength={1000} value={comment} onChange={(e) => setComment(e.target.value)} />
      </label>
      {error && <div className="mt-2 text-sm text-red-600">{error}</div>}
      <div className="mt-4 flex justify-end gap-2">
        <button className="btn-secondary" onClick={onClose}>
          Cancel
        </button>
        <button className={approve ? "btn-success" : "btn-danger"} disabled={busy || (!approve && !comment.trim())} onClick={submit}>
          {approve ? "Approve and unlock" : "Reject"}
        </button>
      </div>
    </Modal>
  );
}
