/**
 * Service worker. Talks only to the local Monitor agent through native messaging
 * (host "com.company.monitor"); it has no server URL or credentials.
 *
 * agent -> extension: {type:"status", tracking:boolean, connected:boolean, links?:boolean, open?:boolean, open_sec?:number}
 * extension -> agent: {type:"events", events:[{domain,title,url?,started_at,ended_at}]}
 *                     {type:"open", items:[{item,app,domain,title,url?,sound_sec,started_at,ended_at}]}
 */
import { MAX_PER_MESSAGE, OpenTabs } from "./opentabs.js";
import { type ActiveTab, Tracker } from "./tracker.js";

const HOST = "com.company.monitor";
const FLUSH_ALARM = "flush";
const IDLE_SECONDS = 300;

const tracker = new Tracker();
const openTabs = new OpenTabs(navigator.userAgent.includes("Edg/") ? "msedge.exe" : "chrome.exe");
let openSec = 60;
let lastOpenSend = 0;
let scanTimer: ReturnType<typeof setTimeout> | undefined;
let port: chrome.runtime.Port | null = null;
let agentConnected = false;
let browserFocused = true;
let userIdle = false;

function connect(): void {
  if (port) return;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch {
    port = null;
    return;
  }
  port.onMessage.addListener((msg: unknown) => {
    const m = msg as { type?: string; tracking?: boolean; connected?: boolean; links?: boolean; open?: boolean; open_sec?: number };
    if (m?.type !== "status") return;
    agentConnected = m.connected !== false;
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
    tracker.setTracking(false, Date.now(), null);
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
  tracker.switchTo(await activeTab(), Date.now());
}

async function refresh(tracking: boolean): Promise<void> {
  tracker.setTracking(tracking, Date.now(), tracking ? await activeTab() : null);
}

function flush(): void {
  tracker.cut(Date.now());
  const events = tracker.take();
  if (events.length === 0) return;
  if (!port) {
    tracker.restore(events);
    connect();
    return;
  }
  try {
    port.postMessage({ type: "events", events });
  } catch {
    tracker.restore(events);
  }
}

chrome.tabs.onActivated.addListener(() => void update());
chrome.tabs.onUpdated.addListener((_id, info, tab) => {
  if (tab.active && (info.url !== undefined || info.title !== undefined || info.status === "complete")) void update();
});
chrome.windows.onFocusChanged.addListener((windowId) => {
  browserFocused = windowId !== chrome.windows.WINDOW_ID_NONE;
  void update();
});
chrome.idle.setDetectionInterval(IDLE_SECONDS);
chrome.idle.onStateChanged.addListener((state) => {
  userIdle = state !== "active";
  void update();
});

chrome.alarms.create(FLUSH_ALARM, { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name !== FLUSH_ALARM) return;
  connect();
  flush();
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
