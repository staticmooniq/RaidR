import threading
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from app.core.bot import Bot
from app.services.vision import UpgradeCostIconRedness, UpgradeCostRednessPair, VisionService


def _make_dummy_bot(frame=None):
    bot = Bot.__new__(Bot)
    bot.stop_event = threading.Event()
    bot.config = MagicMock()
    bot.config.get_point.return_value = (675, 705)
    bot.config.scale_scalar.side_effect = lambda v: int(v)
    bot.window = MagicMock()
    bot.window.screenshot.return_value = frame if frame is not None else np.zeros((725, 1288, 3), dtype=np.uint8)
    bot.vision = MagicMock()
    bot.input = MagicMock()
    bot._update_config_size = MagicMock()
    bot._check_stop = MagicMock()
    bot._recover_stuck_screen = MagicMock()
    return bot


class HomeVillageWallsTests(unittest.TestCase):
    def test_upgrade_cost_redness_filters_false_distant_pair(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # Matches: one real gold (x=680, y=540, conf=0.95), one false match far away (x=220, y=420, conf=0.58)
        fake_matches = [
            (660, 532, 40, 16, 0.95),
            (200, 412, 40, 16, 0.58),
        ]
        with patch.object(VisionService, '_find_template_matches', return_value=fake_matches):
            pair = VisionService.upgrade_cost_redness_by_resource_icons(frame, match_threshold=0.55)
        self.assertTrue(pair.gold.found)
        self.assertEqual(pair.gold.center, (680, 540))
        self.assertFalse(pair.elixir.found)

    def test_upgrade_cost_redness_prefers_valid_adjacent_pair_over_clutter(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # False clutter at x=220 plus true Gold (x=680) + Elixir (x=784) separated by 104 px (~0.08125 * 1280)
        fake_matches = [
            (200, 532, 40, 16, 0.62),
            (660, 532, 40, 16, 0.94),
            (764, 532, 40, 16, 0.96),
        ]
        with patch.object(VisionService, '_find_template_matches', return_value=fake_matches):
            pair = VisionService.upgrade_cost_redness_by_resource_icons(frame, match_threshold=0.55)
        self.assertTrue(pair.gold.found)
        self.assertTrue(pair.elixir.found)
        self.assertEqual(pair.gold.center, (680, 540))
        self.assertEqual(pair.elixir.center, (784, 540))

    def test_bb_wall_add_center_uses_elixir_only_and_guards_bad_step(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        bot = _make_dummy_bot(frame=frame)
        expected_step = int(round(1280 * 0.08125))  # 104

        # Elixir-only match -> +1 Add Wall sits 2 steps left of Elixir
        elixir_only = bot._WallPrices(True, False, None, True, (844, 570), False)
        self.assertEqual(
            bot._bb_wall_add_center(frame, village='home', prices=elixir_only),
            (844 - 2 * expected_step, 570),
        )

        # Out-of-bounds spacing (bogus second match) falls back to expected_step
        bad_pair = bot._WallPrices(True, False, (740, 570), False, (1120, 570), False)
        self.assertEqual(
            bot._bb_wall_add_center(frame, village='home', prices=bad_pair),
            (740 - expected_step, 570),
        )

    def test_bb_wall_docked_two_row_layout_add_and_remove(self):
        frame = np.zeros((680, 1208, 3), dtype=np.uint8)
        bot = _make_dummy_bot(frame=frame)
        # Docked Build panel wraps the bar to left half: Gold=(338, 585), Elixir=(435, 585), step=97
        docked = bot._WallPrices(True, False, (338, 585), False, (435, 585), False)
        with patch.object(VisionService, '_find_template_matches', return_value=[(503, 517, 69, 26, 0.88), (406, 517, 69, 26, 0.61)]):
            add = bot._bb_wall_add_center(frame, village='home', prices=docked)
        self.assertEqual(add, (537, 508))

        with patch.object(VisionService, '_find_template_matches', return_value=[(310, 513, 61, 32, 0.82)]):
            rem = bot._bb_wall_remove_center(frame, village='home', prices=docked)
        self.assertEqual(rem, (340, 502))

    def test_batch_stops_cleanly_when_prices_become_unreadable(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        bot = _make_dummy_bot(frame=frame)
        readable = bot._WallPrices(True, False, (740, 570), False, (844, 570), False)
        unreadable = bot._WallPrices(False, False, None, True, None, True)

        with patch.object(bot, '_bb_wall_read_prices', side_effect=[(frame, readable), (frame, unreadable)]), \
             patch.object(bot, '_bb_wall_remove_center') as mock_remove:
            ok = bot._bb_wall_batch_sequence(target_walls=5, preferred_resource='elixir', village='home')

        self.assertFalse(ok)
        # Added 1 wall at gx - step = 636, then stopped without blindly calling Remove Wall
        self.assertEqual(bot.input.click.call_count, 1)
        self.assertEqual(bot.input.click.call_args[0][:2], (636, 570))
        mock_remove.assert_not_called()

    def test_cleanup_avoids_village_wall_and_elixir_hud_clicks(self):
        frame = np.zeros((680, 1208, 3), dtype=np.uint8)
        bot = _make_dummy_bot(frame=frame)
        bot.vision.find_template.side_effect = [
            (None, None), (None, None), (None, None), (None, None),  # deselect dialogs
            (None, None), (None, None),                              # bbpanelclose, bbdialogclose
            (1141, 618),                                             # buildbtn already visible
        ]
        bot._bb_deselect_wall_ui()
        # Clicked top-center forest margin (604, 20), never buildings or walls
        bot.input.click.assert_called_once_with(604, 20, pause=0.25, rand=False)
        bot.input.click.reset_mock()

        bot._bb_close_build_panel()
        # Panel already closed because buildbtn is visible -> zero fallback HUD clicks
        bot.input.click.assert_not_called()

    def test_clean_screen_sample_targets_plus_one_add_wall(self):
        img = cv2.imread('debug/clean_screen.png')
        if img is None:
            self.skipTest('debug/clean_screen.png not present')
        bot = _make_dummy_bot(frame=img)
        prices = bot._bb_wall_prices_from_frame(img, village='home')
        self.assertTrue(prices.found_both)
        add = bot._bb_wall_add_center(img, village='home', prices=prices)
        self.assertIsNotNone(add)
        self.assertAlmostEqual(add[0], 636, delta=5)


if __name__ == '__main__':
    unittest.main()
