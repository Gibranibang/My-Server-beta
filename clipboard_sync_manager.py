"""
Universal Clipboard & Screenshot Auto-Sync Worker for MyServer Desktop (v4.11.3 Beta).
Subscribes to the active MyServer Backend SSE stream (/api/v1/events/stream) and
automatically syncs text and screenshots 2-way between Windows Clipboard and Android.
"""

import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid

_STOP_EVENT = threading.Event()
_WORKER_THREAD = None
_WATCHER_THREAD = None
_LAST_CLIP_ID = None
_LAST_WRITTEN_TEXT = ""
_LAST_WRITTEN_IMAGE_HASH = ""
_LAST_WRITTEN_SEQ = 0
_WORKER_START_TS = int(time.time())

_CF_BITMAP = 2
_CF_DIB = 8
_CF_UNICODETEXT = 13
_MAX_IMAGE_BYTES = 15 * 1024 * 1024


def _get_clipboard_seq_num() -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def _clipboard_has_format(fmt: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.IsClipboardFormatAvailable(fmt))
    except Exception:
        return False


def _set_windows_clipboard_text(text: str) -> bool:
    if sys.platform != "win32":
        return False
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="myserver_clip_txt_", suffix=".txt")
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        env = os.environ.copy()
        env["MYSERVER_CLIP_TXT"] = tmp_path
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$t = [System.IO.File]::ReadAllText($env:MYSERVER_CLIP_TXT, [System.Text.Encoding]::UTF8); "
            "[System.Windows.Forms.Clipboard]::SetText($t)"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_cmd],
            capture_output=True,
            timeout=6,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            global _LAST_WRITTEN_SEQ
            _LAST_WRITTEN_SEQ = _get_clipboard_seq_num()
            return True
        return False
    except Exception:
        return False
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _set_windows_clipboard_image(image_bytes: bytes) -> bool:
    global _LAST_WRITTEN_IMAGE_HASH
    if sys.platform != "win32" or not image_bytes:
        return False
    _LAST_WRITTEN_IMAGE_HASH = hashlib.sha256(image_bytes).hexdigest()
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="myserver_clip_img_", suffix=".png")
        with os.fdopen(fd, "wb") as f:
            f.write(image_bytes)
        env = os.environ.copy()
        env["MYSERVER_CLIP_IMG"] = tmp_path
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$ms = New-Object System.IO.MemoryStream (,[System.IO.File]::ReadAllBytes($env:MYSERVER_CLIP_IMG)); "
            "$img = [System.Drawing.Image]::FromStream($ms); "
            "$bmp = New-Object System.Drawing.Bitmap($img); "
            "[System.Windows.Forms.Clipboard]::SetImage($bmp); "
            "$bmp.Dispose(); $img.Dispose(); $ms.Dispose()"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_cmd],
            capture_output=True,
            timeout=10,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            global _LAST_WRITTEN_SEQ
            _LAST_WRITTEN_SEQ = _get_clipboard_seq_num()
            return True
        return False
    except Exception:
        return False
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _get_windows_clipboard_text() -> str:
    if sys.platform != "win32":
        return ""
    try:
        ps_cmd = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "if ([System.Windows.Forms.Clipboard]::ContainsText()) { "
            "[Console]::Out.Write([System.Windows.Forms.Clipboard]::GetText()) }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_cmd],
            capture_output=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", errors="replace")
    except Exception:
        pass
    return ""


def _get_windows_clipboard_image_png() -> bytes:
    if sys.platform != "win32":
        return b""
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="myserver_clip_out_", suffix=".png")
        os.close(fd)
        env = os.environ.copy()
        env["MYSERVER_CLIP_OUT"] = tmp_path
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "if ([System.Windows.Forms.Clipboard]::ContainsImage()) { "
            "$img = [System.Windows.Forms.Clipboard]::GetImage(); "
            "if ($img -ne $null) { "
            "$img.Save($env:MYSERVER_CLIP_OUT, [System.Drawing.Imaging.ImageFormat]::Png); "
            "$img.Dispose() } }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_cmd],
            capture_output=True,
            timeout=10,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and os.path.isfile(tmp_path):
            with open(tmp_path, "rb") as f:
                return f.read()
    except Exception:
        pass
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return b""


def _build_multipart_image(image_bytes: bytes, filename: str, device_name: str = "Desktop"):
    boundary = f"----MyServerDesktopClip{uuid.uuid4().hex}"
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        b'Content-Disposition: form-data; name="device_name"\r\n\r\n',
        device_name.encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8"),
        b"Content-Type: image/png\r\n\r\n",
        image_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _push_image_to_backend(backend_url: str, token: str, png_bytes: bytes) -> bool:
    if not png_bytes or len(png_bytes) > _MAX_IMAGE_BYTES:
        return False
    fname = f"desktop_screenshot_{int(time.time())}.png"
    body, ctype = _build_multipart_image(png_bytes, fname, device_name="Desktop")
    req = urllib.request.Request(
        f"{backend_url}/api/v1/clipboard/push",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": ctype,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def _handle_clipboard_event(backend_url: str, token: str, item: dict, conn: dict = None) -> None:
    global _LAST_CLIP_ID, _LAST_WRITTEN_TEXT
    if not isinstance(item, dict):
        return
    clip_id = str(item.get("id") or "")
    if not clip_id or clip_id == _LAST_CLIP_ID:
        return
    if str(item.get("device_name") or "").strip().lower() == "desktop":
        return

    # Skip stale history items older than worker startup so booting Desktop never overwrites clipboard.
    if _LAST_CLIP_ID is None:
        created_at = int(item.get("created_at") or 0)
        if created_at and created_at < (_WORKER_START_TS - 5):
            _LAST_CLIP_ID = clip_id
            return

    _LAST_CLIP_ID = clip_id
    cfg_conn = conn or {}
    kind = item.get("kind")
    if kind == "text":
        if not cfg_conn.get("receive_text", True):
            return
        text = str(item.get("text") or "")
        if text:
            _LAST_WRITTEN_TEXT = text
            _set_windows_clipboard_text(text)
    elif kind == "image":
        if not cfg_conn.get("receive_image", True):
            return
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
                _handle_clipboard_event(backend_url, token, item, conn)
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
                                _handle_clipboard_event(backend_url, token, item, conn)
                        except Exception:
                            pass
                        event_type = ""
        except Exception:
            _STOP_EVENT.wait(6.0)


def _desktop_clipboard_watch_loop(get_connection_fn):
    last_seq = _get_clipboard_seq_num()
    last_seen_text = _get_windows_clipboard_text()
    last_seen_img_hash = ""
    while not _STOP_EVENT.is_set():
        _STOP_EVENT.wait(0.5)
        if _STOP_EVENT.is_set() or sys.platform != "win32":
            continue
        try:
            seq = _get_clipboard_seq_num()
            if seq != 0 and (seq == last_seq or seq == _LAST_WRITTEN_SEQ):
                continue
            last_seq = seq

            conn = get_connection_fn() or {}
            backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
            token = str(conn.get("token") or "").strip()
            if not backend_url or not token:
                continue

            if _clipboard_has_format(_CF_UNICODETEXT):
                if not conn.get("send_text", True):
                    continue
                cur = _get_windows_clipboard_text()
                if cur and cur != last_seen_text and cur != _LAST_WRITTEN_TEXT:
                    last_seen_text = cur
                    payload = json.dumps(
                        {"kind": "text", "text": cur[:100000], "device_name": "Desktop"}
                    ).encode("utf-8")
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
            elif _clipboard_has_format(_CF_DIB) or _clipboard_has_format(_CF_BITMAP):
                if not conn.get("send_image", True):
                    continue
                png_bytes = _get_windows_clipboard_image_png()
                if png_bytes:
                    h = hashlib.sha256(png_bytes).hexdigest()
                    if h != last_seen_img_hash and h != _LAST_WRITTEN_IMAGE_HASH:
                        last_seen_img_hash = h
                        _push_image_to_backend(backend_url, token, png_bytes)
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
