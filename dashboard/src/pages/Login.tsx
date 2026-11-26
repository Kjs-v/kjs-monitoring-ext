import { type FormEvent, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { api } from "../api";
import { session } from "../auth";

export function Login() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const nav = useNavigate();

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.login(email, password);
      session.set(r.access_token, r.role, r.name);
      nav("/", { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-6 shadow-sm">
        <div>
          <h1 className="text-lg font-semibold">Monitoring dashboard</h1>
          <p className="text-sm text-slate-500">Sign in with your admin account</p>
        </div>
        <label className="block text-sm">
          <span className="text-slate-600">Email</span>
          <input className="input mt-1 w-full" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label className="block text-sm">
          <span className="text-slate-600">Password</span>
          <input
            className="input mt-1 w-full"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && <div className="text-sm text-red-600">{error}</div>}
        <button className="btn-primary w-full justify-center" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}

/** CRM single sign-on: /api/crm/sso redirects here with ?token=… */
export function Sso() {
  const [params] = useSearchParams();
  const nav = useNavigate();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const token = params.get("token");
    if (!token) {
      setError("Missing sign-in token");
      return;
    }
    session.setFromSso(token);
    api
      .me()
      .then((me) => {
        session.set(token, me.role, me.name);
        nav("/", { replace: true });
      })
      .catch(() => {
        session.clear();
        setError("The sign-in link is invalid or expired. Open the dashboard again from the CRM.");
      });
  }, [params, nav]);

  return (
    <div className="flex min-h-screen items-center justify-center text-sm text-slate-500">
      {error ? <div className="text-red-600">{error}</div> : "Signing in…"}
    </div>
  );
}
