import { useEffect, useState } from "react";
import { api } from "../api";
import { ErrorBox, Loading, PageHeader, Section } from "../components/ui";
import { useApi } from "../lib/useApi";

type Check = { valid: true } | { valid: false; message?: string; details?: unknown } | null;

/** Editor for backend/config/monitoring.yaml: validate → save → pushed to every laptop within seconds. */
export function Config() {
  const cfg = useApi(() => api.config(), []);
  const [text, setText] = useState("");
  const [check, setCheck] = useState<Check>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (cfg.data) setText(cfg.data.yaml);
  }, [cfg.data]);

  const dirty = cfg.data !== undefined && text !== cfg.data.yaml;

  async function validate(): Promise<boolean> {
    setError(null);
    const r = await api.validateConfig(text);
    setCheck(r.valid ? { valid: true } : { valid: false, message: r.message, details: r.details });
    return r.valid;
  }

  async function save() {
    setBusy(true);
    setSaved(null);
    try {
      if (!(await validate())) return;
      const r = await api.saveConfig(text);
      setSaved(r.version);
      cfg.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Save failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <PageHeader
        title="Settings"
        subtitle={
          cfg.data && (
            <>
              <code className="text-xs">{cfg.data.path}</code> · version <code className="text-xs">{cfg.data.version}</code>
            </>
          )
        }
        actions={
          <>
            <button className="btn-secondary" disabled={!dirty || busy} onClick={() => (setText(cfg.data!.yaml), setCheck(null))}>
              Discard changes
            </button>
            <button className="btn-secondary" disabled={busy} onClick={() => validate().catch((e) => setError(e instanceof Error ? e.message : "Validation failed"))}>
              Validate
            </button>
            <button className="btn-primary" disabled={!dirty || busy} onClick={() => void save()}>
              Save and apply
            </button>
          </>
        }
      />
      {cfg.error && <ErrorBox error={cfg.error} onRetry={cfg.reload} />}
      {cfg.data?.error && (
        <div className="mb-3">
          <ErrorBox error={`The file on the server has an error and the last valid version is running: ${cfg.data.error.message}`} />
        </div>
      )}
      {error && (
        <div className="mb-3">
          <ErrorBox error={error} />
        </div>
      )}
      {saved && (
        <div className="mb-3 rounded-md border border-green-200 bg-green-50 px-4 py-3 text-sm text-green-800">
          Saved as version <code>{saved}</code>. Connected laptops receive it within seconds.
        </div>
      )}
      {check && !check.valid && (
        <div className="mb-3 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          <div className="font-medium">Not saved: {check.message}</div>
          {check.details != null && <pre className="mt-2 overflow-x-auto text-xs whitespace-pre-wrap">{JSON.stringify(check.details, null, 2)}</pre>}
        </div>
      )}
      {check?.valid && !saved && <div className="mb-3 text-sm text-green-700">✓ Valid</div>}
      {!cfg.data && cfg.loading ? (
        <Loading />
      ) : (
        <div className="grid gap-5 xl:grid-cols-[1fr_320px]">
          <textarea
            className="input h-[70vh] w-full font-mono text-[13px] leading-5"
            spellCheck={false}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCheck(null);
              setSaved(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Tab") {
                e.preventDefault();
                const t = e.currentTarget;
                const { selectionStart: s, selectionEnd: en } = t;
                setText(text.slice(0, s) + "  " + text.slice(en));
                requestAnimationFrame(() => t.setSelectionRange(s + 2, s + 2));
              }
              if ((e.ctrlKey || e.metaKey) && e.key === "s") {
                e.preventDefault();
                if (dirty) void save();
              }
            }}
          />
          <div className="space-y-5">
            <Section title="Tips">
              <ul className="list-disc space-y-1.5 pl-4 text-sm text-slate-600">
                <li>Saving checks the file first; an invalid file is never applied.</li>
                <li>Changes reach every connected laptop within seconds. No restart needed.</li>
                <li>
                  Per-department or per-employee exceptions go under <code>overrides</code>.
                </li>
                <li>Every save is recorded in the audit log, and the previous file is kept as a backup.</li>
                <li>Ctrl+S saves.</li>
              </ul>
            </Section>
            <EffectiveLookup />
          </div>
        </div>
      )}
    </div>
  );
}

function EffectiveLookup() {
  const [id, setId] = useState("");
  const [out, setOut] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  return (
    <Section title="What does one employee get?">
      <form
        className="flex gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          setError(null);
          setOut(null);
          try {
            const r = await api.effectiveConfig(id.trim());
            setOut(JSON.stringify(r.agent_payload, null, 2));
          } catch (err) {
            setError(err instanceof Error ? err.message : "Failed");
          }
        }}
      >
        <input className="input min-w-0 flex-1" placeholder="Employee ID (e.g. EMP-1)" value={id} onChange={(e) => setId(e.target.value)} />
        <button className="btn-secondary" disabled={!id.trim()}>
          Show
        </button>
      </form>
      {error && <div className="mt-2 text-sm text-red-600">{error}</div>}
      {out && <pre className="mt-3 max-h-80 overflow-auto rounded bg-slate-50 p-2 text-xs">{out}</pre>}
    </Section>
  );
}
