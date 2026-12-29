"""
SMB Mount Manager Module for MyServer Desktop (Beta)
Modul otomatisasi mounting share folder ZimaOS (Samba/SMB) langsung menjadi
Network Drive Windows (misal: Drive Z:, Y:, dst.) di File Explorer pengguna.
Mendukung multi-disk dinamis, deteksi rute (LAN/ZeroTier), pengalihan rute Domain ke ZeroTier IP,
registrasi Windows Credential Vault (cmdkey) ala Zima Client v2.3.5,
dan pelepasan atomik (unmount-before-remount) termasuk pembersihan drive Red-X (ERROR_CONNECTION_UNAVAIL).
100% DINAMIS - ZERO HARDCODED.
"""

import concurrent.futures
import ctypes
import inspect
import ipaddress
import logger_manager
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_REAL_SUBPROCESS_RUN = subprocess.run

_smb_host_cache_lock = threading.Lock()
_smb_shares_cache_lock = threading.Lock()
_alias_1219_lock = threading.RLock()
_purge_gen_lock = threading.Lock()
_purge_generation = 0
_cached_resolved_smb_host = {"key": None, "target": "", "resolved": "", "ts": 0.0}
_cached_smb_shares = {"key": "", "host": "", "shares": [], "ts": 0.0}
_cached_1219_alias = {}

_linked_connections_lock = threading.Lock()
_linked_connections_ensured = False


def _is_elevated_windows_process() -> bool:
    """Mengembalikan True hanya bila berjalan di Windows dengan token Administrator (elevated)."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _get_winreg_mod():
    mod = sys.modules.get("winreg")
    if mod is not None:
        return mod
    try:
        import winreg as _wr
        return _wr
    except Exception:
        return None


def ensure_smb_linked_connections_enabled() -> bool:
    """
    Mengaktifkan policy HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System\\EnableLinkedConnections = 1
    agar drive jaringan SMB yang dipasang saat mode Administrator juga terlihat di File Explorer setelah logon berikutnya.
    """
    global _linked_connections_ensured
    if not _is_elevated_windows_process():
        return False
    wreg = _get_winreg_mod()
    if wreg is None:
        return False
    policy_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
    try:
        with wreg.OpenKey(wreg.HKEY_LOCAL_MACHINE, policy_path, 0, wreg.KEY_READ | wreg.KEY_SET_VALUE) as key:
            try:
                cur_val, _ = wreg.QueryValueEx(key, "EnableLinkedConnections")
                if int(cur_val) == 1:
                    with _linked_connections_lock:
                        _linked_connections_ensured = True
                    return True
            except FileNotFoundError:
                pass
            except Exception:
                pass
            wreg.SetValueEx(key, "EnableLinkedConnections", 0, wreg.REG_DWORD, 1)
        with _linked_connections_lock:
            _linked_connections_ensured = True
        logger_manager.log_info(
            "[SMB Admin] EnableLinkedConnections=1 diaktifkan (berlaku permanen setelah logout/restart Windows)."
        )
        return True
    except Exception as exc:
        logger_manager.log_warning(f"[SMB Admin] Gagal mengatur EnableLinkedConnections: {exc}")
        return False


def _run_cmd_in_explorer_session(run_cmd, timeout_sec: float = 15.0):
    """
    Menjalankan perintah (misal net.exe / cmdkey.exe) di dalam logon session non-elevated milik explorer.exe
    menggunakan CreateProcessWithTokenW agar drive SMB & kredensial langsung terlihat di File Explorer
    meskipun MyServer berjalan sebagai Administrator.
    Mengembalikan tuple (ok: bool, exit_code: int, error: str).
    """
    if not _is_elevated_windows_process():
        return False, -1, "not elevated"
    if not run_cmd:
        return False, -1, "empty command"

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("lpReserved", ctypes.c_wchar_p),
            ("lpDesktop", ctypes.c_wchar_p),
            ("lpTitle", ctypes.c_wchar_p),
            ("dwX", ctypes.c_ulong),
            ("dwY", ctypes.c_ulong),
            ("dwXSize", ctypes.c_ulong),
            ("dwYSize", ctypes.c_ulong),
            ("dwXCountChars", ctypes.c_ulong),
            ("dwYCountChars", ctypes.c_ulong),
            ("dwFillAttribute", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("wShowWindow", ctypes.c_ushort),
            ("cbReserved2", ctypes.c_ushort),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", ctypes.c_void_p),
            ("hStdOutput", ctypes.c_void_p),
            ("hStdError", ctypes.c_void_p),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", ctypes.c_void_p),
            ("hThread", ctypes.c_void_p),
            ("dwProcessId", ctypes.c_ulong),
            ("dwThreadId", ctypes.c_ulong),
        ]

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    user32.GetShellWindow.argtypes = []
    user32.GetShellWindow.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user32.GetWindowThreadProcessId.restype = ctypes.c_ulong

    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.WaitForSingleObject.restype = ctypes.c_ulong
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.TerminateProcess.restype = ctypes.c_int
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int

    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.DuplicateTokenEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.DuplicateTokenEx.restype = ctypes.c_int
    advapi32.CreateProcessWithTokenW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    advapi32.CreateProcessWithTokenW.restype = ctypes.c_int

    h_proc = None
    h_shell_token = ctypes.c_void_p(None)
    h_primary_token = ctypes.c_void_p(None)
    pi = _PROCESS_INFORMATION()

    try:
        hwnd = user32.GetShellWindow()
        if not hwnd:
            return False, -1, "no shell window"
        shell_pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(shell_pid))
        if not shell_pid.value:
            return False, -1, "no shell pid"

        h_proc = kernel32.OpenProcess(0x1000, False, shell_pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h_proc:
            h_proc = kernel32.OpenProcess(0x0400, False, shell_pid.value)  # PROCESS_QUERY_INFORMATION
        if not h_proc:
            return False, -1, "OpenProcess failed"

        if not advapi32.OpenProcessToken(h_proc, 0x0002 | 0x0008, ctypes.byref(h_shell_token)):
            return False, -1, "OpenProcessToken failed"

        # TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID
        if not advapi32.DuplicateTokenEx(h_shell_token, 0x018B, None, 2, 1, ctypes.byref(h_primary_token)):
            return False, -1, "DuplicateTokenEx failed"

        cmdline = subprocess.list2cmdline([str(x) for x in run_cmd])
        cmdline_buf = ctypes.create_unicode_buffer(cmdline)
        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        si.dwFlags = 0x00000001  # STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE

        ok_create = advapi32.CreateProcessWithTokenW(
            h_primary_token,
            0,
            None,
            cmdline_buf,
            0x08000000,  # CREATE_NO_WINDOW
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok_create or not pi.hProcess:
            return False, -1, "CreateProcessWithTokenW failed"

        wait_ms = int(max(1.0, float(timeout_sec)) * 1000)
        wait_res = kernel32.WaitForSingleObject(pi.hProcess, wait_ms)
        if wait_res == 0x00000102:  # WAIT_TIMEOUT
            kernel32.TerminateProcess(pi.hProcess, 1)
            return False, -1, "timeout"

        exit_code = ctypes.c_ulong(1)
        if not kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code)):
            return False, -1, "GetExitCodeProcess failed"
        code_int = int(exit_code.value)
        return (code_int == 0), code_int, ""
    except Exception as exc:
        return False, -1, str(exc)
    finally:
        if pi.hThread:
            kernel32.CloseHandle(pi.hThread)
        if pi.hProcess:
            kernel32.CloseHandle(pi.hProcess)
        if h_primary_token.value:
            kernel32.CloseHandle(h_primary_token)
        if h_shell_token.value:
            kernel32.CloseHandle(h_shell_token)
        if h_proc:
            kernel32.CloseHandle(h_proc)


def _mirror_mount_to_explorer_session(target_drive, unc_path, clean_host, clean_user="", clean_pass="") -> bool:
    """
    Menyalin pemetaan drive SMB dan kredensial ke logon session non-elevated milik explorer.exe
    saat MyServer berjalan sebagai Administrator. Tidak pernah menghapus drive bila net use gagal
    (misal Error 85 ketika EnableLinkedConnections=1 sudah menautkan drive tersebut).
    """
    if not _is_elevated_windows_process():
        return False
    with _linked_connections_lock:
        already_ensured = _linked_connections_ensured
    if not already_ensured:
        ensure_smb_linked_connections_enabled()

    if clean_user and clean_host:
        _run_cmd_in_explorer_session(["cmdkey.exe", f"/delete:{clean_host}"], timeout_sec=4.0)
        ck_cmd = ["cmdkey.exe", f"/add:{clean_host}", f"/user:{clean_user}"]
        if clean_pass:
            ck_cmd.append(f"/pass:{clean_pass}")
        _run_cmd_in_explorer_session(ck_cmd, timeout_sec=4.0)

    cmd_no_pw = ["net.exe", "use", target_drive, unc_path]
    if clean_user:
        cmd_no_pw.append(f"/USER:{clean_user}")
    cmd_no_pw.append("/PERSISTENT:NO")

    ok, rc, err = _run_cmd_in_explorer_session(cmd_no_pw, timeout_sec=12.0)
    if not ok and clean_user and clean_pass:
        cmd_with_pw = ["net.exe", "use", target_drive, unc_path, clean_pass, f"/USER:{clean_user}", "/PERSISTENT:NO"]
        ok, rc, err = _run_cmd_in_explorer_session(cmd_with_pw, timeout_sec=12.0)

    if ok:
        logger_manager.log_info(f"[SMB Admin] Mirror mount {target_drive} -> {unc_path} ke sesi Explorer berhasil.")
    else:
        logger_manager.log_warning(
            f"[SMB Admin] Mirror mount {target_drive} -> {unc_path} ke sesi Explorer selesai dengan kode={rc} ({err or 'non-zero'})."
        )
    return ok


def _run_subprocess_bounded(run_cmd, timeout_sec=18.0, creationflags=0):
    """Menjalankan perintah secara sinkron berbatas waktu dengan membunuh proses anak jika timeout."""
    if subprocess.run is not _REAL_SUBPROCESS_RUN:
        box = {}
        done_ev = threading.Event()

        def _worker():
            try:
                box["res"] = subprocess.run(
                    run_cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                    timeout=timeout_sec,
                )
            except BaseException as exc:
                box["exc"] = exc
            finally:
                done_ev.set()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        if not done_ev.wait(timeout=float(timeout_sec) + 1.0):
            raise subprocess.TimeoutExpired(run_cmd, timeout_sec)
        if "exc" in box:
            raise box["exc"]
        return box["res"]
    proc = subprocess.Popen(
        run_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        raise subprocess.TimeoutExpired(run_cmd, timeout_sec)
    return subprocess.CompletedProcess(run_cmd, proc.returncode, stdout, stderr)


def _run_parallel_drive_actions(items, worker_fn, max_workers=6):
    """Menjalankan aksi teardown/probe per drive secara paralel aman (tanpa overhead jika <= 1 item)."""
    seq = list(items or [])
    if not seq:
        return []
    if len(seq) == 1:
        return [(seq[0], worker_fn(seq[0]))]
    results = []
    workers = max(1, min(int(max_workers or 6), len(seq)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = [(item, pool.submit(worker_fn, item)) for item in seq]
        for item, fut in future_map:
            try:
                results.append((item, fut.result()))
            except Exception:
                results.append((item, None))
    return results


def invalidate_smb_host_cache():
    """Menghapus cache resolusi host SMB agar probe port 445 berikutnya dievaluasi ulang."""
    global _cached_resolved_smb_host
    with _smb_host_cache_lock:
        _cached_resolved_smb_host = {"key": None, "target": "", "resolved": "", "ts": 0.0}


def _is_easytier_tun_disabled():
    """Mengembalikan True hanya bila EasyTier berjalan tanpa adapter Wintun aktif (--no-tun)."""
    try:
        import easytier_manager
        mgr = easytier_manager.get_easytier_manager()
        if mgr is None:
            return False
        if not bool(getattr(mgr, "is_running", lambda: False)()):
            return False
        return not bool(getattr(mgr, "is_tun_active", lambda: True)())
    except Exception:
        return False


def _is_easytier_ip(ip_str, active_et_vip=""):
    """Memeriksa apakah alamat merupakan IP virtual EasyTier (10.126.126.x atau active_et_vip)."""
    clean = sanitize_input(ip_str).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
    if not clean:
        return False
    if clean.startswith("10.126.126."):
        return True
    clean_et = sanitize_input(active_et_vip).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
    return bool(clean_et and clean == clean_et)


_mount_stats_lock = threading.Lock()
_last_mount_all_stats = {"mounted": 0, "total": 0, "failed_shares": [], "host": "", "ts": 0.0}


def get_last_mount_summary():
    """Mengembalikan ringkasan eksekusi mount_all_smb_shares terakhir (termasuk share yang gagal)."""
    with _mount_stats_lock:
        return dict(_last_mount_all_stats, failed_shares=list(_last_mount_all_stats.get("failed_shares") or []))


def _record_mount_all_stats(mounted, total, failed_shares, host=""):
    global _last_mount_all_stats
    with _mount_stats_lock:
        _last_mount_all_stats = {
            "mounted": int(mounted),
            "total": int(total),
            "failed_shares": list(failed_shares or []),
            "host": str(host or ""),
            "ts": time.time(),
        }


def clear_smb_share_cache():
    """Menghapus cache daftar share SMB agar peralihan sumber atau host selalu membaca ulang."""
    global _cached_smb_shares
    with _smb_shares_cache_lock:
        _cached_smb_shares = {"key": "", "host": "", "shares": [], "ts": 0.0}


SHCNE_DRIVEREMOVED = 0x00000080
SHCNE_DRIVEADD = 0x00000100
SHCNE_UPDATEDIR = 0x00001000
SHCNF_PATHW = 0x0005


def _extract_unc_host_and_share(unc_path):
    """Mengekstrak pasangan (host_lowercase, share_name) dari path UNC Windows/POSIX."""
    if not unc_path or not isinstance(unc_path, str):
        return "", ""
    norm = unc_path.strip().replace("/", "\\")
    if not norm.startswith("\\\\"):
        return "", ""
    parts = [p for p in norm.lstrip("\\").split("\\") if p]
    if not parts:
        return "", ""
    host_part = parts[0].strip().lower()
    share_part = parts[1].strip() if len(parts) > 1 else ""
    return host_part, share_part


def get_active_1219_aliases():
    """Mengembalikan salinan peta alias aktif mitigasi Error 1219."""
    with _alias_1219_lock:
        return dict(_cached_1219_alias)


def _collect_configured_myserver_hosts():
    """Mengumpulkan seluruh hostname/IP resmi milik server MyServer dari konfigurasi dan cache aktif."""
    hosts = set()
    try:
        import config_manager
        cfg = config_manager.load_or_create_config()
        servers = cfg.get("servers", []) if isinstance(cfg, dict) else []
        for srv in servers:
            if not isinstance(srv, dict):
                continue
            for key in ("host", "zerotier_virtual_ip", "easytier_virtual_ip"):
                val = sanitize_input(srv.get(key, "")).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
                if val:
                    hosts.add(val)
            for conn in srv.get("connections", []) or []:
                if isinstance(conn, dict):
                    u = conn.get("url", "")
                    h = sanitize_input(u).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
                    if h:
                        hosts.add(h)
    except Exception:
        pass
    with _alias_1219_lock:
        alias_vals = list(_cached_1219_alias.values())
    for v in alias_vals:
        ch = sanitize_input(v).strip().lower()
        if ch:
            hosts.add(ch)
    with _smb_host_cache_lock:
        resolved_cached = _cached_resolved_smb_host.get("resolved")
    if resolved_cached:
        hosts.add(str(resolved_cached).strip().lower())
    return hosts


def _is_reachable_private_lan_host(host: str, timeout: float = 0.45) -> bool:
    """Return True if host is a reachable private LAN IP (non-EasyTier) with SMB port 445 open."""
    clean = sanitize_input(host).strip() if host else ""
    if not clean or _is_easytier_ip(clean):
        return False
    try:
        ip_obj = ipaddress.ip_address(clean)
        if not ip_obj.is_private:
            return False
    except Exception:
        return False
    return bool(is_port_open(clean, 445, timeout=timeout))


def _get_dynamic_host_aliases(
    clean_host,
    zerotier_ip=None,
    alternate_local_hosts=None,
    allow_public_dns_alias=False,
    allow_vpn_alias=None,
):
    """
    Menghasilkan kandidat alias host dinamis yang aman untuk LAN (NetBIOS/PTR lokal cepat,
    alternate IP lokal, ZeroTier non-blocked hanya jika bukan LAN sehat; serta wildcard DNS publik
    hanya jika allow_public_dns_alias=True) untuk memitigasi Windows Error 1219 lintas-sesi.
    """
    aliases = []
    if not clean_host:
        return aliases
    # 1. Resolusi reverse DNS / NetBIOS lokal berbatas waktu (0.3s max)
    nb_clean = _reverse_lookup_fast(clean_host, timeout=0.3)
    if nb_clean and nb_clean.lower() != clean_host.lower() and nb_clean not in aliases:
        aliases.append(nb_clean)
    # 2. Kandidat IP LAN alternatif server yang port 445 merespons
    if alternate_local_hosts:
        for alt in alternate_local_hosts:
            alt_c = sanitize_input(alt).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
            if alt_c and alt_c.lower() != clean_host.lower() and alt_c not in aliases:
                if is_port_open(alt_c, 445, timeout=0.5):
                    aliases.append(alt_c)
    # 3. Kandidat ZeroTier / VPN IP: jangan alihkan host LAN yang masih sehat ke VPN
    use_vpn_alias = allow_vpn_alias if allow_vpn_alias is not None else (not _is_reachable_private_lan_host(clean_host))
    clean_zt = sanitize_input(zerotier_ip).strip() if zerotier_ip else ""
    if use_vpn_alias and clean_zt and clean_zt.lower() != clean_host.lower() and clean_zt not in aliases:
        if not (_is_easytier_tun_disabled() and _is_easytier_ip(clean_zt)):
            if is_port_open(clean_zt, 445, timeout=0.8):
                aliases.append(clean_zt)
    # 4. Wildcard DNS publik (nip.io / sslip.io) dinonaktifkan secara default demi privasi & kecepatan LAN
    if allow_public_dns_alias:
        try:
            ip_obj = ipaddress.ip_address(clean_host)
            if ip_obj.version == 4 and ip_obj.is_private:
                for cand_dns in (f"{clean_host}.nip.io", f"{clean_host.replace('.', '-')}.sslip.io"):
                    try:
                        if socket.gethostbyname(cand_dns) == clean_host and cand_dns not in aliases:
                            aliases.append(cand_dns)
                    except Exception:
                        pass
        except Exception:
            pass
    return aliases


def _notify_windows_explorer_refresh(added_drives=None, removed_drives=None):
    """Memberitahu Windows Shell (Explorer) secara terarah per-drive tanpa flush asosiasi global."""
    if sys.platform != "win32":
        return

    def _norm_drive_root(drv):
        if not drv or not isinstance(drv, str):
            return ""
        c = drv.strip().rstrip("\\/").upper()
        if not c:
            return ""
        if not c.endswith(":"):
            c += ":"
        return f"{c}\\"

    seen_rem = []
    for d in (removed_drives or []):
        r = _norm_drive_root(d)
        if r and r not in seen_rem:
            seen_rem.append(r)

    seen_add = []
    for d in (added_drives or []):
        r = _norm_drive_root(d)
        if r and r not in seen_add:
            seen_add.append(r)

    if not seen_rem and not seen_add:
        return

    try:
        shell32 = ctypes.windll.shell32
        for r in seen_rem:
            shell32.SHChangeNotify(SHCNE_DRIVEREMOVED, SHCNF_PATHW, ctypes.c_wchar_p(r), None)
        for r in seen_add:
            shell32.SHChangeNotify(SHCNE_DRIVEADD, SHCNF_PATHW, ctypes.c_wchar_p(r), None)
    except Exception:
        pass


def notify_local_folder_updated(folder_path: str) -> bool:
    """Memberitahu Windows Shell (Explorer) bahwa isi folder lokal berubah tanpa flush asosiasi global."""
    if sys.platform != "win32" or not folder_path or not isinstance(folder_path, str):
        return False
    clean_path = folder_path.strip()
    if not clean_path:
        return False
    try:
        abs_path = os.path.abspath(clean_path)
        shell32 = ctypes.windll.shell32
        shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, ctypes.c_wchar_p(abs_path), None)
        return True
    except Exception:
        return False


def _get_dos_lanman_target(drive_letter):
    """
    Memeriksa melalui QueryDosDeviceW apakah huruf drive (misal 'Z:') memiliki symbolic link
    kernel ke \\Device\\LanmanRedirector\\... (termasuk drive yatim/Red-X dengan WNet code 1203).
    """
    if sys.platform != "win32" or not drive_letter:
        return ""
    clean_drive = drive_letter.strip().rstrip("\\").upper()
    if not clean_drive.endswith(":"):
        clean_drive += ":"
    try:
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.QueryDosDeviceW(clean_drive, buf, 1024) > 0:
            val = (buf.value or "").strip()
            if "LanmanRedirector" in val:
                return val
    except Exception:
        pass
    return ""


def _remove_dos_lanman_device(drive_letter):
    """
    Menghapus paksa symbolic link \\Device\\LanmanRedirector\\... yang yatim/nyangkut
    menggunakan DefineDosDeviceW (< 1ms) tanpa menyentuh partisi fisik lokal.
    """
    target = _get_dos_lanman_target(drive_letter)
    if not target:
        return False
    clean_drive = drive_letter.strip().rstrip("\\").upper()
    if not clean_drive.endswith(":"):
        clean_drive += ":"
    removed = False
    try:
        if ctypes.windll.kernel32.DefineDosDeviceW(0x00000007, clean_drive, target) != 0:
            removed = True
        if ctypes.windll.kernel32.DefineDosDeviceW(0x00000002, clean_drive, None) != 0:
            removed = True
    except Exception:
        pass
    return removed


def _get_wnet_remote_unc(drive_letter):
    """
    Mengecek status WNetGetConnectionW (serta fallback QueryDosDeviceW LanmanRedirector) untuk huruf drive.
    Mengembalikan tuple (ret_code, unc_path):
    - ret_code == 0 (NO_ERROR): Drive terhubung ke UNC path.
    - ret_code in (1201, 1203): Drive berstatus Disconnected / Red-X / Orphaned LanmanRedirector.
    - lainnya: Bukan network drive.
    """
    if sys.platform != "win32" or not drive_letter:
        return (-1, "")
    clean_drive = drive_letter.strip().rstrip("\\").upper()
    if not clean_drive.endswith(":"):
        clean_drive += ":"
    try:
        buf_len = ctypes.c_ulong(1024)
        buf = ctypes.create_unicode_buffer(1024)
        ret = ctypes.windll.mpr.WNetGetConnectionW(clean_drive, buf, ctypes.byref(buf_len))
        if ret in (0, 1201):
            return (ret, (buf.value or "").strip())
        lanman_target = _get_dos_lanman_target(clean_drive)
        if lanman_target:
            # Ekstrak UNC dari \Device\LanmanRedirector\;Z:000000000010017c\<ServerHost>\Share
            parts = [p for p in lanman_target.split("\\") if p]
            if len(parts) >= 4:
                unc_extracted = "\\\\" + "\\".join(parts[3:])
                return (1203, unc_extracted)
            return (1203, lanman_target)
        return (ret, "")
    except Exception:
        return (-1, "")


def resolve_local_path_to_smb_unc(raw_path):
    """
    Layer-1 non-blocking (< 1 ms) resolver from a Windows local drive or UNC path
    to normalized SMB UNC components. Never spawns subprocesses or calls disk_usage.
    """
    if not isinstance(raw_path, str) or "\x00" in raw_path:
        return (False, "INVALID_PATH")

    p = raw_path.strip()
    if not p:
        return (False, "INVALID_PATH")

    # Strip accidental outer/trailing double quotes (e.g. Explorer `"Z:\"` -> `Z:"`)
    while p.startswith('"') or p.endswith('"'):
        p = p.strip('"').strip()
    if not p:
        return (False, "INVALID_PATH")

    p = p.replace("/", "\\")
    if p[:8].upper() == "\\\\?\\UNC\\":
        p = "\\\\" + p[8:]
    elif p.startswith("\\\\?\\"):
        p = p[4:]

    p = p.strip()
    if not p:
        return (False, "INVALID_PATH")

    # Direct UNC path: \\host\share[\sub...]
    if p.startswith("\\\\"):
        segs = [s for s in p[2:].split("\\") if s]
        if len(segs) < 2:
            return (False, "INVALID_PATH")
        if any(s == ".." for s in segs):
            return (False, "INVALID_PATH")
        host = segs[0].strip().lower()
        share = segs[1].strip()
        if not host or not share or host == "." or share == ".":
            return (False, "INVALID_PATH")
        sub_parts = [s for s in segs[2:] if s and s != "."]
        norm_unc = f"\\\\{host}\\{share}"
        if sub_parts:
            norm_unc += "\\" + "\\".join(sub_parts)
        return (
            True,
            {
                "unc_host": host,
                "share_name": share,
                "sub_parts": sub_parts,
                "unc_path": norm_unc,
                "source_kind": "unc",
            },
        )

    # Windows drive-letter path: X: or X:\...
    if len(p) >= 2 and p[0].isascii() and p[0].isalpha() and p[1] == ":" and (len(p) == 2 or p[2] == "\\"):
        drive_letter = p[0].upper()
        local_segs = [s for s in p[2:].split("\\") if s]
        if any(s == ".." for s in local_segs):
            return (False, "INVALID_PATH")

        ret_code, remote_unc = _get_wnet_remote_unc(f"{drive_letter}:")
        if ret_code not in (0, 1201, 1203) or not isinstance(remote_unc, str) or not remote_unc.strip():
            return (False, "LOCAL_DRIVE")

        norm_remote = remote_unc.strip().replace("/", "\\")
        if norm_remote[:8].upper() == "\\\\?\\UNC\\":
            norm_remote = "\\\\" + norm_remote[8:]
        if not norm_remote.startswith("\\\\"):
            return (False, "LOCAL_DRIVE")

        unc_segs = [s for s in norm_remote[2:].split("\\") if s]
        if len(unc_segs) < 2:
            return (False, "LOCAL_DRIVE")
        if any(s == ".." for s in unc_segs):
            return (False, "INVALID_PATH")

        unc_host = unc_segs[0].strip().lower()
        share_name = unc_segs[1].strip()
        if not unc_host or not share_name or unc_host == "." or share_name == ".":
            return (False, "INVALID_PATH")

        base_sub_parts = [s for s in unc_segs[2:] if s and s != "."]
        local_sub_parts = [s for s in local_segs if s != "."]
        combined_sub_parts = base_sub_parts + local_sub_parts

        full_unc = f"\\\\{unc_host}\\{share_name}"
        if combined_sub_parts:
            full_unc += "\\" + "\\".join(combined_sub_parts)

        return (
            True,
            {
                "unc_host": unc_host,
                "share_name": share_name,
                "sub_parts": combined_sub_parts,
                "unc_path": full_unc,
                "drive_letter": f"{drive_letter}:",
                "source_kind": "drive",
            },
        )

    return (False, "INVALID_PATH")


def _candidate_network_letters():
    """
    Daftar huruf drive (Z: mundur ke D:) yang berpotensi network drive: bit GetLogicalDrives aktif
    atau memiliki symbolic link kernel LanmanRedirector (termasuk drive yatim/Red-X).
    Menghindari pemanggilan WNetGetConnectionW yang bisa memblokir pada huruf drive yang kosong.
    """
    letters = []
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives() if sys.platform == "win32" else 0
    except Exception:
        bitmask = 0xFFFFFFFF
    for i in range(25, 2, -1):
        d = f"{chr(65 + i)}:"
        if (bitmask & (1 << i)) or _get_dos_lanman_target(d):
            letters.append(d)
    return letters


def _reverse_lookup_fast(ip_str, timeout=0.3):
    """
    Reverse DNS/NetBIOS dengan batas waktu ketat, hanya untuk alamat IPv4 privat (LAN/ZeroTier).
    Domain publik atau IP publik tidak pernah di-lookup agar tidak menggantung puluhan detik.
    """
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        if ip_obj.version != 4 or not ip_obj.is_private:
            return ""
    except Exception:
        return ""
    box = [""]

    def _worker():
        try:
            box[0] = (socket.gethostbyaddr(ip_str)[0] or "").strip()
        except Exception:
            pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=float(timeout))
    return box[0]


def _register_windows_credential(host, username, password):
    """
    Standar Zima Client v2.3.5 (service/smb.go):
    Mendaftarkan kredensial SMB ke Windows Credential Manager (cmdkey) agar Windows Explorer
    dan layanan background dapat melakukan autentikasi otomatis tanpa memunculkan popup/hang.
    """
    if sys.platform != "win32" or not host or not username:
        return False
    creationflags = 0x08000000
    clean_h = sanitize_input(host).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
    clean_u = sanitize_input(username)
    clean_p = sanitize_password(password)
    if not clean_h or not clean_u:
        return False
    try:
        _run_subprocess_bounded(["cmdkey.exe", f"/delete:{clean_h}"], timeout_sec=3.0, creationflags=creationflags)
    except Exception:
        pass
    try:
        cmd = ["cmdkey.exe", f"/add:{clean_h}", f"/user:{clean_u}"]
        if clean_p:
            cmd.append(f"/pass:{clean_p}")
        res = _run_subprocess_bounded(cmd, timeout_sec=3.0, creationflags=creationflags)
        if _is_elevated_windows_process():
            _run_cmd_in_explorer_session(["cmdkey.exe", f"/delete:{clean_h}"], timeout_sec=4.0)
            _run_cmd_in_explorer_session(cmd, timeout_sec=4.0)
        return res.returncode == 0
    except Exception:
        return False


def _delete_windows_credential(host):
    """Menghapus kredensial SMB host dari Windows Credential Manager saat sesi dibersihkan."""
    if sys.platform != "win32" or not host:
        return False
    creationflags = 0x08000000
    clean_h = sanitize_input(host).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
    if not clean_h:
        return False
    try:
        _run_subprocess_bounded(["cmdkey.exe", f"/delete:{clean_h}"], timeout_sec=3.0, creationflags=creationflags)
        if _is_elevated_windows_process():
            _run_cmd_in_explorer_session(["cmdkey.exe", f"/delete:{clean_h}"], timeout_sec=3.0)
        return True
    except Exception:
        return False


def _cancel_connection_safe(target_name, force=True, timeout=2.0):
    """Memanggil WNetCancelConnection2W dengan batas waktu ketat; mengembalikan (cancelled_ok, timed_out)."""
    if sys.platform != "win32" or not target_name:
        return False, False
    res_box = [False]

    def _worker():
        try:
            ret = ctypes.windll.mpr.WNetCancelConnection2W(target_name, 0x00000001, bool(force))
            if ret != 0:
                ret = ctypes.windll.mpr.WNetCancelConnection2W(target_name, 0, bool(force))
            res_box[0] = (ret == 0)
        except Exception:
            pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=float(timeout))
    timed_out = t.is_alive()
    return (False if timed_out else res_box[0]), timed_out


def sanitize_input(val):
    """Menghapus karakter berbahaya yang dapat memicu shell injection untuk host/share."""
    if not val:
        return ""
    return re.sub(r'[;&|`$<>"\n\r]', '', str(val)).strip()


def sanitize_password(val):
    """Membersihkan newline/control char tanpa merusak karakter khusus simbol pada password."""
    if not val:
        return ""
    return re.sub(r'[\r\n\0]', '', str(val))


def is_port_open(host, port=445, timeout=1.0):
    """Memeriksa apakah port TCP (default SMB port 445) dapat dihubungi."""
    if not host:
        return False
    try:
        s = socket.create_connection((host, int(port)), timeout=float(timeout))
        s.close()
        return True
    except Exception:
        return False


def _is_domain_or_wan_host(host_str):
    """
    Memeriksa apakah host merupakan Domain FQDN publik atau IP WAN publik
    (memerlukan redirect SMB ke ZeroTier IP karena port 445 diblokir ISP/Cloudflare).
    """
    if not host_str:
        return False
    clean = sanitize_input(host_str).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
    if not clean or clean in ("localhost", "127.0.0.1", "::1") or clean.endswith(".local") or clean.endswith(".lan"):
        return False
    try:
        ip = ipaddress.ip_address(clean)
        if ip.is_loopback:
            return False
        import zerotier_manager
        if zerotier_manager.is_zerotier_ip(clean):
            return False
        if ip in ipaddress.ip_network("100.64.0.0/10"):
            return False
        if ip.is_private:
            return False
        return True
    except ValueError:
        return True


def resolve_smb_host(target_host, server_connections=None, is_domain_route=None, zerotier_ip=None, max_age_seconds=15):
    """
    Menemukan alamat IP yang valid dan aktif untuk layanan Samba (port 445).
    Aturan Ketat Prioritas Jalur (LAN-first & fail-fast):
    1. Rute Domain/WAN: uji lan_candidates dulu (0.45s), lalu remote_candidates (1.0s).
    2. Rute non-Domain: uji clean_h (kecuali EasyTier saat --no-tun), mDNS .local,
       lan_candidates (0.45s), lalu remote_candidates (1.0s).
    3. Fail-fast: kembalikan None jika seluruh kandidat gagal di port 445.
    """
    global _cached_resolved_smb_host
    clean_h = sanitize_input(target_host).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
    clean_zt = sanitize_input(zerotier_ip).strip() if zerotier_ip else ""

    if is_domain_route is None:
        is_domain_route = _is_domain_or_wan_host(clean_h)

    remote_candidates = []
    if clean_zt:
        remote_candidates.append(clean_zt)
    active_et_vip = ""
    try:
        import config_manager
        cfg = config_manager.load_or_create_config()
        active_srv = config_manager.get_active_server(cfg)
        if active_srv:
            zt_vip = (active_srv.get("zerotier_virtual_ip") or "").strip()
            et_vip = (active_srv.get("easytier_virtual_ip") or "").strip()
            active_et_vip = et_vip
            if zt_vip and zt_vip not in remote_candidates:
                remote_candidates.append(zt_vip)
            if et_vip and et_vip not in remote_candidates:
                remote_candidates.append(et_vip)
    except Exception:
        pass

    lan_candidates = []
    if server_connections and isinstance(server_connections, list):
        for c in server_connections:
            if not isinstance(c, dict):
                continue
            c_url = c.get("url", "")
            h_cand = c_url.replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
            if h_cand and h_cand not in lan_candidates and not h_cand.endswith(".local"):
                try:
                    ip_obj = ipaddress.ip_address(h_cand)
                    import zerotier_manager
                    is_zt = (h_cand in remote_candidates) or zerotier_manager.is_zerotier_ip(h_cand) or h_cand.startswith("10.126.126.")
                    if ip_obj.is_private and not is_zt:
                        lan_candidates.append(h_cand)
                except Exception:
                    pass

    et_tun_disabled = _is_easytier_tun_disabled()
    if et_tun_disabled:
        remote_candidates = [ip for ip in remote_candidates if not _is_easytier_ip(ip, active_et_vip)]
        if _is_easytier_ip(clean_zt, active_et_vip):
            clean_zt = ""
        if _is_easytier_ip(clean_h, active_et_vip):
            logger_manager.log_warning(
                f"[SMB Host Resolver] EasyTier dalam mode --no-tun (Wintun tidak aktif); melewati probe langsung ke {clean_h}:445."
            )

    cache_key = (
        clean_h.lower(),
        bool(is_domain_route),
        tuple(lan_candidates),
        tuple(remote_candidates),
        bool(et_tun_disabled),
    )

    if max_age_seconds and max_age_seconds > 0:
        with _smb_host_cache_lock:
            if (
                _cached_resolved_smb_host.get("key") == cache_key
                and _cached_resolved_smb_host.get("resolved")
                and (time.time() - float(_cached_resolved_smb_host.get("ts", 0.0))) < float(max_age_seconds)
            ):
                return _cached_resolved_smb_host["resolved"]

    def _store_cache(resolved_val):
        global _cached_resolved_smb_host
        with _smb_host_cache_lock:
            _cached_resolved_smb_host = {
                "key": cache_key,
                "target": clean_h,
                "resolved": resolved_val,
                "ts": time.time(),
            }

    # A. KONDISI 1: RUTE DOMAIN / WAN AKTIF (LAN-First per D-09.1, lalu Remote P2P)
    if is_domain_route:
        for cand in lan_candidates:
            if is_port_open(cand, 445, timeout=0.45):
                logger_manager.log_info(f"[SMB Host Resolver] Rute Domain aktif namun IP LAN ({cand}:445) responsif -> Menggunakan SMB LAN")
                _store_cache(cand)
                return cand

        for rem_ip in remote_candidates:
            if is_port_open(rem_ip, 445, timeout=1.0):
                logger_manager.log_info(f"[SMB Host Resolver] Rute Domain aktif & Remote P2P sehat -> Mengarahkan SMB ke ({rem_ip}:445)")
                _store_cache(rem_ip)
                return rem_ip

        logger_manager.log_warning(
            "[SMB Host Resolver] Rute Domain aktif namun seluruh probe port 445 (LAN/Remote P2P) gagal -> Fail-fast None."
        )
        return None

    # B. KONDISI 2: HOST RUTE AKTIF PILIHAN PENGGUNA
    if (
        clean_h
        and clean_h not in ("localhost", "127.0.0.1")
        and not (et_tun_disabled and _is_easytier_ip(clean_h, active_et_vip))
        and is_port_open(clean_h, 445, timeout=1.0)
    ):
        logger_manager.log_info(f"[SMB Host Resolver] Terhubung ke SMB Server via Host Rute Aktif ({clean_h}:445)")
        _store_cache(clean_h)
        return clean_h

    # C. KONDISI 3: HOSTNAME .local (mDNS)
    if clean_h.endswith(".local"):
        try:
            resolved_ip = socket.gethostbyname(clean_h)
            if resolved_ip and resolved_ip not in ("127.0.0.1", "localhost"):
                if is_port_open(resolved_ip, 445, timeout=1.0):
                    logger_manager.log_info(f"[SMB Host Resolver] mDNS {clean_h} -> {resolved_ip}")
                    _store_cache(resolved_ip)
                    return resolved_ip
        except Exception:
            pass

    # D. KONDISI 4: FALLBACK KE KANDIDAT LAN LAIN
    for cand in lan_candidates:
        if cand != clean_h and is_port_open(cand, 445, timeout=0.45):
            logger_manager.log_info(f"[SMB Host Resolver] Host rute tidak aktif -> Fallback ke IP LAN ({cand}:445)")
            _store_cache(cand)
            return cand

    # E. KONDISI 5: FALLBACK KE REMOTE CANDIDATES (ZeroTier / non-excluded VPN)
    remote_fallback_order = []
    if clean_zt:
        remote_fallback_order.append(clean_zt)
    for rem_ip in remote_candidates:
        if rem_ip not in remote_fallback_order:
            remote_fallback_order.append(rem_ip)
    for rem_ip in remote_fallback_order:
        if rem_ip != clean_h and is_port_open(rem_ip, 445, timeout=1.0):
            logger_manager.log_info(f"[SMB Host Resolver] Host lokal tidak merespons -> Fallback ke Remote IP ({rem_ip}:445)")
            _store_cache(rem_ip)
            return rem_ip

    logger_manager.log_warning(f"[SMB Host Resolver] Seluruh kandidat SMB untuk {clean_h or '(kosong)'} gagal di port 445 -> Fail-fast None.")
    return None


def fetch_shares_from_zimaos_api(base_url, auth_token, current_user=""):
    """
    Mengambil daftar share folder ZimaOS secara murni dinamis melalui REST API resmi.
    Mendukung CasaOS native local storage shares (/v2_1/files/share) serta
    Samba cloud / Google Drive / rclone shares (/v2/users/samba/user).
    """
    if not base_url or not auth_token:
        return []

    clean_url = base_url.rstrip("/")
    endpoints = ["/v2_1/files/share", "/v2/share/list", "/v2/share"]

    req_headers = {
        "Authorization": f"Bearer {auth_token}",
        "token": auth_token,
        "Accept": "application/json",
        "User-Agent": "MyServer-Desktop-App/3.10.21",
    }

    shares = []
    seen = set()
    current_user_clean = (current_user or "").strip().lower()

    def _ssl_ctx_for_url(target_url):
        try:
            import config_manager
            return config_manager.build_ssl_context_for_url(target_url)
        except Exception:
            return None

    # 1. Coba kueri CasaOS file share endpoints
    for ep in endpoints:
        try:
            url = f"{clean_url}{ep}"
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=3.5, context=_ssl_ctx_for_url(url)) as resp:
                if resp.status == 200:
                    body = json.loads(resp.read().decode("utf-8"))
                    data = body.get("data", body) if isinstance(body, dict) else body
                    if isinstance(data, list):
                        for item in data:
                            if not isinstance(item, dict):
                                continue
                            sh_name = item.get("name")
                            if not sh_name or sh_name in seen:
                                continue
                            status = str(item.get("status", "enable")).lower()
                            if status != "enable":
                                continue

                            # Verifikasi hak akses pengguna aktif jika didefinisikan (case-insensitive & multi-field)
                            permissions = item.get("permission", [])
                            users_list = [str(u).strip().lower() for u in item.get("users", [])]
                            if current_user_clean:
                                permitted = False
                                for p in permissions:
                                    p_user = str(p.get("user", "")).strip().lower()
                                    if p_user == current_user_clean and (p.get("read") or p.get("write")):
                                        permitted = True
                                        break
                                if not permitted and current_user_clean in users_list:
                                    permitted = True
                                if not permitted:
                                    continue

                            shares.append(sh_name)
                            seen.add(sh_name)
                        if shares:
                            break
        except Exception:
            continue

    # 2. Coba kueri Samba users endpoint (/v2/users/samba/user) untuk menangkap share cloud/Google Drive/rclone
    try:
        url = f"{clean_url}/v2/users/samba/user"
        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=3.5, context=_ssl_ctx_for_url(url)) as resp:
            if resp.status == 200:
                body = json.loads(resp.read().decode("utf-8"))
                s_data = body.get("data", body) if isinstance(body, dict) else body
                items_list = s_data if isinstance(s_data, list) else [s_data]
                target_user = None
                for u in items_list:
                    if not isinstance(u, dict):
                        continue
                    u_name = str(u.get("username", "")).strip().lower()
                    if current_user_clean and u_name == current_user_clean:
                        target_user = u
                        break

                if target_user:
                    for perm in target_user.get("permissions", []):
                        if not isinstance(perm, dict):
                            continue
                        p_path = perm.get("path", "").strip()
                        if not p_path:
                            continue
                        b_name = os.path.basename(p_path.rstrip("/"))
                        if b_name and b_name not in seen:
                            shares.append(b_name)
                            seen.add(b_name)
    except Exception:
        pass

    return shares


def _normalize_backend_api_url(raw_url, fallback_host=""):
    """
    Menormalisasi URL rute active_u (LAN / Remote IP P2P / Domain WAN) ke URL REST API
    MyServer Backend (port default 8080) dengan tetap mempertahankan port kustom eksplisit.
    """
    def _extract_fb_host(fb_str):
        cleaned = sanitize_input(fb_str or "").strip()
        if not cleaned:
            return ""
        stripped_br = cleaned.strip("[]")
        try:
            ipaddress.ip_address(stripped_br)
            return stripped_br
        except ValueError:
            pass
        fb_to_parse = cleaned if "://" in cleaned else f"http://{cleaned}"
        try:
            return (urllib.parse.urlparse(fb_to_parse).hostname or "").strip()
        except Exception:
            return ""

    raw = str(raw_url or "").strip()
    fb_h = _extract_fb_host(fallback_host)

    if not raw:
        if not fb_h:
            return ""
        host_fmt = f"[{fb_h}]" if ":" in fb_h and not fb_h.startswith("[") else fb_h
        return f"http://{host_fmt}:8080"

    to_parse = raw if "://" in raw else f"http://{raw}"
    try:
        parsed = urllib.parse.urlparse(to_parse)
    except Exception:
        if not fb_h:
            return ""
        host_fmt = f"[{fb_h}]" if ":" in fb_h and not fb_h.startswith("[") else fb_h
        return f"http://{host_fmt}:8080"

    scheme = (parsed.scheme or "http").lower()
    if scheme not in ("http", "https"):
        scheme = "http"

    host = (parsed.hostname or "").strip()
    try:
        port = parsed.port
    except ValueError:
        port = None

    has_custom_backend_port = port is not None and port not in (80, 443)

    if not host:
        if not fb_h:
            return ""
        host = fb_h
        scheme = "http"
        port = 8080
    elif (
        _is_domain_or_wan_host(host)
        and fb_h
        and not _is_domain_or_wan_host(fb_h)
        and not has_custom_backend_port
    ):
        host = fb_h
        scheme = "http"
        port = 8080
    elif port is None or port in (80, 443):
        if scheme == "https" and port in (None, 443):
            host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
            return f"https://{host_fmt}"
        scheme = "http"
        port = 8080

    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{scheme}://{host_fmt}:{port}"


def fetch_shares_from_backend_api(
    backend_url,
    username="",
    password="",
    auth_token="",
    fallback_host="",
    on_token_refreshed=None,
    return_none_on_error=False,
    skip_remote=True,
):
    """
    Mengambil daftar share disk yang diizinkan dari MyServer Backend (/api/v1/storage/disks).
    Jika auth_token kosong atau mengembalikan HTTP 401 (JWT kedaluwarsa), otomatis melakukan
    re-autentikasi satu kali ke POST /api/v1/auth/verify memakai backend_smb_auth dan
    memberi tahu caller lewat on_token_refreshed(new_token, auth_payload).
    Bila return_none_on_error=True, mengembalikan None saat gagal jaringan/HTTP non-200 agar
    caller dapat membedakan gangguan sementara dari daftar disk kosong otoritatif ([]).
    """
    err_ret = None if return_none_on_error else []
    clean_url = _normalize_backend_api_url(backend_url, fallback_host=fallback_host)
    if not clean_url:
        return err_ret

    clean_user = (username or "").strip()
    raw_pass = password if password is not None else ""
    use_https = clean_url.startswith("https://")

    def _ssl_ctx_for_url(target_url):
        try:
            import config_manager
            return config_manager.build_ssl_context_for_url(target_url)
        except Exception:
            return None

    ssl_ctx = _ssl_ctx_for_url(clean_url) if use_https else None

    def _open_url(req, timeout=4.0):
        req_url = getattr(req, "full_url", "") or clean_url
        req_ctx = _ssl_ctx_for_url(req_url) if req_url.startswith("https://") else None
        if req_ctx is not None:
            return urllib.request.urlopen(req, timeout=timeout, context=req_ctx)
        if use_https and ssl_ctx is not None:
            return urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx)
        return urllib.request.urlopen(req, timeout=timeout)

    def _verify_backend_jwt():
        if not clean_user or not raw_pass:
            return ""
        payload = json.dumps({"username": clean_user, "password": raw_pass}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "close",
            "User-Agent": "MyServer-Desktop-App/4.6.5",
        }
        try:
            req = urllib.request.Request(
                f"{clean_url}/api/v1/auth/verify",
                data=payload,
                headers=headers,
                method="POST",
            )
            with _open_url(req, timeout=4.0) as resp:
                if resp.status == 200:
                    auth_data = json.loads(resp.read().decode("utf-8") or "{}")
                    if isinstance(auth_data, dict):
                        new_tok = str(auth_data.get("access_token") or "").strip()
                        if new_tok:
                            if callable(on_token_refreshed):
                                try:
                                    on_token_refreshed(new_tok, auth_data)
                                except Exception:
                                    pass
                            return new_tok
        except Exception:
            pass
        return ""

    def _request_disks(tok):
        if not tok:
            return 401, []
        headers = {
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json",
            "Connection": "close",
            "User-Agent": "MyServer-Desktop-App/4.6.5",
        }
        try:
            req = urllib.request.Request(
                f"{clean_url}/api/v1/storage/disks",
                headers=headers,
                method="GET",
            )
            with _open_url(req, timeout=4.0) as resp:
                if resp.status == 200:
                    body = json.loads(resp.read().decode("utf-8") or "{}")
                    shares_out = []
                    seen = set()
                    if isinstance(body, dict):
                        for d in body.get("disks", []) or []:
                            if (
                                isinstance(d, dict)
                                and d.get("is_accessible", True)
                                and not (skip_remote and bool(d.get("is_remote", False)))
                                and d.get("name")
                                and d.get("relative_path", None) != ""
                            ):
                                name = str(d["name"]).strip()
                                if name and name not in seen:
                                    seen.add(name)
                                    shares_out.append(name)
                    return 200, shares_out
                return resp.status, []
        except urllib.error.HTTPError as he:
            return he.code, []
        except Exception:
            return 0, []

    token = (auth_token or "").strip()
    verified_this_call = False
    if not token:
        token = _verify_backend_jwt()
        verified_this_call = True
        if not token:
            return err_ret

    status_code, shares = _request_disks(token)
    if status_code == 401 and not verified_this_call and clean_user and raw_pass:
        fresh_token = _verify_backend_jwt()
        if fresh_token:
            status_code, shares = _request_disks(fresh_token)

    return shares if status_code == 200 else err_ret


def get_remote_smb_shares(
    host,
    username="",
    password="",
    auth_token="",
    base_url="",
    max_age_seconds=30,
    force_refresh=False,
    smb_source="zimaos",
    backend_url="",
    on_token_refreshed=None,
    skip_remote=True,
):
    """
    Mendeteksi daftar share folder SMB yang tersedia di server.
    Prioritas 1: Kueri Backend API (/api/v1/storage/disks) saat smb_source=='backend',
                 atau ZimaOS REST API resmi saat smb_source=='zimaos'.
    Prioritas 2: Sesi IPC$ terautentikasi Windows diikuti 'net view \\host'.
    Mengembalikan list nama share disk secara murni dinamis tanpa hardcode.
    """
    global _cached_smb_shares
    clean_h = sanitize_input(host).replace("http://", "").replace("https://", "").split(":")[0]
    if not clean_h:
        return []

    src_mode = (smb_source or "zimaos").strip().lower()
    if src_mode not in ("zimaos", "backend"):
        src_mode = "zimaos"

    now = time.time()
    cache_key = f"{src_mode}:{clean_h}:{username}"
    with _smb_shares_cache_lock:
        if not force_refresh and _cached_smb_shares.get("key") == cache_key and (now - _cached_smb_shares.get("ts", 0)) < max_age_seconds:
            return list(_cached_smb_shares.get("shares", []))

    # 1. Coba kueri API resmi sesuai sumber (Backend vs ZimaOS)
    if src_mode == "backend":
        target_backend_url = (backend_url or base_url or "").strip()
        if not (target_backend_url or clean_h):
            return None
        api_shares = fetch_shares_from_backend_api(
            target_backend_url,
            username=username,
            password=password,
            auth_token=auth_token,
            fallback_host=clean_h,
            on_token_refreshed=on_token_refreshed,
            return_none_on_error=True,
            skip_remote=skip_remote,
        )
        if api_shares is None:
            return None
        with _smb_shares_cache_lock:
            _cached_smb_shares = {"key": cache_key, "host": clean_h, "shares": list(api_shares), "ts": now}
        return list(api_shares)
    else:
        if base_url and auth_token:
            api_shares = fetch_shares_from_zimaos_api(base_url, auth_token, current_user=username)
            if api_shares:
                with _smb_shares_cache_lock:
                    _cached_smb_shares = {"key": cache_key, "host": clean_h, "shares": list(api_shares), "ts": now}
                return list(api_shares)

    # 2. Coba kueri sistem via net.exe view
    creationflags = 0x08000000 if sys.platform == "win32" else 0
    clean_user = sanitize_input(username)
    clean_pass = sanitize_password(password)

    # Autentikasi IPC$ sementara jika kredensial disediakan (mencegah Access Denied)
    ipc_opened = False
    if clean_user and clean_h:
        try:
            ipc_cmd = ["net.exe", "use", f"\\\\{clean_h}\\IPC$"]
            if clean_pass:
                ipc_cmd.append(clean_pass)
            ipc_cmd.extend([f"/USER:{clean_user}", "/PERSISTENT:NO"])
            ipc_res = _run_subprocess_bounded(ipc_cmd, timeout_sec=4.0, creationflags=creationflags)
            if ipc_res.returncode == 0:
                ipc_opened = True
        except Exception:
            pass

    shares = []
    try:
        res = _run_subprocess_bounded(["net.exe", "view", f"\\\\{clean_h}"], timeout_sec=5.0, creationflags=creationflags)
        capture = False
        for line in res.stdout.splitlines():
            if line.startswith("---"):
                capture = True
                continue
            if capture:
                # Tangkap seluruh nama partisi/share hingga kolom tipe 'Disk' (termasuk share dengan karakter spasi)
                m = re.match(r'^(.*?)\s{2,}Disk\b', line, re.IGNORECASE)
                if m:
                    sh_name = m.group(1).strip()
                    if sh_name and not sh_name.endswith("$"):
                        shares.append(sh_name)
                else:
                    # Fallback jika format tabel berbeda namun tetap share bertipe Disk
                    parts = line.split()
                    if len(parts) >= 2 and parts[-1].lower() == "disk":
                        shares.append(" ".join(parts[:-1]))
    except Exception:
        pass
    finally:
        if ipc_opened:
            try:
                _run_subprocess_bounded(["net.exe", "use", f"\\\\{clean_h}\\IPC$", "/DELETE", "/YES"], timeout_sec=3.0, creationflags=creationflags)
            except Exception:
                pass

    if shares:
        with _smb_shares_cache_lock:
            _cached_smb_shares = {"key": cache_key, "host": clean_h, "shares": list(shares), "ts": now}
    return shares


def is_drive_letter_in_use(drive_letter="Z:"):
    """
    Memeriksa secara O(1) via bitmask GetLogicalDrives() + QueryDosDeviceW apakah huruf drive
    sedang dipakai (tanpa pernah memanggil WNetGetConnectionW/MPR pada huruf kosong).
    """
    clean_drive = drive_letter.strip().rstrip("\\").upper()
    if not clean_drive.endswith(":"):
        clean_drive += ":"

    try:
        idx = ord(clean_drive[0].upper()) - 65
        if 0 <= idx < 26:
            raw_mask = ctypes.windll.kernel32.GetLogicalDrives()
            if isinstance(raw_mask, int) and not isinstance(raw_mask, bool):
                if raw_mask != 0 and bool(raw_mask & (1 << idx)):
                    return True
    except Exception:
        pass

    if _get_dos_lanman_target(clean_drive):
        return True

    return False


def get_available_drive_letters(exclude_letters=None):
    """
    Mendeteksi secara O(1) seluruh huruf drive Windows yang kosong via GetLogicalDrives() +
    _get_dos_lanman_target() (tanpa pernah memanggil _get_wnet_remote_unc).
    """
    excluded_set = set()
    if exclude_letters:
        for item in exclude_letters:
            if not item or not isinstance(item, str):
                continue
            c = item.strip().rstrip("\\/").upper()
            if c:
                if not c.endswith(":"):
                    c += ":"
                excluded_set.add(c)
    try:
        raw_mask = ctypes.windll.kernel32.GetLogicalDrives()
        bitmask = raw_mask if (isinstance(raw_mask, int) and not isinstance(raw_mask, bool)) else 0
        available = []
        for i in range(25, 2, -1):
            d = f"{chr(65 + i)}:"
            if d in excluded_set:
                continue
            if not (bitmask & (1 << i)) and not _get_dos_lanman_target(d):
                available.append(d)
        if available:
            return available
    except Exception:
        pass
    return [d for d in ("Z:", "Y:", "X:", "W:", "V:", "U:", "T:", "S:") if d not in excluded_set]


def get_available_drive_letter(preferred="Z:", exclude_letters=None):
    """
    Mencari satu huruf drive kosong secara O(1) tanpa memanggil WNetGetConnectionW.
    """
    excluded_set = set()
    if exclude_letters:
        for item in exclude_letters:
            if not item or not isinstance(item, str):
                continue
            c = item.strip().rstrip("\\/").upper()
            if c:
                if not c.endswith(":"):
                    c += ":"
                excluded_set.add(c)

    clean_p = preferred.strip().rstrip("\\").upper() if preferred else "Z:"
    if not clean_p.endswith(":"):
        clean_p += ":"
    if clean_p not in excluded_set and not is_drive_letter_in_use(clean_p):
        return clean_p

    avail = get_available_drive_letters(exclude_letters=excluded_set)
    return avail[0] if avail else None


def purge_smb_sessions(hosts=None, notify_explorer=True):
    """
    Membersihkan sesi koneksi SMB milik server MyServer secara terarah (mencegah Error 1219)
    tanpa pernah menyentuh network drive/sesi asing milik pengguna.
    """
    global _purge_generation
    clear_smb_share_cache()
    with _purge_gen_lock:
        _purge_generation += 1
    creationflags = 0x08000000 if sys.platform == "win32" else 0
    bs = chr(92)

    target_hosts = set()
    if hosts is None:
        target_hosts.update(_collect_configured_myserver_hosts())
    elif hosts:
        if isinstance(hosts, (list, tuple, set)):
            for h in hosts:
                ch = sanitize_input(h).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
                if ch:
                    target_hosts.add(ch)
        elif isinstance(hosts, str):
            ch = sanitize_input(hosts).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
            if ch:
                target_hosts.add(ch)

    for ch in list(target_hosts):
        nb = _reverse_lookup_fast(ch)
        if nb:
            target_hosts.add(nb)
    with _alias_1219_lock:
        for ch in list(target_hosts):
            if ch in _cached_1219_alias:
                target_hosts.add(_cached_1219_alias[ch])
            elif ch.lower() in _cached_1219_alias:
                target_hosts.add(_cached_1219_alias[ch.lower()])

    target_hosts_lc = {h.lower() for h in target_hosts if h}
    if not target_hosts_lc:
        return

    with _alias_1219_lock:
        for k in list(_cached_1219_alias.keys()):
            if k.lower() in target_hosts_lc:
                _cached_1219_alias.pop(k, None)

    net_use_out = ""
    if sys.platform == "win32":
        try:
            res_nu = _run_subprocess_bounded(["net.exe", "use"], timeout_sec=4.0, creationflags=creationflags)
            net_use_out = res_nu.stdout or ""
        except Exception:
            net_use_out = ""

    session_hosts = set()
    session_drives = set()
    session_lines = []
    for line in net_use_out.splitlines():
        if f"{bs}{bs}" in line:
            m_unc = re.search(r'(\\[^\s].*?)(?:\s{2,}|\s*$)', line)
            unc_val = m_unc.group(1).strip() if m_unc else ""
            m_drv = re.search(r'\b([A-Za-z]:)\b', line)
            drv_val = m_drv.group(1).upper() if m_drv else ""
            if unc_val:
                h_u, _ = _extract_unc_host_and_share(unc_val)
                if h_u:
                    session_hosts.add(h_u)
            if drv_val:
                session_drives.add(drv_val)
            session_lines.append((unc_val, drv_val))

    # 1. Bersihkan drive WNet / LanmanRedirector strictly milik target_hosts_lc (termasuk 1201/1203)
    handled_drives = set()
    if sys.platform == "win32":
        letters = list(_candidate_network_letters())
        for d in session_drives:
            if d not in letters:
                letters.append(d)
        drive_targets = []
        for d in letters:
            wnet_code, wnet_unc = _get_wnet_remote_unc(d)
            if wnet_code in (0, 1201, 1203) and wnet_unc:
                h_part, _ = _extract_unc_host_and_share(wnet_unc)
                if h_part and h_part in target_hosts_lc:
                    drive_targets.append((d, wnet_code))

        def _purge_drive_item(item):
            d_itm, code_itm = item
            _, timed_out = _cancel_connection_safe(d_itm, force=True, timeout=1.5)
            try:
                _run_subprocess_bounded(["net.exe", "use", d_itm, "/DELETE", "/YES"], timeout_sec=2.5, creationflags=creationflags)
            except Exception:
                pass
            if code_itm in (1201, 1203) or not timed_out:
                _remove_dos_lanman_device(d_itm)
            return d_itm

        for item, res_d in _run_parallel_drive_actions(drive_targets, _purge_drive_item):
            handled_drives.add(res_d or item[0])

    # 2. Bersihkan entri sesi di 'net use' strictly milik target_hosts_lc
    try:
        unc_targets = []
        for unc, drv_code in session_lines:
            if drv_code and drv_code in handled_drives:
                continue
            h_part, _ = _extract_unc_host_and_share(unc) if unc else ("", "")
            if not h_part or h_part not in target_hosts_lc:
                continue
            unc_targets.append((unc, drv_code))

        def _purge_unc_item(item):
            u_itm, drv_itm = item
            _cancel_connection_safe(u_itm, force=True, timeout=1.5)
            try:
                _run_subprocess_bounded(["net.exe", "use", u_itm, "/DELETE", "/YES"], timeout_sec=2.5, creationflags=creationflags)
            except Exception:
                pass
            if drv_itm:
                _, timed_out_drv = _cancel_connection_safe(drv_itm, force=True, timeout=1.5)
                try:
                    _run_subprocess_bounded(["net.exe", "use", drv_itm, "/DELETE", "/YES"], timeout_sec=2.5, creationflags=creationflags)
                except Exception:
                    pass
                if not timed_out_drv:
                    _remove_dos_lanman_device(drv_itm)
            return drv_itm

        for _, drv_done in _run_parallel_drive_actions(unc_targets, _purge_unc_item):
            if drv_done:
                handled_drives.add(drv_done)
    except Exception:
        pass

    # 3. Hapus sesi IPC$/root UNC dan cmdkey lokal untuk target_hosts_lc secara terarah
    def _purge_host_item(h_itm):
        try:
            if sys.platform == "win32" and h_itm.lower() in session_hosts:
                _cancel_connection_safe(f"{bs}{bs}{h_itm}{bs}IPC$", force=True, timeout=1.5)
                _cancel_connection_safe(f"{bs}{bs}{h_itm}", force=True, timeout=1.5)
                for target_unc in (f"{bs}{bs}{h_itm}{bs}IPC$", f"{bs}{bs}{h_itm}"):
                    try:
                        _run_subprocess_bounded(["net.exe", "use", target_unc, "/DELETE", "/YES"], timeout_sec=2.5, creationflags=creationflags)
                    except Exception:
                        pass
            _delete_windows_credential(h_itm)
        except Exception:
            pass

    _run_parallel_drive_actions(list(target_hosts), _purge_host_item)

    if _is_elevated_windows_process():
        for d_exp in sorted(handled_drives):
            _run_cmd_in_explorer_session(["net.exe", "use", d_exp, "/DELETE", "/YES"], timeout_sec=3.0)
        for h_exp in sorted(target_hosts):
            _run_cmd_in_explorer_session(["net.exe", "use", f"{bs}{bs}{h_exp}{bs}IPC$", "/DELETE", "/YES"], timeout_sec=3.0)
            _run_cmd_in_explorer_session(["net.exe", "use", f"{bs}{bs}{h_exp}", "/DELETE", "/YES"], timeout_sec=3.0)

    if notify_explorer and handled_drives:
        _notify_windows_explorer_refresh(removed_drives=sorted(handled_drives))


def mount_smb_share(
    host,
    share_name,
    username="",
    password="",
    drive_letter="Z:",
    server_connections=None,
    is_domain_route=None,
    zerotier_ip=None,
    skip_ipc=False,
    notify_explorer=True,
    mounted_drive_out=None,
):
    """
    Melakukan mounting share SMB server ZimaOS ke drive letter Windows.
    Menggunakan arsitektur Zima Client v2.3.5 (service/smb.go):
    1. Registrasi kredensial ke Windows Credential Vault (cmdkey) + pre-auth IPC$.
    2. Menghubungkan target drive ke UNC path via NET USE /PERSISTENT:NO dengan stdin=DEVNULL
       (menghindari interaktif password prompt yang membuat proses hang).
    3. Jika terjadi Error 1219 (konflik sesi), otomatis melakukan purge_smb_sessions
       pada host tersebut dan mengulang pemasangan 1x dengan kredensial penuh; jika terjadi
       Error 85 / 1202 (konflik huruf drive lokal), beralih ke huruf drive bebas tanpa
       melepas share lain pada host yang sama.
    """
    def _record_out_drive(drv):
        if isinstance(mounted_drive_out, list):
            mounted_drive_out.clear()
            mounted_drive_out.append(drv)
        elif isinstance(mounted_drive_out, dict):
            mounted_drive_out["drive"] = drv

    if not share_name:
        return False, "Nama share folder tidak boleh kosong."

    resolved_host = resolve_smb_host(
        target_host=host,
        server_connections=server_connections,
        is_domain_route=is_domain_route,
        zerotier_ip=zerotier_ip,
    )
    if not resolved_host:
        return False, "Host SMB server tidak dapat dijangkau di port 445."
    clean_host = sanitize_input(resolved_host).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
    clean_user = sanitize_input(username)
    clean_pass = sanitize_password(password)

    bs = chr(92)
    target_drive = drive_letter.strip().rstrip(bs).upper()
    if not target_drive.endswith(":"):
        target_drive += ":"

    chosen_share = sanitize_input(share_name).lstrip("/" + bs)
    unc_path = f"{bs}{bs}{clean_host}{bs}{chosen_share}"

    logger_manager.log_info(f"[SMB Mount] Memulai pemasangan {target_drive} -> {unc_path} (User: {clean_user or 'Guest'}, Host: {clean_host})")

    creationflags = 0x08000000 if sys.platform == "win32" else 0

    if is_drive_letter_in_use(target_drive):
        unmount_smb_share(target_drive, notify_explorer=False)
        time.sleep(0.2)

    # Langkah 1 (Standar Zima Client v2.3.5): Daftarkan ke cmdkey terlebih dahulu agar password tak selalu terekspos di CLI
    if clean_user and not skip_ipc:
        _register_windows_credential(clean_host, clean_user, clean_pass)
        try:
            ipc_target = f"{bs}{bs}{clean_host}{bs}IPC$"
            ipc_cmd = ["net.exe", "use", ipc_target, f"/USER:{clean_user}", "/PERSISTENT:NO"]
            ipc_res = _run_subprocess_bounded(ipc_cmd, timeout_sec=4.5, creationflags=creationflags)
            if ipc_res.returncode != 0 and clean_pass:
                _run_subprocess_bounded(["net.exe", "use", ipc_target, clean_pass, f"/USER:{clean_user}", "/PERSISTENT:NO"], timeout_sec=4.5, creationflags=creationflags)
        except Exception as e:
            logger_manager.log_warning(f"[SMB Mount] IPC$ pre-auth notice: {e}")

    # Langkah 2: Mount share dengan cmdkey-first (tanpa password plaintext pada percobaan CLI utama)
    cmd_no_pw = ["net.exe", "use", target_drive, unc_path]
    if clean_user:
        cmd_no_pw.append(f"/USER:{clean_user}")
    cmd_no_pw.append("/PERSISTENT:NO")

    cmd_with_pw = ["net.exe", "use", target_drive, unc_path]
    if clean_user:
        if clean_pass:
            cmd_with_pw.append(clean_pass)
        cmd_with_pw.append(f"/USER:{clean_user}")
    cmd_with_pw.append("/PERSISTENT:NO")

    cmd = cmd_no_pw
    logger_manager.log_info(f"[SMB Mount] Menjalankan (cmdkey-first): {' '.join(cmd)}")

    def _exec_net_use(run_cmd, run_timeout):
        return _run_subprocess_bounded(run_cmd, timeout_sec=run_timeout, creationflags=creationflags)

    try:
        try:
            res = _exec_net_use(cmd, 18.0)
        except subprocess.TimeoutExpired:
            logger_manager.log_warning(
                f"[SMB Mount] Pemasangan {target_drive} ({unc_path}) timeout 18.0s; membersihkan & mencoba ulang 1x..."
            )
            unmount_smb_share(target_drive, notify_explorer=False)
            if not is_port_open(clean_host, 445, timeout=1.5):
                raise
            time.sleep(0.4)
            if is_drive_letter_in_use(target_drive):
                alt_drive = get_available_drive_letter(preferred=target_drive)
                if alt_drive:
                    target_drive = alt_drive
                    cmd[2] = target_drive
                    cmd_with_pw[2] = target_drive
            if clean_user:
                _register_windows_credential(clean_host, clean_user, clean_pass)
            res = _exec_net_use(cmd, 20.0)
        stdout_msg = (res.stdout or "").strip()
        stderr_msg = (res.stderr or "").strip()
        combined_out = f"{stdout_msg} {stderr_msg}".strip()
        logger_manager.log_info(f"[SMB Mount] Hasil kode {res.returncode}: {combined_out}")

        if res.returncode == 0:
            _record_out_drive(target_drive)
            _mirror_mount_to_explorer_session(target_drive, unc_path, clean_host, clean_user, clean_pass)
            if notify_explorer:
                _notify_windows_explorer_refresh(added_drives=[target_drive])
            return True, f"Berhasil memasang {unc_path} ke {target_drive}"

        has_1219 = bool(re.search(r'(?<!\d)1219(?!\d)', combined_out))
        has_drive_conflict = bool(re.search(r'(?<!\d)(85|1202)(?!\d)', combined_out))

        # Fallback alternatif kredensial CLI bila cmdkey-first belum cukup (selain konflik sesi 1219/85/1202)
        if clean_user and clean_pass and not (has_1219 or has_drive_conflict):
            logger_manager.log_info(f"[SMB Mount] Percobaan cmdkey-first gagal ({res.returncode}); mencoba fallback kredensial CLI...")
            alt_res = _run_subprocess_bounded(cmd_with_pw, timeout_sec=18.0, creationflags=creationflags)
            alt_combined = f"{(alt_res.stdout or '').strip()} {(alt_res.stderr or '').strip()}".strip()
            logger_manager.log_info(f"[SMB Mount] Fallback kode {alt_res.returncode}: {alt_combined}")
            if alt_res.returncode == 0:
                _record_out_drive(target_drive)
                _mirror_mount_to_explorer_session(target_drive, unc_path, clean_host, clean_user, clean_pass)
                if notify_explorer:
                    _notify_windows_explorer_refresh(added_drives=[target_drive])
                return True, f"Berhasil memasang {unc_path} ke {target_drive}"
            res = alt_res
            combined_out = alt_combined
            has_1219 = bool(re.search(r'(?<!\d)1219(?!\d)', combined_out))
            has_drive_conflict = bool(re.search(r'(?<!\d)(85|1202)(?!\d)', combined_out))

        # Langkah 3: Pisahkan Error 1219 (konflik sesi lintas-kredensial) vs Error 85/1202 (konflik huruf drive).
        # Pada Error 85/1202 saja, JANGAN memanggil purge_smb_sessions agar share lain yang sudah ter-mount tetap aman.
        if has_1219 or has_drive_conflict:
            cmd = cmd_with_pw
            if has_1219:
                logger_manager.log_warning(f"[SMB Mount] Terdeteksi konflik sesi ({combined_out[:80]}). Menjalankan pembersihan otomatis ala Zima Client...")
                unmount_smb_share(target_drive, notify_explorer=False)
                purge_smb_sessions([clean_host], notify_explorer=False)
                time.sleep(0.45)
                if clean_user:
                    _register_windows_credential(clean_host, clean_user, clean_pass)
                    try:
                        ipc_cmd = ["net.exe", "use", f"{bs}{bs}{clean_host}{bs}IPC$"]
                        if clean_pass:
                            ipc_cmd.append(clean_pass)
                        ipc_cmd.extend([f"/USER:{clean_user}", "/PERSISTENT:NO"])
                        _run_subprocess_bounded(ipc_cmd, timeout_sec=4.5, creationflags=creationflags)
                    except Exception:
                        pass

                if is_drive_letter_in_use(target_drive):
                    alt_drive = get_available_drive_letter(preferred=target_drive, exclude_letters={target_drive})
                    if alt_drive:
                        target_drive = alt_drive
                        cmd[2] = target_drive
            else:
                logger_manager.log_warning(f"[SMB Mount] Terdeteksi konflik huruf drive ({combined_out[:80]}) pada {target_drive}. Mengalihkan huruf drive tanpa purge host...")
                unmount_smb_share(target_drive, notify_explorer=False)
                time.sleep(0.2)
                alt_drive = get_available_drive_letter(preferred=target_drive, exclude_letters={target_drive})
                if alt_drive:
                    target_drive = alt_drive
                    cmd[2] = target_drive
                if clean_user:
                    _register_windows_credential(clean_host, clean_user, clean_pass)

            retry_res = _run_subprocess_bounded(cmd, timeout_sec=18.0, creationflags=creationflags)
            if retry_res.returncode == 0:
                logger_manager.log_info(f"[SMB Mount] Pemasangan berhasil setelah auto-recovery konflik sesi untuk {target_drive}")
                _record_out_drive(target_drive)
                _mirror_mount_to_explorer_session(target_drive, unc_path, clean_host, clean_user, clean_pass)
                if notify_explorer:
                    _notify_windows_explorer_refresh(added_drives=[target_drive])
                return True, f"Berhasil memasang {unc_path} ke {target_drive}"
            stderr_msg = (retry_res.stderr or retry_res.stdout or stderr_msg).strip()

            # Langkah 4: Jika masih Error 1219 (misal proses/sesi lain di PC sedang menahan koneksi ke IP yang sama
            # dengan akun berbeda), gunakan alias host dinamis (NetBIOS/PTR lokal gethostbyaddr, nip.io, atau ZeroTier)!
            if re.search(r'(?<!\d)1219(?!\d)', f"{retry_res.stdout or ''} {retry_res.stderr or ''}"):
                alt_local_hosts = []
                if server_connections and isinstance(server_connections, list):
                    for conn in server_connections:
                        if isinstance(conn, dict):
                            u_alt = conn.get("url", "")
                            h_alt = sanitize_input(u_alt).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
                            if h_alt and h_alt.lower() != clean_host.lower() and not _is_easytier_ip(h_alt):
                                try:
                                    if ipaddress.ip_address(h_alt).is_private and h_alt not in alt_local_hosts:
                                        alt_local_hosts.append(h_alt)
                                except Exception:
                                    pass
                for alias_h in _get_dynamic_host_aliases(
                    clean_host,
                    zerotier_ip=zerotier_ip,
                    alternate_local_hosts=alt_local_hosts,
                ):
                    alias_unc = f"{bs}{bs}{alias_h}{bs}{chosen_share}"
                    if clean_user:
                        _register_windows_credential(alias_h, clean_user, clean_pass)
                    alias_cmd = ["net.exe", "use", target_drive, alias_unc]
                    if clean_user:
                        if clean_pass:
                            alias_cmd.append(clean_pass)
                        alias_cmd.append(f"/USER:{clean_user}")
                    alias_cmd.append("/PERSISTENT:NO")
                    alias_res = _run_subprocess_bounded(alias_cmd, timeout_sec=7.0, creationflags=creationflags)
                    if alias_res.returncode == 0:
                        with _alias_1219_lock:
                            _cached_1219_alias[clean_host] = alias_h
                        logger_manager.log_info(
                            f"[SMB Mount] Pemasangan {target_drive} berhasil via alias dinamis {alias_unc} (mitigasi Error 1219 lintas-sesi)"
                        )
                        _record_out_drive(target_drive)
                        _mirror_mount_to_explorer_session(target_drive, alias_unc, alias_h, clean_user, clean_pass)
                        if notify_explorer:
                            _notify_windows_explorer_refresh(added_drives=[target_drive])
                        return True, f"Berhasil memasang {alias_unc} ke {target_drive}"

        raw_err = stderr_msg or stdout_msg or "Gagal memasang network drive"
        logger_manager.log_error(f"[SMB Mount] Galat pemasangan {target_drive}: {raw_err}")
        return False, f"{raw_err.strip()} (Jalur: {unc_path})"
    except Exception as e:
        logger_manager.log_error(f"[SMB Mount] Exception saat memasang {target_drive}: {e}")
        return False, str(e)


def mount_all_smb_shares(
    host,
    username="",
    password="",
    server_connections=None,
    is_domain_route=None,
    zerotier_ip=None,
    auth_token="",
    base_url="",
    force_refresh=False,
    smb_source="zimaos",
    backend_url="",
    on_token_refreshed=None,
    known_server_hosts=None,
    abort_check=None,
):
    """
    Melakukan mounting seluruh share folder disk server yang tersedia ke huruf drive Windows yang bebas.
    Memverifikasi host UNC & port 445 pada drive MyServer yang sudah terpasang dalam soft_mode
    agar drive zombie ber-IP lama atau tak terjangkau dicabut tanpa menyentuh drive asing,
    serta mendukung pembatalan instan via abort_check saat perpindahan server/akun.
    """
    bs = chr(92)

    def _is_aborted():
        try:
            return bool(callable(abort_check) and abort_check())
        except Exception:
            return False

    known_hosts_lc = set(_collect_configured_myserver_hosts())
    for raw_kh in ([host, zerotier_ip] + list(known_server_hosts or [])):
        if raw_kh:
            kh = sanitize_input(raw_kh).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
            if kh:
                known_hosts_lc.add(kh)
    if server_connections and isinstance(server_connections, list):
        for conn in server_connections:
            if isinstance(conn, dict):
                ch_c = sanitize_input(conn.get("url", "")).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
                if ch_c:
                    known_hosts_lc.add(ch_c)
    with _alias_1219_lock:
        alias_vals = list(_cached_1219_alias.values())
    for av in alias_vals:
        if av:
            known_hosts_lc.add(str(av).strip().lower())

    def _cleanup_foreign_myserver_drives(keep_hosts_lc):
        removed = []
        if sys.platform != "win32":
            return removed
        to_remove = []
        for d in _candidate_network_letters():
            wnet_code, wnet_unc = _get_wnet_remote_unc(d)
            unc_host, _ = _extract_unc_host_and_share(wnet_unc)
            if not unc_host:
                continue
            is_known_myserver = (not known_hosts_lc) or (unc_host in known_hosts_lc) or unc_host.startswith("10.126.126.")
            if not is_known_myserver:
                continue
            if wnet_code in (1201, 1203) or (unc_host not in keep_hosts_lc):
                to_remove.append(d)
        for d_itm, res_ok in _run_parallel_drive_actions(
            to_remove, lambda d_arg: unmount_smb_share(d_arg, notify_explorer=False)
        ):
            if res_ok:
                removed.append(d_itm)
        if removed:
            _notify_windows_explorer_refresh(removed_drives=removed)
        return removed

    if _is_aborted():
        return False, "Pemasangan SMB dibatalkan sebelum dimulai."

    resolved_host = resolve_smb_host(
        target_host=host,
        server_connections=server_connections,
        is_domain_route=is_domain_route,
        zerotier_ip=zerotier_ip,
    )
    if _is_aborted():
        return False, "Pemasangan SMB dibatalkan karena perpindahan server atau akun aktif."
    if not resolved_host:
        _cleanup_foreign_myserver_drives(set())
        _record_mount_all_stats(0, 0, [], host="")
        return False, "Host SMB server tidak dapat dijangkau di port 445."
    clean_host = sanitize_input(resolved_host).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
    if clean_host:
        known_hosts_lc.add(clean_host.lower())
    clean_user = sanitize_input(username)
    clean_pass = sanitize_password(password)

    shares = get_remote_smb_shares(
        host=resolved_host,
        username=username,
        password=password,
        auth_token=auth_token,
        base_url=base_url,
        force_refresh=force_refresh,
        smb_source=smb_source,
        backend_url=backend_url,
        on_token_refreshed=on_token_refreshed,
    )
    if _is_aborted():
        return False, "Pemasangan SMB dibatalkan karena perpindahan server atau akun aktif."
    if shares is None:
        _record_mount_all_stats(0, 0, [], host=clean_host)
        return False, "Gagal mengambil daftar partisi dari Backend (koneksi terputus)."
    if not shares:
        _cleanup_foreign_myserver_drives(set())
        _record_mount_all_stats(0, 0, [], host=clean_host)
        return False, "Tidak ada share folder disk yang terdeteksi di server."

    valid_target_hosts_lc = {clean_host.lower()}
    with _alias_1219_lock:
        alias_host_entry = _cached_1219_alias.get(clean_host) or _cached_1219_alias.get(clean_host.lower())
    if alias_host_entry:
        valid_target_hosts_lc.add(str(alias_host_entry).strip().lower())

    desired_shares_lc = {sanitize_input(sh).lstrip("/" + bs).strip().lower() for sh in shares if sh}

    already_mounted_map = {}
    removed_drives = []
    added_drives = []
    host_reachability_cache = {}

    if sys.platform == "win32":
        stale_to_unmount = []
        for d in _candidate_network_letters():
            wnet_code, wnet_unc = _get_wnet_remote_unc(d)
            unc_host, unc_share = _extract_unc_host_and_share(wnet_unc)
            # Abaikan sepenuhnya network drive milik server/NAS asing
            if unc_host and known_hosts_lc and unc_host not in known_hosts_lc and not unc_host.startswith("10.126.126."):
                continue
            if wnet_code in (1201, 1203):
                if unc_host or not known_hosts_lc:
                    stale_to_unmount.append(d)
            elif wnet_code == 0 and wnet_unc:
                norm_unc = wnet_unc.rstrip(bs).lower()
                drv_type = ctypes.windll.kernel32.GetDriveTypeW(d + bs)
                host_matches = bool(unc_host and unc_host in valid_target_hosts_lc)
                share_wanted = bool(unc_share and unc_share.lower() in desired_shares_lc)
                reachable_ok = False
                if drv_type == 4 and host_matches and share_wanted:
                    if unc_host not in host_reachability_cache:
                        host_reachability_cache[unc_host] = bool(is_port_open(unc_host, 445, timeout=0.6))
                    reachable_ok = host_reachability_cache[unc_host]
                if drv_type != 4 or not host_matches or not share_wanted or not reachable_ok or norm_unc in already_mounted_map:
                    stale_to_unmount.append(d)
                else:
                    already_mounted_map[norm_unc] = d
        for d_itm, _ in _run_parallel_drive_actions(
            stale_to_unmount, lambda d_arg: unmount_smb_share(d_arg, notify_explorer=False)
        ):
            removed_drives.append(d_itm)

    if _is_aborted():
        if removed_drives:
            _notify_windows_explorer_refresh(removed_drives=removed_drives)
        return False, "Pemasangan SMB dibatalkan karena perpindahan server atau akun aktif."

    creationflags = 0x08000000 if sys.platform == "win32" else 0
    if clean_user and clean_host:
        _register_windows_credential(clean_host, clean_user, clean_pass)
        try:
            ipc_cmd = ["net.exe", "use", f"{bs}{bs}{clean_host}{bs}IPC$"]
            if clean_pass:
                ipc_cmd.append(clean_pass)
            ipc_cmd.extend([f"/USER:{clean_user}", "/PERSISTENT:NO"])
            _run_subprocess_bounded(ipc_cmd, timeout_sec=4.5, creationflags=creationflags)
        except Exception:
            pass

    mounted_count = 0
    failed_shares = []
    messages = []
    mounted_share_records = []
    aborted_mid_loop = False

    def _mount_accepts_drive_out():
        try:
            params = inspect.signature(mount_smb_share).parameters
            return (
                "mounted_drive_out" in params
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            )
        except Exception:
            return False

    def _invoke_mount_share(eff_host, sh_name, drv_letter):
        drive_box = []
        kw = {
            "host": eff_host,
            "share_name": sh_name,
            "username": username,
            "password": password,
            "drive_letter": drv_letter,
            "server_connections": server_connections,
            "is_domain_route": is_domain_route,
            "zerotier_ip": zerotier_ip,
            "skip_ipc": True,
            "notify_explorer": False,
        }
        if _mount_accepts_drive_out():
            kw["mounted_drive_out"] = drive_box
        ok_m, msg_m = mount_smb_share(**kw)
        actual_drv = drv_letter
        if ok_m:
            if drive_box and isinstance(drive_box[0], str) and drive_box[0].strip():
                actual_drv = drive_box[0].strip().upper()
                if not actual_drv.endswith(":"):
                    actual_drv += ":"
            else:
                m_drv = re.search(r'\b([A-Za-z]:)\s*$', str(msg_m or ""))
                if m_drv:
                    actual_drv = m_drv.group(1).upper()
        return ok_m, msg_m, actual_drv

    for sh in shares:
        if _is_aborted():
            aborted_mid_loop = True
            break

        chosen_share = sanitize_input(sh).lstrip("/" + bs)
        with _alias_1219_lock:
            effective_host = _cached_1219_alias.get(clean_host) or _cached_1219_alias.get(clean_host.lower()) or resolved_host
        expected_unc_lower = f"{bs}{bs}{clean_host}{bs}{chosen_share}".lower()
        alias_unc_lower = f"{bs}{bs}{effective_host}{bs}{chosen_share}".lower()
        if expected_unc_lower in already_mounted_map or alias_unc_lower in already_mounted_map:
            existing_drv = already_mounted_map.get(expected_unc_lower) or already_mounted_map.get(alias_unc_lower)
            mounted_count += 1
            msg_idx = len(messages)
            messages.append(f"• [Drive {existing_drv}] {sh} (Aktif)")
            mounted_share_records.append({
                "share": sh,
                "drive": existing_drv,
                "expected_unc_lower": expected_unc_lower,
                "alias_unc_lower": alias_unc_lower,
                "msg_idx": msg_idx,
            })
            continue

        target_drive = get_available_drive_letter(preferred="Z:")
        if not target_drive:
            messages.append(f"• {sh}: Tidak ada huruf drive kosong yang tersedia")
            continue

        with _purge_gen_lock:
            purge_gen_before = _purge_generation

        ok, msg, actual_drive = _invoke_mount_share(effective_host, sh, target_drive)
        if _is_aborted():
            if ok:
                try:
                    unmount_smb_share(actual_drive, notify_explorer=False)
                except Exception:
                    pass
            aborted_mid_loop = True
            break

        with _purge_gen_lock:
            purge_occurred = (_purge_generation != purge_gen_before)

        if purge_occurred and mounted_share_records:
            with _alias_1219_lock:
                post_purge_host = _cached_1219_alias.get(clean_host) or _cached_1219_alias.get(clean_host.lower()) or resolved_host
            for rec in list(mounted_share_records):
                if _is_aborted():
                    aborted_mid_loop = True
                    break
                still_alive = False
                if sys.platform == "win32":
                    wnet_c, _ = _get_wnet_remote_unc(rec["drive"])
                    still_alive = (wnet_c == 0)
                if not still_alive:
                    re_target = get_available_drive_letter(preferred=rec["drive"]) or get_available_drive_letter(preferred="Z:")
                    re_ok, re_msg, re_actual = (False, "Tidak ada huruf drive tersedia", rec["drive"])
                    if re_target:
                        re_ok, re_msg, re_actual = _invoke_mount_share(post_purge_host, rec["share"], re_target)
                    old_drv = rec["drive"]
                    if old_drv in added_drives:
                        added_drives[:] = [d for d in added_drives if d != old_drv]
                    if re_ok:
                        rec["drive"] = re_actual
                        already_mounted_map[rec["expected_unc_lower"]] = re_actual
                        new_alias_unc = f"{bs}{bs}{post_purge_host}{bs}{sanitize_input(rec['share']).lstrip('/' + bs)}".lower()
                        rec["alias_unc_lower"] = new_alias_unc
                        already_mounted_map[new_alias_unc] = re_actual
                        added_drives.append(re_actual)
                        messages[rec["msg_idx"]] = f"• [Drive {re_actual}] {rec['share']} (Terpasang)"
                    else:
                        already_mounted_map.pop(rec["expected_unc_lower"], None)
                        already_mounted_map.pop(rec["alias_unc_lower"], None)
                        mounted_share_records.remove(rec)
                        mounted_count = max(0, mounted_count - 1)
                        if rec["share"] not in failed_shares:
                            failed_shares.append(rec["share"])
                        messages[rec["msg_idx"]] = f"• [Drive {old_drv}] {rec['share']} (Gagal: {re_msg})"
            if aborted_mid_loop:
                if ok:
                    try:
                        unmount_smb_share(actual_drive, notify_explorer=False)
                    except Exception:
                        pass
                break

        if ok:
            mounted_count += 1
            already_mounted_map[expected_unc_lower] = actual_drive
            with _alias_1219_lock:
                post_host = _cached_1219_alias.get(clean_host) or _cached_1219_alias.get(clean_host.lower()) or effective_host
            post_alias_unc_lower = f"{bs}{bs}{post_host}{bs}{chosen_share}".lower()
            already_mounted_map[post_alias_unc_lower] = actual_drive
            if actual_drive not in added_drives:
                added_drives.append(actual_drive)
            msg_idx = len(messages)
            messages.append(f"• [Drive {actual_drive}] {sh} (Terpasang)")
            mounted_share_records.append({
                "share": sh,
                "drive": actual_drive,
                "expected_unc_lower": expected_unc_lower,
                "alias_unc_lower": post_alias_unc_lower,
                "msg_idx": msg_idx,
            })
        else:
            failed_shares.append(sh)
            messages.append(f"• [Drive {target_drive}] {sh} (Gagal: {msg})")

    if aborted_mid_loop:
        rollback_targets = list(dict.fromkeys(added_drives))
        if rollback_targets:
            _run_parallel_drive_actions(
                rollback_targets, lambda d_arg: unmount_smb_share(d_arg, notify_explorer=False)
            )
            removed_drives.extend(d for d in rollback_targets if d not in removed_drives)
        if removed_drives:
            _notify_windows_explorer_refresh(removed_drives=removed_drives)
        _record_mount_all_stats(0, len(shares), [], host=clean_host)
        return False, "Pemasangan SMB dibatalkan karena perpindahan server atau akun aktif."

    _record_mount_all_stats(mounted_count, len(shares), failed_shares, host=clean_host)
    if added_drives or removed_drives:
        _notify_windows_explorer_refresh(added_drives=added_drives, removed_drives=removed_drives)
    summary = f"Berhasil memasang {mounted_count} dari {len(shares)} partisi disk:\n" + "\n".join(messages)
    return (mounted_count > 0), summary


def unmount_all_smb_shares(allowed_hosts=None, allowed_prefixes=None):
    """
    Melepaskan hanya network drive milik host server MyServer (fail-safe host scoping).
    Tidak pernah menyentuh drive fisik lokal atau network drive asing milik pengguna.
    """
    if allowed_hosts is None and allowed_prefixes is None:
        allowed_hosts_lc = _collect_configured_myserver_hosts()
        prefix_list = ()
    else:
        allowed_hosts_lc = set()
        for h in (allowed_hosts or []):
            ch = sanitize_input(h).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip().lower()
            if ch:
                allowed_hosts_lc.add(ch)
        prefix_list = tuple(str(p).strip().lower() for p in (allowed_prefixes or []) if p and str(p).strip())

    if not allowed_hosts_lc and not prefix_list:
        logger_manager.log_warning("[SMB Unmount] allowed_hosts/allowed_prefixes kosong; melewati unmount demi keamanan drive asing.")
        return 0

    drives_to_unmount = []
    for d in _candidate_network_letters():
        try:
            drv_type = ctypes.windll.kernel32.GetDriveTypeW(d + "\\") if sys.platform == "win32" else 0
            wnet_code, wnet_unc = _get_wnet_remote_unc(d)
            if drv_type == 4 or wnet_code in (0, 1201, 1203):
                unc_host, _ = _extract_unc_host_and_share(wnet_unc)
                if not unc_host:
                    continue
                host_allowed = (unc_host in allowed_hosts_lc) or any(unc_host.startswith(p) for p in prefix_list)
                if not host_allowed:
                    continue
                drives_to_unmount.append(d)
        except Exception:
            pass

    unmounted = 0
    removed_drives = []
    for d_itm, res_ok in _run_parallel_drive_actions(
        drives_to_unmount, lambda d_arg: unmount_smb_share(d_arg, notify_explorer=False)
    ):
        if res_ok:
            unmounted += 1
            removed_drives.append(d_itm)

    if removed_drives:
        _notify_windows_explorer_refresh(removed_drives=removed_drives)
    return unmounted


def unmount_smb_share(drive_letter="Z:", notify_explorer=True):
    """
    Melepaskan network mapping SMB secara bersih; membatasi DefineDosDeviceW strictly
    pada tautan Red-X/yatim wnet_code in (1201, 1203) atau setelah WNetCancelConnection2W selesai tanpa timeout.
    """
    clean_drive = drive_letter.strip().rstrip("\\").upper()
    if not clean_drive.endswith(":"):
        clean_drive += ":"

    unmounted_ok = False
    initial_wnet_code = -1
    cancel_timed_out = False
    if sys.platform == "win32":
        initial_wnet_code, _ = _get_wnet_remote_unc(clean_drive)
        cancelled_ok, cancel_timed_out = _cancel_connection_safe(clean_drive, force=True, timeout=2.0)
        if cancelled_ok:
            unmounted_ok = True

    creationflags = 0x08000000 if sys.platform == "win32" else 0
    try:
        res = _run_subprocess_bounded(
            ["net.exe", "use", clean_drive, "/DELETE", "/YES"],
            timeout_sec=2.5,
            creationflags=creationflags,
        )
        if res.returncode == 0:
            unmounted_ok = True
    except Exception:
        pass

    if sys.platform == "win32":
        allow_dos_cleanup = False
        if initial_wnet_code in (1201, 1203):
            allow_dos_cleanup = True
        elif not cancel_timed_out:
            post_code, _ = _get_wnet_remote_unc(clean_drive)
            if post_code != 0:
                allow_dos_cleanup = True
        if allow_dos_cleanup and _remove_dos_lanman_device(clean_drive):
            unmounted_ok = True

    if _is_elevated_windows_process():
        _run_cmd_in_explorer_session(["net.exe", "use", clean_drive, "/DELETE", "/YES"], timeout_sec=3.0)

    if notify_explorer and unmounted_ok:
        _notify_windows_explorer_refresh(removed_drives=[clean_drive])
    return unmounted_ok


def preflight_smb_port(host, timeout=0.8):
    """Memeriksa keterjangkauan TCP port 445 sebelum meluncurkan File Explorer (batas <= 0.8s)."""
    clean_h = sanitize_input(host).replace("http://", "").replace("https://", "").split("/")[0].split(":")[0].strip()
    if not clean_h:
        return False
    bounded_timeout = min(float(timeout), 0.8) if timeout is not None else 0.8
    if bounded_timeout <= 0:
        bounded_timeout = 0.8
    return bool(is_port_open(clean_h, 445, timeout=bounded_timeout))


def _probe_drive_readonly_liveness(target_path, timeout=0.8):
    """
    Uji keterbacaan read-only berbatas waktu (<0.8s) pada root drive via os.scandir.
    Menangkap drive yang macet di level RPC/FUSE tanpa menulis file dummy (aman untuk share read-only & Google Drive).
    """
    bounded = min(float(timeout or 0.8), 0.8)
    if bounded <= 0:
        bounded = 0.8
    done_ev = threading.Event()
    outcome = {"ok": False, "err": None}

    def _scan():
        try:
            with os.scandir(target_path) as it:
                next(it, None)
            outcome["ok"] = True
        except PermissionError:
            outcome["ok"] = True
        except Exception as exc:
            outcome["err"] = exc
        finally:
            done_ev.set()

    threading.Thread(target=_scan, daemon=True, name="smb-readonly-probe").start()
    if not done_ev.wait(timeout=bounded):
        return False, f"Drive {target_path} macet pada probe read-only (>{bounded:.1f}s); tidak membuka Explorer."
    if outcome["ok"]:
        return True, "ok"
    return False, f"Drive {target_path} tidak dapat diakses: {outcome['err']}"


def open_drive_in_explorer(drive_letter="Z:", timeout=0.8, expected_host=None):
    """
    Membuka drive network yang ter-mount di File Explorer setelah preflight status, TCP port 445,
    kecocokan host UNC aktual, dan bounded read-only liveness check.
    Mengembalikan tuple (bool, str).
    """
    clean_drive = drive_letter.strip().rstrip("\\").upper()
    if not clean_drive.endswith(":"):
        clean_drive += ":"

    target_path = f"{clean_drive}\\"
    if sys.platform == "win32":
        wnet_code, wnet_unc = _get_wnet_remote_unc(clean_drive)
        if wnet_code in (1201, 1203):
            return False, f"Drive {clean_drive} terputus atau tidak aktif; tidak membuka Explorer."
        if wnet_code == 0 and wnet_unc:
            unc_host, _ = _extract_unc_host_and_share(wnet_unc)
            if expected_host and unc_host and unc_host.lower() != str(expected_host).strip().lower():
                return False, f"Target UNC {clean_drive} ({unc_host}) tidak cocok dengan host aktif ({expected_host})."
            if unc_host and not preflight_smb_port(unc_host, timeout=timeout):
                return False, f"Host SMB ({unc_host}:445) tidak merespons; pembukaan {clean_drive} dibatalkan agar Explorer tidak hang."
        if os.name == "nt" or os.path.exists(target_path):
            live_ok, live_msg = _probe_drive_readonly_liveness(target_path, timeout=timeout)
            if not live_ok:
                return False, live_msg

    try:
        if sys.platform == "win32":
            os.startfile(target_path)
            return True, f"Membuka {clean_drive} di File Explorer"
        else:
            subprocess.Popen(["explorer.exe", target_path])
            return True, f"Membuka {clean_drive} di File Explorer"
    except Exception as e:
        return False, str(e)


def open_unc_root_in_explorer(host, server_connections=None, is_domain_route=None, zerotier_ip=None, timeout=0.8):
    r"""
    Membuka folder akar jaringan server (\\IP_Server\) di File Explorer setelah preflight port 445.
    Mengembalikan tuple (bool, str).
    """
    resolved_host = resolve_smb_host(
        target_host=host,
        server_connections=server_connections,
        is_domain_route=is_domain_route,
        zerotier_ip=zerotier_ip,
    )
    if not resolved_host or not preflight_smb_port(resolved_host, timeout=timeout):
        return False, f"Host SMB ({resolved_host or host}:445) tidak dapat dijangkau; pembukaan UNC dibatalkan agar Explorer tidak hang."
    unc_path = f"\\\\{resolved_host}"
    try:
        if sys.platform == "win32":
            os.startfile(unc_path)
            return True, f"Membuka {unc_path} di File Explorer"
        else:
            subprocess.Popen(["explorer.exe", unc_path])
            return True, f"Membuka {unc_path} di File Explorer"
    except Exception as e:
        return False, str(e)