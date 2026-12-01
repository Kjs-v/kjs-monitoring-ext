const el = document.getElementById("status")!;
const dot = document.getElementById("dot")!;
const what = document.getElementById("what")!;

chrome.runtime.sendMessage({ type: "get-status" }, (s?: { connected: boolean; tracking: boolean; links: boolean; open?: boolean }) => {
  void chrome.runtime.lastError;
  const details = s?.links ? "website name, page title and page link" : "website name and page title";
  if (s?.open) what.textContent = `The ${details} of every open tab are recorded, and only during working time.`;
  else if (s?.links) what.textContent = `The ${details} are recorded, and only during working time.`;
  if (!s?.connected) {
    el.textContent = "Monitor agent not connected";
    dot.className = "dot off";
  } else if (s.tracking) {
    el.textContent = "Working time: website time is recorded";
    dot.className = "dot on";
  } else {
    el.textContent = "Not recording (break or off duty)";
    dot.className = "dot off";
  }
});
