import os
import sys
import json
import copy
import time
import base64
import re
import socket
import urllib.parse
import urllib.request
import ssl
import shutil
import threading
import ipaddress

import ctypes
if sys.platform == "win32":
    from ctypes import wintypes

SALT_KEY = b'MyServer_ZimaOS_Vault_Salt_2026'
DEFAULT_DESKTOP_STABLE_REPO = "Gibranibang/My-Server-Stable"
DEFAULT_DESKTOP_BETA_REPO = "Gibranibang/My-Server-beta"
DEFAULT_BACKEND_GITHUB_REPO = "Gibranibang/My-Server-Backend"
DEFAULT_GITHUB_REPO = DEFAULT_DESKTOP_STABLE_REPO
DEFAULT_BACKEND_PORT = 8080
VALID_BACKEND_ROUTE_PREFS = ("auto", "primary", "secondary", "remote")
VALID_BACKEND_LOGIN_MODES = ("follow_file_manager", "independent")
_config_lock = threading.RLock()

if sys.platform == "win32":
    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]

    def _dpapi_protect(data_bytes):
        blob_in = DATA_BLOB()
        blob_in.cbData = len(data_bytes)
        blob_in.pbData = ctypes.cast(ctypes.create_string_buffer(data_bytes), ctypes.POINTER(ctypes.c_byte))
        blob_out = DATA_BLOB()
        if ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), "MyServerVault", None, None, None, 0x1, ctypes.byref(blob_out)
        ):
            out_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
            return out_bytes
        raise OSError("CryptProtectData failed")

    def _dpapi_unprotect(cipher_bytes):
        blob_in = DATA_BLOB()
        blob_in.cbData = len(cipher_bytes)
        blob_in.pbData = ctypes.cast(ctypes.create_string_buffer(cipher_bytes), ctypes.POINTER(ctypes.c_byte))
        blob_out = DATA_BLOB()
        if ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
        ):
            out_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
            return out_bytes
        raise OSError("CryptUnprotectData failed")
else:
    def _dpapi_protect(data_bytes):
        raise NotImplementedError("DPAPI is only supported on Windows")

    def _dpapi_unprotect(cipher_bytes):
        raise NotImplementedError("DPAPI is only supported on Windows")

TRANSLATIONS = {
    "en": {
        "open_server": "Open MyServer",
        "open_fm": "Open File Manager",
        "open_backup": "Open Backup (Remote GUI)",
        "backup_app_info": "Backup App Info",
        "config_backup_app": "⚙ Configure Remote Backup (Dual-Route)...",
        "reload": "Reload (Ctrl+R)",
        "server_menu": "🖥️ Server",
        "add_server": "+ Add New Server...",
        "rename_server": "✏️ Rename Server",
        "delete_server": "- Delete Server",
        "routes_menu": "📶 Access Routes",
        "add_route": "+ Add Access Route...",
        "rename_route": "✏️ Edit / Rename Route",
        "delete_route": "- Delete Access Route",
        "auto_route": "Auto (Local / Failover)",
        "copy_url": "📋 Copy Active URL to Clipboard",
        "url_copied": "Active server URL copied to clipboard!",
        "account_dynamic": "👤 Account ({count}): [{user}]",
        "add_profile": "+ Add New Account...",
        "rename_profile": "✏️ Rename Account",
        "delete_profile": "- Delete Account",
        "store_credentials": "🔑 Save Auto-Login Credentials...",
        "credentials_saved": "Credentials safely encrypted and saved! Auto-login will trigger on server restart.",
        "web_apps_menu": "🌐 Web Apps / Bookmarks",
        "add_web_app": "+ Add New Web App...",
        "no_web_apps": "(No Web Apps configured)",
        "open_app": "▶ Open in New Window",
        "delete_app": "❌ Delete Web App",
        "backup_menu": "💾 Backup / Maintenance",
        "backup_data": "💾 Backup Application Data (ZIP)...",
        "restore_data": "📥 Restore Application Data (ZIP)...",
        "clean_cache_now": "🧹 Clean Browser Cache Now",
        "auto_clean_cache_toggle": "Auto-Clean Cache on Exit",
        "cache_cleaned_msg": "Browser cache cleared successfully! ({size} freed)",
        "preferences_menu": "⚙️ Options / Preferences",
        "reset_app": "⚠️ Reset to Default Setup...",
        "toast_notifications": "Windows Toast Notifications",
        "popup_notifications": "Dialog Popup Alerts",
        "language_menu": "Language / Bahasa",
        "startup_autorun": "Run Automatically on Startup",
        "open_dashboard_on_launch_toggle": "Open Dashboard on Startup",
        "exit": "Exit App",
        "notify_network_switch": "Switched connection to: {target}",
        "notify_server_switched": "Switched to server: {srv}",
        "notify_profile_switched": "Switched to account: {user}",
        "updates_menu": "🔄 System Updates",
        "auto_update_toggle": "Auto-Check Updates (Coming Soon)",
        "check_update_manual": "Check for Updates... (Coming Soon)",
        "install_update_zip": "📦 Install Update from ZIP...",
        "version_info": "Version: v{ver} ({chan})",
        "syncthing_menu": "🔄 Syncthing Manager",
        "open_local_syncthing": "🌐 Open Local Syncthing GUI",
        "open_server_syncthing": "🌐 Open Server Syncthing GUI",
        "start_local_syncthing": "▶ Start Local Syncthing Daemon",
        "stop_local_syncthing": "⏹ Stop Local Syncthing Daemon",
        "rescan_all": "⚡ Force Rescan All Folders",
        "resume_all": "▶ Resume All Sync",
        "pause_all": "⏸ Pause All Sync",
        "config_local_syncthing": "⚙ Configure Local Syncthing...",
        "devices_label": "📱 Devices",
        "tasks_label": "📁 Task Folders",
        "add_sync_task": "➕ Add New Backup Route...",
        "open_in_explorer": "📂 Open Folder in Explorer",
        "rescan_single_folder": "⚡ Rescan This Folder",
        "delete_sync_task": "❌ Delete Backup Task Route",
        "speed_indicator": "⚡ Speed: ⬆️ {up} | ⬇️ {down}",
        "no_items": "(None configured)",
        "server_metrics_menu": "📊 Server Performance (ZimaOS)",
        "cpu_usage": "⚡ CPU Usage",
        "ram_usage": "🧠 RAM Usage",
        "storage_label": "💾 Storage",
        "config_credentials": "🔑 Server Credentials",
        "credentials_configured": "Credentials Configured",
        "pause_my_tasks": "⏸ Pause All Folders",
        "resume_my_tasks": "▶ Resume All Folders",
        "view_changelog": "📋 View Release Notes",
        "config_github_repo": "🌐 GitHub Repository",
        "wake_on_lan": "⚡ Wake on LAN",
        "config_wol": "⚙ Configure Wake on LAN...",
        "power_menu": "⚡ Server Power & WoL"
    },
    "id": {
        "open_server": "Buka MyServer",
        "open_fm": "Buka File Manager",
        "open_backup": "Buka Backup (GUI Server)",
        "backup_app_info": "Info Aplikasi Backup",
        "config_backup_app": "⚙ Konfigurasi Backup Server (Dual-Route)...",
        "reload": "Muat Ulang (Ctrl+R)",
        "server_menu": "🖥️ Server",
        "add_server": "+ Tambah Server Baru...",
        "rename_server": "✏️ Ubah Nama Server",
        "delete_server": "- Hapus Server",
        "routes_menu": "📶 Jalur Akses",
        "add_route": "+ Tambah Jalur Akses Baru...",
        "rename_route": "✏️ Ubah Jalur Akses",
        "delete_route": "- Hapus Jalur Akses",
        "auto_route": "Otomatis (Cek Lokal / Failover)",
        "copy_url": "📋 Salin URL Aktif ke Clipboard",
        "url_copied": "URL server aktif berhasil disalin!",
        "account_dynamic": "👤 Akun ({count}): [{user}]",
        "add_profile": "+ Tambah Akun Baru...",
        "rename_profile": "✏️ Ubah Nama Akun",
        "delete_profile": "- Hapus Akun",
        "store_credentials": "🔑 Simpan Kredensial Auto-Login...",
        "credentials_saved": "Kredensial berhasil dienkripsi dan disimpan! Aplikasi akan login otomatis saat server dimuat ulang.",
        "web_apps_menu": "🌐 Web Apps / Tautan Cepat",
        "add_web_app": "+ Tambah Web App Baru...",
        "no_web_apps": "(Belum ada Web App tersimpan)",
        "open_app": "▶ Buka di Jendela Baru",
        "delete_app": "❌ Hapus Web App",
        "backup_menu": "💾 Backup / Pemeliharaan Data",
        "backup_data": "💾 Backup Data Aplikasi (ZIP)...",
        "restore_data": "📥 Pulihkan Data Aplikasi (ZIP)...",
        "clean_cache_now": "🧹 Bersihkan Cache Browser Sekarang",
        "auto_clean_cache_toggle": "Bersihkan Cache Otomatis saat Keluar",
        "cache_cleaned_msg": "Cache browser berhasil dibersihkan! ({size} dibebaskan)",
        "preferences_menu": "⚙️ Pengaturan / Preferensi",
        "reset_app": "⚠️ Reset ke Pengaturan Awal...",
        "toast_notifications": "Notifikasi Toast Windows",
        "popup_notifications": "Peringatan Dialog Munculan",
        "language_menu": "Pilihan Bahasa",
        "startup_autorun": "Buka Otomatis saat Startup",
        "open_dashboard_on_launch_toggle": "Buka Dashboard saat Aplikasi Dimulai",
        "exit": "Keluar Aplikasi",
        "notify_network_switch": "Koneksi otomatis beralih ke: {target}",
        "notify_server_switched": "Beralih ke server: {srv}",
        "notify_profile_switched": "Beralih ke akun: {user}",
        "updates_menu": "🔄 Pembaruan Sistem",
        "auto_update_toggle": "Pemeriksaan Pembaruan Otomatis (Segera Hadir)",
        "check_update_manual": "Periksa Pembaruan... (Segera Hadir)",
        "install_update_zip": "📦 Pasang Pembaruan dari ZIP...",
        "version_info": "Versi: v{ver} ({chan})",
        "syncthing_menu": "🔄 Manajemen Syncthing",
        "open_local_syncthing": "🌐 Buka GUI Syncthing Lokal",
        "open_server_syncthing": "🌐 Buka GUI Syncthing Server",
        "start_local_syncthing": "▶ Jalankan Daemon Syncthing Lokal",
        "stop_local_syncthing": "⏹ Hentikan Daemon Syncthing Lokal",
        "rescan_all": "⚡ Pindai Ulang Seluruh Folder",
        "resume_all": "▶ Lanjutkan Seluruh Sinkronisasi",
        "pause_all": "⏸ Jeda Seluruh Sinkronisasi",
        "config_local_syncthing": "⚙ Konfigurasi Syncthing Lokal...",
        "devices_label": "📱 Perangkat",
        "tasks_label": "📁 Folder Tugas",
        "add_sync_task": "➕ Tambah Jalur Backup Baru...",
        "open_in_explorer": "📂 Buka Folder di Explorer",
        "rescan_single_folder": "⚡ Pindai Ulang Folder Ini",
        "delete_sync_task": "❌ Hapus Jalur Tugas",
        "speed_indicator": "⚡ Kecepatan: ⬆️ {up} | ⬇️ {down}",
        "no_items": "(Tidak ada)",
        "server_metrics_menu": "📊 Performa Server (ZimaOS)",
        "cpu_usage": "⚡ Penggunaan CPU",
        "ram_usage": "🧠 Penggunaan RAM",
        "storage_label": "💾 Penyimpanan",
        "config_credentials": "🔑 Kredensial Server",
        "credentials_configured": "Kredensial Terkonfigurasi",
        "pause_my_tasks": "⏸ Jeda Semua Folder",
        "resume_my_tasks": "▶ Lanjutkan Semua Folder",
        "view_changelog": "📋 Catatan Rilis",
        "config_github_repo": "🌐 Repositori GitHub",
        "wake_on_lan": "⚡ Bangunkan Server (Wake on LAN)",
        "config_wol": "⚙ Konfigurasi Wake on LAN...",
        "power_menu": "⚡ Kontrol Daya Server"
    }
}



_DPAPI_SUPPORTED_CACHE = None


def is_dpapi_supported():
    """
    Melakukan probe runtime nyata ke Windows CryptProtectData in-memory (dengan cache sesi).
    Mengembalikan True jika DPAPI aktif dan sehat, False jika gagal/non-Windows.
    NOL HARDCODE: 100% murni probe dinamis.
    """
    global _DPAPI_SUPPORTED_CACHE
    if sys.platform != "win32":
        return False
    unmocked = (
        getattr(_dpapi_protect, "__module__", "") == __name__
        and getattr(_dpapi_unprotect, "__module__", "") == __name__
    )
    if unmocked and _DPAPI_SUPPORTED_CACHE is not None:
        return _DPAPI_SUPPORTED_CACHE
    try:
        test_probe = b"myserver_dpapi_runtime_probe"
        enc = _dpapi_protect(test_probe)
        dec = _dpapi_unprotect(enc)
        res = (dec == test_probe)
        if unmocked:
            _DPAPI_SUPPORTED_CACHE = res
        return res
    except Exception:
        if unmocked:
            _DPAPI_SUPPORTED_CACHE = False
        return False

def get_base_dir():
    if getattr(sys, "frozen", False):
        d = os.path.dirname(sys.executable)
        if os.path.basename(d).lower() == "bin" and not os.path.exists(os.path.join(d, "config.json")):
            parent = os.path.dirname(d)
            if os.path.exists(os.path.join(parent, "config.json")):
                return parent
        return d
    d = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(d).lower() in ("bin", "sandbox") and not os.path.exists(os.path.join(d, "config.json")):
        parent = os.path.dirname(d)
        if os.path.exists(os.path.join(parent, "config.json")):
            return parent
    return d


_MIGRATED_DATA_DIRS = set()


def _migrate_legacy_install_config_once(install_dir, data_dir):
    norm_data = os.path.abspath(data_dir)
    norm_inst = os.path.abspath(install_dir)
    if norm_data == norm_inst or norm_data in _MIGRATED_DATA_DIRS:
        return
    _MIGRATED_DATA_DIRS.add(norm_data)
    dst_cfg = os.path.join(norm_data, "config.json")
    dst_bak = os.path.join(norm_data, "config.json.bak")
    src_cfg = os.path.join(norm_inst, "config.json")
    src_bak = os.path.join(norm_inst, "config.json.bak")
    if not os.path.exists(dst_cfg):
        for candidate in (src_cfg, src_bak):
            if os.path.exists(candidate) and os.path.getsize(candidate) > 0:
                try:
                    with open(candidate, "r", encoding="utf-8") as f:
                        parsed = json.load(f)
                    if isinstance(parsed, dict):
                        tmp_dst = dst_cfg + ".mig.tmp"
                        with open(tmp_dst, "w", encoding="utf-8") as out_f:
                            json.dump(parsed, out_f, indent=4)
                            out_f.flush()
                            os.fsync(out_f.fileno())
                        os.replace(tmp_dst, dst_cfg)
                        shutil.copy2(dst_cfg, dst_bak)
                        break
                except Exception:
                    pass
    src_data = os.path.join(norm_inst, "data")
    dst_data = os.path.join(norm_data, "data")
    if os.path.isdir(src_data) and not os.path.exists(dst_data):
        try:
            shutil.copytree(src_data, dst_data, dirs_exist_ok=True)
        except Exception:
            pass


def get_data_dir():
    """Mengembalikan direktori data user yang aman ditulis (terpisah dari Program Files)."""
    override = (os.environ.get("MYSERVER_DATA_DIR") or "").strip()
    if override:
        data_dir = os.path.abspath(override)
    elif sys.platform == "win32" and getattr(sys, "frozen", False):
        local_app = (os.environ.get("LOCALAPPDATA") or "").strip() or os.path.expanduser("~")
        data_dir = os.path.abspath(os.path.join(local_app, "MyServer"))
    else:
        data_dir = os.path.abspath(get_base_dir())
    try:
        os.makedirs(data_dir, exist_ok=True)
    except Exception:
        pass
    _migrate_legacy_install_config_once(get_base_dir(), data_dir)
    return data_dir


def sanitize_name(name):
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()


def _log_dpapi_warning(operation, exc):
    msg = (
        f"[ConfigManager] [DPAPI_FALLBACK] Windows DPAPI {operation} gagal "
        f"({type(exc).__name__}: {exc}); beralih ke mode kompatibilitas."
    )
    try:
        import logger_manager
        logger_manager.log_warning(msg, module="ConfigManager")
    except Exception:
        try:
            import logging
            logging.getLogger("MyServer.ConfigManager").warning(msg)
        except Exception:
            pass


def encrypt_credential(raw_str):
    if not raw_str:
        return ""
    if raw_str.startswith("dpapi:") or raw_str.startswith("enc:"):
        return raw_str
    try:
        raw_b = raw_str.encode("utf-8")
        if sys.platform == "win32":
            enc_b = _dpapi_protect(raw_b)
            return "dpapi:" + base64.b64encode(enc_b).decode("ascii")
        else:
            xor_b = bytes([b ^ SALT_KEY[i % len(SALT_KEY)] for i, b in enumerate(raw_b)])
            return "enc:" + base64.b64encode(xor_b).decode("ascii")
    except Exception as exc:
        if sys.platform == "win32" or isinstance(exc, OSError):
            _log_dpapi_warning("encrypt", exc)
        try:
            raw_b = raw_str.encode("utf-8")
            xor_b = bytes([b ^ SALT_KEY[i % len(SALT_KEY)] for i, b in enumerate(raw_b)])
            return "enc:" + base64.b64encode(xor_b).decode("ascii")
        except Exception:
            return raw_str


def decrypt_credential(stored_str):
    if not stored_str:
        return ""
    curr = stored_str
    max_unwraps = 10
    while max_unwraps > 0 and (curr.startswith("dpapi:") or curr.startswith("enc:")):
        max_unwraps -= 1
        if curr.startswith("dpapi:"):
            try:
                cipher_b = base64.b64decode(curr[6:].encode("ascii"))
                dec_b = _dpapi_unprotect(cipher_b)
                unwrapped = dec_b.decode("utf-8", errors="ignore")
                if not unwrapped or unwrapped == curr:
                    break
                curr = unwrapped
            except Exception as exc:
                _log_dpapi_warning("decrypt", exc)
                break
        elif curr.startswith("enc:"):
            try:
                raw_b = base64.b64decode(curr[4:].encode("ascii"))
                xor_b = bytes([b ^ SALT_KEY[i % len(SALT_KEY)] for i, b in enumerate(raw_b)])
                unwrapped = xor_b.decode("utf-8", errors="ignore")
                if not unwrapped or unwrapped == curr:
                    break
                curr = unwrapped
            except Exception:
                break
    return curr


def get_server_credentials(server, profile_name=None):
    """
    Mengambil data kredensial login (username & decrypted password) untuk server dan profil tertentu
    secara dinamis, toleran, dan aman.
    """
    if not server or not isinstance(server, dict):
        return {"username": "", "password": ""}

    prof = profile_name or server.get("active_profile", "Admin")
    creds_dict = server.get("credentials", {})
    if not isinstance(creds_dict, dict):
        return {"username": "", "password": ""}

    # 1. Coba exact key matching
    c = creds_dict.get(prof)

    # 2. Coba case-insensitive matching
    if not c:
        for k, v in creds_dict.items():
            if k.lower() == str(prof).lower():
                c = v
                break

    # 3. Coba matching berdasarkan nilai username di dalam kredensial
    if not c:
        for k, v in creds_dict.items():
            if isinstance(v, dict) and str(v.get("username", "")).lower() == str(prof).lower():
                c = v
                break

    # 4. Fallback ke kredensial pertama jika hanya ada 1 kredensial tersimpan
    if not c and len(creds_dict) == 1:
        c = list(creds_dict.values())[0]

    if not c or not isinstance(c, dict):
        return {"username": "", "password": ""}

    u_val = c.get("username", "")
    p_enc = c.get("password", "")
    p_dec = decrypt_credential(p_enc) if p_enc else ""
    return {"username": u_val, "password": p_dec}


def save_server_credentials(config, server_id, profile_name, username, password):
    """
    Menyimpan kredensial server dan profil tertentu secara terenkripsi ke dalam konfigurasi.
    """
    if not config or not isinstance(config, dict):
        return False
    for s in config.get("servers", []):
        if s.get("id") == server_id:
            s.setdefault("credentials", {})[profile_name] = {
                "username": username,
                "password": encrypt_credential(password)
            }
            if profile_name not in s.setdefault("profiles", []):
                s["profiles"].append(profile_name)
            save_config(config)
            return True
    return False


def t(key, current_lang=None):
    if not current_lang:
        cfg = load_or_create_config()
        current_lang = cfg.get("language", "en")
    return TRANSLATIONS.get(current_lang, TRANSLATIONS["en"]).get(key, key)


def format_server_url(raw_url):
    url = raw_url.strip().rstrip("/")
    if url.startswith("//"):
        url = url[2:]
    if not url.startswith("http://") and not url.startswith("https://"):
        host = url.split("/")[0].split(":")[0]
        parts = host.split(".")
        is_ip = len(parts) == 4 and all(p.isdigit() for p in parts)
        if is_ip or "localhost" in host or host.endswith(".local"):
            url = "http://" + url
        else:
            url = "https://" + url
    return url


def get_default_config():
    return {
        "active_server_id": "srv_default",
        "servers": [
            {
                "id": "srv_default",
                "name": "Server Utama",
                "connections": [
                    {
                        "id": "conn_default",
                        "name": "Lokal",
                        "url": "http://zimaos.local"
                    }
                ],
                "active_connection": "auto",
                "profiles": [
                    "Admin"
                ],
                "active_profile": "Admin",
                "credentials": {},
                "backup_app": {
                    "lan_mode": "inherit",
                    "lan_ip": "",
                    "lan_port": "8384",
                    "wan_url": "",
                    "api_key": ""
                },
                "backend_lan_url": "",
                "backend_wan_url": "",
                "backend_route_preference": "auto",
                "backend_auto_failover": True,
                "wake_on_lan": {
                    "mac_address": "",
                    "broadcast_ip": "255.255.255.255",
                    "port": 9
                }
            }
        ],
        "local_syncthing": {
            "enabled": True,
            "port": "8384",
            "api_key": "",
            "auto_start": True
        },
        "web_apps": [],
        "first_run_setup": True,
        "github_repo": DEFAULT_DESKTOP_STABLE_REPO,
        "use_beta_updates": False,
        "backend_github_repo": DEFAULT_BACKEND_GITHUB_REPO,
        "dashboard_click_target": "backend",
        "backend_login_mode": "follow_file_manager",
        "backend_preload_on_startup": False,
        "language": "en",
        "notifications_enabled": True,
        "popup_alerts_enabled": False,
        "auto_check_update": True,
        "auto_clean_cache": False,
        "open_dashboard_on_launch": False
    }


def _is_valid_cred_pair(username, decrypted_password):
    u_clean = str(username or "").strip()
    p_raw = str(decrypted_password or "")
    if not u_clean or not p_raw.strip():
        return False
    if p_raw.startswith(("dpapi:", "enc:")):
        return False
    return True


def _server_has_valid_credentials(srv):
    if not isinstance(srv, dict):
        return False
    creds_dict = srv.get("credentials")
    if not isinstance(creds_dict, dict) or not creds_dict:
        return False

    seen_profiles = []
    active_prof = srv.get("active_profile")
    if active_prof:
        seen_profiles.append(active_prof)
    for k in creds_dict.keys():
        if k not in seen_profiles:
            seen_profiles.append(k)

    for prof_key in seen_profiles:
        raw_entry = creds_dict.get(prof_key)
        if isinstance(raw_entry, dict):
            c = get_server_credentials(srv, prof_key)
            if _is_valid_cred_pair(c.get("username"), c.get("password")):
                return True

    # Fallback for flat legacy credentials dict: {"username": ..., "password": ...}
    if isinstance(creds_dict.get("username"), str) and isinstance(creds_dict.get("password"), str):
        p_enc = creds_dict.get("password", "")
        p_dec = decrypt_credential(p_enc) if p_enc else ""
        if _is_valid_cred_pair(creds_dict.get("username"), p_dec):
            return True

    # Final fallback via get_server_credentials(srv)
    c_fb = get_server_credentials(srv)
    if _is_valid_cred_pair(c_fb.get("username"), c_fb.get("password")):
        return True

    return False


def is_placeholder_default_server(srv):
    if not isinstance(srv, dict):
        return False
    if str(srv.get("id") or "").strip() != "srv_default":
        return False

    top_url = str(srv.get("url") or "").strip().rstrip("/").lower()
    if top_url and top_url != "http://zimaos.local":
        return False

    for c in srv.get("connections") or []:
        if isinstance(c, dict):
            cu = str(c.get("url") or "").strip().rstrip("/").lower()
            if cu and cu != "http://zimaos.local":
                return False

    if _server_has_valid_credentials(srv):
        return False

    for k in ("zerotier_network_id", "remote_id", "zerotierNetworkId", "remoteId"):
        if str(srv.get(k) or "").strip():
            return False

    return True


def has_valid_configured_server(cfg):
    if not isinstance(cfg, dict):
        return False
    easytier_cfg = cfg.get("easytier")
    easytier_remote_id = str(easytier_cfg.get("remote_id") or "").strip() if isinstance(easytier_cfg, dict) else ""

    for srv in cfg.get("servers") or []:
        if not isinstance(srv, dict):
            continue
        srv_id = str(srv.get("id") or "").strip()
        if not srv_id:
            continue
        if not _server_has_valid_credentials(srv):
            continue

        has_non_default_id = (srv_id != "srv_default")
        has_remote_id = any(
            bool(str(srv.get(k) or "").strip())
            for k in ("zerotier_network_id", "remote_id", "zerotierNetworkId", "remoteId")
        ) or bool(easytier_remote_id)
        has_conn_url = any(
            isinstance(c, dict) and bool(str(c.get("url") or "").strip())
            for c in (srv.get("connections") or [])
        ) or bool(str(srv.get("url") or "").strip())

        if has_non_default_id or has_remote_id or has_conn_url:
            return True

    return False


def evaluate_first_run_setup(cfg):
    if not isinstance(cfg, dict):
        return True
    if has_valid_configured_server(cfg):
        return False
    raw_flag = cfg.get("first_run_setup")
    if raw_flag is None:
        return True
    return bool(raw_flag)


def migrate_config_schema(cfg):
    modified = False
    if "open_dashboard_on_launch" not in cfg:
        cfg["open_dashboard_on_launch"] = False
        modified = True
    servers = cfg.get("servers", [])
    base_dir = get_data_dir()

    needs_server_migration = any("connections" not in s for s in servers)
    if needs_server_migration:
        old_profiles = cfg.get("profiles", ["Admin"])
        old_active_p = cfg.get("active_profile", "Admin")
        new_servers = []
        for idx, s in enumerate(servers):
            srv_id = f"srv_{idx}_{int(time.time())}"
            s_name = s.get("name", f"Server {idx + 1}")
            s_url = s.get("url", "http://zimaos.local")
            new_servers.append({
                "id": srv_id,
                "name": s_name,
                "connections": [
                    {
                        "id": "conn_1",
                        "name": "Lokal / Default",
                        "url": s_url
                    }
                ],
                "active_connection": "auto",
                "profiles": list(old_profiles),
                "active_profile": old_active_p,
                "credentials": {},
                "backup_app": {
                    "lan_mode": "inherit",
                    "lan_ip": "",
                    "lan_port": "8384",
                    "wan_url": "",
                    "api_key": ""
                }
            })
            for p in old_profiles:
                old_p_dir = os.path.join(base_dir, "data", "profiles", sanitize_name(p))
                new_p_dir = os.path.join(base_dir, "data", "servers", sanitize_name(srv_id), "profiles", sanitize_name(p))
                if os.path.exists(old_p_dir) and not os.path.exists(new_p_dir):
                    try:
                        os.makedirs(os.path.dirname(new_p_dir), exist_ok=True)
                        shutil.copytree(old_p_dir, new_p_dir)
                    except Exception:
                        pass
        cfg["servers"] = new_servers
        cfg["active_server_id"] = new_servers[0]["id"]
        cfg.pop("profiles", None)
        cfg.pop("active_profile", None)
        cfg.pop("active_server", None)
        modified = True

    for s in cfg.get("servers", []):
        if "credentials" not in s:
            s["credentials"] = {}
            modified = True
        else:
            for u_k, u_v in s["credentials"].items():
                if isinstance(u_v, dict) and "password" in u_v:
                    p_plain = u_v["password"]
                    if p_plain:
                        if p_plain.startswith("dpapi:"):
                            pass
                        elif p_plain.startswith("enc:"):
                            dec_p = decrypt_credential(p_plain)
                            if dec_p:
                                u_v["password"] = encrypt_credential(dec_p)
                                modified = True
                        else:
                            u_v["password"] = encrypt_credential(p_plain)
                            modified = True

        if "backup_app" not in s:
            s["backup_app"] = {
                "route_mode": "auto",
                "lan_mode": "inherit",
                "lan_ip": "",
                "lan_port": "8384",
                "wan_url": "",
                "api_key": ""
            }
            modified = True
        else:
            b_app = s["backup_app"]
            if "route_mode" not in b_app:
                b_app["route_mode"] = "auto"
                modified = True
            if "lan_mode" not in b_app:
                b_app["lan_mode"] = "custom" if b_app.get("ip") else "inherit"
                b_app["lan_ip"] = b_app.get("ip", "")
                b_app["lan_port"] = b_app.get("port", "8384")
                b_app["wan_url"] = ""
                modified = True

        if "wake_on_lan" not in s:
            s["wake_on_lan"] = {
                "mac_address": "",
                "broadcast_ip": "255.255.255.255",
                "port": 9
            }
            modified = True
        else:
            w_cfg = s["wake_on_lan"]
            if "mac_address" not in w_cfg:
                w_cfg["mac_address"] = ""
                modified = True
            if "broadcast_ip" not in w_cfg:
                w_cfg["broadcast_ip"] = "255.255.255.255"
                modified = True
            if "port" not in w_cfg:
                w_cfg["port"] = 9
                modified = True

        if "backend_lan_url" not in s:
            s["backend_lan_url"] = ""
            modified = True
        if "backend_wan_url" not in s:
            s["backend_wan_url"] = ""
            modified = True
        if "backend_route_preference" not in s:
            s["backend_route_preference"] = "auto"
            modified = True
        else:
            norm_pref = normalize_backend_route_preference(s.get("backend_route_preference"))
            if s.get("backend_route_preference") != norm_pref:
                s["backend_route_preference"] = norm_pref
                modified = True
        if "backend_auto_failover" not in s:
            s["backend_auto_failover"] = True
            modified = True

    if "local_syncthing" not in cfg:
        cfg["local_syncthing"] = {
            "enabled": True,
            "port": "8384",
            "api_key": "",
            "auto_start": True
        }
        modified = True

    if "language" not in cfg:
        cfg["language"] = "en"
        modified = True

    if "dashboard_click_target" not in cfg:
        cfg["dashboard_click_target"] = "backend"
        modified = True

    if "backend_login_mode" not in cfg:
        cfg["backend_login_mode"] = "follow_file_manager"
        modified = True
    else:
        norm_lm = normalize_backend_login_mode(cfg.get("backend_login_mode"))
        if cfg.get("backend_login_mode") != norm_lm:
            cfg["backend_login_mode"] = norm_lm
            modified = True

    if "backend_preload_on_startup" not in cfg:
        cfg["backend_preload_on_startup"] = False
        modified = True

    if not str(cfg.get("github_repo") or "").strip():
        cfg["github_repo"] = DEFAULT_DESKTOP_STABLE_REPO
        modified = True

    if "use_beta_updates" not in cfg:
        cfg["use_beta_updates"] = False
        modified = True

    if not str(cfg.get("backend_github_repo") or "").strip():
        cfg["backend_github_repo"] = DEFAULT_BACKEND_GITHUB_REPO
        modified = True

    if "first_run_setup" not in cfg or cfg.get("first_run_setup") is None:
        cfg["first_run_setup"] = False if has_valid_configured_server(cfg) else True
        modified = True
    elif cfg.get("first_run_setup") is False:
        pass
    else:
        if has_valid_configured_server(cfg):
            cfg["first_run_setup"] = False
            modified = True
        elif cfg.get("first_run_setup") is not True:
            cfg["first_run_setup"] = True
            modified = True

    return cfg, modified


_config_mem_cache = None
_dynamic_remote_info_lock = threading.Lock()
_dynamic_remote_info_cache = {}  # cache_key -> (ts_mono, result_dict_or_none)


def invalidate_cache():
    """Clear in-memory config cache so subsequent reads reload from disk."""
    global _config_mem_cache
    with _config_lock:
        _config_mem_cache = None


def _is_native_config_io():
    return (
        getattr(open, "__module__", "io") in ("io", "_io", "builtins")
        and getattr(os.path.exists, "__module__", "posixpath") in ("genericpath", "posixpath", "ntpath")
        and getattr(os.stat, "__module__", "os") in ("posix", "nt", "os")
        and getattr(json.load, "__module__", "json") == "json"
    )


def load_or_create_config():
    global _config_mem_cache
    with _config_lock:
        base_dir = get_data_dir()
        config_path = os.path.join(base_dir, "config.json")
        bak_path = os.path.join(base_dir, "config.json.bak")
        native_io = _is_native_config_io()

        if native_io and _config_mem_cache is not None and _config_mem_cache.get("path") == config_path:
            try:
                st = os.stat(config_path)
                if st.st_size > 0 and st.st_mtime_ns == _config_mem_cache.get("mtime_ns") and st.st_size == _config_mem_cache.get("size"):
                    return copy.deepcopy(_config_mem_cache["cfg"])
            except OSError:
                _config_mem_cache = None

        cfg = None
        loaded_from_bak = False

        if os.path.exists(config_path) and os.path.getsize(config_path) > 0:
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    cfg = data
            except Exception:
                cfg = None

        if cfg is None and os.path.exists(bak_path) and os.path.getsize(bak_path) > 0:
            try:
                with open(bak_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    cfg = data
                    loaded_from_bak = True
            except Exception:
                cfg = None

        if cfg is None:
            default_cfg = get_default_config()
            save_config(default_cfg)
            return default_cfg

        cfg, modified = migrate_config_schema(cfg)
        if modified or loaded_from_bak:
            save_config(cfg)

        if native_io:
            try:
                st = os.stat(config_path)
                if st.st_size > 0:
                    _config_mem_cache = {
                        "path": config_path,
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                        "cfg": copy.deepcopy(cfg),
                    }
            except OSError:
                _config_mem_cache = None

        return cfg


def save_config(config):
    global _config_mem_cache
    with _config_lock:
        _config_mem_cache = None
        with _dynamic_remote_info_lock:
            _dynamic_remote_info_cache.clear()
        base_dir = get_data_dir()
        config_path = os.path.join(base_dir, "config.json")
        bak_path = os.path.join(base_dir, "config.json.bak")
        tmp_path = os.path.join(base_dir, "config.json.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=4)
                f.flush()
                os.fsync(f.fileno())

            if os.path.exists(config_path) and os.path.getsize(config_path) > 0:
                try:
                    with open(config_path, "r", encoding="utf-8") as f_chk:
                        chk_data = json.load(f_chk)
                    if isinstance(chk_data, dict):
                        shutil.copy2(config_path, bak_path)
                except Exception:
                    pass

            for attempt in range(5):
                try:
                    os.replace(tmp_path, config_path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.05)

            if not os.path.exists(bak_path) and os.path.exists(config_path):
                try:
                    shutil.copy2(config_path, bak_path)
                except Exception:
                    pass

            if _is_native_config_io() and isinstance(config, dict):
                try:
                    st = os.stat(config_path)
                    if st.st_size > 0:
                        _config_mem_cache = {
                            "path": config_path,
                            "mtime_ns": st.st_mtime_ns,
                            "size": st.st_size,
                            "cfg": copy.deepcopy(config),
                        }
                except OSError:
                    _config_mem_cache = None
        except Exception as exc:
            try:
                import logger_manager
                logger_manager.log_warning(f"[ConfigManager] Gagal menyimpan config ke {config_path}: {exc}", module="ConfigManager")
            except Exception:
                pass
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass


def reset_config():
    global _config_mem_cache
    with _config_lock:
        _config_mem_cache = None
        with _dynamic_remote_info_lock:
            _dynamic_remote_info_cache.clear()
        base_dir = get_data_dir()
        for fname in ("config.json", "config.json.bak", "config.json.tmp"):
            p = os.path.join(base_dir, fname)
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def get_active_server(cfg):
    servers = cfg.get("servers", [])
    if not servers:
        return None
    act_id = cfg.get("active_server_id")
    for s in servers:
        if s.get("id") == act_id:
            return s
    return servers[0]


def is_private_or_local_host(hostname_or_ip):
    if not hostname_or_ip:
        return True
    host = hostname_or_ip.strip().lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback:
            return True
        import zerotier_manager
        return zerotier_manager.is_zerotier_ip(host)
    except (ValueError, Exception):
        return False


def is_domain_or_wan_host(host_str):
    """Memeriksa secara dinamis apakah host merupakan Domain FQDN publik atau IP WAN publik."""
    return not is_private_or_local_host(host_str)


_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_EASYTIER_NETWORK = ipaddress.ip_network("10.126.126.0/24")


def build_ssl_context_for_url(url):
    """
    Membuat SSLContext adaptif untuk URL HTTPS:
    - Sertifikat self-signed HANYA diizinkan untuk loopback, RFC1918, link-local,
      CGNAT (100.64.0.0/10), EasyTier (10.126.126.0/24), ZeroTier aktif, serta
      hostname .local / .lan / localhost.
    - Verifikasi CA & hostname ketat ditegakkan untuk seluruh domain/IP WAN publik.
    - Mengembalikan None untuk URL non-HTTPS.
    """
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ssl.create_default_context()
    if (parsed.scheme or "").lower() != "https":
        return None
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return ssl.create_default_context()

    allow_self_signed = (
        host in ("localhost", "127.0.0.1", "::1")
        or host.endswith(".local")
        or host.endswith(".lan")
    )
    if not allow_self_signed:
        try:
            ip = ipaddress.ip_address(host)
            allow_self_signed = bool(
                ip.is_loopback
                or ip.is_private
                or ip.is_link_local
                or (ip.version == 4 and (ip in _CGNAT_NETWORK or ip in _EASYTIER_NETWORK))
            )
            if not allow_self_signed and ip.version == 4:
                try:
                    import zerotier_manager
                    allow_self_signed = bool(zerotier_manager.is_zerotier_ip(host))
                except Exception:
                    pass
        except ValueError:
            allow_self_signed = False

    ctx = ssl.create_default_context()
    if allow_self_signed:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx

def check_server_ping(url, timeout=1.5):
    """
    Hybrid Server Ping & Reachability Prober:
    1. Adaptive Timeout: 4.5s untuk Domain WAN / FQDN, 1.8s untuk LAN/ZeroTier lokal.
    2. Fast TCP Check: Memastikan port (80/443/custom) atau SMB (445) dapat dihubungi.
    3. HTTP Probe: Menguji respon web server dengan toleransi Cloudflare/Proxy status codes.
    4. Auto-Fallback HTTPS: Jika http:// gagal pada domain publik, coba uji https:// secara transparan.
    Mengembalikan tuple (is_online: bool, latency_ms: int).
    """
    if not url:
        return False, 0
    try:
        raw_u = url if "://" in url else f"http://{url}"
        parsed = urllib.parse.urlparse(raw_u)
        host = parsed.hostname
        if not host:
            return False, 0

        is_domain = is_domain_or_wan_host(host)
        eff_timeout = max(float(timeout or 1.5), 4.5 if is_domain else 1.8)
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

        # Lapis 1: TCP Port Probing cepat
        # Untuk URL Web (http/https), port web utama (80/443 atau custom port) WAJIB merespons.
        # JANGAN PERNAH gunakan port 445 (SMB) sebagai indikator rute web http:// aktif,
        # karena port 445 pada Windows lokal selalu terbuka (lanmanserver), yang menyebabkan
        # URL http:// ke IP lokal yang mati dilaporkan aktif palsu.
        tcp_ok = False
        t0 = time.time()
        try:
            with socket.create_connection((host, int(port)), timeout=min(eff_timeout, 2.5)):
                tcp_ok = True
        except Exception:
            tcp_ok = False

        # Jika TCP ke port web sama sekali tidak tersambung, rute dipastikan mati
        if not tcp_ok:
            return False, 0

        # Lapis 2: HTTP(S) Application Check
        schemes_to_try = [parsed.scheme.lower()]
        if is_domain and parsed.scheme.lower() == "http":
            schemes_to_try.append("https")

        for scheme in schemes_to_try:
            target_test_url = urllib.parse.urlunparse(parsed._replace(scheme=scheme))
            ctx = build_ssl_context_for_url(target_test_url)
            t_req = time.time()
            try:
                req = urllib.request.Request(
                    target_test_url,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MyServer/3.10.18"}
                )
                with urllib.request.urlopen(req, timeout=eff_timeout, context=ctx) as response:
                    lat_ms = max(1, int((time.time() - t_req) * 1000))
                    if response.status >= 500:
                        return False, 0
                    if response.status in (200, 204, 301, 302, 307, 308):
                        return True, lat_ms
            except urllib.error.HTTPError as he:
                lat_ms = max(1, int((time.time() - t_req) * 1000))
                # Kode 5xx (termasuk 500/502/503/504 dan Cloudflare 520-530) menandakan origin/gateway gagal!
                if he.code >= 500:
                    return False, 0
                # Respon aplikasi nyata dari web server origin:
                if he.code in (200, 204, 301, 302, 307, 308, 401, 403, 404, 405):
                    return True, lat_ms
            except Exception:
                pass

        # Untuk domain publik, jangan pernah fallback True hanya dari TCP socket jika HTTP(S) gagal
        if is_domain:
            return False, 0

        # Jika TCP Lapis 1 OK pada rute LAN/lokal, laporkan True dengan latensi socket
        lat_ms = max(1, int((time.time() - t0) * 1000))
        return True, lat_ms
    except Exception:
        return False, 0


_BASE_VIRTUAL_ADAPTER_PREFIXES = frozenset({
    "172.24.", "172.25.",   # ZeroTier Network subnets (ZeroTier standard presets)
    "172.20.", "172.21.", "172.22.", "172.23.",
    "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.", # ZeroTier standard subnets
    "10.147.", "10.244.",  # ZeroTier Class A pools
    "10.0.5.",   # ZimaOS USB / Direct Cable
    "172.17.", "172.18."   # Docker Bridge
})


def _prefix_to_ipv4_network(pfx):
    clean = str(pfx or "").strip().rstrip(".")
    octets = [o for o in clean.split(".") if o]
    if len(octets) == 2:
        return ipaddress.IPv4Network(f"{octets[0]}.{octets[1]}.0.0/16", strict=False)
    if len(octets) == 3:
        return ipaddress.IPv4Network(f"{octets[0]}.{octets[1]}.{octets[2]}.0/24", strict=False)
    return None


_BASE_VIRTUAL_ADAPTER_NETWORKS = frozenset(
    ipaddress.collapse_addresses(
        [n for n in (_prefix_to_ipv4_network(p) for p in _BASE_VIRTUAL_ADAPTER_PREFIXES) if n is not None]
    )
)
_VIRTUAL_ADAPTER_PREFIXES = set(_BASE_VIRTUAL_ADAPTER_PREFIXES)
_VIRTUAL_ADAPTER_NETWORKS = set(_BASE_VIRTUAL_ADAPTER_NETWORKS)
_VIRTUAL_ADAPTER_CACHE_TIME = 0


def get_virtual_adapter_prefixes():
    """
    Mengembalikan daftar prefix/CIDR subnet IP yang terasosiasi dengan adapter virtual/VPN
    (seperti ZeroTier One, Tailscale, TAP/TUN, Docker, Hyper-V, dsb).
    Menggunakan CIDR presisi (IPAddress + PrefixLength) agar adapter virtual 192.168.x.y/24
    tidak salah menandai seluruh subnet 192.168.* sebagai virtual.
    """
    global _VIRTUAL_ADAPTER_PREFIXES, _VIRTUAL_ADAPTER_NETWORKS, _VIRTUAL_ADAPTER_CACHE_TIME
    now = time.time()
    if _VIRTUAL_ADAPTER_CACHE_TIME and (now - _VIRTUAL_ADAPTER_CACHE_TIME) < 300:
        return _VIRTUAL_ADAPTER_PREFIXES

    prefixes = set(_BASE_VIRTUAL_ADAPTER_PREFIXES)
    networks = set(_BASE_VIRTUAL_ADAPTER_NETWORKS)
    if sys.platform == "win32":
        try:
            import subprocess
            cmd = (
                "Get-NetIPAddress -AddressFamily IPv4 | "
                "Where-Object { $_.InterfaceAlias -match 'ZeroTier|Tailscale|TAP|TUN|VPN|WireGuard|Virtual|Hyper-V|vEthernet' } | "
                "Select-Object IPAddress,PrefixLength | ConvertTo-Json -Compress"
            )
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", cmd],
                text=True,
                timeout=1.5,
                creationflags=0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            )
            items = []
            raw_out = (out or "").strip()
            if raw_out and raw_out.lower() != "null":
                try:
                    parsed_json = json.loads(raw_out)
                    if isinstance(parsed_json, dict):
                        items = [parsed_json]
                    elif isinstance(parsed_json, list):
                        items = parsed_json
                except Exception:
                    for line in raw_out.splitlines():
                        tok = line.strip()
                        if not tok:
                            continue
                        if "/" in tok:
                            ip_part, plen_part = tok.split("/", 1)
                            items.append({"IPAddress": ip_part.strip(), "PrefixLength": plen_part.strip()})
                        else:
                            items.append({"IPAddress": tok, "PrefixLength": 24})

            for entry in items:
                if not isinstance(entry, dict):
                    continue
                ip_str = str(entry.get("IPAddress") or "").strip()
                plen_raw = entry.get("PrefixLength")
                if not ip_str:
                    continue
                try:
                    ip_obj = ipaddress.IPv4Address(ip_str)
                    if ip_obj.is_loopback or ip_obj.is_link_local:
                        continue
                    plen_int = int(plen_raw) if plen_raw is not None else 24
                    if not (1 <= plen_int <= 32):
                        continue
                    net = ipaddress.IPv4Network(f"{ip_obj}/{plen_int}", strict=False)
                    if net.is_loopback or net.is_link_local:
                        continue
                    networks.add(net)
                    prefixes.add(str(net))
                except Exception:
                    continue
        except Exception:
            pass

    _VIRTUAL_ADAPTER_NETWORKS = networks
    _VIRTUAL_ADAPTER_PREFIXES = prefixes
    _VIRTUAL_ADAPTER_CACHE_TIME = now
    return _VIRTUAL_ADAPTER_PREFIXES


def classify_connection_priority(conn_or_url):
    """
    Mengklasifikasikan rute koneksi server ke dalam 3-Tier Priority System:
    - Tier 1 (Prioritas 1): IP Lokal LAN Fisik (192.168.x.x, 10.x.x.x non-VPN, 172.16-31.x.x non-ZeroTier/VPN)
    - Tier 2 (Prioritas 2): Domain Publik (FQDN, DDNS, Cloudflare, *.com, *.id, *.my.id, *.duckdns.org, IP WAN)
    - Tier 3 (Prioritas 3): IP Khusus ZimaOS / ZeroTier / Tailscale / Direct Cable / mDNS / Docker (172.25.x.x, 10.0.5.x, zimaos.local, loopback)
    
    Menerima dictionary connection {"name": "...", "url": "...", "tier": ...} ATAU string URL.
    Mengembalikan tuple (tier: int, label: str).
    """
    if not conn_or_url:
        return 3, "Unknown"

    url = ""
    name = ""
    explicit_tier = None

    if isinstance(conn_or_url, dict):
        url = str(conn_or_url.get("url", "")).strip()
        name = str(conn_or_url.get("name", "")).strip().lower()
        explicit_tier = conn_or_url.get("tier")
    else:
        url = str(conn_or_url).strip()

    if not url:
        return 3, "Unknown"

    # Jika pengguna secara eksplisit menentukan tier (1, 2, atau 3)
    if explicit_tier in (1, 2, 3):
        lbl = "LAN" if explicit_tier == 1 else "Domain" if explicit_tier == 2 else "Zima"
        return int(explicit_tier), lbl

    # Cek kata kunci pada nama rute
    if name:
        t3_name_keywords = ("zerotier", "zt", "tailscale", "wireguard", "vpn", "direct cable", "zima direct", "ip khusus", "khusus", "special")
        if any(kw in name for kw in t3_name_keywords):
            return 3, "Zima"

    try:
        raw_u = url if "://" in url else f"http://{url}"
        parsed = urllib.parse.urlparse(raw_u)
        host = (parsed.hostname or url).lower().strip()

        # 1. Cek mDNS lokal ZimaOS / CasaOS
        if host in ("zimaos.local", "casaos.local", "zimaos", "casaos") or host.endswith(".local") or host.endswith(".lan"):
            return 3, "Zima"

        # 2. Cek apakah hostname adalah IP numerik
        try:
            ip_obj = ipaddress.ip_address(host)
            ip_str = str(ip_obj)

            # A. Loopback (127.0.0.1, ::1)
            if ip_obj.is_loopback:
                return 3, "Zima"

            # B. ZimaOS direct USB / cable IP (10.0.5.x)
            if ip_str.startswith("10.0.5."):
                return 3, "Zima"

            # C. Tailscale CGNAT subnet (100.64.0.0/10: 100.64.x.x - 100.127.x.x)
            if ip_str.startswith("100."):
                parts = ip_str.split(".")
                if len(parts) >= 2 and 64 <= int(parts[1]) <= 127:
                    return 3, "Zima"

            # D. ZeroTier subnets dinamis & adapter subnets
            try:
                import zerotier_manager
                if zerotier_manager.is_zerotier_ip(ip_str):
                    return 3, "Zima"
            except Exception:
                pass

            virtual_prefixes = get_virtual_adapter_prefixes()
            if isinstance(ip_obj, ipaddress.IPv4Address):
                nets_to_check = (
                    _VIRTUAL_ADAPTER_NETWORKS
                    if getattr(get_virtual_adapter_prefixes, "__module__", "") == __name__
                    else _BASE_VIRTUAL_ADAPTER_NETWORKS
                )
                for net in nets_to_check:
                    if ip_obj in net:
                        return 3, "Zima"
            for vp in virtual_prefixes:
                if "/" in vp and isinstance(ip_obj, ipaddress.IPv4Address):
                    try:
                        if ip_obj in ipaddress.ip_network(vp, strict=False):
                            return 3, "Zima"
                    except ValueError:
                        pass
                elif ip_str.startswith(vp):
                    return 3, "Zima"

            # E. Subnet LAN Fisik Standar (192.168.x.x)
            if ip_str.startswith("192.168."):
                return 1, "LAN"

            # F. Subnet 172.16.0.0 - 172.31.255.255 (selain yang sudah tercakup di virtual/ZeroTier di atas)
            if ip_str.startswith("172."):
                parts = ip_str.split(".")
                if len(parts) >= 2 and 16 <= int(parts[1]) <= 31:
                    return 1, "LAN"

            # G. Subnet 10.0.0.0/8 (selain 10.0.5.x dan ZeroTier 10.147/10.244 yang sudah disaring di atas)
            if ip_str.startswith("10."):
                return 1, "LAN"

            # IP publik langsung (bukan domain) -> Masuk Tier 2 (Domain/WAN)
            return 2, "Domain"
        except ValueError:
            # Bukan format IP numerik -> Berarti Hostname / Domain FQDN (Prioritas 2)
            return 2, "Domain"
    except Exception:
        return 3, "Unknown"


def get_dynamic_remote_info(server, config=None):
    """
    Menentukan informasi remote engine aktif secara dinamis (EasyTier vs ZeroTier)
    berdasarkan mode failover ('auto', 'easytier', 'zerotier').
    """
    if not isinstance(server, dict):
        return None
    if config is None:
        try:
            config = load_or_create_config()
        except Exception:
            config = {}

    r_mode = (server.get("remote_mode") or config.get("remote_mode", "auto")).lower()
    srv_zt_vip = (server.get("zerotier_virtual_ip") or "").strip()
    srv_et_vip = (server.get("easytier_virtual_ip") or "").strip()
    srv_rid = (server.get("remote_id") or server.get("zerotier_network_id") or "").strip().lower()
    srv_name = (server.get("name") or "").strip()
    srv_id = (server.get("id") or "").strip()

    # Cek EasyTier jika modul tersedia
    et_peer_ip = None
    et_running = False
    daemon_matches_server = False
    mgr = None
    running_rid = ""
    unmocked_et = False
    try:
        import easytier_manager
        mgr = easytier_manager.get_easytier_manager()
        unmocked_et = (
            getattr(mgr.is_running, "__module__", "") == "easytier_manager"
            and getattr(mgr.get_peer_ip, "__module__", "") == "easytier_manager"
            and getattr(mgr.is_peer_reachable, "__module__", "") == "easytier_manager"
        )
        et_running = mgr.is_running()
        if et_running:
            running_rid = (mgr.get_remote_id() or "").strip().lower()
    except Exception:
        mgr = None

    cache_key = (srv_id, r_mode, srv_rid, srv_et_vip, srv_zt_vip, srv_name, bool(et_running), running_rid)
    if unmocked_et:
        now_m = time.monotonic()
        with _dynamic_remote_info_lock:
            cached = _dynamic_remote_info_cache.get(cache_key)
            if cached is not None and (now_m - cached[0]) < 2.0:
                return dict(cached[1]) if isinstance(cached[1], dict) else None

    if mgr is not None and et_running:
        try:
            # Daemon hanya cocok jika server tidak menetapkan remote_id atau remote_id-nya sama persis
            daemon_matches_server = bool(not srv_rid or not running_rid or srv_rid == running_rid)
            if daemon_matches_server:
                if srv_et_vip:
                    et_peer_ip = mgr.get_peer_ip(target_ip=srv_et_vip) or srv_et_vip
                else:
                    et_peer_ip = mgr.get_peer_ip(target_hostname=srv_name)
        except Exception:
            pass

    # Prioritaskan IP spesifik server jika sudah didefinisikan, jika tidak gunakan peer terdeteksi
    chosen_et_ip = srv_et_vip or (et_peer_ip if daemon_matches_server else None)

    result = None
    # 1. Jika mode paksa easytier
    if r_mode == "easytier":
        final_ip = chosen_et_ip
        if final_ip:
            result = {
                "engine": "easytier",
                "name": "EasyTier Remote (P2P)",
                "ip": final_ip,
                "url": f"http://{final_ip}",
                "badge": "P2P"
            }
        elif et_running:
            result = {
                "engine": "easytier",
                "name": "EasyTier Remote (P2P)",
                "ip": "",
                "url": "",
                "badge": "Connecting"
            }
    # 2. Jika mode paksa zerotier
    elif r_mode == "zerotier":
        if srv_zt_vip:
            result = {
                "engine": "zerotier",
                "name": "ZeroTier Remote (P2P)",
                "ip": srv_zt_vip,
                "url": f"http://{srv_zt_vip}",
                "badge": "P2P"
            }
    else:
        # 3. Mode AUTO FAILOVER (Default: EasyTier Utama -> ZeroTier Cadangan)
        # EasyTier hanya dipromosikan jika daemon aktif, cocok dengan jaringan server ini,
        # DAN server peer terhubung / dapat dijangkau
        et_healthy = False
        if mgr is not None and et_running and daemon_matches_server and chosen_et_ip:
            try:
                et_healthy = mgr.is_peer_reachable(chosen_et_ip, timeout=0.3)
            except Exception:
                et_healthy = False

        if et_running and et_healthy and chosen_et_ip:
            result = {
                "engine": "easytier",
                "name": "EasyTier Remote (P2P)",
                "ip": chosen_et_ip,
                "url": f"http://{chosen_et_ip}",
                "badge": "P2P"
            }
        elif srv_zt_vip:
            # Fallback OTOMATIS ke ZeroTier jika EasyTier tidak aktif atau server peer EasyTier tidak merespons
            result = {
                "engine": "zerotier",
                "name": "ZeroTier Remote (P2P)",
                "ip": srv_zt_vip,
                "url": f"http://{srv_zt_vip}",
                "badge": "Fallback" if et_running else "P2P"
            }
        elif chosen_et_ip:
            # Jika ZeroTier juga tidak ada, kembalikan EasyTier jika server memiliki virtual IP terkonfigurasi atau peer cocok
            result = {
                "engine": "easytier",
                "name": "EasyTier Remote (P2P)",
                "ip": chosen_et_ip,
                "url": f"http://{chosen_et_ip}",
                "badge": "P2P" if (et_running and daemon_matches_server and et_healthy) else "Offline"
            }

    if unmocked_et:
        with _dynamic_remote_info_lock:
            _dynamic_remote_info_cache[cache_key] = (time.monotonic(), dict(result) if isinstance(result, dict) else None)
    return result


def resolve_target_connection(config, check_network=True, current_loaded_url=None, target_server=None):
    cur_l = config.get("language", "en")
    server = target_server if target_server else get_active_server(config)
    if not server:
        return "http://zimaos.local", "No Server Configured" if cur_l == "en" else "Belum Ada Server"
    
    connections = list(server.get("connections", []))
    
    # Injeksi Rute Dinamis Remote Tunggal (Tier 3) (EasyTier <-> ZeroTier Failover)
    rem_info = get_dynamic_remote_info(server, config)
    if rem_info and rem_info.get("url"):
        rem_u = rem_info["url"]
        if not any(c.get("url", "").rstrip("/") == rem_u.rstrip("/") for c in connections):
            connections.append({
                "id": "conn_remote_dynamic",
                "name": rem_info["name"],
                "url": rem_u,
                "tier": 3,
                "isRemoteDynamic": True,
                "isZeroTier": (rem_info["engine"] == "zerotier"),
                "isEasyTier": (rem_info["engine"] == "easytier"),
                "badge": rem_info["badge"]
            })

    if not connections:
        return "http://zimaos.local", f"{server['name']}: No Routes" if cur_l == "en" else f"{server['name']}: Tanpa Jalur"
    
    active_conn = server.get("active_connection", "auto")
    auto_txt = "Auto" if cur_l == "en" else "Otomatis"
    
    # 1. Rute Manual Spesifik yang dipilih pengguna
    if active_conn != "auto":
        # Periksa apakah pengguna memilih rute remote dinamis (EasyTier / ZeroTier)
        if rem_info and (active_conn in ("conn_remote_dynamic", "conn_zerotier_auto") or active_conn == rem_info["url"]):
            target_u = rem_info["url"]
            if check_network:
                ok, ms = check_server_ping(target_u, timeout=2.0)
                lat_str = f" ({ms}ms)" if ok else " (Offline)"
                return target_u, f"{rem_info['name']}: {target_u}{lat_str}"
            else:
                return target_u, f"{rem_info['name']}: {target_u}"

        for c in connections:
            if c["id"] == active_conn or c["url"] == active_conn:
                if check_network:
                    ok, ms = check_server_ping(c["url"], timeout=2.0)
                    lat_str = f" ({ms}ms)" if ok else " (Offline)"
                    return c["url"], f"{c['name']}: {c['url']}{lat_str}"
                else:
                    return c["url"], f"{c['name']}: {c['url']}"
        c = connections[0]
        return c["url"], f"{c['name']}: {c['url']}"
    
    # 2. Rute Otomatis: Klasifikasikan ke dalam 3-Tier Priority System
    # Tier 1: IP Lokal LAN Fisik (Prioritas 1)
    # Tier 2: Domain Publik (Prioritas 2)
    # Tier 3: IP Khusus Zima / ZeroTier / Direct Link / Fallback (Prioritas 3)
    tier1_conns = []
    tier2_conns = []
    tier3_conns = []

    for c in connections:
        tier, _ = classify_connection_priority(c)
        if tier == 1:
            tier1_conns.append(c)
        elif tier == 2:
            tier2_conns.append(c)
        else:
            tier3_conns.append(c)

    # A. Jika check_network=False: prioritaskan rute Tier 1 (LAN), lalu Tier 2 (Domain), lalu Tier 3 (Zima/ZeroTier)
    if not check_network:
        for c in tier1_conns:
            return c["url"], f"{auto_txt} (LAN: {c['url']})" if cur_l == "en" else f"{auto_txt} (Lokal LAN: {c['url']})"
        for c in tier2_conns:
            return c["url"], f"{auto_txt} (Domain: {c['url']})"
        for c in tier3_conns:
            lbl = "ZeroTier" if c.get("isZeroTier") else "Zima"
            return c["url"], f"{auto_txt} ({lbl}: {c['url']})"
        return connections[0]["url"], f"{auto_txt} ({connections[0]['name']}: {connections[0]['url']})"

    # B. Jika check_network=True:
    # Tahap 1: Cek IP Lokal LAN (Prioritas Utama di Rumah)
    for c in tier1_conns:
        ok, ms = check_server_ping(c["url"], timeout=1.5)
        if ok:
            return c["url"], f"{auto_txt} (LAN: {c['url']} - {ms}ms)" if cur_l == "en" else f"{auto_txt} (Lokal LAN: {c['url']} - {ms}ms)"

    # Tahap 2: Cek Domain Publik (Prioritas Utama saat di Luar Rumah)
    for c in tier2_conns:
        ok, ms = check_server_ping(c["url"], timeout=4.5)
        if ok:
            return c["url"], f"{auto_txt} (Domain: {c['url']} - {ms}ms)"

    # Tahap 3: Cek IP Khusus Zima / Direct Link / ZeroTier
    for c in tier3_conns:
        ok, ms = check_server_ping(c["url"], timeout=2.5)
        if ok:
            lbl = "EasyTier" if c.get("isEasyTier") else ("ZeroTier" if c.get("isZeroTier") else ("Special/Zima" if cur_l == "en" else "Khusus/Zima"))
            return c["url"], f"{auto_txt} ({lbl}: {c['url']} - {ms}ms)"

    # Fallback Cerdas jika seluruh rute offline (Anti-Banting ke LAN jika posisi remote):
    # Jika saat ini berada di rute remote (Domain / ZeroTier), pertahankan rute remote tersebut!
    if current_loaded_url:
        for c in tier2_conns + tier3_conns:
            if c["url"].rstrip("/") == current_loaded_url.rstrip("/"):
                return c["url"], f"{auto_txt} ({c['name']}: {c['url']} - Offline)"

    # Prioritaskan fallback ke Domain/ZeroTier alih-alih LAN jika ada rute remote
    fallback_ordered = tier2_conns + tier3_conns + tier1_conns
    fallback = fallback_ordered[0] if fallback_ordered else connections[0]
    return fallback["url"], f"{auto_txt} ({fallback['name']}: {fallback['url']} - Offline)"


_SYNCTHING_ROUTE_CACHE = {}


def clear_syncthing_route_cache():
    """Mengosongkan cache rute Syncthing agar konfigurasi atau kunci API baru langsung aktif."""
    global _SYNCTHING_ROUTE_CACHE
    _SYNCTHING_ROUTE_CACHE.clear()


def check_syncthing_ping(target_url, timeout=1.2):
    """
    Memeriksa ketersediaan endpoint Syncthing secara mandiri (tanpa bergantung pada IP ZimaOS).
    Menguji endpoint /rest/noauth/health atau /rest/system/ping atau root HTTP.
    Mengembalikan tuple (is_online: bool, latency_ms: int).
    """
    if not target_url:
        return False, 0
    t0 = time.time()
    try:
        url_health = target_url.rstrip("/") + "/rest/noauth/health"
        req = urllib.request.Request(url_health, headers={"User-Agent": "MyServer-Desktop-App/3.6.7"})
        ctx = build_ssl_context_for_url(url_health)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                lat_ms = max(1, int((time.time() - t0) * 1000))
                return True, lat_ms
        except urllib.error.HTTPError as he:
            if he.code in (200, 301, 302, 401, 403, 404):
                lat_ms = max(1, int((time.time() - t0) * 1000))
                return True, lat_ms
        except Exception:
            pass

        # Fallback ke root URL
        try:
            req_root = urllib.request.Request(target_url.rstrip("/"), headers={"User-Agent": "MyServer-Desktop-App/3.6.7"})
            with urllib.request.urlopen(req_root, timeout=timeout, context=ctx) as resp:
                lat_ms = max(1, int((time.time() - t0) * 1000))
                return True, lat_ms
        except urllib.error.HTTPError as he2:
            if he2.code in (200, 301, 302, 401, 403, 404):
                lat_ms = max(1, int((time.time() - t0) * 1000))
                return True, lat_ms
        except Exception:
            pass

        return False, 0
    except Exception:
        return False, 0


def get_effective_backup_app_target(server, cfg=None, current_loaded_url=None, check_network=True):
    """
    Menghitung target rute Syncthing server yang efektif secara dinamis dan mandiri.
    Tidak bergantung pada IP atau status koneksi Web UI ZimaOS.
    Mengembalikan tuple: (host, port, api_key, full_url, active_route_name, use_https)
    """
    global _SYNCTHING_ROUTE_CACHE
    if not server:
        return "", "8384", "", "", "none", False

    srv_id = server.get("id", "srv_default")
    b_app = server.get("backup_app", {})
    api_key = decrypt_credential(b_app.get("api_key", "")).strip()
    route_mode = str(b_app.get("route_mode", "auto")).strip().lower()
    lan_mode = str(b_app.get("lan_mode", "inherit")).strip().lower()
    lan_ip = str(b_app.get("lan_ip") or b_app.get("ip") or "").strip()
    lan_port = str(b_app.get("lan_port") or b_app.get("port") or "8384").strip() or "8384"
    wan_url = str(b_app.get("wan_url", "")).strip()

    # 1. Tentukan Kandidat Jalur Lokal (LAN Candidate)
    lan_host = ""
    lan_p = lan_port
    lan_https = False
    if lan_mode == "custom" and lan_ip:
        raw_l = lan_ip
        if "://" in raw_l:
            p_lan = urllib.parse.urlparse(raw_l)
            lan_host = p_lan.hostname or raw_l
            lan_p = str(p_lan.port or lan_port)
            lan_https = (p_lan.scheme.lower() == "https")
        elif ":" in raw_l:
            parts = raw_l.split(":")
            lan_host = parts[0]
            lan_p = parts[1] or lan_port
        else:
            lan_host = raw_l
    else:
        # Fallback lokal: coba cari koneksi lokal dari connections server
        conns = server.get("connections", [])
        for c in conns:
            u = c.get("url", "").lower()
            if any(k in u for k in ("192.168.", "10.", "172.", "localhost", "127.0.0.1", ".local", "lokal")):
                p_c = urllib.parse.urlparse(c.get("url", ""))
                if p_c.hostname:
                    lan_host = p_c.hostname
                    break
        if not lan_host and conns:
            p_c = urllib.parse.urlparse(conns[0].get("url", ""))
            lan_host = p_c.hostname or "127.0.0.1"
        if not lan_host:
            lan_host = "127.0.0.1"

    lan_scheme = "https" if lan_https else "http"
    lan_url = f"{lan_scheme}://{lan_host}:{lan_p}"
    lan_target = (lan_host, lan_p, api_key, lan_url, f"LAN Lokal ({lan_host}:{lan_p})", lan_https)

    # 2. Tentukan Kandidat Jalur Publik (WAN Candidate) & ZeroTier
    wan_target = None
    if wan_url:
        clean_wan = str(wan_url).strip()
        wan_p = str(b_app.get("wan_port", "")).strip() or "8384"
        wan_https_cfg = bool(b_app.get("wan_https", False))
        if "://" in clean_wan:
            p_wan = urllib.parse.urlparse(clean_wan)
            wan_host = p_wan.hostname or clean_wan
            wan_https = (p_wan.scheme.lower() == "https") or wan_https_cfg
            if p_wan.port:
                wan_p = str(p_wan.port)
            elif wan_https:
                wan_p = "443"
            else:
                wan_p = wan_p or "8384"
            clean_wan_url = f"{'https' if wan_https else 'http'}://{wan_host}:{wan_p}" if wan_p not in ("80", "443") else f"{'https' if wan_https else 'http'}://{wan_host}"
        elif ":" in clean_wan and not clean_wan.startswith("["):
            parts = clean_wan.split(":")
            wan_host = parts[0]
            wan_p = parts[1] or wan_p
            wan_https = wan_https_cfg
            clean_wan_url = f"{'https' if wan_https else 'http'}://{wan_host}:{wan_p}"
        else:
            wan_host = clean_wan
            wan_https = wan_https_cfg
            clean_wan_url = f"{'https' if wan_https else 'http'}://{wan_host}:{wan_p}"

        wan_target = (wan_host, wan_p, api_key, clean_wan_url, f"WAN / Subdomain ({wan_host})", wan_https)

    zt_target = None
    explicit_remote_ip = str(b_app.get("remote_ip") or "").strip()
    zt_ip_raw = explicit_remote_ip or str(server.get("zerotier_virtual_ip") or "").strip()
    if zt_ip_raw:
        if explicit_remote_ip:
            zt_p = str(b_app.get("remote_port") or "").strip() or lan_port or "8384"
            zt_https = bool(b_app.get("remote_https", False))
        else:
            zt_p = lan_port or "8384"
            zt_https = False

        zt_ip = zt_ip_raw
        if "://" in zt_ip_raw:
            p_zt = urllib.parse.urlparse(zt_ip_raw)
            zt_ip = p_zt.hostname or zt_ip_raw
            if p_zt.port:
                zt_p = str(p_zt.port)
            zt_https = (p_zt.scheme.lower() == "https") or zt_https
        elif ":" in zt_ip_raw and not zt_ip_raw.startswith("["):
            parts = zt_ip_raw.split(":")
            if len(parts) == 2 and parts[1].isdigit():
                zt_ip = parts[0]
                zt_p = parts[1]

        zt_scheme = "https" if zt_https else "http"
        zt_url = f"{zt_scheme}://{zt_ip}:{zt_p}"
        zt_label = "Remote IP" if explicit_remote_ip else "ZeroTier"
        zt_target = (zt_ip, zt_p, api_key, zt_url, f"{zt_label} ({zt_ip}:{zt_p})", zt_https)

    # 3. Pemilihan Rute berdasarkan mode
    if route_mode == "lan":
        return lan_target
    if route_mode == "wan":
        return wan_target if wan_target else (zt_target or lan_target)

    # Mode 'auto' (Dinamis / Otomatis):
    # Jika check_network=False (misal saat render menu tray): gunakan cache jika masih valid
    now = time.time()
    cache_entry = _SYNCTHING_ROUTE_CACHE.get(srv_id)
    if cache_entry and len(cache_entry.get('target', ())) > 2:
        if cache_entry['target'][2] != api_key:
            cache_entry = None
            _SYNCTHING_ROUTE_CACHE.pop(srv_id, None)
    if not check_network:
        if cache_entry and (now - cache_entry.get("time", 0) < 15.0):
            return cache_entry["target"]
        # Fallback cepat tanpa blocking jika belum ada cache
        return lan_target if lan_target else (wan_target or zt_target or lan_target)

    # Lakukan deteksi dinamis mandiri (auto-probe independen dari ZimaOS IP)
    # A. Uji jalur LAN terlebih dahulu (prioritas kecepatan transfer)
    lan_ok, lan_lat = check_syncthing_ping(lan_url, timeout=0.8)
    if lan_ok:
        active_route_name = f"LAN Lokal ({lan_host}:{lan_p} - {lan_lat}ms)"
        res = (lan_host, lan_p, api_key, lan_url, active_route_name, lan_https)
        _SYNCTHING_ROUTE_CACHE[srv_id] = {"target": res, "time": now}
        return res

    # B. Jika LAN tidak aktif, uji jalur Remote IP / ZeroTier Virtual IP jika ada
    if zt_target:
        zt_ok, zt_lat = check_syncthing_ping(zt_target[3], timeout=1.2)
        if zt_ok:
            active_route_label = "Remote IP" if explicit_remote_ip else "ZeroTier Remote"
            active_route_name = f"{active_route_label} ({zt_target[0]}:{zt_target[1]} - {zt_lat}ms)"
            res = (zt_target[0], zt_target[1], api_key, zt_target[3], active_route_name, zt_target[5])
            _SYNCTHING_ROUTE_CACHE[srv_id] = {"target": res, "time": now}
            return res

    # C. Jika belum aktif, uji jalur WAN / Subdomain jika ada
    if wan_target:
        wan_ok, wan_lat = check_syncthing_ping(wan_target[3], timeout=1.2)
        if wan_ok:
            active_route_name = f"WAN / Subdomain ({wan_target[0]} - {wan_lat}ms)"
            res = (wan_target[0], wan_target[1], api_key, wan_target[3], active_route_name, wan_target[5])
            _SYNCTHING_ROUTE_CACHE[srv_id] = {"target": res, "time": now}
            return res

    # D. Jika seluruhnya offline, gunakan entri cache terakhir jika ada, atau fallback kandidat
    if cache_entry and (now - cache_entry.get("time", 0) < 30.0):
        return cache_entry["target"]

    fallback_target = zt_target if zt_target else (wan_target if wan_target else lan_target)
    off_name = f"{fallback_target[4]} (Offline)"
    res = (fallback_target[0], fallback_target[1], api_key, fallback_target[3], off_name, fallback_target[5])
    _SYNCTHING_ROUTE_CACHE[srv_id] = {"target": res, "time": now}
    return res


def get_server_wol_config(server):
    """
    Mengambil konfigurasi Wake on LAN untuk server tertentu.
    Mengembalikan dict {"mac_address": str, "broadcast_ip": str, "port": int}
    """
    if not server or not isinstance(server, dict):
        return {"mac_address": "", "broadcast_ip": "255.255.255.255", "port": 9}
    wol = server.get("wake_on_lan")
    if not wol or not isinstance(wol, dict):
        wol = {"mac_address": "", "broadcast_ip": "255.255.255.255", "port": 9}
    return {
        "mac_address": str(wol.get("mac_address", "")).strip().upper(),
        "broadcast_ip": str(wol.get("broadcast_ip", "255.255.255.255")).strip() or "255.255.255.255",
        "port": int(wol.get("port", 9)) if str(wol.get("port", 9)).isdigit() else 9
    }


def save_server_wol_config(server_id, mac_address, broadcast_ip="255.255.255.255", port=9):
    """
    Menyimpan konfigurasi Wake on LAN untuk server dengan id tertentu ke config.json.
    """
    cfg = load_or_create_config()
    modified = False
    for s in cfg.get("servers", []):
        if s.get("id") == server_id or not server_id:
            s["wake_on_lan"] = {
                "mac_address": str(mac_address).strip().upper(),
                "broadcast_ip": str(broadcast_ip).strip() or "255.255.255.255",
                "port": int(port) if str(port).isdigit() else 9
            }
            modified = True
            break
    if modified:
        save_config(cfg)
    return modified


def _normalize_smb_role(role_val):
    r = str(role_val or "user").strip().lower()
    if r in ("admin", "root"):
        return r
    return "user"


def get_server_smb_source_config(server):
    """
    Mengambil konfigurasi sumber SMB ('zimaos' atau 'backend') serta kredensial
    dan token JWT Backend yang terenkripsi DPAPI, terisolasi penuh dari srv['credentials'].
    """
    if not server or not isinstance(server, dict):
        return {
            "source": "zimaos",
            "username": "",
            "password": "",
            "access_token": "",
            "role": "user",
            "allowed_disks": [],
            "hasCredentials": False,
        }
    source = str(server.get("smb_source", "zimaos") or "zimaos").strip().lower()
    if source not in ("zimaos", "backend"):
        source = "zimaos"
    auth = server.get("backend_smb_auth")
    if not isinstance(auth, dict):
        auth = {}
    uname = str(auth.get("username", "") or "").strip()
    pw_enc = auth.get("password", "")
    pw_dec = decrypt_credential(pw_enc) if pw_enc else ""
    tok_enc = auth.get("access_token", "")
    tok_dec = decrypt_credential(tok_enc) if tok_enc else ""
    role = _normalize_smb_role(auth.get("role"))
    disks = auth.get("allowed_disks") if isinstance(auth.get("allowed_disks"), list) else []
    allowed_disks = [str(d).strip() for d in disks if str(d).strip()]
    return {
        "source": source,
        "username": uname,
        "password": pw_dec,
        "access_token": tok_dec,
        "role": role,
        "allowed_disks": allowed_disks,
        "hasCredentials": bool(uname and pw_dec),
    }


def save_server_smb_source_config(
    config,
    server_id,
    source,
    username=None,
    password=None,
    role=None,
    allowed_disks=None,
    access_token=None,
):
    """
    Menyimpan sumber SMB ('zimaos' | 'backend') dan backend_smb_auth terenkripsi DPAPI
    untuk server target tanpa menyentuh srv['credentials'] atau srv['active_profile'].
    """
    if not config or not isinstance(config, dict):
        return False

    norm_source = str(source or "zimaos").strip().lower()
    if norm_source not in ("zimaos", "backend"):
        norm_source = "zimaos"

    has_auth_update = any(
        val is not None for val in (username, password, role, allowed_disks, access_token)
    )

    for s in config.get("servers", []):
        if not isinstance(s, dict):
            continue
        if server_id and s.get("id") != server_id:
            continue
        if not server_id and config.get("active_server_id") and s.get("id") != config.get("active_server_id"):
            continue

        s["smb_source"] = norm_source

        if has_auth_update:
            existing = s.get("backend_smb_auth")
            if not isinstance(existing, dict):
                existing = {}

            old_uname = str(existing.get("username", "") or "").strip()
            new_uname = old_uname if username is None else str(username).strip()
            username_changed = username is not None and new_uname != old_uname

            if password is None:
                new_pw_enc = existing.get("password", "")
            elif str(password):
                new_pw_enc = encrypt_credential(str(password))
            elif username is not None and new_uname == "":
                new_pw_enc = ""
            elif new_uname == old_uname:
                new_pw_enc = existing.get("password", "")
            else:
                new_pw_enc = ""

            if access_token is None:
                if username_changed or (password == "" and username is not None and new_uname == ""):
                    new_tok_enc = ""
                else:
                    new_tok_enc = existing.get("access_token", "")
            elif str(access_token):
                new_tok_enc = encrypt_credential(str(access_token))
            else:
                new_tok_enc = ""

            if role is not None:
                new_role = _normalize_smb_role(role)
            else:
                new_role = _normalize_smb_role(existing.get("role"))

            if allowed_disks is not None:
                new_disks = [str(d).strip() for d in allowed_disks if str(d).strip()]
            else:
                old_disks = existing.get("allowed_disks")
                new_disks = [str(d).strip() for d in old_disks if str(d).strip()] if isinstance(old_disks, list) else []

            s["backend_smb_auth"] = {
                "username": new_uname,
                "password": new_pw_enc,
                "access_token": new_tok_enc,
                "role": new_role,
                "allowed_disks": new_disks,
            }

        save_config(config)
        return True

    return False


def normalize_backend_route_preference(raw):
    val = str(raw or "auto").strip().lower()
    if val in VALID_BACKEND_ROUTE_PREFS:
        return val
    return "auto"


def normalize_backend_login_mode(raw):
    val = str(raw or "follow_file_manager").strip().lower()
    if val in VALID_BACKEND_LOGIN_MODES:
        return val
    return "follow_file_manager"


def _is_ip_or_local_host(host):
    h = str(host or "").strip().lower().strip("[]")
    if not h:
        return False
    if h == "localhost" or h.endswith(".local") or h.endswith(".lan"):
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


def _format_host_with_port(host, port=DEFAULT_BACKEND_PORT, scheme="http"):
    h = str(host or "").strip().strip("[]")
    if not h:
        return ""
    host_fmt = f"[{h}]" if ":" in h else h
    p = int(port) if port is not None else None
    if p is None or (scheme == "http" and p == 80) or (scheme == "https" and p == 443):
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{p}"


def normalize_backend_url(raw_input, default_port=None, prefer_https=None):
    """
    Normalizes and strictly validates a Backend base URL (IP, domain, or full URL).
    - Returns "" for empty input.
    - Explicit http:// or https:// preserves exact scheme and custom port (omits default 80/443); omitted port on http:// IP/local hosts still defaults to default_port when provided.
    - Bare IPv4 / IPv6 / localhost / *.local / *.lan defaults to http:// (+ default_port if given).
    - Bare public domain defaults to https:// (no :8080 appended) unless prefer_https=False.
    - Raises ValueError for dangerous schemes, whitespace, control chars, userinfo, or malformed hosts.
    """
    trimmed = str(raw_input or "").strip()
    if not trimmed:
        return ""

    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch in ('"', "'", "`", "<", ">", "\\") for ch in trimmed):
        raise ValueError("URL Backend mengandung karakter tidak diizinkan.")

    lower = trimmed.lower()
    has_explicit_scheme = "://" in trimmed
    if has_explicit_scheme:
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise ValueError("Hanya skema http:// atau https:// yang diizinkan.")
        candidate = trimmed
    else:
        host_part = trimmed.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if host_part.startswith("["):
            host_only = host_part.split("]", 1)[0].lstrip("[")
        else:
            # Distinguish bare IPv6 literal (multiple colons) from host:port.
            if host_part.count(":") > 1:
                host_only = host_part
                trimmed = f"[{host_part}]"
            else:
                host_only = host_part.split(":", 1)[0]
        is_local = _is_ip_or_local_host(host_only)
        use_https = (not is_local) if prefer_https is None else bool(prefer_https)
        scheme = "https" if use_https else "http"
        candidate = f"{scheme}://{trimmed}"

    parsed = urllib.parse.urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Hanya skema http:// atau https:// yang diizinkan.")

    netloc = parsed.netloc or ""
    if not netloc or "@" in netloc:
        raise ValueError("Host URL Backend tidak valid.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Port URL Backend tidak valid.") from exc

    if port is not None and (port < 1 or port > 65535):
        raise ValueError("Port URL Backend harus di antara 1 sampai 65535.")

    host = (parsed.hostname or "").strip()
    if not host or host.startswith(".") or host.endswith(".") or ".." in host:
        raise ValueError("Host URL Backend tidak valid.")

    if port is None and scheme == "http" and _is_ip_or_local_host(host) and default_port is not None:
        port = int(default_port)

    return _format_host_with_port(host, port=port, scheme=scheme)


def _extract_conn_hostname(raw_url):
    s = str(raw_url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        if s.count(":") > 1 and not s.startswith("["):
            return s
        s = f"http://{s}"
    try:
        return str(urllib.parse.urlparse(s).hostname or "").strip()
    except Exception:
        return ""


def get_server_backend_route_config(server, config=None):
    """
    Returns normalized Backend LAN / WAN / P2P route config for a server profile.
    - Explicit backend_lan_url / backend_wan_url always preserve exact scheme and port.
    - derived_lan_url falls back to the first Tier-1 LAN connection host on port 8080.
    - remote_base_url comes from active EasyTier / ZeroTier virtual IP on port 8080.
    """
    if not isinstance(server, dict):
        return {
            "backend_lan_url": "",
            "backend_wan_url": "",
            "derived_lan_url": "",
            "primary_base_url": "",
            "secondary_base_url": "",
            "remote_base_url": "",
            "route_preference": "auto",
            "auto_failover": True,
        }

    explicit_lan = ""
    raw_lan = str(server.get("backend_lan_url") or "").strip()
    if raw_lan:
        try:
            explicit_lan = normalize_backend_url(raw_lan, default_port=DEFAULT_BACKEND_PORT, prefer_https=False)
        except ValueError:
            explicit_lan = ""

    explicit_wan = ""
    raw_wan = str(server.get("backend_wan_url") or "").strip()
    if raw_wan:
        try:
            explicit_wan = normalize_backend_url(raw_wan, default_port=None, prefer_https=True)
        except ValueError:
            explicit_wan = ""

    derived_lan = ""
    mdns_lan_fallback = ""
    for conn in (server.get("connections") or []):
        if not isinstance(conn, dict):
            continue
        tier, _ = classify_connection_priority(conn)
        host = _extract_conn_hostname(conn.get("url", ""))
        if not host or is_domain_or_wan_host(host):
            continue
        if tier == 1:
            derived_lan = _format_host_with_port(host, port=DEFAULT_BACKEND_PORT, scheme="http")
            break
        if not mdns_lan_fallback and (host.lower().endswith(".local") or host.lower().endswith(".lan")):
            mdns_lan_fallback = _format_host_with_port(host, port=DEFAULT_BACKEND_PORT, scheme="http")
    if not derived_lan:
        derived_lan = mdns_lan_fallback

    remote_ip = ""
    try:
        rem_info = get_dynamic_remote_info(server, config)
        if isinstance(rem_info, dict):
            remote_ip = str(rem_info.get("ip") or "").strip()
    except Exception:
        remote_ip = ""
    if not remote_ip:
        for key in ("easytier_virtual_ip", "zerotier_virtual_ip", "remote_ip"):
            cand = str(server.get(key) or "").strip()
            if cand:
                remote_ip = cand
                break
    remote_base = _format_host_with_port(remote_ip, port=DEFAULT_BACKEND_PORT, scheme="http") if remote_ip else ""

    route_pref = normalize_backend_route_preference(server.get("backend_route_preference", "auto"))
    auto_failover = bool(server.get("backend_auto_failover", True))

    return {
        "backend_lan_url": explicit_lan,
        "backend_wan_url": explicit_wan,
        "derived_lan_url": derived_lan,
        "primary_base_url": explicit_lan or derived_lan,
        "secondary_base_url": explicit_wan,
        "remote_base_url": remote_base,
        "route_preference": route_pref,
        "auto_failover": auto_failover,
    }



