import math
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from app.config import Config
from app.core.strategies import CustomArmyStrategy
from app.core.unit_tracker import UnitTracker
from app.ui.qt.bot_controller import BotController
from app.ui.qt.touch_overlay import TouchOverlay
from app.utils.custom_strategy_store import (
    SPELL_DEPLOY_PRESETS,
    decode_strategy_code,
    encode_strategy_code,
    get_default_hero_abilities,
    import_strategy_from_code,
)


def _make_textured_village(width=1280, height=720) -> np.ndarray:
    """Create a synthetic scenery-textured CoC background with fixed buildings."""
    rng = np.random.default_rng(7)
    base = rng.integers(45, 95, size=(height, width, 3), dtype=np.uint8)
    # Fixed buildings (should be cancelled by baseline subtraction)
    cv2.rectangle(base, (360, 220), (500, 330), (160, 145, 110), -1)
    cv2.rectangle(base, (720, 250), (880, 380), (140, 110, 165), -1)
    return base


def _paint_active_bar_card(frame: np.ndarray, cx: int, cy: int, grey: bool = False) -> None:
    y0, y1 = max(0, cy - 22), min(frame.shape[0], cy + 22)
    x0, x1 = max(0, cx - 22), min(frame.shape[1], cx + 22)
    frame[y0:y1, x0:x1] = (92, 92, 92) if grey else (225, 65, 200)


class UnitTrackerTests(unittest.TestCase):
    def test_scenery_baseline_and_green_ally_hp_bar_ignore_enemy_magenta_bars(self):
        bg = _make_textured_village()
        tracker = UnitTracker(sample_interval=0.2)
        tracker.start(bg, start_sampler=False)
        try:
            # Frame 1: ally troop silhouette + CoC green ally HP bar at (360, 290),
            # plus an enemy defense with magenta/pink HP bar at (820, 300)
            frame1 = bg.copy()
            cv2.circle(frame1, (360, 315), 22, (230, 235, 240), -1)
            cv2.rectangle(frame1, (342, 286), (378, 292), (35, 235, 45), -1)  # Bright green BGR
            cv2.rectangle(frame1, (802, 296), (838, 302), (185, 45, 230), -1)  # Enemy pink/magenta

            clusters1 = tracker.process_frame(frame1)
            self.assertGreaterEqual(len(clusters1), 1)
            # Only the green ally troop cluster should spawn, not the magenta enemy building bar
            self.assertTrue(any(abs(c.x - 360) < 95 and abs(c.y - 315) < 95 for c in clusters1))
            self.assertFalse(any(abs(c.x - 820) < 60 and abs(c.y - 300) < 60 for c in clusters1))
        finally:
            tracker.stop()

    def test_flash_spike_guard_preserves_registered_trackers(self):
        bg = _make_textured_village()
        tracker = UnitTracker(sample_interval=0.2)
        tracker.start(bg, start_sampler=False)
        try:
            tracker.register_drop(420, 330, kind='troop')
            before = tracker.get_active_trackers()
            self.assertEqual(len(before), 1)

            flash = np.full_like(bg, 250)
            after = tracker.process_frame(flash)
            self.assertEqual(len(after), 1)
        finally:
            tracker.stop()

    def test_pick_spell_targets_enforces_distinct_ids_separation_and_randomness(self):
        bg = _make_textured_village()
        tracker = UnitTracker(sample_interval=0.2)
        tracker.start(bg, start_sampler=False)
        try:
            # 1st cluster at left flank, 2nd too close (< 180px), 3rd well separated on right flank
            tracker.register_drop(300, 320, kind='troop')
            tracker.register_drop(395, 340, kind='troop')  # ~97px away from 1st
            tracker.register_drop(940, 350, kind='troop')  # >600px away

            used_ids = set()
            dropped_pts = []
            seen_first_choices = set()

            # Verify randomness chooses among distinct separated trackers across runs
            for _ in range(25):
                picks = tracker.pick_spell_targets(
                    count=1,
                    lead_seconds=0.0,
                    min_separation_px=180,
                    used_tracker_ids=set(),
                    dropped_points=[],
                    randomize=True,
                )
                if picks:
                    seen_first_choices.add(picks[0][0])
            self.assertGreaterEqual(len(seen_first_choices), 2)

            # Now sequentially place 3 spells; 1st and 3rd can get spells, nearby 2nd must be skipped!
            p1 = tracker.pick_spell_targets(
                count=1, lead_seconds=0.0, min_separation_px=180,
                used_tracker_ids=used_ids, dropped_points=dropped_pts, randomize=True,
            )
            self.assertEqual(len(p1), 1)
            used_ids.add(p1[0][0])
            dropped_pts.append(p1[0][1])

            p2 = tracker.pick_spell_targets(
                count=1, lead_seconds=0.0, min_separation_px=180,
                used_tracker_ids=used_ids, dropped_points=dropped_pts, randomize=True,
            )
            self.assertEqual(len(p2), 1)
            used_ids.add(p2[0][0])
            dropped_pts.append(p2[0][1])

            # 3rd cluster lies within 180px of first/close flank when left flank was taken -> skipped!
            dx = dropped_pts[1][0] - dropped_pts[0][0]
            dy = dropped_pts[1][1] - dropped_pts[0][1]
            self.assertGreaterEqual((dx * dx + dy * dy) ** 0.5, 180.0)
            self.assertNotEqual(p1[0][0], p2[0][0])

            p3 = tracker.pick_spell_targets(
                count=1, lead_seconds=0.0, min_separation_px=180,
                used_tracker_ids=used_ids, dropped_points=dropped_pts, randomize=True,
            )
            self.assertEqual(p3, [])
        finally:
            tracker.stop()


class CustomSpellsExecutionTests(unittest.TestCase):
    def _make_custom_strategy(self, spells_cfg):
        inp = MagicMock()
        inp.window_service = MagicMock()
        vision = MagicMock()
        vision.find_template.return_value = (None, None)
        vision.find_all_template_centers.return_value = []
        cfg = Config()
        ev = threading.Event()
        strat_data = {
            'id': 'strat_test',
            'name': 'Custom Tracker Spells',
            'deploy_heroes': False,
            'deploy_spells': True,
            'hero_abilities': get_default_hero_abilities(),
            'troops': [{'name': 'Edrag', 'template': 'edrag.png', 'deploy_style': 'diamond_perimeter', 'count': 6}],
            'spells': spells_cfg,
            'custom_deployments': [],
        }
        return CustomArmyStrategy(inp, vision, cfg, ev, strat_data), inp, vision, ev

    def test_deploy_on_trackers_clicks_once_per_spell_and_never_stacks_nearby(self):
        strat, inp, vision, _ = self._make_custom_strategy([
            {
                'name': 'Rage Spell',
                'template': 'rage.png',
                'is_custom_image': False,
                'deploy_style': 'core_curve',
                'count': 2,
                'initial_delay': 0.0,
                'delay': 0.01,
            }
        ])
        spell_pt = (860, 645)
        frame = _make_textured_village()
        _paint_active_bar_card(frame, *spell_pt, grey=False)
        inp.window_service.screenshot.return_value = frame
        vision.find_all_template_centers.side_effect = (
            lambda img, tmpl, **kw: [spell_pt] if tmpl == 'rage.png' else []
        )

        strat.deploy_spells(frame)

        # Bar clicked once; field clicked ONCE per separated drop (= 2 drops)
        bar_clicks = [c.args for c in inp.click.call_args_list]
        field_drops = [c.args for c in inp.click_at.call_args_list]
        self.assertEqual(bar_clicks, [spell_pt])
        self.assertEqual(len(field_drops), 2)
        dx = field_drops[1][0] - field_drops[0][0]
        dy = field_drops[1][1] - field_drops[0][1]
        self.assertGreaterEqual((dx * dx + dy * dy) ** 0.5, 115.0)

    def test_lead_inward_deploys_parallel_to_troops_and_clicks_once_per_spell(self):
        strat, inp, vision, _ = self._make_custom_strategy([
            {
                'name': 'Rage Spell',
                'template': 'rage.png',
                'is_custom_image': False,
                'deploy_style': 'lead_inward',
                'count': 2,
                'initial_delay': 0.0,
                'delay': 0.01,
            }
        ])
        spell_pt = (860, 645)
        frame = _make_textured_village()
        _paint_active_bar_card(frame, *spell_pt, grey=False)
        inp.window_service.screenshot.return_value = frame
        vision.find_all_template_centers.side_effect = (
            lambda img, tmpl, **kw: [spell_pt] if tmpl == 'rage.png' else []
        )

        strat._notify_tracker_drop(280, 680, kind='troop')
        strat._notify_tracker_drop(360, 640, kind='troop')
        strat._notify_tracker_drop(440, 600, kind='troop')

        strat.deploy_spells(frame)

        bar_clicks = [c.args for c in inp.click.call_args_list]
        field_drops = [c.args for c in inp.click_at.call_args_list]
        self.assertEqual(bar_clicks, [spell_pt])
        self.assertEqual(len(field_drops), 2)
        self.assertLess(field_drops[0][1], 650)
        self.assertLess(field_drops[1][1], 650)
        dx = field_drops[1][0] - field_drops[0][0]
        dy = field_drops[1][1] - field_drops[0][1]
        self.assertGreaterEqual(math.hypot(dx, dy), 80.0)

    def test_deploy_on_trackers_auto_count_stops_when_card_greys_out(self):
        strat, inp, vision, _ = self._make_custom_strategy([
            {
                'name': 'Freeze Spell',
                'template': 'freeze.png',
                'is_custom_image': False,
                'deploy_style': 'core_curve',
                'count': 0,
                'initial_delay': 0.0,
                'delay': 0.01,
            }
        ])
        spell_pt = (920, 645)
        frame1 = _make_textured_village()
        _paint_active_bar_card(frame1, *spell_pt, grey=False)
        frame_done = _make_textured_village()
        _paint_active_bar_card(frame_done, *spell_pt, grey=True)

        inp.window_service.screenshot.return_value = frame_done
        vision.find_all_template_centers.side_effect = (
            lambda img, tmpl, **kw: [spell_pt] if (img is frame1 and tmpl == 'freeze.png') else []
        )

        # Even if a built-in template file isn't bundled (freeze.png), custom_image path fallback tests _find_troop_template cleanly
        strat.strategy_data['spells'][0]['is_custom_image'] = True
        with tempfile.TemporaryDirectory() as tmp:
            crop_p = Path(tmp) / 'freeze.png'
            cv2.imwrite(str(crop_p), frame1[620:670, 900:945])
            strat.strategy_data['spells'][0]['template'] = str(crop_p)
            vision.find_template.side_effect = (
                lambda img, tmpl, **kw: spell_pt if img is frame1 else (None, None)
            )
            strat.deploy_spells(frame1)
            self.assertEqual(len(inp.click_at.call_args_list), 1)


class StrategyStoreAndUISpellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._qapp = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._app_dir = Path(self._tmp.name)
        self._patch = patch('app.utils.custom_strategy_store.get_user_app_data_dir', return_value=self._app_dir)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_share_code_round_trip_preserves_custom_spells_and_delays(self):
        spell_crop = self._app_dir / 'spell_crop.png'
        img = np.zeros((44, 44, 3), dtype=np.uint8)
        img[:, :, 0] = 240
        img[8:36, 8:36, 2] = 160
        self.assertTrue(cv2.imwrite(str(spell_crop), img))

        strat = {
            'name': 'Tracker Rage Air',
            'deploy_heroes': True,
            'deploy_spells': True,
            'hero_abilities': get_default_hero_abilities(),
            'troops': [{'name': 'Edrag', 'template': 'edrag.png', 'is_custom_image': False, 'deploy_style': 'diamond_perimeter', 'count': 8, 'delay': 0.2}],
            'spells': [
                {
                    'name': 'Custom Rage',
                    'template': str(spell_crop),
                    'is_custom_image': True,
                    'deploy_style': 'deploy_on_trackers',
                    'count': 4,
                    'initial_delay': 2.5,
                    'delay': 1.4,
                }
            ],
            'custom_deployments': [],
        }

        code = encode_strategy_code(strat)
        decoded, warnings = decode_strategy_code(code, materialize_icons=False)
        self.assertEqual(warnings, [])
        self.assertEqual(len(decoded['spells']), 1)
        self.assertEqual(decoded['spells'][0]['deploy_style'], 'lead_inward')
        self.assertEqual(decoded['spells'][0]['count'], 4)
        self.assertAlmostEqual(decoded['spells'][0]['initial_delay'], 2.5)
        self.assertAlmostEqual(decoded['spells'][0]['delay'], 1.4)

        imported, imp_warnings = import_strategy_from_code(code)
        self.assertEqual(imp_warnings, [])
        self.assertTrue(Path(imported['spells'][0]['template']).is_file())

    def test_strategy_editor_spells_section_and_overlay_sync(self):
        from app.ui.qt.strategy_editor import StrategyEditorDialog

        dlg = StrategyEditorDialog()
        self.assertEqual(len(dlg._spell_rows), 0)
        dlg._on_add_spell()
        self.assertEqual(len(dlg._spell_rows), 1)
        row = dlg._spell_rows[0]
        row._name_input.setText('Freeze')
        row._count_spin.setValue(3)
        row._initial_delay_spin.setValue(3.5)
        row._delay_spin.setValue(1.8)
        idx = row._style_combo.findData(SPELL_DEPLOY_PRESETS[0][1])
        self.assertGreaterEqual(idx, 0)
        row._style_combo.setCurrentIndex(idx)

        collected = dlg._collect_form_data()
        self.assertIsNotNone(collected)
        self.assertEqual(len(collected['spells']), 1)
        self.assertEqual(collected['spells'][0]['name'], 'Freeze')
        self.assertEqual(collected['spells'][0]['deploy_style'], SPELL_DEPLOY_PRESETS[0][1])
        self.assertEqual(collected['spells'][0]['count'], 3)
        self.assertAlmostEqual(collected['spells'][0]['initial_delay'], 3.5)
        self.assertAlmostEqual(collected['spells'][0]['delay'], 1.8)

        # Toggle deploy_spells off hides card cleanly without losing rows
        dlg._toggle_spells.setChecked(False)
        self.assertTrue(dlg._card_spells.isHidden())
        dlg._toggle_spells.setChecked(True)
        self.assertFalse(dlg._card_spells.isHidden())
        dlg.close()

        # TouchOverlay click ripple check
        win_srv = MagicMock()
        win_srv.is_adb = False
        win_srv.hwnd = 0
        overlay = TouchOverlay(win_srv)
        overlay.resize(1280, 720)
        overlay._active = True
        overlay.set_show_touches(True)
        overlay.add_touch(320, 240)
        self.assertEqual(len(overlay._ripples), 1)
        overlay.set_show_trackers(True)
        self.assertFalse(overlay._show_trackers)
        overlay.stop()

        ctrl = BotController('1.0.0')
        ctrl.set_show_live_trackers(True)
        self.assertFalse(ctrl._bot._show_live_trackers)
        ctrl.set_show_live_trackers(False)
        self.assertFalse(ctrl._bot._show_live_trackers)

        from app.ui.qt.update_dialog import ChangelogDialog
        cl_dlg = ChangelogDialog()
        self.assertIn('Changelog', cl_dlg.windowTitle())
        cl_dlg.close()

    def test_unit_tracker_excludes_hud_zones_and_clamps_spells(self):
        bg = _make_textured_village(1208, 680)
        tracker = UnitTracker(sample_interval=0.2)
        tracker.start(bg, start_sampler=False)
        try:
            # Synthesize heavy flashing pixels + green bars strictly inside HUD corners:
            # top-right storage bars (x=1022, y=34), top-left loot panel, top-center timer, bottom-right damage
            hud_frame = bg.copy()
            hud_frame[10:110, 920:1195] = (40, 220, 250)  # Gold bar animation
            hud_frame[20:55, 500:710] = (255, 255, 255)   # Top-center timer text
            hud_frame[30:140, 20:260] = (0, 255, 180)     # Top-left loot badge
            hud_frame[455:530, 975:1190] = (200, 200, 255)  # Bottom-right overall damage

            # Plus real moving ally troop in middle of playable battlefield
            hud_frame[250:290, 620:660] = (240, 120, 40)
            hud_frame[242:247, 625:655] = (60, 235, 70)

            clusters = tracker.process_frame(hud_frame)
            for c in clusters:
                self.assertFalse(c.x >= 1208 * 0.70 and c.y < 680 * 0.26, f'HUD top-right tracked: {c}')
                self.assertFalse(c.x <= 1208 * 0.27 and c.y < 680 * 0.29, f'HUD top-left tracked: {c}')
                self.assertFalse(1208 * 0.37 <= c.x <= 1208 * 0.63 and c.y < 680 * 0.11, f'HUD timer tracked: {c}')

            # Verify spell target clamping pushes extrapolated HUD points into safe field
            tx, ty = UnitTracker._clamp_playable(1022, 34, 1208, 680)
            self.assertGreaterEqual(ty, int(680 * 0.26))
        finally:
            tracker.stop()

    def test_trigger_pending_abilities_exits_early_on_returnhome_or_knocked_out_hero(self):
        import time as _time
        from app.core.strategies import AttackStrategy

        frame = np.zeros((680, 1208, 3), dtype=np.uint8)
        _paint_active_bar_card(frame, 531, 628, grey=False)
        inp, vision, config = MagicMock(), MagicMock(), MagicMock()
        config.get_scaled.return_value = 400
        inp.window_service.screenshot.return_value = frame
        vision.bottom_half_region.return_value = (0, 340, 1208, 340)

        # Case 1: returnhome.png appears during a long ability wait -> clears queue immediately
        vision.find_template.side_effect = (
            lambda img, tmpl, **kw: (604, 580) if tmpl == 'returnhome.png' else (None, None)
        )
        strat = AttackStrategy(inp, vision, config, MagicMock())
        strat.stop_event.is_set.return_value = False
        strat.stop_event.wait.return_value = False
        strat._pending_hero_abilities = [
            ('prince', 531, 628, None, _time.time() + 25.0),
            ('queen', 450, 628, None, _time.time() + 40.0),
        ]
        strat.trigger_pending_abilities()
        self.assertEqual(strat._pending_hero_abilities, [])
        inp.click.assert_not_called()

        # Case 2: knocked-out/greyed hero card is skipped cleanly without clicking or blocking remaining heroes
        grey_frame = np.zeros((680, 1208, 3), dtype=np.uint8)
        _paint_active_bar_card(grey_frame, 531, 628, grey=True)
        inp.window_service.screenshot.return_value = grey_frame
        vision.find_template.side_effect = lambda img, tmpl, **kw: (None, None)
        strat2 = AttackStrategy(inp, vision, config, MagicMock())
        strat2.stop_event.is_set.return_value = False
        strat2.stop_event.wait.return_value = False
        strat2._pending_hero_abilities = [('prince', 531, 628, None, _time.time() + 25.0)]
        strat2.trigger_pending_abilities()
        self.assertEqual(inp.click.call_count, 0)

    def test_unit_tracker_self_learns_and_persists_troop_profiles(self):
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch('app.core.unit_tracker.get_user_app_data_dir', return_value=Path(tmpdir)):
            bg = _make_textured_village(1208, 680)
            tracker = UnitTracker(sample_interval=0.2)
            tracker.start(bg, start_sampler=False)
            try:
                tracker.register_drop(620, 310, kind='troop', label='edrag.png')
                # Simulate E-Drag moving near drop point across consecutive frames
                f1 = bg.copy()
                f1[295:325, 605:635] = (230, 180, 40)
                tracker.process_frame(f1)
                self.assertIn('E-Drag', tracker._profiles)
                self.assertGreaterEqual(tracker._profiles['E-Drag']['count'], 1)
            finally:
                tracker.stop()

            prof_file = Path(tmpdir) / 'troop_profiles.json'
            self.assertTrue(prof_file.is_file())

            # Reload in a fresh UnitTracker instance and verify profile persists
            tracker2 = UnitTracker(sample_interval=0.2)
            tracker2.start(bg, start_sampler=False)
            try:
                self.assertIn('E-Drag', tracker2._profiles)
                self.assertIsNone(tracker2._onnx_net)
            finally:
                tracker2.stop()


if __name__ == '__main__':
    unittest.main()
