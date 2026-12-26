# ActionLens — Test Report

## 1. Automated Backend, Security & AI Tests (Executed via `TestClient`)
| Test | Expected Result | Actual Result | Status |
| :--- | :--- | :--- | :--- |
| Health & AI Config (`GET /api/health`) | HTTP 200, `ai_configured=true`, `pymupdf` | Passed (`gemini-3.5-flash-lite`, `pymupdf`) | PASS |
| Capacitor CORS Preflight (`OPTIONS /api/analyze/pdf`) | Allow `https://localhost` + `Authorization` | Passed (`access-control-allow-origin: https://localhost`) | PASS |
| Auth Lifecycle (Signup, Duplicate 409, Logout 401, Login) | Unique username/email enforced, token revoked on logout | Passed (`201`, `409`, `401`, `200`) | PASS |
| Rate Limiting (`POST /api/auth/login`) | 9th failed attempt returns HTTP 429 | Passed (`429`) | PASS |
| PDF Upload + Gemini Extraction (`POST /api/analyze/pdf`) | Real PDF parsed, Gemini JSON validated, SQLite saved | Passed (`analysis_mode=gemini`, `source_type=pdf`) | PASS |
| Task CRUD & Edit (`PATCH`, `POST`, `DELETE`) | Toggle completed, edit title/due date, add/delete | Passed & persisted | PASS |
| Document-Aware AI Chatbot (`POST /api/documents/{id}/ask`) | Grounded answer + evidence; missing info flagged `not_found=true` | Passed (verified quotes + zero hallucination) | PASS |
| Cross-User Isolation (User A vs User B) | User B cannot read/modify User A's docs or tasks | Passed (`404` on cross-user doc & task IDs) | PASS |
| Invalid Upload Rejection | Non-PDF & fake magic bytes rejected with HTTP 400 | Passed (`400`) | PASS |
| Database Preservation | Existing 5 documents & 2 users preserved untouched | Passed (`5` docs, `2` users intact) | PASS |

## 2. Build, Syntax & Packaging Checks
| Check | Result |
| :--- | :--- |
| Python syntax (`py_compile` on `backend/*.py`, `desktop/*.py`) | PASS |
| JavaScript syntax (`node --check` on `frontend/`, `browser-extension/`, `electron-app/`) | PASS |
| Android Debug APK (`./gradlew assembleDebug` with Java 17 + Android SDK) | PASS (`dist/ActionLens-Android.apk`, 3.8 MB) |
| APK Asset Inspection (`zipfile` check) | PASS (`v9` assets, `uploadPdfWithProgress`, zero `.env` / `.db` / secrets) |
| Ubuntu Desktop `.deb` (`dpkg-deb -I` / `-c`) | PASS (`dist/actionlens-desktop_1.0.0_amd64.deb`, 79 MB) |

## 3. Known Limitations & Manual Device Verification
- **Live Android Phone Test:** Automated verification confirmed Capacitor CORS preflight, Bearer token auth, multipart `/api/analyze/pdf`, and `v9` assets inside `dist/ActionLens-Android.apk`. Installing `dist/ActionLens-Android.apk` on a physical Android phone to re-test the PDF picker over your active HTTPS tunnel is a quick final manual check.
- **Scanned Image PDFs:** OCR is not included; image-only PDFs return a clear HTTP `422` message.
- **Cloudflare Quick Tunnel:** Intended for hackathon testing only; deploy `backend/Dockerfile` (`render.yaml`) for a permanent HTTPS endpoint.
- **GNOME Wayland Focus:** Ubuntu's **Open With → ActionLens** forwards `StartupNotify=true` and `XDG_ACTIVATION_TOKEN`; GNOME Wayland may still show `"Chrome is ready"` when Chrome is already open.
