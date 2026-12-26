# ActionLens Chrome Extension (Ubuntu Laptop)

Lightweight Manifest V3 extension that lets you send **selected text**, **Gmail emails**, **WhatsApp Web selected messages**, or **web page text** directly to your local ActionLens backend (`http://127.0.0.1:8000`) — **only when you explicitly click**.

## Install in Chrome (Developer Mode)
1. Ensure ActionLens backend is running:
   ```bash
   cd /home/rgukt/Desktop/actionlens/backend
   ./venv/bin/uvicorn main:app --reload
   ```
2. Open Google Chrome and go to `chrome://extensions/`.
3. Enable **Developer mode** (top-right toggle).
4. Click **Load unpacked**.
5. Select the folder:
   ```
   /home/rgukt/Desktop/actionlens/browser-extension
   ```
6. (Optional) Pin **ActionLens** from the Chrome puzzle icon for one-click toolbar access.

## How to Use
- **Right-click any selected text** (Gmail, WhatsApp Web, notices, articles) → **Analyze with ActionLens**.
- **Click the ActionLens toolbar icon → Analyze with ActionLens**:
  - **Gmail:** extracts the currently opened email's subject and readable body.
  - **WhatsApp Web:** extracts ONLY the text you explicitly selected (never scrapes chats).
  - **Any website:** analyzes selected text, or the main readable article content if nothing is selected.

## Permissions Explained (Minimal)
- `contextMenus` — Adds the **"Analyze with ActionLens"** option to your right-click menu when text is selected.
- `activeTab` — Grants temporary access to the current tab *only* after you click the ActionLens toolbar button.
- `scripting` — Reads your explicit selection, opened Gmail message, or main readable page text *only* when you click Analyze.
- `host_permissions: ["http://127.0.0.1:8000/*"]` — Communicates strictly with your local ActionLens backend. No external servers, no `<all_urls>`, no background monitoring, and no API keys.

## Known Limitations
- Internal browser pages (`chrome://`, `chrome-extension://`, Chrome Web Store) cannot be accessed by any extension.
- Gmail DOM class names can occasionally change; selecting text and right-clicking always works as a reliable fallback.
- On WhatsApp Web, you must select the message text first (by design, ActionLens does not silently read private chat history).
