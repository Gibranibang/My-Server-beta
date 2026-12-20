import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BETA_DIR = Path(__file__).resolve().parent.parent
if str(BETA_DIR) not in sys.path:
    sys.path.insert(0, str(BETA_DIR))

import myserver_core_service as core
import smb_mount_manager as smb


class _FakeRegKey:
    def __init__(self, store, path):
        self._store = store
        self._path = path

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def close(self):
        pass


class _FakeWinreg:
    HKEY_CURRENT_USER = 0x80000001
    HKEY_LOCAL_MACHINE = 0x80000002
    KEY_READ = 1
    KEY_SET_VALUE = 2
    KEY_ALL_ACCESS = 3
    REG_SZ = 1
    REG_DWORD = 4

    def __init__(self):
        self.data = {}

    def OpenKey(self, root, subkey, _reserved=0, _access=0):
        return _FakeRegKey(self.data, (root, subkey))

    def CreateKeyEx(self, root, subkey, _reserved=0, _access=0):
        self.data.setdefault((root, subkey), {})
        return _FakeRegKey(self.data, (root, subkey))

    def QueryValueEx(self, key, name):
        bucket = self.data.get(key._path, {})
        if name not in bucket:
            raise FileNotFoundError(name)
        return bucket[name]

    def SetValueEx(self, key, name, _reserved, reg_type, value):
        self.data.setdefault(key._path, {})[name] = (value, reg_type)

    def DeleteValue(self, key, name):
        bucket = self.data.get(key._path, {})
        if name not in bucket:
            raise FileNotFoundError(name)
        del bucket[name]

    def CloseKey(self, _key):
        pass


class TestElevatedAutorunTaskScheduler(unittest.TestCase):
    def test_build_autorun_task_xml_attributes_and_escaping(self):
        exe_path = r'C:\Program Files\My & Server\MyServer Desktop.exe'
        user_id = r'MYPC\User&One'
        xml_str = core._build_autorun_task_xml(exe_path, user_id)
        root = ET.fromstring(xml_str)
        by_local = {}
        for el in root.iter():
            tag = el.tag.split("}", 1)[-1] if isinstance(el.tag, str) else ""
            by_local.setdefault(tag, []).append((el.text or "").strip())

        self.assertEqual(by_local["DisallowStartIfOnBatteries"], ["false"])
        self.assertEqual(by_local["StopIfGoingOnBatteries"], ["false"])
        self.assertEqual(by_local["AllowHardTerminate"], ["false"])
        self.assertEqual(by_local["StartWhenAvailable"], ["true"])
        self.assertEqual(by_local["ExecutionTimeLimit"], ["PT0S"])
        self.assertEqual(by_local["MultipleInstancesPolicy"], ["IgnoreNew"])
        self.assertEqual(by_local["LogonType"], ["InteractiveToken"])
        self.assertEqual(by_local["RunLevel"], ["HighestAvailable"])
        self.assertEqual(by_local["Command"], [exe_path])
        self.assertEqual(by_local["WorkingDirectory"], [r'C:\Program Files\My & Server'])
        self.assertIn(user_id, by_local["UserId"])
        # Ensure special XML chars were escaped in raw text
        self.assertIn("My &amp; Server", xml_str)
        self.assertIn("User&amp;One", xml_str)

    def test_set_autorun_admin_creates_task_and_deletes_run_key(self):
        fake_reg = _FakeWinreg()
        run_path = (fake_reg.HKEY_CURRENT_USER, core.REG_RUN_KEY)
        fake_reg.data[run_path] = {core.AUTORUN_KEY_NAME: ('"C:\\old\\app.exe"', fake_reg.REG_SZ)}

        with mock.patch.object(core, "_get_winreg_module", return_value=fake_reg), \
             mock.patch.object(core, "get_gui_executable_path", return_value=r"C:\App\MyServer.exe"), \
             mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=True), \
             mock.patch.object(core, "_set_autorun_task", return_value=True) as m_set_task:
            ok = core.set_autorun(True, elevate_if_needed=False)

        self.assertTrue(ok)
        m_set_task.assert_called_once_with(r"C:\App\MyServer.exe", elevate_if_needed=False)
        self.assertNotIn(core.AUTORUN_KEY_NAME, fake_reg.data.get(run_path, {}))

    def test_set_autorun_admin_failure_does_not_delete_or_claim_success(self):
        fake_reg = _FakeWinreg()
        with mock.patch.object(core, "_get_winreg_module", return_value=fake_reg), \
             mock.patch.object(core, "get_gui_executable_path", return_value=r"C:\App\MyServer.exe"), \
             mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=True), \
             mock.patch.object(core, "_set_autorun_task", return_value=False), \
             mock.patch.object(core, "_delete_autorun_registry_value") as m_del_reg:
            ok = core.set_autorun(True, elevate_if_needed=True)

        self.assertFalse(ok)
        m_del_reg.assert_not_called()

    def test_set_autorun_standard_writes_run_key_and_deletes_task(self):
        fake_reg = _FakeWinreg()
        run_path = (fake_reg.HKEY_CURRENT_USER, core.REG_RUN_KEY)

        with mock.patch.object(core, "_get_winreg_module", return_value=fake_reg), \
             mock.patch.object(core, "get_gui_executable_path", return_value=r"C:\App\MyServer.exe"), \
             mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=False), \
             mock.patch.object(core, "_delete_autorun_task", return_value=True) as m_del_task:
            ok = core.set_autorun(True, elevate_if_needed=False)

        self.assertTrue(ok)
        self.assertEqual(fake_reg.data[run_path][core.AUTORUN_KEY_NAME][0], r'"C:\App\MyServer.exe"')
        m_del_task.assert_called_once_with(elevate_if_needed=False)

    def test_set_autorun_false_cleans_both_registry_and_task(self):
        fake_reg = _FakeWinreg()
        run_path = (fake_reg.HKEY_CURRENT_USER, core.REG_RUN_KEY)
        fake_reg.data[run_path] = {core.AUTORUN_KEY_NAME: ('"C:\\App\\MyServer.exe"', fake_reg.REG_SZ)}

        with mock.patch.object(core, "_get_winreg_module", return_value=fake_reg), \
             mock.patch.object(core, "_delete_autorun_task", return_value=True) as m_del_task:
            ok = core.set_autorun(False, elevate_if_needed=False)

        self.assertTrue(ok)
        self.assertNotIn(core.AUTORUN_KEY_NAME, fake_reg.data.get(run_path, {}))
        m_del_task.assert_called_once_with(elevate_if_needed=False)

    def test_is_autorun_enabled_detects_task_scheduler(self):
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tf:
            fake_gui = tf.name
        try:
            with mock.patch.object(core, "_read_autorun_registry_value", return_value=""), \
                 mock.patch.object(core, "_read_autorun_task_command", return_value=fake_gui), \
                 mock.patch.object(core, "_own_core_exe_name", return_value="myserver-core.exe"):
                self.assertTrue(core.is_autorun_enabled())
        finally:
            os.remove(fake_gui)

    def test_ensure_autorun_registry_healthy_elevated_self_heals_and_cleans_run_key(self):
        with mock.patch.object(core, "get_gui_executable_path", return_value=r"C:\App\MyServer.exe"), \
             mock.patch.object(core, "_read_autorun_registry_value", return_value=r'"C:\App\MyServer.exe"'), \
             mock.patch.object(core, "_read_autorun_task_command", return_value=""), \
             mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=True), \
             mock.patch.object(core, "is_running_as_admin", return_value=True), \
             mock.patch.object(core, "set_autorun", return_value=True) as m_set:
            ok = core.ensure_autorun_registry_healthy({"autostart": True})

        self.assertTrue(ok)
        m_set.assert_called_once_with(True, elevate_if_needed=False)

    def test_ensure_autorun_registry_healthy_non_elevated_avoids_uac_spam(self):
        with mock.patch.object(core, "get_gui_executable_path", return_value=r"C:\App\MyServer.exe"), \
             mock.patch.object(core, "_read_autorun_registry_value", return_value=r'"C:\App\MyServer.exe"'), \
             mock.patch.object(core, "_read_autorun_task_command", return_value=""), \
             mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=True), \
             mock.patch.object(core, "is_running_as_admin", return_value=False), \
             mock.patch.object(core, "set_autorun") as m_set:
            ok = core.ensure_autorun_registry_healthy({"autostart": True})

        self.assertFalse(ok)
        m_set.assert_not_called()

    def test_ensure_autorun_registry_healthy_cleans_stale_run_key_when_task_matches(self):
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tf:
            fake_gui = tf.name
        try:
            with mock.patch.object(core, "get_gui_executable_path", return_value=fake_gui), \
                 mock.patch.object(core, "_read_autorun_registry_value", return_value=f'"{fake_gui}"'), \
                 mock.patch.object(core, "_read_autorun_task_command", return_value=fake_gui), \
                 mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=True), \
                 mock.patch.object(core, "_delete_autorun_registry_value") as m_del_reg:
                ok = core.ensure_autorun_registry_healthy({"autostart": True})

            self.assertTrue(ok)
            m_del_reg.assert_called_once()
        finally:
            os.remove(fake_gui)

    def test_save_settings_always_run_as_admin_migrates_autorun(self):
        cfg = {"autostart": True, "always_run_as_admin": False}
        body_bytes = json.dumps({"settings": {"alwaysRunAsAdmin": True}}).encode("utf-8")
        handler = core.CoreApiHandler.__new__(core.CoreApiHandler)
        handler.path = "/api/save_settings"
        handler.headers = {"Content-Length": str(len(body_bytes))}
        handler.rfile = io.BytesIO(body_bytes)
        responses = []
        handler._send_json = lambda payload, status=200: responses.append((status, payload))
        handler._is_core_request_authorized = lambda: True

        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg), \
             mock.patch.object(core.config_manager, "save_config"), \
             mock.patch.object(core, "set_always_run_as_admin", return_value=True) as m_set_admin, \
             mock.patch.object(core, "set_autorun", return_value=True) as m_set_autorun, \
             mock.patch.object(core, "_build_load_settings_payload", return_value={"ok": True}):
            handler.do_POST()

        m_set_admin.assert_called_once_with(True)
        m_set_autorun.assert_called_once_with(True, elevate_if_needed=True)
        self.assertTrue(cfg["always_run_as_admin"])
        self.assertTrue(responses and responses[0][0] == 200)

    def test_apply_zip_update_deletes_run_key_when_admin_autorun(self):
        with tempfile.TemporaryDirectory() as td:
            zip_path = os.path.join(td, "update.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("MyServer-Beta.exe", b"MZ-FAKE-EXE")

            captured_bats = []

            def fake_popen(args, **_kwargs):
                bat_path = args[2] if isinstance(args, list) and len(args) > 2 else ""
                if bat_path and os.path.isfile(bat_path):
                    with open(bat_path, "r", encoding="utf-8") as bf:
                        captured_bats.append(bf.read())
                return mock.MagicMock()

            with mock.patch.dict(os.environ, {"TEMP": td}), \
                 mock.patch.object(core.dialog_helper, "prompt_confirm", return_value=True), \
                 mock.patch.object(core, "is_autorun_enabled", return_value=True), \
                 mock.patch.object(core, "is_always_run_as_admin_enabled", return_value=True), \
                 mock.patch.object(core, "get_gui_executable_path", return_value=""), \
                 mock.patch.object(core.config_manager, "get_base_dir", return_value=td), \
                 mock.patch.object(core, "shutdown_background_daemons"), \
                 mock.patch.object(core.os, "_exit"), \
                 mock.patch.object(core.threading, "Thread", return_value=mock.MagicMock()), \
                 mock.patch.object(core.subprocess, "Popen", side_effect=fake_popen):
                res = core.apply_zip_update(zip_path)

            self.assertTrue(res.get("success"), res)
            self.assertTrue(captured_bats)
            bat_text = captured_bats[0]
            self.assertIn("reg delete", bat_text)
            self.assertIn(core.REG_RUN_KEY, bat_text)
            self.assertIn(core.AUTORUN_KEY_NAME, bat_text)
            self.assertNotIn("reg add", bat_text)


class TestElevatedSmbExplorerVisibility(unittest.TestCase):
    def setUp(self):
        smb._linked_connections_ensured = False

    def test_ensure_smb_linked_connections_enabled_writes_dword_when_elevated(self):
        fake_reg = _FakeWinreg()
        pol_path = (fake_reg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System")
        fake_reg.data[pol_path] = {}

        with mock.patch.object(smb, "_is_elevated_windows_process", return_value=True), \
             mock.patch.object(smb, "_get_winreg_mod", return_value=fake_reg):
            ok = smb.ensure_smb_linked_connections_enabled()

        self.assertTrue(ok)
        self.assertEqual(fake_reg.data[pol_path]["EnableLinkedConnections"], (1, fake_reg.REG_DWORD))
        self.assertTrue(smb._linked_connections_ensured)

    def test_ensure_smb_linked_connections_enabled_noop_when_not_elevated(self):
        fake_reg = _FakeWinreg()
        with mock.patch.object(smb, "_is_elevated_windows_process", return_value=False), \
             mock.patch.object(smb, "_get_winreg_mod", return_value=fake_reg):
            ok = smb.ensure_smb_linked_connections_enabled()

        self.assertFalse(ok)
        self.assertEqual(fake_reg.data, {})

    def test_mirror_mount_cmdkey_first_and_password_fallback_never_deletes_on_failure(self):
        calls = []

        def fake_exec(cmd, timeout_sec=15.0):
            calls.append(list(cmd))
            if cmd[0] == "net.exe" and "secretpw" not in cmd:
                return False, 85, "non-zero"
            return False, 85, "non-zero"

        with mock.patch.object(smb, "_is_elevated_windows_process", return_value=True), \
             mock.patch.object(smb, "ensure_smb_linked_connections_enabled", return_value=True), \
             mock.patch.object(smb, "_run_cmd_in_explorer_session", side_effect=fake_exec):
            ok = smb._mirror_mount_to_explorer_session("Z:", r"\\192.168.1.50\data", "192.168.1.50", "alice", "secretpw")

        self.assertFalse(ok)
        self.assertEqual(calls[0], ["cmdkey.exe", "/delete:192.168.1.50"])
        self.assertEqual(calls[1], ["cmdkey.exe", "/add:192.168.1.50", "/user:alice", "/pass:secretpw"])
        self.assertEqual(calls[2], ["net.exe", "use", "Z:", r"\\192.168.1.50\data", "/USER:alice", "/PERSISTENT:NO"])
        self.assertEqual(calls[3], ["net.exe", "use", "Z:", r"\\192.168.1.50\data", "secretpw", "/USER:alice", "/PERSISTENT:NO"])
        # Critical guard: must NEVER issue /DELETE on mirror failure (would break EnableLinkedConnections drive)
        for c in calls:
            if c[0] == "net.exe":
                self.assertNotIn("/DELETE", c)

    def test_mount_smb_share_mirrors_when_elevated_and_skips_when_standard(self):
        ok_res = subprocess.CompletedProcess(["net.exe"], 0, "OK", "")

        # Elevated -> mirror called
        with mock.patch.object(smb, "resolve_smb_host", return_value="192.168.1.50"), \
             mock.patch.object(smb, "is_drive_letter_in_use", return_value=False), \
             mock.patch.object(smb, "_run_subprocess_bounded", return_value=ok_res), \
             mock.patch.object(smb, "_mirror_mount_to_explorer_session", return_value=True) as m_mirror, \
             mock.patch.object(smb, "_notify_windows_explorer_refresh"):
            ok, _msg = smb.mount_smb_share("192.168.1.50", "media", "alice", "pw", drive_letter="Z:", skip_ipc=True)

        self.assertTrue(ok)
        m_mirror.assert_called_once_with("Z:", r"\\192.168.1.50\media", "192.168.1.50", "alice", "pw")

        # Standard -> _mirror_mount_to_explorer_session returns False without spawning token process
        with mock.patch.object(smb, "_is_elevated_windows_process", return_value=False), \
             mock.patch.object(smb, "_run_cmd_in_explorer_session") as m_exp:
            self.assertFalse(smb._mirror_mount_to_explorer_session("Z:", r"\\192.168.1.50\media", "192.168.1.50", "alice", "pw"))
        m_exp.assert_not_called()

    def test_unmount_smb_share_mirrors_delete_when_elevated(self):
        ok_res = subprocess.CompletedProcess(["net.exe"], 0, "OK", "")
        with mock.patch.object(smb, "_run_subprocess_bounded", return_value=ok_res), \
             mock.patch.object(smb, "_is_elevated_windows_process", return_value=True), \
             mock.patch.object(smb, "_run_cmd_in_explorer_session", return_value=(True, 0, "")) as m_exp, \
             mock.patch.object(smb, "_notify_windows_explorer_refresh"):
            ok = smb.unmount_smb_share("Z:", notify_explorer=True)

        self.assertTrue(ok)
        m_exp.assert_called_once_with(["net.exe", "use", "Z:", "/DELETE", "/YES"], timeout_sec=3.0)

    def test_register_and_delete_windows_credential_mirror_when_elevated(self):
        ok_res = subprocess.CompletedProcess(["cmdkey.exe"], 0, "OK", "")
        with mock.patch.object(smb.sys, "platform", "win32"), \
             mock.patch.object(smb, "_run_subprocess_bounded", return_value=ok_res), \
             mock.patch.object(smb, "_is_elevated_windows_process", return_value=True), \
             mock.patch.object(smb, "_run_cmd_in_explorer_session", return_value=(True, 0, "")) as m_exp:
            self.assertTrue(smb._register_windows_credential("192.168.1.50", "alice", "pw"))
            self.assertEqual(m_exp.call_count, 2)
            self.assertEqual(m_exp.call_args_list[0].args[0], ["cmdkey.exe", "/delete:192.168.1.50"])
            self.assertEqual(m_exp.call_args_list[1].args[0], ["cmdkey.exe", "/add:192.168.1.50", "/user:alice", "/pass:pw"])

            m_exp.reset_mock()
            self.assertTrue(smb._delete_windows_credential("192.168.1.50"))
            m_exp.assert_called_once_with(["cmdkey.exe", "/delete:192.168.1.50"], timeout_sec=3.0)

    def test_purge_smb_sessions_mirrors_delete_when_elevated(self):
        ok_res = subprocess.CompletedProcess(["net.exe"], 0, "", "")
        with mock.patch.object(smb, "_reverse_lookup_fast", return_value=""), \
             mock.patch.object(smb, "_run_subprocess_bounded", return_value=ok_res), \
             mock.patch.object(smb, "_is_elevated_windows_process", return_value=True), \
             mock.patch.object(smb, "_run_cmd_in_explorer_session", return_value=(True, 0, "")) as m_exp:
            smb.purge_smb_sessions(["192.168.1.50"], notify_explorer=False)

        cmds = [c.args[0] for c in m_exp.call_args_list]
        self.assertIn(["net.exe", "use", r"\\192.168.1.50\IPC$", "/DELETE", "/YES"], cmds)
        self.assertIn(["net.exe", "use", r"\\192.168.1.50", "/DELETE", "/YES"], cmds)


if __name__ == "__main__":
    unittest.main()
