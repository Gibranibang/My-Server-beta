import hmac
import hashlib
import io
import socket
import struct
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
            m_mouse.assert_called_once_with(dx=300, dy=-300, flags=drv.MOUSEEVENTF_MOVE)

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
            gp_mgr.reset_inputs()
            self.assertIsNotNone(gp_mgr._gp)
            self.assertEqual(fake_instance.report.wButtons, 0)
            gp_mgr.release()
            self.assertIsNone(gp_mgr._gp)

    def test_virtual_xbox_gamepad_prewarm_and_direct_analog_without_interp_lag(self):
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
            mode = gp_mgr.prewarm()
            self.assertEqual(mode, "xinput")
            st = gp_mgr.consume_status_notification()
            self.assertEqual(st, {"type": "gamepad_status", "backend": "xinput", "vigem_installed": True})

            fake_instance.update.reset_mock()
            # Small incremental analog gyro steer (< 18000) must apply immediately with zero smoothing delay
            gp_mgr.apply_state({"type": "gamepad_state", "buttons": 0, "lt": 0, "rt": 255, "lx": 1200, "ly": 0, "rx": 0, "ry": 0})
            self.assertEqual(fake_instance.update.call_count, 1)
            fake_instance.left_joystick.assert_called_with(x_value=1200, y_value=0)
            gp_mgr.apply_state({"type": "gamepad_state", "buttons": 0, "lt": 0, "rt": 255, "lx": 2400, "ly": 0, "rx": 0, "ry": 0})
            self.assertEqual(fake_instance.update.call_count, 2)
            fake_instance.left_joystick.assert_called_with(x_value=2400, y_value=0)
            # Duplicate identical state is skipped cleanly
            gp_mgr.apply_state({"type": "gamepad_state", "buttons": 0, "lt": 0, "rt": 255, "lx": 2400, "ly": 0, "rx": 0, "ry": 0})
            self.assertEqual(fake_instance.update.call_count, 2)
            gp_mgr.release()

    def test_gamepad_lifecycle_prepare_release_and_disconnect_via_dispatcher(self):
        fake_instance = mock.MagicMock()
        fake_instance.report = mock.MagicMock(wButtons=0)
        fake_vg = mock.MagicMock()
        fake_vg.VX360Gamepad.return_value = fake_instance

        saved_gp = rim._GAMEPAD
        rim._GAMEPAD = rim._VirtualXboxGamepad(rim._DRIVER)
        try:
            with mock.patch.dict(sys.modules, {"vgamepad": fake_vg}):
                # Normal mouse/laser events never plug in VX360Gamepad
                with mock.patch.object(rim._DRIVER, "_emit_mouse"):
                    self.assertTrue(rim.dispatch_remote_input_event({"type": "move", "dx": 5, "dy": -3}))
                self.assertEqual(fake_vg.VX360Gamepad.call_count, 0)

                # Explicit prepare plugs in VX360Gamepad when entering Xbox layout
                self.assertTrue(rim.dispatch_remote_input_event({"type": "gamepad_prepare"}))
                self.assertEqual(fake_vg.VX360Gamepad.call_count, 1)
                self.assertIsNotNone(rim._GAMEPAD._gp)

                # In-game gamepad_release resets inputs without unplugging VX360Gamepad
                self.assertTrue(rim.dispatch_remote_input_event({"type": "gamepad_release"}))
                self.assertIsNotNone(rim._GAMEPAD._gp)

                # Explicit gamepad_disconnect unplugs VX360Gamepad when leaving Xbox layout
                self.assertTrue(rim.dispatch_remote_input_event({"type": "gamepad_disconnect"}))
                self.assertIsNone(rim._GAMEPAD._gp)
        finally:
            rim._GAMEPAD.release()
            rim._GAMEPAD = saved_gp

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

    def test_coalesce_remote_events_jumps_to_latest_gamepad_state(self):
        burst = [
            {"type": "gamepad_state", "buttons": 0, "lt": 0, "rt": 255, "lx": 1000, "ly": 0, "rx": 0, "ry": 0},
            {"type": "gamepad_state", "buttons": 0, "lt": 0, "rt": 255, "lx": 5000, "ly": 0, "rx": 0, "ry": 0},
            {"type": "move", "dx": 5, "dy": -3},
            {"type": "move", "dx": 7, "dy": -2},
            {"type": "gamepad_state", "buttons": 0x1000, "lt": 0, "rt": 255, "lx": 18000, "ly": 0, "rx": 0, "ry": 0},
        ]
        out = rim.coalesce_remote_events(burst)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["type"], "gamepad_state")
        self.assertEqual(out[0]["lx"], 18000)
        self.assertEqual(out[0]["buttons"], 0x1000)
        self.assertEqual(out[1], {"type": "move", "dx": 12, "dy": -5})

    def test_ws_recv_all_pending_texts_drains_socket_burst(self):
        s_srv, s_cli = socket.socketpair()
        try:
            cli = rim._SimpleWsClient("ws://127.0.0.1:8080/test", timeout=2.0)
            cli.sock = s_cli
            f1 = rim.build_ws_frame(0x1, b'{"type":"gamepad_state","lx":100}', masked=False)
            f2 = rim.build_ws_frame(0x1, b'{"type":"gamepad_state","lx":200}', masked=False)
            f3 = rim.build_ws_frame(0x1, b'{"type":"gamepad_state","lx":300}', masked=False)
            s_srv.sendall(f1 + f2 + f3)
            batch = cli.recv_all_pending_texts()
            self.assertEqual(batch, [
                '{"type":"gamepad_state","lx":100}',
                '{"type":"gamepad_state","lx":200}',
                '{"type":"gamepad_state","lx":300}',
            ])
        finally:
            s_srv.close()
            s_cli.close()

    def test_direct_udp_hmac_replay_and_gamepad_decode(self):
        udp = rim._DirectUdpServer()

        def _sign(pkt_type: int, seq: int, body: bytes = b"") -> bytes:
            hdr_and_body = rim._UDP_MAGIC_REQ + bytes([pkt_type]) + struct.pack("<I", seq) + body
            tag = hmac.new(udp._key, hdr_and_body, hashlib.sha256).digest()[:8]
            return hdr_and_body + tag

        gp_body = struct.pack("<HBBhhhh", 0x1000, 10, 255, -14000, 0, 500, -500)
        pkt1 = _sign(rim._UDP_TYPE_GAMEPAD, 1, gp_body)
        dec1 = udp.decode_packet(pkt1)
        self.assertIsNotNone(dec1)
        self.assertEqual(dec1[0], rim._UDP_TYPE_GAMEPAD)
        self.assertEqual(dec1[1], 1)
        self.assertEqual(dec1[2]["lx"], -14000)
        self.assertEqual(dec1[2]["rt"], 255)

        # Replay same seq -> rejected
        self.assertIsNone(udp.decode_packet(pkt1))
        # Older seq -> rejected
        pkt_old = _sign(rim._UDP_TYPE_PING, 1)
        self.assertIsNone(udp.decode_packet(pkt_old))
        # Tampered HMAC -> rejected
        pkt2 = bytearray(_sign(rim._UDP_TYPE_GAMEPAD, 2, gp_body))
        pkt2[-1] ^= 0xFF
        self.assertIsNone(udp.decode_packet(bytes(pkt2)))
        # Valid release with seq 2 -> accepted
        pkt_rel = _sign(rim._UDP_TYPE_RELEASE, 2)
        dec_rel = udp.decode_packet(pkt_rel)
        self.assertEqual(dec_rel, (rim._UDP_TYPE_RELEASE, 2, {"type": "gamepad_release"}))

        # Valid move with seq 3 -> accepted
        pkt_mv = _sign(rim._UDP_TYPE_MOVE, 3, struct.pack("<hh", 18, -12))
        self.assertEqual(udp.decode_packet(pkt_mv), (rim._UDP_TYPE_MOVE, 3, {"type": "move", "dx": 18, "dy": -12}))

        # Valid laser start/move/stop with seq 4..6 -> accepted
        pkt_l1 = _sign(rim._UDP_TYPE_LASER, 4, struct.pack("<Bhh", 1, 0, 0))
        self.assertEqual(udp.decode_packet(pkt_l1), (rim._UDP_TYPE_LASER, 4, {"type": "laser", "action": "start", "dx": 0, "dy": 0}))
        pkt_l2 = _sign(rim._UDP_TYPE_LASER, 5, struct.pack("<Bhh", 2, 24, -16))
        self.assertEqual(udp.decode_packet(pkt_l2), (rim._UDP_TYPE_LASER, 5, {"type": "laser", "action": "move", "dx": 24, "dy": -16}))
        pkt_l3 = _sign(rim._UDP_TYPE_LASER, 6, struct.pack("<Bhh", 0, 0, 0))
        self.assertEqual(udp.decode_packet(pkt_l3), (rim._UDP_TYPE_LASER, 6, {"type": "laser", "action": "stop", "dx": 0, "dy": 0}))

        # Valid click down/up/right/dblclick with seq 7..9 + invalid bounds rejected
        pkt_cd = _sign(rim._UDP_TYPE_CLICK, 7, struct.pack("<BB", 0, 1))
        self.assertEqual(udp.decode_packet(pkt_cd), (rim._UDP_TYPE_CLICK, 7, {"type": "click", "button": "left", "action": "down"}))
        pkt_cu = _sign(rim._UDP_TYPE_CLICK, 8, struct.pack("<BB", 0, 2))
        self.assertEqual(udp.decode_packet(pkt_cu), (rim._UDP_TYPE_CLICK, 8, {"type": "click", "button": "left", "action": "up"}))
        pkt_cr = _sign(rim._UDP_TYPE_CLICK, 9, struct.pack("<BB", 1, 0))
        self.assertEqual(udp.decode_packet(pkt_cr), (rim._UDP_TYPE_CLICK, 9, {"type": "click", "button": "right", "action": "click"}))
        pkt_bad_clk = _sign(rim._UDP_TYPE_CLICK, 10, struct.pack("<BB", 5, 1))
        self.assertIsNone(udp.decode_packet(pkt_bad_clk))
        pkt_zm = _sign(rim._UDP_TYPE_ZOOM, 11, struct.pack("<h", 90))
        self.assertEqual(udp.decode_packet(pkt_zm), (rim._UDP_TYPE_ZOOM, 11, {"type": "zoom", "delta": 90}))
        pkt_sc = _sign(rim._UDP_TYPE_SCROLL, 12, struct.pack("<hh", -12, 48))
        self.assertEqual(udp.decode_packet(pkt_sc), (rim._UDP_TYPE_SCROLL, 12, {"type": "scroll", "dx": -12, "dy": 48}))
        pkt_kd = _sign(rim._UDP_TYPE_KEY, 13, struct.pack("<HB", 0x57, 1))
        self.assertEqual(udp.decode_packet(pkt_kd), (rim._UDP_TYPE_KEY, 13, {"type": "key_vk", "vk": 0x57, "action": "down"}))
        pkt_ku = _sign(rim._UDP_TYPE_KEY, 14, struct.pack("<HB", 0x57, 0))
        self.assertEqual(udp.decode_packet(pkt_ku), (rim._UDP_TYPE_KEY, 14, {"type": "key_vk", "vk": 0x57, "action": "up"}))
        pkt_kra = _sign(rim._UDP_TYPE_KEY, 15, struct.pack("<HB", 0, 3))
        self.assertEqual(udp.decode_packet(pkt_kra), (rim._UDP_TYPE_KEY, 15, {"type": "key_release_all"}))
        pkt_kbad = _sign(rim._UDP_TYPE_KEY, 16, struct.pack("<HB", 0xFFFF, 1))
        self.assertIsNone(udp.decode_packet(pkt_kbad))

    def test_pc_gaming_key_hold_release_and_release_all(self):
        drv = rim._Win32InputDriver()
        with mock.patch.object(drv, "_emit_vk") as m_vk:
            self.assertTrue(drv.dispatch({"type": "key", "name": "w", "action": "down"}))
            self.assertTrue(drv.dispatch({"type": "key", "name": "shift", "action": "down"}))
            self.assertIn(0x57, drv._held_keys)
            self.assertIn(0xA0, drv._held_keys)
            m_vk.assert_any_call(0x57, up=False)
            m_vk.assert_any_call(0xA0, up=False)

            self.assertTrue(drv.dispatch({"type": "key", "name": "w", "action": "up"}))
            self.assertNotIn(0x57, drv._held_keys)
            m_vk.assert_any_call(0x57, up=True)

            self.assertTrue(drv.dispatch({"type": "key_vk", "vk": 0x44, "action": "down"}))
            self.assertTrue(drv.dispatch({"type": "key_release_all"}))
            self.assertEqual(len(drv._held_keys), 0)
            m_vk.assert_any_call(0xA0, up=True)
            m_vk.assert_any_call(0x44, up=True)

            self.assertFalse(drv.dispatch({"type": "key_vk", "vk": 0xFFFF, "action": "down"}))

    def test_win32_scancode_emission_and_uipi_detection(self):
        class _FakeKI:
            def __init__(self, wVk=0, wScan=0, dwFlags=0, time=0, dwExtraInfo=0):
                self.wVk = wVk
                self.wScan = wScan
                self.dwFlags = dwFlags
                self.time = time
                self.dwExtraInfo = dwExtraInfo

        class _FakeInput:
            def __init__(self, type=0):
                self.type = type
                self.ki = None

        drv = rim._Win32InputDriver()
        drv._initialized = True
        drv._INPUT = _FakeInput
        drv._KEYBDINPUT = _FakeKI
        sent_calls = []

        def fake_send(_n, ref, _sz):
            sent_calls.append(ref._obj.ki)
            return 1

        def fake_map(vk, mode):
            if mode == drv.MAPVK_VK_TO_VSC_EX:
                return {0x57: 0x11, 0x26: 0xE048}.get(vk, 0)
            return 0

        drv._send_input = fake_send
        drv._map_vk = fake_map
        with mock.patch("remote_input_manager.ctypes.byref", side_effect=lambda obj: mock.Mock(_obj=obj)), \
             mock.patch("remote_input_manager.ctypes.sizeof", return_value=40):
            drv._emit_vk(0x57, up=False)
            drv._emit_vk(0x57, up=True)
            drv._emit_vk(0x26, up=False)
            drv._emit_vk(0xB3, up=False)

            self.assertEqual(sent_calls[0].wVk, 0)
            self.assertEqual(sent_calls[0].wScan, 0x11)
            self.assertEqual(sent_calls[0].dwFlags, drv.KEYEVENTF_SCANCODE)
            self.assertEqual(sent_calls[1].dwFlags, drv.KEYEVENTF_SCANCODE | drv.KEYEVENTF_KEYUP)
            self.assertEqual(sent_calls[2].wVk, 0)
            self.assertEqual(sent_calls[2].wScan, 0x48)
            self.assertEqual(sent_calls[2].dwFlags, drv.KEYEVENTF_SCANCODE | drv.KEYEVENTF_EXTENDEDKEY)
            self.assertEqual(sent_calls[3].wVk, 0xB3)
            self.assertEqual(sent_calls[3].wScan, 0)
            self.assertEqual(sent_calls[3].dwFlags, 0)
            self.assertFalse(drv._uipi_blocked)

            drv._send_input = lambda _n, _r, _s: 0
            drv._emit_vk(0x57, up=False)
            self.assertTrue(drv._uipi_blocked)

    def test_presentation_foreground_actions_and_laser_overlay(self):
        drv = rim._Win32InputDriver()
        with mock.patch.object(drv, "_emit_vk") as m_vk, \
             mock.patch.object(drv, "_emit_vk_combo") as m_combo:
            with mock.patch.object(drv, "_get_foreground_app_info", return_value=("powerpnt.exe", "deck.pptx - powerpoint")):
                self.assertTrue(drv.dispatch({"type": "media", "action": "present_start"}))
                m_vk.assert_any_call(0x74, up=False)
                m_vk.assert_any_call(0x74, up=True)
                self.assertTrue(drv.dispatch({"type": "media", "action": "present_current"}))
                m_combo.assert_called_with([0x10], 0x74)
            m_vk.reset_mock()
            m_combo.reset_mock()
            with mock.patch.object(drv, "_get_foreground_app_info", return_value=("chrome.exe", "my deck - google slides")):
                self.assertTrue(drv.dispatch({"type": "media", "action": "present_start"}))
                m_combo.assert_called_with([0x11], 0x74)
            self.assertTrue(drv.dispatch({"type": "media", "action": "blackout"}))
            m_vk.assert_any_call(0x42, up=False)
            self.assertTrue(drv.dispatch({"type": "key", "name": "f5"}))
            m_vk.assert_any_call(0x74, up=False)

        bmp = rim._build_laser_bgra_bitmap()
        self.assertEqual(len(bmp), rim._LASER_SIZE * rim._LASER_SIZE * 4)

        laser = rim._LaserOverlayManager()
        with mock.patch.object(laser, "_query_active_monitor_bounds", return_value=(100, 50, 1100, 850)):
            self.assertTrue(laser.handle_event({"type": "laser", "action": "start", "dx": 0, "dy": 0}))
            self.assertTrue(laser._active)
            self.assertEqual((laser._x, laser._y), (600, 450))
            self.assertTrue(laser.handle_event({"type": "laser", "action": "move", "dx": 9999, "dy": -9999}))
            self.assertEqual((laser._x, laser._y), (850, 200))
            self.assertTrue(laser.handle_event({"type": "laser", "action": "stop", "dx": 0, "dy": 0}))
            self.assertFalse(laser._active)

        # Multi-monitor crossing: starts centered on active monitor, moves seamlessly onto secondary monitor; scope_active locks back
        with mock.patch.object(laser, "_query_active_monitor_bounds", return_value=(0, 0, 1920, 1080)), \
             mock.patch.object(laser, "_query_monitor_rects", return_value=[(0, 0, 1920, 1080), (1920, 0, 3840, 1200)]):
            self.assertTrue(laser.handle_event({"type": "laser", "action": "scope_all", "dx": 0, "dy": 0}))
            self.assertTrue(laser.handle_event({"type": "laser", "action": "start", "dx": 0, "dy": 0}))
            self.assertEqual((laser._x, laser._y), (960, 540))
            for _ in range(5):
                self.assertTrue(laser.handle_event({"type": "laser", "action": "move", "dx": 250, "dy": 0}))
            # 960 + 1250 = 2210 -> cleanly inside Monitor 2
            self.assertEqual((laser._x, laser._y), (2210, 540))
            # Going above Monitor 2 top edge clamps to y=0 inside Monitor 2
            self.assertTrue(laser.handle_event({"type": "laser", "action": "move", "dx": 0, "dy": -250}))
            self.assertTrue(laser.handle_event({"type": "laser", "action": "move", "dx": 0, "dy": -250}))
            self.assertTrue(laser.handle_event({"type": "laser", "action": "move", "dx": 0, "dy": -250}))
            self.assertEqual((laser._x, laser._y), (2210, 0))
            # Locking back to active display pulls dot cleanly onto Monitor 1
            self.assertTrue(laser.handle_event({"type": "laser", "action": "scope_active", "dx": 0, "dy": 0}))
            self.assertEqual((laser._x, laser._y), (1919, 0))
            laser.stop()

        # Smart Slide Show detection prefers PowerPoint Slide Show monitor over Presenter View focus monitor
        m1 = (0, 0, 1920, 1080)
        m2 = (1920, 0, 3840, 1080)
        picked = rim._select_presentation_spawn_bounds(
            [
                ("powerpoint presenter view", "pptframeclass", m1),
                ("powerpoint slide show - [deck.pptx]", "screenclass", m2),
            ],
            [m1, m2],
            m1,
            fg_title="powerpoint presenter view",
        )
        self.assertEqual(picked, m2)
        picked_browser = rim._select_presentation_spawn_bounds(
            [
                ("presenter view - google slides", "chrome_widgetwin_1", m1),
                ("deck - google slides", "chrome_widgetwin_1", m2),
            ],
            [m1, m2],
            m1,
            fg_title="presenter view - google slides",
        )
        self.assertEqual(picked_browser, m2)

        coalesced = rim.coalesce_remote_events([
            {"type": "laser", "action": "start", "dx": 0, "dy": 0},
            {"type": "laser", "action": "move", "dx": 10, "dy": -5},
            {"type": "laser", "action": "move", "dx": 15, "dy": -8},
            {"type": "laser", "action": "stop", "dx": 0, "dy": 0},
        ])
        self.assertEqual(len(coalesced), 3)
        self.assertEqual(coalesced[1], {"type": "laser", "action": "move", "dx": 25, "dy": -13})


        coalesced = rim.coalesce_remote_events([
            {"type": "click", "button": "left", "action": "down"},
            {"type": "move", "dx": 10, "dy": 5},
            {"type": "move", "dx": 8, "dy": -2},
            {"type": "click", "button": "left", "action": "up"},
        ])
        self.assertEqual(coalesced, [
            {"type": "click", "button": "left", "action": "down"},
            {"type": "move", "dx": 18, "dy": 3},
            {"type": "click", "button": "left", "action": "up"},
        ])


if __name__ == "__main__":
    unittest.main()
