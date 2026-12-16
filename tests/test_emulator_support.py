import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import cv2
import numpy as np
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

from app.services.adb import (
    AdbDevice,
    AdbService,
    adb_server_port_for_preset,
    build_pinch_shell_script,
    decode_screencap_bytes,
    find_adb_executable,
    parse_adb_devices,
    parse_getevent_touch_device,
    parse_wm_size,
)
from app.services.game_launcher import launch_clash_of_clans
from app.services.input import InputService
from app.services.window import TOP_LEVEL_SURFACE_TOKEN, WindowCandidate, WindowService
from app.utils.window_settings_store import (
    BACKEND_ADB,
    BACKEND_CUSTOM_WINDOW,
    BACKEND_GPG,
    WindowSelection,
    clear_window_selection,
    load_window_selection,
    save_window_selection,
)


class WindowSelectionStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._app_dir = Path(self._tmp.name)
        self._patch = patch('app.utils.window_settings_store.get_user_app_data_dir', return_value=self._app_dir)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_defaults_to_google_play_games(self):
        sel = load_window_selection()
        self.assertEqual(sel.normalized_backend(), BACKEND_GPG)
        self.assertFalse(sel.is_set())

    def test_legacy_window_json_defaults_to_google_play_games(self):
        (self._app_dir / 'window.json').write_text(
            '{"title": "Clash of Clans", "top_class": "HwndWrapper", "child_class": "CROSVM_1"}',
            encoding='utf-8',
        )
        sel = load_window_selection()
        self.assertEqual(sel.normalized_backend(), BACKEND_GPG)
        self.assertTrue(sel.is_set())
        self.assertEqual(sel.child_class, 'CROSVM_1')

    def test_adb_and_custom_window_round_trip(self):
        adb_sel = WindowSelection(
            backend=BACKEND_ADB,
            adb_path=r'C:\platform-tools\adb.exe',
            adb_serial='127.0.0.1:5555',
            adb_endpoint='127.0.0.1:5555',
            emulator_preset='bluestacks',
        )
        save_window_selection(adb_sel)
        self.assertEqual(load_window_selection(), adb_sel)
        self.assertTrue(load_window_selection().is_set())

        win_sel = WindowSelection(
            backend=BACKEND_CUSTOM_WINDOW,
            title='BlueStacks App Player',
            top_class='Qt5154QWindowIcon',
            child_class='BlueStacksApp',
        )
        save_window_selection(win_sel)
        self.assertEqual(load_window_selection(), win_sel)
        self.assertTrue(load_window_selection().is_set())

        clear_window_selection()
        reverted = load_window_selection()
        self.assertEqual(reverted.normalized_backend(), BACKEND_GPG)
        self.assertFalse(reverted.is_set())

    def test_apkstart_window_selection_round_trip(self):
        apk_sel = WindowSelection(
            backend=BACKEND_ADB,
            adb_serial='emulator-5554',
            adb_endpoint='',
            emulator_preset='apkstart',
            adb_server_port=5044,
        )
        save_window_selection(apk_sel)
        loaded = load_window_selection()
        self.assertEqual(loaded, apk_sel)
        self.assertTrue(loaded.is_set())


class AdbServiceTests(unittest.TestCase):
    def test_parse_adb_devices_and_wm_size(self):
        out = (
            'List of devices attached\n'
            '127.0.0.1:5555         device product:a12q model:SM_S918B device:b0q transport_id:1\n'
            'emulator-5554          offline transport_id:2\n'
        )
        devs = parse_adb_devices(out)
        self.assertEqual(len(devs), 2)
        self.assertTrue(devs[0].is_online)
        self.assertEqual(devs[0].serial, '127.0.0.1:5555')
        self.assertEqual(devs[0].model, 'SM_S918B')
        self.assertFalse(devs[1].is_online)

        self.assertEqual(parse_wm_size('Physical size: 1080x1920\nOverride size: 1920x1080\n'), (1920, 1080))
        self.assertEqual(parse_wm_size('Physical size: 2560x1440\n'), (2560, 1440))

    def test_decode_screencap_raw_12_and_16_and_png(self):
        # 4x2 solid red RGBA (R=255, G=0, B=0, A=255) -> BGR (0, 0, 255)
        w, h = 4, 2
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[:, :] = (255, 0, 0, 255)
        raw12 = struct.pack('<III', w, h, 1) + rgba.tobytes()
        frame12 = decode_screencap_bytes(raw12)
        self.assertIsNotNone(frame12)
        self.assertEqual(frame12.shape, (h, w, 3))
        self.assertEqual(tuple(frame12[0, 0]), (0, 0, 255))

        raw16 = struct.pack('<IIII', w, h, 1, 0) + rgba.tobytes()
        frame16 = decode_screencap_bytes(raw16)
        self.assertIsNotNone(frame16)
        self.assertEqual(frame16.shape, (h, w, 3))

        ok, png_buf = cv2.imencode('.png', frame12)
        self.assertTrue(ok)
        frame_png = decode_screencap_bytes(png_buf.tobytes())
        self.assertIsNotNone(frame_png)
        self.assertEqual(frame_png.shape, (h, w, 3))
        self.assertIsNone(decode_screencap_bytes(b'not-an-image'))

    def test_parse_getevent_and_build_pinch_script(self):
        getevent_out = '''
add device 1: /dev/input/event3
  name:     "BlueStacks Virtual Touch"
  events:
    ABS (0003): 002f  : value 0, min 0, max 9, fuzz 0, flat 0, resolution 0
                0035  : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                0036  : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
'''
        touch = parse_getevent_touch_device(getevent_out)
        self.assertIsNotNone(touch)
        self.assertEqual(touch.device_path, '/dev/input/event3')
        self.assertTrue(touch.type_b)
        self.assertEqual((touch.x_max, touch.y_max), (32767, 32767))

        script = build_pinch_shell_script(touch, 960, 540, 1920, 1080, upward=False, steps=4)
        self.assertIn('sendevent /dev/input/event3', script)
        self.assertIn('3 47 0', script)
        self.assertIn('3 47 1', script)
        self.assertIn('3 57 -1', script)

    def test_apkstart_preset_sets_adb_server_port_and_prefers_apkstart_adb(self):
        self.assertEqual(adb_server_port_for_preset('apkstart'), 5044)
        self.assertEqual(adb_server_port_for_preset('bluestacks'), 0)

        with tempfile.TemporaryDirectory() as tmp:
            roaming = Path(tmp) / 'roaming'
            custom_data = Path(tmp) / 'custom_apkstart'
            (roaming / 'apkstart').mkdir(parents=True)
            (custom_data / 'runtime' / 'platform-tools').mkdir(parents=True)
            adb_exe = custom_data / 'runtime' / 'platform-tools' / 'adb.exe'
            adb_exe.write_bytes(b'')
            (roaming / 'apkstart' / 'settings.json').write_text(
                f'{{"dataDir": "{str(custom_data).replace(os.sep, os.sep + os.sep)}"}}',
                encoding='utf-8',
            )
            with patch.dict(os.environ, {'APPDATA': str(roaming), 'LOCALAPPDATA': '', 'USERPROFILE': ''}, clear=False):
                with patch('app.services.adb.shutil.which', return_value=r'C:\other\adb.exe'):
                    self.assertEqual(find_adb_executable('', preset_key='apkstart'), str(adb_exe))

        adb = AdbService(server_port=5044, preset_key='apkstart')
        with patch.object(adb, 'executable', return_value=r'C:\apkstart\adb.exe'):
            with patch('app.services.adb.subprocess.run') as mock_run:
                mock_run.return_value = Mock(returncode=0, stdout=b'List of devices attached\nemulator-5554\tdevice\n', stderr=b'')
                devs, err = adb.list_devices()
                self.assertIsNone(err)
                self.assertEqual([d.serial for d in devs], ['emulator-5554'])
                _, kw = mock_run.call_args
                self.assertEqual(kw['env']['ANDROID_ADB_SERVER_PORT'], '5044')


class BackendRoutingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._app_dir = Path(self._tmp.name)
        self._patch = patch('app.utils.window_settings_store.get_user_app_data_dir', return_value=self._app_dir)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_window_service_adb_mode_and_input_routing(self):
        save_window_selection(
            WindowSelection(backend=BACKEND_ADB, adb_serial='127.0.0.1:5555', adb_endpoint='127.0.0.1:5555')
        )
        fake_frame = np.full((1080, 1920, 3), 128, dtype=np.uint8)
        with patch('app.services.window.AdbService') as MockAdbCls:
            adb_inst = MockAdbCls.return_value
            adb_inst.ensure_device_online.return_value = '127.0.0.1:5555'
            adb_inst.get_screen_size.return_value = (1920, 1080)
            adb_inst.screenshot.return_value = fake_frame

            ws = WindowService()
            self.assertTrue(ws.is_adb)
            # __init__ does not connect synchronously for ADB
            adb_inst.ensure_device_online.assert_not_called()

            self.assertTrue(ws.find_window())
            self.assertEqual(ws.adb_serial, '127.0.0.1:5555')
            self.assertEqual(ws.get_outer_pixel_size(), (1920, 1080))
            got = ws.screenshot()
            self.assertIsNotNone(got)
            self.assertFalse(ws.is_blank_frame(got))

            inp = InputService(ws)
            # Make sure isinstance check in _adb_service uses ws._adb mock directly via patching fallback or checking calls
            ws._adb = adb_inst
            inp._adb_service = lambda: adb_inst

            inp.click_at(500, 300)
            adb_inst.tap.assert_called_with('127.0.0.1:5555', 500, 300, configured_path='')

            # Hover move and stray mouse_up without mouse_down are no-ops on ADB
            inp.move(100, 100)
            inp.mouse_up(0, 0)
            self.assertEqual(adb_inst.tap.call_count, 1)

            # Drag sequence routes through swipe
            inp.mouse_down(100, 200)
            inp.human_move(100, 200, 400, 600, duration=0.3)
            inp.mouse_up(400, 600)
            adb_inst.swipe.assert_called_once_with(
                '127.0.0.1:5555', 100, 200, 400, 600, duration_ms=300, configured_path=''
            )

            # Semantic scroll routing: list vs zoom
            inp.scroll(1200, 600, 2, upward=False, kind='list')
            adb_inst.scroll_list.assert_called_once()
            inp.scroll(960, 540, 5, upward=False, kind='zoom')
            adb_inst.pinch_zoom.assert_called_once()

    def test_input_service_with_mock_window_does_not_enter_adb_mode(self):
        mock_ws = Mock()
        mock_ws.hwnd = 0
        mock_ws.user32 = Mock()
        inp = InputService(mock_ws)
        self.assertFalse(inp._is_adb_mode())

    def test_custom_window_resolution_supports_child_and_top_level(self):
        save_window_selection(
            WindowSelection(
                backend=BACKEND_CUSTOM_WINDOW,
                title='LDPlayer',
                top_class='LDPlayerMainFrame',
                child_class='RenderWindow',
            )
        )
        cand = WindowCandidate(
            top_hwnd=101,
            title='LDPlayer',
            top_class='LDPlayerMainFrame',
            custom_surface_hwnd=202,
            custom_surface_class='RenderWindow',
        )
        ws = WindowService.__new__(WindowService)
        ws.user32 = Mock()
        ws.enumerate_windows = Mock(return_value=[cand])
        ws._find_descendant = Mock(return_value=(202, 'RenderWindow'))
        ws._client_differs_from_window = Mock(return_value=True)

        hwnd, client_only = ws._resolve_custom_hwnd(load_window_selection())
        self.assertEqual((hwnd, client_only), (202, False))

        # Top-level client mode
        sel_top = WindowSelection(
            backend=BACKEND_CUSTOM_WINDOW,
            title='LDPlayer',
            top_class='LDPlayerMainFrame',
            child_class=TOP_LEVEL_SURFACE_TOKEN,
        )
        hwnd_top, client_top = ws._resolve_custom_hwnd(sel_top)
        self.assertEqual((hwnd_top, client_top), (101, True))

    def test_game_launcher_routes_adb_and_custom_window(self):
        save_window_selection(WindowSelection(backend=BACKEND_ADB, adb_serial='127.0.0.1:5555'))
        with patch('app.services.game_launcher.AdbService') as MockAdb:
            MockAdb.return_value.ensure_device_online.return_value = '127.0.0.1:5555'
            MockAdb.return_value.launch_clash.return_value = (True, 'Launched on ADB')
            ok, msg = launch_clash_of_clans()
            self.assertTrue(ok)
            self.assertIn('ADB', msg)

        save_window_selection(WindowSelection(backend=BACKEND_CUSTOM_WINDOW, title='BlueStacks'))
        ok, msg = launch_clash_of_clans()
        self.assertFalse(ok)
        self.assertIn('Custom Window', msg)

    def test_apkstart_routing_for_window_input_and_launcher(self):
        save_window_selection(
            WindowSelection(
                backend=BACKEND_ADB,
                adb_serial='emulator-5554',
                emulator_preset='apkstart',
                adb_server_port=5044,
            )
        )
        with patch('app.services.window.AdbService') as MockAdbCls:
            adb_inst = MockAdbCls.return_value
            adb_inst.ensure_device_online.return_value = 'emulator-5554'
            adb_inst.get_screen_size.return_value = (1280, 720)
            ws = WindowService()
            self.assertTrue(ws.find_window())
            self.assertEqual(ws.adb_server_port, 5044)
            self.assertEqual(adb_inst.server_port, 5044)
            self.assertEqual(adb_inst.preset_key, 'apkstart')

            inp = InputService(ws)
            ws._adb = adb_inst
            inp._adb_service = lambda: adb_inst
            inp.click_at(640, 360)
            adb_inst.tap.assert_called_with('emulator-5554', 640, 360, configured_path='', server_port=5044)

        with patch('app.services.game_launcher.AdbService') as MockLauncherAdb:
            MockLauncherAdb.return_value.ensure_device_online.return_value = 'emulator-5554'
            MockLauncherAdb.return_value.launch_clash.return_value = (True, 'Launched')
            ok, _ = launch_clash_of_clans()
            self.assertTrue(ok)
            MockLauncherAdb.assert_called_with(server_port=5044, preset_key='apkstart')


class SettingsEmulatorUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._qapp = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._app_dir = Path(self._tmp.name)
        self._qsettings_scope = f'RaidR_EmuTest_{os.getpid()}'
        self._real_qsettings = QSettings

        def test_qsettings(*args, **kwargs):
            if len(args) >= 2 and args[0] == 'RaidR':
                return self._real_qsettings(self._qsettings_scope, args[1])
            return self._real_qsettings(*args, **kwargs)

        self._patches = [
            patch('app.utils.player_list_store.get_user_app_data_dir', return_value=self._app_dir),
            patch('app.utils.profile_settings_store.get_user_app_data_dir', return_value=self._app_dir),
            patch('app.utils.window_settings_store.get_user_app_data_dir', return_value=self._app_dir),
            patch('app.utils.custom_strategy_store.get_user_app_data_dir', return_value=self._app_dir),
            patch('app.ui.qt.pages.settings.QSettings', side_effect=test_qsettings),
            patch('app.ui.qt.pages.settings.WindowService.enumerate_windows', return_value=[]),
            patch('app.ui.qt.pages.settings.AdbService.list_devices', return_value=([], None)),
            patch('app.ui.qt.pages.settings.find_adb_executable', return_value='C:\\adb\\adb.exe'),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        s = self._real_qsettings(self._qsettings_scope, 'UI')
        s.clear()
        s.sync()
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_settings_defaults_to_gpg_and_persists_adb_and_reset(self):
        from app.ui.qt.pages.settings import SettingsPage

        page1 = SettingsPage()
        self.assertEqual(page1._current_backend(), BACKEND_GPG)
        popup = page1._backend_combo.view().window()
        self.assertTrue(popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertFalse(page1._adb_panel.isVisibleTo(page1))
        self.assertTrue(page1._win32_panel.isVisibleTo(page1))
        self.assertFalse(page1._custom_surface_row.isVisibleTo(page1))
        self.assertTrue(page1._display_aspect_panel.isVisibleTo(page1))

        # Switching to ADB shows ADB controls without overwriting GPG until user saves/connects
        adb_idx = page1._backend_combo.findData(BACKEND_ADB)
        page1._backend_combo.setCurrentIndex(adb_idx)
        self.assertEqual(load_window_selection().normalized_backend(), BACKEND_GPG)
        self.assertTrue(page1._adb_panel.isVisibleTo(page1))
        self.assertFalse(page1._win32_panel.isVisibleTo(page1))

        # Save an ADB emulator config
        page1._adb_preset_combo.setCurrentIndex(page1._adb_preset_combo.findData('nox'))
        self.assertEqual(page1._adb_endpoint_edit.text(), '127.0.0.1:62001')
        page1._populate_adb_devices([AdbDevice(serial='127.0.0.1:62001', state='device', model='Nox')])
        page1._on_adb_use()

        saved = load_window_selection()
        self.assertEqual(saved.normalized_backend(), BACKEND_ADB)
        self.assertEqual(saved.adb_serial, '127.0.0.1:62001')
        self.assertEqual(saved.emulator_preset, 'nox')

        # Relaunch restores ADB mode
        page2 = SettingsPage()
        self.assertEqual(page2._current_backend(), BACKEND_ADB)
        self.assertEqual(page2._adb_endpoint_edit.text(), '127.0.0.1:62001')

        # Reset back to Google Play Games default
        page2._on_auto_detect()
        self.assertEqual(page2._current_backend(), BACKEND_GPG)
        self.assertEqual(load_window_selection().normalized_backend(), BACKEND_GPG)
        self.assertFalse(load_window_selection().is_set())

    def test_settings_apkstart_preset_sets_port_5044_and_persists(self):
        from app.ui.qt.pages.settings import SettingsPage

        page = SettingsPage()
        page._backend_combo.setCurrentIndex(page._backend_combo.findData(BACKEND_ADB))
        page._adb_preset_combo.setCurrentIndex(page._adb_preset_combo.findData('apkstart'))

        self.assertEqual(page._adb_port_edit.text(), '5044')
        self.assertEqual(page._adb_endpoint_edit.text(), '')
        page._populate_adb_devices([AdbDevice(serial='emulator-5554', state='device', model='sdk_gphone64_x86_64')])
        page._on_adb_use()

        saved = load_window_selection()
        self.assertEqual(saved.normalized_backend(), BACKEND_ADB)
        self.assertEqual(saved.emulator_preset, 'apkstart')
        self.assertEqual(saved.adb_server_port, 5044)
        self.assertEqual(saved.adb_serial, 'emulator-5554')
        self.assertEqual(saved.adb_endpoint, '')

        reloaded = SettingsPage()
        self.assertEqual(reloaded._current_adb_preset(), 'apkstart')
        self.assertEqual(reloaded._adb_port_edit.text(), '5044')
        self.assertEqual(reloaded._adb_endpoint_edit.text(), '')

    def test_custom_window_selection_round_trip(self):
        from app.services.window import DescendantInfo
        from app.ui.qt.pages.settings import SettingsPage

        cand = WindowCandidate(
            top_hwnd=555,
            title='BlueStacks App Player',
            top_class='Qt5154QWindowIcon',
            custom_surface_hwnd=666,
            custom_surface_class='BlueStacksApp',
        )
        desc = [
            DescendantInfo(
                hwnd=666,
                cls='BlueStacksApp',
                title='',
                width=1920,
                height=1080,
                depth=1,
                is_surface=False,
                is_emulator_surface=True,
            )
        ]
        with patch('app.ui.qt.pages.settings.WindowService.enumerate_windows', return_value=[cand]):
            with patch('app.ui.qt.pages.settings.WindowService.enumerate_descendants', return_value=desc):
                page = SettingsPage()
                custom_idx = page._backend_combo.findData(BACKEND_CUSTOM_WINDOW)
                page._backend_combo.setCurrentIndex(custom_idx)
                page._window_list.setCurrentRow(0)

                # Default auto surface saves '' and resolves custom_surface_hwnd at runtime
                page._on_use_window()
                saved_auto = load_window_selection()
                self.assertEqual(saved_auto.normalized_backend(), BACKEND_CUSTOM_WINDOW)
                self.assertEqual(saved_auto.title, 'BlueStacks App Player')
                self.assertEqual(saved_auto.top_class, 'Qt5154QWindowIcon')
                self.assertEqual(saved_auto.child_class, '')

                # Picking an explicit child surface persists that exact child_class
                explicit_idx = page._custom_surface_combo.findData('BlueStacksApp')
                self.assertGreaterEqual(explicit_idx, 0)
                page._custom_surface_combo.setCurrentIndex(explicit_idx)
                page._on_use_window()
                saved = load_window_selection()
                self.assertEqual(saved.child_class, 'BlueStacksApp')

    def test_main_window_engine_label_updates_on_backend_change(self):
        from app.ui.qt.main_window import MainWindow

        with patch('app.ui.qt.main_window.QSettings', side_effect=lambda *a, **kw: self._real_qsettings(self._qsettings_scope, a[1]) if len(a) >= 2 and a[0] == 'RaidR' else self._real_qsettings(*a, **kw)):
            with patch('app.ui.qt.main_window.UpdateCheckerThread'):
                with patch('app.ui.qt.main_window.QTimer.singleShot'):
                    with patch('app.ui.qt.pages.run.QSettings', side_effect=lambda *a, **kw: self._real_qsettings(self._qsettings_scope, a[1]) if len(a) >= 2 and a[0] == 'RaidR' else self._real_qsettings(*a, **kw)):
                        win = MainWindow()
                        try:
                            self.assertEqual(win._engine_lbl.text(), 'Google Play Games (PC)')
                            save_window_selection(WindowSelection(backend=BACKEND_ADB, adb_serial='127.0.0.1:5555'))
                            win._settings_page.windowSettingsChanged.emit()
                            self.assertEqual(win._engine_lbl.text(), 'ADB: 127.0.0.1:5555')

                            save_window_selection(WindowSelection(backend=BACKEND_CUSTOM_WINDOW, title='LDPlayer'))
                            win._settings_page.windowSettingsChanged.emit()
                            self.assertEqual(win._engine_lbl.text(), 'Window: LDPlayer')

                            clear_window_selection()
                            win._settings_page.windowSettingsChanged.emit()
                            self.assertEqual(win._engine_lbl.text(), 'Google Play Games (PC)')
                        finally:
                            win.close()


if __name__ == '__main__':
    unittest.main()
