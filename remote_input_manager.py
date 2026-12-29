"""
Zero-dependency RFC 6455 WebSocket Agent + Win32 SendInput Remote Touchpad/Keyboard/Media Driver
(MyServer Desktop Companion)
- Opt-in only (default OFF in settings).
- Strictly executes allowlisted pointer, wheel, media key, nav key, and Unicode text events.
"""

import base64
import ctypes
import hashlib
import hmac
import ipaddress
import json
import math
import os
import select
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

_WORKER_STOP = threading.Event()
_WORKER_WAKE = threading.Event()
_WORKER_LOCK = threading.Lock()
_WORKER_THREAD: Optional[threading.Thread] = None
_ACTIVE_WS_LOCK = threading.Lock()
_ACTIVE_WS: Optional["_SimpleWsClient"] = None


def wake_remote_input_worker() -> None:
    """Wake the worker loop immediately when remote input is toggled ON."""
    _WORKER_WAKE.set()


def notify_connection_changed() -> None:
    """Drop active remote input WebSocket and wake worker immediately when account/server changes."""
    _WORKER_WAKE.set()
    disconnect_active_remote_session()

_PC_KEY_VK_MAP = {
    "enter": 0x0D,
    "backspace": 0x08,
    "escape": 0x1B,
    "esc": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "caps": 0x14,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "insert": 0x2D,
    "delete": 0x2E,
    "shift": 0xA0,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0xA2,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0xA4,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "minus": 0xBD,
    "equal": 0xBB,
    "lbracket": 0xDB,
    "rbracket": 0xDD,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "backtick": 0xC0,
    **{chr(c): (0x41 + (c - ord("a"))) for c in range(ord("a"), ord("z") + 1)},
    **{str(d): (0x30 + d) for d in range(10)},
    **{f"f{n}": (0x70 + n - 1) for n in range(1, 13)},
}
_NAV_VK_MAP = _PC_KEY_VK_MAP
_ALLOWED_KEY_VKS = frozenset(_PC_KEY_VK_MAP.values())
_EXTENDED_KEY_VKS = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5,
})

_MEDIA_VK_MAP = {
    "play_pause": 0xB3,
    "vol_up": 0xAF,
    "vol_down": 0xAE,
    "mute": 0xAD,
    "next": 0xB0,
    "prev": 0xB1,
    "seek_back": 0x25,  # Left arrow (universal seek back in VLC/mpv/YouTube)
    "seek_fwd": 0x27,   # Right arrow (universal seek forward)
    "fullscreen": 0x46,  # 'F' key (VLC/mpv/PotPlayer/YouTube fullscreen)
    "blackout": 0x42,   # 'B' key (Black screen in PowerPoint/Slides/Impress/Canva)
}

_BROWSER_PROCS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"}
_PDF_PROCS = {"acrobat.exe", "acrord32.exe", "foxitpdfreader.exe", "foxitreader.exe"}


def build_ws_frame(opcode: int, payload: bytes, masked: bool = True) -> bytes:
    """Encode an RFC 6455 WebSocket frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if n < 126:
        header.append(mask_bit | n)
    elif n < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", n))
    if not masked:
        return bytes(header) + payload
    mask_key = os.urandom(4)
    header.extend(mask_key)
    masked_payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked_payload


def decode_ws_frame_from_stream(read_exact_fn: Callable[[int], bytes]):
    """Decode a single RFC 6455 WebSocket frame using read_exact_fn(n)."""
    hdr = read_exact_fn(2)
    b1, b2 = hdr[0], hdr[1]
    opcode = b1 & 0x0F
    is_masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact_fn(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact_fn(8))[0]
    if length > 65536:
        raise ValueError("WebSocket frame too large")
    mask_key = read_exact_fn(4) if is_masked else b""
    payload = read_exact_fn(length) if length > 0 else b""
    if is_masked and length > 0:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return opcode, payload


def _boost_current_thread_priority() -> None:
    """Elevate current Windows thread priority so games/Game Mode cannot starve input processing."""
    if sys.platform != "win32":
        return
    try:
        import ctypes.wintypes as wintypes

        k32 = ctypes.windll.kernel32
        k32.GetCurrentThread.argtypes = []
        k32.GetCurrentThread.restype = wintypes.HANDLE
        k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k32.SetThreadPriority.restype = wintypes.BOOL
        handle = k32.GetCurrentThread()
        # THREAD_PRIORITY_HIGHEST = 2
        k32.SetThreadPriority(handle, 2)
    except Exception:
        pass


class _HighResTimerScope:
    """Enable 1ms multimedia timer resolution on Windows during active gamepad/remote sessions."""

    def __init__(self) -> None:
        self._active = False

    def acquire(self) -> None:
        if self._active or sys.platform != "win32":
            return
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            self._active = True
        except Exception:
            pass

    def release(self) -> None:
        if not self._active or sys.platform != "win32":
            return
        self._active = False
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass


def _collect_local_lan_ipv4s() -> List[str]:
    """Collect non-loopback private/mesh IPv4 addresses quickly (<1ms) for Direct LAN UDP offers."""
    candidates: List[str] = []
    seen = set()

    def _add(raw_ip: str) -> None:
        ip_s = str(raw_ip or "").strip()
        if not ip_s or ip_s in seen:
            return
        try:
            ip_obj = ipaddress.IPv4Address(ip_s)
        except Exception:
            return
        if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            return
        seen.add(ip_s)
        candidates.append(ip_s)

    for probe_target in (("192.168.1.1", 80), ("10.255.255.255", 1), ("172.16.0.1", 80), ("8.8.8.8", 80)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(probe_target)
                _add(s.getsockname()[0])
            finally:
                s.close()
        except Exception:
            pass

    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            if info and len(info) >= 5 and info[4]:
                _add(info[4][0])
    except Exception:
        pass

    # Prefer RFC1918 standard LAN subnets (192.168.x, 172.16-31.x) before 10.x mesh/VPN ranges
    def _rank(ip_s: str) -> int:
        if ip_s.startswith("192.168."):
            return 0
        if ip_s.startswith("172."):
            return 1
        if ip_s.startswith("10."):
            return 2
        return 3

    candidates.sort(key=_rank)
    return candidates[:8]


def _open_ipv4_first_socket(host: str, port: int, timeout: float = 20.0) -> socket.socket:
    """Connect TCP preferring IPv4 first so broken IPv6 DNS does not stall WebSocket agent startup."""
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        v4 = [ai for ai in infos if ai[0] == socket.AF_INET]
        v6 = [ai for ai in infos if ai[0] == socket.AF_INET6]
        last_err = None
        for af, stype, proto, _, sa in (v4 + v6):
            s = socket.socket(af, stype, proto)
            s.settimeout(timeout)
            try:
                s.connect(sa)
                return s
            except Exception as exc:
                last_err = exc
                try:
                    s.close()
                except Exception:
                    pass
        if last_err is not None:
            raise last_err
    except Exception:
        pass
    return socket.create_connection((host, port), timeout=timeout)


_FW_CHECKED_ONCE = False
_FW_CHECK_LOCK = threading.Lock()


def _ensure_udp_firewall_rule_async(log_fn: Optional[Callable[[str], None]] = None) -> None:
    """Silently ensure Windows Firewall allows inbound UDP for current executable when elevated (no UAC prompts)."""
    global _FW_CHECKED_ONCE
    if sys.platform != "win32":
        return
    with _FW_CHECK_LOCK:
        if _FW_CHECKED_ONCE:
            return
        _FW_CHECKED_ONCE = True

    def _run():
        try:
            is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            is_admin = False
        if not is_admin:
            return
        exe_path = os.path.abspath(sys.executable or "")
        if not exe_path or not os.path.isfile(exe_path):
            return
        try:
            import subprocess
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            rule_name = "MyServer Desktop Core UDP"
            chk = subprocess.run(
                ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule_name}", "verbose"],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=no_win,
            )
            out_l = (chk.stdout or "").lower()
            if chk.returncode == 0 and exe_path.lower() in out_l and "allow" in out_l:
                return
            subprocess.run(
                ["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule_name}"],
                capture_output=True,
                timeout=6,
                creationflags=no_win,
            )
            subprocess.run(
                [
                    "netsh",
                    "advfirewall",
                    "firewall",
                    "add",
                    "rule",
                    f"name={rule_name}",
                    "dir=in",
                    "action=allow",
                    f"program={exe_path}",
                    "enable=yes",
                    "profile=any",
                    "protocol=UDP",
                ],
                capture_output=True,
                timeout=6,
                creationflags=no_win,
            )
            if log_fn:
                log_fn(f"[RemoteInput] Aturan firewall Direct UDP disinkronkan untuk {os.path.basename(exe_path)}")
        except Exception:
            pass

    threading.Thread(target=_run, name="MyServerUdpFirewallSync", daemon=True).start()


def _select_presentation_spawn_bounds(
    window_infos: List[Tuple[str, str, Tuple[int, int, int, int]]],
    monitors: List[Tuple[int, int, int, int]],
    fg_bounds: Tuple[int, int, int, int],
    fg_title: str = "",
) -> Tuple[int, int, int, int]:
    """Choose the best monitor for the laser dot, preferring Slide Show screens over Presenter View."""
    if not monitors:
        return fg_bounds

    def _monitor_for_rect(rect: Tuple[int, int, int, int]) -> Optional[Tuple[int, int, int, int]]:
        cx = (rect[0] + rect[2]) // 2
        cy = (rect[1] + rect[3]) // 2
        for ml, mt, mr, mb in monitors:
            if ml <= cx < mr and mt <= cy < mb:
                return (ml, mt, mr, mb)
        return None

    # 1. Explicit Slide Show window (e.g. PowerPoint 'screenClass', WPS / Impress Slide Show)
    for title_l, cls_l, wrect in window_infos:
        if "presenter view" in title_l:
            continue
        is_slide_cls = cls_l == "screenclass"
        is_slide_title = (
            "powerpoint slide show" in title_l
            or "wps presentation slide show" in title_l
            or ("slide show" in title_l and "presenter" not in title_l)
            or ("peragaan slide" in title_l and "presenter" not in title_l)
        )
        if is_slide_cls or is_slide_title:
            matched = _monitor_for_rect(wrect)
            if matched is not None:
                return matched

    # 2. If foreground window is Presenter View (or notes window) across 2+ monitors, prefer the projection monitor
    fg_l = str(fg_title or "").lower()
    has_presenter_fg = "presenter view" in fg_l or any(
        "presenter view" in t_l for t_l, _, _ in window_infos
    )
    if has_presenter_fg and len(monitors) > 1:
        # First check any non-foreground monitor covered fullscreen by a browser/PDF/deck window
        for title_l, _cls_l, wrect in window_infos:
            if "presenter view" in title_l:
                continue
            matched = _monitor_for_rect(wrect)
            if matched is None or matched == fg_bounds:
                continue
            mw = max(1, matched[2] - matched[0])
            mh = max(1, matched[3] - matched[1])
            ww = max(0, wrect[2] - wrect[0])
            wh = max(0, wrect[3] - wrect[1])
            if ww >= int(mw * 0.9) and wh >= int(mh * 0.9):
                return matched
        for m in monitors:
            if m != fg_bounds:
                return m

    return fg_bounds


class _SimpleWsClient:
    """Minimal blocking RFC 6455 WebSocket client over ws:// or wss:// with TCP_NODELAY and non-blocking drain."""

    def __init__(self, url: str, timeout: float = 20.0):
        self.url = url
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._rx_buf = bytearray()
        self._closed_by_peer = False

    def connect(self) -> None:
        parsed = urllib.parse.urlsplit(self.url)
        scheme = parsed.scheme.lower()
        if scheme not in ("ws", "wss"):
            raise ValueError(f"Unsupported scheme: {scheme}")
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "wss" else 80)
        path_q = parsed.path or "/"
        if parsed.query:
            path_q = f"{path_q}?{parsed.query}"

        raw_sock = _open_ipv4_first_socket(host, port, timeout=self.timeout)
        try:
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        if scheme == "wss":
            ctx = ssl.create_default_context()
            raw_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            try:
                raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
        raw_sock.settimeout(self.timeout)
        self.sock = raw_sock
        self._rx_buf.clear()
        self._closed_by_peer = False

        sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
        origin_scheme = "https" if scheme == "wss" else "http"
        host_hdr = f"{host}:{port}" if parsed.port else host
        req_lines = [
            f"GET {path_q} HTTP/1.1",
            f"Host: {host_hdr}",
            f"Origin: {origin_scheme}://{host_hdr}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {sec_key}",
            "Sec-WebSocket-Version: 13",
            "User-Agent: MyServer-Desktop-Companion",
            "",
            "",
        ]
        self.sock.sendall("\r\n".join(req_lines).encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(2048)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            buf += chunk
            if len(buf) > 16384:
                raise ConnectionError("Handshake headers too large")
        head_end = buf.find(b"\r\n\r\n") + 4
        head_bytes = buf[:head_end]
        leftover = buf[head_end:]
        status_line = head_bytes.split(b"\r\n", 1)[0].decode("ascii", errors="ignore")
        if "101" not in status_line:
            raise ConnectionError(f"WebSocket rejected: {status_line}")
        if leftover:
            self._rx_buf.extend(leftover)

    def _try_pop_frame_from_buf(self) -> Optional[Tuple[int, bytes]]:
        buf = self._rx_buf
        if len(buf) < 2:
            return None
        b1, b2 = buf[0], buf[1]
        opcode = b1 & 0x0F
        is_masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        pos = 2
        if length == 126:
            if len(buf) < 4:
                return None
            length = struct.unpack("!H", bytes(buf[2:4]))[0]
            pos = 4
        elif length == 127:
            if len(buf) < 10:
                return None
            length = struct.unpack("!Q", bytes(buf[2:10]))[0]
            pos = 10
        if length > 65536:
            raise ValueError("WebSocket frame too large")
        mask_len = 4 if is_masked else 0
        total_len = pos + mask_len + length
        if len(buf) < total_len:
            return None
        mask_key = bytes(buf[pos:pos + 4]) if is_masked else b""
        payload_start = pos + mask_len
        payload = bytes(buf[payload_start:total_len])
        del buf[:total_len]
        if is_masked and length > 0:
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        return opcode, payload

    def _drain_socket_nonblocking(self, max_bytes: int = 131072) -> None:
        if not self.sock:
            return
        sock = self.sock
        sock.settimeout(0.0)
        try:
            while len(self._rx_buf) < max_bytes:
                has_ssl_pending = False
                pending_fn = getattr(sock, "pending", None)
                if callable(pending_fn):
                    try:
                        has_ssl_pending = pending_fn() > 0
                    except Exception:
                        has_ssl_pending = False
                if not has_ssl_pending:
                    try:
                        readable, _, _ = select.select([sock], [], [], 0.0)
                    except Exception:
                        break
                    if not readable:
                        break
                try:
                    chunk = sock.recv(32768)
                except (BlockingIOError, ssl.SSLWantReadError, socket.timeout):
                    break
                if not chunk:
                    break
                self._rx_buf.extend(chunk)
        finally:
            try:
                sock.settimeout(self.timeout)
            except Exception:
                pass

    def _read_exact(self, n: int) -> bytes:
        assert self.sock is not None
        while len(self._rx_buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._rx_buf)))
            if not chunk:
                raise EOFError("WebSocket closed")
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def send_text(self, text: str) -> None:
        if not self.sock:
            return
        with self._send_lock:
            self.sock.sendall(build_ws_frame(0x1, text.encode("utf-8"), masked=True))

    def send_pong(self, data: bytes = b"") -> None:
        if not self.sock:
            return
        with self._send_lock:
            self.sock.sendall(build_ws_frame(0xA, data, masked=True))

    def recv_text(self) -> Optional[str]:
        if self._closed_by_peer:
            return None
        while True:
            opcode, payload = decode_ws_frame_from_stream(self._read_exact)
            if opcode == 0x8:  # Close
                self._closed_by_peer = True
                return None
            if opcode == 0x9:  # Ping
                self.send_pong(payload)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x1:  # Text
                return payload.decode("utf-8", errors="replace")

    def recv_all_pending_texts(self, max_batch: int = 128) -> Optional[List[str]]:
        """Block for next frame, then non-blockingly drain all already-buffered frames so bursts coalesce."""
        first = self.recv_text()
        if first is None:
            return None
        batch = [first]
        self._drain_socket_nonblocking()
        while len(batch) < max_batch:
            frame = self._try_pop_frame_from_buf()
            if frame is None:
                break
            opcode, payload = frame
            if opcode == 0x8:
                self._closed_by_peer = True
                return batch if batch else None
            if opcode == 0x9:
                self.send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x1:
                batch.append(payload.decode("utf-8", errors="replace"))
        return batch

    def close(self) -> None:
        with self._send_lock:
            s = self.sock
            self.sock = None
            if s is not None:
                try:
                    s.sendall(build_ws_frame(0x8, b"", masked=True))
                except Exception:
                    pass
                try:
                    s.close()
                except Exception:
                    pass


class _Win32InputDriver:
    """Safe Win32 SendInput dispatcher for mouse, scroll, keyboard, and media keys."""

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800
    MOUSEEVENTF_HWHEEL = 0x01000
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_SCANCODE = 0x0008
    MAPVK_VK_TO_VSC_EX = 4

    def __init__(self):
        self._initialized = False
        self._send_input = None
        self._map_vk = None
        self._INPUT = None
        self._MOUSEINPUT = None
        self._KEYBDINPUT = None
        self._held_keys: set = set()
        self._held_keys_lock = threading.Lock()
        self._uipi_blocked: bool = False

    def _ensure_init(self) -> bool:
        if self._initialized:
            return self._send_input is not None
        self._initialized = True
        if sys.platform != "win32":
            return False
        try:
            ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

            class MOUSEINPUT(ctypes.Structure):
                _fields_ = [
                    ("dx", ctypes.c_long),
                    ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ULONG_PTR),
                ]

            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", ctypes.c_ushort),
                    ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ULONG_PTR),
                ]

            class HARDWAREINPUT(ctypes.Structure):
                _fields_ = [
                    ("uMsg", ctypes.c_ulong),
                    ("wParamL", ctypes.c_ushort),
                    ("wParamH", ctypes.c_ushort),
                ]

            class _INPUT_UNION(ctypes.Union):
                _fields_ = [
                    ("mi", MOUSEINPUT),
                    ("ki", KEYBDINPUT),
                    ("hi", HARDWAREINPUT),
                ]

            class INPUT(ctypes.Structure):
                _anonymous_ = ("u",)
                _fields_ = [
                    ("type", ctypes.c_ulong),
                    ("u", _INPUT_UNION),
                ]

            self._INPUT = INPUT
            self._MOUSEINPUT = MOUSEINPUT
            self._KEYBDINPUT = KEYBDINPUT
            self._send_input = ctypes.windll.user32.SendInput
            self._send_input.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
            self._send_input.restype = ctypes.c_uint
            self._map_vk = ctypes.windll.user32.MapVirtualKeyW
            self._map_vk.argtypes = [ctypes.c_uint, ctypes.c_uint]
            self._map_vk.restype = ctypes.c_uint
            return True
        except Exception:
            self._send_input = None
            return False

    def _send_one(self, inp) -> bool:
        if not self._ensure_init():
            return False
        sent = int(self._send_input(1, ctypes.byref(inp), ctypes.sizeof(inp)))
        if sent > 0:
            self._uipi_blocked = False
            return True
        self._uipi_blocked = True
        return False

    def _emit_mouse(self, dx: int = 0, dy: int = 0, data: int = 0, flags: int = 0) -> None:
        if not self._ensure_init():
            return
        inp = self._INPUT(type=self.INPUT_MOUSE)
        inp.mi = self._MOUSEINPUT(dx=dx, dy=dy, mouseData=ctypes.c_ulong(data & 0xFFFFFFFF), dwFlags=flags, time=0, dwExtraInfo=0)
        self._send_one(inp)

    def _emit_vk(self, vk: int, up: bool = False) -> None:
        if not self._ensure_init():
            return
        raw_scan = 0
        if self._map_vk is not None:
            try:
                raw_scan = int(self._map_vk(vk, self.MAPVK_VK_TO_VSC_EX))
                if raw_scan == 0:
                    raw_scan = int(self._map_vk(vk, 0))
            except Exception:
                raw_scan = 0
        inp = self._INPUT(type=self.INPUT_KEYBOARD)
        if raw_scan != 0:
            # Synthesize hardware scan codes (wVk=0) so DirectInput/RawInput games register keys.
            scan = raw_scan & 0xFF
            is_ext = ((raw_scan >> 8) in (0xE0, 0xE1)) or (vk in _EXTENDED_KEY_VKS)
            flags = self.KEYEVENTF_SCANCODE | (self.KEYEVENTF_KEYUP if up else 0) | (self.KEYEVENTF_EXTENDEDKEY if is_ext else 0)
            inp.ki = self._KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        else:
            flags = self.KEYEVENTF_KEYUP if up else 0
            if vk in _EXTENDED_KEY_VKS:
                flags |= self.KEYEVENTF_EXTENDEDKEY
            inp.ki = self._KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        self._send_one(inp)

    def release_all_keys(self) -> None:
        with self._held_keys_lock:
            held = list(self._held_keys)
            self._held_keys.clear()
        for vk in held:
            self._emit_vk(vk, up=True)

    def _emit_vk_combo(self, mods: List[int], vk: int) -> None:
        for mod in mods:
            self._emit_vk(mod, up=False)
        self._emit_vk(vk, up=False)
        self._emit_vk(vk, up=True)
        for mod in reversed(mods):
            self._emit_vk(mod, up=True)

    def _get_foreground_app_info(self) -> Tuple[str, str]:
        if sys.platform != "win32":
            return "", ""
        try:
            import ctypes.wintypes as wintypes

            user32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            user32.GetForegroundWindow.argtypes = []
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.GetWindowTextW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowThreadProcessId.restype = wintypes.DWORD
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                ctypes.c_wchar_p,
                ctypes.POINTER(wintypes.DWORD),
            ]
            k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return "", ""
            title_buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title_buf, 512)
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc_name = ""
            if pid.value:
                handle = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
                if handle:
                    try:
                        pbuf = ctypes.create_unicode_buffer(512)
                        plen = wintypes.DWORD(512)
                        if k32.QueryFullProcessImageNameW(handle, 0, pbuf, ctypes.byref(plen)):
                            proc_name = os.path.basename(pbuf.value).lower()
                    finally:
                        k32.CloseHandle(handle)
            return proc_name, str(title_buf.value or "").lower()
        except Exception:
            return "", ""

    def _dispatch_present_action(self, act: str) -> bool:
        proc, title = self._get_foreground_app_info()
        if act == "present_current":
            if proc in _BROWSER_PROCS and "slides" in title:
                self._emit_vk_combo([0x11], 0x74)  # Ctrl+F5
            elif proc in _PDF_PROCS:
                self._emit_vk_combo([0x11], 0x4C)  # Ctrl+L
            else:
                self._emit_vk_combo([0x10], 0x74)  # Shift+F5 (PowerPoint / WPS / Impress)
            return True
        if act == "present_start":
            if proc in _BROWSER_PROCS:
                if "slides" in title or "google slides" in title:
                    self._emit_vk_combo([0x11], 0x74)  # Ctrl+F5
                else:
                    self._emit_vk(0x7A, up=False)  # F11
                    self._emit_vk(0x7A, up=True)
            elif proc in _PDF_PROCS:
                self._emit_vk_combo([0x11], 0x4C)  # Ctrl+L
            else:
                self._emit_vk(0x74, up=False)  # F5 (PowerPoint / WPS / Impress / default)
                self._emit_vk(0x74, up=True)
            return True
        return False

    def _emit_unicode_char(self, code_unit: int) -> None:
        if not self._ensure_init():
            return
        for flags in (self.KEYEVENTF_UNICODE, self.KEYEVENTF_UNICODE | self.KEYEVENTF_KEYUP):
            inp = self._INPUT(type=self.INPUT_KEYBOARD)
            inp.ki = self._KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0)
            self._send_input(1, ctypes.byref(inp), ctypes.sizeof(inp))

    def dispatch(self, ev: Dict[str, Any]) -> bool:
        ev_type = str(ev.get("type") or "").lower()
        if ev_type == "move":
            dx = max(-300, min(300, int(ev.get("dx", 0))))
            dy = max(-300, min(300, int(ev.get("dy", 0))))
            self._emit_mouse(dx=dx, dy=dy, flags=self.MOUSEEVENTF_MOVE)
            return True
        if ev_type == "click":
            btn = str(ev.get("button") or "left").lower()
            act = str(ev.get("action") or "click").lower()
            down_f, up_f = {
                "left": (self.MOUSEEVENTF_LEFTDOWN, self.MOUSEEVENTF_LEFTUP),
                "right": (self.MOUSEEVENTF_RIGHTDOWN, self.MOUSEEVENTF_RIGHTUP),
                "middle": (self.MOUSEEVENTF_MIDDLEDOWN, self.MOUSEEVENTF_MIDDLEUP),
            }.get(btn, (self.MOUSEEVENTF_LEFTDOWN, self.MOUSEEVENTF_LEFTUP))
            if act == "down":
                self._emit_mouse(flags=down_f)
            elif act == "up":
                self._emit_mouse(flags=up_f)
            elif act == "dblclick":
                self._emit_mouse(flags=down_f | up_f)
                self._emit_mouse(flags=down_f | up_f)
            else:
                self._emit_mouse(flags=down_f)
                self._emit_mouse(flags=up_f)
            return True
        if ev_type == "scroll":
            dy = max(-240, min(240, int(ev.get("dy", 0))))
            dx = max(-240, min(240, int(ev.get("dx", 0))))
            if dy != 0:
                self._emit_mouse(data=dy, flags=self.MOUSEEVENTF_WHEEL)
            if dx != 0:
                self._emit_mouse(data=dx, flags=self.MOUSEEVENTF_HWHEEL)
            return True
        if ev_type == "zoom":
            delta = max(-240, min(240, int(ev.get("delta", 0))))
            if delta == 0:
                return False
            self._emit_vk(0x11, up=False)  # VK_CONTROL down
            self._emit_mouse(data=delta, flags=self.MOUSEEVENTF_WHEEL)
            self._emit_vk(0x11, up=True)   # VK_CONTROL up
            return True
        if ev_type == "media":
            act = str(ev.get("action") or "").lower()
            if act in ("present_start", "present_current"):
                return self._dispatch_present_action(act)
            vk = _MEDIA_VK_MAP.get(act)
            if not vk:
                return False
            self._emit_vk(vk, up=False)
            self._emit_vk(vk, up=True)
            return True
        if ev_type == "key":
            vk = _PC_KEY_VK_MAP.get(str(ev.get("name") or "").lower())
            if not vk:
                return False
            act = str(ev.get("action") or "press").lower()
            if act == "down":
                self._emit_vk(vk, up=False)
                with self._held_keys_lock:
                    self._held_keys.add(vk)
            elif act == "up":
                self._emit_vk(vk, up=True)
                with self._held_keys_lock:
                    self._held_keys.discard(vk)
            else:
                self._emit_vk(vk, up=False)
                self._emit_vk(vk, up=True)
            return True
        if ev_type == "key_vk":
            act = str(ev.get("action") or "press").lower()
            if act == "release_all":
                self.release_all_keys()
                return True
            vk = int(ev.get("vk", 0))
            if vk not in _ALLOWED_KEY_VKS:
                return False
            if act == "down":
                self._emit_vk(vk, up=False)
                with self._held_keys_lock:
                    self._held_keys.add(vk)
            elif act == "up":
                self._emit_vk(vk, up=True)
                with self._held_keys_lock:
                    self._held_keys.discard(vk)
            else:
                self._emit_vk(vk, up=False)
                self._emit_vk(vk, up=True)
            return True
        if ev_type == "key_release_all":
            self.release_all_keys()
            return True
        if ev_type == "text":
            txt = str(ev.get("text") or "")[:120]
            if not txt:
                return False
            for ch in txt:
                if ord(ch) < 32:
                    continue
                utf16 = ch.encode("utf-16-le")
                for i in range(0, len(utf16), 2):
                    self._emit_unicode_char(int.from_bytes(utf16[i:i+2], "little"))
            return True
        return False


_DRIVER = _Win32InputDriver()

_GAMEPAD_FALLBACK_BIT_VK = {
    0x0001: 0x26,  # D-Pad Up
    0x0002: 0x28,  # D-Pad Down
    0x0004: 0x25,  # D-Pad Left
    0x0008: 0x27,  # D-Pad Right
    0x0010: 0x1B,  # Start/Menu -> Esc
    0x0020: 0x4D,  # Back/View -> M
    0x0100: 0x51,  # LB -> Q
    0x0200: 0x09,  # RB -> Tab
    0x1000: 0x20,  # A -> Space
    0x2000: 0x11,  # B -> Ctrl
    0x4000: 0x45,  # X -> E
    0x8000: 0x52,  # Y -> R
}


class _VirtualXboxGamepad:
    """Virtual Xbox 360 gamepad via vgamepad + ViGEmBus with safe keyboard fallback and zero-lag direct updates."""

    def __init__(self, driver: _Win32InputDriver):
        self._driver = driver
        self._gp = None
        self._gp_lock = threading.Lock()
        self._backend: Optional[str] = None
        self._vigem_installed = False
        self._status_sent = False
        self._held_vks: set = set()
        self._held_lt = False
        self._held_rt = False
        self._warned_fallback = False
        self._cur_buttons = 0
        self._cur_lt = 0
        self._cur_rt = 0
        self._cur_lx = 0
        self._cur_ly = 0
        self._cur_rx = 0
        self._cur_ry = 0

    def start_interpolator(self) -> None:
        """Retained for API compatibility; analog sticks now apply directly with zero smoothing lag."""
        return None

    def stop_interpolator(self) -> None:
        """Retained for API compatibility."""
        return None

    def prewarm(self, log_fn: Optional[Callable[[str], None]] = None) -> str:
        """Initialize the virtual XInput device at session start so the first press has zero cold-start delay."""
        with self._gp_lock:
            return self._ensure_backend(log_fn=log_fn)

    def _ensure_backend(self, log_fn: Optional[Callable[[str], None]] = None) -> str:
        if self._gp is not None:
            return "xinput"
        if self._backend == "keyboard_fallback":
            return "keyboard_fallback"
        try:
            import vgamepad as vg  # type: ignore

            gp = vg.VX360Gamepad()
            self._gp = gp
            self._backend = "xinput"
            self._vigem_installed = True
            self._status_sent = False
            if log_fn:
                try:
                    log_fn("[RemoteInput] Virtual Xbox 360 controller (XInput/ViGEmBus) initialized.")
                except Exception:
                    pass
            return "xinput"
        except Exception as exc:
            self._gp = None
            self._backend = "keyboard_fallback"
            self._vigem_installed = False
            self._status_sent = False
            if not self._warned_fallback and log_fn:
                self._warned_fallback = True
                try:
                    log_fn(
                        f"[RemoteInput] ViGEmBus XInput unavailable ({exc}); using Keyboard/Mouse fallback for Xbox layout."
                    )
                except Exception:
                    pass
            return "keyboard_fallback"

    def consume_status_notification(self) -> Optional[Dict[str, Any]]:
        if self._status_sent or self._backend is None:
            return None
        self._status_sent = True
        return {
            "type": "gamepad_status",
            "backend": self._backend,
            "vigem_installed": self._vigem_installed,
        }

    def apply_state(self, ev: Dict[str, Any], log_fn: Optional[Callable[[str], None]] = None) -> bool:
        buttons = int(ev.get("buttons", 0)) & 0xFFFF
        lt = max(0, min(255, int(ev.get("lt", 0))))
        rt = max(0, min(255, int(ev.get("rt", 0))))
        lx = max(-32768, min(32767, int(ev.get("lx", 0))))
        ly = max(-32768, min(32767, int(ev.get("ly", 0))))
        rx = max(-32768, min(32767, int(ev.get("rx", 0))))
        ry = max(-32768, min(32767, int(ev.get("ry", 0))))

        with self._gp_lock:
            mode = self._ensure_backend(log_fn=log_fn)
            if mode == "xinput" and self._gp is not None:
                try:
                    if (
                        buttons != self._cur_buttons
                        or lt != self._cur_lt
                        or rt != self._cur_rt
                        or lx != self._cur_lx
                        or ly != self._cur_ly
                        or rx != self._cur_rx
                        or ry != self._cur_ry
                    ):
                        self._cur_buttons = buttons
                        self._cur_lt = lt
                        self._cur_rt = rt
                        self._cur_lx = lx
                        self._cur_ly = ly
                        self._cur_rx = rx
                        self._cur_ry = ry
                        self._gp.report.wButtons = buttons
                        self._gp.left_trigger(value=lt)
                        self._gp.right_trigger(value=rt)
                        self._gp.left_joystick(x_value=lx, y_value=ly)
                        self._gp.right_joystick(x_value=rx, y_value=ry)
                        self._gp.update()
                    return True
                except Exception as exc:
                    self._gp = None
                    self._backend = "keyboard_fallback"
                    self._vigem_installed = False
                    self._status_sent = False
                    if log_fn:
                        try:
                            log_fn(f"[RemoteInput] XInput update failed ({exc}); switching to Keyboard/Mouse fallback.")
                        except Exception:
                            pass

            desired_vks: set = set()
            for bit, vk in _GAMEPAD_FALLBACK_BIT_VK.items():
                if buttons & bit:
                    desired_vks.add(vk)
            if ly > 10000:
                desired_vks.add(0x57)  # W
            elif ly < -10000:
                desired_vks.add(0x53)  # S
            if lx < -10000:
                desired_vks.add(0x41)  # A
            elif lx > 10000:
                desired_vks.add(0x44)  # D

            for vk in list(self._held_vks - desired_vks):
                self._driver._emit_vk(vk, up=True)
            for vk in list(desired_vks - self._held_vks):
                self._driver._emit_vk(vk, up=False)
            self._held_vks = desired_vks

            want_lt = lt >= 128
            if want_lt != self._held_lt:
                self._driver._emit_mouse(
                    flags=(self._driver.MOUSEEVENTF_RIGHTDOWN if want_lt else self._driver.MOUSEEVENTF_RIGHTUP)
                )
                self._held_lt = want_lt

            want_rt = rt >= 128
            if want_rt != self._held_rt:
                self._driver._emit_mouse(
                    flags=(self._driver.MOUSEEVENTF_LEFTDOWN if want_rt else self._driver.MOUSEEVENTF_LEFTUP)
                )
                self._held_rt = want_rt

            mdx = int(rx / 1800) if abs(rx) > 6000 else 0
            mdy = int(-ry / 1800) if abs(ry) > 6000 else 0
            if mdx != 0 or mdy != 0:
                self._driver._emit_mouse(dx=mdx, dy=mdy, flags=self._driver.MOUSEEVENTF_MOVE)
            return True

    def _reset_active_outputs_locked(self) -> None:
        self._cur_buttons = 0
        self._cur_lt = 0
        self._cur_rt = 0
        self._cur_lx = 0
        self._cur_ly = 0
        self._cur_rx = 0
        self._cur_ry = 0
        if self._gp is not None:
            try:
                self._gp.report.wButtons = 0
                self._gp.left_trigger(value=0)
                self._gp.right_trigger(value=0)
                self._gp.left_joystick(x_value=0, y_value=0)
                self._gp.right_joystick(x_value=0, y_value=0)
                self._gp.update()
            except Exception:
                pass
        for vk in list(self._held_vks):
            try:
                self._driver._emit_vk(vk, up=True)
            except Exception:
                pass
        self._held_vks.clear()
        if self._held_lt:
            try:
                self._driver._emit_mouse(flags=self._driver.MOUSEEVENTF_RIGHTUP)
            except Exception:
                pass
            self._held_lt = False
        if self._held_rt:
            try:
                self._driver._emit_mouse(flags=self._driver.MOUSEEVENTF_LEFTUP)
            except Exception:
                pass
            self._held_rt = False

    def reset_inputs(self) -> None:
        """Zero all buttons/triggers/sticks cleanly without unplugging the virtual XInput controller."""
        with self._gp_lock:
            self._reset_active_outputs_locked()

    def release(self) -> None:
        self.stop_interpolator()
        with self._gp_lock:
            self._reset_active_outputs_locked()
            self._gp = None
            self._backend = None
            self._status_sent = False


_GAMEPAD = _VirtualXboxGamepad(_DRIVER)

_LASER_SIZE = 36
_LASER_HALF = _LASER_SIZE // 2


def _build_laser_bgra_bitmap(size: int = _LASER_SIZE) -> bytes:
    """Build premultiplied 32-bit BGRA bitmap for a crisp glowing crimson presentation laser dot."""
    buf = bytearray(size * size * 4)
    center = (size - 1) / 2.0
    max_r = (size / 2.0) - 1.0
    for y in range(size):
        for x in range(size):
            r = math.hypot(x - center, y - center)
            if r > max_r:
                continue
            if r <= 4.0:
                alpha = 255
                red = 255
                core = int(110 + (1.0 - r / 4.0) * 145)
                green = core
                blue = core
            elif r <= 7.0:
                t = (r - 4.0) / 3.0
                alpha = int(255 * (1.0 - t * 0.25))
                red = 255
                green = int(32 * (1.0 - t))
                blue = int(32 * (1.0 - t))
            else:
                t = (r - 7.0) / max(1.0, max_r - 7.0)
                alpha = int(185 * ((1.0 - t) ** 2.3))
                red = 255
                green = 16
                blue = 16
            if alpha <= 0:
                continue
            idx = (y * size + x) * 4
            buf[idx] = (blue * alpha) // 255
            buf[idx + 1] = (green * alpha) // 255
            buf[idx + 2] = (red * alpha) // 255
            buf[idx + 3] = alpha
    return bytes(buf)


class _LaserOverlayManager:
    """Click-through topmost Win32 layered red laser dot spanning all connected monitors."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = False
        self._multi_monitor = True
        self._bounds: Tuple[int, int, int, int] = (0, 0, 1920, 1080)
        self._monitors: List[Tuple[int, int, int, int]] = [(0, 0, 1920, 1080)]
        self._x = 960
        self._y = 540
        self._hwnd: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._sync_msg = 0x8000 + 101  # WM_APP + 101
        self._close_msg = 0x0010       # WM_CLOSE
        self._bgra_bytes: Optional[bytes] = None

    def _query_monitor_rects(self) -> List[Tuple[int, int, int, int]]:
        if sys.platform != "win32":
            return []
        try:
            import ctypes.wintypes as wintypes

            user32 = ctypes.windll.user32
            rects: List[Tuple[int, int, int, int]] = []
            MONITORENUMPROC = ctypes.WINFUNCTYPE(
                wintypes.BOOL,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.RECT),
                ctypes.c_ssize_t,
            )
            user32.EnumDisplayMonitors.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                MONITORENUMPROC,
                ctypes.c_ssize_t,
            ]
            user32.EnumDisplayMonitors.restype = wintypes.BOOL

            @MONITORENUMPROC
            def _cb(_hmon, _hdc, lprect, _data):
                if lprect:
                    rc = lprect.contents
                    l, t, r, b = int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
                    if r > l and b > t:
                        rects.append((l, t, r, b))
                return True

            user32.EnumDisplayMonitors(None, None, _cb, 0)
            if rects:
                return rects

            vx = int(user32.GetSystemMetrics(76) or 0)  # SM_XVIRTUALSCREEN
            vy = int(user32.GetSystemMetrics(77) or 0)  # SM_YVIRTUALSCREEN
            vw = int(user32.GetSystemMetrics(78) or 0)  # SM_CXVIRTUALSCREEN
            vh = int(user32.GetSystemMetrics(79) or 0)  # SM_CYVIRTUALSCREEN
            if vw > 0 and vh > 0:
                return [(vx, vy, vx + vw, vy + vh)]
        except Exception:
            pass
        return []

    @staticmethod
    def _clamp_to_monitors(x: int, y: int, monitors: List[Tuple[int, int, int, int]]) -> Tuple[int, int]:
        if not monitors:
            return x, y
        for l, t, r, b in monitors:
            if l <= x < r and t <= y < b:
                return x, y
        best_x, best_y = x, y
        best_dist = None
        for l, t, r, b in monitors:
            cx = max(l, min(r - 1, x))
            cy = max(t, min(b - 1, y))
            dist = (x - cx) * (x - cx) + (y - cy) * (y - cy)
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best_x, best_y = cx, cy
        return best_x, best_y

    def _query_active_monitor_bounds(self) -> Tuple[int, int, int, int]:
        if sys.platform != "win32":
            return (0, 0, 1920, 1080)
        try:
            import ctypes.wintypes as wintypes

            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = ctypes.c_void_p

            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL

            fg = user32.GetForegroundWindow()
            fg_bounds = (0, 0, max(320, int(user32.GetSystemMetrics(0) or 1920)), max(240, int(user32.GetSystemMetrics(1) or 1080)))
            hmon = user32.MonitorFromWindow(fg, 2)  # MONITOR_DEFAULTTONEAREST
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    l, t, r, b = int(mi.rcMonitor.left), int(mi.rcMonitor.top), int(mi.rcMonitor.right), int(mi.rcMonitor.bottom)
                    if r > l and b > t:
                        fg_bounds = (l, t, r, b)

            # Query visible top-level windows to detect Slide Show displays (over Presenter View focus)
            monitors = self._query_monitor_rects() or [fg_bounds]
            if len(monitors) > 1:
                WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.c_ssize_t)
                user32.EnumWindows.argtypes = [WNDENUMPROC, ctypes.c_ssize_t]
                user32.EnumWindows.restype = wintypes.BOOL
                user32.IsWindowVisible.argtypes = [wintypes.HWND]
                user32.IsWindowVisible.restype = wintypes.BOOL
                user32.IsIconic.argtypes = [wintypes.HWND]
                user32.IsIconic.restype = wintypes.BOOL
                user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                user32.GetWindowRect.restype = wintypes.BOOL
                user32.GetClassNameW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
                user32.GetWindowTextW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]

                win_infos: List[Tuple[str, str, Tuple[int, int, int, int]]] = []
                tbuf = ctypes.create_unicode_buffer(256)
                cbuf = ctypes.create_unicode_buffer(128)

                @WNDENUMPROC
                def _win_cb(hwnd_val, _lparam):
                    try:
                        if not user32.IsWindowVisible(hwnd_val) or user32.IsIconic(hwnd_val):
                            return True
                        rc = wintypes.RECT()
                        if not user32.GetWindowRect(hwnd_val, ctypes.byref(rc)):
                            return True
                        wl, wt, wr, wb = int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
                        if (wr - wl) < 200 or (wb - wt) < 150:
                            return True
                        user32.GetWindowTextW(hwnd_val, tbuf, 256)
                        user32.GetClassNameW(hwnd_val, cbuf, 128)
                        win_infos.append((str(tbuf.value or "").lower(), str(cbuf.value or "").lower(), (wl, wt, wr, wb)))
                    except Exception:
                        pass
                    return True

                user32.EnumWindows(_win_cb, 0)
                fg_title = ""
                if fg:
                    user32.GetWindowTextW(fg, tbuf, 256)
                    fg_title = str(tbuf.value or "").lower()
                return _select_presentation_spawn_bounds(win_infos, monitors, fg_bounds, fg_title=fg_title)

            return fg_bounds
        except Exception:
            return (0, 0, 1920, 1080)

    def _ensure_overlay_window(self) -> None:
        if sys.platform != "win32":
            return
        if self._hwnd and self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._win32_loop,
            name="RemoteLaserOverlay",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(1.0)

    def _win32_loop(self) -> None:
        _boost_current_thread_priority()
        try:
            import ctypes.wintypes as wintypes

            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            kernel32 = ctypes.windll.kernel32
            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.SetWindowPos.restype = wintypes.BOOL
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.ShowWindow.restype = wintypes.BOOL
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow.restype = wintypes.BOOL
            user32.PostQuitMessage.argtypes = [ctypes.c_int]
            user32.PostQuitMessage.restype = None
            user32.GetDC.argtypes = [wintypes.HWND]
            user32.GetDC.restype = wintypes.HDC
            user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            user32.ReleaseDC.restype = ctypes.c_int
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.TranslateMessage.restype = wintypes.BOOL
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = LRESULT
            user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
            user32.UnregisterClassW.restype = wintypes.BOOL
            gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
            gdi32.CreateCompatibleDC.restype = wintypes.HDC
            gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            gdi32.SelectObject.restype = wintypes.HGDIOBJ
            gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            gdi32.DeleteObject.restype = wintypes.BOOL
            gdi32.DeleteDC.argtypes = [wintypes.HDC]
            gdi32.DeleteDC.restype = wintypes.BOOL

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON),
                ]

            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", wintypes.DWORD),
                    ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD),
                    ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD),
                    ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD),
                ]

            class BITMAPINFO(ctypes.Structure):
                _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

            class BLENDFUNCTION(ctypes.Structure):
                _fields_ = [
                    ("BlendOp", ctypes.c_ubyte),
                    ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte),
                    ("AlphaFormat", ctypes.c_ubyte),
                ]

            mgr = self
            is_shown = False

            def _sync_hwnd_state(hwnd_val: int) -> None:
                nonlocal is_shown
                with mgr._lock:
                    is_on = mgr._active
                    px = mgr._x
                    py = mgr._y
                if is_on:
                    if not is_shown:
                        is_shown = True
                        user32.SetWindowPos(
                            hwnd_val,
                            wintypes.HWND(-1),  # HWND_TOPMOST
                            int(px - _LASER_HALF),
                            int(py - _LASER_HALF),
                            _LASER_SIZE,
                            _LASER_SIZE,
                            0x0001 | 0x0010 | 0x0040,  # SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
                        )
                    else:
                        user32.SetWindowPos(
                            hwnd_val,
                            None,
                            int(px - _LASER_HALF),
                            int(py - _LASER_HALF),
                            0,
                            0,
                            0x0004 | 0x0001 | 0x0010,  # SWP_NOZORDER | SWP_NOSIZE | SWP_NOACTIVATE
                        )
                elif is_shown:
                    is_shown = False
                    user32.ShowWindow(hwnd_val, 0)  # SW_HIDE

            @WNDPROC
            def _wnd_proc(hwnd_val, msg, wparam, lparam):
                if msg == mgr._sync_msg:
                    _sync_hwnd_state(hwnd_val)
                    return 0
                if msg == 0x0010:  # WM_CLOSE
                    user32.DestroyWindow(hwnd_val)
                    return 0
                if msg == 0x0002:  # WM_DESTROY
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd_val, msg, wparam, lparam)

            h_inst = kernel32.GetModuleHandleW(None)
            cls_name = f"MyServerLaserDot_{id(self)}"
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = _wnd_proc
            wc.hInstance = h_inst
            wc.lpszClassName = cls_name
            user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
            user32.RegisterClassExW.restype = wintypes.ATOM
            user32.RegisterClassExW(ctypes.byref(wc))

            ex_style = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000
            # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            hwnd = user32.CreateWindowExW(
                ex_style,
                cls_name,
                "",
                0x80000000,  # WS_POPUP
                0,
                0,
                _LASER_SIZE,
                _LASER_SIZE,
                None,
                None,
                h_inst,
                None,
            )
            if not hwnd:
                self._ready.set()
                return

            if self._bgra_bytes is None:
                self._bgra_bytes = _build_laser_bgra_bitmap(_LASER_SIZE)

            hdc_screen = user32.GetDC(0)
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = _LASER_SIZE
            bmi.bmiHeader.biHeight = -_LASER_SIZE  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            bits_ptr = ctypes.c_void_p()
            gdi32.CreateDIBSection.argtypes = [
                wintypes.HDC,
                ctypes.POINTER(BITMAPINFO),
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p),
                wintypes.HANDLE,
                wintypes.DWORD,
            ]
            gdi32.CreateDIBSection.restype = wintypes.HBITMAP
            h_bmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
            if h_bmp and bits_ptr.value:
                ctypes.memmove(bits_ptr, self._bgra_bytes, len(self._bgra_bytes))
                old_bmp = gdi32.SelectObject(hdc_mem, h_bmp)
                pt_dst = wintypes.POINT(self._x - _LASER_HALF, self._y - _LASER_HALF)
                sz = wintypes.SIZE(_LASER_SIZE, _LASER_SIZE)
                pt_src = wintypes.POINT(0, 0)
                blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
                user32.UpdateLayeredWindow.argtypes = [
                    wintypes.HWND,
                    wintypes.HDC,
                    ctypes.POINTER(wintypes.POINT),
                    ctypes.POINTER(wintypes.SIZE),
                    wintypes.HDC,
                    ctypes.POINTER(wintypes.POINT),
                    wintypes.COLORREF,
                    ctypes.POINTER(BLENDFUNCTION),
                    wintypes.DWORD,
                ]
                user32.UpdateLayeredWindow.restype = wintypes.BOOL
                user32.UpdateLayeredWindow(
                    hwnd,
                    hdc_screen,
                    ctypes.byref(pt_dst),
                    ctypes.byref(sz),
                    hdc_mem,
                    ctypes.byref(pt_src),
                    0,
                    ctypes.byref(blend),
                    2,  # ULW_ALPHA
                )
                gdi32.SelectObject(hdc_mem, old_bmp)
            if h_bmp:
                gdi32.DeleteObject(h_bmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)

            self._hwnd = int(hwnd)
            self._ready.set()
            _sync_hwnd_state(hwnd)

            msg_struct = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg_struct))
                user32.DispatchMessageW(ctypes.byref(msg_struct))

            self._hwnd = None
            try:
                user32.UnregisterClassW(cls_name, h_inst)
            except Exception:
                pass
        except Exception:
            self._hwnd = None
            self._ready.set()

    def _notify_window(self) -> None:
        if sys.platform != "win32":
            return
        hwnd = self._hwnd
        if hwnd:
            try:
                import ctypes.wintypes as wintypes

                u32 = ctypes.windll.user32
                u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                u32.PostMessageW.restype = wintypes.BOOL
                u32.PostMessageW(ctypes.c_void_p(hwnd), self._sync_msg, 0, 0)
            except Exception:
                pass

    def handle_event(self, ev: Dict[str, Any]) -> bool:
        action = str(ev.get("action") or "move").strip().lower()
        dx = max(-250, min(250, int(ev.get("dx", 0))))
        dy = max(-250, min(250, int(ev.get("dy", 0))))
        if action == "stop":
            self.stop()
            return True
        if action in ("scope_active", "scope_all"):
            allow_multi = action == "scope_all"
            with self._lock:
                self._multi_monitor = allow_multi
                if self._active:
                    rects = self._monitors if allow_multi else [self._bounds]
                    self._x, self._y = self._clamp_to_monitors(self._x, self._y, rects)
            if self._active:
                self._notify_window()
            return True
        if action not in ("start", "move"):
            return False

        if action == "start" or not self._active:
            bounds = self._query_active_monitor_bounds()
            monitors = self._query_monitor_rects()
            if not monitors:
                monitors = [bounds]
            elif bounds not in monitors:
                monitors = [bounds] + monitors
            with self._lock:
                self._bounds = bounds
                self._monitors = monitors
                self._x = (bounds[0] + bounds[2]) // 2
                self._y = (bounds[1] + bounds[3]) // 2
                self._active = True
            self._ensure_overlay_window()
            if action == "move" and (dx != 0 or dy != 0):
                with self._lock:
                    rects = self._monitors if self._multi_monitor else [self._bounds]
                    self._x, self._y = self._clamp_to_monitors(self._x + dx, self._y + dy, rects)
            self._notify_window()
            return True

        with self._lock:
            rects = self._monitors if self._multi_monitor else [self._bounds]
            self._x, self._y = self._clamp_to_monitors(self._x + dx, self._y + dy, rects)
        self._notify_window()
        return True

    def stop(self) -> None:
        with self._lock:
            was_active = self._active
            self._active = False
        if was_active:
            self._notify_window()

    def shutdown(self) -> None:
        self.stop()
        if sys.platform == "win32":
            hwnd = self._hwnd
            if hwnd:
                try:
                    import ctypes.wintypes as wintypes

                    u32 = ctypes.windll.user32
                    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                    u32.PostMessageW.restype = wintypes.BOOL
                    u32.PostMessageW(ctypes.c_void_p(hwnd), self._close_msg, 0, 0)
                except Exception:
                    pass


_LASER = _LaserOverlayManager()


def coalesce_remote_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse bursts of stale gamepad_state/move/scroll frames so bursts jump cleanly to latest state."""
    if len(events) <= 1:
        return list(events)
    out: List[Dict[str, Any]] = []
    pending_gamepad_idx: Optional[int] = None
    for ev in events:
        if not isinstance(ev, dict):
            continue
        et = str(ev.get("type") or "").lower()
        if et == "gamepad_state":
            if pending_gamepad_idx is not None:
                out[pending_gamepad_idx] = ev
            else:
                pending_gamepad_idx = len(out)
                out.append(ev)
        elif et == "gamepad_release":
            if pending_gamepad_idx is not None:
                out[pending_gamepad_idx] = ev
                pending_gamepad_idx = None
            else:
                out.append(ev)
        elif et == "move" and out and str(out[-1].get("type") or "").lower() == "move":
            prev = out[-1]
            out[-1] = {
                "type": "move",
                "dx": max(-300, min(300, int(prev.get("dx", 0)) + int(ev.get("dx", 0)))),
                "dy": max(-300, min(300, int(prev.get("dy", 0)) + int(ev.get("dy", 0)))),
            }
        elif (
            et == "laser"
            and str(ev.get("action") or "").lower() == "move"
            and out
            and str(out[-1].get("type") or "").lower() == "laser"
            and str(out[-1].get("action") or "").lower() == "move"
        ):
            prev = out[-1]
            out[-1] = {
                "type": "laser",
                "action": "move",
                "dx": max(-250, min(250, int(prev.get("dx", 0)) + int(ev.get("dx", 0)))),
                "dy": max(-250, min(250, int(prev.get("dy", 0)) + int(ev.get("dy", 0)))),
            }
        elif et == "scroll" and out and str(out[-1].get("type") or "").lower() == "scroll":
            prev = out[-1]
            out[-1] = {
                "type": "scroll",
                "dx": max(-240, min(240, int(prev.get("dx", 0)) + int(ev.get("dx", 0)))),
                "dy": max(-240, min(240, int(prev.get("dy", 0)) + int(ev.get("dy", 0)))),
            }
        elif et == "zoom" and out and str(out[-1].get("type") or "").lower() == "zoom":
            prev = out[-1]
            out[-1] = {
                "type": "zoom",
                "delta": max(-240, min(240, int(prev.get("delta", 0)) + int(ev.get("delta", 0)))),
            }
        else:
            out.append(ev)
    return out


_UDP_MAGIC_REQ = b"MSGP"
_UDP_MAGIC_ACK = b"MSPA"
_UDP_TYPE_PING = 1
_UDP_TYPE_GAMEPAD = 2
_UDP_TYPE_MOVE = 3
_UDP_TYPE_RELEASE = 4
_UDP_TYPE_LASER = 5
_UDP_TYPE_CLICK = 6
_UDP_TYPE_ZOOM = 7
_UDP_TYPE_SCROLL = 8
_UDP_TYPE_KEY = 9
_UDP_CLICK_BUTTONS = ("left", "right", "middle")
_UDP_CLICK_ACTIONS = ("click", "down", "up", "dblclick")
_UDP_KEY_ACTIONS = ("up", "down", "press", "release_all")


class _DirectUdpServer:
    """Authenticated Direct LAN/Mesh UDP fast-path for ultra-low-latency gamepad and pointer input."""

    def __init__(
        self,
        dispatch_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
        status_notify_fn: Optional[Callable[[], None]] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ):
        self._dispatch_fn = dispatch_fn or (lambda ev: dispatch_remote_input_event(ev, log_fn=log_fn))
        self._status_notify_fn = status_notify_fn
        self._log_fn = log_fn
        self._key = os.urandom(32)
        self._sock: Optional[socket.socket] = None
        self._port: int = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_seq: int = 0

    @property
    def port(self) -> int:
        return self._port

    @property
    def key_b64(self) -> str:
        return base64.b64encode(self._key).decode("ascii")

    def start(self) -> Tuple[List[str], int, str]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
        except Exception:
            pass
        sock.bind(("0.0.0.0", 0))
        sock.settimeout(0.5)
        self._sock = sock
        self._port = int(sock.getsockname()[1])
        self._stop.clear()
        self._last_seq = 0
        self._thread = threading.Thread(
            target=self._recv_loop,
            name="RemoteDirectUdpServer",
            daemon=True,
        )
        self._thread.start()
        ips = _collect_local_lan_ipv4s()
        return ips, self._port, self.key_b64

    def stop(self) -> None:
        self._stop.set()
        s = self._sock
        self._sock = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=0.5)
            except Exception:
                pass

    def decode_packet(self, raw: bytes) -> Optional[Tuple[int, int, Optional[Dict[str, Any]]]]:
        """Verify HMAC-SHA256 tag and sequence order; return (pkt_type, seq, event_dict) or None."""
        if not raw or len(raw) < 17 or raw[:4] != _UDP_MAGIC_REQ:
            return None
        body_and_hdr = raw[:-8]
        tag = raw[-8:]
        expected = hmac.new(self._key, body_and_hdr, hashlib.sha256).digest()[:8]
        if not hmac.compare_digest(tag, expected):
            return None
        pkt_type = raw[4]
        seq = struct.unpack("<I", raw[5:9])[0]
        if seq == 0 or seq <= self._last_seq:
            return None
        self._last_seq = seq
        payload = raw[9:-8]
        if pkt_type == _UDP_TYPE_PING:
            return pkt_type, seq, None
        if pkt_type == _UDP_TYPE_GAMEPAD:
            if len(payload) != 12:
                return None
            buttons, lt, rt, lx, ly, rx, ry = struct.unpack("<HBBhhhh", payload)
            return pkt_type, seq, {
                "type": "gamepad_state",
                "buttons": buttons,
                "lt": lt,
                "rt": rt,
                "lx": max(-32768, min(32767, int(lx))),
                "ly": max(-32768, min(32767, int(ly))),
                "rx": max(-32768, min(32767, int(rx))),
                "ry": max(-32768, min(32767, int(ry))),
            }
        if pkt_type == _UDP_TYPE_MOVE:
            if len(payload) != 4:
                return None
            dx, dy = struct.unpack("<hh", payload)
            return pkt_type, seq, {
                "type": "move",
                "dx": max(-300, min(300, int(dx))),
                "dy": max(-300, min(300, int(dy))),
            }
        if pkt_type == _UDP_TYPE_RELEASE:
            return pkt_type, seq, {"type": "gamepad_release"}
        if pkt_type == _UDP_TYPE_LASER:
            if len(payload) != 5:
                return None
            mode, dx, dy = struct.unpack("<Bhh", payload)
            act = (
                "start" if mode == 1 else
                ("move" if mode == 2 else
                 ("scope_active" if mode == 3 else
                  ("scope_all" if mode == 4 else "stop")))
            )
            return pkt_type, seq, {
                "type": "laser",
                "action": act,
                "dx": max(-250, min(250, int(dx))),
                "dy": max(-250, min(250, int(dy))),
            }
        if pkt_type == _UDP_TYPE_CLICK:
            if len(payload) != 2:
                return None
            btn_idx, act_idx = struct.unpack("<BB", payload)
            if btn_idx >= len(_UDP_CLICK_BUTTONS) or act_idx >= len(_UDP_CLICK_ACTIONS):
                return None
            return pkt_type, seq, {
                "type": "click",
                "button": _UDP_CLICK_BUTTONS[btn_idx],
                "action": _UDP_CLICK_ACTIONS[act_idx],
            }
        if pkt_type == _UDP_TYPE_ZOOM:
            if len(payload) != 2:
                return None
            (delta,) = struct.unpack("<h", payload)
            return pkt_type, seq, {
                "type": "zoom",
                "delta": max(-240, min(240, int(delta))),
            }
        if pkt_type == _UDP_TYPE_SCROLL:
            if len(payload) != 4:
                return None
            dx, dy = struct.unpack("<hh", payload)
            return pkt_type, seq, {
                "type": "scroll",
                "dx": max(-240, min(240, int(dx))),
                "dy": max(-240, min(240, int(dy))),
            }
        if pkt_type == _UDP_TYPE_KEY:
            if len(payload) != 3:
                return None
            vk, act_idx = struct.unpack("<HB", payload)
            if act_idx >= len(_UDP_KEY_ACTIONS):
                return None
            act_name = _UDP_KEY_ACTIONS[act_idx]
            if act_name == "release_all":
                return pkt_type, seq, {"type": "key_release_all"}
            if vk not in _ALLOWED_KEY_VKS:
                return None
            return pkt_type, seq, {
                "type": "key_vk",
                "vk": int(vk),
                "action": act_name,
            }
        return None

    def _send_pong(self, addr: Tuple[str, int], seq: int) -> None:
        sock = self._sock
        if sock is None:
            return
        hdr = _UDP_MAGIC_ACK + bytes([_UDP_TYPE_PING]) + struct.pack("<I", seq)
        tag = hmac.new(self._key, hdr, hashlib.sha256).digest()[:8]
        try:
            sock.sendto(hdr + tag, addr)
        except Exception:
            pass

    def _recv_loop(self) -> None:
        _boost_current_thread_priority()
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                sock.settimeout(0.5)
                first_raw, first_addr = sock.recvfrom(256)
            except socket.timeout:
                continue
            except OSError:
                break
            packets = [(first_raw, first_addr)]
            try:
                sock.settimeout(0.0)
                while len(packets) < 128:
                    try:
                        r, a = sock.recvfrom(256)
                        packets.append((r, a))
                    except (BlockingIOError, socket.timeout, OSError):
                        break
            except Exception:
                pass
            batch_events: List[Dict[str, Any]] = []
            saw_gamepad = False
            for raw, addr in packets:
                decoded = self.decode_packet(raw)
                if decoded is None:
                    continue
                pkt_type, seq, ev = decoded
                if pkt_type == _UDP_TYPE_PING:
                    self._send_pong(addr, seq)
                elif ev is not None:
                    if ev.get("type") == "gamepad_state":
                        saw_gamepad = True
                    batch_events.append(ev)
            if batch_events:
                for ev in coalesce_remote_events(batch_events):
                    self._dispatch_fn(ev)
                if saw_gamepad and self._status_notify_fn is not None:
                    try:
                        self._status_notify_fn()
                    except Exception:
                        pass


def get_remote_input_status() -> Dict[str, Any]:
    """Return lightweight diagnostics for PC/gamepad input synthesis."""
    with _DRIVER._held_keys_lock:
        held_count = len(_DRIVER._held_keys)
    return {
        "uipi_blocked": bool(_DRIVER._uipi_blocked),
        "held_keys": held_count,
    }


def dispatch_remote_input_event(ev: Dict[str, Any], log_fn: Optional[Callable[[str], None]] = None) -> bool:
    """Public dispatcher entry point (easy to mock in unit tests)."""
    ev_type = str(ev.get("type") or "").lower()
    if ev_type == "gamepad_prepare":
        _GAMEPAD.prewarm(log_fn=log_fn)
        return True
    if ev_type == "gamepad_disconnect":
        _GAMEPAD.release()
        return True
    if ev_type == "gamepad_state":
        return _GAMEPAD.apply_state(ev, log_fn=log_fn)
    if ev_type == "gamepad_release":
        _GAMEPAD.reset_inputs()
        return True
    if ev_type == "laser":
        return _LASER.handle_event(ev)
    return _DRIVER.dispatch(ev)


def disconnect_active_remote_session() -> None:
    """Immediately drop any active controller/agent WebSocket (e.g. on toggle-off or revoke)."""
    _LASER.shutdown()
    _GAMEPAD.release()
    _DRIVER.release_all_keys()
    with _ACTIVE_WS_LOCK:
        ws = _ACTIVE_WS
    if ws is not None:
        ws.close()


def _worker_loop(
    get_conn_fn: Callable[..., Dict[str, Any]],
    on_toast_fn: Optional[Callable] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> None:
    global _ACTIVE_WS
    _boost_current_thread_priority()
    backoff = 2.0
    force_refresh_next = False
    while not _WORKER_STOP.is_set():
        _WORKER_WAKE.clear()
        info = {}
        try:
            try:
                info = get_conn_fn(force_refresh=force_refresh_next) or {}
            except TypeError:
                info = get_conn_fn() or {}
        except Exception:
            info = {}
        force_refresh_next = False
        enabled = bool(info.get("enabled", False))
        backend_url = str(info.get("backend_url") or "").strip().rstrip("/")
        token = str(info.get("token") or "").strip()
        device_id = str(info.get("device_id") or "").strip()
        device_name = str(info.get("device_name") or device_id).strip()

        if not enabled or not backend_url or not token or not device_id:
            disconnect_active_remote_session()
            _WORKER_WAKE.wait(3.0)
            continue

        conn_sig = (True, backend_url, token, device_id)

        ws_base = backend_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        qs = urllib.parse.urlencode(
            {"token": token, "device_id": device_id, "device_name": device_name}
        )
        ws_url = f"{ws_base}/api/v1/remote/ws/agent?{qs}"

        ws = _SimpleWsClient(ws_url, timeout=30.0)
        udp_srv: Optional[_DirectUdpServer] = None
        timer_scope = _HighResTimerScope()
        try:
            ws.connect()
            with _ACTIVE_WS_LOCK:
                _ACTIVE_WS = ws
            backoff = 2.0
            if log_fn:
                try:
                    log_fn(f"[RemoteInput] Agen WebSocket terhubung ke {backend_url} sebagai '{device_name}' ({device_id})")
                except Exception:
                    pass
            last_ping = time.time()
            last_cfg_check = time.monotonic()

            def _push_gamepad_status_if_ready() -> None:
                status_msg = _GAMEPAD.consume_status_notification()
                if status_msg:
                    try:
                        ws.send_text(json.dumps(status_msg))
                    except Exception:
                        pass

            def _stop_session_resources() -> None:
                nonlocal udp_srv
                if udp_srv is not None:
                    udp_srv.stop()
                    udp_srv = None
                _LASER.stop()
                _GAMEPAD.release()
                _DRIVER.release_all_keys()
                timer_scope.release()

            while not _WORKER_STOP.is_set():
                now_m = time.monotonic()
                if (now_m - last_cfg_check) >= 2.5 or _WORKER_WAKE.is_set():
                    woke_now = _WORKER_WAKE.is_set()
                    _WORKER_WAKE.clear()
                    last_cfg_check = now_m
                    cur_cfg = {}
                    try:
                        cur_cfg = get_conn_fn() or {}
                    except Exception:
                        pass
                    cur_sig = (
                        bool(cur_cfg.get("enabled", False)),
                        str(cur_cfg.get("backend_url") or "").strip().rstrip("/"),
                        str(cur_cfg.get("token") or "").strip(),
                        str(cur_cfg.get("device_id") or "").strip(),
                    )
                    if not cur_sig[0] or cur_sig != conn_sig or woke_now:
                        if woke_now and cur_sig == conn_sig:
                            pass
                        else:
                            _WORKER_WAKE.set()
                            break
                if time.time() - last_ping > 20.0:
                    ws.send_text("ping")
                    last_ping = time.time()
                try:
                    raw_msgs = ws.recv_all_pending_texts()
                except socket.timeout:
                    continue
                if raw_msgs is None:
                    break
                parsed_batch: List[Dict[str, Any]] = []
                for raw_msg in raw_msgs:
                    try:
                        parsed = json.loads(raw_msg)
                    except Exception:
                        continue
                    if isinstance(parsed, dict):
                        parsed_batch.append(parsed)
                if not parsed_batch:
                    continue
                for parsed in coalesce_remote_events(parsed_batch):
                    mtype = str(parsed.get("type") or "").lower()
                    if mtype == "session_start":
                        timer_scope.acquire()
                        _ensure_udp_firewall_rule_async(log_fn=log_fn)
                        if udp_srv is not None:
                            udp_srv.stop()
                            udp_srv = None
                        try:
                            udp_srv = _DirectUdpServer(
                                status_notify_fn=_push_gamepad_status_if_ready,
                                log_fn=log_fn,
                            )
                            offer_ips, offer_port, offer_key = udp_srv.start()
                            if offer_ips and offer_port > 0:
                                ws.send_text(json.dumps({
                                    "type": "direct_offer",
                                    "ips": offer_ips,
                                    "port": offer_port,
                                    "key": offer_key,
                                }))
                        except Exception:
                            if udp_srv is not None:
                                udp_srv.stop()
                                udp_srv = None
                        if on_toast_fn:
                            on_toast_fn("Remote Control Aktif", "Ponsel terhubung untuk kontrol jarak jauh.")
                    elif mtype == "session_end":
                        _stop_session_resources()
                        if on_toast_fn:
                            on_toast_fn("Remote Control Terputus", "Sesi kontrol jarak jauh selesai.")
                    elif mtype not in ("pong", "ping"):
                        is_ws_pointer_move = (
                            mtype == "move"
                            or (mtype == "laser" and str(parsed.get("action") or "").lower() == "move")
                        )
                        if is_ws_pointer_move:
                            mdx = int(parsed.get("dx", 0))
                            mdy = int(parsed.get("dy", 0))
                            steps = 3 if max(abs(mdx), abs(mdy)) >= 9 else (2 if max(abs(mdx), abs(mdy)) >= 4 else 1)
                            if steps > 1:
                                rem_x, rem_y = mdx, mdy
                                for idx in range(steps):
                                    sx = rem_x // (steps - idx)
                                    sy = rem_y // (steps - idx)
                                    rem_x -= sx
                                    rem_y -= sy
                                    if sx != 0 or sy != 0:
                                        sub_ev = dict(parsed)
                                        sub_ev["dx"] = sx
                                        sub_ev["dy"] = sy
                                        dispatch_remote_input_event(sub_ev, log_fn=log_fn)
                                    if idx < steps - 1:
                                        time.sleep(0.004)
                                continue
                        dispatch_remote_input_event(parsed, log_fn=log_fn)
                        if mtype in ("gamepad_prepare", "gamepad_state"):
                            _push_gamepad_status_if_ready()
        except Exception as exc:
            err_s = str(exc)
            if any(k in err_s for k in ("401", "403", "4401")):
                force_refresh_next = True
            if log_fn:
                try:
                    log_fn(f"[RemoteInput] Koneksi WebSocket terputus ({ws_base}): {exc}")
                except Exception:
                    pass
        finally:
            if udp_srv is not None:
                udp_srv.stop()
                udp_srv = None
            _LASER.shutdown()
            _GAMEPAD.release()
            _DRIVER.release_all_keys()
            timer_scope.release()
            with _ACTIVE_WS_LOCK:
                if _ACTIVE_WS is ws:
                    _ACTIVE_WS = None
            ws.close()
        if _WORKER_WAKE.is_set():
            backoff = 2.0
            continue
        _WORKER_WAKE.wait(backoff)
        backoff = min(20.0, backoff * 1.5)


def start_remote_input_worker(
    get_conn_fn: Callable[..., Dict[str, Any]],
    on_toast_fn: Optional[Callable] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> None:
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return
        _WORKER_STOP.clear()
        _WORKER_WAKE.clear()
        _WORKER_THREAD = threading.Thread(
            target=_worker_loop,
            args=(get_conn_fn, on_toast_fn, log_fn),
            name="RemoteInputWorker",
            daemon=True,
        )
        _WORKER_THREAD.start()


def stop_remote_input_worker() -> None:
    global _WORKER_THREAD
    _WORKER_STOP.set()
    _WORKER_WAKE.set()
    disconnect_active_remote_session()
    with _WORKER_LOCK:
        _WORKER_THREAD = None
