import { useState } from "react";
import type { TimelineEvent, TimelineLock } from "../api";
import { minutes, time } from "../lib/format";
import { dayWindow, hourTicks, layout, type Segment } from "../lib/timeline";

const COLOR: Record<Segment["kind"], string> = {
  productive: "bg-productive",
  neutral: "bg-neutral",
  unproductive: "bg-unproductive",
  idle: "bg-idle",
  locked: "bg-locked",
};

export const LEGEND: [Segment["kind"], string][] = [
  ["productive", "Productive"],
  ["neutral", "Neutral"],
  ["unproductive", "Unproductive"],
  ["idle", "Idle"],
  ["locked", "Closed / locked"],
];

export function TimelineBar({ date, events, locks }: { date: string; events: TimelineEvent[]; locks: TimelineLock[] }) {
  const [start, end] = dayWindow(date, events, locks);
  const segs = layout(events, locks, start, end);
  const ticks = hourTicks(start, end);
  const [hover, setHover] = useState<Segment | null>(null);

  return (
    <div>
      <div className="relative h-10 overflow-hidden rounded-md bg-slate-100" onMouseLeave={() => setHover(null)}>
        {segs.map((s, i) => (
          <div
            key={i}
            className={`absolute top-0 h-full ${COLOR[s.kind]} ${s.kind === "locked" ? "opacity-80" : ""}`}
            style={{ left: `${s.left}%`, width: `max(${s.width}%, 1px)` }}
            onMouseEnter={() => setHover(s)}
          />
        ))}
      </div>
      <div className="relative mt-1 h-4 text-[10px] text-slate-400">
        {ticks.map((t) => (
          <span key={t.pos} className="absolute -translate-x-1/2" style={{ left: `${t.pos}%` }}>
            {t.label}
          </span>
        ))}
      </div>
      <div className="mt-2 flex min-h-5 flex-wrap items-center justify-between gap-3 text-xs">
        <div className="flex flex-wrap gap-3 text-slate-500">
          {LEGEND.map(([k, l]) => (
            <span key={k} className="inline-flex items-center gap-1">
              <span className={`inline-block h-2.5 w-2.5 rounded-sm ${COLOR[k]}`} /> {l}
            </span>
          ))}
        </div>
        {hover && (
          <span className="text-slate-700">
            {time(new Date(hover.start).toISOString())}–{time(new Date(hover.end).toISOString())} · {hover.label} ·{" "}
            {minutes((hover.end - hover.start) / 60_000)}
          </span>
        )}
      </div>
    </div>
  );
}
