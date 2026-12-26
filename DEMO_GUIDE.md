# ActionLens — Hackathon Demo Guide

> **Tagline:** *"Don't just understand information. Know exactly what to do next."*

## 1. The Problem (30 seconds)
Every day, students, professionals, and citizens receive critical information buried in multi-page PDFs, college circulars, emails, WhatsApp messages, and policy notices. Reading them is slow, and missing a single eligibility clause, required certificate, or deadline has real consequences.

## 2. The ActionLens Solution (30 seconds)
ActionLens is a cross-platform AI Document Intelligence platform that turns any unstructured document into:
- **Structured facts** (deadlines, eligibility, required documents, instructions, warnings)
- **Verified evidence** (exact quotes + clickable page references)
- **Actionable tasks** (trackable checklist with completion persistence)
- **Document-aware AI Assistant** (grounded Q&A per document)

## 3. Live Demo Script (3–4 minutes)
1. **Landing Page & Auth (`http://127.0.0.1:8000/app/`)**
   - Show the Navy & Gold ActionLens landing page and click **Sign In** (or **Sign Up**).
   - Point out the top-right profile initial badge (`C` / username) and Overview dashboard's 4 live KPI cards.
2. **Analyze a Real PDF**
   - Open **Analyze Document**, drop a multi-page circular/internship PDF (or load a sample), and watch the upload progress & automatic transition to **Analysis Results**.
   - Highlight the detected **Category** + **Source Type** badge (`PDF`), **Deadlines**, **Eligibility**, **Required Documents**, and **Important Warnings**.
   - Click any **`Page N`** badge to open the **Verified Source** modal showing the highlighted verbatim quote inside the extracted page text.
3. **Action Management**
   - Inside **Suggested Actions**, mark a task as **Completed** (green tick + strikethrough), add a custom task, filter by Pending/Completed, and refresh the page to prove SQLite persistence.
4. **Document-Aware AI Assistant**
   - Open **AI Assistant**, ask *"What is the last date and what documents do I need?"*, then ask an out-of-scope question (e.g., *"What is the stipend?"*) to demonstrate zero hallucination (*"Not mentioned in the document."*).
5. **Cross-Platform Integrations**
   - **Ubuntu Open With:** Right-click a PDF in Ubuntu Files → **Open With → ActionLens** (or launch **ActionLens Desktop**).
   - **Chrome Extension:** Select text on any webpage or Gmail → right-click → **Analyze with ActionLens**.
   - **Android App:** Show the installed ActionLens Android app connected over HTTPS, uploading a PDF from phone storage and receiving shared text/PDFs.

## 4. Impact & Future Scope
- Permanent cloud HTTPS deployment (Docker + Render/Railway config included).
- Calendar export (`.ics`) & deadline reminders.
- Optional OCR pipeline (`tesseract`) for scanned image-only PDFs.
