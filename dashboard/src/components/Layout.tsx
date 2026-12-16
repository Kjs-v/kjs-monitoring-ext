import { Navigate, NavLink, Outlet, useLocation } from "react-router";
import { api } from "../api";
import { can, session, useSession } from "../auth";
import { useApi } from "../lib/useApi";
import { ErrorBoundary } from "./ErrorBoundary";

function Badge({ n, tone = "red" }: { n: number | undefined; tone?: "red" | "amber" }) {
  if (!n) return null;
  return (
    <span className={`ml-auto rounded-full px-1.5 text-[11px] font-semibold text-white ${tone === "red" ? "bg-red-600" : "bg-amber-500"}`}>
      {n}
    </span>
  );
}

export function Layout() {
  const s = useSession();
  const { pathname } = useLocation();
  const pending = useApi(() => api.unlockRequests("pending"), [], 15_000);
  const alerts = useApi(() => api.alerts(true), [], 30_000);
  if (!s) return <Navigate to="/login" replace />; // signed out or expired while the page was open

  const items: { to: string; label: string; show: boolean; badge?: React.ReactNode }[] = [
    { to: "/", label: "Live status", show: true },
    { to: "/approvals", label: "Unlock requests", show: true, badge: <Badge n={pending.data?.requests.length} /> },
    { to: "/alerts", label: "Alerts", show: true, badge: <Badge n={alerts.data?.alerts.length} tone="amber" /> },
    { to: "/reports", label: "Reports", show: true },
    { to: "/devices", label: "Laptops & enrollment", show: can.devices(s.role) },
    { to: "/config", label: "Settings (config)", show: can.config(s.role) },
    { to: "/audit", label: "Audit log", show: can.audit(s.role) },
  ];

  return (
    <div className="flex min-h-screen">
      <aside className="no-print sticky top-0 flex h-screen w-56 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div className="px-4 py-4">
          <div className="text-sm font-semibold text-slate-900">Monitoring</div>
          <div className="text-xs text-slate-500">Admin dashboard</div>
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 px-2">
          {items
            .filter((i) => i.show)
            .map((i) => (
              <NavLink
                key={i.to}
                to={i.to}
                end={i.to === "/"}
                className={({ isActive }) =>
                  `flex items-center rounded-md px-3 py-2 text-sm ${isActive ? "bg-blue-50 font-medium text-blue-700" : "text-slate-600 hover:bg-slate-50"}`
                }
              >
                {i.label}
                {i.badge}
              </NavLink>
            ))}
        </nav>
        <div className="border-t border-slate-100 px-4 py-3 text-xs text-slate-500">
          <div className="truncate font-medium text-slate-700">{s.name || "Signed in"}</div>
          <div className="capitalize">{s.role}</div>
          <button className="mt-2 text-blue-600 hover:underline" onClick={() => session.clear()}>
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 px-6 py-6">
        {/* keyed by page: going to another page clears the error */}
        <ErrorBoundary key={pathname}>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  );
}
