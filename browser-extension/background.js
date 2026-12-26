// ActionLens Chrome Extension — Background Service Worker (Manifest V3)
// Privacy guarantee: NEVER monitors browsing, NEVER reads pages in the background,
// and NEVER stores or contains any API keys. Sends content ONLY on explicit user click.

const API_BASE = "http://127.0.0.1:8000";
const MENU_ID = "actionlens-analyze-selection";

function detectSourceTypeFromUrl(url) {
  const low = String(url || "").toLowerCase();
  if (low.includes("mail.google.com")) return "email";
  if (low.includes("web.whatsapp.com")) return "whatsapp";
  if (low.startsWith("http://") || low.startsWith("https://")) return "web";
  return "text";
}

async function openOrFocusActionLensTab(targetUrl) {
  // Reuse an existing ActionLens tab if present so we avoid duplicate tabs
  // while explicitly activating the tab and focusing its window.
  try {
    const existingTabs = await chrome.tabs.query({ url: `${API_BASE}/*` });
    if (existingTabs && existingTabs.length > 0) {
      const targetTab = existingTabs[0];
      await chrome.tabs.update(targetTab.id, { url: targetUrl, active: true });
      if (targetTab.windowId !== undefined) {
        await chrome.windows.update(targetTab.windowId, { focused: true });
      }
      return targetTab;
    }
  } catch (err) {
    console.warn("ActionLens tab query fallback:", err);
  }

  const created = await chrome.tabs.create({ url: targetUrl, active: true });
  if (created && created.windowId !== undefined) {
    try {
      await chrome.windows.update(created.windowId, { focused: true });
    } catch {
      // Ignore if window focus is already active
    }
  }
  return created;
}

async function sendToActionLens({ text, title, sourceType, sourceUrl }) {
  const cleanText = String(text || "").trim();
  if (!cleanText) {
    throw new Error("No readable text was found to analyze.");
  }

  let resp;
  try {
    resp = await fetch(`${API_BASE}/api/desktop/import/text`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text: cleanText,
        title: String(title || "").trim().slice(0, 160),
        source_type: sourceType || detectSourceTypeFromUrl(sourceUrl),
        source_url: sourceUrl || null,
      }),
    });
  } catch {
    throw new Error("ActionLens backend is not running on http://127.0.0.1:8000. Start it first and retry.");
  }

  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }

  if (!resp.ok) {
    throw new Error((data && data.detail) || `Failed to send content (HTTP ${resp.status}).`);
  }

  await chrome.action.setBadgeText({ text: "" });
  const targetUrl = `${API_BASE}${data.redirect_url || `/app/?view=dashboard&import=${data.import_id}`}`;
  await openOrFocusActionLensTab(targetUrl);
  return data;
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: "Analyze with ActionLens",
      contexts: ["selection"],
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU_ID) return;
  const selected = String(info.selectionText || "").trim();
  if (!selected) return;

  const pageUrl = (tab && tab.url) || info.pageUrl || "";
  const pageTitle = (tab && tab.title) || "Selected text";
  const sourceType = detectSourceTypeFromUrl(pageUrl);

  try {
    await sendToActionLens({
      text: selected,
      title: pageTitle,
      sourceType,
      sourceUrl: pageUrl,
    });
  } catch (err) {
    console.error("ActionLens context menu error:", err.message);
    await chrome.action.setBadgeText({ text: "!" });
    await chrome.action.setBadgeBackgroundColor({ color: "#B4232C" });
  }
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message && message.type === "ACTIONLENS_ANALYZE") {
    sendToActionLens(message.payload || {})
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true; // keep channel open for async response
  }
  return false;
});
