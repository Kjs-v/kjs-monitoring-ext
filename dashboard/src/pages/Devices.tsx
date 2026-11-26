import { useState } from "react";
import { api, type EmployeeRow, type EnrollToken } from "../api";
import { ErrorBox, Loading, Modal, PageHeader, StateBadge } from "../components/ui";
import { ago, dateTime } from "../lib/format";
import { useApi } from "../lib/useApi";

export function Devices() {
  const people = useApi(() => api.employees(), []);
  const devices = useApi(() => api.devices(), []);
  const [query, setQuery] = useState("");
  const [enroll, setEnroll] = useState<EmployeeRow | null>(null);
  const [revoke, setRevoke] = useState<{ id: number; hostname: string; name: string } | null>(null);

  const byId = new Map(devices.data?.devices.map((d) => [d.id, d]) ?? []);
  const q = query.trim().toLowerCase();
  const rows = (people.data?.employees ?? []).filter(
    (e) => !q || e.name.toLowerCase().includes(q) || e.employee_id.toLowerCase().includes(q) || e.devices.some((d) => d.hostname.toLowerCase().includes(q)),
  );

  return (
    <div>
      <PageHeader
        title="Laptops & enrollment"
        subtitle="Create a one-time enrollment token for a laptop, then run the install command on it as Administrator."
      />
      <input className="input mb-3 w-64" placeholder="Search" value={query} onChange={(e) => setQuery(e.target.value)} />
      {(people.error || devices.error) && <ErrorBox error={(people.error ?? devices.error)!} onRetry={() => (people.reload(), devices.reload())} />}
      {!people.data && people.loading ? (
        <Loading />
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <th className="th">Employee</th>
                <th className="th">Status</th>
                <th className="th">Laptops</th>
                <th className="th" />
              </tr>
            </thead>
            <tbody>
              {rows.map((e) => (
                <tr key={e.employee_id} className="align-top">
                  <td className="td">
                    <div className="font-medium">{e.name}</div>
                    <div className="text-xs text-slate-400">
                      {e.employee_id}
                      {e.department && ` · ${e.department}`}
                    </div>
                  </td>
                  <td className="td text-sm capitalize text-slate-600">{e.status}</td>
                  <td className="td">
                    {e.devices.length === 0 && <span className="text-sm text-slate-400">none</span>}
                    <ul className="space-y-1.5">
                      {e.devices.map((d) => {
                        const full = byId.get(d.id);
                        return (
                          <li key={d.id} className={`flex flex-wrap items-center gap-2 text-sm ${d.revoked ? "text-slate-400 line-through" : ""}`}>
                            <span className="font-medium">{d.hostname}</span>
                            {!d.revoked && <StateBadge state={d.state} />}
                            {full && (
                              <span className="text-xs text-slate-400">
                                v{full.agent_version ?? "?"} · seen {ago(full.last_seen_at)} · enrolled {dateTime(full.enrolled_at)}
                              </span>
                            )}
                            {!d.revoked && (
                              <button className="text-xs text-red-600 hover:underline" onClick={() => setRevoke({ id: d.id, hostname: d.hostname, name: e.name })}>
                                revoke
                              </button>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </td>
                  <td className="td text-right">
                    {e.status === "active" && (
                      <button className="btn-secondary whitespace-nowrap" onClick={() => setEnroll(e)}>
                        Enroll laptop
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {enroll && <EnrollDialog employee={enroll} onClose={() => setEnroll(null)} />}
      {revoke && (
        <Modal title={`Revoke ${revoke.hostname}?`} onClose={() => setRevoke(null)}>
          <p className="text-sm text-slate-600">
            The laptop of {revoke.name} stops sending data immediately and must be enrolled again with a new token. Use this for a lost,
            replaced or re-assigned laptop.
          </p>
          <div className="mt-4 flex justify-end gap-2">
            <button className="btn-secondary" onClick={() => setRevoke(null)}>
              Cancel
            </button>
            <button
              className="btn-danger"
              onClick={async () => {
                await api.revokeDevice(revoke.id);
                setRevoke(null);
                people.reload();
                devices.reload();
              }}
            >
              Revoke
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function EnrollDialog({ employee, onClose }: { employee: EmployeeRow; onClose: () => void }) {
  const [hours, setHours] = useState(72);
  const [token, setToken] = useState<EnrollToken | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  async function create() {
    setError(null);
    try {
      setToken(await api.enrollToken(employee.employee_id, hours));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed");
    }
  }

  return (
    <Modal title={`Enroll a laptop for ${employee.name}`} onClose={onClose}>
      {!token ? (
        <>
          <label className="block text-sm">
            <span className="text-slate-600">Token valid for</span>
            <select className="input mt-1 w-full" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              <option value={24}>24 hours</option>
              <option value={72}>3 days</option>
              <option value={168}>7 days</option>
            </select>
          </label>
          {error && <div className="mt-2 text-sm text-red-600">{error}</div>}
          <div className="mt-4 flex justify-end">
            <button className="btn-primary" onClick={create}>
              Create token
            </button>
          </div>
        </>
      ) : (
        <div className="space-y-3 text-sm">
          <p className="text-slate-600">
            On the laptop, open PowerShell <b>as Administrator</b> in the agent folder and run (single use, expires {dateTime(token.expires_at)}). Add{" "}
            <code>-ExtensionId &lt;id&gt; -BrowserPolicies</code> to also install the browser extension and policies.
          </p>
          <pre className="overflow-x-auto rounded-md bg-slate-900 p-3 text-xs whitespace-pre-wrap break-all text-slate-100">{token.install_command}</pre>
          <div className="flex justify-end gap-2">
            <button
              className="btn-secondary"
              onClick={() => navigator.clipboard.writeText(token.install_command).then(() => setCopied(true))}
            >
              {copied ? "Copied" : "Copy command"}
            </button>
            <button className="btn-primary" onClick={onClose}>
              Done
            </button>
          </div>
        </div>
      )}
    </Modal>
  );
}
