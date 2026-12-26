const analyzeBtn = document.getElementById("analyzeBtn");
const openWorkspaceBtn = document.getElementById("openWorkspaceBtn");
const statusEl = document.getElementById("status");

function setStatus(text, isError = false) {
  statusEl.textContent = text;
  statusEl.className = "status" + (isError ? " error" : "");
}

function isUnsupportedUrl(url) {
  if (!url) return true;
  return /^(chrome|chrome-extension|edge|about|brave|opera|devtools):/i.test(url) ||
    url.startsWith("https://chrome.google.com/webstore") ||
    url.startsWith("https://chromewebstore.google.com");
}

// Executed strictly inside the active tab ONLY after the user clicks the button
function extractReadableContentFromPage() {
  const url = window.location.href;
  const host = window.location.hostname.toLowerCase();
  const selection = String(window.getSelection() || "").trim();

  // 1. Always prioritize explicit user text selection on ANY site
  if (selection.length > 0) {
    let sourceType = "web";
    if (host.includes("mail.google.com")) sourceType = "email";
    else if (host.includes("web.whatsapp.com")) sourceType = "whatsapp";
    return {
      ok: true,
      text: selection,
      title: document.title || "Selected text",
      sourceType,
      sourceUrl: url,
      mode: "selection",
    };
  }

  // 2. Gmail: extract currently opened email subject + readable body
  if (host.includes("mail.google.com")) {
    const subjectEl = document.querySelector("h2.hP");
    const subject = subjectEl ? subjectEl.innerText.trim() : "";
    const bodyNodes = Array.from(document.querySelectorAll("div.a3s.aiL, div.a3s")).filter(
      (el) => el.innerText && el.innerText.trim().length > 0 && el.offsetParent !== null
    );
    if (!bodyNodes.length) {
      return {
        ok: false,
        error: "Open an email thread in Gmail (or select text) before clicking Analyze.",
      };
    }
    const bodyText = bodyNodes.map((n) => n.innerText.trim()).join("\n\n---\n\n");
    const combined = subject ? `Subject: ${subject}\n\n${bodyText}` : bodyText;
    return {
      ok: true,
      text: combined,
      title: subject || document.title || "Gmail email",
      sourceType: "email",
      sourceUrl: url,
      mode: "gmail",
    };
  }

  // 3. WhatsApp Web: strictly require explicit user selection (never scrape private chats)
  if (host.includes("web.whatsapp.com")) {
    return {
      ok: false,
      error: "On WhatsApp Web, please select the message text first, then click Analyze (or right-click → Analyze with ActionLens).",
    };
  }

  // 4. Generic website fallback: readable main/article text
  const mainEl = document.querySelector("article, main, [role='main']");
  const rawText = (mainEl ? mainEl.innerText : document.body.innerText || "").trim();
  if (!rawText) {
    return {
      ok: false,
      error: "No readable text found on this page. Try selecting the text you want to analyze.",
    };
  }
  return {
    ok: true,
    text: rawText.slice(0, 180000),
    title: document.title || host || "Web page",
    sourceType: "web",
    sourceUrl: url,
    mode: "page",
  };
}

analyzeBtn.addEventListener("click", async () => {
  analyzeBtn.disabled = true;
  setStatus("Extracting content from current tab…");
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id || isUnsupportedUrl(tab.url)) {
      setStatus("This browser page cannot be read by extensions. Open an email, WhatsApp Web, or website first.", true);
      analyzeBtn.disabled = false;
      return;
    }

    const injected = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: extractReadableContentFromPage,
    });
    const extracted = injected && injected[0] && injected[0].result;
    if (!extracted || !extracted.ok) {
      setStatus((extracted && extracted.error) || "Could not extract readable text.", true);
      analyzeBtn.disabled = false;
      return;
    }

    setStatus("Sending to ActionLens…");
    const response = await chrome.runtime.sendMessage({
      type: "ACTIONLENS_ANALYZE",
      payload: {
        text: extracted.text,
        title: extracted.title,
        sourceType: extracted.sourceType,
        sourceUrl: extracted.sourceUrl,
      },
    });

    if (!response || !response.ok) {
      setStatus((response && response.error) || "Failed to contact ActionLens backend.", true);
      analyzeBtn.disabled = false;
      return;
    }

    setStatus("Opened in ActionLens!");
    setTimeout(() => window.close(), 350);
  } catch (err) {
    setStatus(err.message || "Unexpected error.", true);
    analyzeBtn.disabled = false;
  }
});

openWorkspaceBtn.addEventListener("click", () => {
  chrome.tabs.create({ url: "http://127.0.0.1:8000/app/?view=dashboard" });
  window.close();
});
