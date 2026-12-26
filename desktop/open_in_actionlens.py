#!/usr/bin/env python3
"""
ActionLens — Native Ubuntu "Open With ActionLens" PDF handler.

Invoked by Ubuntu's desktop entry (actionlens.desktop) when a user right-clicks
a PDF and chooses Open With -> ActionLens.

Security guarantees:
- Validates the selected path exists, is a regular file, ends in .pdf, has %PDF-
  magic bytes, and is within the 12 MB limit.
- Properly decodes file:// URIs and safely handles spaces / special characters.
- Uploads the selected PDF bytes to loopback-only http://127.0.0.1:8000/api/desktop/import.
- Never sends arbitrary filesystem paths to the backend API.
- Never reads or exposes GEMINI_API_KEY.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

import httpx

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
API_BASE = "http://127.0.0.1:8000"
MAX_PDF_BYTES = 12 * 1024 * 1024
STATE_DIR = Path.home() / ".local" / "state" / "actionlens"
LOG_FILE = STATE_DIR / "launcher.log"
BACKEND_LOG_FILE = STATE_DIR / "backend.log"


def _ensure_state_dir() -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _log(msg: str) -> None:
    _ensure_state_dir()
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def _notify(title: str, body: str, *, error: bool = False) -> None:
    """Show a non-blocking desktop notification (and log the message)."""
    _log(f"{'ERROR' if error else 'INFO'}: {title} — {body}")
    if os.environ.get("ACTIONLENS_NO_NOTIFY") == "1":
        return
    notify_bin = shutil.which("notify-send")
    if notify_bin:
        icon = str(Path.home() / ".local" / "share" / "icons" / "actionlens.jpeg")
        cmd = [notify_bin, "-a", "ActionLens"]
        if Path(icon).exists():
            cmd.extend(["-i", icon])
        if error:
            cmd.extend(["-u", "critical"])
        cmd.extend([title, body])
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    if error:
        zenity_bin = shutil.which("zenity")
        if zenity_bin:
            try:
                subprocess.Popen(
                    [zenity_bin, "--error", "--title", title, "--text", body],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass


def normalize_selected_path(raw_arg: str) -> Path:
    """Convert a file:// URI or plain filesystem path safely into a resolved Path."""
    value = raw_arg.strip()
    if not value:
        raise ValueError("No PDF file path was provided.")

    if value.lower().startswith("file://"):
        parsed = urlparse(value)
        if parsed.netloc not in ("", "localhost"):
            raise ValueError("Remote file:// locations are not supported.")
        path_str = unquote(parsed.path)
    else:
        path_str = value

    path = Path(path_str).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Selected file does not exist: {path}")
    resolved = path.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"Selected path is not a regular file: {resolved}")
    return resolved


def validate_pdf_file(pdf_path: Path) -> bytes:
    """Validate extension, size, and PDF magic header before uploading."""
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"Only PDF files are supported by ActionLens (got '{pdf_path.suffix or 'no extension'}').")

    size = pdf_path.stat().st_size
    if size <= 0:
        raise ValueError("The selected PDF file is empty.")
    if size > MAX_PDF_BYTES:
        mb = size / (1024 * 1024)
        raise ValueError(f"PDF is too large ({mb:.1f} MB). Maximum allowed size is 12 MB.")

    data = pdf_path.read_bytes()
    # Allow optional leading whitespace/BOM before %PDF-
    header_window = data[:1024].lstrip()
    if not header_window.startswith(b"%PDF-"):
        raise ValueError("The selected file does not appear to be a valid PDF document.")
    return data


def is_backend_running(timeout_s: float = 1.5) -> bool:
    try:
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.get(f"{API_BASE}/api/health")
            return resp.status_code == 200
    except httpx.HTTPError:
        return False


def _pick_backend_python() -> str:
    venv_py = BACKEND_DIR / "venv" / "bin" / "python"
    if venv_py.exists() and os.access(venv_py, os.X_OK):
        return str(venv_py)
    return shutil.which("python3") or sys.executable


def ensure_backend_running(wait_seconds: float = 18.0) -> bool:
    """Return True if backend is reachable, starting uvicorn on 127.0.0.1:8000 if needed."""
    if is_backend_running():
        return True

    _ensure_state_dir()
    py_bin = _pick_backend_python()
    cmd = [py_bin, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"]
    _log(f"Backend not running; starting: {' '.join(cmd)} (cwd={BACKEND_DIR})")

    try:
        with BACKEND_LOG_FILE.open("a", encoding="utf-8") as log_fh:
            subprocess.Popen(
                cmd,
                cwd=str(BACKEND_DIR),
                stdout=log_fh,
                stderr=log_fh,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
    except OSError as exc:
        _log(f"Failed to launch backend: {exc}")
        return False

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if is_backend_running(timeout_s=1.0):
            _log("Backend started successfully.")
            return True
        time.sleep(0.4)
    return False


def upload_pdf_for_import(pdf_path: Path, data: bytes) -> dict:
    """Upload the selected PDF bytes to the loopback-only desktop import endpoint."""
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{API_BASE}/api/desktop/import",
            files={"file": (pdf_path.name, data, "application/pdf")},
        )
    if resp.status_code >= 400:
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = resp.text[:240]
        raise RuntimeError(detail or f"Upload failed with HTTP {resp.status_code}")
    return resp.json()


def _find_chrome_binary() -> Optional[str]:
    """Locate Google Chrome / Chromium executable if installed."""
    for name in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _is_chrome_running() -> bool:
    """Detect whether an existing Chrome process is already running for this user."""
    try:
        proc = subprocess.run(
            ["pgrep", "-u", str(os.getuid()), "-f", r"(google-chrome|chromium|/chrome)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _try_focus_chrome_window() -> bool:
    """Best-effort foreground activation for Chrome on X11 sessions.

    On GNOME Wayland, strict focus-stealing prevention requires passing
    XDG_ACTIVATION_TOKEN / DESKTOP_STARTUP_ID to Chrome directly (handled in
    open_url_in_browser). On X11, wmctrl or xdotool can raise Chrome cleanly.
    """
    session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session_type == "wayland":
        return False

    wmctrl = shutil.which("wmctrl")
    if wmctrl:
        for cls in ("google-chrome", "Google-chrome", "chromium"):
            try:
                proc = subprocess.run(
                    [wmctrl, "-xa", cls],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
                if proc.returncode == 0:
                    _log(f"Raised Chrome window via wmctrl ({cls}).")
                    return True
            except Exception:
                pass

    xdotool = shutil.which("xdotool")
    if xdotool:
        for cls in ("google-chrome", "Google-chrome", "Chromium"):
            try:
                proc = subprocess.run(
                    [xdotool, "search", "--onlyvisible", "--class", cls, "windowactivate", "%@"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
                if proc.returncode == 0:
                    _log(f"Raised Chrome window via xdotool ({cls}).")
                    return True
            except Exception:
                pass

    return False


def open_url_in_browser(url: str) -> bool:
    """Open URL in Google Chrome reusing the existing instance and preserving Wayland focus tokens."""
    env = os.environ.copy()
    has_activation = bool(env.get("XDG_ACTIVATION_TOKEN") or env.get("DESKTOP_STARTUP_ID"))
    session_type = env.get("XDG_SESSION_TYPE", "unknown")
    chrome_bin = _find_chrome_binary()
    chrome_running = _is_chrome_running()

    _log(
        f"Opening browser: session={session_type}, chrome_running={chrome_running}, "
        f"activation_token={has_activation}, chrome_bin={chrome_bin}"
    )

    # Prefer invoking Google Chrome directly so the inherited Wayland activation
    # token (XDG_ACTIVATION_TOKEN / DESKTOP_STARTUP_ID) passes straight to Chrome
    # instead of being dropped by an intermediate wrapper.
    if chrome_bin:
        try:
            proc = subprocess.Popen(
                [chrome_bin, url],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            # When Chrome is already running, the handoff process exits almost immediately.
            if chrome_running:
                try:
                    proc.wait(timeout=2.5)
                except subprocess.TimeoutExpired:
                    pass
                _try_focus_chrome_window()
            else:
                time.sleep(0.3)
            return True
        except OSError as exc:
            _log(f"Direct Chrome launch failed: {exc}")

    # Fallback: gio open (preserves GNOME activation metadata better than plain detached xdg-open)
    gio_bin = shutil.which("gio")
    if gio_bin:
        try:
            subprocess.Popen(
                [gio_bin, "open", url],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            return True
        except OSError as exc:
            _log(f"gio open failed: {exc}")

    xdg_open = shutil.which("xdg-open")
    if xdg_open:
        try:
            subprocess.Popen(
                [xdg_open, url],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            return True
        except OSError as exc:
            _log(f"xdg-open failed: {exc}")

    try:
        import webbrowser
        return bool(webbrowser.open(url))
    except Exception as exc:
        _log(f"webbrowser.open failed: {exc}")
        return False


def process_pdf(raw_arg: str, *, open_browser: bool = True, auto_start: bool = True) -> dict:
    pdf_path = normalize_selected_path(raw_arg)
    data = validate_pdf_file(pdf_path)

    if auto_start:
        ready = ensure_backend_running()
    else:
        ready = is_backend_running()
    if not ready:
        raise RuntimeError(
            "Could not start ActionLens backend on http://127.0.0.1:8000. "
            f"Check logs at {BACKEND_LOG_FILE}"
        )

    result = upload_pdf_for_import(pdf_path, data)
    redirect_path = result.get("redirect_url") or f"/app/?view=dashboard&import={result['import_id']}"
    full_url = f"{API_BASE}{redirect_path}"

    opened = False
    if open_browser:
        opened = open_url_in_browser(full_url)
        _notify(
            "ActionLens",
            f"Opening '{pdf_path.name}' in ActionLens for AI analysis…",
            error=False,
        )

    return {
        "ok": True,
        "filename": pdf_path.name,
        "import_id": result["import_id"],
        "url": full_url,
        "browser_opened": opened,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Open a PDF file in ActionLens.")
    parser.add_argument("files", nargs="+", help="One or more PDF file paths or file:// URIs.")
    parser.add_argument("--no-browser", action="store_true", help="Do not launch the browser (for testing).")
    parser.add_argument("--no-autostart", action="store_true", help="Do not auto-start the backend if stopped.")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    args = parser.parse_args(argv)

    results = []
    exit_code = 0
    for raw in args.files:
        try:
            res = process_pdf(raw, open_browser=not args.no_browser, auto_start=not args.no_autostart)
            results.append(res)
            _log(f"Imported '{res['filename']}' -> import_id={res['import_id']}")
        except Exception as exc:
            exit_code = 1
            err_msg = str(exc)
            results.append({"ok": False, "input": raw, "error": err_msg})
            _notify("ActionLens — Could not open PDF", err_msg, error=True)

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for item in results:
            if item.get("ok"):
                print(f"OK: {item['filename']} -> {item['url']}")
            else:
                print(f"ERROR: {item.get('error')}", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
