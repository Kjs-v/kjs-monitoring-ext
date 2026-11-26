const el = document.getElementById("status")!;
const dot = document.getElementById("dot")!;

chrome.runtime.sendMessage({ type: "get-status" }, (s?: { connected: boolean; tracking: boolean }) => {
  void chrome.runtime.lastError;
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
