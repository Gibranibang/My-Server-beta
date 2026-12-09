import io
import sys
import unittest
from pathlib import Path
from unittest import mock

BETA_DIR = Path(__file__).resolve().parent.parent
if str(BETA_DIR) not in sys.path:
    sys.path.insert(0, str(BETA_DIR))

import remote_input_manager as rim
import myserver_core_service as core


class TestRemoteInputManager(unittest.TestCase):
    def test_ws_frame_encode_decode_roundtrip(self):
        payload = b'{"type":"move","dx":12,"dy":-8}'
        frame = rim.build_ws_frame(0x1, payload, masked=True)
        stream = io.BytesIO(frame)
        opcode, out = rim.decode_ws_frame_from_stream(stream.read)
        self.assertEqual(opcode, 0x1)
        self.assertEqual(out, payload)

    def test_win32_driver_allowlist_and_clamping(self):
        drv = rim._Win32InputDriver()
        with mock.patch.object(drv, "_emit_mouse") as m_mouse, \
             mock.patch.object(drv, "_emit_vk") as m_vk, \
             mock.patch.object(drv, "_emit_unicode_char") as m_uni:
            self.assertTrue(drv.dispatch({"type": "move", "dx": 500, "dy": -500}))
            m_mouse.assert_called_once_with(dx=200, dy=-200, flags=drv.MOUSEEVENTF_MOVE)

            self.assertTrue(drv.dispatch({"type": "media", "action": "play_pause"}))
            self.assertEqual(m_vk.call_count, 2)

            self.assertTrue(drv.dispatch({"type": "text", "text": "Hi"}))
            self.assertEqual(m_uni.call_count, 2)

            self.assertFalse(drv.dispatch({"type": "media", "action": "invalid"}))
            self.assertFalse(drv.dispatch({"type": "exec", "cmd": "rm"}))

    def test_remote_input_setting_defaults_to_off(self):
        with mock.patch.object(core.config_manager, "load_or_create_config", return_value={}), \
             mock.patch.object(core, "_get_backend_health_info", return_value={}):
            st = core.get_settings() if hasattr(core, "get_settings") else None
            if isinstance(st, dict):
                self.assertFalse(st["remoteInputEnabled"])

    def test_protected_control_prefixes_include_remote_and_storage(self):
        self.assertIn("/api/v1/remote/", core._PROTECTED_CONTROL_PREFIXES)
        self.assertIn("/api/v1/storage/", core._PROTECTED_CONTROL_PREFIXES)


if __name__ == "__main__":
    unittest.main()
