import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from app.services.adb import AdbService
from app.services.input import InputService
from app.services.vision import VisionService
from app.utils.common import get_resource_path, get_template_path
from app.utils.custom_strategy_store import (
    COMMUNITY_PRESET_STRATEGIES,
    STRATEGY_SHARE_PREFIX,
    add_preset_strategy,
    decode_strategy_code,
    encode_strategy_code,
    get_default_hero_abilities,
    import_strategy_from_code,
    load_strategies,
)


class StrategyShareTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._app_dir = Path(self._tmp.name)
        self._patch = patch('app.utils.custom_strategy_store.get_user_app_data_dir', return_value=self._app_dir)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_round_trip_with_embedded_icon_and_custom_deployments(self):
        crop_path = self._app_dir / 'sample_troop.png'
        crop_img = np.zeros((48, 48, 3), dtype=np.uint8)
        crop_img[:, :, 1] = 220
        crop_img[10:38, 10:38, 2] = 180
        self.assertTrue(cv2.imwrite(str(crop_path), crop_img))

        strat = {
            'id': 'strat_orig',
            'name': 'Clan War Funnels',
            'deploy_heroes': True,
            'deploy_spells': False,
            'hero_abilities': {
                **get_default_hero_abilities(),
                'queen': {'mode': 'custom', 'seconds': 22},
                'warden': {'mode': 'never', 'seconds': 15},
            },
            'troops': [
                {
                    'name': 'Sneaky Funnel',
                    'template': 'sneaky.png',
                    'is_custom_image': False,
                    'deploy_style': 'four_edge_spam',
                    'count': 24,
                    'delay': 0.12,
                },
                {
                    'name': 'Custom Pekka',
                    'template': str(crop_path),
                    'is_custom_image': True,
                    'deploy_style': 'custom_deployment',
                    'count': 6,
                    'delay': 0.25,
                },
            ],
            'custom_deployments': [
                {
                    'name': 'Top Left Wedge',
                    'points': [{'x': 640, 'y': 240, 'nx': 0.5, 'ny': 0.33, 'source': 'click'}],
                    'lines': [{
                        'start': {'x': 200, 'y': 300, 'nx': 0.156, 'ny': 0.414},
                        'end': {'x': 640, 'y': 140, 'nx': 0.5, 'ny': 0.193},
                        'count': 8,
                        'min_spacing': 40.0,
                        'sampled_points': [],
                    }],
                    'points_per_line': 8,
                    'min_spacing': 40.0,
                    'delay_mode': 'custom',
                    'custom_delay': 0.18,
                    'order_mode': 'sequential',
                    'ref_width': 1280,
                    'ref_height': 720,
                }
            ],
        }

        code = encode_strategy_code(strat)
        self.assertTrue(code.startswith(STRATEGY_SHARE_PREFIX))
        # Ensure local filesystem path is stripped from exported code
        self.assertNotIn(str(self._app_dir), code)

        # Discord code-block wrapping is handled cleanly
        wrapped_code = f"```\n{code}\n```"
        imported, warnings = import_strategy_from_code(wrapped_code)
        self.assertEqual(warnings, [])
        self.assertEqual(imported['name'], 'Clan War Funnels')
        self.assertFalse(imported['deploy_spells'])
        self.assertEqual(imported['hero_abilities']['queen'], {'mode': 'custom', 'seconds': 22})
        self.assertEqual(imported['hero_abilities']['warden']['mode'], 'never')
        self.assertEqual(len(imported['custom_deployments']), 1)
        self.assertEqual(imported['custom_deployments'][0]['order_mode'], 'sequential')

        # Embedded crop was materialized into a fresh custom_troops file on import
        custom_troop = imported['troops'][1]
        self.assertTrue(custom_troop['is_custom_image'])
        self.assertNotEqual(custom_troop['template'], str(crop_path))
        self.assertTrue(Path(custom_troop['template']).is_file())
        reloaded_crop = cv2.imread(custom_troop['template'])
        self.assertIsNotNone(reloaded_crop)
        self.assertEqual(reloaded_crop.shape[:2], (48, 48))

        # Re-importing deduplicates names cleanly instead of clobbering
        imported2, _ = import_strategy_from_code(code)
        self.assertEqual(imported2['name'], 'Clan War Funnels (2)')
        names = [s['name'] for s in load_strategies()]
        self.assertIn('Clan War Funnels', names)
        self.assertIn('Clan War Funnels (2)', names)

    def test_decode_rejects_invalid_codes(self):
        for bad in ('', 'NOTRAIDR:abc', f'{STRATEGY_SHARE_PREFIX}!!!invalid!!!', '{"name": "NoTroops"}'):
            with self.assertRaises(ValueError):
                decode_strategy_code(bad, materialize_icons=False)

    def test_community_presets_use_existing_templates_and_persist(self):
        self.assertGreaterEqual(len(COMMUNITY_PRESET_STRATEGIES), 4)
        for preset in COMMUNITY_PRESET_STRATEGIES:
            for troop in preset['troops']:
                tpl = troop['template']
                self.assertTrue(get_resource_path(f'templates/16_9/{tpl}').is_file(), f'Missing 16_9 {tpl}')
                self.assertTrue(get_resource_path(f'templates/16_10/{tpl}').is_file(), f'Missing 16_10 {tpl}')

        added = add_preset_strategy(COMMUNITY_PRESET_STRATEGIES[0])
        self.assertEqual(added['name'], COMMUNITY_PRESET_STRATEGIES[0]['name'])
        self.assertFalse(added.get('builtin', True))


class GameOverlayPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._qapp = QApplication.instance() or QApplication(sys.argv[:1])

    def test_vision_radar_ui_and_module_removed(self):
        from app.ui.qt.main_window import MainWindow

        self.assertFalse(Path('app/services/vision_radar.py').exists())
        self.assertFalse(Path('app/ui/qt/vision_radar_widget.py').exists())

        win = MainWindow()
        try:
            self.assertFalse(hasattr(win._run_page, '_radar_card'))
            self.assertFalse(hasattr(win._settings_page, '_radar_toggle'))
            self.assertFalse(hasattr(win._settings_page, 'radarVisibilityChanged'))
        finally:
            win.close()

    def test_live_tracker_game_overlay_preview_and_appearance_sync(self):
        from app.ui.qt.main_window import MainWindow, PAGE_KEYS
        from app.ui.qt.touch_overlay import TouchOverlay

        ws = MagicMock()
        ws.is_adb = False
        ws.hwnd = 0
        ws._capture_client_only = False
        overlay = TouchOverlay(ws)
        overlay.resize(1280, 720)
        overlay._last_phys_size = (1280, 720)
        overlay._active = True

        # Trackers remain disabled and safe no-ops
        overlay.set_show_trackers(True)
        overlay.set_preview_active(True)
        self.assertFalse(overlay._show_trackers)
        self.assertFalse(overlay._preview_active)
        overlay.stop()

        # MainWindow keeps preview off and syncs overlay cleanly
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch('app.utils.profile_settings_store.get_user_app_data_dir', return_value=Path(tmpdir)), \
             patch('app.utils.player_list_store.get_user_app_data_dir', return_value=Path(tmpdir)):
            win = MainWindow()
            try:
                win.navigate_to('settings')
                self.assertFalse(win._overlay._preview_active)
                self.assertFalse(win._overlay._show_trackers)
            finally:
                win.close()

    def test_strategy_editor_applies_imported_strategy_and_produces_share_code(self):
        from app.ui.qt.strategy_editor import StrategyEditorDialog

        preset = COMMUNITY_PRESET_STRATEGIES[2]
        code = encode_strategy_code(preset)
        decoded, _ = decode_strategy_code(code, materialize_icons=False)

        dlg = StrategyEditorDialog()
        dlg._apply_imported_strategy(decoded)
        collected = dlg._collect_form_data()
        self.assertIsNotNone(collected)
        self.assertEqual(collected['name'], preset['name'])
        self.assertEqual(len(collected['troops']), len(preset['troops']))
        self.assertEqual(collected['hero_abilities']['king'], preset['hero_abilities']['king'])
        re_encoded = encode_strategy_code(collected)
        self.assertTrue(re_encoded.startswith(STRATEGY_SHARE_PREFIX))
        dlg.close()

    def test_input_service_touch_callback_and_share_dialogs(self):
        from app.ui.qt.strategy_share_dialog import ImportStrategyDialog, ShareStrategyDialog

        ws = MagicMock()
        ws.is_adb = True
        ws.adb_serial = '127.0.0.1:5555'
        ws.adb_path = ''
        ws.is_connected.return_value = True
        ws.get_outer_pixel_size.return_value = (1280, 720)
        ws._adb = MagicMock(spec=AdbService)

        touches = []
        inp = InputService(ws)
        inp.on_touch = lambda x, y: touches.append((x, y))
        inp.click_at(320, 440, rand=False)
        self.assertEqual(touches, [(320, 440)])

        code = encode_strategy_code(COMMUNITY_PRESET_STRATEGIES[0])
        share_dlg = ShareStrategyDialog(COMMUNITY_PRESET_STRATEGIES[0])
        self.assertEqual(share_dlg._code_box.toPlainText(), code)
        share_dlg.close()

        import_dlg = ImportStrategyDialog(save_to_store=False)
        import_dlg._paste_box.setPlainText(code)
        self.assertTrue(import_dlg._preview_valid)
        self.assertTrue(import_dlg._btn_import.isEnabled())
        import_dlg.close()

    def test_minimize_on_run_compact_window_and_loot_totals(self):
        from PySide6.QtWidgets import QPushButton
        from app.core.bot import Bot
        from app.ui.qt.main_window import MainWindow

        # Bot found-loot accumulation & reset semantics
        bot = Bot.__new__(Bot)
        bot._found_loot_callback = None
        received_found = []
        bot._found_loot_callback = lambda g, e, d: received_found.append((g, e, d))
        bot._loot_totals = (0, 0, 0)
        bot._found_loot_totals = (0, 0, 0)
        bot._record_found_loot(850000, 920000, 6500)
        bot._record_found_loot(1150000, 1080000, 8500)
        # Absurd single-read OCR spike is zeroed rather than polluting totals
        bot._record_found_loot(99999999, 100000, 2000)
        self.assertEqual(bot._found_loot_totals, (2000000, 2100000, 17000))
        self.assertEqual(received_found[-1], (2000000, 2100000, 17000))
        bot._reset_loot_session()
        self.assertEqual(bot._found_loot_totals, (0, 0, 0))

        with tempfile.TemporaryDirectory() as tmpdir, \
             patch('app.utils.profile_settings_store.get_user_app_data_dir', return_value=Path(tmpdir)), \
             patch('app.utils.player_list_store.get_user_app_data_dir', return_value=Path(tmpdir)):
            win = MainWindow()
            try:
                win.show()
                compact = win._compact_window

                # Strictly only Found Loot, Collected Loot, and Stop bot inside compact window
                buttons = compact.findChildren(QPushButton)
                self.assertEqual([b.text() for b in buttons], ['Stop bot'])
                self.assertEqual(compact._found_title.text(), 'FOUND LOOT')
                self.assertEqual(compact._collected_title.text(), 'COLLECTED LOOT')

                win._settings_page._minimize_on_run_toggle.setChecked(True)
                self.assertFalse(compact.isVisible())

                with patch.object(win._controller, 'is_running', return_value=True), \
                     patch.object(win._controller, 'stop') as mock_stop:
                    win._on_bot_started_status()
                    self.assertTrue(compact.isVisible())
                    self.assertFalse(win.isVisible())

                    win._controller.foundLootChanged.emit(1200000, 1450000, 9500)
                    win._controller.lootChanged.emit(950000, 1100000, 7200, 42.0)
                    self.assertEqual(compact._found_val.text(), '1.2M / 1.4M / 9500')
                    self.assertEqual(compact._collected_val.text(), '950k / 1.1M / 7200')

                    compact._btn_stop.click()
                    mock_stop.assert_called_once()

                with patch.object(win._controller, 'is_running', return_value=False):
                    win._on_bot_finished(None)
                    self.assertFalse(compact.isVisible())
                    self.assertTrue(win.isVisible())
            finally:
                win.close()

    def test_attack_tracer_writes_frames_events_and_disarms_after_one_raid(self):
        import json
        from app.core.bot import Bot
        from app.services.attack_tracer import AttackTracer
        from app.utils.profile_settings_store import (
            ProfileSettings,
            load_profile_settings,
            save_profile_settings,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            trace_dir = Path(tmpdir) / 'trace_run'
            tracer = AttackTracer()
            frame = np.full((1080, 1920, 3), 40, dtype=np.uint8)
            cv2.rectangle(frame, (200, 180), (420, 320), (80, 180, 220), -1)

            with patch('app.services.attack_tracer.get_trace_output_dir', return_value=trace_dir):
                started_dir = tracer.start(label='home_village_attack')
                self.assertEqual(started_dir, trace_dir)
                self.assertTrue(tracer.active)

                tracer.set_phase('home_deploy', note='method=1')
                tracer.record_match('attack.png', 200, 180, 220, 140, 0.96, (1080, 1920))
                tracer.record_action('click', 310, 250)
                tracer.record_trackers([(500, 420, 12.0, -8.0, 1, 'Troop')], (1920, 1080))
                tracer.record_frame(frame, source='unit_test', force=True)
                tracer.record_event('raid_loot_accepted', gold=1200000, elixir=1100000, de=8500)
                stopped_dir = tracer.stop(wait=True)

            self.assertEqual(stopped_dir, trace_dir)
            self.assertFalse(tracer.active)

            events_file = trace_dir / 'events.jsonl'
            self.assertTrue(events_file.is_file())
            events = [json.loads(line) for line in events_file.read_text(encoding='utf-8').splitlines() if line.strip()]
            kinds = [ev.get('kind') for ev in events]
            for expected in ('trace_started', 'phase', 'match', 'click', 'frame', 'raid_loot_accepted', 'trace_stopped'):
                self.assertIn(expected, kinds)

            frame_events = [ev for ev in events if ev.get('kind') == 'frame']
            self.assertGreaterEqual(len(frame_events), 1)
            jpg_path = trace_dir / 'frames' / frame_events[0]['file']
            self.assertTrue(jpg_path.is_file())
            img = cv2.imread(str(jpg_path))
            self.assertIsNotNone(img)
            self.assertLessEqual(img.shape[1], 960)

            app_dir = Path(tmpdir) / 'appdata'
            app_dir.mkdir(parents=True, exist_ok=True)
            with patch('app.utils.profile_settings_store.get_user_app_data_dir', return_value=app_dir):
                save_profile_settings(ProfileSettings(trace_next_attack=True))
                self.assertTrue(load_profile_settings().trace_next_attack)

                import threading
                bot = Bot()
                disarm_calls = []
                bot.stop_event = threading.Event()
                bot._trace_next_attack = True
                bot._trace_finished_callback = lambda: disarm_calls.append(True)
                bot._trace_started_for_session = False

                raid_tracer_states = []

                def fake_find_match_and_attack(_method_id, _ranked):
                    raid_tracer_states.append(tracer.active)
                    if len(raid_tracer_states) >= 2:
                        bot.stop_event.set()
                        raise InterruptedError('stop after 2 loops')
                    return None

                with patch('app.core.bot.get_attack_tracer', return_value=tracer), \
                     patch('app.services.attack_tracer.get_trace_output_dir', return_value=trace_dir), \
                     patch.object(bot.window, 'screenshot', return_value=frame), \
                     patch.object(bot.input, 'click'), \
                     patch.object(bot.input, 'scroll'), \
                     patch.object(bot, '_bb_wait_for_build_button'), \
                     patch.object(bot, '_maybe_auto_upgrade'), \
                     patch.object(bot, '_maybe_idle'), \
                     patch.object(bot, '_find_match_and_attack', side_effect=fake_find_match_and_attack), \
                     patch.object(bot, '_return_home', return_value=True), \
                     patch.object(bot, '_home_screen_recovery'), \
                     patch.object(bot, '_loot_snapshot_before_attack'), \
                     patch.object(bot, 'reset_inactivity_timer'):
                    with self.assertRaises(InterruptedError):
                        bot._run_loop(method_id=1, duration_seconds=0)

                self.assertEqual(raid_tracer_states, [True, False])
                self.assertFalse(tracer.active)
                self.assertFalse(bot._trace_next_attack)
                self.assertFalse(load_profile_settings().trace_next_attack)
                self.assertEqual(disarm_calls, [True])

    def test_loot_ocr_strips_trailing_2x_event_badge_and_return_home_is_simultaneous(self):
        from PIL import Image, ImageDraw, ImageFont
        from app.core.bot import Bot
        from app.services.loot_ocr import LootOCR

        ocr = LootOCR()
        ocr.generate_templates()

        # Render Clash-font "25 968" + a wide gap (~60px) representing the cupcake icon + "2" from "2x"
        canvas = Image.new('RGB', (420, 56), (30, 30, 30))
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.truetype(ocr.font_path, 22)
        draw.text((10, 12), '25 968', font=font, fill=(255, 255, 255))
        # Event badge 2x separated past the cupcake icon
        draw.text((230, 14), '2', font=font, fill=(255, 255, 255))
        bin_img = ocr.preprocess_image(canvas)
        self.assertEqual(ocr.recognize_digits(bin_img), '25968')

        # Combined _return_home clicks returnhome.png immediately without burning 10s on missing okay.png
        bot = Bot.__new__(Bot)
        bot.stop_event = MagicMock()
        bot.stop_event.is_set.return_value = False
        bot.stop_event.wait.return_value = False
        bot.config = MagicMock()
        bot.config.aspect_key = '16_9'
        bot.input = MagicMock()
        bot.window = MagicMock()
        bot.vision = MagicMock()
        bot._battle_rewards = MagicMock()
        bot._battle_rewards.handle.return_value = False
        bot._update_config_size = MagicMock()
        bot._check_stop = MagicMock()
        bot._tap_empty_until_chest_continue = MagicMock()

        frame1 = np.zeros((680, 1208, 3), dtype=np.uint8)
        bot.window.screenshot.return_value = frame1
        bot.vision.find_template.side_effect = lambda _f, tpl, **kw: (
            (616, 581) if tpl == 'returnhome.png'
            else ((58, 654) if tpl == 'attack.png' else (None, None))
        )

        saw_okay = bot._return_home()
        self.assertFalse(saw_okay)
        bot.input.click.assert_called_once_with(616, 581, pause=0.1)


if __name__ == '__main__':
    unittest.main()
