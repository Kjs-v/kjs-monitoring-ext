import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { session } from "./auth";

const T0 = Date.UTC(2026, 11, 1, 9, 0, 0);
/** Unsigned JWT with the given exp (seconds). */
const jwt = (expMs: number) => `x.${btoa(JSON.stringify({ exp: expMs / 1000, role: "owner" }))}.y`;

describe("session expiry", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
    vi.setSystemTime(T0);
  });
  afterEach(() => {
    session.clear();
    vi.useRealTimers();
  });

  it("get() after expiry returns null and notifies listeners", async () => {
    session.set(jwt(T0 + 60_000), "owner", "A");
    const l = vi.fn();
    const off = session.subscribe(l);
    expect(session.get()?.name).toBe("A");
    vi.setSystemTime(T0 + 61_000); // time passes without the timer running (e.g. laptop asleep)
    expect(session.get()).toBeNull();
    await Promise.resolve();
    expect(l).toHaveBeenCalled();
    off();
  });

  it("the timer signs out at the expiry time", () => {
    session.set(jwt(T0 + 60_000), "owner", "A");
    const l = vi.fn();
    const off = session.subscribe(l);
    vi.advanceTimersByTime(59_000);
    expect(l).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1_000);
    expect(l).toHaveBeenCalledOnce();
    expect(session.get()).toBeNull();
    off();
  });

  it("clear() stops the timer", () => {
    session.set(jwt(T0 + 60_000), "owner", "A");
    session.clear();
    const l = vi.fn();
    const off = session.subscribe(l);
    vi.advanceTimersByTime(120_000);
    expect(l).not.toHaveBeenCalled();
    off();
  });
});
