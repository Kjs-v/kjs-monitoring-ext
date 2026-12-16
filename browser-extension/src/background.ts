/**
 * Service worker. Talks only to the local Monitor agent through native messaging
 * (host "com.company.monitor"); it has no server URL or credentials.
 *
 * agent -> extension: {type:"status", tracking:boolean, connected:boolean, links?:boolean, open?:boolean, open_sec?:number, idle_sec?:number}
 *                     {type:"ack", id} once the service accepted the events message with that id
 * extension -> agent: {type:"events", id, events:[{domain,title,url?,started_at,ended_at}]} (see outbox.ts)
 *                     {type:"open", items:[{item,app,domain,title,url?,sound_sec,started_at,ended_at}]}
 */
import { MAX_PER_MESSAGE, OpenTabs } from "./opentabs.js";
import { Outbox } from "./outbox.js";
import { type ActiveTab, Tracker, type WebEvent } from "./tracker.js";

const HOST = "com.company.monitor";
const FLUSH_ALARM = "flush";
const FLUSH_MINUTES = 0.5;
const SAVED_KEY = "unsent";

const tracker = new Tracker();
/** Batches not acked within two alarm periods are sent again. */
const outbox = new Outbox(2 * FLUSH_MINUTES * 60_000, () => crypto.randomUUID());
const openTabs = new OpenTabs(navigator.userAgent.includes("Edg/") ? "msedge.exe" : "chrome.exe");
let openSec = 60;
let lastOpenSend = 0;
let scanTimer: ReturnType<typeof setTimeout> | undefined;
let port: chrome.runtime.Port | null = null;
let agentConnected = false;
let browserFocused = true;
let userIdle = false;
/** tracking.idle_threshold_min from the agent, in seconds (Chrome's minimum is 15). */
let idleSec = 300;
/** Bumped by every tracking change and tab update: an async refresh/update that is out of date after its await gives up. */
let statusSeq = 0;
/** Bumped by focus/idle events: the startup query does not overwrite a newer event. */
let stateSeq = 0;
/** Unsent spans of the previous service worker were read back (saving before that would erase them). */
let restored = false;

function connect(): void {
  if (port) return;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch {
    port = null;
    return;
  }
  port.onMessage.addListener((msg: unknown) => {
    const m = msg as {
      type?: string;
      id?: string;
      tracking?: boolean;
      connected?: boolean;
      links?: boolean;
      open?: boolean;
      open_sec?: number;
      idle_sec?: number;
    };
    if (m?.type === "ack") {
      if (typeof m.id === "string" && outbox.ack(m.id)) save();
      return;
    }
    if (m?.type !== "status") return;
    agentConnected = m.connected !== false;
    if (typeof m.idle_sec === "number" && m.idle_sec > 0) setIdleSeconds(m.idle_sec);
    tracker.setLinks(m.links === true);
    openTabs.setLinks(m.links === true);
    if (typeof m.open_sec === "number" && m.open_sec > 0) openSec = m.open_sec;
    setOpen(m.open === true);
    void refresh(m.tracking === true);
  });
  port.onDisconnect.addListener(() => {
    // Agent not installed / not running: stop recording; the alarm retries the connection.
    void chrome.runtime.lastError;
    port = null;
    agentConnected = false;
    stopTracking();
    tracker.restore(outbox.takeAll()); // not acked: sent again once the agent is back
    save();
    openTabs.setOn(false); // what was open so far is sent once the agent is back
  });
}

function setOpen(on: boolean): void {
  const was = openTabs.recording;
  openTabs.setOn(on);
  if (on) void scan();
  else if (was) sendOpen();
}

/** All tabs of all windows; incognito ones are never included. */
async function scan(): Promise<void> {
  if (!openTabs.recording) return;
  const tabs = await chrome.tabs.query({});
  openTabs.update(tabs, Date.now());
}

/** Several events arrive for one page load: look once, shortly after. */
function scanSoon(): void {
  if (!openTabs.recording || scanTimer !== undefined) return;
  scanTimer = setTimeout(() => {
    scanTimer = undefined;
    void scan();
  }, 250);
}

function sendOpen(): void {
  if (!port || !agentConnected) return; // sent once the agent is back
  lastOpenSend = Date.now();
  const items = openTabs.take();
  for (let i = 0; i < items.length; i += MAX_PER_MESSAGE) {
    try {
      port.postMessage({ type: "open", items: items.slice(i, i + MAX_PER_MESSAGE) });
    } catch {
      openTabs.giveBack(items.slice(i));
      return;
    }
  }
}

async function activeTab(): Promise<ActiveTab | null> {
  if (!browserFocused || userIdle) return null;
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab || tab.incognito) return null;
  return { url: tab.url, title: tab.title };
}

async function update(): Promise<void> {
  if (!tracker.isTracking) return;
  const seq = ++statusSeq;
  const tab = await activeTab();
  if (seq !== statusSeq || !tracker.isTracking) return; // a newer update/refresh won
  tracker.switchTo(tab, Date.now());
  save();
}

/** Off happens at once; on looks up the active tab first, unless a newer status arrived meanwhile. */
async function refresh(tracking: boolean): Promise<void> {
  if (!tracking) {
    stopTracking();
    save();
    return;
  }
  const seq = ++statusSeq;
  const tab = await activeTab();
  if (seq !== statusSeq) return;
  tracker.setTracking(true, Date.now(), tab);
  save();
}

function stopTracking(): void {
  statusSeq++;
  tracker.setTracking(false, Date.now(), null);
}

function setIdleSeconds(sec: number): void {
  const v = Math.max(15, Math.round(sec));
  if (v === idleSec) return;
  idleSec = v;
  chrome.idle.setDetectionInterval(v);
  void syncState();
}

/** Real focus and idle state (the worker may start while the browser is in the background or the user away). */
async function syncState(): Promise<void> {
  const seq = stateSeq;
  const [state, win] = await Promise.all([
    chrome.idle.queryState(idleSec).catch(() => "active" as const),
    chrome.windows.getLastFocused().catch(() => null), // no window open
  ]);
  if (seq !== stateSeq) return; // an event already told us
  userIdle = state !== "active";
  browserFocused = win?.focused === true;
  await update();
}

/** Unsent spans survive a service-worker restart (session storage: memory only, cleared with the browser). */
function save(): void {
  if (!restored) return;
  const events: WebEvent[] = [...outbox.peek(), ...tracker.peek()];
  void chrome.storage.session.set({ [SAVED_KEY]: events }).catch(() => {});
}

async function restoreSaved(): Promise<void> {
  try {
    const got = await chrome.storage.session.get(SAVED_KEY);
    const events = got[SAVED_KEY];
    if (Array.isArray(events)) tracker.restore(events as WebEvent[]);
  } catch {
    // nothing saved / storage unavailable
  }
  restored = true;
  save();
}

function flush(): void {
  const now = Date.now();
  tracker.cut(now);
  tracker.restore(outbox.takeExpired(now)); // no ack in time: send again
  const events = tracker.take();
  if (events.length === 0) {
    save();
    return;
  }
  if (!port) {
    tracker.restore(events);
    save();
    connect();
    return;
  }
  // postMessage rarely throws when the agent died: the ack (or its absence) decides, not this catch.
  for (const msg of outbox.send(events, now)) {
    try {
      port.postMessage(msg);
    } catch {
      tracker.restore(outbox.takeAll());
      break;
    }
  }
  save();
}

chrome.tabs.onActivated.addListener(() => void update());
chrome.tabs.onUpdated.addListener((_id, info, tab) => {
  if (tab.active && (info.url !== undefined || info.title !== undefined || info.status === "complete")) void update();
});
chrome.windows.onFocusChanged.addListener((windowId) => {
  stateSeq++;
  browserFocused = windowId !== chrome.windows.WINDOW_ID_NONE;
  void update();
});
chrome.idle.setDetectionInterval(idleSec);
chrome.idle.onStateChanged.addListener((state) => {
  stateSeq++;
  userIdle = state !== "active";
  void update();
});

chrome.alarms.create(FLUSH_ALARM, { periodInMinutes: FLUSH_MINUTES });
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name !== FLUSH_ALARM) return;
  connect();
  flush(); // cut() also touches the tracker, and closes the span at the last tick after a sleep
  if (tracker.isTracking && !tracker.isOpen) void update(); // continue on the current tab after a sleep
  void scan().then(() => {
    const now = Date.now();
    // the alarm comes every 30 s: half a period early is better than a whole one late
    if (now < lastOpenSend || now - lastOpenSend >= (openSec - 15) * 1000) sendOpen();
  });
});

chrome.tabs.onCreated.addListener(scanSoon);
chrome.tabs.onRemoved.addListener(scanSoon);
chrome.tabs.onReplaced.addListener(scanSoon);
chrome.tabs.onUpdated.addListener((_id, info) => {
  if (info.url !== undefined || info.title !== undefined || info.audible !== undefined) scanSoon();
});

// Popup asks for the current status.
chrome.runtime.onMessage.addListener((msg: unknown, _sender, reply) => {
  if ((msg as { type?: string })?.type === "get-status") {
    reply({ connected: agentConnected, tracking: tracker.isTracking, links: tracker.recordsLinks, open: openTabs.recording });
  }
  return false;
});

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
void restoreSaved();
void syncState();
