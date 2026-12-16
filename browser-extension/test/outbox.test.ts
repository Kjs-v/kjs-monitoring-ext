import { describe, expect, it, vi } from "vitest";
import { chunk, fitEvent, MAX_MESSAGE_BYTES, Outbox } from "../src/outbox.js";
import type { WebEvent } from "../src/tracker.js";

const ev = (i: number, title = "t"): WebEvent => ({
  domain: `s${i}.com`,
  title,
  started_at: new Date(i * 1000).toISOString(),
  ended_at: new Date(i * 1000 + 500).toISOString(),
});
const bytes = (v: unknown) => new TextEncoder().encode(JSON.stringify(v)).length;
const many = (n: number, title = "t") => Array.from({ length: n }, (_, i) => ev(i, title));
const ids = () => {
  let n = 0;
  return () => `id${n++}`;
};

describe("chunk", () => {
  it("at most 200 events per message, order kept, unique ids", () => {
    const msgs = chunk(many(450), ids());
    expect(msgs.map((m) => m.events.length)).toEqual([200, 200, 50]);
    expect(msgs.flatMap((m) => m.events)).toEqual(many(450));
    expect(new Set(msgs.map((m) => m.id)).size).toBe(3);
    expect(msgs[0]).toMatchObject({ type: "events", id: "id0" });
  });

  it("at most 512 KB of JSON per message", () => {
    const events = many(150, "x".repeat(2000)); // about 2.1 KB each, 300+ KB per 150
    const all = [...events, ...events, ...events];
    const msgs = chunk(all, ids());
    expect(msgs.length).toBeGreaterThan(2);
    for (const m of msgs) {
      expect(bytes(m)).toBeLessThanOrEqual(MAX_MESSAGE_BYTES);
      expect(m.events.length).toBeLessThanOrEqual(200);
    }
    expect(msgs.flatMap((m) => m.events)).toEqual(all);
  });

  it("exact size limit is respected with small limits", () => {
    const msgs = chunk(many(20), ids(), 200, 400);
    for (const m of msgs) expect(bytes(m)).toBeLessThanOrEqual(400);
    expect(msgs.flatMap((m) => m.events)).toHaveLength(20);
  });

  it("an event too large for one message is shortened, or dropped with a warning", () => {
    const big = { ...ev(1, "y".repeat(5000)), url: "https://a.com/" + "z".repeat(5000) };
    const [m] = chunk([big], ids(), 200, 1000);
    expect(bytes(m)).toBeLessThanOrEqual(1000);
    expect(m.events[0].domain).toBe("s1.com");
    expect(m.events[0].url).toBeUndefined();
    expect(m.events[0].title.length).toBeGreaterThan(0);

    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const huge = { ...ev(2), domain: "d".repeat(2000) };
    const msgs = chunk([ev(0), huge, ev(3)], ids(), 200, 1000);
    expect(msgs.flatMap((x) => x.events).map((e) => e.domain)).toEqual(["s0.com", "s3.com"]);
    expect(warn).toHaveBeenCalledOnce();
    warn.mockRestore();
  });

  it("fitEvent leaves small events alone and handles characters JSON escapes", () => {
    const e = ev(1);
    expect(fitEvent(e, 1000, 50)).toBe(e);
    const q = fitEvent(ev(1, '"'.repeat(1000)), 500, 50)!;
    expect(bytes(q)).toBeLessThanOrEqual(450);
  });

  it("non-English titles are measured in bytes, as the agent does", () => {
    const hindi = "नमस्ते दुनिया ".repeat(160).slice(0, 2000); // 3 bytes a character
    const all = many(400, hindi);
    const msgs = chunk(all, ids());
    for (const m of msgs) expect(bytes(m)).toBeLessThanOrEqual(MAX_MESSAGE_BYTES);
    expect(msgs.flatMap((m) => m.events)).toEqual(all);
    expect(msgs.length).toBeGreaterThan(2); // ~6 KB each: 200 in one message would be 1.2 MB, over the agent's limit
  });

  it("nothing to send: no message", () => {
    expect(chunk([], ids())).toEqual([]);
  });
});

describe("Outbox", () => {
  it("keeps batches until acked", () => {
    const o = new Outbox(60_000, ids(), 2);
    const msgs = o.send(many(5), 0);
    expect(msgs.map((m) => m.id)).toEqual(["id0", "id1", "id2"]);
    expect(o.size).toBe(3);
    expect(o.ack("id1")).toBe(true);
    expect(o.ack("id1")).toBe(false);
    expect(o.ack("nope")).toBe(false);
    expect(o.peek().map((e) => e.domain)).toEqual(["s0.com", "s1.com", "s4.com"]);
  });

  it("disconnect: everything not acked comes back, oldest first", () => {
    const o = new Outbox(60_000, ids(), 2);
    o.send(many(3), 0);
    o.send([ev(10)], 1000);
    o.ack("id0");
    expect(o.takeAll().map((e) => e.domain)).toEqual(["s2.com", "s10.com"]);
    expect(o.size).toBe(0);
  });

  it("timeout: only batches older than the timeout come back", () => {
    const o = new Outbox(60_000, ids());
    o.send([ev(1)], 0);
    o.send([ev(2)], 30_000);
    expect(o.takeExpired(30_000)).toEqual([]);
    expect(o.takeExpired(60_000).map((e) => e.domain)).toEqual(["s1.com"]);
    expect(o.size).toBe(1);
    o.ack("id0"); // late ack for a requeued batch: ignored
    expect(o.takeExpired(90_000).map((e) => e.domain)).toEqual(["s2.com"]);
    expect(o.size).toBe(0);
  });
});
