"""
InstaBox & Antigravity Remote Manager for MyServer Desktop (v4.4.0 Beta)
Modul pengontrol siklus hidup microVM InstaBox (REST API v1), pre-flight wake,
pelacak batas runtime continuous 8 jam, dan pencegah cooldown (Smart Anti-Cooldown Guard).
"""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Base URL resmi InstaBox REST API
INSTABOX_API_BASE = "https://api.instabox.sh/v1"

# Inisialisasi logger fallback
try:
    import logger_manager
    logger = logger_manager
except Exception:
    logger = logging.getLogger("InstaBoxManager")

try:
    import config_manager
except Exception:
    config_manager = None


def _parse_retry_after_seconds(raw_value, default=300):
    """Parse Retry-After delay-seconds, numeric string, float, HTTP-date, or None safely."""
    if raw_value is None or isinstance(raw_value, bool):
        return default
    if isinstance(raw_value, (int, float)):
        if math.isnan(raw_value) or math.isinf(raw_value):
            return default
        return max(0, int(raw_value))
    raw_str = str(raw_value).strip()
    if not raw_str:
        return default
    try:
        val = float(raw_str)
        if math.isnan(val) or math.isinf(val):
            return default
        return max(0, int(val))
    except ValueError:
        pass
    try:
        target_dt = parsedate_to_datetime(raw_str)
        if target_dt is None:
            return default
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=timezone.utc)
        return max(0, int((target_dt - datetime.now(timezone.utc)).total_seconds()))
    except Exception:
        return default


def _is_error_response(res):
    """Check uniformly whether an InstaBox helper/API response represents an error."""
    return (
        not isinstance(res, dict)
        or "error" in res
        or res.get("status") == "error"
        or res.get("success") is False
    )


class InstaBoxManager:
    """Pengelola siklus hidup VM InstaBox dan integrasi Antigravity Remote."""

    @staticmethod
    def _get_config():
        """Membaca konfigurasi aplikasi secara dinamis."""
        if config_manager and hasattr(config_manager, "load_or_create_config"):
            return config_manager.load_or_create_config()
        return {}

    @staticmethod
    def _save_config(cfg):
        """Menyimpan konfigurasi aplikasi secara aman."""
        if config_manager and hasattr(config_manager, "save_config"):
            return config_manager.save_config(cfg)
        return False

    @staticmethod
    def _enc_api_key(raw_key):
        s = str(raw_key or "").strip()
        if not s:
            return ""
        if config_manager and hasattr(config_manager, "encrypt_credential"):
            return config_manager.encrypt_credential(s)
        return s

    @staticmethod
    def _dec_api_key(stored_key):
        s = str(stored_key or "").strip()
        if not s:
            return ""
        if config_manager and hasattr(config_manager, "decrypt_credential"):
            return config_manager.decrypt_credential(s).strip()
        return s

    @classmethod
    def list_vms(cls):
        """
        Mengambil daftar virtual machine yang tersimpan dalam config.
        Memeriksa 'vms' dan 'instabox_vms'.
        """
        cfg = cls._get_config()
        vms = []
        seen = set()
        for v in (cfg.get("vms", []) or []) + (cfg.get("instabox_vms", []) or []):
            if isinstance(v, dict) and v.get("id") and v.get("id") not in seen:
                seen.add(v.get("id"))
                v_copy = dict(v)
                if "apiKey" in v_copy and v_copy.get("apiKey"):
                    v_copy["apiKey"] = cls._dec_api_key(v_copy.get("apiKey"))
                vms.append(v_copy)
        return vms

    @classmethod
    def get_vm(cls, vm_id):
        """Mencari VM berdasarkan ID."""
        vms = cls.list_vms()
        for v in vms:
            if v.get("id") == vm_id:
                return v
        return None

    @classmethod
    def add_vm(cls, vm_data):
        """
        Menambahkan virtual machine baru ke dalam konfigurasi pengguna.
        Format vm_data:
        {
            "name": str,
            "apiKey": str (ibk_...),
            "machineId": str (m_...),
            "ip": str,
            "sshPort": int (default 2222),
            "antigravityPort": int (default 8080),
            "specs": dict
        }
        """
        cfg = cls._get_config()
        vms = cfg.get("instabox_vms", [])
        if not isinstance(vms, list):
            vms = []

        vm_id = vm_data.get("id") or f"vm-{uuid.uuid4().hex[:8]}"
        provider = vm_data.get("provider") or "instabox"
        plain_api_key = str(vm_data.get("apiKey", "") or "").strip()
        new_vm = {
            "id": vm_id,
            "name": vm_data.get("name") or ("InstaBox Cloud VM" if provider == "instabox" else "Linux VPS"),
            "provider": provider,
            "apiKey": cls._enc_api_key(plain_api_key) if plain_api_key else "",
            "machineId": vm_data.get("machineId", "").strip(),
            "ip": vm_data.get("ip", "").strip(),
            "sshPort": int(vm_data.get("sshPort") or (2222 if provider == "instabox" else 22)),
            "antigravityPort": int(vm_data.get("antigravityPort") or 8080),
            "specs": vm_data.get("specs") or ({
                "cpu": "4 vCPU AMD EPYC",
                "ram": "8 GB DDR5",
                "storage": "20 GB NVMe"
            } if provider == "instabox" else {}),
            "status": "sleeping",
            "runtimeMinutes": 0,
            "maxRuntimeMinutes": 480 if provider == "instabox" else 0,
            "idleTimeoutMinutes": 30 if provider == "instabox" else 0,
            "cooldownUntil": 0,
            "lastActive": "Just added"
        }

        vms.append(new_vm)
        cfg["instabox_vms"] = vms
        cls._save_config(cfg)
        logger.log_info(f"[InstaBox] Virtual Machine '{new_vm['name']}' ({vm_id}) berhasil ditambahkan.")
        out_vm = dict(new_vm)
        out_vm["apiKey"] = plain_api_key
        return out_vm

    @classmethod
    def update_vm(cls, vm_id, updates):
        """Memperbarui pengaturan VM yang sudah tersimpan (di 'vms' maupun 'instabox_vms')."""
        cfg = cls._get_config()
        allowed_fields = [
            "name",
            "apiKey",
            "machineId",
            "ip",
            "sshPort",
            "antigravityPort",
            "specs",
            "status",
            "runtimeMinutes",
            "cooldownUntil",
            "lastActive",
        ]
        target = None
        for list_key in ("vms", "instabox_vms"):
            vm_list = cfg.get(list_key)
            if not isinstance(vm_list, list):
                continue
            for v in vm_list:
                if isinstance(v, dict) and v.get("id") == vm_id:
                    for f in allowed_fields:
                        if f in updates:
                            if f == "apiKey":
                                v[f] = cls._enc_api_key(updates[f])
                            else:
                                v[f] = updates[f]
                    if target is None:
                        target = v

        if not target:
            return None

        cls._save_config(cfg)
        logger.log_info(f"[InstaBox] Virtual Machine '{vm_id}' berhasil diperbarui.")
        out_target = dict(target)
        if "apiKey" in out_target and out_target.get("apiKey"):
            out_target["apiKey"] = cls._dec_api_key(out_target.get("apiKey"))
        return out_target

    @classmethod
    def delete_vm(cls, vm_id):
        """Menghapus VM dari konfigurasi ('vms' dan 'instabox_vms')."""
        cfg = cls._get_config()
        removed = False
        for list_key in ("vms", "instabox_vms"):
            vm_list = cfg.get(list_key)
            if not isinstance(vm_list, list):
                continue
            filtered = [v for v in vm_list if not (isinstance(v, dict) and v.get("id") == vm_id)]
            if len(filtered) < len(vm_list):
                cfg[list_key] = filtered
                removed = True
        if removed:
            cls._save_config(cfg)
            logger.log_info(f"[InstaBox] Virtual Machine '{vm_id}' berhasil dihapus.")
            return True
        return False

    @classmethod
    def _api_request(cls, endpoint, method="GET", body=None, api_key=""):
        """
        Helper transmisi REST API ke https://api.instabox.sh/v1/
        Menyertakan Bearer token dan Idempotency-Key untuk mutasi aman.
        """
        if not api_key:
            return {"error": "API Key InstaBox belum dikonfigurasi.", "code": 401}

        url = f"{INSTABOX_API_BASE.rstrip('/')}/{endpoint.lstrip('/')}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "MyServer-Companion/4.4.0-Beta"
        }

        if method in ("POST", "PUT", "DELETE"):
            headers["Idempotency-Key"] = str(uuid.uuid4())

        data_bytes = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_text = resp.read().decode("utf-8")
                return json.loads(resp_text) if resp_text else {"status": "ok"}
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8") if hasattr(he, "read") else ""
            try:
                err_json = json.loads(err_body)
            except Exception:
                err_json = {"raw": err_body}
            logger.log_error(f"[InstaBox API] HTTP {he.code}: {err_json}")
            raw_retry = err_json.get("retryAfterSeconds") if isinstance(err_json, dict) else None
            if raw_retry in (None, "") and getattr(he, "headers", None):
                raw_retry = he.headers.get("Retry-After")
            retry_after_sec = _parse_retry_after_seconds(raw_retry, default=None)
            return {
                "error": (err_json.get("message") if isinstance(err_json, dict) else None) or f"HTTP {he.code} {he.reason}",
                "code": he.code,
                "details": err_json,
                "retryAfterSeconds": retry_after_sec,
            }
        except Exception as ex:
            logger.log_error(f"[InstaBox API] Network error: {ex}")
            return {"error": str(ex), "code": 500}

    @classmethod
    def sync_vm_status(cls, vm_id):
        """
        Sinkronisasi status terkini VM dari API InstaBox.
        Memperbarui status running/sleeping/cooldown, uptime, dan sisa limit 8 jam.
        """
        vm = cls.get_vm(vm_id)
        if not vm:
            return {"error": f"VM ID '{vm_id}' tidak ditemukan.", "code": 404}

        machine_id = vm.get("machineId")
        api_key = vm.get("apiKey")
        if not machine_id or not api_key:
            # Jika belum ada machineId/apiKey, kembalikan data lokal
            return {"status": "ok", "vm": vm, "offline": True}

        res = cls._api_request(f"machines/{machine_id}", method="GET", api_key=api_key)
        if _is_error_response(res):
            return res

        # Parsing status runtime (dukung wrapper {"machine": {...}} maupun flat dict + runStartedAt)
        machine_obj = res.get("machine") if isinstance(res.get("machine"), dict) else res
        raw_state = str(machine_obj.get("state") or machine_obj.get("status") or "sleeping").strip().lower()
        desired_state = str(machine_obj.get("desiredState") or "").strip().lower()
        if raw_state in ("running", "active") and desired_state != "suspended":
            machine_status = "running"
        elif desired_state == "running" and raw_state in ("starting", "resuming", "waking", "provisioning"):
            machine_status = "running"
        elif raw_state in ("suspended", "stopped", "sleeping", "idle", "off"):
            machine_status = "sleeping"
        else:
            machine_status = raw_state or "sleeping"

        runtime_mins = None
        run_started_at = machine_obj.get("runStartedAt") or machine_obj.get("startedAt")
        if machine_status == "running" and run_started_at:
            try:
                iso_s = str(run_started_at).strip().replace("Z", "+00:00")
                started_dt = datetime.fromisoformat(iso_s)
                if started_dt.tzinfo is None:
                    started_dt = started_dt.replace(tzinfo=timezone.utc)
                runtime_mins = max(0, int((datetime.now(timezone.utc) - started_dt).total_seconds() // 60))
            except Exception:
                runtime_mins = None

        if runtime_mins is None:
            raw_secs = (
                machine_obj.get("currentRunSeconds")
                if machine_obj.get("currentRunSeconds") is not None
                else (machine_obj.get("uptimeSeconds") if machine_obj.get("uptimeSeconds") is not None else machine_obj.get("runDurationSeconds"))
            )
            if raw_secs is not None:
                try:
                    runtime_mins = max(0, int(float(raw_secs) // 60))
                except Exception:
                    runtime_mins = 0
            elif machine_status == "running":
                runtime_mins = int(vm.get("runtimeMinutes") or 0)
            else:
                runtime_mins = 0

        updates = {
            "status": machine_status,
            "runtimeMinutes": runtime_mins,
            "lastActive": "Just now" if machine_status == "running" else "Sleeping",
        }

        ip_val = machine_obj.get("ip") or res.get("ip")
        if ip_val:
            updates["ip"] = ip_val

        updated_vm = cls.update_vm(vm_id, updates)
        return {"status": "ok", "vm": updated_vm}

    @classmethod
    def resume_vm(cls, vm_id):
        """
        Membangunkan VM dari status idle pause (<1 detik).
        Menangani kasus batas cooldown jika telah mencapai 8 jam continuous.
        """
        vm = cls.get_vm(vm_id)
        if not vm:
            return {"error": f"VM ID '{vm_id}' tidak ditemukan.", "code": 404}

        machine_id = vm.get("machineId")
        api_key = vm.get("apiKey")
        if not api_key:
            msg = "API Key InstaBox belum dikonfigurasi."
            return {"status": "error", "error": msg, "message": msg, "code": 401}
        if not machine_id:
            msg = "Machine ID InstaBox belum ditentukan."
            return {"status": "error", "error": msg, "message": msg, "code": 400}

        res = cls._api_request(f"machines/{machine_id}/resume", method="POST", body={}, api_key=api_key)
        if _is_error_response(res):
            if res.get("code") == 409:
                retry_after = _parse_retry_after_seconds(res.get("retryAfterSeconds"), default=300)
                cooldown_until = time.time() + retry_after
                cls.update_vm(vm_id, {"status": "cooldown", "cooldownUntil": cooldown_until})
                return {
                    "error": f"VM sedang dalam jeda pendinginan (cooldown). Sisa waktu: {int(retry_after//60)} menit.",
                    "code": 409,
                    "cooldownUntil": cooldown_until,
                    "retryAfterSeconds": retry_after
                }
            return res

        cls.update_vm(vm_id, {"status": "running", "lastActive": "Just now"})
        return {"status": "ok", "message": "VM berhasil dibangunkan."}

    @classmethod
    def pause_vm(cls, vm_id):
        """
        Mem-pause VM secara manual untuk menghemat batas harian dan mencegah cooldown paksa.
        """
        vm = cls.get_vm(vm_id)
        if not vm:
            return {"error": f"VM ID '{vm_id}' tidak ditemukan.", "code": 404}

        machine_id = vm.get("machineId")
        api_key = vm.get("apiKey")
        if not api_key:
            msg = "API Key InstaBox belum dikonfigurasi."
            return {"status": "error", "error": msg, "message": msg, "code": 401}
        if not machine_id:
            msg = "Machine ID InstaBox belum ditentukan."
            return {"status": "error", "error": msg, "message": msg, "code": 400}

        res = cls._api_request(f"machines/{machine_id}/suspend", method="POST", body={}, api_key=api_key)
        if _is_error_response(res):
            return res

        cls.update_vm(vm_id, {"status": "sleeping", "lastActive": "Sleeping"})
        return {"status": "ok", "message": "VM berhasil di-pause (tidur)."}

    @classmethod
    def preflight_launch(cls, vm_id, target_port=8080):
        """
        Pre-flight Launch Handler:
        Memastikan VM aktif sebelum membuka webapp Antigravity Remote.
        Jika mesin tidur $\to$ bangunkan terlebih dahulu, tunggu hingga running,
        lalu kembalikan URL tujuan.
        """
        vm = cls.get_vm(vm_id)
        if not vm:
            return {"error": f"VM ID '{vm_id}' tidak ditemukan.", "code": 404}

        current_status = vm.get("status", "sleeping")
        ip = vm.get("ip", "127.0.0.1")
        port = target_port or vm.get("antigravityPort", 8080)

        # 1. Jika VM sedang tidur, bangunkan otomatis
        if current_status != "running":
            resume_res = cls.resume_vm(vm_id)
            if _is_error_response(resume_res):
                return resume_res

        # 2. Susun URL target akses Antigravity Remote
        # Jika menggunakan IP publik atau gateway InstaBox
        if ip and ip != "127.0.0.1":
            target_url = f"http://{ip}:{port}"
        else:
            target_url = f"http://localhost:{port}"

        return {
            "status": "ok",
            "message": "VM aktif dan siap diakses.",
            "url": target_url,
            "ip": ip,
            "port": port
        }

    @classmethod
    def smart_anti_cooldown_reset(cls, vm_id):
        """
        Siklus Pencegahan Cooldown:
        Pause mesin selama 2 detik lalu langsung me-resume kembali,
        sehingga counter continuous 8 jam di-reset dari nol tanpa terkena penalti cooldown wajib.
        """
        vm = cls.get_vm(vm_id)
        if not vm:
            return {"error": f"VM ID '{vm_id}' tidak ditemukan.", "code": 404}

        pause_res = cls.pause_vm(vm_id)
        if _is_error_response(pause_res):
            return pause_res

        time.sleep(2)

        resume_res = cls.resume_vm(vm_id)
        if _is_error_response(resume_res):
            return resume_res

        cls.update_vm(vm_id, {"runtimeMinutes": 0, "status": "running"})
        return {"status": "ok", "message": "Smart anti-cooldown reset berhasil! Timer 8 jam telah di-reset dari nol."}
