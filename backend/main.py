from __future__ import annotations

import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ai_service import (
    MAX_TEXT_CHARS,
    analyze_document_pages,
    answer_document_question,
    detect_source_type,
    extract_pdf_pages,
    format_pages_for_prompt,
    get_ai_status,
    normalize_source_type,
    split_text_to_pages,
    test_gemini_connection,
)
from auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_DAYS,
    check_rate_limit,
    clear_auth_failures,
    extract_token_from_request,
    hash_password,
    hash_session_token,
    issue_session_token,
    record_auth_failure,
    validate_signup_fields,
    verify_password,
    verify_token_signature,
)
from database import (
    create_session,
    create_task,
    create_user,
    delete_document,
    delete_session,
    delete_task,
    find_user_conflict,
    get_document,
    get_session_user,
    get_stats,
    get_user_with_hash_by_identifier,
    init_db,
    list_documents,
    list_tasks,
    save_document,
    save_qa,
    update_task,
)

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "uploads"))).expanduser()
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
FRONTEND_DIR = BASE_DIR.parent / "frontend"

MAX_PDF_BYTES = 12 * 1024 * 1024
PENDING_IMPORT_DIR = UPLOAD_DIR / "pending"
PENDING_IMPORT_DIR.mkdir(exist_ok=True)
PENDING_TTL_SECONDS = 15 * 60
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _require_loopback(request: Request) -> None:
    """Restrict desktop import endpoints strictly to local loopback requests."""
    host = (request.client.host if request.client else "").strip().lower()
    if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(
            status_code=403,
            detail="Desktop import endpoint only accepts local loopback connections.",
        )


def _cleanup_expired_pending_imports() -> None:
    now = time.time()
    for meta_file in PENDING_IMPORT_DIR.glob("*.json"):
        try:
            age = now - meta_file.stat().st_mtime
            if age > PENDING_TTL_SECONDS:
                meta_file.unlink(missing_ok=True)
                meta_file.with_suffix(".pdf").unlink(missing_ok=True)
                meta_file.with_suffix(".txt").unlink(missing_ok=True)
        except OSError:
            pass


def _stage_text_import(
    *,
    text: str,
    title: str,
    source_type: Optional[str] = None,
    source_url: Optional[str] = None,
) -> Dict[str, Any]:
    clean_text = (text or "").strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Please provide some text content to analyze.")
    if len(clean_text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"Text is too long (maximum {MAX_TEXT_CHARS:,} characters).",
        )
    resolved_source = (
        normalize_source_type(source_type)
        if source_type and source_type.strip()
        else detect_source_type(clean_text, title=title, url=source_url or "")
    )
    clean_title = (title or "").strip()[:160]
    if not clean_title:
        first_line = next((ln.strip() for ln in clean_text.splitlines() if ln.strip()), "")
        clean_title = (first_line[:90] or "Shared content").strip()

    import_id = str(uuid.uuid4())
    txt_path = PENDING_IMPORT_DIR / f"{import_id}.txt"
    meta_path = PENDING_IMPORT_DIR / f"{import_id}.json"

    txt_path.write_text(clean_text, encoding="utf-8")
    meta = {
        "import_id": import_id,
        "kind": "text",
        "filename": clean_title,
        "source_type": resolved_source,
        "source_url": (source_url or "").strip()[:500] or None,
        "size_bytes": len(clean_text.encode("utf-8")),
        "created_at": time.time(),
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    return {
        **meta,
        "redirect_url": f"/app/?view=dashboard&import={import_id}",
    }


def _validate_pdf_upload_bytes(filename: Optional[str], data: bytes) -> str:
    clean_name = Path(filename or "").name.strip()
    if not clean_name or not clean_name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a valid PDF file.")
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded PDF file is empty.")
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 12 MB.")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid PDF document.")
    return clean_name[:200]

SAMPLE_DOCUMENTS = [
    {
        "id": "internship",
        "label": "Internship Notice",
        "filename": "Summer_AI_Internship_2027.txt",
        "text": """[Page 1]
Summer Research & Software Engineering Internship 2027
Department of Computer Science & Engineering — Innovation Lab

Eligibility Criteria:
- Open to 2nd and 3rd year B.Tech students in CSE, ECE, or IT with minimum 7.5 CGPA.
- Applicants must have no active backlogs at the time of application.

Important Deadlines:
- Online application deadline: January 18, 2027 before 11:59 PM IST.
- Shortlisted candidates interview schedule: January 28, 2027.
- Final offer confirmation due by February 5, 2027.

[Page 2]
Required Documents:
- Updated Resume (PDF format, maximum 2 pages).
- Latest semester academic transcript / marksheet.
- College ID proof and one faculty recommendation note.

How to Apply & Important Conditions:
- Submit your application online through the Innovation Lab portal.
- Complete the short project statement (max 300 words) before uploading.
- Incomplete applications or late submissions after the deadline will be automatically disqualified.
- Mandatory in-person attendance is required for the orientation session on May 12, 2027.""",
    },
    {
        "id": "scholarship",
        "label": "Scholarship Circular",
        "filename": "National_Merit_Scholarship_Circular.txt",
        "text": """[Page 1]
National Merit-cum-Means Higher Education Scholarship Circular
Academic Year 2026–2027

Eligibility:
- Full-time undergraduate students enrolled in a recognized Indian university.
- Annual family income must not exceed INR 4,50,000.
- Minimum 70% marks or 7.0 GPA in the previous academic year.

Deadlines:
- Last date to submit online application: February 14, 2027.
- Institution verification window closes on February 24, 2027.

Required Documents:
- Income proof certificate issued by competent revenue authority.
- Bonafide student certificate from your college office.
- Aadhaar card copy, passport size photo, and bank passbook front page.

Instructions & Important Notes:
- Register on the scholarship portal and upload clear scanned PDF copies.
- Bring original certificates to the scholarship cell for physical verification.
- Note: Recipients must not hold another government tuition scholarship concurrently.""",
    },
    {
        "id": "circular",
        "label": "College Circular",
        "filename": "Semester_Exam_Registration_Circular.txt",
        "text": """[Page 1]
OFFICE OF THE CONTROLLER OF EXAMINATIONS
College Circular: End-Semester Examination Registration Notice

Students are hereby informed that registration for the upcoming End-Semester Examinations is open.

Deadlines:
- Registration without late fee ends on January 10, 2027.
- Registration with late fee (INR 500) closes on January 15, 2027.

Eligibility & Conditions:
- Minimum 75% attendance in all registered courses is mandatory.
- Students with pending library or hostel dues must clear them before downloading the hall ticket.

Required Documents & Actions:
- Download and verify your pre-filled examination form from the student portal.
- Pay the examination fee online and attach the payment receipt.
- Submit the signed copy to the HOD office before 4:00 PM on the closing date.""",
    },
]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="ActionLens API", version="1.0.0", lifespan=lifespan)

raw_origins = os.getenv("ALLOWED_ORIGINS", "").strip()
allowed_origins = (
    [o.strip() for o in raw_origins.split(",") if o.strip()]
    if raw_origins
    else [
        "http://127.0.0.1:5500",
        "http://localhost:5500",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        "https://localhost",
        "http://localhost",
        "capacitor://localhost",
        "null",
    ]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


@app.exception_handler(Exception)
async def global_exception_handler(_request: Request, _exc: Exception):
    """Ensure unhandled server errors never leak stack traces or environment secrets."""
    return JSONResponse(
        status_code=500,
        content={"detail": "An unexpected internal error occurred. Please try again."},
    )


class SignupRequest(BaseModel):
    username: str
    email: str
    password: str


class LoginRequest(BaseModel):
    identifier: str
    password: str


class UserProfile(BaseModel):
    role: Optional[str] = None
    branch: Optional[str] = None
    year: Optional[str] = None
    notes: Optional[str] = None


class TextRequest(BaseModel):
    text: str
    filename: str = "Pasted announcement"
    source_type: Optional[str] = None
    source_url: Optional[str] = None
    user_profile: Optional[UserProfile] = None


class DesktopTextImportRequest(BaseModel):
    text: str
    title: str = ""
    source_type: Optional[str] = None
    source_url: Optional[str] = None


class AskRequest(BaseModel):
    question: str


class CreateTaskRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=240)
    description: str = ""
    priority: str = "medium"
    due_date: Optional[str] = None
    source_page: Optional[int] = None
    evidence_quote: Optional[str] = None


class UpdateTaskRequest(BaseModel):
    completed: Optional[bool] = None
    title: Optional[str] = None
    priority: Optional[str] = None
    due_date: Optional[str] = None


def _parse_profile_json(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


@app.get("/")
def root():
    return {
        "message": "ActionLens API is running",
        "version": "1.0.0",
        "docs": "/docs",
        "workspace": "/app/" if FRONTEND_DIR.exists() else None,
    }


@app.get("/api/health")
def health():
    status = get_ai_status()
    return {
        "status": "ok",
        "database": "sqlite",
        **status,
    }


@app.post("/api/ai/test")
def api_test_ai():
    """Verify live Gemini API connectivity without exposing GEMINI_API_KEY."""
    return test_gemini_connection()


def _set_session_cookie(response: Response, request: Request, token: str) -> None:
    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        httponly=True,
        samesite="none" if is_https else "lax",
        secure=is_https,
        path="/",
    )


def require_current_user(request: Request) -> Dict[str, Any]:
    token = extract_token_from_request(request)
    if not token or not verify_token_signature(token):
        raise HTTPException(status_code=401, detail="Authentication required. Please sign in.")
    user = get_session_user(hash_session_token(token))
    if not user:
        raise HTTPException(status_code=401, detail="Session expired or invalid. Please sign in again.")
    return user


@app.post("/api/auth/signup", status_code=201)
def api_signup(payload: SignupRequest, request: Request, response: Response):
    client_ip = (request.client.host if request.client else "unknown").strip()
    rate_key = f"signup:{client_ip}"
    check_rate_limit(rate_key)

    clean_user, clean_email = validate_signup_fields(payload.username, payload.email, payload.password)
    conflict = find_user_conflict(username=clean_user, email=clean_email)
    if conflict == "username":
        record_auth_failure(rate_key)
        raise HTTPException(status_code=409, detail="That username is already taken.")
    if conflict == "email":
        record_auth_failure(rate_key)
        raise HTTPException(status_code=409, detail="An account with that email already exists.")

    pw_hash = hash_password(payload.password)
    user = create_user(username=clean_user, email=clean_email, password_hash=pw_hash)
    token, token_hash, expires_at = issue_session_token()
    create_session(token_hash=token_hash, user_id=user["id"], expires_at=expires_at)
    clear_auth_failures(rate_key)
    _set_session_cookie(response, request, token)
    return {"user": user, "token": token}


@app.post("/api/auth/login")
def api_login(payload: LoginRequest, request: Request, response: Response):
    ident = (payload.identifier or "").strip()
    if not ident or not payload.password:
        raise HTTPException(status_code=400, detail="Enter your email or username and password.")

    client_ip = (request.client.host if request.client else "unknown").strip()
    rate_key = f"login:{client_ip}:{ident.lower()}"
    check_rate_limit(rate_key)

    user_row = get_user_with_hash_by_identifier(ident)
    if not user_row or not verify_password(payload.password, user_row["password_hash"]):
        record_auth_failure(rate_key)
        raise HTTPException(status_code=401, detail="Invalid email/username or password.")

    clear_auth_failures(rate_key)
    token, token_hash, expires_at = issue_session_token()
    create_session(token_hash=token_hash, user_id=user_row["id"], expires_at=expires_at)
    _set_session_cookie(response, request, token)
    safe_user = {
        "id": user_row["id"],
        "username": user_row["username"],
        "email": user_row["email"],
        "created_at": user_row["created_at"],
    }
    return {"user": safe_user, "token": token}


@app.post("/api/auth/logout")
def api_logout(request: Request, response: Response):
    token = extract_token_from_request(request)
    if token:
        delete_session(hash_session_token(token))
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"logged_out": True}


@app.get("/api/auth/me")
def api_me(user: Dict[str, Any] = Depends(require_current_user)):
    return {"user": user}


@app.get("/api/stats")
def api_stats(user: Dict[str, Any] = Depends(require_current_user)):
    return get_stats(user["id"])


@app.get("/api/samples")
def api_samples():
    return {"samples": SAMPLE_DOCUMENTS}


@app.get("/api/documents")
def api_list_documents(user: Dict[str, Any] = Depends(require_current_user)):
    return {"documents": list_documents(user["id"])}


@app.get("/api/documents/{document_id}")
def api_get_document(document_id: str, user: Dict[str, Any] = Depends(require_current_user)):
    doc = get_document(document_id, user["id"])
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    return doc


@app.delete("/api/documents/{document_id}")
def api_delete_document(document_id: str, user: Dict[str, Any] = Depends(require_current_user)):
    deleted = delete_document(document_id, user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="Document not found.")
    return {"deleted": True, "document_id": document_id}


@app.post("/api/analyze/text")
def analyze_pasted_text(payload: TextRequest, user: Dict[str, Any] = Depends(require_current_user)):
    if not payload.text or not payload.text.strip():
        raise HTTPException(status_code=400, detail="Please provide some document text to analyze.")
    clean_text = payload.text.strip()
    if len(clean_text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"Text is too long (maximum {MAX_TEXT_CHARS:,} characters).",
        )
    has_page_markers = bool(re.search(r"(?:^|\n)\s*\[Page\s+\d+\]\s*\n", clean_text, flags=re.I))
    pages = split_text_to_pages(clean_text)
    profile_dict = payload.user_profile.model_dump(exclude_none=True) if payload.user_profile else {}
    filename = (payload.filename or "Pasted announcement").strip()[:160]
    src_type = (
        normalize_source_type(payload.source_type)
        if payload.source_type and payload.source_type.strip()
        else detect_source_type(clean_text, title=filename, url=payload.source_url or "")
    )
    analysis = analyze_document_pages(
        pages,
        filename,
        profile_dict,
        source_type=src_type,
        is_paginated=has_page_markers,
    )
    doc_id = str(uuid.uuid4())
    source_text = (
        format_pages_for_prompt(pages, max_chars=MAX_TEXT_CHARS)
        if has_page_markers
        else clean_text[:MAX_TEXT_CHARS]
    )
    saved = save_document(
        doc_id=doc_id,
        user_id=user["id"],
        filename=filename,
        source_type=src_type,
        analysis=analysis,
        pages=pages,
        source_text=source_text,
        user_profile=profile_dict,
    )
    for extra_key in ("verification_summary", "ai_error", "chunk_count"):
        if extra_key in analysis:
            saved[extra_key] = analysis[extra_key]
    return saved


@app.post("/api/analyze/pdf")
async def analyze_pdf(
    file: UploadFile = File(...),
    user_profile: Optional[str] = Form(default=None),
    user: Dict[str, Any] = Depends(require_current_user),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a valid PDF file.")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded PDF file is empty.")
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 12 MB.")

    clean_name = _validate_pdf_upload_bytes(file.filename, data)

    safe_name = f"{uuid.uuid4()}.pdf"
    saved_path = UPLOAD_DIR / safe_name
    saved_path.write_bytes(data)

    try:
        pages = extract_pdf_pages(data)
    except Exception as exc:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {exc}")

    non_empty_text = "".join(p["text"] for p in pages).strip()
    if not non_empty_text:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=422,
            detail="No selectable text found. This PDF may be scanned images; OCR is not included in this build.",
        )

    profile_dict = _parse_profile_json(user_profile)
    analysis = analyze_document_pages(pages, clean_name, profile_dict, source_type="pdf", is_paginated=True)
    doc_id = str(uuid.uuid4())
    source_text = format_pages_for_prompt(pages, max_chars=MAX_TEXT_CHARS)
    saved = save_document(
        doc_id=doc_id,
        user_id=user["id"],
        filename=clean_name,
        source_type="pdf",
        analysis=analysis,
        pages=pages,
        source_text=source_text,
        user_profile=profile_dict,
    )
    if "verification_summary" in analysis:
        saved["verification_summary"] = analysis["verification_summary"]
    if "ai_error" in analysis:
        saved["ai_error"] = analysis["ai_error"]
    return saved


@app.post("/api/desktop/import")
async def desktop_stage_pdf_import(request: Request, file: UploadFile = File(...)):
    """Loopback-only endpoint used by Ubuntu 'Open With ActionLens' handler.

    Stages the uploaded PDF bytes under a one-time UUID token so the browser
    can open immediately and trigger live Gemini analysis in the dashboard.
    """
    _require_loopback(request)
    _cleanup_expired_pending_imports()

    data = await file.read()
    clean_name = _validate_pdf_upload_bytes(file.filename, data)

    import_id = str(uuid.uuid4())
    pdf_path = PENDING_IMPORT_DIR / f"{import_id}.pdf"
    meta_path = PENDING_IMPORT_DIR / f"{import_id}.json"

    pdf_path.write_bytes(data)
    meta = {
        "import_id": import_id,
        "filename": clean_name,
        "size_bytes": len(data),
        "created_at": time.time(),
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    return {
        **meta,
        "redirect_url": f"/app/?view=dashboard&import={import_id}",
    }


@app.post("/api/desktop/import/text")
def desktop_stage_text_import(request: Request, payload: DesktopTextImportRequest):
    """Loopback-only staging endpoint for Chrome extension (selected text, Gmail, WhatsApp Web, web)."""
    _require_loopback(request)
    _cleanup_expired_pending_imports()
    return _stage_text_import(
        text=payload.text,
        title=payload.title,
        source_type=payload.source_type,
        source_url=payload.source_url,
    )


@app.post("/api/desktop/import/{import_id}/analyze")
def desktop_analyze_staged_import(
    request: Request,
    import_id: str,
    user: Dict[str, Any] = Depends(require_current_user),
):
    """Consume a one-time staged PDF or text import token, analyze with Gemini, and persist."""
    if not _UUID_RE.match(import_id):
        raise HTTPException(status_code=400, detail="Invalid import token.")

    meta_path = PENDING_IMPORT_DIR / f"{import_id}.json"
    pdf_path = PENDING_IMPORT_DIR / f"{import_id}.pdf"
    txt_path = PENDING_IMPORT_DIR / f"{import_id}.txt"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Import token not found or already processed.")

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        kind = str(meta.get("kind") or "pdf")
        filename = str(meta.get("filename") or "Imported content")[:200]
        if time.time() - float(meta.get("created_at", 0)) > PENDING_TTL_SECONDS:
            raise HTTPException(status_code=410, detail="Import token expired. Please send the content to ActionLens again.")

        # Desktop imports remain loopback-only; Android PWA share-target tokens work on same-origin
        if not meta.get("allow_lan_share"):
            _require_loopback(request)

        if kind == "pdf":
            if not pdf_path.exists():
                raise HTTPException(status_code=404, detail="Staged PDF not found.")
            data = pdf_path.read_bytes()
            text_data = None
        else:
            if not txt_path.exists():
                raise HTTPException(status_code=404, detail="Staged text not found.")
            text_data = txt_path.read_text(encoding="utf-8")
            data = None
    finally:
        # One-time token: delete pending staging files immediately
        meta_path.unlink(missing_ok=True)
        pdf_path.unlink(missing_ok=True)
        txt_path.unlink(missing_ok=True)

    if kind == "text" and text_data is not None:
        src_type = normalize_source_type(meta.get("source_type"))
        has_page_markers = bool(re.search(r"(?:^|\n)\s*\[Page\s+\d+\]\s*\n", text_data, flags=re.I))
        pages = split_text_to_pages(text_data)
        analysis = analyze_document_pages(
            pages,
            filename,
            {},
            source_type=src_type,
            is_paginated=has_page_markers,
        )
        doc_id = str(uuid.uuid4())
        source_text = (
            format_pages_for_prompt(pages, max_chars=MAX_TEXT_CHARS)
            if has_page_markers
            else text_data[:MAX_TEXT_CHARS]
        )
        saved = save_document(
            doc_id=doc_id,
            user_id=user["id"],
            filename=filename,
            source_type=src_type,
            analysis=analysis,
            pages=pages,
            source_text=source_text,
            user_profile={},
        )
        for extra_key in ("verification_summary", "ai_error", "chunk_count"):
            if extra_key in analysis:
                saved[extra_key] = analysis[extra_key]
        return saved

    assert data is not None
    saved_path = UPLOAD_DIR / f"{uuid.uuid4()}.pdf"
    saved_path.write_bytes(data)

    try:
        pages = extract_pdf_pages(data)
    except Exception as exc:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {exc}")

    non_empty_text = "".join(p["text"] for p in pages).strip()
    if not non_empty_text:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=422,
            detail="No selectable text found. This PDF may be scanned images; OCR is not included in this build.",
        )

    analysis = analyze_document_pages(pages, filename, {}, source_type="pdf", is_paginated=True)
    doc_id = str(uuid.uuid4())
    source_text = format_pages_for_prompt(pages, max_chars=MAX_TEXT_CHARS)
    saved = save_document(
        doc_id=doc_id,
        user_id=user["id"],
        filename=filename,
        source_type="pdf",
        analysis=analysis,
        pages=pages,
        source_text=source_text,
        user_profile={},
    )
    for extra_key in ("verification_summary", "ai_error", "chunk_count"):
        if extra_key in analysis:
            saved[extra_key] = analysis[extra_key]
    return saved


@app.post("/api/documents/{document_id}/ask")
def ask_document(
    document_id: str,
    payload: AskRequest,
    user: Dict[str, Any] = Depends(require_current_user),
):
    question = (payload.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Please enter a question.")
    doc = get_document(document_id, user["id"])
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found. Please analyze it again.")
    pages = doc.get("pages") or split_text_to_pages(doc.get("source_text", ""))
    is_paginated = doc.get("source_type") == "pdf" or (len(pages) > 1)
    result = answer_document_question(
        question,
        pages,
        doc.get("filename", "Document"),
        is_paginated=is_paginated,
        structured_context=doc,
        chat_history=doc.get("qa_history", []),
    )
    saved = save_qa(
        user_id=user["id"],
        document_id=document_id,
        question=question,
        answer=result["answer"],
        evidence=result.get("evidence", []),
        analysis_mode=result.get("analysis_mode", "rule-based"),
    )
    return {**result, "id": saved["id"], "created_at": saved["created_at"]}


@app.get("/api/tasks")
def api_list_tasks(
    document_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(require_current_user),
):
    return {"tasks": list_tasks(user["id"], document_id)}


@app.post("/api/documents/{document_id}/tasks")
def api_create_task(
    document_id: str,
    payload: CreateTaskRequest,
    user: Dict[str, Any] = Depends(require_current_user),
):
    task = create_task(
        user_id=user["id"],
        document_id=document_id,
        title=payload.title,
        description=payload.description,
        priority=payload.priority,
        due_date=payload.due_date,
        source_page=payload.source_page,
        evidence_quote=payload.evidence_quote,
    )
    if not task:
        raise HTTPException(status_code=404, detail="Document not found.")
    return task


@app.patch("/api/tasks/{task_id}")
def api_update_task(
    task_id: str,
    payload: UpdateTaskRequest,
    user: Dict[str, Any] = Depends(require_current_user),
):
    task = update_task(
        user["id"],
        task_id,
        completed=payload.completed,
        title=payload.title,
        priority=payload.priority,
        due_date=payload.due_date,
    )
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@app.delete("/api/tasks/{task_id}")
def api_delete_task(task_id: str, user: Dict[str, Any] = Depends(require_current_user)):
    if not delete_task(user["id"], task_id):
        raise HTTPException(status_code=404, detail="Task not found.")
    return {"deleted": True, "task_id": task_id}


@app.post("/api/share-target")
async def pwa_share_target(
    title: Optional[str] = Form(default=None),
    text: Optional[str] = Form(default=None),
    url: Optional[str] = Form(default=None),
    document: Optional[UploadFile] = File(default=None),
):
    """Receive Android/OS Web Share Target payloads (PDF, text/plain, URLs, long messages).

    Stages the payload under a one-time UUID token and redirects immediately into
    the ActionLens dashboard so analysis runs automatically with visible progress.
    """
    _cleanup_expired_pending_imports()

    # 1. Shared PDF file
    if document and document.filename and document.filename.lower().endswith(".pdf"):
        data = await document.read()
        if data and len(data) <= MAX_PDF_BYTES and data[:1024].lstrip().startswith(b"%PDF-"):
            clean_name = Path(document.filename).name.strip()[:200]
            import_id = str(uuid.uuid4())
            (PENDING_IMPORT_DIR / f"{import_id}.pdf").write_bytes(data)
            meta = {
                "import_id": import_id,
                "kind": "pdf",
                "filename": clean_name,
                "source_type": "pdf",
                "size_bytes": len(data),
                "allow_lan_share": True,
                "created_at": time.time(),
            }
            (PENDING_IMPORT_DIR / f"{import_id}.json").write_text(json.dumps(meta), encoding="utf-8")
            return RedirectResponse(url=f"/app/?view=dashboard&import={import_id}", status_code=303)

    # 2. Shared plain text, email, WhatsApp message, URL, or title
    parts = [p.strip() for p in (title, text, url) if p and p.strip()]
    combined = "\n\n".join(parts)
    if combined:
        # Respect size limit safely without crashing
        if len(combined) > MAX_TEXT_CHARS:
            return RedirectResponse(url="/app/?view=dashboard&share=too_large", status_code=303)
        detected = detect_source_type(text or combined, title=title or "", url=url or "")
        staged = _stage_text_import(
            text=combined,
            title=(title or "").strip(),
            source_type=detected,
            source_url=url,
        )
        # Allow Android phone over HTTPS/LAN tunnel to consume its own share-target token
        meta_path = PENDING_IMPORT_DIR / f"{staged['import_id']}.json"
        if meta_path.exists():
            m = json.loads(meta_path.read_text(encoding="utf-8"))
            m["allow_lan_share"] = True
            meta_path.write_text(json.dumps(m), encoding="utf-8")
        return RedirectResponse(url=staged["redirect_url"], status_code=303)

    return RedirectResponse(url="/app/?view=dashboard&share=empty", status_code=303)


if FRONTEND_DIR.exists():
    app.mount("/app", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
