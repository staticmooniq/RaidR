import threading
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from app.config import ASPECT_16_10, ASPECT_16_9, Config
from app.core.bot import Bot
from app.utils.common import get_template_path


class BuilderBaseDeployTests(unittest.TestCase):
    def _make_fake_bar_frame(self, width: int = 1280, height: int = 720, centers=()):
        frame = np.zeros((height, width, 3), dtype=np.uint8)
        # Paint colorful patches at active troop card locations so _is_card_greyed_out reads active (False)
        for cx, cy in centers:
            y0, y1 = max(0, cy - 25), min(height, cy + 25)
            x0, x1 = max(0, cx - 25), min(width, cx + 25)
            frame[y0:y1, x0:x1] = (20, 210, 80)
        return frame

    def test_baby_dragon_clicks_bar_only_once_then_deploys_all_random(self):
        bot = Bot()
        bot.stop_event = threading.Event()
        bot._bb_troop_template = 'babydragon.png'

        slot_centers = [(900, 640), (420, 640), (660, 640), (540, 640), (780, 640), (1020, 640)]
        grey_slot = (300, 640)
        duplicate_slot = (425, 642)
        raw_matches = slot_centers + [duplicate_slot, grey_slot]
        frame = self._make_fake_bar_frame(1280, 720, centers=slot_centers)

        bot.input = MagicMock()
        bot.window = MagicMock()
        bot.window.screenshot.return_value = frame

        with patch('app.core.bot.VisionService.find_all_template_centers', return_value=raw_matches), \
             patch.object(bot, '_deploy_bb_battle_or_flying_machine') as mock_machine:
            ok = bot._deploy_bb_troops(frame)

        self.assertTrue(ok)
        mock_machine.assert_called_once()

        clicks = [c.args for c in bot.input.click_at.call_args_list]
        # 1 single card tap on the bar + 6 randomized battlefield drops
        self.assertEqual(len(clicks), 7)

        bar_clicks = [pt for pt in clicks if pt[1] >= int(720 * 0.78)]
        field_clicks = [pt for pt in clicks if pt[1] <= int(720 * 0.75)]
        self.assertEqual(len(bar_clicks), 1, f'Expected 1 bar click, got {bar_clicks}')
        self.assertLess(abs(bar_clicks[0][0] - 420), 6)  # leftmost active slot picked
        self.assertEqual(len(field_clicks), 6)

    def test_night_witch_clicks_bar_once_and_deploys_two_per_slot(self):
        bot = Bot()
        bot.stop_event = threading.Event()
        bot._bb_troop_template = 'nightwitch.png'

        slot_centers = [(420, 640), (540, 640), (660, 640), (780, 640), (900, 640)]
        frame = self._make_fake_bar_frame(1280, 720, centers=slot_centers)

        bot.input = MagicMock()
        bot.window = MagicMock()
        bot.window.screenshot.return_value = frame

        with patch('app.core.bot.VisionService.find_all_template_centers', return_value=slot_centers), \
             patch.object(bot, '_deploy_bb_battle_or_flying_machine') as mock_machine:
            ok = bot._deploy_bb_troops(frame)

        self.assertTrue(ok)
        mock_machine.assert_called_once()

        clicks = [c.args for c in bot.input.click_at.call_args_list]
        bar_clicks = [pt for pt in clicks if pt[1] >= int(720 * 0.78)]
        field_clicks = [pt for pt in clicks if pt[1] <= int(720 * 0.75)]
        self.assertEqual(len(bar_clicks), 1)
        self.assertEqual(len(field_clicks), 10)  # 5 slots * 2 Night Witches each

    def test_deploy_points_are_randomized_and_within_safe_bounds(self):
        bot = Bot()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        from app.core.strategies import AttackStrategy
        strat = AttackStrategy(MagicMock(), MagicMock(), bot.config, threading.Event())

        pts_a = bot._build_bb_random_deploy_points(strat, frame, 8)
        pts_b = bot._build_bb_random_deploy_points(strat, frame, 8)

        self.assertEqual(len(pts_a), 8)
        self.assertEqual(len(pts_b), 8)
        self.assertNotEqual(pts_a, pts_b)
        for px, py in pts_a + pts_b:
            self.assertGreaterEqual(px, 30)
            self.assertLessEqual(px, 1250)
            self.assertGreaterEqual(py, int(720 * 0.08))
            self.assertLessEqual(py, int(720 * 0.75))

    def test_nightwitch_template_falls_back_cleanly_on_16_10(self):
        cfg = Config()
        prev_w, prev_h = cfg.width, cfg.height
        try:
            cfg.set_target_size(2560, 1600)
            path = get_template_path('nightwitch.png')
            self.assertTrue(path.is_file())
            self.assertEqual(path.name, 'nightwitch.png')
        finally:
            cfg.set_target_size(prev_w, prev_h)

    def test_fast_bb_camera_nudge_zooms_out_without_multi_look_stalls(self):
        bot = Bot()
        bot.stop_event = threading.Event()
        bot.input = MagicMock()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)

        with patch.object(bot, '_human_cursor_move', return_value=True) as mock_move:
            ok = bot._bb_human_camera_nudge(frame)

        self.assertTrue(ok)
        mock_move.assert_called_once()
        bot.input.scroll.assert_called_once()


if __name__ == '__main__':
    unittest.main()
