"""
Universal Clipboard & Screenshot Auto-Sync Worker for MyServer Desktop (v4.11.0 Beta).
Subscribes to the active MyServer Backend SSE stream (/api/v1/events/stream) and
automatically writes incoming text or screenshots from Android directly into the
Windows Clipboard so Ctrl+V works immediately.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

_STOP_EVENT = threading.Event()
_WORKER_THREAD = None
_LAST_CLIP_ID = None


def _set_windows_clipboard_text(text: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception:
        return False


def _set_windows_clipboard_image(image_bytes: bytes) -> bool:
    if sys.platform != "win32" or not image_bytes:
        return False
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="myserver_clip_", suffix=".png")
        with os.fdopen(fd, "wb") as f:
            f.write(image_bytes)
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            f"$img = [System.Drawing.Image]::FromFile('{tmp_path}'); "
            "[System.Windows.Forms.Clipboard]::SetImage($img); "
            "$img.Dispose()"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_cmd],
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception:
        return False
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _handle_clipboard_event(backend_url: str, token: str, item: dict) -> None:
    global _LAST_CLIP_ID
    if not isinstance(item, dict):
        return
    clip_id = str(item.get("id") or "")
    if not clip_id or clip_id == _LAST_CLIP_ID:
        return
    if str(item.get("device_name") or "").strip().lower() == "desktop":
        return
    _LAST_CLIP_ID = clip_id

    kind = item.get("kind")
    if kind == "text":
        text = str(item.get("text") or "")
        if text:
            _set_windows_clipboard_text(text)
    elif kind == "image":
        img_url = str(item.get("image_url") or "")
        if img_url:
            full_url = f"{backend_url.rstrip('/')}{img_url}"
            req = urllib.request.Request(full_url, headers={"Authorization": f"Bearer {token}"})
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read()
                _set_windows_clipboard_image(raw)
            except Exception:
                pass


def _sse_loop(get_connection_fn):
    while not _STOP_EVENT.is_set():
        try:
            conn = get_connection_fn() or {}
            backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
            token = str(conn.get("token") or "").strip()
            if not backend_url or not token:
                _STOP_EVENT.wait(5.0)
                continue

            req = urllib.request.Request(
                f"{backend_url}/api/v1/events/stream",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                },
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                event_type = ""
                for raw_line in resp:
                    if _STOP_EVENT.is_set():
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line.startswith("event:"):
                        event_type = line[6:].strip()
                    elif line.startswith("data:") and event_type == "clipboard_updated":
                        payload_str = line[5:].strip()
                        try:
                            payload = json.loads(payload_str)
                            item = payload.get("item") if isinstance(payload, dict) else None
                            if item:
                                _handle_clipboard_event(backend_url, token, item)
                        except Exception:
                            pass
                        event_type = ""
        except Exception:
            _STOP_EVENT.wait(6.0)


def start_clipboard_sync_worker(get_connection_fn) -> None:
    global _WORKER_THREAD
    if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
        return
    _STOP_EVENT.clear()
    _WORKER_THREAD = threading.Thread(
        target=_sse_loop,
        args=(get_connection_fn,),
        name="myserver-clipboard-sync",
        daemon=True,
    )
    _WORKER_THREAD.start()


def stop_clipboard_sync_worker() -> None:
    _STOP_EVENT.set()
