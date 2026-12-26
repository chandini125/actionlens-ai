from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_DEFAULT_DB_PATH = Path(__file__).resolve().parent / "actionlens.db"
DB_PATH = Path(os.getenv("DB_PATH", str(_DEFAULT_DB_PATH))).expanduser()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                email TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users(LOWER(username));
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users(LOWER(email));

            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                filename TEXT NOT NULL,
                source_type TEXT NOT NULL DEFAULT 'text',
                category TEXT NOT NULL DEFAULT 'Other',
                title TEXT,
                summary TEXT NOT NULL DEFAULT '',
                deadlines_json TEXT NOT NULL DEFAULT '[]',
                eligibility_json TEXT NOT NULL DEFAULT '[]',
                requirements_json TEXT NOT NULL DEFAULT '[]',
                instructions_json TEXT NOT NULL DEFAULT '[]',
                conditions_json TEXT NOT NULL DEFAULT '[]',
                actions_json TEXT NOT NULL DEFAULT '[]',
                pages_json TEXT NOT NULL DEFAULT '[]',
                source_text TEXT NOT NULL DEFAULT '',
                analysis_mode TEXT NOT NULL DEFAULT 'rule-based',
                notice TEXT NOT NULL DEFAULT '',
                user_profile_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'medium',
                due_date TEXT,
                source_page INTEGER,
                evidence_quote TEXT,
                completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS qa_history (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                evidence_json TEXT NOT NULL DEFAULT '[]',
                analysis_mode TEXT NOT NULL DEFAULT 'rule-based',
                created_at TEXT NOT NULL,
                FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
            );
            """
        )

        # Safe non-destructive migration for pre-auth databases: add user_id column if missing
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "user_id" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN user_id TEXT REFERENCES users(id) ON DELETE CASCADE;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_user_id ON documents(user_id);")


def _loads(raw: Optional[str], fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return fallback


# ==================== USERS & SESSIONS ====================

def _row_to_user(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "created_at": row["created_at"],
    }


def create_user(*, username: str, email: str, password_hash: str) -> Dict[str, Any]:
    user_id = str(uuid.uuid4())
    now = utc_now_iso()
    clean_username = username.strip()
    clean_email = email.strip().lower()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, username, email, password_hash, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, clean_username, clean_email, password_hash, now),
        )
        row = conn.execute("SELECT id, username, email, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row)


def find_user_conflict(*, username: str, email: str) -> Optional[str]:
    clean_user = username.strip().lower()
    clean_email = email.strip().lower()
    with get_connection() as conn:
        if conn.execute("SELECT 1 FROM users WHERE LOWER(username) = ?", (clean_user,)).fetchone():
            return "username"
        if conn.execute("SELECT 1 FROM users WHERE LOWER(email) = ?", (clean_email,)).fetchone():
            return "email"
    return None


def get_user_with_hash_by_identifier(identifier: str) -> Optional[Dict[str, Any]]:
    ident = identifier.strip().lower()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(email) = ? OR LOWER(username) = ?",
            (ident, ident),
        ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "password_hash": row["password_hash"],
        "created_at": row["created_at"],
    }


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute("SELECT id, username, email, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def create_session(*, token_hash: str, user_id: str, expires_at: str) -> None:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (token_hash, user_id, expires_at, now),
        )


def get_session_user(token_hash: str) -> Optional[Dict[str, Any]]:
    now = utc_now_iso()
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.username, u.email, u.created_at, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if not row:
            return None
        if row["expires_at"] <= now:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            return None
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "created_at": row["created_at"],
    }


def delete_session(token_hash: str) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


def count_legacy_unowned_documents() -> int:
    with get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM documents WHERE user_id IS NULL").fetchone()[0]


def transfer_legacy_documents_to_user(user_id: str) -> int:
    """Safely assign pre-auth unowned documents (user_id IS NULL) to a specific legitimate owner."""
    with get_connection() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone()
        if not exists:
            return 0
        cur = conn.execute("UPDATE documents SET user_id = ? WHERE user_id IS NULL", (user_id,))
        return cur.rowcount


# ==================== DOCUMENTS, TASKS & QA (SCOPED BY USER) ====================

def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "document_id": row["document_id"],
        "title": row["title"],
        "description": row["description"],
        "priority": row["priority"],
        "due_date": row["due_date"],
        "source_page": row["source_page"],
        "evidence_quote": row["evidence_quote"],
        "completed": bool(row["completed"]),
        "created_at": row["created_at"],
    }


def _row_to_document(
    row: sqlite3.Row,
    tasks: Optional[List[Dict[str, Any]]] = None,
    qa_history: Optional[List[Dict[str, Any]]] = None,
    include_source: bool = True,
) -> Dict[str, Any]:
    deadline_items = _loads(row["deadlines_json"], [])
    eligibility_items = _loads(row["eligibility_json"], [])
    requirement_items = _loads(row["requirements_json"], [])
    instruction_items = _loads(row["instructions_json"], [])
    condition_items = _loads(row["conditions_json"], [])
    action_items = _loads(row["actions_json"], [])
    pages = _loads(row["pages_json"], [])

    flat_deadlines = [
        item.get("date") or item.get("text", "") if isinstance(item, dict) else str(item)
        for item in deadline_items
    ]
    flat_eligibility = [
        item.get("text", "") if isinstance(item, dict) else str(item)
        for item in eligibility_items
    ]
    flat_requirements = [
        item.get("text", "") if isinstance(item, dict) else str(item)
        for item in requirement_items
    ]
    flat_instructions = [
        item.get("text", "") if isinstance(item, dict) else str(item)
        for item in instruction_items
    ]
    flat_conditions = [
        item.get("text", "") if isinstance(item, dict) else str(item)
        for item in condition_items
    ]
    flat_actions = [
        item.get("title", "") if isinstance(item, dict) else str(item)
        for item in action_items
    ]

    result: Dict[str, Any] = {
        "document_id": row["id"],
        "user_id": row["user_id"],
        "filename": row["filename"],
        "source_type": row["source_type"],
        "category": row["category"],
        "title": row["title"] or row["filename"],
        "summary": row["summary"],
        "deadlines": [x for x in flat_deadlines if x],
        "eligibility": [x for x in flat_eligibility if x],
        "requirements": [x for x in flat_requirements if x],
        "instructions": [x for x in flat_instructions if x],
        "important_conditions": [x for x in flat_conditions if x],
        "actions": [x for x in flat_actions if x],
        "deadline_items": deadline_items,
        "eligibility_items": eligibility_items,
        "requirement_items": requirement_items,
        "instruction_items": instruction_items,
        "condition_items": condition_items,
        "action_items": action_items,
        "page_count": len(pages),
        "analysis_mode": row["analysis_mode"],
        "notice": row["notice"],
        "user_profile": _loads(row["user_profile_json"], {}),
        "created_at": row["created_at"],
    }
    if include_source:
        result["pages"] = pages
        result["source_text"] = row["source_text"]
    if tasks is not None:
        result["tasks"] = tasks
    if qa_history is not None:
        result["qa_history"] = qa_history
    return result


def save_document(
    *,
    doc_id: str,
    user_id: str,
    filename: str,
    source_type: str,
    analysis: Dict[str, Any],
    pages: List[Dict[str, Any]],
    source_text: str,
    user_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    now = utc_now_iso()
    profile = user_profile or {}
    action_items = analysis.get("action_items", [])

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO documents (
                id, user_id, filename, source_type, category, title, summary,
                deadlines_json, eligibility_json, requirements_json,
                instructions_json, conditions_json, actions_json,
                pages_json, source_text, analysis_mode, notice,
                user_profile_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                user_id,
                filename,
                source_type,
                analysis.get("category", "Other"),
                analysis.get("title", filename),
                analysis.get("summary", ""),
                json.dumps(analysis.get("deadline_items", [])),
                json.dumps(analysis.get("eligibility_items", [])),
                json.dumps(analysis.get("requirement_items", [])),
                json.dumps(analysis.get("instruction_items", [])),
                json.dumps(analysis.get("condition_items", [])),
                json.dumps(action_items),
                json.dumps(pages),
                source_text[:200000],
                analysis.get("analysis_mode", "rule-based"),
                analysis.get("notice", ""),
                json.dumps(profile),
                now,
            ),
        )

        created_tasks: List[Dict[str, Any]] = []
        for item in action_items:
            task_id = str(uuid.uuid4())
            title = (item.get("title") or "").strip()
            if not title:
                continue
            description = (item.get("description") or "").strip()
            priority = (item.get("priority") or "medium").lower()
            if priority not in {"high", "medium", "low"}:
                priority = "medium"
            due_date = item.get("due_date")
            source_page = item.get("page")
            evidence = item.get("evidence")
            conn.execute(
                """
                INSERT INTO tasks (
                    id, document_id, title, description, priority,
                    due_date, source_page, evidence_quote, completed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (task_id, doc_id, title, description, priority, due_date, source_page, evidence, now),
            )
            created_tasks.append(
                {
                    "id": task_id,
                    "document_id": doc_id,
                    "title": title,
                    "description": description,
                    "priority": priority,
                    "due_date": due_date,
                    "source_page": source_page,
                    "evidence_quote": evidence,
                    "completed": False,
                    "created_at": now,
                }
            )

        row = conn.execute("SELECT * FROM documents WHERE id = ? AND user_id = ?", (doc_id, user_id)).fetchone()
    return _row_to_document(row, tasks=created_tasks, qa_history=[], include_source=True)


def list_documents(user_id: str) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT d.*,
                   (SELECT COUNT(*) FROM tasks t WHERE t.document_id = d.id) AS task_count,
                   (SELECT COUNT(*) FROM tasks t WHERE t.document_id = d.id AND t.completed = 1) AS completed_task_count
            FROM documents d
            WHERE d.user_id = ?
            ORDER BY d.created_at DESC
            """,
            (user_id,),
        ).fetchall()
    docs: List[Dict[str, Any]] = []
    for row in rows:
        item = _row_to_document(row, include_source=False)
        item["task_count"] = row["task_count"]
        item["completed_task_count"] = row["completed_task_count"]
        item["deadline_count"] = len(item["deadline_items"])
        docs.append(item)
    return docs


def get_document(doc_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM documents WHERE id = ? AND user_id = ?",
            (doc_id, user_id),
        ).fetchone()
        if not row:
            return None
        task_rows = conn.execute(
            "SELECT * FROM tasks WHERE document_id = ? ORDER BY completed ASC, CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, created_at ASC",
            (doc_id,),
        ).fetchall()
        qa_rows = conn.execute(
            "SELECT * FROM qa_history WHERE document_id = ? ORDER BY created_at DESC",
            (doc_id,),
        ).fetchall()
    tasks = [_row_to_task(r) for r in task_rows]
    qa_history = [
        {
            "id": r["id"],
            "question": r["question"],
            "answer": r["answer"],
            "evidence": _loads(r["evidence_json"], []),
            "analysis_mode": r["analysis_mode"],
            "created_at": r["created_at"],
        }
        for r in qa_rows
    ]
    return _row_to_document(row, tasks=tasks, qa_history=qa_history, include_source=True)


def delete_document(doc_id: str, user_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM documents WHERE id = ? AND user_id = ?", (doc_id, user_id))
        return cur.rowcount > 0


def list_tasks(user_id: str, document_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        if document_id:
            rows = conn.execute(
                """
                SELECT t.*, d.filename AS document_filename, d.category AS document_category
                FROM tasks t
                JOIN documents d ON d.id = t.document_id
                WHERE d.user_id = ? AND t.document_id = ?
                ORDER BY t.completed ASC, CASE t.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, t.created_at ASC
                """,
                (user_id, document_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT t.*, d.filename AS document_filename, d.category AS document_category
                FROM tasks t
                JOIN documents d ON d.id = t.document_id
                WHERE d.user_id = ?
                ORDER BY t.completed ASC, CASE t.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, t.created_at DESC
                """,
                (user_id,),
            ).fetchall()
    result = []
    for row in rows:
        task = _row_to_task(row)
        task["document_filename"] = row["document_filename"]
        task["document_category"] = row["document_category"]
        result.append(task)
    return result


def create_task(
    user_id: str,
    document_id: str,
    title: str,
    description: str = "",
    priority: str = "medium",
    due_date: Optional[str] = None,
    source_page: Optional[int] = None,
    evidence_quote: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    now = utc_now_iso()
    task_id = str(uuid.uuid4())
    if priority not in {"high", "medium", "low"}:
        priority = "medium"
    with get_connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM documents WHERE id = ? AND user_id = ?",
            (document_id, user_id),
        ).fetchone()
        if not exists:
            return None
        conn.execute(
            """
            INSERT INTO tasks (
                id, document_id, title, description, priority,
                due_date, source_page, evidence_quote, completed, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (task_id, document_id, title.strip(), description.strip(), priority, due_date, source_page, evidence_quote, now),
        )
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_task(row)


def update_task(
    user_id: str,
    task_id: str,
    *,
    completed: Optional[bool] = None,
    title: Optional[str] = None,
    priority: Optional[str] = None,
    due_date: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT t.*
            FROM tasks t
            JOIN documents d ON d.id = t.document_id
            WHERE t.id = ? AND d.user_id = ?
            """,
            (task_id, user_id),
        ).fetchone()
        if not row:
            return None
        new_completed = int(completed) if completed is not None else row["completed"]
        new_title = title.strip() if title is not None and title.strip() else row["title"]
        new_priority = priority if priority in {"high", "medium", "low"} else row["priority"]
        new_due = due_date if due_date is not None else row["due_date"]
        conn.execute(
            "UPDATE tasks SET completed = ?, title = ?, priority = ?, due_date = ? WHERE id = ?",
            (new_completed, new_title, new_priority, new_due, task_id),
        )
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_task(updated)


def delete_task(user_id: str, task_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute(
            """
            DELETE FROM tasks
            WHERE id = ?
              AND document_id IN (SELECT id FROM documents WHERE user_id = ?)
            """,
            (task_id, user_id),
        )
        return cur.rowcount > 0


def save_qa(
    user_id: str,
    document_id: str,
    question: str,
    answer: str,
    evidence: List[Dict[str, Any]],
    analysis_mode: str,
) -> Optional[Dict[str, Any]]:
    qa_id = str(uuid.uuid4())
    now = utc_now_iso()
    with get_connection() as conn:
        owner_ok = conn.execute(
            "SELECT 1 FROM documents WHERE id = ? AND user_id = ?",
            (document_id, user_id),
        ).fetchone()
        if not owner_ok:
            return None
        conn.execute(
            """
            INSERT INTO qa_history (id, document_id, question, answer, evidence_json, analysis_mode, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (qa_id, document_id, question, answer, json.dumps(evidence), analysis_mode, now),
        )
    return {
        "id": qa_id,
        "document_id": document_id,
        "question": question,
        "answer": answer,
        "evidence": evidence,
        "analysis_mode": analysis_mode,
        "created_at": now,
    }


def get_stats(user_id: str) -> Dict[str, Any]:
    with get_connection() as conn:
        doc_count = conn.execute("SELECT COUNT(*) FROM documents WHERE user_id = ?", (user_id,)).fetchone()[0]
        task_total = conn.execute(
            "SELECT COUNT(*) FROM tasks t JOIN documents d ON d.id = t.document_id WHERE d.user_id = ?",
            (user_id,),
        ).fetchone()[0]
        task_done = conn.execute(
            "SELECT COUNT(*) FROM tasks t JOIN documents d ON d.id = t.document_id WHERE d.user_id = ? AND t.completed = 1",
            (user_id,),
        ).fetchone()[0]
        qa_count = conn.execute(
            "SELECT COUNT(*) FROM qa_history q JOIN documents d ON d.id = q.document_id WHERE d.user_id = ?",
            (user_id,),
        ).fetchone()[0]
        rows = conn.execute("SELECT deadlines_json, category FROM documents WHERE user_id = ?", (user_id,)).fetchall()

    deadline_count = 0
    categories: Dict[str, int] = {}
    for row in rows:
        deadline_count += len(_loads(row["deadlines_json"], []))
        cat = row["category"] or "Other"
        categories[cat] = categories.get(cat, 0) + 1

    return {
        "documents_count": doc_count,
        "deadlines_count": deadline_count,
        "tasks_total": task_total,
        "tasks_completed": task_done,
        "tasks_pending": max(0, task_total - task_done),
        "qa_count": qa_count,
        "categories": categories,
    }
