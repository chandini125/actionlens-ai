# ActionLens

> **"Don't just understand information. Know exactly what to do next."**

ActionLens is an AI-powered document intelligence and action extraction platform for PDFs, emails, WhatsApp messages, web pages, circulars, scholarships, jobs, policies, and notices.

## Key Features
- **Structured Document Intelligence:** Extracts summary, deadlines, eligibility criteria, required documents, instructions, warnings, and actionable tasks using Google Gemini AI (with verified rule-based fallback).
- **Evidence Verification:** Every extracted claim is verified against the source text with verbatim quotes and clickable page references (never fabricates page numbers for non-PDF sources).
- **Action Management:** Add, edit, delete, filter, sort by deadline, and mark tasks completed/pending with SQLite persistence.
- **Document-Aware AI Assistant:** Conversational Q&A grounded strictly in the selected document's content and history.
- **User Authentication & Isolation:** `bcrypt` password hashing, signed sessions, rate limiting, and per-user document/task/chat isolation.
- **Cross-Platform:** Web/PWA, Android APK (Capacitor + native Share Intent), Ubuntu Desktop `.deb` (Electron), Ubuntu right-click **Open With → ActionLens**, and Chrome Extension (MV3).

## Architecture & Docs
- [ARCHITECTURE.md](ARCHITECTURE.md) — System design, data flow, AI pipeline, and security model.
- [DEMO_GUIDE.md](DEMO_GUIDE.md) — Hackathon presentation & live demo script.
- [TEST_REPORT.md](TEST_REPORT.md) — Executed backend, security, frontend, desktop, and APK verification results.

## Quick Start (Local Backend + Web/PWA)
```bash
cd /home/rgukt/Desktop/actionlens/backend
cp .env.example .env
# Edit backend/.env and set GEMINI_API_KEY and AUTH_SECRET
./venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
```
Open `http://127.0.0.1:8000/app/` in your browser.

*(If you have pre-auth documents in `actionlens.db`, sign up first and run `./venv/bin/python migrate_legacy_owner.py --username <your_username>`.)*

## Permanent HTTPS Deployment (for Android & Remote Access)
A `backend/Dockerfile` and `render.yaml` are included for one-click HTTPS deployment (e.g. Render, Railway, or Fly.io):
1. Deploy using `backend/Dockerfile` with repository root as Docker context.
2. Set `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `AUTH_SECRET`, and `ALLOWED_ORIGINS=https://localhost,capacitor://localhost`.
3. In the Android app, tap the top status pill and enter your deployed `https://...` URL.

## Build & Installers
- **Android APK (`mobile-android/`):**
  ```bash
  cd /home/rgukt/Desktop/actionlens/mobile-android
  bash sync-www.sh && npx cap sync android
  cd android && JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 ANDROID_HOME=$HOME/Android/Sdk ./gradlew assembleDebug
  ```
- **Ubuntu Desktop `.deb` (`electron-app/`):**
  ```bash
  cd /home/rgukt/Desktop/actionlens/electron-app
  npm install && bash build-deb.sh
  sudo dpkg -i ../dist/actionlens-desktop_1.0.0_amd64.deb
  ```
- **Ubuntu Right-Click Open With:** `bash desktop/install.sh` (uninstall: `bash desktop/uninstall.sh`).
- **Chrome Extension:** `chrome://extensions/` → Developer mode → Load unpacked → `browser-extension/`.
