import { describe, expect, it } from "vitest";
import type { OpenItem, TimelineEvent } from "../api";
import { groupItems, unionMs } from "./openitems";

const at = (m: number) => new Date(Date.UTC(2026, 11, 1, 5, m)).toISOString();
const tab = (domain: string | null, from: number, to: number, extra: Partial<OpenItem> = {}): OpenItem => ({
  kind: "tab", app_name: "chrome.exe", title: "t", domain, url: null, system: false, sound_sec: 0, started_at: at(from), ended_at: at(to), ...extra,
});
const used = (source: "app" | "web", name: string, from: number, to: number, is_idle = false): TimelineEvent => ({
  source, started_at: at(from), ended_at: at(to), app_name: source === "app" ? name : null, window_title: null,
  domain: source === "web" ? name : null, url: null, is_idle, category: null,
});
const min = (ms: number) => ms / 60_000;

describe("unionMs", () => {
  it("counts overlaps once", () => {
    expect(unionMs([])).toBe(0);
    expect(unionMs([[0, 10], [5, 15], [20, 30], [21, 22]])).toBe(25);
    expect(unionMs([[20, 30], [0, 10]])).toBe(20);
  });
});

describe("groupItems", () => {
  it("20 tabs of one site for an hour are one hour open, not 20", () => {
    const [g] = groupItems(Array.from({ length: 20 }, () => tab("a.com", 0, 60)), []);
    expect([min(g.openMs), g.titles.length, g.usedMs]).toEqual([60, 20, 0]);
  });

  it("used comes only from the timeline, without idle time, and never mixes sites with programs", () => {
    const items = [tab("a.com", 0, 60), { ...tab(null, 0, 60), kind: "window" as const, app_name: "Excel.exe" }];
    const events = [used("web", "a.com", 0, 5), used("web", "A.com", 10, 12), used("app", "excel.exe", 0, 7), used("app", "excel.exe", 20, 40, true), used("app", "a.com", 0, 50)];
    const g = Object.fromEntries(groupItems(items, events).map((x) => [x.name, min(x.usedMs!)]));
    expect(g).toEqual({ "a.com": 7, "Excel.exe": 7 });
  });

  it("longest open first, first and last time, sound added up", () => {
    const g = groupItems([tab("b.com", 0, 5), tab("a.com", 10, 20, { sound_sec: 30 }), tab("a.com", 40, 50, { sound_sec: 15 })], []);
    expect(g.map((x) => x.name)).toEqual(["a.com", "b.com"]);
    expect([new Date(g[0].first).toISOString(), new Date(g[0].last).toISOString(), g[0].soundSec]).toEqual([at(10), at(50), 45]);
  });

  it("nothing, and missing names", () => {
    expect(groupItems([], [used("app", "x", 0, 1)])).toEqual([]);
    expect(groupItems([tab(null, 0, 1)], []).map((x) => x.name)).toEqual(["unknown"]);
  });

  it("for a local file or a page of the browser used is not known, never 0", () => {
    for (const d of ["(local file)", "(browser page)"]) expect(groupItems([tab(d, 0, 180)], [])[0].usedMs).toBeNull();
  });
});
