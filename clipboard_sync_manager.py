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
_WATCHER_THREAD = None
_LAST_CLIP_ID = None
_LAST_WRITTEN_TEXT = ""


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
            global _LAST_WRITTEN_TEXT
            _LAST_WRITTEN_TEXT = text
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


def _extract_clip_item(payload):
    if not isinstance(payload, dict):
        return None
    data_obj = payload.get("data")
    if isinstance(data_obj, dict) and isinstance(data_obj.get("item"), dict):
        return data_obj.get("item")
    if isinstance(payload.get("item"), dict):
        return payload.get("item")
    return None


def _poll_latest_loop(get_connection_fn):
    while not _STOP_EVENT.is_set():
        _STOP_EVENT.wait(3.0)
        if _STOP_EVENT.is_set():
            break
        try:
            conn = get_connection_fn() or {}
            backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
            token = str(conn.get("token") or "").strip()
            if not backend_url or not token:
                continue
            req = urllib.request.Request(
                f"{backend_url}/api/v1/clipboard/latest",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            item = _extract_clip_item(data)
            if item:
                _handle_clipboard_event(backend_url, token, item)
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
                            item = _extract_clip_item(payload)
                            if item:
                                _handle_clipboard_event(backend_url, token, item)
                        except Exception:
                            pass
                        event_type = ""
        except Exception:
            _STOP_EVENT.wait(6.0)


def _get_windows_clipboard_text() -> str:
    if sys.platform != "win32":
        return ""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Get-Clipboard -Raw"],
            capture_output=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", errors="replace").rstrip("\r\n")
    except Exception:
        pass
    return ""


def _desktop_clipboard_watch_loop(get_connection_fn):
    global _LAST_WRITTEN_TEXT
    last_seen = _get_windows_clipboard_text()
    while not _STOP_EVENT.is_set():
        _STOP_EVENT.wait(1.2)
        if _STOP_EVENT.is_set() or sys.platform != "win32":
            continue
        try:
            cur = _get_windows_clipboard_text()
            if not cur or cur == last_seen or cur == _LAST_WRITTEN_TEXT:
                continue
            last_seen = cur
            conn = get_connection_fn() or {}
            backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
            token = str(conn.get("token") or "").strip()
            if not backend_url or not token:
                continue
            payload = json.dumps({"kind": "text", "text": cur[:100000], "device_name": "Desktop"}).encode("utf-8")
            req = urllib.request.Request(
                f"{backend_url}/api/v1/clipboard/push",
                data=payload,
                method="POST",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=8):
                pass
        except Exception:
            pass


def start_clipboard_sync_worker(get_connection_fn) -> None:
    global _WORKER_THREAD, _WATCHER_THREAD
    _STOP_EVENT.clear()
    if _WORKER_THREAD is None or not _WORKER_THREAD.is_alive():
        _WORKER_THREAD = threading.Thread(
            target=_sse_loop,
            args=(get_connection_fn,),
            name="myserver-clipboard-sync",
            daemon=True,
        )
        _WORKER_THREAD.start()
        threading.Thread(
            target=_poll_latest_loop,
            args=(get_connection_fn,),
            name="myserver-clipboard-poll",
            daemon=True,
        ).start()
    if sys.platform == "win32" and (_WATCHER_THREAD is None or not _WATCHER_THREAD.is_alive()):
        _WATCHER_THREAD = threading.Thread(
            target=_desktop_clipboard_watch_loop,
            args=(get_connection_fn,),
            name="myserver-clipboard-watch",
            daemon=True,
        )
        _WATCHER_THREAD.start()


def stop_clipboard_sync_worker() -> None:
    _STOP_EVENT.set()
