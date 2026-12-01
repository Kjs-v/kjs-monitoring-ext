import { describe, expect, it } from "vitest";
import type { TimelineEvent } from "../api";
import { toCsv } from "./csv";
import { addDays, ago, label, minutes, pct } from "./format";
import { dayWindow, hourTicks, layout } from "./timeline";

const ev = (s: string, e: string, extra: Partial<TimelineEvent> = {}): TimelineEvent => ({
  source: "app",
  started_at: s,
  ended_at: e,
  app_name: "code.exe",
  window_title: "x",
  domain: null,
  url: null,
  is_idle: false,
  category: "productive",
  ...extra,
});

describe("format", () => {
  it("minutes", () => {
    expect(minutes(0)).toBe("0m");
    expect(minutes(75)).toBe("1h 15m");
    expect(minutes(59.6)).toBe("1h 0m");
    expect(minutes(null)).toBe("–");
  });
  it("pct and label", () => {
    expect(pct(66.6)).toBe("67%");
    expect(pct(null)).toBe("–");
    expect(label("client_visit")).toBe("Client visit");
  });
  it("addDays crosses months", () => {
    expect(addDays("2026-11-30", 1)).toBe("2026-12-01");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
  });
  it("ago", () => {
    const now = Date.parse("2026-11-26T12:00:00Z");
    expect(ago("2026-11-26T11:59:30Z", now)).toBe("just now");
    expect(ago("2026-11-26T11:50:00Z", now)).toBe("10 min ago");
    expect(ago("2026-11-26T09:00:00Z", now)).toBe("3 h ago");
    expect(ago(null, now)).toBe("never");
  });
});

describe("timeline layout", () => {
  const start = Date.parse("2026-11-26T09:00:00Z");
  const end = Date.parse("2026-11-26T10:00:00Z");

  it("positions spans as percentages and clips to the window", () => {
    const segs = layout(
      [ev("2026-11-26T08:30:00Z", "2026-11-26T09:15:00Z"), ev("2026-11-26T09:30:00Z", "2026-11-26T09:45:00Z", { category: "unproductive" })],
      [],
      start,
      end,
    );
    expect(segs.map((s) => [s.kind, Math.round(s.left), Math.round(s.width)])).toEqual([
      ["productive", 0, 25],
      ["unproductive", 50, 25],
    ]);
  });

  it("idle wins over category, web spans skipped, locks included", () => {
    const segs = layout(
      [
        ev("2026-11-26T09:00:00Z", "2026-11-26T09:10:00Z", { is_idle: true }),
        ev("2026-11-26T09:00:00Z", "2026-11-26T09:10:00Z", { source: "web", domain: "a.com" }),
      ],
      [{ id: 1, closed_at: "2026-11-26T09:20:00Z", reopened_at: "2026-11-26T09:50:00Z", working_gap_min: 30, status: "locked" }],
      start,
      end,
    );
    expect(segs.map((s) => s.kind)).toEqual(["idle", "locked"]);
    expect(segs[1].label).toBe("Closed or idle 30 min");
  });

  it("window covers activity and ticks are hourly", () => {
    const [s, e] = dayWindow("2026-11-26", [], []);
    expect(new Date(s).getHours()).toBe(8);
    expect(new Date(e).getHours()).toBe(19);
    expect(hourTicks(s, e)).toHaveLength(10);
  });
});

describe("csv", () => {
  it("quotes, escapes and guards formulas", () => {
    const out = toCsv(["a", "b"], [["x,y", '=HYPERLINK("evil")'], [null, 3]]);
    expect(out).toBe('﻿a,b\r\n"x,y","\'=HYPERLINK(""evil"")"\r\n,3');
  });
});
