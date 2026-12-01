import { useCallback, useEffect, useState } from "react";
import type { Shot } from "../api";
import { time } from "../lib/format";

const screenName = (s: Shot) => (s.monitor ? `screen ${s.monitor} of ${s.monitor_count}` : `${s.monitor_count} screens`);

/** Thumbnail strip + full-screen viewer (← → to move, Esc to close). Signed URLs expire after 10 min; reload the page to renew. */
export function Screenshots({ shots }: { shots: Shot[] }) {
  const [open, setOpen] = useState<number | null>(null);
  const close = useCallback(() => setOpen(null), []);

  useEffect(() => {
    if (open === null) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
      if (e.key === "ArrowRight") setOpen((i) => (i === null ? i : Math.min(shots.length - 1, i + 1)));
      if (e.key === "ArrowLeft") setOpen((i) => (i === null ? i : Math.max(0, i - 1)));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, shots.length, close]);

  return (
    <>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-6">
        {shots.map((s, i) => (
          <button key={s.id} className="group text-left" onClick={() => setOpen(i)}>
            <img
              src={s.thumb_url}
              alt={`Screenshot at ${time(s.taken_at)}${s.monitor_count > 1 ? `, ${screenName(s)}` : ""}`}
              loading="lazy"
              className="aspect-video w-full rounded-md border border-slate-200 bg-slate-100 object-cover group-hover:ring-2 group-hover:ring-blue-400"
            />
            <div className="mt-1 text-xs text-slate-500">
              {time(s.taken_at)}
              {s.monitor_count > 1 && <span className="text-slate-400"> · {screenName(s)}</span>}
            </div>
          </button>
        ))}
      </div>
      {open !== null && shots[open] && (
        <div className="fixed inset-0 z-50 flex flex-col bg-black/90" onClick={close}>
          <div className="flex items-center justify-between px-4 py-2 text-sm text-white" onClick={(e) => e.stopPropagation()}>
            <span>
              {time(shots[open].taken_at)} · {shots[open].monitor_count > 1 && `${screenName(shots[open])} · `}
              {open + 1} / {shots.length}
            </span>
            <div className="flex gap-2">
              <button className="btn bg-white/10 text-white hover:bg-white/20" disabled={open === 0} onClick={() => setOpen(open - 1)}>
                ← Prev
              </button>
              <button
                className="btn bg-white/10 text-white hover:bg-white/20"
                disabled={open === shots.length - 1}
                onClick={() => setOpen(open + 1)}
              >
                Next →
              </button>
              <button className="btn bg-white/10 text-white hover:bg-white/20" onClick={close}>
                Close
              </button>
            </div>
          </div>
          <div className="flex min-h-0 flex-1 items-center justify-center p-4">
            <img src={shots[open].full_url} alt="" className="max-h-full max-w-full object-contain" onClick={(e) => e.stopPropagation()} />
          </div>
        </div>
      )}
    </>
  );
}
