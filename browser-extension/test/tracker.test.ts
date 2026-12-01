import { describe, expect, it } from "vitest";
import { domainOf, linkOf, Tracker } from "../src/tracker.js";

const T0 = Date.UTC(2026, 10, 26, 5, 0, 0);
const sec = (s: number) => T0 + s * 1000;
const tab = (url: string, title = "t") => ({ url, title });

describe("domainOf", () => {
  it("keeps only the host, without www", () => {
    expect(domainOf("https://www.YouTube.com/watch?v=secret")).toBe("youtube.com");
    expect(domainOf("http://intranet.local:8080/x")).toBe("intranet.local");
    expect(domainOf("https://192.168.1.5/admin")).toBe("192.168.1.5");
  });
  it("ignores browser-internal and invalid URLs", () => {
    for (const u of ["chrome://settings", "edge://newtab", "file:///C:/x.pdf", "chrome-extension://abc/p.html", "about:blank", "", "nonsense"])
      expect(domainOf(u)).toBeNull();
    expect(domainOf(undefined)).toBeNull();
  });
});

describe("linkOf", () => {
  it("drops login, query and fragment", () => {
    expect(linkOf("https://user:pw@www.a.com:8443/x/y?token=secret#frag")).toBe("https://www.a.com:8443/x/y");
    expect(linkOf("chrome://settings")).toBeNull();
    expect(linkOf("https://a.com/" + "x".repeat(3000))!.length).toBe(1000);
  });
});

describe("links", () => {
  it("off by default; on: a new page is a new span; off again drops unsent links", () => {
    const t = new Tracker();
    t.setTracking(true, sec(0), tab("https://a.com/one"));
    t.switchTo(tab("https://a.com/two"), sec(10));
    t.switchTo(null, sec(20));
    expect(t.take().map((e) => e.url)).toEqual([undefined]);
    t.setLinks(true);
    t.switchTo(tab("https://a.com/one?q=1"), sec(30));
    t.switchTo(tab("https://a.com/one?q=2"), sec(35)); // same page
    t.switchTo(tab("https://a.com/two"), sec(40));
    t.switchTo(null, sec(50));
    const ev = t.take();
    expect(ev.map((e) => e.url)).toEqual(["https://a.com/one", "https://a.com/two"]);
    t.restore(ev);
    t.setLinks(false);
    expect(t.take().every((e) => !("url" in e))).toBe(true);
  });
});

describe("Tracker", () => {
  it("records nothing until tracking is on", () => {
    const t = new Tracker();
    t.switchTo(tab("https://a.com"), sec(0));
    t.switchTo(tab("https://b.com"), sec(60));
    expect(t.take()).toEqual([]);
  });

  it("closes a span when the tab, domain or title changes", () => {
    const t = new Tracker();
    t.setTracking(true, sec(0), tab("https://github.com/x", "PR"));
    t.switchTo(tab("https://github.com/x", "PR"), sec(5)); // same: no new span
    t.switchTo(tab("https://mail.google.com", "Inbox"), sec(30));
    t.switchTo(null, sec(45)); // browser lost focus
    const ev = t.take();
    expect(ev).toEqual([
      { domain: "github.com", title: "PR", started_at: new Date(sec(0)).toISOString(), ended_at: new Date(sec(30)).toISOString() },
      { domain: "mail.google.com", title: "Inbox", started_at: new Date(sec(30)).toISOString(), ended_at: new Date(sec(45)).toISOString() },
    ]);
  });

  it("drops spans shorter than a second and internal pages", () => {
    const t = new Tracker();
    t.setTracking(true, sec(0), tab("https://a.com"));
    t.switchTo(tab("https://b.com"), sec(0.5));
    t.switchTo(tab("chrome://settings"), sec(10));
    t.switchTo(tab("https://c.com"), sec(20));
    t.switchTo(null, sec(30));
    expect(t.take().map((e) => e.domain)).toEqual(["b.com", "c.com"]);
  });

  it("stops and discards the open span when tracking turns off (break)", () => {
    const t = new Tracker();
    t.setTracking(true, sec(0), tab("https://a.com"));
    t.setTracking(false, sec(60), null);
    t.switchTo(tab("https://b.com"), sec(70));
    t.switchTo(null, sec(200));
    const ev = t.take();
    expect(ev.map((e) => [e.domain, e.ended_at])).toEqual([["a.com", new Date(sec(60)).toISOString()]]);
  });

  it("cut() splits a long span for periodic sending", () => {
    const t = new Tracker();
    t.setTracking(true, sec(0), tab("https://docs.com"));
    t.cut(sec(30));
    expect(t.take()).toHaveLength(1);
    t.switchTo(null, sec(50));
    expect(t.take()[0].started_at).toBe(new Date(sec(30)).toISOString());
  });

  it("restore() puts failed sends back first and keeps the buffer bounded", () => {
    const t = new Tracker(1000, 3);
    t.setTracking(true, sec(0), tab("https://a.com"));
    t.switchTo(tab("https://b.com"), sec(10));
    const failed = t.take();
    t.switchTo(tab("https://c.com"), sec(20));
    t.restore(failed);
    expect(t.take().map((e) => e.domain)).toEqual(["a.com", "b.com"]);
    for (let i = 0; i < 10; i++) t.switchTo(tab(`https://s${i}.com`), sec(30 + i * 10));
    expect(t.pending).toBe(3);
  });

  it("truncates very long titles", () => {
    const t = new Tracker();
    t.setTracking(true, sec(0), tab("https://a.com", "x".repeat(5000)));
    t.switchTo(null, sec(10));
    expect(t.take()[0].title).toHaveLength(2000);
  });
});
