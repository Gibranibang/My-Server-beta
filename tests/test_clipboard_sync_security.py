import sys
import unittest
from pathlib import Path
from unittest import mock

BETA_DIR = Path(__file__).resolve().parent.parent
if str(BETA_DIR) not in sys.path:
    sys.path.insert(0, str(BETA_DIR))

import clipboard_sync_manager as csm
import myserver_core_service as core


class TestClipboardSyncSecurity(unittest.TestCase):
    def setUp(self):
        csm._ACTIVE_SESSION_SCOPE = ("", "", "")
        csm._LAST_CLIP_ID = None

    def test_should_accept_clip_payload_enforces_active_username(self):
        conn = {"username": "bob", "backend_url": "http://127.0.0.1:8080", "token": "tok-bob"}
        other_evt = {"type": "clipboard_updated", "data": {"user": "alice", "item": {"id": "1", "text": "secret"}}}
        same_evt = {"type": "clipboard_updated", "data": {"user": "Bob", "item": {"id": "2", "text": "ok"}}}
        self.assertFalse(csm._should_accept_clip_payload(other_evt, conn))
        self.assertTrue(csm._should_accept_clip_payload(same_evt, conn))

    def test_ensure_session_scope_resets_cursor_on_account_change(self):
        csm._ensure_session_scope({"backend_url": "http://h:8080", "token": "t1", "username": "alice"})
        csm._LAST_CLIP_ID = "clip-1"
        csm._ensure_session_scope({"backend_url": "http://h:8080", "token": "t2", "username": "bob"})
        self.assertIsNone(csm._LAST_CLIP_ID)

    def test_clip_token_resolution_does_not_escalate_to_admin_for_non_admin_user(self):
        fake_srv = {
            "id": "srv-1",
            "ip": "192.168.1.10",
            "smb_source": "backend",
            "smb_username": "gibran_user",
            "smb_role": "user",
            "smb_access_token": "jwt-gibran-user",
        }
        fake_cfg = {"servers": [fake_srv], "active_server_id": "srv-1"}
        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=fake_cfg), \
             mock.patch.object(core.config_manager, "get_active_server", return_value=fake_srv), \
             mock.patch.object(
                 core.config_manager,
                 "get_server_smb_source_config",
                 return_value={"source": "backend", "username": "gibran_user", "role": "user", "access_token": "jwt-gibran-user"},
             ), \
             mock.patch.object(
                 core.config_manager,
                 "get_server_credentials",
                 return_value={"username": "admin", "password": "admin-secret"},
             ):
            # Must return non-admin user's own token when asking for /api/v1/clipboard/latest
            tok_clip = core._resolve_backend_bearer_token_for_url("http://192.168.1.10:8080/api/v1/clipboard/latest")
            self.assertEqual(tok_clip, "jwt-gibran-user")


if __name__ == "__main__":
    unittest.main()
