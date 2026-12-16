/**
 * Pure send bookkeeping (no chrome.* calls) so it can be unit-tested.
 * Spans go to the agent as {type:"events", id, events}; the agent answers {type:"ack", id} once the service
 * accepted them. Until then the batch stays here and is put back for resending on disconnect or timeout
 * (the server drops duplicates).
 */
import type { WebEvent } from "./tracker.js";

export const MAX_EVENTS_PER_MESSAGE = 200;
export const MAX_MESSAGE_BYTES = 512 * 1024;

export interface EventsMessage {
  type: "events";
  id: string;
  events: WebEvent[];
}

// UTF-8 bytes, as the agent measures messages (its limit is 1 MB): a Hindi or Chinese character is 3 bytes but one
// JSON character, so counting characters let such batches through, and the agent dropped them on every resend.
const encoder = new TextEncoder();
const size = (v: unknown): number => encoder.encode(JSON.stringify(v)).length;

/**
 * One event small enough to go into a message of at most `maxBytes` (with `overhead` for the envelope);
 * title and url are cut further when needed, null when even that is not enough.
 */
export function fitEvent(e: WebEvent, maxBytes: number, overhead: number): WebEvent | null {
  const budget = maxBytes - overhead;
  if (size(e) <= budget) return e;
  const out: WebEvent = { ...e };
  if (out.url !== undefined) delete out.url;
  const rest = budget - size({ ...out, title: "" });
  if (rest < 0) return null;
  // JSON escaping can make a character up to 6 long: shrink until it fits.
  let n = Math.min(out.title.length, rest);
  while (n > 0 && size({ ...out, title: out.title.slice(0, n) }) > budget) n = Math.floor(n / 2);
  out.title = out.title.slice(0, n);
  return size(out) <= budget ? out : null;
}

/** Split into messages of at most `maxEvents` events and `maxBytes` bytes of JSON, order kept. */
export function chunk(
  events: WebEvent[],
  newId: () => string,
  maxEvents = MAX_EVENTS_PER_MESSAGE,
  maxBytes = MAX_MESSAGE_BYTES,
): EventsMessage[] {
  const out: EventsMessage[] = [];
  let cur: EventsMessage | null = null;
  let envelope = 0; // the message without events
  let curSize = 0;
  const start = (): EventsMessage => {
    const m: EventsMessage = { type: "events", id: newId(), events: [] };
    envelope = curSize = size(m);
    return m;
  };
  for (const raw of events) {
    if (cur && cur.events.length >= maxEvents) {
      out.push(cur);
      cur = null;
    }
    cur ??= start();
    let e = fitEvent(raw, maxBytes, envelope);
    if (e && cur.events.length > 0 && curSize + 1 + size(e) > maxBytes) {
      out.push(cur);
      cur = start();
      e = fitEvent(raw, maxBytes, envelope);
    }
    if (!e) {
      console.warn("monitor: web event too large to send, dropped", raw.domain);
      continue;
    }
    curSize += size(e) + (cur.events.length > 0 ? 1 : 0); // a comma between events
    cur.events.push(e);
  }
  if (cur && cur.events.length > 0) out.push(cur);
  return out;
}

let counter = 0;
const defaultId = (): string => `${Date.now().toString(36)}-${(counter++).toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

/** Sent batches waiting for their ack, oldest first. */
export class Outbox {
  private inflight = new Map<string, { events: WebEvent[]; sentAt: number }>();

  constructor(
    private readonly timeoutMs = 60_000,
    private readonly newId: () => string = defaultId,
    private readonly maxEvents = MAX_EVENTS_PER_MESSAGE,
    private readonly maxBytes = MAX_MESSAGE_BYTES,
  ) {}

  /** Batches waiting for an ack. */
  get size(): number {
    return this.inflight.size;
  }

  /** Split `events` into messages and keep each one until it is acked. Post every returned message. */
  send(events: WebEvent[], now: number): EventsMessage[] {
    const msgs = chunk(events, this.newId, this.maxEvents, this.maxBytes);
    for (const m of msgs) this.inflight.set(m.id, { events: m.events, sentAt: now });
    return msgs;
  }

  /** The agent confirmed the batch; false for an unknown (already requeued) id. */
  ack(id: string): boolean {
    return this.inflight.delete(id);
  }

  /** All waiting batches, removed, oldest first (the connection is gone: resend them). */
  takeAll(): WebEvent[] {
    const out = [...this.inflight.values()].flatMap((b) => b.events);
    this.inflight.clear();
    return out;
  }

  /** Batches not acked within the timeout, removed, oldest first. */
  takeExpired(now: number): WebEvent[] {
    const out: WebEvent[] = [];
    for (const [id, b] of this.inflight) {
      if (now - b.sentAt < this.timeoutMs) continue;
      out.push(...b.events);
      this.inflight.delete(id);
    }
    return out;
  }

  /** Copy of all waiting events, oldest first (kept across a service-worker restart). */
  peek(): WebEvent[] {
    return [...this.inflight.values()].flatMap((b) => b.events);
  }
}
