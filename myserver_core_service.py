def get_active_remote_ip(srv, cfg=None):
    """Menentukan alamat IP remote aktif secara dinamis antara EasyTier dan ZeroTier."""
    if not isinstance(srv, dict):
        return ""
    try:
        rem_info = config_manager.get_dynamic_remote_info(srv, cfg)
        if rem_info and rem_info.get("ip"):
            return rem_info["ip"]
    except Exception as e:
        logger_manager.log_debug(f"[get_active_remote_ip] Error: {e}")
    r_mode = (srv.get("remote_mode") or (cfg.get("remote_mode") if cfg else "auto") or "auto").lower()
    if r_mode == "easytier":
        return (srv.get("easytier_virtual_ip") or "").strip()
    return (srv.get("zerotier_virtual_ip") or "").strip()


"""







MyServer Core Service v3.10.0 Beta (Headless Companion Backend)







Menggantikan pywebview WinForms engine dengan headless companion daemon.







Menyediakan REST API lokal (127.0.0.1) untuk dikonsumsi oleh antarmuka Tauri v2.







"""















import argparse







import hmac
import ipaddress
import datetime
import secrets







import ctypes







from ctypes import wintypes







import json







import re







import traceback







import os







import concurrent.futures
import hashlib
import http.client
import selectors
import shutil
import socket
import ssl
import tempfile







import subprocess







import sys







import threading







import time
from typing import Any, Dict, Optional, Tuple
import uuid







import urllib.error







import urllib.parse







import urllib.request







import webbrowser







try:
    import winreg
except ImportError:
    winreg = None







import zipfile







from http.server import HTTPServer, BaseHTTPRequestHandler, ThreadingHTTPServer















# Pastikan sys.path mencakup direktori parent (Beta/) agar modul manajer dapat diimpor







current_dir = os.path.dirname(os.path.abspath(__file__))







parent_dir = os.path.dirname(current_dir)







if parent_dir not in sys.path:







    sys.path.insert(0, parent_dir)







if current_dir not in sys.path:







    sys.path.insert(0, current_dir)















# Import manajer modular MyServer







import changelog_manager







import config_manager







import dialog_helper







import explorer_tab_reader







import http_transfer_manager







import logger_manager







import smb_mount_manager







import syncthing_manager







import wol_manager







import zerotier_manager
try:
    import easytier_manager
except ImportError:
    easytier_manager = None







import zima_metrics_manager















try:
    import instabox_manager
except ImportError:
    instabox_manager = None

APP_VERSION_NUMBER = "5.6.29"

CORE_VERSION = f"{APP_VERSION_NUMBER}-beta"

APP_FULL_VERSION = f"MyServer v{APP_VERSION_NUMBER} [Beta]"







DEFAULT_PORT = 48123







REG_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"







AUTORUN_KEY_NAME = "MyServerCompanion"
AUTORUN_TASK_NAME = "MyServerCompanionAutoStart"


def _init_core_auth_token() -> str:
    env_tok = os.environ.get("MYSERVER_CORE_TOKEN", "").strip()
    return env_tok if env_tok else secrets.token_urlsafe(32)


_CORE_AUTH_TOKEN = _init_core_auth_token()


def get_core_auth_token() -> str:
    return _CORE_AUTH_TOKEN


_ALLOWED_TAURI_CORS_ORIGINS = frozenset({
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
})
_ALLOWED_DEV_CORS_ORIGINS = frozenset({
    "http://localhost:5173",
    "http://127.0.0.1:5173",
})


def _resolve_allowed_cors_origin(origin_header: str) -> str:
    raw = str(origin_header or "").strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return ""
    lowered = raw.lower()
    if lowered in _ALLOWED_TAURI_CORS_ORIGINS:
        return raw
    if os.environ.get("MYSERVER_DEV_CORS", "").strip() == "1" and lowered in _ALLOWED_DEV_CORS_ORIGINS:
        return raw
    return ""


_OFFICIAL_GITHUB_OWNER = "gibranibang"
_ALLOWED_GITHUB_RELEASE_CDN_HOSTS = frozenset({
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
})


def validate_official_update_download_url(url: str, allowed_repo: str = "", is_redirect: bool = False) -> str:
    cleaned = str(url or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("URL unduhan pembaruan kosong atau mengandung karakter tidak valid.")
    parsed = urllib.parse.urlsplit(cleaned)
    if (parsed.scheme or "").lower() != "https":
        raise ValueError("URL unduhan pembaruan wajib menggunakan protokol HTTPS.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL unduhan pembaruan tidak boleh mengandung kredensial.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Host URL unduhan pembaruan tidak valid.")

    if host == "github.com":
        parts = [p for p in (parsed.path or "").split("/") if p]
        if len(parts) < 5 or parts[2].lower() != "releases" or parts[3].lower() != "download":
            raise ValueError("URL GitHub wajib mengarah ke jalur /releases/download/ resmi.")
        if parts[0].lower() != _OFFICIAL_GITHUB_OWNER:
            raise ValueError("Pemilik repositori GitHub pembaruan tidak resmi.")
        if allowed_repo:
            repo_parts = [p for p in str(allowed_repo).strip("/").split("/") if p]
            if len(repo_parts) != 2 or repo_parts[0].lower() != _OFFICIAL_GITHUB_OWNER:
                raise ValueError("Konfigurasi repositori pembaruan resmi tidak valid.")
            req_slug = f"{parts[0]}/{parts[1]}".lower()
            allowed_slug = f"{repo_parts[0]}/{repo_parts[1]}".lower()
            official_desktop_slugs = {
                "gibranibang/my-server-stable",
                "gibranibang/my-server-beta",
            }
            if req_slug != allowed_slug and not (
                req_slug in official_desktop_slugs and allowed_slug in official_desktop_slugs
            ):
                raise ValueError("URL unduhan GitHub tidak cocok dengan repositori resmi.")
        if not is_redirect and not (parsed.path or "").lower().endswith((".exe", ".zip")):
            raise ValueError("URL aset pembaruan resmi wajib berakhiran .exe atau .zip.")
        return cleaned

    if host in _ALLOWED_GITHUB_RELEASE_CDN_HOSTS:
        if not (parsed.path or "").strip("/"):
            raise ValueError("Jalur aset CDN GitHub tidak valid.")
        return cleaned

    raise ValueError(f"Host unduhan pembaruan tidak diizinkan: {host}")


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, validator):
        super().__init__()
        self._validator = validator

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        self._validator(abs_url, is_redirect=True)
        return super().redirect_request(req, fp, code, msg, headers, abs_url)


def _is_safe_http_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    trimmed = url.strip()
    if not trimmed:
        return False
    if any(
        ord(c) < 32 or ord(c) == 127 or c.isspace() or c in ('"', "'", "`", "<", ">", "\\")
        for c in trimmed
    ):
        return False
    lower = trimmed.lower()
    if not (lower.startswith("https://") or lower.startswith("http://")):
        return False
    try:
        parsed = urllib.parse.urlsplit(trimmed)
    except Exception:
        return False
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return False
    if not parsed.netloc or parsed.netloc.startswith("@"):
        return False
    host = (parsed.hostname or "").strip()
    if not host or host.startswith(".") or host.endswith(".") or ".." in host:
        return False
    return True















# State global cache & pengukuran jaringan







_state_lock = threading.Lock()







_drives_cache_lock = threading.Lock()
_active_metrics_client_lock = threading.Lock()
_backend_url_cache_lock = threading.Lock()
_cached_backend_info_lock = threading.Lock()
_deleted_vms_tombstone_lock = threading.Lock()
_recent_vm_mutations_lock = threading.Lock()
_vm_daemon_state_lock = threading.Lock()
_auto_clean_on_exit_lock = threading.Lock()
_auto_clean_on_exit_done = False


def _enc_api_secret(val):
    s = str(val or "").strip()
    if not s:
        return ""
    if config_manager is not None and hasattr(config_manager, "encrypt_credential"):
        return config_manager.encrypt_credential(s)
    return s


def _dec_api_secret(val):
    s = str(val or "").strip()
    if not s:
        return ""
    if config_manager is not None and hasattr(config_manager, "decrypt_credential"):
        return config_manager.decrypt_credential(s).strip()
    return s


def _save_config_with_encrypted_secrets(cfg):
    """Persist config.json with DPAPI-encrypted API keys without mutating caller's plaintext dict."""
    if not config_manager:
        return False
    if not isinstance(cfg, dict):
        return config_manager.save_config(cfg)
    save_cfg = dict(cfg)
    if isinstance(cfg.get("local_syncthing"), dict):
        loc_copy = dict(cfg["local_syncthing"])
        if loc_copy.get("api_key"):
            loc_copy["api_key"] = _enc_api_secret(loc_copy["api_key"])
        save_cfg["local_syncthing"] = loc_copy
    if isinstance(cfg.get("servers"), list):
        srvs_copy = []
        for s in cfg["servers"]:
            if isinstance(s, dict) and isinstance(s.get("backup_app"), dict) and s["backup_app"].get("api_key"):
                s_copy = dict(s)
                ba_copy = dict(s["backup_app"])
                ba_copy["api_key"] = _enc_api_secret(ba_copy["api_key"])
                s_copy["backup_app"] = ba_copy
                srvs_copy.append(s_copy)
            else:
                srvs_copy.append(s)
        save_cfg["servers"] = srvs_copy
    for list_key in ("vms", "instabox_vms"):
        if isinstance(cfg.get(list_key), list):
            new_list = []
            for v in cfg[list_key]:
                if isinstance(v, dict) and v.get("apiKey"):
                    v_copy = dict(v)
                    v_copy["apiKey"] = _enc_api_secret(v_copy["apiKey"])
                    new_list.append(v_copy)
                else:
                    new_list.append(v)
            save_cfg[list_key] = new_list
    return config_manager.save_config(save_cfg)


def _build_backend_ssl_context(url):
    if config_manager is not None and hasattr(config_manager, "build_ssl_context_for_url"):
        try:
            return config_manager.build_ssl_context_for_url(url)
        except Exception:
            pass
    return None


def _urlopen_with_backend_tls(req, url, timeout):
    ctx = _build_backend_ssl_context(url)
    if ctx is not None:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    return urllib.request.urlopen(req, timeout=timeout)







_cached_live_drives = []



_inflight_live_drives = set()



_cached_live_drive_space = {}







_last_net_bytes = {"in": 0, "out": 0, "time": 0.0}







_last_speed_result = (0.0, 0.0)















_cached_state = {







    "server_name": "MyServer",







    "is_online": False,







    "route_name": "LAN Fisik",







    "ip": "127.0.0.1",







    "server_url": "http://127.0.0.1",







    "cpu_percent": 0,







    "ram_percent": 0,







    "disk_percent": 0,







    "ping_str": "OK",







    "speed_down": 0,







    "speed_up": 0,







    "sync_down": 0,







    "sync_up": 0,



    "is_admin": False,







    "cpu_temperature": None,







    "cpu_wattage": 0.0,







    "ram_used_bytes": 0,







    "ram_total_bytes": 0,







    "storage_used_bytes": 0,







    "storage_total_bytes": 0,







    "storage_partitions": [],
    "smb_source": "zimaos",
    "smb_syncing": False,
    "smb_sync_reason": "",
    "smb_sync_message": "",
    "active_server_id": "",







}

_metrics_switch_epoch = 0
_last_mounted_server_id = None
_partial_retry_timer = None
_partial_retry_lock = threading.Lock()


def _bump_metrics_switch_epoch(reset_client=False):
    """Menandai pergantian server/rute/profil agar hasil fetch metrik in-flight yang usang dibuang."""
    global _metrics_switch_epoch, _active_metrics_client, _active_metrics_client_key, _active_metrics_client_srv_id
    with _state_lock:
        _metrics_switch_epoch += 1
        epoch_val = _metrics_switch_epoch
    if reset_client:
        with _active_metrics_client_lock:
            _active_metrics_client = None
            _active_metrics_client_key = None
            _active_metrics_client_srv_id = None
    return epoch_val


def _set_smb_sync_state(syncing, reason="", message=""):
    """Memperbarui indikator status sinkronisasi SMB secara thread-safe untuk UI."""
    with _state_lock:
        _cached_state["smb_syncing"] = bool(syncing)
        _cached_state["smb_sync_reason"] = str(reason or "") if syncing else ""
        _cached_state["smb_sync_message"] = str(message or "") if syncing else ""















_cached_compose_apps = []







_last_compose_fetch_time = 0.0























def format_bytes_size(b):







    """Format bytes ke string terbaca manusia."""







    if b < 1024:







        return f"{b} B"







    elif b < 1024 * 1024:







        return f"{b / 1024:.1f} KB"







    elif b < 1024 * 1024 * 1024:







        return f"{b / (1024 * 1024):.1f} MB"







    elif b < 1024 * 1024 * 1024 * 1024:







        return f"{b / (1024 * 1024 * 1024):.1f} GB"







    else:







        return f"{b / (1024 * 1024 * 1024 * 1024):.1f} TB"























_gui_exe_cache = {"path": "", "parent_pid": 0}























def _query_process_image_path(pid):







    """Mengambil path executable proses berdasarkan PID (dinamis, tanpa nama biner yang ditanam)."""







    try:







        k32 = ctypes.windll.kernel32







        k32.OpenProcess.restype = ctypes.c_void_p







        handle = k32.OpenProcess(0x1000, False, int(pid))







        if not handle:







            return ""







        try:







            buf = ctypes.create_unicode_buffer(1024)







            size = ctypes.c_ulong(1024)







            if k32.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, buf, ctypes.byref(size)):







                return buf.value or ""







        finally:







            k32.CloseHandle(ctypes.c_void_p(handle))







    except Exception:







        pass







    return ""























def _own_core_exe_name():







    """Nama executable proses backend ini (kosong jika berjalan dari source)."""







    if getattr(sys, "frozen", False):







        return os.path.basename(sys.executable).lower()







    return ""























def get_gui_executable_path():







    """







    Mencari biner GUI utama (Tauri shell + System Tray) secara 100% dinamis:







    1. Image path proses parent (GUI yang meluncurkan backend ini via --parent-pid).







    2. Pemindaian folder backend & parent-nya untuk executable dengan awalan nama produk yang sama







       dengan backend (diturunkan dari nama executable backend sendiri), selain backend & uninstaller.







    Tidak pernah mengembalikan executable backend itu sendiri.







    """







    own = _own_core_exe_name()







    cached = _gui_exe_cache.get("path", "")







    if cached and os.path.isfile(cached):







        return cached







    found = ""







    ppid = int(_gui_exe_cache.get("parent_pid", 0) or 0)







    if ppid > 0:







        cand = _query_process_image_path(ppid)







        if cand and os.path.isfile(cand) and os.path.basename(cand).lower() != own:







            found = cand







    if not found and own:







        prefix = re.split(r"[-_ .]", os.path.splitext(own)[0])[0]







        core_dir = os.path.dirname(os.path.abspath(sys.executable))







        scan_dirs = []







        for d in (core_dir, os.path.dirname(core_dir)):







            if d and d not in scan_dirs:







                scan_dirs.append(d)







        for d in scan_dirs:







            try:







                names = sorted(os.listdir(d))







            except Exception:







                continue







            for n in names:







                ln = n.lower()







                if not ln.endswith(".exe") or ln == own or ln.startswith("unins") or "core" in ln:







                    continue







                if prefix and ln.startswith(prefix):







                    found = os.path.join(d, n)







                    break







            if found:







                break







    if found:







        _gui_exe_cache["path"] = found







    return found























def _registry_exe_path(cmd_value):







    """Mengekstrak path executable dari nilai Registry Run (dengan/ tanpa tanda kutip & argumen)."""







    v = str(cmd_value or "").strip()







    if v.startswith('"'):







        end = v.find('"', 1)







        return v[1:end] if end > 0 else v[1:]







    idx = v.lower().find(".exe")







    return v[:idx + 4] if idx >= 0 else v























def _read_autorun_registry_value():







    try:







        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, winreg.KEY_READ)







        try:







            val, _ = winreg.QueryValueEx(key, AUTORUN_KEY_NAME)







        finally:







            winreg.CloseKey(key)







        return str(val) if val else ""







    except Exception:







        return ""























def _current_windows_user_id() -> str:
    """Mengembalikan identitas akun Windows aktif (DOMAIN\\User atau User) untuk Task Scheduler."""
    user = str(os.environ.get("USERNAME") or "").strip()
    domain = str(os.environ.get("USERDOMAIN") or "").strip()
    if user and domain:
        return f"{domain}\\{user}"
    return user


def _build_autorun_task_xml(exe_path: str, user_id: str = "") -> str:
    """Membangun definisi XML Task Scheduler v1.2 untuk auto-start mode Administrator (HighestAvailable)."""
    import ntpath
    from xml.sax.saxutils import escape as _xml_escape

    clean_exe = str(exe_path or "").strip().strip('"')
    work_dir = ntpath.dirname(clean_exe) if "\\" in clean_exe else os.path.dirname(clean_exe)
    esc_exe = _xml_escape(clean_exe)
    esc_dir = _xml_escape(work_dir)
    esc_user = _xml_escape(str(user_id or "").strip())
    trigger_user_xml = f"\n      <UserId>{esc_user}</UserId>" if esc_user else ""
    principal_user_xml = f"\n      <UserId>{esc_user}</UserId>" if esc_user else ""
    work_dir_xml = f"\n      <WorkingDirectory>{esc_dir}</WorkingDirectory>" if esc_dir else ""
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <RegistrationInfo>\n'
        '    <Description>MyServer Desktop Auto-Start (Administrator Mode)</Description>\n'
        '  </RegistrationInfo>\n'
        '  <Triggers>\n'
        '    <LogonTrigger>\n'
        '      <Enabled>true</Enabled>'
        f'{trigger_user_xml}\n'
        '    </LogonTrigger>\n'
        '  </Triggers>\n'
        '  <Principals>\n'
        '    <Principal id="Author">'
        f'{principal_user_xml}\n'
        '      <LogonType>InteractiveToken</LogonType>\n'
        '      <RunLevel>HighestAvailable</RunLevel>\n'
        '    </Principal>\n'
        '  </Principals>\n'
        '  <Settings>\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n'
        '    <AllowHardTerminate>false</AllowHardTerminate>\n'
        '    <StartWhenAvailable>true</StartWhenAvailable>\n'
        '    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n'
        '    <IdleSettings>\n'
        '      <StopOnIdleEnd>false</StopOnIdleEnd>\n'
        '      <RestartOnIdle>false</RestartOnIdle>\n'
        '    </IdleSettings>\n'
        '    <AllowStartOnDemand>true</AllowStartOnDemand>\n'
        '    <Enabled>true</Enabled>\n'
        '    <Hidden>false</Hidden>\n'
        '    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n'
        '    <WakeToRun>false</WakeToRun>\n'
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n'
        '    <Priority>7</Priority>\n'
        '  </Settings>\n'
        '  <Actions Context="Author">\n'
        '    <Exec>\n'
        f'      <Command>{esc_exe}</Command>'
        f'{work_dir_xml}\n'
        '    </Exec>\n'
        '  </Actions>\n'
        '</Task>\n'
    )


def _run_schtasks(args, elevate_if_needed: bool = False, timeout_sec: float = 10.0):
    """Menjalankan schtasks.exe secara tersembunyi, dengan opsi elevasi UAC bila belum Admin."""
    if sys.platform != "win32":
        return False, "not windows"
    arg_list = [str(a) for a in (args or [])]
    if is_running_as_admin() or not elevate_if_needed:
        try:
            res = subprocess.run(
                ["schtasks.exe"] + arg_list,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=0x08000000,
                timeout=timeout_sec,
            )
            out = f"{res.stdout or ''} {res.stderr or ''}".strip()
            return (res.returncode == 0), out
        except Exception as exc:
            return False, str(exc)

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", ctypes.c_void_p),
            ("lpVerb", ctypes.c_wchar_p),
            ("lpFile", ctypes.c_wchar_p),
            ("lpParameters", ctypes.c_wchar_p),
            ("lpDirectory", ctypes.c_wchar_p),
            ("nShow", ctypes.c_int),
            ("hInstApp", ctypes.c_void_p),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", ctypes.c_wchar_p),
            ("hkeyClass", ctypes.c_void_p),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", ctypes.c_void_p),
            ("hProcess", ctypes.c_void_p),
        ]

    try:
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = wintypes.BOOL

        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
        sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = "schtasks.exe"
        sei.lpParameters = subprocess.list2cmdline(arg_list)
        sei.nShow = 0  # SW_HIDE

        if not shell32.ShellExecuteExW(ctypes.byref(sei)):
            return False, "UAC cancelled"
        if not sei.hProcess:
            return False, "no process handle"
        try:
            wait_ms = int(max(1.0, float(timeout_sec)) * 1000)
            wait_res = kernel32.WaitForSingleObject(sei.hProcess, wait_ms)
            if wait_res != 0:
                return False, "timeout"
            exit_code = wintypes.DWORD(1)
            if not kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code)):
                return False, "exit code unavailable"
            return (int(exit_code.value) == 0), ""
        finally:
            kernel32.CloseHandle(sei.hProcess)
    except Exception as exc:
        return False, str(exc)


def _read_autorun_task_command() -> str:
    """Membaca path <Command> dari Scheduled Task auto-start jika terdaftar."""
    if sys.platform != "win32":
        return ""
    try:
        res = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", AUTORUN_TASK_NAME, "/XML"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=0x08000000,
            timeout=5.0,
        )
        if res.returncode != 0:
            return ""
        xml_text = res.stdout or ""
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xml_text)
            for elem in root.iter():
                tag = elem.tag.split("}", 1)[-1] if isinstance(elem.tag, str) else ""
                if tag == "Command" and elem.text:
                    return elem.text.strip().strip('"')
        except Exception:
            m = re.search(r"<Command>(.*?)</Command>", xml_text, flags=re.IGNORECASE | re.DOTALL)
            if m:
                from xml.sax.saxutils import unescape as _xml_unescape
                return _xml_unescape(m.group(1)).strip().strip('"')
        return ""
    except Exception:
        return ""


def _is_autorun_task_enabled() -> bool:
    """Memeriksa apakah Scheduled Task auto-start aktif dan mengarah ke biner GUI yang valid."""
    cmd = _read_autorun_task_command()
    if not cmd or not os.path.isfile(cmd):
        return False
    own = _own_core_exe_name()
    return not (own and os.path.basename(cmd).lower() == own)


def _set_autorun_task(exe_path: str, elevate_if_needed: bool = False) -> bool:
    """Mendaftarkan/memperbarui Scheduled Task auto-start mode Administrator."""
    clean_exe = str(exe_path or "").strip().strip('"')
    if not clean_exe:
        return False
    xml_content = _build_autorun_task_xml(clean_exe, _current_windows_user_id())
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-16", suffix=".xml", delete=False) as tf:
            tf.write(xml_content)
            tmp_path = tf.name
        ok, err = _run_schtasks(
            ["/Create", "/TN", AUTORUN_TASK_NAME, "/XML", tmp_path, "/F"],
            elevate_if_needed=elevate_if_needed,
            timeout_sec=10.0,
        )
        if not ok:
            logger_manager.log_warning(f"[CoreService] Gagal mendaftarkan Scheduled Task autorun: {err}")
        return ok
    except Exception as exc:
        logger_manager.log_error(f"[CoreService] Exception saat membuat Scheduled Task autorun: {exc}")
        return False
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _delete_autorun_task(elevate_if_needed: bool = False) -> bool:
    """Menghapus Scheduled Task auto-start bila terdaftar (tanpa UAC jika task tidak ada)."""
    if not _read_autorun_task_command():
        return True
    ok, err = _run_schtasks(
        ["/Delete", "/TN", AUTORUN_TASK_NAME, "/F"],
        elevate_if_needed=elevate_if_needed,
        timeout_sec=10.0,
    )
    if not ok:
        logger_manager.log_warning(f"[CoreService] Gagal menghapus Scheduled Task autorun: {err}")
    return ok


def _delete_autorun_registry_value() -> bool:
    """Menghapus entri HKCU Run MyServerCompanion bila ada."""
    wreg = _get_winreg_module()
    if wreg is None:
        return False
    try:
        key = wreg.OpenKey(wreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, wreg.KEY_ALL_ACCESS)
        try:
            wreg.DeleteValue(key, AUTORUN_KEY_NAME)
        except FileNotFoundError:
            pass
        finally:
            wreg.CloseKey(key)
        return True
    except Exception:
        return False


def is_autorun_enabled():
    """Memeriksa apakah MyServer terdaftar di Registry autorun atau Scheduled Task dan mengarah ke biner GUI yang valid."""
    val = _read_autorun_registry_value()
    if val:
        exe = _registry_exe_path(val)
        if exe and os.path.isfile(exe):
            own = _own_core_exe_name()
            if not (own and os.path.basename(exe).lower() == own):
                return True
    return _is_autorun_task_enabled()























def ensure_autorun_registry_healthy(cfg=None):
    """
    Self-healing autorun saat startup:
    - Mode standar: memastikan entri HKCU\\...\\Run menunjuk ke biner GUI.
    - Mode Administrator (RUNASADMIN): menggunakan Windows Task Scheduler (HighestAvailable)
      dan membersihkan entri HKCU\\...\\Run yang diblokir Windows (ERROR_ELEVATION_REQUIRED).
    """
    try:
        gui = get_gui_executable_path()
        if not gui:
            return False
        if cfg is None:
            cfg = config_manager.load_or_create_config()
        cur_val = _read_autorun_registry_value()
        cur_task_cmd = _read_autorun_task_command()
        wanted = bool(cfg.get("autostart", False)) or bool(cur_val) or bool(cur_task_cmd)
        if not wanted:
            return False

        want_admin = is_always_run_as_admin_enabled()
        norm_gui = os.path.normcase(os.path.abspath(gui))

        if want_admin:
            norm_task = os.path.normcase(os.path.abspath(cur_task_cmd)) if cur_task_cmd else ""
            if norm_task and norm_task == norm_gui:
                healthy = True
                if cur_val:
                    _delete_autorun_registry_value()
            else:
                if is_running_as_admin():
                    healthy = set_autorun(True, elevate_if_needed=False)
                    if healthy:
                        logger_manager.log_info(f"[CoreService] Scheduled Task autorun (Administrator) diperbaiki -> {gui}")
                else:
                    logger_manager.log_warning(
                        "[CoreService] Mode Administrator aktif namun proses belum elevated; "
                        "Scheduled Task autorun akan diperbarui saat dijalankan sebagai Administrator."
                    )
                    healthy = False
        else:
            cur_exe = _registry_exe_path(cur_val) if cur_val else ""
            if cur_exe and os.path.normcase(os.path.abspath(cur_exe)) == norm_gui:
                healthy = True
            else:
                healthy = set_autorun(True, elevate_if_needed=False)
                logger_manager.log_info(f"[CoreService] Registry autorun diperbaiki -> {gui}")
            if cur_task_cmd and is_running_as_admin():
                _delete_autorun_task(elevate_if_needed=False)

        if healthy and not cfg.get("autostart", False):
            cfg["autostart"] = True
            config_manager.save_config(cfg)
        return healthy
    except Exception as e:
        logger_manager.log_error(f"[CoreService] Gagal memeriksa Registry/Task autorun: {e}")
        return False























def set_autorun(enable=True, elevate_if_needed=True):
    """Menambah atau menghapus autorun Windows (HKCU Run untuk mode standar, Task Scheduler untuk mode Administrator)."""
    try:
        if enable:
            exe_path = get_gui_executable_path()
            if not exe_path:
                logger_manager.log_error("[CoreService] Biner GUI tidak ditemukan, autorun tidak diubah.")
                return False

            if is_always_run_as_admin_enabled():
                ok = _set_autorun_task(exe_path, elevate_if_needed=elevate_if_needed)
                if ok:
                    _delete_autorun_registry_value()
                    return True
                logger_manager.log_warning("[CoreService] Pendaftaran Scheduled Task autorun dibatalkan/gagal.")
                return False

            wreg = _get_winreg_module()
            if wreg is None:
                return False
            key = wreg.OpenKey(wreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, wreg.KEY_ALL_ACCESS)
            try:
                cmd = f'"{exe_path}"'
                wreg.SetValueEx(key, AUTORUN_KEY_NAME, 0, wreg.REG_SZ, cmd)
            finally:
                wreg.CloseKey(key)
            _delete_autorun_task(elevate_if_needed=elevate_if_needed)
            return True

        _delete_autorun_registry_value()
        _delete_autorun_task(elevate_if_needed=elevate_if_needed)
        return True
    except Exception:
        return False


_APPCOMPAT_LAYERS_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"


def is_running_as_admin() -> bool:
    """Mengembalikan True bila proses saat ini berjalan dengan hak Administrator Windows."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _parse_compat_tokens(raw_val: str) -> list:
    tokens = []
    for tok in str(raw_val or "").split():
        clean = tok.strip()
        if clean and clean != "~":
            tokens.append(clean)
    return tokens


def is_always_run_as_admin_enabled() -> bool:
    """Mengecek apakah flag RUNASADMIN pada HKCU AppCompatFlags\\Layers aktif untuk biner GUI."""
    cfg = config_manager.load_or_create_config()
    if sys.platform != "win32":
        return bool(cfg.get("always_run_as_admin", False))
    wreg = _get_winreg_module()
    gui = get_gui_executable_path()
    if wreg is None or not gui:
        return bool(cfg.get("always_run_as_admin", False))
    try:
        with wreg.OpenKey(wreg.HKEY_CURRENT_USER, _APPCOMPAT_LAYERS_KEY, 0, wreg.KEY_READ) as key:
            val, _ = wreg.QueryValueEx(key, gui)
            tokens = [t.upper() for t in _parse_compat_tokens(str(val or ""))]
            return "RUNASADMIN" in tokens
    except Exception:
        return False


def set_always_run_as_admin(enable: bool = True) -> bool:
    """Mengatur atau menghapus flag RUNASADMIN pada HKCU AppCompatFlags\\Layers untuk biner GUI."""
    if sys.platform != "win32":
        return True
    wreg = _get_winreg_module()
    gui = get_gui_executable_path()
    if wreg is None or not gui:
        return False
    try:
        key = wreg.CreateKeyEx(wreg.HKEY_CURRENT_USER, _APPCOMPAT_LAYERS_KEY, 0, wreg.KEY_ALL_ACCESS)
        try:
            existing_val, _ = wreg.QueryValueEx(key, gui)
        except FileNotFoundError:
            existing_val = ""
        tokens = [t for t in _parse_compat_tokens(str(existing_val or "")) if t.upper() != "RUNASADMIN"]
        if enable:
            tokens.append("RUNASADMIN")
        if tokens:
            wreg.SetValueEx(key, gui, 0, wreg.REG_SZ, "~ " + " ".join(tokens))
        else:
            try:
                wreg.DeleteValue(key, gui)
            except FileNotFoundError:
                pass
        wreg.CloseKey(key)
        return True
    except Exception:
        return False


def launch_elevated_gui_instance():
    """Meluncurkan ulang aplikasi GUI dengan hak Administrator via UAC ShellExecuteW('runas')."""
    if sys.platform != "win32":
        return False, "Admin elevation is only supported on Windows."
    gui = get_gui_executable_path()
    if not gui or not os.path.exists(gui):
        return False, "Desktop executable not found."
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        work_dir = os.path.dirname(gui) or None
        rc = shell32.ShellExecuteW(None, "runas", gui, "--elevated-relaunch", work_dir, 1)
        if int(rc or 0) > 32:
            return True, ""
        return False, "Permintaan Administrator (UAC) dibatalkan atau ditolak."
    except Exception as exc:
        return False, str(exc)


_EXPLORER_CTX_SHELL_TARGETS = (
    (r"Software\Classes\*\shell\MyServerShare", "Share via MyServer", "--share", "%1"),
    (r"Software\Classes\Directory\shell\MyServerShare", "Share via MyServer", "--share", "%1"),
    (r"Software\Classes\*\shell\MyServerHttpCopy", "Copy via MyServer", "--explorer-copy", "%1"),
    (r"Software\Classes\Directory\shell\MyServerHttpCopy", "Copy via MyServer", "--explorer-copy", "%1"),
    (r"Software\Classes\Directory\shell\MyServerHttpPaste", "Paste via MyServer", "--explorer-paste", "%1"),
    (r"Software\Classes\Directory\Background\shell\MyServerHttpPaste", "Paste via MyServer", "--explorer-paste", "%V"),
)

_EXPLORER_CTX_LEGACY_KEYS = (
    r"Software\Classes\*\shell\MyServerQuickShare",
    r"Software\Classes\Directory\shell\MyServerQuickShare",
    r"Software\Classes\*\shell\MyServerSendMobile",
    r"Software\Classes\Directory\shell\MyServerSendMobile",
)


def is_explorer_context_menu_enabled() -> bool:
    """Memeriksa apakah seluruh 6 entri menu klik kanan File Explorer terdaftar di HKCU."""
    if sys.platform != "win32":
        return False
    wreg = _get_winreg_module()
    if wreg is None:
        return False
    for subkey, _display_name, _cli_flag, _arg_placeholder in _EXPLORER_CTX_SHELL_TARGETS:
        cmd_subkey = rf"{subkey}\command"
        key = None
        try:
            key = wreg.OpenKey(wreg.HKEY_CURRENT_USER, cmd_subkey, 0, wreg.KEY_READ)
            val, _ = wreg.QueryValueEx(key, "")
            if not str(val or "").strip():
                return False
        except Exception:
            return False
        finally:
            if key is not None:
                try:
                    wreg.CloseKey(key)
                except Exception:
                    pass
    return True


def set_explorer_context_menu_enabled(enable: bool) -> tuple[bool, str]:
    """Mendaftarkan atau menghapus entri menu klik kanan Windows File Explorer di HKCU secara idempoten."""
    if sys.platform != "win32":
        return False, "Windows Explorer context menu is only supported on Windows."
    wreg = _get_winreg_module()
    if wreg is None:
        return False, "Windows Registry module unavailable."

    want = bool(enable)
    if want:
        exe_path = get_gui_executable_path()
        if not exe_path:
            return False, "GUI executable not found"
        ico_candidate = os.path.join(os.path.dirname(exe_path), "app_icon.ico")
        icon_path = ico_candidate if os.path.isfile(ico_candidate) else f"{exe_path},0"
        try:
            for subkey, display_name, cli_flag, arg_placeholder in _EXPLORER_CTX_SHELL_TARGETS:
                key = None
                cmd_key = None
                try:
                    key = wreg.CreateKey(wreg.HKEY_CURRENT_USER, subkey)
                    wreg.SetValueEx(key, "", 0, wreg.REG_SZ, display_name)
                    wreg.SetValueEx(key, "Icon", 0, wreg.REG_SZ, icon_path)
                    wreg.SetValueEx(key, "MultiSelectModel", 0, wreg.REG_SZ, "Single")
                finally:
                    if key is not None:
                        try:
                            wreg.CloseKey(key)
                        except Exception:
                            pass
                try:
                    cmd_key = wreg.CreateKey(wreg.HKEY_CURRENT_USER, rf"{subkey}\command")
                    wreg.SetValueEx(cmd_key, "", 0, wreg.REG_SZ, f'"{exe_path}" {cli_flag} "{arg_placeholder}"')
                finally:
                    if cmd_key is not None:
                        try:
                            wreg.CloseKey(cmd_key)
                        except Exception:
                            pass
            # Clean up legacy duplicate Explorer verbs merged into Share via MyServer
            for legacy_subkey in _EXPLORER_CTX_LEGACY_KEYS:
                for target_key in (rf"{legacy_subkey}\command", legacy_subkey):
                    try:
                        wreg.DeleteKey(wreg.HKEY_CURRENT_USER, target_key)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        if getattr(exc, "winerror", None) != 2:
                            pass
            _ensure_toast_aumid_registered(icon_path=icon_path)
            if config_manager:
                cfg = config_manager.load_or_create_config()
                cfg["explorer_context_menu_enabled"] = True
                config_manager.save_config(cfg)
            return True, ""
        except Exception as exc:
            return False, str(exc)
    else:
        try:
            all_keys = [row[0] for row in _EXPLORER_CTX_SHELL_TARGETS] + list(_EXPLORER_CTX_LEGACY_KEYS)
            for subkey in all_keys:
                for target_key in (rf"{subkey}\command", subkey):
                    try:
                        wreg.DeleteKey(wreg.HKEY_CURRENT_USER, target_key)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        if getattr(exc, "winerror", None) == 2:
                            continue
                        return False, str(exc)
            if config_manager:
                cfg = config_manager.load_or_create_config()
                cfg["explorer_context_menu_enabled"] = False
                config_manager.save_config(cfg)
            return True, ""
        except Exception as exc:
            return False, str(exc)


def _handle_explorer_context_menu_setting(body=None):
    """Menangani POST /api/settings/explorer_context_menu secara terautentikasi."""
    payload = body if isinstance(body, dict) else {}
    if "enabled" in payload:
        want = bool(payload["enabled"])
        ok, err = set_explorer_context_menu_enabled(want)
        actual_state = is_explorer_context_menu_enabled()
        if ok:
            return 200, {"success": True, "enabled": actual_state}
        return 500, {
            "success": False,
            "enabled": actual_state,
            "error": err or "Failed to update Windows Explorer context menu.",
        }
    return 200, {"success": True, "enabled": is_explorer_context_menu_enabled()}


def _build_load_settings_payload() -> dict:
    """Menyusun payload /api/load_settings terpusat bagi handler GET dan POST."""
    cfg = config_manager.load_or_create_config()
    return {
        "autostart": is_autorun_enabled(),
        "alwaysRunAsAdmin": is_always_run_as_admin_enabled(),
        "isRunningAsAdmin": is_running_as_admin(),
        "explorerContextMenuEnabled": is_explorer_context_menu_enabled(),
        "explorerHotkeyEnabled": bool(cfg.get("explorer_hotkey_enabled", True)),
        "openDashboard": bool(cfg.get("open_dashboard_on_launch", False)),
        "autoMountSmb": bool(cfg.get("auto_mount_smb", True)),
        "autoZeroTier": bool(cfg.get("auto_zerotier", True)),
        "autoCleanOnExit": bool(cfg.get("auto_clean_cache", False)),
        "autoCheckUpdate": bool(cfg.get("auto_check_update", True)),
        "useBetaUpdates": bool(cfg.get("use_beta_updates", False)),
        "clipboardSendText": bool(cfg.get("clipboard_send_text", True)),
        "clipboardReceiveText": bool(cfg.get("clipboard_receive_text", True)),
        "clipboardSendImage": bool(cfg.get("clipboard_send_image", True)),
        "clipboardReceiveImage": bool(cfg.get("clipboard_receive_image", True)),
        "remoteInputEnabled": bool(cfg.get("remote_input_enabled", False)),
        "allowCrossAccountOpen": bool(cfg.get("allow_cross_account_open", False)),
        "autoAcceptCrossAccount": bool(cfg.get("auto_accept_cross_account", False)),
        "shareReceiveDir": _get_effective_share_receive_dir(cfg),
        "shareReceiveDefaultDir": _get_default_share_receive_dir(),
        "trustedShareSenders": _get_trusted_share_senders(cfg),
        "appEntryOpen": str(cfg.get("app_entry_open", "window")),
        "showTraffic": bool(cfg.get("show_traffic", True)),
        "autoOpenMiniTray": bool(cfg.get("auto_open_mini_tray", True)),
        "fileManagerClickTarget": str(cfg.get("file_manager_click_target", "explorer")),
        "dashboardClickTarget": str(cfg.get("dashboard_click_target", "backend")),
        "backendLoginMode": config_manager.normalize_backend_login_mode(cfg.get("backend_login_mode", "follow_file_manager")),
        "backendPreloadOnStartup": bool(cfg.get("backend_preload_on_startup", False)),
        "language": str(cfg.get("language", "en")),
        "theme": str(cfg.get("theme", "dark")) if str(cfg.get("theme", "")).lower() in ("dark", "light") else "dark",
        "dpapiActive": bool(config_manager.is_dpapi_supported()),
        "firstRunSetup": bool(config_manager.evaluate_first_run_setup(cfg)),
        "backend": _get_backend_health_info(cfg),
    }























def clean_webview_cache(base_dir=None):







    """Membersihkan cache WebView2 secara aman."""







    if not base_dir:
        base_dir = config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else config_manager.get_base_dir()







    cache_dirs = [







        os.path.join(base_dir, "EBWebView", "Default", "Cache"),







        os.path.join(base_dir, "EBWebView", "Default", "Code Cache"),







        os.path.join(base_dir, "EBWebView", "Default", "GPUCache"),







        os.path.join(base_dir, "EBWebView", "Default", "Service Worker", "CacheStorage"),







    ]







    freed_bytes = 0







    for c_dir in cache_dirs:







        if os.path.exists(c_dir):







            for root, dirs, files in os.walk(c_dir):







                for f in files:







                    fp = os.path.join(root, f)







                    try:







                        freed_bytes += os.path.getsize(fp)







                    except Exception:







                        pass







            try:







                shutil.rmtree(c_dir, ignore_errors=True)







            except Exception:







                pass







    return freed_bytes























SHORTCUT_JS = """







if (!window._zima_shortcut_installed) {







    window._zima_shortcut_installed = true;







    document.addEventListener('keydown', function(e) {







        if ((e.ctrlKey && (e.key === 'r' || e.key === 'R')) || e.key === 'F5') {







            e.preventDefault();







            window.location.reload();







        }







    }, true);







}







"""























def _sanitize_profile_folder_name(val):



    if not val:



        return "Default"



    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(val)).strip() or "Default"











def is_zimaos_dashboard_target(target_url, cfg=None):

    """

    Memverifikasi apakah target_url mengarah ke Dashboard ZimaOS resmi (bukan aplikasi Docker / port kustom).

    Mencegah kebocoran kredensial OS ke form login aplikasi pihak ketiga.

    """

    clean_u = (target_url or "").strip()

    if not clean_u:

        return False

    try:

        parsed_target = urllib.parse.urlparse(clean_u)

        t_host = (parsed_target.hostname or "").lower()

        t_port = parsed_target.port or (443 if parsed_target.scheme.lower() == "https" else 80)

        t_path = (parsed_target.path or "/").rstrip("/")



        if cfg is None:

            cfg = config_manager.load_or_create_config()



        servers = cfg.get("servers", [])

        target_srv = None



        for s in servers:

            if not isinstance(s, dict):

                continue

            for conn in s.get("connections", []):

                c_url = conn.get("url", "")

                if not c_url:

                    continue

                parsed_c = urllib.parse.urlparse(c_url)

                c_host = (parsed_c.hostname or "").lower()

                c_port = parsed_c.port or (443 if parsed_c.scheme.lower() == "https" else 80)

                if t_host == c_host and t_port == c_port:

                    target_srv = s

                    break

            if target_srv:

                break

            zt_ip = (s.get("zerotier_virtual_ip") or "").strip().lower()

            if zt_ip and t_host == zt_ip and t_port in (80, 443):

                target_srv = s

                break



        if not target_srv:

            return False



        # Host dan port cocok dengan rute server aktif ZimaOS resmi milik pengguna
        # Izinkan dashboard dan modul resmi ZimaOS (icewhale_files dsb), tolak domain luar
        return True

    except Exception:

        return False





def generate_autologin_js(username, password, access_token="", refresh_token=""):



    if not username and not access_token:



        return ""



    safe_u = json.dumps(username or "")



    safe_p = json.dumps(password or "")



    safe_tok = json.dumps(access_token or "")



    safe_ref = json.dumps(refresh_token or "")
    try:
        _desktop_dev_id = str(_get_desktop_device_identity().get("device_id") or "")
    except Exception:
        _desktop_dev_id = ""
    safe_dev_id = json.dumps(_desktop_dev_id)

    return f"""
    (function() {{
        try {{
            const desktopDevId = {safe_dev_id};
            if (desktopDevId) {{
                localStorage.setItem('myserver_desktop_device_id', desktopDevId);
            }}
            const tok = {safe_tok};



            const ref = {safe_ref};



            if (tok) {{



                const curTok = localStorage.getItem('access_token') || localStorage.getItem('token') || '';



                localStorage.setItem('access_token', tok);



                localStorage.setItem('token', tok);



                sessionStorage.setItem('access_token', tok);



                sessionStorage.setItem('token', tok);



                if (ref) {{



                    localStorage.setItem('refresh_token', ref);



                    sessionStorage.setItem('refresh_token', ref);



                }}



                document.cookie = 'token=' + encodeURIComponent(tok) + '; path=/';



                document.cookie = 'access_token=' + encodeURIComponent(tok) + '; path=/';



                if (!curTok && (window.location.hash.toLowerCase().includes('login') || window.location.pathname.toLowerCase().includes('login'))) {{



                    window.location.hash = '#/';



                    window.location.reload();



                    return;



                }}



            }}



        }} catch (e) {{}}







                if (window._zima_autologin_injected) return;

        window._zima_autologin_injected = true;



        // Layer 2 Guard: Verifikasi tanda tangan DOM CasaOS / ZimaOS sebelum menyentuh form

        try {{

            const isCasaOrZima = document.querySelector('#app') && 

                (document.title.toLowerCase().includes('zima') || 

                 document.title.toLowerCase().includes('casa') ||

                 document.querySelector('meta[name="application-name"]')?.content?.toLowerCase()?.includes('casa') ||

                 window.location.hash.toLowerCase().includes('login') ||

                 window.location.pathname.toLowerCase().includes('login'));

            if (!isCasaOrZima) return;

        }} catch(e) {{ return; }}







        const uVal = {safe_u};



        const pVal = {safe_p};



        if (!uVal || !pVal) return;







        function setNativeValue(el, value) {{



            if (!el) return;



            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;



            if (setter) {{



                setter.call(el, value);



            }} else {{



                el.value = value;



            }}



            el.dispatchEvent(new Event('input', {{ bubbles: true }}));



            el.dispatchEvent(new Event('change', {{ bubbles: true }}));



        }}







        let _autologin_attempts = 0;



        function attemptAutoLogin() {{



            if (_autologin_attempts >= 3) return;



            const pInput = document.querySelector('input[type="password"]');



            if (!pInput) return;







            let uInput = document.querySelector('input[type="text"]') ||



                         document.querySelector('input[name="username"]') ||



                         document.querySelector('input[placeholder*="user" i]') ||



                         document.querySelector('input[placeholder*="akun" i]') ||



                         document.querySelector('input[placeholder*="name" i]');







            if (uInput && pInput) {{



                _autologin_attempts++;



                uInput.focus();



                setNativeValue(uInput, uVal);







                pInput.focus();



                setNativeValue(pInput, pVal);







                setTimeout(function() {{



                    const btn = document.querySelector('button[type="submit"]') ||



                                document.querySelector('.btn-primary') ||



                                document.querySelector('button.is-primary') ||



                                document.querySelector('.el-button--primary') ||



                                document.querySelector('button');



                    if (btn) {{
                        btn.click();
                        try {{ clearInterval(_autoLoginTimer); }} catch(e){{}}
                    }}



                }}, 350);



            }}



        }}







        let _autoLoginTicks = 0;
        const _autoLoginTimer = setInterval(function() {{
            _autoLoginTicks++;
            if (_autologin_attempts >= 3 || _autoLoginTicks > 30) {{
                clearInterval(_autoLoginTimer);
                return;
            }}
            if (document.querySelector('input[type="password"]')) {{
                attemptAutoLogin();
            }}
        }}, 600);
        setTimeout(attemptAutoLogin, 600);



    }})();



    """











def run_app_window(url, title=None, width=1150, height=750, target_server_id=None, target_vm_id=None):



    """



    Menjalankan jendela aplikasi PyWebView secara mandiri (Engine Lama) lengkap dengan:



    1. Isolasi sesi WebView2 per-server dan per-profile (WEBVIEW2_USER_DATA_FOLDER & storage_path).



    2. Auto-login kredensial akun aktif (JWT token injection + form auto-fill).



    Berjalan di proses independen (out-of-process) sehingga tidak mengunci UI Mini Tray.



    """



    clean_u = (url or "").strip()



    if not clean_u:



        return



    if not (clean_u.startswith("http://") or clean_u.startswith("https://")):



        clean_u = "http://" + clean_u







    win_title = title.strip() if title and title.strip() else "MyServer"







    # Baca konfigurasi server & profil akun aktif untuk isolasi WebView2 + Auto-Login



    profile_dir = None



    u_name = ""



    p_pass = ""



    jwt_token = ""



    jwt_refresh = ""



    try:



        cfg = config_manager.load_or_create_config()



        srv = None

        if target_server_id:

            for s in cfg.get("servers", []):

                if isinstance(s, dict) and s.get("id") == target_server_id:

                    srv = s

                    break

        if not srv:

            srv = config_manager.get_active_server(cfg)



        if srv:



            srv_id = srv.get("id", "srv_default")
            act_p = srv.get("active_profile", "Admin")
            smb_cfg_w = config_manager.get_server_smb_source_config(srv) if hasattr(config_manager, "get_server_smb_source_config") else {}
            smb_src_w = str((smb_cfg_w or {}).get("source") or srv.get("smb_source") or "zimaos").strip().lower()
            is_backend_fm = False
            try:
                b_cands_w = _get_backend_url_candidates(cfg, srv=srv) or []
                clean_origin_w = f"{urllib.parse.urlparse(clean_u).scheme.lower()}://{urllib.parse.urlparse(clean_u).netloc.lower()}"
                is_backend_fm = any(
                    f"{urllib.parse.urlparse(c).scheme.lower()}://{urllib.parse.urlparse(c).netloc.lower()}" == clean_origin_w
                    for c in b_cands_w
                )
            except Exception:
                is_backend_fm = False

            creds = config_manager.get_server_credentials(srv, act_p)
            u_name = creds.get("username", "")
            p_pass = creds.get("password", "")
            base_dir = config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else config_manager.get_base_dir()
            profile_folder = (
                f"_backend_{_sanitize_profile_folder_name(smb_cfg_w.get('username') or 'default')}"
                if (is_backend_fm and smb_src_w == "backend")
                else _sanitize_profile_folder_name(act_p)
            )
            profile_dir = os.path.abspath(
                os.path.join(
                    base_dir,
                    "data",
                    "servers",
                    _sanitize_profile_folder_name(srv_id),
                    "profiles",
                    profile_folder,
                )
            )



            if target_vm_id:
                profile_dir = os.path.abspath(
                    os.path.join(
                        base_dir,
                        "data",
                        "vms",
                        _sanitize_profile_folder_name(target_vm_id),
                        "webview_profile",
                    )
                )
            os.makedirs(profile_dir, exist_ok=True)



            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = profile_dir







            is_dashboard = is_zimaos_dashboard_target(clean_u, cfg=cfg)

            if not is_dashboard:

                logger_manager.log_info(f"[AppWindow] URL '{clean_u}' adalah aplikasi web/Docker terpisah. Proteksi kredensial aktif: autologin dinonaktifkan.")

                u_name = ""

                p_pass = ""



            # Ambil token JWT ZimaOS jika URL mengarah ke host server

            if is_dashboard and u_name and p_pass:



                parsed_target = urllib.parse.urlparse(clean_u)



                t_host = parsed_target.hostname or ""



                t_port = str(parsed_target.port) if parsed_target.port else ("443" if parsed_target.scheme.lower() == "https" else "80")



                if t_host:



                    client = zima_metrics_manager.ZimaMetricsClient(



                        host=t_host,



                        port=t_port,



                        use_https=(parsed_target.scheme.lower() == "https"),



                        username=u_name,



                        password=p_pass,



                        server_connections=srv.get("connections", []),



                        server_name=srv.get("name", ""),



                zerotier_ip=get_active_remote_ip(srv),



                    )



                    if client.authenticate():



                        jwt_token = client.token or ""



                        jwt_refresh = getattr(client, "refresh_token", "") or ""



    except Exception as e:



        logger_manager.log_warning(f"[AppWindow] Persiapan profil/autologin notice: {e}")







    try:



        import webview



        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False



        webview.settings["ALLOW_DOWNLOADS"] = True



        sub_win = webview.create_window(



            title=win_title,



            url=clean_u,



            width=width,



            height=height,



            resizable=True



        )







        def on_sub_loaded():
            try:
                if is_dashboard:
                    cur_cfg = config_manager.load_or_create_config()
                    cur_s = config_manager.get_active_server(cur_cfg)
                    cur_p = cur_s.get("active_profile", "Admin") if cur_s else "Admin"
                    saved_creds = config_manager.get_server_credentials(cur_s, cur_p) if cur_s else {}
                    cur_u = saved_creds.get("username", u_name)
                    cur_pw = saved_creds.get("password", p_pass)
                    autologin_js = generate_autologin_js(cur_u, cur_pw, access_token=jwt_token, refresh_token=jwt_refresh)
                    sub_win.evaluate_js(SHORTCUT_JS + "\n" + autologin_js)
                elif is_backend_fm:
                    b_tok = _resolve_backend_bearer_token_for_url(f"{clean_u.rstrip('/')}/api/v1/auth/me", force_refresh=False) or ""
                    dev_id_w = str(_get_desktop_device_identity().get("device_id") or "")
                    inject_js = (
                        "(function(){try{"
                        f"const did={json.dumps(dev_id_w)};"
                        "if(did)localStorage.setItem('myserver_desktop_device_id',did);"
                        f"const bt={json.dumps(b_tok)};"
                        "if(bt&&localStorage.getItem('myserver_auth_token')!==bt){"
                        "localStorage.setItem('myserver_auth_token',bt);location.reload();"
                        "}"
                        "}catch(e){}})();"
                    )
                    sub_win.evaluate_js(SHORTCUT_JS + "\n" + inject_js)
                else:
                    sub_win.evaluate_js(SHORTCUT_JS)
            except Exception:
                pass







        sub_win.events.loaded += on_sub_loaded



        if profile_dir:



            webview.start(private_mode=False, storage_path=profile_dir)



        else:



            webview.start(private_mode=False)







    except Exception as e:







        logger_manager.log_error(f"[AppWindow] PyWebView gagal: {e}. Mengalihkan ke fallback.")







        # Fallback 1: Microsoft Edge App Mode







        try:







            edge_paths = [







                os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),







                os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),







            ]







            edge_bin = next((p for p in edge_paths if os.path.exists(p)), "msedge.exe")







            subprocess.Popen([edge_bin, f"--app={clean_u}"], creationflags=0x08000000 if sys.platform == "win32" else 0)







        except Exception:







            # Fallback 2: Default System Browser







            if not _is_safe_http_url(clean_u):
                raise ValueError("URL tidak diizinkan (hanya http:// atau https://)")

            if sys.platform == "win32":







                os.startfile(clean_u)







            else:







                webbrowser.open(clean_u)























def probe_url_endpoint(target_url, timeout=1.2):







    """







    Memeriksa keterjangkauan HTTP / TCP host sebelum membuka jendela (Adopsi Zima Client v2.3.5 probeDashboard).







    Mencegah jendela blank putih jika server offline atau port belum siap.







    """







    clean_u = (target_url or "").strip()







    if not clean_u:







        return {"reachable": False, "error": "URL kosong", "url": clean_u, "latency_ms": 0}















    import socket







    parsed = urllib.parse.urlparse(clean_u)







    host = parsed.hostname or "127.0.0.1"







    port = parsed.port or (443 if parsed.scheme == "https" else 80)















    t0 = time.time()







    try:







        s = socket.create_connection((host, port), timeout=timeout)







        s.close()







        latency_ms = int((time.time() - t0) * 1000)







        return {"reachable": True, "latency_ms": latency_ms, "url": clean_u}







    except Exception as e:







        latency_ms = int((time.time() - t0) * 1000)







        return {"reachable": False, "error": str(e), "latency_ms": latency_ms, "url": clean_u}























_deleted_vms_tombstone: dict = {}  # vm_id -> expiry_timestamp (TTL 60s)
_backend_url_cache: dict = {}      # srv_id -> (url, expiry_timestamp) (TTL 25s)
_backend_live_route_lock = threading.Lock()
_backend_live_route_state: dict = {}  # srv_id -> {"active_route", "active_base_url", "latency_ms", "updated_at", "lan_fail_streak"}
_backend_last_notified_route: dict = {"server_id": "", "url": ""}
_BACKEND_PROBE_LAN_TIMEOUT_SEC = 1.8
_BACKEND_PROBE_WAN_TIMEOUT_SEC = 4.0
_BACKEND_PROBE_REMOTE_TIMEOUT_SEC = 2.5
_BACKEND_LAN_FAIL_THRESHOLD = 2
_BACKEND_LIVE_ROUTE_TTL_SEC = 45.0
_recent_vm_mutations: dict = {}    # vm_id -> {"expires_at": float, "patch": dict}


def _record_recent_vm_mutation(vm_id, patch, ttl=12.0):
    """Mencatat mutasi VM terbaru (optimistic lock) agar polling 4 detik tidak menimpa state transisi."""
    if not vm_id or not isinstance(patch, dict):
        return
    now = time.time()
    with _recent_vm_mutations_lock:
        existing = _recent_vm_mutations.get(vm_id)
        merged_patch = {}
        if existing and now < existing.get("expires_at", 0) and isinstance(existing.get("patch"), dict):
            merged_patch.update(existing["patch"])
        for k, v in patch.items():
            if v is not None:
                merged_patch[k] = v
        _recent_vm_mutations[vm_id] = {
            "expires_at": now + ttl,
            "patch": merged_patch,
        }


def _apply_recent_vm_mutation(vm):
    """Menerapkan patch mutasi terbaru ke objek VM hasil polling jika masih dalam masa grace period."""
    if not isinstance(vm, dict):
        return vm
    vid = vm.get("id")
    if not vid:
        return vm
    with _recent_vm_mutations_lock:
        entry = _recent_vm_mutations.get(vid)
        if not entry:
            return vm
        if time.time() >= entry.get("expires_at", 0):
            _recent_vm_mutations.pop(vid, None)
            return vm
        patch = dict(entry.get("patch") or {})
    for k, v in patch.items():
        if k in ("autoRestart", "autoOn") and isinstance(v, dict) and isinstance(vm.get(k), dict):
            vm[k] = {**vm[k], **v}
        else:
            vm[k] = v
    # Sinkronkan properti boolean camelCase <-> snake_case
    if "keepAliveEnabled" in patch:
        vm["keep_alive_enabled"] = bool(patch["keepAliveEnabled"])
    elif "keep_alive_enabled" in patch:
        vm["keepAliveEnabled"] = bool(patch["keep_alive_enabled"])
    if "autoRestart" in patch and isinstance(patch["autoRestart"], dict) and "enabled" in patch["autoRestart"]:
        vm["auto_restart_enabled"] = bool(patch["autoRestart"]["enabled"])
        vm["autoRestartEnabled"] = bool(patch["autoRestart"]["enabled"])
    if "autoOn" in patch and isinstance(patch["autoOn"], dict) and "enabled" in patch["autoOn"]:
        vm["auto_on_enabled"] = bool(patch["autoOn"]["enabled"])
        vm["autoOnEnabled"] = bool(patch["autoOn"]["enabled"])
    return vm


_wizard_commit_lock = threading.RLock()
_ORIG_ZIMA_METRICS_CLIENT = zima_metrics_manager.ZimaMetricsClient
ZimaMetricsClient = _ORIG_ZIMA_METRICS_CLIENT


def _handle_wizard_verify_zimaos(body):
    """Verify ZimaOS HTTP/S URL and Admin credentials without persisting or logging secrets."""
    if not isinstance(body, dict):
        return 400, {"success": False, "error": "invalid_payload", "message": "Payload tidak valid"}

    raw_url = str(body.get("url") or body.get("localUrl") or body.get("baseUrl") or "").strip()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")

    if not raw_url or not username or not password:
        return 400, {
            "success": False,
            "error": "missing_fields",
            "message": "URL, username, dan password ZimaOS wajib diisi",
        }

    resolved_url = config_manager.format_server_url(raw_url)
    if not resolved_url:
        return 400, {
            "success": False,
            "error": "invalid_url",
            "message": "Format URL ZimaOS tidak valid",
        }

    client_cls = (
        ZimaMetricsClient
        if ZimaMetricsClient is not _ORIG_ZIMA_METRICS_CLIENT
        else zima_metrics_manager.ZimaMetricsClient
    )
    client = client_cls(
        base_url=resolved_url,
        username=username,
        password=password,
        allow_multi_route_failover=False,
    )

    try:
        authenticated = bool(client.authenticate())
    except Exception as exc:
        safe_err = str(exc).replace(password, "***") if password else str(exc)
        logger_manager.log_warning(f"[WizardVerify] Gagal menghubungi {resolved_url}: {type(exc).__name__}: {safe_err}")
        return 503, {
            "success": False,
            "error": "unreachable",
            "message": f"Gagal terhubung ke ZimaOS: {safe_err}",
        }

    if not authenticated:
        logger_manager.log_warning(f"[WizardVerify] Autentikasi gagal untuk user '{username}' di {resolved_url}")
        return 401, {
            "success": False,
            "error": "auth_failed",
            "message": "Username atau password ZimaOS salah",
        }

    zt_info = {}
    try:
        fetched = client.fetch_zerotier_network_info()
        if isinstance(fetched, dict):
            zt_info = fetched
    except Exception:
        zt_info = {}

    final_url = str(getattr(client, "base_url", None) or resolved_url).strip()
    return 200, {
        "success": True,
        "username": username,
        "resolvedUrl": final_url,
        "isAdmin": bool(getattr(client, "is_admin", False)),
        "zerotierNetworkId": str(zt_info.get("network_id") or "").strip(),
        "zerotierIp": str(zt_info.get("remote_ipv4") or "").strip(),
        "ztStatus": str(zt_info.get("status") or "").strip(),
    }


def _handle_wizard_commit_server(body):
    """Persist verified wizard server details atomically with DPAPI-encrypted credentials."""
    if not isinstance(body, dict):
        return 400, {"success": False, "error": "invalid_payload", "message": "Payload tidak valid"}

    name = str(body.get("name") or body.get("serverName") or "").strip() or "My Server"
    local_url_raw = str(body.get("localUrl") or body.get("local_url") or body.get("url") or "").strip()
    wan_url_raw = str(body.get("wanUrl") or body.get("wan_url") or "").strip()
    zt_nwid = str(
        body.get("zerotierNetworkId") or body.get("zerotier_network_id") or body.get("remoteId") or body.get("remote_id") or ""
    ).strip().lower()
    zt_vip = str(
        body.get("zerotierVirtualIp") or body.get("zerotier_virtual_ip") or body.get("zerotierIp") or ""
    ).strip()
    et_vip = str(
        body.get("easytierVirtualIp") or body.get("easytier_virtual_ip") or body.get("easytierIp") or zt_vip
    ).strip()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    requested_id = str(body.get("serverId") or body.get("id") or "").strip()
    ssh_user = str(body.get("sshUser") or body.get("ssh_user") or "").strip()

    has_local = bool(local_url_raw and local_url_raw not in ("http://", "https://"))
    has_wan = bool(wan_url_raw and wan_url_raw not in ("http://", "https://"))
    if not has_local and not has_wan:
        return 400, {
            "success": False,
            "error": "missing_url",
            "message": "URL lokal atau WAN ZimaOS wajib diisi",
        }
    if not username:
        return 400, {
            "success": False,
            "error": "missing_username",
            "message": "Username ZimaOS wajib diisi",
        }

    with _wizard_commit_lock, config_manager._config_lock:
        cfg = config_manager.load_or_create_config()
        servers = cfg.setdefault("servers", [])

        target = None
        if requested_id:
            target = next((s for s in servers if isinstance(s, dict) and s.get("id") == requested_id), None)
        if target is None:
            target = next(
                (s for s in servers if isinstance(s, dict) and config_manager.is_placeholder_default_server(s)),
                None,
            )
        if target is None and len(servers) == 1 and isinstance(servers[0], dict) and servers[0].get("id") == "srv_default":
            target = servers[0]

        if target is None:
            new_id = requested_id or f"srv_{int(time.time() * 1000)}"
            target = {
                "id": new_id,
                "name": name,
                "connections": [],
                "credentials": {},
                "profiles": ["Admin"],
                "active_profile": "Admin",
            }
            servers.append(target)

        existing_creds = target.get("credentials") if isinstance(target.get("credentials"), dict) else {}
        existing_admin = existing_creds.get("Admin") if isinstance(existing_creds.get("Admin"), dict) else {}
        if not password and not str(existing_admin.get("password") or "").strip():
            return 400, {
                "success": False,
                "error": "missing_password",
                "message": "Password ZimaOS wajib diisi",
            }

        existing_conns = target.get("connections") if isinstance(target.get("connections"), list) else []
        is_reentry = bool(existing_conns) and not config_manager.is_placeholder_default_server(target)

        existing_lan = next(
            (
                c for c in existing_conns
                if isinstance(c, dict) and (
                    str(c.get("type") or "").lower() == "lan"
                    or c.get("id") in ("conn_lan", "conn_default")
                )
            ),
            None,
        )
        existing_wan = next(
            (
                c for c in existing_conns
                if isinstance(c, dict) and (
                    str(c.get("type") or "").lower() in ("domain", "wan")
                    or c.get("id") == "conn_wan"
                )
            ),
            None,
        )

        lan_id = (existing_lan.get("id") if existing_lan and existing_lan.get("id") else None) or "conn_lan"
        lan_name = (
            str(existing_lan.get("name") or "").strip()
            if (is_reentry and existing_lan and str(existing_lan.get("name") or "").strip())
            else "LAN"
        )
        wan_id = (existing_wan.get("id") if existing_wan and existing_wan.get("id") else None) or "conn_wan"
        wan_name = (
            str(existing_wan.get("name") or "").strip()
            if (is_reentry and existing_wan and str(existing_wan.get("name") or "").strip())
            else "Domain / WAN"
        )
        wan_type = (
            str(existing_wan.get("type") or "").lower()
            if existing_wan and str(existing_wan.get("type") or "").lower() in ("domain", "wan")
            else "domain"
        )

        conns = []
        if has_local:
            conns.append(
                {
                    "id": lan_id,
                    "name": lan_name,
                    "type": "lan",
                    "url": config_manager.format_server_url(local_url_raw),
                }
            )
        if has_wan:
            conns.append(
                {
                    "id": wan_id,
                    "name": wan_name,
                    "type": wan_type,
                    "url": config_manager.format_server_url(wan_url_raw),
                }
            )

        matched_ids = {lan_id, wan_id}
        for c in existing_conns:
            if not isinstance(c, dict):
                continue
            cid = c.get("id")
            ctype = str(c.get("type") or "").lower()
            if cid in matched_ids or ctype in ("lan", "domain", "wan"):
                continue
            if c is existing_lan or c is existing_wan:
                continue
            conns.append(dict(c))

        target["name"] = name
        target["connections"] = conns
        target.pop("active_connection_id", None)
        if conns:
            conn_ids = {c.get("id") for c in conns if isinstance(c, dict) and c.get("id")}
            existing_active = str(target.get("active_connection") or "").strip()
            if is_reentry and existing_active and (existing_active == "auto" or existing_active in conn_ids):
                target["active_connection"] = existing_active
            elif len(conns) == 1:
                target["active_connection"] = conns[0]["id"]
            else:
                target["active_connection"] = "auto"
        if zt_nwid:
            target["zerotier_network_id"] = zt_nwid
            target["remote_id"] = zt_nwid
        if zt_vip:
            target["zerotier_virtual_ip"] = zt_vip
        if et_vip:
            target["easytier_virtual_ip"] = et_vip
        if ssh_user:
            target["ssh_user"] = ssh_user

        profiles = target.get("profiles") if isinstance(target.get("profiles"), list) else []
        if "Admin" not in profiles:
            profiles.append("Admin")
        target["profiles"] = profiles
        target["active_profile"] = "Admin"
        cfg["active_server_id"] = target["id"]

        config_manager.save_config(cfg)
        if password:
            config_manager.save_server_credentials(cfg, target["id"], "Admin", username, password)
        else:
            existing_creds["Admin"] = {**existing_admin, "username": username}
            target["credentials"] = existing_creds
            config_manager.save_config(cfg)

        invalidate_active_route_cache()
        _clear_backend_http_pool()

        logger_manager.log_info(f"[WizardCommit] Server '{name}' (id={target['id']}) tersimpan")
        return 200, {
            "success": True,
            "serverId": target["id"],
            "name": name,
            "zerotierNetworkId": str(target.get("zerotier_network_id") or ""),
            "zerotierVirtualIp": str(target.get("zerotier_virtual_ip") or ""),
        }


def _handle_wizard_complete(_body=None):
    """Gate and mark first-run setup complete only when a valid server configuration exists."""
    with _wizard_commit_lock, config_manager._config_lock:
        cfg = config_manager.load_or_create_config()
        if not config_manager.has_valid_configured_server(cfg):
            return 400, {
                "success": False,
                "error": "wizard_incomplete",
                "message": "Selesaikan koneksi & login dulu",
            }
        cfg["first_run_setup"] = False
        config_manager.save_config(cfg)
        logger_manager.log_info("[WizardComplete] First-run setup selesai")
        return 200, {"success": True, "firstRunSetup": False}


def _prepare_vm_payload_for_backend(vm):
    """Mengharmonisasi payload VM ke format dual camelCase & snake_case untuk backend ZimaOS."""
    if not isinstance(vm, dict):
        return vm
    p = dict(vm)
    # Strip internal DB snapshot so stale snapshot values never override local edits on re-upload
    p.pop("_db_snapshot", None)

    # 1. Always-On / KeepAlive
    if "keepAliveEnabled" in p and p["keepAliveEnabled"] is not None:
        p["keep_alive_enabled"] = bool(p["keepAliveEnabled"])
        p["keepAliveEnabled"] = bool(p["keepAliveEnabled"])
    elif "keep_alive_enabled" in p and p["keep_alive_enabled"] is not None:
        p["keepAliveEnabled"] = bool(p["keep_alive_enabled"])
        p["keep_alive_enabled"] = bool(p["keep_alive_enabled"])

    alias_pairs = (
        ("apiKey", "api_key"),
        ("machineId", "machine_id"),
        ("runtimeMinutes", "runtime_minutes"),
        ("maxRuntimeMinutes", "max_runtime_minutes"),
        ("sshHost", "ssh_host"),
        ("sshPort", "ssh_port"),
        ("sshUser", "ssh_user"),
        ("screenUrl", "screen_url"),
        ("screenOpenTarget", "screen_target"),
        ("webPort", "web_port"),
        ("webUrl", "web_url"),
        ("tokenExpiry", "token_expiry"),
    )
    for camel_k, snake_k in alias_pairs:
        if camel_k in p:
            if p[camel_k] is not None or snake_k not in p:
                p[snake_k] = _dec_api_secret(p[camel_k]) if camel_k == "apiKey" else p[camel_k]
    if p.get("apiKey"):
        p["apiKey"] = _dec_api_secret(p["apiKey"])
    if p.get("api_key"):
        p["api_key"] = _dec_api_secret(p["api_key"])

    # 2. Auto-Restart
    ar = p.get("autoRestart")
    if isinstance(ar, dict):
        if "enabled" in ar and ar["enabled"] is not None:
            p["auto_restart_enabled"] = bool(ar.get("enabled"))
            p["autoRestartEnabled"] = bool(ar.get("enabled"))
        if "mode" in ar:
            p["auto_restart_mode"] = str(ar.get("mode"))
        if "intervalValue" in ar:
            p["auto_restart_val"] = int(ar.get("intervalValue") or 7)
        if "intervalUnit" in ar:
            p["auto_restart_unit"] = str(ar.get("intervalUnit") or "hours")
        if "clockTime" in ar:
            p["auto_restart_time"] = str(ar.get("clockTime") or "03:00")
        if "resetCycleMode" in ar:
            p["smart_reset_cycle"] = str(ar.get("resetCycleMode") or "sleep_2s")
    elif "autoRestartEnabled" in p and p["autoRestartEnabled"] is not None:
        p["auto_restart_enabled"] = bool(p["autoRestartEnabled"])

    # 3. Auto-On
    ao = p.get("autoOn")
    DAY_NUM_TO_STR = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"}
    if "autoOn" in p and isinstance(p["autoOn"], dict):
        ao = p["autoOn"]
        if "enabled" in ao and ao["enabled"] is not None:
            p["auto_on_enabled"] = bool(ao.get("enabled"))
            p["autoOnEnabled"] = bool(ao.get("enabled"))
        if "mode" in ao:
            p["auto_on_mode"] = str(ao.get("mode"))
        if "clockTime" in ao:
            p["auto_on_time"] = str(ao.get("clockTime") or "07:00")
        if "delayValue" in ao:
            p["auto_on_delay_min"] = int(ao.get("delayValue") or 60)
        if "delayUnit" in ao:
            p["auto_on_delay_unit"] = str(ao.get("delayUnit") or "minutes")
        if "days" in ao and isinstance(ao.get("days"), list):
            conv_days = []
            for d in ao.get("days", []):
                if isinstance(d, int) and d in DAY_NUM_TO_STR:
                    conv_days.append(DAY_NUM_TO_STR[d])
                elif str(d).strip():
                    conv_days.append(str(d).strip())
            p["auto_on_days"] = conv_days if conv_days else ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    elif "autoOnEnabled" in p and p["autoOnEnabled"] is not None:
        p["auto_on_enabled"] = bool(p["autoOnEnabled"])

    tz_name = p.get("scheduleTimezone") or p.get("schedule_timezone") or p.get("timezone")
    if tz_name:
        p["schedule_timezone"] = str(tz_name).strip()
        p["scheduleTimezone"] = p["schedule_timezone"]
    raw_tz_offset = p.get("tzOffsetMinutes") if p.get("tzOffsetMinutes") is not None else p.get("tz_offset_minutes")
    if raw_tz_offset is not None:
        try:
            p["tz_offset_minutes"] = int(raw_tz_offset)
            p["tzOffsetMinutes"] = int(raw_tz_offset)
        except Exception:
            pass

    return p


def _normalize_day_indices(raw_days):
    """Mengonversi daftar hari JS index [0..6] maupun singkatan ['Mon', ...] ke index integer [0..6]."""
    str_to_num = {
        "sun": 0, "min": 0, "minggu": 0, "sunday": 0, "0": 0,
        "mon": 1, "sen": 1, "senin": 1, "monday": 1, "1": 1,
        "tue": 2, "sel": 2, "selasa": 2, "tuesday": 2, "2": 2,
        "wed": 3, "rab": 3, "rabu": 3, "wednesday": 3, "3": 3,
        "thu": 4, "kam": 4, "kamis": 4, "thursday": 4, "4": 4,
        "fri": 5, "jum": 5, "jumat": 5, "friday": 5, "5": 5,
        "sat": 6, "sab": 6, "sabtu": 6, "saturday": 6, "6": 6,
    }
    if not isinstance(raw_days, list) or len(raw_days) == 0:
        return [0, 1, 2, 3, 4, 5, 6]
    out = []
    for d in raw_days:
        if isinstance(d, int) and 0 <= d <= 6:
            if d not in out:
                out.append(d)
        else:
            key = str(d).strip().lower()
            if key in str_to_num and str_to_num[key] not in out:
                out.append(str_to_num[key])
    return out or [0, 1, 2, 3, 4, 5, 6]


def _normalize_server_vm_entry(svm, srv):
    """Menormalisasi properti camelCase/snake_case VM dari backend ZimaOS untuk UI & multi-device sync."""
    svm["scope"] = "server"
    svm["serverId"] = srv.get("id")
    svm["serverName"] = srv.get("name")
    if "keep_alive_enabled" in svm and "keepAliveEnabled" not in svm:
        svm["keepAliveEnabled"] = bool(svm["keep_alive_enabled"])
    if "api_key" in svm and "apiKey" not in svm:
        svm["apiKey"] = _dec_api_secret(svm["api_key"])
    elif svm.get("apiKey"):
        svm["apiKey"] = _dec_api_secret(svm["apiKey"])
    if "machine_id" in svm and "machineId" not in svm:
        svm["machineId"] = svm["machine_id"]
    if "runtime_minutes" in svm and "runtimeMinutes" not in svm:
        svm["runtimeMinutes"] = svm["runtime_minutes"]
    if "max_runtime_minutes" in svm and svm["max_runtime_minutes"] is not None and "maxRuntimeMinutes" not in svm:
        svm["maxRuntimeMinutes"] = svm["max_runtime_minutes"]
    elif "runtime_limit_hours" in svm and svm["runtime_limit_hours"] is not None and "maxRuntimeMinutes" not in svm:
        try:
            rlh = int(svm["runtime_limit_hours"])
            svm["maxRuntimeMinutes"] = -1 if rlh < 0 else (480 if rlh == 0 else rlh * 60)
        except Exception:
            pass
    if "schedule_timezone" in svm and "scheduleTimezone" not in svm:
        svm["scheduleTimezone"] = svm["schedule_timezone"]
    if "tz_offset_minutes" in svm and "tzOffsetMinutes" not in svm:
        svm["tzOffsetMinutes"] = svm["tz_offset_minutes"]
    if "auto_restart_enabled" in svm and "autoRestart" not in svm:
        svm["autoRestart"] = {
            "enabled": bool(svm.get("auto_restart_enabled")),
            "mode": svm.get("auto_restart_mode", "interval"),
            "intervalValue": svm.get("auto_restart_val", 7),
            "intervalUnit": svm.get("auto_restart_unit", "hours"),
            "clockTime": svm.get("auto_restart_time", "03:00"),
            "resetCycleMode": svm.get("smart_reset_cycle", "sleep_2s"),
        }
    if "auto_on_enabled" in svm and "autoOn" not in svm:
        svm["autoOn"] = {
            "enabled": bool(svm.get("auto_on_enabled")),
            "mode": svm.get("auto_on_mode", "clock"),
            "clockTime": svm.get("auto_on_time", "07:00"),
            "delayValue": svm.get("auto_on_delay_min", 60),
            "delayUnit": svm.get("auto_on_delay_unit", "minutes"),
            "days": svm.get("auto_on_days", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]),
        }
    _apply_recent_vm_mutation(svm)
    return svm


def _fetch_server_vms_from_backend(cfg, now_ts=None):
    """Mengambil daftar VM server secara otoritatif dari ZimaOS Backend (mengembalikan (server_vms, server_online))."""
    ts = now_ts if now_ts is not None else time.time()
    srv = config_manager.get_active_server(cfg) if config_manager else None
    backend_url = _get_active_server_backend_url(cfg)
    server_vms = []
    server_online = False
    if srv and backend_url:
        try:
            ok, data, code = _backend_http_request(f"{backend_url}/api/v1/vms", method="GET", timeout=5.0, retries=1)
            if ok and isinstance(data, dict):
                server_online = True
                for svm in (data.get("vms", []) or []):
                    if not isinstance(svm, dict):
                        continue
                    with _deleted_vms_tombstone_lock:
                        is_tombstoned = _deleted_vms_tombstone.get(svm.get("id"), 0) > ts
                    if is_tombstoned:
                        continue
                    server_vms.append(_normalize_server_vm_entry(svm, srv))
        except Exception as be:
            logger_manager.log_debug(f"[api/vms] Gagal sync server VMs dari backend ZimaOS: {be}")
    return server_vms, server_online


def _execute_vm_update_operation(body):
    """Menjalankan pembaruan VM secara atomik ke backend ZimaOS & config lokal. Return (http_status, response_dict)."""
    vm_id = (body.get("vmId") or body.get("vm_id") or body.get("id") or "").strip()
    if not vm_id:
        return 400, {"status": "error", "success": False, "message": "vmId is required"}

    updates = body.get("vm") or body.get("updates") or {}
    if not isinstance(updates, dict):
        updates = {}
    server_id = (body.get("serverId") or updates.get("serverId") or "").strip()

    cfg = config_manager.load_or_create_config()
    local_vms = cfg.get("vms", []) or []
    target_vm = next((v for v in local_vms if isinstance(v, dict) and v.get("id") == vm_id), None)

    if not server_id and target_vm:
        server_id = target_vm.get("serverId", "")

    req_scope = str(updates.get("scope") or (target_vm.get("scope") if target_vm else "") or "").strip().lower()
    is_server_scope = req_scope == "server" or bool(server_id) or (bool(target_vm) and bool(target_vm.get("serverId")))

    merged_vm = dict(target_vm) if isinstance(target_vm, dict) else {"id": vm_id}
    for k, val in updates.items():
        merged_vm[k] = val

    backend_url = _get_active_server_backend_url(cfg, target_server_id=server_id)
    backend_updated = False
    resp_data = None
    last_err = None

    if is_server_scope:
        if not backend_url:
            with _recent_vm_mutations_lock:
                _recent_vm_mutations.pop(vm_id, None)
            return 503, {
                "status": "error",
                "success": False,
                "backend_updated": False,
                "vmId": vm_id,
                "message": "Server ZimaOS tidak terhubung atau offline.",
            }
        try:
            b_payload = _prepare_vm_payload_for_backend(updates)
            ok, data, code = _backend_http_request(
                f"{backend_url}/api/v1/vms/{vm_id}",
                method="PUT",
                json_body=b_payload,
                timeout=6.0,
                retries=1,
            )
            with _deleted_vms_tombstone_lock:
                _not_tomb = _deleted_vms_tombstone.get(vm_id, 0) <= time.time()
            if not ok and code == 404 and _not_tomb and merged_vm.get("name"):
                upsert_payload = _prepare_vm_payload_for_backend(merged_vm)
                ok, data, code = _backend_http_request(
                    f"{backend_url}/api/v1/vms",
                    method="POST",
                    json_body=upsert_payload,
                    timeout=6.0,
                    retries=1,
                )
            backend_updated = bool(ok)
            resp_data = data
            if not ok:
                last_err = f"Backend ZimaOS HTTP {code}: {data}"
                logger_manager.log_error(f"[/api/vms/update] Gagal update VM {vm_id} di ZimaOS: {last_err}")
            else:
                logger_manager.log_info(f"[/api/vms/update] VM {vm_id} berhasil diupdate di ZimaOS (code {code})")
        except Exception as ue:
            last_err = str(ue)
            logger_manager.log_error(f"[/api/vms/update] Gagal update VM {vm_id} di server ZimaOS: {ue}")

        if not backend_updated:
            with _recent_vm_mutations_lock:
                _recent_vm_mutations.pop(vm_id, None)
            return 502, {
                "status": "error",
                "success": False,
                "backend_updated": False,
                "vmId": vm_id,
                "message": f"Gagal menyinkronkan ke server ZimaOS: {last_err or 'Unknown error'}",
            }

    prev_keep_alive = bool(target_vm.get("keepAliveEnabled")) if isinstance(target_vm, dict) else False

    if target_vm and updates:
        for k, val in updates.items():
            target_vm[k] = val
        _save_config_with_encrypted_secrets(cfg)

    if updates:
        _record_recent_vm_mutation(vm_id, updates, ttl=12.0)

    if not is_server_scope and ("keepAliveEnabled" in updates or "keep_alive_enabled" in updates):
        ka_now = bool(merged_vm.get("keepAliveEnabled") if "keepAliveEnabled" in merged_vm else merged_vm.get("keep_alive_enabled"))
        if ka_now != prev_keep_alive and merged_vm.get("provider", "instabox") == "instabox":
            ka_key = _dec_api_secret(merged_vm.get("apiKey"))
            ka_mid = str(merged_vm.get("machineId") or "").strip()
            ka_status = str(merged_vm.get("status") or "").lower()
            if ka_key and ka_mid:
                if ka_now and ka_status == "running":
                    threading.Thread(
                        target=_instabox_maintain_keepalive,
                        args=(ka_key, ka_mid, vm_id, True),
                        daemon=True,
                    ).start()
                elif not ka_now:
                    threading.Thread(
                        target=_instabox_release_lease,
                        args=(ka_key, ka_mid, vm_id),
                        daemon=True,
                    ).start()

    return 200, {
        "status": "ok",
        "success": True,
        "backend_updated": backend_updated,
        "vmId": vm_id,
        "data": resp_data,
    }


def _execute_vm_migrate_operation(body):
    """Menjalankan migrasi VM antara Server ZimaOS dan Lokal secara atomik. Return (http_status, response_dict)."""
    if not isinstance(body, dict):
        body = {}
    vm_id = str(body.get("vmId") or body.get("vm_id") or body.get("id") or "").strip()
    target_scope = str(body.get("targetScope") or body.get("target_scope") or "").strip().lower()
    vm_data = body.get("vm") if isinstance(body.get("vm"), dict) else None
    if not vm_id or target_scope not in ("server", "local"):
        return 400, {
            "status": "error",
            "success": False,
            "message": "vmId dan targetScope ('server'|'local') wajib diisi",
        }

    cfg = config_manager.load_or_create_config()
    local_vms = cfg.get("vms", []) or []
    srv = config_manager.get_active_server(cfg)
    existing_local = next((v for v in local_vms if isinstance(v, dict) and v.get("id") == vm_id), None)

    if target_scope == "server":
        backend_url = _get_active_server_backend_url(cfg)
        if not backend_url or not srv:
            return 400, {
                "status": "error",
                "success": False,
                "message": "Server ZimaOS tidak terhubung atau offline",
            }
        merged_source = {**(existing_local or {}), **(vm_data or {})} if (existing_local or vm_data) else None
        if not merged_source:
            return 404, {
                "status": "error",
                "success": False,
                "message": f"VM '{vm_id}' tidak ditemukan",
            }

        target_vm = dict(merged_source)
        target_vm.pop("_db_snapshot", None)
        target_vm["id"] = vm_id
        target_vm["scope"] = "server"
        target_vm["serverId"] = srv.get("id")
        target_vm["serverName"] = srv.get("name")

        b_payload = _prepare_vm_payload_for_backend(target_vm)
        b_payload["force_recreate"] = True
        b_payload["_force_recreate"] = True

        try:
            ok, data, _code = _backend_http_request(
                f"{backend_url}/api/v1/vms",
                method="POST",
                json_body=b_payload,
                timeout=5.0,
                retries=1,
            )
            if not ok:
                return 500, {
                    "status": "error",
                    "success": False,
                    "message": f"Gagal migrasi ke ZimaOS: {data}",
                }
        except Exception as be:
            return 500, {
                "status": "error",
                "success": False,
                "message": f"Gagal migrasi ke ZimaOS: {be}",
            }

        # Clear any local delete tombstone and prior local-migration mutation ONLY after server create succeeds
        with _deleted_vms_tombstone_lock:
            _deleted_vms_tombstone.pop(vm_id, None)
        with _recent_vm_mutations_lock:
            _recent_vm_mutations.pop(vm_id, None)
        _record_recent_vm_mutation(
            vm_id,
            {"scope": "server", "serverId": srv.get("id"), "serverName": srv.get("name")},
            ttl=15.0,
        )
        if isinstance(data, dict) and data.get("id") == vm_id:
            normalized = _normalize_server_vm_entry(dict(data), srv)
            for field in ("status", "runtimeMinutes", "maxRuntimeMinutes", "telemetry"):
                if normalized.get(field) is not None:
                    target_vm[field] = normalized[field]
            target_vm["scope"] = "server"
            target_vm["serverId"] = srv.get("id")
            target_vm["serverName"] = srv.get("name")

        updated_list = []
        replaced = False
        for v in local_vms:
            if isinstance(v, dict) and v.get("id") == vm_id:
                updated_list.append(target_vm)
                replaced = True
            else:
                updated_list.append(v)
        if not replaced:
            updated_list.append(target_vm)
        cfg["vms"] = updated_list
        _save_config_with_encrypted_secrets(cfg)
        return 200, {"status": "ok", "success": True, "vm": target_vm}

    # target_scope == "local"
    merged_source = {**(existing_local or {}), **(vm_data or {})} if (existing_local or vm_data) else None
    if not merged_source:
        return 404, {
            "status": "error",
            "success": False,
            "message": f"VM '{vm_id}' tidak ditemukan",
        }

    target_vm = dict(merged_source)
    target_vm.pop("_db_snapshot", None)
    target_vm["id"] = vm_id
    target_vm["scope"] = "local"
    target_vm.pop("serverId", None)
    target_vm.pop("serverName", None)

    with _deleted_vms_tombstone_lock:
        _deleted_vms_tombstone.pop(vm_id, None)
    with _recent_vm_mutations_lock:
        _recent_vm_mutations.pop(vm_id, None)
    _record_recent_vm_mutation(
        vm_id,
        {"scope": "local", "serverId": None, "serverName": None},
        ttl=15.0,
    )

    # Persist local scope BEFORE remote DELETE so concurrent 4s /api/vms/load polls never drop the VM
    updated_list = []
    replaced = False
    for v in local_vms:
        if isinstance(v, dict) and v.get("id") == vm_id:
            updated_list.append(target_vm)
            replaced = True
        else:
            updated_list.append(v)
    if not replaced:
        updated_list.append(target_vm)
    cfg["vms"] = updated_list
    _save_config_with_encrypted_secrets(cfg)

    target_srv_id = (existing_local or {}).get("serverId") or (vm_data or {}).get("serverId")
    del_backend_url = _get_active_server_backend_url(cfg, target_server_id=target_srv_id) or _get_active_server_backend_url(cfg)
    if not del_backend_url:
        cfg["vms"] = local_vms
        _save_config_with_encrypted_secrets(cfg)
        with _recent_vm_mutations_lock:
            _recent_vm_mutations.pop(vm_id, None)
        return 503, {
            "status": "error",
            "success": False,
            "message": "Server ZimaOS tidak terhubung atau offline",
        }

    ok, data, code = False, "Unknown error", 0
    try:
        ok, data, code = _backend_http_request(
            f"{del_backend_url}/api/v1/vms/{vm_id}",
            method="DELETE",
            timeout=5.0,
            retries=1,
        )
    except Exception as be:
        data = str(be)
        ok = False

    if not ok and code != 404:
        cfg["vms"] = local_vms
        _save_config_with_encrypted_secrets(cfg)
        with _recent_vm_mutations_lock:
            _recent_vm_mutations.pop(vm_id, None)
        return 502, {
            "status": "error",
            "success": False,
            "message": f"Gagal menghapus VM dari ZimaOS saat migrasi ke lokal (HTTP {code}): {data}",
        }

    return 200, {"status": "ok", "success": True, "vm": target_vm}


def _parse_backend_semver(v_str):
    import re
    cleaned = (v_str or "").strip()
    if not cleaned:
        return ()
    m = re.search(r"(\d+(?:\.\d+)+)", cleaned)
    if m:
        return tuple(int(x) for x in m.group(1).split("."))
    parts = re.findall(r"\d+", cleaned)
    return tuple(int(x) for x in parts) if parts else ()


def _compare_backend_versions(ver_a, ver_b):
    pa = _parse_backend_semver(ver_a)
    pb = _parse_backend_semver(ver_b)
    if not pa and not pb:
        return 0
    max_len = max(len(pa), len(pb))
    pa_pad = pa + (0,) * (max_len - len(pa))
    pb_pad = pb + (0,) * (max_len - len(pb))
    if pa_pad > pb_pad:
        return 1
    if pa_pad < pb_pad:
        return -1
    return 0


def _extract_host_from_url(raw_url):
    u = (raw_url or "").strip()
    if not u:
        return ""
    if "://" not in u:
        u = f"http://{u}"
    try:
        parsed = urllib.parse.urlparse(u)
        return (parsed.hostname or "").strip()
    except Exception:
        return ""


def _format_backend_url(host, port=8080):
    h = (host or "").strip()
    if not h:
        return ""
    if "://" in h and config_manager and hasattr(config_manager, "normalize_backend_url"):
        try:
            return config_manager.normalize_backend_url(h, default_port=None)
        except ValueError:
            return ""
    if ":" in h and not h.startswith("["):
        return f"http://[{h}]:{port}"
    return f"http://{h}:{port}"


def _is_wan_host_safe(host):
    h = (host or "").strip().lower()
    if not h:
        return False
    try:
        from smb_mount_manager import _is_domain_or_wan_host
        return bool(_is_domain_or_wan_host(h))
    except Exception:
        if h in ("localhost", "zimaos.local") or h.endswith(".local") or h.endswith(".lan"):
            return False
        try:
            ipaddress.ip_address(h)
            return False
        except ValueError:
            return True


def _select_target_server(cfg, target_server_id=None, strict=False):
    if not isinstance(cfg, dict):
        return None
    servers = cfg.get("servers", []) or []
    if target_server_id:
        for s in servers:
            if s.get("id") == target_server_id or s.get("name") == target_server_id:
                return s
        if strict:
            return None
    if config_manager and hasattr(config_manager, "get_active_server"):
        return config_manager.get_active_server(cfg)
    return servers[0] if servers else None


def _get_backend_url_candidates(cfg, target_server_id=None, srv=None, primary_url="", rem_info=None):
    """Membangun daftar URL kandidat API backend ZimaOS terurut prioritas failover (HTTPS WAN-aware)."""
    try:
        if srv is None:
            srv = _select_target_server(cfg, target_server_id=target_server_id)
        if not srv:
            return []

        has_explicit_backend_cfg = bool(
            str(srv.get("backend_lan_url") or "").strip()
            or str(srv.get("backend_wan_url") or "").strip()
            or str(srv.get("backend_route_preference") or "").strip().lower() not in ("", "auto")
        )
        if has_explicit_backend_cfg and config_manager and hasattr(config_manager, "get_server_backend_route_config"):
            rc = config_manager.get_server_backend_route_config(srv, cfg)
            p_url = str(rc.get("primary_base_url") or "").strip()
            s_url = str(rc.get("secondary_base_url") or "").strip()
            r_url = str(rc.get("remote_base_url") or "").strip()
            if rem_info is not None and isinstance(rem_info, dict) and str(rem_info.get("ip") or "").strip():
                r_url = _format_backend_url(str(rem_info.get("ip") or "").strip(), 8080)
            pref = str(rc.get("route_preference") or "auto").strip().lower()
            auto_fo = bool(rc.get("auto_failover", True))
            if pref == "primary":
                return [p_url] if p_url else []
            if pref == "secondary":
                return [s_url] if s_url else []
            if pref == "remote":
                return [r_url] if r_url else []
            if not auto_fo:
                for u in (p_url, s_url, r_url):
                    if u:
                        return [u]
                return []
            ordered = []
            for u in (p_url, s_url, r_url):
                if u and u not in ordered:
                    ordered.append(u)
            return ordered

        primary_host = ""
        if primary_url:
            primary_host = _extract_host_from_url(primary_url)
        elif config_manager and hasattr(config_manager, "resolve_target_connection"):
            try:
                resolved_primary_url, _ = config_manager.resolve_target_connection(cfg, target_server=srv)
                primary_host = _extract_host_from_url(resolved_primary_url)
            except Exception as e:
                logger_manager.log_debug(f"[_get_backend_url_candidates] resolve_target_connection error: {e}")

        remote_hosts = []
        if rem_info is None and config_manager and hasattr(config_manager, "get_dynamic_remote_info"):
            try:
                rem_info = config_manager.get_dynamic_remote_info(srv, cfg)
            except Exception:
                rem_info = None
        rem_ip = (rem_info.get("ip") or "").strip() if isinstance(rem_info, dict) else ""
        if rem_ip:
            remote_hosts.append(rem_ip)
        for key in ("easytier_virtual_ip", "zerotier_virtual_ip", "remote_ip"):
            val = (srv.get(key) or "").strip()
            if val and val not in remote_hosts:
                remote_hosts.append(val)

        local_conn_hosts = []
        wan_conn_hosts = []
        for c in (srv.get("connections", []) or []):
            ch = _extract_host_from_url(c.get("url", ""))
            if not ch:
                continue
            if _is_wan_host_safe(ch):
                if ch not in wan_conn_hosts:
                    wan_conn_hosts.append(ch)
            else:
                if ch not in local_conn_hosts:
                    local_conn_hosts.append(ch)

        ordered_hosts = []
        if primary_host and _is_wan_host_safe(primary_host):
            # Port 8080 usually stays unexposed on WAN routers, so prefer P2P/LAN first when no explicit backend_wan_url is configured.
            ordered_hosts.extend(remote_hosts)
            ordered_hosts.extend(local_conn_hosts)
            ordered_hosts.append(primary_host)
            ordered_hosts.extend(wan_conn_hosts)
        else:
            if primary_host:
                ordered_hosts.append(primary_host)
            ordered_hosts.extend(local_conn_hosts)
            ordered_hosts.extend(remote_hosts)
            ordered_hosts.extend(wan_conn_hosts)

        urls = []
        seen = set()
        for h in ordered_hosts:
            bu = _format_backend_url(h, 8080)
            if bu and bu not in seen:
                seen.add(bu)
                urls.append(bu)
        return urls
    except Exception as e:
        logger_manager.log_debug(f"[_get_backend_url_candidates] Error: {e}")
        return []


def _get_live_backend_route_entry(srv_id, max_age=_BACKEND_LIVE_ROUTE_TTL_SEC):
    now = time.time()
    with _backend_live_route_lock:
        entry = _backend_live_route_state.get(srv_id)
        if not entry:
            return None
        if (now - float(entry.get("updated_at") or 0.0)) > float(max_age):
            return None
        return dict(entry)


def _clear_backend_route_caches(srv_id=None):
    if srv_id:
        with _backend_url_cache_lock:
            _backend_url_cache.pop(srv_id, None)
        with _backend_live_route_lock:
            _backend_live_route_state.pop(srv_id, None)
    else:
        with _backend_url_cache_lock:
            _backend_url_cache.clear()
        with _backend_live_route_lock:
            _backend_live_route_state.clear()


def _notify_backend_realtime_workers():
    try:
        import clipboard_sync_manager
        if hasattr(clipboard_sync_manager, "notify_connection_changed"):
            clipboard_sync_manager.notify_connection_changed()
    except Exception:
        pass
    try:
        import remote_input_manager
        if hasattr(remote_input_manager, "notify_connection_changed"):
            remote_input_manager.notify_connection_changed()
    except Exception:
        pass


def _default_probe_backend_health(base_url, timeout_sec):
    started = time.monotonic()
    clean = str(base_url or "").rstrip("/")
    ok, _data, status = _backend_http_request(
        f"{clean}/api/v1/health",
        method="GET",
        timeout=float(timeout_sec),
        retries=0,
    )
    if ok and 200 <= int(status or 0) < 300:
        return True, max(1, int((time.monotonic() - started) * 1000))
    return False, None


def resolve_backend_route_for_server(srv, cfg=None, probe_fn=None, prev_state=None, force_leave_lan=False):
    """
    Resolves Backend route using locked priority: LAN (1.8s) -> WAN HTTPS (4.0s) -> P2P (2.5s).
    - Always probes LAN first so clients returning home automatically re-lock to LAN.
    - Anti-flap: requires 2 consecutive LAN probe failures before leaving LAN (unless force_leave_lan=True).
    """
    rc = config_manager.get_server_backend_route_config(srv, cfg) if config_manager else {}
    srv_id = str((srv or {}).get("id") or "")
    p_url = str(rc.get("primary_base_url") or "").strip()
    s_url = str(rc.get("secondary_base_url") or "").strip()
    r_url = str(rc.get("remote_base_url") or "").strip()
    pref = str(rc.get("route_preference") or "auto").strip().lower()
    auto_fo = bool(rc.get("auto_failover", True))
    probe = probe_fn or _default_probe_backend_health
    prev = dict(prev_state) if isinstance(prev_state, dict) else (_get_live_backend_route_entry(srv_id, max_age=3600.0) or {})
    prev_route = str(prev.get("active_route") or "").strip().lower()
    prev_fail_streak = int(prev.get("lan_fail_streak") or 0)

    def _result(route, url, p_ok=False, p_lat=None, s_ok=False, s_lat=None, r_ok=False, r_lat=None, streak=0, held=False):
        return {
            "server_id": srv_id,
            "active_route": route,
            "active_base_url": url,
            "primary_ok": bool(p_ok),
            "primary_latency_ms": p_lat,
            "secondary_ok": bool(s_ok),
            "secondary_latency_ms": s_lat,
            "remote_ok": bool(r_ok),
            "remote_latency_ms": r_lat,
            "lan_fail_streak": int(streak),
            "anti_flap_held": bool(held),
        }

    if pref == "primary":
        p_ok, p_lat = probe(p_url, _BACKEND_PROBE_LAN_TIMEOUT_SEC) if p_url else (False, None)
        return _result("primary", p_url, p_ok=p_ok, p_lat=p_lat, streak=0 if p_ok else prev_fail_streak + 1)

    if pref == "secondary":
        s_ok, s_lat = probe(s_url, _BACKEND_PROBE_WAN_TIMEOUT_SEC) if s_url else (False, None)
        return _result("secondary", s_url, s_ok=s_ok, s_lat=s_lat)

    if pref == "remote":
        r_ok, r_lat = probe(r_url, _BACKEND_PROBE_REMOTE_TIMEOUT_SEC) if r_url else (False, None)
        return _result("remote", r_url, r_ok=r_ok, r_lat=r_lat)

    if not auto_fo:
        target_route, target_url, t_sec = (
            ("primary", p_url, _BACKEND_PROBE_LAN_TIMEOUT_SEC) if p_url
            else ("secondary", s_url, _BACKEND_PROBE_WAN_TIMEOUT_SEC) if s_url
            else ("remote", r_url, _BACKEND_PROBE_REMOTE_TIMEOUT_SEC)
        )
        ok, lat = probe(target_url, t_sec) if target_url else (False, None)
        return _result(
            target_route,
            target_url,
            p_ok=ok if target_route == "primary" else False,
            p_lat=lat if target_route == "primary" else None,
            s_ok=ok if target_route == "secondary" else False,
            s_lat=lat if target_route == "secondary" else None,
            r_ok=ok if target_route == "remote" else False,
            r_lat=lat if target_route == "remote" else None,
        )

    # Auto mode: always probe LAN first so clients returning home re-lock onto LAN.
    p_ok, p_lat = (False, None)
    next_streak = prev_fail_streak
    if p_url:
        p_ok, p_lat = probe(p_url, _BACKEND_PROBE_LAN_TIMEOUT_SEC)
        if p_ok:
            return _result("primary", p_url, p_ok=True, p_lat=p_lat, streak=0)
        next_streak = prev_fail_streak + 1
        has_alt = bool(s_url or r_url)
        if has_alt and prev_route == "primary" and not force_leave_lan and next_streak < _BACKEND_LAN_FAIL_THRESHOLD:
            return _result("primary", p_url, p_ok=False, p_lat=p_lat, streak=next_streak, held=True)

    if s_url:
        s_ok, s_lat = probe(s_url, _BACKEND_PROBE_WAN_TIMEOUT_SEC)
        if s_ok:
            return _result("secondary", s_url, p_ok=False, p_lat=p_lat, s_ok=True, s_lat=s_lat, streak=next_streak)

    if r_url:
        r_ok, r_lat = probe(r_url, _BACKEND_PROBE_REMOTE_TIMEOUT_SEC)
        if r_ok:
            return _result("remote", r_url, p_ok=False, p_lat=p_lat, r_ok=True, r_lat=r_lat, streak=next_streak)

    fallback_map = {"primary": p_url, "secondary": s_url, "remote": r_url}
    if prev_route in fallback_map and fallback_map[prev_route]:
        return _result(prev_route, fallback_map[prev_route], streak=next_streak)
    for route_name, route_url in (("primary", p_url), ("secondary", s_url), ("remote", r_url)):
        if route_url:
            return _result(route_name, route_url, streak=next_streak)
    return _result("primary", "", streak=next_streak)


def _apply_reported_backend_route(server_id, active_route, active_base_url, latency_ms=None, lan_fail_streak=None):
    """Updates live backend route state from Rust proxy and notifies real-time workers only on change."""
    srv_id = str(server_id or "").strip()
    if not srv_id:
        return 400, {"success": False, "error": "server_id wajib diisi."}
    route_clean = str(active_route or "primary").strip().lower()
    if route_clean not in ("primary", "secondary", "remote"):
        route_clean = "primary"
    try:
        clean_url = config_manager.normalize_backend_url(active_base_url, default_port=None) if active_base_url else ""
    except ValueError as exc:
        return 400, {"success": False, "error": str(exc)}
    if not clean_url:
        return 400, {"success": False, "error": "active_base_url tidak valid atau kosong."}

    cfg = config_manager.load_or_create_config()
    active_srv = config_manager.get_active_server(cfg) if config_manager else None
    active_srv_id = str((active_srv or {}).get("id") or "")
    target_srv = _select_target_server(cfg, target_server_id=srv_id, strict=True)
    if target_srv is None:
        return 404, {"success": False, "error": "Server tidak ditemukan."}

    now = time.time()
    lat_val = None
    if latency_ms is not None and latency_ms != "":
        try:
            lat_val = max(0, int(latency_ms))
        except (TypeError, ValueError):
            lat_val = None

    with _backend_live_route_lock:
        prev_entry = _backend_live_route_state.get(srv_id) or {}
        prev_streak = int(prev_entry.get("lan_fail_streak") or 0)
        new_streak = (
            max(0, int(lan_fail_streak))
            if lan_fail_streak is not None
            else (0 if route_clean == "primary" else prev_streak)
        )
        _backend_live_route_state[srv_id] = {
            "server_id": srv_id,
            "active_route": route_clean,
            "active_base_url": clean_url,
            "latency_ms": lat_val,
            "updated_at": now,
            "lan_fail_streak": new_streak,
        }
        prev_notified_sid = str(_backend_last_notified_route.get("server_id") or "")
        prev_notified_url = str(_backend_last_notified_route.get("url") or "")
        should_notify = (srv_id == active_srv_id) and (prev_notified_sid != srv_id or prev_notified_url != clean_url)
        if srv_id == active_srv_id:
            _backend_last_notified_route["server_id"] = srv_id
            _backend_last_notified_route["url"] = clean_url

    with _backend_url_cache_lock:
        _backend_url_cache[srv_id] = (clean_url, now + 35.0)
    if should_notify:
        _clear_backend_http_pool()
        _notify_backend_realtime_workers()

    return 200, {
        "success": True,
        "server_id": srv_id,
        "active_route": route_clean,
        "active_base_url": clean_url,
        "notified": bool(should_notify),
    }


def _is_jwt_expiring_soon(token, leeway_sec=120):
    """Returns True only when token looks like a JWT whose `exp` claim is within `leeway_sec` seconds."""
    if not isinstance(token, str):
        return False
    parts = token.strip().split(".")
    if len(parts) != 3:
        return False
    try:
        import base64 as _base64
        payload_b64 = parts[1]
        pad = "=" * ((4 - (len(payload_b64) % 4)) % 4)
        payload = json.loads(_base64.urlsafe_b64decode((payload_b64 + pad).encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            return False
        exp = payload.get("exp")
        if isinstance(exp, (int, float)) and not isinstance(exp, bool):
            return float(exp) <= (time.time() + float(leeway_sec))
    except Exception:
        return False
    return False


def _build_backend_profiles_snapshot(cfg=None):
    """Exports normalized Backend route profiles & desktop metadata for Rust proxy and backend-window (zero plaintext passwords)."""
    if cfg is None:
        cfg = config_manager.load_or_create_config() if config_manager else {}
    active_srv = config_manager.get_active_server(cfg) if config_manager else None
    active_srv_id = str((active_srv or {}).get("id") or "")
    login_mode = config_manager.normalize_backend_login_mode(cfg.get("backend_login_mode", "follow_file_manager")) if config_manager else "follow_file_manager"
    preload_on_startup = bool(cfg.get("backend_preload_on_startup", False))
    ident = _get_desktop_device_identity()
    profiles = []

    for srv in (cfg.get("servers") or []):
        if not isinstance(srv, dict):
            continue
        srv_id = str(srv.get("id") or "").strip()
        if not srv_id:
            continue
        rc = config_manager.get_server_backend_route_config(srv, cfg) if config_manager else {}
        live = _get_live_backend_route_entry(srv_id, max_age=3600.0)
        active_route = str((live or {}).get("active_route") or "primary")
        active_base_url = str((live or {}).get("active_base_url") or rc.get("primary_base_url") or rc.get("secondary_base_url") or rc.get("remote_base_url") or "")
        auth_obj = None
        if login_mode == "follow_file_manager" and config_manager and hasattr(config_manager, "get_server_smb_source_config"):
            smb_cfg = config_manager.get_server_smb_source_config(srv) or {}
            smb_source = str(smb_cfg.get("source") or srv.get("smb_source") or "zimaos").strip().lower()
            access_tok = str(smb_cfg.get("access_token") or "").strip()
            if smb_source == "backend":
                if (
                    srv_id == active_srv_id
                    and (not access_tok or _is_jwt_expiring_soon(access_tok))
                    and active_base_url
                    and smb_cfg.get("hasCredentials")
                ):
                    refreshed_tok = _resolve_backend_bearer_token_for_url(
                        f"{active_base_url}/api/v1/storage/disks",
                        force_refresh=False,
                    )
                    if refreshed_tok:
                        access_tok = refreshed_tok
                if access_tok:
                    auth_obj = {
                        "source": "backend",
                        "username": str(smb_cfg.get("username") or "").strip(),
                        "role": str(smb_cfg.get("role") or "user").strip().lower() or "user",
                        "access_token": access_tok,
                    }
        profiles.append({
            "id": srv_id,
            "name": str(srv.get("name") or srv_id).strip(),
            "backend_lan_url": rc.get("backend_lan_url", ""),
            "backend_wan_url": rc.get("backend_wan_url", ""),
            "derived_lan_url": rc.get("derived_lan_url", ""),
            "primary_base_url": rc.get("primary_base_url", ""),
            "secondary_base_url": rc.get("secondary_base_url", ""),
            "remote_base_url": rc.get("remote_base_url", ""),
            "route_preference": rc.get("route_preference", "auto"),
            "auto_failover": bool(rc.get("auto_failover", True)),
            "active_route": active_route,
            "active_base_url": active_base_url,
            "last_latency_ms": (live or {}).get("latency_ms"),
            "auth": auth_obj,
        })

    return {
        "success": True,
        "active_server_id": active_srv_id,
        "login_mode": login_mode,
        "preload_on_startup": preload_on_startup,
        "language": str(cfg.get("language", "en")),
        "theme": str(cfg.get("theme", "dark")) if str(cfg.get("theme", "")).lower() in ("dark", "light") else "dark",
        "device_id": str((ident or {}).get("device_id") or "").strip(),
        "device_name": str((ident or {}).get("device_name") or socket.gethostname() or "MyServer Desktop").strip(),
        "servers": profiles,
    }


def _update_backend_route_config(body):
    """Validates and persists per-server Backend LAN/WAN route config and global Backend desktop options."""
    if not isinstance(body, dict):
        return 400, {"success": False, "error": "Payload tidak valid."}
    cfg = config_manager.load_or_create_config()
    modified = False
    target_srv_id = str(body.get("server_id") or body.get("serverId") or "").strip() or None
    route_fields_present = any(
        k in body
        for k in (
            "backend_lan_url",
            "backendLanUrl",
            "backend_wan_url",
            "backendWanUrl",
            "backend_route_preference",
            "backendRoutePreference",
            "route_preference",
            "backend_auto_failover",
            "backendAutoFailover",
            "auto_failover",
        )
    )
    if route_fields_present:
        srv = _select_target_server(cfg, target_server_id=target_srv_id, strict=bool(target_srv_id))
        if srv is None:
            return 404, {"success": False, "error": "Server tidak ditemukan."}
        srv_id = str(srv.get("id") or "")
        if "backend_lan_url" in body or "backendLanUrl" in body:
            raw_lan = body.get("backend_lan_url") if "backend_lan_url" in body else body.get("backendLanUrl")
            try:
                srv["backend_lan_url"] = config_manager.normalize_backend_url(raw_lan, default_port=config_manager.DEFAULT_BACKEND_PORT, prefer_https=False)
            except ValueError as exc:
                return 400, {"success": False, "error": f"LAN URL tidak valid: {exc}"}
            modified = True
        if "backend_wan_url" in body or "backendWanUrl" in body:
            raw_wan = body.get("backend_wan_url") if "backend_wan_url" in body else body.get("backendWanUrl")
            try:
                srv["backend_wan_url"] = config_manager.normalize_backend_url(raw_wan, default_port=None, prefer_https=True)
            except ValueError as exc:
                return 400, {"success": False, "error": f"WAN URL tidak valid: {exc}"}
            modified = True
        if "backend_route_preference" in body or "backendRoutePreference" in body or "route_preference" in body:
            raw_pref = (
                body.get("backend_route_preference")
                if "backend_route_preference" in body
                else body.get("backendRoutePreference")
                if "backendRoutePreference" in body
                else body.get("route_preference")
            )
            srv["backend_route_preference"] = config_manager.normalize_backend_route_preference(raw_pref)
            modified = True
        if "backend_auto_failover" in body or "backendAutoFailover" in body or "auto_failover" in body:
            raw_fo = (
                body.get("backend_auto_failover")
                if "backend_auto_failover" in body
                else body.get("backendAutoFailover")
                if "backendAutoFailover" in body
                else body.get("auto_failover")
            )
            srv["backend_auto_failover"] = bool(raw_fo)
            modified = True
        if modified:
            _clear_backend_route_caches(srv_id)

    if "backend_login_mode" in body or "backendLoginMode" in body:
        raw_lm = body.get("backend_login_mode") if "backend_login_mode" in body else body.get("backendLoginMode")
        cfg["backend_login_mode"] = config_manager.normalize_backend_login_mode(raw_lm)
        modified = True
    if "backend_preload_on_startup" in body or "backendPreloadOnStartup" in body:
        raw_pl = body.get("backend_preload_on_startup") if "backend_preload_on_startup" in body else body.get("backendPreloadOnStartup")
        cfg["backend_preload_on_startup"] = bool(raw_pl)
        modified = True

    if modified:
        config_manager.save_config(cfg)
        if route_fields_present:
            _clear_backend_http_pool()
            _notify_backend_realtime_workers()

    return 200, _build_backend_profiles_snapshot(cfg)


def _get_active_server_backend_url(cfg, target_server_id=None):
    """Menentukan URL REST API MyServer Backend secara dinamis (live Rust route -> cache -> candidates)."""
    now = time.time()
    try:
        srv = _select_target_server(cfg, target_server_id=target_server_id)
        if not srv:
            return None

        srv_id = srv.get("id") or "default"
        live = _get_live_backend_route_entry(srv_id)
        if live and live.get("active_base_url"):
            pref = config_manager.normalize_backend_route_preference(srv.get("backend_route_preference", "auto")) if config_manager else "auto"
            if pref == "auto" or live.get("active_route") == pref:
                return str(live["active_base_url"])

        with _backend_url_cache_lock:
            cached = _backend_url_cache.get(srv_id)
        if cached and now < cached[1]:
            return cached[0]

        candidates = _get_backend_url_candidates(cfg, target_server_id=target_server_id, srv=srv)
        if not candidates:
            return None

        resolved_url = candidates[0]
        with _backend_url_cache_lock:
            _backend_url_cache[srv_id] = (resolved_url, now + 25.0)
        return resolved_url
    except Exception as e:
        logger_manager.log_debug(f"[_get_active_server_backend_url] Error: {e}")
        return None


_BACKEND_HTTP_POOL_LOCK = threading.Lock()
_BACKEND_HTTP_POOL = {}  # key: (scheme, netloc) -> {"conn": HTTPConnection, "ts": float}
_BACKEND_HTTP_POOL_IDLE_SEC = 55.0
_BACKEND_JWT_CACHE_LOCK = threading.Lock()
_BACKEND_JWT_CACHE = {}  # key: (server_id, base_url) -> {"token": str, "fail_until": float}
_PROTECTED_CONTROL_PREFIXES = ("/api/v1/vms", "/api/v1/devices", "/api/v1/tasks", "/api/v1/system/", "/api/v1/events/", "/api/v1/remote/", "/api/v1/storage/", "/api/v1/clipboard/")


def _clear_backend_http_pool():
    """Menutup dan membersihkan koneksi HTTP keep-alive backend saat rute/jaringan berpindah."""
    with _BACKEND_HTTP_POOL_LOCK:
        for entry in _BACKEND_HTTP_POOL.values():
            try:
                if entry and entry.get("conn") is not None:
                    entry["conn"].close()
            except Exception:
                pass
        _BACKEND_HTTP_POOL.clear()


def _resolve_backend_bearer_token_for_url(url, force_refresh=False):
    """Mengambil atau memperbarui JWT Backend secara otomatis untuk endpoint terautentikasi (vms/devices/tasks)."""
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        path = parsed.path or ""
        if not any(path.startswith(pref) for pref in _PROTECTED_CONTROL_PREFIXES):
            return ""
        base_url = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        if not parsed.scheme or not parsed.netloc:
            return ""
        if not config_manager:
            return ""
        cfg = config_manager.load_or_create_config()
        servers = cfg.get("servers", []) or []
        target_host = (parsed.hostname or "").strip().lower()
        srv = None
        for cand in servers:
            if not isinstance(cand, dict):
                continue
            cand_hosts = {
                str(cand.get("ip") or "").strip().lower(),
                str(cand.get("zerotier_ip") or "").strip().lower(),
                str(cand.get("zerotier_virtual_ip") or "").strip().lower(),
                str(cand.get("easytier_virtual_ip") or "").strip().lower(),
            }
            for raw_bk in (cand.get("backend_lan_url"), cand.get("backend_wan_url")):
                raw_bs = str(raw_bk or "").strip()
                if raw_bs:
                    b_parsed = urllib.parse.urlparse(raw_bs if "://" in raw_bs else f"http://{raw_bs}")
                    if b_parsed.hostname:
                        cand_hosts.add(str(b_parsed.hostname).strip().lower())
            for c_item in (cand.get("connections", []) or []):
                if isinstance(c_item, dict):
                    if c_item.get("address"):
                        cand_hosts.add(str(c_item.get("address")).strip().lower())
                    if c_item.get("url"):
                        raw_cu = str(c_item.get("url") or "").strip()
                        c_parsed = urllib.parse.urlparse(raw_cu if "://" in raw_cu else f"http://{raw_cu}")
                        if c_parsed.hostname:
                            cand_hosts.add(str(c_parsed.hostname).strip().lower())
            cand_hosts.discard("")
            if target_host and target_host in cand_hosts:
                srv = cand
                break
        if srv is None:
            srv = config_manager.get_active_server(cfg) if hasattr(config_manager, "get_active_server") else None
        if not srv or not srv.get("id"):
            return ""
        srv_id = srv.get("id")
        req_path = parsed.path or ""
        smb_cfg = config_manager.get_server_smb_source_config(srv) if hasattr(config_manager, "get_server_smb_source_config") else {}
        smb_source = str((smb_cfg or {}).get("source") or srv.get("smb_source") or "zimaos").strip().lower()
        if smb_source not in ("zimaos", "backend"):
            smb_source = "zimaos"
        smb_role = str((smb_cfg or {}).get("role") or "").strip().lower()
        prefer_admin_creds = req_path.startswith("/api/v1/vms") and smb_role not in ("admin", "root")

        if prefer_admin_creds:
            stored_tok = ""
            uname = ""
            pwd = ""
        elif smb_source == "backend":
            stored_tok = str((smb_cfg or {}).get("access_token") or "").strip()
            uname = str((smb_cfg or {}).get("username") or "").strip()
            pwd = str((smb_cfg or {}).get("password") or "")
        else:
            # CR-02: Mode ZimaOS selalu mengabaikan sisa backend_smb_auth
            stored_tok = ""
            uname = ""
            pwd = ""

        if stored_tok and not force_refresh and not _is_jwt_expiring_soon(stored_tok):
            return stored_tok

        if (prefer_admin_creds or smb_source == "zimaos") and (not uname or not pwd) and hasattr(config_manager, "get_server_credentials"):
            creds_dict = config_manager.get_server_credentials(srv)
            if isinstance(creds_dict, dict):
                uname = str(creds_dict.get("username") or "").strip()
                pwd = str(creds_dict.get("password") or "")
        if not uname or not pwd:
            return ""

        cache_scope = "admin" if prefer_admin_creds else smb_source
        cache_key = (str(srv_id), base_url, cache_scope, uname.lower())
        now_m = time.monotonic()
        with _BACKEND_JWT_CACHE_LOCK:
            cached = _BACKEND_JWT_CACHE.get(cache_key)
            if cached and not force_refresh:
                if cached.get("token") and not _is_jwt_expiring_soon(cached["token"]):
                    return cached["token"]
                if float(cached.get("fail_until") or 0.0) > now_m:
                    return ""

        v_status, v_data = _verify_backend_account(base_url, uname, pwd)
        if v_status == 200 and isinstance(v_data, dict) and v_data.get("access_token"):
            fresh_tok = str(v_data.get("access_token") or "").strip()
            with _BACKEND_JWT_CACHE_LOCK:
                _BACKEND_JWT_CACHE[cache_key] = {"token": fresh_tok, "fail_until": 0.0}
            if not prefer_admin_creds and smb_source == "backend" and smb_cfg.get("hasCredentials"):
                try:
                    _persist_refreshed_backend_token(srv_id, fresh_tok, v_data)
                except Exception:
                    pass
            return fresh_tok

        with _BACKEND_JWT_CACHE_LOCK:
            _BACKEND_JWT_CACHE[cache_key] = {"token": "", "fail_until": now_m + 60.0}
    except Exception:
        pass
    return ""


def _backend_http_request(url, method="GET", json_body=None, headers=None, timeout=5.0, retries=1):
    """
    Eksekutor HTTP tangguh ke backend ZimaOS (port 8080).
    Mendukung HTTP Keep-Alive pooling (sinkron dengan Uvicorn --timeout-keep-alive 75),
    injeksi otomatis Bearer JWT untuk endpoint control-plane, dan auto-retry saat socket reset.
    Return (ok: bool, data_or_error: any, http_status: int).
    """
    req_headers = {
        "User-Agent": f"MyServer-Core/{APP_VERSION_NUMBER}",
        "Accept": "application/json",
    }
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)

    auto_auth_used = False
    if not any(str(k).lower() == "authorization" for k in req_headers.keys()):
        auto_tok = _resolve_backend_bearer_token_for_url(url, force_refresh=False)
        if auto_tok:
            req_headers["Authorization"] = f"Bearer {auto_tok}"
            auto_auth_used = True

    data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    urlopen_mocked = getattr(urllib.request.urlopen, "__module__", "urllib.request") != "urllib.request"

    def _exec_via_keepalive_pool(cur_headers):
        import http.client
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "http").lower()
        host = parsed.hostname
        if not host or scheme not in ("http", "https"):
            raise ValueError("Unsupported scheme for keep-alive pool")
        port = parsed.port or (443 if scheme == "https" else 80)
        rel_path = parsed.path or "/"
        if parsed.query:
            rel_path = f"{rel_path}?{parsed.query}"
        pool_key = (scheme, f"{host}:{port}")

        conn = None
        reused = False
        now_m = time.monotonic()
        with _BACKEND_HTTP_POOL_LOCK:
            entry = _BACKEND_HTTP_POOL.pop(pool_key, None)
            if entry and (now_m - float(entry.get("ts") or 0.0)) < _BACKEND_HTTP_POOL_IDLE_SEC:
                conn = entry.get("conn")
                reused = conn is not None
            elif entry and entry.get("conn") is not None:
                try:
                    entry["conn"].close()
                except Exception:
                    pass

        if conn is None:
            ssl_ctx = _build_backend_ssl_context(url) if scheme == "https" else None
            conn = (
                http.client.HTTPSConnection(host, port=port, timeout=timeout, context=ssl_ctx)
                if scheme == "https"
                else http.client.HTTPConnection(host, port=port, timeout=timeout)
            )
        else:
            conn.timeout = timeout

        send_hdrs = dict(cur_headers)
        send_hdrs["Connection"] = "keep-alive"
        try:
            conn.request(method, rel_path, body=data, headers=send_hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            status_code = int(resp.status)
            conn_hdr = str(resp.getheader("Connection") or "").lower()
            if "close" in conn_hdr:
                conn.close()
            else:
                with _BACKEND_HTTP_POOL_LOCK:
                    old = _BACKEND_HTTP_POOL.get(pool_key)
                    if old and old.get("conn") is not None and old.get("conn") is not conn:
                        try:
                            old["conn"].close()
                        except Exception:
                            pass
                    _BACKEND_HTTP_POOL[pool_key] = {"conn": conn, "ts": time.monotonic()}
            if 200 <= status_code < 400:
                parsed_json = json.loads(raw.decode("utf-8")) if raw else {}
                return True, parsed_json, status_code
            try:
                err_data = json.loads(raw.decode("utf-8"))
            except Exception:
                err_data = f"HTTP {status_code}"
            return False, err_data, status_code
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            if reused:
                # Reconnect once on stale keep-alive socket without consuming caller retry budget
                ssl_ctx = _build_backend_ssl_context(url) if scheme == "https" else None
                fresh_conn = (
                    http.client.HTTPSConnection(host, port=port, timeout=timeout, context=ssl_ctx)
                    if scheme == "https"
                    else http.client.HTTPConnection(host, port=port, timeout=timeout)
                )
                fresh_conn.request(method, rel_path, body=data, headers=send_hdrs)
                resp = fresh_conn.getresponse()
                raw = resp.read()
                status_code = int(resp.status)
                conn_hdr = str(resp.getheader("Connection") or "").lower()
                if "close" in conn_hdr:
                    try:
                        fresh_conn.close()
                    except Exception:
                        pass
                else:
                    with _BACKEND_HTTP_POOL_LOCK:
                        old = _BACKEND_HTTP_POOL.get(pool_key)
                        if old and old.get("conn") is not None and old.get("conn") is not fresh_conn:
                            try:
                                old["conn"].close()
                            except Exception:
                                pass
                        _BACKEND_HTTP_POOL[pool_key] = {"conn": fresh_conn, "ts": time.monotonic()}
                if 200 <= status_code < 400:
                    parsed_json = json.loads(raw.decode("utf-8")) if raw else {}
                    return True, parsed_json, status_code
                try:
                    err_data = json.loads(raw.decode("utf-8"))
                except Exception:
                    err_data = f"HTTP {status_code}"
                return False, err_data, status_code
            raise

    last_err = None
    refreshed_401 = False
    for attempt in range(retries + 1):
        try:
            if not urlopen_mocked:
                ok_p, body_p, status_p = _exec_via_keepalive_pool(req_headers)
                if status_p == 401 and auto_auth_used and not refreshed_401:
                    refreshed_401 = True
                    new_tok = _resolve_backend_bearer_token_for_url(url, force_refresh=True)
                    if new_tok:
                        req_headers["Authorization"] = f"Bearer {new_tok}"
                        ok_p, body_p, status_p = _exec_via_keepalive_pool(req_headers)
                return ok_p, body_p, status_p

            urllib_headers = dict(req_headers)
            urllib_headers["Connection"] = "close"
            req = urllib.request.Request(url, data=data, headers=urllib_headers, method=method)
            with _urlopen_with_backend_tls(req, url, timeout) as resp:
                raw = resp.read()
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
                return True, parsed, resp.status
        except urllib.error.HTTPError as he:
            if he.code == 401 and auto_auth_used and not refreshed_401:
                refreshed_401 = True
                new_tok = _resolve_backend_bearer_token_for_url(url, force_refresh=True)
                if new_tok:
                    req_headers["Authorization"] = f"Bearer {new_tok}"
                    try:
                        req2 = urllib.request.Request(url, data=data, headers=dict(req_headers, Connection="close"), method=method)
                        with _urlopen_with_backend_tls(req2, url, timeout) as resp2:
                            raw2 = resp2.read()
                            return True, (json.loads(raw2.decode("utf-8")) if raw2 else {}), resp2.status
                    except Exception:
                        pass
            try:
                err_txt = he.read().decode("utf-8")
                err_data = json.loads(err_txt)
            except Exception:
                err_data = str(he)
            return False, err_data, he.code
        except Exception as ex:
            last_err = ex
            if attempt < retries:
                time.sleep(0.15)
                continue
    return False, f"Gagal menghubungi backend ZimaOS: {last_err}", 502


_cached_bundled_backend_version = {"timestamp": 0, "version": "", "source": ""}
_remote_backend_manifest_cache = {
    "timestamp": 0.0,
    "last_attempt": 0.0,
    "version": "",
    "package_zip": "",
    "package_tar": "",
}


def _get_resource_dir_candidates():
    candidates = []
    seen = set()

    def _add_dir(path_str):
        if not path_str:
            return
        norm = os.path.abspath(path_str)
        if norm not in seen and os.path.isdir(norm):
            seen.add(norm)
            candidates.append(norm)

    base_d = config_manager.get_base_dir() if (config_manager and hasattr(config_manager, "get_base_dir")) else os.path.dirname(os.path.abspath(__file__))
    if base_d:
        _add_dir(os.path.join(base_d, "resources"))
        _add_dir(os.path.join(os.path.dirname(os.path.abspath(base_d)), "resources"))

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        _add_dir(os.path.join(exe_dir, "resources"))
        _add_dir(os.path.join(os.path.dirname(exe_dir), "resources"))
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            _add_dir(os.path.join(meipass, "resources"))

    return candidates


def _read_backend_manifest_info(res_dir):
    manifest_file = os.path.join(res_dir, "backend_manifest.json")
    if not os.path.isfile(manifest_file):
        return None
    try:
        with open(manifest_file, "r", encoding="utf-8") as f:
            mdata = json.load(f)
        if isinstance(mdata, dict):
            return mdata
    except Exception as e:
        logger_manager.log_debug(f"[_read_backend_manifest_info] Gagal membaca manifest {manifest_file}: {e}")
    return None


def _sort_backend_archives(res_dir, ext_tuple, preferred_names=()):
    try:
        names = [
            fn for fn in os.listdir(res_dir)
            if fn.startswith("MyServer-Backend") and fn.endswith(ext_tuple) and os.path.isfile(os.path.join(res_dir, fn))
        ]
    except Exception:
        return []
    preferred = []
    for p in preferred_names:
        if p and p in names and p not in preferred:
            preferred.append(p)
    others = [fn for fn in names if fn not in preferred]
    others.sort(key=lambda fn: (_parse_backend_semver(fn), fn), reverse=True)
    return [os.path.join(res_dir, fn) for fn in (preferred + others)]


def _extract_version_from_config_text(content):
    import re
    m = re.search(r'SERVER_VERSION\s*=\s*[\"\']([^\"\']+)[\"\']', content or "")
    return m.group(1).strip() if m else ""


def _extract_archive_backend_version(archive_path):
    """Membaca SERVER_VERSION dari config.py di dalam arsip .zip atau .tar.gz secara aman."""
    if not archive_path or not os.path.isfile(archive_path):
        return ""
    low = archive_path.lower()
    if low.endswith(".zip"):
        import zipfile
        try:
            with zipfile.ZipFile(archive_path, "r") as z:
                for name in z.namelist():
                    if name == "config.py" or name.endswith("/config.py") or name.endswith("\\config.py"):
                        content = z.read(name).decode("utf-8", errors="ignore")
                        v = _extract_version_from_config_text(content).lstrip("v")
                        if v:
                            return v
        except Exception as e:
            logger_manager.log_debug(f"[_extract_archive_backend_version] Gagal inspeksi ZIP {archive_path}: {e}")
    elif low.endswith((".tar.gz", ".tgz")):
        import tarfile
        try:
            with tarfile.open(archive_path, "r:gz") as t:
                for member in t.getmembers():
                    if member.isfile() and (member.name == "config.py" or member.name.endswith("/config.py")):
                        f = t.extractfile(member)
                        if f:
                            content = f.read().decode("utf-8", errors="ignore")
                            v = _extract_version_from_config_text(content).lstrip("v")
                            if v:
                                return v
        except Exception as e:
            logger_manager.log_debug(f"[_extract_archive_backend_version] Gagal inspeksi TAR {archive_path}: {e}")
    return ""


def _is_local_archive_stale_for_target(archive_path, target_ver):
    """True hanya jika arsip lokal memiliki versi valid yang lebih lama dari target_ver."""
    if not target_ver or not archive_path or not os.path.isfile(archive_path):
        return False
    pkg_ver = _extract_archive_backend_version(archive_path)
    if not pkg_ver:
        return False
    return _compare_backend_versions(target_ver, pkg_ver) > 0


_GITHUB_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_OFFICIAL_MYSERVER_REPOS = frozenset({
    "gibranibang/my-server-stable",
    "gibranibang/my-server-beta",
    "gibranibang/my-server-backend",
})


def _validate_github_repo_slug(slug_raw):
    slug = str(slug_raw or "").strip().strip("/")
    if not slug or ".." in slug or not _GITHUB_REPO_SLUG_RE.fullmatch(slug):
        return None, slug
    owner, repo = slug.split("/", 1)
    if owner in (".", "..") or repo in (".", ".."):
        return None, slug
    return slug, slug


def _resolve_desktop_update_repo_slug(cfg=None, body=None):
    """Resolve Desktop OTA repo slug based on use_beta_updates (Stable vs Beta)."""
    stable_default = (
        getattr(config_manager, "DEFAULT_DESKTOP_STABLE_REPO", "Gibranibang/My-Server-Stable")
        if config_manager
        else "Gibranibang/My-Server-Stable"
    )
    beta_default = (
        getattr(config_manager, "DEFAULT_DESKTOP_BETA_REPO", "Gibranibang/My-Server-beta")
        if config_manager
        else "Gibranibang/My-Server-beta"
    )
    use_beta = False
    if isinstance(body, dict) and ("useBetaUpdates" in body or "use_beta_updates" in body):
        use_beta = bool(body.get("useBetaUpdates") if "useBetaUpdates" in body else body.get("use_beta_updates"))
    elif isinstance(cfg, dict):
        use_beta = bool(cfg.get("use_beta_updates", False))

    raw = ""
    if isinstance(body, dict):
        raw = str(body.get("githubRepo") or body.get("github_repo") or "").strip()
    if not raw and isinstance(cfg, dict):
        raw = str(cfg.get("github_repo") or "").strip()

    cleaned = raw.strip("/")
    if not cleaned or cleaned.lower() in _OFFICIAL_MYSERVER_REPOS:
        target = beta_default if use_beta else stable_default
        return _validate_github_repo_slug(target)
    return _validate_github_repo_slug(cleaned)


def _resolve_backend_update_repo_slug(cfg=None, body=None):
    """Resolve Backend OTA repo slug (always standalone My-Server-Backend by default)."""
    backend_default = (
        getattr(config_manager, "DEFAULT_BACKEND_GITHUB_REPO", "Gibranibang/My-Server-Backend")
        if config_manager
        else "Gibranibang/My-Server-Backend"
    )
    raw = ""
    if isinstance(body, dict):
        raw = str(
            body.get("backendGithubRepo")
            or body.get("backend_github_repo")
            or body.get("githubRepo")
            or body.get("github_repo")
            or ""
        ).strip()
    if not raw and isinstance(cfg, dict):
        raw = str(cfg.get("backend_github_repo") or "").strip()
    return _validate_github_repo_slug(raw or backend_default)


def _resolve_github_repo_slug(cfg=None, body=None):
    """Backward-compatible alias for Backend OTA repo resolution."""
    return _resolve_backend_update_repo_slug(cfg=cfg, body=body)


def _fetch_remote_backend_manifest_info(cfg=None, timeout=2.5, force=False):
    """Mengambil metadata versi backend terbaru dari GitHub Release (tanpa bergantung versi app Desktop)."""
    global _remote_backend_manifest_cache
    now = time.time()
    cached_ts = float(_remote_backend_manifest_cache.get("timestamp") or 0.0)
    cached_ver = str(_remote_backend_manifest_cache.get("version") or "").strip().lstrip("v")
    positive_ttl = 10 if force else 300
    negative_cooldown = 10 if force else 60

    if cached_ver and cached_ts > 0 and (now - cached_ts < positive_ttl):
        return (
            cached_ver,
            str(_remote_backend_manifest_cache.get("package_zip") or "").strip(),
            str(_remote_backend_manifest_cache.get("package_tar") or "").strip(),
        )
    # Skip repeated network fetches when offline or right after check so polling stays responsive.
    last_attempt = float(_remote_backend_manifest_cache.get("last_attempt") or 0.0)
    if last_attempt > 0 and (now - last_attempt < negative_cooldown):
        if cached_ver and cached_ts > 0:
            return (
                cached_ver,
                str(_remote_backend_manifest_cache.get("package_zip") or "").strip(),
                str(_remote_backend_manifest_cache.get("package_tar") or "").strip(),
            )
        return "", "", ""

    _remote_backend_manifest_cache["last_attempt"] = now
    try:
        if cfg is None and config_manager and hasattr(config_manager, "load_or_create_config"):
            cfg = config_manager.load_or_create_config()
    except Exception:
        cfg = cfg or {}
    repo_slug, raw_slug = _resolve_backend_update_repo_slug(cfg)
    if not repo_slug:
        logger_manager.log_debug(f"[_fetch_remote_backend_manifest_version] Invalid github_repo slug: {raw_slug}")
        return "", "", ""
    manifest_url = f"https://github.com/{repo_slug}/releases/latest/download/backend_manifest.json"
    try:
        req = urllib.request.Request(
            manifest_url,
            headers={
                "User-Agent": f"MyServer-Core/{APP_VERSION_NUMBER}",
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "Connection": "close",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            mdata = json.loads(raw) if raw else {}
            if isinstance(mdata, dict):
                v = (mdata.get("backend_version") or mdata.get("version") or "").strip().lstrip("v")
                p_zip = os.path.basename(str(mdata.get("package_zip") or "").strip())
                p_tar = os.path.basename(str(mdata.get("package_tar") or "").strip())
                if v:
                    _remote_backend_manifest_cache["timestamp"] = now
                    _remote_backend_manifest_cache["version"] = v
                    _remote_backend_manifest_cache["package_zip"] = p_zip
                    _remote_backend_manifest_cache["package_tar"] = p_tar
                    return v, p_zip, p_tar
    except Exception as e:
        logger_manager.log_debug(f"[_fetch_remote_backend_manifest_version] Remote manifest unavailable: {e}")
    if cached_ver and cached_ts > 0:
        return (
            cached_ver,
            str(_remote_backend_manifest_cache.get("package_zip") or "").strip(),
            str(_remote_backend_manifest_cache.get("package_tar") or "").strip(),
        )
    return "", "", ""


def _fetch_remote_backend_manifest_version(cfg=None, timeout=2.5, force=False):
    v, _, _ = _fetch_remote_backend_manifest_info(cfg=cfg, timeout=timeout, force=force)
    return v


def _get_local_bundled_backend_version():
    """Membaca versi backend ZimaOS dari folder resources lokal tanpa panggilan jaringan."""
    for res_dir in _get_resource_dir_candidates():
        mdata = _read_backend_manifest_info(res_dir)
        pref_zips = ["MyServer-Backend-ZimaOS.zip"]
        pref_tars = ["MyServer-Backend-ZimaOS.tar.gz"]
        if mdata:
            v = (mdata.get("backend_version") or mdata.get("version") or "").strip().lstrip("v")
            if v:
                return v
            p_zip = os.path.basename((mdata.get("package_zip") or "").strip())
            p_tar = os.path.basename((mdata.get("package_tar") or "").strip())
            if p_zip:
                pref_zips.insert(0, p_zip)
            if p_tar:
                pref_tars.insert(0, p_tar)

        for zpath in _sort_backend_archives(res_dir, (".zip",), preferred_names=pref_zips):
            v = _extract_archive_backend_version(zpath)
            if v:
                return v

        for tpath in _sort_backend_archives(res_dir, (".tar.gz", ".tgz"), preferred_names=pref_tars):
            v = _extract_archive_backend_version(tpath)
            if v:
                return v

    return ""


_remote_manifest_bg_lock = threading.Lock()
_remote_manifest_bg_running = False


def _trigger_async_remote_manifest_refresh(cfg=None):
    """Menyegarkan manifest versi backend GitHub di latar belakang tanpa memblokir request UI."""
    global _remote_manifest_bg_running
    if getattr(urllib.request.urlopen, "__module__", "urllib.request") != "urllib.request":
        return
    now = time.time()
    last_attempt = float(_remote_backend_manifest_cache.get("last_attempt") or 0.0)
    cached_ts = float(_remote_backend_manifest_cache.get("timestamp") or 0.0)
    if cached_ts > 0 and (now - cached_ts) < 300.0:
        return
    if last_attempt > 0 and (now - last_attempt) < 60.0:
        return
    with _remote_manifest_bg_lock:
        if _remote_manifest_bg_running:
            return
        _remote_manifest_bg_running = True

    def _bg():
        global _remote_manifest_bg_running
        try:
            _get_bundled_backend_version(cfg=cfg, allow_remote=True, force_remote=False)
        except Exception:
            pass
        finally:
            with _remote_manifest_bg_lock:
                _remote_manifest_bg_running = False

    threading.Thread(target=_bg, daemon=True, name="backend-manifest-refresh").start()


def _get_bundled_backend_version(cfg=None, allow_remote=True, force_remote=False):
    """
    Menemukan versi target backend ZimaOS dengan menggabungkan bundel lokal
    dan rilis GitHub terbaru (mengembalikan semver tertinggi agar update
    Backend tetap terdeteksi tanpa perlu update MyServer Desktop).
    """
    global _cached_bundled_backend_version
    now = time.time()
    cached_ver = _cached_bundled_backend_version.get("version", "")
    cached_src = _cached_bundled_backend_version.get("source", "")
    cache_ttl = 300 if cached_src == "remote" else 30
    if (
        not force_remote
        and cached_ver
        and (now - _cached_bundled_backend_version["timestamp"] < cache_ttl)
    ):
        if not allow_remote:
            return cached_ver
        last_att = float(_remote_backend_manifest_cache.get("last_attempt") or 0.0)
        if cached_src == "remote" or (last_att > 0 and (now - last_att < 60.0)) or (
            _fetch_remote_backend_manifest_version(cfg=cfg) == "" and cached_src == "local"
        ):
            return cached_ver

    local_ver = _get_local_bundled_backend_version()

    if allow_remote:
        remote_ver = _fetch_remote_backend_manifest_version(cfg=cfg, force=force_remote)
        if remote_ver and (not local_ver or _compare_backend_versions(remote_ver, local_ver) > 0):
            _cached_bundled_backend_version = {"timestamp": now, "version": remote_ver, "source": "remote"}
            return remote_ver
    elif cached_src == "remote" and cached_ver:
        if not local_ver or _compare_backend_versions(cached_ver, local_ver) >= 0:
            return cached_ver

    if local_ver:
        _cached_bundled_backend_version = {"timestamp": now, "version": local_ver, "source": "local"}
        return local_ver

    if cached_ver and (allow_remote or cached_src != "remote"):
        return cached_ver
    return ""


def _open_happy_eyeballs_socket(host: str, port: int, timeout: float = 15.0) -> socket.socket:
    """Connect TCP socket using RFC 8305-style staggered IPv4-first Happy Eyeballs to avoid IPv6 stalls."""
    infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    v4 = [ai for ai in infos if ai[0] == socket.AF_INET]
    v6 = [ai for ai in infos if ai[0] == socket.AF_INET6]
    ordered = []
    for i in range(max(len(v4), len(v6))):
        if i < len(v4):
            ordered.append(v4[i])
        if i < len(v6):
            ordered.append(v6[i])
    if not ordered:
        raise OSError(f"Tidak dapat meresolve host {host}:{port}")
    if len(ordered) == 1:
        af, stype, proto, _, sa = ordered[0]
        sock = socket.socket(af, stype, proto)
        sock.settimeout(timeout)
        try:
            sock.connect(sa)
            return sock
        except Exception:
            sock.close()
            raise

    sel = selectors.DefaultSelector()
    pending = []
    idx = 0
    stagger_s = 0.18
    deadline = time.monotonic() + max(float(timeout), 3.0)
    next_launch = 0.0
    last_err = None

    def _start_candidate(ai):
        af, stype, proto, _, sa = ai
        s = socket.socket(af, stype, proto)
        s.setblocking(False)
        err = s.connect_ex(sa)
        if err == 0:
            return s, True
        pending.append(s)
        sel.register(s, selectors.EVENT_WRITE, data=sa)
        return s, False

    try:
        while idx < len(ordered) or pending:
            now = time.monotonic()
            if now >= deadline:
                break
            if idx < len(ordered) and now >= next_launch:
                cand_ai = ordered[idx]
                idx += 1
                next_launch = now + stagger_s
                try:
                    s, immediate = _start_candidate(cand_ai)
                    if immediate:
                        for p in list(pending):
                            if p is not s:
                                try:
                                    sel.unregister(p)
                                except Exception:
                                    pass
                                p.close()
                        s.settimeout(timeout)
                        return s
                except OSError as exc:
                    last_err = exc
                    continue

            wait_until = deadline
            if idx < len(ordered):
                wait_until = min(wait_until, next_launch)
            events = sel.select(timeout=max(0.02, wait_until - time.monotonic()))
            for key, _ in events:
                s = key.fileobj
                sel.unregister(s)
                if s in pending:
                    pending.remove(s)
                so_err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if so_err == 0:
                    for p in pending:
                        try:
                            sel.unregister(p)
                        except Exception:
                            pass
                        p.close()
                    pending.clear()
                    s.settimeout(timeout)
                    return s
                last_err = OSError(so_err, os.strerror(so_err))
                s.close()
    finally:
        for p in pending:
            try:
                sel.unregister(p)
            except Exception:
                pass
            try:
                p.close()
            except Exception:
                pass
        sel.close()

    raise OSError(f"Gagal terhubung ke {host}:{port}: {last_err or 'connection timeout'}")


class _HappyEyeballsHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection using fast Happy-Eyeballs TCP connect while keeping full TLS verification."""

    def connect(self):
        sock = _open_happy_eyeballs_socket(self.host, self.port, timeout=self.timeout or 15.0)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _HappyEyeballsHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HappyEyeballsHTTPSConnection, req)


def _download_stream_bounded(url, dest_path, headers=None, socket_timeout=25.0, total_timeout=35.0, max_bytes=None, url_validator=None):
    """Download URL to dest_path enforcing both per-read socket timeout and total wall-clock deadline."""
    if url_validator is not None:
        url = url_validator(url, is_redirect=False)
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    deadline = time.monotonic() + max(float(total_timeout), float(socket_timeout), 1.0)
    downloaded = 0
    try:
        if url_validator is not None:
            opener = urllib.request.build_opener(_ValidatedRedirectHandler(url_validator))
            stream_ctx = opener.open(req, timeout=socket_timeout)
        else:
            stream_ctx = urllib.request.urlopen(req, timeout=socket_timeout)
        with stream_ctx as resp, open(dest_path, "wb") as out_f:
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Unduhan melebihi batas waktu total ({int(total_timeout)}s)")
                chunk = resp.read(262144)
                if not chunk:
                    break
                downloaded += len(chunk)
                if max_bytes is not None and downloaded > max_bytes:
                    raise ValueError(f"Ukuran arsip GitHub melebihi batas {max_bytes} bytes")
                out_f.write(chunk)
        return downloaded
    except Exception:
        if dest_path and os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except Exception:
                pass
        raise


def _build_update_opener(url_validator=None):
    handlers = []
    if url_validator is not None:
        handlers.append(_ValidatedRedirectHandler(url_validator))
    if not urllib.request.getproxies():
        handlers.append(_HappyEyeballsHTTPSHandler())
    return urllib.request.build_opener(*handlers)


def _parse_total_size_from_headers(hdrs) -> int:
    cr = str((hdrs or {}).get("Content-Range") or "").strip()
    if "/" in cr:
        tail = cr.rsplit("/", 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    cl = str((hdrs or {}).get("Content-Length") or "").strip()
    if cl.isdigit():
        return int(cl)
    return 0


def _probe_official_update_url(url: str, url_validator=None, headers=None, timeout: float = 15.0) -> Tuple[str, int, bool]:
    """Validate URL + redirects once and inspect final CDN URL, byte size, and Range support."""
    base_hdrs = {"User-Agent": f"MyServer-Updater/{APP_VERSION_NUMBER}"}
    if headers:
        base_hdrs.update(headers)
    opener = _build_update_opener(url_validator=url_validator)
    probe_hdrs = dict(base_hdrs)
    probe_hdrs["Range"] = "bytes=0-0"
    req = urllib.request.Request(url, headers=probe_hdrs, method="GET")
    with opener.open(req, timeout=timeout) as resp:
        final_url = resp.geturl() or url
        if url_validator is not None and final_url != url:
            final_url = url_validator(final_url, is_redirect=True)
        status = getattr(resp, "status", 200)
        accept_ranges = status == 206 or "bytes" in str(resp.headers.get("Accept-Ranges") or "").lower()
        total_bytes = _parse_total_size_from_headers(resp.headers)
        try:
            resp.read(16)
        except Exception:
            pass
        return final_url, total_bytes, accept_ranges


def _fetch_update_expected_sha256(initial_url: str, allowed_repo: str = "") -> Optional[str]:
    """Optionally fetch SHA256SUMS.txt next to the release asset on GitHub; non-fatal if absent."""
    try:
        parsed = urllib.parse.urlsplit(str(initial_url or "").strip())
        if (parsed.hostname or "").lower() != "github.com":
            return None
        parts = [p for p in (parsed.path or "").split("/") if p]
        if len(parts) < 6 or parts[2].lower() != "releases" or parts[3].lower() != "download":
            return None
        asset_name = urllib.parse.unquote(parts[-1])
        sums_url = f"https://github.com/{parts[0]}/{parts[1]}/releases/download/{parts[4]}/SHA256SUMS.txt"
        validator = lambda u, is_redirect=False: validate_official_update_download_url(
            u, allowed_repo=allowed_repo, is_redirect=True
        )
        opener = _build_update_opener(url_validator=validator)
        req = urllib.request.Request(sums_url, headers={"User-Agent": f"MyServer-Updater/{APP_VERSION_NUMBER}"})
        with opener.open(req, timeout=5.0) as resp:
            raw = resp.read(262144).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            tokens = line.split()
            if len(tokens) >= 2 and len(tokens[0]) == 64 and tokens[1].lstrip("*") == asset_name:
                digest = tokens[0].lower()
                if all(c in "0123456789abcdef" for c in digest):
                    return digest
    except Exception:
        return None
    return None


def _verify_downloaded_update_file(file_path: str, is_zip: bool, expected_sha256: Optional[str] = None) -> None:
    size = os.path.getsize(file_path)
    if size < 1024:
        raise ValueError(f"Berkas unduhan pembaruan tidak lengkap ({size} bytes)")
    with open(file_path, "rb") as fh:
        magic = fh.read(2)
        expected_magic = b"PK" if is_zip else b"MZ"
        if magic != expected_magic:
            raise ValueError("Berkas unduhan tidak valid (bukan format arsip/installer Windows yang sah)")
        if expected_sha256:
            fh.seek(0)
            h = hashlib.sha256()
            while True:
                buf = fh.read(524288)
                if not buf:
                    break
                h.update(buf)
            actual = h.hexdigest().lower()
            if actual != expected_sha256.lower():
                raise ValueError("Verifikasi checksum SHA-256 pembaruan gagal (berkas korup)")


def _download_update_resilient(
    url: str,
    dest_path: str,
    allowed_repo: str = "",
    headers=None,
    socket_timeout: float = 30.0,
    idle_timeout: float = 75.0,
    total_timeout: float = 900.0,
    max_bytes: int = 512 * 1024 * 1024,
    url_validator=None,
    progress_cb=None,
    cancel_event=None,
) -> int:
    """Fast Happy-Eyeballs + parallel HTTP Range + retry/resume downloader for Desktop updates."""
    if getattr(_download_stream_bounded, "__module__", __name__) != __name__:
        return _download_stream_bounded(
            url,
            dest_path,
            headers=headers,
            socket_timeout=socket_timeout,
            total_timeout=total_timeout,
            max_bytes=max_bytes,
            url_validator=url_validator,
        )

    validator = url_validator or (
        lambda u, is_redirect=False: validate_official_update_download_url(
            u, allowed_repo=allowed_repo, is_redirect=is_redirect
        )
    )
    clean_url = validator(url, is_redirect=False)
    is_zip = urllib.parse.urlsplit(clean_url).path.lower().endswith(".zip")
    part_path = f"{dest_path}.part"
    if os.path.exists(part_path):
        try:
            os.remove(part_path)
        except Exception:
            pass

    start_mono = time.monotonic()
    deadline = start_mono + max(float(total_timeout), 60.0)
    last_activity = [start_mono]
    bytes_done_ref = [0]
    progress_lock = threading.Lock()
    expected_sha256 = None

    def _check_abort():
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Unduhan dibatalkan oleh pengguna.")
        now = time.monotonic()
        if now > deadline:
            raise TimeoutError(f"Unduhan melebihi batas waktu maksimal ({int(total_timeout)}s).")
        if (now - last_activity[0]) > idle_timeout:
            raise TimeoutError("Koneksi unduhan terhenti tanpa data masuk terlalu lama.")

    def _emit_progress(total_len: int, force: bool = False):
        if not callable(progress_cb):
            return
        with progress_lock:
            done_b = bytes_done_ref[0]
            elapsed = max(0.05, time.monotonic() - start_mono)
        speed_bps = done_b / elapsed
        progress_cb(done_b, total_len, speed_bps, force)

    try:
        final_url, total_bytes, accept_ranges = _probe_official_update_url(
            clean_url, url_validator=validator, headers=headers, timeout=15.0
        )
        if total_bytes > max_bytes:
            raise ValueError(f"Ukuran pembaruan melebihi batas {max_bytes} bytes")
        if callable(progress_cb) and total_bytes > 0:
            _emit_progress(total_bytes, force=True)

        # Fetch optional SHA256SUMS.txt asynchronously/fast while ready
        sha_future_box = [None]
        def _bg_sha():
            sha_future_box[0] = _fetch_update_expected_sha256(clean_url, allowed_repo=allowed_repo)
        sha_t = threading.Thread(target=_bg_sha, daemon=True)
        sha_t.start()

        use_parallel = (
            accept_ranges
            and total_bytes >= 1_048_576
            and not urllib.request.getproxies()
        )

        if use_parallel:
            # Pre-allocate sparse/zero file cleanly so all 4 Range workers write independent offsets
            with open(part_path, "wb") as init_f:
                init_f.truncate(total_bytes)

            part_span = 2 * 1024 * 1024  # 2 MB parts
            ranges = []
            offset = 0
            while offset < total_bytes:
                end_pos = min(total_bytes - 1, offset + part_span - 1)
                ranges.append((offset, end_pos))
                offset = end_pos + 1

            parsed_cdn = urllib.parse.urlsplit(final_url)
            cdn_host = parsed_cdn.hostname or ""
            cdn_port = parsed_cdn.port or 443
            cdn_path = parsed_cdn.path + (f"?{parsed_cdn.query}" if parsed_cdn.query else "")
            if not parsed_cdn.scheme == "https" or not cdn_host:
                raise ValueError("URL CDN pengalihan tidak valid")

            range_queue = list(ranges)
            q_lock = threading.Lock()
            worker_count = min(4, len(ranges))
            tls_ctx = ssl.create_default_context()
            req_ua = str((headers or {}).get("User-Agent") or f"MyServer-Updater/{APP_VERSION_NUMBER}")

            def _worker():
                conn = None
                last_emit_ts = 0.0
                try:
                    with open(part_path, "r+b") as out_f:
                        while True:
                            _check_abort()
                            with q_lock:
                                if not range_queue:
                                    return
                                start_b, end_b = range_queue.pop(0)
                            cur_pos = start_b
                            attempt = 0
                            while cur_pos <= end_b:
                                _check_abort()
                                try:
                                    if conn is None:
                                        conn = _HappyEyeballsHTTPSConnection(
                                            cdn_host, cdn_port, timeout=socket_timeout, context=tls_ctx
                                        )
                                    req_hdrs = {
                                        "User-Agent": req_ua,
                                        "Range": f"bytes={cur_pos}-{end_b}",
                                        "Connection": "keep-alive",
                                    }
                                    conn.request("GET", cdn_path, headers=req_hdrs)
                                    resp = conn.getresponse()
                                    if resp.status != 206:
                                        raise ValueError(f"CDN gagal memberi 206 Partial Content (HTTP {resp.status})")
                                    remaining = (end_b - cur_pos) + 1
                                    out_f.seek(cur_pos)
                                    while remaining > 0:
                                        _check_abort()
                                        blk = resp.read(min(262144, remaining))
                                        if not blk:
                                            raise EOFError("Stream Range terputus sebelum selesai")
                                        out_f.write(blk)
                                        blk_len = len(blk)
                                        cur_pos += blk_len
                                        remaining -= blk_len
                                        now_m = time.monotonic()
                                        with progress_lock:
                                            bytes_done_ref[0] += blk_len
                                            if bytes_done_ref[0] > max_bytes:
                                                raise ValueError(f"Ukuran arsip melebihi batas {max_bytes} bytes")
                                            last_activity[0] = now_m
                                        if now_m - last_emit_ts >= 0.25:
                                            last_emit_ts = now_m
                                            _emit_progress(total_bytes, False)
                                except Exception:
                                    try:
                                        if conn is not None:
                                            conn.close()
                                    except Exception:
                                        pass
                                    conn = None
                                    attempt += 1
                                    if attempt > 4:
                                        raise
                                    time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass

            with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
                futs = [pool.submit(_worker) for _ in range(worker_count)]
                for fut in concurrent.futures.as_completed(futs):
                    fut.result()
        else:
            # Sequential fallback with automatic Range resume on transient drops
            opener = _build_update_opener(url_validator=validator)
            downloaded = 0
            attempt = 0
            mode = "wb"
            while True:
                _check_abort()
                req_hdrs = {"User-Agent": f"MyServer-Updater/{APP_VERSION_NUMBER}"}
                if downloaded > 0 and accept_ranges:
                    req_hdrs["Range"] = f"bytes={downloaded}-"
                try:
                    req = urllib.request.Request(final_url, headers=req_hdrs, method="GET")
                    with opener.open(req, timeout=socket_timeout) as resp:
                        st = getattr(resp, "status", 200)
                        if downloaded > 0 and st != 206:
                            downloaded = 0
                            mode = "wb"
                        with open(part_path, mode) as out_f:
                            while True:
                                _check_abort()
                                blk = resp.read(262144)
                                if not blk:
                                    break
                                out_f.write(blk)
                                blk_len = len(blk)
                                downloaded += blk_len
                                if downloaded > max_bytes:
                                    raise ValueError(f"Ukuran arsip melebihi batas {max_bytes} bytes")
                                with progress_lock:
                                    bytes_done_ref[0] = downloaded
                                    last_activity[0] = time.monotonic()
                                _emit_progress(total_bytes, False)
                    if total_bytes > 0 and downloaded < total_bytes:
                        raise EOFError(f"Unduhan terputus di {downloaded}/{total_bytes} bytes")
                    break
                except Exception:
                    attempt += 1
                    if attempt > 4 or not accept_ranges:
                        if downloaded > 0 and attempt <= 2 and not accept_ranges:
                            downloaded = 0
                            mode = "wb"
                            time.sleep(0.8)
                            continue
                        raise
                    mode = "ab"
                    time.sleep(min(4.0, 0.6 * (2 ** (attempt - 1))))

        sha_t.join(timeout=2.0)
        expected_sha256 = sha_future_box[0]
        _verify_downloaded_update_file(part_path, is_zip=is_zip, expected_sha256=expected_sha256)
        _emit_progress(total_bytes or os.path.getsize(part_path), True)
        os.replace(part_path, dest_path)
        return os.path.getsize(dest_path)
    except Exception:
        for p in (part_path, dest_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        raise


def _exec_ssh_command_bounded(ssh_client, cmd, timeout=30.0, stdin_data=None):
    """
    Execute an SSH command with active stdout/stderr draining and a hard wall-clock deadline.
    Avoids Paramiko's unbounded recv_exit_status() wait and channel window-full deadlocks.
    """
    stdin, stdout, stderr = ssh_client.exec_command(cmd, timeout=timeout)
    if stdin_data is not None and stdin is not None:
        try:
            if callable(getattr(stdin, "write", None)):
                stdin.write(stdin_data)
            if callable(getattr(stdin, "flush", None)):
                stdin.flush()
            in_chan = getattr(stdin, "channel", None)
            if in_chan is not None and callable(getattr(in_chan, "shutdown_write", None)):
                in_chan.shutdown_write()
        except Exception:
            pass
    chan = getattr(stdout, "channel", None)
    if chan is None:
        out_raw = stdout.read() if hasattr(stdout, "read") else b""
        err_raw = stderr.read() if hasattr(stderr, "read") else b""
        return 0, out_raw, err_raw

    set_to = getattr(chan, "settimeout", None)
    if callable(set_to):
        try:
            set_to(timeout)
        except Exception:
            pass

    ready_fn = getattr(chan, "exit_status_ready", None)
    if not callable(ready_fn):
        exit_code = chan.recv_exit_status()
        out_raw = stdout.read() if hasattr(stdout, "read") else b""
        err_raw = stderr.read() if hasattr(stderr, "read") else b""
        return exit_code, out_raw, err_raw

    deadline = time.monotonic() + max(float(timeout), 1.0)
    out_chunks = []
    err_chunks = []

    def _drain():
        while callable(getattr(chan, "recv_ready", None)) and chan.recv_ready():
            chunk = chan.recv(65536)
            if not chunk:
                break
            out_chunks.append(chunk)
        while callable(getattr(chan, "recv_stderr_ready", None)) and chan.recv_stderr_ready():
            chunk = chan.recv_stderr(65536)
            if not chunk:
                break
            err_chunks.append(chunk)

    while not ready_fn():
        _drain()
        if time.monotonic() > deadline:
            close_fn = getattr(chan, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
            raise TimeoutError(f"Perintah SSH melebihi batas waktu ({int(timeout)}s)")
        time.sleep(0.1)

    _drain()
    exit_code = chan.recv_exit_status()
    _drain()
    return exit_code, b"".join(out_chunks), b"".join(err_chunks)


def _download_remote_backend_archive(repo_slug, asset_name, suffix, expected_ver="", timeout=25.0):
    """Mengunduh paket rilis Backend terbaru (.zip/.tar.gz) dari GitHub Releases ke file sementara."""
    if not repo_slug:
        return None
    import tempfile

    default_name = "MyServer-Backend-ZimaOS.zip" if suffix == ".zip" else "MyServer-Backend-ZimaOS.tar.gz"
    safe_asset = os.path.basename(str(asset_name or "").strip()) or default_name
    dl_url = f"https://github.com/{repo_slug}/releases/latest/download/{safe_asset}"
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="myserver_backend_dl_", suffix=suffix)
        os.close(fd)
        downloaded = _download_stream_bounded(
            dl_url,
            tmp_path,
            headers={
                "User-Agent": f"MyServer-Core/{APP_VERSION_NUMBER}",
                "Cache-Control": "no-cache",
                "Connection": "close",
            },
            socket_timeout=timeout,
            total_timeout=max(float(timeout) + 15.0, 40.0),
            max_bytes=64 * 1024 * 1024,
        )
        if downloaded < 512:
            raise ValueError(f"Ukuran arsip GitHub terlalu kecil ({downloaded} bytes)")
        pkg_ver = _extract_archive_backend_version(tmp_path)
        if expected_ver and pkg_ver and _compare_backend_versions(pkg_ver, expected_ver) < 0:
            raise ValueError(f"Versi arsip GitHub ({pkg_ver}) lebih rendah dari manifest ({expected_ver})")
        return tmp_path
    except Exception as e:
        logger_manager.log_warning(f"[_download_remote_backend_archive] Gagal unduh {safe_asset} dari GitHub: {e}")
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        return None


def _get_bundled_backend_packages():
    """
    Menemukan path berkas paket ZIP dan TAR.GZ di kandidat folder resources secara dinamis dan portabel.
    """
    zip_pkg = None
    tar_pkg = None

    for res_dir in _get_resource_dir_candidates():
        mdata = _read_backend_manifest_info(res_dir)
        pref_zips = ["MyServer-Backend-ZimaOS.zip"]
        pref_tars = ["MyServer-Backend-ZimaOS.tar.gz"]
        if mdata:
            p_zip = os.path.basename((mdata.get("package_zip") or "").strip())
            p_tar = os.path.basename((mdata.get("package_tar") or "").strip())
            if p_zip:
                pref_zips.insert(0, p_zip)
            if p_tar:
                pref_tars.insert(0, p_tar)

        if not zip_pkg:
            zips = _sort_backend_archives(res_dir, (".zip",), preferred_names=pref_zips)
            if zips:
                zip_pkg = zips[0]
        if not tar_pkg:
            tars = _sort_backend_archives(res_dir, (".tar.gz", ".tgz"), preferred_names=pref_tars)
            if tars:
                tar_pkg = tars[0]
        if zip_pkg and tar_pkg:
            break

    return zip_pkg, tar_pkg


_cached_backend_info = {
    "timestamp": 0,
    "server_id": "",
    "data": {"online": False, "version": "", "latestVersion": "", "url": ""}
}


def _get_backend_health_info(cfg=None, force=False, target_server_id=None, allow_remote=True, active_url="", rem_info=None):
    """Mengecek status kesehatan dan versi backend ZimaOS (port 8080) dengan multi-candidate failover."""
    now = time.time()
    if cfg is None:
        cfg = config_manager.load_or_create_config() if config_manager else {}

    srv = _select_target_server(cfg, target_server_id=target_server_id)
    srv_id = (srv.get("id") or "default") if isinstance(srv, dict) else ""

    with _cached_backend_info_lock:
        if (
            not force
            and _cached_backend_info.get("server_id") == srv_id
            and _cached_backend_info.get("data", {}).get("online")
            and (now - _cached_backend_info["timestamp"] < 5)
        ):
            return dict(_cached_backend_info["data"])

    target_ver = _get_bundled_backend_version(cfg=cfg, allow_remote=allow_remote, force_remote=False)
    if not allow_remote:
        _trigger_async_remote_manifest_refresh(cfg)
    candidates = _get_backend_url_candidates(
        cfg,
        target_server_id=target_server_id,
        srv=srv,
        primary_url=active_url,
        rem_info=rem_info,
    )
    probe_list = []
    with _backend_url_cache_lock:
        cached_entry = _backend_url_cache.get(srv_id) if srv_id else None
    if cached_entry and now < cached_entry[1] and cached_entry[0]:
        probe_list.append(cached_entry[0])
    for c_url in candidates:
        if c_url not in probe_list:
            probe_list.append(c_url)

    info = {
        "online": False,
        "version": "",
        "latestVersion": target_ver,
        "url": probe_list[0] if probe_list else ""
    }

    for idx, cand_url in enumerate(probe_list):
        req_timeout = (1.5 if force else 1.1) if idx == 0 else 0.9
        req_retries = 1 if idx == 0 else 0
        ok, data, _ = _backend_http_request(
            f"{cand_url}/health",
            method="GET",
            timeout=req_timeout,
            retries=req_retries,
        )
        if ok and isinstance(data, dict) and data.get("status") == "ok":
            info["online"] = True
            info["version"] = (data.get("version") or "").strip()
            info["url"] = cand_url
            if srv_id:
                with _backend_url_cache_lock:
                    _backend_url_cache[srv_id] = (cand_url, now + 25.0)
            break

    if info["online"]:
        with _cached_backend_info_lock:
            _cached_backend_info["timestamp"] = now
            _cached_backend_info["server_id"] = srv_id
            _cached_backend_info["data"] = dict(info)
    else:
        if srv_id:
            with _backend_url_cache_lock:
                _backend_url_cache.pop(srv_id, None)
        with _cached_backend_info_lock:
            _cached_backend_info["timestamp"] = 0
            _cached_backend_info["server_id"] = srv_id
            _cached_backend_info["data"] = dict(info)

    return dict(info)


def _resolve_ssh_admin_credentials(srv):
    """Mengambil kredensial admin (prioritas profil Admin) untuk sesi SSH & verifikasi OTA."""
    creds = config_manager.get_server_credentials(srv, "Admin") if config_manager else {}
    user = (creds.get("username") or "").strip()
    pwd = (creds.get("password") or "").strip()
    if not user or not pwd:
        active_p = srv.get("active_profile", "")
        creds = config_manager.get_server_credentials(srv, active_p) if config_manager else {}
        user = (creds.get("username") or "").strip()
        pwd = (creds.get("password") or "").strip()
    if not user:
        user = srv.get("default_user") or srv.get("username") or "admin"
    return user, pwd


def _set_backend_health_cache(srv_id, online, version, latest_version, url):
    """Memperbarui cache status kesehatan & rute URL backend secara konsisten."""
    now_ts = time.time() if online else 0
    with _backend_url_cache_lock:
        if online and url:
            _backend_url_cache[srv_id] = (url, now_ts + 25.0)
        else:
            _backend_url_cache.pop(srv_id, None)
    with _cached_backend_info_lock:
        _cached_backend_info["timestamp"] = now_ts
        _cached_backend_info["server_id"] = srv_id
        _cached_backend_info["data"] = {
            "online": bool(online),
            "version": version,
            "latestVersion": latest_version,
            "url": url,
        }
        return dict(_cached_backend_info["data"])


_BACKEND_DEPLOY_GUARD = threading.Lock()
_ACTIVE_BACKEND_DEPLOYS = set()


def _mask_secret(text, secret):
    txt = str(text) if text is not None else ""
    if secret and secret in txt:
        return txt.replace(secret, "***")
    return txt


def handle_remote_backend_action(body):
    """
    Eksekusi 1-Klik Fresh Install atau Update OTA Backend ZimaOS via SSH & GitHub Release.
    Mendukung mode source ('auto', 'github', 'bundle'), override SSH opsional,
    lock konkurensi per server, dan deteksi authFailed terstruktur.
    """
    import shlex

    body = body if isinstance(body, dict) else {}
    pwd = ""
    srv_id = None
    lock_acquired = False
    temp_downloads = []

    try:
        action = (body.get("action") or "update").strip().lower()
        source = (body.get("source") or "auto").strip().lower()
        if source not in ("auto", "github", "bundle"):
            return {
                "success": False,
                "status": "error",
                "validationError": True,
                "stage": "validation",
                "message": f"Sumber instalasi backend tidak valid: {source}",
            }

        raw_ssh_port = body.get("sshPort") if body.get("sshPort") is not None else body.get("ssh_port")
        if raw_ssh_port is None or str(raw_ssh_port).strip() == "":
            ssh_port = 22
        elif isinstance(raw_ssh_port, bool):
            return {
                "success": False,
                "status": "error",
                "validationError": True,
                "stage": "validation",
                "message": "Port SSH tidak valid (harus 1-65535).",
            }
        else:
            try:
                ssh_port = int(str(raw_ssh_port).strip())
            except (TypeError, ValueError):
                ssh_port = 0
            if ssh_port < 1 or ssh_port > 65535:
                return {
                    "success": False,
                    "status": "error",
                    "validationError": True,
                    "stage": "validation",
                    "message": "Port SSH tidak valid (harus 1-65535).",
                }

        req_server_id = (body.get("serverId") or body.get("server_id") or "").strip()
        cfg = config_manager.load_or_create_config() if config_manager else {}

        repo_slug, raw_repo_slug = _resolve_backend_update_repo_slug(cfg, body)
        if source == "github" and not repo_slug:
            return {
                "success": False,
                "status": "error",
                "validationError": True,
                "stage": "validation",
                "message": f"Format github_repo tidak valid (harus owner/repo): {raw_repo_slug}",
            }

        srv = _select_target_server(cfg, target_server_id=req_server_id)
        if not srv:
            return {"success": False, "status": "error", "message": "Server target tidak ditemukan."}

        srv_id = srv.get("id") or "default"

        with _BACKEND_DEPLOY_GUARD:
            if srv_id in _ACTIVE_BACKEND_DEPLOYS:
                return {
                    "success": False,
                    "status": "error",
                    "busy": True,
                    "stage": "locked",
                    "message": "Proses instalasi/pembaruan backend untuk server ini sedang berlangsung.",
                }
            _ACTIVE_BACKEND_DEPLOYS.add(srv_id)
            lock_acquired = True

        ota_applied = False
        ota_backend_state = None

        def _with_ota_state(res_payload):
            if ota_applied and isinstance(res_payload, dict) and not res_payload.get("success"):
                res_payload["otaApplied"] = True
                res_payload["rebuildPendingSshAuth"] = True
                if ota_backend_state and "backend" not in res_payload:
                    res_payload["backend"] = ota_backend_state
                if res_payload.get("authFailed"):
                    msg = (
                        "HTTP OTA sudah diterapkan pada backend, namun rebuild container via SSH "
                        "memerlukan autentikasi SSH."
                    )
                else:
                    orig_msg = (res_payload.get("message") or res_payload.get("error") or "").strip()
                    msg = (
                        "HTTP OTA sudah diterapkan pada backend, namun rebuild container via SSH "
                        f"gagal/memerlukan autentikasi SSH ({orig_msg})."
                        if orig_msg
                        else "HTTP OTA sudah diterapkan pada backend, namun rebuild container via SSH memerlukan autentikasi SSH."
                    )
                res_payload["message"] = msg
                res_payload["error"] = msg
            return res_payload

        target_ver = _get_bundled_backend_version(
            cfg=cfg,
            allow_remote=(source != "bundle"),
            force_remote=(source != "bundle"),
        )
        local_zip, local_bundle = _get_bundled_backend_packages()

        if source == "bundle":
            has_bundle = bool(local_bundle and os.path.exists(local_bundle))
            has_ota_zip = bool(action == "update" and local_zip and os.path.exists(local_zip))
            if not has_bundle and not has_ota_zip:
                return {
                    "success": False,
                    "status": "error",
                    "validationError": True,
                    "stage": "validation",
                    "message": "Paket bundle backend lokal tidak ditemukan di perangkat.",
                }

        ota_zip = local_zip
        ssh_bundle = local_bundle
        stale_local_zip = False
        stale_local_bundle = False
        if source == "auto" and target_ver:
            local_zip_exists = bool(local_zip and os.path.exists(local_zip))
            local_bundle_exists = bool(local_bundle and os.path.exists(local_bundle))
            stale_local_zip = local_zip_exists and _is_local_archive_stale_for_target(local_zip, target_ver)
            stale_local_bundle = local_bundle_exists and _is_local_archive_stale_for_target(local_bundle, target_ver)
            if action == "update" and repo_slug and (stale_local_zip or not local_zip_exists):
                remote_v, pkg_zip_name, _ = _fetch_remote_backend_manifest_info(cfg=cfg, force=False)
                if stale_local_zip or (remote_v and _compare_backend_versions(remote_v, target_ver) == 0):
                    logger_manager.log_info(
                        f"[handle_remote_backend_action] Mengunduh paket HTTP OTA Backend v{target_ver} dari GitHub..."
                    )
                    dl_zip = _download_remote_backend_archive(
                        repo_slug,
                        pkg_zip_name or "MyServer-Backend-ZimaOS.zip",
                        ".zip",
                        expected_ver=target_ver,
                    )
                    if dl_zip:
                        temp_downloads.append(dl_zip)
                        ota_zip = dl_zip
                    elif stale_local_zip:
                        # Jangan kirim arsip lokal lama saat versi rilis GitHub sudah lebih baru
                        ota_zip = None

        # Jalur Cepat 1: HTTP OTA langsung jika backend server saat ini sudah online (kecuali source="github")
        if source != "github" and action == "update" and ota_zip and os.path.exists(ota_zip):
            candidates = _get_backend_url_candidates(cfg, target_server_id=srv.get("id"), srv=srv)
            target_backend_url = _get_active_server_backend_url(cfg, target_server_id=srv.get("id"))
        else:
            candidates = []
            target_backend_url = ""

        if source != "github" and action == "update" and candidates and ota_zip and os.path.exists(ota_zip):
            ota_urls = []
            if target_backend_url:
                ota_urls.append(target_backend_url)
            for cu in candidates:
                if cu not in ota_urls:
                    ota_urls.append(cu)
            ota_secret_masks = []
            try:
                logger_manager.log_info(f"[handle_remote_backend_action] Mencoba pembaruan cepat HTTP OTA ke {ota_urls[0]}/api/v1/system/update (paket: {ota_zip})...")
                boundary = f"----WebKitFormBoundary{int(time.time()*1000)}"
                with open(ota_zip, "rb") as zf:
                    zip_bytes = zf.read()

                smb_cfg = (
                    config_manager.get_server_smb_source_config(srv)
                    if (config_manager and hasattr(config_manager, "get_server_smb_source_config"))
                    else {}
                )
                smb_role = str(smb_cfg.get("role") or "").strip().lower()
                smb_is_admin = smb_role in ("admin", "root")
                smb_token = str(smb_cfg.get("access_token") or "").strip() if smb_is_admin else ""
                smb_user = str(smb_cfg.get("username") or "").strip() if smb_is_admin else ""
                smb_pwd = str(smb_cfg.get("password") or "") if smb_is_admin else ""

                zima_user, zima_pwd = _resolve_ssh_admin_credentials(srv)
                zimaos_token = ""
                try:
                    with _active_metrics_client_lock:
                        mc = _active_metrics_client
                    if mc is None and cfg and (cfg.get("active_server_id") == srv_id or not srv_id):
                        au, _ = get_active_resolved_route(cfg)
                        if au:
                            mc = get_cached_metrics_client(srv, au)
                    if mc is not None:
                        zimaos_token = str(getattr(mc, "token", "") or "").strip()
                except Exception:
                    zimaos_token = ""

                ota_username = (smb_user if (smb_is_admin and smb_user and (smb_pwd or smb_token)) else zima_user) or "admin"
                ota_password = smb_pwd if (smb_is_admin and smb_user and smb_pwd) else zima_pwd
                ota_secret_masks = [s for s in (smb_token, smb_pwd, zima_pwd, zimaos_token, ota_password) if s]

                def _build_ota_body(uname_val, pwd_val, ztok_val):
                    parts = [
                        f"--{boundary}\r\nContent-Disposition: form-data; name=\"username\"\r\n\r\n{uname_val}\r\n".encode("utf-8")
                    ]
                    if pwd_val:
                        parts.append(
                            f"--{boundary}\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\n{pwd_val}\r\n".encode("utf-8")
                        )
                    if ztok_val:
                        parts.append(
                            f"--{boundary}\r\nContent-Disposition: form-data; name=\"zimaos_token\"\r\n\r\n{ztok_val}\r\n".encode("utf-8")
                        )
                    parts.append(
                        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"update.zip\"\r\nContent-Type: application/zip\r\n\r\n".encode("utf-8")
                    )
                    parts.append(zip_bytes)
                    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
                    return b"".join(parts)

                def _verify_ota_jwt(cand_base, uname_val, pwd_val, ztok_val=""):
                    if not uname_val or not (pwd_val or ztok_val):
                        return "", None, None
                    v_payload = {"username": uname_val}
                    if pwd_val:
                        v_payload["password"] = pwd_val
                    elif ztok_val:
                        v_payload["zimaos_token"] = ztok_val
                    v_bytes = json.dumps(v_payload).encode("utf-8")
                    v_req = urllib.request.Request(
                        f"{cand_base}/api/v1/auth/verify",
                        data=v_bytes,
                        headers={"Content-Type": "application/json", "Connection": "close"},
                        method="POST",
                    )
                    try:
                        with _urlopen_with_backend_tls(v_req, f"{cand_base}/api/v1/auth/verify", 4) as v_resp:
                            v_data = json.loads(v_resp.read().decode("utf-8"))
                            if isinstance(v_data, dict):
                                tok = str(v_data.get("access_token") or "").strip()
                                v_role = str(v_data.get("role") or "").strip().lower()
                                if tok and v_role in ("admin", "root"):
                                    return tok, v_data, None
                    except urllib.error.HTTPError:
                        return "", None, None
                    except (urllib.error.URLError, TimeoutError, OSError) as net_ex:
                        return "", None, net_ex
                    except Exception:
                        pass
                    return "", None, None

                body_bytes = _build_ota_body(ota_username, ota_password, zimaos_token)

                ota_succeeded_url = None
                ota_resp_data = {}
                last_ota_err = None
                for cand_ota_url in ota_urls:
                    try:
                        bearer_token = smb_token
                        if not bearer_token and (ota_password or zimaos_token):
                            fetched_tok, _, verify_net_err = _verify_ota_jwt(cand_ota_url, ota_username, ota_password, zimaos_token)
                            if verify_net_err is not None:
                                last_ota_err = verify_net_err
                                continue
                            if fetched_tok:
                                bearer_token = fetched_tok

                        def _send_ota_upload(use_bearer, upload_bytes):
                            hdrs = {
                                "Content-Type": f"multipart/form-data; boundary={boundary}",
                                "Connection": "close",
                            }
                            if use_bearer:
                                hdrs["Authorization"] = f"Bearer {use_bearer}"
                            req = urllib.request.Request(
                                f"{cand_ota_url}/api/v1/system/update",
                                data=upload_bytes,
                                headers=hdrs,
                                method="POST",
                            )
                            with _urlopen_with_backend_tls(req, f"{cand_ota_url}/api/v1/system/update", 20) as resp:
                                return json.loads(resp.read().decode("utf-8"))

                        try:
                            resp_data = _send_ota_upload(bearer_token, body_bytes)
                        except urllib.error.HTTPError as he:
                            if he.code == 401 and bearer_token:
                                fresh_tok, v_data, _ = _verify_ota_jwt(cand_ota_url, ota_username, ota_password, zimaos_token)
                                if not fresh_tok and zima_user and (zima_pwd or zimaos_token) and (
                                    ota_username != zima_user or ota_password != zima_pwd
                                ):
                                    fresh_tok, v_data, _ = _verify_ota_jwt(cand_ota_url, zima_user, zima_pwd, zimaos_token)
                                if fresh_tok:
                                    if smb_is_admin:
                                        _persist_refreshed_backend_token(srv_id, fresh_tok, v_data)
                                    resp_data = _send_ota_upload(fresh_tok, body_bytes)
                                elif ota_password or zimaos_token or zima_pwd:
                                    fb_bytes = _build_ota_body(zima_user or ota_username, zima_pwd or ota_password, zimaos_token)
                                    resp_data = _send_ota_upload("", fb_bytes)
                                else:
                                    raise
                            else:
                                raise

                        if isinstance(resp_data, dict) and resp_data.get("status") == "success":
                            ota_succeeded_url = cand_ota_url
                            ota_resp_data = resp_data
                            break
                    except Exception as cand_err:
                        last_ota_err = cand_err
                if ota_succeeded_url:
                    pre_boot_id = (ota_resp_data.get("boot_id") or "").strip()
                    has_ssh_override_pwd = bool(
                        body.get("sshPassword")
                        if body.get("sshPassword") is not None
                        else body.get("ssh_password")
                    )
                    has_ssh_creds = bool(_resolve_ssh_admin_credentials(srv)[1]) or has_ssh_override_pwd
                    with _cached_backend_info_lock:
                        cached_data = (
                            dict(_cached_backend_info.get("data"))
                            if isinstance(_cached_backend_info.get("data"), dict)
                            else {}
                        )
                        pre_ota_srv_id = _cached_backend_info.get("server_id")
                    pre_ota_cached_ver = ""
                    if pre_ota_srv_id == srv_id and cached_data.get("online"):
                        pre_ota_cached_ver = (cached_data.get("version") or "").strip()
                    old_ver = (ota_resp_data.get("old_version") or pre_ota_cached_ver or "").strip()
                    crossed_140_boundary = bool(
                        old_ver
                        and target_ver
                        and _compare_backend_versions(old_ver, "1.4.0") < 0
                        and _compare_backend_versions(target_ver, "1.4.0") >= 0
                    )
                    rebuild_required = bool(ota_resp_data.get("rebuild_required")) or crossed_140_boundary
                    logger_manager.log_info("[handle_remote_backend_action] HTTP OTA diterima! Menunggu proses restart & verifikasi /health...")

                    # Bersihkan cache lama agar status versi pra-restart tidak terbaca sebagai sukses palsu
                    offline_backend = _set_backend_health_cache(srv_id, False, "", target_ver, ota_succeeded_url)

                    # Backend menjadwalkan exit setelah ~1.5 detik; beri jeda awal lalu polling hingga 30 detik
                    time.sleep(2.5)
                    poll_ok = False
                    health_data = {}
                    last_poll_data = None
                    for _ in range(15):
                        h_ok, h_data, _ = _backend_http_request(f"{ota_succeeded_url}/health", method="GET", timeout=2.0, retries=0)
                        if h_ok and isinstance(h_data, dict) and h_data.get("status") == "ok":
                            last_poll_data = h_data
                            cand_ver = (h_data.get("version") or "").strip()
                            post_boot_id = (h_data.get("boot_id") or "").strip()
                            same_boot_id = bool(pre_boot_id and post_boot_id and post_boot_id == pre_boot_id)
                            older_ver = bool(target_ver and cand_ver and _compare_backend_versions(cand_ver, target_ver) < 0)
                            if not same_boot_id and not older_ver:
                                poll_ok = True
                                health_data = h_data
                                break
                        time.sleep(2.0)

                    if poll_ok:
                        ver = (health_data.get("version") or "").strip()
                        active_target_ver = target_ver or ver
                        backend_state = _set_backend_health_cache(srv_id, True, ver, active_target_ver, ota_succeeded_url)
                        if rebuild_required and has_ssh_creds:
                            ota_applied = True
                            ota_backend_state = backend_state
                            logger_manager.log_info(
                                "[handle_remote_backend_action] Perubahan Dockerfile/docker-compose.yml terdeteksi (rebuild_required=True); melanjutkan auto-chain rebuild via SSH..."
                            )
                            raise RuntimeError("Auto-chaining SSH rebuild because rebuild_required=True")
                        msg = f"Backend ZimaOS v{ver or active_target_ver} berhasil diperbarui!"
                        if rebuild_required:
                            msg += " Perubahan Dockerfile/requirements.txt terdeteksi; disarankan rebuild image container via SSH."
                        return {
                            "success": True,
                            "status": "ok",
                            "message": msg,
                            "rebuildRecommended": rebuild_required,
                            "backend": backend_state
                        }

                    if isinstance(last_poll_data, dict):
                        last_ver = (last_poll_data.get("version") or "").strip()
                        last_boot_id = (last_poll_data.get("boot_id") or "").strip()
                        active_target_ver = target_ver or last_ver
                        backend_state = _set_backend_health_cache(srv_id, True, last_ver, active_target_ver, ota_succeeded_url)
                        if target_ver and last_ver and _compare_backend_versions(last_ver, target_ver) < 0:
                            logger_manager.log_warning(f"[handle_remote_backend_action] HTTP OTA selesai namun versi server tetap v{last_ver} (< v{target_ver})")
                            return {
                                "success": False,
                                "status": "error",
                                "message": f"Update OTA selesai namun versi server tetap v{last_ver} (target v{target_ver}).",
                                "backend": backend_state
                            }
                        if pre_boot_id and last_boot_id and last_boot_id == pre_boot_id:
                            if has_ssh_creds:
                                raise RuntimeError("Backend merespons tetapi tidak me-restart (boot_id tidak berubah); melanjutkan pemulihan via SSH.")
                            return {
                                "success": False,
                                "status": "error",
                                "message": "Paket OTA dikirim, namun proses backend tidak ter-restart (boot_id tidak berubah) dan SSH belum terkonfigurasi.",
                                "backend": backend_state
                            }

                    if has_ssh_creds:
                        raise RuntimeError("Backend tidak kembali online dalam 32 detik pasca HTTP OTA; melanjutkan pemulihan via SSH.")
                    return {
                        "success": False,
                        "status": "error",
                        "message": "Paket OTA dikirim, namun backend tidak kembali merespons /health dalam 32 detik dan SSH belum terkonfigurasi.",
                        "backend": offline_backend
                    }
                elif last_ota_err:
                    raise last_ota_err
            except Exception as ota_err:
                safe_ota_err = str(ota_err)
                for s_val in ota_secret_masks:
                    safe_ota_err = _mask_secret(safe_ota_err, s_val)
                logger_manager.log_info(f"[handle_remote_backend_action] HTTP OTA dilewati / gagal ({safe_ota_err}), melanjutkan ke alur SSH...")

        # 1. Kumpulkan kandidat host SSH (utamakan sshHost override jika diberikan, lalu Remote P2P IP)
        ssh_host_override = str(body.get("sshHost") or body.get("ssh_host") or "").strip()
        ssh_user_override = str(body.get("sshUser") or body.get("ssh_user") or "").strip()
        ssh_pwd_override = body.get("sshPassword") if body.get("sshPassword") is not None else body.get("ssh_password")

        candidates = []
        if ssh_host_override:
            candidates.append(ssh_host_override)
        else:
            rem_info = config_manager.get_dynamic_remote_info(srv, cfg) if config_manager else None
            rem_ip = rem_info.get("ip") if rem_info else ""
            if not rem_ip:
                rem_ip = (srv.get("easytier_virtual_ip") or srv.get("zerotier_virtual_ip") or "").strip()
            if rem_ip:
                candidates.append(rem_ip)

            for c in srv.get("connections", []):
                curl = c.get("url", "")
                ch = urllib.parse.urlparse(curl if "://" in curl else f"http://{curl}").hostname
                if ch and ch not in candidates:
                    from smb_mount_manager import _is_domain_or_wan_host
                    if not _is_domain_or_wan_host(ch):
                        candidates.insert(0, ch)
                    else:
                        candidates.append(ch)

        if not candidates:
            return _with_ota_state({"success": False, "status": "error", "message": "Tidak ada alamat host IP yang dapat dihubungi."})

        # 2. Ambil kredensial admin (prioritaskan override wizard lalu 'Admin' untuk izin sudo)
        user, pwd = _resolve_ssh_admin_credentials(srv)
        if ssh_user_override:
            user = ssh_user_override
        if ssh_pwd_override is not None and str(ssh_pwd_override) != "":
            pwd = str(ssh_pwd_override)

        # 3. Hubungkan via Paramiko SSH
        ssh_client = None
        connected_host = None
        connect_error = None
        auth_failed_error = None
        try:
            import paramiko
        except ImportError as ie:
            logger_manager.log_error(f"[handle_remote_backend_action] Modul paramiko belum terpasang: {ie}")
            return _with_ota_state({"success": False, "status": "error", "message": f"Modul SSH (paramiko) belum terpasang: {ie}"})

        auth_exc_cls = getattr(paramiko, "AuthenticationException", None)
        for host_ip in candidates:
            try:
                logger_manager.log_info(f"[handle_remote_backend_action] Mencoba SSH ke {user}@{host_ip}:{ssh_port}...")
                client = paramiko.SSHClient()
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                client.connect(host_ip, port=ssh_port, username=user, password=pwd, timeout=5, banner_timeout=5)
                ssh_client = client
                connected_host = host_ip
                logger_manager.log_info(f"[handle_remote_backend_action] SSH berhasil tersambung ke {host_ip}!")
                break
            except Exception as ex:
                connect_error = ex
                is_auth_err = (
                    (auth_exc_cls is not None and isinstance(ex, auth_exc_cls))
                    or "authentication" in str(ex).lower()
                    or "auth fail" in str(ex).lower()
                )
                logger_manager.log_debug(
                    f"[handle_remote_backend_action] Gagal SSH ke {host_ip}: {_mask_secret(ex, pwd)}"
                )
                if is_auth_err:
                    auth_failed_error = ex
                    break

        if not ssh_client or not connected_host:
            if auth_failed_error is not None:
                return _with_ota_state({
                    "success": False,
                    "status": "error",
                    "authFailed": True,
                    "stage": "ssh_auth",
                    "message": "Autentikasi SSH gagal. Periksa kembali username dan password SSH Anda.",
                })
            return _with_ota_state({
                "success": False,
                "status": "error",
                "message": f"Gagal menghubungkan sesi SSH ke server: {_mask_secret(connect_error, pwd)}",
            })

        try:
            # 4. Unggah paket lokal via SFTP atau unduh dari GitHub Release sesuai mode source
            safe_user = re.sub(r"[^A-Za-z0-9_.-]", "_", user or "admin").strip("._") or "admin"
            deploy_dir = f"/tmp/myserver_deploy_{safe_user}"
            _exec_ssh_command_bounded(
                ssh_client,
                f"rm -rf {shlex.quote(deploy_dir)} && mkdir -p {shlex.quote(deploy_dir)} && chmod 700 {shlex.quote(deploy_dir)} && test \"$(stat -c '%u' {shlex.quote(deploy_dir)})\" = \"$(id -u)\"",
                timeout=15.0,
            )

            uploaded_local = False
            expected_tar_sha256 = str(body.get("expectedSha256") or body.get("expected_sha256") or "").strip().lower()
            if expected_tar_sha256 and not re.fullmatch(r"[0-9a-f]{64}", expected_tar_sha256):
                expected_tar_sha256 = ""
            if source == "auto" and stale_local_bundle:
                ssh_bundle = None
                if repo_slug and target_ver:
                    _, _, pkg_tar_name = _fetch_remote_backend_manifest_info(cfg=cfg, force=False)
                    dl_tar = _download_remote_backend_archive(
                        repo_slug,
                        pkg_tar_name or "MyServer-Backend-ZimaOS.tar.gz",
                        ".tar.gz",
                        expected_ver=target_ver,
                    )
                    if dl_tar:
                        temp_downloads.append(dl_tar)
                        ssh_bundle = dl_tar

            if source != "github" and ssh_bundle and os.path.exists(ssh_bundle):
                try:
                    logger_manager.log_info(f"[handle_remote_backend_action] Mengunggah paket lokal {ssh_bundle} via SFTP...")
                    sftp = ssh_client.open_sftp()
                    sftp_chan = getattr(sftp, "get_channel", lambda: None)()
                    if sftp_chan is not None and callable(getattr(sftp_chan, "settimeout", None)):
                        sftp_chan.settimeout(30.0)
                    try:
                        sftp.put(ssh_bundle, f"{deploy_dir}/backend.tar.gz")
                    finally:
                        sftp.close()
                    if not expected_tar_sha256:
                        try:
                            _h = hashlib.sha256()
                            with open(ssh_bundle, "rb") as _bf:
                                for _chunk in iter(lambda: _bf.read(262144), b""):
                                    _h.update(_chunk)
                            expected_tar_sha256 = _h.hexdigest().lower()
                        except Exception:
                            pass
                    uploaded_local = True
                    logger_manager.log_info("[handle_remote_backend_action] Paket lokal berhasil diunggah via SFTP.")
                except Exception as sftp_err:
                    if source == "bundle":
                        logger_manager.log_warning(f"[handle_remote_backend_action] Gagal upload SFTP dalam mode bundle: {sftp_err}")
                        return _with_ota_state({
                            "success": False,
                            "status": "error",
                            "message": f"Gagal mengunggah paket lokal via SFTP: {_mask_secret(sftp_err, pwd)}",
                        })
                    logger_manager.log_warning(f"[handle_remote_backend_action] Gagal upload SFTP ({sftp_err}), mencoba unduh dari GitHub...")

            if not uploaded_local:
                if source == "bundle":
                    return _with_ota_state({
                        "success": False,
                        "status": "error",
                        "validationError": True,
                        "stage": "validation",
                        "message": "Paket bundle backend lokal tidak tersedia untuk unggah SFTP.",
                    })
                if not repo_slug:
                    return _with_ota_state({
                        "success": False,
                        "status": "error",
                        "validationError": True,
                        "stage": "validation",
                        "message": f"Format github_repo tidak valid (harus owner/repo): {raw_repo_slug}",
                    })
                github_url = f"https://github.com/{repo_slug}/releases/latest/download/MyServer-Backend-ZimaOS.tar.gz"
                curl_cmd = f"cd {shlex.quote(deploy_dir)} && curl -sSL --connect-timeout 10 --max-time 30 -f {shlex.quote(github_url)} -o backend.tar.gz"
                exit_status, _, _ = _exec_ssh_command_bounded(ssh_client, curl_cmd, timeout=35.0)

                _, sz_raw, _ = _exec_ssh_command_bounded(
                    ssh_client,
                    f"wc -c < {shlex.quote(deploy_dir)}/backend.tar.gz 2>/dev/null || echo 0",
                    timeout=10.0,
                )
                sz_text = sz_raw.decode("utf-8", errors="ignore").strip() if isinstance(sz_raw, bytes) else str(sz_raw).strip()
                downloaded_bytes = int(sz_text or "0")

                if exit_status != 0 or downloaded_bytes < 1000:
                    return _with_ota_state({
                        "success": False,
                        "status": "error",
                        "message": "Paket installer backend tidak dapat diunggah via SFTP maupun diunduh dari GitHub."
                    })

            # 5. Eksekusi unpacking dan install_zimaos.sh dengan sudo (bounded 360s, password lewat stdin bukan cmdline)
            if expected_tar_sha256 and re.fullmatch(r"[0-9a-f]{64}", expected_tar_sha256):
                chk_exit, _, _ = _exec_ssh_command_bounded(
                    ssh_client,
                    f"cd {shlex.quote(deploy_dir)} && if command -v sha256sum >/dev/null 2>&1; then printf '%s  backend.tar.gz\\n' {shlex.quote(expected_tar_sha256)} | sha256sum -c -; fi",
                    timeout=20.0,
                )
                if chk_exit != 0:
                    return _with_ota_state({
                        "success": False,
                        "status": "error",
                        "message": "Verifikasi checksum SHA-256 paket backend di server gagal.",
                    })
            logger_manager.log_info("[handle_remote_backend_action] Menjalankan install_zimaos.sh dengan sudo...")
            exec_script = f"cd {shlex.quote(deploy_dir)} && tar -xzf backend.tar.gz && sudo -S -p '' bash install_zimaos.sh"
            exec_exit, exec_out_raw, exec_err_raw = _exec_ssh_command_bounded(
                ssh_client,
                exec_script,
                timeout=360.0,
                stdin_data=(f"{pwd}\n" if pwd else None),
            )
            exec_out_text = _mask_secret(exec_out_raw.decode("utf-8", errors="replace") if isinstance(exec_out_raw, bytes) else str(exec_out_raw), pwd)
            exec_err_text = _mask_secret(exec_err_raw.decode("utf-8", errors="replace") if isinstance(exec_err_raw, bytes) else str(exec_err_raw), pwd)
            logger_manager.log_info(f"[handle_remote_backend_action] Output instalasi (exit={exec_exit}): {exec_out_text[-500:]}")

            err_lower = exec_err_text.lower()
            if exec_exit != 0 and any(
                tok in err_lower
                for tok in ("incorrect password", "sorry, try again", "authentication failure", "permission denied", "a password is required")
            ):
                return _with_ota_state({
                    "success": False,
                    "status": "error",
                    "authFailed": True,
                    "stage": "ssh_auth",
                    "message": "Autentikasi sudo/SSH ditolak oleh server. Periksa username dan password SSH.",
                })

            # 6. Polling endpoint /health di port 8080 selama maksimal 30 detik (pakai kandidat dinamis)
            health_candidates = []
            conn_burl = _format_backend_url(connected_host, 8080) if connected_host else ""
            dynamic_burls = _get_backend_url_candidates(cfg, target_server_id=srv.get("id"), srv=srv) or []
            if ssh_host_override and conn_burl:
                health_candidates.append(conn_burl)
            for cu in dynamic_burls:
                if cu and cu not in health_candidates:
                    health_candidates.append(cu)
            if conn_burl and conn_burl not in health_candidates:
                health_candidates.append(conn_burl)
            if not health_candidates and connected_host:
                health_candidates.append(f"http://{connected_host}:8080")

            backend_url = health_candidates[0] if health_candidates else f"http://{connected_host}:8080"
            poll_ok = False
            health_data = {}
            logger_manager.log_info(f"[handle_remote_backend_action] Memulai verifikasi healthcheck ke kandidat {health_candidates}...")
            for _ in range(15):
                time.sleep(2.0)
                for cand_hurl in health_candidates:
                    h_ok, h_data, h_code = _backend_http_request(f"{cand_hurl}/health", method="GET", timeout=2.0, retries=0)
                    if h_ok and isinstance(h_data, dict) and h_data.get("status") == "ok":
                        poll_ok = True
                        health_data = h_data
                        backend_url = cand_hurl
                        break
                if poll_ok:
                    break

            if poll_ok:
                ver = (health_data.get("version") or "").strip()
                active_target_ver = target_ver or ver
                backend_state = _set_backend_health_cache(srv_id, True, ver, active_target_ver, backend_url)
                if target_ver and ver and _compare_backend_versions(ver, target_ver) < 0:
                    logger_manager.log_error(f"[handle_remote_backend_action] Versi aktif ({ver}) lebih rendah dari target ({target_ver}).")
                    return _with_ota_state({
                        "success": False,
                        "status": "error",
                        "message": f"Instalasi backend selesai, namun versi server tetap v{ver} (seharusnya v{target_ver}).",
                        "backend": backend_state
                    })
                msg = f"Backend server berhasil diperbarui ke v{ver or active_target_ver}!" if action == "update" else f"Backend server v{ver or active_target_ver} berhasil dipasang!"
                logger_manager.log_info(f"[handle_remote_backend_action] Sukses! Versi aktif: {ver}")
                return {
                    "success": True,
                    "status": "ok",
                    "message": msg,
                    "backend": backend_state
                }
            else:
                offline_backend = _set_backend_health_cache(srv_id, False, "", target_ver, backend_url)
                err_detail = ""
                if exec_exit != 0:
                    tail = (exec_err_text or exec_out_text).strip()[-240:]
                    err_detail = f" (install exit={exec_exit}: {tail})" if tail else f" (install exit={exec_exit})"
                return _with_ota_state({
                    "success": False,
                    "status": "error",
                    "message": f"Instalasi selesai namun healthcheck port 8080 tidak merespons dalam 30 detik.{err_detail}",
                    "backend": offline_backend
                })

        finally:
            try:
                ssh_client.close()
            except Exception:
                pass
    except Exception as ex:
        safe_ex = _mask_secret(ex, pwd)
        logger_manager.log_error(f"[handle_remote_backend_action] Exception unhandled: {safe_ex}")
        return _with_ota_state({
            "success": False,
            "status": "error",
            "message": f"Terjadi kesalahan saat memproses backend: {safe_ex}"
        })
    finally:
        for tmp_dl in temp_downloads:
            if tmp_dl and os.path.exists(tmp_dl):
                try:
                    os.remove(tmp_dl)
                except Exception:
                    pass
        if lock_acquired and srv_id is not None:
            with _BACKEND_DEPLOY_GUARD:
                _ACTIVE_BACKEND_DEPLOYS.discard(srv_id)


def spawn_app_window(target_url, title=None, width=1150, height=750, server_id=None, vm_id=None, force_window=False):







    """







    Meluncurkan jendela aplikasi sebagai subprocess terpisah (out-of-process)







    atau membuka di peramban default sesuai preferensi app_entry_open (Zima Client v2.3.5).







    """







    clean_u = (target_url or "").strip()







    if not clean_u:







        return False, "URL kosong"

    if not _is_safe_http_url(clean_u):
        return False, "URL tidak diizinkan (hanya http:// atau https://)"















    cfg = config_manager.load_or_create_config()







    open_mode = cfg.get("app_entry_open", "window")















    if open_mode == "browser" and not force_window:







        try:







            if sys.platform == "win32":







                os.startfile(clean_u)







            else:







                webbrowser.open(clean_u)







            logger_manager.log_info(f"[CoreService] Membuka URL di peramban default (appEntryOpen=browser): {clean_u}")







            return True, "Dibuka di browser default"







        except Exception as e:







            logger_manager.log_error(f"[CoreService] Gagal membuka browser: {e}")







            return False, str(e)















    win_title = title.strip() if title and title.strip() else "MyServer"















    try:







        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--window", clean_u, "--title", win_title]
        else:
            cmd = [sys.executable, os.path.abspath(__file__), "--window", clean_u, "--title", win_title]
        if server_id:
            cmd.extend(["--server-id", str(server_id)])
        if vm_id:
            cmd.extend(["--vm-id", str(vm_id)])















        creation_flags = 0







        if sys.platform == "win32":







            # DETACHED_PROCESS agar jendela aplikasi hidup mandiri







            creation_flags = 0x00000008















        subprocess.Popen(cmd, creationflags=creation_flags, close_fds=True)







        logger_manager.log_info(f"[CoreService] Meluncurkan jendela aplikasi mandiri: {win_title} -> {clean_u}")







        return True, "Jendela diluncurkan"







    except Exception as e:







        logger_manager.log_error(f"[CoreService] Gagal meluncurkan jendela: {e}")







        try:







            if sys.platform == "win32":







                os.startfile(clean_u)







            else:







                webbrowser.open(clean_u)







            return True, "Dibuka di browser default"







        except Exception as e2:







            return False, str(e2)































# ----------------------------------------------------------------------







# Dynamic Route Resolver & Speed Formatter (Zima v2.3.5 Pattern)







# ----------------------------------------------------------------------







def format_network_speed(bytes_per_sec):







    """Memformat kecepatan transfer byte/detik menjadi string persis seperti Zima Client v2.3.5."""







    try:







        val = float(bytes_per_sec or 0)







    except (ValueError, TypeError):







        val = 0.0







    if val <= 0:







        return "0 B/s"







    if val < 1024:







        return f"{int(val)} B/s"







    elif val < 1024 * 1024:







        return f"{val / 1024:.1f} KB/s"







    elif val < 1024 * 1024 * 1024:







        return f"{val / (1024 * 1024):.1f} MB/s"







    else:







        return f"{val / (1024 * 1024 * 1024):.1f} GB/s"























_cached_active_route = {







    "url": "",







    "label": "",







    "last_check": 0.0,







    "server_id": None,







    "active_conn": None,

    "generation": 0,

    "lock": threading.Lock()

}























_server_details_lock = threading.Lock()
_server_details_cache = {"ts": 0.0, "key": None, "data": None}
_server_details_inflight = None
_route_ping_cache_lock = threading.Lock()
_route_ping_cache = {}
_zt_details_cache_lock = threading.Lock()
_zt_details_cache = {"ts": 0.0, "key": None, "data": None}


def invalidate_active_route_cache():







    """Membuang cache rute aktif, cache backend URL, & metrics client agar server/rute baru langsung diresolusi ulang."""







    global _active_metrics_client, _active_metrics_client_key







    with _cached_active_route["lock"]:







        _cached_active_route["url"] = ""







        _cached_active_route["label"] = ""







        _cached_active_route["last_check"] = 0.0







        _cached_active_route["server_id"] = None







        _cached_active_route["active_conn"] = None
        _cached_active_route["generation"] = int(_cached_active_route.get("generation") or 0) + 1

    with _active_metrics_client_lock:
        _active_metrics_client = None
        _active_metrics_client_key = None
    with _backend_url_cache_lock:
        _backend_url_cache.clear()
    with _backend_live_route_lock:
        _backend_live_route_state.clear()
        _backend_last_notified_route["server_id"] = ""
        _backend_last_notified_route["url"] = ""
    _clear_backend_http_pool()
    with _cached_backend_info_lock:
        _cached_backend_info["timestamp"] = 0
        _cached_backend_info["server_id"] = ""
        _cached_backend_info["data"] = {"online": False, "version": "", "latestVersion": "", "url": ""}
    with _server_details_lock:
        _server_details_cache["ts"] = 0.0
        _server_details_cache["key"] = None
        _server_details_cache["data"] = None
    with _route_ping_cache_lock:
        _route_ping_cache.clear()
    with _zt_details_cache_lock:
        _zt_details_cache["ts"] = 0.0
        _zt_details_cache["key"] = None
        _zt_details_cache["data"] = None























def get_active_resolved_route(cfg=None, force_refresh=False):







    """







    Mengembalikan tuple (active_url, indicator_text) dengan cache cerdas non-blocking.







    Jika cache masih segar (< 10 detik) dan tidak force_refresh, langsung kembalikan dalam 0.01 ms.







    Jika kedaluwarsa atau force_refresh, jalankan resolusi dengan pengecekan jaringan nyata.







    """







    global _cached_active_route







    now = time.time()







    with _cached_active_route["lock"]:







        cached_url = _cached_active_route["url"]







        cached_lbl = _cached_active_route["label"]







        last_chk = _cached_active_route["last_check"]







        cached_sid = _cached_active_route["server_id"]







        cached_conn = _cached_active_route["active_conn"]







    # Cache hanya valid untuk server & jalur aktif yang sama (cegah kebocoran rute antar-server)







    if cfg is not None and not force_refresh and cached_url:







        _chk_srv = config_manager.get_active_server(cfg)







        if _chk_srv and (_chk_srv.get("id") != cached_sid or _chk_srv.get("active_connection", "auto") != cached_conn):







            cached_url = ""







    if not force_refresh and cached_url and (now - last_chk < 10.0):







        return cached_url, cached_lbl















    if cfg is None:







        cfg = config_manager.load_or_create_config()















    srv = config_manager.get_active_server(cfg)







    if not srv:







        return "http://zimaos.local", "No Server"







    srv_id = srv.get("id")







    act_conn = srv.get("active_connection", "auto")







    # Jika rute manual spesifik dipilih, langsung gunakan rute tersebut tanpa delay







    if act_conn != "auto":



        srv_zt_ip_val = (srv.get("zerotier_virtual_ip") or "").strip()



        if srv_zt_ip_val and (act_conn == "conn_zerotier_auto" or act_conn == f"http://{srv_zt_ip_val}"):



            url = f"http://{srv_zt_ip_val}"



            lbl = f"ZeroTier Remote: {url}"



            with _cached_active_route["lock"]:



                _cached_active_route["url"] = url



                _cached_active_route["label"] = lbl



                _cached_active_route["last_check"] = now



                _cached_active_route["server_id"] = srv_id



                _cached_active_route["active_conn"] = act_conn



            return url, lbl







        for c in srv.get("connections", []):







            if c.get("id") == act_conn or c.get("url") == act_conn:







                url = c.get("url", "")







                lbl = f"{c.get('name', 'Route')}: {url}"







                with _cached_active_route["lock"]:







                    _cached_active_route["url"] = url







                    _cached_active_route["label"] = lbl







                    _cached_active_route["last_check"] = now







                    _cached_active_route["server_id"] = srv_id







                    _cached_active_route["active_conn"] = act_conn







                return url, lbl















    # Jika rute otomatis (auto): lakukan pengecekan jaringan nyata dengan timeout cepat







    url, lbl = config_manager.resolve_target_connection(cfg, check_network=True, target_server=srv)







    with _cached_active_route["lock"]:







        _cached_active_route["url"] = url







        _cached_active_route["label"] = lbl







        _cached_active_route["last_check"] = now







        _cached_active_route["server_id"] = srv_id







        _cached_active_route["active_conn"] = act_conn







    return url, lbl























_auto_route_smb_lock = threading.Lock()
_auto_route_smb_tracker = {
    "server_id": None,
    "mounted_host": "",
    "pending_host": "",
    "pending_since_ts": 0.0,
}
AUTO_ROUTE_SMB_DEBOUNCE_SEC = 5.0

_shutdown_daemons_lock = threading.Lock()
_shutdown_daemons_done = False

WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000
POWER_RESUME_DEDUP_SEC = 5.0
POWER_RESUME_REBIND_DELAY_SEC = 2.5
SMB_OFFLINE_UNMOUNT_THRESHOLD = 5

_power_resume_lock = threading.Lock()
_last_power_resume_ts = 0.0
_active_power_wndproc_ref = None


def _collect_myserver_smb_hosts(cfg=None, server=None, include_all_servers=False):
    """Mengumpulkan seluruh host/IP resmi server MyServer agar unmount SMB strictly tidak menyentuh drive asing."""
    hosts = set()
    try:
        if cfg is None and config_manager is not None:
            cfg = config_manager.load_or_create_config()
    except Exception:
        cfg = None

    targets = []
    if include_all_servers and isinstance(cfg, dict):
        targets = [s for s in (cfg.get("servers") or []) if isinstance(s, dict)]
    elif isinstance(server, dict):
        targets = [server]
    elif isinstance(cfg, dict) and config_manager is not None:
        try:
            act = config_manager.get_active_server(cfg)
            if isinstance(act, dict):
                targets = [act]
        except Exception:
            pass

    for srv in targets:
        for conn in (srv.get("connections") or []):
            if isinstance(conn, dict) and conn.get("url"):
                ch = _extract_host_from_url(conn.get("url", ""))
                if ch:
                    hosts.add(ch.strip().lower())
        for key in ("host", "zerotier_virtual_ip", "easytier_virtual_ip"):
            val = (srv.get(key) or "").strip().lower()
            if val:
                hosts.add(val)
        srv_name = (srv.get("name") or "").strip()
        if srv_name and re.match(r"^[a-zA-Z0-9][a-zA-Z0-9\-.]{1,}$", srv_name):
            hosts.add(srv_name.lower())

    try:
        if isinstance(cfg, dict):
            act_u, _ = get_active_resolved_route(cfg)
            act_h = _extract_host_from_url(act_u) if act_u else ""
            if act_h:
                hosts.add(act_h.strip().lower())
    except Exception:
        pass

    try:
        alias_fn = getattr(smb_mount_manager, "get_active_1219_aliases", None)
        aliases = alias_fn() if callable(alias_fn) else {}
        for av in (aliases or {}).values():
            if av and str(av).strip():
                hosts.add(str(av).strip().lower())
    except Exception:
        pass

    return hosts


def _unmount_myserver_smb_drives(
    reason="lifecycle",
    cfg=None,
    server=None,
    include_all_servers=False,
    include_easytier_subnet=False,
    easytier_only=False,
    exclude_hosts=None,
):
    """Melepaskan hanya drive SMB milik MyServer dengan allowlist host ketat."""
    hosts = set()
    if easytier_only:
        try:
            if cfg is None and config_manager is not None:
                cfg = config_manager.load_or_create_config()
            srv_list = (cfg.get("servers") or []) if isinstance(cfg, dict) else []
            for s in srv_list:
                if isinstance(s, dict) and s.get("easytier_virtual_ip"):
                    hosts.add(str(s["easytier_virtual_ip"]).strip().lower())
        except Exception:
            pass
        prefixes = ("10.126.126.",)
    else:
        hosts = _collect_myserver_smb_hosts(
            cfg=cfg,
            server=server,
            include_all_servers=include_all_servers,
        )
        prefixes = ("10.126.126.",) if include_easytier_subnet else None

    if exclude_hosts:
        excl_lc = {str(h).strip().lower() for h in exclude_hosts if str(h).strip()}
        hosts = {h for h in hosts if h not in excl_lc}

    if not hosts and not prefixes:
        return 0

    try:
        unmounted = smb_mount_manager.unmount_all_smb_shares(
            allowed_hosts=hosts,
            allowed_prefixes=prefixes,
        )
        logger_manager.log_info(
            f"[SMB Lifecycle] Unmount terarah ({reason}): {unmounted} drive dilepaskan (hosts={len(hosts)})."
        )
        return unmounted
    except Exception as e:
        logger_manager.log_warning(f"[SMB Lifecycle] Gagal unmount terarah ({reason}): {e}")
        return 0


def _evaluate_auto_route_smb_transition(server_id, effective_host, now_ts=None, debounce_sec=AUTO_ROUTE_SMB_DEBOUNCE_SEC):
    """Mengevaluasi transisi host SMB efektif dengan debounce anti-flapping."""
    clean_host = (effective_host or "").strip().lower()
    if not clean_host:
        return False, ""
    now = float(now_ts if now_ts is not None else time.time())
    with _auto_route_smb_lock:
        if server_id != _auto_route_smb_tracker["server_id"]:
            _auto_route_smb_tracker["server_id"] = server_id
            _auto_route_smb_tracker["mounted_host"] = clean_host
            _auto_route_smb_tracker["pending_host"] = ""
            _auto_route_smb_tracker["pending_since_ts"] = 0.0
            return False, ""
        if not _auto_route_smb_tracker["mounted_host"]:
            _auto_route_smb_tracker["mounted_host"] = clean_host
            _auto_route_smb_tracker["pending_host"] = ""
            _auto_route_smb_tracker["pending_since_ts"] = 0.0
            return False, ""
        if clean_host == _auto_route_smb_tracker["mounted_host"]:
            _auto_route_smb_tracker["pending_host"] = ""
            _auto_route_smb_tracker["pending_since_ts"] = 0.0
            return False, ""
        if clean_host != _auto_route_smb_tracker["pending_host"]:
            _auto_route_smb_tracker["pending_host"] = clean_host
            _auto_route_smb_tracker["pending_since_ts"] = now
            return False, ""
        if (now - float(_auto_route_smb_tracker["pending_since_ts"])) >= float(debounce_sec):
            _auto_route_smb_tracker["mounted_host"] = clean_host
            _auto_route_smb_tracker["pending_host"] = ""
            _auto_route_smb_tracker["pending_since_ts"] = 0.0
            return True, clean_host
        return False, ""


def _record_mounted_smb_host(server_id, host_val):
    """Mencatat host SMB terbaru yang berhasil di-mount agar tracker auto-route sinkron."""
    clean_host = (host_val or "").strip().lower()
    if not clean_host:
        return
    with _auto_route_smb_lock:
        _auto_route_smb_tracker["server_id"] = server_id
        _auto_route_smb_tracker["mounted_host"] = clean_host
        _auto_route_smb_tracker["pending_host"] = ""
        _auto_route_smb_tracker["pending_since_ts"] = 0.0


SMB_MOUNT_FAILURE_COOLDOWN_SEC = 60.0
_smb_mount_failure_lock = threading.Lock()
_smb_mount_failure_cooldowns = {}  # key: server_id -> last failure monotonic ts
_VIRTUAL_ADAPTER_PATTERN = re.compile(
    r"(vethernet|virtual|vmware|hyper-v|loopback|teredo|isatap|npcap|tunnel|docker|wsl)",
    re.IGNORECASE,
)


def _is_virtual_adapter_name(name):
    """Menentukan apakah nama adapter jaringan lokal termasuk adapter virtual yang diabaikan."""
    return bool(name and _VIRTUAL_ADAPTER_PATTERN.search(str(name)))


def _is_backup_or_file_transfer_active():
    """Active-Transfer Path Freeze ala Zima Client v2.3.5: True bila sinkronisasi/backup atau trafik EasyTier aktif."""
    try:
        with _state_lock:
            if bool(_cached_state.get("sync_active")):
                return True
    except Exception:
        pass
    try:
        if easytier_manager and hasattr(easytier_manager, "easytier_instance"):
            if easytier_manager.easytier_instance.is_tunnel_traffic_active(window_sec=8.0):
                return True
    except Exception:
        pass
    return False


def _is_smb_mount_in_cooldown(server_id, now_mono=None, cooldown_sec=SMB_MOUNT_FAILURE_COOLDOWN_SEC):
    """Mencegah badai retry net.exe use ketika kredensial atau port SMB baru saja gagal."""
    sid = str(server_id or "__default__")
    now_m = float(now_mono if now_mono is not None else time.monotonic())
    with _smb_mount_failure_lock:
        fail_ts = float(_smb_mount_failure_cooldowns.get(sid) or 0.0)
        return bool(fail_ts > 0.0 and (now_m - fail_ts) < float(cooldown_sec))


def _record_smb_mount_outcome(server_id, success, now_mono=None):
    sid = str(server_id or "__default__")
    with _smb_mount_failure_lock:
        if success:
            _smb_mount_failure_cooldowns.pop(sid, None)
        else:
            _smb_mount_failure_cooldowns[sid] = float(now_mono if now_mono is not None else time.monotonic())


def clear_smb_mount_failure_cooldown(server_id=None):
    with _smb_mount_failure_lock:
        if server_id is None:
            _smb_mount_failure_cooldowns.clear()
        else:
            _smb_mount_failure_cooldowns.pop(str(server_id), None)


def _check_effective_smb_host_transition_for_server(
    srv,
    active_url,
    auto_mount_enabled=True,
    is_online=True,
    now_ts=None,
    spawn_async=True,
    transfer_active=None,
):
    """Menguji apakah host SMB efektif berpindah (rute auto atau Domain LAN<->VPN) dan memicu rebind ter-debounce."""
    if not srv or not active_url or not auto_mount_enabled or not is_online:
        return False, ""
    is_xfer = _is_backup_or_file_transfer_active() if transfer_active is None else bool(transfer_active)
    if is_xfer:
        logger_manager.log_debug("[SMB Lifecycle] Transfer backup/file aktif; membekukan jalur koneksi & menunda auto-route rebind.")
        return False, ""
    if _is_smb_mount_in_cooldown(srv.get("id")):
        return False, ""
    host_p, is_dom_p, zt_p = _resolve_smb_route_params(srv, active_url)
    eff_host = smb_mount_manager.resolve_smb_host(
        host_p,
        srv.get("connections", []),
        is_dom_p,
        zt_p,
        max_age_seconds=15,
    )
    should_rebind, new_host = _evaluate_auto_route_smb_transition(
        srv.get("id"),
        eff_host,
        now_ts=now_ts,
    )
    if should_rebind:
        logger_manager.log_info(
            f"[SMB Lifecycle] Transisi host SMB efektif terdeteksi stabil -> '{new_host}'; memicu rebind_storage_pipeline('auto_route_changed')."
        )
        if spawn_async:
            threading.Thread(
                target=rebind_storage_pipeline,
                args=("auto_route_changed",),
                daemon=True,
            ).start()
        else:
            rebind_storage_pipeline("auto_route_changed")
        return True, new_host
    return False, ""


def _should_unmount_on_offline_streak(
    raw_on,
    offline_streak,
    already_unmounted,
    threshold=SMB_OFFLINE_UNMOUNT_THRESHOLD,
    smb_port_alive=False,
    tunnel_traffic_active=False,
):
    """Menentukan apakah drive MyServer harus di-unmount satu kali setelah server offline beruntun."""
    return bool(
        (not raw_on)
        and (offline_streak >= threshold)
        and (not already_unmounted)
        and (not smb_port_alive)
        and (not tunnel_traffic_active)
    )


def _is_server_smb_port_alive(cfg=None, server=None, timeout=0.6):
    """Memeriksa apakah host SMB aktif untuk server masih melayani TCP port 445."""
    hosts = []
    with _auto_route_smb_lock:
        if _auto_route_smb_tracker.get("mounted_host"):
            hosts.append(str(_auto_route_smb_tracker["mounted_host"]).strip())
    for h in _collect_myserver_smb_hosts(cfg=cfg, server=server, include_all_servers=False):
        if h and h not in hosts:
            hosts.append(h)
    is_open_fn = getattr(smb_mount_manager, "is_port_open", None)
    if not callable(is_open_fn):
        return False
    for h in hosts:
        try:
            if is_open_fn(h, 445, timeout=timeout):
                return True
        except Exception:
            pass
    return False


def _handle_windows_power_event(event_type, now_ts=None, spawn_async=True):
    """Menangani event WM_POWERBROADCAST Windows (suspend -> unmount, resume -> dedup 5s + rebind 2.5s)."""
    global _last_power_resume_ts
    if event_type == PBT_APMSUSPEND:
        _unmount_myserver_smb_drives(
            reason="power_suspend",
            include_all_servers=True,
            include_easytier_subnet=True,
        )
        smb_mount_manager.invalidate_smb_host_cache()
        return "suspended"

    if event_type in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
        now = float(now_ts if now_ts is not None else time.time())
        with _power_resume_lock:
            if (now - float(_last_power_resume_ts)) < POWER_RESUME_DEDUP_SEC:
                return "resume_deduped"
            _last_power_resume_ts = now

        smb_mount_manager.invalidate_smb_host_cache()
        try:
            with _cached_active_route["lock"]:
                _cached_active_route["last_check"] = 0.0
        except Exception:
            pass

        def _delayed_resume_rebind():
            try:
                if spawn_async:
                    time.sleep(POWER_RESUME_REBIND_DELAY_SEC)
                cfg_now = config_manager.load_or_create_config()
                if bool(cfg_now.get("auto_mount_smb", True)):
                    rebind_storage_pipeline("power_resume")
            except Exception as _res_err:
                logger_manager.log_warning(f"[PowerMonitor] Gagal rebind pasca-resume: {_res_err}")

        if spawn_async:
            threading.Thread(target=_delayed_resume_rebind, daemon=True).start()
        else:
            _delayed_resume_rebind()
        return "resume_scheduled"

    return "ignored"


def _get_local_ipv4_snapshot():
    """Mengambil snapshot alamat IPv4 lokal antarmuka jaringan fisik secara non-blocking (mengabaikan virtual/APIPA)."""
    ips = set()
    try:
        import psutil
        addrs = psutil.net_if_addrs()
        for iface_name, iface_addrs in (addrs or {}).items():
            if _is_virtual_adapter_name(iface_name):
                continue
            for a in iface_addrs:
                if getattr(a, "family", None) == socket.AF_INET:
                    ip_v = str(getattr(a, "address", "") or "").strip()
                    if ip_v and not ip_v.startswith("127.") and not ip_v.startswith("169.254."):
                        ips.add(ip_v)
    except Exception:
        pass
    if not ips:
        try:
            hostname = socket.gethostname()
            _, _, addr_list = socket.gethostbyname_ex(hostname)
            for ip in addr_list:
                if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                    ips.add(ip)
        except Exception:
            pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        s.connect(("10.255.255.255", 1))
        local_ip = s.getsockname()[0]
        if local_ip and not local_ip.startswith("127.") and not local_ip.startswith("169.254."):
            ips.add(local_ip)
        s.close()
    except Exception:
        pass
    return sorted(ips)


def _handle_local_network_change(prev_ips, cur_ips):
    """Memvalidasi ulang cache host SMB dan rute aktif ketika himpunan IPv4 lokal berubah."""
    if set(prev_ips or ()) == set(cur_ips or ()):
        return False
    smb_mount_manager.invalidate_smb_host_cache()
    clear_smb_mount_failure_cooldown()
    _clear_backend_http_pool()
    try:
        with _cached_active_route["lock"]:
            _cached_active_route["last_check"] = 0.0
            _cached_active_route["generation"] = int(_cached_active_route.get("generation") or 0) + 1
    except Exception:
        pass
    logger_manager.log_info(
        f"[NetworkMonitor] Perubahan antarmuka jaringan terdeteksi ({len(prev_ips or [])} -> {len(cur_ips or [])} IP); cache rute & host SMB direset."
    )
    return True


def windows_power_monitor_loop():
    """Mendengarkan WM_POWERBROADCAST (termasuk Modern Standby S0ix) lewat hidden top-level window Win32."""
    global _active_power_wndproc_ref
    if sys.platform != "win32":
        return
    try:
        import ctypes.wintypes as wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT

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

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HANDLE),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HANDLE),
            ]

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM

        def _wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_POWERBROADCAST:
                try:
                    _handle_windows_power_event(int(wparam))
                except Exception:
                    pass
                return 1
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        _active_power_wndproc_ref = WNDPROC(_wnd_proc)
        h_inst = kernel32.GetModuleHandleW(None)
        cls_name = "MyServerPowerMonitorHiddenWindow"

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = _active_power_wndproc_ref
        wc.hInstance = h_inst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        # Hidden top-level window (hwndParent=None, dwStyle=0)
        hwnd = user32.CreateWindowExW(0, cls_name, cls_name, 0, 0, 0, 0, 0, None, None, h_inst, None)
        if not hwnd:
            return

        reg_suspend_fn = getattr(user32, "RegisterSuspendResumeNotification", None)
        if reg_suspend_fn is not None:
            try:
                reg_suspend_fn(hwnd, DEVICE_NOTIFY_WINDOW_HANDLE)
            except Exception:
                pass

        msg_struct = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg_struct), hwnd, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg_struct))
            user32.DispatchMessageW(ctypes.byref(msg_struct))
    except Exception as e:
        logger_manager.log_debug(f"[PowerMonitor] Loop berhenti: {e}")


def windows_network_change_monitor_loop():
    """Memantau perubahan alamat IPv4 lokal via Win32 NotifyAddrChange untuk invalidasi cepat."""
    if sys.platform != "win32":
        return
    prev_ips = _get_local_ipv4_snapshot()
    while True:
        try:
            iphlpapi = ctypes.windll.iphlpapi
            notify_fn = getattr(iphlpapi, "NotifyAddrChange", None)
            if callable(notify_fn):
                notify_fn(None, None)
                time.sleep(1.5)
            else:
                time.sleep(5.0)
        except Exception:
            time.sleep(5.0)
        try:
            cur_ips = _get_local_ipv4_snapshot()
            if _handle_local_network_change(prev_ips, cur_ips):
                prev_ips = cur_ips
        except Exception:
            pass

def update_route_resolver_loop():







    """







    Daemon latar belakang: menguji ketersediaan rute (Auto Route) setiap 10 detik.







    Jika server berpindah dari LAN ke Domain/ZeroTier (atau sebaliknya), cache segera diperbarui







    sehingga UI dan telemetri langsung mengikuti tanpa jeda.







    """







    while True:







        try:







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            eff_url_for_smb = ""
            if srv and srv.get("active_connection", "auto") == "auto":
                with _cached_active_route["lock"]:
                    probe_gen = int(_cached_active_route.get("generation") or 0)
                url, lbl = config_manager.resolve_target_connection(cfg, check_network=True, target_server=srv)
                with _cached_active_route["lock"]:
                    cur_gen = int(_cached_active_route.get("generation") or 0)
                    if cur_gen != probe_gen:
                        logger_manager.log_debug(f"[RouteResolver] Mengabaikan hasil probe rute usang (gen {probe_gen} != {cur_gen}).")
                        eff_url_for_smb = _cached_active_route.get("url") or ""
                    else:
                        eff_url_for_smb = url or ""
                        _cached_active_route["url"] = url
                        _cached_active_route["label"] = lbl
                        _cached_active_route["last_check"] = time.time()
                        _cached_active_route["server_id"] = srv.get("id")
                        _cached_active_route["active_conn"] = srv.get("active_connection", "auto")
                if eff_url_for_smb and eff_url_for_smb == (url or ""):
                    parsed = urllib.parse.urlparse(url)
                    ip_str = parsed.hostname or ""
                    route_url_shifted = False
                    with _state_lock:
                        if _cached_state.get("ip") != ip_str or _cached_state.get("server_url") != url.rstrip("/"):
                            route_url_shifted = True
                            _cached_state["ip"] = ip_str
                            _cached_state["server_url"] = url.rstrip("/")
                            _cached_state["route_name"] = "LAN Fisik" if "LAN" in lbl else ("ZeroTier P2P" if "ZeroTier" in lbl else "Domain / Internet")
                    if route_url_shifted:
                        smb_mount_manager.invalidate_smb_host_cache()
                        _clear_backend_http_pool()
            elif srv:
                eff_url_for_smb, _ = get_active_resolved_route(cfg)

            if srv and eff_url_for_smb:
                with _state_lock:
                    cur_on_smb = bool(_cached_state.get("is_online"))
                _check_effective_smb_host_transition_for_server(
                    srv,
                    eff_url_for_smb,
                    auto_mount_enabled=bool(cfg.get("auto_mount_smb", True)),
                    is_online=cur_on_smb,
                )







        except Exception as e:







            logger_manager.log_debug(f"[RouteResolver] Error in background resolver: {e}")







        with _state_lock:



            cur_online = _cached_state.get("is_online", True)



        time.sleep(3.0 if not cur_online else 8.0)























# ==============================================================================







# SYNTCHING REVOLUTION ENGINE & STATUS WORKER







# ==============================================================================















_syncthing_lock = threading.Lock()







_syncthing_cache = {







    "local": {







        "online": False,







        "device_id": "",







        "devices": [],







        "folders": [],







        "pending_devices": {},







        "metrics": {







            "active": False,







            "direction": "none",







            "percentage": 100.0,







            "completed_files": 0,







            "total_files": 0,







            "errors": 0,







            "in_speed": "0 B/s",







            "out_speed": "0 B/s",







            "state": "Idle",







        },







    },







    "server": {







        "online": False,







        "device_id": "",







        "devices": [],







        "folders": [],







        "pending_devices": {},







        "metrics": {







            "active": False,







            "direction": "none",







            "percentage": 100.0,







            "completed_files": 0,







            "total_files": 0,







            "errors": 0,







            "in_speed": "0 B/s",







            "out_speed": "0 B/s",







            "state": "Idle",







        },







    },







    "daemon": {







        "running": False,







        "port": "8384",







        "has_binary": False,







        "binary_path": "",







    },







    "paired": False,







    "last_update": 0,







}















_active_local_st_client = None







_active_srv_st_client = None







_active_local_st_key = None







_active_srv_st_key = None







_local_st_daemon = syncthing_manager.LocalSyncthingDaemon()























def get_local_syncthing_api_key(cfg=None):







    """Membaca API Key Syncthing lokal dari konfigurasi atau auto-detect dari config.xml."""







    if cfg:







        k = _dec_api_secret(cfg.get("local_syncthing", {}).get("api_key", ""))







        if k:







            return k















    possible_paths = [







        os.path.expandvars(r"%LOCALAPPDATA%\Syncthing\config.xml"),







        os.path.expandvars(r"%APPDATA%\Syncthing\config.xml"),







        os.path.join(config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else config_manager.get_base_dir(), "data", "syncthing", "config.xml"),
        os.path.join(config_manager.get_base_dir(), "data", "syncthing", "config.xml"),







        os.path.join(config_manager.get_base_dir(), "bin", "syncthing", "config.xml"),







    ]







    for xml_path in possible_paths:







        if os.path.exists(xml_path):







            try:







                import xml.etree.ElementTree as ET







                tree = ET.parse(xml_path)







                key_elem = tree.find(".//apikey")







                if key_elem is not None and key_elem.text and key_elem.text.strip():







                    found_key = key_elem.text.strip()







                    if cfg:







                        cfg.setdefault("local_syncthing", {})["api_key"] = found_key







                        _save_config_with_encrypted_secrets(cfg)







                    return found_key







            except Exception:







                pass







    return ""























def parse_speed_to_mbps(speed_str):







    """Mengonversi format kecepatan string Syncthing ke numeric MB/s float."""







    try:







        parts = speed_str.strip().split()







        if len(parts) >= 1:







            val = float(parts[0])







            unit = parts[1].upper() if len(parts) > 1 else "B/S"







            if "KB" in unit:







                return round(val / 1024.0, 2)







            elif "MB" in unit:







                return round(val, 2)







            elif "GB" in unit:







                return round(val * 1024.0, 2)







            elif "B" in unit:







                return round(val / (1024.0 * 1024.0), 3)







    except Exception:







        pass







    return 0.0























def syncthing_status_worker_loop():







    """Worker telemetri latar belakang Syncthing (Laptop & Server). Berjalan tiap 2.5s."""







    global _active_local_st_client, _active_srv_st_client







    global _active_local_st_key, _active_srv_st_key















    while True:







        try:







            cfg = config_manager.load_or_create_config()







            loc_cfg = cfg.get("local_syncthing", {})







            loc_port = loc_cfg.get("port", "8384")







            loc_key = get_local_syncthing_api_key(cfg)







            loc_key_tuple = (str(loc_port).strip(), str(loc_key).strip())















            # 1. Daemon binary detection & running state







            exe_path = _local_st_daemon._detect_syncthing_exe()







            has_binary = bool(exe_path and os.path.exists(exe_path))







            daemon_running = _local_st_daemon.is_running(port=loc_port)



            # Watchdog supervisor: auto-start on boot AND auto-respawn after unexpected exits/sleep
            # unless the user explicitly stopped Syncthing manually.
            global _st_last_respawn_ts, _st_respawn_fail_count, _st_healthy_since_ts
            if '_st_last_respawn_ts' not in globals():
                _st_last_respawn_ts = 0.0
            if '_st_respawn_fail_count' not in globals():
                _st_respawn_fail_count = 0
            if '_st_healthy_since_ts' not in globals():
                _st_healthy_since_ts = 0.0

            now_st = time.time()
            if daemon_running:
                if _st_healthy_since_ts <= 0.0:
                    _st_healthy_since_ts = now_st
                elif now_st - _st_healthy_since_ts >= 30.0:
                    _st_respawn_fail_count = 0
            else:
                _st_healthy_since_ts = 0.0
                manual_stopped = bool(getattr(_local_st_daemon, "manual_stopped", False))
                if has_binary and loc_cfg.get("auto_start", True) and not manual_stopped:
                    cooldown = 60.0 if _st_respawn_fail_count >= 3 else 15.0
                    if _st_last_respawn_ts == 0.0 or (now_st - _st_last_respawn_ts) >= cooldown:
                        _st_last_respawn_ts = now_st
                        is_initial = _st_respawn_fail_count == 0 and _st_healthy_since_ts == 0.0
                        if logger_manager and hasattr(logger_manager, "log_info"):
                            label = "Memulai daemon Syncthing lokal secara otomatis" if is_initial else "Watchdog me-restart daemon Syncthing lokal"
                            logger_manager.log_info(f"[CoreService] {label} (auto_start: True, port: {loc_port})...")
                        started_ok = bool(_local_st_daemon.start(custom_port=loc_port))
                        daemon_running = _local_st_daemon.is_running(port=loc_port) or started_ok
                        if daemon_running:
                            _st_respawn_fail_count = 0
                            _st_healthy_since_ts = now_st
                        else:
                            _st_respawn_fail_count += 1















            # 2. Local Syncthing Client







            if _active_local_st_client is None or _active_local_st_key != loc_key_tuple:







                _active_local_st_client = syncthing_manager.SyncthingClient(







                    host="127.0.0.1", port=loc_port, api_key=loc_key







                )







                _active_local_st_key = loc_key_tuple







            loc_client = _active_local_st_client















            loc_online = loc_client.is_online()







            loc_id = ""







            loc_devices = []







            loc_folders = []







            loc_pending = {}







            loc_metrics = {







                "active": False,







                "direction": "none",







                "percentage": 100.0,







                "completed_files": 0,







                "total_files": 0,







                "errors": 0,







                "in_speed": "0 B/s",







                "out_speed": "0 B/s",







                "state": "Idle",







            }















            if loc_online:







                loc_id = loc_client.get_my_id() or ""







                loc_metrics = loc_client.calculate_sync_metrics()







                if loc_key:
                    loc_devices = loc_client.get_devices()
                    loc_folders = loc_client.get_folders()
                    for _lf in loc_folders:
                        _fid = _lf.get("id", "")
                        if _fid:
                            _st = loc_client.get_folder_status(_fid) or {}
                            _lf["state"] = str(_st.get("state", "idle"))
                            _lf["error"] = str(_st.get("error", ""))
                            _lf["pullErrors"] = int(_st.get("pullErrors", 0) or 0)
                            _lf["needFiles"] = int(_st.get("needFiles", 0) or 0)
                            _lf["needBytes"] = int(_st.get("needBytes", 0) or 0)
                            _lf["inSyncFiles"] = int(_st.get("inSyncFiles", 0) or 0)
                            _lf["globalFiles"] = int(_st.get("globalFiles", 0) or 0)
                            _lf["receiveOnlyTotalItems"] = int(_st.get("receiveOnlyTotalItems", 0) or 0)
                            _g = _lf["globalFiles"]
                            _lf["percentage"] = int(round((_lf["inSyncFiles"] / _g) * 100)) if _g > 0 else 100
                    loc_pending = loc_client.get_pending_devices()
                    loc_pending_folders = loc_client.get_pending_folders()
                else:
                    loc_pending_folders = {}















            # 3. Server Syncthing Client (Dynamic Routing Aware)







            srv = config_manager.get_active_server(cfg)







            srv_online = False







            srv_id = ""







            srv_devices = []







            srv_folders = []







            srv_pending = {}







            srv_metrics = {







                "active": False,







                "direction": "none",







                "percentage": 100.0,







                "completed_files": 0,







                "total_files": 0,







                "errors": 0,







                "in_speed": "0 B/s",







                "out_speed": "0 B/s",







                "state": "Idle",







            }















            if srv:







                srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)







                if srv_host:







                    srv_key_tuple = (str(srv_host).strip(), str(srv_port).strip(), str(srv_key).strip(), bool(srv_https))







                    if _active_srv_st_client is None or _active_srv_st_key != srv_key_tuple:







                        _active_srv_st_client = syncthing_manager.SyncthingClient(







                            host=srv_host, port=srv_port, api_key=srv_key, use_https=srv_https







                        )







                        _active_srv_st_key = srv_key_tuple







                    srv_client = _active_srv_st_client















                    srv_online = srv_client.is_online()







                    if srv_online:







                        srv_id = srv_client.get_my_id() or ""







                        if srv_key:
                            srv_devices = srv_client.get_devices()
                            srv_folders = srv_client.get_folders()
                            for _sf in srv_folders:
                                _fid = _sf.get("id", "")
                                if _fid:
                                    _st = srv_client.get_folder_status(_fid) or {}
                                    _sf["state"] = str(_st.get("state", "idle"))
                                    _sf["error"] = str(_st.get("error", ""))
                                    _sf["pullErrors"] = int(_st.get("pullErrors", 0) or 0)
                                    _sf["needFiles"] = int(_st.get("needFiles", 0) or 0)
                                    _sf["needBytes"] = int(_st.get("needBytes", 0) or 0)
                                    _sf["inSyncFiles"] = int(_st.get("inSyncFiles", 0) or 0)
                                    _sf["globalFiles"] = int(_st.get("globalFiles", 0) or 0)
                                    _sf["receiveOnlyTotalItems"] = int(_st.get("receiveOnlyTotalItems", 0) or 0)
                                    _g = _sf["globalFiles"]
                                    _sf["percentage"] = int(round((_sf["inSyncFiles"] / _g) * 100)) if _g > 0 else 100
                            srv_pending = srv_client.get_pending_devices()
                            srv_pending_folders = srv_client.get_pending_folders()
                        else:
                            srv_pending_folders = {}







                        try:







                            srv_metrics = srv_client.calculate_sync_metrics()







                        except Exception:







                            pass















            # 4. Mutual pairing check







            paired = False







            if loc_id and srv_id:







                loc_has_srv = any(d.get("deviceID") == srv_id for d in loc_devices)







                srv_has_loc = any(d.get("deviceID") == loc_id for d in srv_devices)







                paired = loc_has_srv and srv_has_loc















            # 5. Atomically update _syncthing_cache







            with _syncthing_lock:







                _syncthing_cache["local"] = {







                    "online": loc_online,







                    "device_id": loc_id,







                    "devices": loc_devices,







                    "folders": loc_folders,







                    "pending_devices": loc_pending,
                    "pending_folders": locals().get("loc_pending_folders", {}),







                    "metrics": loc_metrics,







                }







                _syncthing_cache["server"] = {







                    "online": srv_online,







                    "device_id": srv_id,







                    "devices": srv_devices,







                    "folders": srv_folders,







                    "pending_devices": srv_pending,
                    "pending_folders": locals().get("srv_pending_folders", {}),







                    "metrics": srv_metrics,







                }







                _syncthing_cache["daemon"] = {







                    "running": daemon_running,







                    "port": str(loc_port),







                    "has_binary": has_binary,







                    "binary_path": exe_path or "",







                }







                _syncthing_cache["paired"] = paired







                _syncthing_cache["last_update"] = time.time()















            # 6. Salurkan ke _cached_state untuk Mini Tray metrics & header







            active_m = loc_metrics if loc_metrics.get("active") else srv_metrics







            sync_up_mb = parse_speed_to_mbps(active_m.get("out_speed", "0 B/s"))







            sync_down_mb = parse_speed_to_mbps(active_m.get("in_speed", "0 B/s"))







            with _state_lock:







                _cached_state["sync_up"] = sync_up_mb







                _cached_state["sync_down"] = sync_down_mb







                _cached_state["sync_active"] = active_m.get("active", False)







                _cached_state["sync_percentage"] = active_m.get("percentage", 100.0)







                _cached_state["syncthing_pending_count"] = len(loc_pending) + len(srv_pending)







                _cached_state["syncthing_local_online"] = loc_online







                _cached_state["syncthing_server_online"] = srv_online







                _cached_state["syncthing_paired"] = paired















        except Exception as e:







            logger_manager.log_error(f"[SyncthingWorker] Error in status worker loop: {e}")















        time.sleep(2.5)























def get_target_server_for_task(cfg, folder_id, fallback_to_active=True):

    """Mencari dictionary server tujuan untuk task tertentu berdasarkan mapping di config."""

    if not cfg:

        cfg = config_manager.load_or_create_config()

    if not folder_id:

        return config_manager.get_active_server(cfg) if fallback_to_active else None



    explicit_sid = cfg.get("sync_task_servers", {}).get(folder_id)

    if explicit_sid:

        for s in cfg.get("servers", []):

            if isinstance(s, dict) and s.get("id") == explicit_sid:

                return s



    for s in cfg.get("servers", []):

        if isinstance(s, dict) and folder_id in s.get("sync_task_owners", {}):

            return s



    if fallback_to_active:

        return config_manager.get_active_server(cfg)

    return None





def get_syncthing_tasks_list():



    """Mengembalikan daftar jalur backup (Sync Tasks) dengan pemetaan kepemilikan, server target, dan progres."""



    cfg = config_manager.load_or_create_config()



    srv = config_manager.get_active_server(cfg)



    active_srv_id = srv.get("id", "") if srv else ""



    active_srv_name = srv.get("name", "Server Utama") if srv else "Server Utama"



    owners = srv.get("sync_task_owners", {}) if srv else {}







    all_servers = cfg.get("servers", [])



    server_by_name = {}



    for s in all_servers:



        if isinstance(s, dict):



            s_name = s.get("name", "").strip().lower()



            if s_name:



                server_by_name[s_name] = s







    with _syncthing_lock:



        local_folders = list(_syncthing_cache["local"]["folders"])



        server_folders = list(_syncthing_cache["server"]["folders"])



        local_devices = list(_syncthing_cache["local"].get("devices", []))



        active_srv_device_id = _syncthing_cache["server"].get("device_id") or _syncthing_cache["server"].get("my_id", "")



        local_device_id = _syncthing_cache["local"].get("device_id") or _syncthing_cache["local"].get("my_id", "")



        loc_client = _active_local_st_client







    dev_name_map = {}



    for d in local_devices:



        did = d.get("deviceID") or d.get("id")



        dname = d.get("name") or ""



        if did:



            dev_name_map[did] = dname







    server_map = {sf.get("id"): sf for sf in server_folders}



    tasks = []







    for f in local_folders:



        fid = f.get("id")



        if not fid:



            continue



        flabel = f.get("label") or fid



        fpath = f.get("path", "")



        ftype = f.get("type", "sendonly")



        fpaused = f.get("paused", False)







        comp_pct = 100.0



        need_files = 0



        need_bytes = 0



        if loc_client and _syncthing_cache["local"]["online"]:



            try:



                comp = loc_client.get_completion(folder_id=fid)



                comp_pct = round(comp.get("completion", 100.0), 1)



                need_files = comp.get("needFiles", 0)



                need_bytes = comp.get("needBytes", 0)



            except Exception:



                pass







        srv_match = server_map.get(fid, {})



        srv_path = srv_match.get("path", "")

        if not srv_path:

            srv_path = cfg.get("sync_task_server_paths", {}).get(fid, "")



        owner_profile = owners.get(fid, "Semua")







        folder_devs = [d.get("deviceID") or d.get("id") for d in f.get("devices", []) if isinstance(d, dict)]



        remote_dev_ids = [d for d in folder_devs if d and d != local_device_id]







        is_active_server = False



        target_server_name = active_srv_name



        target_server_id = active_srv_id







        target_srv = get_target_server_for_task(cfg, fid, fallback_to_active=False)

        if target_srv:

            target_server_id = target_srv.get("id", "")

            target_server_name = target_srv.get("name", "")

            is_active_server = (target_server_id == active_srv_id)

            owner_profile = target_srv.get("sync_task_owners", {}).get(fid, "Semua")

        elif bool(srv_match) or (active_srv_device_id and active_srv_device_id in remote_dev_ids):

            is_active_server = True

            target_server_name = active_srv_name

            target_server_id = active_srv_id

            owner_profile = owners.get(fid, "Semua")

        else:



            found_other = False



            for rem_did in remote_dev_ids:



                dev_label = dev_name_map.get(rem_did, "")



                if dev_label:



                    match_s = server_by_name.get(dev_label.strip().lower())



                    if match_s:



                        target_server_name = match_s.get("name", dev_label)



                        target_server_id = match_s.get("id", "")



                        is_active_server = (target_server_id == active_srv_id)



                        found_other = True



                        break



                    else:



                        target_server_name = dev_label



                        target_server_id = ""



                        is_active_server = False



                        found_other = True



                        break



            if not found_other:



                if len(all_servers) <= 1:



                    is_active_server = True



                    target_server_name = active_srv_name



                    target_server_id = active_srv_id



                else:



                    is_active_server = False



                    target_server_name = "Server Lain"



                    target_server_id = ""







        tasks.append({



            "id": fid,



            "label": flabel,



            "localPath": fpath,



            "serverPath": srv_path,



            "type": ftype,



            "paused": fpaused,



            "completion": comp_pct,



            "needFiles": need_files,



            "needBytes": need_bytes,



            "owner": owner_profile,



            "existsOnServer": bool(srv_match) or bool(srv_path) or (fid in cfg.get("sync_task_servers", {})),



            "isActiveServer": is_active_server,



            "targetServerName": target_server_name,



            "targetServerId": target_server_id,



        })







    return tasks























def create_sync_task_route(local_path="", task_label="", server_path="", sync_mode="sendonly", target_server_id=None):







    """Membuat jalur backup baru menghubungkan direktori laptop ke server dengan auto-.stignore."""







    try:







        cfg = config_manager.load_or_create_config()







        cur_l = cfg.get("language", "en")



        srv = None

        if target_server_id:

            for s in cfg.get("servers", []):

                if isinstance(s, dict) and s.get("id") == target_server_id:

                    srv = s

                    break

        if not srv:

            srv = config_manager.get_active_server(cfg)

        if not srv:

            return {"success": False, "error": "Server tujuan tidak ditemukan atau tidak aktif."}















        loc_cfg = cfg.get("local_syncthing", {})







        loc_key = get_local_syncthing_api_key(cfg)







        srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)















        if not loc_key:







            return {"success": False, "error": "REST API Key Syncthing Laptop belum tersedia. Pastikan Syncthing lokal sudah menyala."}







        if not srv_key or not srv_host:







            return {"success": False, "error": "REST API Key Syncthing Server belum dikonfigurasi. Silakan klik tombol 'API Server' di atas untuk memasukkan REST API Key."}















        loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_cfg.get("port", "8384"), loc_key)







        srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)















        if not loc_client.is_online():







            return {"success": False, "error": "Syncthing Laptop lokal sedang offline. Silakan nyalakan daemon lokal terlebih dahulu."}







        if not srv_client.is_online():







            return {"success": False, "error": f"Syncthing Server ({srv_host}:{srv_port}) tidak merespons. Pastikan Syncthing di server ZimaOS aktif."}















        sel_folder = (local_path or "").strip()







        if not sel_folder:







            sel_folder = dialog_helper.prompt_choose_folder(







                "Pilih Folder di Laptop yang Ingin Dicadangkan ke Server" if cur_l == "id" else "Select Local Folder to Backup to Server"







            )







            if not sel_folder or not os.path.exists(sel_folder):







                return {"cancelled": True}















        if not os.path.exists(sel_folder):







            return {"success": False, "error": f"Direktori lokal '{sel_folder}' tidak ditemukan di Laptop."}















        folder_name = os.path.basename(os.path.normpath(sel_folder)) or "Backup"







        slug_id = re.sub(r'[^a-zA-Z0-9_-]', '', folder_name.lower().replace(' ', '-'))







        if not slug_id:







            slug_id = "backup"







        final_id = f"task-{slug_id}-{int(time.time()) % 10000}"















        if not task_label:







            task_label = folder_name







        if not server_path:







            server_path = f"/DATA/Backups/{folder_name}"















        if sync_mode == "sendonly":







            loc_type = "sendonly"







            srv_type = "receiveonly"







            mode_desc = "Mirroring (Send Only)"







        else:







            loc_type = "sendreceive"







            srv_type = "sendreceive"







            mode_desc = "2-Way (Send & Receive)"















        # Tulis perlindungan .stignore default







        stignore_path = os.path.join(sel_folder, ".stignore")







        if not os.path.exists(stignore_path):







            try:







                default_ignore = (







                    "(?d)(?i)desktop.ini\n"







                    "(?d)(?i)thumbs.db\n"







                    "(?d)(?i)$recycle.bin\n"







                    "(?d)(?i)System Volume Information\n"







                    "(?d)(?i).DS_Store\n"







                    "(?d)(?i)*.tmp\n"







                    "(?d)(?i)~*\n"







                )







                with open(stignore_path, "w", encoding="utf-8") as f_ign:







                    f_ign.write(default_ignore)







            except Exception:







                pass















        laptop_id = loc_client.get_my_id()







        server_id = srv_client.get_my_id()







        if not laptop_id or not server_id:







            return {"success": False, "error": "Gagal membaca Device ID Syncthing dari Laptop atau Server."}















        loc_client.add_device(server_id, srv.get("name", "Server"))







        srv_client.add_device(laptop_id, "Laptop")















        clean_local_path = os.path.normpath(sel_folder).replace("\\", "/")







        clean_server_path = server_path.rstrip("/")















        ok_loc = loc_client.add_folder(final_id, task_label, clean_local_path, folder_type=loc_type, remote_device_ids=[server_id])







        ok_srv = srv_client.add_folder(final_id, task_label, clean_server_path, folder_type=srv_type, remote_device_ids=[laptop_id])

















        if not ok_srv:

            try:

                for _ in range(6):

                    time.sleep(1.5)

                    c_f, b_f = srv_client._send_request(f"/rest/config/folders/{urllib.parse.quote(final_id)}", method="GET", timeout=6.0)

                    if c_f == 200 and isinstance(b_f, dict) and b_f.get("id") == final_id:

                        ok_srv = True

                        break

            except Exception:

                pass

        if not ok_loc:

            try:

                for _ in range(5):

                    time.sleep(1.0)

                    c_f, b_f = loc_client._send_request(f"/rest/config/folders/{urllib.parse.quote(final_id)}", method="GET", timeout=5.0)

                    if c_f == 200 and isinstance(b_f, dict) and b_f.get("id") == final_id:

                        ok_loc = True

                        break

            except Exception:

                pass



        if ok_loc and ok_srv:







            try:







                fresh_cfg = config_manager.load_or_create_config()







                target_id = srv.get("id") if srv else target_server_id

                s_cur = None

                if target_id:

                    for s in fresh_cfg.get("servers", []):

                        if isinstance(s, dict) and s.get("id") == target_id:

                            s_cur = s

                            break

                    fresh_cfg.setdefault("sync_task_servers", {})[final_id] = target_id

                    fresh_cfg.setdefault("sync_task_server_paths", {})[final_id] = clean_server_path

                if not s_cur:

                    s_cur = config_manager.get_active_server(fresh_cfg)







                if s_cur:







                    act_p = s_cur.get("active_profile", "Admin")







                    task_owners = s_cur.setdefault("sync_task_owners", {})







                    task_owners[final_id] = act_p







                    config_manager.save_config(fresh_cfg)







            except Exception:







                pass















            loc_client.force_rescan()







            srv_client.force_rescan()







            logger_manager.log_info(f"[Syncthing] Jalur [{mode_desc}] '{task_label}' berhasil dibuat! Sinkronisasi dimulai.")







            return {"success": True, "task_id": final_id, "label": task_label, "mode": mode_desc}







        else:







            return {"success": False, "error": f"Gagal mendaftarkan folder ke Syncthing (Laptop: {ok_loc}, Server: {ok_srv})."}







    except Exception as exc:







        logger_manager.log_error(f"[Syncthing] Gagal membuat jalur backup: {traceback.format_exc()}")







        return {"success": False, "error": f"Gagal membuat jalur backup: {str(exc)}"}























def prompt_local_syncthing_setup(cfg=None):







    """Membuka dialog konfigurasi port dan API Key Syncthing laptop lokal."""







    global _active_local_st_client, _active_local_st_key







    if cfg is None:







        cfg = config_manager.load_or_create_config()







    cur_l = cfg.get("language", "en")







    loc_cfg = cfg.setdefault("local_syncthing", {"enabled": True, "port": "8384", "api_key": "", "auto_start": True})















    title = "Local Syncthing (Laptop)" if cur_l == "en" else "Syncthing Lokal (Laptop)"







    msg = (







        "Configure local port and REST API Key (Optional, can be configured later):"







        if cur_l == "en"







        else "Konfigurasi port lokal dan API Key REST (Opsional, dapat diisi nanti):"







    )







    lbl1 = "Local Port (default: 8384):" if cur_l == "en" else "Port Lokal (default: 8384):"







    lbl2 = "API Key:" if cur_l == "en" else "API Key:"















    res = dialog_helper.run_powershell_dialog("two_inputs", title, msg, lbl1, loc_cfg.get("port", "8384"), lbl2, _dec_api_secret(loc_cfg.get("api_key", "")))







    if res.get("status") == "ok":







        loc_cfg["port"] = res.get("val1", "").strip() or "8384"







        loc_cfg["api_key"] = res.get("val2", "").strip()







        _save_config_with_encrypted_secrets(cfg)







        



        _active_local_st_client = None







        _active_local_st_key = None







        logger_manager.log_info(f"[Syncthing] API Key Laptop berhasil diperbarui (Port: {loc_cfg['port']}).")







        return True







    return False























def prompt_backup_app_setup(srv_target=None):







    """Membuka dialog konfigurasi rute ganda dan API Key Syncthing Server."""







    global _active_srv_st_client, _active_srv_st_key







    cfg = config_manager.load_or_create_config()







    cur_l = cfg.get("language", "en")







    srv = srv_target if srv_target else config_manager.get_active_server(cfg)







    if not srv:







        return False







    srv_name = srv.get("name", "Server")







    b_app = srv.setdefault(







        "backup_app",







        {







            "route_mode": "auto",







            "lan_mode": "inherit",







            "lan_ip": "",







            "lan_port": "8384",







            "wan_url": "",







            "api_key": "",







        },







    )







    title = (







        f"Configure Remote Backup ({srv_name})"







        if cur_l == "en"







        else f"Konfigurasi Backup Server ({srv_name})"







    )







    cur_route_mode = b_app.get("route_mode", "auto")







    cur_lan_mode = b_app.get("lan_mode", "inherit")







    cur_lan_ip = b_app.get("lan_ip", "")







    cur_lan_port = str(b_app.get("lan_port", "8384")) or "8384"







    cur_wan_url = b_app.get("wan_url", "")







    cur_key = _dec_api_secret(b_app.get("api_key", ""))















    res = dialog_helper.run_powershell_dialog(







        "config_backup_dual_dialog",







        title,







        srv_name,







        cur_lan_mode,







        cur_lan_ip,







        cur_lan_port,







        cur_wan_url,







        cur_key,







        cur_route_mode,







    )







    if res.get("status") == "ok":







        b_app["route_mode"] = res.get("routeMode", "auto")







        b_app["lan_mode"] = res.get("lanMode", "inherit")







        b_app["lan_ip"] = res.get("lanIp", "").strip()







        b_app["lan_port"] = res.get("lanPort", "").strip() or "8384"







        b_app["wan_url"] = res.get("wanUrl", "").strip()







        b_app["api_key"] = res.get("apiKey", "").strip()







        _save_config_with_encrypted_secrets(cfg)







        



        _active_srv_st_client = None







        _active_srv_st_key = None







        logger_manager.log_info(f"[Syncthing] API Key Server berhasil diperbarui ({srv_name}: {b_app['lan_port']}).")







        return True







    return False























def execute_backup_dialog(target_file=""):
    """Membuat arsip backup ZIP konfigurasi dan data aplikasi tanpa cache browser secara atomik."""
    cfg_obj = config_manager.load_or_create_config()
    cur_l = cfg_obj.get("language", "en")
    now_str = time.strftime("%Y%m%d_%H%M%S")
    default_name = f"MyServer_Backup_{now_str}.zip"
    dest_zip = (target_file or "").strip()

    if not dest_zip:
        title = "Save Application Backup (.zip)" if cur_l == "en" else "Simpan Cadangan Data Aplikasi (.zip)"
        dest_zip = dialog_helper.prompt_save_zip(title, default_name)
        if not dest_zip:
            return {"cancelled": True}

    if not dest_zip.lower().endswith(".zip"):
        dest_zip = f"{dest_zip}.zip"

    base_dir = config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else config_manager.get_base_dir()
    cfg_file = os.path.join(base_dir, "config.json")
    data_dir = os.path.join(base_dir, "data")
    dest_abs = os.path.abspath(dest_zip)
    tmp_zip = f"{dest_abs}.tmp"
    files_count = 0

    try:
        dest_parent = os.path.dirname(dest_abs)
        if dest_parent:
            os.makedirs(dest_parent, exist_ok=True)

        if not os.path.exists(cfg_file):
            config_manager.save_config(cfg_obj)

        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            if os.path.exists(cfg_file):
                zf.write(cfg_file, "config.json")
                files_count += 1
            else:
                zf.writestr("config.json", json.dumps(cfg_obj, indent=4))
                files_count += 1

            if os.path.exists(data_dir):
                for root, dirs, files in os.walk(data_dir):
                    dirs[:] = [d for d in dirs if d not in ("EBWebView", "__pycache__")]
                    rel_root = os.path.relpath(root, base_dir)
                    if "EBWebView" in rel_root or "__pycache__" in rel_root:
                        continue
                    for f in files:
                        if f.endswith((".tmp", ".log", ".lock", ".dmp")):
                            continue
                        full_p = os.path.join(root, f)
                        full_abs = os.path.abspath(full_p)
                        if full_abs in (dest_abs, os.path.abspath(tmp_zip)):
                            continue
                        rel_p = os.path.relpath(full_p, base_dir).replace("\\", "/")
                        try:
                            zf.write(full_p, rel_p)
                            files_count += 1
                        except Exception:
                            pass

            meta = {
                "format": "myserver-zip-v2",
                "app_version": APP_VERSION_NUMBER,
                "created_at": now_str,
                "files_count": files_count,
            }
            zf.writestr("backup_meta.json", json.dumps(meta, indent=2))

        with zipfile.ZipFile(tmp_zip, "r") as zcheck:
            if zcheck.testzip() is not None or "config.json" not in zcheck.namelist():
                raise ValueError("Arsip ZIP cadangan gagal verifikasi integritas.")

        os.replace(tmp_zip, dest_abs)
        logger_manager.log_info(f"[Backup] Cadangan berhasil disimpan ke {dest_abs} ({files_count} berkas)")
        return {
            "success": True,
            "file": os.path.basename(dest_abs),
            "path": dest_abs,
            "filesCount": files_count,
        }
    except Exception as e:
        try:
            if os.path.exists(tmp_zip):
                os.remove(tmp_zip)
        except Exception:
            pass
        logger_manager.log_error(f"[Backup] Gagal membuat cadangan: {e}")
        return {"success": False, "error": str(e)}























def execute_restore_dialog(target_file="", skip_confirm=False):
    """Memvalidasi dan memulihkan data aplikasi dari arsip ZIP dengan rollback otomatis jika gagal."""
    cur_l = config_manager.load_or_create_config().get("language", "en")
    backup_zip = (target_file or "").strip()

    if not backup_zip:
        title = "Select MyServer Backup File (.zip)" if cur_l == "en" else "Pilih Berkas Cadangan MyServer (.zip)"
        backup_zip = dialog_helper.prompt_choose_zip(title)
        if not backup_zip:
            return {"cancelled": True}

    if not os.path.exists(backup_zip) or not zipfile.is_zipfile(backup_zip):
        return {"success": False, "error": "Berkas yang dipilih bukan berkas ZIP yang valid."}

    cfg_entry = None
    try:
        with zipfile.ZipFile(backup_zip, "r") as zf:
            if zf.testzip() is not None:
                return {"success": False, "error": "Arsip ZIP cadangan rusak atau tidak lengkap."}
            for n in zf.namelist():
                norm_n = n.replace("\\", "/")
                if norm_n == "config.json" or norm_n.endswith("/config.json"):
                    cfg_entry = n
                    break
    except Exception as e:
        return {"success": False, "error": f"Gagal membaca arsip ZIP: {e}"}

    if not cfg_entry:
        return {"success": False, "error": "Berkas cadangan tidak valid (config.json tidak ditemukan)."}

    try:
        with zipfile.ZipFile(backup_zip, "r") as zf:
            raw_cfg_bytes = zf.read(cfg_entry)
            new_cfg_obj = json.loads(raw_cfg_bytes.decode("utf-8"))
        if not isinstance(new_cfg_obj, dict):
            raise ValueError("Format config.json bukan JSON Object yang valid.")
    except Exception as e:
        return {"success": False, "error": f"Berkas config.json dalam cadangan rusak: {e}"}

    if not skip_confirm:
        confirm_title = "Confirm Restore" if cur_l == "en" else "Konfirmasi Pemulihan"
        confirm_msg = (
            "Restore all data from this backup?\n\n• Server settings and accounts will be restored.\n• Existing sessions and data will be overwritten.\n• The application will restart automatically."
            if cur_l == "en"
            else "Pulihkan seluruh data dari cadangan ini?\n\n• Pengaturan server dan seluruh akun akan dipulihkan.\n• Sesi login dan data yang ada saat ini akan ditimpa.\n• Aplikasi akan ditutup dan dibuka ulang secara otomatis."
        )
        if not dialog_helper.prompt_confirm(confirm_title, confirm_msg):
            return {"cancelled": True}

    app_dir = os.path.abspath(config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else config_manager.get_base_dir())
    cfg_path = os.path.join(app_dir, "config.json")
    cfg_tmp_path = os.path.join(app_dir, "config.json.restore.tmp")
    bak_path = os.path.join(app_dir, "config.json.bak")
    cfg_prefix = os.path.dirname(cfg_entry.replace("\\", "/")).strip("/")
    bak_created = False
    restored_files = 0

    try:
        if os.path.exists(cfg_path):
            shutil.copy2(cfg_path, bak_path)
            bak_created = True

        with open(cfg_tmp_path, "w", encoding="utf-8") as f:
            json.dump(new_cfg_obj, f, indent=4)
            f.flush()
            os.fsync(f.fileno())
        os.replace(cfg_tmp_path, cfg_path)
        restored_files += 1

        with zipfile.ZipFile(backup_zip, "r") as zf:
            for member in zf.infolist():
                m_name = member.filename.replace("\\", "/")
                if m_name == cfg_entry.replace("\\", "/") or "EBWebView" in m_name or m_name.endswith("/"):
                    continue
                rel_name = m_name
                if cfg_prefix and rel_name.startswith(cfg_prefix + "/"):
                    rel_name = rel_name[len(cfg_prefix) + 1:]
                if not rel_name or rel_name == "backup_meta.json":
                    continue
                clean_m = os.path.normpath(rel_name).lstrip("/\\")
                if not clean_m or clean_m.startswith("..") or os.path.isabs(clean_m):
                    continue
                dest_path = os.path.abspath(os.path.join(app_dir, clean_m))
                if os.path.commonpath([app_dir, dest_path]) != app_dir:
                    continue
                try:
                    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                    with zf.open(member) as s_file, open(dest_path, "wb") as d_file:
                        shutil.copyfileobj(s_file, d_file)
                    restored_files += 1
                except Exception:
                    pass

        if hasattr(config_manager, "invalidate_cache"):
            config_manager.invalidate_cache()
        logger_manager.log_info(f"[Restore] Berhasil memulihkan {restored_files} berkas. Menjadwalkan restart aplikasi...")

        def _restart_soon():
            time.sleep(1.0)
            try:
                creationflags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0
                if getattr(sys, "frozen", False):
                    gui_exe = get_gui_executable_path()
                    if gui_exe and os.path.isfile(gui_exe):
                        try:
                            subprocess.Popen([gui_exe], cwd=os.path.dirname(gui_exe), creationflags=creationflags)
                        except OSError as popen_err:
                            if sys.platform == "win32" and getattr(popen_err, "winerror", None) == 740:
                                ctypes.windll.shell32.ShellExecuteW(None, "runas", gui_exe, None, os.path.dirname(gui_exe), 1)
                            else:
                                raise
                    else:
                        logger_manager.log_error("[Restore] GUI executable tidak ditemukan; membatalkan restart headless.")
                else:
                    subprocess.Popen([sys.executable, os.path.abspath(__file__)], cwd=app_dir, creationflags=creationflags)
            except Exception as e:
                logger_manager.log_error(f"[Restore] Gagal restart: {e}")
            os._exit(0)

        if not os.environ.get("MYSERVER_DISABLE_RESTORE_EXIT"):
            threading.Thread(target=_restart_soon, daemon=True).start()

        return {
            "success": True,
            "file": os.path.basename(backup_zip),
            "restoredFiles": restored_files,
            "rollbackFile": "config.json.bak",
            "restarting": True,
        }
    except Exception as err:
        rolled_back = False
        try:
            if os.path.exists(cfg_tmp_path):
                os.remove(cfg_tmp_path)
            if bak_created and os.path.exists(bak_path):
                shutil.copy2(bak_path, cfg_path)
                if hasattr(config_manager, "invalidate_cache"):
                    config_manager.invalidate_cache()
                rolled_back = True
        except Exception:
            pass
        logger_manager.log_error(f"[Restore] Gagal memulihkan cadangan (rolled_back={rolled_back}): {err}")
        return {"success": False, "rolledBack": rolled_back, "error": str(err)}























class MIB_IF_ROW2(ctypes.Structure):







    _fields_ = [







        ("InterfaceLuid", ctypes.c_uint64),







        ("InterfaceIndex", wintypes.DWORD),







        ("InterfaceGuid", ctypes.c_byte * 16),







        ("Alias", wintypes.WCHAR * 257),







        ("Description", wintypes.WCHAR * 257),







        ("PhysicalAddressLength", wintypes.DWORD),







        ("PhysicalAddress", ctypes.c_byte * 32),







        ("PermanentPhysicalAddress", ctypes.c_byte * 32),







        ("Mtu", wintypes.DWORD),







        ("Type", wintypes.DWORD),







        ("TunnelType", ctypes.c_int),







        ("MediaType", ctypes.c_int),







        ("PhysicalMediumType", ctypes.c_int),







        ("AccessType", ctypes.c_int),







        ("DirectionType", ctypes.c_int),







        ("InterfaceAndOperStatusFlags", ctypes.c_byte),







        ("OperStatus", ctypes.c_int),







        ("AdminStatus", ctypes.c_int),







        ("MediaConnectState", ctypes.c_int),







        ("NetworkGuid", ctypes.c_byte * 16),







        ("ConnectionType", ctypes.c_int),







        ("TransmitLinkSpeed", ctypes.c_uint64),







        ("ReceiveLinkSpeed", ctypes.c_uint64),







        ("InOctets", ctypes.c_uint64),







        ("InUcastPkts", ctypes.c_uint64),







        ("InNUcastPkts", ctypes.c_uint64),







        ("InDiscards", ctypes.c_uint64),







        ("InErrors", ctypes.c_uint64),







        ("InUnknownProtos", ctypes.c_uint64),







        ("InUcastOctets", ctypes.c_uint64),







        ("InMulticastOctets", ctypes.c_uint64),







        ("InBroadcastOctets", ctypes.c_uint64),







        ("OutOctets", ctypes.c_uint64),







        ("OutUcastPkts", ctypes.c_uint64),







        ("OutNUcastPkts", ctypes.c_uint64),







        ("OutDiscards", ctypes.c_uint64),







        ("OutErrors", ctypes.c_uint64),







        ("OutUcastOctets", ctypes.c_uint64),







        ("OutMulticastOctets", ctypes.c_uint64),







        ("OutBroadcastOctets", ctypes.c_uint64),







        ("OutQLen", ctypes.c_uint64),







    ]























class MIB_IF_TABLE2(ctypes.Structure):







    _fields_ = [("NumEntries", wintypes.ULONG)]























def get_network_speeds():







    """Mengembalikan (download_kb_s, upload_kb_s) via Windows GetIfTable2 (64-bit modern Vista-Win11 API)."""







    global _last_net_bytes, _last_speed_result







    if sys.platform != "win32":







        return 0.0, 0.0















    try:







        table_ptr = ctypes.POINTER(MIB_IF_TABLE2)()







        if ctypes.windll.iphlpapi.GetIfTable2(ctypes.byref(table_ptr)) != 0:







            return _last_speed_result















        num = table_ptr.contents.NumEntries







        row_size = ctypes.sizeof(MIB_IF_ROW2)







        base_addr = ctypes.cast(table_ptr, ctypes.c_void_p).value + 8







        tot_in = 0







        tot_out = 0















        for i in range(num):







            row = MIB_IF_ROW2.from_address(base_addr + i * row_size)







            flags = row.InterfaceAndOperStatusFlags







            filter_if = (flags >> 1) & 1







            # OperStatus == 1 (IfOperStatusUp), bukan filter interface, dan tipe ethernet (6) atau 802.11 WiFi (71)







            if row.OperStatus == 1 and filter_if == 0 and (row.Type in (6, 71)):







                if not row.Description.startswith("WAN Miniport"):







                    tot_in += row.InOctets







                    tot_out += row.OutOctets















        ctypes.windll.iphlpapi.FreeMibTable(table_ptr)















        now = time.time()







        if _last_net_bytes["time"] > 0 and now > _last_net_bytes["time"]:







            dt = now - _last_net_bytes["time"]







            diff_in = max(0, tot_in - _last_net_bytes["in"]) / dt / 1024.0







            diff_out = max(0, tot_out - _last_net_bytes["out"]) / dt / 1024.0







            _last_speed_result = (round(diff_in, 1), round(diff_out, 1))















        _last_net_bytes = {"in": tot_in, "out": tot_out, "time": now}







        return _last_speed_result







    except Exception as e:







        logger_manager.log_error(f"[CoreService] Gagal menghitung kecepatan jaringan: {e}")







    return _last_speed_result































# ----------------------------------------------------------------------







# Background In-Memory SMB Drive Cache (Optimasi Latensi 0 ms)







# ----------------------------------------------------------------------







_backend_disks_usage_lock = threading.Lock()
_cached_backend_disks_usage = {}
_last_backend_disks_bg_fetch_ts = 0.0


def _update_backend_disks_usage_cache(server_id, disks_list):
    """Menyimpan cache kapasitas REST (/api/v1/storage/disks) untuk _scan_live_drives_now() tanpa probe Win32 SMB."""
    if not disks_list or not isinstance(disks_list, list):
        return
    now_ts = time.time()
    sid = str(server_id or "").strip()
    with _backend_disks_usage_lock:
        for d in disks_list:
            if not isinstance(d, dict):
                continue
            d_name = str(d.get("name") or "").strip().lower()
            if not d_name:
                continue
            tot_b = int(d.get("total_bytes", 0) or 0)
            used_b = int(d.get("used_bytes", 0) or 0)
            raw_free = d.get("free_bytes", None)
            free_b = int(raw_free) if raw_free is not None else max(tot_b - used_b, 0)
            is_rem = bool(d.get("is_remote", False))
            if tot_b > 0:
                _cached_backend_disks_usage[(sid, d_name)] = (tot_b, max(free_b, 0), now_ts, is_rem)


def _maybe_refresh_backend_disks_usage_bg(min_interval_sec=30.0):
    """Menyegarkan cache kapasitas REST Backend di latar belakang bila mode 'backend' aktif."""
    global _last_backend_disks_bg_fetch_ts
    now_ts = time.time()
    if (now_ts - _last_backend_disks_bg_fetch_ts) < float(min_interval_sec):
        return
    try:
        with _state_lock:
            is_on = bool(_cached_state.get("is_online", False))
        if not is_on or not config_manager:
            return
        cfg = config_manager.load_or_create_config()
        srv = config_manager.get_active_server(cfg)
        if not srv:
            return
        smb_cfg = config_manager.get_server_smb_source_config(srv)
        if smb_cfg.get("source") != "backend":
            return
        if not (smb_cfg.get("access_token") or smb_cfg.get("hasCredentials")):
            return
        srv_id = str(srv.get("id") or "").strip()
        backend_url = _get_active_server_backend_url(cfg, target_server_id=srv_id) or ""
        if not backend_url:
            return
        _last_backend_disks_bg_fetch_ts = now_ts
        d_code, d_data, _ = _backend_authenticated_request(
            backend_url, "/api/v1/storage/disks", smb_cfg, srv_id, method="GET"
        )
        if d_code == 200 and isinstance(d_data, dict):
            _update_backend_disks_usage_cache(srv_id, d_data.get("disks") or [])
    except Exception:
        pass


def _unpack_explorer_result(res):
    """Menormalkan kembalian open_drive_in_explorer / open_unc_root_in_explorer menjadi tuple (ok, msg)."""
    if isinstance(res, tuple):
        ok = bool(res[0]) if len(res) > 0 else False
        msg = str(res[1] or "") if len(res) > 1 else ""
        return ok, msg
    return bool(res), ""


def _scan_live_drives_now():







    """Memindai seluruh drive huruf Windows secara komprehensif."""







    drives = []



    seen_shares = set()

    smb_cfg_scan = {"source": "zimaos", "allowed_disks": []}
    try:
        cfg_scan = config_manager.load_or_create_config() if config_manager else {}
        srv_scan = config_manager.get_active_server(cfg_scan) if config_manager else None
        if srv_scan and hasattr(config_manager, "get_server_smb_source_config"):
            smb_cfg_scan = config_manager.get_server_smb_source_config(srv_scan)
    except Exception:
        pass







    if sys.platform == "win32":



        with _state_lock:



            srv_online = bool(_cached_state.get("is_online", False))



            cached_parts = list(_cached_state.get("storage_partitions", []) or [])







        # Kumpulkan identitas server aktif & server lain secara dinamis (Nol Hardcode)



        active_server_identities = set()



        other_server_identities = set()



        srv = None



        try:



            cfg = config_manager.load_or_create_config()



            srv = config_manager.get_active_server(cfg)



            if srv:



                active_server_identities.add("127.0.0.1")



                active_server_identities.add("localhost")



                if srv.get("name"):



                    active_server_identities.add(str(srv["name"]).strip().lower())



                if srv.get("zerotier_virtual_ip"):



                    active_server_identities.add(str(srv["zerotier_virtual_ip"]).strip().lower())



                if srv.get("easytier_virtual_ip"):



                    active_server_identities.add(str(srv["easytier_virtual_ip"]).strip().lower())



                for c in srv.get("connections", []):



                    if isinstance(c, dict) and c.get("url"):



                        h = c["url"].replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()



                        if h:



                            active_server_identities.add(h)



                try:



                    active_u, _ = get_active_resolved_route(cfg)



                    if active_u:



                        h = active_u.replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()



                        if h:



                            active_server_identities.add(h)



                except Exception:



                    pass

                try:
                    rem_ip = get_active_remote_ip(srv, cfg)
                    if rem_ip:
                        h_rem = str(rem_ip).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
                        if h_rem:
                            active_server_identities.add(h_rem)
                except Exception:
                    pass

                try:
                    host_lock = getattr(smb_mount_manager, "_smb_host_cache_lock", None)
                    if host_lock is not None:
                        with host_lock:
                            resolved_smb_h = (getattr(smb_mount_manager, "_cached_resolved_smb_host", {}) or {}).get("resolved")
                    else:
                        resolved_smb_h = (getattr(smb_mount_manager, "_cached_resolved_smb_host", {}) or {}).get("resolved")
                    if resolved_smb_h:
                        h_res = str(resolved_smb_h).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
                        if h_res:
                            active_server_identities.add(h_res)
                except Exception:
                    pass







                for other_srv in cfg.get("servers", []):



                    if isinstance(other_srv, dict) and other_srv.get("id") != srv.get("id"):



                        if other_srv.get("name"):



                            other_server_identities.add(str(other_srv["name"]).strip().lower())



                        if other_srv.get("zerotier_virtual_ip"):



                            other_server_identities.add(str(other_srv["zerotier_virtual_ip"]).strip().lower())



                        if other_srv.get("easytier_virtual_ip"):



                            other_server_identities.add(str(other_srv["easytier_virtual_ip"]).strip().lower())



                        for c in other_srv.get("connections", []):



                            if isinstance(c, dict) and c.get("url"):



                                h = c["url"].replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()



                                if h:



                                    other_server_identities.add(h)



        except Exception as e:
            logger_manager.log_debug(f"[LiveDrives] Gagal mengumpulkan identitas server: {e}")

        try:
            alias_fn = getattr(smb_mount_manager, "get_active_1219_aliases", None)
            aliases_1219 = alias_fn() if callable(alias_fn) else {}
            for av in (aliases_1219 or {}).values():
                if av and str(av).strip():
                    active_server_identities.add(str(av).strip().lower())
        except Exception:
            pass

        logical_bitmask = 0xFFFFFFFF
        try:
            get_drv_fn = getattr(ctypes.windll.kernel32, "GetLogicalDrives", None)
            if callable(get_drv_fn):
                raw_mask = get_drv_fn()
                if isinstance(raw_mask, int) and not isinstance(raw_mask, bool):
                    logical_bitmask = raw_mask
        except Exception:
            logical_bitmask = 0xFFFFFFFF

        for i in range(25, 2, -1):
            if not (logical_bitmask & (1 << i)):
                continue
            d = f"{chr(65 + i)}:"
            try:
                if ctypes.windll.kernel32.GetDriveTypeW(d + "\\") == 4:







                    buf = ctypes.create_unicode_buffer(512)







                    size = ctypes.c_ulong(512)







                    res = ctypes.windll.mpr.WNetGetConnectionW(d, buf, ctypes.byref(size))







                    unc = buf.value if res == 0 else ""







                    clean_unc = unc.replace("/", "\\").rstrip("\\")







                    # Filter identitas server aktif: abaikan drive milik server lain



                    if clean_unc.startswith("\\\\"):



                        unc_parts = clean_unc.lstrip("\\").split("\\")



                        unc_host = unc_parts[0].strip().lower() if unc_parts else ""



                        if unc_host:



                            if other_server_identities and unc_host in other_server_identities and unc_host not in active_server_identities:



                                continue



                            if active_server_identities and unc_host not in active_server_identities:



                                is_zt = zerotier_manager.is_zerotier_ip(unc_host) if hasattr(zerotier_manager, "is_zerotier_ip") else False

                                is_et_active = False
                                if unc_host.startswith("10.126.126.") and easytier_manager:
                                    try:
                                        et_mgr = easytier_manager.get_easytier_manager()
                                        if et_mgr and et_mgr.is_running():
                                            mgr_rid = str(et_mgr.get_remote_id() or "").strip().lower()
                                            srv_rid = str(srv.get("remote_id") or "").strip().lower() if isinstance(srv, dict) else ""
                                            if not srv_rid or not mgr_rid or srv_rid == mgr_rid:
                                                is_et_active = True
                                    except Exception:
                                        pass

                                if not is_zt and not is_et_active:



                                    continue







                    share_name = clean_unc.split("\\")[-1] if "\\" in clean_unc else (clean_unc or f"Share {d}")



                    share_key = share_name.strip().lower()

                    if smb_cfg_scan.get("source") == "backend":
                        scan_role = str(smb_cfg_scan.get("role") or "user").strip().lower()
                        allowed_scan_keys = {
                            str(x).strip().lower()
                            for x in (smb_cfg_scan.get("allowed_disks") or [])
                            if str(x).strip()
                        }
                        if (allowed_scan_keys or scan_role not in ("admin", "root")) and share_key not in allowed_scan_keys:
                            continue

                    if share_key in seen_shares:



                        continue







                    tot = 0
                    fr = 0
                    is_rem_drive = False
                    if smb_cfg_scan.get("source") == "backend":
                        scan_srv_id = str((srv_scan or {}).get("id") or "").strip()
                        with _backend_disks_usage_lock:
                            b_ent = _cached_backend_disks_usage.get((scan_srv_id, share_key))
                            if b_ent and len(b_ent) >= 2:
                                tot, fr = int(b_ent[0]), int(b_ent[1])
                                is_rem_drive = bool(b_ent[3]) if len(b_ent) >= 4 else False
                    else:
                        for cp in cached_parts:
                            if not isinstance(cp, dict):
                                continue
                            cp_raw = str(cp.get("raw_name") or cp.get("name") or "").strip().lower()
                            cp_drv = str(cp.get("drive_letter") or "").strip().upper()
                            if (cp_drv == d or cp_raw == share_key or cp_raw.startswith(share_key + " (")) and int(cp.get("total_bytes", 0)) > 0:
                                tot = int(cp.get("total_bytes", 0))
                                used_b = int(cp.get("used_bytes", 0))
                                fr = max(tot - used_b, 0)
                                is_rem_drive = bool(cp.get("is_remote", False))
                                break







                    used_pct = int(round(((tot - fr) / tot) * 100)) if tot > 0 else 0



                    seen_shares.add(share_key)







                    drives.append({







                        "letter": chr(65 + i),







                        "name": share_name,







                        "free": format_bytes_size(fr),







                        "total": format_bytes_size(tot),







                        "usedPct": used_pct,







                        "mounted": True,







                        "totalBytes": tot,







                        "usedBytes": max(tot - fr, 0),
                        "isRemote": is_rem_drive,







                    })







            except Exception:







                pass







    if smb_cfg_scan.get("source") == "backend":
        try:
            used_letters = {
                str(item.get("letter", "")).rstrip(":").upper()
                for item in drives
                if isinstance(item, dict)
            }
            avail_pool = [
                str(lt).rstrip(":").upper()
                for lt in (smb_mount_manager.get_available_drive_letters() or [])
                if str(lt).rstrip(":").upper() not in used_letters
            ]
            srv_id_scan = str((srv_scan or {}).get("id") or "")
            for disk_name in (smb_cfg_scan.get("allowed_disks") or []):
                d_clean = str(disk_name).strip()
                if not d_clean:
                    continue
                d_key = d_clean.lower()
                if d_key in seen_shares:
                    continue
                with _backend_disks_usage_lock:
                    cached_u = _cached_backend_disks_usage.get((srv_id_scan, d_key))
                if cached_u and len(cached_u) >= 4 and bool(cached_u[3]):
                    continue
                seen_shares.add(d_key)
                next_letter = avail_pool.pop(0) if avail_pool else "–"
                if next_letter != "–":
                    used_letters.add(next_letter)
                drives.append({
                    "letter": next_letter,
                    "name": d_clean,
                    "free": "–",
                    "total": "–",
                    "usedPct": 0,
                    "mounted": False,
                })
        except Exception:
            pass

    if not drives:







        try:







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            avail_letter = smb_mount_manager.get_available_drive_letter() or "Z"



            srv_name = srv.get("name", "") if srv else ""



            display_name = srv_name or (config_manager.t("primary_storage", cfg.get("language", "en")) if hasattr(config_manager, "t") else "Storage")



            drives.append({







                "letter": avail_letter,







                "name": display_name,







                "free": "–",







                "total": "–",







                "usedPct": 0,







                "mounted": False







            })







        except Exception:







            pass







    return drives























_drives_cache_initialized = False


def update_drives_cache_loop():







    """Latar belakang daemon: memperbarui cache drive memori setiap 6 detik tanpa memblokir request UI."""







    global _cached_live_drives, _drives_cache_initialized







    # Scan langsung di startup







    try:







        init_drives = _scan_live_drives_now()







        with _drives_cache_lock:







            _cached_live_drives = init_drives
            _drives_cache_initialized = True







    except Exception:







        pass















    last_bitmask = None
    last_srv_id = None
    last_smb_src = None
    last_scan_ts = time.monotonic()

    while True:

        try:

            time.sleep(6)

            _maybe_refresh_backend_disks_usage_bg()

            cur_bitmask = None
            cur_srv_id = None
            cur_smb_src = None
            if sys.platform == "win32":
                try:
                    get_drv_fn = getattr(ctypes.windll.kernel32, "GetLogicalDrives", None)
                    if callable(get_drv_fn):
                        raw_m = get_drv_fn()
                        if isinstance(raw_m, int) and not isinstance(raw_m, bool):
                            cur_bitmask = raw_m
                except Exception:
                    cur_bitmask = None
            try:
                cfg_chk = config_manager.load_or_create_config() if config_manager else {}
                srv_chk = config_manager.get_active_server(cfg_chk) if config_manager else None
                cur_srv_id = srv_chk.get("id") if srv_chk else None
                if srv_chk and hasattr(config_manager, "get_server_smb_source_config"):
                    cur_smb_src = (config_manager.get_server_smb_source_config(srv_chk) or {}).get("source", "zimaos")
            except Exception:
                pass

            now_m = time.monotonic()
            with _drives_cache_lock:
                cache_empty = not _drives_cache_initialized
            should_rescan = (
                cache_empty
                or cur_bitmask is None
                or cur_bitmask != last_bitmask
                or cur_srv_id != last_srv_id
                or cur_smb_src != last_smb_src
                or (now_m - last_scan_ts) >= 30.0
            )
            if not should_rescan:
                continue

            new_drives = _scan_live_drives_now()
            last_bitmask = cur_bitmask
            last_srv_id = cur_srv_id
            last_smb_src = cur_smb_src
            last_scan_ts = time.monotonic()

            with _drives_cache_lock:

                _cached_live_drives = new_drives
                _drives_cache_initialized = True







        except Exception as e:







            logger_manager.log_debug(f"[CoreService] Cache update error: {e}")























def refresh_drives_cache_immediately():







    """Trigger update cache segera di background thread."""







    def _run():







        global _cached_live_drives







        try:







            time.sleep(0.3)







            new_drives = _scan_live_drives_now()







            with _drives_cache_lock:







                _cached_live_drives = new_drives







        except Exception:







            pass







    threading.Thread(target=_run, daemon=True).start()























def get_live_drives_list(force=False):







    """Mengembalikan daftar drive SMB remote langsung dari cache RAM (latensi 0 ms)."""







    global _cached_live_drives



    if not force:



        with _drives_cache_lock:



            if _cached_live_drives:



                return list(_cached_live_drives)



    new_drives = _scan_live_drives_now()



    with _drives_cache_lock:



        _cached_live_drives = new_drives



    return list(new_drives)























def get_primary_mounted_share():







    """Mengembalikan (share_name, drive_letter) untuk partisi SMB utama yang terpasang."""







    drives = get_live_drives_list()







    for d in drives:







        if d.get("mounted"):







            return d.get("name"), f"{d.get('letter')}:"







    return None, None























_smb_pipeline_lock = threading.Lock()



_pending_rebind_lock = threading.Lock()



_pending_rebind_reason = None
_pending_rebind_pre_unmounted = False
_pending_rebind_gen = None
_smb_pipeline_gen_lock = threading.Lock()
_smb_pipeline_gen = 0
_smb_active_abort_event = None
_smb_suppressed_until_ts = 0.0

_AUTO_REBIND_REASONS = (
    "partial_retry",
    "switch_server_retry",
    "server_recovered",
    "startup_auto",
    "auto_route_changed",
)
_USER_PRIORITY_REBIND_REASONS = (
    "switch_server",
    "profile_switch",
    "switch_route",
    "switch_source_backend",
    "switch_source_zimaos",
    "manual",
    "mount_all",
)


def _cancel_partial_retry_timer():
    """Membatalkan timer retry SMB yang tertunda agar tidak bentrok dengan perpindahan aktif."""
    global _partial_retry_timer
    try:
        with _partial_retry_lock:
            if _partial_retry_timer is not None:
                try:
                    _partial_retry_timer.cancel()
                except Exception:
                    pass
                _partial_retry_timer = None
    except NameError:
        pass


def _bump_smb_pipeline_epoch(suppress_auto_sec=0.0, clear_pending_auto=True):
    """Menaikkan epoch pipeline SMB dan memicu pembatalan instan mount_all yang sedang berjalan."""
    global _smb_pipeline_gen, _smb_suppressed_until_ts, _pending_rebind_reason, _pending_rebind_pre_unmounted, _pending_rebind_gen
    _cancel_partial_retry_timer()
    with _smb_pipeline_gen_lock:
        _smb_pipeline_gen += 1
        new_gen = _smb_pipeline_gen
        if _smb_active_abort_event is not None:
            try:
                _smb_active_abort_event.set()
            except Exception:
                pass
        if suppress_auto_sec and float(suppress_auto_sec) > 0:
            _smb_suppressed_until_ts = max(_smb_suppressed_until_ts, time.time() + float(suppress_auto_sec))
    if clear_pending_auto:
        with _pending_rebind_lock:
            if _pending_rebind_reason in _AUTO_REBIND_REASONS:
                _pending_rebind_reason = None
                _pending_rebind_pre_unmounted = False
                _pending_rebind_gen = None
    return new_gen


def _is_smb_auto_suppressed():
    """Mengembalikan True bila auto-recovery SMB sedang disupresi karena perpindahan server/akun aktif."""
    with _smb_pipeline_gen_lock:
        return time.time() < float(_smb_suppressed_until_ts or 0.0)











_last_zt_sync_times = {}



_zt_sync_lock = threading.Lock()











def sync_server_zerotier_ip(server_id, client=None):



    """



    Menemukan dan menyinkronkan zerotier_virtual_ip untuk server tertentu dari REST API ZimaOS



    (/v2/zimaos/zt/info). 100% Murni Dinamis - Zero Hardcoded.



    Aman, non-blocking, dengan throttle 10 menit jika sudah memiliki IP.



    """



    global _last_zt_sync_times



    if not server_id:



        return ""







    cfg = config_manager.load_or_create_config()



    target_srv = None



    for s in cfg.get("servers", []):



        if isinstance(s, dict) and s.get("id") == server_id:



            target_srv = s



            break







    if not target_srv:



        return ""







    cur_vip = (target_srv.get("zerotier_virtual_ip") or "").strip()



    cur_nwid = (target_srv.get("zerotier_network_id") or target_srv.get("remote_id") or "").strip().lower()



    now = time.time()







    with _zt_sync_lock:



        last_t = _last_zt_sync_times.get(server_id, 0)



        if cur_vip and (now - last_t < 600.0):



            return cur_vip







    metrics_client = client



    if metrics_client is None:



        try:



            active_u, _ = get_active_resolved_route(cfg)



            metrics_client = get_cached_metrics_client(target_srv, active_u)



        except Exception:



            pass







    if metrics_client is None:



        return cur_vip







    try:



        if hasattr(metrics_client, "is_server_reachable") and not metrics_client.is_server_reachable():



            return cur_vip







        info = metrics_client.fetch_zerotier_network_info()



        if not info or not isinstance(info, dict):



            return cur_vip







        remote_nwid = str(info.get("network_id", "")).strip().lower()



        remote_ip = str(info.get("remote_ipv4", "")).strip()







        valid_ip = False



        if remote_ip:



            try:



                ip_obj = ipaddress.ip_address(remote_ip)



                if isinstance(ip_obj, ipaddress.IPv4Address) and not ip_obj.is_loopback:



                    valid_ip = True



            except ValueError:



                valid_ip = False







        updated = False



        if not cur_nwid and remote_nwid and zerotier_manager.validate_network_id(remote_nwid):



            target_srv["zerotier_network_id"] = remote_nwid



            cur_nwid = remote_nwid



            updated = True



        elif cur_nwid and remote_nwid and cur_nwid != remote_nwid:



            logger_manager.log_warning(



                f"[ZeroTier Sync] Remote ID server ({remote_nwid}) berbeda dari konfigurasi lokal ({cur_nwid}). Melewati update IP."



            )



            return cur_vip







        if valid_ip and remote_ip != cur_vip:



            logger_manager.log_info(



                f"[ZeroTier Sync] Server '{target_srv.get('name')}' memperbarui Virtual IP ZeroTier: '{cur_vip}' -> '{remote_ip}'"



            )



            target_srv["zerotier_virtual_ip"] = remote_ip



            cur_vip = remote_ip



            updated = True







        if updated:



            config_manager.save_config(cfg)







        with _zt_sync_lock:



            _last_zt_sync_times[server_id] = now







        return cur_vip



    except Exception as e:



        logger_manager.log_debug(f"[ZeroTier Sync] Catatan sinkronisasi IP: {e}")



        return cur_vip











def _is_domain_or_wan_host(host_str):



    """



    Memeriksa apakah host merupakan Domain FQDN publik atau IP WAN publik



    (memerlukan redirect SMB ke ZeroTier IP karena port 445 diblokir ISP/Cloudflare).



    """



    if not host_str:



        return False



    clean = str(host_str).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()



    if not clean or clean in ("localhost", "127.0.0.1", "::1") or clean.endswith(".local") or clean.endswith(".lan"):



        return False



    try:



        ip = ipaddress.ip_address(clean)



        if ip.is_loopback:



            return False



        if zerotier_manager.is_zerotier_ip(clean):



            return False



        if ip in ipaddress.ip_network("100.64.0.0/10"):



            return False



        if ip.is_private:



            return False



        return True



    except ValueError:



        return True











def _resolve_smb_route_params(srv, active_u):



    """Mengembalikan tuple (host, is_domain_route, zt_ip) untuk parameter SMB."""



    parsed = urllib.parse.urlparse(active_u) if active_u else None



    host = (parsed.hostname if parsed else "") or "127.0.0.1"



    is_domain = _is_domain_or_wan_host(host)



    zt_ip = get_active_remote_ip(srv) if isinstance(srv, dict) else ""



    return host, is_domain, zt_ip











def _try_heal_backend_smb_mode(backend_url, smb_cfg, srv_id, username, password):
    """Best-effort memastikan Backend smbd aktif di port 445 saat smb_source == 'backend'."""
    if not backend_url or not (
        (smb_cfg or {}).get("access_token") or (smb_cfg or {}).get("hasCredentials")
    ):
        return False
    try:
        st_code, st_data, _ = _backend_authenticated_request(
            backend_url, "/api/v1/smb/status", smb_cfg, srv_id, method="GET"
        )
        if st_code != 200 or not isinstance(st_data, dict):
            return False
        remote_mode = str(st_data.get("mode") or "").strip().lower()
        remote_running = st_data.get("running", True)
        if remote_mode == "backend" and remote_running is not False:
            return False
        logger_manager.log_info(
            f"[SMB Pipeline] Backend SMB mode terdeteksi '{remote_mode or 'unknown'}' "
            f"(running={remote_running}); menyembuhkan mode ke 'backend'..."
        )
        mode_payload = {"mode": "backend"}
        if username:
            mode_payload["username"] = username
        if password:
            mode_payload["password"] = password
        m_status, _, _ = _backend_authenticated_request(
            backend_url,
            "/api/v1/smb/mode",
            smb_cfg,
            srv_id,
            method="POST",
            json_body=mode_payload,
        )
        return m_status == 200
    except Exception as exc:
        logger_manager.log_debug(f"[SMB Pipeline] Gagal menyembuhkan mode SMB Backend: {exc}")
        return False


def rebind_storage_pipeline(
    reason="manual",
    force_refresh=True,
    pre_unmounted=False,
    expected_gen=None,
    ignore_cooldown=False,
    allow_soft_mode=True,
):







    """Pipeline atomik dan tersinkronisasi untuk Storage SMB:







    1. Unmount seluruh drive SMB aktif (smb_mount_manager.unmount_all_smb_shares).







    2. Deep Purge seluruh sesi kredensial Windows (NET USE \\host /DELETE /Y & WNetCancelConnection2W).







    3. Tunggu 0.5s agar Windows OS melepaskan handle secara bersih.







    4. Ambil kredensial akun aktif baru dari config.json.







    5. Pasang ulang semua share disk ke huruf drive Windows yang tersedia (Z:, Y:, dst.).







    """



    global _pending_rebind_reason, _pending_rebind_pre_unmounted, _pending_rebind_gen
    global _last_mounted_server_id, _partial_retry_timer, _smb_active_abort_event, _cached_live_drives

    with _smb_pipeline_gen_lock:
        if expected_gen is not None and int(expected_gen) != int(_smb_pipeline_gen):
            logger_manager.log_info(f"[SMB Pipeline] Melewati pemicu usang '{reason}' (gen={expected_gen} != {_smb_pipeline_gen}).")
            return []

    if not _smb_pipeline_lock.acquire(blocking=False):
        with _pending_rebind_lock:
            if expected_gen is not None and int(expected_gen) != int(_smb_pipeline_gen):
                return []
            if _pending_rebind_reason in _USER_PRIORITY_REBIND_REASONS and reason not in _USER_PRIORITY_REBIND_REASONS:
                logger_manager.log_debug(
                    f"[SMB Pipeline] Mengabaikan pemicu '{reason}' karena '{_pending_rebind_reason}' sudah antre."
                )
                return []
            _pending_rebind_reason = reason
            _pending_rebind_pre_unmounted = bool(pre_unmounted)
            _pending_rebind_gen = expected_gen
        _set_smb_sync_state(True, reason=reason, message="Menjadwalkan sinkronisasi partisi SMB...")
        logger_manager.log_info(f"[SMB Pipeline] Menjadwalkan ulang pemicu '{reason}' setelah pipeline aktif selesai.")
        return []

    local_abort_ev = threading.Event()
    with _smb_pipeline_gen_lock:
        if expected_gen is not None and int(expected_gen) != int(_smb_pipeline_gen):
            try:
                _smb_pipeline_lock.release()
            except Exception:
                pass
            return []
        pipeline_gen = _smb_pipeline_gen
        _smb_active_abort_event = local_abort_ev

    srv = None
    should_schedule_followup = False
    followup_delay = 3.5
    followup_reason = "partial_retry"
    try:
        _set_smb_sync_state(True, reason=reason, message="Menyinkronkan partisi penyimpanan SMB...")
        logger_manager.log_info(f"[SMB Pipeline] Memulai sinkronisasi storage (Pemicu: {reason})...")

        def _is_pipeline_aborted():
            return local_abort_ev.is_set() or (int(pipeline_gen) != int(_smb_pipeline_gen))

        if _is_pipeline_aborted():
            return []

        cfg = config_manager.load_or_create_config()
        srv = config_manager.get_active_server(cfg)
        if not srv:
            return []

        cur_srv_id_pipeline = srv.get("id")
        server_switched_since_mount = bool(
            _last_mounted_server_id and cur_srv_id_pipeline and _last_mounted_server_id != cur_srv_id_pipeline
        )
        soft_mode = bool(allow_soft_mode) and (reason in ("startup_auto", "server_recovered")) and not server_switched_since_mount

        if soft_mode:
            active_hosts = _collect_myserver_smb_hosts(cfg=cfg, server=srv, include_all_servers=False)
            foreign_unmounted = _unmount_myserver_smb_drives(
                reason=f"pipeline:{reason}:foreign",
                cfg=cfg,
                server=srv,
                include_all_servers=True,
                include_easytier_subnet=True,
                exclude_hosts=active_hosts,
            )
            if foreign_unmounted:
                logger_manager.log_info(f"[SMB Pipeline] Melepaskan {foreign_unmounted} drive milik server lain sebelum pemulihan.")
            logger_manager.log_info("[SMB Pipeline] Mode non-destruktif: drive sehat dipertahankan, hanya melengkapi yang belum terpasang.")
        elif not pre_unmounted:
            unmounted_count = _unmount_myserver_smb_drives(
                reason=f"pipeline:{reason}",
                cfg=cfg,
                server=srv,
                include_all_servers=True,
                include_easytier_subnet=True,
            )
            logger_manager.log_info(f"[SMB Pipeline] Berhasil melepaskan {unmounted_count} drive lama.")

















        active_u, _ = get_active_resolved_route(cfg)

        if not soft_mode and not pre_unmounted:
            all_hosts = set()
            for c in srv.get("connections", []):
                if isinstance(c, dict) and c.get("url"):
                    h = c["url"].replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
                    if h:
                        all_hosts.add(h)
            if srv.get("zerotier_virtual_ip"):
                all_hosts.add(str(srv["zerotier_virtual_ip"]).strip())
            if srv.get("easytier_virtual_ip"):
                all_hosts.add(str(srv["easytier_virtual_ip"]).strip())
            if active_u:
                active_h = _extract_host_from_url(active_u)
                if active_h:
                    all_hosts.add(active_h)

            smb_mount_manager.clear_smb_share_cache()
            smb_mount_manager.purge_smb_sessions(all_hosts, notify_explorer=False)
            time.sleep(0.5)















        smb_cfg = config_manager.get_server_smb_source_config(srv)
        smb_source = smb_cfg.get("source", "zimaos")
        conns = srv.get("connections", [])
        host, is_domain, zt_ip = _resolve_smb_route_params(srv, active_u)
        backend_url = ""
        resolved_b_host = ""
        on_token_refreshed_cb = None
        if smb_source == "backend":
            u_val = smb_cfg.get("username", "")
            p_val = smb_cfg.get("password", "")
            auth_token = smb_cfg.get("access_token", "")
            raw_backend_url = _get_active_server_backend_url(cfg, target_server_id=srv.get("id")) or ""
            resolved_b_host = ""
            try:
                resolved_b_host = smb_mount_manager.resolve_smb_host(host, conns, is_domain, zt_ip) or ""
            except Exception:
                resolved_b_host = ""
            if raw_backend_url:
                backend_url = smb_mount_manager._normalize_backend_api_url(
                    raw_backend_url, fallback_host=resolved_b_host
                )
                b_host = _extract_host_from_url(backend_url)
                if (
                    _is_wan_host_safe(b_host)
                    and resolved_b_host
                    and not _is_wan_host_safe(resolved_b_host)
                ):
                    backend_url = _format_backend_url(resolved_b_host, 8080)
                elif (
                    b_host
                    and resolved_b_host
                    and not _is_wan_host_safe(resolved_b_host)
                    and b_host.lower() != resolved_b_host.lower()
                ):
                    try:
                        b_parsed = urllib.parse.urlparse(backend_url)
                        b_port = b_parsed.port or (443 if b_parsed.scheme == "https" else 80)
                    except Exception:
                        b_port = 8080
                    if (
                        not smb_mount_manager.is_port_open(b_host, b_port, timeout=0.6)
                        and smb_mount_manager.is_port_open(resolved_b_host, 8080, timeout=0.6)
                    ):
                        backend_url = _format_backend_url(resolved_b_host, 8080)
                        with _backend_url_cache_lock:
                            _backend_url_cache.pop(srv.get("id") or "default", None)
                        logger_manager.log_info(
                            f"[SMB Pipeline] Backend URL '{b_host}:{b_port}' tidak terjangkau; beralih ke host SMB aktif '{backend_url}'."
                        )
            elif active_u:
                backend_url = smb_mount_manager._normalize_backend_api_url(
                    active_u, fallback_host=resolved_b_host
                )
            elif resolved_b_host:
                backend_url = _format_backend_url(resolved_b_host, 8080)

            target_srv_id = srv.get("id")
            on_token_refreshed_cb = (
                lambda tok, data, sid=target_srv_id: _persist_refreshed_backend_token(sid, tok, data)
            )
        else:
            act_p = srv.get("active_profile", "Admin")
            creds = config_manager.get_server_credentials(srv, act_p)
            u_val = creds.get("username", "")
            p_val = creds.get("password", "")

            # Gunakan kembali token metrics client aktif & sinkronkan ZeroTier IP
            auth_token = ""
            try:
                client = get_cached_metrics_client(srv, active_u)
                if client is not None:
                    if not client.token:
                        client.authenticate()
                    auth_token = client.token or ""
                    sync_server_zerotier_ip(srv.get("id"), client=client)
                    cfg = config_manager.load_or_create_config()
                    srv = config_manager.get_active_server(cfg) or srv
            except Exception:
                pass
            host, is_domain, zt_ip = _resolve_smb_route_params(srv, active_u)

        auto_mount_reason = reason in ("startup_auto", "server_recovered", "auto_route_changed")
        if auto_mount_reason and not ignore_cooldown and srv and _is_smb_mount_in_cooldown(srv.get("id")):
            logger_manager.log_debug(f"[SMB Pipeline] Melewati '{reason}' karena server {srv.get('id')} dalam masa cooldown kegagalan mount.")
            return []

        if _is_pipeline_aborted():
            logger_manager.log_info(f"[SMB Pipeline] Sinkronisasi '{reason}' dibatalkan sebelum mount.")
            return []

        known_srv_hosts = _collect_myserver_smb_hosts(cfg, srv, include_all_servers=True)
        mount_kwargs = {
            "host": host,
            "username": u_val,
            "password": p_val,
            "server_connections": conns,
            "is_domain_route": is_domain,
            "zerotier_ip": zt_ip,
            "auth_token": auth_token,
            "base_url": (active_u or "").rstrip("/"),
            "force_refresh": True,
            "smb_source": smb_source,
            "backend_url": backend_url,
            "on_token_refreshed": on_token_refreshed_cb,
            "known_server_hosts": known_srv_hosts,
        }
        try:
            import inspect as _insp
            if "abort_check" in _insp.signature(smb_mount_manager.mount_all_smb_shares).parameters:
                mount_kwargs["abort_check"] = _is_pipeline_aborted
        except Exception:
            mount_kwargs["abort_check"] = _is_pipeline_aborted

        res = smb_mount_manager.mount_all_smb_shares(**mount_kwargs)
        logger_manager.log_info(f"[SMB Pipeline] Hasil pemasangan ulang ({reason}): {res}")
        if _is_pipeline_aborted():
            logger_manager.log_info(f"[SMB Pipeline] Sinkronisasi '{reason}' dibatalkan saat/setelah mount; hasil diabaikan.")
            return res
        mount_ok = bool(isinstance(res, tuple) and res[0])
        if (
            not mount_ok
            and smb_source == "backend"
            and backend_url
            and (smb_cfg.get("access_token") or smb_cfg.get("hasCredentials"))
            and _try_heal_backend_smb_mode(backend_url, smb_cfg, srv.get("id"), u_val, p_val)
        ):
            smb_mount_manager.clear_smb_share_cache()
            smb_mount_manager.purge_smb_sessions(known_srv_hosts, notify_explorer=False)
            time.sleep(0.3)
            if not _is_pipeline_aborted():
                try:
                    cfg_healed = config_manager.load_or_create_config()
                    srv_healed = _select_target_server(cfg_healed, target_server_id=srv.get("id")) or srv
                    smb_cfg_healed = config_manager.get_server_smb_source_config(srv_healed)
                    if smb_cfg_healed.get("access_token"):
                        mount_kwargs["auth_token"] = smb_cfg_healed["access_token"]
                except Exception:
                    pass
                res = smb_mount_manager.mount_all_smb_shares(**mount_kwargs)
                logger_manager.log_info(f"[SMB Pipeline] Hasil pemasangan ulang pasca self-heal ({reason}): {res}")
                if _is_pipeline_aborted():
                    logger_manager.log_info(f"[SMB Pipeline] Sinkronisasi '{reason}' dibatalkan setelah self-heal; hasil diabaikan.")
                    return res
                mount_ok = bool(isinstance(res, tuple) and res[0])
        if srv and srv.get("id"):
            _record_smb_mount_outcome(srv.get("id"), mount_ok)
        mount_summary = {}
        try:
            if hasattr(smb_mount_manager, "get_last_mount_summary"):
                mount_summary = smb_mount_manager.get_last_mount_summary() or {}
        except Exception:
            mount_summary = {}
        failed_shares = list(mount_summary.get("failed_shares") or [])

        if mount_ok:
            _last_mounted_server_id = srv.get("id")
            mounted_host = (
                (getattr(smb_mount_manager, "_cached_resolved_smb_host", {}) or {}).get("resolved")
                or resolved_b_host
                or host
            )
            _record_mounted_smb_host(srv.get("id"), mounted_host)

        should_schedule_followup = False
        followup_delay = 3.5
        followup_reason = "partial_retry"
        if mount_ok and failed_shares and reason not in ("partial_retry", "shutdown"):
            should_schedule_followup = True
            followup_delay = 3.5
            followup_reason = "partial_retry"
            logger_manager.log_info(
                f"[SMB Pipeline] {len(failed_shares)} partisi gagal/timeout ({', '.join(failed_shares)}); menjadwalkan retry terarah dalam {followup_delay}s."
            )
        elif not mount_ok and reason == "switch_server":
            should_schedule_followup = True
            followup_delay = 4.0
            followup_reason = "switch_server_retry"
            logger_manager.log_info(
                f"[SMB Pipeline] Mount awal setelah switch_server belum berhasil; menjadwalkan retry dalam {followup_delay}s."
            )

        if smb_source == "backend" and config_manager:
            try:
                cached_sh = list((getattr(smb_mount_manager, "_cached_smb_shares", {}) or {}).get("shares") or [])
                if cached_sh:
                    cfg_latest = config_manager.load_or_create_config()
                    config_manager.save_server_smb_source_config(
                        cfg_latest,
                        srv.get("id"),
                        source="backend",
                        allowed_disks=cached_sh,
                    )
            except Exception:
                pass

        try:



            fresh_drives = _scan_live_drives_now()



            with _drives_cache_lock:



                _cached_live_drives = fresh_drives



        except Exception:



            pass







        return res







    except Exception as e:







        logger_manager.log_error(f"[SMB Pipeline] Gagal rebind storage: {e}")







        return []







    finally:

        with _smb_pipeline_gen_lock:
            if _smb_active_abort_event is local_abort_ev:
                _smb_active_abort_event = None

        next_reason = None
        next_pre_unmounted = False
        next_gen = None

        with _pending_rebind_lock:
            if _pending_rebind_reason:
                next_reason = _pending_rebind_reason
                next_pre_unmounted = bool(_pending_rebind_pre_unmounted)
                next_gen = _pending_rebind_gen
                _pending_rebind_reason = None
                _pending_rebind_pre_unmounted = False
                _pending_rebind_gen = None

        try:
            _smb_pipeline_lock.release()
        except Exception:
            pass

        if next_reason and (next_gen is None or int(next_gen) == int(_smb_pipeline_gen)):
            _set_smb_sync_state(True, reason=next_reason, message="Melanjutkan sinkronisasi partisi SMB...")
            threading.Thread(
                target=rebind_storage_pipeline,
                args=(next_reason, True, next_pre_unmounted, next_gen),
                daemon=True,
            ).start()
        else:
            _set_smb_sync_state(False)
            aborted_now = local_abort_ev.is_set() or (int(pipeline_gen) != int(_smb_pipeline_gen))
            if not aborted_now and should_schedule_followup and srv and srv.get("id"):
                target_retry_sid = srv.get("id")
                retry_gen = int(pipeline_gen)
                def _run_deferred_retry(expected_sid=target_retry_sid, retry_reason=followup_reason, exp_gen=retry_gen):
                    try:
                        if int(exp_gen) != int(_smb_pipeline_gen):
                            return
                        c_now = config_manager.load_or_create_config() if config_manager else {}
                        s_now = config_manager.get_active_server(c_now) if config_manager else None
                        if s_now and s_now.get("id") == expected_sid:
                            rebind_storage_pipeline(retry_reason, pre_unmounted=True, expected_gen=exp_gen)
                    except Exception:
                        pass
                with _partial_retry_lock:
                    if _partial_retry_timer is not None:
                        try:
                            _partial_retry_timer.cancel()
                        except Exception:
                            pass
                    _partial_retry_timer = threading.Timer(followup_delay, _run_deferred_retry)
                    _partial_retry_timer.daemon = True
                    _partial_retry_timer.start()























def mount_active_server_smb():







    """Memasang seluruh SMB share server aktif secara dinamis."""







    return rebind_storage_pipeline("mount_all")


def _verify_backend_account(backend_url, username, password):
    """Memverifikasi kredensial akun Backend ke POST /api/v1/auth/verify tanpa fallback ZimaOS."""
    clean_url = str(backend_url or "").strip().rstrip("/")
    if not clean_url:
        return 400, {"error": "URL Backend tidak tersedia."}
    ok, data, status = _backend_http_request(
        f"{clean_url}/api/v1/auth/verify",
        method="POST",
        json_body={"username": username, "password": password},
        timeout=5.0,
        retries=1,
    )
    if ok and status == 200 and isinstance(data, dict):
        return 200, data
    if isinstance(data, dict):
        err_detail = data.get("detail") or data.get("error") or data.get("message") or f"HTTP {status}"
    else:
        err_detail = str(data or f"HTTP {status}")
    return (status or 502), {"error": _mask_secret(err_detail, password)}


def _get_desktop_device_identity():
    """Membentuk identitas unik Desktop (hostname, device_id, IP LAN, MAC) untuk registrasi Backend."""
    import hashlib as _hashlib
    import socket as _sock
    import uuid as _uuid

    hostname = "MyServer-Desktop"
    try:
        h = _sock.gethostname()
        if h and h.strip():
            hostname = h.strip()
    except Exception:
        pass

    node_int = 0
    mac_str = ""
    try:
        node_int = _uuid.getnode()
        if node_int and ((node_int >> 40) & 1) == 0:
            mac_str = ":".join(f"{(node_int >> (8 * i)) & 0xff:02X}" for i in range(5, -1, -1))
    except Exception:
        pass

    lan_ip = ""
    try:
        s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            lan_ip = str(s.getsockname()[0] or "").strip()
        finally:
            s.close()
    except Exception:
        pass

    known_ips = []
    if lan_ip and not lan_ip.startswith(("127.", "169.254.")):
        known_ips.append(lan_ip)
    try:
        for info in _sock.getaddrinfo(hostname, None, _sock.AF_INET):
            ip_cand = str(info[4][0] or "").strip()
            if ip_cand and not ip_cand.startswith(("127.", "169.254.")) and ip_cand not in known_ips:
                known_ips.append(ip_cand)
    except Exception:
        pass
    try:
        et_mgr = easytier_manager.get_easytier_manager() if easytier_manager else None
        if et_mgr and hasattr(et_mgr, "get_summary"):
            et_st = et_mgr.get_summary() or {}
            et_ip = str(et_st.get("virtual_ipv4") or et_st.get("virtual_ip") or "").strip().split("/")[0]
            if et_ip and not et_ip.startswith(("127.", "169.254.")) and et_ip not in known_ips:
                known_ips.append(et_ip)
    except Exception:
        pass

    persisted_id = ""
    cfg_for_id = None
    if config_manager:
        try:
            cfg_for_id = config_manager.load_or_create_config()
            if isinstance(cfg_for_id, dict):
                cand_id = str(cfg_for_id.get("desktop_device_id") or "").strip()
                if cand_id.startswith("desktop-") and len(cand_id) >= 12:
                    persisted_id = cand_id
        except Exception:
            cfg_for_id = None

    if persisted_id:
        final_device_id = persisted_id
    else:
        machine_guid = ""
        if sys.platform == "win32":
            wreg = _get_winreg_module()
            if wreg is not None:
                try:
                    with wreg.OpenKey(
                        wreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Cryptography",
                        0,
                        wreg.KEY_READ,
                    ) as key:
                        mg, _ = wreg.QueryValueEx(key, "MachineGuid")
                        machine_guid = str(mg or "").strip()
                except Exception:
                    machine_guid = ""
        id_seed = f"{hostname}|{machine_guid or mac_str or node_int}|{sys.platform}"
        dev_hash = _hashlib.sha256(id_seed.encode("utf-8", "ignore")).hexdigest()[:12]
        final_device_id = f"desktop-{dev_hash}"
        if isinstance(cfg_for_id, dict) and config_manager:
            try:
                cfg_for_id["desktop_device_id"] = final_device_id
                config_manager.save_config(cfg_for_id)
            except Exception:
                pass

    dev_type = "windows" if sys.platform == "win32" else ("macos" if sys.platform == "darwin" else "linux")
    return {
        "device_id": final_device_id,
        "device_name": hostname,
        "device_type": dev_type,
        "app_version": APP_VERSION_NUMBER,
        "ip_address": lan_ip,
        "mac_address": mac_str,
        "known_ips": known_ips,
        "channel": "desktop_agent",
    }


_PRESENCE_WAKE_EVENT = threading.Event()
_PRESENCE_RESET_LOCK = threading.Lock()
_PRESENCE_RESET_GEN = 0
_SSE_ACTIVE_RESP_LOCK = threading.Lock()
_SSE_ACTIVE_RESP = None
_SSE_CONNECTED_META = {}


def _get_local_backend_auth_snapshot(cfg=None, srv=None, target_server_id=None):
    """Membaca konteks akun Backend aktif secara lokal tanpa I/O jaringan (CR-02 strict isolation)."""
    try:
        c = cfg if isinstance(cfg, dict) else (config_manager.load_or_create_config() if config_manager else {})
        s = srv if isinstance(srv, dict) else (_select_target_server(c, target_server_id=target_server_id) if c else None)
        if not isinstance(s, dict):
            return {"server_id": "", "backend_url": "", "smb_source": "zimaos", "username": "", "token": "", "device_id": ""}
        srv_id = str(s.get("id") or "")
        b_url = str(_get_active_server_backend_url(c, target_server_id=srv_id) or "").strip().rstrip("/")
        smb_cfg = (
            config_manager.get_server_smb_source_config(s)
            if (config_manager and hasattr(config_manager, "get_server_smb_source_config"))
            else {}
        )
        smb_source = str((smb_cfg or {}).get("source") or s.get("smb_source") or "zimaos").strip().lower()
        if smb_source not in ("zimaos", "backend"):
            smb_source = "zimaos"
        tok = ""
        uname = ""
        b_uname = str((smb_cfg or {}).get("username") or "").strip().lower()
        b_tok = str((smb_cfg or {}).get("access_token") or "").strip()
        b_has_cred = bool(b_tok or ((smb_cfg or {}).get("hasCredentials") and b_uname and (smb_cfg or {}).get("password")))
        if smb_source == "backend":
            uname = b_uname
            tok = b_tok
            eff_source = "backend"
        else:
            creds = (
                config_manager.get_server_credentials(s)
                if (config_manager and hasattr(config_manager, "get_server_credentials"))
                else {}
            )
            uname = str((creds or {}).get("username") or "").strip().lower()
            eff_source = smb_source
            if b_url and uname:
                with _BACKEND_JWT_CACHE_LOCK:
                    c_ent = _BACKEND_JWT_CACHE.get((srv_id, b_url, "zimaos", uname))
                    if isinstance(c_ent, dict) and c_ent.get("token"):
                        tok = str(c_ent["token"]).strip()
        dev_id = str(_get_desktop_device_identity().get("device_id") or "").strip()
        return {
            "server_id": srv_id,
            "backend_url": b_url,
            "smb_source": eff_source,
            "username": uname,
            "token": tok,
            "device_id": dev_id,
        }
    except Exception:
        return {"server_id": "", "backend_url": "", "smb_source": "zimaos", "username": "", "token": "", "device_id": ""}


def _signal_sse_reconnect():
    """Memicu reconnect instan pada listener SSE dengan menutup stream aktif secara aman."""
    _SSE_CONFIG_RECONNECT_NEEDED.set()
    with _SSE_ACTIVE_RESP_LOCK:
        resp = _SSE_ACTIVE_RESP
    if resp is not None and hasattr(resp, "close"):
        try:
            resp.close()
        except Exception:
            pass


def _disconnect_backend_realtime_session(backend_url, token, device_id=""):
    """Memberitahu Backend secara eksplisit agar sesi SSE & Remote WebSocket akun lama ditutup instan."""
    b_url = str(backend_url or "").strip().rstrip("/")
    tok = str(token or "").strip()
    if not b_url or not tok:
        return

    def _run():
        try:
            headers = {
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
                "User-Agent": f"MyServer-Core/{APP_VERSION_NUMBER}",
            }
            if device_id:
                headers["X-MyServer-Device-Id"] = str(device_id).strip()
            req = urllib.request.Request(
                f"{b_url}/api/v1/events/disconnect",
                data=b"{}",
                headers=headers,
                method="POST",
            )
            with _urlopen_with_backend_tls(req, f"{b_url}/api/v1/events/disconnect", 2.0):
                pass
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True, name="backend-sse-disconnect").start()


def _notify_ecosystem_context_changed(reason="account_switch", prev_snapshot=None, reset_presence=True):
    """Menyinkronkan seluruh subsistem ekosistem (SSE, Presence, Clipboard, Remote, Cache) saat akun/server berubah."""
    global _PRESENCE_RESET_GEN
    targets = []
    if isinstance(prev_snapshot, dict):
        prev_url = str(prev_snapshot.get("backend_url") or "").strip().rstrip("/")
        prev_tok = str(prev_snapshot.get("token") or "").strip()
        prev_dev = str(prev_snapshot.get("device_id") or "").strip()
        if prev_url and prev_tok:
            targets.append((prev_url, prev_tok, prev_dev))
    with _SSE_ACTIVE_RESP_LOCK:
        meta = dict(_SSE_CONNECTED_META) if isinstance(_SSE_CONNECTED_META, dict) else {}
    m_url = str(meta.get("url") or "").strip().rstrip("/")
    m_tok = str(meta.get("token") or "").strip()
    m_dev = str(meta.get("device_id") or "").strip()
    if m_url and m_tok and (m_url, m_tok, m_dev) not in targets:
        targets.append((m_url, m_tok, m_dev))
    for d_url, d_tok, d_dev in targets:
        _disconnect_backend_realtime_session(d_url, d_tok, d_dev)

    with _BACKEND_JWT_CACHE_LOCK:
        _BACKEND_JWT_CACHE.clear()
    try:
        with _backend_url_cache_lock:
            _backend_url_cache.clear()
    except Exception:
        pass
    try:
        _clear_backend_http_pool()
    except Exception:
        pass
    try:
        with _PENDING_CROSS_OPEN_LOCK:
            _PENDING_CROSS_OPEN_QUEUE.clear()
    except Exception:
        pass

    _signal_sse_reconnect()

    if reset_presence:
        with _PRESENCE_RESET_LOCK:
            _PRESENCE_RESET_GEN += 1
        _PRESENCE_WAKE_EVENT.set()

    try:
        import clipboard_sync_manager
        if hasattr(clipboard_sync_manager, "notify_connection_changed"):
            clipboard_sync_manager.notify_connection_changed()
    except Exception:
        pass

    try:
        import remote_input_manager
        if hasattr(remote_input_manager, "notify_connection_changed"):
            remote_input_manager.notify_connection_changed()
    except Exception:
        pass


def _sync_desktop_device_presence_once(registered_keys):
    """Mendaftarkan / mengirim heartbeat perangkat Desktop ke setiap server yang memiliki akun terautentikasi."""
    if not config_manager:
        return
    try:
        cfg = config_manager.load_or_create_config()
    except Exception:
        return
    servers = list(cfg.get("servers") or [])
    if not servers:
        sel = _select_target_server(cfg)
        if sel:
            servers = [sel]
    if not servers:
        return

    ident = _get_desktop_device_identity()
    for srv in servers:
        srv_id = srv.get("id")
        if not srv_id:
            continue
        try:
            smb_cfg = config_manager.get_server_smb_source_config(srv)
            smb_source = str((smb_cfg or {}).get("source") or srv.get("smb_source") or "zimaos").strip().lower()
            if smb_source not in ("zimaos", "backend"):
                smb_source = "zimaos"

            b_cfg = dict(smb_cfg or {})
            b_uname = str(b_cfg.get("username") or "").strip().lower()
            has_backend_auth = bool(
                b_cfg.get("access_token")
                or (b_cfg.get("hasCredentials") and b_uname and b_cfg.get("password"))
            )

            if smb_source == "backend":
                eff_cfg = b_cfg
                eff_source = "backend"
                uname = b_uname
                has_auth = has_backend_auth
            else:
                # CR-02: Mode ZimaOS selalu mengabaikan sisa backend_smb_auth lama
                creds = (
                    config_manager.get_server_credentials(srv)
                    if hasattr(config_manager, "get_server_credentials")
                    else {}
                )
                uname = str((creds or {}).get("username") or "").strip().lower()
                pwd = str((creds or {}).get("password") or "")
                if not uname or not pwd:
                    continue
                eff_cfg = {
                    "source": "zimaos",
                    "username": uname,
                    "password": pwd,
                    "access_token": "",
                    "hasCredentials": True,
                }
                eff_source = "zimaos"
                has_auth = True

            if not has_auth:
                continue
            backend_url = _get_active_server_backend_url(cfg, target_server_id=srv_id)
            if not backend_url:
                continue
            smb_drive = ""
            try:
                with _drives_cache_lock:
                    _drv_snap = list(_cached_live_drives or [])
                for _drv in _drv_snap:
                    if not isinstance(_drv, dict) or not _drv.get("mounted"):
                        continue
                    _dl = str(_drv.get("letter") or "").strip().rstrip("\\").upper()
                    if len(_dl) == 1 and _dl.isalpha():
                        smb_drive = f"{_dl}:"
                        break
                    if len(_dl) == 2 and _dl[1] == ":" and _dl[0].isalpha():
                        smb_drive = _dl
                        break
            except Exception:
                pass
            active_route = "LAN"
            b_low = str(backend_url or "").lower()
            if "10.126.126." in b_low or "easytier" in b_low:
                active_route = "EasyTier"
            elif "10.147." in b_low or "zerotier" in b_low:
                active_route = "ZeroTier"
            elif b_low.startswith("https://"):
                active_route = "Remote"

            reg_key = (srv_id, eff_source, uname)
            if reg_key not in registered_keys:
                reg_payload = dict(ident)
                reg_payload["username"] = uname
                reg_payload["smb_drive"] = smb_drive
                reg_payload["route"] = active_route
                if eff_source == "backend":
                    code, _, _ = _backend_authenticated_request(
                        backend_url,
                        "/api/v1/devices/register",
                        eff_cfg,
                        srv_id,
                        method="POST",
                        json_body=reg_payload,
                    )
                else:
                    reg_url = f"{backend_url.rstrip('/')}/api/v1/devices/register"
                    reg_headers = {"X-MyServer-Device-Id": ident["device_id"]}
                    bearer_tok = _resolve_backend_bearer_token_for_url(reg_url)
                    if bearer_tok:
                        reg_headers["Authorization"] = f"Bearer {bearer_tok}"
                    ok_r, _, code = _backend_http_request(
                        reg_url,
                        method="POST",
                        json_body=reg_payload,
                        headers=reg_headers,
                    )
                if code == 200:
                    registered_keys.add(reg_key)
            else:
                hb_payload = {
                    "device_id": ident["device_id"],
                    "ip_address": ident["ip_address"],
                    "mac_address": ident["mac_address"],
                    "known_ips": ident.get("known_ips", []),
                    "channel": "desktop_agent",
                    "smb_drive": smb_drive,
                    "route": active_route,
                }
                if eff_source == "backend":
                    code, _, _ = _backend_authenticated_request(
                        backend_url,
                        "/api/v1/devices/heartbeat",
                        eff_cfg,
                        srv_id,
                        method="POST",
                        json_body=hb_payload,
                    )
                else:
                    hb_url = f"{backend_url.rstrip('/')}/api/v1/devices/heartbeat"
                    hb_headers = {"X-MyServer-Device-Id": ident["device_id"]}
                    bearer_tok = _resolve_backend_bearer_token_for_url(hb_url)
                    if bearer_tok:
                        hb_headers["Authorization"] = f"Bearer {bearer_tok}"
                    _, _, code = _backend_http_request(
                        hb_url,
                        method="POST",
                        json_body=hb_payload,
                        headers=hb_headers,
                    )
                if code in (401, 403, 404):
                    registered_keys.discard(reg_key)
        except Exception:
            pass


def _desktop_device_presence_loop():
    """Loop daemon latar belakang untuk menjaga status perangkat Desktop tetap live di Backend."""
    registered_keys = set()
    last_reset_gen = -1
    _PRESENCE_WAKE_EVENT.wait(3.0)
    while True:
        _PRESENCE_WAKE_EVENT.clear()
        with _PRESENCE_RESET_LOCK:
            cur_gen = _PRESENCE_RESET_GEN
        if cur_gen != last_reset_gen:
            registered_keys.clear()
            last_reset_gen = cur_gen
        _sync_desktop_device_presence_once(registered_keys)
        _PRESENCE_WAKE_EVENT.wait(60.0)


def _persist_refreshed_backend_token(server_id, new_token, auth_data=None):
    """Memperbarui access_token JWT Backend terenkripsi DPAPI tanpa menyentuh password atau kredensial ZimaOS."""
    if not config_manager or not new_token:
        return False
    cfg = config_manager.load_or_create_config()
    srv = _select_target_server(cfg, target_server_id=server_id)
    if not srv:
        return False
    actual_srv_id = srv.get("id")
    smb_cfg = config_manager.get_server_smb_source_config(srv)
    auth_dict = auth_data if isinstance(auth_data, dict) else {}
    new_role = auth_dict.get("role") if auth_dict.get("role") is not None else None
    raw_disks = auth_dict.get("allowed_disks")
    eff_role = str(new_role if new_role is not None else smb_cfg.get("role", "user")).strip().lower()
    existing_role = str(smb_cfg.get("role", "user")).strip().lower()
    if isinstance(raw_disks, list):
        if len(raw_disks) == 0 and eff_role in ("admin", "root") and existing_role in ("admin", "root"):
            new_disks = None
        else:
            new_disks = raw_disks
    else:
        new_disks = None
    return config_manager.save_server_smb_source_config(
        cfg,
        actual_srv_id,
        source=smb_cfg.get("source", "zimaos"),
        role=new_role,
        allowed_disks=new_disks,
        access_token=str(new_token).strip(),
    )


def _backend_authenticated_request(backend_url, endpoint, smb_cfg, srv_id, method="GET", json_body=None):
    """
    Mengirim permintaan terautentikasi Bearer JWT ke MyServer Backend dengan silent re-auth
    satu kali ke POST /api/v1/auth/verify ketika token kosong atau kedaluwarsa (HTTP 401),
    memakai kredensial terisolasi backend_smb_auth tanpa pernah fallback ke ZimaOS.
    """
    clean_base = str(backend_url or "").strip().rstrip("/")
    ep = endpoint if str(endpoint).startswith("/") else f"/{endpoint}"
    pwd = str((smb_cfg or {}).get("password") or "")
    uname = str((smb_cfg or {}).get("username") or "").strip()
    has_creds = bool((smb_cfg or {}).get("hasCredentials") and uname and pwd)
    token = str((smb_cfg or {}).get("access_token") or "").strip()

    verified_this_call = False
    if not token:
        if has_creds:
            v_status, v_data = _verify_backend_account(clean_base, uname, pwd)
            verified_this_call = True
            if v_status == 200 and isinstance(v_data, dict) and v_data.get("access_token"):
                token = str(v_data.get("access_token") or "").strip()
                _persist_refreshed_backend_token(srv_id, token, v_data)
            else:
                err_msg = _mask_secret((v_data or {}).get("error") or "Autentikasi Backend diperlukan.", pwd)
                return v_status, {"success": False, "needsAuth": (v_status == 401), "error": err_msg}, ""
        else:
            return 401, {"success": False, "needsAuth": True, "error": "Kredensial akun Backend belum dikonfigurasi."}, ""

    req_headers = {"Authorization": f"Bearer {token}"}
    try:
        _dev_id_hdr = str(_get_desktop_device_identity().get("device_id") or "").strip()
        if _dev_id_hdr:
            req_headers["X-MyServer-Device-Id"] = _dev_id_hdr
    except Exception:
        pass

    ok, data, status_code = _backend_http_request(
        f"{clean_base}{ep}",
        method=method,
        json_body=json_body,
        headers=req_headers,
        timeout=5.0,
        retries=1,
    )

    if status_code == 401:
        if not verified_this_call and has_creds:
            v_status, v_data = _verify_backend_account(clean_base, uname, pwd)
            if v_status == 200 and isinstance(v_data, dict) and v_data.get("access_token"):
                token = str(v_data.get("access_token") or "").strip()
                _persist_refreshed_backend_token(srv_id, token, v_data)
                req_headers["Authorization"] = f"Bearer {token}"
                ok, data, status_code = _backend_http_request(
                    f"{clean_base}{ep}",
                    method=method,
                    json_body=json_body,
                    headers=req_headers,
                    timeout=5.0,
                    retries=1,
                )
                if status_code == 401:
                    err_detail = (
                        (data.get("detail") or data.get("error") or "Sesi Backend kedaluwarsa. Silakan login ulang.")
                        if isinstance(data, dict)
                        else str(data or "Unauthorized")
                    )
                    return 401, {
                        "success": False,
                        "needsAuth": True,
                        "error": _mask_secret(_mask_secret(err_detail, pwd), token),
                    }, ""
            else:
                err_detail = (v_data or {}).get("error") or "Sesi Backend kedaluwarsa. Silakan login ulang."
                return (401 if v_status == 401 else v_status), {
                    "success": False,
                    "needsAuth": True,
                    "error": _mask_secret(_mask_secret(err_detail, pwd), token),
                }, ""
        else:
            err_detail = (
                (data.get("detail") or data.get("error") or "Autentikasi Backend diperlukan.")
                if isinstance(data, dict)
                else str(data or "Unauthorized")
            )
            return 401, {
                "success": False,
                "needsAuth": True,
                "error": _mask_secret(_mask_secret(err_detail, pwd), token),
            }, ""

    if isinstance(data, dict):
        return status_code, data, token
    return status_code, {"raw": _mask_secret(_mask_secret(str(data), pwd), token)}, token


_BACKEND_ACL_REBIND_DEBOUNCE_SEC = 2.0
_acl_rebind_lock = threading.Lock()
_acl_rebind_timer = None
_acl_rebind_done_event = threading.Event()
_acl_rebind_done_event.set()


def _get_easytier_smb_status_fields():
    """Mengembalikan status adapter Wintun/TUN EasyTier untuk banner peringatan UI."""
    try:
        if easytier_manager is None:
            return {"easytierNoTun": False, "tunActive": True, "smbWarning": ""}
        st = easytier_manager.get_easytier_manager().get_status_overview() or {}
        running = bool(st.get("running", False))
        tun_active = bool(st.get("tun_active", True)) if running else True
        no_tun = bool(running and (st.get("no_tun_fallback") or not tun_active))
        return {
            "easytierNoTun": no_tun,
            "tunActive": tun_active,
            "smbWarning": str(st.get("smb_warning") or "") if no_tun else "",
        }
    except Exception:
        return {"easytierNoTun": False, "tunActive": True, "smbWarning": ""}


def _schedule_debounced_acl_rebind(reason="backend_acl_changed", delay_sec=None):
    """Menjadwalkan rebind ACL secara asinkron & ter-debounce agar GET /api/smb/source tidak memblokir UI."""
    global _acl_rebind_timer
    eff_delay = float(_BACKEND_ACL_REBIND_DEBOUNCE_SEC if delay_sec is None else delay_sec)

    def _run_acl_rebind():
        global _cached_live_drives
        try:
            rebind_storage_pipeline(reason)
            fresh_drives = _scan_live_drives_now()
            with _drives_cache_lock:
                _cached_live_drives = fresh_drives
        except Exception as _acl_err:
            logger_manager.log_warning(f"[SMB ACL] Gagal menjalankan debounced rebind: {_acl_err}")
        finally:
            _acl_rebind_done_event.set()

    with _acl_rebind_lock:
        if _acl_rebind_timer is not None:
            try:
                _acl_rebind_timer.cancel()
            except Exception:
                pass
        _acl_rebind_done_event.clear()
        timer = threading.Timer(max(eff_delay, 0.0), _run_acl_rebind)
        timer.daemon = True
        _acl_rebind_timer = timer
        timer.start()


def _flush_pending_acl_rebind_for_test(timeout=3.0):
    """Menunggu timer debounced ACL selesai (khusus helper unit test deterministik)."""
    return bool(_acl_rebind_done_event.wait(timeout=float(timeout)))


def _handle_smb_source_request(body=None):
    """Menangani GET/POST /api/smb/source dengan validasi kredensial dahulu, client-first teardown, async ACL debounce, dan status --no-tun."""
    global _cached_live_drives

    body = body if isinstance(body, dict) else {}
    req_server_id = str(body.get("serverId") or body.get("server_id") or "").strip() or None
    cfg = config_manager.load_or_create_config() if config_manager else {}
    srv = _select_target_server(cfg, target_server_id=req_server_id)
    if not srv:
        return 400, {"success": False, "source": "zimaos", "error": "Server aktif tidak ditemukan.", **_get_easytier_smb_status_fields()}

    srv_id = srv.get("id") or "default"
    smb_cfg = config_manager.get_server_smb_source_config(srv)

    raw_action = str(body.get("action") or "").strip().lower()
    if raw_action == "get" or (not raw_action and "source" not in body):
        action = "get"
    elif raw_action == "set" or "source" in body:
        action = "set"
    else:
        action = "get"

    def _collect_hosts(target_srv, target_cfg):
        return _collect_myserver_smb_hosts(cfg=target_cfg, server=target_srv, include_all_servers=True)

    def _resolve_backend_url(target_cfg, target_srv):
        raw_url = _get_active_server_backend_url(target_cfg, target_server_id=target_srv.get("id")) or ""
        if not raw_url:
            return ""
        try:
            au, _ = get_active_resolved_route(target_cfg)
            h, is_dom, zt_ip = _resolve_smb_route_params(target_srv, au)
            if _is_wan_host_safe(_extract_host_from_url(raw_url)):
                fb = smb_mount_manager.resolve_smb_host(h, target_srv.get("connections", []), is_dom, zt_ip) or ""
                if fb and not _is_wan_host_safe(fb):
                    return smb_mount_manager._normalize_backend_api_url(raw_url, fallback_host=fb)
        except Exception:
            pass
        return raw_url.rstrip("/")

    backend_url = _resolve_backend_url(cfg, srv)

    if action == "get":
        backend_online = False
        smb_mode = smb_cfg["source"]
        needs_auth = False

        with _state_lock:
            is_server_switching = bool(
                _cached_state.get("smb_syncing")
                and _cached_state.get("smb_sync_reason") == "switch_server"
            )

        if backend_url and not is_server_switching:
            h_ok, h_data, _ = _backend_http_request(
                f"{backend_url.rstrip('/')}/health", method="GET", timeout=2.0, retries=0
            )
            backend_online = bool(h_ok and isinstance(h_data, dict) and h_data.get("status") == "ok")
            if backend_online and (smb_cfg.get("access_token") or smb_cfg.get("hasCredentials")):
                st_code, st_data, _ = _backend_authenticated_request(
                    backend_url, "/api/v1/smb/status", smb_cfg, srv_id, method="GET"
                )
                if st_code == 200 and isinstance(st_data, dict):
                    smb_mode = str(st_data.get("mode") or smb_cfg["source"]).strip().lower()
                    cfg = config_manager.load_or_create_config()
                    srv = _select_target_server(cfg, target_server_id=srv_id) or srv
                    smb_cfg = config_manager.get_server_smb_source_config(srv)
                    if smb_cfg.get("source") == "backend":
                        d_code, d_data, _ = _backend_authenticated_request(
                            backend_url, "/api/v1/storage/disks", smb_cfg, srv_id, method="GET"
                        )
                        if d_code == 200 and isinstance(d_data, dict):
                            _update_backend_disks_usage_cache(srv_id, d_data.get("disks") or [])
                            fresh_permitted = []
                            for disk_item in (d_data.get("disks") or []):
                                if (
                                    isinstance(disk_item, dict)
                                    and disk_item.get("is_accessible", True)
                                    and not bool(disk_item.get("is_remote", False))
                                    and disk_item.get("name")
                                    and disk_item.get("relative_path", None) != ""
                                ):
                                    d_name = str(disk_item["name"]).strip()
                                    if d_name and d_name not in fresh_permitted:
                                        fresh_permitted.append(d_name)
                            prev_disks = [
                                str(x).strip()
                                for x in (smb_cfg.get("allowed_disks") or [])
                                if str(x).strip()
                            ]
                            if {x.lower() for x in fresh_permitted} != {x.lower() for x in prev_disks}:
                                cfg = config_manager.load_or_create_config()
                                config_manager.save_server_smb_source_config(
                                    cfg,
                                    srv_id,
                                    source="backend",
                                    allowed_disks=fresh_permitted,
                                )
                                smb_mount_manager.clear_smb_share_cache()
                                fresh_drives = _scan_live_drives_now()
                                with _drives_cache_lock:
                                    _cached_live_drives = fresh_drives
                                _schedule_debounced_acl_rebind("backend_acl_changed")
                                cfg = config_manager.load_or_create_config()
                                srv = _select_target_server(cfg, target_server_id=srv_id) or srv
                                smb_cfg = config_manager.get_server_smb_source_config(srv)
                        elif d_code == 401:
                            needs_auth = True
                elif st_code == 401:
                    needs_auth = True

        return 200, {
            "success": True,
            "source": smb_cfg["source"],
            "username": smb_cfg["username"],
            "role": smb_cfg["role"],
            "allowedDisks": list(smb_cfg["allowed_disks"]),
            "hasCredentials": bool(smb_cfg["hasCredentials"]),
            "backendOnline": bool(backend_online),
            "backendUrl": backend_url,
            "smbMode": smb_mode,
            "needsAuth": bool(needs_auth),
            "drives": get_live_drives_list(),
            **_get_easytier_smb_status_fields(),
        }

    # action == "set"
    target_source = str(body.get("source") or "").strip().lower()
    if target_source not in ("zimaos", "backend"):
        return 400, {
            "success": False,
            "source": smb_cfg["source"],
            "error": f"Sumber File Manager tidak valid: {target_source}",
        }

    auto_mount = bool(body.get("autoMount", True))
    prev_auth_snap = _get_local_backend_auth_snapshot(cfg, srv, target_server_id=srv_id)

    if target_source == "backend":
        if not backend_url:
            return 400, {
                "success": False,
                "source": smb_cfg["source"],
                "error": "Backend MyServer tidak ditemukan atau offline.",
            }

        req_uname = str(body.get("username") or "").strip()
        req_pwd = body.get("password")
        explicit_pwd = req_pwd is not None and str(req_pwd) != ""

        if explicit_pwd:
            uname = req_uname or smb_cfg.get("username", "")
            pwd = str(req_pwd)
            if not uname:
                return 400, {
                    "success": False,
                    "source": smb_cfg["source"],
                    "needsAuth": True,
                    "error": "Username dan password akun Backend wajib diisi.",
                }
            # Step 1 (Auth validation FIRST - before any unmount/purge!)
            v_status, v_data = _verify_backend_account(backend_url, uname, pwd)
            if v_status != 200:
                err_msg = _mask_secret((v_data or {}).get("error") or "Login akun Backend gagal.", pwd)
                return (v_status if v_status >= 400 else 401), {
                    "success": False,
                    "source": smb_cfg["source"],
                    "needsAuth": (v_status == 401),
                    "error": err_msg,
                }
            active_token = str((v_data or {}).get("access_token") or "").strip()
            role = (
                config_manager._normalize_smb_role((v_data or {}).get("role"))
                if hasattr(config_manager, "_normalize_smb_role")
                else ("admin" if str((v_data or {}).get("role") or "").strip().lower() == "admin" else ("root" if str((v_data or {}).get("role") or "").strip().lower() == "root" else "user"))
            )
            allowed_from_auth = (v_data or {}).get("allowed_disks") or []

            pre_mode_val = ""
            if role not in ("admin", "root"):
                st_ok, st_data, st_code = _backend_http_request(
                    f"{backend_url.rstrip('/')}/api/v1/smb/status",
                    method="GET",
                    headers={"Authorization": f"Bearer {active_token}"},
                    timeout=5.0,
                    retries=1,
                )
                if st_ok and st_code == 200 and isinstance(st_data, dict):
                    pre_mode_val = str(st_data.get("mode") or "").strip().lower()

            # Step 2 (Client-first Windows teardown BEFORE POST /api/v1/smb/mode!)
            _bump_smb_pipeline_epoch(suppress_auto_sec=8.0)
            server_hosts = _collect_hosts(srv, cfg)
            smb_mount_manager.clear_smb_share_cache()
            smb_mount_manager.unmount_all_smb_shares(allowed_hosts=server_hosts)
            smb_mount_manager.purge_smb_sessions(server_hosts, notify_explorer=False)
            time.sleep(0.3)

            # Step 3 (Server switch & disks fetch)
            if not (role not in ("admin", "root") and pre_mode_val == "backend"):
                m_ok, m_data, m_status = _backend_http_request(
                    f"{backend_url.rstrip('/')}/api/v1/smb/mode",
                    method="POST",
                    json_body={"mode": "backend", "username": uname, "password": pwd},
                    headers={"Authorization": f"Bearer {active_token}"},
                    timeout=5.0,
                    retries=1,
                )
                if not m_ok or m_status != 200:
                    already_backend = False
                    if m_status == 403:
                        st2_ok, st2_data, st2_code = _backend_http_request(
                            f"{backend_url.rstrip('/')}/api/v1/smb/status",
                            method="GET",
                            headers={"Authorization": f"Bearer {active_token}"},
                            timeout=5.0,
                            retries=1,
                        )
                        if st2_ok and st2_code == 200 and isinstance(st2_data, dict):
                            already_backend = str(st2_data.get("mode") or "").strip().lower() == "backend"
                    if not already_backend:
                        raw_m_err = (
                            (m_data.get("detail") or m_data.get("error") or f"HTTP {m_status}")
                            if isinstance(m_data, dict)
                            else str(m_data or f"HTTP {m_status}")
                        )
                        return (m_status if m_status >= 400 else 502), {
                            "success": False,
                            "source": smb_cfg["source"],
                            "needsAuth": (m_status == 401),
                            "error": _mask_secret(_mask_secret(raw_m_err, pwd), active_token),
                        }

            d_ok, d_data, d_status = _backend_http_request(
                f"{backend_url.rstrip('/')}/api/v1/storage/disks",
                method="GET",
                headers={"Authorization": f"Bearer {active_token}"},
                timeout=5.0,
                retries=1,
            )
        else:
            if req_uname and smb_cfg.get("username") and req_uname.lower() != smb_cfg["username"].lower():
                return 400, {
                    "success": False,
                    "source": smb_cfg["source"],
                    "needsAuth": True,
                    "error": "Kata sandi wajib diisi untuk akun Backend baru.",
                }
            if not smb_cfg.get("hasCredentials"):
                return 400, {
                    "success": False,
                    "source": smb_cfg["source"],
                    "needsAuth": True,
                    "error": "Silakan masukkan username dan password akun Backend.",
                }

            uname = smb_cfg["username"]
            pwd = smb_cfg["password"]
            role = smb_cfg.get("role", "user")
            allowed_from_auth = smb_cfg.get("allowed_disks", [])

            # Step 1 (Auth validation FIRST using stored token/credentials before any unmount/purge!)
            pre_status, pre_data, _ = _backend_authenticated_request(
                backend_url, "/api/v1/smb/status", smb_cfg, srv_id, method="GET"
            )
            if pre_status == 401 or (isinstance(pre_data, dict) and pre_data.get("needsAuth")):
                return 401, {
                    "success": False,
                    "source": smb_cfg["source"],
                    "needsAuth": True,
                    "error": _mask_secret((pre_data or {}).get("error") or "Login akun Backend diperlukan.", pwd),
                }
            cfg = config_manager.load_or_create_config()
            srv = _select_target_server(cfg, target_server_id=srv_id) or srv
            smb_cfg = config_manager.get_server_smb_source_config(srv)
            role = smb_cfg.get("role", role)
            pre_mode_val = (
                str(pre_data.get("mode") or "").strip().lower()
                if (pre_status == 200 and isinstance(pre_data, dict))
                else ""
            )

            # Step 2 (Client-first Windows teardown BEFORE POST /api/v1/smb/mode!)
            _bump_smb_pipeline_epoch(suppress_auto_sec=8.0)
            server_hosts = _collect_hosts(srv, cfg)
            smb_mount_manager.clear_smb_share_cache()
            smb_mount_manager.unmount_all_smb_shares(allowed_hosts=server_hosts)
            smb_mount_manager.purge_smb_sessions(server_hosts, notify_explorer=False)
            time.sleep(0.3)

            # Step 3 (Server switch & disks fetch)
            if not (role not in ("admin", "root") and pre_mode_val == "backend"):
                m_status, m_data, active_token = _backend_authenticated_request(
                    backend_url,
                    "/api/v1/smb/mode",
                    smb_cfg,
                    srv_id,
                    method="POST",
                    json_body={"mode": "backend", "username": uname, "password": pwd},
                )
                if m_status != 200:
                    already_backend = False
                    if m_status == 403:
                        re_status, re_data, _ = _backend_authenticated_request(
                            backend_url, "/api/v1/smb/status", smb_cfg, srv_id, method="GET"
                        )
                        if re_status == 200 and isinstance(re_data, dict):
                            already_backend = str(re_data.get("mode") or "").strip().lower() == "backend"
                    if not already_backend:
                        if isinstance(m_data, dict) and m_data.get("needsAuth"):
                            return (401 if m_status == 401 else m_status), {
                                "success": False,
                                "source": smb_cfg["source"],
                                "needsAuth": True,
                                "error": _mask_secret(m_data.get("error") or "Login akun Backend diperlukan.", pwd),
                            }
                        raw_m_err = (
                            (m_data.get("detail") or m_data.get("error") or f"HTTP {m_status}")
                            if isinstance(m_data, dict)
                            else str(m_data or f"HTTP {m_status}")
                        )
                        return (m_status if m_status >= 400 else 502), {
                            "success": False,
                            "source": smb_cfg["source"],
                            "needsAuth": (m_status == 401),
                            "error": _mask_secret(_mask_secret(raw_m_err, pwd), active_token),
                        }

            cfg = config_manager.load_or_create_config()
            srv = _select_target_server(cfg, target_server_id=srv_id) or srv
            smb_cfg = config_manager.get_server_smb_source_config(srv)
            role = smb_cfg.get("role", role)

            d_status, d_data, active_token = _backend_authenticated_request(
                backend_url, "/api/v1/storage/disks", smb_cfg, srv_id, method="GET"
            )
            if d_status == 401:
                return 401, {
                    "success": False,
                    "source": smb_cfg["source"],
                    "needsAuth": True,
                    "error": _mask_secret((d_data or {}).get("error") or "Sesi Backend kedaluwarsa.", pwd),
                }

        permitted_disks = []
        if d_status == 200 and isinstance(d_data, dict):
            _update_backend_disks_usage_cache(srv_id, d_data.get("disks") or [])
            for disk_item in (d_data.get("disks") or []):
                if (
                    isinstance(disk_item, dict)
                    and disk_item.get("is_accessible", True)
                    and not bool(disk_item.get("is_remote", False))
                    and disk_item.get("name")
                    and disk_item.get("relative_path", None) != ""
                ):
                    d_name = str(disk_item["name"]).strip()
                    if d_name and d_name not in permitted_disks:
                        permitted_disks.append(d_name)
        elif isinstance(allowed_from_auth, list):
            permitted_disks = [str(x).strip() for x in allowed_from_auth if str(x).strip()]

        # Step 4 (Persist & mount with pre_unmounted=True)
        cfg = config_manager.load_or_create_config()
        config_manager.save_server_smb_source_config(
            cfg,
            srv_id,
            source="backend",
            username=uname,
            password=pwd,
            role=role,
            allowed_disks=permitted_disks,
            access_token=active_token,
        )

        with _state_lock:
            _cached_state["smb_source"] = "backend"
            _cached_state["smb_username"] = uname
        account_changed = (
            prev_auth_snap.get("smb_source") != "backend"
            or prev_auth_snap.get("username", "").lower() != str(uname or "").strip().lower()
            or prev_auth_snap.get("token", "") != str(active_token or "").strip()
        )
        if account_changed:
            _notify_ecosystem_context_changed(
                reason="smb_source_backend",
                prev_snapshot=prev_auth_snap,
            )
        if auto_mount:
            rebind_storage_pipeline("switch_source_backend", pre_unmounted=True)

        fresh_drives = _scan_live_drives_now()
        with _drives_cache_lock:
            _cached_live_drives = fresh_drives

        return 200, {
            "success": True,
            "source": "backend",
            "username": uname,
            "role": role,
            "allowedDisks": permitted_disks,
            "hasCredentials": True,
            "backendOnline": True,
            "backendUrl": backend_url,
            "smbMode": "backend",
            "needsAuth": False,
            "drives": fresh_drives,
            **_get_easytier_smb_status_fields(),
        }

    # target_source == "zimaos"
    # Step 1 (Client-first Windows teardown BEFORE POST /api/v1/smb/mode!)
    _bump_smb_pipeline_epoch(suppress_auto_sec=8.0)
    server_hosts = _collect_hosts(srv, cfg)
    smb_mount_manager.clear_smb_share_cache()
    smb_mount_manager.unmount_all_smb_shares(allowed_hosts=server_hosts)
    smb_mount_manager.purge_smb_sessions(server_hosts, notify_explorer=False)
    time.sleep(0.3)

    # Step 2 (Server switch best-effort)
    backend_online = False
    warning_msg = ""
    if backend_url and (smb_cfg.get("access_token") or smb_cfg.get("hasCredentials")):
        zimaos_payload = {"mode": "zimaos"}
        if smb_cfg.get("hasCredentials"):
            zimaos_payload["username"] = smb_cfg["username"]
            zimaos_payload["password"] = smb_cfg["password"]
        m_status, m_data, _ = _backend_authenticated_request(
            backend_url,
            "/api/v1/smb/mode",
            smb_cfg,
            srv_id,
            method="POST",
            json_body=zimaos_payload,
        )
        if m_status == 200:
            backend_online = True
        else:
            safe_err = _mask_secret(str(m_data), smb_cfg.get("password", ""))
            logger_manager.log_warning(
                f"[/api/smb/source] Gagal memberi tahu Backend beralih ke mode zimaos (best-effort): HTTP {m_status} {safe_err}"
            )
            warning_msg = "Mode SMB dialihkan ke ZimaOS; layanan SMB Backend tidak merespons."

    # Step 3 (Persist & mount with pre_unmounted=True)
    cfg = config_manager.load_or_create_config()
    config_manager.save_server_smb_source_config(cfg, srv_id, "zimaos")

    with _state_lock:
        _cached_state["smb_source"] = "zimaos"
        _cached_state["smb_username"] = ""
    _notify_ecosystem_context_changed(
        reason="smb_source_zimaos",
        prev_snapshot=prev_auth_snap,
    )
    if auto_mount:
        rebind_storage_pipeline("switch_source_zimaos", pre_unmounted=True)

    fresh_drives = _scan_live_drives_now()
    with _drives_cache_lock:
        _cached_live_drives = fresh_drives

    cfg_after = config_manager.load_or_create_config()
    srv_after = _select_target_server(cfg_after, target_server_id=srv_id) or srv
    smb_cfg_after = config_manager.get_server_smb_source_config(srv_after)

    resp = {
        "success": True,
        "source": "zimaos",
        "username": smb_cfg_after["username"],
        "role": smb_cfg_after["role"],
        "allowedDisks": list(smb_cfg_after["allowed_disks"]),
        "hasCredentials": bool(smb_cfg_after["hasCredentials"]),
        "backendOnline": bool(backend_online),
        "backendUrl": backend_url,
        "smbMode": "zimaos",
        "needsAuth": False,
        "drives": fresh_drives,
        **_get_easytier_smb_status_fields(),
    }
    if warning_msg:
        resp["warning"] = warning_msg
    return 200, resp


_compose_apps_lock = threading.Lock()







_cached_compose_apps = []























_SHARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _collect_server_share_identities(srv, cfg, is_active=False):
    """Mengumpulkan himpunan identitas host/IP huruf kecil yang sah milik satu entri server."""
    ids = set()
    if not isinstance(srv, dict):
        return ids

    if srv.get("name"):
        name_val = str(srv.get("name") or "").strip().lower()
        if name_val:
            ids.add(name_val)

    for field in ("host", "ip", "zerotier_ip", "zerotier_virtual_ip", "easytier_virtual_ip", "remote_ip"):
        raw = str(srv.get(field) or "").strip()
        if raw:
            h = _extract_host_from_url(raw).lower()
            if h:
                ids.add(h)

    for conn in (srv.get("connections") or []):
        if isinstance(conn, dict):
            for ckey in ("url", "address"):
                raw_u = str(conn.get(ckey) or "").strip()
                if raw_u:
                    h = _extract_host_from_url(raw_u).lower()
                    if h:
                        ids.add(h)

    if is_active:
        try:
            active_u, _ = get_active_resolved_route(cfg)
            if active_u:
                h_act = _extract_host_from_url(active_u).lower()
                if h_act:
                    ids.add(h_act)
        except Exception:
            pass

        try:
            rem_ip = get_active_remote_ip(srv, cfg)
            if rem_ip:
                h_rem = _extract_host_from_url(rem_ip).lower()
                if h_rem:
                    ids.add(h_rem)
        except Exception:
            pass

        try:
            host_lock = getattr(smb_mount_manager, "_smb_host_cache_lock", None)
            if host_lock is not None:
                with host_lock:
                    cached_smb = dict(getattr(smb_mount_manager, "_cached_resolved_smb_host", {}) or {})
            else:
                cached_smb = dict(getattr(smb_mount_manager, "_cached_resolved_smb_host", {}) or {})
            resolved_smb = str(cached_smb.get("resolved") or "").strip()
            if resolved_smb:
                h_res = _extract_host_from_url(resolved_smb).lower()
                if h_res:
                    ids.add(h_res)
        except Exception:
            pass

        try:
            alias_fn = getattr(smb_mount_manager, "get_active_1219_aliases", None)
            aliases = alias_fn() if callable(alias_fn) else {}
            if isinstance(aliases, dict):
                for orig_h, alias_h in aliases.items():
                    ko = _extract_host_from_url(str(orig_h or "")).lower()
                    ka = _extract_host_from_url(str(alias_h or "")).lower()
                    if (ko and ko in ids) or (ka and ka in ids):
                        if ko:
                            ids.add(ko)
                        if ka:
                            ids.add(ka)
        except Exception:
            pass

    ids.discard("")
    return ids


def _resolve_share_backend_url(cfg, srv):
    """Menentukan URL API Backend (LAN-first) untuk server target."""
    if not isinstance(srv, dict):
        return ""
    srv_id = srv.get("id")
    raw_url = _get_active_server_backend_url(cfg, target_server_id=srv_id) or ""
    if not raw_url:
        return ""
    try:
        au, _ = get_active_resolved_route(cfg)
        h, is_dom, zt_ip = _resolve_smb_route_params(srv, au)
        if _is_wan_host_safe(_extract_host_from_url(raw_url)):
            fb = smb_mount_manager.resolve_smb_host(h, srv.get("connections", []), is_dom, zt_ip) or ""
            if fb and not _is_wan_host_safe(fb):
                return smb_mount_manager._normalize_backend_api_url(raw_url, fallback_host=fb).rstrip("/")
    except Exception:
        pass
    return str(raw_url).strip().rstrip("/")


def _backend_share_request(matched_srv, cfg, endpoint, method="GET", json_body=None, backend_url=None):
    """
    Mengirim permintaan terautentikasi ke Backend dengan isolasi kredensial ketat (SECH-03):
    - smb_source == 'backend': HANYA memakai backend_smb_auth (_backend_authenticated_request), tidak pernah fallback ke ZimaOS.
    - smb_source == 'zimaos': HANYA memakai JWT dari kredensial profil ZimaOS aktif via /api/v1/auth/verify (abaikan backend_smb_auth tersisa).
    """
    if not isinstance(matched_srv, dict):
        return 400, {"success": False, "error": "Server target tidak ditemukan."}, ""
    srv_id = matched_srv.get("id") or "default"
    clean_base = str(backend_url or _resolve_share_backend_url(cfg, matched_srv) or "").strip().rstrip("/")
    if not clean_base:
        return 0, {"success": False, "error": "URL Backend tidak tersedia."}, ""

    ep = endpoint if str(endpoint).startswith("/") else f"/{endpoint}"
    smb_cfg = config_manager.get_server_smb_source_config(matched_srv) if config_manager else {"source": "zimaos"}
    smb_source = str((smb_cfg or {}).get("source") or "zimaos").strip().lower()

    if smb_source == "backend":
        return _backend_authenticated_request(
            clean_base, ep, smb_cfg, srv_id, method=method, json_body=json_body
        )

    creds = config_manager.get_server_credentials(matched_srv) if (config_manager and hasattr(config_manager, "get_server_credentials")) else {}
    uname = str((creds or {}).get("username") or "").strip()
    pwd = str((creds or {}).get("password") or "")
    if not uname or not pwd:
        return 401, {"success": False, "needsAuth": True, "error": "Kredensial server belum dikonfigurasi."}, ""

    cache_key = (str(srv_id), clean_base, "zimaos_share", uname.lower())
    token = ""
    with _BACKEND_JWT_CACHE_LOCK:
        cached = _BACKEND_JWT_CACHE.get(cache_key)
        if isinstance(cached, dict) and cached.get("token"):
            token = str(cached["token"]).strip()

    verified_now = False
    if not token:
        v_status, v_data = _verify_backend_account(clean_base, uname, pwd)
        verified_now = True
        if v_status == 200 and isinstance(v_data, dict) and v_data.get("access_token"):
            token = str(v_data.get("access_token") or "").strip()
            with _BACKEND_JWT_CACHE_LOCK:
                _BACKEND_JWT_CACHE[cache_key] = {"token": token, "fail_until": 0.0}
        else:
            err_msg = _mask_secret((v_data or {}).get("error") or "Autentikasi Backend diperlukan.", pwd)
            return v_status, {"success": False, "needsAuth": (v_status == 401), "error": err_msg}, ""

    ok, data, status_code = _backend_http_request(
        f"{clean_base}{ep}",
        method=method,
        json_body=json_body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=5.0,
        retries=1,
    )

    if status_code == 401 and not verified_now:
        with _BACKEND_JWT_CACHE_LOCK:
            _BACKEND_JWT_CACHE.pop(cache_key, None)
        v_status, v_data = _verify_backend_account(clean_base, uname, pwd)
        if v_status == 200 and isinstance(v_data, dict) and v_data.get("access_token"):
            token = str(v_data.get("access_token") or "").strip()
            with _BACKEND_JWT_CACHE_LOCK:
                _BACKEND_JWT_CACHE[cache_key] = {"token": token, "fail_until": 0.0}
            ok, data, status_code = _backend_http_request(
                f"{clean_base}{ep}",
                method=method,
                json_body=json_body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=5.0,
                retries=1,
            )
        else:
            err_msg = _mask_secret((v_data or {}).get("error") or "Sesi Backend kedaluwarsa.", pwd)
            return v_status, {"success": False, "needsAuth": (v_status == 401), "error": err_msg}, ""

    if isinstance(data, dict):
        return status_code, data, token
    return status_code, {"raw": _mask_secret(_mask_secret(str(data), pwd), token)}, token


def _assemble_share_url(raw_share_url, backend_url):
    """Mengubah relative '/s/{token}' menjadi URL lengkap dengan bendera is_lan_fallback."""
    raw = str(raw_share_url or "").strip()
    base = str(backend_url or "").strip().rstrip("/")
    if raw.lower().startswith(("http://", "https://")):
        return (raw, False)
    if raw.startswith("/"):
        return (f"{base}{raw}" if base else raw, True)
    if raw:
        return (f"{base}/{raw}" if base else raw, True)
    return ("", bool(base))


def _resolve_smb_share_target(raw_path, cfg=None):
    """
    Resolver 3-lapis dari path Explorer/UNC ke canonical_rel Backend dan konteks server.
    Selalu mengembalikan 2-tuple: (True, target_dict) atau (False, {"code": ..., "message": ...}).
    """
    l1_ok, l1_res = smb_mount_manager.resolve_local_path_to_smb_unc(raw_path)
    if not l1_ok:
        err_code = l1_res if isinstance(l1_res, str) and l1_res else "INVALID_PATH"
        err_messages = {
            "INVALID_PATH": "Invalid or unsupported file path.",
            "LOCAL_DRIVE": "Only files on MyServer network drives can be shared.",
        }
        return (False, {"code": err_code, "message": err_messages.get(err_code, "Unable to resolve path.")})

    unc_host = str(l1_res.get("unc_host") or "").strip().lower()
    share_name = str(l1_res.get("share_name") or "").strip()
    sub_parts = list(l1_res.get("sub_parts") or [])
    unc_path = str(l1_res.get("unc_path") or "")

    if cfg is None:
        cfg = config_manager.load_or_create_config() if config_manager else {}
    servers = [s for s in (cfg.get("servers") or []) if isinstance(s, dict)]
    active_srv = config_manager.get_active_server(cfg) if (config_manager and hasattr(config_manager, "get_active_server")) else None

    ordered_servers = []
    seen_ids = set()
    if isinstance(active_srv, dict):
        ordered_servers.append((active_srv, True))
        if active_srv.get("id"):
            seen_ids.add(active_srv.get("id"))
    for srv in servers:
        sid = srv.get("id")
        if sid and sid in seen_ids:
            continue
        if srv is active_srv:
            continue
        ordered_servers.append((srv, False))

    matched_srv = None
    for srv, is_active in ordered_servers:
        identities = _collect_server_share_identities(srv, cfg, is_active=is_active)
        if unc_host in identities:
            matched_srv = srv
            break

    if matched_srv is None:
        return (False, {"code": "FOREIGN_NAS", "message": "This network drive does not belong to a configured MyServer."})

    backend_url = _resolve_share_backend_url(cfg, matched_srv)
    if not backend_url:
        return (False, {"code": "SERVER_OFFLINE", "message": "MyServer backend URL is unreachable or server is offline."})

    st_code, disks_data, _ = _backend_share_request(
        matched_srv, cfg, "/api/v1/storage/disks", method="GET", backend_url=backend_url
    )
    if st_code == 0 or st_code >= 500:
        return (False, {"code": "BACKEND_OFFLINE", "message": "MyServer Backend is offline or unreachable."})
    if st_code == 401:
        return (False, {"code": "UNAUTHENTICATED_SESSION", "message": "Backend session is unauthenticated or expired."})
    if st_code == 403:
        return (False, {"code": "FORBIDDEN_PATH", "message": "Access to this storage partition is forbidden."})
    if st_code != 200 or not isinstance(disks_data, dict):
        return (False, {"code": "BACKEND_OFFLINE", "message": f"Unexpected Backend response (HTTP {st_code})."})

    disks = disks_data.get("disks") or []
    is_admin = bool(disks_data.get("is_admin", False))
    share_lower = share_name.lower()

    matched_disk = None
    for d in disks:
        if not isinstance(d, dict):
            continue
        d_name = str(d.get("name") or "").strip().lower()
        d_rel = str(d.get("relative_path") or "").strip().strip("/\\").lower()
        d_mp = str(d.get("mount_point") or "").rstrip("/\\")
        d_mp_base = os.path.basename(d_mp).strip().lower() if d_mp else ""
        if share_lower and (
            share_lower == d_name
            or (d_rel and share_lower == d_rel)
            or (d_mp_base and share_lower == d_mp_base)
        ):
            matched_disk = d
            break

    if matched_disk is not None and matched_disk.get("is_accessible") is False:
        return (False, {"code": "FORBIDDEN_PATH", "message": "Access to this storage partition is forbidden."})

    if matched_disk is None:
        if not is_admin:
            b_code, _, _ = _backend_share_request(
                matched_srv,
                cfg,
                f"/api/v1/storage/browse?path={urllib.parse.quote(share_name, safe='')}",
                method="GET",
                backend_url=backend_url,
            )
            if b_code == 403:
                return (False, {"code": "FORBIDDEN_PATH", "message": "Access to this storage partition is forbidden."})
            if b_code == 401:
                return (False, {"code": "UNAUTHENTICATED_SESSION", "message": "Backend session is unauthenticated or expired."})
        return (False, {"code": "SHARE_NOT_MOUNTED_IN_BACKEND", "message": "SMB share is not mounted in MyServer Backend storage."})

    disk_rel = str(matched_disk.get("relative_path") or "").strip().strip("/\\")
    canonical_parts = [p for p in [disk_rel, *sub_parts] if p]
    canonical_rel = "/".join(canonical_parts)
    if not canonical_rel:
        return (False, {"code": "INVALID_PATH", "message": "Target path cannot be empty."})

    basename = sub_parts[-1] if sub_parts else (str(matched_disk.get("name") or share_name).strip() or share_name)
    is_dir = False
    if not sub_parts:
        is_dir = True
    else:
        raw_clean = str(raw_path or "").strip().strip('"')
        if raw_clean.endswith(("\\", "/")):
            is_dir = True
        else:
            try:
                if sys.platform == "win32" and unc_path and os.path.isdir(unc_path):
                    is_dir = True
            except Exception:
                pass

    smb_cfg = config_manager.get_server_smb_source_config(matched_srv) if config_manager else {}
    smb_source = str((smb_cfg or {}).get("source") or "zimaos").strip().lower()

    return (
        True,
        {
            "canonical_rel": canonical_rel,
            "basename": basename,
            "is_dir": bool(is_dir),
            "server_id": str(matched_srv.get("id") or ""),
            "server_name": str(matched_srv.get("name") or matched_srv.get("id") or ""),
            "disk_name": str(matched_disk.get("name") or share_name),
            "share_name": share_name,
            "is_admin": is_admin,
            "backend_url": backend_url,
            "smb_source": smb_source,
            "raw_path": str(raw_path or ""),
        },
    )


def _write_windows_clipboard(text):
    """Menulis teks UTF-16LE ke Windows Clipboard melalui Win32 ctypes (< 2 ms) dengan fallback PowerShell stdin."""
    if not isinstance(text, str) or not text:
        return False
    if sys.platform != "win32":
        return False

    try:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int

        opened = False
        for _ in range(5):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.02)

        if opened:
            h_mem = None
            try:
                encoded = (text + "\x00").encode("utf-16-le")
                h_mem = kernel32.GlobalAlloc(0x0002, len(encoded))
                if h_mem:
                    ptr = kernel32.GlobalLock(h_mem)
                    if ptr:
                        ctypes.memmove(ptr, encoded, len(encoded))
                        kernel32.GlobalUnlock(h_mem)
                        user32.EmptyClipboard()
                        if user32.SetClipboardData(13, h_mem):
                            h_mem = None
                            return True
            finally:
                if h_mem:
                    try:
                        kernel32.GlobalFree(h_mem)
                    except Exception:
                        pass
                try:
                    user32.CloseClipboard()
                except Exception:
                    pass
    except Exception:
        pass

    proc = None
    try:
        proc = subprocess.Popen(
            [_resolve_windows_powershell_exe(), "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Set-Clipboard -Value $input"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
        proc.communicate(input=text.encode("utf-8"), timeout=4.0)
        return proc.returncode == 0
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                proc.kill()
                proc.communicate(timeout=1.0)
            except Exception:
                pass
        return False
    except Exception:
        return False


def _resolve_windows_powershell_exe() -> str:
    """Mengembalikan path penuh powershell.exe di System32 bila tersedia, atau fallback 'powershell.exe'."""
    sys_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    cand = os.path.join(sys_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return cand if os.path.isfile(cand) else "powershell.exe"


_TOAST_AUMID = "com.algithaproject.myserver.companion.beta"

# Skrip PowerShell statis: title/body/AUMID/level dikirim HANYA via env vars dan di-escape XML
_WINRT_TOAST_PS_SCRIPT = r"""
$title = $env:MYSERVER_TOAST_TITLE
$body  = $env:MYSERVER_TOAST_BODY
$appId = $env:MYSERVER_TOAST_AUMID
try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $escTitle = [System.Security.SecurityElement]::Escape($title)
    $escBody  = [System.Security.SecurityElement]::Escape($body)
    $xmlStr = "<toast><visual><binding template='ToastText02'><text id='1'>$escTitle</text><text id='2'>$escBody</text></binding></visual></toast>"
    $doc = New-Object Windows.Data.Xml.Dom.XmlDocument
    $doc.LoadXml($xmlStr)
    $toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
} catch {
    Add-Type -AssemblyName System.Windows.Forms
    $notify = New-Object System.Windows.Forms.NotifyIcon
    $notify.Icon = [System.Drawing.SystemIcons]::Information
    $notify.BalloonTipIcon = if ($env:MYSERVER_TOAST_LEVEL -eq "error") { "Warning" } else { "Info" }
    $notify.BalloonTipTitle = $title
    $notify.BalloonTipText = $body
    $notify.Visible = $true
    $notify.ShowBalloonTip(4000)
    Start-Sleep -Seconds 1
    $notify.Dispose()
}
"""


def _get_winreg_module():
    """Mengembalikan modul winreg (atau stub pengujian jika dimuat pada Linux)."""
    if winreg is not None:
        return winreg
    return sys.modules.get("winreg")


def _ensure_toast_aumid_registered(icon_path=None):
    """Mendaftarkan HKCU AppUserModelId untuk WinRT Toast unpackaged secara best-effort."""
    if sys.platform != "win32":
        return False
    wreg = _get_winreg_module()
    if wreg is None:
        return False
    resolved_icon = str(icon_path or "").strip()
    if not resolved_icon:
        try:
            exe_path = get_gui_executable_path()
            if exe_path:
                cand = os.path.join(os.path.dirname(exe_path), "app_icon.ico")
                if os.path.isfile(cand):
                    resolved_icon = cand
        except Exception:
            resolved_icon = ""
    subkey = rf"Software\Classes\AppUserModelId\{_TOAST_AUMID}"
    key = None
    try:
        key = wreg.CreateKey(wreg.HKEY_CURRENT_USER, subkey)
        wreg.SetValueEx(key, "DisplayName", 0, wreg.REG_SZ, "MyServer")
        if resolved_icon:
            wreg.SetValueEx(key, "IconUri", 0, wreg.REG_SZ, resolved_icon)
        return True
    except Exception:
        return False
    finally:
        if key is not None:
            try:
                wreg.CloseKey(key)
            except Exception:
                pass


def _show_windows_toast(title: str, body: str, level: str = "info") -> bool:
    """Menampilkan Windows Toast Notification secara aman-injeksi melalui variabel lingkungan."""
    _ensure_toast_aumid_registered()
    if sys.platform != "win32":
        return False
    env = dict(os.environ)
    env["MYSERVER_TOAST_TITLE"] = str(title or "")
    env["MYSERVER_TOAST_BODY"] = str(body or "")
    env["MYSERVER_TOAST_AUMID"] = _TOAST_AUMID
    env["MYSERVER_TOAST_LEVEL"] = "error" if str(level or "").strip().lower() == "error" else "info"
    try:
        subprocess.Popen(
            [_resolve_windows_powershell_exe(), "-NoProfile", "-WindowStyle", "Hidden", "-Command", _WINRT_TOAST_PS_SCRIPT],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
        return True
    except Exception as exc:
        if logger_manager:
            logger_manager.log_debug(f"[ShareToast] Gagal menampilkan Windows Toast: {exc}")
        return False


def _format_share_toast_copy(code: str, lang: str = "id", basename: str = "") -> tuple[str, str]:
    """Memformat judul dan isi Windows Toast dwibahasa (EN/ID) sesuai kontrak UI Phase 11."""
    clean_code = str(code or "INVALID_PATH").strip().upper()
    is_en = str(lang or "id").strip().lower() == "en"
    clean_base = str(basename or "").strip()
    prefix = f"{clean_base} · " if clean_base else ""

    if clean_code == "OK_PUBLIC":
        if is_en:
            return ("Share link copied to clipboard", f"{prefix}Unlimited · No password")
        return ("Tautan berbagi disalin ke clipboard", f"{prefix}Tanpa batas · Tanpa sandi")

    if clean_code == "OK_LAN_FALLBACK":
        if is_en:
            return ("Share link copied to clipboard", f"{prefix}Local LAN URL only (Public Base URL not set)")
        return ("Tautan berbagi disalin ke clipboard", f"{prefix}Tautan LAN lokal saja (Public Base URL belum diatur)")

    table = {
        "LOCAL_DRIVE": {
            "en": (
                "Cannot Share This Item",
                "Only files or folders on a MyServer SMB drive can be shared. Move the item to a MyServer drive first.",
            ),
            "id": (
                "Tidak Dapat Membagikan Item Ini",
                "Hanya file atau folder pada drive SMB MyServer yang dapat dibagikan. Pindahkan item ke drive MyServer terlebih dahulu.",
            ),
        },
        "FOREIGN_NAS": {
            "en": (
                "Cannot Share This Item",
                "Only files or folders on a MyServer SMB drive can be shared. Move the item to a MyServer drive first.",
            ),
            "id": (
                "Tidak Dapat Membagikan Item Ini",
                "Hanya file atau folder pada drive SMB MyServer yang dapat dibagikan. Pindahkan item ke drive MyServer terlebih dahulu.",
            ),
        },
        "SHARE_NOT_MOUNTED_IN_BACKEND": {
            "en": (
                "Storage Share Not Accessible by Backend",
                "This ZimaOS share is not mounted under /app/storage in MyServer Backend. Add the volume in ZimaOS Docker Settings.",
            ),
            "id": (
                "Partisi Tidak Terpasang di Backend",
                "Share ZimaOS ini belum ter-mount ke /app/storage di MyServer Backend. Tambahkan volume melalui Settings Docker ZimaOS.",
            ),
        },
        "MULTI_ITEM_DROP": {
            "en": (
                "Select One Item Only",
                "Drag or right-click 1 file or 1 folder at a time to create a share link.",
            ),
            "id": (
                "Pilih Satu Item Saja",
                "Seret atau klik kanan 1 file atau 1 folder sekaligus untuk membuat tautan berbagi.",
            ),
        },
        "SERVER_OFFLINE": {
            "en": (
                "MyServer Backend Unreachable",
                "Cannot create share link while server or Backend is offline. Check connection in MyServer Companion.",
            ),
            "id": (
                "MyServer Backend Tidak Terjangkau",
                "Tidak dapat membuat tautan saat server atau Backend offline. Periksa koneksi di MyServer Companion.",
            ),
        },
        "BACKEND_OFFLINE": {
            "en": (
                "MyServer Backend Unreachable",
                "Cannot create share link while server or Backend is offline. Check connection in MyServer Companion.",
            ),
            "id": (
                "MyServer Backend Tidak Terjangkau",
                "Tidak dapat membuat tautan saat server atau Backend offline. Periksa koneksi di MyServer Companion.",
            ),
        },
        "UNAUTHENTICATED_SESSION": {
            "en": (
                "Backend Login Required",
                "Open MyServer Companion → Storage & Files to sign in to your Backend account before sharing.",
            ),
            "id": (
                "Login Akun Backend Diperlukan",
                "Buka MyServer Companion → Penyimpanan & Berkas untuk masuk ke akun Backend sebelum berbagi.",
            ),
        },
        "FORBIDDEN_PATH": {
            "en": (
                "Sharing Permission Denied",
                "Your Backend account does not have permission to share this storage partition. Contact your administrator.",
            ),
            "id": (
                "Izin Berbagi Ditolak",
                "Akun Backend Anda tidak memiliki izin untuk membagikan partisi ini. Hubungi administrator server.",
            ),
        },
        "INVALID_PATH": {
            "en": (
                "Cannot Share This Item",
                "Invalid or unsupported file path.",
            ),
            "id": (
                "Tidak Dapat Membagikan Item Ini",
                "Jalur file tidak valid atau tidak didukung.",
            ),
        },
    }
    entry = table.get(clean_code, table["INVALID_PATH"])
    return entry["en" if is_en else "id"]


def _notify_share_error_hook(err_code, err_message, raw_path=""):
    """Menampilkan Windows Toast Notification terlokalisasi saat resolusi share gagal."""
    cfg = config_manager.load_or_create_config() if config_manager else {}
    lang = str((cfg or {}).get("language", "id") or "id").strip().lower()
    title, msg = _format_share_toast_copy(err_code, lang=lang)
    return _show_windows_toast(title, msg, level="error")


def _handle_share_resolve(body=None):
    """Menangani POST /api/shares/resolve."""
    payload = body if isinstance(body, dict) else {}
    raw_path = payload.get("path")
    notify_on_error = bool(payload.get("notify_on_error", False))
    ok, res = _resolve_smb_share_target(raw_path)
    if ok:
        return 200, {"ok": True, "target": res}
    err_info = res if isinstance(res, dict) else {"code": "INVALID_PATH", "message": "Unable to resolve path."}
    err_code = err_info.get("code", "INVALID_PATH")
    err_msg = err_info.get("message", "Unable to resolve path.")
    if notify_on_error:
        try:
            _notify_share_error_hook(err_code, err_msg, raw_path=str(raw_path or ""))
        except Exception:
            pass
    return 200, {
        "ok": False,
        "code": err_code,
        "message": err_msg,
    }


def _handle_share_create(body=None):
    """Menangani POST /api/shares/create (tanpa pernah meneruskan public_base_url dari klien)."""
    payload = body if isinstance(body, dict) else {}
    raw_path = payload.get("path")
    if not isinstance(raw_path, str) or "\x00" in raw_path or not raw_path.strip():
        return 400, {"success": False, "code": "INVALID_PATH", "error": "Invalid or empty path."}

    cfg = config_manager.load_or_create_config() if config_manager else {}
    req_server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None

    clean_raw = raw_path.strip().strip('"')
    looks_like_os_path = clean_raw.startswith("\\\\") or (
        len(clean_raw) >= 2 and clean_raw[0].isalpha() and clean_raw[1] == ":"
    )

    if req_server_id and not looks_like_os_path:
        matched_srv = _select_target_server(cfg, target_server_id=req_server_id, strict=True)
        if not matched_srv:
            return 400, {"success": False, "code": "FOREIGN_NAS", "error": "Server target not found."}
        rel_segs = [s for s in clean_raw.replace("\\", "/").split("/") if s]
        if not rel_segs or any(s == ".." for s in rel_segs):
            return 400, {"success": False, "code": "INVALID_PATH", "error": "Invalid relative path."}
        canonical_rel = "/".join(rel_segs)
        backend_url = _resolve_share_backend_url(cfg, matched_srv)
        if not backend_url:
            return 503, {"success": False, "code": "SERVER_OFFLINE", "error": "Server backend URL unreachable."}
    else:
        r_ok, r_res = _resolve_smb_share_target(raw_path, cfg=cfg)
        if not r_ok:
            err_code = r_res.get("code", "INVALID_PATH")
            err_msg = r_res.get("message", "Unable to resolve path.")
            st_map = {
                "INVALID_PATH": 400,
                "LOCAL_DRIVE": 400,
                "FOREIGN_NAS": 400,
                "SHARE_NOT_MOUNTED_IN_BACKEND": 404,
                "FORBIDDEN_PATH": 403,
                "UNAUTHENTICATED_SESSION": 401,
                "SERVER_OFFLINE": 503,
                "BACKEND_OFFLINE": 502,
            }
            return st_map.get(err_code, 400), {"success": False, "code": err_code, "error": err_msg}
        canonical_rel = r_res["canonical_rel"]
        srv_id_res = r_res.get("server_id")
        matched_srv = _select_target_server(cfg, target_server_id=srv_id_res, strict=bool(srv_id_res))
        if not matched_srv:
            return 400, {"success": False, "code": "FOREIGN_NAS", "error": "Server target not found."}
        backend_url = r_res.get("backend_url") or _resolve_share_backend_url(cfg, matched_srv)

    exp_val = payload.get("expires_in_hours", None)
    clean_exp = None
    if exp_val is not None and exp_val != "":
        if isinstance(exp_val, bool):
            return 400, {"success": False, "code": "INVALID_EXPIRY", "error": "Invalid expiration hours."}
        try:
            hrs = int(exp_val)
            if float(exp_val) != float(hrs) or hrs < 1 or hrs > 8760:
                return 400, {"success": False, "code": "INVALID_EXPIRY", "error": "Expiration hours must be between 1 and 8760."}
            clean_exp = hrs
        except (TypeError, ValueError):
            return 400, {"success": False, "code": "INVALID_EXPIRY", "error": "Invalid expiration hours."}

    raw_pwd = payload.get("password", None)
    clean_pwd = str(raw_pwd).strip() if (isinstance(raw_pwd, str) and raw_pwd.strip()) else None

    raw_role = payload.get("role", None)
    if raw_role is None or (isinstance(raw_role, str) and not raw_role.strip()):
        clean_role = "viewer"
    elif isinstance(raw_role, str) and raw_role.strip().lower() in ("viewer", "editor"):
        clean_role = raw_role.strip().lower()
    else:
        return 400, {"success": False, "code": "INVALID_ROLE", "error": "Role must be viewer or editor."}

    raw_max_mb = payload.get("max_upload_mb", None)
    clean_max_mb = None
    if raw_max_mb is not None and not (isinstance(raw_max_mb, str) and not raw_max_mb.strip()):
        if isinstance(raw_max_mb, (bool, float)):
            return 400, {
                "success": False,
                "code": "INVALID_MAX_UPLOAD_MB",
                "error": "Max file size must be between 1 and 102400 MB.",
            }
        try:
            if isinstance(raw_max_mb, int):
                mb_val = raw_max_mb
            elif isinstance(raw_max_mb, str) and raw_max_mb.strip().isdigit():
                mb_val = int(raw_max_mb.strip())
            else:
                raise ValueError("not integer")
            if mb_val < 1 or mb_val > 102400:
                return 400, {
                    "success": False,
                    "code": "INVALID_MAX_UPLOAD_MB",
                    "error": "Max file size must be between 1 and 102400 MB.",
                }
            clean_max_mb = mb_val
        except (TypeError, ValueError):
            return 400, {
                "success": False,
                "code": "INVALID_MAX_UPLOAD_MB",
                "error": "Max file size must be between 1 and 102400 MB.",
            }

    backend_body = {
        "path": canonical_rel,
        "password": clean_pwd,
        "expires_in_hours": clean_exp,
        "role": clean_role,
        "max_upload_mb": clean_max_mb,
    }
    if isinstance(payload.get("label"), str) and payload.get("label").strip():
        backend_body["label"] = payload.get("label").strip()

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        "/api/v1/storage/shares",
        method="POST",
        json_body=backend_body,
        backend_url=backend_url,
    )

    if st_code == 0 or st_code >= 500:
        return 502, {"success": False, "code": "BACKEND_OFFLINE", "error": "MyServer Backend is offline or unreachable."}
    if st_code == 401:
        return 401, {"success": False, "code": "UNAUTHENTICATED_SESSION", "error": "Backend session is unauthenticated or expired."}
    if st_code == 403:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Access denied.") if isinstance(resp_data, dict) else "Access denied."
        return 403, {"success": False, "code": "FORBIDDEN_PATH", "error": detail}
    if st_code == 404:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Item not found.") if isinstance(resp_data, dict) else "Item not found."
        return 404, {"success": False, "code": "NOT_FOUND", "error": detail}
    if st_code == 400:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Invalid share request.") if isinstance(resp_data, dict) else "Invalid share request."
        return 400, {"success": False, "code": "BAD_REQUEST", "error": detail}
    if st_code not in (200, 201) or not isinstance(resp_data, dict):
        return (st_code or 502), {"success": False, "code": "BACKEND_ERROR", "error": f"Backend error (HTTP {st_code})."}

    share = resp_data.get("share") if isinstance(resp_data.get("share"), dict) else resp_data
    raw_share_url = (share.get("share_url") if isinstance(share, dict) else "") or ""
    full_url, is_lan_fallback = _assemble_share_url(raw_share_url, backend_url)

    copy_requested = bool(payload.get("copy_to_clipboard", True))
    clipboard_copied = False
    if copy_requested and full_url:
        clipboard_copied = bool(_write_windows_clipboard(full_url))

    return 200, {
        "success": True,
        "share": share,
        "share_url": full_url,
        "is_lan_fallback": bool(is_lan_fallback),
        "clipboard_copied": bool(clipboard_copied),
    }


def _handle_share_list(body=None):
    """Menangani POST /api/shares/list dengan mempertahankan urutan dari Backend dan menambahkan resolved_url."""
    payload = body if isinstance(body, dict) else {}
    cfg = config_manager.load_or_create_config() if config_manager else {}
    req_server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None
    matched_srv = _select_target_server(cfg, target_server_id=req_server_id, strict=bool(req_server_id))
    if not matched_srv:
        return 400, {"success": False, "code": "FOREIGN_NAS", "error": "Server target not found."}

    backend_url = _resolve_share_backend_url(cfg, matched_srv)
    if not backend_url:
        return 503, {"success": False, "code": "SERVER_OFFLINE", "error": "Server backend URL unreachable."}

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        "/api/v1/storage/shares?include_revoked=false",
        method="GET",
        backend_url=backend_url,
    )
    if st_code == 0 or st_code >= 500:
        return 502, {"success": False, "code": "BACKEND_OFFLINE", "error": "MyServer Backend is offline or unreachable."}
    if st_code == 401:
        return 401, {"success": False, "code": "UNAUTHENTICATED_SESSION", "error": "Backend session is unauthenticated or expired."}
    if st_code == 403:
        return 403, {"success": False, "code": "FORBIDDEN_PATH", "error": "Access denied."}
    if st_code != 200 or not isinstance(resp_data, dict):
        return (st_code or 502), {"success": False, "code": "BACKEND_ERROR", "error": f"Backend error (HTTP {st_code})."}

    raw_target_path = payload.get("target_path")
    target_norm = None
    if isinstance(raw_target_path, str) and raw_target_path.strip():
        target_norm = "/".join(p for p in raw_target_path.strip().replace("\\", "/").split("/") if p)

    enriched = []
    for item in (resp_data.get("shares") or []):
        if not isinstance(item, dict):
            continue
        if target_norm is not None:
            item_rel = "/".join(p for p in str(item.get("target_path") or "").strip().replace("\\", "/").split("/") if p)
            if item_rel != target_norm:
                continue
        entry = dict(item)
        resolved_url, is_lan_fb = _assemble_share_url(entry.get("share_url"), backend_url)
        entry["resolved_url"] = resolved_url
        entry["is_lan_fallback"] = bool(is_lan_fb)
        enriched.append(entry)

    return 200, {
        "success": True,
        "shares": enriched,
        "public_base_url": str(resp_data.get("public_base_url") or ""),
        "is_admin": bool(resp_data.get("is_admin", False)),
        "username": str(resp_data.get("username") or ""),
        "backend_url": backend_url,
    }


def _handle_share_revoke(body=None):
    """Menangani POST /api/shares/revoke dengan validasi ketat token regex sebelum interpolasi URL."""
    payload = body if isinstance(body, dict) else {}
    raw_token = payload.get("token")
    if not isinstance(raw_token, str):
        return 400, {"success": False, "code": "INVALID_TOKEN", "error": "Invalid share token."}
    clean_token = raw_token.strip()
    if not clean_token or not _SHARE_TOKEN_RE.match(clean_token):
        return 400, {"success": False, "code": "INVALID_TOKEN", "error": "Invalid share token format."}

    cfg = config_manager.load_or_create_config() if config_manager else {}
    req_server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None
    matched_srv = _select_target_server(cfg, target_server_id=req_server_id, strict=bool(req_server_id))
    if not matched_srv:
        return 400, {"success": False, "code": "FOREIGN_NAS", "error": "Server target not found."}

    backend_url = _resolve_share_backend_url(cfg, matched_srv)
    if not backend_url:
        return 503, {"success": False, "code": "SERVER_OFFLINE", "error": "Server backend URL unreachable."}

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        f"/api/v1/storage/shares/{urllib.parse.quote(clean_token, safe='')}",
        method="DELETE",
        backend_url=backend_url,
    )
    if st_code == 0 or st_code >= 500:
        return 502, {"success": False, "code": "BACKEND_OFFLINE", "error": "MyServer Backend is offline or unreachable."}
    if st_code == 401:
        return 401, {"success": False, "code": "UNAUTHENTICATED_SESSION", "error": "Backend session is unauthenticated or expired."}
    if st_code == 403:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Not authorized to revoke this share.") if isinstance(resp_data, dict) else "Not authorized to revoke this share."
        return 403, {"success": False, "code": "FORBIDDEN_PATH", "error": detail}
    if st_code == 404:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Share link already revoked or not found.") if isinstance(resp_data, dict) else "Share link already revoked or not found."
        return 200, {"success": False, "already_revoked": True, "code": "NOT_FOUND", "error": detail}
    if st_code != 200:
        return (st_code or 502), {"success": False, "code": "BACKEND_ERROR", "error": f"Backend error (HTTP {st_code})."}

    return 200, {"success": True, "token": clean_token, "status": "revoked"}


def _handle_share_settings(body=None):
    """Menangani POST /api/shares/settings (PUT /api/v1/storage/shares/settings; HTTP 403 untuk non-admin)."""
    payload = body if isinstance(body, dict) else {}
    raw_base = payload.get("public_base_url", "")
    if raw_base is None:
        raw_base = ""
    if not isinstance(raw_base, str):
        return 400, {"success": False, "code": "INVALID_URL", "error": "Public Base URL must be a string."}

    clean_url = raw_base.strip().rstrip("/")
    if clean_url:
        low = clean_url.lower()
        if not (low.startswith("http://") or low.startswith("https://")) or any(ch.isspace() for ch in clean_url):
            return 400, {"success": False, "code": "INVALID_URL", "error": "Public Base URL must start with http:// or https://."}
        parsed_u = urllib.parse.urlparse(clean_url)
        if not parsed_u.netloc:
            return 400, {"success": False, "code": "INVALID_URL", "error": "Public Base URL must include a valid host."}

    cfg = config_manager.load_or_create_config() if config_manager else {}
    req_server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None
    matched_srv = _select_target_server(cfg, target_server_id=req_server_id, strict=bool(req_server_id))
    if not matched_srv:
        return 400, {"success": False, "code": "FOREIGN_NAS", "error": "Server target not found."}

    backend_url = _resolve_share_backend_url(cfg, matched_srv)
    if not backend_url:
        return 503, {"success": False, "code": "SERVER_OFFLINE", "error": "Server backend URL unreachable."}

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        "/api/v1/storage/shares/settings",
        method="PUT",
        json_body={"public_base_url": clean_url},
        backend_url=backend_url,
    )
    if st_code == 0 or st_code >= 500:
        return 502, {"success": False, "code": "BACKEND_OFFLINE", "error": "MyServer Backend is offline or unreachable."}
    if st_code == 401:
        return 401, {"success": False, "code": "UNAUTHENTICATED_SESSION", "error": "Backend session is unauthenticated or expired."}
    if st_code == 403:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Only administrators may update Public Base URL.") if isinstance(resp_data, dict) else "Only administrators may update Public Base URL."
        return 403, {"success": False, "code": "FORBIDDEN_ADMIN_ONLY", "error": detail}
    if st_code == 400:
        detail = (resp_data.get("detail") or resp_data.get("error") or "Invalid Public Base URL.") if isinstance(resp_data, dict) else "Invalid Public Base URL."
        return 400, {"success": False, "code": "BAD_REQUEST", "error": detail}
    if st_code != 200 or not isinstance(resp_data, dict):
        return (st_code or 502), {"success": False, "code": "BACKEND_ERROR", "error": f"Backend error (HTTP {st_code})."}

    return 200, {
        "success": True,
        "public_base_url": str(resp_data.get("public_base_url", clean_url) or ""),
    }


def _handle_share_copy_clipboard(body=None):
    """Menangani POST /api/shares/copy_clipboard."""
    payload = body if isinstance(body, dict) else {}
    text = payload.get("text")
    if not isinstance(text, str) or not text:
        return 400, {"success": False, "error": "Text is required."}
    return 200, {"success": bool(_write_windows_clipboard(text))}


def _handle_share_quick(body=None):
    """Menangani POST /api/shares/quick tanpa jendela UI dengan preset tetap Unlimited / tanpa sandi."""
    payload = body if isinstance(body, dict) else {}
    raw_path = payload.get("path")
    cfg = config_manager.load_or_create_config() if config_manager else {}
    lang = str((cfg or {}).get("language", "id") or "id").strip().lower()

    r_ok, r_res = _resolve_smb_share_target(raw_path, cfg=cfg)
    if not r_ok:
        err_info = r_res if isinstance(r_res, dict) else {"code": "INVALID_PATH", "message": "Unable to resolve path."}
        err_code = err_info.get("code", "INVALID_PATH")
        err_msg = err_info.get("message", "Unable to resolve path.")
        title, msg = _format_share_toast_copy(err_code, lang=lang)
        _show_windows_toast(title, msg, level="error")
        return 200, {
            "success": False,
            "ok": False,
            "code": err_code,
            "message": err_msg,
            "toast_title": title,
            "toast_body": msg,
        }

    canonical_rel = r_res["canonical_rel"]
    basename = str(r_res.get("basename") or "").strip()
    srv_id_res = r_res.get("server_id")
    matched_srv = _select_target_server(cfg, target_server_id=srv_id_res, strict=bool(srv_id_res))
    if not matched_srv:
        title, msg = _format_share_toast_copy("FOREIGN_NAS", lang=lang)
        _show_windows_toast(title, msg, level="error")
        return 200, {
            "success": False,
            "ok": False,
            "code": "FOREIGN_NAS",
            "message": "Server target not found.",
            "toast_title": title,
            "toast_body": msg,
        }
    backend_url = r_res.get("backend_url") or _resolve_share_backend_url(cfg, matched_srv)

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        "/api/v1/storage/shares",
        method="POST",
        json_body={"path": canonical_rel, "expires_in_hours": None, "password": None, "role": "viewer"},
        backend_url=backend_url,
    )

    if st_code not in (200, 201) or not isinstance(resp_data, dict):
        if st_code == 0 or st_code >= 500:
            err_code = "BACKEND_OFFLINE"
            default_err = "MyServer Backend is offline or unreachable."
        elif st_code == 401:
            err_code = "UNAUTHENTICATED_SESSION"
            default_err = "Backend session is unauthenticated or expired."
        elif st_code == 403:
            err_code = "FORBIDDEN_PATH"
            default_err = "Access denied."
        elif st_code == 404:
            err_code = "SHARE_NOT_MOUNTED_IN_BACKEND"
            default_err = "Item or storage share not found."
        else:
            err_code = "BACKEND_OFFLINE"
            default_err = f"Backend error (HTTP {st_code})."
        detail = (
            (resp_data.get("detail") or resp_data.get("error") or default_err)
            if isinstance(resp_data, dict)
            else default_err
        )
        title, msg = _format_share_toast_copy(err_code, lang=lang)
        _show_windows_toast(title, msg, level="error")
        return 200, {
            "success": False,
            "ok": False,
            "code": err_code,
            "error": detail,
            "toast_title": title,
            "toast_body": msg,
        }

    share = resp_data.get("share") if isinstance(resp_data.get("share"), dict) else resp_data
    raw_share_url = (share.get("share_url") if isinstance(share, dict) else "") or ""
    full_url, is_lan_fallback = _assemble_share_url(raw_share_url, backend_url)

    copied = bool(_write_windows_clipboard(full_url)) if full_url else False
    toast_code = "OK_LAN_FALLBACK" if is_lan_fallback else "OK_PUBLIC"
    title, msg = _format_share_toast_copy(toast_code, lang=lang, basename=basename)
    _show_windows_toast(title, msg, level="info")

    return 200, {
        "success": True,
        "ok": True,
        "code": toast_code,
        "share": share,
        "share_url": full_url,
        "is_lan_fallback": bool(is_lan_fallback),
        "clipboard_copied": copied,
        "toast_title": title,
        "toast_body": msg,
    }


_INTERNAL_SHARE_ROLES = ("viewer", "editor", "administrator")


def _share_accounts_select_server(payload):
    """Memilih server target dengan validasi strict FOREIGN_NAS dan resolusi URL Backend."""
    cfg = config_manager.load_or_create_config() if config_manager else {}
    req_server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None
    matched_srv = _select_target_server(cfg, target_server_id=req_server_id, strict=bool(req_server_id))
    if not matched_srv:
        return None, None, None, (400, {"success": False, "code": "FOREIGN_NAS", "error": "Server target not found."})
    backend_url = _resolve_share_backend_url(cfg, matched_srv)
    if not backend_url:
        return None, None, None, (503, {"success": False, "code": "SERVER_OFFLINE", "error": "Server backend URL unreachable."})
    return cfg, matched_srv, backend_url, None


def _map_share_account_backend_error(st_code, resp_data):
    """Memetakan status HTTP Backend ke format respons terstandar Core API."""
    if st_code == 0 or st_code >= 500:
        return 502, {"success": False, "code": "BACKEND_OFFLINE", "error": "MyServer Backend is offline or unreachable."}
    if st_code == 401:
        return 401, {"success": False, "code": "UNAUTHENTICATED_SESSION", "error": "Backend session is unauthenticated or expired."}
    detail_403 = (resp_data.get("detail") or resp_data.get("error") or "Access denied.") if isinstance(resp_data, dict) else "Access denied."
    if st_code == 403:
        return 403, {"success": False, "code": "FORBIDDEN_PATH", "error": detail_403}
    detail_404 = (resp_data.get("detail") or resp_data.get("error") or "Item not found.") if isinstance(resp_data, dict) else "Item not found."
    if st_code == 404:
        return 404, {"success": False, "code": "NOT_FOUND", "error": detail_404}
    if st_code == 400:
        detail_400 = (resp_data.get("detail") or resp_data.get("error") or "Invalid request.") if isinstance(resp_data, dict) else "Invalid request."
        return 400, {"success": False, "code": "BAD_REQUEST", "error": detail_400}
    return (st_code or 502), {"success": False, "code": "BACKEND_ERROR", "error": f"Backend error (HTTP {st_code})."}


def _validate_share_target_path(raw_path):
    """Memvalidasi target_path relatif agar bebas null-byte dan traversal '..'."""
    if not isinstance(raw_path, str) or "\x00" in raw_path or not raw_path.strip():
        return None
    segs = [s for s in raw_path.strip().replace("\\", "/").split("/") if s]
    if not segs or any(s in (".", "..") for s in segs):
        return None
    return "/".join(segs)


def _parse_positive_grant_id(raw_gid):
    """Memvalidasi grant_id secara ketat sebagai integer positif sebelum interpolasi URL."""
    if isinstance(raw_gid, (bool, float)) or raw_gid is None:
        return None
    if isinstance(raw_gid, int):
        return raw_gid if raw_gid > 0 else None
    if isinstance(raw_gid, str):
        s = raw_gid.strip()
        if s.isdigit():
            val = int(s)
            return val if val > 0 else None
    return None


def _handle_share_accounts_candidates(body=None):
    """Menangani POST /api/shares/accounts/candidates (GET /api/v1/storage/share-accounts)."""
    payload = body if isinstance(body, dict) else {}
    cfg, matched_srv, backend_url, err = _share_accounts_select_server(payload)
    if err:
        return err

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        "/api/v1/storage/share-accounts",
        method="GET",
        backend_url=backend_url,
    )
    if st_code != 200 or not isinstance(resp_data, dict):
        return _map_share_account_backend_error(st_code, resp_data)

    return 200, {"success": True, "accounts": resp_data.get("accounts", [])}


def _handle_share_accounts_list(body=None):
    """Menangani POST /api/shares/accounts/list (GET /api/v1/storage/account-shares?target_path=...)."""
    payload = body if isinstance(body, dict) else {}
    raw_path = payload.get("target_path") if payload.get("target_path") is not None else payload.get("targetPath")
    clean_path = _validate_share_target_path(raw_path)
    if not clean_path:
        return 400, {"success": False, "code": "INVALID_PATH", "error": "Invalid or empty target_path."}

    cfg, matched_srv, backend_url, err = _share_accounts_select_server(payload)
    if err:
        return err

    ep = f"/api/v1/storage/account-shares?target_path={urllib.parse.quote(clean_path, safe='')}"
    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        ep,
        method="GET",
        backend_url=backend_url,
    )
    if st_code != 200 or not isinstance(resp_data, dict):
        return _map_share_account_backend_error(st_code, resp_data)

    return 200, {
        "success": True,
        "shares": resp_data.get("shares", []),
        "caller_role": resp_data.get("caller_role"),
    }


def _handle_share_accounts_grant(body=None):
    """Menangani POST /api/shares/accounts/grant (POST /api/v1/storage/account-shares)."""
    payload = body if isinstance(body, dict) else {}
    raw_path = payload.get("target_path") if payload.get("target_path") is not None else payload.get("targetPath")
    clean_path = _validate_share_target_path(raw_path)
    if not clean_path:
        return 400, {"success": False, "code": "INVALID_PATH", "error": "Invalid or empty target_path."}

    raw_user = payload.get("grantee_username") if payload.get("grantee_username") is not None else payload.get("granteeUsername")
    if not isinstance(raw_user, str) or "\x00" in raw_user or not raw_user.strip():
        return 400, {"success": False, "code": "INVALID_USERNAME", "error": "Invalid or empty grantee_username."}
    clean_user = raw_user.strip()

    raw_role = payload.get("role")
    if not isinstance(raw_role, str) or raw_role.strip().lower() not in _INTERNAL_SHARE_ROLES:
        return 400, {"success": False, "code": "INVALID_ROLE", "error": "Role must be viewer, editor, or administrator."}
    clean_role = raw_role.strip().lower()

    cfg, matched_srv, backend_url, err = _share_accounts_select_server(payload)
    if err:
        return err

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        "/api/v1/storage/account-shares",
        method="POST",
        json_body={
            "target_path": clean_path,
            "grantee_username": clean_user,
            "role": clean_role,
        },
        backend_url=backend_url,
    )
    if st_code not in (200, 201) or not isinstance(resp_data, dict):
        return _map_share_account_backend_error(st_code, resp_data)

    return 200, {"success": True, "share": resp_data.get("share")}


def _handle_share_accounts_update(body=None):
    """Menangani POST /api/shares/accounts/update (PATCH /api/v1/storage/account-shares/{grant_id})."""
    payload = body if isinstance(body, dict) else {}
    raw_gid = payload.get("grant_id") if payload.get("grant_id") is not None else payload.get("grantId")
    clean_gid = _parse_positive_grant_id(raw_gid)
    if clean_gid is None:
        return 400, {"success": False, "code": "INVALID_GRANT_ID", "error": "Invalid grant_id."}

    raw_role = payload.get("role")
    if not isinstance(raw_role, str) or raw_role.strip().lower() not in _INTERNAL_SHARE_ROLES:
        return 400, {"success": False, "code": "INVALID_ROLE", "error": "Role must be viewer, editor, or administrator."}
    clean_role = raw_role.strip().lower()

    cfg, matched_srv, backend_url, err = _share_accounts_select_server(payload)
    if err:
        return err

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        f"/api/v1/storage/account-shares/{clean_gid}",
        method="PATCH",
        json_body={"role": clean_role},
        backend_url=backend_url,
    )
    if st_code != 200 or not isinstance(resp_data, dict):
        return _map_share_account_backend_error(st_code, resp_data)

    return 200, {"success": True, "share": resp_data.get("share")}


def _handle_share_accounts_revoke(body=None):
    """Menangani POST /api/shares/accounts/revoke (DELETE /api/v1/storage/account-shares/{grant_id})."""
    payload = body if isinstance(body, dict) else {}
    raw_gid = payload.get("grant_id") if payload.get("grant_id") is not None else payload.get("grantId")
    clean_gid = _parse_positive_grant_id(raw_gid)
    if clean_gid is None:
        return 400, {"success": False, "code": "INVALID_GRANT_ID", "error": "Invalid grant_id."}

    cfg, matched_srv, backend_url, err = _share_accounts_select_server(payload)
    if err:
        return err

    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        f"/api/v1/storage/account-shares/{clean_gid}",
        method="DELETE",
        backend_url=backend_url,
    )
    if st_code != 200:
        return _map_share_account_backend_error(st_code, resp_data)

    return 200, {"success": True, "grant_id": clean_gid}


def _handle_share_device_targets(body=None):
    """Menangani POST /api/shares/device_targets (GET /api/v1/storage/device-targets)."""
    payload = body if isinstance(body, dict) else {}
    cfg, matched_srv, backend_url, err = _share_accounts_select_server(payload)
    if err:
        return 200, {
            "success": False,
            "offline": True,
            "targets": [],
            "own_devices": [],
            "other_accounts": [],
            "error": err[1].get("error") if isinstance(err[1], dict) else "Server unavailable.",
        }

    ident = _get_desktop_device_identity()
    self_dev_id = str(ident.get("device_id") or "").strip()
    excl_q = f"&exclude_device_id={urllib.parse.quote(self_dev_id, safe='')}" if self_dev_id else ""
    ep = f"/api/v1/storage/device-targets?include_cross_account=1{excl_q}"
    st_code, resp_data, _ = _backend_share_request(
        matched_srv,
        cfg,
        ep,
        method="GET",
        backend_url=backend_url,
    )
    if st_code == 404:
        st_code, resp_data, _ = _backend_share_request(
            matched_srv,
            cfg,
            "/api/v1/storage/desktop-targets?include_cross_account=1",
            method="GET",
            backend_url=backend_url,
        )
    if st_code != 200 or not isinstance(resp_data, dict):
        return 200, {
            "success": False,
            "offline": (st_code == 0 or st_code >= 500),
            "targets": [],
            "own_devices": [],
            "other_accounts": [],
            "error": (resp_data.get("detail") or resp_data.get("error") or f"HTTP {st_code}") if isinstance(resp_data, dict) else f"HTTP {st_code}",
        }

    targets = resp_data.get("targets") if isinstance(resp_data.get("targets"), list) else []
    own_devices = resp_data.get("own_devices") if isinstance(resp_data.get("own_devices"), list) else [t for t in targets if isinstance(t, dict) and t.get("is_own_account", True)]
    other_accounts = resp_data.get("other_accounts") if isinstance(resp_data.get("other_accounts"), list) else []
    return 200, {
        "success": True,
        "offline": False,
        "self_device_id": self_dev_id,
        "targets": targets,
        "own_devices": own_devices,
        "other_accounts": other_accounts,
    }


def _handle_share_send_to_device(body=None):
    """Unified Any-to-Any Send to Device dispatcher (PC->PC, PC->Phone, or Mobile Inbox fallback)."""
    payload = body if isinstance(body, dict) else {}
    file_path = str(payload.get("path") or "").strip().strip('"')
    canonical_rel = _validate_share_target_path(payload.get("canonical_rel"))
    platform = str(payload.get("platform") or "").strip().lower()
    is_inbox = bool(payload.get("is_inbox", False))
    target_device_id = str(payload.get("target_device_id") or "").strip()[:80]
    target_device_name = str(payload.get("target_device_name") or "").strip()[:80]
    target_username = str(payload.get("target_username") or "").strip().lower()[:80]
    server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip()
    is_dir_flag = bool(payload.get("is_dir", False))
    is_local_only = bool(payload.get("is_local_only", False))

    ident = _get_desktop_device_identity()
    sender_name = ident.get("device_name") or "Desktop"
    sender_id = ident.get("device_id") or ""

    # Determine whether this item is an SMB storage file eligible for zero-reupload backend staging
    cfg = config_manager.load_or_create_config() if config_manager else {}
    smb_rel = ""
    matched_srv = None
    backend_url = ""
    if not is_local_only and not is_dir_flag:
        if canonical_rel:
            srv_cand = _select_target_server(cfg, target_server_id=(server_id or None), strict=bool(server_id))
            if isinstance(srv_cand, dict):
                b_url = _resolve_share_backend_url(cfg, srv_cand)
                if b_url:
                    smb_rel = canonical_rel
                    matched_srv = srv_cand
                    backend_url = b_url
        elif file_path:
            ok_smb, smb_info = _resolve_smb_share_target(file_path, cfg)
            if ok_smb and isinstance(smb_info, dict) and not smb_info.get("is_dir") and smb_info.get("canonical_rel"):
                srv_cand = _select_target_server(cfg, target_server_id=(smb_info.get("server_id") or server_id or None), strict=False)
                if isinstance(srv_cand, dict):
                    b_url = _resolve_share_backend_url(cfg, srv_cand)
                    if b_url:
                        smb_rel = str(smb_info["canonical_rel"])
                        matched_srv = srv_cand
                        backend_url = b_url

    # Route 1: Mobile Inbox or Android/iOS phone
    if is_inbox or platform in ("android", "ios"):
        eff_target_dev = "" if is_inbox else target_device_id
        dest_label = target_device_name or ("Mobile Inbox" if is_inbox else "Phone")
        if smb_rel and matched_srv and backend_url:
            st_code, resp_data, _ = _backend_share_request(
                matched_srv,
                cfg,
                "/api/v1/mobile-share/from-storage",
                method="POST",
                json_body={
                    "path": smb_rel,
                    "target_device_id": eff_target_dev,
                    "device_name": sender_name,
                    "device_id": sender_id,
                },
                backend_url=backend_url,
            )
            if 200 <= st_code < 300 and isinstance(resp_data, dict):
                return 200, {
                    "success": True,
                    "mode": "instant",
                    "target_device_name": dest_label,
                    "item": resp_data.get("item"),
                }
            if st_code != 404:
                detail = (resp_data.get("detail") or resp_data.get("error") or f"HTTP {st_code}") if isinstance(resp_data, dict) else f"HTTP {st_code}"
                return (st_code if 400 <= st_code < 600 else 502), {"success": False, "error": detail}
        if not file_path or not (os.path.isfile(file_path) or os.path.isdir(file_path)):
            return 400, {"success": False, "error": "File or folder not found."}
        res = _transfer_manager.dispatch_mobile_share(
            target_path=file_path,
            device_name=sender_name,
            device_id=sender_id,
            server_id=server_id,
            target_device_id=eff_target_dev,
            target_device_name=dest_label,
        )
        return (200 if res.get("success") else 400), {**res, "max_workers": _transfer_manager.max_workers}

    # Route 2: Desktop PC (PC -> PC)
    if platform == "desktop":
        if not target_device_id:
            return 400, {"success": False, "error": "Target PC device_id is required."}
        dest_label = target_device_name or target_device_id
        if smb_rel and matched_srv and backend_url:
            disp_body = {"path": smb_rel, "device_id": target_device_id}
            if target_username:
                disp_body["target_username"] = target_username
            st_code, resp_data, _ = _backend_share_request(
                matched_srv,
                cfg,
                "/api/v1/storage/share-to-desktop",
                method="POST",
                json_body=disp_body,
                backend_url=backend_url,
            )
            if 200 <= st_code < 300 and isinstance(resp_data, dict):
                pending = bool(resp_data.get("pending_approval"))
                delivered = int(resp_data.get("delivered") or 0)
                if not pending and delivered <= 0:
                    return 404, {"success": False, "error": f"{dest_label} is offline or unreachable."}
                return 200, {
                    "success": True,
                    "mode": "instant",
                    "pending_approval": pending,
                    "delivered": delivered,
                    "target_device_name": dest_label,
                }
            detail = (resp_data.get("detail") or resp_data.get("error") or f"HTTP {st_code}") if isinstance(resp_data, dict) else f"HTTP {st_code}"
            return (st_code if 400 <= st_code < 600 else 502), {"success": False, "error": detail}
        if not file_path or not (os.path.isfile(file_path) or os.path.isdir(file_path)):
            return 400, {"success": False, "error": "File or folder not found."}
        res = _transfer_manager.dispatch_desktop_share(
            target_path=file_path,
            target_device_id=target_device_id,
            target_device_name=dest_label,
            target_username=target_username,
            server_id=server_id,
        )
        return (200 if res.get("success") else 400), {**res, "max_workers": _transfer_manager.max_workers}

    return 400, {"success": False, "error": "Unsupported target platform."}


def _get_transfer_backend_session(server_id=None):
    """Memperoleh (server_id, server_name, backend_url, bearer_token) dengan isolasi kredensial SECH-03."""
    cfg = config_manager.load_or_create_config() if config_manager else {}
    req_sid = str(server_id or "").strip() or None
    srv = _select_target_server(cfg, target_server_id=req_sid, strict=bool(req_sid))
    if not isinstance(srv, dict):
        raise RuntimeError("BACKEND_SESSION_UNAVAILABLE")
    backend_url = _resolve_share_backend_url(cfg, srv)
    if not backend_url:
        raise RuntimeError("BACKEND_SESSION_UNAVAILABLE")
    st_code, _data, token = _backend_share_request(
        srv, cfg, "/api/v1/storage/disks", method="GET", backend_url=backend_url
    )
    if st_code == 401 or not token:
        raise RuntimeError("BACKEND_SESSION_UNAUTHENTICATED")
    if st_code == 0 or st_code >= 500:
        raise RuntimeError("BACKEND_SESSION_UNAVAILABLE")
    sid = str(srv.get("id") or "")
    sname = str(srv.get("name") or sid)
    return (sid, sname, backend_url, str(token))


_transfer_manager = http_transfer_manager.HttpTransferManager(
    resolve_smb_target_fn=_resolve_smb_share_target,
    get_backend_session_fn=_get_transfer_backend_session,
    notify_local_dir_fn=smb_mount_manager.notify_local_folder_updated,
    on_toast_fn=_show_windows_toast,
)


def _show_transfer_toast(title_id: str, body_id: str, title_en: str, body_en: str, level: str = "info") -> bool:
    """Menampilkan Windows Toast dwibahasa (ID/EN) mengikuti preferensi bahasa konfigurasi aktif."""
    cfg = config_manager.load_or_create_config() if config_manager else {}
    lang = str((cfg or {}).get("language", "en") or "en").strip().lower()
    if lang == "en":
        return _show_windows_toast(title_en, body_en, level=level)
    return _show_windows_toast(title_id, body_id, level=level)


def _handle_transfer_copy(body=None):
    """Jalur masuk tunggal POST /api/transfer/copy untuk hotkey, context_menu, dan companion."""
    payload = body if isinstance(body, dict) else {}
    source = str(payload.get("source") or "hotkey").strip().lower()
    cfg = config_manager.load_or_create_config() if config_manager else {}

    if source == "companion":
        req_sid = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None
        srv = _select_target_server(cfg, target_server_id=req_sid, strict=bool(req_sid))
        if not isinstance(srv, dict):
            return 400, {"success": False, "code": "FOREIGN_NAS", "error": "Target server not found."}
        sid = str(srv.get("id") or "")
        sname = str(srv.get("name") or sid)

        norm_items = []
        raw_items = payload.get("items")
        if isinstance(raw_items, list):
            for it in raw_items:
                if isinstance(it, dict):
                    rel = str(it.get("relative_path") or it.get("rel_path") or it.get("path") or "").strip().strip("/")
                    if not rel:
                        continue
                    norm_items.append({
                        "rel_path": rel,
                        "name": str(it.get("name") or rel.split("/")[-1]),
                        "is_dir": it.get("is_dir") if isinstance(it.get("is_dir"), bool) else None,
                        "size": int(it.get("size") or 0),
                    })
                else:
                    rel = str(it or "").strip().strip("/")
                    if rel:
                        norm_items.append({
                            "rel_path": rel,
                            "name": rel.split("/")[-1],
                            "is_dir": None,
                            "size": 0,
                        })
        elif isinstance(payload.get("relative_paths"), list):
            for rel_str in payload.get("relative_paths"):
                rel = str(rel_str or "").strip().strip("/")
                if rel:
                    norm_items.append({
                        "rel_path": rel,
                        "name": rel.split("/")[-1],
                        "is_dir": None,
                        "size": 0,
                    })

        if not norm_items:
            return 200, {"success": False, "code": "EMPTY_SELECTION", "error": "No items selected."}

        snap = _transfer_manager.set_clipboard_server(sid, sname, norm_items, source_origin="companion")
        cnt = len(snap.get("items") or [])
        _show_transfer_toast(
            "Clipboard MyServer",
            f"{cnt} item disalin ke Clipboard MyServer",
            "MyServer Clipboard",
            f"{cnt} item(s) copied to MyServer Clipboard",
            level="info",
        )
        return 200, {"success": True, "clipboard": {**snap, "kind": snap.get("mode") or "empty"}}

    if source == "hotkey":
        fg_hwnd = int(payload.get("fg_hwnd") or 0)
        top_tab_hwnd = int(payload.get("top_tab_hwnd") or 0)
        if logger_manager:
            logger_manager.log_info(f"[Transfer] /api/transfer/copy hotkey fg_hwnd={fg_hwnd} top_tab_hwnd={top_tab_hwnd}")
        tab_res = explorer_tab_reader.read_active_explorer_tab(fg_hwnd, top_tab_hwnd, timeout_ms=1500)
        if logger_manager:
            logger_manager.log_info(f"[Transfer] read_active_explorer_tab result: ok={tab_res.get('ok')} err={tab_res.get('error')} sel={len(tab_res.get('selected_items') or [])}")
        if tab_res.get("timed_out"):
            _show_transfer_toast(
                "Explorer tidak merespons",
                "Tab Explorer SMB/FUSE sedang hang. Coba lagi atau gunakan klik kanan.",
                "Explorer not responding",
                "SMB/FUSE Explorer tab hung. Try again or use right-click.",
                level="error",
            )
            return 200, {
                "success": False,
                "code": "EXPLORER_TIMEOUT",
                "error": str(tab_res.get("error") or "TIMEOUT"),
            }
        if not tab_res.get("ok"):
            err_code = str(tab_res.get("error") or "EXPLORER_READ_FAILED")
            _show_transfer_toast(
                "Gagal membaca Explorer",
                f"Tidak dapat membaca pilihan Explorer ({err_code}). Gunakan klik kanan.",
                "Failed to read Explorer",
                f"Could not read Explorer selection ({err_code}). Try right-click.",
                level="error",
            )
            return 200, {"success": False, "code": err_code, "error": err_code}
        paths = [str(p).strip() for p in (tab_res.get("selected_items") or []) if str(p).strip()]
        if not paths:
            _show_transfer_toast(
                "Tidak ada item dipilih",
                "Sorot minimal satu file atau folder di Explorer sebelum menyalin.",
                "No items selected",
                "Select at least one file or folder in Explorer before copying.",
                level="info",
            )
            return 200, {"success": False, "code": "EMPTY_SELECTION", "error": "No items selected in Explorer."}
    elif source == "context_menu":
        raw_paths = payload.get("paths")
        if not isinstance(raw_paths, list) and payload.get("path"):
            raw_paths = [payload.get("path")]
        paths = [str(p).strip() for p in (raw_paths or []) if str(p).strip()]
        if not paths:
            _show_transfer_toast(
                "Tidak ada item dipilih",
                "Tidak ada file atau folder yang diteruskan untuk disalin.",
                "No items selected",
                "No files or folders provided to copy.",
                level="info",
            )
            return 200, {"success": False, "code": "EMPTY_SELECTION", "error": "No paths provided."}
    else:
        return 400, {"success": False, "code": "UNSUPPORTED_SOURCE", "error": f"Unsupported copy source: {source}"}

    local_paths = []
    server_targets = []
    bad_targets = []
    for p in paths:
        ok, res = _resolve_smb_share_target(p, cfg=cfg)
        if ok:
            server_targets.append(res)
        else:
            err_code = str((res or {}).get("code") or "INVALID_PATH")
            if err_code == "LOCAL_DRIVE":
                local_paths.append(p)
            else:
                bad_targets.append((err_code, res))

    if bad_targets:
        err_code, err_res = bad_targets[0]
        _show_transfer_toast(
            "Tidak dapat menyalin item",
            f"Drive atau folder tidak didukung ({err_code}).",
            "Cannot copy item",
            f"Unsupported drive/folder or server offline ({err_code}).",
            level="error",
        )
        return 200, {
            "success": False,
            "code": err_code,
            "error": str((err_res or {}).get("message") or err_code),
        }

    if local_paths and server_targets:
        _show_transfer_toast(
            "Campuran sumber tidak didukung",
            "Tidak dapat menyalin item lokal dan server MyServer sekaligus.",
            "Mixed sources unsupported",
            "Cannot copy local and MyServer items together.",
            level="error",
        )
        return 200, {
            "success": False,
            "code": "MIXED_SOURCES",
            "error": "Cannot mix local and MyServer items.",
        }

    if server_targets:
        server_ids = {str(t.get("server_id") or "") for t in server_targets}
        if len(server_ids) > 1:
            _show_transfer_toast(
                "Campuran server tidak didukung",
                "Tidak dapat menyalin item dari dua server MyServer berbeda sekaligus.",
                "Mixed servers unsupported",
                "Cannot copy items from multiple MyServer instances at once.",
                level="error",
            )
            return 200, {
                "success": False,
                "code": "MIXED_SERVERS",
                "error": "Cannot mix items from different servers.",
            }
        first = server_targets[0]
        srv_items = [
            {
                "rel_path": t["canonical_rel"],
                "name": t["basename"],
                "is_dir": bool(t.get("is_dir")),
                "size": 0,
            }
            for t in server_targets
        ]
        snap = _transfer_manager.set_clipboard_server(
            first["server_id"],
            first["server_name"],
            srv_items,
            source_origin=source,
        )
        cnt = len(snap.get("items") or [])
        _show_transfer_toast(
            "Clipboard MyServer",
            f"{cnt} item disalin ke Clipboard MyServer",
            "MyServer Clipboard",
            f"{cnt} item(s) copied to MyServer Clipboard",
            level="info",
        )
        return 200, {"success": True, "clipboard": {**snap, "kind": snap.get("mode") or "empty"}}

    snap = _transfer_manager.set_clipboard_local(local_paths)
    cnt = len(snap.get("items") or [])
    _show_transfer_toast(
        "Clipboard MyServer",
        f"{cnt} item disalin ke Clipboard MyServer",
        "MyServer Clipboard",
        f"{cnt} item(s) copied to MyServer Clipboard",
        level="info",
    )
    return 200, {"success": True, "clipboard": {**snap, "kind": snap.get("mode") or "empty"}}


def _handle_transfer_paste(body=None):
    """Jalur masuk tunggal POST /api/transfer/paste untuk hotkey, context_menu, dan quick_picker."""
    payload = body if isinstance(body, dict) else {}
    source = str(payload.get("source") or "hotkey").strip().lower()

    if source == "hotkey":
        clip = _transfer_manager.get_clipboard()
        if not clip.get("mode") or not clip.get("items"):
            if logger_manager:
                logger_manager.log_info("[Transfer] /api/transfer/paste hotkey: clipboard empty")
            _show_transfer_toast(
                "Clipboard MyServer kosong",
                "Salin file atau folder terlebih dahulu sebelum menempel.",
                "MyServer Clipboard empty",
                "Copy files or folders first before pasting.",
                level="info",
            )
            return 200, {"success": False, "code": "CLIPBOARD_EMPTY"}

        fg_hwnd = int(payload.get("fg_hwnd") or 0)
        top_tab_hwnd = int(payload.get("top_tab_hwnd") or 0)
        if logger_manager:
            logger_manager.log_info(f"[Transfer] /api/transfer/paste hotkey fg_hwnd={fg_hwnd} top_tab_hwnd={top_tab_hwnd}")
        tab_res = explorer_tab_reader.read_active_explorer_tab(fg_hwnd, top_tab_hwnd, timeout_ms=1500)
        if logger_manager:
            logger_manager.log_info(f"[Transfer] paste read_active_explorer_tab result: ok={tab_res.get('ok')} folder={tab_res.get('folder_path')} err={tab_res.get('error')}")
        if tab_res.get("timed_out"):
            if clip.get("mode") == "local":
                return 200, {
                    "success": True,
                    "ui_action": "open_transfer_window",
                    "mode": "quick_picker",
                    "direction": "upload",
                    "items": [],
                    "status": "idle",
                }
            res = _transfer_manager.dispatch_paste(force_quick_picker=True)
            return 200, res

        dest_path = str(tab_res.get("folder_path") or "").strip()
        res = _transfer_manager.dispatch_paste(dest_path=dest_path)
    elif source == "context_menu":
        dest_path = str(payload.get("dest_path") or payload.get("path") or "").strip()
        if logger_manager:
            logger_manager.log_info(f"[Transfer] /api/transfer/paste context_menu dest_path={dest_path}")
        res = _transfer_manager.dispatch_paste(dest_path=dest_path)
    elif source == "quick_picker":
        server_id = str(payload.get("server_id") or payload.get("serverId") or "").strip()
        dest_rel = str(payload.get("dest_rel") or payload.get("destRel") or "").strip()
        if logger_manager:
            logger_manager.log_info(f"[Transfer] /api/transfer/paste quick_picker server_id={server_id} dest_rel={dest_rel}")
        res = _transfer_manager.dispatch_paste(server_id=server_id, dest_rel=dest_rel)
    else:
        res = _transfer_manager.dispatch_paste(
            dest_path=str(payload.get("dest_path") or "").strip(),
            server_id=str(payload.get("server_id") or payload.get("serverId") or "").strip(),
            dest_rel=str(payload.get("dest_rel") or payload.get("destRel") or "").strip(),
        )

    if res.get("job_id"):
        st = _transfer_manager.get_status(job_id=res.get("job_id"))
        res = {**st, **res, "max_workers": _transfer_manager.max_workers}
    elif "items" not in res:
        res["items"] = []

    if not res.get("success") and res.get("code") == "CLIPBOARD_EMPTY":
        _show_transfer_toast(
            "Clipboard MyServer kosong",
            "Salin file atau folder terlebih dahulu sebelum menempel.",
            "MyServer Clipboard empty",
            "Copy files or folders first before pasting.",
            level="info",
        )
    return 200, res


def _handle_transfer_status(body=None):
    """Menangani GET/POST /api/transfer/status."""
    payload = body if isinstance(body, dict) else {}
    job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip() or None
    st = _transfer_manager.get_status(job_id=job_id)
    return 200, {"success": True, "max_workers": _transfer_manager.max_workers, **st}


def _handle_transfer_browse(body=None):
    """Menangani POST /api/transfer/browse untuk Quick Picker."""
    payload = body if isinstance(body, dict) else {}
    sid = str(payload.get("server_id") or payload.get("serverId") or "").strip() or None
    path = str(payload.get("path") or "").strip()
    src = str(payload.get("source") or "disks").strip().lower()
    try:
        res = _transfer_manager.browse_directory(server_id=sid, path=path, source=src)
    except RuntimeError as exc:
        msg = str(exc)
        return 200, {
            "success": False,
            "ok": False,
            "current_path": path,
            "parent_path": "",
            "effective_role": "viewer",
            "writable": False,
            "items": [],
            "needsAuth": ("UNAUTHENTICATED" in msg),
            "error": msg,
        }
    ok = bool(res.get("ok"))
    cur = str(res.get("path") or "")
    parent = cur.rsplit("/", 1)[0] if "/" in cur else ""
    return 200, {
        **res,
        "success": ok,
        "current_path": cur,
        "parent_path": parent,
        "view_mode": res.get("source", src),
        "needsAuth": (res.get("status") == 401),
        "error": res.get("detail") if not ok else None,
    }


def _handle_transfer_resolve_conflict(body=None):
    """Menangani POST /api/transfer/resolve_conflict."""
    payload = body if isinstance(body, dict) else {}
    job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip()
    action = str(payload.get("action") or "").strip()
    apply_to_all = bool(
        payload.get("apply_to_all") if "apply_to_all" in payload else payload.get("applyToAll", False)
    )
    res = _transfer_manager.resolve_conflict(job_id=job_id, action=action, apply_to_all=apply_to_all)
    st = _transfer_manager.get_status(job_id=res.get("job_id") or job_id or None)
    return 200, {**st, **res, "max_workers": _transfer_manager.max_workers}


def _handle_transfer_pause(body=None):
    """Menangani POST /api/transfer/pause."""
    payload = body if isinstance(body, dict) else {}
    job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip() or None
    res = _transfer_manager.pause_job(job_id=job_id)
    st = _transfer_manager.get_status(job_id=res.get("job_id") or job_id)
    return 200, {**st, **res, "max_workers": _transfer_manager.max_workers}


def _handle_transfer_resume(body=None):
    """Menangani POST /api/transfer/resume."""
    payload = body if isinstance(body, dict) else {}
    job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip() or None
    res = _transfer_manager.resume_job(job_id=job_id)
    st = _transfer_manager.get_status(job_id=res.get("job_id") or job_id)
    return 200, {**st, **res, "max_workers": _transfer_manager.max_workers}


def _handle_transfer_cancel(body=None):
    """Menangani POST /api/transfer/cancel."""
    payload = body if isinstance(body, dict) else {}
    job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip() or None
    res = _transfer_manager.cancel_job(job_id=job_id)
    st = _transfer_manager.get_status(job_id=res.get("job_id") or job_id)
    return 200, {**st, **res, "max_workers": _transfer_manager.max_workers}


def _handle_transfer_clear(body=None):
    """Menangani POST /api/transfer/clear."""
    res = _transfer_manager.clear_finished()
    st = _transfer_manager.get_status()
    return 200, {**st, **res, "max_workers": _transfer_manager.max_workers}


def _handle_transfer_clipboard_get():
    """Menangani GET/POST /api/transfer/clipboard/get."""
    clip = _transfer_manager.get_clipboard()
    kind = clip.get("mode") if clip.get("mode") in ("local", "server") else "empty"
    return 200, {"success": True, "kind": kind, **clip}


def _handle_transfer_clipboard_clear():
    """Menangani POST /api/transfer/clipboard/clear."""
    _transfer_manager.clear_clipboard()
    return 200, {"success": True, "kind": "empty", "items": []}


def _handle_explorer_hotkey_setting(body=None):
    """Menangani POST /api/settings/explorer_hotkey secara terautentikasi."""
    payload = body if isinstance(body, dict) else {}
    cfg = config_manager.load_or_create_config() if config_manager else {}
    if "enabled" in payload:
        want = bool(payload["enabled"])
        cfg["explorer_hotkey_enabled"] = want
        if config_manager:
            config_manager.save_config(cfg)
        return 200, {"success": True, "enabled": want}
    return 200, {"success": True, "enabled": bool((cfg or {}).get("explorer_hotkey_enabled", True))}


import hashlib

_SAFE_DIRECT_OPEN_EXTS = {
    ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".epub",
    ".txt", ".md", ".csv", ".json", ".xml", ".log",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".tif", ".tiff",
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v",
    ".mp3", ".wav", ".flac", ".m4a", ".ogg",
}
_EDITABLE_DOC_EXTS = {
    ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".rtf",
    ".txt", ".md", ".csv", ".json", ".xml",
}
_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
_REMOTE_OPEN_MAX_AGE_SEC = 86400
_REMOTE_OPEN_MAX_BYTES = 1024 * 1024 * 1024  # 1 GB
_REMOTE_OPEN_INFLIGHT_LOCK = threading.Lock()
_REMOTE_OPEN_INFLIGHT = set()
_REMOTE_OPEN_LAST_PRUNE_TS = 0.0
_PENDING_CROSS_OPEN_LOCK = threading.Lock()
_PENDING_CROSS_OPEN_QUEUE = []
_SSE_CONFIG_RECONNECT_NEEDED = threading.Event()


def _prune_pending_cross_open(now: float = 0.0):
    ts = float(now or time.time())
    with _PENDING_CROSS_OPEN_LOCK:
        _PENDING_CROSS_OPEN_QUEUE[:] = [
            it for it in _PENDING_CROSS_OPEN_QUEUE
            if float(it.get("expires_at") or 0) > ts
        ][-10:]
        return [dict(it) for it in _PENDING_CROSS_OPEN_QUEUE]


def _remote_open_cross_account_file(
    backend_url: str,
    auth_token: str,
    download_token: str,
    file_name: str,
    start_seconds: int,
    device_id: str,
    server_id: str = "",
    username: str = "",
) -> bool:
    """Download an approved cross-account file once via single-use token and open safely."""
    if not backend_url or not download_token:
        return False
    parsed_u = urllib.parse.urlsplit(backend_url)
    if parsed_u.scheme not in ("http", "https"):
        return False
    tmp_path = ""
    try:
        fname = _sanitize_win_basename(file_name or "file")
        base_cache = _get_remote_open_base_dir()
        _prune_remote_open_cache(base_cache)

        acct_dir = _get_remote_open_account_dir(server_id, username)
        dest_dir = os.path.join(acct_dir, "cross_open")
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, fname)

        real_base = os.path.realpath(base_cache)
        real_dest = os.path.realpath(dest_path)
        if not (real_dest == real_base or real_dest.startswith(real_base + os.sep)):
            return False

        dl_url = f"{backend_url.rstrip('/')}/api/v1/storage/cross-open/download/{urllib.parse.quote(download_token)}"

        def _fetch_stream(force_refresh: bool = False):
            tok = ""
            try:
                tok = _resolve_backend_bearer_token_for_url(dl_url, force_refresh=force_refresh) or ""
            except Exception:
                tok = ""
            if not tok:
                tok = auth_token
            headers = {"User-Agent": "MyServer-Desktop-Companion"}
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            if device_id:
                headers["X-MyServer-Device-Id"] = device_id
            req = urllib.request.Request(dl_url, headers=headers, method="GET")
            return _urlopen_with_backend_tls(req, dl_url, 60)

        try:
            resp = _fetch_stream(force_refresh=False)
        except urllib.error.HTTPError as he:
            if getattr(he, "code", None) == 401:
                resp = _fetch_stream(force_refresh=True)
            else:
                raise

        with resp:
            cl_raw = None
            try:
                cl_raw = resp.headers.get("Content-Length") if hasattr(resp, "headers") and resp.headers else None
            except Exception:
                cl_raw = None
            if cl_raw and str(cl_raw).isdigit() and int(cl_raw) > _REMOTE_OPEN_MAX_BYTES:
                try:
                    _show_transfer_toast(
                        "File Terlalu Besar (> 1 GB)",
                        f"{fname} melebihi batas 1 GB.",
                        "File Too Large (> 1 GB)",
                        f"{fname} exceeds the 1 GB limit.",
                        level="error",
                    )
                except Exception:
                    pass
                return False

            fd, tmp_path = tempfile.mkstemp(prefix=".dl_", suffix=".part", dir=dest_dir)
            written = 0
            with os.fdopen(fd, "wb") as out_f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _REMOTE_OPEN_MAX_BYTES:
                        raise ValueError("File exceeds 1 GB WAN cache limit")
                    out_f.write(chunk)

        os.replace(tmp_path, dest_path)
        tmp_path = ""
        ext_lower = os.path.splitext(dest_path)[1].lower()
        if start_seconds > 0 and ext_lower in _VIDEO_RESUME_EXTS:
            player = _detect_seekable_video_player()
            if player and sys.platform == "win32":
                try:
                    subprocess.Popen(_build_video_player_cmd(player[0], player[1], dest_path, start_seconds))
                    _prune_remote_open_cache(base_cache)
                    return True
                except Exception:
                    pass
        _open_local_path_safely(dest_path, is_dir=False, from_wan_cache=True)
        _prune_remote_open_cache(base_cache)
        return True
    except Exception as exc:
        if tmp_path:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
        logger_manager.log_warning(f"[CrossOpen] Gagal mengunduh/membuka berkas '{file_name}': {exc}")
        try:
            _show_transfer_toast(
                "Gagal Membuka Berkas",
                f"Tidak dapat mengunduh {file_name or 'berkas'}.",
                "Failed to Open File",
                f"Could not download {file_name or 'file'}.",
                level="error",
            )
        except Exception:
            pass
        return False


def _get_default_share_receive_dir() -> str:
    """Default folder for Quick Share / Copy to Desktop incoming files ('MyServer Share')."""
    home = os.path.expanduser("~")
    downloads = os.path.join(home, "Downloads")
    base = downloads if os.path.isdir(downloads) else home
    return os.path.normpath(os.path.join(base, "MyServer Share"))


def _get_effective_share_receive_dir(cfg=None) -> str:
    c = cfg if isinstance(cfg, dict) else (config_manager.load_or_create_config() if config_manager else {})
    raw = str((c or {}).get("share_receive_dir") or "").strip()
    if raw:
        return os.path.normpath(os.path.expanduser(raw))
    return _get_default_share_receive_dir()


def _get_trusted_share_senders(cfg=None) -> list:
    c = cfg if isinstance(cfg, dict) else (config_manager.load_or_create_config() if config_manager else {})
    raw = (c or {}).get("trusted_share_senders")
    if not isinstance(raw, list):
        return []
    out = []
    seen = set()
    for item in raw:
        u = str(item or "").strip().lower()
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _add_trusted_share_sender(username: str) -> None:
    clean_u = str(username or "").strip().lower()
    if not clean_u or not config_manager:
        return
    try:
        cfg = config_manager.load_or_create_config()
        cur = _get_trusted_share_senders(cfg)
        if clean_u not in cur:
            cur.append(clean_u)
            cfg["trusted_share_senders"] = cur
            config_manager.save_config(cfg)
    except Exception:
        pass


def _resolve_non_colliding_share_dest(dest_dir: str, fname: str) -> str:
    safe_name = _sanitize_win_basename(fname or "file")
    real_dir = os.path.realpath(dest_dir)
    cand = os.path.join(real_dir, safe_name)
    if not os.path.exists(cand):
        return cand
    stem, ext = os.path.splitext(safe_name)
    for idx in range(1, 500):
        cand_i = os.path.join(real_dir, f"{stem} ({idx}){ext}")
        if not os.path.exists(cand_i):
            return cand_i
    return os.path.join(real_dir, f"{stem}_{int(time.time())}{ext}")


def _save_incoming_file_to_share_dir(
    dl_url: str,
    auth_token: str,
    file_name: str,
    device_id: str = "",
    sender_username: str = "",
) -> bool:
    """Download an incoming shared file directly into the configured MyServer Share folder."""
    if not dl_url:
        return False
    parsed_u = urllib.parse.urlsplit(dl_url)
    if parsed_u.scheme not in ("http", "https"):
        return False
    tmp_path = ""
    try:
        dest_dir = _get_effective_share_receive_dir()
        os.makedirs(dest_dir, exist_ok=True)
        fname = _sanitize_win_basename(file_name or "file")
        dest_path = _resolve_non_colliding_share_dest(dest_dir, fname)

        real_base = os.path.realpath(dest_dir)
        real_dest = os.path.realpath(dest_path)
        if not (real_dest == real_base or real_dest.startswith(real_base + os.sep)):
            return False

        def _fetch_stream(force_refresh: bool = False):
            tok = ""
            try:
                tok = _resolve_backend_bearer_token_for_url(dl_url, force_refresh=force_refresh) or ""
            except Exception:
                tok = ""
            if not tok:
                tok = auth_token
            headers = {"User-Agent": "MyServer-Desktop-Companion"}
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            if device_id:
                headers["X-MyServer-Device-Id"] = device_id
            req = urllib.request.Request(dl_url, headers=headers, method="GET")
            return _urlopen_with_backend_tls(req, dl_url, 120)

        try:
            resp = _fetch_stream(force_refresh=False)
        except urllib.error.HTTPError as he:
            if getattr(he, "code", None) == 401:
                resp = _fetch_stream(force_refresh=True)
            else:
                raise

        with resp:
            fd, tmp_path = tempfile.mkstemp(prefix=".share_", suffix=".part", dir=dest_dir)
            with os.fdopen(fd, "wb") as out_f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out_f.write(chunk)

        os.replace(tmp_path, dest_path)
        tmp_path = ""
        saved_name = os.path.basename(dest_path)
        folder_lbl = os.path.basename(dest_dir) or dest_dir
        sender_part_id = f" dari @{sender_username}" if sender_username else ""
        sender_part_en = f" from @{sender_username}" if sender_username else ""
        try:
            _show_transfer_toast(
                "Berkas Diterima",
                f"{saved_name}{sender_part_id} disimpan ke {folder_lbl}.",
                "File Saved",
                f"{saved_name}{sender_part_en} saved to {folder_lbl}.",
                level="info",
            )
        except Exception:
            pass
        logger_manager.log_info(f"[QuickShare] Disimpan ke '{dest_path}'")
        return True
    except Exception as exc:
        if tmp_path:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
        logger_manager.log_warning(f"[QuickShare] Gagal menyimpan '{file_name}': {exc}")
        try:
            _show_transfer_toast(
                "Gagal Menerima Berkas",
                f"Tidak dapat menyimpan {file_name or 'berkas'}.",
                "Transfer Failed",
                f"Could not save {file_name or 'file'}.",
                level="error",
            )
        except Exception:
            pass
        return False


def _extract_zip_safely_to_share_dir(zip_path: str, dest_dir: str) -> int:
    """Extract a zipped folder safely into dest_dir with strict zip-slip protection."""
    import zipfile
    os.makedirs(dest_dir, exist_ok=True)
    root_real = os.path.realpath(dest_dir)
    extracted = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            norm_name = str(info.filename or "").replace("\\", "/").lstrip("/")
            if not norm_name or "\x00" in norm_name:
                continue
            parts = [p for p in norm_name.split("/") if p and p != "."]
            if not parts or any(p == ".." for p in parts):
                continue
            target_path = os.path.join(dest_dir, *parts)
            target_real = os.path.realpath(target_path)
            if not (target_real == root_real or target_real.startswith(root_real + os.sep)):
                continue
            if info.is_dir():
                os.makedirs(target_path, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                with zf.open(info, "r") as src, open(target_path, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=262144)
                extracted += 1
    return extracted


def _open_relay_file_on_desktop(
    backend_url: str,
    auth_token: str,
    download_token: str,
    file_name: str,
    device_id: str = "",
) -> bool:
    """Download a temporary relay file from Phone and launch it via OS default handler."""
    if not backend_url or not download_token:
        return False
    safe_name = _sanitize_win_basename(file_name or "shared_file")
    cache_dir = os.path.join(
        config_manager.get_data_dir() if (config_manager and hasattr(config_manager, "get_data_dir")) else os.path.expanduser("~"),
        "open_cache",
    )
    os.makedirs(cache_dir, exist_ok=True)
    dest_path = _resolve_non_colliding_share_dest(cache_dir, safe_name)
    tmp_path = f"{dest_path}.part"
    dl_url = f"{backend_url.rstrip('/')}/api/v1/storage/share-relay/download/{urllib.parse.quote(download_token)}"
    try:
        headers = {}
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"
        if device_id:
            headers["X-MyServer-Device-Id"] = device_id
        req = urllib.request.Request(dl_url, headers=headers, method="GET")
        with _urlopen_with_backend_tls(req, dl_url, 180) as resp, open(tmp_path, "wb") as out_f:
            shutil.copyfileobj(resp, out_f, length=262144)
        os.replace(tmp_path, dest_path)
        _open_local_path_safely(dest_path, is_dir=False)
        _show_transfer_toast(
            "Membuka dari HP",
            f"Membuka {os.path.basename(dest_path)}",
            "Opened from Phone",
            f"Opening {os.path.basename(dest_path)}",
            level="info",
        )
        return True
    except Exception as exc:
        logger_manager.log_warning(f"[OpenRelay] Gagal mengunduh/membuka {safe_name}: {exc}")
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        return False


def _save_own_account_share_item(
    backend_url: str,
    auth_token: str,
    rel_path: str,
    stream_token: str,
    download_token: str,
    file_name: str,
    is_relay: bool,
    device_id: str = "",
    is_folder_archive: bool = False,
) -> bool:
    """Save an incoming own-account share to local MyServer Share folder via SMB LAN or HTTP."""
    if not is_relay and rel_path:
        local_smb = _resolve_mounted_smb_path_for_relative(rel_path)
        if local_smb and os.path.isfile(local_smb):
            tmp_path = ""
            try:
                dest_dir = _get_effective_share_receive_dir()
                os.makedirs(dest_dir, exist_ok=True)
                dest_path = _resolve_non_colliding_share_dest(dest_dir, file_name or os.path.basename(local_smb))
                fd, tmp_path = tempfile.mkstemp(prefix=".share_", suffix=".part", dir=dest_dir)
                with os.fdopen(fd, "wb") as out_f, open(local_smb, "rb") as in_f:
                    shutil.copyfileobj(in_f, out_f, length=262144)
                os.replace(tmp_path, dest_path)
                tmp_path = ""
                folder_lbl = os.path.basename(dest_dir) or dest_dir
                _show_transfer_toast(
                    "Disalin ke Desktop",
                    f"{os.path.basename(dest_path)} disimpan ke {folder_lbl}.",
                    "Copied to Desktop",
                    f"{os.path.basename(dest_path)} saved to {folder_lbl}.",
                    level="info",
                )
                return True
            except Exception:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass

    if not backend_url:
        return False
    b_clean = backend_url.rstrip("/")
    if is_relay and download_token:
        dl_url = f"{b_clean}/api/v1/storage/share-relay/download/{urllib.parse.quote(download_token)}"
    elif rel_path:
        q_tok = f"&token={urllib.parse.quote(stream_token)}" if stream_token else ""
        dl_url = f"{b_clean}/api/v1/storage/download?path={urllib.parse.quote(rel_path)}{q_tok}"
    else:
        return False
    if is_relay and is_folder_archive and str(file_name or "").lower().endswith(".zip"):
        dest_dir = _get_effective_share_receive_dir()
        os.makedirs(dest_dir, exist_ok=True)
        tmp_zip = ""
        try:
            fd, tmp_zip = tempfile.mkstemp(prefix=".share_dir_", suffix=".zip", dir=dest_dir)
            headers = {}
            if auth_token:
                headers["Authorization"] = f"Bearer {auth_token}"
            if device_id:
                headers["X-MyServer-Device-Id"] = device_id
            req = urllib.request.Request(dl_url, headers=headers, method="GET")
            with os.fdopen(fd, "wb") as out_f, _urlopen_with_backend_tls(req, dl_url, 300) as resp:
                shutil.copyfileobj(resp, out_f, length=262144)
            extracted = _extract_zip_safely_to_share_dir(tmp_zip, dest_dir)
            if extracted > 0:
                folder_lbl = os.path.basename(dest_dir) or dest_dir
                _show_transfer_toast(
                    "Folder Diterima",
                    f"{os.path.splitext(file_name)[0]} diekstrak ke {folder_lbl}.",
                    "Folder Received",
                    f"{os.path.splitext(file_name)[0]} extracted to {folder_lbl}.",
                    level="info",
                )
                return True
        except Exception as exc:
            logger_manager.log_warning(f"[QuickShare] Gagal ekstrak folder zip {file_name}: {exc}")
        finally:
            if tmp_zip and os.path.exists(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except Exception:
                    pass
    return _save_incoming_file_to_share_dir(
        dl_url=dl_url,
        auth_token=auth_token,
        file_name=file_name,
        device_id=device_id,
    )


def _resolve_and_prepare_share_receive_dir(selected_dir: str) -> str:
    """Resolve user-selected folder into '<selected>/MyServer Share' and create it automatically."""
    raw = str(selected_dir or "").strip()
    if not raw:
        dest = _get_default_share_receive_dir()
    else:
        norm = os.path.normpath(os.path.expanduser(raw))
        if len(norm) == 2 and norm[1] == ":":
            norm = norm + "\\"
        tail = norm.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1].lower()
        if tail == "myserver share":
            dest = norm
        else:
            dest = os.path.join(norm, "MyServer Share")
    dest = os.path.normpath(dest)
    os.makedirs(dest, exist_ok=True)
    return dest


def _handle_open_share_receive_folder():
    try:
        dest_dir = _get_effective_share_receive_dir()
        os.makedirs(dest_dir, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(dest_dir)
        return 200, {"success": True, "path": dest_dir}
    except Exception as exc:
        return 500, {"success": False, "error": str(exc)}


def _handle_browse_share_receive_folder(body=None):
    title = "Pilih Folder Penerima MyServer Share"
    if isinstance(body, dict) and body.get("title"):
        title = str(body.get("title") or "").strip() or title
    try:
        sel = dialog_helper.prompt_choose_folder(title)
        if not sel:
            return 200, {"success": False, "path": ""}
        final_dir = _resolve_and_prepare_share_receive_dir(sel)
        if config_manager:
            cfg = config_manager.load_or_create_config()
            cfg["share_receive_dir"] = final_dir
            config_manager.save_config(cfg)
        return 200, {"success": True, "path": final_dir}
    except Exception as exc:
        return 500, {"success": False, "path": "", "error": str(exc)}


def _handle_cross_open_pending():
    items = _prune_pending_cross_open()
    folder_name = os.path.basename(_get_effective_share_receive_dir()) or "MyServer Share"
    safe_list = [
        {
            "request_id": it.get("request_id", ""),
            "sender_username": it.get("sender_username", ""),
            "file_name": it.get("file_name", ""),
            "file_size": int(it.get("file_size") or 0),
            "start_seconds": int(it.get("start_seconds") or 0),
            "transfer_mode": str(it.get("transfer_mode") or "open"),
            "share_folder_name": folder_name,
            "expires_at": int(it.get("expires_at") or 0),
        }
        for it in items
    ]
    return 200, {"success": True, "requests": safe_list}


def _dispatch_cross_open_respond_record(rec: dict, decision: str, always_accept: bool = False):
    req_id = str(rec.get("request_id") or "").strip()
    b_url = str(rec.get("backend_url") or "").strip().rstrip("/")
    if not b_url or not req_id:
        return 400, {"success": False, "error": "Backend URL unavailable."}
    resp_url = f"{b_url}/api/v1/storage/cross-open/{urllib.parse.quote(req_id)}/respond"
    local_dev_id = str(_get_desktop_device_identity().get("device_id") or "").strip()
    auth_token = str(rec.get("auth_token") or "").strip()
    payload_bytes = json.dumps({"decision": decision}).encode("utf-8")

    def _post_respond(force_refresh: bool = False):
        tok = ""
        try:
            tok = _resolve_backend_bearer_token_for_url(resp_url, force_refresh=force_refresh) or ""
        except Exception:
            tok = ""
        if not tok:
            tok = auth_token
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "MyServer-Desktop-Companion",
        }
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        if local_dev_id:
            headers["X-MyServer-Device-Id"] = local_dev_id
        rq = urllib.request.Request(resp_url, data=payload_bytes, headers=headers, method="POST")
        with _urlopen_with_backend_tls(rq, resp_url, 15) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        try:
            res = _post_respond(force_refresh=False)
        except urllib.error.HTTPError as he:
            if getattr(he, "code", None) == 401:
                res = _post_respond(force_refresh=True)
            else:
                err_body = he.read().decode("utf-8", errors="ignore")
                return int(getattr(he, "code", 400) or 400), {"success": False, "error": err_body or str(he)}
    except Exception as exc:
        return 502, {"success": False, "error": str(exc)}

    if decision == "approve" and always_accept:
        _add_trusted_share_sender(str(rec.get("sender_username") or ""))

    if decision == "approve" and isinstance(res, dict) and res.get("download_token"):
        dl_tok = str(res["download_token"])
        t_mode = str(res.get("transfer_mode") or rec.get("transfer_mode") or "open").strip().lower()
        fname = str(res.get("file_name") or rec.get("file_name") or "file")
        if t_mode == "share_save":
            dl_url = f"{b_url}/api/v1/storage/cross-open/download/{urllib.parse.quote(dl_tok)}"
            threading.Thread(
                target=_save_incoming_file_to_share_dir,
                args=(
                    dl_url,
                    auth_token,
                    fname,
                    local_dev_id,
                    str(rec.get("sender_username") or ""),
                ),
                daemon=True,
            ).start()
        else:
            threading.Thread(
                target=_remote_open_cross_account_file,
                args=(
                    b_url,
                    auth_token,
                    dl_tok,
                    fname,
                    int(res.get("start_seconds") or rec.get("start_seconds") or 0),
                    local_dev_id,
                    str(rec.get("server_id") or ""),
                    str(rec.get("username") or ""),
                ),
                daemon=True,
            ).start()
    return 200, {"success": True, "status": res.get("status", decision)}


def _handle_cross_open_respond(body: dict):
    if not isinstance(body, dict):
        return 400, {"success": False, "error": "Invalid request payload."}
    req_id = str(body.get("request_id") or "").strip()
    decision = str(body.get("decision") or "").strip().lower()
    always_accept = bool(body.get("always_accept", False))
    if not req_id or decision not in ("approve", "decline"):
        return 400, {"success": False, "error": "Missing request_id or invalid decision."}

    now = time.time()
    rec = None
    with _PENDING_CROSS_OPEN_LOCK:
        _PENDING_CROSS_OPEN_QUEUE[:] = [
            it for it in _PENDING_CROSS_OPEN_QUEUE if float(it.get("expires_at") or 0) > now
        ]
        for idx, it in enumerate(_PENDING_CROSS_OPEN_QUEUE):
            if it.get("request_id") == req_id:
                rec = _PENDING_CROSS_OPEN_QUEUE.pop(idx)
                break
    if not rec:
        return 404, {"success": False, "error": "Request expired or not found."}

    return _dispatch_cross_open_respond_record(rec, decision, always_accept=always_accept)


def _get_remote_open_base_dir() -> str:
    return os.path.join(
        os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(),
        "MyServer",
        "RemoteOpen",
    )


def _get_remote_open_account_dir(server_id: str, username: str) -> str:
    acct_key = f"{str(server_id or 'default').strip()}:{str(username or 'anon').strip().lower()}"
    acct_hash = hashlib.sha256(acct_key.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return os.path.join(_get_remote_open_base_dir(), acct_hash)


def _sanitize_win_basename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "").strip()).strip(". ")
    if not cleaned:
        cleaned = "file"
    stem, ext = os.path.splitext(cleaned)
    if stem.upper() in _WIN_RESERVED_NAMES:
        stem = f"_{stem}"
    if len(stem) > 120:
        stem = stem[:120]
    if len(ext) > 20:
        ext = ext[:20]
    return f"{stem}{ext}"


def _wipe_remote_open_account_cache(server_id: str, username: str) -> None:
    """Immediately delete all cached RemoteOpen files for a revoked/logged-out account."""
    acct_dir = _get_remote_open_account_dir(server_id, username)
    try:
        if not os.path.isdir(acct_dir):
            return
        for root_d, dirs, files in os.walk(acct_dir, topdown=False):
            for fname in files:
                try:
                    os.remove(os.path.join(root_d, fname))
                except Exception:
                    pass
            for dname in dirs:
                try:
                    os.rmdir(os.path.join(root_d, dname))
                except Exception:
                    pass
        try:
            os.rmdir(acct_dir)
        except Exception:
            pass
    except Exception:
        pass


_VIDEO_RESUME_EXTS = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts", ".m2ts", ".wmv", ".flv",
}


def _format_hms(seconds: int) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def _lookup_win_player_registry_paths() -> list:
    """Resolve installed Windows player executables via Registry InstallDir / App Paths."""
    found = []
    if sys.platform != "win32":
        return found
    try:
        import winreg
        reg_specs = [
            ("vlc", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VideoLAN\VLC", "InstallDir", "vlc.exe"),
            ("vlc", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\VideoLAN\VLC", "InstallDir", "vlc.exe"),
            ("vlc", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\vlc.exe", "", ""),
            ("vlc", winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\vlc.exe", "", ""),
            ("potplayer", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\PotPlayerMini64.exe", "", ""),
            ("potplayer", winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\PotPlayerMini64.exe", "", ""),
            ("mpc", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\mpc-hc64.exe", "", ""),
            ("mpc", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\mpc-be64.exe", "", ""),
            ("mpv", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\mpv.exe", "", ""),
        ]
        for kind, hive, subkey, val_name, join_exe in reg_specs:
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    raw_val, _ = winreg.QueryValueEx(k, val_name)
                    val = str(raw_val or "").strip().strip('"')
                    if val:
                        exe = os.path.join(val, join_exe) if join_exe else val
                        found.append((kind, exe))
            except Exception:
                pass
    except Exception:
        pass
    return found


def _detect_seekable_video_player():
    """Detect installed Windows video player supporting CLI timestamp seek (VLC, mpv, PotPlayer, MPC)."""
    if sys.platform != "win32":
        return None
    for kind, reg_exe in _lookup_win_player_registry_paths():
        if reg_exe and os.path.isfile(reg_exe):
            return (kind, reg_exe)
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    la = os.environ.get("LOCALAPPDATA", "")
    up = os.environ.get("USERPROFILE", "")
    candidates = [
        ("vlc", [
            os.path.join(pf, "VideoLAN", "VLC", "vlc.exe"),
            os.path.join(pf86, "VideoLAN", "VLC", "vlc.exe"),
            os.path.join(la, "Programs", "VideoLAN", "VLC", "vlc.exe") if la else "",
            os.path.join(up, "scoop", "shims", "vlc.exe") if up else "",
            shutil.which("vlc") or "",
        ]),
        ("mpv", [
            shutil.which("mpv") or "",
            os.path.join(up, "scoop", "shims", "mpv.exe") if up else "",
            os.path.join(pf, "mpv", "mpv.exe"),
            os.path.join(la, "Programs", "mpv", "mpv.exe") if la else "",
            os.path.join(la, "mpv.net", "mpvnet.exe") if la else "",
        ]),
        ("potplayer", [
            os.path.join(pf, "DAUM", "PotPlayer", "PotPlayerMini64.exe"),
            os.path.join(pf, "Kakao", "PotPlayer", "PotPlayerMini64.exe"),
            os.path.join(pf86, "DAUM", "PotPlayer", "PotPlayerMini.exe"),
            os.path.join(pf86, "Kakao", "PotPlayer", "PotPlayerMini.exe"),
            shutil.which("PotPlayerMini64") or "",
            shutil.which("PotPlayerMini") or "",
        ]),
        ("mpc", [
            os.path.join(pf, "MPC-HC", "mpc-hc64.exe"),
            os.path.join(pf86, "MPC-HC", "mpc-hc.exe"),
            os.path.join(pf, "K-Lite Codec Pack", "MPC-HC64", "mpc-hc64.exe"),
            os.path.join(pf86, "K-Lite Codec Pack", "MPC-HC64", "mpc-hc64.exe"),
            os.path.join(pf86, "K-Lite Codec Pack", "Media Player Classic", "mpc-hc.exe"),
            os.path.join(pf, "MPC-BE x64", "mpc-be64.exe"),
            shutil.which("mpc-hc64") or "",
            shutil.which("mpc-be64") or "",
        ]),
    ]
    for kind, paths in candidates:
        for p in paths:
            if p and os.path.isfile(p):
                return (kind, p)
    return None


def _build_video_player_cmd(player_kind: str, exe_path: str, target: str, start_seconds: int = 0):
    sec = max(0, int(start_seconds or 0))
    if player_kind == "vlc":
        return [exe_path, f"--start-time={sec}", target] if sec > 0 else [exe_path, target]
    if player_kind == "mpv":
        return [exe_path, f"--start={sec}", target] if sec > 0 else [exe_path, target]
    if player_kind == "potplayer":
        return [exe_path, target, f"/seek={_format_hms(sec)}"] if sec > 0 else [exe_path, target]
    if player_kind == "mpc":
        return [exe_path, target, "/start", str(sec * 1000)] if sec > 0 else [exe_path, target]
    return [exe_path, target]


def _resolve_mounted_smb_path_for_relative(rel_path: str) -> str:
    """Resolve a backend relative_path to an existing file/folder on a mounted Windows SMB drive."""
    if sys.platform != "win32" or not rel_path:
        return ""
    parts = [p for p in rel_path.replace("\\", "/").strip("/").split("/") if p]
    if not parts:
        return ""
    drive_letters = []
    try:
        with _drives_cache_lock:
            _drives_snap = list(_cached_live_drives or [])
        for drv in _drives_snap:
            raw_dl = str((drv or {}).get("letter") or "").strip().rstrip("\\").upper()
            if len(raw_dl) == 1 and raw_dl.isalpha():
                dl = f"{raw_dl}:"
            elif len(raw_dl) == 2 and raw_dl[1] == ":" and raw_dl[0].isalpha():
                dl = raw_dl
            else:
                continue
            if dl not in drive_letters:
                drive_letters.append(dl)
    except Exception:
        pass
    for dl in drive_letters:
        candidates = [os.path.join(f"{dl}\\", *parts)]
        if len(parts) > 1:
            candidates.append(os.path.join(f"{dl}\\", *parts[1:]))
        for cand in candidates:
            try:
                if os.path.exists(cand):
                    return cand
            except Exception:
                pass
    return ""


def _open_local_path_safely(local_path: str, is_dir: bool = False, from_wan_cache: bool = False) -> bool:
    """Open safe passive docs/media in default Windows app; reveal all other extensions in Explorer."""
    if sys.platform != "win32" or not local_path:
        return False
    try:
        if is_dir:
            try:
                os.startfile(local_path)
            except Exception:
                subprocess.Popen(["explorer.exe", local_path])
            return True
        ext = os.path.splitext(local_path)[1].lower()
        fname = os.path.basename(local_path) or "file"
        if ext in _SAFE_DIRECT_OPEN_EXTS:
            os.startfile(local_path)
            if from_wan_cache and ext in _EDITABLE_DOC_EXTS:
                try:
                    _show_transfer_toast(
                        "Salinan Sementara (WAN)",
                        f"Membuka salinan lokal {fname}. Perubahan tidak otomatis tersimpan ke server.",
                        "Temporary Copy (WAN)",
                        f"Opened temporary copy of {fname}. Local edits are not saved back to server.",
                        level="info",
                    )
                except Exception:
                    pass
            return True
        subprocess.Popen(["explorer.exe", f"/select,{local_path}"])
        try:
            _show_transfer_toast(
                "Ditampilkan di Explorer",
                f"{fname} ditampilkan di File Explorer (tidak dijalankan otomatis demi keamanan).",
                "Revealed in File Explorer",
                f"{fname} shown in File Explorer (not auto-executed for security).",
                level="info",
            )
        except Exception:
            pass
        return True
    except Exception as exc:
        logger_manager.log_warning(f"[SSE] Gagal membuka path lokal '{local_path}': {exc}")
        return False


def _prune_remote_open_cache(
    cache_dir: str = "",
    max_age_sec: int = _REMOTE_OPEN_MAX_AGE_SEC,
    max_total_bytes: int = _REMOTE_OPEN_MAX_BYTES,
) -> None:
    """Enforce 24h TTL + 1 GB LRU quota and remove empty subdirectories in RemoteOpen cache."""
    global _REMOTE_OPEN_LAST_PRUNE_TS
    target_dir = cache_dir or _get_remote_open_base_dir()
    _REMOTE_OPEN_LAST_PRUNE_TS = time.time()
    try:
        if not os.path.isdir(target_dir):
            return
        now = time.time()
        remaining = []
        total_bytes = 0
        for root_d, _, files in os.walk(target_dir):
            for fname in files:
                fpath = os.path.join(root_d, fname)
                try:
                    st = os.stat(fpath)
                    if now - st.st_mtime > max_age_sec:
                        os.remove(fpath)
                    else:
                        remaining.append((st.st_mtime, st.st_size, fpath))
                        total_bytes += st.st_size
                except Exception:
                    pass
        if max_total_bytes > 0 and total_bytes > max_total_bytes:
            remaining.sort(key=lambda x: x[0])
            for _, fsize, fpath in remaining:
                if total_bytes <= max_total_bytes:
                    break
                try:
                    os.remove(fpath)
                    total_bytes -= fsize
                except Exception:
                    pass
        for root_d, dirs, _ in os.walk(target_dir, topdown=False):
            for dname in dirs:
                dpath = os.path.join(root_d, dname)
                try:
                    if not os.listdir(dpath):
                        os.rmdir(dpath)
                except Exception:
                    pass
    except Exception:
        pass


def _remote_open_file_via_http(
    backend_url: str,
    auth_token: str,
    rel_path: str,
    device_id: str,
    server_id: str = "",
    username: str = "",
) -> bool:
    """Stream-download a file from Backend into account-isolated cache (<=1 GB) and open safely."""
    if not backend_url or not rel_path:
        return False
    parsed_u = urllib.parse.urlsplit(backend_url)
    if parsed_u.scheme not in ("http", "https"):
        return False

    inflight_key = (str(server_id or ""), str(username or "").lower(), rel_path)
    with _REMOTE_OPEN_INFLIGHT_LOCK:
        if inflight_key in _REMOTE_OPEN_INFLIGHT:
            return True
        _REMOTE_OPEN_INFLIGHT.add(inflight_key)

    tmp_path = ""
    try:
        norm_rel = rel_path.replace("\\", "/").strip("/")
        fname = _sanitize_win_basename(os.path.basename(norm_rel) or "file")
        parent_dir = os.path.dirname(norm_rel)
        dir_hash = hashlib.sha256(parent_dir.encode("utf-8", errors="ignore")).hexdigest()[:12]

        try:
            _show_transfer_toast(
                "Membuka di Desktop",
                f"Mengunduh dan membuka {fname}...",
                "Opening on Desktop",
                f"Downloading and opening {fname}...",
                level="info",
            )
        except Exception:
            pass

        base_cache = _get_remote_open_base_dir()
        _prune_remote_open_cache(base_cache)

        acct_dir = _get_remote_open_account_dir(server_id, username)
        dest_dir = os.path.join(acct_dir, dir_hash)
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, fname)

        real_base = os.path.realpath(base_cache)
        real_dest = os.path.realpath(dest_path)
        if not (real_dest == real_base or real_dest.startswith(real_base + os.sep)):
            return False

        dl_url = f"{backend_url.rstrip('/')}/api/v1/storage/download?path={urllib.parse.quote(rel_path)}"

        def _fetch_stream(force_refresh: bool = False):
            tok = ""
            try:
                tok = _resolve_backend_bearer_token_for_url(dl_url, force_refresh=force_refresh) or ""
            except Exception:
                tok = ""
            if not tok:
                tok = auth_token
            headers = {"User-Agent": "MyServer-Desktop-Companion"}
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            if device_id:
                headers["X-MyServer-Device-Id"] = device_id
            req = urllib.request.Request(dl_url, headers=headers, method="GET")
            return _urlopen_with_backend_tls(req, dl_url, 60)

        try:
            resp = _fetch_stream(force_refresh=False)
        except urllib.error.HTTPError as he:
            if getattr(he, "code", None) == 401:
                resp = _fetch_stream(force_refresh=True)
            else:
                raise

        with resp:
            cl_raw = None
            try:
                cl_raw = resp.headers.get("Content-Length") if hasattr(resp, "headers") and resp.headers else None
            except Exception:
                cl_raw = None
            if cl_raw and str(cl_raw).isdigit() and int(cl_raw) > _REMOTE_OPEN_MAX_BYTES:
                try:
                    _show_transfer_toast(
                        "File Terlalu Besar (> 1 GB)",
                        f"{fname} melebihi batas 1 GB untuk dibuka lewat WAN. Gunakan SMB LAN atau unduh manual.",
                        "File Too Large (> 1 GB)",
                        f"{fname} exceeds the 1 GB WAN open limit. Use SMB LAN or download manually.",
                        level="error",
                    )
                except Exception:
                    pass
                return False

            fd, tmp_path = tempfile.mkstemp(prefix=".dl_", suffix=".part", dir=dest_dir)
            written = 0
            with os.fdopen(fd, "wb") as out_f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _REMOTE_OPEN_MAX_BYTES:
                        raise ValueError("File exceeds 1 GB WAN cache limit")
                    out_f.write(chunk)

        os.replace(tmp_path, dest_path)
        tmp_path = ""
        logger_manager.log_info(f"[SSE] File diunduh dan dibuka di Desktop: {dest_path}")
        _open_local_path_safely(dest_path, is_dir=False, from_wan_cache=True)
        _prune_remote_open_cache(base_cache)
        return True
    except Exception as exc:
        if tmp_path:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
        logger_manager.log_warning(f"[SSE] Gagal mengunduh/membuka file '{rel_path}': {exc}")
        try:
            _show_transfer_toast(
                "Gagal Membuka File",
                f"Tidak dapat mengunduh {os.path.basename(rel_path) or 'file'} dari server.",
                "Failed to Open File",
                f"Could not download {os.path.basename(rel_path) or 'file'} from server.",
                level="error",
            )
        except Exception:
            pass
        return False
    finally:
        with _REMOTE_OPEN_INFLIGHT_LOCK:
            _REMOTE_OPEN_INFLIGHT.discard(inflight_key)


_BACKEND_WINDOW_INTENT_LOCK = threading.Lock()
_BACKEND_WINDOW_INTENT_QUEUE = []
_BACKEND_WINDOW_INTENT_MAX = 16


def enqueue_backend_window_intent(intent: dict) -> bool:
    """Queue a native Tauri backend-window navigation/focus intent (FIFO, capped at 16)."""
    if not isinstance(intent, dict):
        return False
    entry = dict(intent)
    entry.setdefault("ts", int(time.time()))
    with _BACKEND_WINDOW_INTENT_LOCK:
        _BACKEND_WINDOW_INTENT_QUEUE.append(entry)
        if len(_BACKEND_WINDOW_INTENT_QUEUE) > _BACKEND_WINDOW_INTENT_MAX:
            del _BACKEND_WINDOW_INTENT_QUEUE[:-_BACKEND_WINDOW_INTENT_MAX]
    return True


def drain_backend_window_intents() -> list:
    """Atomically drain queued intents for Tauri backend-window."""
    with _BACKEND_WINDOW_INTENT_LOCK:
        if not _BACKEND_WINDOW_INTENT_QUEUE:
            return []
        items = list(_BACKEND_WINDOW_INTENT_QUEUE)
        _BACKEND_WINDOW_INTENT_QUEUE.clear()
        return items


def _is_tauri_hosted() -> bool:
    try:
        return int(_gui_exe_cache.get("parent_pid", 0) or 0) > 0 or os.environ.get("MYSERVER_TAURI_HOST") == "1"
    except Exception:
        return False


_CLIPBOARD_CONN_FN = None


def _process_backend_sse_event(ev_name: str, data_raw: str, srv_s, cfg_s=None) -> bool:
    """Memproses event SSE Backend (desktop_clipboard_copy, desktop_open_explorer, desktop_share_save, desktop_cross_open_request, device_revoked, acl_changed, clipboard_updated)."""
    supported = (
        "desktop_clipboard_copy",
        "desktop_open_explorer",
        "desktop_share_save",
        "desktop_cross_open_request",
        "device_revoked",
        "acl_changed",
        "clipboard_updated",
    )
    if ev_name not in supported or not data_raw or not isinstance(srv_s, dict):
        return False
    try:
        evt_data = json.loads(data_raw)
    except Exception:
        return False
    if not isinstance(evt_data, dict):
        return False
    if ev_name == "clipboard_updated":
        try:
            import clipboard_sync_manager
            conn = _CLIPBOARD_CONN_FN() if callable(_CLIPBOARD_CONN_FN) else {}
            if not conn:
                conn = {}
            return bool(clipboard_sync_manager.handle_external_sse_event("clipboard_updated", evt_data, conn))
        except Exception:
            return False
    inner = evt_data.get("data") if isinstance(evt_data.get("data"), dict) else evt_data
    event_user = str(inner.get("username") or "").strip().lower()

    smb_cfg = (
        config_manager.get_server_smb_source_config(srv_s)
        if (config_manager and hasattr(config_manager, "get_server_smb_source_config"))
        else {}
    )
    smb_source = str((smb_cfg or {}).get("source") or srv_s.get("smb_source") or "zimaos").strip().lower()
    if smb_source == "backend":
        active_user = str((smb_cfg or {}).get("username") or "").strip().lower()
    else:
        creds_sse = (
            config_manager.get_server_credentials(srv_s)
            if (config_manager and hasattr(config_manager, "get_server_credentials"))
            else {}
        )
        active_user = str((creds_sse or {}).get("username") or "").strip().lower()
    local_dev_id = str(_get_desktop_device_identity().get("device_id") or "").strip()

    if ev_name == "device_revoked":
        ev_dev_id = str(inner.get("device_id") or "").strip()
        if not ev_dev_id or ev_dev_id != local_dev_id:
            return False
        try:
            with _PENDING_CROSS_OPEN_LOCK:
                _PENDING_CROSS_OPEN_QUEUE.clear()
            if config_manager and hasattr(config_manager, "save_server_smb_source_config"):
                cfg_now = cfg_s or config_manager.load_or_create_config()
                srv_id = str(srv_s.get("id") or "")
                if srv_id:
                    config_manager.save_server_smb_source_config(
                        cfg_now,
                        srv_id,
                        source=smb_cfg.get("source", "zimaos"),
                        access_token="",
                    )
            if smb_mount_manager and hasattr(smb_mount_manager, "clear_smb_share_cache"):
                smb_mount_manager.clear_smb_share_cache()
            _wipe_remote_open_account_cache(str(srv_s.get("id") or ""), event_user or active_user)
            try:
                import remote_input_manager
                remote_input_manager.disconnect_active_remote_session()
            except Exception:
                pass
            logger_manager.log_warning(f"[SSE] Perangkat ini ({ev_dev_id}) dicabut dari Backend. Sesi dan cache dibersihkan.")
        except Exception:
            pass
        return True

    if ev_name == "acl_changed":
        if event_user and active_user and event_user != active_user:
            return False
        try:
            if smb_mount_manager and hasattr(smb_mount_manager, "clear_smb_share_cache"):
                smb_mount_manager.clear_smb_share_cache()
            logger_manager.log_info(f"[SSE] Perubahan izin disk (ACL) diterima untuk '{event_user or active_user}'. Cache SMB disegarkan.")
        except Exception:
            pass
        return True

    if ev_name == "desktop_cross_open_request":
        cfg_eff = cfg_s if isinstance(cfg_s, dict) else (config_manager.load_or_create_config() if config_manager else {})
        if not bool((cfg_eff or {}).get("allow_cross_account_open", False)):
            return False
        target_u = str(inner.get("target_username") or event_user or "").strip().lower()
        if not target_u or (active_user and target_u != active_user):
            return False
        ev_dev_id = str(inner.get("device_id") or "").strip()
        if ev_dev_id and local_dev_id and ev_dev_id != local_dev_id:
            return False
        req_id = str(inner.get("request_id") or "").strip()
        sender_u = str(inner.get("sender_username") or "").strip().lower()
        fname = _sanitize_win_basename(str(inner.get("file_name") or "file"))
        try:
            expires_at = int(float(inner.get("expires_at") or 0))
            fsize = max(0, int(inner.get("file_size") or 0))
            start_sec = max(0, int(float(inner.get("start_seconds") or 0)))
        except Exception:
            return False
        now = time.time()
        if not req_id or not sender_u or expires_at <= int(now):
            return False
        b_url = ""
        try:
            b_url = _get_active_server_backend_url(cfg_eff, target_server_id=srv_s.get("id")) or ""
        except Exception:
            b_url = ""
        auth_token = str((smb_cfg or {}).get("access_token") or "").strip()
        transfer_mode = str(inner.get("transfer_mode") or "open").strip().lower()
        if transfer_mode not in ("open", "share_save"):
            transfer_mode = "open"
        entry = {
            "request_id": req_id,
            "sender_username": sender_u,
            "file_name": fname,
            "file_size": fsize,
            "start_seconds": start_sec,
            "transfer_mode": transfer_mode,
            "expires_at": expires_at,
            "backend_url": b_url,
            "auth_token": auth_token,
            "server_id": str(srv_s.get("id") or ""),
            "username": target_u or active_user,
        }
        trusted_senders = _get_trusted_share_senders(cfg_eff)
        auto_accept_all = bool((cfg_eff or {}).get("auto_accept_cross_account", False))
        if auto_accept_all or sender_u in trusted_senders:
            reason_tag = "auto-accept-all" if auto_accept_all else f"trusted @{sender_u}"
            logger_manager.log_info(f"[QuickShare] Auto-accepting transfer ({reason_tag}): {fname} ({req_id})")
            threading.Thread(
                target=_dispatch_cross_open_respond_record,
                args=(entry, "approve", False),
                daemon=True,
            ).start()
            return True
        with _PENDING_CROSS_OPEN_LOCK:
            _PENDING_CROSS_OPEN_QUEUE[:] = [
                it for it in _PENDING_CROSS_OPEN_QUEUE
                if float(it.get("expires_at") or 0) > now and it.get("request_id") != req_id
            ][-9:]
            _PENDING_CROSS_OPEN_QUEUE.append(entry)
        try:
            if transfer_mode == "share_save":
                _show_transfer_toast(
                    "Kiriman Berkas Masuk",
                    f"@{sender_u} ingin mengirim {fname}. Setujui di MyServer.",
                    "Incoming File Transfer",
                    f"@{sender_u} wants to send {fname}. Review in MyServer.",
                    level="info",
                )
            else:
                _show_transfer_toast(
                    "Permintaan Buka Berkas",
                    f"@{sender_u} ingin membuka {fname} di PC ini. Setujui di MyServer.",
                    "Incoming File Request",
                    f"@{sender_u} wants to open {fname} on this PC. Review in MyServer.",
                    level="info",
                )
        except Exception:
            pass
        logger_manager.log_info(f"[CrossOpen] Permintaan masuk ({transfer_mode}) dari @{sender_u}: {fname} ({req_id})")
        return True

    if ev_name == "desktop_share_save":
        if not event_user or (active_user and event_user != active_user):
            return False
        ev_dev_id = str(inner.get("device_id") or "").strip()
        if ev_dev_id and local_dev_id and ev_dev_id != local_dev_id:
            return False
        rel_path = str(inner.get("relative_path") or "").strip().replace("\\", "/").lstrip("/")
        if rel_path and (".." in rel_path.split("/") or "\x00" in rel_path):
            return False
        fname = _sanitize_win_basename(str(inner.get("file_name") or (os.path.basename(rel_path) if rel_path else "shared_file")))
        is_relay = bool(inner.get("is_relay", False))
        is_folder_archive = bool(inner.get("is_folder_archive", False))
        stream_token = str(inner.get("stream_token") or "").strip()
        download_token = str(inner.get("download_token") or "").strip()
        b_url = ""
        try:
            b_url = _get_active_server_backend_url(
                cfg_s or config_manager.load_or_create_config(),
                target_server_id=srv_s.get("id"),
            ) or ""
        except Exception:
            b_url = ""
        auth_token = str((smb_cfg or {}).get("access_token") or "").strip()
        threading.Thread(
            target=_save_own_account_share_item,
            args=(b_url, auth_token, rel_path, stream_token, download_token, fname, is_relay, local_dev_id, is_folder_archive),
            daemon=True,
        ).start()
        logger_manager.log_info(f"[QuickShare] Memulai penyimpanan ke folder My-Server Share: {fname}")
        return True

    if ev_name == "desktop_open_explorer":
        if not event_user or (active_user and event_user != active_user):
            return False
        ev_dev_id = str(inner.get("device_id") or "").strip()
        if ev_dev_id and local_dev_id and ev_dev_id != local_dev_id:
            return False
        is_relay_open = bool(inner.get("is_relay", False))
        if is_relay_open:
            dl_tok = str(inner.get("download_token") or "").strip()
            r_fname = _sanitize_win_basename(str(inner.get("file_name") or "shared_file"))
            if not dl_tok:
                return False
            b_url_r = ""
            try:
                b_url_r = _get_active_server_backend_url(
                    cfg_s or config_manager.load_or_create_config(),
                    target_server_id=srv_s.get("id"),
                ) or ""
            except Exception:
                b_url_r = ""
            auth_tok_r = str((smb_cfg or {}).get("access_token") or "").strip()
            threading.Thread(
                target=_open_relay_file_on_desktop,
                args=(b_url_r, auth_tok_r, dl_tok, r_fname, local_dev_id),
                daemon=True,
            ).start()
            logger_manager.log_info(f"[OpenRelay] Memulai unduh+buka berkas dari HP: {r_fname}")
            return True
        rel_path = str(inner.get("relative_path") or "").strip().replace("\\", "/").lstrip("/")
        if not rel_path or ".." in rel_path.split("/") or "\x00" in rel_path:
            return False
        is_dir = bool(inner.get("is_dir", False))
        try:
            start_seconds = max(0, int(float(inner.get("start_seconds") or 0)))
        except Exception:
            start_seconds = 0
        stream_token = str(inner.get("stream_token") or "").strip()
        ext_lower = os.path.splitext(rel_path)[1].lower()
        is_video_file = (not is_dir) and (ext_lower in _VIDEO_RESUME_EXTS)

        b_url = ""
        try:
            b_url = _get_active_server_backend_url(
                cfg_s or config_manager.load_or_create_config(),
                target_server_id=srv_s.get("id"),
            ) or ""
        except Exception:
            b_url = ""

        # Path 0: Native Tauri backend-window handoff (full VideoPlayerUI + resume sync + scoped token)
        video_open_mode = str((cfg_s or {}).get("desktop_video_open_mode") or "native_app").strip().lower()
        if _is_tauri_hosted() and is_video_file and video_open_mode != "external_player":
            enqueue_backend_window_intent({
                "action": "open_media",
                "path": rel_path,
                "start_seconds": start_seconds,
                "is_dir": False,
            })
            vid_name = os.path.basename(rel_path)
            if start_seconds > 0:
                _show_transfer_toast(
                    "Melanjutkan Video di MyServer",
                    f"{vid_name} di {_format_hms(start_seconds)}",
                    "Resuming Video in MyServer",
                    f"{vid_name} at {_format_hms(start_seconds)}",
                    level="info",
                )
            else:
                _show_transfer_toast(
                    "Membuka Video di MyServer",
                    vid_name,
                    "Opening Video in MyServer",
                    vid_name,
                    level="info",
                )
            logger_manager.log_info(f"[SSE] Membuka video di backend-window native: {rel_path} (t={start_seconds}s)")
            return True

        # Path 1: Instant open via mounted Windows SMB drive (editable in-place)
        local_smb = _resolve_mounted_smb_path_for_relative(rel_path)
        if local_smb:
            if is_video_file and start_seconds > 0:
                player = _detect_seekable_video_player()
                if player and sys.platform == "win32":
                    cmd = _build_video_player_cmd(player[0], player[1], local_smb, start_seconds)
                    try:
                        subprocess.Popen(cmd)
                        _show_transfer_toast(
                            "Melanjutkan Video",
                            f"{os.path.basename(local_smb)} di {_format_hms(start_seconds)}",
                            "Resuming Video",
                            f"{os.path.basename(local_smb)} at {_format_hms(start_seconds)}",
                            level="info",
                        )
                    except Exception:
                        _open_local_path_safely(local_smb, is_dir=False)
                    return True
                if b_url and sys.platform == "win32":
                    web_url = f"{b_url.rstrip('/')}/#view=explorer&open={urllib.parse.quote(rel_path)}&t={start_seconds}"
                    try:
                        os.startfile(web_url)
                    except Exception:
                        pass
                    return True
            _open_local_path_safely(local_smb, is_dir=is_dir)
            logger_manager.log_info(f"[SSE] Membuka langsung dari SMB: {local_smb}")
            return True

        # Path 2: Universal HTTP fallback (works over WAN, Cloudflare Tunnel, EasyTier, or unmounted SMB)
        auth_token = str((smb_cfg or {}).get("access_token") or "").strip()

        if is_dir:
            if _is_tauri_hosted():
                enqueue_backend_window_intent({
                    "action": "open_folder",
                    "path": rel_path,
                    "is_dir": True,
                })
                logger_manager.log_info(f"[SSE] Membuka folder di backend-window native: {rel_path}")
                return True
            if b_url and sys.platform == "win32":
                folder_url = f"{b_url.rstrip('/')}/#view=explorer&path={urllib.parse.quote(rel_path)}"
                try:
                    os.startfile(folder_url)
                except Exception:
                    pass
                logger_manager.log_info(f"[SSE] Membuka folder di browser (SMB tidak ter-mount): {folder_url}")
            return True

        if is_video_file and start_seconds > 0 and b_url:
            player = _detect_seekable_video_player()
            if player and stream_token and sys.platform == "win32":
                stream_url = f"{b_url.rstrip('/')}/api/v1/storage/stream?path={urllib.parse.quote(rel_path)}&token={urllib.parse.quote(stream_token)}"
                cmd = _build_video_player_cmd(player[0], player[1], stream_url, start_seconds)
                try:
                    subprocess.Popen(cmd)
                    _show_transfer_toast(
                        "Melanjutkan Video di Desktop",
                        f"Memutar {os.path.basename(rel_path)} dari {_format_hms(start_seconds)}",
                        "Resuming Video on Desktop",
                        f"Playing {os.path.basename(rel_path)} from {_format_hms(start_seconds)}",
                        level="info",
                    )
                    logger_manager.log_info(f"[SSE] Streaming video WAN via {player[0]}: {rel_path} @{start_seconds}s")
                    return True
                except Exception:
                    pass
            if sys.platform == "win32":
                web_url = f"{b_url.rstrip('/')}/#view=explorer&open={urllib.parse.quote(rel_path)}&t={start_seconds}"
                try:
                    os.startfile(web_url)
                    _show_transfer_toast(
                        "Melanjutkan Video di Browser",
                        f"VLC/mpv tidak terpasang. Membuka {os.path.basename(rel_path)} di {_format_hms(start_seconds)}.",
                        "Resuming Video in Browser",
                        f"VLC/mpv not installed. Opening {os.path.basename(rel_path)} at {_format_hms(start_seconds)}.",
                        level="info",
                    )
                except Exception:
                    pass
                logger_manager.log_info(f"[SSE] Membuka resume video WAN di browser: {web_url}")
                return True

        if b_url and sys.platform == "win32":
            threading.Thread(
                target=_remote_open_file_via_http,
                args=(b_url, auth_token, rel_path, local_dev_id, str(srv_s.get("id") or ""), event_user or active_user),
                daemon=True,
            ).start()
            logger_manager.log_info(f"[SSE] Memulai unduh & buka file via HTTP: {rel_path}")
        return True

    # Default: desktop_clipboard_copy
    if not event_user:
        return False

    smb_source = str((smb_cfg or {}).get("source") or "zimaos").strip().lower()
    if smb_source == "backend":
        active_user = str((smb_cfg or {}).get("username") or "").strip().lower()
    else:
        creds = (
            config_manager.get_server_credentials(srv_s)
            if (config_manager and hasattr(config_manager, "get_server_credentials"))
            else {}
        )
        active_user = str((creds or {}).get("username") or "").strip().lower()

    if not active_user or event_user != active_user:
        return False

    items = inner.get("items") or []
    if not isinstance(items, list) or not items:
        return False
    sid = str(srv_s.get("id") or "")
    sname = str(srv_s.get("name") or sid)
    snap = _transfer_manager.set_clipboard_server(sid, sname, items, source_origin="web_explorer")
    cnt = len(snap.get("items") or [])
    if cnt > 0:
        _show_transfer_toast(
            "Clipboard MyServer (Web)",
            f"{cnt} item disalin dari Web Explorer",
            "MyServer Clipboard (Web)",
            f"{cnt} item(s) copied from Web Explorer",
            level="info",
        )
        return True
    return False


def _scan_compose_apps_now():







    """Mengambil daftar aplikasi Docker/Compose ZimaOS via HTTP client."""







    try:







        cfg = config_manager.load_or_create_config()







        srv = config_manager.get_active_server(cfg)







        if srv:







            act_p = srv.get("active_profile", "Admin")







            creds = config_manager.get_server_credentials(srv, act_p)







            active_u, _ = get_active_resolved_route(cfg)







            parsed = urllib.parse.urlparse(active_u)







            client = zima_metrics_manager.ZimaMetricsClient(







                host=parsed.hostname or "127.0.0.1",







                port=str(parsed.port) if parsed.port else ("443" if parsed.scheme.lower() == "https" else "80"),







                use_https=(parsed.scheme.lower() == "https"),







                username=creds.get("username", ""),







                password=creds.get("password", ""),







                server_connections=srv.get("connections", []),







                server_name=srv.get("name", ""),



                zerotier_ip=get_active_remote_ip(srv),







            )







            apps = client.fetch_compose_apps()







            return apps if isinstance(apps, list) else []







    except Exception as e:







        logger_manager.log_debug(f"[CoreService] Background compose apps scan: {e}")







    return []























def update_web_apps_cache_loop():







    """Latar belakang daemon: memperbarui cache kontainer ZimaOS setiap 30 detik tanpa memblokir request UI."""







    global _cached_compose_apps







    try:







        init_apps = _scan_compose_apps_now()







        with _compose_apps_lock:







            _cached_compose_apps = init_apps







    except Exception:







        pass















    while True:







        try:







            time.sleep(30)







            apps = _scan_compose_apps_now()







            with _compose_apps_lock:







                _cached_compose_apps = apps







        except Exception as e:







            logger_manager.log_debug(f"[CoreService] Error in update_web_apps_cache_loop: {e}")























def get_web_apps_list():







    """Menggabungkan bookmark web kustom dan aplikasi Docker ZimaOS langsung dari RAM (latensi 0 ms)."""







    cfg = config_manager.load_or_create_config()







    custom_apps = cfg.get("web_apps", [])







    result = []







    for a in custom_apps:







        a_id = a.get("id") or f"app_{int(time.time() * 1000)}"







        a_name = a.get("name", "Web App")







        a_url = a.get("url", "")







        port = ""







        try:







            parsed = urllib.parse.urlparse(a_url)







            if parsed.port:







                port = str(parsed.port)







        except Exception:







            pass







        result.append({







            "id": a_id,







            "name": a_name,







            "url": a_url,







            "port": port,







            "status": "custom",







            "icon": "",







            "is_zima_container": False,







        })







    with _compose_apps_lock:







        zima_apps = list(_cached_compose_apps)







    result.extend(zima_apps)







    return result























def get_server_details_data(cfg=None):







    """Mengembalikan data komprehensif server, rute, profil, dan status ZeroTier."""







    if cfg is None:







        cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg) or {}







    s_name = srv.get("name", "Server Utama")







    active_p = srv.get("active_profile", "Admin")







    profiles = srv.get("profiles", ["Admin"])







    conns = srv.get("connections", [])







    act_conn_id = srv.get("active_connection", "auto")















    active_u, _ = get_active_resolved_route(cfg)















    routes_list = []







    for c in conns:







        if not isinstance(c, dict):







            continue







        cid = c.get("id", "")







        cname = c.get("name", "")







        curl = c.get("url", "")







        parsed_curl = urllib.parse.urlparse(curl if "://" in curl else f"http://{curl}")



        curl_h = parsed_curl.hostname or curl



        srv_zt_ip_val = (srv.get("zerotier_virtual_ip") or "").strip()



        is_zt = ("ZeroTier" in cname) or (bool(srv_zt_ip_val) and curl_h == srv_zt_ip_val) or zerotier_manager.is_zerotier_ip(curl_h)







        is_act = (cid == act_conn_id) or (act_conn_id == "auto" and curl.rstrip("/") == active_u.rstrip("/"))







        act_p_ms = None



        if is_act:



            ok_p, lat_p = config_manager.check_server_ping(curl, timeout=1.2)



            act_p_ms = lat_p if ok_p else None







        routes_list.append({



            "id": cid,



            "name": cname,



            "url": curl,



            "active": is_act,



            "isZeroTier": is_zt,



            "pingMs": act_p_ms,



        })







    # Injeksi rute remote dinamis tunggal (EasyTier <-> ZeroTier Failover)
    rem_info = config_manager.get_dynamic_remote_info(srv, cfg)
    if rem_info and rem_info.get("url"):
        rem_u = rem_info["url"]
        rem_name = rem_info["name"]
        rem_engine = rem_info["engine"]
        rem_act = (act_conn_id in ("conn_remote_dynamic", "conn_zerotier_auto")) or (act_conn_id == "auto" and rem_u.rstrip("/") in active_u.rstrip("/"))
        rem_p_ms = None
        if rem_act:
            ok_r, lat_r = config_manager.check_server_ping(rem_u, timeout=1.5)
            rem_p_ms = lat_r if ok_r else None

        # Bersihkan rute remote duplikat agar hanya muncul 1 kartu tunggal
        routes_list = [r for r in routes_list if not r.get("isZeroTier") and not r.get("isRemoteDynamic") and not ("ZeroTier" in r.get("name", "") or "EasyTier" in r.get("name", ""))]

        routes_list.append({
            "id": "conn_remote_dynamic",
            "name": rem_name,
            "url": rem_u,
            "active": rem_act,
            "isZeroTier": (rem_engine == "zerotier"),
            "isEasyTier": (rem_engine == "easytier"),
            "isRemoteDynamic": True,
            "remoteEngine": rem_engine,
            "badge": rem_info.get("badge", "P2P"),
            "pingMs": rem_p_ms,
        })















    client = get_cached_metrics_client(srv, active_u)



    is_admin = False



    if client:



        if not getattr(client, "token", None):



            try:



                client.authenticate()



            except Exception:



                pass



        is_admin = bool(getattr(client, "is_admin", False))



    else:



        with _state_lock:



            is_admin = bool(_cached_state.get("is_admin", False))







    with _state_lock:



        _cached_state["is_admin"] = is_admin



        m = dict(_cached_state)







    cur_l = cfg.get("language", "en")



    uptime_sec = m.get("uptime", 0)







    if uptime_sec > 0:







        hrs = uptime_sec // 3600







        mins = (uptime_sec % 3600) // 60







        uptime_str = f"{hrs}j {mins}m"







    else:







        uptime_str = ("Aktif" if cur_l == "id" else "Active") if bool(m.get("is_online", m.get("online", False))) else "Offline"















    active_srv_id = cfg.get("active_server_id", "")







    servers_list = []







    for s in cfg.get("servers", []):







        if isinstance(s, dict):







            servers_list.append({







                "id": s.get("id", ""),







                "name": s.get("name", "Server"),







                "active": (s.get("id") == active_srv_id),
                "sshUser": (s.get("ssh_user") or "").strip(),
                "remote_id": s.get("remote_id") or s.get("zerotier_network_id") or "",
                "easytier_virtual_ip": s.get("easytier_virtual_ip") or "",
                "zerotier_network_id": s.get("zerotier_network_id") or "",
                "zerotier_virtual_ip": s.get("zerotier_virtual_ip") or "",
                "remote_mode": s.get("remote_mode") or "auto"







            })















    cfg_nwid = (srv.get("zerotier_network_id") or srv.get("remote_id") or "").strip().lower()



    srv_zt_vip = (srv.get("zerotier_virtual_ip") or "").strip()







    zt_info = {







        "running": False,







        "nodeId": "",







        "networkName": "",







        "networkStatus": "",







        "virtualIp": "",







        "configuredNwid": cfg_nwid,







        "joined": False,







        "serverVirtualIp": srv_zt_vip,







    }







    try:







        zt_client = zerotier_manager.ZeroTierClient()







        running, status = zt_client.is_service_running()







        zt_info["running"] = bool(running)







        if running:







            zt_info["nodeId"] = status.get("address", "") if isinstance(status, dict) else ""







            networks = zt_client.get_joined_networks()







            matched_net = None







            if cfg_nwid:







                matched_net = zt_client.get_network_by_id(cfg_nwid)







            elif len(networks) == 1:







                matched_net = networks[0]















            if matched_net:







                zt_info["joined"] = True







                zt_info["networkName"] = matched_net.get("name") or matched_net.get("nwid") or ""







                zt_info["networkStatus"] = matched_net.get("status", "")







                addrs = matched_net.get("assignedAddresses", [])







                for a in addrs:







                    if "." in a:







                        zt_info["virtualIp"] = a.split("/")[0]







                        break







                if not zt_info["virtualIp"] and addrs:







                    zt_info["virtualIp"] = addrs[0].split("/")[0]







            elif cfg_nwid:







                zt_info["joined"] = False







                zt_info["networkStatus"] = "Belum Terhubung"







    except Exception as e:







        logger_manager.log_debug(f"[CoreService] ZeroTier query note: {e}")















    parsed_u = urllib.parse.urlparse(active_u)







    active_host = parsed_u.hostname or ""

    if easytier_manager:
        _et_mgr_det = easytier_manager.get_easytier_manager()
        et_overview = dict((_et_mgr_det.get_status_overview() if _et_mgr_det else None) or {})
        _et_mgr_rid = (_et_mgr_det.get_remote_id() if _et_mgr_det else "") or ""
        _srv_rid = srv.get("remote_id") or ""
        et_overview.update({
            "remote_id": et_overview.get("remote_id") or _srv_rid or srv.get("zerotier_network_id") or cfg.get("easytier", {}).get("remote_id"),
            "server_peer_ip": (rem_info.get("ip") if rem_info and rem_info.get("engine") == "easytier" else None) or srv.get("easytier_virtual_ip") or (et_overview.get("server_peer_ip") if (not _srv_rid or _srv_rid == _et_mgr_rid) else "") or "",
            "running": bool(et_overview.get("running") and (not _srv_rid or not _et_mgr_rid or _srv_rid.strip().lower() == _et_mgr_rid.strip().lower())),
        })
    else:
        et_overview = {"running": False}

    return {







        "serverId": srv.get("id", ""),







        "serverName": s_name,







        "activeHost": active_host,







        "sshUser": (srv.get("ssh_user") or "").strip(),







        "servers": servers_list,







        "zeroTier": zt_info,
        "easyTier": et_overview,
        "remoteMode": srv.get("remote_mode") or cfg.get("remote_mode", "auto"),
        "activeRemoteEngine": rem_info.get("engine", "none") if rem_info else "none",
        "activeRemoteIp": rem_info.get("ip", "") if rem_info else "",







        "activeRoute": act_conn_id,







        "routes": routes_list,







        "activeProfile": active_p,







        "profiles": profiles,







        "uptimeStr": uptime_str,



        "isAdmin": is_admin,



        "accountStatus": {



            "username": active_p,



            "isAdmin": is_admin,



            "roleName": ("Administrator" if cur_l == "id" else "Administrator") if is_admin else ("Pengguna Standar" if cur_l == "id" else "Standard User"),



            "accessDescription": (



                ("Administrator (Samba & Kontrol Penuh)" if cur_l == "id" else "Administrator (Full Control & Samba)")



                if is_admin



                else ("Pengguna Standar (Hanya Akses Samba)" if cur_l == "id" else "Standard User (Samba Access Only)")



            ),



            "verified": bool(bool(m.get("is_online", m.get("online", True))) and client and getattr(client, "token", None)),



        },



        "macAddress": (srv.get("wake_on_lan", {}).get("mac_address") or "").strip().upper(),



        "appVersion": APP_VERSION_NUMBER,



        "appChannel": "Beta",



        "fullVersion": APP_FULL_VERSION,



        "dpapiActive": bool(config_manager.is_dpapi_supported()),
        "backend": _get_backend_health_info(cfg),







    }























_active_metrics_client = None







_active_metrics_client_key = None
_active_metrics_client_srv_id = None















def get_cached_metrics_client(srv, active_u):







    """Mengembalikan instance aktif ZimaMetricsClient dari server aktif."""







    global _active_metrics_client, _active_metrics_client_key, _active_metrics_client_srv_id







    if not srv:







        return None







    parsed = urllib.parse.urlparse(active_u)







    srv_host = parsed.hostname or "127.0.0.1"







    srv_port = str(parsed.port) if parsed.port else ("443" if parsed.scheme.lower() == "https" else "80")







    use_https = (parsed.scheme.lower() == "https")







    act_p = srv.get("active_profile", "Admin")







    creds = config_manager.get_server_credentials(srv, act_p)







    u_name = creds.get("username", "")







    p_pass = creds.get("password", "")







    srv_zt_ip = (srv.get("zerotier_virtual_ip") or "").strip()



    act_conn = srv.get("active_connection", "auto")



    is_auto = (act_conn == "auto")







    smb_cfg = config_manager.get_server_smb_source_config(srv) if (config_manager and hasattr(config_manager, "get_server_smb_source_config")) else {}
    srv_smb_source = str((smb_cfg.get("source") if isinstance(smb_cfg, dict) else None) or srv.get("smb_source") or "zimaos").strip().lower()
    if srv_smb_source not in ("zimaos", "backend"):
        srv_smb_source = "zimaos"

    srv_id = srv.get("id") or ""
    client_key = (srv_id, srv_host, srv_port, use_https, u_name, p_pass, is_auto, srv_smb_source)

    with _active_metrics_client_lock:
        if _active_metrics_client is not None and _active_metrics_client_key == client_key:



            if active_u:



                _active_metrics_client.base_url = active_u.rstrip("/")



                _active_metrics_client.host = srv_host



            if getattr(_active_metrics_client, "zerotier_ip", "") != srv_zt_ip:



                _active_metrics_client.zerotier_ip = srv_zt_ip



                _active_metrics_client._cached_server_identities = None



            _active_metrics_client.allow_multi_route_failover = is_auto
            _active_metrics_client.smb_source = srv_smb_source



            return _active_metrics_client







    try:







        client = zima_metrics_manager.ZimaMetricsClient(







            host=srv_host,







            port=srv_port,







            use_https=use_https,







            username=u_name,







            password=p_pass,







            server_connections=srv.get("connections", []),







            server_name=srv.get("name", ""),







            zerotier_ip=srv_zt_ip,







            allow_multi_route_failover=is_auto,
            smb_source=srv_smb_source,







        )







        with _active_metrics_client_lock:
            prev_client = _active_metrics_client
            prev_srv_id = _active_metrics_client_srv_id
            cur_srv_id = srv.get("id")
            if prev_client is not None and prev_srv_id and cur_srv_id == prev_srv_id:
                prev_cache = getattr(prev_client, "last_storage_cache", None)
                if isinstance(prev_cache, dict) and prev_cache.get("total_bytes", 0) > 0:
                    client.last_storage_cache = dict(prev_cache)
                prev_parts = getattr(prev_client, "detailed_partitions_map", None)
                if isinstance(prev_parts, dict) and prev_parts:
                    client.detailed_partitions_map = dict(prev_parts)

            _active_metrics_client = client







            _active_metrics_client_key = client_key
            _active_metrics_client_srv_id = cur_srv_id







            return client







    except Exception as e:







        logger_manager.log_error(f"[CoreService] Gagal inisialisasi metrics client: {e}")







        return None























_startup_auto_mount_attempted = False
_startup_auto_mount_inflight = False


def _invoke_rebind_with_startup_opts(reason, ignore_cooldown=False, allow_soft_mode=True):
    """Memanggil rebind_storage_pipeline secara kompatibel terhadap mock test berparameter minimal."""
    try:
        import inspect as _insp
        params = _insp.signature(rebind_storage_pipeline).parameters
        kw = {}
        if "ignore_cooldown" in params or any(
            p.kind == _insp.Parameter.VAR_KEYWORD for p in params.values()
        ):
            kw["ignore_cooldown"] = bool(ignore_cooldown)
        if "allow_soft_mode" in params or any(
            p.kind == _insp.Parameter.VAR_KEYWORD for p in params.values()
        ):
            kw["allow_soft_mode"] = bool(allow_soft_mode)
        return rebind_storage_pipeline(reason, **kw)
    except Exception:
        return rebind_storage_pipeline(reason)


def _maybe_trigger_deferred_startup_smb_mount(
    srv,
    active_url,
    auto_mount_enabled=True,
    is_online=True,
    spawn_async=True,
):
    """Memicu pemulihan startup_auto SMB ketika host port 445 baru siap setelah percobaan awal gagal."""
    if not srv or not active_url or not auto_mount_enabled or not is_online:
        return False
    if not _startup_auto_mount_attempted or _startup_auto_mount_inflight or _is_smb_auto_suppressed():
        return False
    sid = srv.get("id")
    if _last_mounted_server_id and sid and _last_mounted_server_id == sid:
        return False
    if _is_smb_mount_in_cooldown(sid):
        return False
    host_p, is_dom_p, zt_p = _resolve_smb_route_params(srv, active_url)
    eff_host = smb_mount_manager.resolve_smb_host(
        host_p,
        srv.get("connections", []),
        is_dom_p,
        zt_p,
        max_age_seconds=15,
    )
    if not eff_host:
        return False
    logger_manager.log_info(
        f"[SMB Pipeline] Host SMB '{eff_host}' terdeteksi siap pasca-startup untuk '{srv.get('name', sid)}'; memicu startup_auto tertunda..."
    )
    if spawn_async:
        threading.Thread(target=run_auto_mount_with_retry, args=("startup_auto",), daemon=True).start()
    else:
        run_auto_mount_with_retry("startup_auto")
    return True







OFFLINE_FAIL_THRESHOLD = 3







AUTO_MOUNT_MAX_ATTEMPTS = 4







AUTO_MOUNT_RETRY_STEP_SECONDS = 3.0















def run_auto_mount_with_retry(reason):
    """
    Memasang SMB otomatis (startup_auto / server_recovered) dengan retry adaptif karena jaringan
    (Wi-Fi/LAN/ZeroTier/EasyTier) sering baru siap beberapa detik setelah server terdeteksi reachable.
    Berhenti bila berhasil, server kembali offline, disupresi switch aktif, atau pipeline lain sedang berjalan.
    """
    global _startup_auto_mount_inflight
    _startup_auto_mount_inflight = True
    res = []
    try:
        for attempt in range(AUTO_MOUNT_MAX_ATTEMPTS):
            if attempt > 0:
                if _is_smb_auto_suppressed():
                    return res
                try:
                    smb_mount_manager.invalidate_smb_host_cache()
                    smb_mount_manager.clear_smb_share_cache()
                except Exception:
                    pass
                try:
                    with _backend_url_cache_lock:
                        _backend_url_cache.clear()
                except Exception:
                    pass

            res = _invoke_rebind_with_startup_opts(
                reason,
                ignore_cooldown=True,
                allow_soft_mode=(attempt == 0),
            )

            if isinstance(res, tuple) and res and res[0]:
                return res

            if _smb_pipeline_lock.locked():
                return res

            with _state_lock:
                still_online = bool(_cached_state.get("is_online", False))

            if not still_online or attempt >= AUTO_MOUNT_MAX_ATTEMPTS - 1:
                return res

            logger_manager.log_info(
                f"[SMB Pipeline] Auto-mount ({reason}) belum berhasil, mencoba lagi (percobaan {attempt + 2}/{AUTO_MOUNT_MAX_ATTEMPTS})..."
            )
            time.sleep(AUTO_MOUNT_RETRY_STEP_SECONDS * (attempt + 1))

        return []
    finally:
        _startup_auto_mount_inflight = False























def commit_fast_online(partial_m, s_name="", active_u="", route_lbl="", ip_str="", smb_source=""):



    """Menyimpan data metrik cepat (CPU, RAM, DISK, NET) ke _cached_state dan mematikan telemetry_loading."""



    fast_cpu = int(round(partial_m.get("cpu_usage_pct", 0) or 0))



    fast_ram = int(round(partial_m.get("ram_usage_pct", 0) or 0))



    fast_disk = int(round(partial_m.get("storage_usage_pct", 0) or 0))



    down_bps = int(partial_m.get("speed_down_bps", 0) or 0)



    up_bps = int(partial_m.get("speed_up_bps", 0) or 0)



    with _state_lock:
        prev_disk_tot = int(_cached_state.get("storage_total_bytes", 0) or 0)
        partial_disk_tot = int(partial_m.get("storage_total_bytes", 0) or 0)
        has_fresh_storage = partial_disk_tot > 0 or fast_disk > 0 or prev_disk_tot <= 0



        update_dict = {



            "is_online": True,



            "cpu_percent": fast_cpu,



            "ram_percent": fast_ram,



            "ping_str": "OK",



            "is_admin": bool(partial_m.get("is_admin", False)),



            "telemetry_loading": False,



        }

        if smb_source:
            update_dict["smb_source"] = smb_source



        if s_name:



            update_dict["server_name"] = s_name



        if active_u:



            update_dict["server_url"] = active_u.rstrip("/")



        if route_lbl:



            update_dict["route_name"] = route_lbl



        if ip_str:



            update_dict["ip"] = ip_str



        if partial_m.get("storage_usage_pct") is not None and has_fresh_storage:



            update_dict["disk_percent"] = fast_disk



        if partial_m.get("speed_down_bps") is not None:



            update_dict["speed_down_bps"] = down_bps



            update_dict["speed_up_bps"] = up_bps



            update_dict["speed_down_str"] = partial_m.get("speed_down_str") or format_network_speed(down_bps)



            update_dict["speed_up_str"] = partial_m.get("speed_up_str") or format_network_speed(up_bps)



        if partial_m.get("ram_used_bytes") is not None:



            update_dict["ram_used_bytes"] = partial_m.get("ram_used_bytes")



            update_dict["ram_total_bytes"] = partial_m.get("ram_total_bytes")



        if partial_m.get("storage_used_bytes") is not None and has_fresh_storage:



            update_dict["storage_used_bytes"] = partial_m.get("storage_used_bytes")



            update_dict["storage_total_bytes"] = partial_m.get("storage_total_bytes")



        if partial_m.get("storage_partitions") and has_fresh_storage:



            update_dict["storage_partitions"] = partial_m.get("storage_partitions")



        if partial_m.get("cpu_temperature") is not None:



            update_dict["cpu_temperature"] = partial_m.get("cpu_temperature")



        if partial_m.get("cpu_wattage") is not None:



            update_dict["cpu_wattage"] = partial_m.get("cpu_wattage")



        _cached_state.update(update_dict)











def update_metrics_loop():







    """Latar belakang: update telemetri CPU, RAM, & Disk berkala setiap 2 detik tanpa memblokir request UI."""







    global _startup_auto_mount_attempted







    offline_streak = 0
    smb_offline_unmounted = False
    smb_offline_unmount_inflight = False
    last_srv_id = None
    last_conn_id = None
    last_resolved_url = None







    while True:







        try:







            cfg = config_manager.load_or_create_config()







            s = config_manager.get_active_server(cfg)







            s_name = s.get("name", "MyServer") if s else "MyServer"







            cur_srv_id = s.get("id") if s else None



            cur_conn_id = s.get("active_connection", "auto") if s else "auto"







            srv_changed = False



            route_changed = False







            active_u, ind_text = get_active_resolved_route(cfg)
            norm_active_u = (active_u or "").strip().rstrip("/")
            resolved_url_changed = bool(last_resolved_url and norm_active_u and norm_active_u != last_resolved_url)

            if cur_srv_id != last_srv_id or cur_conn_id != last_conn_id or resolved_url_changed:
                offline_streak = 0
                smb_offline_unmounted = False
                smb_offline_unmount_inflight = False
                srv_changed = (cur_srv_id != last_srv_id)
                route_changed = (cur_conn_id != last_conn_id or resolved_url_changed)
                last_srv_id = cur_srv_id
                last_conn_id = cur_conn_id
                if resolved_url_changed:
                    smb_mount_manager.invalidate_smb_host_cache()

            if norm_active_u:
                last_resolved_url = norm_active_u







            parsed = urllib.parse.urlparse(active_u)







            ip_str = parsed.hostname or "127.0.0.1"















            route_lbl = "LAN Fisik" if ("LAN" in ind_text or "Lokal" in ind_text) else ("ZeroTier P2P" if ("ZeroTier" in ind_text or "172.24." in ind_text or "172.25." in ind_text) else "Domain / WAN")







            with _state_lock:



                was_online = bool(_cached_state.get("is_online", True))







            cur_smb_cfg = config_manager.get_server_smb_source_config(s) if (s and hasattr(config_manager, "get_server_smb_source_config")) else {}
            cur_smb_source = str((cur_smb_cfg.get("source") if isinstance(cur_smb_cfg, dict) else None) or (s.get("smb_source") if s else None) or "zimaos").strip().lower()
            if cur_smb_source not in ("zimaos", "backend"):
                cur_smb_source = "zimaos"

            loop_srv_id = cur_srv_id
            with _state_lock:
                loop_epoch = _metrics_switch_epoch

            def _commit_fast_online(partial_m):
                with _state_lock:
                    if _metrics_switch_epoch != loop_epoch:
                        return
                commit_fast_online(partial_m, s_name, active_u, route_lbl, ip_str, smb_source=cur_smb_source)

            # Ambil metrik telemetri nyata dari ZimaMetricsClient
            client = get_cached_metrics_client(s, active_u)
            m = client.fetch_metrics(on_online_callback=_commit_fast_online) if client else {}

            # Jika server/rute/profil berpindah saat fetch_metrics() in-flight, buang hasil usang agar tidak menimpa state server baru
            try:
                cfg_post = config_manager.load_or_create_config()
                s_post = config_manager.get_active_server(cfg_post)
                post_srv_id = s_post.get("id") if s_post else None
                with _state_lock:
                    post_epoch = _metrics_switch_epoch
                if post_srv_id != loop_srv_id or post_epoch != loop_epoch:
                    time.sleep(0.1)
                    continue
            except Exception:
                pass







            cpu_val = int(round(m.get("cpu_usage_pct", 0) or 0))







            ram_val = int(round(m.get("ram_usage_pct", 0) or 0))







            used_b = m.get("storage_used_bytes", 0) or 0







            tot_b = m.get("storage_total_bytes", 0) or 0







            disk_val = int(round(m.get("storage_usage_pct", 0) or 0))







            if disk_val == 0 and tot_b > 0:







                disk_val = int(round((used_b / tot_b) * 100))















            raw_on = bool(m.get("online", False)) if client else False







            held_online = False







            if raw_on:
                offline_streak = 0
                smb_offline_unmounted = False
                smb_offline_unmount_inflight = False
                is_on = True
                try:
                    if easytier_manager and hasattr(easytier_manager, "easytier_instance"):
                        easytier_manager.easytier_instance.record_p2p_probe_result(True)
                except Exception:
                    pass
            else:
                tunnel_traffic_active = False
                try:
                    if easytier_manager and hasattr(easytier_manager, "easytier_instance"):
                        tunnel_traffic_active = bool(easytier_manager.easytier_instance.is_tunnel_traffic_active())
                except Exception:
                    tunnel_traffic_active = False

                if tunnel_traffic_active and was_online and not srv_changed and not route_changed:
                    logger_manager.log_debug(
                        "[Connection Monitor] Probe HTTP timeout saat trafik tunnel EasyTier sedang aktif (kongesti); menjaga status online."
                    )
                    is_on = True
                else:
                    offline_streak += 1
                    held_online = was_online and not srv_changed and not route_changed and offline_streak < OFFLINE_FAIL_THRESHOLD
                    is_on = held_online
                    try:
                        if (
                            offline_streak >= 3
                            and active_u
                            and "10.126.126." in str(active_u)
                            and easytier_manager
                            and hasattr(easytier_manager, "easytier_instance")
                            and easytier_manager.easytier_instance.is_running()
                        ):
                            easytier_manager.easytier_instance.record_p2p_probe_result(False)
                    except Exception:
                        pass
                if (
                    not smb_offline_unmount_inflight
                    and _should_unmount_on_offline_streak(
                        raw_on,
                        offline_streak,
                        smb_offline_unmounted,
                        tunnel_traffic_active=tunnel_traffic_active,
                    )
                ):
                    smb_offline_unmount_inflight = True
                    _offline_cfg = cfg
                    _offline_srv = s
                    def _do_offline_unmount(c_arg=_offline_cfg, s_arg=_offline_srv, ep_arg=loop_epoch):
                        nonlocal smb_offline_unmounted, smb_offline_unmount_inflight
                        try:
                            if _is_server_smb_port_alive(cfg=c_arg, server=s_arg):
                                logger_manager.log_info(
                                    "[SMB Lifecycle] Metrik HTTP offline >=5 tick, namun SMB port 445 masih sehat; unmount dilewati agar Explorer tidak freeze."
                                )
                                return
                            _unmount_myserver_smb_drives(
                                reason="server_offline_streak",
                                cfg=c_arg,
                                server=s_arg,
                                include_easytier_subnet=True,
                            )
                            smb_mount_manager.invalidate_smb_host_cache()
                            with _state_lock:
                                if _metrics_switch_epoch == ep_arg and offline_streak >= OFFLINE_FAIL_THRESHOLD:
                                    smb_offline_unmounted = True
                        finally:
                            smb_offline_unmount_inflight = False
                    threading.Thread(target=_do_offline_unmount, daemon=True).start()

            if is_on and s and bool(cfg.get("auto_mount_smb", True)) and not srv_changed and not _is_smb_auto_suppressed():
                _check_effective_smb_host_transition_for_server(
                    s,
                    active_u,
                    auto_mount_enabled=True,
                    is_online=True,
                )
                _maybe_trigger_deferred_startup_smb_mount(
                    s,
                    active_u,
                    auto_mount_enabled=True,
                    is_online=True,
                )







            if not was_online and is_on:



                if bool(cfg.get("auto_mount_smb", True)):



                    mount_reason = "server_recovered" if _startup_auto_mount_attempted else "startup_auto"



                    _startup_auto_mount_attempted = True



                    if mount_reason == "server_recovered" and (srv_changed or _is_smb_auto_suppressed()):
                        logger_manager.log_debug(
                            f"[CoreService] Menahan auto server_recovered untuk '{s_name}' karena switch server/akun sedang aktif."
                        )
                    else:
                        logger_manager.log_info(f"[CoreService] Server '{s_name}' ONLINE ({active_u}), memasang/memulihkan koneksi storage (Pemicu: {mount_reason})...")
                        threading.Thread(target=run_auto_mount_with_retry, args=(mount_reason,), daemon=True).start()



                else:



                    _startup_auto_mount_attempted = True



                    logger_manager.log_info(f"[CoreService] Server '{s_name}' ONLINE ({active_u}), auto-mount SMB dinonaktifkan pengguna.")















            # Kecepatan jaringan Server Riil ZimaOS (v3.10.21 Beta)



            if client and is_on and m.get("speed_down_bps") is not None:



                down_bps = int(m.get("speed_down_bps", 0) or 0)



                up_bps = int(m.get("speed_up_bps", 0) or 0)



                down_kb = down_bps / 1024.0



                up_kb = up_bps / 1024.0



                down_str = m.get("speed_down_str") or format_network_speed(down_bps)



                up_str = m.get("speed_up_str") or format_network_speed(up_bps)



            else:



                down_bps = 0



                up_bps = 0



                down_kb = 0.0



                up_kb = 0.0



                down_str = "0 B/s"



                up_str = "0 B/s"







            is_admin_val = bool(m.get("is_admin", False))







            storage_used_out = m.get("storage_used_bytes", used_b)
            storage_total_out = m.get("storage_total_bytes", tot_b)
            storage_parts_out = m.get("storage_partitions", [])

            if (held_online or (raw_on and not srv_changed and int(storage_total_out or 0) <= 0 and disk_val == 0)):







                # Gagal sesaat atau sub-query storage timeout: pertahankan metrik terakhir yang valid, jangan tampilkan 0 palsu







                with _state_lock:
                    if held_online:







                        cpu_val = _cached_state.get("cpu_percent", cpu_val)







                        ram_val = _cached_state.get("ram_percent", ram_val)







                        is_admin_val = bool(_cached_state.get("is_admin", is_admin_val))







                    prev_tot_s = int(_cached_state.get("storage_total_bytes", 0) or 0)
                    if held_online or prev_tot_s > 0:
                        disk_val = _cached_state.get("disk_percent", disk_val)
                        if prev_tot_s > 0 and int(storage_total_out or 0) <= 0:
                            storage_used_out = _cached_state.get("storage_used_bytes", storage_used_out)
                            storage_total_out = prev_tot_s
                            if _cached_state.get("storage_partitions"):
                                storage_parts_out = _cached_state.get("storage_partitions", storage_parts_out)















            with _state_lock:







                _cached_state.update({







                    "server_name": s_name,







                    "is_online": is_on,







                    "route_name": route_lbl,







                    "ip": ip_str,







                    "server_url": active_u.rstrip("/"),







                    "cpu_percent": cpu_val,







                    "ram_percent": ram_val,







                    "disk_percent": disk_val,







                    "ping_str": "OK" if is_on else "--",







                    "speed_down": int(down_kb),







                    "speed_up": int(up_kb),







                    "speed_down_bps": down_bps,







                    "speed_up_bps": up_bps,







                    "speed_down_str": down_str,







                    "speed_up_str": up_str,



                    "is_admin": is_admin_val,







                    "cpu_temperature": m.get("cpu_temperature"),







                    "cpu_wattage": m.get("cpu_wattage", 0.0),







                    "ram_used_bytes": m.get("ram_used_bytes", 0),







                    "ram_total_bytes": m.get("ram_total_bytes", 0),







                    "storage_used_bytes": storage_used_out,







                    "storage_total_bytes": storage_total_out,







                    "storage_partitions": storage_parts_out,
                    "active_server_id": cur_srv_id or "",
                    "smb_source": cur_smb_source,



                    "telemetry_loading": False,







                })







        except Exception as e:







            logger_manager.log_info(f"[CoreService] Error in update_metrics_loop: {e}")







        time.sleep(2.0)























# ==============================================================================







# DIALOG NATIVE HANDLERS (Powershell / Windows Forms)







# ==============================================================================















def dialog_add_server():







    cfg = config_manager.load_or_create_config()







    cur_l = cfg.get("language", "id")







    title = "Tambah Server Baru" if cur_l == "id" else "Add New Server"







    msg = "Tentukan nama server, URL akses, dan kredensial login (opsional):" if cur_l == "id" else "Specify server name, access URL, and optional login credentials:"







    lbl1 = "Nama Server (contoh: Server Kantor, Server Rumah):" if cur_l == "id" else "Server Name (e.g. Office Server):"







    lbl2 = "URL Jalur Akses (contoh: http://<ip-server>:<port>):" if cur_l == "id" else "Access Route URL (e.g. http://<server-ip>:<port>):"







    lbl3 = "Nama Pengguna (opsional):" if cur_l == "id" else "Username (optional):"







    lbl4 = "Kata Sandi (opsional):" if cur_l == "id" else "Password (optional):"















    res = dialog_helper.run_powershell_dialog("setup_wizard", title, msg, lbl1, "New Server", lbl2, "http://", lbl3, "Admin", lbl4, "", "", "")







    if res.get("status") == "ok":







        s_name = (res.get("val1") or res.get("server_name") or "").strip()







        raw_u = (res.get("val2") or res.get("server_url") or "").strip()







        u_name = (res.get("val3") or res.get("username") or "").strip()







        p_pass = (res.get("val4") or res.get("password") or "").strip()







        zt_nwid = (res.get("val5") or res.get("zerotier_network_id") or "").strip()







        zt_vip = (res.get("val6") or res.get("zerotier_virtual_ip") or "").strip()















        if not s_name or not raw_u or raw_u in ("http://", "https://"):







            return







        formatted_u = config_manager.format_server_url(raw_u)







        new_id = f"srv_{int(time.time() * 1000)}"















        prof_list = ["Admin"]







        act_prof = "Admin"







        creds = {}







        if u_name:







            creds[act_prof] = {







                "username": u_name,







                "password": config_manager.encrypt_credential(p_pass) if p_pass else ""







            }















        new_srv = {







            "id": new_id,







            "zerotier_network_id": zt_nwid,







            "zerotier_virtual_ip": zt_vip,







            "name": s_name,







            "connections": [







                {







                    "id": f"conn_{int(time.time())}",







                    "name": "Local / Primary",







                    "url": formatted_u,







                }







            ],







            "active_connection": "auto",







            "profiles": prof_list,







            "active_profile": act_prof,







            "credentials": creds,







            "wake_on_lan": {







                "mac_address": "",







                "broadcast_ip": "255.255.255.255",







                "port": 9,







            },







        }







        cfg.setdefault("servers", []).append(new_srv)







        config_manager.save_config(cfg)







        logger_manager.log_info(f"[CoreService] Server '{s_name}' berhasil ditambahkan.")























def dialog_edit_server(target_srv_id=""):







    cfg = config_manager.load_or_create_config()







    servers = cfg.get("servers", [])







    target_srv = next((s for s in servers if s.get("id") == target_srv_id), None) if target_srv_id else config_manager.get_active_server(cfg)







    if not target_srv:







        return







    old_name = target_srv.get("name", "Server")







    res = dialog_helper.run_powershell_dialog("one_input", "Ubah Nama Server", f"Masukkan nama baru untuk server '{old_name}':", "Nama Server:", old_name)







    if res.get("status") == "ok":







        new_name = res.get("val", "").strip()







        if new_name and new_name != old_name:







            target_srv["name"] = new_name







            config_manager.save_config(cfg)







            logger_manager.log_info(f"[CoreService] Server diubah namanya menjadi '{new_name}'.")























def dialog_delete_server(srv_id_to_del=""):







    cfg = config_manager.load_or_create_config()







    servers = cfg.get("servers", [])







    if len(servers) <= 1:







        dialog_helper.prompt_alert("Pemberitahuan", "Minimal harus ada 1 server tersimpan.")







        return







    target_srv = next((s for s in servers if s.get("id") == srv_id_to_del), None) if srv_id_to_del else config_manager.get_active_server(cfg)







    if not target_srv:







        return







    sid = target_srv.get("id")







    if dialog_helper.prompt_confirm("Hapus Server", f"Hapus server '{target_srv.get('name')}' secara permanen?"):







        cfg["servers"] = [s for s in servers if s.get("id") != sid]







        if cfg.get("active_server_id") == sid:







            cfg["active_server_id"] = cfg["servers"][0]["id"]







        config_manager.save_config(cfg)







        invalidate_active_route_cache()







        logger_manager.log_info(f"[CoreService] Server '{sid}' berhasil dihapus.")























def dialog_add_route():







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    res = dialog_helper.run_powershell_dialog(







        "two_inputs",







        f"Tambah Jalur Akses ({srv.get('name', 'Server')})",







        "Masukkan label jalur dan URL akses server ini:",







        "Nama Jalur (contoh: Domain Publik, IP Lokal 2):",







        "New Route",







        "URL Jalur (contoh: https://server.domain.com):",







        "http://"







    )







    if res.get("status") == "ok":







        c_name = res.get("val1", "").strip()







        raw_u = res.get("val2", "").strip()







        if c_name and raw_u and raw_u not in ("http://", "https://"):







            formatted_u = config_manager.format_server_url(raw_u)







            c_id = f"conn_{int(time.time() * 1000)}"







            srv.setdefault("connections", []).append({







                "id": c_id,







                "name": c_name,







                "url": formatted_u







            })







            config_manager.save_config(cfg)







            logger_manager.log_info(f"[CoreService] Jalur '{c_name}' ({formatted_u}) ditambahkan.")























def dialog_edit_route(c_id_to_edit):







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    conns = srv.get("connections", [])







    target_conn = next((c for c in conns if c.get("id") == c_id_to_edit), None)







    if not target_conn:







        return







    res = dialog_helper.run_powershell_dialog(







        "two_inputs",







        f"Ubah Jalur Akses ({srv.get('name', 'Server')})",







        "Ubah nama label dan URL akses jalur ini:",







        "Nama Jalur:",







        target_conn.get("name", "Route"),







        "URL Jalur:",







        target_conn.get("url", "http://")







    )







    if res.get("status") == "ok":







        new_name = res.get("val1", "").strip()







        raw_u = res.get("val2", "").strip()







        if new_name and raw_u and raw_u not in ("http://", "https://"):







            target_conn["name"] = new_name







            target_conn["url"] = config_manager.format_server_url(raw_u)







            config_manager.save_config(cfg)







            logger_manager.log_info(f"[CoreService] Jalur '{new_name}' diperbarui.")























def dialog_delete_route(c_id_to_del):







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    conns = srv.get("connections", [])







    if len(conns) <= 1:







        dialog_helper.prompt_alert("Pemberitahuan", "Minimal harus ada 1 jalur akses tersimpan.")







        return







    srv["connections"] = [c for c in conns if c.get("id") != c_id_to_del]







    if srv.get("active_connection") == c_id_to_del:







        srv["active_connection"] = "auto"







    config_manager.save_config(cfg)







    logger_manager.log_info(f"[CoreService] Jalur '{c_id_to_del}' dihapus.")























def dialog_add_profile():







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    profiles = srv.setdefault("profiles", ["Admin"])







    default_prof = f"User-{len(profiles) + 1}"















    res = dialog_helper.run_powershell_dialog(







        "account_setup",







        f"Tambah Akun ({srv.get('name', 'Server')})",







        "Masukkan nama akun dan kredensial login:",







        "Nama Profil:",







        default_prof,







        "Nama Pengguna:",







        "",







        "Kata Sandi:",







        ""







    )







    if res.get("status") == "ok":







        p_name = res.get("val1", "").strip()







        u_name = res.get("val2", "").strip()







        p_pass = res.get("val3", "").strip()







        if p_name and u_name:







            if p_name in profiles:







                dialog_helper.prompt_alert("Pemberitahuan", "Nama profil ini sudah digunakan.")







                return







            profiles.append(p_name)







            srv["active_profile"] = p_name







            srv.setdefault("credentials", {})[p_name] = {







                "username": u_name,







                "password": config_manager.encrypt_credential(p_pass) if p_pass else ""







            }







            config_manager.save_config(cfg)







            logger_manager.log_info(f"[CoreService] Profil '{p_name}' berhasil ditambahkan.")























def dialog_edit_profile(target_p=""):







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    p = target_p or srv.get("active_profile", "Admin")







    res = dialog_helper.run_powershell_dialog(







        "one_input",







        f"Ubah Nama Akun ({srv.get('name', 'Server')})",







        f"Masukkan nama baru untuk akun '{p}':",







        "Nama Akun:",







        p







    )







    if res.get("status") == "ok":







        new_name = res.get("val", "").strip()







        if new_name and new_name != p:







            profiles = srv.get("profiles", ["Admin"])







            if new_name in profiles:







                dialog_helper.prompt_alert("Pemberitahuan", "Nama akun ini sudah ada.")







                return







            idx = profiles.index(p) if p in profiles else -1







            if idx >= 0:







                profiles[idx] = new_name







            if srv.get("active_profile") == p:







                srv["active_profile"] = new_name







            creds = srv.get("credentials", {})







            if p in creds:







                creds[new_name] = creds.pop(p)







            config_manager.save_config(cfg)







            logger_manager.log_info(f"[CoreService] Profil '{p}' diubah menjadi '{new_name}'.")























def dialog_delete_profile(target_p=""):







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    p = target_p or srv.get("active_profile", "Admin")







    profiles = srv.get("profiles", ["Admin"])







    if len(profiles) <= 1:







        dialog_helper.prompt_alert("Pemberitahuan", "Minimal harus ada 1 profil tersimpan.")







        return







    if dialog_helper.prompt_confirm("Hapus Akun", f"Hapus profil akun '{p}'?"):







        srv["profiles"] = [x for x in profiles if x != p]







        if srv.get("active_profile") == p:







            srv["active_profile"] = srv["profiles"][0]







        srv.get("credentials", {}).pop(p, None)







        config_manager.save_config(cfg)







        logger_manager.log_info(f"[CoreService] Profil '{p}' dihapus.")























def dialog_config_credentials():







    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    if not srv:







        return







    srv_name = srv.get("name", "Server")







    act_p = srv.get("active_profile", "Admin")







    creds = config_manager.get_server_credentials(srv, act_p)







    existing_u = creds.get("username", "") or (act_p if act_p != "Admin" else "")







    existing_p = creds.get("password", "")















    res = dialog_helper.run_powershell_dialog(







        "account_setup",







        f"Kredensial: {srv_name} [{act_p}]",







        f"Perbarui atau masukkan kredensial login untuk '{srv_name}' (Akun: {act_p}):",







        "Nama Profil:",







        act_p,







        "Nama Pengguna:",







        existing_u,







        "Kata Sandi:",







        existing_p







    )







    if res.get("status") == "ok":







        u_in = (res.get("val2") or res.get("username") or "").strip()







        p_in = (res.get("val3") or res.get("password") or "").strip()







        if u_in:







            srv.setdefault("credentials", {})[act_p] = {







                "username": u_in,







                "password": config_manager.encrypt_credential(p_in) if p_in else ""







            }







            config_manager.save_config(cfg)

            _notify_ecosystem_context_changed(reason="credentials_updated")

            logger_manager.log_info(f"[CoreService] Kredensial untuk '{act_p}' berhasil diperbarui.")























def dialog_join_zerotier():







    if not zerotier_manager.is_zerotier_installed():







        if dialog_helper.prompt_confirm("ZeroTier Belum Terpasang", "Layanan ZeroTier belum terpasang.\nApakah Anda ingin memasang ZeroTier One otomatis sekarang?"):







            ok_inst, msg_inst = zerotier_manager.install_zerotier_silently()







            if not ok_inst:







                dialog_helper.prompt_alert("Instalasi Gagal", f"Tidak dapat memasang ZeroTier One:\n{msg_inst}")







                return







        else:







            return















    client = zerotier_manager.ZeroTierClient()







    ok, status = client.is_service_running()







    if not ok:







        dialog_helper.prompt_alert("ZeroTier One", "Service ZeroTier One belum merespons di port 9993.")







        return















    cfg = config_manager.load_or_create_config()







    srv = config_manager.get_active_server(cfg)







    target_nwid = (srv.get("zerotier_network_id") or srv.get("remote_id") or "").strip() if srv else ""















    if not target_nwid:







        res = dialog_helper.run_powershell_dialog(







            "one_input",







            "Konfigurasi Remote ID (ZeroTier)",







            "Masukkan 16-digit Remote ID dari menu Remote Access ZimaOS Anda:",







            "Remote ID (Network ID):",







            ""







        )







        if res.get("status") == "ok" and res.get("val"):







            input_val = str(res["val"]).strip().lower()







            if zerotier_manager.validate_network_id(input_val):







                target_nwid = input_val







                if srv:







                    srv["zerotier_network_id"] = target_nwid







                    config_manager.save_config(cfg)







            else:







                dialog_helper.prompt_alert("Format Salah", "Remote ID harus terdiri dari tepat 16 karakter heksadesimal.")







                return







        else:







            return















    success, res = client.join_network(target_nwid)







    if success:







        found_ip = ""







        for _ in range(8):







            time.sleep(1.0)







            is_ok, net_info = client.is_connected_to_network(target_nwid)







            if is_ok:







                break







        if srv:







            found_ip = sync_server_zerotier_ip(srv.get("id"))







        ip_info_str = f"\nIP Virtual Server: {found_ip}" if found_ip else ""







        dialog_helper.prompt_alert("ZeroTier Remote", f"Berhasil bergabung ke Remote ID ZimaOS ({target_nwid})!\nJaringan P2P terenkripsi sekarang aktif.{ip_info_str}")







    else:







        dialog_helper.prompt_alert("Koneksi ZeroTier Gagal", f"Gagal bergabung ke jaringan ZeroTier: {res}")























# ==============================================================================







# HTTP JSON API HANDLER







# ==============================================================================
























def cleanup_temp_update_artifacts():
    """
    Membersihkan HANYA berkas sisa artefak pembaruan MyServer di folder %TEMP% (> 60 detik).
    Mematuhi Pasal 2 (Zero Data Risk): hanya memindai %TEMP% dan hanya menyentuh berkas
    dengan prefix resmi ('myserver_update_', 'myserver_upd_', 'myserver_ext_').
    """
    try:
        temp_dir = os.environ.get("TEMP", tempfile.gettempdir())
        if not os.path.isdir(temp_dir):
            return
        now = time.time()
        ALLOWED_PREFIXES = ("myserver_update_", "myserver_upd_", "myserver_ext_")
        for item_name in os.listdir(temp_dir):
            lower_name = item_name.lower()
            if not any(lower_name.startswith(pfx) for pfx in ALLOWED_PREFIXES):
                continue
            full_path = os.path.join(temp_dir, item_name)
            try:
                # Lewati jika usia berkas kurang dari 60 detik
                if now - os.path.getmtime(full_path) < 60:
                    continue
                if os.path.isfile(full_path) or os.path.islink(full_path):
                    os.remove(full_path)
                elif os.path.isdir(full_path):
                    shutil.rmtree(full_path, ignore_errors=True)
            except Exception:
                pass
    except Exception:
        pass

def apply_zip_update(zip_file_path=None):



    """



    Menerapkan pembaruan aplikasi MyServer dari berkas ZIP portabel:



    1. Validasi berkas ZIP & ekstraksi ke direktori karantina sementara (%TEMP%).



    2. Pemindaian executable biner target secara dinamis.



    3. Dialog konfirmasi pengguna native Windows.



    4. Eksekusi skrip updater batch mandiri yang mematikan proses lama & mengganti biner tanpa mengganggu konfigurasi / sesi DPAPI (Pasal 2).



    """



    cfg = config_manager.load_or_create_config()



    cur_l = cfg.get("language", "en")







    if not zip_file_path:



        title = "Select MyServer Update Package (.zip)" if cur_l == "en" else "Pilih Berkas Pembaruan MyServer (.zip)"



        zip_file_path = dialog_helper.prompt_choose_file(title)



        if not zip_file_path:



            return {"cancelled": True}







    if not os.path.isfile(zip_file_path):



        msg = "ZIP file not found." if cur_l == "en" else "Berkas ZIP tidak ditemukan."



        dialog_helper.prompt_alert("Error", msg)



        return {"success": False, "error": msg}







    if not zipfile.is_zipfile(zip_file_path):



        msg = "Selected file is not a valid ZIP archive." if cur_l == "en" else "Berkas yang dipilih bukan arsip ZIP valid."



        dialog_helper.prompt_alert("Error", msg)



        return {"success": False, "error": msg}







    temp_extract_dir = os.path.join(



        os.environ.get("TEMP", os.path.expanduser("~")),



        f"myserver_ext_{int(time.time())}"



    )







    exe_full_path = None



    new_exe_name = None







    try:



        os.makedirs(temp_extract_dir, exist_ok=True)



        with zipfile.ZipFile(zip_file_path, "r") as zf:



            zf.extractall(temp_extract_dir)

        # Dynamic & prioritized binary selection (v3.12.0)
        found_exes = []
        for root, dirs, files in os.walk(temp_extract_dir):
            for fname in files:
                if fname.lower().endswith(".exe"):
                    found_exes.append((fname, os.path.join(root, fname)))

        primary_entry = None
        # 1. Exact match MyServer-Beta.exe or MyServer.exe
        for fname, fpath in found_exes:
            if fname.lower() in ("myserver-beta.exe", "myserver.exe"):
                primary_entry = (fname, fpath)
                break

        # 2. Starts with MyServer but not myserver-core and not syncthing
        if not primary_entry:
            for fname, fpath in found_exes:
                fl = fname.lower()
                if fl.startswith("myserver") and not fl.startswith("myserver-core") and "syncthing" not in fl:
                    primary_entry = (fname, fpath)
                    break

        # 3. Any non-core, non-syncthing exe
        if not primary_entry:
            for fname, fpath in found_exes:
                fl = fname.lower()
                if not fl.startswith("myserver-core") and "syncthing" not in fl:
                    primary_entry = (fname, fpath)
                    break

        if primary_entry:
            new_exe_name, exe_full_path = primary_entry
        elif found_exes:
            new_exe_name, exe_full_path = found_exes[0]

    except Exception as e:



        logger_manager.log_error(f"[ZipUpdate] Ekstraksi ZIP gagal: {e}")



        msg = f"Failed to extract ZIP: {e}" if cur_l == "en" else f"Gagal mengekstrak ZIP: {e}"



        dialog_helper.prompt_alert("Error", msg)



        shutil.rmtree(temp_extract_dir, ignore_errors=True)



        return {"success": False, "error": msg}







    if not new_exe_name or not exe_full_path:



        msg = "The ZIP archive does not contain a valid .exe executable." if cur_l == "en" else "Berkas ZIP tidak berisi biner executable (.exe) yang valid."



        dialog_helper.prompt_alert("Invalid Package" if cur_l == "en" else "Paket Tidak Valid", msg)



        shutil.rmtree(temp_extract_dir, ignore_errors=True)



        return {"success": False, "error": msg}







    source_copy_dir = os.path.dirname(exe_full_path)
    # Zero Data Risk (Pasal 2): Prevent overwriting live user configuration from ZIP package
    for cfg_f in ("config.json", "config.json.bak"):
        extracted_cfg = os.path.join(source_copy_dir, cfg_f)
        if os.path.isfile(extracted_cfg):
            try:
                os.remove(extracted_cfg)
            except Exception:
                pass







    confirm_title = "Confirm Update" if cur_l == "en" else "Konfirmasi Pembaruan"



    confirm_msg = (



        f"Apply update / version switch?\n\n"



        f"• Target executable: {new_exe_name}\n"



        f"• Settings & login sessions: SAFE.\n"



        f"• The application will restart to {new_exe_name} automatically."



        if cur_l == "en"



        else (



            f"Menerapkan Pembaruan / Perpindahan Versi?\n\n"



            f"• File target eksekusi: {new_exe_name}\n"



            f"• Pengaturan & sesi login: TETAP AMAN.\n"



            f"• Aplikasi akan beralih dan membuka {new_exe_name} secara otomatis."



        )



    )







    if not dialog_helper.prompt_confirm(confirm_title, confirm_msg):



        shutil.rmtree(temp_extract_dir, ignore_errors=True)



        return {"cancelled": True}







    gui_exe = get_gui_executable_path()



    if gui_exe and os.path.isfile(gui_exe):



        app_dir = os.path.dirname(gui_exe)



    else:



        app_dir = config_manager.get_base_dir()







    current_pid = os.getpid()



    gui_pid = int(_gui_exe_cache.get("parent_pid", 0) or 0)



    was_autorun = is_autorun_enabled()
    was_admin_autorun = was_autorun and is_always_run_as_admin_enabled()







    temp_updater_bat = os.path.join(



        os.environ.get("TEMP", os.path.expanduser("~")),



        f"myserver_upd_{int(time.time())}.bat"



    )







    if was_admin_autorun:
        autorun_cmd = f'reg delete "HKCU\\{REG_RUN_KEY}" /v "{AUTORUN_KEY_NAME}" /f >nul 2>&1'
    elif was_autorun:
        autorun_cmd = f'reg add "HKCU\\{REG_RUN_KEY}" /v "{AUTORUN_KEY_NAME}" /t REG_SZ /d "\"%APP_DIR%\\{new_exe_name}\" --tray" /f >nul 2>&1'
    else:
        autorun_cmd = ""







    # Hentikan daemon EasyTier & Syncthing terlebih dahulu secara teratur agar handle berkas dilepas
    shutdown_background_daemons()
    time.sleep(0.3)

    kill_gui_cmd = f"taskkill /PID {gui_pid} /F >nul 2>&1" if gui_pid > 0 else ""

    bat_content = f"""@echo off
chcp 65001 >nul
ping 127.0.0.1 -n 2 >nul
{kill_gui_cmd}
taskkill /F /IM MyServer-Beta.exe /IM MyServer.exe /IM syncthing.exe /IM easytier-core.exe /IM easytier-cli.exe >nul 2>&1
taskkill /PID {current_pid} /F >nul 2>&1
taskkill /F /IM myserver-core.exe /IM easytier-core.exe /IM easytier-cli.exe >nul 2>&1
ping 127.0.0.1 -n 4 >nul
set "APP_DIR={app_dir}"
set "TEMP_DIR={source_copy_dir}"
set "ROOT_TEMP_DIR={temp_extract_dir}"
set "TARGET_EXE={new_exe_name}"
robocopy "%TEMP_DIR%" "%APP_DIR%" /E /R:3 /W:1 /XF config.json config.json.bak /NFL /NDL /NJH /NJS >nul 2>&1
if errorlevel 8 (
    powershell -NoProfile -Command "Start-Process robocopy -ArgumentList '\"%TEMP_DIR%\" \"%APP_DIR%\" /E /R:3 /W:1 /XF config.json config.json.bak /NFL /NDL /NJH /NJS' -Verb RunAs -Wait" >nul 2>&1
)
cd /d "%APP_DIR%"
{autorun_cmd}
start "" "%APP_DIR%\\{new_exe_name}"
ping 127.0.0.1 -n 2 >nul
rmdir /s /q "%ROOT_TEMP_DIR%" >nul 2>&1
del "%~f0" >nul 2>&1
exit
"""



    try:



        with open(temp_updater_bat, "w", encoding="utf-8") as f:



            f.write(bat_content)







        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_NO_WINDOW = 0x08000000
        subprocess.Popen(["cmd.exe", "/c", temp_updater_bat], creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW)







        def _exit_later():



            time.sleep(1.0)



            os._exit(0)



        threading.Thread(target=_exit_later, daemon=True).start()







        return {"success": True, "restarting": True, "targetExe": new_exe_name}



    except Exception as err:



        logger_manager.log_error(f"[ZipUpdate] Eksekusi updater gagal: {err}")



        msg = f"Failed to execute update: {err}" if cur_l == "en" else f"Gagal menjalankan updater: {err}"



        dialog_helper.prompt_alert("Update Error" if cur_l == "en" else "Kesalahan Pembaruan", msg)



        return {"success": False, "error": str(err)}







_latest_github_update_cache = None
_last_update_balloon_time = 0.0

def _trigger_windows_balloon(title: str, msg: str) -> None:
    """Memicu notifikasi balon native Windows di system tray secara non-blocking."""
    try:
        import mini_tray_manager
        mini_tray_manager.show_balloon(title, msg)
        return
    except Exception:
        pass
    if sys.platform != "win32":
        return
    try:
        import base64
        ps_script = """
Add-Type -AssemblyName System.Windows.Forms
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Icon = [System.Drawing.SystemIcons]::Information
$notify.BalloonTipIcon = "Info"
$notify.BalloonTipTitle = $env:MYSERVER_BALLOON_TITLE
$notify.BalloonTipText = $env:MYSERVER_BALLOON_MSG
$notify.Visible = $true
$notify.ShowBalloonTip(4000)
Start-Sleep -Seconds 1
$notify.Dispose()
"""
        encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        ps_env = os.environ.copy()
        ps_env["MYSERVER_BALLOON_TITLE"] = str(title or "")
        ps_env["MYSERVER_BALLOON_MSG"] = str(msg or "")
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
            env=ps_env,
            creationflags=0x08000000
        )
    except Exception as e:
        logger_manager.log_debug(f"[TrayBalloon] Gagal memicu notifikasi balon: {e}")


def _is_beta_runtime_build() -> bool:
    """True when this running Desktop binary was built from the Beta channel."""
    return "beta" in str(CORE_VERSION or "").lower() or "beta" in str(APP_FULL_VERSION or "").lower()


_github_update_cache_ts = 0.0
_GITHUB_UPDATE_CACHE_TTL_SEC = 900.0


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _parse_desktop_ver(v_str: str) -> tuple:
    parts = re.findall(r"\d+", str(v_str or ""))
    return tuple(map(int, parts)) if parts else (0, 0, 0)


def _format_desktop_update_result(
    tag: str,
    channel: str,
    repo_slug: str,
    download_url: str = "",
    html_url: str = "",
    name: str = "",
    body: str = "",
    source: str = "manifest",
) -> dict:
    clean_tag = str(tag or "").lstrip("v").strip()
    remote_ver = _parse_desktop_ver(clean_tag)
    curr_ver = _parse_desktop_ver(APP_VERSION_NUMBER)
    if remote_ver > curr_ver:
        return {
            "upToDate": False,
            "version": clean_tag,
            "currentVersion": APP_VERSION_NUMBER,
            "channel": channel,
            "repoSlug": repo_slug,
            "htmlUrl": html_url or f"https://github.com/{repo_slug}/releases/tag/v{clean_tag}",
            "downloadUrl": download_url or html_url or f"https://github.com/{repo_slug}/releases/tag/v{clean_tag}",
            "name": name or f"MyServer v{clean_tag}",
            "body": body or "",
            "source": source,
        }
    return {
        "upToDate": True,
        "version": APP_VERSION_NUMBER,
        "currentVersion": APP_VERSION_NUMBER,
        "channel": channel,
        "repoSlug": repo_slug,
        "source": source,
        "message": "Aplikasi sudah menggunakan versi terbaru.",
    }


def _fetch_desktop_manifest(repo_slug: str, headers: dict):
    """Priority 1: CDN-backed desktop_manifest.json (zero api.github.com quota)."""
    manifest_url = f"https://github.com/{repo_slug}/releases/latest/download/desktop_manifest.json"
    req = urllib.request.Request(manifest_url, headers={"User-Agent": headers["User-Agent"], "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict):
            return None
        tag = str(data.get("version") or data.get("tag") or "").lstrip("v").strip()
        if not tag:
            return None
        return {
            "tag": tag,
            "download_url": str(data.get("setup_url") or data.get("zip_url") or data.get("html_url") or ""),
            "html_url": str(data.get("html_url") or f"https://github.com/{repo_slug}/releases/tag/v{tag}"),
            "name": str(data.get("name") or f"MyServer v{tag}"),
            "body": str(data.get("body") or ""),
            "source": "manifest",
        }


def _fetch_latest_release_via_redirect(repo_slug: str, headers: dict):
    """Priority 2: Follow GitHub HTML /releases/latest 302 Location (zero api.github.com quota)."""
    latest_url = f"https://github.com/{repo_slug}/releases/latest"
    opener = urllib.request.build_opener(_NoRedirectHandler())
    req = urllib.request.Request(latest_url, headers={"User-Agent": headers["User-Agent"]}, method="HEAD")
    loc = ""
    try:
        with opener.open(req, timeout=6) as resp:
            loc = resp.headers.get("Location", "") or resp.geturl()
    except urllib.error.HTTPError as he:
        if he.code in (301, 302, 303, 307, 308):
            loc = he.headers.get("Location", "")
        else:
            raise
    if "/releases/tag/" not in str(loc):
        return None
    raw_tag = loc.split("/releases/tag/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip()
    clean_tag = raw_tag.lstrip("v").strip()
    if not clean_tag or not re.search(r"\d", clean_tag):
        return None
    setup_guess = f"https://github.com/{repo_slug}/releases/download/{raw_tag}/MyServer-Setup.exe"
    return {
        "tag": clean_tag,
        "download_url": setup_guess,
        "html_url": f"https://github.com/{repo_slug}/releases/tag/{raw_tag}",
        "name": f"MyServer v{clean_tag}",
        "body": "",
        "source": "redirect",
    }


def check_github_update_core(force: bool = False) -> dict:
    """Rate-limit-safe updater: desktop_manifest.json -> /releases/latest redirect -> api.github.com fallback."""
    global _latest_github_update_cache, _github_update_cache_ts
    cfg = config_manager.load_or_create_config()
    beta_repo = getattr(config_manager, "DEFAULT_DESKTOP_BETA_REPO", "Gibranibang/My-Server-beta")
    stable_repo = getattr(config_manager, "DEFAULT_DESKTOP_STABLE_REPO", "Gibranibang/My-Server-Stable")
    use_beta = bool(cfg.get("use_beta_updates", _is_beta_runtime_build()))
    channel = "beta" if use_beta else "stable"
    repo_slug, _ = _resolve_desktop_update_repo_slug(cfg)
    if not repo_slug:
        repo_slug = beta_repo if use_beta else stable_repo

    now_ts = time.time()
    if (
        not force
        and isinstance(_latest_github_update_cache, dict)
        and _latest_github_update_cache.get("repoSlug") == repo_slug
        and not _latest_github_update_cache.get("checkFailed")
        and (now_ts - _github_update_cache_ts) < _GITHUB_UPDATE_CACHE_TTL_SEC
    ):
        return _latest_github_update_cache

    headers = {
        "User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}",
        "Accept": "application/vnd.github.v3+json"
    }
    candidate_repos = [(repo_slug, channel)]
    if not use_beta and _is_beta_runtime_build() and repo_slug.lower() == stable_repo.lower():
        candidate_repos.append((beta_repo, "beta"))

    errors = []

    for slug, ch in candidate_repos:
        # 1) CDN desktop_manifest.json (zero API quota)
        try:
            mf = _fetch_desktop_manifest(slug, headers)
            if mf:
                res = _format_desktop_update_result(
                    mf["tag"], ch, slug, mf["download_url"], mf["html_url"], mf["name"], mf["body"], mf["source"]
                )
                _latest_github_update_cache = res
                _github_update_cache_ts = now_ts
                return res
        except Exception as ex_mf:
            errors.append(f"manifest:{ex_mf}")

        # 2) /releases/latest 302 Location redirect (zero API quota)
        try:
            rd = _fetch_latest_release_via_redirect(slug, headers)
            if rd:
                res = _format_desktop_update_result(
                    rd["tag"], ch, slug, rd["download_url"], rd["html_url"], rd["name"], rd["body"], rd["source"]
                )
                _latest_github_update_cache = res
                _github_update_cache_ts = now_ts
                return res
        except Exception as ex_rd:
            errors.append(f"redirect:{ex_rd}")

        # 3) Legacy api.github.com fallback
        try:
            url = f"https://api.github.com/repos/{slug}/releases/latest"
            rel_data = None
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=6) as resp:
                    rel_data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as he:
                if he.code == 404 and ch == "beta":
                    fallback_url = f"https://api.github.com/repos/{slug}/releases?per_page=1"
                    req_fb = urllib.request.Request(fallback_url, headers=headers)
                    with urllib.request.urlopen(req_fb, timeout=6) as resp_fb:
                        rel_list = json.loads(resp_fb.read().decode("utf-8"))
                        if isinstance(rel_list, list) and rel_list:
                            rel_data = rel_list[0]
                        else:
                            raise
                else:
                    raise

            tag = (rel_data or {}).get("tag_name", "").lstrip("v").strip()
            download_url = (rel_data or {}).get("html_url", "")
            setup_asset = None
            for asset in (rel_data or {}).get("assets", []):
                aname = asset.get("name", "").lower()
                if "setup" in aname and aname.endswith(".exe"):
                    setup_asset = asset.get("browser_download_url")
                    break
                elif aname.endswith(".exe") and not setup_asset:
                    setup_asset = asset.get("browser_download_url")
                elif aname.startswith("myserver") and aname.endswith(".zip") and not setup_asset:
                    setup_asset = asset.get("browser_download_url")
            if setup_asset:
                download_url = setup_asset
            res = _format_desktop_update_result(
                tag,
                ch,
                slug,
                download_url,
                (rel_data or {}).get("html_url", ""),
                (rel_data or {}).get("name", f"MyServer v{tag}"),
                (rel_data or {}).get("body", ""),
                "api",
            )
            _latest_github_update_cache = res
            _github_update_cache_ts = now_ts
            return res
        except urllib.error.HTTPError as he:
            if he.code == 404:
                errors.append(f"api:404:{slug}")
            else:
                errors.append(f"api:HTTP {he.code} {he.reason}")
        except Exception as ex_api:
            errors.append(f"api:{ex_api}")

    warn_msg = "; ".join(errors[-2:]) if errors else "Gagal menghubungi GitHub."
    return {
        "upToDate": True,
        "checkFailed": True,
        "version": APP_VERSION_NUMBER,
        "currentVersion": APP_VERSION_NUMBER,
        "channel": channel,
        "repoSlug": repo_slug,
        "warning": f"Gagal memeriksa pembaruan ({warn_msg})",
    }


def auto_update_checker_loop():
    """Worker background periodik: memeriksa update GitHub setiap 30 menit (1800 detik)."""
    global _last_update_balloon_time
    time.sleep(15)  # Tunggu 15 detik setelah boot
    while True:
        try:
            cfg = config_manager.load_or_create_config()
            auto_check = cfg.get("auto_check_update", True)
            if auto_check:
                info = check_github_update_core()
                if info and not info.get("upToDate"):
                    now = time.time()
                    if now - _last_update_balloon_time > 1800:  # 1 notifikasi per siklus 30 menit jika update belum dipasang
                        _last_update_balloon_time = now
                        logger_manager.log_info(f"[AutoUpdateLoop] Update terdeteksi (v{info.get('version')}), memicu notifikasi Windows tray...")
                        _trigger_windows_balloon(
                            "Pembaruan Tersedia",
                            f"MyServer v{info.get('version')} telah dirilis di GitHub."
                        )
        except Exception as e:
            logger_manager.log_debug(f"[AutoUpdateLoop] Kesalahan: {e}")
        time.sleep(1800)


def auto_start_easytier_worker():
    """Memulai koneksi EasyTier di background saat startup jika dikonfigurasi aktif."""
    time.sleep(4)
    try:
        if easytier_manager:
            cfg = config_manager.load_or_create_config()
            et_cfg = cfg.get("easytier", {})
            if et_cfg.get("enabled"):
                rid = et_cfg.get("remote_id")
                net_name = et_cfg.get("network_name")
                net_secret = et_cfg.get("network_secret")
                ipv4 = et_cfg.get("ipv4")
                peers = et_cfg.get("peers") or []
                if rid or (net_name and net_secret):
                    logger_manager.log_info(f"[EasyTier] Memulai koneksi otomatis startup: {rid or net_name}")
                    mgr = easytier_manager.get_easytier_manager()
                    mgr.start_easytier(
                        remote_id=rid,
                        network_name=net_name,
                        network_secret=net_secret,
                        ipv4=ipv4,
                        peers=peers
                    )
                    try:
                        smb_mount_manager.invalidate_smb_host_cache()
                    except Exception:
                        pass
                    try:
                        with _backend_url_cache_lock:
                            _backend_url_cache.clear()
                    except Exception:
                        pass
                    clear_smb_mount_failure_cooldown()
    except Exception as e:
        logger_manager.log_debug(f"[EasyTierAutoStart] Error: {e}")


_UPDATE_JOB_LOCK = threading.Lock()
_update_job_cancel = None
_update_job_state = {
    "jobId": "",
    "state": "idle",
    "version": "",
    "downloadedBytes": 0,
    "totalBytes": 0,
    "percent": 0.0,
    "speedBps": 0,
    "etaSeconds": None,
    "message": "",
    "error": "",
    "installerLaunched": False,
}


def _snapshot_update_job_state() -> Dict[str, Any]:
    with _UPDATE_JOB_LOCK:
        return dict(_update_job_state)


def _resolve_and_validate_update_target(raw_download_url: str = "") -> Tuple[Optional[str], str, Optional[str], int]:
    """Resolve and strictly validate official GitHub update asset URL; returns (url, repo_slug, err_msg, status_code)."""
    download_url = str(raw_download_url or "").strip()
    cfg = config_manager.load_or_create_config()
    repo_slug, _ = _resolve_desktop_update_repo_slug(cfg)
    if not repo_slug:
        use_beta_fb = bool(cfg.get("use_beta_updates", _is_beta_runtime_build())) or _is_beta_runtime_build()
        repo_slug = (
            getattr(config_manager, "DEFAULT_DESKTOP_BETA_REPO", "Gibranibang/My-Server-beta")
            if use_beta_fb
            else getattr(config_manager, "DEFAULT_DESKTOP_STABLE_REPO", "Gibranibang/My-Server-Stable")
        )
    if not download_url:
        rel_url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
        try:
            req = urllib.request.Request(
                rel_url,
                headers={"User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}", "Accept": "application/vnd.github.v3+json"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                r_data = json.loads(resp.read().decode())
                for asset in r_data.get("assets", []):
                    aname = asset.get("name", "").lower()
                    if aname.endswith("-setup.exe") or aname.endswith(".exe"):
                        download_url = asset.get("browser_download_url", "")
                        break
                    if not download_url and aname.endswith(".zip"):
                        download_url = asset.get("browser_download_url", "")
        except Exception as ex:
            logger_manager.log_error(f"[Updater] Gagal memperoleh URL rilis: {ex}")
    if not download_url:
        return None, repo_slug, "URL berkas rilis pembaruan tidak ditemukan.", 200
    try:
        validated = validate_official_update_download_url(
            download_url, allowed_repo=repo_slug, is_redirect=False
        )
        return validated, repo_slug, None, 200
    except ValueError as val_err:
        return None, repo_slug, str(val_err), 400


def _launch_downloaded_update_installer(temp_file: str, is_zip: bool) -> Dict[str, Any]:
    if is_zip:
        return apply_zip_update(temp_file)
    try:
        easytier_manager.get_easytier_manager().stop()
    except Exception as _et_err:
        logger_manager.log_error(f"[Updater] Gagal menghentikan EasyTier sebelum installer: {_et_err}")
    try:
        subprocess.run(
            ["taskkill.exe", "/F", "/IM", "easytier-core.exe", "/IM", "easytier-cli.exe"],
            capture_output=True,
            timeout=5,
        )
    except Exception:
        pass
    time.sleep(1.5)
    try:
        os.startfile(temp_file)
    except Exception:
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        subprocess.Popen(
            [temp_file],
            cwd=os.path.dirname(temp_file),
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        )
    return {
        "success": True,
        "installerLaunched": True,
        "message": "Installer pembaruan berhasil diluncurkan. Ikuti petunjuk instalasi untuk menyelesaikan pembaruan.",
    }


def _start_async_update_download(download_url: str, repo_slug: str, version: str = "") -> Dict[str, Any]:
    global _update_job_cancel
    with _UPDATE_JOB_LOCK:
        active_states = ("resolving", "downloading", "verifying", "launching")
        if _update_job_state["state"] in active_states and _update_job_cancel is not None and not _update_job_cancel.is_set():
            snap = dict(_update_job_state)
            snap["success"] = True
            snap["alreadyRunning"] = True
            return snap
        cancel_ev = threading.Event()
        _update_job_cancel = cancel_ev
        job_id = f"upd_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
        _update_job_state.update({
            "jobId": job_id,
            "state": "resolving",
            "version": str(version or ""),
            "downloadedBytes": 0,
            "totalBytes": 0,
            "percent": 0.0,
            "speedBps": 0,
            "etaSeconds": None,
            "message": "Menyiapkan koneksi ke server rilis GitHub...",
            "error": "",
            "installerLaunched": False,
        })

    is_zip = urllib.parse.urlsplit(download_url).path.lower().endswith(".zip")
    suffix = ".zip" if is_zip else ".exe"
    temp_file = os.path.join(
        os.environ.get("TEMP", os.path.expanduser("~")),
        f"MyServer_Update_{int(time.time())}{suffix}",
    )

    def _run():
        last_ui_ts = [0.0]

        def _on_progress(done_b: int, total_b: int, speed_bps: float, force: bool):
            now_m = time.monotonic()
            if not force and (now_m - last_ui_ts[0]) < 0.25:
                return
            last_ui_ts[0] = now_m
            pct = round((done_b / total_b) * 100.0, 1) if total_b > 0 else 0.0
            eta = int(max(0.0, (total_b - done_b) / speed_bps)) if total_b > 0 and speed_bps > 1024 else None
            with _UPDATE_JOB_LOCK:
                if _update_job_state.get("jobId") != job_id:
                    return
                _update_job_state.update({
                    "state": "downloading",
                    "downloadedBytes": int(done_b),
                    "totalBytes": int(total_b),
                    "percent": min(99.5 if done_b < total_b else 100.0, pct),
                    "speedBps": int(max(0.0, speed_bps)),
                    "etaSeconds": eta,
                    "message": "Mengunduh pembaruan...",
                })

        try:
            logger_manager.log_info(f"[UpdaterAsync:{job_id}] Mengunduh pembaruan dari: {download_url} -> {temp_file}")
            _download_update_resilient(
                download_url,
                temp_file,
                allowed_repo=repo_slug,
                headers={"User-Agent": f"MyServer-Updater/{APP_VERSION_NUMBER}"},
                socket_timeout=30.0,
                idle_timeout=75.0,
                total_timeout=900.0,
                max_bytes=512 * 1024 * 1024,
                url_validator=lambda u, is_redirect=False: validate_official_update_download_url(
                    u, allowed_repo=repo_slug, is_redirect=is_redirect
                ),
                progress_cb=_on_progress,
                cancel_event=cancel_ev,
            )
            with _UPDATE_JOB_LOCK:
                if _update_job_state.get("jobId") == job_id:
                    _update_job_state.update({
                        "state": "launching",
                        "percent": 100.0,
                        "message": "Memverifikasi & meluncurkan installer...",
                    })
            res = _launch_downloaded_update_installer(temp_file, is_zip=is_zip)
            with _UPDATE_JOB_LOCK:
                if _update_job_state.get("jobId") == job_id:
                    if res.get("success"):
                        _update_job_state.update({
                            "state": "done",
                            "percent": 100.0,
                            "installerLaunched": bool(res.get("installerLaunched", True)),
                            "message": res.get("message") or "Installer pembaruan berhasil diluncurkan.",
                        })
                    else:
                        _update_job_state.update({
                            "state": "error",
                            "error": res.get("error") or "Gagal meluncurkan pembaruan.",
                        })
        except Exception as exc:
            is_cancelled = cancel_ev.is_set()
            logger_manager.log_error(f"[UpdaterAsync:{job_id}] {'Dibatalkan' if is_cancelled else 'Gagal'}: {exc}")
            with _UPDATE_JOB_LOCK:
                if _update_job_state.get("jobId") == job_id:
                    _update_job_state.update({
                        "state": "cancelled" if is_cancelled else "error",
                        "error": "" if is_cancelled else f"Gagal mengunduh pembaruan: {exc}",
                        "message": "Unduhan dibatalkan." if is_cancelled else "",
                    })

    threading.Thread(target=_run, name=f"MyServerUpdater-{job_id}", daemon=True).start()
    snap = _snapshot_update_job_state()
    snap["success"] = True
    return snap


class CoreApiHandler(BaseHTTPRequestHandler):







    """Handler HTTP JSON API ringan dengan dukungan penuh CORS untuk WebView Tauri."""















    def _set_cors_headers(self):
        origin = (self.headers or {}).get("Origin") if hasattr(self, "headers") else None
        allowed_origin = _resolve_allowed_cors_origin(origin)
        if allowed_origin:
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, X-MyServer-Core-Token, X-Requested-With",
        )

    def _is_core_request_authorized(self) -> bool:
        hdrs = getattr(self, "headers", None) or {}
        tok = str(hdrs.get("X-MyServer-Core-Token") or "").strip()
        if not tok:
            auth_hdr = str(hdrs.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                tok = auth_hdr[7:].strip()
        expected = str(_CORE_AUTH_TOKEN or "")
        if not tok or not expected:
            return False
        return hmac.compare_digest(tok, expected)

    def do_OPTIONS(self):
        hdrs = getattr(self, "headers", None) or {}
        raw_origin = str(hdrs.get("Origin") or "").strip()
        if raw_origin and not _resolve_allowed_cors_origin(raw_origin):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        self.send_response(204)
        self._set_cors_headers()
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()















    def _send_json(self, data, status=200):



        try:



            body = json.dumps(data).encode("utf-8")



            self.send_response(status)



            self.send_header("Content-Type", "application/json; charset=utf-8")



            self.send_header("Content-Length", str(len(body)))



            self.send_header("Connection", "close")



            self._set_cors_headers()



            self.end_headers()



            self.wfile.write(body)



            self.wfile.flush()



        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, OSError):



            pass







    def do_GET(self):







        path = urllib.parse.urlparse(self.path).path







        if path == "/api/ping":







            self._send_json({"status": "ok", "app": "MyServer-Core", "version": CORE_VERSION})
            return

        if not self._is_core_request_authorized():
            self._send_json({"success": False, "error": "Unauthorized: invalid or missing Core API token"}, 401)
            return

        if path == "/api/get_log_directory":
            self._send_json(logger_manager.get_log_status() if hasattr(logger_manager, "get_log_status") else {"logDirectory": "", "defaultDirectory": "", "isCustom": False})
            return

        if path == "/api/backend/profiles":
            self._send_json(_build_backend_profiles_snapshot())
            return

        if path == "/api/backend/pending_intents":
            self._send_json({"success": True, "intents": drain_backend_window_intents()})
            return

        if path in ("/api/state", "/api/get_state"):







            with _state_lock:







                state_snap = dict(_cached_state)

            self._send_json(state_snap)







        elif path == "/api/list_drives":







            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)



            force_flag = query.get("force", ["0"])[0].lower() in ("1", "true")



            self._send_json(get_live_drives_list(force=force_flag))







        elif path == "/api/probe_url":







            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)







            target_url = query.get("url", [""])[0]







            self._send_json(probe_url_endpoint(target_url))







        elif path == "/api/get_activity_log":







            log_summary = logger_manager.get_recent_log_summary(50)







            lines = [l.rstrip() for l in log_summary.splitlines() if l.strip()]







            self._send_json({"lines": lines})







        elif path == "/api/list_web_apps":







            self._send_json(get_web_apps_list())







        elif path == "/api/get_server_details":







            self._send_json(get_server_details_data())

        elif path in ("/api/server/backend_status", "/api/server_backend_status"):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            req_srv_id = (query.get("serverId", [""])[0] or query.get("server_id", [""])[0]).strip() or None
            self._send_json(_get_backend_health_info(force=True, target_server_id=req_srv_id, allow_remote=False))

        elif path in ("/api/smb/source", "/api/smb_source"):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            req_srv_id = (query.get("serverId", [""])[0] or query.get("server_id", [""])[0]).strip() or None
            get_body = {"action": "get"}
            if req_srv_id:
                get_body["serverId"] = req_srv_id
            status_code, res = _handle_smb_source_request(get_body)
            self._send_json(res, status=status_code)







        elif path in ("/api/easytier/status", "/api/easytier_status"):
            if easytier_manager:
                mgr = easytier_manager.get_easytier_manager()
                status = mgr.get_status_overview()
                self._send_json({"success": True, "data": status, **status})
            else:
                self._send_json({"success": False, "running": False, "error": "easytier_manager not available", "data": {"running": False}})
        elif path in ("/api/vms", "/api/vms/load"):
            cfg = config_manager.load_or_create_config()
            now_ts = time.time()
            with _deleted_vms_tombstone_lock:
                local_vms = [
                    v for v in (cfg.get("vms", []) or [])
                    if isinstance(v, dict) and _deleted_vms_tombstone.get(v.get("id"), 0) <= now_ts
                ]
            for vm in local_vms:
                if not vm.get("scope"):
                    vm["scope"] = "local"
                _apply_recent_vm_mutation(vm)

            server_vms, server_online = _fetch_server_vms_from_backend(cfg, now_ts)

            seen_ids = set()
            combined = []
            for vm in server_vms:
                seen_ids.add(vm.get("id"))
                combined.append(vm)
            for vm in local_vms:
                if not isinstance(vm, dict):
                    continue
                vid = vm.get("id")
                vscope = vm.get("scope") or ("server" if vm.get("serverId") or vm.get("serverName") else "local")
                if vid not in seen_ids:
                    if vscope != "server" or not server_online:
                        seen_ids.add(vid)
                        combined.append(vm)

            if combined != cfg.get("vms"):
                cfg["vms"] = combined
                config_manager.save_config(cfg)

            self._send_json({"status": "ok", "vms": combined})
        elif path == "/api/instabox/vms":
            if instabox_manager:
                vms = instabox_manager.InstaBoxManager.list_vms()
                self._send_json({"status": "ok", "vms": vms})
            else:
                self._send_json({"status": "error", "message": "instabox_manager not available"}, status=500)
        elif path == "/api/instabox/status":
            vm_id = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id", [""])[0]
            if instabox_manager and vm_id:
                res = instabox_manager.InstaBoxManager.sync_vm_status(vm_id)
                self._send_json(res)
            elif instabox_manager:
                vms = instabox_manager.InstaBoxManager.list_vms()
                self._send_json({"status": "ok", "vms": vms})
            else:
                self._send_json({"status": "error", "message": "instabox_manager not available"}, status=500)
        elif path in ("/api/remote/status", "/api/remote_status"):
            et_status = easytier_manager.get_easytier_manager().get_status_overview() if easytier_manager else {"running": False}
            zt_client = zerotier_manager.ZeroTierClient() if "zerotier_manager" in globals() else None
            zt_node = zt_client.get_node_status() if zt_client else {"online": False}
            zt_nets = zt_client.get_joined_networks() if (zt_client and zt_node.get("online")) else []
            active_engine = "none"
            if et_status.get("running"):
                active_engine = "easytier"
            elif zt_node.get("online") and len(zt_nets) > 0:
                active_engine = "zerotier"
            self._send_json({
                "activeEngine": active_engine,
                "easytier": et_status,
                "zerotier": {
                    "running": zt_node.get("online", False),
                    "nodeId": zt_node.get("address", ""),
                    "version": zt_node.get("version", ""),
                    "networks": zt_nets
                }
            })
        elif path == "/api/transfer/status":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            job_id = (query.get("job_id", [""])[0] or query.get("jobId", [""])[0]).strip() or None
            status_code, res = _handle_transfer_status({"job_id": job_id} if job_id else {})
            self._send_json(res, status=status_code)
        elif path == "/api/transfer/clipboard/get":
            status_code, res = _handle_transfer_clipboard_get()
            self._send_json(res, status=status_code)
        elif path == "/api/cross_open/pending":
            status_code, res = _handle_cross_open_pending()
            self._send_json(res, status=status_code)
        elif path in ("/api/load_settings", "/api/get_settings"):
            self._send_json(_build_load_settings_payload())
        else:
            self._send_json({"error": "Not Found"}, status=404)















    def do_POST(self):



        global _active_local_st_client, _active_local_st_key, _active_srv_st_client, _active_srv_st_key, _cached_live_drives







        path = urllib.parse.urlparse(self.path).path

        if not self._is_core_request_authorized():
            self._send_json({"success": False, "error": "Unauthorized: invalid or missing Core API token"}, 401)
            return







        raw_cl = self.headers.get("Content-Length", "0")
        try:
            content_length = int(str(raw_cl).strip() or "0")
        except (TypeError, ValueError):
            self._send_json({"success": False, "error": "Invalid Content-Length header"}, 400)
            return
        if content_length < 0 or content_length > 16 * 1024 * 1024:
            self._send_json(
                {"success": False, "error": "Content-Length out of allowed range (max 16 MB)"},
                413 if content_length > 16 * 1024 * 1024 else 400,
            )
            return







        body = {}







        if content_length > 0:







            try:







                body = json.loads(self.rfile.read(content_length).decode("utf-8"))







            except Exception:







                pass















        # ----------------------------------------------------------------------







        # SESI 1: Navigasi, Dashboard, Daya & WoL







        # ----------------------------------------------------------------------







        if path in ("/api/get_state", "/api/state"):







            with _state_lock:







                state_snap = dict(_cached_state)

            self._send_json(state_snap)







            return















        if path == "/api/probe_url":







            target_url = (body.get("url") or body.get("arg") or "").strip()







            self._send_json(probe_url_endpoint(target_url))







            return















        if path == "/api/get_activity_log":







            log_summary = logger_manager.get_recent_log_summary(50)







            lines = [l.rstrip() for l in log_summary.splitlines() if l.strip()]







            self._send_json({"lines": lines})







            return















        if path == "/api/open_log_file":







            ok = logger_manager.open_log_in_editor()







            self._send_json({"success": ok})







            return















        if path == "/api/open_log_folder":







            ok = logger_manager.open_log_folder_in_explorer()







            self._send_json({"success": ok})







            return















        if path in ("/api/open_dashboard", "/api/open_url", "/api/open_app_window"):
            srv = None
            cfg = config_manager.load_or_create_config()
            srv = config_manager.get_active_server(cfg)
            target_url = (body.get("url") or body.get("arg") or "").strip()
            win_title = (body.get("title") or "").strip()
            if not target_url or target_url == "server" or "127.0.0.1" in target_url:
                dash_target = str(cfg.get("dashboard_click_target", "backend")).lower().strip()
                if dash_target == "backend":
                    backend_u = _get_active_server_backend_url(cfg, target_server_id=(srv.get("id") if srv else None))
                    if backend_u:
                        target_url = backend_u.rstrip("/") + "/"
                        if _is_tauri_hosted() and path == "/api/open_dashboard":
                            enqueue_backend_window_intent({"action": "focus"})
                            self._send_json({
                                "success": True,
                                "message": "Opening native Backend window",
                                "url": target_url,
                                "title": win_title or (f"{srv.get('name', 'MyServer')} Backend Dashboard" if srv else "MyServer Backend"),
                                "target": "backend",
                                "native_tauri": True,
                            })
                            return
                        if not win_title and srv:
                            win_title = f"{srv.get('name', 'MyServer')} Backend Dashboard"
                if not target_url or target_url == "server" or "127.0.0.1" in target_url:
                    target_url, _ = get_active_resolved_route(cfg)
                    if not win_title and srv:
                        win_title = f"{srv.get('name', 'MyServer')} Dashboard"
            elif not win_title:
                win_title = "MyServer Web App"
            if target_url:
                srv_id = srv.get("id") if srv else None
                success, msg = spawn_app_window(target_url, win_title, server_id=srv_id)
                self._send_json({"success": success, "message": msg, "url": target_url, "title": win_title})







            else:







                self._send_json({"success": False, "message": "URL tidak valid"})







            return















        if path in ("/api/open_external_browser",):







            target_url = (body.get("url") or body.get("arg") or "").strip()







            if not target_url or target_url == "server" or "127.0.0.1" in target_url:







                cfg = config_manager.load_or_create_config()







                srv = config_manager.get_active_server(cfg)







                target_url, _ = get_active_resolved_route(cfg)







            if target_url:
                if not _is_safe_http_url(target_url):
                    self._send_json({"success": False, "message": "URL tidak diizinkan (hanya http:// atau https://)", "error": "URL tidak diizinkan (hanya http:// atau https://)"}, 400)
                    return

                try:







                    if sys.platform == "win32":







                        os.startfile(target_url)







                    else:







                        webbrowser.open(target_url)







                    logger_manager.log_info(f"[CoreService] Membuka URL di browser luar: {target_url}")







                    self._send_json({"success": True, "url": target_url})







                except Exception as e:







                    logger_manager.log_error(f"[CoreService] Gagal membuka browser luar: {e}")







                    self._send_json({"success": False, "message": str(e)})







            else:







                self._send_json({"success": False, "message": "URL tidak valid"})







            return















        if path == "/api/power_action":







            self._send_json({"success": True, "action": "power_menu"})







            return















        if path == "/api/reboot":







            def _do_reboot():







                try:







                    cfg = config_manager.load_or_create_config()







                    srv = config_manager.get_active_server(cfg)







                    if not srv:







                        return False, "Server tidak ditemukan"







                    act_p = srv.get("active_profile", "Admin")







                    creds = config_manager.get_server_credentials(srv, act_p)







                    active_u, _ = get_active_resolved_route(cfg)







                    parsed = urllib.parse.urlparse(active_u)







                    client = zima_metrics_manager.ZimaMetricsClient(







                        host=parsed.hostname or "127.0.0.1",







                        port=str(parsed.port) if parsed.port else ("443" if parsed.scheme.lower() == "https" else "80"),







                        use_https=(parsed.scheme.lower() == "https"),







                        username=creds.get("username", ""),







                        password=creds.get("password", ""),







                        server_connections=srv.get("connections", []),







                        server_name=srv.get("name", ""),



                        zerotier_ip=get_active_remote_ip(srv),







                    )







                    client.authenticate()



                    try:



                        _unmount_myserver_smb_drives(reason="server_power_action", include_easytier_subnet=True)



                    except Exception:



                        pass



                    return client.system_control("restart")







                except Exception as e:







                    logger_manager.log_error(f"[CoreService] Gagal reboot server: {e}")







                    return False, str(e)







            ok, msg = _do_reboot()



            if ok:



                global _active_metrics_client, _active_metrics_client_key



                with _active_metrics_client_lock:
                    _active_metrics_client = None
                    _active_metrics_client_key = None



                with _state_lock:



                    _cached_state["is_online"] = False



                    _cached_state["ping_str"] = "--"



                    _cached_state["cpu_percent"] = 0



                    _cached_state["ram_percent"] = 0







            self._send_json({"success": ok, "message": msg})







            return















        if path == "/api/shutdown":







            def _do_shutdown():







                try:







                    cfg = config_manager.load_or_create_config()







                    srv = config_manager.get_active_server(cfg)







                    if not srv:







                        return False, "Server tidak ditemukan"







                    act_p = srv.get("active_profile", "Admin")







                    creds = config_manager.get_server_credentials(srv, act_p)







                    active_u, _ = get_active_resolved_route(cfg)







                    parsed = urllib.parse.urlparse(active_u)







                    client = zima_metrics_manager.ZimaMetricsClient(







                        host=parsed.hostname or "127.0.0.1",







                        port=str(parsed.port) if parsed.port else ("443" if parsed.scheme.lower() == "https" else "80"),







                        use_https=(parsed.scheme.lower() == "https"),







                        username=creds.get("username", ""),







                        password=creds.get("password", ""),







                        server_connections=srv.get("connections", []),







                        server_name=srv.get("name", ""),



                        zerotier_ip=get_active_remote_ip(srv),







                    )







                    client.authenticate()



                    try:



                        _unmount_myserver_smb_drives(reason="server_power_action", include_easytier_subnet=True)



                    except Exception:



                        pass



                    return client.system_control("off")







                except Exception as e:







                    logger_manager.log_error(f"[CoreService] Gagal shutdown server: {e}")







                    return False, str(e)







            ok, msg = _do_shutdown()



            if ok:



                with _active_metrics_client_lock:
                    _active_metrics_client = None
                    _active_metrics_client_key = None



                with _state_lock:



                    _cached_state["is_online"] = False



                    _cached_state["ping_str"] = "--"



                    _cached_state["cpu_percent"] = 0



                    _cached_state["ram_percent"] = 0







            self._send_json({"success": ok, "message": msg})







            return















        if path == "/api/wake_on_lan":







            mac = (body.get("mac") or body.get("arg") or "").strip()







            if not mac:







                cfg = config_manager.load_or_create_config()







                srv = config_manager.get_active_server(cfg)







                mac = (srv.get("wake_on_lan", {}).get("mac_address") or "").strip() if srv else ""







            if mac:







                wol_manager.send_magic_packet(mac)







                logger_manager.log_info(f"[CoreService] Mengirim Magic Packet WoL ke: {mac}")







                self._send_json({"success": True, "mac": mac})







            else:







                self._send_json({"success": False, "message": "No MAC provided"})







            return















        if path == "/api/detect_mac":







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            srv_mac = (srv.get("wake_on_lan", {}).get("mac_address") or "").strip().upper() if srv else ""







            active_u, _ = get_active_resolved_route(cfg)







            parsed = urllib.parse.urlparse(active_u)







            host = parsed.hostname or "127.0.0.1"







            detected = (wol_manager.detect_mac_from_arp(host) if hasattr(wol_manager, "detect_mac_from_arp") else "") or ""



            detected = detected.strip().upper()







            if detected:







                if srv:







                    if "wake_on_lan" not in srv or not isinstance(srv.get("wake_on_lan"), dict):







                        srv["wake_on_lan"] = {}







                    srv["wake_on_lan"]["mac_address"] = detected







                    config_manager.save_config(cfg)







                logger_manager.log_info(f"[CoreService] MAC terdeteksi dari ARP ({host}): {detected}")







                self._send_json(detected)







            elif srv_mac:







                self._send_json(srv_mac)







            else:







                self._send_json("")







            return















        if path == "/api/save_mac":







            mac = (body.get("mac") or body.get("arg") or "").strip().upper()







            if mac:







                cfg = config_manager.load_or_create_config()







                srv = config_manager.get_active_server(cfg)







                if srv:







                    if "wake_on_lan" not in srv or not isinstance(srv.get("wake_on_lan"), dict):







                        srv["wake_on_lan"] = {}







                    srv["wake_on_lan"]["mac_address"] = mac







                    config_manager.save_config(cfg)







                    logger_manager.log_info(f"[CoreService] MAC address disimpan: {mac}")







                self._send_json({"success": True, "mac": mac})







            else:







                self._send_json({"success": False, "message": "MAC tidak valid"})







            return















        # ----------------------------------------------------------------------







        # SESI 2: File Management & SMB Mounting







        # ----------------------------------------------------------------------







        if path == "/api/list_drives":







            force_flag = bool(body.get("force", False))



            self._send_json(get_live_drives_list(force=force_flag))







            return















        if path == "/api/set_all_mounted":







            mounted = body.get("mounted") if "mounted" in body else body.get("arg", True)







            if mounted:







                mount_active_server_smb()







            else:







                _unmount_myserver_smb_drives(reason="manual_unmount_all", include_all_servers=True, include_easytier_subnet=True)







            refresh_drives_cache_immediately()







            time.sleep(0.3)







            self._send_json(get_live_drives_list())







            return















        if path == "/api/open_drive":







            letter = (body.get("letter") or body.get("arg") or "").strip()







            if letter:







                clean_letter = letter.strip(":").upper() + ":"







                ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_drive_in_explorer(clean_letter))
                if ok_open:
                    self._send_json({"success": True, "drive": clean_letter})
                else:
                    self._send_json({"success": False, "error": msg_open or f"Gagal membuka {clean_letter} di Explorer", "drive": clean_letter})







            else:







                self._send_json({"success": False, "message": "Drive letter kosong"})







            return















        if path == "/api/open_primary_disk":







            sh_name, d_letter = get_primary_mounted_share()







            if d_letter:
                ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_drive_in_explorer(d_letter))
                if ok_open:
                    self._send_json({"success": True, "drive": d_letter})
                else:
                    self._send_json({"success": False, "error": msg_open or f"Gagal membuka {d_letter} di Explorer", "drive": d_letter})







            else:







                # Coba pasang terlebih dahulu







                mount_active_server_smb()







                time.sleep(0.5)







                sh_name, d_letter = get_primary_mounted_share()







                if d_letter:
                    ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_drive_in_explorer(d_letter))
                    if ok_open:
                        self._send_json({"success": True, "drive": d_letter})
                    else:
                        self._send_json({"success": False, "error": msg_open or f"Gagal membuka {d_letter} di Explorer", "drive": d_letter})







                else:







                    self._send_json({"success": False, "message": "Tidak ada partisi SMB terpasang"})







            return















        if path == "/api/open_unc":







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            active_u, _ = get_active_resolved_route(cfg)







            conns = srv.get("connections", []) if srv else []







            host, is_domain, zt_ip = _resolve_smb_route_params(srv, active_u)







            ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_unc_root_in_explorer(
                host,
                server_connections=conns,
                is_domain_route=is_domain,
                zerotier_ip=zt_ip,
            ))
            if ok_open:
                self._send_json({"success": True, "host": host})
            else:
                self._send_json({"success": False, "error": msg_open or f"Host SMB ({host}:445) tidak merespons", "host": host})







            return



        if path == "/api/open_file_explorer":



            sh_name, d_letter = get_primary_mounted_share()



            if not d_letter:



                mount_active_server_smb()



                time.sleep(0.5)



                sh_name, d_letter = get_primary_mounted_share()



            if d_letter:
                ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_drive_in_explorer(d_letter))
                if ok_open:
                    self._send_json({"success": True, "drive": d_letter})
                else:
                    self._send_json({"success": False, "error": msg_open or f"Gagal membuka {d_letter} di Explorer", "drive": d_letter})
            else:
                cfg = config_manager.load_or_create_config()
                srv = config_manager.get_active_server(cfg)
                active_u, _ = get_active_resolved_route(cfg)
                conns = srv.get("connections", []) if srv else []
                host, is_domain, zt_ip = _resolve_smb_route_params(srv, active_u)
                ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_unc_root_in_explorer(
                    host,
                    server_connections=conns,
                    is_domain_route=is_domain,
                    zerotier_ip=zt_ip,
                ))
                if ok_open:
                    self._send_json({"success": True, "unc": host})
                else:
                    self._send_json({"success": False, "error": msg_open or f"Host SMB ({host}:445) tidak merespons", "unc": host})



            return







        if path == "/api/open_zima_file_manager":



            cfg = config_manager.load_or_create_config()



            srv = config_manager.get_active_server(cfg)



            active_u, _ = get_active_resolved_route(cfg)



            if active_u:



                srv_name = srv.get("name", "MyServer") if srv else "MyServer"



                fm_url = active_u.rstrip("/") + "/modules/icewhale_files/index.html#/"



                spawn_app_window(fm_url, f"{srv_name} File Manager")



                self._send_json({"success": True, "url": fm_url})



            else:



                self._send_json({"success": False, "error": "No active route"}, status=400)



            return







        if path == "/api/open_file_manager":



            cfg = config_manager.load_or_create_config()



            target = str(cfg.get("file_manager_click_target", "explorer")).lower()



            if target == "zimaos":



                srv = config_manager.get_active_server(cfg)



                active_u, _ = get_active_resolved_route(cfg)



                if active_u:



                    srv_name = srv.get("name", "MyServer") if srv else "MyServer"



                    fm_url = active_u.rstrip("/") + "/modules/icewhale_files/index.html#/"



                    spawn_app_window(fm_url, f"{srv_name} File Manager")



                    self._send_json({"success": True, "target": "zimaos", "url": fm_url})



                else:



                    self._send_json({"success": False, "error": "No active route"}, status=400)

            elif target == "backend":

                srv = config_manager.get_active_server(cfg)

                srv_id = srv.get("id") if srv else None

                backend_url = _get_active_server_backend_url(cfg, target_server_id=srv_id)

                if backend_url:

                    clean_burl = backend_url.rstrip("/")

                    h_ok, h_data, _ = _backend_http_request(

                        f"{clean_burl}/health", method="GET", timeout=2.0, retries=0

                    )

                    if not (h_ok and isinstance(h_data, dict) and h_data.get("status") == "ok"):

                        self._send_json(

                            {"success": False, "error": "Backend tidak dapat dijangkau atau belum aktif."},

                            status=503,

                        )

                        return

                    srv_name = srv.get("name", "MyServer") if srv else "MyServer"

                    fm_url = clean_burl + "/"

                    if _is_tauri_hosted():

                        enqueue_backend_window_intent({"action": "focus"})

                        self._send_json({"success": True, "target": "backend", "url": fm_url, "native_tauri": True})

                        return

                    spawn_app_window(fm_url, f"{srv_name} Backend Files")

                    self._send_json({"success": True, "target": "backend", "url": fm_url})

                else:

                    self._send_json(

                        {"success": False, "error": "Backend MyServer tidak ditemukan atau offline."},

                        status=400,

                    )

            else:



                sh_name, d_letter = get_primary_mounted_share()



                if not d_letter:



                    mount_active_server_smb()



                    time.sleep(0.5)



                    sh_name, d_letter = get_primary_mounted_share()



                if d_letter:
                    ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_drive_in_explorer(d_letter))
                    if ok_open:
                        self._send_json({"success": True, "target": "explorer", "drive": d_letter})
                    else:
                        self._send_json({"success": False, "target": "explorer", "error": msg_open or f"Gagal membuka {d_letter} di Explorer", "drive": d_letter})
                else:
                    srv = config_manager.get_active_server(cfg)
                    active_u, _ = get_active_resolved_route(cfg)
                    conns = srv.get("connections", []) if srv else []
                    host, is_domain, zt_ip = _resolve_smb_route_params(srv, active_u)
                    ok_open, msg_open = _unpack_explorer_result(smb_mount_manager.open_unc_root_in_explorer(
                        host,
                        server_connections=conns,
                        is_domain_route=is_domain,
                        zerotier_ip=zt_ip,
                    ))
                    if ok_open:
                        self._send_json({"success": True, "target": "explorer", "unc": host})
                    else:
                        self._send_json({"success": False, "target": "explorer", "error": msg_open or f"Host SMB ({host}:445) tidak merespons", "unc": host})



            return















        if path == "/api/open_peerdrop":







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            active_u, _ = get_active_resolved_route(cfg)







            peer_url = active_u.rstrip("/") + "/modules/icewhale_peerdrop"







            srv_name = srv.get("name", "MyServer") if srv else "MyServer"







            spawn_app_window(peer_url, f"{srv_name} PeerDrop", width=920, height=660)







            self._send_json({"success": True, "url": peer_url})







            return















        # ----------------------------------------------------------------------







        # SESI 3: Docker Web Apps & Custom Bookmarks







        # ----------------------------------------------------------------------







        if path == "/api/list_web_apps":







            self._send_json(get_web_apps_list())







            return















        if path == "/api/add_web_app":







            args = body.get("args") or []
            if len(args) >= 2:
                name = str(args[0]).strip()
                url = str(args[1]).strip()
            else:
                name = (body.get("name") or (args[0] if len(args) > 0 else "") or body.get("arg") or "").strip()
                url = (body.get("url") or (args[1] if len(args) > 1 else "") or "").strip()







            if name and url:







                url = config_manager.format_server_url(url)







                cfg = config_manager.load_or_create_config()







                web_apps = cfg.setdefault("web_apps", [])







                app_id = f"app_{int(time.time() * 1000)}"







                web_apps.append({"id": app_id, "name": name, "url": url})







                config_manager.save_config(cfg)







                logger_manager.log_info(f"[CoreService] Web App '{name}' ({url}) berhasil ditambahkan.")







            self._send_json(get_web_apps_list())







            return















        if path == "/api/delete_web_app":







            app_id = (body.get("appId") or body.get("id") or body.get("arg") or "").strip()







            if app_id:







                cfg = config_manager.load_or_create_config()







                web_apps = cfg.get("web_apps", [])







                cfg["web_apps"] = [a for a in web_apps if a.get("id") != app_id]







                config_manager.save_config(cfg)







                logger_manager.log_info(f"[CoreService] Web App '{app_id}' berhasil dihapus.")







            self._send_json(get_web_apps_list())







            return















        # ----------------------------------------------------------------------







        # SESI 4: Backup, Sync, Settings & Pemeliharaan







        # ----------------------------------------------------------------------







        # ----------------------------------------------------------------------







        # SESI 4: RESTORASI PENUH SYNCTHING & ATOMIC BACKUP







        # ----------------------------------------------------------------------







        if path == "/api/get_syncthing_api_keys":







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg) or {}







            loc_cfg = cfg.get("local_syncthing", {})







            loc_key = get_local_syncthing_api_key(cfg)







            b_app = srv.get("backup_app", {})







            self._send_json({







                "local": {







                    "port": str(loc_cfg.get("port", "8384")),







                    "api_key": loc_key,







                },







                "server": {







                    "server_name": srv.get("name", "Server"),







                    "port": str(b_app.get("lan_port", "8384")),







                    "api_key": _dec_api_secret(b_app.get("api_key", "")),







                    "route_mode": str(b_app.get("route_mode", "auto")),







                    "wan_url": str(b_app.get("wan_url", "")),







                    "lan_ip": str(b_app.get("lan_ip", "")),







                }







            })







            return















        if path == "/api/save_syncthing_api_keys":







            target = (body.get("target") or "both").lower()







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            if target in ("local", "both"):







                loc_cfg = cfg.setdefault("local_syncthing", {})







                if "local_port" in body:







                    loc_cfg["port"] = str(body["local_port"]).strip() or "8384"







                if "local_api_key" in body:







                    loc_cfg["api_key"] = _enc_api_secret(body["local_api_key"])







                



                _active_local_st_client = None







                _active_local_st_key = None







            if target in ("server", "both") and srv:







                b_app = srv.setdefault("backup_app", {})







                if "server_port" in body:







                    b_app["lan_port"] = str(body["server_port"]).strip() or "8384"







                if "server_api_key" in body:







                    b_app["api_key"] = _enc_api_secret(body["server_api_key"])







                



                _active_srv_st_client = None







                _active_srv_st_key = None







            _save_config_with_encrypted_secrets(cfg)







            try:







                config_manager.clear_syncthing_route_cache()







            except Exception:







                pass







            logger_manager.log_info("[Syncthing] Konfigurasi REST API Key berhasil diperbarui.")







            self._send_json({"success": True})







            return















        if path == "/api/get_syncthing_config":







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg) or {}







            loc_cfg = cfg.get("local_syncthing", {})







            loc_key = get_local_syncthing_api_key(cfg)







            b_app = srv.get("backup_app", {})







            self._send_json({







                "success": True,







                "server_id": srv.get("id", ""),







                "server_name": srv.get("name", "Server"),







                "local": {







                    "port": str(loc_cfg.get("port", "8384")),







                    "api_key": loc_key,







                    "auto_start": bool(loc_cfg.get("auto_start", True)),







                    "binary_path": str(loc_cfg.get("binary_path", "")),







                },







                "server": {







                    "server_name": srv.get("name", "Server"),







                    "route_mode": str(b_app.get("route_mode", "auto")),







                    "lan_mode": str(b_app.get("lan_mode", "inherit")),







                    "lan_ip": str(b_app.get("lan_ip", "")),







                    "lan_port": str(b_app.get("lan_port", "8384")),







                    "lan_https": bool(b_app.get("lan_https", False)),







                    "wan_url": str(b_app.get("wan_url", "")),







                    "wan_port": str(b_app.get("wan_port", "8384")),







                    "wan_https": bool(b_app.get("wan_https", False)),







                    "api_key": _dec_api_secret(b_app.get("api_key", "")),







                    "remote_ip": str(b_app.get("remote_ip") or srv.get("zerotier_virtual_ip") or ""),







                    "remote_port": str(b_app.get("remote_port") or "8384"),







                    "remote_https": bool(b_app.get("remote_https", False)),







                }







            })







            return















        if path == "/api/save_syncthing_server_route":







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            if not srv:







                self._send_json({"success": False, "error": "No active server"})







                return







            b_app = srv.setdefault("backup_app", {})







            if "route_mode" in body:







                b_app["route_mode"] = str(body["route_mode"]).strip().lower() or "auto"







            if "lan_mode" in body:







                b_app["lan_mode"] = str(body["lan_mode"]).strip().lower() or "inherit"







            if "lan_ip" in body:







                b_app["lan_ip"] = str(body["lan_ip"]).strip()







            if "lan_port" in body:







                b_app["lan_port"] = str(body["lan_port"]).strip() or "8384"







            if "lan_https" in body:







                b_app["lan_https"] = bool(body["lan_https"])







            if "wan_url" in body:







                b_app["wan_url"] = str(body["wan_url"]).strip()







            if "wan_port" in body:







                b_app["wan_port"] = str(body["wan_port"]).strip() or "8384"







            if "wan_https" in body:







                b_app["wan_https"] = bool(body["wan_https"])







            if "remote_ip" in body:







                b_app["remote_ip"] = str(body["remote_ip"]).strip()







            if "remote_port" in body:







                b_app["remote_port"] = str(body["remote_port"]).strip() or "8384"







            if "remote_https" in body:







                b_app["remote_https"] = bool(body["remote_https"])







            if "api_key" in body:







                b_app["api_key"] = _enc_api_secret(body["api_key"])







            







            



            _active_srv_st_client = None







            _active_srv_st_key = None







            config_manager.save_config(cfg)







            try:







                config_manager.clear_syncthing_route_cache()







            except Exception:







                pass







            logger_manager.log_info(f"[Syncthing] Konfigurasi rute server '{srv.get('name')}' berhasil disimpan.")







            self._send_json({"success": True})







            return















        if path == "/api/save_syncthing_local_config":







            cfg = config_manager.load_or_create_config()







            loc_cfg = cfg.setdefault("local_syncthing", {})







            if "port" in body:







                loc_cfg["port"] = str(body["port"]).strip() or "8384"







            if "api_key" in body:







                loc_cfg["api_key"] = _enc_api_secret(body["api_key"])







            if "auto_start" in body:







                loc_cfg["auto_start"] = bool(body["auto_start"])







            if "binary_path" in body:







                loc_cfg["binary_path"] = str(body["binary_path"]).strip()







            







            



            _active_local_st_client = None







            _active_local_st_key = None







            config_manager.save_config(cfg)







            logger_manager.log_info(f"[Syncthing] Konfigurasi local Syncthing berhasil disimpan (Port: {loc_cfg.get('port')}).")







            self._send_json({"success": True})







            return















        if path == "/api/test_syncthing_target":







            target_url = str(body.get("url", "")).strip()







            if not target_url:







                self._send_json({"success": False, "online": False, "message": "Target URL is empty"})







                return







            if "://" not in target_url:







                target_url = ("https://" if body.get("use_https") else "http://") + target_url







            







            ok, lat = config_manager.check_syncthing_ping(target_url, timeout=2.5)







            self._send_json({







                "success": True,







                "online": ok,







                "latency_ms": lat if ok else 0,







                "url": target_url,







                "message": f"Online ({lat}ms)" if ok else "Host unreachable or Syncthing not responding"







            })







            return















        if path == "/api/dialog_configure_local_syncthing":







            threading.Thread(target=prompt_local_syncthing_setup, daemon=True).start()







            self._send_json({"success": True})







            return















        if path == "/api/dialog_configure_server_syncthing":







            threading.Thread(target=prompt_backup_app_setup, daemon=True).start()







            self._send_json({"success": True})







            return















        if path == "/api/get_syncthing_full_status":







            with _syncthing_lock:







                status_copy = json.loads(json.dumps(_syncthing_cache))







            self._send_json(status_copy)







            return















        if path == "/api/pair_laptop_and_server":







            def _pair_worker():







                cfg = config_manager.load_or_create_config()







                srv = config_manager.get_active_server(cfg)







                loc_key = get_local_syncthing_api_key(cfg)







                loc_cfg = cfg.get("local_syncthing", {})







                loc_port = loc_cfg.get("port", "8384")







                if not srv:







                    return {"success": False, "error": "Tidak ada server aktif."}







                srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)







                loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







                srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)







                loc_id = loc_client.get_my_id()







                srv_id = srv_client.get_my_id()







                if not loc_id or not srv_id:







                    return {"success": False, "error": "Syncthing belum aktif pada kedua sisi."}







                loc_client.add_device(srv_id, srv.get("name", "Server"), auto_accept=False)
                srv_client.add_device(loc_id, "Laptop", auto_accept=False)
                loc_client.accept_pending_device(srv_id, name=srv.get("name", "Server"), auto_accept=False)
                srv_client.accept_pending_device(loc_id, name="Laptop", auto_accept=False)







                logger_manager.log_info(f"[Syncthing] Pairing 1-Click berhasil antara Laptop ({loc_id[:7]}) dan Server ({srv_id[:7]}).")







                return {"success": True, "local_id": loc_id, "server_id": srv_id}







            self._send_json(_pair_worker())







            return















        if path == "/api/get_syncthing_tasks":







            self._send_json(get_syncthing_tasks_list())







            return















        if path == "/api/create_sync_task":







            l_path = (body.get("folder_path") or body.get("local_path") or "").strip()







            l_label = (body.get("task_label") or body.get("label") or "").strip()







            s_path = (body.get("server_path") or "").strip()







            s_mode = (body.get("sync_mode") or "sendonly").strip()







            t_server_id = (body.get("target_server_id") or "").strip() or None







            res = create_sync_task_route(local_path=l_path, task_label=l_label, server_path=s_path, sync_mode=s_mode, target_server_id=t_server_id)







            self._send_json(res)







            return















        if path == "/api/choose_folder":







            title = (body.get("title") or "Pilih Folder di Laptop").strip()







            sel = dialog_helper.prompt_choose_folder(title)







            self._send_json({"success": bool(sel), "path": sel or ""})







            return















        if path == "/api/delete_sync_task":







            folder_id = (body.get("folder_id") or body.get("id") or body.get("arg") or "").strip()







            if not folder_id:







                self._send_json({"success": False, "error": "Folder ID wajib diberikan."})







                return







            cfg = config_manager.load_or_create_config()







            loc_key = get_local_syncthing_api_key(cfg)







            loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







            loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







            loc_client.delete_folder(folder_id)















            srv = get_target_server_for_task(cfg, folder_id, fallback_to_active=True)



            if srv:



                srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)



                if srv_host and srv_key:



                    srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)



                    srv_client.delete_folder(folder_id)



                if "sync_task_owners" in srv:



                    srv["sync_task_owners"].pop(folder_id, None)



            if "sync_task_servers" in cfg:



                cfg["sync_task_servers"].pop(folder_id, None)



            if "sync_task_server_paths" in cfg:

                cfg["sync_task_server_paths"].pop(folder_id, None)

            config_manager.save_config(cfg)



            logger_manager.log_info(f"[Syncthing] Jalur task '{folder_id}' telah dihapus.")







            self._send_json({"success": True})







            return















        if path == "/api/set_task_paused":







            folder_id = (body.get("folder_id") or body.get("id") or "").strip()







            paused = bool(body.get("paused", True))







            cfg = config_manager.load_or_create_config()







            loc_key = get_local_syncthing_api_key(cfg)







            loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







            loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







            loc_client.set_folder_paused(folder_id, paused=paused)



            srv = get_target_server_for_task(cfg, folder_id, fallback_to_active=True)







            if srv:







                srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)







                if srv_host and srv_key:







                    srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)







                    srv_client.set_folder_paused(folder_id, paused=paused)







            self._send_json({"success": True, "paused": paused})







            return















        if path == "/api/rescan_task":







            folder_id = (body.get("folder_id") or body.get("id") or "").strip()







            cfg = config_manager.load_or_create_config()







            loc_key = get_local_syncthing_api_key(cfg)







            loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







            loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







            if folder_id:







                loc_client.rescan_folder(folder_id)







            else:







                loc_client.force_rescan()



            srv = get_target_server_for_task(cfg, folder_id, fallback_to_active=True) if folder_id else config_manager.get_active_server(cfg)







            if srv:







                srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)







                if srv_host and srv_key:







                    srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)







                    if folder_id:







                        srv_client.rescan_folder(folder_id)







                    else:







                        srv_client.force_rescan()







            self._send_json({"success": True})







            return















        if path == "/api/open_task_folder":







            f_path = (body.get("path") or body.get("folder_path") or body.get("arg") or "").strip()







            if not f_path:







                fid = (body.get("folder_id") or body.get("id") or "").strip()







                if fid:







                    with _syncthing_lock:







                        for item in _syncthing_cache["local"]["folders"]:







                            if item.get("id") == fid:







                                f_path = item.get("path", "")







                                break







            if f_path and os.path.exists(f_path):







                subprocess.Popen(["explorer.exe", os.path.normpath(f_path)])







                self._send_json({"success": True, "path": f_path})







            else:







                self._send_json({"success": False, "error": "Folder tidak ditemukan di disk lokal."})







            return















        if path == "/api/get_my_device_ids":







            with _syncthing_lock:







                loc_id = _syncthing_cache["local"]["device_id"]







                srv_id = _syncthing_cache["server"]["device_id"]







            self._send_json({"local_id": loc_id, "server_id": srv_id})







            return















        if path == "/api/add_syncthing_device":







            target = (body.get("target") or "local").lower()







            dev_id = syncthing_manager.normalize_device_id(body.get("device_id") or body.get("id") or "")







            dev_name = (body.get("name") or "").strip()







            if not syncthing_manager.validate_device_id(dev_id):







                self._send_json({"success": False, "error": "Format Device ID tidak valid."})







                return







            cfg = config_manager.load_or_create_config()







            auto_accept_flag = bool(body.get("auto_accept", False))
            if target in ("local", "both"):
                loc_key = get_local_syncthing_api_key(cfg)
                loc_port = cfg.get("local_syncthing", {}).get("port", "8384")
                loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)
                loc_client.add_device(dev_id, dev_name, auto_accept=auto_accept_flag)

            if target in ("server", "both"):
                srv = config_manager.get_active_server(cfg)
                if srv:
                    srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)
                    if srv_host and srv_key:
                        srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)
                        srv_client.add_device(dev_id, dev_name, auto_accept=auto_accept_flag)

            self._send_json({"success": True, "device_id": dev_id})
            return

        if path.startswith("/api/syncthing/"):
            cfg = config_manager.load_or_create_config()

            def _get_st_clients(tgt):
                out = []
                t_norm = str(tgt or "local").lower()
                if t_norm in ("local", "both"):
                    lk = get_local_syncthing_api_key(cfg)
                    lp = cfg.get("local_syncthing", {}).get("port", "8384")
                    if lk:
                        out.append(("local", syncthing_manager.SyncthingClient("127.0.0.1", lp, lk)))
                if t_norm in ("server", "both"):
                    srv = config_manager.get_active_server(cfg)
                    if srv:
                        sh, sp, sk, _, _, s_https = config_manager.get_effective_backup_app_target(srv, cfg)
                        if sh and sk:
                            out.append(("server", syncthing_manager.SyncthingClient(sh, sp, sk, use_https=s_https)))
                return out

            st_target = (body.get("target") or "local").lower()

            if path == "/api/syncthing/set_device_auto_accept":
                dev_id = syncthing_manager.normalize_device_id(body.get("device_id") or body.get("id") or "")
                want = bool(body.get("auto_accept", False))
                clients = _get_st_clients(st_target)
                ok = any(c.set_device_auto_accept(dev_id, want) for _, c in clients)
                self._send_json({"success": ok, "device_id": dev_id, "auto_accept": want})
                return

            if path == "/api/syncthing/disable_all_auto_accept":
                clients = _get_st_clients(body.get("target") or "both")
                total_updated = sum(c.disable_all_auto_accept() for _, c in clients)
                self._send_json({"success": True, "updated": total_updated})
                return

            if path == "/api/syncthing/accept_pending_folder":
                fid = str(body.get("folder_id") or "").strip()
                did = str(body.get("device_id") or "").strip()
                lbl = str(body.get("label") or fid).strip()
                fpath = str(body.get("path") or "").strip()
                ftype = str(body.get("type") or "sendreceive").strip()
                vers = body.get("versioning")
                clients = _get_st_clients(st_target)
                if not fid or not fpath or not clients:
                    self._send_json({"success": False, "error": "Parameter folder tidak lengkap atau node tidak aktif."})
                    return
                ok = clients[0][1].accept_pending_folder(fid, lbl, fpath, did, folder_type=ftype, versioning=vers)
                self._send_json({"success": ok, "folder_id": fid})
                return

            if path == "/api/syncthing/dismiss_pending_folder":
                fid = str(body.get("folder_id") or "").strip()
                did = str(body.get("device_id") or "").strip() or None
                clients = _get_st_clients(st_target)
                ok = any(c.dismiss_pending_folder(fid, did) for _, c in clients)
                self._send_json({"success": ok, "folder_id": fid})
                return

            if path == "/api/syncthing/update_folder":
                fid = str(body.get("folder_id") or "").strip()
                clients = _get_st_clients(st_target)
                if not fid or not clients:
                    self._send_json({"success": False, "error": "Folder ID tidak valid atau node tidak aktif."})
                    return
                ok = clients[0][1].update_folder(
                    fid,
                    label=body.get("label"),
                    path=body.get("path"),
                    folder_type=body.get("type"),
                    remote_device_ids=body.get("devices"),
                    paused=body.get("paused"),
                    versioning=body.get("versioning"),
                    ignore_perms=body.get("ignore_perms"),
                    fs_watcher_enabled=body.get("fs_watcher_enabled"),
                    rescan_interval_s=body.get("rescan_interval_s"),
                    ignore_delete=body.get("ignore_delete"),
                    min_disk_free_pct=body.get("min_disk_free_pct"),
                    order=body.get("order"),
                )
                if ok:
                    with _syncthing_lock:
                        node_key = clients[0][0]
                        for f in _syncthing_cache.get(node_key, {}).get("folders", []):
                            if f.get("id") == fid:
                                if body.get("label") is not None:
                                    f["label"] = str(body.get("label")).strip()
                                if body.get("type") in ("sendreceive", "sendonly", "receiveonly"):
                                    f["type"] = body.get("type")
                                if body.get("paused") is not None:
                                    f["paused"] = bool(body.get("paused"))
                                if body.get("ignore_perms") is not None:
                                    f["ignorePerms"] = bool(body.get("ignore_perms"))
                                if body.get("fs_watcher_enabled") is not None:
                                    f["fsWatcherEnabled"] = bool(body.get("fs_watcher_enabled"))
                                if body.get("rescan_interval_s") is not None:
                                    try:
                                        f["rescanIntervalS"] = max(0, int(body.get("rescan_interval_s")))
                                    except (TypeError, ValueError):
                                        pass
                                if body.get("ignore_delete") is not None:
                                    f["ignoreDelete"] = bool(body.get("ignore_delete"))
                                if body.get("min_disk_free_pct") is not None:
                                    try:
                                        f["minDiskFree"] = {"value": max(0.0, min(50.0, float(body.get("min_disk_free_pct")))), "unit": "%"}
                                    except (TypeError, ValueError):
                                        pass
                                if body.get("order") in ("random", "alphabetic", "smallestFirst", "largestFirst", "oldestFirst", "newestFirst"):
                                    f["order"] = body.get("order")
                self._send_json({"success": ok, "folder_id": fid})
                return

            if path == "/api/syncthing/update_device":
                dev_id = syncthing_manager.normalize_device_id(body.get("device_id") or body.get("id") or "")
                clients = _get_st_clients(st_target)
                if not dev_id or not clients:
                    self._send_json({"success": False, "error": "Device ID tidak valid atau node tidak aktif."})
                    return
                ok = clients[0][1].update_device(
                    dev_id,
                    name=body.get("name"),
                    paused=body.get("paused"),
                    auto_accept=body.get("auto_accept"),
                    introducer=body.get("introducer"),
                    compression=body.get("compression"),
                    max_recv_kbps=body.get("max_recv_kbps"),
                    max_send_kbps=body.get("max_send_kbps"),
                    addresses=body.get("addresses"),
                )
                if ok:
                    with _syncthing_lock:
                        node_key = clients[0][0]
                        for d in _syncthing_cache.get(node_key, {}).get("devices", []):
                            if syncthing_manager.normalize_device_id(d.get("deviceID") or "") == dev_id:
                                if body.get("name") is not None and str(body.get("name")).strip():
                                    d["name"] = str(body.get("name")).strip()
                                if body.get("paused") is not None:
                                    d["paused"] = bool(body.get("paused"))
                                if body.get("auto_accept") is not None:
                                    d["autoAcceptFolders"] = bool(body.get("auto_accept"))
                                if body.get("introducer") is not None:
                                    d["introducer"] = bool(body.get("introducer"))
                                if body.get("compression") in ("metadata", "always", "never"):
                                    d["compression"] = body.get("compression")
                                if body.get("max_recv_kbps") is not None:
                                    try:
                                        d["maxRecvKbps"] = max(0, int(body.get("max_recv_kbps")))
                                    except (TypeError, ValueError):
                                        pass
                                if body.get("max_send_kbps") is not None:
                                    try:
                                        d["maxSendKbps"] = max(0, int(body.get("max_send_kbps")))
                                    except (TypeError, ValueError):
                                        pass
                self._send_json({"success": ok, "device_id": dev_id})
                return

            if path == "/api/syncthing/get_options":
                clients = _get_st_clients(st_target)
                opts = clients[0][1].get_options() if clients else None
                self._send_json({"success": bool(opts), "options": opts or {}})
                return

            if path == "/api/syncthing/update_options":
                clients = _get_st_clients(st_target)
                if not clients:
                    self._send_json({"success": False, "error": "Node Syncthing tidak aktif."})
                    return
                ok = clients[0][1].update_options(
                    max_send_kbps=body.get("max_send_kbps"),
                    max_recv_kbps=body.get("max_recv_kbps"),
                    local_announce_enabled=body.get("local_announce_enabled"),
                    global_announce_enabled=body.get("global_announce_enabled"),
                    relays_enabled=body.get("relays_enabled"),
                    nat_enabled=body.get("nat_enabled"),
                )
                self._send_json({"success": ok})
                return

            if path == "/api/syncthing/get_ignores":
                fid = str(body.get("folder_id") or "").strip()
                clients = _get_st_clients(st_target)
                lines = clients[0][1].get_ignores(fid) if (fid and clients) else []
                self._send_json({"success": bool(fid and clients), "folder_id": fid, "lines": lines})
                return

            if path == "/api/syncthing/set_ignores":
                fid = str(body.get("folder_id") or "").strip()
                lines = body.get("lines") if isinstance(body.get("lines"), list) else []
                clients = _get_st_clients(st_target)
                ok = clients[0][1].set_ignores(fid, lines) if (fid and clients) else False
                self._send_json({"success": ok, "folder_id": fid})
                return

            if path == "/api/syncthing/override_folder":
                fid = str(body.get("folder_id") or "").strip()
                clients = _get_st_clients(st_target)
                ok = clients[0][1].override_folder(fid) if (fid and clients) else False
                self._send_json({"success": ok, "folder_id": fid})
                return

            if path == "/api/syncthing/revert_folder":
                fid = str(body.get("folder_id") or "").strip()
                clients = _get_st_clients(st_target)
                ok = clients[0][1].revert_folder(fid) if (fid and clients) else False
                self._send_json({"success": ok, "folder_id": fid})
                return















        if path == "/api/remove_syncthing_device":







            target = (body.get("target") or "local").lower()







            dev_id = syncthing_manager.normalize_device_id(body.get("device_id") or body.get("id") or "")







            cfg = config_manager.load_or_create_config()







            if target in ("local", "both"):







                loc_key = get_local_syncthing_api_key(cfg)







                loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







                loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







                loc_client.remove_device(dev_id)







            if target in ("server", "both"):







                srv = config_manager.get_active_server(cfg)







                if srv:







                    srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)







                    if srv_host and srv_key:







                        srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)







                        srv_client.remove_device(dev_id)







            self._send_json({"success": True})







            return















        if path == "/api/set_device_paused":
            target = (body.get("target") or "local").lower()
            dev_id = syncthing_manager.normalize_device_id(body.get("device_id") or body.get("id") or "")
            paused = bool(body.get("paused", True))
            cfg = config_manager.load_or_create_config()
            ok = False
            updated_nodes = []
            if target in ("local", "both"):
                loc_key = get_local_syncthing_api_key(cfg)
                loc_port = cfg.get("local_syncthing", {}).get("port", "8384")
                if loc_key:
                    loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)
                    if loc_client.set_device_paused(dev_id, paused):
                        ok = True
                        updated_nodes.append("local")
            if target in ("server", "both"):
                srv = config_manager.get_active_server(cfg)
                if srv:
                    srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)
                    if srv_host and srv_key:
                        srv_client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)
                        if srv_client.set_device_paused(dev_id, paused):
                            ok = True
                            updated_nodes.append("server")
            if updated_nodes:
                with _syncthing_lock:
                    for nk in updated_nodes:
                        for d in _syncthing_cache.get(nk, {}).get("devices", []):
                            if syncthing_manager.normalize_device_id(d.get("deviceID") or "") == dev_id:
                                d["paused"] = paused
                                if paused:
                                    d["connected"] = False
            self._send_json({"success": ok, "device_id": dev_id, "paused": paused})
            return















        if path == "/api/resolve_pending_device":







            target = (body.get("target") or "local").lower()







            dev_id = (body.get("device_id") or body.get("id") or "").strip()







            action = (body.get("action") or "accept").lower()







            dev_name = (body.get("name") or "").strip()







            cfg = config_manager.load_or_create_config()







            client = None







            if target == "local":







                loc_key = get_local_syncthing_api_key(cfg)







                loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







                client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







            else:







                srv = config_manager.get_active_server(cfg)







                if srv:







                    srv_host, srv_port, srv_key, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg)







                    if srv_host and srv_key:







                        client = syncthing_manager.SyncthingClient(srv_host, srv_port, srv_key, use_https=srv_https)







            if client:







                if action == "accept":







                    client.accept_pending_device(dev_id, name=dev_name)







                else:







                    client.dismiss_pending_device(dev_id)







            self._send_json({"success": True, "action": action})







            return















        if path == "/api/toggle_local_syncthing_daemon":







            action = (body.get("action") or "toggle").lower()







            cfg = config_manager.load_or_create_config()







            loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







            loc_key = get_local_syncthing_api_key(cfg)







            if action == "start":







                _local_st_daemon.mark_manual_stop(False)
                _local_st_daemon.start(custom_port=loc_port)







            elif action == "stop":







                _local_st_daemon.stop(custom_port=loc_port, api_key=loc_key, manual=True)







            else:







                if _local_st_daemon.is_running(port=loc_port):







                    _local_st_daemon.stop(custom_port=loc_port, api_key=loc_key, manual=True)







                else:







                    _local_st_daemon.start(custom_port=loc_port)







            is_run = _local_st_daemon.is_running(port=loc_port)







            self._send_json({"success": True, "running": is_run})







            return















        if path in ("/api/open_backup", "/api/open_syncthing_web_gui"):







            target = (body.get("target") or "server").lower()







            cfg = config_manager.load_or_create_config()







            if target == "local":







                loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







                syncthing_url = f"http://127.0.0.1:{loc_port}"







            else:







                srv = config_manager.get_active_server(cfg)







                srv_host, srv_port, _, _, _, srv_https = config_manager.get_effective_backup_app_target(srv, cfg) if srv else ("127.0.0.1", "8384", "", "", "", False)







                proto = "https" if srv_https else "http"







                syncthing_url = f"{proto}://{srv_host}:{srv_port}"







            webbrowser.open(syncthing_url)







            self._send_json({"success": True, "url": syncthing_url})







            return















        if path in ("/api/create_backup", "/api/execute_backup_dialog"):







            t_file = (body.get("target_file") or body.get("file") or "").strip()







            self._send_json(execute_backup_dialog(t_file))







            return















        if path in ("/api/restore_backup", "/api/execute_restore_dialog"):
            t_file = (body.get("target_file") or body.get("file") or "").strip()
            skip_confirm = bool(body.get("skip_confirm") or body.get("skipConfirm"))
            self._send_json(execute_restore_dialog(t_file, skip_confirm=skip_confirm))
            return















        if path == "/api/get_pending_sync_requests":







            with _syncthing_lock:







                cnt = len(_syncthing_cache["local"]["pending_devices"]) + len(_syncthing_cache["server"]["pending_devices"])







            self._send_json(cnt)







            return















        if path == "/api/accept_sync_request":







            cfg = config_manager.load_or_create_config()







            loc_key = get_local_syncthing_api_key(cfg)







            loc_port = cfg.get("local_syncthing", {}).get("port", "8384")







            loc_client = syncthing_manager.SyncthingClient("127.0.0.1", loc_port, loc_key)







            with _syncthing_lock:







                for p_id in list(_syncthing_cache["local"]["pending_devices"].keys()):







                    loc_client.accept_pending_device(p_id)







            self._send_json({"success": True})







            return















        if path in ("/api/load_settings", "/api/get_settings"):
            self._send_json(_build_load_settings_payload())
            return















        if path == "/api/save_settings":







            settings = body.get("settings") if "settings" in body else body







            if isinstance(settings, dict):







                cfg = config_manager.load_or_create_config()







                if "autostart" in settings:







                    want_autostart = bool(settings["autostart"])







                    if set_autorun(want_autostart):







                        cfg["autostart"] = want_autostart







                if "openDashboard" in settings:







                    cfg["open_dashboard_on_launch"] = bool(settings["openDashboard"])







                if "autoMountSmb" in settings:







                    cfg["auto_mount_smb"] = bool(settings["autoMountSmb"])







                if "autoZeroTier" in settings:







                    cfg["auto_zerotier"] = bool(settings["autoZeroTier"])







                if "autoCleanOnExit" in settings:







                    cfg["auto_clean_cache"] = bool(settings["autoCleanOnExit"])







                if "autoCheckUpdate" in settings:
                    cfg["auto_check_update"] = bool(settings["autoCheckUpdate"])

                if "clipboardSendText" in settings:
                    cfg["clipboard_send_text"] = bool(settings["clipboardSendText"])
                if "clipboardReceiveText" in settings:
                    cfg["clipboard_receive_text"] = bool(settings["clipboardReceiveText"])
                if "clipboardSendImage" in settings:
                    cfg["clipboard_send_image"] = bool(settings["clipboardSendImage"])
                if "clipboardReceiveImage" in settings:
                    cfg["clipboard_receive_image"] = bool(settings["clipboardReceiveImage"])
                if "remoteInputEnabled" in settings:
                    cfg["remote_input_enabled"] = bool(settings["remoteInputEnabled"])
                    try:
                        import remote_input_manager
                        if cfg["remote_input_enabled"]:
                            remote_input_manager.wake_remote_input_worker()
                        else:
                            remote_input_manager.disconnect_active_remote_session()
                    except Exception:
                        pass
                if "alwaysRunAsAdmin" in settings:
                    want_admin = bool(settings["alwaysRunAsAdmin"])
                    set_always_run_as_admin(want_admin)
                    cfg["always_run_as_admin"] = want_admin
                    if bool(cfg.get("autostart", False)) or is_autorun_enabled():
                        set_autorun(True, elevate_if_needed=True)
                if "allowCrossAccountOpen" in settings:
                    cfg["allow_cross_account_open"] = bool(settings["allowCrossAccountOpen"])
                    _signal_sse_reconnect()
                    if not cfg["allow_cross_account_open"]:
                        with _PENDING_CROSS_OPEN_LOCK:
                            _PENDING_CROSS_OPEN_QUEUE.clear()
                    try:
                        b_pref_url = _get_active_server_backend_url(cfg)
                        pref_dev_id = str(_get_desktop_device_identity().get("device_id") or "").strip()
                        if b_pref_url and pref_dev_id:
                            pref_endpoint = f"{b_pref_url.rstrip('/')}/api/v1/storage/desktop-cross-open-pref"
                            pref_tok = _resolve_backend_bearer_token_for_url(pref_endpoint, force_refresh=False) or ""
                            if not pref_tok:
                                pref_srv = _select_target_server(cfg)
                                pref_smb = config_manager.get_server_smb_source_config(pref_srv) if (pref_srv and hasattr(config_manager, "get_server_smb_source_config")) else {}
                                pref_tok = str((pref_smb or {}).get("access_token") or "").strip()
                            if pref_tok:
                                def _sync_pref_bg(ep=pref_endpoint, tk=pref_tok, did=pref_dev_id, en=cfg["allow_cross_account_open"]):
                                    try:
                                        rq = urllib.request.Request(
                                            ep,
                                            data=json.dumps({"device_id": did, "allow_cross_open": en}).encode("utf-8"),
                                            headers={"Content-Type": "application/json", "Authorization": f"Bearer {tk}"},
                                            method="POST",
                                        )
                                        _urlopen_with_backend_tls(rq, ep, 5)
                                    except Exception:
                                        pass
                                threading.Thread(target=_sync_pref_bg, daemon=True).start()
                    except Exception:
                        pass
                if "autoAcceptCrossAccount" in settings:
                    cfg["auto_accept_cross_account"] = bool(settings.get("autoAcceptCrossAccount"))
                if "shareReceiveDir" in settings:
                    raw_dir = str(settings.get("shareReceiveDir") or "").strip()
                    if raw_dir:
                        norm_dir = os.path.normpath(os.path.expanduser(raw_dir))
                        try:
                            os.makedirs(norm_dir, exist_ok=True)
                        except Exception:
                            pass
                        cfg["share_receive_dir"] = norm_dir
                    else:
                        default_dir = _get_default_share_receive_dir()
                        try:
                            os.makedirs(default_dir, exist_ok=True)
                        except Exception:
                            pass
                        cfg["share_receive_dir"] = default_dir
                if "trustedShareSenders" in settings and isinstance(settings.get("trustedShareSenders"), list):
                    cleaned_senders = []
                    seen_senders = set()
                    for s_item in settings["trustedShareSenders"]:
                        s_u = str(s_item or "").strip().lower()
                        if s_u and s_u not in seen_senders:
                            seen_senders.add(s_u)
                            cleaned_senders.append(s_u)
                    cfg["trusted_share_senders"] = cleaned_senders

                if "useBetaUpdates" in settings:
                    global _latest_github_update_cache
                    want_beta = bool(settings["useBetaUpdates"])
                    cfg["use_beta_updates"] = want_beta
                    cur_repo = str(cfg.get("github_repo") or "").strip().strip("/").lower()
                    if not cur_repo or cur_repo in _OFFICIAL_MYSERVER_REPOS:
                        cfg["github_repo"] = (
                            getattr(config_manager, "DEFAULT_DESKTOP_BETA_REPO", "Gibranibang/My-Server-beta")
                            if want_beta
                            else getattr(config_manager, "DEFAULT_DESKTOP_STABLE_REPO", "Gibranibang/My-Server-Stable")
                        )
                    _latest_github_update_cache = None







                if "appEntryOpen" in settings:







                    cfg["app_entry_open"] = str(settings["appEntryOpen"]).lower()



                if "showTraffic" in settings:



                    cfg["show_traffic"] = bool(settings["showTraffic"])







                if "autoOpenMiniTray" in settings:



                    cfg["auto_open_mini_tray"] = bool(settings["autoOpenMiniTray"])







                if "fileManagerClickTarget" in settings:
                    val = str(settings["fileManagerClickTarget"]).lower().strip()
                    if val in ("explorer", "zimaos", "backend"):
                        cfg["file_manager_click_target"] = val
                if "dashboardClickTarget" in settings:
                    d_val = str(settings["dashboardClickTarget"]).lower().strip()
                    if d_val in ("zimaos", "backend"):
                        cfg["dashboard_click_target"] = d_val
                if "backendLoginMode" in settings:
                    cfg["backend_login_mode"] = config_manager.normalize_backend_login_mode(settings["backendLoginMode"])
                if "backendPreloadOnStartup" in settings:
                    cfg["backend_preload_on_startup"] = bool(settings["backendPreloadOnStartup"])



                if "language" in settings:



                    lang_val = str(settings["language"]).lower().strip()



                    if lang_val in ("en", "id"):



                        cfg["language"] = lang_val
                if "theme" in settings:
                    theme_val = str(settings["theme"]).lower().strip()
                    if theme_val in ("dark", "light"):
                        cfg["theme"] = theme_val
                if "firstRunSetup" in settings:
                    want_frs = bool(settings["firstRunSetup"])
                    if not want_frs:
                        if config_manager.has_valid_configured_server(cfg):
                            cfg["first_run_setup"] = False
                    else:
                        cfg["first_run_setup"] = True











                config_manager.save_config(cfg)







                logger_manager.log_info("[CoreService] Pengaturan berhasil disimpan.")







            self._send_json({"success": True})







            return















        if path == "/api/clear_cache":







            freed = clean_webview_cache()







            self._send_json({"freedMb": round(freed / (1024 * 1024), 1)})







            return



















        if path == "/api/install_update_from_zip":
            fpath = (body.get("filePath") or "").strip()
            res = apply_zip_update(fpath if fpath else None)
            self._send_json(res)
            return

        if path == "/api/download_and_install_update":
            download_url, repo_slug, err_msg, err_code = _resolve_and_validate_update_target(
                body.get("downloadUrl") or ""
            )
            if err_msg or not download_url:
                self._send_json({"success": False, "error": err_msg or "URL berkas rilis pembaruan tidak ditemukan."}, err_code)
                return

            is_zip = urllib.parse.urlsplit(download_url).path.lower().endswith(".zip")
            suffix = ".zip" if is_zip else ".exe"
            temp_file = os.path.join(os.environ.get("TEMP", os.path.expanduser("~")), f"MyServer_Update_{int(time.time())}{suffix}")

            try:
                logger_manager.log_info(f"[Updater] Mengunduh pembaruan dari: {download_url} -> {temp_file}")
                downloaded_bytes = _download_update_resilient(
                    download_url,
                    temp_file,
                    allowed_repo=repo_slug,
                    headers={"User-Agent": f"MyServer-Updater/{APP_VERSION_NUMBER}"},
                    socket_timeout=30.0,
                    idle_timeout=75.0,
                    total_timeout=900.0,
                    max_bytes=512 * 1024 * 1024,
                    url_validator=lambda u, is_redirect=False: validate_official_update_download_url(
                        u, allowed_repo=repo_slug, is_redirect=is_redirect
                    ),
                )
                if downloaded_bytes < 1024:
                    raise ValueError(f"Berkas unduhan pembaruan tidak lengkap ({downloaded_bytes} bytes)")

                logger_manager.log_info(f"[Updater] Unduhan selesai ({os.path.getsize(temp_file):,} bytes)")
                self._send_json(_launch_downloaded_update_installer(temp_file, is_zip=is_zip))
                return
            except Exception as e:
                logger_manager.log_error(f"[Updater] Gagal mengunduh atau menjalankan pembaruan: {e}")
                self._send_json({"success": False, "error": f"Gagal mengunduh atau mengeksekusi installer: {str(e)}"})
                return

        if path in ("/api/start_update_download", "/api/update/start"):
            download_url, repo_slug, err_msg, err_code = _resolve_and_validate_update_target(
                body.get("downloadUrl") or ""
            )
            if err_msg or not download_url:
                self._send_json({"success": False, "error": err_msg or "URL berkas rilis pembaruan tidak ditemukan."}, err_code)
                return
            self._send_json(_start_async_update_download(download_url, repo_slug, version=str(body.get("version") or "")))
            return

        if path in ("/api/update_download_status", "/api/update/status"):
            snap = _snapshot_update_job_state()
            snap["success"] = True
            self._send_json(snap)
            return

        if path in ("/api/cancel_update_download", "/api/update/cancel"):
            with _UPDATE_JOB_LOCK:
                if _update_job_cancel is not None:
                    _update_job_cancel.set()
            snap = _snapshot_update_job_state()
            snap["success"] = True
            self._send_json(snap)
            return







        # --- Dispatcher Fallback untuk call_core_api ---
        if path == "/api/call_core_api":
            ep = (body.get("endpoint") or body.get("arg") or "").strip().lower()
            if ep in ("easytier/status", "easytier_status"):
                path = "/api/easytier/status"
            elif ep in ("easytier/peers", "easytier_peers"):
                path = "/api/easytier/peers"
            elif ep in ("easytier/start", "easytier_start"):
                path = "/api/easytier/start"
            elif ep in ("easytier/stop", "easytier_stop"):
                path = "/api/easytier/stop"
            elif ep in ("remote/status", "remote_status"):
                path = "/api/remote/status"
            elif ep in ("server/backend_action", "server_backend_action"):
                path = "/api/server/backend_action"
            elif ep in ("server/backend_status", "server_backend_status"):
                path = "/api/server/backend_status"
            elif ep in ("vms/load", "vms_load"):
                path = "/api/vms/load"
            elif ep in ("vms/save", "vms_save"):
                path = "/api/vms/save"
            elif ep in ("vms/update", "vms_update"):
                path = "/api/vms/update"
            elif ep in ("vms/delete", "vms_delete"):
                path = "/api/vms/delete"
            elif ep in ("vms/migrate", "vms_migrate"):
                path = "/api/vms/migrate"
            elif ep in ("probe_url", "probe-url"):
                target_url = str(body.get("url") or body.get("arg") or "").strip()
                self._send_json(probe_url_endpoint(target_url))
                return
            elif ep in ("wizard/verify_zimaos", "wizard_verify_zimaos"):
                path = "/api/wizard/verify_zimaos"
            elif ep in ("wizard/commit_server", "wizard_commit_server"):
                path = "/api/wizard/commit_server"
            elif ep in ("wizard/complete", "wizard_complete"):
                path = "/api/wizard/complete"
            elif ep in ("smb/source", "smb_source"):
                if isinstance(body.get("payload"), dict):
                    body = {**body, **body["payload"]}
                path = "/api/smb/source"
            elif ep in ("open_backend_file_manager", "open/backend_file_manager"):
                if isinstance(body.get("payload"), dict):
                    body = {**body, **body["payload"]}
                path = "/api/open_backend_file_manager"
            elif ep in ("backend/profiles", "backend_profiles"):
                path = "/api/backend/profiles"
            elif ep in ("backend/pending_intents", "backend_pending_intents"):
                path = "/api/backend/pending_intents"
            elif ep in ("backend/route_state", "backend_route_state"):
                if isinstance(body.get("payload"), dict):
                    body = {**body, **body["payload"]}
                path = "/api/backend/route_state"
            elif ep in ("backend/config", "backend_config"):
                if isinstance(body.get("payload"), dict):
                    body = {**body, **body["payload"]}
                path = "/api/backend/config"

        # --- Endpoints Persisten VM, Migrasi Server & Terminal SSH (v4.5.5 Beta) ---
        if path in ("/api/vms/delete", "/api/vms_delete"):
            vm_id = (body.get("vmId") or body.get("vm_id") or body.get("id") or "").strip()
            if not vm_id:
                self._send_json({"status": "error", "message": "vmId is required"}, status=400)
                return

            server_id = (body.get("serverId") or body.get("server_id") or "").strip()
            cfg = config_manager.load_or_create_config()
            local_vms = cfg.get("vms", []) or []

            # Ambil serverId dari data VM jika belum diberikan
            if not server_id:
                found_v = next((v for v in local_vms if isinstance(v, dict) and v.get("id") == vm_id), None)
                if found_v:
                    server_id = found_v.get("serverId", "")

            # Daftarkan ke tombstone Core Service (TTL 60 detik) & bersihkan cache mutasi
            with _deleted_vms_tombstone_lock:
                _deleted_vms_tombstone[vm_id] = time.time() + 60.0
            with _recent_vm_mutations_lock:
                _recent_vm_mutations.pop(vm_id, None)

            cfg["vms"] = [v for v in local_vms if isinstance(v, dict) and v.get("id") != vm_id]
            if isinstance(cfg.get("instabox_vms"), list):
                cfg["instabox_vms"] = [v for v in cfg["instabox_vms"] if isinstance(v, dict) and v.get("id") != vm_id]
            _save_config_with_encrypted_secrets(cfg)

            backend_url = _get_active_server_backend_url(cfg, target_server_id=server_id)
            server_deleted = False
            if backend_url:
                try:
                    ok, data, code = _backend_http_request(f"{backend_url}/api/v1/vms/{vm_id}", method="DELETE", timeout=5.0, retries=1)
                    server_deleted = ok
                    logger_manager.log_info(f"[/api/vms/delete] VM {vm_id} berhasil dihapus dari ZimaOS: {ok} (code {code})")
                except Exception as de:
                    logger_manager.log_error(f"[/api/vms/delete] Gagal hapus VM {vm_id} dari server ZimaOS: {de}")

            self._send_json({"status": "ok", "success": True, "server_deleted": server_deleted, "vmId": vm_id})
            return

        if path in ("/api/vms/update", "/api/vms_update"):
            http_status, resp_body = _execute_vm_update_operation(body)
            self._send_json(resp_body, status=http_status)
            return

        if path in ("/api/vms", "/api/vms/load"):
            cfg = config_manager.load_or_create_config()
            now_ts = time.time()
            if "vms" in body and isinstance(body.get("vms"), list):
                raw_list = body["vms"]
                # Saring VM yang berada dalam tombstone penghapusan
                with _deleted_vms_tombstone_lock:
                    vms_list = [v for v in raw_list if isinstance(v, dict) and _deleted_vms_tombstone.get(v.get("id"), 0) <= now_ts]
                cfg["vms"] = vms_list
                _save_config_with_encrypted_secrets(cfg)

                for vm in vms_list:
                    with _deleted_vms_tombstone_lock:
                        _not_tomb = _deleted_vms_tombstone.get(vm.get("id"), 0) <= time.time()
                    if vm.get("scope") == "server" and _not_tomb:
                        backend_url = _get_active_server_backend_url(cfg, target_server_id=vm.get("serverId"))
                        if backend_url:
                            try:
                                b_payload = _prepare_vm_payload_for_backend(vm)
                                _backend_http_request(f"{backend_url}/api/v1/vms", method="POST", json_body=b_payload, timeout=2.5)
                            except Exception as be:
                                logger_manager.log_debug(f"[api/vms] Gagal sync server VM {vm.get('id')}: {be}")

                self._send_json({"status": "ok", "success": True, "vms": vms_list})
            else:
                cached_vms = cfg.get("vms", []) or []
                # Bersihkan VM lokal dari tombstone
                with _deleted_vms_tombstone_lock:
                    cached_vms = [v for v in cached_vms if isinstance(v, dict) and _deleted_vms_tombstone.get(v.get("id"), 0) <= now_ts]
                for vm in cached_vms:
                    if not vm.get("scope"):
                        vm["scope"] = "local"
                    if vm.get("apiKey"):
                        vm["apiKey"] = _dec_api_secret(vm["apiKey"])
                    _apply_recent_vm_mutation(vm)

                server_vms, server_online = _fetch_server_vms_from_backend(cfg, now_ts)

                seen_ids = set()
                combined = []
                for vm in server_vms:
                    seen_ids.add(vm.get("id"))
                    combined.append(vm)
                # Pertahankan seluruh VM lokal murni; jangan hidupkan kembali server VM yang sudah dihapus jika server online
                for vm in cached_vms:
                    if not isinstance(vm, dict):
                        continue
                    vid = vm.get("id")
                    with _deleted_vms_tombstone_lock:
                        _is_tomb = _deleted_vms_tombstone.get(vid, 0) > time.time()
                    if _is_tomb:
                        continue
                    vscope = vm.get("scope") or ("server" if vm.get("serverId") or vm.get("serverName") else "local")
                    if vid not in seen_ids:
                        if vscope != "server" or not server_online:
                            seen_ids.add(vid)
                            combined.append(vm)

                cfg["vms"] = combined
                _save_config_with_encrypted_secrets(cfg)
                self._send_json({"status": "ok", "vms": combined})
            return

        if path == "/api/vms/save":
            cfg = config_manager.load_or_create_config()
            now_ts = time.time()
            vms_list = body.get("vms")
            if isinstance(vms_list, list):
                # Saring VM yang dalam tombstone
                with _deleted_vms_tombstone_lock:
                    vms_list = [v for v in vms_list if isinstance(v, dict) and _deleted_vms_tombstone.get(v.get("id"), 0) <= now_ts]
                # Pertahankan runtimeMinutes yang lebih baru dari cfg["vms"] jika payload mengirim 0 pada VM running
                existing_by_id = {
                    v.get("id"): v for v in (cfg.get("vms", []) or [])
                    if isinstance(v, dict) and v.get("id")
                }
                for v in vms_list:
                    vid = v.get("id")
                    old_v = existing_by_id.get(vid)
                    if old_v and v.get("status") == "running" and not v.get("runtimeMinutes") and old_v.get("runtimeMinutes"):
                        v["runtimeMinutes"] = old_v.get("runtimeMinutes")
                    if old_v and not v.get("telemetry") and old_v.get("telemetry"):
                        v["telemetry"] = old_v.get("telemetry")
                    _apply_recent_vm_mutation(v)

                # Gabungkan / upsert payload masuk ke atas VM non-tombstone yang sudah ada agar payload parsial
                # tidak pernah menghapus VM lokal maupun server secara diam-diam (penghapusan hanya lewat /api/vms/delete).
                incoming_by_id = {v.get("id"): v for v in vms_list if v.get("id")}
                merged_vms = []
                seen_ids = set()
                with _deleted_vms_tombstone_lock:
                    _tomb_snap = dict(_deleted_vms_tombstone)
                for old_v in (cfg.get("vms", []) or []):
                    if not isinstance(old_v, dict):
                        continue
                    ovid = old_v.get("id")
                    if ovid and _tomb_snap.get(ovid, 0) > now_ts:
                        continue
                    if ovid and ovid in incoming_by_id:
                        merged_vms.append(incoming_by_id[ovid])
                        seen_ids.add(ovid)
                    elif ovid:
                        merged_vms.append(old_v)
                        seen_ids.add(ovid)
                for v in vms_list:
                    vid = v.get("id")
                    if not vid or vid not in seen_ids:
                        merged_vms.append(v)
                        if vid:
                            seen_ids.add(vid)

                cfg["vms"] = merged_vms
                _save_config_with_encrypted_secrets(cfg)

                backend_url = _get_active_server_backend_url(cfg)
                if backend_url:
                    for vm in vms_list:
                        vid = vm.get("id")
                        # Cek ulang tombstone tepat sebelum POST agar delete paralel tidak ter-resurrect!
                        with _deleted_vms_tombstone_lock:
                            _not_tomb = _deleted_vms_tombstone.get(vid, 0) <= time.time()
                        if isinstance(vm, dict) and vm.get("scope") == "server" and _not_tomb:
                            try:
                                b_payload = _prepare_vm_payload_for_backend(vm)
                                target_srv_url = _get_active_server_backend_url(cfg, target_server_id=vm.get("serverId")) or backend_url
                                _backend_http_request(f"{target_srv_url}/api/v1/vms", method="POST", json_body=b_payload, timeout=5.0, retries=1)
                            except Exception as be:
                                logger_manager.log_debug(f"[api/vms/save] Gagal sync server VM {vid}: {be}")

                self._send_json({"status": "ok", "success": True})
            else:
                self._send_json({"status": "error", "message": "Invalid vms list"}, status=400)
            return

        if path in ("/api/vms/migrate", "/api/vms_migrate"):
            http_status, resp_body = _execute_vm_migrate_operation(body)
            self._send_json(resp_body, status=http_status)
            return

        if path in ("/api/wizard/verify_zimaos", "/api/wizard_verify_zimaos"):
            status_code, res = _handle_wizard_verify_zimaos(body)
            self._send_json(res, status=status_code)
            return

        if path in ("/api/wizard/commit_server", "/api/wizard_commit_server"):
            status_code, res = _handle_wizard_commit_server(body)
            self._send_json(res, status=status_code)
            return

        if path in ("/api/wizard/complete", "/api/wizard_complete"):
            status_code, res = _handle_wizard_complete(body)
            self._send_json(res, status=status_code)
            return

        if path in ("/api/server/backend_status", "/api/server_backend_status"):
            req_srv_id = (body.get("serverId") or body.get("server_id") or "").strip() or None if isinstance(body, dict) else None
            self._send_json(_get_backend_health_info(force=True, target_server_id=req_srv_id, allow_remote=False))
            return

        if path in ("/api/server/backend_action", "/api/server_backend_action"):
            res = handle_remote_backend_action(body)
            if res.get("success"):
                status_code = 200
            elif res.get("busy"):
                status_code = 409
            elif res.get("authFailed"):
                status_code = 401
            elif res.get("validationError"):
                status_code = 400
            else:
                status_code = 500
            self._send_json(res, status=status_code)
            return

        if path in ("/api/smb/source", "/api/smb_source"):
            status_code, res = _handle_smb_source_request(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/resolve":
            status_code, res = _handle_share_resolve(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/create":
            status_code, res = _handle_share_create(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/list":
            status_code, res = _handle_share_list(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/revoke":
            status_code, res = _handle_share_revoke(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/settings":
            status_code, res = _handle_share_settings(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/copy_clipboard":
            status_code, res = _handle_share_copy_clipboard(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/quick":
            status_code, res = _handle_share_quick(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/accounts/candidates":
            status_code, res = _handle_share_accounts_candidates(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/accounts/list":
            status_code, res = _handle_share_accounts_list(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/accounts/grant":
            status_code, res = _handle_share_accounts_grant(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/accounts/update":
            status_code, res = _handle_share_accounts_update(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/accounts/revoke":
            status_code, res = _handle_share_accounts_revoke(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/device_targets":
            status_code, res = _handle_share_device_targets(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/shares/send_to_device":
            status_code, res = _handle_share_send_to_device(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/settings/explorer_context_menu":
            status_code, res = _handle_explorer_context_menu_setting(body)
            self._send_json(res, status=status_code)
            return

        if path in ("/api/mobile_share/send", "/api/clipboard/send_file"):
            try:
                file_path = str((body or {}).get("path") or "").strip().strip('"')
                if not file_path or not (os.path.isfile(file_path) or os.path.isdir(file_path)):
                    self._send_json({"success": False, "error": "File atau folder tidak ditemukan."}, status=400)
                    return

                ident = _get_desktop_device_identity()
                res = _transfer_manager.dispatch_mobile_share(
                    target_path=file_path,
                    device_name=ident.get("device_name") or "Desktop",
                    device_id=ident.get("device_id") or "",
                    target_device_id=str((body or {}).get("target_device_id") or "").strip()[:80],
                    target_device_name=str((body or {}).get("target_device_name") or "").strip()[:80],
                )
                status_code = 200 if res.get("success") else 400
                self._send_json({**res, "max_workers": _transfer_manager.max_workers}, status=status_code)
            except Exception as exc:
                self._send_json({"success": False, "error": str(exc)}, status=500)
            return

        if path == "/api/settings/explorer_hotkey":
            status_code, res = _handle_explorer_hotkey_setting(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/copy":
            status_code, res = _handle_transfer_copy(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/paste":
            status_code, res = _handle_transfer_paste(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/status":
            status_code, res = _handle_transfer_status(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/browse":
            status_code, res = _handle_transfer_browse(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/resolve_conflict":
            status_code, res = _handle_transfer_resolve_conflict(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/pause":
            status_code, res = _handle_transfer_pause(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/resume":
            status_code, res = _handle_transfer_resume(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/cancel":
            status_code, res = _handle_transfer_cancel(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/clear":
            status_code, res = _handle_transfer_clear(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/clipboard/get":
            status_code, res = _handle_transfer_clipboard_get()
            self._send_json(res, status=status_code)
            return

        if path == "/api/transfer/clipboard/clear":
            status_code, res = _handle_transfer_clipboard_clear()
            self._send_json(res, status=status_code)
            return

        if path == "/api/cross_open/pending":
            status_code, res = _handle_cross_open_pending()
            self._send_json(res, status=status_code)
            return

        if path == "/api/cross_open/respond":
            status_code, res = _handle_cross_open_respond(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/share/open_receive_folder":
            status_code, res = _handle_open_share_receive_folder()
            self._send_json(res, status=status_code)
            return

        if path == "/api/share/browse_receive_folder":
            status_code, res = _handle_browse_share_receive_folder(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/backend/profiles":
            self._send_json(_build_backend_profiles_snapshot())
            return

        if path == "/api/backend/pending_intents":
            self._send_json({"success": True, "intents": drain_backend_window_intents()})
            return

        if path == "/api/backend/route_state":
            status_code, res = _apply_reported_backend_route(
                server_id=body.get("server_id") or body.get("serverId"),
                active_route=body.get("active_route") or body.get("activeRoute"),
                active_base_url=body.get("active_base_url") or body.get("activeBaseUrl"),
                latency_ms=body.get("latency_ms") if "latency_ms" in body else body.get("latencyMs"),
                lan_fail_streak=body.get("lan_fail_streak") if "lan_fail_streak" in body else body.get("lanFailStreak"),
            )
            self._send_json(res, status=status_code)
            return

        if path == "/api/backend/config":
            status_code, res = _update_backend_route_config(body)
            self._send_json(res, status=status_code)
            return

        if path == "/api/open_backend_file_manager":
            cfg = config_manager.load_or_create_config()
            req_srv_id = (
                (body.get("serverId") or body.get("server_id") or "").strip() or None
                if isinstance(body, dict)
                else None
            )
            srv = _select_target_server(cfg, target_server_id=req_srv_id)
            backend_url = _get_active_server_backend_url(
                cfg, target_server_id=(srv.get("id") if srv else None)
            )
            if backend_url:
                clean_burl = backend_url.rstrip("/")
                h_ok, h_data, _ = _backend_http_request(
                    f"{clean_burl}/health", method="GET", timeout=2.0, retries=0
                )
                if not (h_ok and isinstance(h_data, dict) and h_data.get("status") == "ok"):
                    self._send_json(
                        {"success": False, "error": "Backend tidak dapat dijangkau atau belum aktif."},
                        status=503,
                    )
                    return
                srv_name = srv.get("name", "MyServer") if srv else "MyServer"
                fm_url = clean_burl + "/"
                spawn_app_window(fm_url, f"{srv_name} Backend Files")
                self._send_json({"success": True, "url": fm_url})
            else:
                self._send_json(
                    {"success": False, "error": "Backend MyServer tidak ditemukan atau offline."},
                    status=400,
                )
            return

        if path == "/api/server/ssh_terminal":
            cfg = config_manager.load_or_create_config()
            servers = cfg.get("servers", [])
            req_server_id = (body.get("serverId") or body.get("server_id") or "").strip()
            req_host = (body.get("host") or "").strip()

            srv = None
            if req_server_id:
                for s in servers:
                    if s.get("id") == req_server_id or s.get("name") == req_server_id:
                        srv = s
                        break
            if not srv and req_host:
                clean_h = req_host.replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
                for s in servers:
                    for c in s.get("connections", []):
                        curl = c.get("url", "")
                        chost = urllib.parse.urlparse(curl if "://" in curl else f"http://{curl}").hostname or ""
                        if chost.lower() == clean_h:
                            srv = s
                            break
                    if srv:
                        break
                    if s.get("zerotier_virtual_ip") == clean_h or s.get("easytier_virtual_ip") == clean_h:
                        srv = s
                        break
                    sname = (s.get("name") or "").lower()
                    if sname and sname in clean_h:
                        srv = s
                        break

            if not srv:
                srv = config_manager.get_active_server(cfg)

            url, _ = config_manager.resolve_target_connection(cfg, check_network=False, target_server=srv)
            default_host = (urllib.parse.urlparse(url).hostname or "zimaos.local").strip()
            host = req_host if req_host else default_host

            raw_port = body.get("port", 22)
            try:
                port = int(raw_port) if raw_port not in (None, "") else 22
            except (TypeError, ValueError):
                self._send_json(
                    {"status": "error", "success": False, "error": "Port SSH tidak valid (harus angka 1-65535)."},
                    status=400,
                )
                return
            if port < 1 or port > 65535:
                self._send_json(
                    {"status": "error", "success": False, "error": "Port SSH harus di antara 1 sampai 65535."},
                    status=400,
                )
                return

            # v4.5.2 Beta: Failover otomatis WAN/Domain publik -> Remote Virtual IP P2P (ZeroTier / EasyTier)
            from smb_mount_manager import _is_domain_or_wan_host
            if _is_domain_or_wan_host(host) and srv:
                rem_info = config_manager.get_dynamic_remote_info(srv, cfg)
                rem_ip = rem_info.get("ip") if rem_info else ""
                if not rem_ip:
                    rem_ip = (srv.get("easytier_virtual_ip") or srv.get("zerotier_virtual_ip") or "").strip()
                if rem_ip:
                    logger_manager.log_info(f"[api/server/ssh_terminal] Host WAN/Domain '{host}' terdeteksi -> Failover target SSH dialihkan ke Remote Virtual IP ({rem_ip}:{port})")
                    host = rem_ip

            # v4.5.1 / v4.6.5 Beta: Resolusi akun SSH eksplisit > tersimpan per server > kredensial profil aktif
            req_user = (body.get("user") or "").strip()
            user = ""
            if req_user:
                user = req_user
            elif srv:
                user = (srv.get("ssh_user") or "").strip()
                if not user:
                    active_p = srv.get("active_profile", "")
                    creds = srv.get("credentials", {})
                    if active_p and isinstance(creds, dict) and active_p in creds:
                        user = (creds[active_p].get("username") or "").strip()
                if not user:
                    user = (srv.get("default_user") or srv.get("username") or "").strip()
            if not user:
                user = "casaos"

            if not user or user.startswith("-") or not re.match(r"^[A-Za-z0-9._-]+$", user):
                self._send_json(
                    {
                        "status": "error",
                        "success": False,
                        "error": "Username SSH hanya boleh berisi huruf, angka, titik (.), garis bawah (_), atau tanda hubung (-), dan tidak boleh diawali tanda hubung (-).",
                    },
                    status=400,
                )
                return

            if not host or host.startswith("-") or not re.match(r"^[A-Za-z0-9._:-]+$", host):
                self._send_json(
                    {"status": "error", "success": False, "error": "Host / IP SSH tidak valid."},
                    status=400,
                )
                return

            save_ssh_user = bool(body.get("saveSshUser", True))
            if srv is not None and req_user and save_ssh_user:
                if (srv.get("ssh_user") or "").strip() != user:
                    srv["ssh_user"] = user
                    config_manager.save_config(cfg)

            ssh_cmd = f"ssh -p {port} {user}@{host}" if port != 22 else f"ssh {user}@{host}"
            launched = False
            try:
                ps_cmd = [
                    "powershell.exe",
                    "-NoExit",
                    "-Command",
                    f'Write-Host "Menghubungkan Terminal SSH ke Server ({user}@{host}:{port})..." -ForegroundColor Green; {ssh_cmd}'
                ]
                subprocess.Popen(ps_cmd)
                launched = True
            except Exception as te:
                logger_manager.log_debug(f"[api/server/ssh_terminal] Gagal meluncurkan terminal: {te}")
            self._send_json({"status": "ok", "success": True, "command": ssh_cmd, "host": host, "user": user, "port": port, "launched": launched})
            return

        if path == "/api/vm/open_window":
            target_url = (body.get("url") or "").strip()
            win_title = (body.get("title") or body.get("name") or "MyServer VM Screen").strip()
            vm_id = (body.get("vmId") or body.get("id") or "vm_default").strip()
            if target_url:
                success, msg = spawn_app_window(target_url, win_title, vm_id=vm_id, force_window=True)
                self._send_json({"success": success, "message": msg, "url": target_url, "title": win_title, "vmId": vm_id})
            else:
                self._send_json({"success": False, "message": "URL layar virtual kosong"}, status=400)
            return

        # --- Endpoints InstaBox & Antigravity Remote (v4.4.0 Beta) ---
        if path == "/api/instabox/vms/add":
            if instabox_manager:
                new_vm = instabox_manager.InstaBoxManager.add_vm(body)
                self._send_json({"status": "ok", "vm": new_vm})
            else:
                self._send_json({"status": "error", "message": "instabox_manager not available"}, status=500)
            return

        if path == "/api/instabox/vms/update":
            vm_id = body.get("id")
            if instabox_manager and vm_id:
                upd_vm = instabox_manager.InstaBoxManager.update_vm(vm_id, body)
                self._send_json({"status": "ok", "vm": upd_vm})
            else:
                self._send_json({"status": "error", "message": "VM ID missing or instabox_manager not available"}, status=400)
            return

        if path == "/api/instabox/vms/delete":
            vm_id = body.get("id")
            if instabox_manager and vm_id:
                ok = instabox_manager.InstaBoxManager.delete_vm(vm_id)
                self._send_json({"status": "ok", "success": ok})
            else:
                self._send_json({"status": "error", "message": "VM ID missing or instabox_manager not available"}, status=400)
            return

        if path in ("/api/instabox/wake", "/api/instabox/pause"):
            action_type = "resume" if path == "/api/instabox/wake" else "suspend"
            action_name = "dibangunkan" if action_type == "resume" else "ditidurkan"
            new_status = "running" if action_type == "resume" else "sleeping"

            vm_id = body.get("id") or body.get("vmId")
            api_key = (body.get("apiKey") or "").strip()
            machine_id = (body.get("machineId") or "").strip()
            vm_name = (body.get("vmName") or body.get("name") or "").strip()

            cfg = config_manager.load_or_create_config() if config_manager else {}
            all_vms = (cfg.get("vms", []) or []) + (cfg.get("instabox_vms", []) or [])

            # Isolasi: VM scope server dieksekusi oleh backend ZimaOS, bukan dari PC ini
            req_scope = str(body.get("scope") or "").strip().lower()
            req_server_id = (body.get("serverId") or "").strip() or None
            if _find_server_vm(cfg, vm_id) or req_scope == "server" or bool(req_server_id):
                srv_action = "wake" if action_type == "resume" else "sleep"
                patch_data = {"status": new_status}
                if new_status != "running":
                    patch_data["runtimeMinutes"] = 0
                _record_recent_vm_mutation(vm_id, patch_data, ttl=15.0)
                ok, data, code = _proxy_server_vm_action(cfg, vm_id, srv_action, target_server_id=req_server_id)
                if ok:
                    for v in cfg.get("vms", []):
                        if isinstance(v, dict) and v.get("id") == vm_id:
                            v["status"] = new_status
                            if new_status != "running":
                                v["runtimeMinutes"] = 0
                    if config_manager:
                        _save_config_with_encrypted_secrets(cfg)
                    self._send_json({
                        "status": "ok",
                        "message": f"VM berhasil {action_name} (dieksekusi oleh server).",
                        "vmStatus": new_status,
                        "machineId": machine_id,
                        "executedBy": "server",
                        "result": data,
                    })
                else:
                    with _recent_vm_mutations_lock:
                        _recent_vm_mutations.pop(vm_id, None)
                    self._send_json({"status": "error", "message": str(data)}, status=code)
                return

            # Cari kredensial dari config jika tidak dikirim dari frontend
            if (not api_key or not machine_id) and vm_id:
                for v in all_vms:
                    if isinstance(v, dict) and v.get("id") == vm_id:
                        api_key = api_key or _dec_api_secret(v.get("apiKey", ""))
                        machine_id = machine_id or v.get("machineId", "")
                        vm_name = vm_name or v.get("name", "")
                        break

            # Jika apiKey masih kosong, ambil dari VM manapun yang memilikinya
            if not api_key:
                for v in all_vms:
                    if isinstance(v, dict) and v.get("apiKey"):
                        api_key = _dec_api_secret(v.get("apiKey"))
                        break

            if not api_key:
                self._send_json({"status": "error", "message": "API Key InstaBox belum diisi."}, status=400)
                return

            # Jika machine_id belum ada, temukan via list machines API
            if not machine_id:
                try:
                    m_req = urllib.request.Request("https://api.instabox.sh/v1/machines", headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
                    with urllib.request.urlopen(m_req, timeout=8) as m_resp:
                        raw_data = m_resp.read()
                        m_list = json.loads(raw_data.decode("utf-8")).get("machines", [])
                        if m_list:
                            if vm_name:
                                norm_target = re.sub(r"[^a-z0-9]", "", vm_name.lower())
                                for m in m_list:
                                    mn = m.get("name", "")
                                    if mn and (norm_target in re.sub(r"[^a-z0-9]", "", mn.lower()) or re.sub(r"[^a-z0-9]", "", mn.lower()) in norm_target):
                                        machine_id = m.get("id")
                                        break
                            if not machine_id:
                                machine_id = m_list[0].get("id")
                except Exception as me:
                    logger_manager.log_warning(f"[InstaBox {action_type}] Gagal auto-resolve machineId: {me}")

            if not machine_id:
                self._send_json({"status": "error", "message": "Machine ID InstaBox tidak ditemukan di akun ini."}, status=400)
                return

            req_url = f"https://api.instabox.sh/v1/machines/{machine_id}/{action_type}"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Idempotency-Key": str(uuid.uuid4())
            }
            try:
                if action_type == "suspend":
                    try:
                        _instabox_release_lease(api_key, machine_id, vm_id)
                    except Exception:
                        pass
                req = urllib.request.Request(req_url, data=b"{}", headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw_b = resp.read()
                    resp_data = json.loads(raw_b.decode("utf-8")) if raw_b else {"status": "ok"}

                if vm_id:
                    patch_data = {"status": new_status, "machineId": machine_id}
                    if new_status != "running":
                        patch_data["runtimeMinutes"] = 0
                    _record_recent_vm_mutation(vm_id, patch_data, ttl=15.0)

                # Update status secara persisten di config
                changed = False
                ka_enabled_local = False
                for v in cfg.get("vms", []):
                    if isinstance(v, dict) and (v.get("id") == vm_id or v.get("machineId") == machine_id):
                        v["status"] = new_status
                        v["machineId"] = machine_id
                        v["apiKey"] = api_key
                        ka_enabled_local = ka_enabled_local or bool(v.get("keepAliveEnabled"))
                        if new_status != "running":
                            v["runtimeMinutes"] = 0
                            v["sleepingSince"] = int(time.time() * 1000)
                        else:
                            v.pop("sleepingSince", None)
                        v["lastActive"] = "Just now" if new_status == "running" else "Sleeping"
                        changed = True
                if changed and config_manager:
                    _save_config_with_encrypted_secrets(cfg)
                if action_type == "resume" and ka_enabled_local:
                    threading.Thread(
                        target=_instabox_maintain_keepalive,
                        args=(api_key, machine_id, vm_id or machine_id, True),
                        daemon=True,
                    ).start()

                self._send_json({
                    "status": "ok",
                    "message": f"VM berhasil {action_name}.",
                    "vmStatus": new_status,
                    "machineId": machine_id,
                    "result": resp_data
                })
            except urllib.error.HTTPError as he:
                err_txt = he.read().decode("utf-8") if hasattr(he, "read") else ""
                self._send_json({"status": "error", "message": f"InstaBox API HTTP {he.code}: {err_txt}", "code": he.code}, status=he.code)
            except Exception as ex:
                self._send_json({"status": "error", "message": f"Gagal mengeksekusi {action_type}: {ex}"}, status=500)
            return

        if path == "/api/instabox/preflight_launch":
            vm_id = body.get("id")
            target_port = body.get("target_port") or body.get("port") or 8080
            if instabox_manager and vm_id:
                res = instabox_manager.InstaBoxManager.preflight_launch(vm_id, target_port=target_port)
                self._send_json(res)
            else:
                self._send_json({"status": "error", "message": "VM ID missing or instabox_manager not available"}, status=400)
            return

        if path == "/api/instabox/smart_reset":
            api_key = (body.get("apiKey") or "").strip()
            machine_id = (body.get("machineId") or "").strip()
            vm_id = body.get("id") or body.get("vmId")
            _sr_cfg = config_manager.load_or_create_config() if config_manager else {}
            _sr_scope = str(body.get("scope") or "").strip().lower()
            _sr_srv_id = (body.get("serverId") or "").strip() or None
            if _find_server_vm(_sr_cfg, vm_id) or _sr_scope == "server" or bool(_sr_srv_id):
                _record_recent_vm_mutation(vm_id, {"status": "running", "runtimeMinutes": 0, "_lastResetAt": time.time()}, ttl=25.0)
                ok, data, code = _proxy_server_vm_action(_sr_cfg, vm_id, "smart-reset", timeout=60.0, target_server_id=_sr_srv_id)
                if ok:
                    for v in _sr_cfg.get("vms", []):
                        if isinstance(v, dict) and v.get("id") == vm_id:
                            v["status"] = "running"
                            v["runtimeMinutes"] = 0
                    if config_manager:
                        config_manager.save_config(_sr_cfg)
                    self._send_json({"success": True, "status": "ok", "executedBy": "server",
                                     "message": "Smart reset dieksekusi oleh server ZimaOS.", "result": data})
                else:
                    with _recent_vm_mutations_lock:
                        _recent_vm_mutations.pop(vm_id, None)
                    self._send_json({"success": False, "status": "error", "error": str(data), "message": str(data)}, status=code)
                return
            if not machine_id and vm_id:
                for v in _sr_cfg.get("vms", []):
                    if isinstance(v, dict) and v.get("id") == vm_id:
                        machine_id = machine_id or v.get("machineId", "")
                        api_key = api_key or _dec_api_secret(v.get("apiKey", ""))
                        break
            if not machine_id and instabox_manager and vm_id:
                vm_rec = instabox_manager.InstaBoxManager.get_vm(vm_id)
                if vm_rec:
                    machine_id = vm_rec.get("machineId", "")
                    api_key = api_key or _dec_api_secret(vm_rec.get("apiKey", ""))

            if machine_id and api_key:
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Idempotency-Key": str(uuid.uuid4())
                }
                try:
                    p_req = urllib.request.Request(f"https://api.instabox.sh/v1/machines/{machine_id}/suspend", data=b"{}", headers=headers, method="POST")
                    urllib.request.urlopen(p_req, timeout=10)
                    time.sleep(3)
                    r_req = urllib.request.Request(f"https://api.instabox.sh/v1/machines/{machine_id}/resume", data=b"{}", headers=headers, method="POST")
                    urllib.request.urlopen(r_req, timeout=10)
                    if vm_id:
                        _record_recent_vm_mutation(vm_id, {"status": "running", "runtimeMinutes": 0, "_lastResetAt": time.time()}, ttl=25.0)
                        for v in _sr_cfg.get("vms", []):
                            if isinstance(v, dict) and v.get("id") == vm_id:
                                v["status"] = "running"
                                v["runtimeMinutes"] = 0
                        if config_manager:
                            config_manager.save_config(_sr_cfg)
                    self._send_json({"success": True, "status": "ok", "message": "Time limit 8 jam berhasil direset ke 0."})
                    return
                except Exception as ex:
                    self._send_json({"success": False, "error": str(ex)})
                    return
            elif instabox_manager and vm_id:
                res = instabox_manager.InstaBoxManager.smart_anti_cooldown_reset(vm_id)
                self._send_json(res)
                return
            else:
                self._send_json({"status": "error", "message": "Machine ID / API Key missing"}, status=400)
                return

        if path == "/api/instabox/sync":
            _sy_vm_id = (body.get("vmId") or "").strip()
            _sy_cfg = config_manager.load_or_create_config() if config_manager else {}
            _sy_scope = str(body.get("scope") or "").strip().lower()
            _sy_srv_id = (body.get("serverId") or "").strip() or None
            if _find_server_vm(_sy_cfg, _sy_vm_id) or _sy_scope == "server" or bool(_sy_srv_id):
                ok, data, code = _proxy_server_vm_action(_sy_cfg, _sy_vm_id, "sync", timeout=20.0, target_server_id=_sy_srv_id)
                if ok and isinstance(data, dict):
                    _apply_recent_vm_mutation(data)
                    st = str(data.get("status") or "").lower()
                    self._send_json({
                        "success": True,
                        "executedBy": "server",
                        "state": "running" if st == "running" else "suspended",
                        "machineId": data.get("machineId") or data.get("machine_id"),
                        "runtimeMinutes": data.get("runtimeMinutes", data.get("runtime_minutes", 0)),
                        "maxRuntimeMinutes": data.get("maxRuntimeMinutes", 480),
                        "sshHost": data.get("sshHost") or "ssh.instabox.sh",
                        "sshPort": data.get("sshPort") or 2222,
                        "sshUser": data.get("sshUser"),
                        "telemetry": data.get("telemetry"),
                    })
                else:
                    self._send_json({"success": False, "error": str(data)})
                return
            api_key = (body.get("apiKey") or "").strip()
            vm_name = (body.get("vmName") or "").strip()
            machine_id = (body.get("machineId") or "").strip()
            vm_id = (body.get("vmId") or "").strip()
            existing_local_vm = next((v for v in (_sy_cfg.get("vms", []) or []) if isinstance(v, dict) and v.get("id") == vm_id), None)
            if not api_key and existing_local_vm:
                api_key = _dec_api_secret(existing_local_vm.get("apiKey", ""))
                machine_id = machine_id or existing_local_vm.get("machineId", "")
                vm_name = vm_name or existing_local_vm.get("name", "")
            if not api_key and instabox_manager and vm_id:
                vm_rec = instabox_manager.InstaBoxManager.get_vm(vm_id)
                if vm_rec:
                    api_key = _dec_api_secret(vm_rec.get("apiKey", ""))
                    machine_id = machine_id or vm_rec.get("machineId", "")
                    vm_name = vm_name or vm_rec.get("name", "")

            if not api_key:
                self._send_json({"success": False, "error": "API Key InstaBox belum diisi."})
                return

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "MyServer-Companion/4.4.4"
            }
            try:
                # 1. Fetch machines list from https://api.instabox.sh/v1/machines
                req = urllib.request.Request("https://api.instabox.sh/v1/machines", headers=headers)
                with urllib.request.urlopen(req, timeout=10) as resp:
                    m_data = json.loads(resp.read().decode())
                    machines = m_data.get("machines", [])
                    if not machines:
                        self._send_json({"success": False, "error": "Tidak ada microVM ditemukan di akun InstaBox ini."})
                        return

                    target = None
                    if machine_id:
                        target = next((m for m in machines if m.get("id") == machine_id), None)
                    if not target and vm_name:
                        target = next((m for m in machines if m.get("name", "").strip().lower() == vm_name.strip().lower()), None)
                    if not target and vm_name:
                        target = next((m for m in machines if vm_name.strip().lower() in m.get("name", "").strip().lower() or m.get("name", "").strip().lower() in vm_name.strip().lower()), None)
                    if not target and vm_name:
                        s_vm = re.sub(r'[^a-z0-9]', '', vm_name.lower())
                        target = next((m for m in machines if s_vm and (s_vm in re.sub(r'[^a-z0-9]', '', m.get("name", "").lower()) or re.sub(r'[^a-z0-9]', '', m.get("name", "").lower()) in s_vm)), None)
                    if not target:
                        target = next((m for m in machines if str(m.get("state", "")).lower() == "running"), machines[0])

                    mid = target.get("id")

                    # Ambil detail mesin /v1/machines/{mid} jika runStartedAt tidak ada di list item
                    if mid and not (target.get("runStartedAt") or target.get("currentRunSeconds")):
                        try:
                            d_req = urllib.request.Request(f"https://api.instabox.sh/v1/machines/{mid}", headers=headers)
                            with urllib.request.urlopen(d_req, timeout=6) as d_resp:
                                d_raw = json.loads(d_resp.read().decode())
                                d_obj = d_raw.get("machine") if isinstance(d_raw.get("machine"), dict) else d_raw
                                if isinstance(d_obj, dict):
                                    target = {**target, **d_obj}
                        except Exception:
                            pass

                    state = str(target.get("state") or target.get("status") or "running").lower()
                    desired = str(target.get("desiredState") or "").lower()
                    if desired == "running" and state in ("starting", "resuming", "waking", "provisioning"):
                        state = "running"
                    elif desired == "suspended" and state in ("suspending", "stopping"):
                        state = "suspended"

                    # Hormati recent mutation lock jika user baru saja klik Wake/Sleep/Reset
                    with _recent_vm_mutations_lock:
                        _mut_raw = _recent_vm_mutations.get(vm_id) if vm_id else None
                        mut_entry = (
                            {"expires_at": _mut_raw.get("expires_at", 0), "patch": dict(_mut_raw.get("patch") or {})}
                            if isinstance(_mut_raw, dict)
                            else None
                        )
                    last_reset_at = None
                    if mut_entry and time.time() < mut_entry.get("expires_at", 0):
                        mpatch = mut_entry.get("patch") or {}
                        if mpatch.get("status") == "running":
                            state = "running"
                        elif mpatch.get("status") in ("sleeping", "stopped"):
                            state = "suspended"
                        if mpatch.get("_lastResetAt"):
                            last_reset_at = float(mpatch["_lastResetAt"])

                    is_running = state in ("running", "active")

                    raw_max_run = target.get("maxRunMinutes")
                    if raw_max_run is not None:
                        try:
                            max_run_int = int(raw_max_run)
                            max_run_mins = -1 if max_run_int < 0 else max(1, max_run_int)
                        except Exception:
                            max_run_mins = 480
                    else:
                        max_run_mins = 480

                    # v4.5.2+ Beta: Ekstraksi durasi runtime riil dari seluruh kemungkinan field InstaBox
                    runtime_mins = 0
                    if is_running:
                        if last_reset_at and (time.time() - last_reset_at < 25.0):
                            runtime_mins = 0
                        else:
                            run_secs = target.get("currentRunSeconds") or target.get("uptimeSeconds") or target.get("runDurationSeconds")
                            run_started_at = target.get("runStartedAt") or target.get("startedAt")
                            if run_started_at:
                                try:
                                    clean_iso = str(run_started_at).replace("Z", "+00:00")
                                    dt = datetime.datetime.fromisoformat(clean_iso)
                                    if dt.tzinfo is None:
                                        dt = dt.replace(tzinfo=datetime.timezone.utc)
                                    if last_reset_at:
                                        reset_dt = datetime.datetime.fromtimestamp(last_reset_at, tz=datetime.timezone.utc)
                                        if reset_dt > dt:
                                            dt = reset_dt
                                    now = datetime.datetime.now(datetime.timezone.utc)
                                    raw_mins = max(0, int((now - dt).total_seconds() / 60))
                                    runtime_mins = min(max_run_mins, raw_mins) if max_run_mins > 0 else raw_mins
                                except Exception:
                                    runtime_mins = int((existing_local_vm or {}).get("runtimeMinutes") or 0)
                            elif run_secs and run_secs > 0:
                                raw_mins = max(0, int(run_secs // 60))
                                runtime_mins = min(max_run_mins, raw_mins) if max_run_mins > 0 else raw_mins
                            else:
                                # Pertahankan runtimeMinutes sebelumnya jika API tidak mengembalikan runStartedAt
                                runtime_mins = int((existing_local_vm or {}).get("runtimeMinutes") or 0)

                    # 2. Spec fallback for RAM and Disk sizing
                    spec = target.get("spec") or {}
                    spec_mem_mib = spec.get("memMiB")
                    spec_disk_gib = (spec.get("persistentDiskGiB") or 0) + (spec.get("rootDiskGiB") or 0)

                    # 3. Fetch metrics for CPU %, RAM, Disk
                    metrics_res = {
                        "cpuPct": None,
                        "ramUsedBytes": None,
                        "ramTotalBytes": spec_mem_mib * 1024 * 1024 if spec_mem_mib else None,
                        "diskUsedBytes": None,
                        "diskTotalBytes": spec_disk_gib * (1024**3) if spec_disk_gib > 0 else None
                    }
                    try:
                        m_req = urllib.request.Request(f"https://api.instabox.sh/v1/machines/{mid}/metrics", headers=headers)
                        with urllib.request.urlopen(m_req, timeout=6) as m_resp:
                            m_raw = json.loads(m_resp.read().decode())
                            samples = m_raw.get("metrics", [])
                            disk_info = m_raw.get("disk", {})
                            if samples:
                                latest = samples[-1]
                                cpu_val = latest.get("cpuUsedPct") if latest.get("cpuUsedPct") is not None else latest.get("cpuPct")
                                if cpu_val is not None:
                                    metrics_res["cpuPct"] = round(float(cpu_val), 1)

                                mem_used = latest.get("memUsed") if latest.get("memUsed") is not None else latest.get("memoryUsedBytes")
                                if mem_used is not None:
                                    metrics_res["ramUsedBytes"] = mem_used

                                mem_total = latest.get("memTotal") if latest.get("memTotal") is not None else latest.get("memoryTotalBytes")
                                if mem_total:
                                    metrics_res["ramTotalBytes"] = mem_total

                                if latest.get("diskUsed") is not None:
                                    metrics_res["diskUsedBytes"] = latest.get("diskUsed")
                                if latest.get("diskTotal") is not None:
                                    metrics_res["diskTotalBytes"] = latest.get("diskTotal")

                            if disk_info and isinstance(disk_info, dict):
                                filesystems = disk_info.get("filesystems", [])
                                if filesystems:
                                    tot_used = sum(fs.get("usedBytes", 0) for fs in filesystems if fs.get("usedBytes"))
                                    tot_size = sum(fs.get("sizeBytes", 0) for fs in filesystems if fs.get("sizeBytes"))
                                    if tot_used > 0:
                                        metrics_res["diskUsedBytes"] = tot_used
                                    if tot_size > 0:
                                        metrics_res["diskTotalBytes"] = tot_size
                                elif disk_info.get("usedBytes"):
                                    metrics_res["diskUsedBytes"] = disk_info.get("usedBytes")
                                    if disk_info.get("totalBytes"):
                                        metrics_res["diskTotalBytes"] = disk_info.get("totalBytes")
                    except Exception as me:
                        logger_manager.log_warning(f"[InstaBox] Gagal mengambil metrics VM {mid}: {me}")

                    # Jika mesin dalam kondisi tidur/suspended, metrik aktif tidak valid (CPU 0/kosong)
                    if not is_running:
                        metrics_res["cpuPct"] = None
                        metrics_res["ramUsedBytes"] = None
                        metrics_res["diskUsedBytes"] = None

                    # 4. Connection Info for host / port / username
                    conn_host = "ssh.instabox.sh"
                    conn_port = 2222
                    conn_user = None
                    try:
                        ci_req = urllib.request.Request(f"https://api.instabox.sh/v1/machines/{mid}/connection-info", headers=headers)
                        with urllib.request.urlopen(ci_req, timeout=5) as ci_resp:
                            ci_data = json.loads(ci_resp.read().decode())
                            conn_host = ci_data.get("host") or conn_host
                            conn_port = ci_data.get("port") or conn_port
                            conn_user = ci_data.get("username") or ci_data.get("user")
                    except Exception:
                        pass

                    # Simpan hasil sinkronisasi ke cfg["vms"] agar loadVms (polling 4s) tidak menimpa runtimeMinutes ke 0!
                    with _deleted_vms_tombstone_lock:
                        _not_tomb = _deleted_vms_tombstone.get(vm_id, 0) <= time.time()
                    if existing_local_vm and config_manager and _not_tomb:
                        existing_local_vm["machineId"] = mid
                        existing_local_vm["status"] = "running" if is_running else "sleeping"
                        existing_local_vm["runtimeMinutes"] = runtime_mins
                        existing_local_vm["maxRuntimeMinutes"] = max_run_mins
                        existing_local_vm["sshHost"] = conn_host or "ssh.instabox.sh"
                        existing_local_vm["sshPort"] = conn_port or 2222
                        existing_local_vm["sshUser"] = conn_user or mid
                        existing_local_vm["telemetry"] = metrics_res
                        _save_config_with_encrypted_secrets(_sy_cfg)

                    self._send_json({
                        "success": True,
                        "machineId": mid,
                        "machineName": target.get("name"),
                        "state": state,
                        "runtimeMinutes": runtime_mins,
                        "maxRuntimeMinutes": max_run_mins,
                        "idleTimeoutMinutes": int(target.get("autoSuspendAfterSeconds", 1800) / 60),
                        "screenUrl": f"https://dashboard.instabox.sh/machines/{mid}",
                        "sshHost": conn_host or "ssh.instabox.sh",
                        "sshPort": conn_port or 2222,
                        "sshUser": conn_user or mid,
                        "telemetry": metrics_res
                    })
                    return
            except urllib.error.HTTPError as he:
                self._send_json({"success": False, "error": f"InstaBox API Error ({he.code}): {he.reason}"})
                return
            except Exception as ex:
                self._send_json({"success": False, "error": f"Koneksi InstaBox gagal: {ex}"})
                return

        # --- Endpoints EasyTier & Remote Mesh Network ---
        if path in ("/api/easytier/status", "/api/easytier_status"):
            if easytier_manager:
                mgr = easytier_manager.get_easytier_manager()
                status = mgr.get_status_overview()
                self._send_json({"success": True, "data": status, **status})
            else:
                self._send_json({"success": False, "running": False, "error": "easytier_manager not available", "data": {"running": False}})
            return

        if path in ("/api/easytier/peers", "/api/easytier_peers"):
            if easytier_manager:
                mgr = easytier_manager.get_easytier_manager()
                self._send_json({"peers": mgr.get_peers()})
            else:
                self._send_json({"peers": []})
            return

        if path in ("/api/easytier/start", "/api/easytier_start"):
            if not easytier_manager:
                self._send_json({"success": False, "message": "easytier_manager tidak tersedia"})
                return
            remote_id = (body.get("remote_id") or body.get("remoteId") or "").strip().lower()
            net_name = body.get("network_name") or body.get("networkName") or ""
            net_secret = body.get("network_secret") or body.get("networkSecret") or ""
            ipv4 = body.get("ipv4") or ""
            peers = body.get("peers") or []
            use_no_tun = bool(body.get("use_no_tun") or body.get("useNoTun", False))
            ext_node = body.get("external_node") or body.get("externalNode") or ""

            cfg = config_manager.load_or_create_config()
            srv = config_manager.get_active_server(cfg) or {}

            # Jika remote_id tidak dikirim, fallback ke Remote ID server aktif
            if not remote_id and not net_name:
                remote_id = (srv.get("zerotier_network_id") or srv.get("remote_id") or "").strip().lower()

            if remote_id:
                # Jika user memasukkan remote_id manual (misal setup baru beda jaringan), sinkronkan ke server aktif
                cur_nwid = (srv.get("zerotier_network_id") or srv.get("remote_id") or "").strip().lower()
                if remote_id != cur_nwid:
                    srv["zerotier_network_id"] = remote_id
                    srv["remote_id"] = remote_id
                params = easytier_manager.derive_easytier_params(remote_id)
                net_name = params["network_name"]
                net_secret = params["network_secret"]

            # Simpan ke config.json
            if "easytier" not in cfg:
                cfg["easytier"] = {}
            if remote_id:
                cfg["easytier"]["remote_id"] = remote_id
            cfg["easytier"]["network_name"] = net_name
            cfg["easytier"]["network_secret"] = net_secret
            cfg["easytier"]["ipv4"] = ipv4
            cfg["easytier"]["enabled"] = True
            config_manager.save_config(cfg)

            mgr = easytier_manager.get_easytier_manager()
            ok, msg = mgr.start_easytier(
                network_name=net_name,
                network_secret=net_secret,
                ipv4=ipv4,
                peers=peers,
                use_no_tun=use_no_tun,
                external_node=ext_node,
                remote_id=remote_id,
            )
            self._send_json({"success": ok, "message": msg, "status": mgr.get_status_overview()})
            return

        if path in ("/api/easytier/stop", "/api/easytier_stop"):
            if easytier_manager:
                cfg = config_manager.load_or_create_config()
                if "easytier" in cfg:
                    cfg["easytier"]["enabled"] = False
                    config_manager.save_config(cfg)
                _unmount_myserver_smb_drives(
                    reason="easytier_stop",
                    cfg=cfg,
                    include_easytier_subnet=True,
                    easytier_only=True,
                )
                smb_mount_manager.invalidate_smb_host_cache()
                mgr = easytier_manager.get_easytier_manager()
                ok, msg = mgr.stop_easytier()
                try:
                    refresh_drives_cache_immediately()
                except Exception:
                    pass
                self._send_json({"success": ok, "message": msg, "status": mgr.get_status_overview()})
            else:
                self._send_json({"success": False, "message": "easytier_manager tidak tersedia"})
            return

        if path in ("/api/remote/status", "/api/remote_status"):
            et_status = easytier_manager.get_easytier_manager().get_status_overview() if easytier_manager else {"running": False}
            zt_client = zerotier_manager.ZeroTierClient() if "zerotier_manager" in globals() else None
            zt_node = zt_client.get_node_status() if zt_client else {"online": False}
            zt_nets = zt_client.get_joined_networks() if (zt_client and zt_node.get("online")) else []

            active_engine = "none"
            if et_status.get("running"):
                active_engine = "easytier"
            elif zt_node.get("online") and len(zt_nets) > 0:
                active_engine = "zerotier"

            self._send_json({
                "activeEngine": active_engine,
                "easytier": et_status,
                "zerotier": {
                    "running": zt_node.get("online", False),
                    "nodeId": zt_node.get("address", ""),
                    "version": zt_node.get("version", ""),
                    "networks": zt_nets,
                }
            })
            return

        if path == "/api/check_for_update":
            update_res = check_github_update_core()
            self._send_json(update_res)
            return

        if False and path == "/api/check_for_update_legacy":
            cfg = config_manager.load_or_create_config()
            repo_slug = cfg.get("github_repo", "Gibranibang/My-Server-beta")
            url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
            headers = {
                "User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}",
                "Accept": "application/vnd.github.v3+json"
            }
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=6) as resp:
                    rel_data = json.loads(resp.read().decode("utf-8"))
                    tag = rel_data.get("tag_name", "").lstrip("v").strip()
                    
                    def _parse_ver(v_str):
                        parts = re.findall(r"\d+", v_str)
                        return tuple(map(int, parts)) if parts else (0, 0, 0)
                    
                    remote_ver = _parse_ver(tag)
                    curr_ver = _parse_ver(APP_VERSION_NUMBER)
                    
                    if remote_ver > curr_ver:
                        download_url = rel_data.get("html_url", "")
                        for asset in rel_data.get("assets", []):
                            aname = asset.get("name", "").lower()
                            if aname.endswith("-setup.exe") or aname.endswith(".exe") or aname.endswith(".zip"):
                                download_url = asset.get("browser_download_url", download_url)
                                break
                        self._send_json({
                            "upToDate": False,
                            "version": tag,
                            "currentVersion": APP_VERSION_NUMBER,
                            "htmlUrl": rel_data.get("html_url", ""),
                            "downloadUrl": download_url,
                            "name": rel_data.get("name", f"MyServer v{tag}"),
                            "body": rel_data.get("body", "")
                        })
                        return
                    else:
                        self._send_json({
                            "upToDate": True,
                            "version": APP_VERSION_NUMBER,
                            "currentVersion": APP_VERSION_NUMBER,
                            "message": "Aplikasi sudah menggunakan versi terbaru."
                        })
                        return
            except urllib.error.HTTPError as he:
                if he.code == 404:
                    self._send_json({
                        "upToDate": True,
                        "version": APP_VERSION_NUMBER,
                        "currentVersion": APP_VERSION_NUMBER,
                        "message": "Aplikasi sudah menggunakan versi terbaru (Belum ada rilis baru di GitHub)."
                    })
                    return
                self._send_json({
                    "upToDate": True,
                    "version": APP_VERSION_NUMBER,
                    "warning": f"HTTP {he.code}: {he.reason}"
                })
                return
            except Exception as ex:
                self._send_json({
                    "upToDate": True,
                    "version": APP_VERSION_NUMBER,
                    "warning": f"Gagal menghubungi GitHub: {str(ex)}"
                })
                return

        if path == "/api/copy_log":
            log_text = logger_manager.get_recent_log_summary(100) if hasattr(logger_manager, "get_recent_log_summary") else "No logs"
            try:
                subprocess.Popen(
                    ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Set-Clipboard -Value $input"],
                    stdin=subprocess.PIPE,
                    creationflags=0x08000000
                ).communicate(input=log_text.encode("utf-8"))
            except Exception:
                pass
            self._send_json({"success": True, "log": log_text})
            return

        
        if path == "/api/get_log_directory":
            self._send_json(logger_manager.get_log_status() if hasattr(logger_manager, "get_log_status") else {"logDirectory": "", "defaultDirectory": "", "isCustom": False})
            return

        if path == "/api/choose_log_folder":
            chosen = dialog_helper.prompt_choose_folder("Pilih Folder Penyimpanan Log MyServer") if hasattr(dialog_helper, "prompt_choose_folder") else None
            if chosen:
                res = logger_manager.set_configured_log_dir(chosen) if hasattr(logger_manager, "set_configured_log_dir") else {"success": False, "error": "LoggerManager not ready"}
                self._send_json(res)
            else:
                self._send_json({"success": False, "cancelled": True})
            return

        if path == "/api/reset_log_directory":
            res = logger_manager.reset_log_dir_to_default() if hasattr(logger_manager, "reset_log_dir_to_default") else {"success": False, "error": "LoggerManager not ready"}
            self._send_json(res)
            return

        if path == "/api/save_log_as":
            target_path = dialog_helper.prompt_save_log() if hasattr(dialog_helper, "prompt_save_log") else None
            if not target_path:
                self._send_json({"cancelled": True})
                return
            src_log = logger_manager.get_log_file_path() if hasattr(logger_manager, "get_log_file_path") else ""
            if src_log and os.path.exists(src_log):
                try:
                    shutil.copy2(src_log, target_path)
                    self._send_json({"success": True, "path": target_path})
                    return
                except Exception as e:
                    self._send_json({"success": False, "error": str(e)})
                    return
            else:
                try:
                    with open(target_path, "w", encoding="utf-8") as f:
                        f.write(logger_manager.get_recent_log_summary(100) if hasattr(logger_manager, "get_recent_log_summary") else "")
                    self._send_json({"success": True, "path": target_path})
                    return
                except Exception as e:
                    self._send_json({"success": False, "error": str(e)})
                    return















        if path == "/api/open_changelog":







            changelog_manager.open_changelog_window() if hasattr(changelog_manager, "open_changelog_window") else None







            self._send_json({"success": True})







            return















        # ----------------------------------------------------------------------







        # SESI 5: Multi-Server, Multi-Route, Profil & ZeroTier







        # ----------------------------------------------------------------------







        if path == "/api/get_server_details":
            self._send_json(get_server_details_data())
            return















        if path == "/api/switch_server":







            server_id = (body.get("serverId") or body.get("arg") or "").strip()







            cfg = config_manager.load_or_create_config()







            servers = cfg.get("servers", [])







            target_srv = next((s for s in servers if s.get("id") == server_id), None)







            if target_srv:
                prev_auth_snap = _get_local_backend_auth_snapshot(cfg)
                cfg["active_server_id"] = server_id
                config_manager.save_config(cfg)
                s_name = target_srv.get("name", "MyServer")
                logger_manager.log_info(f"[CoreService] Server aktif beralih ke: {server_id} ({s_name})")
                switch_epoch = _bump_metrics_switch_epoch(reset_client=True)
                switch_smb_gen = _bump_smb_pipeline_epoch(suppress_auto_sec=12.0)
                clear_smb_mount_failure_cooldown(server_id)
                with _auto_route_smb_lock:
                    _auto_route_smb_tracker["server_id"] = server_id
                    _auto_route_smb_tracker["mounted_host"] = ""
                    _auto_route_smb_tracker["pending_host"] = ""
                    _auto_route_smb_tracker["pending_since_ts"] = 0.0
                smb_mount_manager.clear_smb_share_cache()
                smb_mount_manager.invalidate_smb_host_cache()
                _notify_ecosystem_context_changed(
                    reason="switch_server",
                    prev_snapshot=prev_auth_snap,
                )
                target_smb_cfg = (
                    config_manager.get_server_smb_source_config(target_srv)
                    if hasattr(config_manager, "get_server_smb_source_config")
                    else {}
                )
                target_smb_source = str((target_smb_cfg.get("source") if isinstance(target_smb_cfg, dict) else None) or target_srv.get("smb_source") or "zimaos").strip().lower()
                if target_smb_source not in ("zimaos", "backend"):
                    target_smb_source = "zimaos"

                # Deteksi kebutuhan pergantian jaringan EasyTier untuk dieksekusi di background (non-blocking HTTP response)
                switched_easytier = False
                target_rid = (target_srv.get("remote_id") or target_srv.get("zerotier_network_id") or "").strip().lower()
                target_et_ipv4 = target_srv.get("easytier_client_ipv4") or "10.126.126.2/24"
                r_mode = (target_srv.get("remote_mode") or cfg.get("remote_mode", "auto")).lower()
                if easytier_manager and r_mode in ("auto", "easytier"):
                    try:
                        et_mgr = easytier_manager.get_easytier_manager()
                        cur_rid = (et_mgr.get_remote_id() or "").strip().lower()
                        if target_rid and target_rid != cur_rid and et_mgr.is_running():
                            switched_easytier = True
                    except Exception:
                        switched_easytier = False

                invalidate_active_route_cache()







                with _drives_cache_lock:



                    _cached_live_drives = []







                with _state_lock:



                    _cached_state.update({



                        "server_name": s_name,



                        "is_online": False,



                        "ping_str": "--",



                        "cpu_percent": 0,



                        "ram_percent": 0,



                        "disk_percent": 0,



                        "speed_down": 0,



                        "speed_up": 0,



                        "speed_down_bps": 0,



                        "speed_up_bps": 0,



                        "speed_down_str": "0 B/s",



                        "speed_up_str": "0 B/s",



                        "cpu_temperature": None,



                        "cpu_wattage": 0.0,



                        "ram_used_bytes": 0,



                        "ram_total_bytes": 0,



                        "storage_used_bytes": 0,



                        "storage_total_bytes": 0,



                        "storage_partitions": [],
                        "active_server_id": server_id,
                        "smb_source": target_smb_source,
                        "smb_syncing": True,
                        "smb_sync_reason": "switch_server",
                        "smb_sync_message": f"Menyinkronkan partisi {s_name}...",
                        "telemetry_loading": True,
                    })







                def _trigger_fresh_server_telemetry():



                    try:



                        u, lbl = get_active_resolved_route(cfg, force_refresh=True)



                        parsed = urllib.parse.urlparse(u)



                        ip_str = parsed.hostname or ""



                        route_lbl = "LAN Fisik" if "LAN" in lbl else ("ZeroTier P2P" if "ZeroTier" in lbl else "Domain / Internet")



                        with _state_lock:
                            if _metrics_switch_epoch != switch_epoch:
                                return

                            _cached_state["ip"] = ip_str



                            _cached_state["server_url"] = u.rstrip("/")



                            _cached_state["route_name"] = route_lbl



                        client = get_cached_metrics_client(target_srv, u)



                        if client:



                            m = client.fetch_metrics()



                            if m and m.get("online"):



                                with _state_lock:
                                    if _metrics_switch_epoch != switch_epoch:
                                        return
                                commit_fast_online(m, s_name, u, route_lbl, ip_str, smb_source=target_smb_source)

                            else:

                                with _state_lock:
                                    if _metrics_switch_epoch == switch_epoch:
                                        _cached_state["is_online"] = False
                                        _cached_state["telemetry_loading"] = False



                    except Exception as e:



                        logger_manager.log_debug(f"[CoreService] Trigger fresh server telemetry error: {e}")



                    finally:



                        with _state_lock:
                            if _metrics_switch_epoch == switch_epoch:
                                _cached_state["telemetry_loading"] = False







                threading.Thread(target=_trigger_fresh_server_telemetry, daemon=True).start()



                def _do_server_switch_rebind(
                    expected_sid=server_id,
                    wait_et=switched_easytier,
                    et_rid=target_rid,
                    et_ipv4=target_et_ipv4,
                    expected_gen=switch_smb_gen,
                ):
                    global _cached_live_drives
                    try:
                        if int(expected_gen) != int(_smb_pipeline_gen):
                            return
                        _set_smb_sync_state(True, reason="switch_server", message=f"Melepas partisi lama & menghubungkan {s_name}...")
                        cfg_sw = config_manager.load_or_create_config()
                        _unmount_myserver_smb_drives(
                            reason="switch_server_teardown",
                            cfg=cfg_sw,
                            include_all_servers=True,
                            include_easytier_subnet=True,
                        )
                        smb_mount_manager.clear_smb_share_cache()
                        smb_mount_manager.invalidate_smb_host_cache()
                        try:
                            cleared_drives = _scan_live_drives_now()
                            if int(expected_gen) != int(_smb_pipeline_gen):
                                return
                            with _drives_cache_lock:
                                _cached_live_drives = cleared_drives
                        except Exception:
                            pass

                        if wait_et and et_rid and easytier_manager:
                            if int(expected_gen) != int(_smb_pipeline_gen):
                                return
                            try:
                                et_mgr_bg = easytier_manager.get_easytier_manager()
                                logger_manager.log_info(f"[CoreService] Beralih jaringan EasyTier (async) ke Remote ID target: {et_rid}")
                                et_params = easytier_manager.derive_easytier_params(et_rid)
                                et_mgr_bg.start_easytier(
                                    network_name=et_params["network_name"],
                                    network_secret=et_params["network_secret"],
                                    remote_id=et_rid,
                                    ipv4=et_ipv4,
                                )
                                invalidate_active_route_cache()
                                _clear_backend_http_pool()
                                with _backend_url_cache_lock:
                                    _backend_url_cache.clear()
                            except Exception as et_switch_err:
                                logger_manager.log_error(f"[CoreService] Gagal beralih EasyTier ke server target: {et_switch_err}")

                        # Bila EasyTier baru direstart, beri waktu singkat agar peer route siap sebelum resolve host/shares
                        if wait_et:
                            deadline = time.time() + 3.5
                            while time.time() < deadline:
                                if int(expected_gen) != int(_smb_pipeline_gen):
                                    return
                                c_chk = config_manager.load_or_create_config()
                                s_chk = config_manager.get_active_server(c_chk)
                                if not s_chk or s_chk.get("id") != expected_sid:
                                    return
                                try:
                                    u_chk, _ = get_active_resolved_route(c_chk, force_refresh=True)
                                    h_chk, is_dom_chk, zt_chk = _resolve_smb_route_params(s_chk, u_chk)
                                    if smb_mount_manager.resolve_smb_host(
                                        h_chk,
                                        s_chk.get("connections", []),
                                        is_dom_chk,
                                        zt_chk,
                                        max_age_seconds=0,
                                    ):
                                        break
                                except Exception:
                                    pass
                                time.sleep(0.4)

                        if int(expected_gen) != int(_smb_pipeline_gen):
                            return
                        c_chk2 = config_manager.load_or_create_config()
                        s_chk2 = config_manager.get_active_server(c_chk2)
                        if s_chk2 and s_chk2.get("id") == expected_sid:
                            # pre_unmounted=False: verifikasi aman di dalam _smb_pipeline_lock agar zero leftover drives
                            rebind_storage_pipeline("switch_server", pre_unmounted=False, expected_gen=expected_gen)
                    except Exception as sw_err:
                        logger_manager.log_debug(f"[CoreService] Server switch SMB rebind error: {sw_err}")
                        _set_smb_sync_state(False)

                threading.Thread(target=_do_server_switch_rebind, daemon=True).start()







            self._send_json(get_server_details_data(cfg))







            return















        if path == "/api/switch_route":







            route_id = (body.get("routeId") or body.get("arg") or "").strip()







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            if srv and route_id:







                srv["active_connection"] = route_id







                config_manager.save_config(cfg)







                logger_manager.log_info(f"[CoreService] Rute koneksi dialihkan ke: {route_id}")







                invalidate_active_route_cache()
                route_switch_epoch = _bump_metrics_switch_epoch(reset_client=True)
                _bump_smb_pipeline_epoch(suppress_auto_sec=8.0)
                smb_mount_manager.clear_smb_share_cache()
                smb_mount_manager.invalidate_smb_host_cache()
                _clear_backend_http_pool()
                with _backend_url_cache_lock:
                    _backend_url_cache.clear()
                with _BACKEND_JWT_CACHE_LOCK:
                    _BACKEND_JWT_CACHE.clear()
                _signal_sse_reconnect()
                _PRESENCE_WAKE_EVENT.set()
                try:
                    import remote_input_manager
                    remote_input_manager.notify_connection_changed()
                except Exception:
                    pass
                try:
                    import clipboard_sync_manager
                    clipboard_sync_manager.notify_connection_changed()
                except Exception:
                    pass
                _set_smb_sync_state(True, reason="switch_route", message="Menyinkronkan partisi SMB rute baru...")







                with _drives_cache_lock:



                    _cached_live_drives = []







                # Segera paksakan resolusi rute aktif seketika (force_refresh=True)







                new_u, new_lbl = get_active_resolved_route(cfg, force_refresh=True)







                parsed = urllib.parse.urlparse(new_u)







                ip_str = parsed.hostname or ""







                route_lbl = "LAN Fisik" if "LAN" in new_lbl else ("ZeroTier P2P" if "ZeroTier" in new_lbl else "Domain / Internet")







                with _state_lock:







                    _cached_state["ip"] = ip_str







                    _cached_state["server_url"] = new_u.rstrip("/")







                    _cached_state["route_name"] = route_lbl







                    _cached_state["speed_down"] = 0







                    _cached_state["speed_up"] = 0







                    _cached_state["speed_down_bps"] = 0







                    _cached_state["speed_up_bps"] = 0







                    _cached_state["speed_down_str"] = "0 B/s"







                    _cached_state["speed_up_str"] = "0 B/s"







                    _cached_state["telemetry_loading"] = True







                def _trigger_fresh_route_telemetry():



                    try:



                        client = get_cached_metrics_client(srv, new_u)



                        if client:



                            m = client.fetch_metrics()



                            if m and m.get("online"):



                                with _state_lock:
                                    if _metrics_switch_epoch != route_switch_epoch:
                                        return
                                commit_fast_online(m, srv.get("name", "MyServer"), new_u, route_lbl, ip_str)

                            else:

                                with _state_lock:
                                    if _metrics_switch_epoch == route_switch_epoch:
                                        _cached_state["is_online"] = False
                                        _cached_state["telemetry_loading"] = False



                    except Exception as e:



                        logger_manager.log_debug(f"[CoreService] Trigger fresh route telemetry error: {e}")



                    finally:



                        with _state_lock:
                            if _metrics_switch_epoch == route_switch_epoch:
                                _cached_state["telemetry_loading"] = False







                threading.Thread(target=_trigger_fresh_route_telemetry, daemon=True).start()



                threading.Thread(target=mount_active_server_smb, daemon=True).start()







            self._send_json(get_server_details_data(cfg))







            return















        if path == "/api/switch_profile":







            p_name = (body.get("profileName") or body.get("profile_name") or body.get("arg") or "Admin").strip()







            cfg = config_manager.load_or_create_config()







            srv = config_manager.get_active_server(cfg)







            if srv:
                prev_auth_snap = _get_local_backend_auth_snapshot(cfg, srv)
                srv["active_profile"] = p_name
                config_manager.save_config(cfg)
                logger_manager.log_info(f"[CoreService] Profil aktif beralih ke: {p_name}")
                _bump_metrics_switch_epoch(reset_client=True)
                prof_smb_gen = _bump_smb_pipeline_epoch(suppress_auto_sec=10.0)
                smb_mount_manager.clear_smb_share_cache()
                smb_mount_manager.invalidate_smb_host_cache()
                _notify_ecosystem_context_changed(
                    reason="switch_profile",
                    prev_snapshot=prev_auth_snap,
                )
                clear_smb_mount_failure_cooldown(srv.get("id"))

                with _drives_cache_lock:
                    _cached_live_drives = []

                with _state_lock:
                    _cached_state.update({
                        "telemetry_loading": True,
                        "disk_percent": 0,
                        "storage_used_bytes": 0,
                        "storage_total_bytes": 0,
                        "storage_partitions": [],
                        "smb_syncing": True,
                        "smb_sync_reason": "profile_switch",
                        "smb_sync_message": f"Menyinkronkan partisi akun {p_name}...",
                    })

                def _do_profile_rebind(expected_gen=prof_smb_gen):
                    global _cached_live_drives
                    try:
                        if int(expected_gen) != int(_smb_pipeline_gen):
                            return
                        _unmount_myserver_smb_drives(
                            reason="profile_switch_teardown",
                            include_all_servers=True,
                            include_easytier_subnet=True,
                        )
                        if int(expected_gen) != int(_smb_pipeline_gen):
                            return
                        rebind_storage_pipeline("profile_switch", pre_unmounted=False, expected_gen=expected_gen)
                    except Exception as e:
                        logger_manager.log_debug(f"[CoreService] Profile rebind error: {e}")
                    finally:
                        try:
                            if int(expected_gen) == int(_smb_pipeline_gen):
                                fresh_d = _scan_live_drives_now()
                                with _drives_cache_lock:
                                    _cached_live_drives = fresh_d
                        except Exception:
                            pass
                        with _state_lock:
                            _cached_state["telemetry_loading"] = False

                threading.Thread(target=_do_profile_rebind, daemon=True).start()







            self._send_json(get_server_details_data(cfg))







            return



















        # ======================================================================



        # REST ENDPOINTS JSON LANGSUNG (Pengganti Dialog PowerShell WinForms)



        # ======================================================================



        if path == "/api/save_route":



            srv_id = (body.get("serverId") or body.get("server_id") or "").strip()



            r_id = (body.get("id") or body.get("routeId") or body.get("route_id") or "").strip()



            r_name = (body.get("name") or body.get("route_name") or "").strip()



            r_url = (body.get("url") or body.get("route_url") or "").strip()



            if not r_name or not r_url or r_url in ("http://", "https://"):



                self._send_json({"success": False, "message": "Nama dan URL rute wajib diisi"})



                return



            cfg = config_manager.load_or_create_config()



            srv = next((s for s in cfg.get("servers", []) if s.get("id") == srv_id), None) if srv_id else config_manager.get_active_server(cfg)



            if not srv:



                self._send_json({"success": False, "message": "Server tidak ditemukan"})



                return



            formatted_u = config_manager.format_server_url(r_url)



            conns = srv.setdefault("connections", [])



            target = next((c for c in conns if c.get("id") == r_id), None) if r_id else None



            if target:



                target["name"] = r_name



                target["url"] = formatted_u



                c_id = r_id



            else:



                c_id = f"conn_{int(time.time() * 1000)}"



                conns.append({"id": c_id, "name": r_name, "url": formatted_u})



            config_manager.save_config(cfg)



            invalidate_active_route_cache()



            logger_manager.log_info(f"[CoreService] Rute '{r_name}' ({formatted_u}) berhasil disimpan via REST.")



            self._send_json({"success": True, "route": {"id": c_id, "name": r_name, "url": formatted_u}})



            return







        if path == "/api/remove_route":



            srv_id = (body.get("serverId") or body.get("server_id") or "").strip()



            r_id = (body.get("id") or body.get("routeId") or body.get("route_id") or "").strip()



            cfg = config_manager.load_or_create_config()



            srv = next((s for s in cfg.get("servers", []) if s.get("id") == srv_id), None) if srv_id else config_manager.get_active_server(cfg)



            if not srv:



                self._send_json({"success": False, "message": "Server tidak ditemukan"})



                return



            conns = srv.get("connections", [])



            if len(conns) <= 1:



                self._send_json({"success": False, "message": "Minimal harus ada 1 jalur akses tersimpan."})



                return



            srv["connections"] = [c for c in conns if c.get("id") != r_id]



            if srv.get("active_connection") == r_id:



                srv["active_connection"] = "auto"



            config_manager.save_config(cfg)



            invalidate_active_route_cache()



            logger_manager.log_info(f"[CoreService] Rute '{r_id}' berhasil dihapus via REST.")



            self._send_json({"success": True})



            return







        if path == "/api/save_profile":



            srv_id = (body.get("serverId") or body.get("server_id") or "").strip()



            p_name = (body.get("profileName") or body.get("name") or body.get("profile_name") or "").strip()



            old_name = (body.get("oldProfileName") or body.get("old_profile_name") or "").strip()



            u_name = (body.get("username") or "").strip()



            p_pass = (body.get("password") or "").strip()



            if not p_name:



                self._send_json({"success": False, "message": "Nama profil tidak boleh kosong"})



                return



            cfg = config_manager.load_or_create_config()



            srv = next((s for s in cfg.get("servers", []) if s.get("id") == srv_id), None) if srv_id else config_manager.get_active_server(cfg)



            if not srv:



                self._send_json({"success": False, "message": "Server tidak ditemukan"})



                return



            profiles = srv.setdefault("profiles", ["Admin"])



            creds = srv.setdefault("credentials", {})



            if old_name and old_name in profiles:



                idx = profiles.index(old_name)



                profiles[idx] = p_name



                if srv.get("active_profile") == old_name:



                    srv["active_profile"] = p_name



                if old_name in creds:



                    creds[p_name] = creds.pop(old_name)



            else:



                if p_name not in profiles:



                    profiles.append(p_name)



                srv["active_profile"] = p_name



            if u_name:



                existing_p = creds.get(p_name, {}).get("password", "") if old_name else ""



                creds[p_name] = {



                    "username": u_name,



                    "password": config_manager.encrypt_credential(p_pass) if p_pass else existing_p



                }



            config_manager.save_config(cfg)



            logger_manager.log_info(f"[CoreService] Profil '{p_name}' berhasil disimpan via REST.")



            self._send_json({"success": True, "profileName": p_name})



            return







        if path == "/api/remove_profile":



            srv_id = (body.get("serverId") or body.get("server_id") or "").strip()



            p_name = (body.get("profileName") or body.get("name") or body.get("profile_name") or "").strip()



            cfg = config_manager.load_or_create_config()



            srv = next((s for s in cfg.get("servers", []) if s.get("id") == srv_id), None) if srv_id else config_manager.get_active_server(cfg)



            if not srv:



                self._send_json({"success": False, "message": "Server tidak ditemukan"})



                return



            profiles = srv.get("profiles", ["Admin"])



            if len(profiles) <= 1:



                self._send_json({"success": False, "message": "Minimal harus ada 1 profil tersimpan."})



                return



            srv["profiles"] = [x for x in profiles if x != p_name]



            if srv.get("active_profile") == p_name:



                srv["active_profile"] = srv["profiles"][0]



            srv.get("credentials", {}).pop(p_name, None)



            config_manager.save_config(cfg)



            logger_manager.log_info(f"[CoreService] Profil '{p_name}' berhasil dihapus via REST.")



            self._send_json({"success": True})



            return







        if path == "/api/save_server":



            s_id = (body.get("id") or body.get("serverId") or body.get("server_id") or "").strip()



            s_name = (body.get("name") or body.get("server_name") or "").strip()



            raw_u = (body.get("url") or body.get("server_url") or "").strip()



            u_name = (body.get("username") or "").strip()



            p_pass = (body.get("password") or "").strip()



            zt_nwid = (body.get("zerotierNetworkId") or body.get("zerotier_network_id") or "").strip()



            zt_vip = (body.get("zerotierVirtualIp") or body.get("zerotier_virtual_ip") or "").strip()



            if not s_name:



                self._send_json({"success": False, "message": "Nama server wajib diisi"})



                return



            cfg = config_manager.load_or_create_config()



            servers = cfg.setdefault("servers", [])



            target = next((s for s in servers if s.get("id") == s_id), None) if s_id else None



            if target:



                target["name"] = s_name



                if raw_u and raw_u not in ("http://", "https://"):



                    target.setdefault("connections", [])



                    if target["connections"]:



                        target["connections"][0]["url"] = config_manager.format_server_url(raw_u)
                        if not target["connections"][0].get("name"):
                            target["connections"][0]["name"] = "Primary"



                    else:



                        target["connections"].append({"id": f"conn_{int(time.time())}", "name": "Primary", "url": config_manager.format_server_url(raw_u)})



                if zt_nwid:



                    target["zerotier_network_id"] = zt_nwid



                if zt_vip:



                    target["zerotier_virtual_ip"] = zt_vip
                if u_name or p_pass:
                    act_prof = target.get("active_profile") or "Admin"
                    profs = target.setdefault("profiles", [])
                    if act_prof not in profs:
                        profs.append(act_prof)
                    creds = target.setdefault("credentials", {})
                    if p_pass:
                        curr_u = u_name or (creds.get(act_prof, {}).get("username") if isinstance(creds.get(act_prof), dict) else "") or "admin"
                        config_manager.save_server_credentials(cfg, target.get("id"), act_prof, curr_u, p_pass)
                    elif u_name:
                        prof_entry = creds.setdefault(act_prof, {})
                        prof_entry["username"] = u_name



            else:



                formatted_u = config_manager.format_server_url(raw_u) if raw_u and raw_u not in ("http://", "https://") else "http://127.0.0.1"



                s_id = f"srv_{int(time.time() * 1000)}"



                act_prof = "Admin"



                creds = {}



                if u_name:



                    creds[act_prof] = {



                        "username": u_name,



                        "password": config_manager.encrypt_credential(p_pass) if p_pass else ""



                    }



                new_srv = {



                    "id": s_id,



                    "zerotier_network_id": zt_nwid,



                    "zerotier_virtual_ip": zt_vip,



                    "name": s_name,



                    "connections": [



                        {"id": f"conn_{int(time.time())}", "name": "Primary", "url": formatted_u}



                    ],



                    "active_connection": "auto",



                    "profiles": ["Admin"],



                    "active_profile": act_prof,



                    "credentials": creds,



                    "wake_on_lan": {"mac_address": "", "broadcast_ip": "255.255.255.255", "port": 9}



                }



                servers.append(new_srv)
                if body.get("setActive", True) is not False:
                    cfg["active_server_id"] = s_id



            config_manager.save_config(cfg)



            invalidate_active_route_cache()
            _notify_ecosystem_context_changed(reason="save_server")



            logger_manager.log_info(f"[CoreService] Server '{s_name}' berhasil disimpan via REST.")



            self._send_json({"success": True, "serverId": s_id})



            return







        if path == "/api/remove_server":



            s_id = (body.get("id") or body.get("serverId") or body.get("server_id") or "").strip()



            cfg = config_manager.load_or_create_config()



            servers = cfg.get("servers", [])



            if len(servers) <= 1:



                self._send_json({"success": False, "message": "Minimal harus ada 1 server tersimpan."})



                return



            cfg["servers"] = [s for s in servers if s.get("id") != s_id]



            if cfg.get("active_server_id") == s_id:



                cfg["active_server_id"] = cfg["servers"][0]["id"]



            config_manager.save_config(cfg)



            invalidate_active_route_cache()



            logger_manager.log_info(f"[CoreService] Server '{s_id}' berhasil dihapus via REST.")



            self._send_json({"success": True})



            return







        if path == "/api/join_zerotier_network":



            nwid = (body.get("networkId") or body.get("network_id") or body.get("nwid") or "").strip()



            if not nwid:



                self._send_json({"success": False, "message": "Network ID tidak boleh kosong"})



                return



            client = zerotier_manager.ZeroTierClient()



            ok, msg = client.join_network(nwid)



            logger_manager.log_info(f"[CoreService] ZeroTier join_network '{nwid}': ok={ok}, msg={msg}")



            self._send_json({"success": ok, "message": msg})
            return









        if path == "/api/set_remote_mode":
            mode = (body.get("mode") or "auto").strip().lower()
            if mode not in ("auto", "easytier", "zerotier"):
                mode = "auto"
            cfg = config_manager.load_or_create_config()
            srv = config_manager.get_active_server(cfg)
            prev_mode = (srv.get("remote_mode") if isinstance(srv, dict) else None) or cfg.get("remote_mode", "auto")
            if srv:
                srv["remote_mode"] = mode
            cfg["remote_mode"] = mode
            config_manager.save_config(cfg)
            if mode != prev_mode:
                _unmount_myserver_smb_drives(
                    reason="remote_mode_changed",
                    cfg=cfg,
                    server=srv,
                    include_easytier_subnet=True,
                )
                smb_mount_manager.invalidate_smb_host_cache()
                try:
                    with _cached_active_route["lock"]:
                        _cached_active_route["last_check"] = 0.0
                except Exception:
                    pass
                if bool(cfg.get("auto_mount_smb", True)):
                    threading.Thread(
                        target=rebind_storage_pipeline,
                        args=("remote_mode_changed",),
                        daemon=True,
                    ).start()
            self._send_json({"success": True, "remote_mode": mode})
            return

        if path == "/api/leave_zerotier_network":



            nwid = (body.get("networkId") or body.get("network_id") or body.get("nwid") or "").strip()



            if not nwid:



                self._send_json({"success": False, "message": "Network ID tidak boleh kosong"})



                return



            client = zerotier_manager.ZeroTierClient()



            ok, msg = client.leave_network(nwid)



            logger_manager.log_info(f"[CoreService] ZeroTier leave_network '{nwid}': ok={ok}, msg={msg}")



            self._send_json({"success": ok, "message": msg})



            return







                # Trigger Dialog Native (Powershell GUI) di background thread







        if path == "/api/add_server":







            threading.Thread(target=dialog_add_server, daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/edit_server":







            sid = (body.get("serverId") or body.get("arg") or "").strip()







            threading.Thread(target=dialog_edit_server, args=(sid,), daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/delete_server":







            sid = (body.get("serverId") or body.get("arg") or "").strip()







            threading.Thread(target=dialog_delete_server, args=(sid,), daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/add_route":







            threading.Thread(target=dialog_add_route, daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/edit_route":







            rid = (body.get("routeId") or body.get("arg") or "").strip()







            threading.Thread(target=dialog_edit_route, args=(rid,), daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/delete_route":







            rid = (body.get("routeId") or body.get("arg") or "").strip()







            threading.Thread(target=dialog_delete_route, args=(rid,), daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/add_profile":







            threading.Thread(target=dialog_add_profile, daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/edit_profile":







            p = (body.get("profileName") or body.get("arg") or "").strip()







            threading.Thread(target=dialog_edit_profile, args=(p,), daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/delete_profile":







            p = (body.get("profileName") or body.get("arg") or "").strip()







            threading.Thread(target=dialog_delete_profile, args=(p,), daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/config_credentials":







            threading.Thread(target=dialog_config_credentials, daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/join_zerotier":







            threading.Thread(target=dialog_join_zerotier, daemon=True).start()







            self._send_json({"success": True, "action": "dialog_opened"})







            return















        if path == "/api/restart_as_admin":
            ok, err = launch_elevated_gui_instance()
            self._send_json({"success": bool(ok), "error": str(err or "")})
            return

        if path == "/api/quit_app":







            self._send_json({"success": True})







            def _delayed_exit():







                time.sleep(0.15)







                shutdown_background_daemons()







                os._exit(0)







            threading.Thread(target=_delayed_exit, daemon=True).start()







            return















        if path == "/api/debug_log":
            _dm_dir = config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else os.path.dirname(__file__)
            with open(os.path.join(_dm_dir, "dom_metrics.json"), "w") as f:
                json.dump(body, f, indent=2)
            self._send_json({"success": True})







            return















        self._send_json({"status": "ok", "action": path})















    def log_message(self, format, *args):







        # Mencegah spam konsol standar







        pass























def _run_auto_clean_on_exit():
    """Menjalankan pembersihan cache/artefak sementara saat keluar (idempotent)."""
    global _auto_clean_on_exit_done
    with _auto_clean_on_exit_lock:
        if _auto_clean_on_exit_done:
            return
        _auto_clean_on_exit_done = True
    try:
        cfg_exit = config_manager.load_or_create_config() if config_manager else {}
        if bool((cfg_exit or {}).get("auto_clean_cache", False)):
            try:
                clean_webview_cache()
            except Exception:
                pass
            try:
                cleanup_temp_update_artifacts()
            except Exception:
                pass
    except Exception:
        pass


def shutdown_background_daemons():
    """Melepaskan drive SMB MyServer terlebih dahulu lalu menghentikan EasyTier dan Syncthing lokal."""
    global _shutdown_daemons_done
    with _shutdown_daemons_lock:
        if _shutdown_daemons_done:
            return
        _shutdown_daemons_done = True
    try:
        _run_auto_clean_on_exit()
    except Exception:
        pass
    try:
        if explorer_tab_reader is not None and hasattr(explorer_tab_reader, "shutdown"):
            explorer_tab_reader.shutdown()
    except Exception:
        pass
    try:
        _prune_remote_open_cache()
    except Exception:
        pass
    try:
        import remote_input_manager
        remote_input_manager.stop_remote_input_worker()
    except Exception:
        pass

    try:
        _unmount_myserver_smb_drives(
            reason="app_shutdown",
            include_all_servers=True,
            include_easytier_subnet=True,
        )
        smb_mount_manager.invalidate_smb_host_cache()
    except Exception as _smb_err:
        logger_manager.log_error(f"[CoreService] Gagal unmount SMB saat shutdown: {_smb_err}")

    try:
        if easytier_manager is not None:
            easytier_manager.get_easytier_manager().stop()
    except Exception as _et_err:
        logger_manager.log_error(f"[CoreService] Gagal menghentikan EasyTier: {_et_err}")

    try:
        if _local_st_daemon is not None:
            cfg = None
            st_port = "8384"
            try:
                cfg = config_manager.load_or_create_config()
                st_port = str((cfg or {}).get("local_syncthing", {}).get("port") or "8384").strip() or "8384"
            except Exception:
                pass
            st_key = get_local_syncthing_api_key(cfg)
            _local_st_daemon.stop(custom_port=st_port, api_key=st_key)
    except Exception as _st_err:
        logger_manager.log_error(f"[CoreService] Gagal menghentikan Syncthing lokal: {_st_err}")

    try:
        app_data = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "MyServer")
        data_dir = config_manager.get_data_dir() if (config_manager and hasattr(config_manager, "get_data_dir")) else ""
        stale_files = [
            os.path.join(app_data, "core.port"),
            os.path.join(app_data, "core.token"),
        ]
        if data_dir:
            stale_files.extend([
                os.path.join(data_dir, "core.port"),
                os.path.join(data_dir, "core.token"),
            ])
        for sf in set(stale_files):
            try:
                if os.path.exists(sf):
                    os.remove(sf)
            except Exception:
                pass
    except Exception:
        pass


def parent_watchdog(parent_pid):







    """Memantau parent process ID (Tauri Shell). Jika parent tertutup/crash, matikan core service seketika."""







    if not parent_pid or parent_pid <= 0:







        return







    try:







        kernel32 = ctypes.windll.kernel32







        SYNCHRONIZE = 0x00100000







        process_handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))







        if process_handle:







            logger_manager.log_info(f"[CoreService] Watchdog aktif untuk parent PID {parent_pid}")







            kernel32.WaitForSingleObject(process_handle, 0xFFFFFFFF)







            kernel32.CloseHandle(process_handle)







            logger_manager.log_info(f"[CoreService] Parent process {parent_pid} berhenti, mematikan Core Service...")







            shutdown_background_daemons()







            os._exit(0)







        else:







            logger_manager.log_debug(f"[CoreService] Tidak dapat membuka handle proses parent {parent_pid}, watchdog dilewati.")







    except Exception as e:







        logger_manager.log_info(f"[CoreService] Watchdog error: {e}")























class ReusableThreadingHTTPServer(ThreadingHTTPServer):







    allow_reuse_address = True







    daemon_threads = True
























_vm_daemon_state = {
    "last_keepalive": {},
    "last_heartbeat": {},
    "last_lease": {},
    "last_exec": {},
}

_INSTABOX_LEASE_TASK_ID = "myserver-always-on"
_INSTABOX_LEASE_TTL_SEC = 600
_INSTABOX_LEASE_RENEW_SEC = 120.0
_INSTABOX_EXEC_KEEPALIVE_SEC = 180.0


def _instabox_lease_request(api_key, machine_id, method="PUT", ttl_seconds=_INSTABOX_LEASE_TTL_SEC):
    if not api_key or not machine_id:
        return False
    req_url = f"https://api.instabox.sh/v1/machines/{machine_id}/activity-leases/{_INSTABOX_LEASE_TASK_ID}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Idempotency-Key": str(uuid.uuid4()),
        "User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}",
    }
    body = None
    if method == "PUT":
        headers["Content-Type"] = "application/json"
        body = json.dumps({"ttlSeconds": max(30, min(3600, int(ttl_seconds)))}).encode("utf-8")
    req = urllib.request.Request(req_url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except urllib.error.HTTPError as he:
        if method == "DELETE" and he.code == 404:
            return True
        return False
    except Exception:
        return False


def _instabox_exec_keepalive(api_key, machine_id):
    if not api_key or not machine_id:
        return False
    req_url = f"https://api.instabox.sh/v1/machines/{machine_id}/exec"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Idempotency-Key": str(uuid.uuid4()),
        "User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}",
    }
    req = urllib.request.Request(req_url, data=b'{"cmd": "true"}', headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def _instabox_release_lease(api_key, machine_id, vm_id=None):
    if vm_id:
        with _vm_daemon_state_lock:
            _vm_daemon_state["last_lease"].pop(vm_id, None)
            _vm_daemon_state["last_exec"].pop(vm_id, None)
    return _instabox_lease_request(api_key, machine_id, method="DELETE")


def _instabox_maintain_keepalive(api_key, machine_id, vm_id, force=False):
    res = {"lease_sent": False, "exec_sent": False}
    if not api_key or not machine_id:
        return res
    now_ts = time.time()
    key = str(vm_id or machine_id)
    with _vm_daemon_state_lock:
        last_lease = _vm_daemon_state["last_lease"].get(key, 0.0)
    if force or (now_ts - last_lease >= _INSTABOX_LEASE_RENEW_SEC):
        if _instabox_lease_request(api_key, machine_id, method="PUT", ttl_seconds=_INSTABOX_LEASE_TTL_SEC):
            with _vm_daemon_state_lock:
                _vm_daemon_state["last_lease"][key] = now_ts
            res["lease_sent"] = True
    with _vm_daemon_state_lock:
        last_exec = _vm_daemon_state["last_exec"].get(key, 0.0)
    if force or (now_ts - last_exec >= _INSTABOX_EXEC_KEEPALIVE_SEC):
        if _instabox_exec_keepalive(api_key, machine_id):
            with _vm_daemon_state_lock:
                _vm_daemon_state["last_exec"][key] = now_ts
            res["exec_sent"] = True
    return res

def _find_server_vm(cfg, vm_id):
    """Mengembalikan VM ber-scope server dari config lokal (None jika bukan VM server)."""
    if not vm_id:
        return None
    for v in (cfg.get("vms", []) or []):
        if isinstance(v, dict) and v.get("id") == vm_id and (v.get("scope") == "server" or bool(v.get("serverId"))):
            return v
    return None


def _proxy_server_vm_action(cfg, vm_id, action, timeout=40.0, target_server_id=None):
    """Meneruskan aksi VM ke backend ZimaOS. Return (ok, data_or_error, http_status)."""
    backend_url = _get_active_server_backend_url(cfg, target_server_id=target_server_id)
    if not backend_url:
        return False, "Server ZimaOS tidak terhubung atau offline. VM server hanya bisa dikontrol lewat server.", 503
    url = f"{backend_url}/api/v1/vms/{vm_id}/{action}"
    ok, data, code = _backend_http_request(url, method="POST", json_body={}, timeout=timeout, retries=1)
    if not ok:
        return False, f"Backend ZimaOS ({code}): {data}", code
    if isinstance(data, dict) and str(data.get("status") or "").lower() == "error":
        err_msg = data.get("message") or data.get("detail") or f"Aksi '{action}' gagal pada backend ZimaOS."
        return False, err_msg, 502
    return True, data, code


def _instabox_api_action(api_key, machine_id, action):
    req_url = f"https://api.instabox.sh/v1/machines/{machine_id}/{action}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Idempotency-Key": str(uuid.uuid4()),
        "User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}",
    }
    req = urllib.request.Request(req_url, data=b"{}", headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")

def vm_power_scheduler_loop():
    """
    Daemon latar belakang 24/7 untuk menjaga VM InstaBox & Manual SSH:
    1. Always-On (keepAliveEnabled): Membangunkan VM tidur seketika, mengirim heartbeat anti-idle,
       dan mereset siklus 8 jam sebelum batas 450 menit (7.5 jam).
    2. Auto-On (autoOn): Menyalakan VM sesuai jadwal jam tertentu (clock) atau jeda setelah mati (after_off).
    3. Auto-Restart (autoRestart): Menjalankan siklus restart otomatis sesuai interval atau jam tertentu.
    """
    time.sleep(8.0)
    while True:
        try:
            cfg = config_manager.load_or_create_config()
            vms = cfg.get("vms", [])
            if isinstance(vms, list) and len(vms) > 0:
                now_ts = time.time()
                now_ms = int(now_ts * 1000)
                now_dt = datetime.datetime.now()
                curr_hhmm = f"{now_dt.hour:02d}:{now_dt.minute:02d}"
                curr_day_js = (now_dt.weekday() + 1) % 7  # 0=Sun, 1=Mon, ..., 6=Sat
                daemon_patches = {}

                for vm in vms:
                    if not isinstance(vm, dict):
                        continue
                    vm_id = str(vm.get("id") or "")
                    with _deleted_vms_tombstone_lock:
                        _is_tomb_d = vm_id in _deleted_vms_tombstone
                    if not vm_id or _is_tomb_d:
                        continue
                    # Isolasi: VM scope server dikontrol 100% oleh daemon backend ZimaOS
                    if vm.get("scope") == "server" or bool(vm.get("serverId")):
                        continue

                    # Terapkan mutasi terbaru bila ada agar daemon membaca status/toggle paling mutakhir
                    vm = _apply_recent_vm_mutation(dict(vm))
                    with _recent_vm_mutations_lock:
                        _rm_raw = _recent_vm_mutations.get(vm_id)
                        recent_mut = (
                            {"expires_at": _rm_raw.get("expires_at", 0), "patch": dict(_rm_raw.get("patch") or {})}
                            if isinstance(_rm_raw, dict)
                            else None
                        )
                    in_power_grace = bool(
                        recent_mut
                        and now_ts < recent_mut.get("expires_at", 0)
                        and "status" in (recent_mut.get("patch") or {})
                    )

                    provider = str(vm.get("provider") or "instabox")
                    api_key = _dec_api_secret(vm.get("apiKey"))
                    mid = str(vm.get("machineId") or "").strip()
                    if not mid:
                        ssh_u = str(vm.get("sshUser") or "").strip()
                        if ssh_u.startswith("m_"):
                            mid = ssh_u

                    patch = {}

                    # Sinkronisasi status & Keep-Alive untuk InstaBox
                    with _vm_daemon_state_lock:
                        last_ka = _vm_daemon_state["last_keepalive"].get(vm_id, 0.0)
                    if provider == "instabox" and api_key and (now_ts - last_ka >= 45.0):
                        with _vm_daemon_state_lock:
                            _vm_daemon_state["last_keepalive"][vm_id] = now_ts
                        try:
                            headers = {
                                "Authorization": f"Bearer {api_key}",
                                "Accept": "application/json",
                                "User-Agent": f"MyServer-Companion/{APP_VERSION_NUMBER}",
                            }
                            req = urllib.request.Request("https://api.instabox.sh/v1/machines", headers=headers)
                            with urllib.request.urlopen(req, timeout=10) as resp:
                                m_data = json.loads(resp.read().decode("utf-8") or "{}")
                                machines = m_data.get("machines", [])
                                target = None
                                if mid:
                                    target = next((m for m in machines if m.get("id") == mid), None)
                                if not target and machines:
                                    target = machines[0]
                                if target:
                                    mid = target.get("id") or mid
                                    if mid and not vm.get("machineId"):
                                        vm["machineId"] = mid
                                        patch["machineId"] = mid
                                    state = str(target.get("state", "running")).lower()
                                    real_status = "running" if state in ("running", "active", "starting", "resuming") else "sleeping"
                                    if in_power_grace:
                                        real_status = vm.get("status", real_status)
                                    elif vm.get("status") != real_status:
                                        vm["status"] = real_status
                                        patch["status"] = real_status
                                        if real_status != "running" and not vm.get("sleepingSince"):
                                            vm["sleepingSince"] = now_ms
                                            patch["sleepingSince"] = now_ms
                                        elif real_status == "running":
                                            vm.pop("sleepingSince", None)
                                            patch["sleepingSince"] = None

                                    # Ambil detail mesin bila runStartedAt atau maxRunMinutes tidak disertakan di endpoint list
                                    raw_max_run = target.get("maxRunMinutes")
                                    run_started = target.get("runStartedAt")
                                    if (not run_started or raw_max_run is None) and mid:
                                        try:
                                            d_req = urllib.request.Request(f"https://api.instabox.sh/v1/machines/{mid}", headers=headers)
                                            with urllib.request.urlopen(d_req, timeout=6) as d_resp:
                                                d_json = json.loads(d_resp.read().decode("utf-8") or "{}")
                                                d_obj = d_json.get("machine", d_json) if isinstance(d_json, dict) else {}
                                                if isinstance(d_obj, dict):
                                                    if not run_started:
                                                        run_started = d_obj.get("runStartedAt")
                                                    if raw_max_run is None:
                                                        raw_max_run = d_obj.get("maxRunMinutes")
                                        except Exception:
                                            pass

                                    if raw_max_run is not None:
                                        try:
                                            raw_max_int = int(raw_max_run)
                                            max_run_mins = -1 if raw_max_int < 0 else max(1, raw_max_int)
                                        except Exception:
                                            max_run_mins = int(vm.get("maxRuntimeMinutes") if vm.get("maxRuntimeMinutes") is not None else 480)
                                    else:
                                        max_run_mins = int(vm.get("maxRuntimeMinutes") if vm.get("maxRuntimeMinutes") is not None else 480)
                                    if vm.get("maxRuntimeMinutes") != max_run_mins:
                                        vm["maxRuntimeMinutes"] = max_run_mins
                                        patch["maxRuntimeMinutes"] = max_run_mins

                                    runtime_mins = int(vm.get("runtimeMinutes") or 0)
                                    if real_status != "running":
                                        runtime_mins = 0
                                        if vm.get("runtimeMinutes") != 0:
                                            vm["runtimeMinutes"] = 0
                                            patch["runtimeMinutes"] = 0
                                    elif run_started:
                                        try:
                                            dt = datetime.datetime.fromisoformat(str(run_started).replace("Z", "+00:00"))
                                            last_reset_ms = int(vm.get("lastResetAt") or 0)
                                            if last_reset_ms > 0:
                                                reset_dt = datetime.datetime.fromtimestamp(last_reset_ms / 1000.0, tz=datetime.timezone.utc)
                                                if reset_dt > dt:
                                                    dt = reset_dt
                                            raw_mins = max(0, int((datetime.datetime.now(datetime.timezone.utc) - dt).total_seconds() / 60))
                                            runtime_mins = min(max_run_mins, raw_mins) if max_run_mins > 0 else raw_mins
                                            vm["runtimeMinutes"] = runtime_mins
                                            patch["runtimeMinutes"] = runtime_mins
                                        except Exception:
                                            pass

                                    # 1. Always-On (keepAliveEnabled)
                                    if vm.get("keepAliveEnabled") and not in_power_grace:
                                        if real_status != "running" and mid:
                                            logger_manager.log_info(f"[VMDaemon] Always-On aktif: membangunkan VM InstaBox {vm.get('name')} ({mid})")
                                            _instabox_api_action(api_key, mid, "resume")
                                            _instabox_maintain_keepalive(api_key, mid, vm_id, force=True)
                                            vm["status"] = "running"
                                            vm.pop("sleepingSince", None)
                                            patch["status"] = "running"
                                            patch["sleepingSince"] = None
                                        elif real_status == "running" and mid:
                                            threshold_min = (max_run_mins - 5) if max_run_mins > 30 else max(1, max_run_mins - max(1, min(5, max_run_mins // 5)))
                                            if max_run_mins > 0 and runtime_mins >= threshold_min:
                                                logger_manager.log_info(f"[VMDaemon] Always-On runtime guard ({max_run_mins}m): mereset siklus runtime VM {vm.get('name')} ({mid})")
                                                _instabox_release_lease(api_key, mid, vm_id)
                                                _instabox_api_action(api_key, mid, "suspend")
                                                time.sleep(5.0)
                                                _instabox_api_action(api_key, mid, "resume")
                                                _instabox_maintain_keepalive(api_key, mid, vm_id, force=True)
                                                vm["runtimeMinutes"] = 0
                                                vm["lastResetAt"] = int(time.time() * 1000)
                                                patch["runtimeMinutes"] = 0
                                                patch["lastResetAt"] = vm["lastResetAt"]
                                            else:
                                                # Akuisisi Activity Lease + eksekusi perintah /exec berkala agar InstaBox tidak menganggap VM idle
                                                _instabox_maintain_keepalive(api_key, mid, vm_id)
                        except Exception as e_ka:
                            logger_manager.log_debug(f"[VMDaemon] InstaBox sync/keepalive warning ({vm.get('name')}): {e_ka}")

                    # 2. Auto-On Scheduler
                    auto_on = vm.get("autoOn")
                    if isinstance(auto_on, dict) and auto_on.get("enabled") and vm.get("status") != "running" and not in_power_grace:
                        should_wake = False
                        mode_on = auto_on.get("mode", "clock")
                        last_trig = int(auto_on.get("lastTriggeredAt") or 0)
                        if mode_on == "clock":
                            target_hhmm = str(auto_on.get("clockTime") or "07:00")
                            active_days = _normalize_day_indices(auto_on.get("days"))
                            if curr_hhmm == target_hhmm and curr_day_js in active_days and (now_ms - last_trig > 65000):
                                should_wake = True
                        elif mode_on == "after_off":
                            sleep_since = int(vm.get("sleepingSince") or 0)
                            if sleep_since <= 0:
                                vm["sleepingSince"] = now_ms
                                patch["sleepingSince"] = now_ms
                            else:
                                d_val = max(1, int(auto_on.get("delayValue") or 30))
                                d_unit = str(auto_on.get("delayUnit") or "minutes")
                                mult = 1000 if d_unit == "seconds" else (3600000 if d_unit == "hours" else 60000)
                                delay_ms = d_val * mult
                                if (now_ms - sleep_since >= delay_ms) and (now_ms - last_trig > max(15000, delay_ms // 2)):
                                    should_wake = True

                        if should_wake:
                            patch["autoOn_lastTriggeredAt"] = now_ms
                            vm["status"] = "running"
                            vm.pop("sleepingSince", None)
                            patch["status"] = "running"
                            patch["sleepingSince"] = None
                            if provider == "instabox" and api_key and mid:
                                try:
                                    logger_manager.log_info(f"[VMDaemon] Auto-On mengeksekusi nyala otomatis untuk {vm.get('name')} ({mid})")
                                    _instabox_api_action(api_key, mid, "resume")
                                except Exception as e_on:
                                    logger_manager.log_warning(f"[VMDaemon] Auto-On gagal membangunkan {vm.get('name')}: {e_on}")

                    # 3. Auto-Restart Scheduler
                    auto_res = vm.get("autoRestart")
                    if isinstance(auto_res, dict) and auto_res.get("enabled") and vm.get("status") == "running" and not in_power_grace:
                        should_restart = False
                        mode_res = auto_res.get("mode", "interval")
                        last_run = int(auto_res.get("lastRunTimestamp") or 0)
                        if mode_res == "interval":
                            if last_run <= 0:
                                patch["autoRestart_lastRunTimestamp"] = now_ms
                            else:
                                i_val = max(1, int(auto_res.get("intervalValue") or 6))
                                i_unit = str(auto_res.get("intervalUnit") or "hours")
                                mult = 1000 if i_unit == "seconds" else (60000 if i_unit == "minutes" else 3600000)
                                if now_ms - last_run >= i_val * mult:
                                    should_restart = True
                        elif mode_res == "clock":
                            t_hhmm = str(auto_res.get("clockTime") or "04:00")
                            if curr_hhmm == t_hhmm and (now_ms - last_run > 65000):
                                should_restart = True

                        if should_restart:
                            patch["autoRestart_lastRunTimestamp"] = now_ms
                            patch["autoRestart_lastExecuted"] = now_dt.strftime("%H:%M:%S")
                            if provider == "instabox" and api_key and mid:
                                try:
                                    logger_manager.log_info(f"[VMDaemon] Auto-Restart mengeksekusi siklus reset untuk {vm.get('name')} ({mid})")
                                    _instabox_api_action(api_key, mid, "suspend")
                                    time.sleep(5.0)
                                    _instabox_api_action(api_key, mid, "resume")
                                    patch["runtimeMinutes"] = 0
                                    patch["lastResetAt"] = int(time.time() * 1000)
                                except Exception as e_res:
                                    logger_manager.log_warning(f"[VMDaemon] Auto-Restart gagal pada {vm.get('name')}: {e_res}")

                    with _deleted_vms_tombstone_lock:
                        _not_tomb_d = vm_id not in _deleted_vms_tombstone
                    if patch and _not_tomb_d:
                        daemon_patches[vm_id] = patch

                if daemon_patches:
                    fresh_cfg = config_manager.load_or_create_config()
                    with _deleted_vms_tombstone_lock:
                        _tomb_keys = set(_deleted_vms_tombstone.keys())
                    fresh_vms = [
                        v for v in (fresh_cfg.get("vms", []) or [])
                        if isinstance(v, dict) and v.get("id") not in _tomb_keys
                    ]
                    any_applied = False
                    for fv in fresh_vms:
                        fid = str(fv.get("id") or "")
                        if fid in daemon_patches:
                            # Jangan timpa status bila user baru saja melakukan aksi selama loop berjalan
                            with _recent_vm_mutations_lock:
                                _rm_raw = _recent_vm_mutations.get(fid)
                                rm = (
                                    {"expires_at": _rm_raw.get("expires_at", 0), "patch": dict(_rm_raw.get("patch") or {})}
                                    if isinstance(_rm_raw, dict)
                                    else None
                                )
                            rm_active = bool(rm and time.time() < rm.get("expires_at", 0))
                            rm_patch = (rm.get("patch") or {}) if rm_active else {}
                            p = daemon_patches[fid]
                            for k, val in p.items():
                                if k == "sleepingSince":
                                    if "status" in rm_patch:
                                        continue
                                    if val is None:
                                        fv.pop("sleepingSince", None)
                                    else:
                                        fv["sleepingSince"] = val
                                    any_applied = True
                                elif k == "autoOn_lastTriggeredAt":
                                    if isinstance(fv.get("autoOn"), dict):
                                        fv["autoOn"]["lastTriggeredAt"] = val
                                        any_applied = True
                                elif k == "autoRestart_lastRunTimestamp":
                                    if isinstance(fv.get("autoRestart"), dict):
                                        fv["autoRestart"]["lastRunTimestamp"] = val
                                        any_applied = True
                                elif k == "autoRestart_lastExecuted":
                                    if isinstance(fv.get("autoRestart"), dict):
                                        fv["autoRestart"]["lastExecuted"] = val
                                        any_applied = True
                                else:
                                    if k in rm_patch:
                                        continue
                                    fv[k] = val
                                    any_applied = True
                    if any_applied:
                        fresh_cfg["vms"] = fresh_vms
                        _save_config_with_encrypted_secrets(fresh_cfg)
        except Exception as e:
            logger_manager.log_debug(f"[VMDaemon] Loop warning: {e}")
        time.sleep(20.0)


def _backend_sse_listener_loop():
    """Listener SSE /api/v1/events/stream untuk invalidasi & aksi Desktop real-time per akun aktif."""
    global _SSE_ACTIVE_RESP, _SSE_CONNECTED_META
    force_refresh_next = False
    was_forced = False
    while True:
        try:
            cfg_s = config_manager.load_or_create_config() if config_manager else {}
            srv_s = config_manager.get_active_server(cfg_s) if config_manager else None
            b_url = _get_active_server_backend_url(cfg_s)
            if not srv_s or not b_url:
                force_refresh_next = False
                was_forced = False
                _SSE_CONFIG_RECONNECT_NEEDED.wait(20.0)
                _SSE_CONFIG_RECONNECT_NEEDED.clear()
                continue
            connected_srv_id = str(srv_s.get("id") or "")
            connected_url = b_url
            conn_snap = _get_local_backend_auth_snapshot(cfg_s, srv_s, target_server_id=connected_srv_id)
            connected_scope = (
                conn_snap.get("smb_source", "zimaos"),
                conn_snap.get("username", ""),
            )
            connected_stored_tok = conn_snap.get("token", "")
            tok = _resolve_backend_bearer_token_for_url(
                f"{b_url}/api/v1/events/stream",
                force_refresh=force_refresh_next,
            )
            was_forced = force_refresh_next
            force_refresh_next = False
            if not tok and connected_scope[0] == "backend":
                smb_cfg = config_manager.get_server_smb_source_config(srv_s) if hasattr(config_manager, "get_server_smb_source_config") else {}
                tok = str((smb_cfg or {}).get("access_token") or "").strip()
            if not tok:
                _SSE_CONFIG_RECONNECT_NEEDED.wait(20.0)
                _SSE_CONFIG_RECONNECT_NEEDED.clear()
                continue
            sse_headers = {"Authorization": f"Bearer {tok}", "Accept": "text/event-stream"}
            connected_cross_open = bool((cfg_s or {}).get("allow_cross_account_open", False))
            sse_headers["X-MyServer-Cross-Open"] = "1" if connected_cross_open else "0"
            _SSE_CONFIG_RECONNECT_NEEDED.clear()
            _sse_dev_id = ""
            try:
                _sse_ident = _get_desktop_device_identity()
                _sse_dev_id = str(_sse_ident.get("device_id") or "").strip()
                if _sse_dev_id:
                    sse_headers["X-MyServer-Device-Id"] = _sse_dev_id
                _sse_dev_name = str(_sse_ident.get("device_name") or socket.gethostname() or "").strip()
                if _sse_dev_name:
                    sse_headers["X-MyServer-Device-Name"] = _sse_dev_name
            except Exception:
                pass
            if time.time() - _REMOTE_OPEN_LAST_PRUNE_TS > 21600:
                threading.Thread(target=_prune_remote_open_cache, daemon=True).start()
            sse_req = urllib.request.Request(
                f"{b_url}/api/v1/events/stream",
                headers=sse_headers,
            )
            with _urlopen_with_backend_tls(sse_req, f"{b_url}/api/v1/events/stream", 45.0) as resp:
                with _SSE_ACTIVE_RESP_LOCK:
                    _SSE_ACTIVE_RESP = resp
                    _SSE_CONNECTED_META = {"url": connected_url, "token": tok, "device_id": _sse_dev_id}
                try:
                    import clipboard_sync_manager
                    clipboard_sync_manager.set_external_sse_connected(True)
                except Exception:
                    pass
                current_ev_name = ""
                for raw_line in resp:
                    cfg_now = config_manager.load_or_create_config() if config_manager else {}
                    srv_now = config_manager.get_active_server(cfg_now) if config_manager else None
                    b_url_now = _get_active_server_backend_url(cfg_now)
                    allow_cross_now = bool((cfg_now or {}).get("allow_cross_account_open", False))
                    cur_snap = _get_local_backend_auth_snapshot(
                        cfg_now,
                        srv_now,
                        target_server_id=str((srv_now or {}).get("id") or ""),
                    )
                    cur_scope = (
                        cur_snap.get("smb_source", "zimaos"),
                        cur_snap.get("username", ""),
                    )
                    cur_stored_tok = cur_snap.get("token", "")
                    if (
                        _SSE_CONFIG_RECONNECT_NEEDED.is_set()
                        or allow_cross_now != connected_cross_open
                        or str((srv_now or {}).get("id") or "") != connected_srv_id
                        or b_url_now != connected_url
                        or cur_scope != connected_scope
                        or (cur_stored_tok and connected_stored_tok and cur_stored_tok != connected_stored_tok)
                    ):
                        _SSE_CONFIG_RECONNECT_NEEDED.clear()
                        break
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line:
                        current_ev_name = ""
                        continue
                    if line.startswith("event:"):
                        current_ev_name = line[6:].strip()
                        if current_ev_name in ("smb_mode_changed", "smb_synced", "storage_changed"):
                            smb_mount_manager.clear_smb_share_cache()
                    elif line.startswith("data:"):
                        _process_backend_sse_event(current_ev_name, line[5:].strip(), srv_now, cfg_now)
        except urllib.error.HTTPError as he:
            if getattr(he, "code", None) in (401, 403) and not was_forced:
                force_refresh_next = True
                time.sleep(1.0)
                continue
            if _SSE_CONFIG_RECONNECT_NEEDED.is_set():
                _SSE_CONFIG_RECONNECT_NEEDED.clear()
                continue
            _SSE_CONFIG_RECONNECT_NEEDED.wait(30.0)
        except Exception:
            if _SSE_CONFIG_RECONNECT_NEEDED.is_set():
                _SSE_CONFIG_RECONNECT_NEEDED.clear()
                continue
            _SSE_CONFIG_RECONNECT_NEEDED.wait(30.0)
        finally:
            try:
                import clipboard_sync_manager
                clipboard_sync_manager.set_external_sse_connected(False)
            except Exception:
                pass
            with _SSE_ACTIVE_RESP_LOCK:
                _SSE_ACTIVE_RESP = None
                _SSE_CONNECTED_META = {}


def start_server(port=DEFAULT_PORT, parent_pid=0):







    # Buat direktori app data jika belum ada







    app_data = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "MyServer")







    os.makedirs(app_data, exist_ok=True)
    threading.Thread(target=_prune_remote_open_cache, daemon=True).start()







    port_file = os.path.join(app_data, "core.port")
    token_file = os.path.join(app_data, "core.token")















    server = None







    actual_port = port







    for attempt in range(6):







        try:







            server = ReusableThreadingHTTPServer(("127.0.0.1", actual_port), CoreApiHandler)







            break







        except OSError:







            time.sleep(0.5)















    if server is None:







        logger_manager.log_error(f"[CoreService] Gagal mengikat port {actual_port}")







        return















    # Simpan info port & token per-boot untuk Tauri / installer







    with open(port_file, "w") as f:







        f.write(str(actual_port))

    with open(token_file, "w", encoding="utf-8") as tf:
        tf.write(_CORE_AUTH_TOKEN)
    try:
        if os.name != "nt":
            os.chmod(token_file, 0o600)
    except Exception:
        pass















    # Tulis juga ke folder data writable
    _lp_dir = config_manager.get_data_dir() if hasattr(config_manager, "get_data_dir") else os.path.dirname(__file__)
    local_port_file = os.path.join(_lp_dir, "core.port")







    try:







        with open(local_port_file, "w") as f:







            f.write(str(actual_port))







    except Exception:







        pass















    logger_manager.log_info(f"[CoreService] Headless companion backend berjalan di http://127.0.0.1:{actual_port}")







    print(f"[CoreService] Running on http://127.0.0.1:{actual_port}")















    # Jalankan watchdog jika parent PID diberikan







    if parent_pid and parent_pid > 0:







        _gui_exe_cache["parent_pid"] = int(parent_pid)







        wt = threading.Thread(target=parent_watchdog, args=(parent_pid,), daemon=True)







        wt.start()















    # Self-healing Registry autorun (entri lama yang menunjuk ke backend headless diarahkan ke GUI)







    threading.Thread(target=ensure_autorun_registry_healthy, daemon=True).start()
    if sys.platform == "win32" and is_running_as_admin():
        threading.Thread(target=smb_mount_manager.ensure_smb_linked_connections_enabled, daemon=True).start()
    threading.Thread(target=cleanup_temp_update_artifacts, daemon=True).start()
    threading.Thread(target=_desktop_device_presence_loop, daemon=True).start()
    if sys.platform == "win32" and parent_pid and parent_pid > 0:
        threading.Thread(target=explorer_tab_reader.warmup, daemon=True).start()















    # Jalankan background poller telemetri dan SMB cache







    t = threading.Thread(target=update_metrics_loop, daemon=True)







    t.start()







    t_drives = threading.Thread(target=update_drives_cache_loop, daemon=True)







    t_drives.start()







    t_apps = threading.Thread(target=update_web_apps_cache_loop, daemon=True)







    t_apps.start()







    t_route = threading.Thread(target=update_route_resolver_loop, daemon=True)







    t_route.start()

    t_update = threading.Thread(target=auto_update_checker_loop, daemon=True)
    t_update.start()

    t_easytier = threading.Thread(target=auto_start_easytier_worker, daemon=True)
    t_easytier.start()

    threading.Thread(target=_backend_sse_listener_loop, daemon=True, name="backend-sse-listener").start()







    t_syncthing = threading.Thread(target=syncthing_status_worker_loop, daemon=True)







    t_syncthing.start()

    t_vm_daemon = threading.Thread(target=vm_power_scheduler_loop, daemon=True)
    t_vm_daemon.start()

    if sys.platform == "win32":
        threading.Thread(target=windows_power_monitor_loop, daemon=True).start()
        threading.Thread(target=windows_network_change_monitor_loop, daemon=True).start()















    try:







        server.serve_forever()







    except KeyboardInterrupt:







        logger_manager.log_info("[CoreService] Shutting down.")







    finally:
        try:
            shutdown_background_daemons()
        except Exception:
            pass
        server.server_close()







        for _cleanup_path in (port_file, token_file):
            try:
                if os.path.exists(_cleanup_path):
                    os.remove(_cleanup_path)
            except Exception:
                pass























def launch_gui_if_orphaned():







    """







    Orphan Boot Guard: bila backend dijalankan tanpa parent GUI (mis. entri autorun lama yang menunjuk







    ke backend), perbaiki Registry lalu luncurkan biner GUI (beserta System Tray) dan kembalikan True







    agar backend orphan ini keluar. Mengembalikan False bila GUI tidak ditemukan atau sudah berjalan.







    """







    try:







        gui = get_gui_executable_path()







        if not gui:







            return False







        ensure_autorun_registry_healthy()







        gui_name = os.path.basename(gui)







        creationflags = 0x08000000







        try:







            out = subprocess.run(







                ["tasklist.exe", "/FI", f"IMAGENAME eq {gui_name}", "/NH"],







                stdin=subprocess.DEVNULL,







                capture_output=True,







                text=True,







                errors="replace",







                creationflags=creationflags,







                timeout=8.0,







            ).stdout or ""







            if gui_name.lower() in out.lower():







                return False







        except Exception:







            pass







        subprocess.Popen(







            [gui],







            cwd=os.path.dirname(gui),







            stdin=subprocess.DEVNULL,







            stdout=subprocess.DEVNULL,







            stderr=subprocess.DEVNULL,







            creationflags=0x00000008 | 0x00000200,







            close_fds=True,







        )







        logger_manager.log_info(f"[CoreService] Backend dijalankan tanpa GUI (boot/autorun lama), meluncurkan GUI: {gui}")







        return True







    except Exception as e:







        logger_manager.log_error(f"[CoreService] Orphan Boot Guard gagal: {e}")







        return False























if __name__ == "__main__":







    parser = argparse.ArgumentParser(description="MyServer Core Headless Backend")







    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port untuk loopback HTTP server")







    parser.add_argument("--parent-pid", type=int, default=0, help="PID dari parent process (Tauri)")







    parser.add_argument("--window", type=str, default="", help="Buka jendela aplikasi PyWebView untuk URL ini")
    parser.add_argument("--server-id", type=str, default="", help="Target Server ID untuk profil dan kredensial")
    parser.add_argument("--vm-id", type=str, default="", help="Target VM ID untuk isolasi sesi WebView2")







    parser.add_argument("--title", type=str, default="", help="Judul jendela aplikasi")







    parser.add_argument("--standalone", action="store_true", help="Jalankan backend saja tanpa meluncurkan GUI (debug)")







    args, _ = parser.parse_known_args()















    if args.window:







        run_app_window(args.window, args.title, target_server_id=getattr(args, 'server_id', None) or None, target_vm_id=getattr(args, 'vm_id', None) or None)







        sys.exit(0)















    if getattr(sys, "frozen", False) and not args.parent_pid and not args.standalone:







        if launch_gui_if_orphaned():







            sys.exit(0)















    try:
        import clipboard_sync_manager
        def _get_clip_conn():
            try:
                cfg = config_manager.load_or_create_config()
                srv = config_manager.get_active_server(cfg) if hasattr(config_manager, "get_active_server") else None
                srv_id = srv.get("id") if srv else None
                url = str(_get_active_server_backend_url(cfg, target_server_id=srv_id) or "").strip().rstrip("/")
                if not url:
                    urls = _get_backend_url_candidates(cfg, target_server_id=srv_id, srv=srv) or []
                    url = str(urls[0]).strip().rstrip("/") if urls else ""
                tok = _resolve_backend_bearer_token_for_url(f"{url}/api/v1/clipboard/latest", force_refresh=False) if url else ""
                smb_cfg = (
                    config_manager.get_server_smb_source_config(srv)
                    if (srv and hasattr(config_manager, "get_server_smb_source_config"))
                    else {}
                )
                smb_source = str((smb_cfg or {}).get("source") or (srv.get("smb_source") if srv else "") or "zimaos").strip().lower()
                if smb_source == "backend":
                    uname = str((smb_cfg or {}).get("username") or "").strip().lower()
                else:
                    creds = config_manager.get_server_credentials(srv) if (srv and hasattr(config_manager, "get_server_credentials")) else {}
                    uname = str((creds or {}).get("username") or "").strip().lower()
                ident_clip = _get_desktop_device_identity()
                return {
                    "backend_url": url,
                    "token": tok or "",
                    "username": uname,
                    "device_id": str(ident_clip.get("device_id") or "").strip(),
                    "send_text": bool(cfg.get("clipboard_send_text", True)),
                    "receive_text": bool(cfg.get("clipboard_receive_text", True)),
                    "send_image": bool(cfg.get("clipboard_send_image", True)),
                    "receive_image": bool(cfg.get("clipboard_receive_image", True)),
                }
            except Exception:
                return {}
        _CLIPBOARD_CONN_FN = _get_clip_conn
        clipboard_sync_manager.start_clipboard_sync_worker(_get_clip_conn, use_external_sse=True)
    except Exception:
        pass

    try:
        import atexit as _atexit

        _atexit.register(_run_auto_clean_on_exit)
    except Exception:
        pass

    try:
        import remote_input_manager
        def _get_remote_conn(force_refresh: bool = False):
            try:
                cfg = config_manager.load_or_create_config()
                enabled = bool(cfg.get("remote_input_enabled", False))
                if not enabled:
                    return {"enabled": False}
                srv = config_manager.get_active_server(cfg) if hasattr(config_manager, "get_active_server") else None
                url = str(_get_active_server_backend_url(cfg) or "").strip().rstrip("/")
                if not url:
                    urls = _get_backend_url_candidates(cfg, srv=srv) or []
                    url = str(urls[0]).strip().rstrip("/") if urls else ""
                tok = _resolve_backend_bearer_token_for_url(f"{url}/api/v1/remote/targets", force_refresh=force_refresh) if url else ""
                if not tok and srv and hasattr(config_manager, "get_server_smb_source_config"):
                    smb_cfg = config_manager.get_server_smb_source_config(srv) or {}
                    if str(smb_cfg.get("source") or "zimaos").strip().lower() == "backend":
                        tok = str(smb_cfg.get("access_token") or "").strip()
                ident = _get_desktop_device_identity()
                return {
                    "enabled": True,
                    "backend_url": url,
                    "token": tok or "",
                    "device_id": str(ident.get("device_id") or "").strip(),
                    "device_name": str(ident.get("device_name") or socket.gethostname() or "").strip(),
                }
            except Exception:
                return {"enabled": False}

        def _on_remote_toast(title, msg):
            _show_transfer_toast(title, msg, title, msg, level="info")

        remote_input_manager.start_remote_input_worker(_get_remote_conn, _on_remote_toast, log_fn=logger_manager.log_info)
    except Exception:
        pass

    start_server(args.port, args.parent_pid)






