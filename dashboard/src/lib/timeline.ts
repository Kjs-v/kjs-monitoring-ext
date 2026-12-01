import type { TimelineEvent, TimelineLock } from "../api";

export type SegmentKind = "productive" | "neutral" | "unproductive" | "idle" | "locked";

export interface Segment {
  kind: SegmentKind;
  /** percent of the window */
  left: number;
  width: number;
  start: number;
  end: number;
  label: string;
}

/**
 * Lays out app spans and lock gaps on a [start, end] window as percentages.
 * Web spans are skipped (the browser app span already covers that time); idle wins over category.
 */
export function layout(events: TimelineEvent[], locks: TimelineLock[], start: number, end: number): Segment[] {
  const span = end - start;
  if (span <= 0) return [];
  const out: Segment[] = [];
  const push = (kind: SegmentKind, s: number, e: number, lbl: string) => {
    const a = Math.max(s, start);
    const b = Math.min(e, end);
    if (b <= a) return;
    out.push({ kind, left: ((a - start) / span) * 100, width: ((b - a) / span) * 100, start: a, end: b, label: lbl });
  };
  for (const ev of events) {
    if (ev.source !== "app") continue;
    const kind: SegmentKind = ev.is_idle ? "idle" : (ev.category ?? "neutral");
    push(kind, Date.parse(ev.started_at), Date.parse(ev.ended_at), ev.is_idle ? "Idle" : (ev.app_name ?? "unknown"));
  }
  for (const l of locks) {
    const [from, to] = [Date.parse(l.closed_at), Date.parse(l.reopened_at)];
    push("locked", from, to, `Closed or idle ${Math.round((to - from) / 60_000)} min`); // off duty too: not only working minutes
  }
  return out.sort((a, b) => a.start - b.start);
}

/** Visible window: first/last activity padded by 15 min, at least 08:00–19:00 of that day (local time). */
export function dayWindow(date: string, events: TimelineEvent[], locks: TimelineLock[]): [number, number] {
  const [y, m, d] = date.split("-").map(Number);
  let start = new Date(y, m - 1, d, 8).getTime();
  let end = new Date(y, m - 1, d, 19).getTime();
  const times = [
    ...events.flatMap((e) => [Date.parse(e.started_at), Date.parse(e.ended_at)]),
    ...locks.flatMap((l) => [Date.parse(l.closed_at), Date.parse(l.reopened_at)]),
  ];
  if (times.length) {
    start = Math.min(start, Math.min(...times) - 15 * 60_000);
    end = Math.max(end, Math.max(...times) + 15 * 60_000);
  }
  const dayStart = new Date(y, m - 1, d).getTime();
  return [Math.max(start, dayStart), Math.min(end, dayStart + 86_400_000)];
}

/** Hour tick marks inside the window. */
export function hourTicks(start: number, end: number): { pos: number; label: string }[] {
  const ticks = [];
  const first = new Date(start);
  first.setMinutes(0, 0, 0);
  for (let t = first.getTime() + 3600_000; t < end; t += 3600_000) {
    ticks.push({ pos: ((t - start) / (end - start)) * 100, label: String(new Date(t).getHours()).padStart(2, "0") });
  }
  return ticks;
}
