from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import httpx
from pydantic import BaseModel, Field, ValidationError

try:
    import pymupdf as fitz  # PyMuPDF (modern import, avoids deprecation warning)
except ImportError:
    try:
        import fitz  # type: ignore[no-redef]
    except ImportError:
        fitz = None

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:
    pass


ENV_PATH = Path(__file__).resolve().parent / ".env"

VALID_CATEGORIES = [
    "Internship",
    "Job",
    "Scholarship",
    "College Circular",
    "Government Scheme",
    "Academic / Exam",
    "Event / Hackathon",
    "Other",
]

DATE_PATTERN = re.compile(
    r"\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
    r"|(?:\d{1,2}\s+)?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2})\b",
    flags=re.IGNORECASE,
)


class GeminiAPIError(RuntimeError):
    """Structured, key-safe error raised for Gemini API failures."""

    def __init__(
        self,
        code: str,
        user_message: str,
        *,
        status_code: Optional[int] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message
        self.status_code = status_code
        self.retryable = retryable

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.user_message,
            "status_code": self.status_code,
            "retryable": self.retryable,
        }


class EvidenceItem(BaseModel):
    text: str
    page: Optional[int] = None
    evidence: Optional[str] = None
    verified: bool = False
    kind: Optional[str] = None


class DeadlineItem(BaseModel):
    text: str
    date: Optional[str] = None
    page: Optional[int] = None
    evidence: Optional[str] = None
    verified: bool = False


class ActionItem(BaseModel):
    title: str
    description: str = ""
    priority: Literal["high", "medium", "low"] = "medium"
    due_date: Optional[str] = None
    page: Optional[int] = None
    evidence: Optional[str] = None
    verified: bool = False


class StructuredAnalysis(BaseModel):
    category: str = "Other"
    title: str = "Untitled Document"
    summary: str = ""
    deadline_items: List[DeadlineItem] = Field(default_factory=list)
    eligibility_items: List[EvidenceItem] = Field(default_factory=list)
    requirement_items: List[EvidenceItem] = Field(default_factory=list)
    instruction_items: List[EvidenceItem] = Field(default_factory=list)
    condition_items: List[EvidenceItem] = Field(default_factory=list)
    action_items: List[ActionItem] = Field(default_factory=list)


class QAEvidence(BaseModel):
    page: Optional[int] = None
    quote: str
    verified: bool = False


class QAResult(BaseModel):
    answer: str
    evidence: List[QAEvidence] = Field(default_factory=list)
    not_found: bool = False


# Gemini OpenAPI response schemas for reliable structured output
_EVIDENCE_ITEM_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "text": {"type": "STRING"},
        "page": {"type": "INTEGER", "nullable": True},
        "evidence": {"type": "STRING", "nullable": True},
    },
    "required": ["text", "page", "evidence"],
}

ANALYSIS_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "category": {"type": "STRING", "enum": VALID_CATEGORIES},
        "title": {"type": "STRING"},
        "summary": {"type": "STRING"},
        "deadline_items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING"},
                    "date": {"type": "STRING", "nullable": True},
                    "page": {"type": "INTEGER", "nullable": True},
                    "evidence": {"type": "STRING", "nullable": True},
                },
                "required": ["text", "date", "page", "evidence"],
            },
        },
        "eligibility_items": {"type": "ARRAY", "items": _EVIDENCE_ITEM_SCHEMA},
        "requirement_items": {"type": "ARRAY", "items": _EVIDENCE_ITEM_SCHEMA},
        "document_items": {"type": "ARRAY", "items": _EVIDENCE_ITEM_SCHEMA},
        "instruction_items": {"type": "ARRAY", "items": _EVIDENCE_ITEM_SCHEMA},
        "condition_items": {"type": "ARRAY", "items": _EVIDENCE_ITEM_SCHEMA},
        "action_items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "description": {"type": "STRING"},
                    "priority": {"type": "STRING", "enum": ["high", "medium", "low"]},
                    "due_date": {"type": "STRING", "nullable": True},
                    "page": {"type": "INTEGER", "nullable": True},
                    "evidence": {"type": "STRING", "nullable": True},
                },
                "required": ["title", "description", "priority", "due_date", "page", "evidence"],
            },
        },
    },
    "required": [
        "category",
        "title",
        "summary",
        "deadline_items",
        "eligibility_items",
        "requirement_items",
        "document_items",
        "instruction_items",
        "condition_items",
        "action_items",
    ],
}

QA_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "answer": {"type": "STRING"},
        "not_found": {"type": "BOOLEAN"},
        "evidence": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "page": {"type": "INTEGER", "nullable": True},
                    "quote": {"type": "STRING"},
                },
                "required": ["page", "quote"],
            },
        },
    },
    "required": ["answer", "not_found", "evidence"],
}


def _read_gemini_config() -> tuple[str, str]:
    """Read GEMINI_API_KEY and GEMINI_MODEL strictly from backend environment / .env."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    # Normalize optional "models/" prefix if a user pasted it
    if model.startswith("models/"):
        model = model[len("models/"):]
    return api_key, model


def _is_key_configured(api_key: str) -> bool:
    placeholders = {"", "your_gemini_api_key_here", "your_key_here", "replace_me"}
    return api_key.lower() not in placeholders and len(api_key) >= 10


def _sanitize_error_text(text: str, api_key: str) -> str:
    cleaned = text or ""
    if api_key:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    cleaned = re.sub(r"AIza[0-9A-Za-z_\-]{10,}", "[REDACTED]", cleaned)
    return cleaned


def get_ai_status() -> Dict[str, Any]:
    api_key, model = _read_gemini_config()
    configured = _is_key_configured(api_key)
    if fitz is not None:
        pdf_engine = "pymupdf"
    elif shutil.which("pdftotext"):
        pdf_engine = "pdftotext"
    else:
        pdf_engine = "unavailable"
    return {
        "ai_configured": configured,
        "ai_provider": "gemini" if configured else "rule-based",
        "gemini_model": model if configured else None,
        "env_file_present": ENV_PATH.exists(),
        "pdf_engine": pdf_engine,
    }


def extract_pdf_pages(data: bytes) -> List[Dict[str, Any]]:
    """Extract per-page text from PDF bytes using PyMuPDF, falling back to pdftotext."""
    if fitz is not None:
        pdf = fitz.open(stream=data, filetype="pdf")
        pages: List[Dict[str, Any]] = []
        for idx, page in enumerate(pdf):
            page_text = (page.get_text("text") or "").strip()
            pages.append({"page": idx + 1, "text": page_text})
        pdf.close()
        return pages

    pdftotext_bin = shutil.which("pdftotext")
    if not pdftotext_bin:
        raise RuntimeError(
            "No PDF text extractor is installed. Install PyMuPDF (pip install PyMuPDF) or poppler-utils."
        )

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    try:
        proc = subprocess.run(
            [pdftotext_bin, "-layout", str(tmp_path), "-"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "pdftotext failed to parse PDF.")
        raw_pages = proc.stdout.split("\f")
        pages = []
        for idx, chunk in enumerate(raw_pages):
            cleaned = chunk.strip()
            if idx == len(raw_pages) - 1 and not cleaned and pages:
                continue
            pages.append({"page": idx + 1, "text": cleaned})
        return pages
    finally:
        tmp_path.unlink(missing_ok=True)


def split_text_to_pages(text: str) -> List[Dict[str, Any]]:
    """Keep existing [Page N] markers if present; otherwise store as page 1."""
    marker_re = re.compile(r"(?:^|\n)\s*\[Page\s+(\d+)\]\s*\n", flags=re.IGNORECASE)
    matches = list(marker_re.finditer(text))
    if not matches:
        return [{"page": 1, "text": text.strip()}]
    pages: List[Dict[str, Any]] = []
    for idx, match in enumerate(matches):
        page_num = int(match.group(1))
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        pages.append({"page": page_num, "text": text[start:end].strip()})
    return pages or [{"page": 1, "text": text.strip()}]


def format_pages_for_prompt(pages: List[Dict[str, Any]], max_chars: int = 38000) -> str:
    chunks: List[str] = []
    total = 0
    for page in pages:
        block = f"[Page {page['page']}]\n{page['text']}".strip()
        if total + len(block) > max_chars:
            remaining = max(0, max_chars - total)
            if remaining > 100:
                chunks.append(block[:remaining] + "\n...[truncated]")
            break
        chunks.append(block)
        total += len(block) + 2
    return "\n\n".join(chunks)


def _norm(s: str) -> str:
    txt = (s or "").lower()
    txt = txt.replace("\u2019", "'").replace("\u2018", "'")
    txt = txt.replace("\u201c", '"').replace("\u201d", '"')
    txt = txt.replace("\u2013", "-").replace("\u2014", "-")
    txt = txt.replace("\u2022", " ")
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _verify_evidence(
    quote: Optional[str],
    claimed_page: Optional[int],
    pages: List[Dict[str, Any]],
) -> tuple[Optional[int], Optional[str], bool]:
    """Validate page number and verify the supporting quote actually appears in document text."""
    page_map = {int(p["page"]): p["text"] for p in pages}
    norm_pages = {num: _norm(txt) for num, txt in page_map.items()}
    valid_page = claimed_page if (isinstance(claimed_page, int) and claimed_page in page_map) else None

    if not quote or not quote.strip():
        return None, None, False

    clean_quote = quote.strip().strip('"').strip("'")
    nq = _norm(clean_quote)
    if not nq:
        return None, None, False

    # 1. Exact substring match on the claimed page first
    if valid_page and nq in norm_pages.get(valid_page, ""):
        return valid_page, clean_quote, True

    # 2. Exact substring match on any other page (corrects wrong page attribution)
    for pnum, ntext in norm_pages.items():
        if nq in ntext:
            return pnum, clean_quote, True

    # 3. Handle ellipsis-shortened quotes (split on "..." and verify chunks appear on same page)
    if "..." in nq or "\u2026" in nq:
        chunks = [c.strip() for c in re.split(r"\.{3}|\u2026", nq) if len(c.strip()) >= 8]
        if chunks:
            search_order = ([valid_page] if valid_page else []) + [p for p in page_map if p != valid_page]
            for pnum in search_order:
                ntext = norm_pages.get(pnum, "")
                if all(chunk in ntext for chunk in chunks):
                    return pnum, clean_quote, True

    # 4. Significant token overlap fallback (>= 75% for quotes with >= 4 meaningful tokens)
    words = [w for w in re.findall(r"[a-z0-9]+", nq) if len(w) > 3]
    if len(words) >= 4:
        search_order = ([valid_page] if valid_page else []) + [p for p in page_map if p != valid_page]
        for pnum in search_order:
            ntext = norm_pages.get(pnum, "")
            hits = sum(1 for w in words if w in ntext)
            if hits / len(words) >= 0.75:
                return pnum, clean_quote, True

    # Unverified — do NOT invent or keep an unsupported page attribution
    return None, clean_quote, False


def _dedupe_evidence_items(items: List[EvidenceItem]) -> List[EvidenceItem]:
    seen = set()
    out: List[EvidenceItem] = []
    for item in items:
        key = _norm(item.text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


SOURCE_TYPE_LABELS: Dict[str, str] = {
    "pdf": "PDF",
    "email": "Email",
    "whatsapp": "WhatsApp message",
    "web": "Website",
    "text": "Pasted text",
}

MAX_TEXT_CHARS = 200000
CHUNK_CHAR_LIMIT = 24000
CHUNK_OVERLAP_CHARS = 1200


def normalize_source_type(source_type: Optional[str]) -> str:
    raw = (source_type or "text").strip().lower()
    if raw in SOURCE_TYPE_LABELS:
        return raw
    if "mail" in raw:
        return "email"
    if "whatsapp" in raw or "chat" in raw:
        return "whatsapp"
    if "web" in raw or "url" in raw or "site" in raw:
        return "web"
    if "pdf" in raw:
        return "pdf"
    return "text"


def detect_source_type(text: str, title: str = "", url: str = "") -> str:
    """Heuristically classify shared/pasted text without modifying it."""
    u = (url or "").lower()
    if "mail.google.com" in u:
        return "email"
    if "web.whatsapp.com" in u or "whatsapp.com" in u:
        return "whatsapp"
    head = "\n".join((text or "").splitlines()[:8]).lower()
    if re.search(r"^(from|to|subject|cc|date):", head, flags=re.M) or (
        "subject:" in head and "from:" in head
    ):
        return "email"
    if re.search(r"\[\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}", text or "") or (
        "forwarded" in head and "whatsapp" in (text or "").lower()
    ):
        return "whatsapp"
    if url and url.strip().startswith(("http://", "https://")):
        return "web"
    return "text"


def chunk_pages_for_analysis(
    pages: List[Dict[str, Any]],
    chunk_char_limit: int = CHUNK_CHAR_LIMIT,
    overlap_chars: int = CHUNK_OVERLAP_CHARS,
) -> List[List[Dict[str, Any]]]:
    """Split long documents into overlapping chunks without silently dropping content."""
    full_len = sum(len(p.get("text", "")) for p in pages)
    if full_len <= chunk_char_limit:
        return [pages]

    # Single-block (non-paginated or single huge page) -> split on paragraph/line boundaries
    chunks: List[List[Dict[str, Any]]] = []
    current_pages: List[Dict[str, Any]] = []
    current_len = 0

    for page in pages:
        pnum = int(page["page"])
        text = page.get("text", "")
        if len(text) <= chunk_char_limit:
            if current_pages and current_len + len(text) > chunk_char_limit:
                chunks.append(current_pages)
                current_pages = []
                current_len = 0
            current_pages.append({"page": pnum, "text": text})
            current_len += len(text)
        else:
            if current_pages:
                chunks.append(current_pages)
                current_pages = []
                current_len = 0
            start = 0
            tlen = len(text)
            while start < tlen:
                end = min(tlen, start + chunk_char_limit)
                if end < tlen:
                    # Prefer splitting cleanly at paragraph or line boundary
                    nl = text.rfind("\n\n", start + chunk_char_limit // 2, end)
                    if nl == -1:
                        nl = text.rfind("\n", start + chunk_char_limit // 2, end)
                    if nl != -1:
                        end = nl
                piece = text[start:end].strip()
                if piece:
                    chunks.append([{"page": pnum, "text": piece}])
                if end >= tlen:
                    break
                start = max(start + 1, end - overlap_chars)

    if current_pages:
        chunks.append(current_pages)
    return chunks or [pages]


def _validate_analysis_evidence(
    raw: Dict[str, Any],
    pages: List[Dict[str, Any]],
    *,
    is_paginated: bool = True,
) -> tuple[StructuredAnalysis, Dict[str, int]]:
    """Parse with Pydantic and verify all page/evidence citations against real text."""
    category = raw.get("category") or "Other"
    if category not in VALID_CATEGORIES:
        matched = next((c for c in VALID_CATEGORIES if c.lower() == str(category).lower()), None)
        category = matched or "Other"

    verified_count = 0
    total_count = 0

    def norm_evidence_list(items: Any, kind: Optional[str] = None) -> List[EvidenceItem]:
        nonlocal verified_count, total_count
        out: List[EvidenceItem] = []
        if not isinstance(items, list):
            return out
        for it in items:
            if isinstance(it, str):
                text, page, ev = it.strip(), None, it.strip()
            elif isinstance(it, dict):
                text = str(it.get("text") or "").strip()
                page = it.get("page") if isinstance(it.get("page"), int) else None
                ev = str(it.get("evidence") or "").strip() or None
            else:
                continue
            if not text:
                continue
            v_page, v_ev, ok = _verify_evidence(ev or text, page, pages)
            if not is_paginated:
                v_page = None
            total_count += 1
            if ok:
                verified_count += 1
            out.append(EvidenceItem(text=text, page=v_page, evidence=v_ev, verified=ok, kind=kind))
        return out

    deadlines: List[DeadlineItem] = []
    seen_deadlines = set()
    for it in raw.get("deadline_items") or raw.get("deadlines") or []:
        if isinstance(it, str):
            text, date, page, ev = it.strip(), it.strip(), None, it.strip()
        elif isinstance(it, dict):
            text = str(it.get("text") or it.get("description") or it.get("date") or "").strip()
            date = str(it.get("date")).strip() if it.get("date") else None
            page = it.get("page") if isinstance(it.get("page"), int) else None
            ev = str(it.get("evidence") or "").strip() or None
        else:
            continue
        if not text:
            continue
        dkey = (_norm(date or text), _norm(text))
        if dkey in seen_deadlines:
            continue
        seen_deadlines.add(dkey)
        v_page, v_ev, ok = _verify_evidence(ev or text, page, pages)
        if not is_paginated:
            v_page = None
        total_count += 1
        if ok:
            verified_count += 1
        deadlines.append(DeadlineItem(text=text, date=date, page=v_page, evidence=v_ev, verified=ok))

    # Merge explicit document_items and requirement_items cleanly without duplicates
    # so existing UI card displays both required documents and other requirements.
    doc_items = norm_evidence_list(raw.get("document_items"), kind="document")
    req_items = norm_evidence_list(raw.get("requirement_items") or raw.get("requirements"), kind="requirement")
    combined_requirements = _dedupe_evidence_items(doc_items + req_items)

    actions: List[ActionItem] = []
    for it in raw.get("action_items") or raw.get("actions") or []:
        if isinstance(it, str):
            title, desc, priority, due, page, ev = it.strip(), "", "medium", None, None, it.strip()
        elif isinstance(it, dict):
            title = str(it.get("title") or it.get("text") or "").strip()
            desc = str(it.get("description") or "").strip()
            priority = str(it.get("priority") or "medium").lower()
            if priority not in {"high", "medium", "low"}:
                priority = "medium"
            due = str(it.get("due_date")).strip() if it.get("due_date") else None
            page = it.get("page") if isinstance(it.get("page"), int) else None
            ev = str(it.get("evidence") or "").strip() or None
        else:
            continue
        if not title:
            continue
        v_page, v_ev, ok = _verify_evidence(ev, page, pages) if ev else (None, None, False)
        if not is_paginated:
            v_page = None
        if ev:
            total_count += 1
            if ok:
                verified_count += 1
        actions.append(
            ActionItem(
                title=title,
                description=desc,
                priority=priority,  # type: ignore[arg-type]
                due_date=due,
                page=v_page,
                evidence=v_ev,
                verified=ok,
            )
        )

    analysis = StructuredAnalysis(
        category=category,
        title=str(raw.get("title") or "Untitled Document").strip()[:160],
        summary=str(raw.get("summary") or "").strip(),
        deadline_items=deadlines,
        eligibility_items=_dedupe_evidence_items(
            norm_evidence_list(raw.get("eligibility_items") or raw.get("eligibility"), kind="eligibility")
        ),
        requirement_items=combined_requirements,
        instruction_items=_dedupe_evidence_items(
            norm_evidence_list(raw.get("instruction_items") or raw.get("instructions"), kind="instruction")
        ),
        condition_items=_dedupe_evidence_items(
            norm_evidence_list(raw.get("condition_items") or raw.get("important_conditions"), kind="condition")
        ),
        action_items=actions,
    )
    return analysis, {"verified_count": verified_count, "total_count": total_count}


def _extract_json_object(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, flags=re.S)
    if match:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise GeminiAPIError("invalid_response", "Gemini returned malformed JSON. Please retry.")


def _map_http_error(resp: httpx.Response, api_key: str, model: str) -> GeminiAPIError:
    status = resp.status_code
    err_status = ""
    err_msg = ""
    try:
        body = resp.json()
        err = body.get("error") or {}
        err_status = str(err.get("status") or "")
        err_msg = _sanitize_error_text(str(err.get("message") or ""), api_key)
    except Exception:
        err_msg = _sanitize_error_text(resp.text[:240], api_key)

    low_msg = err_msg.lower()
    if status == 400 and ("api key" in low_msg or "api_key" in low_msg or "invalid key" in low_msg):
        return GeminiAPIError(
            "invalid_key",
            "Invalid GEMINI_API_KEY. Verify the key saved in backend/.env and restart the server.",
            status_code=status,
            retryable=False,
        )
    if status == 401 or err_status == "UNAUTHENTICATED":
        return GeminiAPIError(
            "invalid_key",
            "Gemini API authentication failed. Check GEMINI_API_KEY in backend/.env.",
            status_code=status,
            retryable=False,
        )
    if status == 403 or err_status == "PERMISSION_DENIED":
        return GeminiAPIError(
            "permission_denied",
            "Gemini API access denied for this key. Ensure the Generative Language API is enabled and key restrictions allow this request.",
            status_code=status,
            retryable=False,
        )
    if status == 404 or err_status == "NOT_FOUND":
        hint = f" ({err_msg[:180]})" if err_msg else ""
        return GeminiAPIError(
            "model_not_found",
            f"Configured GEMINI_MODEL ('{model}') is unavailable for this API key{hint}",
            status_code=status,
            retryable=False,
        )
    if status == 429 or err_status == "RESOURCE_EXHAUSTED":
        return GeminiAPIError(
            "quota_exceeded",
            "Gemini API quota or rate limit exceeded. Wait briefly or check your Google AI Studio quota.",
            status_code=status,
            retryable=True,
        )
    if status in {500, 502, 503, 504}:
        return GeminiAPIError(
            "service_unavailable",
            f"Gemini API is temporarily unavailable (HTTP {status}). Please try again shortly.",
            status_code=status,
            retryable=True,
        )
    summary = f" ({err_msg[:140]})" if err_msg else ""
    return GeminiAPIError(
        "api_error",
        f"Gemini API request failed with HTTP {status}{summary}.",
        status_code=status,
        retryable=False,
    )


def _call_gemini(
    prompt: str,
    system_instruction: str,
    *,
    response_schema: Optional[Dict[str, Any]] = None,
    json_mode: bool = True,
    max_output_tokens: int = 4096,
    timeout_s: float = 45.0,
) -> str:
    """Call official Gemini REST API using x-goog-api-key header (never query param)."""
    api_key, model = _read_gemini_config()
    if not _is_key_configured(api_key):
        raise GeminiAPIError(
            "missing_key",
            "GEMINI_API_KEY is not configured in backend/.env.",
            retryable=False,
        )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }

    def build_payload(use_schema: bool) -> Dict[str, Any]:
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.1,
            "maxOutputTokens": max_output_tokens,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
            if use_schema and response_schema is not None:
                gen_cfg["responseSchema"] = response_schema
        return {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }

    use_schema = response_schema is not None
    attempts = 2
    last_error: Optional[GeminiAPIError] = None

    for attempt in range(attempts):
        try:
            with httpx.Client(timeout=timeout_s) as client:
                resp = client.post(url, headers=headers, json=build_payload(use_schema))
        except httpx.TimeoutException:
            last_error = GeminiAPIError(
                "timeout",
                "Gemini API request timed out. Please try again.",
                retryable=True,
            )
            if attempt + 1 < attempts:
                time.sleep(0.8)
                continue
            raise last_error
        except httpx.RequestError as exc:
            msg = _sanitize_error_text(str(exc), api_key)
            raise GeminiAPIError(
                "network_error",
                f"Could not connect to Gemini API ({msg[:120]}).",
                retryable=True,
            )

        if resp.status_code >= 400:
            err = _map_http_error(resp, api_key, model)
            # If model rejected responseSchema with 400 (non-key issue), retry once without schema
            if resp.status_code == 400 and use_schema and err.code != "invalid_key":
                use_schema = False
                continue
            if err.status_code in {502, 503, 504} and attempt + 1 < attempts:
                time.sleep(0.8)
                last_error = err
                continue
            raise err

        data = resp.json()
        block_reason = (data.get("promptFeedback") or {}).get("blockReason")
        if block_reason:
            raise GeminiAPIError(
                "blocked_response",
                f"Gemini declined to process this document ({block_reason}).",
                retryable=False,
            )
        candidates = data.get("candidates") or []
        if not candidates:
            raise GeminiAPIError(
                "blocked_response",
                "Gemini returned no response candidates for this request.",
                retryable=False,
            )
        cand = candidates[0]
        finish_reason = cand.get("finishReason")
        if finish_reason in {"SAFETY", "RECITATION", "PROHIBITED_CONTENT"}:
            raise GeminiAPIError(
                "blocked_response",
                f"Gemini response was stopped due to safety policy ({finish_reason}).",
                retryable=False,
            )
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        if not text:
            raise GeminiAPIError(
                "invalid_response",
                "Gemini returned empty content. Please retry.",
                retryable=True,
            )
        return text

    raise last_error or GeminiAPIError("api_error", "Gemini API request failed.")


def test_gemini_connection() -> Dict[str, Any]:
    """Perform a lightweight live API check without ever exposing GEMINI_API_KEY."""
    api_key, model = _read_gemini_config()
    if not _is_key_configured(api_key):
        return {
            "ok": False,
            "provider": "rule-based",
            "model": None,
            "error": {
                "code": "missing_key",
                "message": "GEMINI_API_KEY is not configured in backend/.env.",
                "retryable": False,
            },
        }
    start = time.monotonic()
    try:
        reply = _call_gemini(
            "Respond with valid JSON: {\"status\": \"ok\"}",
            "You are a connectivity check. Return JSON only.",
            json_mode=True,
            max_output_tokens=64,
            timeout_s=20.0,
        )
        latency_ms = int((time.monotonic() - start) * 1000)
        return {
            "ok": True,
            "provider": "gemini",
            "model": model,
            "latency_ms": latency_ms,
            "message": "Gemini API connection verified successfully.",
            "sample_response": reply[:80],
        }
    except GeminiAPIError as exc:
        return {
            "ok": False,
            "provider": "gemini",
            "model": model,
            "latency_ms": int((time.monotonic() - start) * 1000),
            "error": exc.to_dict(),
        }


def _detect_category(text: str) -> str:
    low = text.lower()
    head = "\n".join(text.splitlines()[:4]).lower()
    keywords = {
        "Internship": ("internship", "intern ", "interns ", "stipend", "summer intern", "pre-placement"),
        "Scholarship": ("scholarship", "fellowship", "financial aid", "tuition waiver", "merit-cum-means", "grant"),
        "Job": ("job opening", "hiring", "salary", "ctc", "full-time", "recruitment", "vacancy", "role:", "software engineer"),
        "College Circular": ("circular", "notice", "hod", "principal", "students are hereby", "campus notice", "controller of examinations"),
        "Government Scheme": ("ministry", "government scheme", "yojana", "beneficiary", "subsidy", "citizen portal", "govt of"),
        "Academic / Exam": ("examination registration", "end-semester exam", "hall ticket", "syllabus", "timetable", "revaluation", "mid-term"),
        "Event / Hackathon": ("hackathon", "workshop", "seminar", "symposium", "conference", "prize pool", "competition"),
    }
    scores: Dict[str, int] = {}
    for cat, words in keywords.items():
        body_hits = sum(1 for w in words if w in low)
        head_hits = sum(3 for w in words if w in head)
        scores[cat] = body_hits + head_hits
    best_cat, best_score = max(scores.items(), key=lambda kv: kv[1])
    return best_cat if best_score > 0 else "Other"


def _rule_based_analyze(
    pages: List[Dict[str, Any]],
    filename: str,
    user_profile: Optional[Dict[str, Any]] = None,
    *,
    is_paginated: bool = True,
    source_type: str = "pdf",
) -> Dict[str, Any]:
    full_text = "\n\n".join(p["text"] for p in pages)
    category = _detect_category(full_text)
    first_line = next((ln.strip() for ln in full_text.splitlines() if len(ln.strip()) > 6), filename)
    title = first_line[:120]

    deadlines: List[DeadlineItem] = []
    seen_deadlines = set()
    eligibility: List[EvidenceItem] = []
    seen_elig = set()
    requirements: List[EvidenceItem] = []
    seen_req = set()
    instructions: List[EvidenceItem] = []
    seen_inst = set()
    conditions: List[EvidenceItem] = []
    seen_cond = set()
    actions: List[ActionItem] = []
    seen_act = set()

    deadline_kw = ("deadline", "last date", "before", "by ", "due", "closes", "closing", "ends on", "apply by", "submit by", "exam date", "starts on")
    elig_kw = ("eligib", "cgpa", "gpa", "backlog", "qualification", "criteria", "minimum", "must be", "only for", "open to", "branch", "percentage", "age limit", "income")
    doc_kw = ("resume", "cv", "transcript", "certificate", "document", "id proof", "marksheet", "photo", "passport", "aadhaar", "letter of recommendation", "lor", "sop", "portfolio", "bonafide", "income proof", "passbook", "receipt")
    inst_kw = ("how to apply", "step ", "visit ", "portal", "email", "fill out", "sign in", "log in", "login", "send to", "submit online", "format", "attach", "instructions", "link:", "http", "responsible", "assigned to", "please ensure")
    cond_kw = ("note:", "important", "mandatory", "strictly", "disqualif", "incomplete", "late submission", "subject to", "terms", "condition", "penalty", "not allowed", "required", "must not", "fee", "bond", "warning", "urgent")
    act_kw = ("submit", "apply", "register", "upload", "attach", "prepare", "complete", "send", "bring", "verify", "download", "fill", "contact", "attend", "review", "confirm", "reply", "share")

    for page in pages:
        pnum = int(page["page"]) if is_paginated else None
        for raw_line in page["text"].splitlines():
            line = raw_line.strip(" \t•-*–—")
            if len(line) < 6:
                continue
            low = line.lower()

            dates_found = DATE_PATTERN.findall(line)
            if dates_found and (any(k in low for k in deadline_kw) or len(deadlines) < 12):
                for dt in dates_found:
                    key = (dt.lower(), pnum)
                    if key not in seen_deadlines:
                        seen_deadlines.add(key)
                        deadlines.append(
                            DeadlineItem(text=line[:220], date=dt, page=pnum, evidence=line[:260], verified=True)
                        )

            if any(k in low for k in elig_kw) and low not in seen_elig and len(eligibility) < 12:
                seen_elig.add(low)
                eligibility.append(EvidenceItem(text=line[:240], page=pnum, evidence=line[:260], verified=True, kind="eligibility"))

            if any(k in low for k in doc_kw) and low not in seen_req and len(requirements) < 12:
                seen_req.add(low)
                requirements.append(EvidenceItem(text=line[:240], page=pnum, evidence=line[:260], verified=True, kind="document"))

            if any(k in low for k in inst_kw) and low not in seen_inst and len(instructions) < 12:
                seen_inst.add(low)
                kind = "responsibility" if any(k in low for k in ("responsible", "assigned to")) else "instruction"
                instructions.append(EvidenceItem(text=line[:240], page=pnum, evidence=line[:260], verified=True, kind=kind))

            if any(k in low for k in cond_kw) and low not in seen_cond and len(conditions) < 12:
                seen_cond.add(low)
                conditions.append(EvidenceItem(text=line[:240], page=pnum, evidence=line[:260], verified=True, kind="condition"))

            if any(k in low for k in act_kw) and low not in seen_act and len(actions) < 10:
                seen_act.add(low)
                due = dates_found[0] if dates_found else None
                prio: Literal["high", "medium", "low"] = (
                    "high"
                    if (due or any(w in low for w in ("mandatory", "must", "deadline", "last date", "submit", "apply", "urgent")))
                    else "medium"
                )
                desc = (
                    f"Extracted from Page {pnum}. Verify exact wording before acting."
                    if pnum is not None
                    else f"Extracted from {SOURCE_TYPE_LABELS.get(source_type, 'content')}. Verify exact wording before acting."
                )
                actions.append(
                    ActionItem(
                        title=line[:140],
                        description=desc,
                        priority=prio,
                        due_date=due,
                        page=pnum,
                        evidence=line[:260],
                        verified=True,
                    )
                )

    profile_note = ""
    if user_profile and any(user_profile.get(k) for k in ("role", "branch", "year")):
        parts = [str(user_profile.get(k)).strip() for k in ("role", "branch", "year") if user_profile.get(k)]
        profile_note = f" Checklist tagged for your profile ({', '.join(parts)})."

    src_label = SOURCE_TYPE_LABELS.get(source_type, "content")
    summary_parts = [f"Source: {src_label}. Detected category: {category}."]
    if deadlines:
        summary_parts.append(f"Found {len(deadlines)} date reference(s)")
    if eligibility:
        summary_parts.append(f"{len(eligibility)} eligibility/condition line(s)")
    if requirements:
        summary_parts.append(f"{len(requirements)} required item(s)")
    if actions:
        summary_parts.append(f"{len(actions)} suggested action(s)")
    summary = " ".join(summary_parts).rstrip(".") + "."

    total_items = len(deadlines) + len(eligibility) + len(requirements) + len(instructions) + len(conditions) + len(actions)
    cite_note = "with its page number" if is_paginated else "with its exact supporting quote"
    return {
        "category": category,
        "title": title,
        "summary": summary,
        "deadline_items": [d.model_dump() for d in deadlines],
        "eligibility_items": [e.model_dump() for e in eligibility],
        "requirement_items": [r.model_dump() for r in requirements],
        "instruction_items": [i.model_dump() for i in instructions],
        "condition_items": [c.model_dump() for c in conditions],
        "action_items": [a.model_dump() for a in actions],
        "analysis_mode": "rule-based",
        "verification_summary": {"verified_count": total_items, "total_count": total_items},
        "notice": (
            f"Rule-based extraction mode (configure GEMINI_API_KEY in backend/.env for Gemini AI). "
            f"Every item below is quoted directly from the source {cite_note}. "
            "Always verify details against the original source." + profile_note
        ),
    }


def _merge_chunk_analyses(
    results: List[tuple[StructuredAnalysis, Dict[str, int]]],
    fallback_title: str,
) -> tuple[StructuredAnalysis, Dict[str, int]]:
    """Combine chunked Gemini analyses cleanly with strict deduplication."""
    primary = results[0][0]
    cat_counts: Dict[str, int] = {}
    for res, _ in results:
        if res.category and res.category != "Other":
            cat_counts[res.category] = cat_counts.get(res.category, 0) + 1
    best_cat = max(cat_counts.items(), key=lambda kv: kv[1])[0] if cat_counts else primary.category

    summaries = [r.summary.strip() for r, _ in results if r.summary and r.summary.strip()]
    merged_summary = " ".join(dict.fromkeys(summaries))[:1200]

    # Deduplicate deadlines by (normalized date, normalized text prefix)
    deadlines: List[DeadlineItem] = []
    seen_dead = set()
    for res, _ in results:
        for d in res.deadline_items:
            key = (_norm(d.date or ""), _norm(d.text)[:80])
            alt_key = _norm(d.date or "")
            if key in seen_dead:
                continue
            if alt_key and any(_norm(ex.date or "") == alt_key and _norm(ex.evidence or "") == _norm(d.evidence or "") for ex in deadlines):
                continue
            seen_dead.add(key)
            deadlines.append(d)

    def merge_ev(getter) -> List[EvidenceItem]:
        all_items: List[EvidenceItem] = []
        for res, _ in results:
            all_items.extend(getter(res))
        return _dedupe_evidence_items(all_items)

    actions: List[ActionItem] = []
    seen_act = set()
    for res, _ in results:
        for a in res.action_items:
            key = _norm(a.title)
            if not key or key in seen_act:
                continue
            seen_act.add(key)
            actions.append(a)

    merged_ver = {
        "verified_count": sum(v["verified_count"] for _, v in results),
        "total_count": sum(v["total_count"] for _, v in results),
    }

    title = primary.title if primary.title and primary.title != "Untitled Document" else fallback_title
    return (
        StructuredAnalysis(
            category=best_cat,
            title=title[:160],
            summary=merged_summary,
            deadline_items=deadlines,
            eligibility_items=merge_ev(lambda r: r.eligibility_items),
            requirement_items=merge_ev(lambda r: r.requirement_items),
            instruction_items=merge_ev(lambda r: r.instruction_items),
            condition_items=merge_ev(lambda r: r.condition_items),
            action_items=actions,
        ),
        merged_ver,
    )


def analyze_document_pages(
    pages: List[Dict[str, Any]],
    filename: str,
    user_profile: Optional[Dict[str, Any]] = None,
    *,
    source_type: str = "pdf",
    is_paginated: Optional[bool] = None,
) -> Dict[str, Any]:
    """Run Gemini structured intelligence across PDFs, emails, WhatsApp messages, web & long text."""
    norm_source = normalize_source_type(source_type)
    if is_paginated is None:
        is_paginated = norm_source == "pdf" or len(pages) > 1
    src_label = SOURCE_TYPE_LABELS.get(norm_source, "Document")

    status = get_ai_status()
    if not status["ai_configured"]:
        return _rule_based_analyze(
            pages, filename, user_profile, is_paginated=is_paginated, source_type=norm_source
        )

    chunks = chunk_pages_for_analysis(pages)
    total_chunks = len(chunks)
    profile_json = json.dumps(user_profile or {}, ensure_ascii=False)

    page_rule = (
        "4. For EVERY item, `page` MUST be the exact integer N from its [Page N] marker, and `evidence` MUST be a short, exact verbatim quote copied directly from that page."
        if is_paginated
        else "4. This source is NOT paginated (do NOT invent page numbers!). Set `page` to `null` for EVERY item, and put a short, exact verbatim supporting quote from the text inside `evidence`."
    )

    system_instruction = (
        "You are ActionLens, a universal, strict, evidence-backed intelligence engine. "
        "Analyze ANY content type: PDFs, emails, WhatsApp messages, web articles, notices, circulars, "
        "internships, jobs, scholarships, government schemes, project updates, or announcements.\n"
        "NON-NEGOTIABLE RULES:\n"
        "1. Use ONLY information explicitly stated in the provided content.\n"
        "2. NEVER invent, guess, infer, or extrapolate deadlines, dates, eligibility rules, fees, links, responsibilities, or documents.\n"
        "3. If a section is not mentioned in the provided content, return an empty array [].\n"
        f"{page_rule}\n"
        "5. Clearly extract relevant facts into:\n"
        "   - `title`: concise factual title/subject from the content.\n"
        "   - `summary`: main purpose and key important information (2-4 factual sentences grounded only in the text).\n"
        "   - `deadline_items`: deadlines, dates, meeting times, response windows.\n"
        "   - `eligibility_items`: eligibility rules, qualifications, target audience, or conditions for participation.\n"
        "   - `document_items`: specific documents, forms, IDs, files, certificates, or attachments needed.\n"
        "   - `requirement_items`: other non-document requirements or prerequisites.\n"
        "   - `instruction_items`: step-by-step instructions, how to respond/apply/submit, AND explicit responsibilities (prefix responsibility text with 'Responsibility: ' when someone is assigned something).\n"
        "   - `condition_items`: important warnings, risks, fees, penalties, rules, or caveats.\n"
        "   - `action_items`: concrete actionable tasks ordered by urgency.\n"
        "6. Do NOT invent eligibility claims from the user profile; use the profile only to prioritize task wording."
    )

    try:
        chunk_results: List[tuple[StructuredAnalysis, Dict[str, int]]] = []
        for idx, chunk_pages in enumerate(chunks, start=1):
            formatted_doc = (
                format_pages_for_prompt(chunk_pages, max_chars=CHUNK_CHAR_LIMIT + 4000)
                if is_paginated
                else "\n\n".join(p.get("text", "") for p in chunk_pages)[: CHUNK_CHAR_LIMIT + 4000]
            )
            chunk_header = (
                f"Chunk {idx} of {total_chunks} from a long {src_label.lower()}. Extract every relevant fact in this chunk without skipping details."
                if total_chunks > 1
                else f"Source type: {src_label}."
            )
            prompt = f"""Analyze the following {src_label.lower()} (title/filename: {filename}).
{chunk_header}
Optional user profile (do NOT invent eligibility claims from this):
{profile_json}

Return valid JSON matching the schema.

CONTENT:
{formatted_doc}"""

            raw_text = _call_gemini(
                prompt,
                system_instruction,
                response_schema=ANALYSIS_RESPONSE_SCHEMA,
                json_mode=True,
                max_output_tokens=4096,
                timeout_s=55.0,
            )
            parsed_json = _extract_json_object(raw_text)
            validated, ver_summary = _validate_analysis_evidence(
                parsed_json, chunk_pages, is_paginated=is_paginated
            )
            chunk_results.append((validated, ver_summary))

        if len(chunk_results) == 1:
            final_analysis, ver_summary = chunk_results[0]
        else:
            final_analysis, ver_summary = _merge_chunk_analyses(chunk_results, filename)

        result = final_analysis.model_dump()
        result["analysis_mode"] = "gemini"
        result["verification_summary"] = ver_summary
        result["chunk_count"] = total_chunks
        v_cnt = ver_summary["verified_count"]
        t_cnt = ver_summary["total_count"]
        chunk_note = f" across {total_chunks} chunks" if total_chunks > 1 else ""
        result["notice"] = (
            f"Analyzed {src_label} with Gemini ({status['gemini_model']}){chunk_note}. "
            f"{v_cnt}/{t_cnt} citations verified directly against the provided content. "
            "Always confirm critical deadlines and rules against the original source."
        )
        return result
    except GeminiAPIError as exc:
        fallback = _rule_based_analyze(
            pages, filename, user_profile, is_paginated=is_paginated, source_type=norm_source
        )
        fallback["ai_error"] = exc.to_dict()
        fallback["notice"] = (
            f"Gemini analysis failed: {exc.user_message} Showing verified rule-based extraction instead."
        )
        return fallback
    except (ValueError, ValidationError) as exc:
        fallback = _rule_based_analyze(
            pages, filename, user_profile, is_paginated=is_paginated, source_type=norm_source
        )
        fallback["ai_error"] = {
            "code": "invalid_response",
            "message": "Gemini response failed validation.",
            "retryable": True,
        }
        fallback["notice"] = (
            f"Gemini returned an unexpected structure ({exc}). Showing verified rule-based extraction instead."
        )
        return fallback


def _rule_based_answer(question: str, pages: List[Dict[str, Any]], *, is_paginated: bool = True) -> Dict[str, Any]:
    stop_words = {
        "what", "when", "where", "which", "that", "this", "with", "from", "have", "does",
        "will", "about", "there", "their", "your", "should", "could", "would", "need",
        "tell", "please", "into", "more", "than", "then", "them", "they", "also",
    }
    terms = [
        w.lower()
        for w in re.findall(r"[A-Za-z0-9]+", question)
        if len(w) > 2 and w.lower() not in stop_words
    ]
    if not terms:
        terms = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", question) if len(w) > 1]

    scored: List[tuple[int, Optional[int], str]] = []
    for page in pages:
        pnum = int(page["page"]) if is_paginated else None
        for raw_line in page["text"].splitlines():
            line = raw_line.strip()
            if len(line) < 5:
                continue
            low = line.lower()
            score = sum(1 for t in terms if t in low)
            if score > 0:
                scored.append((score, pnum, line[:280]))

    scored.sort(key=lambda item: (-item[0], item[1] or 0))
    top = scored[:5]

    if not top:
        return {
            "answer": "Not mentioned in the provided content.",
            "evidence": [],
            "not_found": True,
            "analysis_mode": "rule-based",
            "note": "Keyword-based search mode (configure GEMINI_API_KEY in backend/.env for AI Q&A).",
        }

    evidence = [{"page": pnum, "quote": quote, "verified": True} for _, pnum, quote in top]
    answer_lines = [
        f"• {quote} (Page {pnum})" if pnum is not None else f"• {quote}"
        for _, pnum, quote in top[:4]
    ]
    return {
        "answer": "Relevant excerpts found in the provided content:\n" + "\n".join(answer_lines),
        "evidence": evidence,
        "not_found": False,
        "analysis_mode": "rule-based",
        "note": "Keyword-based grounded answer. Configure GEMINI_API_KEY in backend/.env for natural-language AI answers.",
    }


def answer_document_question(
    question: str,
    pages: List[Dict[str, Any]],
    filename: str,
    *,
    is_paginated: bool = True,
    structured_context: Optional[Dict[str, Any]] = None,
    chat_history: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    status = get_ai_status()
    if not status["ai_configured"]:
        return _rule_based_answer(question, pages, is_paginated=is_paginated)

    formatted_doc = (
        format_pages_for_prompt(pages, max_chars=52000)
        if is_paginated
        else "\n\n".join(p.get("text", "") for p in pages)[:52000]
    )
    cite_rule = (
        "3. Every entry in `evidence` must include the integer `page` from [Page N] and an EXACT verbatim `quote` copied directly from that page."
        if is_paginated
        else "3. This source is NOT paginated — set `page` to `null` for EVERY evidence entry (never invent page numbers) and copy an EXACT verbatim `quote` from the content."
    )
    system_instruction = (
        "You are ActionLens's strictly grounded document-aware AI chatbot. "
        "Answer the user's question using ONLY the provided document content and its verified extracted summary.\n"
        "STRICT RULES:\n"
        "1. NEVER invent, assume, or bring in outside knowledge or facts from any other document.\n"
        "2. If the document does not explicitly contain the answer, set `not_found` to true and clearly say 'Not mentioned in the provided document.'\n"
        f"{cite_rule}\n"
        "4. Write a clear, conversational, helpful answer grounded in the document."
    )

    context_block = ""
    if structured_context:
        compact_ctx = {
            "title": structured_context.get("title"),
            "category": structured_context.get("category"),
            "source_type": structured_context.get("source_type"),
            "summary": structured_context.get("summary"),
            "deadlines": structured_context.get("deadlines", []),
            "eligibility": structured_context.get("eligibility", []),
            "requirements": structured_context.get("requirements", []),
            "instructions": structured_context.get("instructions", []),
            "important_conditions": structured_context.get("important_conditions", []),
        }
        context_block = f"\nEXTRACTED STRUCTURED SUMMARY FOR THIS DOCUMENT:\n{json.dumps(compact_ctx, ensure_ascii=False)}\n"

    history_block = ""
    if chat_history:
        # chat_history is newest-first from DB; reverse to chronological for last 5 turns
        recent = list(reversed(chat_history[:5]))
        turns = "\n".join(
            f"User: {t.get('question', '')}\nAssistant: {t.get('answer', '')}"
            for t in recent
            if t.get("question") and t.get("answer")
        )
        if turns:
            history_block = f"\nRECENT CONVERSATION ON THIS DOCUMENT:\n{turns}\n"

    prompt = f"""Document: {filename}
{context_block}{history_block}
Current user question: {question}

Return valid JSON matching the schema.

CONTENT:
{formatted_doc}"""

    try:
        raw_text = _call_gemini(
            prompt,
            system_instruction,
            response_schema=QA_RESPONSE_SCHEMA,
            json_mode=True,
            max_output_tokens=1536,
            timeout_s=35.0,
        )
        parsed = _extract_json_object(raw_text)
        ev_list: List[Dict[str, Any]] = []
        for it in parsed.get("evidence") or []:
            if not isinstance(it, dict):
                continue
            quote = str(it.get("quote") or "").strip()
            page = it.get("page") if isinstance(it.get("page"), int) else None
            if not quote:
                continue
            v_page, v_quote, ok = _verify_evidence(quote, page, pages)
            if not is_paginated:
                v_page = None
            ev_list.append({"page": v_page, "quote": v_quote or quote, "verified": ok})
        qa = QAResult(
            answer=str(parsed.get("answer") or "Not mentioned in the provided content.").strip(),
            evidence=[QAEvidence(**e) for e in ev_list],
            not_found=bool(parsed.get("not_found", False)),
        )
        verified_ev = sum(1 for e in qa.evidence if e.verified)
        return {
            "answer": qa.answer,
            "evidence": [e.model_dump() for e in qa.evidence],
            "not_found": qa.not_found,
            "analysis_mode": "gemini",
            "note": (
                f"Answered by Gemini ({status['gemini_model']}) — "
                f"{verified_ev}/{len(qa.evidence)} citation(s) verified against the provided content."
            ),
        }
    except GeminiAPIError as exc:
        fallback = _rule_based_answer(question, pages, is_paginated=is_paginated)
        fallback["ai_error"] = exc.to_dict()
        fallback["note"] = (
            f"Gemini Q&A failed: {exc.user_message} Showing grounded keyword matches instead."
        )
        return fallback
    except (ValueError, ValidationError) as exc:
        fallback = _rule_based_answer(question, pages, is_paginated=is_paginated)
        fallback["ai_error"] = {
            "code": "invalid_response",
            "message": "Gemini Q&A returned an unexpected structure.",
            "retryable": True,
        }
        fallback["note"] = (
            f"Gemini Q&A returned an unexpected format ({exc}). Showing grounded keyword matches instead."
        )
        return fallback
