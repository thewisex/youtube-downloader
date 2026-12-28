const BUTTON_ID = "payloads-youtube-download-button";
let progressTimer = null;

function showProgress(button, data) {
  if (!data?.active) return false;
  button.textContent = `↓ Downloading: ${Number(data.progress || 0)}%`;
  button.style.background = "#2563eb";
  button.title = [data.title, data.items, data.speed].filter(Boolean).join("\n");
  return true;
}

function startProgressPolling(button, originalLabel) {
  clearInterval(progressTimer);
  progressTimer = setInterval(async () => {
    const data = await chrome.runtime.sendMessage({ type: "get-download-progress" });
    if (showProgress(button, data)) return;
    clearInterval(progressTimer);
    if (data?.status === "Completed") {
      button.textContent = "✓ Download completed";
      button.style.background = "#15803d";
      setTimeout(() => { button.textContent = originalLabel; button.style.background = "#e11d48"; }, 2500);
    } else {
      button.textContent = originalLabel;
      button.style.background = "#e11d48";
    }
  }, 1000);
}

function addButton() {
  if (document.getElementById(BUTTON_ID)) return;
  const button = document.createElement("button");
  button.id = BUTTON_ID;
  button.type = "button";
  button.textContent = "↓ Download with Payloads";
  Object.assign(button.style, {
    position: "fixed", right: "20px", bottom: "20px", zIndex: "2147483647",
    border: "0", borderRadius: "999px", padding: "11px 16px", cursor: "pointer",
    background: "#e11d48", color: "white", font: "600 14px Roboto, Arial, sans-serif",
    boxShadow: "0 3px 12px rgba(0,0,0,.35)"
  });
  button.addEventListener("click", async () => {
    const originalLabel = button.textContent;
    button.disabled = true;
    button.textContent = "Sending to Payloads…";
    const result = await chrome.runtime.sendMessage({ type: "enqueue-youtube-url", url: location.href });
    button.textContent = result?.ok ? "✓ Added to Payloads" : "Open Payloads and try again";
    button.style.background = result?.ok ? "#15803d" : "#b91c1c";
    if (result?.ok) {
      button.disabled = false;
      startProgressPolling(button, originalLabel);
    } else {
      setTimeout(() => {
        button.disabled = false;
        button.textContent = originalLabel;
        button.style.background = "#e11d48";
      }, 2500);
    }
  });
  document.documentElement.appendChild(button);
}

addButton();
