import { describe, expect, it } from "vitest";
import { OpenTabs } from "../src/opentabs.js";

const T0 = Date.UTC(2026, 11, 1, 5, 0, 0);
const sec = (s: number) => T0 + s * 1000;
const iso = (s: number) => new Date(sec(s)).toISOString();
const tab = (id: number, url: string, title = "t", audible = false) => ({ id, url, title, audible });
const A = tab(1, "https://a.com/x");

function on(): OpenTabs {
  const t = new OpenTabs("chrome.exe");
  t.setOn(true);
  return t;
}

describe("OpenTabs", () => {
  it("records nothing until switched on, and nothing after", () => {
    const t = new OpenTabs("chrome.exe");
    t.update([A], sec(0));
    t.update([A], sec(10));
    expect(t.take()).toEqual([]);
    t.setOn(true);
    t.update([A], sec(20));
    t.update([A], sec(30));
    t.setOn(false);
    t.update([A], sec(40));
    expect(t.take().map((i) => [i.started_at, i.ended_at])).toEqual([[iso(20), iso(30)]]);
    expect(t.openCount).toBe(0);
    expect(t.take()).toEqual([]);
  });

  it("keeps the start of an open tab and moves its end", () => {
    const t = on();
    t.update([A], sec(0));
    t.update([A], sec(30));
    expect(t.take()[0]).toMatchObject({ item: "1", app: "chrome.exe", domain: "a.com", started_at: iso(0), ended_at: iso(30) });
    t.update([A], sec(60));
    expect(t.take()[0]).toMatchObject({ started_at: iso(0), ended_at: iso(60) });
  });

  it("does not lose a tab opened and closed between two uploads", () => {
    const t = on();
    t.update([], sec(0));
    t.update([A], sec(1));
    t.update([], sec(3));
    expect(t.take().map((i) => [i.started_at, i.ended_at])).toEqual([[iso(1), iso(3)]]);
    expect(t.take()).toEqual([]);
  });

  it("the same page in two tabs is two items, another page in one tab too", () => {
    const t = on();
    t.update([A, { ...A, id: 2 }], sec(0));
    t.update([tab(1, "https://b.com"), { ...A, id: 2 }], sec(10));
    t.update([tab(1, "https://b.com"), { ...A, id: 2 }], sec(20));
    expect(t.take().map((i) => [i.item, i.domain]).sort()).toEqual([["1", "a.com"], ["1", "b.com"], ["2", "a.com"]]);
  });

  it("counts sound only while it plays", () => {
    const t = on();
    t.update([tab(1, "https://a.com", "t", true)], sec(0));
    t.update([tab(1, "https://a.com", "t", true)], sec(10));
    t.update([tab(1, "https://a.com", "t", false)], sec(25));
    t.update([tab(1, "https://a.com", "t", false)], sec(60));
    expect(t.take()[0].sound_sec).toBe(25);
    t.update([tab(1, "https://a.com", "t", true)], sec(65));
    t.update([], sec(70));
    expect(t.take()[0].sound_sec).toBe(30);
  });

  it("pages that are no websites: title only, never the address", () => {
    const t = on();
    const tabs = ["chrome://settings/x", "edge://newtab", "file:///C:/Users/me/report.pdf", "chrome-extension://a/b", "about:blank"].map((u, i) => tab(i, u, `T${i}`));
    t.setLinks(true);
    t.update(tabs, sec(0));
    t.update(tabs, sec(10));
    const got = t.take();
    expect(got.map((i) => [i.domain, i.title, i.url])).toEqual([
      ["(browser page)", "T0", undefined], ["(browser page)", "T1", undefined], ["(local file)", "T2", undefined],
      ["(browser page)", "T3", undefined], ["(browser page)", "T4", undefined],
    ]);
    expect(JSON.stringify(got)).not.toContain("Users");
  });

  it("never incognito, and nothing without an address", () => {
    const t = on();
    const tabs = [tab(1, ""), tab(2, "x"), { ...A, incognito: true }, { url: "https://a.com" }, { id: 9 }];
    t.update(tabs, sec(0));
    t.update(tabs, sec(10));
    expect(t.take()).toEqual([]);
  });

  it("links only when switched on, without query; switching off drops unsent ones", () => {
    const t = on();
    const p = tab(1, "https://u:p@a.com/x?token=s#f");
    t.update([p], sec(0));
    t.update([p], sec(5));
    expect(t.take()[0].url).toBeUndefined();
    t.setLinks(true);
    t.update([p], sec(10));
    t.update([p], sec(15));
    const got = t.take();
    expect(got.map((i) => i.url).filter(Boolean)).toEqual(["https://a.com/x"]);
    t.giveBack(got);
    t.setLinks(false);
    t.giveBack([]);
    expect(t.take().every((i) => i.url === undefined)).toBe(true);
  });

  it("sleep or a clock set back ends everything at the last look", () => {
    for (const later of [10_000, -10_000]) {
      const t = on();
      t.update([A], sec(0));
      t.update([A], sec(10));
      t.update([A], sec(later));
      t.update([A], sec(later + 5));
      const got = t.take().map((i) => [i.started_at, i.ended_at]);
      expect(got).toContainEqual([iso(0), iso(10)]);
      expect(got).toContainEqual([iso(later), iso(later + 5)]);
      expect(got).toHaveLength(2);
    }
  });

  it("a title that changes all the time never becomes thousands of items", () => {
    const t = on();
    const got: ReturnType<typeof t.take> = [];
    for (let i = 0; i < 500; i++) {
      t.update([tab(1, "https://a.com", `${i} left`), tab(2, "https://b.com", "calm")], sec(i));
      if (i % 60 === 59 || i === 499) got.push(...t.take()); // uploads in between must not start the limit again
    }
    expect(new Set(got.map((i) => `${i.item} ${i.title} ${i.started_at}`)).size).toBeLessThanOrEqual(32); // 30 titles, one "(changing title)", the calm tab
    expect(got.some((i) => i.item === "1" && i.ended_at === iso(499))).toBe(true);
    expect(got.filter((i) => i.item === "2").at(-1)).toMatchObject({ started_at: iso(0), ended_at: iso(499) });
  });

  it("beyond the limit no wrong title or page is recorded", () => {
    const t = on();
    t.setLinks(true);
    for (let i = 0; i < 40; i++) t.update([tab(1, "https://a.com/timer", `${i}`)], sec(i));
    t.update([tab(1, "https://a.com/report", "Report")], sec(50));
    t.update([tab(1, "https://a.com/timer", "99")], sec(60));
    t.update([tab(1, "https://a.com/timer", "100")], sec(70));
    const got = t.take().sort((a, b) => a.started_at.localeCompare(b.started_at));
    expect(got.at(-1)).toMatchObject({ title: "(changing title)", url: "https://a.com/timer", started_at: iso(60), ended_at: iso(70) });
    expect(got.find((i) => i.title === "Report")).toMatchObject({ started_at: iso(50), ended_at: iso(60) });
  });

  it("two titles in turn use up nothing", () => {
    const t = on();
    for (let i = 0; i < 500; i++) t.update([tab(1, "https://a.com/x", i % 2 ? "A" : "B")], sec(i));
    t.update([tab(1, "https://a.com/x", "C")], sec(501));
    t.update([tab(1, "https://a.com/x", "C")], sec(505));
    expect(t.take().some((i) => i.title === "C")).toBe(true);
  });

  it("reading 200 different pages of one site is never hidden by that limit", () => {
    const t = on();
    for (let i = 0; i < 200; i++) t.update([tab(1, `https://a.com/p${i}`, `page ${i}`)], sec(i));
    expect(new Set(t.take().map((i) => i.title)).size).toBeGreaterThanOrEqual(199);
  });

  it("going to another site is never hidden by that limit", () => {
    const t = on();
    for (let i = 0; i < 100; i++) t.update([tab(1, "https://a.com", `${i}`)], sec(i));
    t.update([tab(1, "https://bank.com", "b")], sec(101));
    t.update([tab(1, "https://bank.com", "b")], sec(105));
    expect(t.take().some((i) => i.domain === "bank.com")).toBe(true);
  });

  it("odd titles are kept, long ones cut, never through an emoji", () => {
    for (const title of ["", "  ", "a|b%\"'\n\t", "²٣", "🙂".repeat(900)]) {
      const t = on();
      t.update([tab(1, "https://a.com", title)], sec(0));
      t.update([tab(1, "https://a.com", title)], sec(5));
      const got = t.take()[0].title;
      expect([...got].length).toBeLessThanOrEqual(500);
      expect(got.isWellFormed()).toBe(true);
      expect(title.startsWith(got)).toBe(true);
    }
  });

  it("what could not be sent is handed out again, bounded", () => {
    const t = on();
    t.update([A], sec(0));
    t.update([], sec(5));
    const got = t.take();
    t.giveBack(got);
    expect(t.take()).toEqual(got);
    t.giveBack(Array.from({ length: 9000 }, (_, i) => ({ ...got[0], item: `${i}` })));
    const left = t.take();
    expect([left.length, left[left.length - 1].item]).toEqual([2000, "8999"]);
  });
});
