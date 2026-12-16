import { lazy, StrictMode, Suspense, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter, Navigate, Route, Routes } from "react-router";
import type { Role } from "./api";
import { can, useSession } from "./auth";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Layout } from "./components/Layout";
import { Loading } from "./components/ui";
import "./index.css";
import { Alerts } from "./pages/Alerts";
import { Approvals } from "./pages/Approvals";
import { Audit } from "./pages/Audit";
import { Config } from "./pages/Config";
import { Devices } from "./pages/Devices";
import { EmployeeDay } from "./pages/EmployeeDay";
import { Live } from "./pages/Live";
import { Login, Sso } from "./pages/Login";

// Charts library is large: load the Reports page on demand.
const Reports = lazy(() => import("./pages/Reports").then((m) => ({ default: m.Reports })));

function RequireAuth({ children }: { children: ReactNode }) {
  return useSession() ? children : <Navigate to="/login" replace />;
}

function RequireRole({ allow, children }: { allow: (r: Role) => boolean; children: ReactNode }) {
  const s = useSession();
  return s && allow(s.role) ? children : <Navigate to="/" replace />;
}

function App() {
  const s = useSession();
  return (
    <HashRouter>
      <ErrorBoundary>
        <Routes>
          <Route path="/login" element={s ? <Navigate to="/" replace /> : <Login />} />
          <Route path="/sso" element={<Sso />} />
          <Route
            element={
              <RequireAuth>
                <Layout />
              </RequireAuth>
            }
          >
            <Route index element={<Live />} />
            <Route path="employee/:id" element={<EmployeeDay />} />
            <Route path="reports" element={<Suspense fallback={<Loading />}><Reports /></Suspense>} />
            <Route path="approvals" element={<Approvals />} />
            <Route path="alerts" element={<Alerts />} />
            <Route path="devices" element={<RequireRole allow={can.devices}><Devices /></RequireRole>} />
            <Route path="config" element={<RequireRole allow={can.config}><Config /></RequireRole>} />
            <Route path="audit" element={<RequireRole allow={can.audit}><Audit /></RequireRole>} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </ErrorBoundary>
    </HashRouter>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
