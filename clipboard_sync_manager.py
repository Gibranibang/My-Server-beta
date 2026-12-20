"""
Clipboard & Screenshot Sync Worker for MyServer Desktop (v4.11.5 Beta).
Uses native Win32 ctypes for zero-overhead text clipboard access, PowerShell -STA
only for PNG image conversion, thread-safe event locks, adaptive fallback polling,
and exponential SSE reconnect backoff.
"""

import ctypes
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid

_STOP_EVENT = threading.Event()
_RECONNECT_WAKE = threading.Event()
_POLL_WAKE = threading.Event()
_SSE_CONNECTED = threading.Event()
_ACTIVE_SSE_RESP_LOCK = threading.Lock()
_ACTIVE_SSE_RESP = None
_START_LOCK = threading.Lock()
_EVENT_LOCK = threading.Lock()

_WORKER_THREAD = None
_POLL_THREAD = None
_WATCHER_THREAD = None

_LAST_CLIP_ID = None
_LAST_WRITTEN_TEXT = ""
_LAST_WRITTEN_TEXT_HASH = ""
_LAST_WRITTEN_IMAGE_HASH = ""
_LAST_SENT_TEXT_HASH = ""
_LAST_SENT_IMAGE_HASH = ""
_LAST_WRITTEN_SEQ = 0
_LAST_REMOTE_WRITE_TS = 0.0
_WORKER_START_TS = int(time.time())
_CACHED_DEVICE_ID = None
_ACTIVE_SESSION_SCOPE = ("", "", "")


def notify_connection_changed() -> None:
    """Reset clipboard cursor and break active SSE/poll waits immediately on account or server switch."""
    global _LAST_CLIP_ID, _ACTIVE_SESSION_SCOPE
    with _EVENT_LOCK:
        _LAST_CLIP_ID = None
        _ACTIVE_SESSION_SCOPE = ("", "", "")
    _RECONNECT_WAKE.set()
    _POLL_WAKE.set()
    with _ACTIVE_SSE_RESP_LOCK:
        resp = _ACTIVE_SSE_RESP
    if resp is not None and hasattr(resp, "close"):
        try:
            resp.close()
        except Exception:
            pass


def _ensure_session_scope(conn: dict) -> tuple:
    """Reset per-account cursor when backend URL, token, or username changes."""
    global _ACTIVE_SESSION_SCOPE, _LAST_CLIP_ID, _WORKER_START_TS
    cfg = conn if isinstance(conn, dict) else {}
    scope = (
        str(cfg.get("backend_url") or "").strip().rstrip("/"),
        str(cfg.get("token") or "").strip(),
        str(cfg.get("username") or "").strip().lower(),
    )
    with _EVENT_LOCK:
        if scope != _ACTIVE_SESSION_SCOPE:
            _ACTIVE_SESSION_SCOPE = scope
            _LAST_CLIP_ID = None
            _WORKER_START_TS = int(time.time())
    return scope


def _get_device_id() -> str:
    global _CACHED_DEVICE_ID
    if _CACHED_DEVICE_ID:
        return _CACHED_DEVICE_ID
    id_path = os.path.join(os.path.expanduser("~"), ".myserver_clipboard_device_id")
    try:
        if os.path.isfile(id_path):
            with open(id_path, "r", encoding="utf-8") as f:
                existing = f.read().strip()
            if existing:
                _CACHED_DEVICE_ID = existing[:64]
                return _CACHED_DEVICE_ID
    except OSError:
        pass
    generated = uuid.uuid4().hex
    try:
        with open(id_path, "w", encoding="utf-8") as f:
            f.write(generated)
    except OSError:
        pass
    _CACHED_DEVICE_ID = generated
    return _CACHED_DEVICE_ID


def _get_device_name() -> str:
    try:
        host = socket.gethostname().strip()
        if host:
            return host[:64]
    except Exception:
        pass
    return "Desktop"

_CF_BITMAP = 2
_CF_DIB = 8
_CF_UNICODETEXT = 13
_CF_DIBV5 = 17
_CF_PNG_CACHE = None
_GMEM_MOVEABLE = 0x0002
_MAX_IMAGE_BYTES = 15 * 1024 * 1024

_IMAGE_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def _get_png_clipboard_format() -> int:
    global _CF_PNG_CACHE
    if sys.platform != "win32":
        return 0
    if _CF_PNG_CACHE is None:
        try:
            _CF_PNG_CACHE = int(ctypes.windll.user32.RegisterClipboardFormatW("PNG"))
        except Exception:
            _CF_PNG_CACHE = 0
    return _CF_PNG_CACHE


def _has_windows_clipboard_image() -> bool:
    png_fmt = _get_png_clipboard_format()
    if png_fmt and _clipboard_has_format(png_fmt):
        return True
    return (
        _clipboard_has_format(_CF_DIBV5)
        or _clipboard_has_format(_CF_DIB)
        or _clipboard_has_format(_CF_BITMAP)
    )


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


def _win32_get_clipboard_text():
    """Fast, zero-subprocess Win32 Unicode clipboard reader. Returns str or None on failure."""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    opened = False
    try:
        for _ in range(3):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.02)
        if not opened:
            return None
        if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return ""
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        if opened:
            try:
                user32.CloseClipboard()
            except Exception:
                pass


def _win32_set_clipboard_text(text: str) -> bool:
    """Fast, zero-subprocess Win32 Unicode clipboard writer."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    raw = (text + "\0").encode("utf-16-le")
    opened = False
    hglob = None
    try:
        for _ in range(3):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.02)
        if not opened:
            return False
        user32.EmptyClipboard()
        hglob = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
        if not hglob:
            return False
        ptr = kernel32.GlobalLock(hglob)
        if not ptr:
            kernel32.GlobalFree(hglob)
            hglob = None
            return False
        try:
            ctypes.memmove(ptr, raw, len(raw))
        finally:
            kernel32.GlobalUnlock(hglob)
        if not user32.SetClipboardData(_CF_UNICODETEXT, hglob):
            kernel32.GlobalFree(hglob)
            hglob = None
            return False
        hglob = None  # Ownership transferred to Windows clipboard
        return True
    except Exception:
        if hglob:
            try:
                kernel32.GlobalFree(hglob)
            except Exception:
                pass
        return False
    finally:
        if opened:
            try:
                user32.CloseClipboard()
            except Exception:
                pass


def _set_windows_clipboard_text(text: str) -> bool:
    global _LAST_WRITTEN_SEQ
    if sys.platform != "win32":
        return False
    if _win32_set_clipboard_text(text):
        _LAST_WRITTEN_SEQ = _get_clipboard_seq_num()
        return True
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
    global _LAST_WRITTEN_IMAGE_HASH, _LAST_WRITTEN_SEQ
    if sys.platform != "win32" or not image_bytes or len(image_bytes) > _MAX_IMAGE_BYTES:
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
    res = _win32_get_clipboard_text()
    if res is not None:
        return res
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
            "$saved = $false; "
            "if ([System.Windows.Forms.Clipboard]::ContainsData('PNG')) { "
            "  $raw = [System.Windows.Forms.Clipboard]::GetData('PNG'); "
            "  if ($raw -is [System.IO.MemoryStream]) { [System.IO.File]::WriteAllBytes($env:MYSERVER_CLIP_OUT, $raw.ToArray()); $saved = $true } "
            "  elseif ($raw -is [byte[]]) { [System.IO.File]::WriteAllBytes($env:MYSERVER_CLIP_OUT, $raw); $saved = $true } "
            "} "
            "if (-not $saved -and [System.Windows.Forms.Clipboard]::ContainsImage()) { "
            "  $img = [System.Windows.Forms.Clipboard]::GetImage(); "
            "  if ($img -ne $null) { "
            "    if (($img.Width * $img.Height) -le 40000000) { "
            "      $img.Save($env:MYSERVER_CLIP_OUT, [System.Drawing.Imaging.ImageFormat]::Png); "
            "    } "
            "    $img.Dispose() "
            "  } "
            "}"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_cmd],
            capture_output=True,
            timeout=10,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and os.path.isfile(tmp_path):
            if os.path.getsize(tmp_path) <= _MAX_IMAGE_BYTES:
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


def _build_multipart_image(
    image_bytes: bytes,
    filename: str,
    device_name: str = "Desktop",
    mime_type: str = "image/png",
    device_id: str = "",
):
    boundary = f"----MyServerDesktopClip{uuid.uuid4().hex}"
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        b'Content-Disposition: form-data; name="device_name"\r\n\r\n',
        device_name.encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode("utf-8"),
        b'Content-Disposition: form-data; name="device_id"\r\n\r\n',
        (device_id or _get_device_id()).encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"),
        image_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _push_image_to_backend(
    backend_url: str,
    token: str,
    image_bytes: bytes,
    filename: str = "",
    mime_type: str = "image/png",
) -> bool:
    global _LAST_SENT_IMAGE_HASH
    if not image_bytes or len(image_bytes) > _MAX_IMAGE_BYTES:
        return False
    _LAST_SENT_IMAGE_HASH = hashlib.sha256(image_bytes).hexdigest()
    fname = filename or f"desktop_screenshot_{int(time.time())}.png"
    body, ctype = _build_multipart_image(
        image_bytes,
        fname,
        device_name=_get_device_name(),
        mime_type=mime_type,
        device_id=_get_device_id(),
    )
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


def push_file_or_folder_to_mobile(get_connection_fn, target_path: str, on_progress=None):
    """Stream-uploads any local or network file or zipped folder ('Share to Mobile') to MyServer Backend."""
    import http.client
    import mimetypes
    import ssl
    import urllib.parse
    import zipfile

    max_bytes = 512 * 1024 * 1024
    chunk_size = 256 * 1024
    clean_path = str(target_path or "").strip().strip('"')
    if not clean_path or not (os.path.isfile(clean_path) or os.path.isdir(clean_path)):
        return False, "File or folder not found."

    conn = get_connection_fn() or {}
    backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
    token = str(conn.get("token") or "").strip()
    if not backend_url or not token:
        return False, "MyServer Backend is not connected."

    tmp_zip = ""
    is_folder_archive = False
    orig_name = os.path.basename(clean_path.rstrip("\\/")) or "shared_item"
    upload_path = clean_path
    upload_name = orig_name
    mime = "application/octet-stream"

    try:
        if os.path.isdir(clean_path):
            is_folder_archive = True
            upload_name = f"{orig_name}.zip"
            mime = "application/zip"
            fd, tmp_zip = tempfile.mkstemp(prefix="myserver_mobshare_", suffix=".zip")
            os.close(fd)
            total_src = 0
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                for root, _dirs, files in os.walk(clean_path):
                    for fn in files:
                        fp = os.path.join(root, fn)
                        if not os.path.isfile(fp):
                            continue
                        total_src += os.path.getsize(fp)
                        if total_src > max_bytes * 2:
                            return False, "Folder exceeds maximum Share to Mobile size."
                        rel = os.path.relpath(fp, os.path.dirname(clean_path))
                        zf.write(fp, arcname=rel)
            upload_path = tmp_zip
        else:
            guessed, _ = mimetypes.guess_type(clean_path)
            mime = guessed or _IMAGE_EXT_MIME.get(os.path.splitext(clean_path)[1].lower(), "application/octet-stream")

        file_size = os.path.getsize(upload_path)
        if file_size <= 0:
            return False, "File or folder is empty."
        if file_size > max_bytes:
            return False, "File exceeds 512 MB limit."

        parsed = urllib.parse.urlparse(backend_url)
        host = parsed.hostname
        if not host:
            return False, "Invalid Backend URL."
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        base_path = (parsed.path or "").rstrip("/")
        req_path = f"{base_path}/api/v1/clipboard/push"

        boundary = f"----MyServerMobileShare{uuid.uuid4().hex}"
        safe_upload_name = upload_name.replace('"', "").replace("\r", "").replace("\n", "")
        safe_orig_name = orig_name.replace('"', "").replace("\r", "").replace("\n", "")
        dev_name = str(conn.get("device_name") or socket.gethostname() or "Desktop")[:64]
        dev_id = str(conn.get("device_id") or _get_device_id())[:64]

        def _field_part(name: str, val: str) -> bytes:
            return (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")

        head_bytes = b"".join([
            _field_part("mode", "mobile_share"),
            _field_part("device_name", dev_name),
            _field_part("device_id", dev_id),
            _field_part("original_name", safe_orig_name),
            _field_part("is_folder_archive", "true" if is_folder_archive else "false"),
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{safe_upload_name}"\r\n'
                f"Content-Type: {mime}\r\n\r\n"
            ).encode("utf-8"),
        ])
        tail_bytes = f"\r\n--{boundary}--\r\n".encode("utf-8")
        content_length = len(head_bytes) + file_size + len(tail_bytes)

        if parsed.scheme == "https":
            ctx = ssl.create_default_context()
            http_conn = http.client.HTTPSConnection(host, port, timeout=180, context=ctx)
        else:
            http_conn = http.client.HTTPConnection(host, port, timeout=180)

        try:
            http_conn.putrequest("POST", req_path)
            http_conn.putheader("Authorization", f"Bearer {token}")
            http_conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            http_conn.putheader("Content-Length", str(content_length))
            if dev_id:
                http_conn.putheader("X-MyServer-Device-Id", dev_id)
            http_conn.endheaders()

            http_conn.send(head_bytes)
            sent = 0
            with open(upload_path, "rb") as fh:
                while True:
                    chunk = fh.read(chunk_size)
                    if not chunk:
                        break
                    http_conn.send(chunk)
                    sent += len(chunk)
                    if callable(on_progress):
                        try:
                            on_progress(sent, file_size)
                        except Exception:
                            pass
            http_conn.send(tail_bytes)

            resp = http_conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
            if 200 <= resp.status < 300:
                return True, upload_name
            return False, f"Backend HTTP {resp.status}: {body[:160]}"
        finally:
            try:
                http_conn.close()
            except Exception:
                pass
    except Exception as exc:
        return False, str(exc)
    finally:
        if tmp_zip and os.path.isfile(tmp_zip):
            try:
                os.remove(tmp_zip)
            except OSError:
                pass


def push_image_file_to_backend(get_connection_fn, file_path: str):
    """Uploads an image file selected from Windows Explorer ('Share to Mobile') to MyServer Backend."""
    clean_path = str(file_path or "").strip().strip('"')
    if not clean_path or not os.path.isfile(clean_path):
        return False, "File not found."
    ext = os.path.splitext(clean_path)[1].lower()
    mime = _IMAGE_EXT_MIME.get(ext)
    if not mime:
        return False, "Only image files (PNG, JPG, WEBP, GIF, BMP) can be sent to Mobile."
    size = os.path.getsize(clean_path)
    if size <= 0 or size > _MAX_IMAGE_BYTES:
        return False, "Image file is empty or exceeds 15 MB limit."
    conn = get_connection_fn() or {}
    backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
    token = str(conn.get("token") or "").strip()
    if not backend_url or not token:
        return False, "MyServer Backend is not connected."
    try:
        with open(clean_path, "rb") as f:
            raw = f.read(_MAX_IMAGE_BYTES + 1)
        if not raw or len(raw) > _MAX_IMAGE_BYTES:
            return False, "Image exceeds 15 MB limit."
        fname = os.path.basename(clean_path)
        ok = _push_image_to_backend(backend_url, token, raw, filename=fname, mime_type=mime)
        return (True, fname) if ok else (False, "Failed to upload image to MyServer Backend.")
    except Exception as exc:
        return False, str(exc)


def _handle_clipboard_event(backend_url: str, token: str, item: dict, conn: dict = None) -> None:
    global _LAST_CLIP_ID, _LAST_WRITTEN_TEXT, _LAST_WRITTEN_TEXT_HASH, _LAST_REMOTE_WRITE_TS
    if not isinstance(item, dict):
        return
    with _EVENT_LOCK:
        clip_id = str(item.get("id") or "")
        if not clip_id or clip_id == _LAST_CLIP_ID:
            return
        remote_dev_id = str(item.get("device_id") or "").strip()
        if remote_dev_id:
            if remote_dev_id == _get_device_id():
                return
        elif str(item.get("device_name") or "").strip().lower() == "desktop":
            return

        if _LAST_CLIP_ID is None:
            created_at = int(item.get("created_at") or 0)
            if created_at and created_at < (_WORKER_START_TS - 5):
                _LAST_CLIP_ID = clip_id
                return

        _LAST_CLIP_ID = clip_id
        cfg_conn = conn or {}
        kind = item.get("kind")
        remote_hash = str(item.get("content_hash") or "").strip()
        if kind == "text":
            if not cfg_conn.get("receive_text", True):
                return
            if remote_hash and remote_hash == _LAST_SENT_TEXT_HASH:
                return
            text = str(item.get("text") or "")
            if text and not text.startswith("content://"):
                _LAST_WRITTEN_TEXT = text
                _LAST_WRITTEN_TEXT_HASH = hashlib.sha256(text.encode("utf-8")).hexdigest()
                _LAST_REMOTE_WRITE_TS = time.monotonic()
                _set_windows_clipboard_text(text)
        elif kind == "image":
            if not cfg_conn.get("receive_image", True):
                return
            if remote_hash and remote_hash == _LAST_SENT_IMAGE_HASH:
                return
            img_url = str(item.get("image_url") or "")
            if img_url:
                full_url = f"{backend_url.rstrip('/')}{img_url}"
                req = urllib.request.Request(full_url, headers={"Authorization": f"Bearer {token}"})
                try:
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = resp.read(_MAX_IMAGE_BYTES + 1)
                    if raw and len(raw) <= _MAX_IMAGE_BYTES:
                        _LAST_REMOTE_WRITE_TS = time.monotonic()
                        _set_windows_clipboard_image(raw)
                except Exception:
                    pass


def _extract_event_user(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    data_obj = payload.get("data")
    if isinstance(data_obj, dict) and data_obj.get("user") is not None:
        return str(data_obj.get("user") or "").strip().lower()
    if payload.get("user") is not None:
        return str(payload.get("user") or "").strip().lower()
    return ""


def _should_accept_clip_payload(payload, conn: dict) -> bool:
    """Reject cross-account SSE/clipboard events if payload carries another user's identity."""
    ev_user = _extract_event_user(payload)
    active_user = str((conn or {}).get("username") or "").strip().lower()
    if ev_user and active_user and ev_user != active_user:
        return False
    return True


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
        wait_s = 20.0 if _SSE_CONNECTED.is_set() else 5.0
        _POLL_WAKE.wait(wait_s)
        _POLL_WAKE.clear()
        if _STOP_EVENT.is_set():
            break
        try:
            conn = get_connection_fn() or {}
            _ensure_session_scope(conn)
            if not conn.get("receive_text", True) and not conn.get("receive_image", True):
                continue
            backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
            token = str(conn.get("token") or "").strip()
            if not backend_url or not token:
                continue
            req = urllib.request.Request(
                f"{backend_url}/api/v1/clipboard/latest",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read(262144).decode("utf-8", errors="replace"))
            if not _should_accept_clip_payload(data, conn):
                continue
            item = _extract_clip_item(data)
            if item:
                _handle_clipboard_event(backend_url, token, item, conn)
        except Exception:
            pass


def _sse_loop(get_connection_fn):
    global _ACTIVE_SSE_RESP
    backoff = 4.0
    while not _STOP_EVENT.is_set():
        _RECONNECT_WAKE.clear()
        try:
            conn = get_connection_fn() or {}
            scope = _ensure_session_scope(conn)
            if not conn.get("receive_text", True) and not conn.get("receive_image", True):
                _SSE_CONNECTED.clear()
                _RECONNECT_WAKE.wait(8.0)
                continue
            backend_url, token, active_user = scope
            if not backend_url or not token:
                _SSE_CONNECTED.clear()
                _RECONNECT_WAKE.wait(5.0)
                continue

            req = urllib.request.Request(
                f"{backend_url}/api/v1/events/stream",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                },
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                with _ACTIVE_SSE_RESP_LOCK:
                    _ACTIVE_SSE_RESP = resp
                _SSE_CONNECTED.set()
                backoff = 4.0
                event_type = ""
                for raw_line in resp:
                    if _STOP_EVENT.is_set() or _RECONNECT_WAKE.is_set():
                        break
                    cur_conn = get_connection_fn() or conn
                    cur_scope = (
                        str(cur_conn.get("backend_url") or "").strip().rstrip("/"),
                        str(cur_conn.get("token") or "").strip(),
                        str(cur_conn.get("username") or "").strip().lower(),
                    )
                    if cur_scope != scope:
                        _ensure_session_scope(cur_conn)
                        _RECONNECT_WAKE.set()
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line.startswith("event:"):
                        event_type = line[6:].strip()
                    elif line.startswith("data:") and event_type == "clipboard_updated":
                        payload_str = line[5:].strip()
                        try:
                            payload = json.loads(payload_str)
                            if _should_accept_clip_payload(payload, cur_conn):
                                item = _extract_clip_item(payload)
                                if item:
                                    _handle_clipboard_event(backend_url, token, item, cur_conn)
                        except Exception:
                            pass
                        event_type = ""
        except Exception:
            _SSE_CONNECTED.clear()
            if _RECONNECT_WAKE.is_set():
                backoff = 4.0
            else:
                _RECONNECT_WAKE.wait(backoff)
                backoff = min(backoff * 2.0, 30.0)
        finally:
            with _ACTIVE_SSE_RESP_LOCK:
                _ACTIVE_SSE_RESP = None
            _SSE_CONNECTED.clear()


def _desktop_clipboard_watch_loop(get_connection_fn):
    global _LAST_SENT_TEXT_HASH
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
            if (time.monotonic() - _LAST_REMOTE_WRITE_TS) < 4.0:
                last_seq = seq
                continue
            last_seq = seq

            conn = get_connection_fn() or {}
            if not conn.get("send_text", True) and not conn.get("send_image", True):
                continue
            backend_url = str(conn.get("backend_url") or "").strip().rstrip("/")
            token = str(conn.get("token") or "").strip()
            if not backend_url or not token:
                continue

            if _has_windows_clipboard_image():
                if not conn.get("send_image", True):
                    continue
                png_bytes = _get_windows_clipboard_image_png()
                if png_bytes:
                    h = hashlib.sha256(png_bytes).hexdigest()
                    if h != last_seen_img_hash and h != _LAST_WRITTEN_IMAGE_HASH:
                        last_seen_img_hash = h
                        _push_image_to_backend(backend_url, token, png_bytes)
            elif _clipboard_has_format(_CF_UNICODETEXT):
                if not conn.get("send_text", True):
                    continue
                cur = _get_windows_clipboard_text()
                if cur and cur != last_seen_text and cur != _LAST_WRITTEN_TEXT:
                    cur_hash = hashlib.sha256(cur[:100000].encode("utf-8")).hexdigest()
                    if cur_hash == _LAST_WRITTEN_TEXT_HASH:
                        continue
                    last_seen_text = cur
                    _LAST_SENT_TEXT_HASH = cur_hash
                    payload = json.dumps(
                        {
                            "kind": "text",
                            "text": cur[:100000],
                            "device_id": _get_device_id(),
                            "device_name": _get_device_name(),
                        }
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
        except Exception:
            pass


def start_clipboard_sync_worker(get_connection_fn) -> None:
    global _WORKER_THREAD, _POLL_THREAD, _WATCHER_THREAD, _WORKER_START_TS
    with _START_LOCK:
        _STOP_EVENT.clear()
        _WORKER_START_TS = int(time.time())
        if _WORKER_THREAD is None or not _WORKER_THREAD.is_alive():
            _WORKER_THREAD = threading.Thread(
                target=_sse_loop,
                args=(get_connection_fn,),
                name="myserver-clipboard-sync",
                daemon=True,
            )
            _WORKER_THREAD.start()
        if _POLL_THREAD is None or not _POLL_THREAD.is_alive():
            _POLL_THREAD = threading.Thread(
                target=_poll_latest_loop,
                args=(get_connection_fn,),
                name="myserver-clipboard-poll",
                daemon=True,
            )
            _POLL_THREAD.start()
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
    _RECONNECT_WAKE.set()
    _POLL_WAKE.set()
    _SSE_CONNECTED.clear()
    with _ACTIVE_SSE_RESP_LOCK:
        resp = _ACTIVE_SSE_RESP
    if resp is not None and hasattr(resp, "close"):
        try:
            resp.close()
        except Exception:
            pass
