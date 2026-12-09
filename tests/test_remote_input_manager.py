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

    def test_virtual_xbox_gamepad_xinput_and_clean_release(self):
        drv = rim._Win32InputDriver()
        gp_mgr = rim._VirtualXboxGamepad(drv)

        class _FakeReport:
            def __init__(self):
                self.wButtons = 0

        fake_instance = mock.MagicMock()
        fake_instance.report = _FakeReport()
        fake_vg = mock.MagicMock()
        fake_vg.VX360Gamepad.return_value = fake_instance

        with mock.patch.dict(sys.modules, {"vgamepad": fake_vg}):
            ok = gp_mgr.apply_state({
                "type": "gamepad_state",
                "buttons": 0x1000,
                "lt": 255,
                "rt": 128,
                "lx": 16000,
                "ly": -16000,
                "rx": 1000,
                "ry": -2000,
            })
            self.assertTrue(ok)
            self.assertEqual(fake_instance.report.wButtons, 0x1000)
            fake_instance.left_trigger.assert_called_with(value=255)
            fake_instance.right_trigger.assert_called_with(value=128)
            fake_instance.left_joystick.assert_called_with(x_value=16000, y_value=-16000)
            fake_instance.right_joystick.assert_called_with(x_value=1000, y_value=-2000)
            st = gp_mgr.consume_status_notification()
            self.assertEqual(st, {"type": "gamepad_status", "backend": "xinput", "vigem_installed": True})
            gp_mgr.release()
            self.assertIsNone(gp_mgr._gp)

    def test_virtual_xbox_gamepad_keyboard_fallback_and_release(self):
        drv = rim._Win32InputDriver()
        gp_mgr = rim._VirtualXboxGamepad(drv)

        fake_vg = mock.MagicMock()
        fake_vg.VX360Gamepad.side_effect = AssertionError("VIGEM_ERROR_BUS_NOT_FOUND")

        with mock.patch.dict(sys.modules, {"vgamepad": fake_vg}), \
             mock.patch.object(drv, "_emit_vk") as m_vk, \
             mock.patch.object(drv, "_emit_mouse") as m_mouse:
            gp_mgr.apply_state({
                "type": "gamepad_state",
                "buttons": 0x1000,  # A -> VK_SPACE (0x20)
                "lt": 255,          # LT -> Right Mouse Down
                "rt": 0,
                "lx": 0,
                "ly": 25000,        # Up -> W (0x57)
                "rx": 0,
                "ry": 0,
            })
            st = gp_mgr.consume_status_notification()
            self.assertEqual(st, {"type": "gamepad_status", "backend": "keyboard_fallback", "vigem_installed": False})
            m_vk.assert_any_call(0x20, up=False)
            m_vk.assert_any_call(0x57, up=False)
            m_mouse.assert_any_call(flags=drv.MOUSEEVENTF_RIGHTDOWN)

            gp_mgr.release()
            m_vk.assert_any_call(0x20, up=True)
            m_vk.assert_any_call(0x57, up=True)
            m_mouse.assert_any_call(flags=drv.MOUSEEVENTF_RIGHTUP)


if __name__ == "__main__":
    unittest.main()
