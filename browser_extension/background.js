const ENDPOINT = "http://127.0.0.1:48292/enqueue";
const STATUS_ENDPOINT = "http://127.0.0.1:48292/status";

async function enqueue(url) {
  try {
    const response = await fetch(ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url })
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) {
      return { ok: false, error: result.error || "Payloads rejected this link." };
    }
    return { ok: true };
  } catch (_) {
    return { ok: false, error: "Could not reach Payloads. Open the downloader, then try again." };
  }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.type === "get-download-progress") {
    fetch(STATUS_ENDPOINT)
      .then((response) => response.json())
      .then((result) => sendResponse(result))
      .catch(() => sendResponse({ ok: false, error: "Payloads is not running." }));
    return true;
  }
  if (message.type !== "enqueue-youtube-url") return false;
  enqueue(message.url).then(sendResponse);
  return true;
});
