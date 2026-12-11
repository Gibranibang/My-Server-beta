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

_NAV_VK_MAP = {
    "enter": 0x0D,
    "backspace": 0x08,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
}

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
}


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
        k32 = ctypes.windll.kernel32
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

        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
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
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    def __init__(self):
        self._initialized = False
        self._send_input = None
        self._INPUT = None
        self._MOUSEINPUT = None
        self._KEYBDINPUT = None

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
            return True
        except Exception:
            self._send_input = None
            return False

    def _emit_mouse(self, dx: int = 0, dy: int = 0, data: int = 0, flags: int = 0) -> None:
        if not self._ensure_init():
            return
        inp = self._INPUT(type=self.INPUT_MOUSE)
        inp.mi = self._MOUSEINPUT(dx=dx, dy=dy, mouseData=ctypes.c_ulong(data & 0xFFFFFFFF), dwFlags=flags, time=0, dwExtraInfo=0)
        self._send_input(1, ctypes.byref(inp), ctypes.sizeof(inp))

    def _emit_vk(self, vk: int, up: bool = False) -> None:
        if not self._ensure_init():
            return
        inp = self._INPUT(type=self.INPUT_KEYBOARD)
        inp.ki = self._KEYBDINPUT(wVk=vk, wScan=0, dwFlags=(self.KEYEVENTF_KEYUP if up else 0), time=0, dwExtraInfo=0)
        self._send_input(1, ctypes.byref(inp), ctypes.sizeof(inp))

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
            dx = max(-200, min(200, int(ev.get("dx", 0))))
            dy = max(-200, min(200, int(ev.get("dy", 0))))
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
        if ev_type == "media":
            vk = _MEDIA_VK_MAP.get(str(ev.get("action") or "").lower())
            if not vk:
                return False
            self._emit_vk(vk, up=False)
            self._emit_vk(vk, up=True)
            return True
        if ev_type == "key":
            vk = _NAV_VK_MAP.get(str(ev.get("name") or "").lower())
            if not vk:
                return False
            self._emit_vk(vk, up=False)
            self._emit_vk(vk, up=True)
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
    """Lazy virtual Xbox 360 gamepad via vgamepad + ViGEmBus with safe fallback & 240Hz micro-interpolator."""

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
        self._cur_lx = 0.0
        self._cur_ly = 0.0
        self._cur_rx = 0.0
        self._cur_ry = 0.0
        self._target_lx = 0
        self._target_ly = 0
        self._target_rx = 0
        self._target_ry = 0
        self._interp_stop = threading.Event()
        self._interp_wake = threading.Event()
        self._interp_thread: Optional[threading.Thread] = None

    def start_interpolator(self) -> None:
        if self._interp_thread is not None and self._interp_thread.is_alive():
            return
        self._interp_stop.clear()
        self._interp_wake.clear()
        self._interp_thread = threading.Thread(
            target=self._interp_loop,
            name="RemoteGamepadInterpolator",
            daemon=True,
        )
        self._interp_thread.start()

    def stop_interpolator(self) -> None:
        self._interp_stop.set()
        self._interp_wake.set()
        t = self._interp_thread
        self._interp_thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=0.3)
            except Exception:
                pass

    def _interp_loop(self) -> None:
        _boost_current_thread_priority()
        while not self._interp_stop.is_set():
            self._interp_wake.wait(0.05)
            if self._interp_stop.is_set():
                break
            self._interp_wake.clear()
            while not self._interp_stop.is_set():
                changed = False
                with self._gp_lock:
                    if self._gp is None or self._backend != "xinput":
                        break
                    dx_l = self._target_lx - self._cur_lx
                    dy_l = self._target_ly - self._cur_ly
                    dx_r = self._target_rx - self._cur_rx
                    dy_r = self._target_ry - self._cur_ry
                    if abs(dx_l) < 1.0 and abs(dy_l) < 1.0 and abs(dx_r) < 1.0 and abs(dy_r) < 1.0:
                        break
                    for attr_cur, target_val in (
                        ("_cur_lx", self._target_lx),
                        ("_cur_ly", self._target_ly),
                        ("_cur_rx", self._target_rx),
                        ("_cur_ry", self._target_ry),
                    ):
                        cur_val = getattr(self, attr_cur)
                        diff = target_val - cur_val
                        if abs(diff) <= 32:
                            next_val = float(target_val)
                        else:
                            next_val = cur_val + diff * 0.48
                        if int(round(next_val)) != int(round(cur_val)):
                            changed = True
                        setattr(self, attr_cur, next_val)
                    if changed:
                        try:
                            self._gp.left_joystick(
                                x_value=max(-32768, min(32767, int(round(self._cur_lx)))),
                                y_value=max(-32768, min(32767, int(round(self._cur_ly)))),
                            )
                            self._gp.right_joystick(
                                x_value=max(-32768, min(32767, int(round(self._cur_rx)))),
                                y_value=max(-32768, min(32767, int(round(self._cur_ry)))),
                            )
                            self._gp.update()
                        except Exception:
                            break
                time.sleep(0.004)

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
                    interp_running = self._interp_thread is not None and self._interp_thread.is_alive()
                    self._target_lx = lx
                    self._target_ly = ly
                    self._target_rx = rx
                    self._target_ry = ry

                    immediate_buttons = (
                        buttons != self._cur_buttons
                        or lt != self._cur_lt
                        or rt != self._cur_rt
                    )
                    # Snap immediately if not interpolating, resetting to center, or huge digital jump
                    snap_l = (not interp_running) or (lx == 0 and ly == 0) or abs(lx - self._cur_lx) > 18000 or abs(ly - self._cur_ly) > 18000
                    snap_r = (not interp_running) or (rx == 0 and ry == 0) or abs(rx - self._cur_rx) > 18000 or abs(ry - self._cur_ry) > 18000
                    if snap_l:
                        self._cur_lx = float(lx)
                        self._cur_ly = float(ly)
                    if snap_r:
                        self._cur_rx = float(rx)
                        self._cur_ry = float(ry)

                    self._cur_buttons = buttons
                    self._cur_lt = lt
                    self._cur_rt = rt

                    if immediate_buttons or snap_l or snap_r:
                        self._gp.report.wButtons = buttons
                        self._gp.left_trigger(value=lt)
                        self._gp.right_trigger(value=rt)
                        self._gp.left_joystick(x_value=int(round(self._cur_lx)), y_value=int(round(self._cur_ly)))
                        self._gp.right_joystick(x_value=int(round(self._cur_rx)), y_value=int(round(self._cur_ry)))
                        self._gp.update()
                    if interp_running and not (snap_l and snap_r):
                        self._interp_wake.set()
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

    def release(self) -> None:
        self.stop_interpolator()
        with self._gp_lock:
            self._cur_buttons = 0
            self._cur_lt = 0
            self._cur_rt = 0
            self._cur_lx = 0.0
            self._cur_ly = 0.0
            self._cur_rx = 0.0
            self._cur_ry = 0.0
            self._target_lx = 0
            self._target_ly = 0
            self._target_rx = 0
            self._target_ry = 0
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
                self._gp = None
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
            self._backend = None
            self._status_sent = False


_GAMEPAD = _VirtualXboxGamepad(_DRIVER)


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
                "dx": max(-200, min(200, int(prev.get("dx", 0)) + int(ev.get("dx", 0)))),
                "dy": max(-200, min(200, int(prev.get("dy", 0)) + int(ev.get("dy", 0)))),
            }
        elif et == "scroll" and out and str(out[-1].get("type") or "").lower() == "scroll":
            prev = out[-1]
            out[-1] = {
                "type": "scroll",
                "dx": max(-240, min(240, int(prev.get("dx", 0)) + int(ev.get("dx", 0)))),
                "dy": max(-240, min(240, int(prev.get("dy", 0)) + int(ev.get("dy", 0)))),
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
                "dx": max(-200, min(200, int(dx))),
                "dy": max(-200, min(200, int(dy))),
            }
        if pkt_type == _UDP_TYPE_RELEASE:
            return pkt_type, seq, {"type": "gamepad_release"}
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


def dispatch_remote_input_event(ev: Dict[str, Any], log_fn: Optional[Callable[[str], None]] = None) -> bool:
    """Public dispatcher entry point (easy to mock in unit tests)."""
    ev_type = str(ev.get("type") or "").lower()
    if ev_type == "gamepad_state":
        return _GAMEPAD.apply_state(ev, log_fn=log_fn)
    if ev_type == "gamepad_release":
        _GAMEPAD.release()
        return True
    return _DRIVER.dispatch(ev)


def disconnect_active_remote_session() -> None:
    """Immediately drop any active controller/agent WebSocket (e.g. on toggle-off or revoke)."""
    _GAMEPAD.release()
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
                _GAMEPAD.release()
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
                        _GAMEPAD.start_interpolator()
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
                        dispatch_remote_input_event(parsed, log_fn=log_fn)
                        if mtype == "gamepad_state":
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
            _GAMEPAD.release()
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
