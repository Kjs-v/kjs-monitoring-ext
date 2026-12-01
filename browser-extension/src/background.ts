/**
 * Service worker. Talks only to the local Monitor agent through native messaging
 * (host "com.company.monitor"); it has no server URL or credentials.
 *
 * agent -> extension: {type:"status", tracking:boolean, connected:boolean, links?:boolean}
 * extension -> agent: {type:"events", events:[{domain,title,url?,started_at,ended_at}]}
 */
import { type ActiveTab, Tracker } from "./tracker.js";

const HOST = "com.company.monitor";
const FLUSH_ALARM = "flush";
const IDLE_SECONDS = 300;

const tracker = new Tracker();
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
    const m = msg as { type?: string; tracking?: boolean; connected?: boolean; links?: boolean };
    if (m?.type !== "status") return;
    agentConnected = m.connected !== false;
    tracker.setLinks(m.links === true);
    void refresh(m.tracking === true);
  });
  port.onDisconnect.addListener(() => {
    // Agent not installed / not running: stop recording; the alarm retries the connection.
    void chrome.runtime.lastError;
    port = null;
    agentConnected = false;
    tracker.setTracking(false, Date.now(), null);
  });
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
});

// Popup asks for the current status.
chrome.runtime.onMessage.addListener((msg: unknown, _sender, reply) => {
  if ((msg as { type?: string })?.type === "get-status") {
    reply({ connected: agentConnected, tracking: tracker.isTracking, links: tracker.recordsLinks });
  }
  return false;
});

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
