const button = document.getElementById("download");
const page = document.getElementById("page");
const status = document.getElementById("status");
let youtubeUrl = "";

function renderProgress(data) {
  const area = document.getElementById("progress-area");
  if (!data?.active && data?.status !== "Completed") {
    area.style.display = "none";
    return;
  }
  area.style.display = "block";
  document.getElementById("progress-title").textContent = data.title || data.status || "Preparing…";
  document.getElementById("progress").value = Number(data.progress || 0);
  document.getElementById("progress-meta").textContent = [
    `${Number(data.progress || 0)}%`, data.items, data.speed, data.status
  ].filter(Boolean).join(" · ");
}

async function refreshProgress() {
  const result = await chrome.runtime.sendMessage({ type: "get-download-progress" });
  if (result?.ok) renderProgress(result);
}

function setStatus(message, type = "") {
  status.textContent = message;
  status.className = type;
}

function isYouTubeUrl(value) {
  try {
    const host = new URL(value).hostname.toLowerCase();
    return ["youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"].includes(host);
  } catch (_) {
    return false;
  }
}

async function getCurrentTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  youtubeUrl = tab?.url || "";
  if (!isYouTubeUrl(youtubeUrl)) {
    page.textContent = "Open a YouTube video or playlist first.";
    return;
  }
  const kind = new URL(youtubeUrl).searchParams.has("list") ? "playlist" : "video";
  page.textContent = `Ready to download this YouTube ${kind}.`;
  button.disabled = false;
}

button.addEventListener("click", async () => {
  button.disabled = true;
  setStatus("Sending link to Payloads…");
  try {
    const result = await chrome.runtime.sendMessage({ type: "enqueue-youtube-url", url: youtubeUrl });
    if (!result?.ok) throw new Error(result?.error || "The downloader rejected this link.");
    setStatus("Added to the Payloads download queue.", "ok");
    refreshProgress();
  } catch (error) {
    setStatus("Could not reach Payloads. Open the downloader, then try again.", "error");
    button.disabled = false;
  }
});

getCurrentTab().catch(() => {
  page.textContent = "Could not read the current tab.";
});
refreshProgress();
setInterval(refreshProgress, 1000);
