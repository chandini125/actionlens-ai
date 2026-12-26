# ActionLens — System Architecture

## 1. High-Level Overview
ActionLens is a multi-platform AI Document Intelligence & Action Extraction platform built around a single shared FastAPI + SQLite + Gemini AI backend.

```
┌───────────────────────────┐   ┌───────────────────────────┐   ┌───────────────────────────┐
│   Web / PWA / Electron    │   │   Ubuntu Chrome Extension │   │   Android APK (Capacitor) │
│   HTML + CSS + Vanilla JS │   │   Manifest V3             │   │   WebView + Java Bridge   │
└─────────────┬─────────────┘   └─────────────┬─────────────┘   └─────────────┬─────────────┘
              │ HTTPS / Loopback              │ Loopback JSON                 │ HTTPS + Bearer Token
              ▼                               ▼                               ▼
┌───────────────────────────────────────────────────────────────────────────────────────────┐
│                                 FastAPI Backend (backend/main.py)                         │
│  Auth & Rate Limit (auth.py) │ AI Engine (ai_service.py) │ Persistence (database.py)      │
└──────────────────────────────┬───────────────────────────┬──────────────────┬─────────────┘
                               │                           │                  │
                               ▼                           ▼                  ▼
                      PyMuPDF / pdftotext           Gemini REST API       SQLite (actionlens.db)
```

## 2. Backend Architecture (`backend/`)
- **`main.py`**: FastAPI application with CORS, global exception sanitization, static frontend mount (`/app`), REST APIs, and one-time desktop/PWA import staging (`/api/desktop/import`, `/api/share-target`).
- **`auth.py`**: `bcrypt` (12-round) password hashing, HMAC-SHA256 signed session tokens, sliding-window rate limiting on `/api/auth/signup` and `/api/auth/login`, and cookie + Bearer token extraction.
- **`database.py`**: SQLite schema (`users`, `sessions`, `documents`, `tasks`, `qa_history`) with `PRAGMA foreign_keys = ON`, non-destructive migrations, and strict `user_id` ownership filtering on every query.
- **`ai_service.py`**:
  - Extracts per-page PDF text via **PyMuPDF** (`pymupdf`) with automatic **`pdftotext`** fallback.
  - Handles long text via overlapping chunks (`24,000` chars per chunk, `1,200` chars overlap, up to `200,000` chars) and deduplicates merged dates/tasks.
  - Calls Google's Gemini REST API (`x-goog-api-key` header) with OpenAPI `responseSchema` enforcement.
  - Verifies every supporting quote against the actual source text and blocks fabricated page numbers on non-paginated sources (`email`, `whatsapp`, `web`, `text`).
  - Falls back safely to rule-based extraction if Gemini is unavailable or unconfigured.

## 3. Frontend Architecture (`frontend/`)
- Single-page responsive HTML/CSS/JS workspace with Landing Page, Auth Modal (Sign In / Sign Up), Overview (4 KPI cards), Analyze Document (PDF drag-and-drop with `XMLHttpRequest` progress + text paste), Analysis Results (structured cards, evidence modal, inline task CRUD/filter/sort), My Documents (search/filter), and Document-Aware AI Assistant.
- Uses `credentials: "include"` on web/desktop and `Authorization: Bearer <token>` on Android Capacitor (`https://localhost`) to avoid third-party WebView cookie issues.
- `sw.js` and `manifest.json` provide PWA installability and Web Share Target support.

## 4. Mobile, Desktop & Browser Integrations
- **Android (`mobile-android/`)**: Capacitor 6 wrapper with `MainActivity.java` handling `ACTION_SEND` Share Intents (`application/pdf`, `text/plain`, `message/rfc822`), forwarding payloads to JS, and configurable HTTPS backend URL modal.
- **Ubuntu Desktop (`electron-app/` + `desktop/`)**: Electron app (`actionlens-desktop`) auto-starting `uvicorn` when needed, plus native Ubuntu `actionlens.desktop` right-click **Open With → ActionLens** handler (`open_in_actionlens.py`) preserving Evince as default PDF viewer.
- **Chrome Extension (`browser-extension/`)**: Manifest V3 extension with right-click **Analyze with ActionLens** and toolbar popup for Gmail, WhatsApp Web (selection-only), and websites—zero background tracking.
