from dataclasses import dataclass
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from app.config import Config
from app.core.bot import Bot
from app.core.stuck_brain import StuckScreenBrain


@dataclass
class _FakeWord:
    left: int
    top: int
    width: int
    height: int
    text: str
    confidence: float = 95.0

    @property
    def center(self):
        return (self.left + self.width // 2, self.top + self.height // 2)


def _draw_green_pill(frame, x, y, w, h):
    frame[y:y + h, x:x + w] = (30, 210, 60)


def _draw_gold_pill(frame, x, y, w, h):
    frame[y:y + h, x:x + w] = (30, 195, 240)


def _draw_red_close_x(frame, x, y, w, h):
    frame[y:y + h, x:x + w] = (35, 35, 225)


class StuckScreenBrainTests(unittest.TestCase):
    def _make_brain(self, trigger_s=15.0):
        window = MagicMock()
        inp = MagicMock()
        vision = MagicMock()
        vision.find_template.return_value = (None, None)
        vision.find_words_ocr.return_value = []
        config = Config()
        stop_event = threading.Event()
        brain = StuckScreenBrain(
            window, inp, vision, config, stop_event,
            stuck_trigger_seconds=trigger_s,
        )
        return brain, window, inp, vision, stop_event

    def test_stuck_timer_triggers_after_threshold_and_resets_on_progress(self):
        brain, _, _, _, _ = self._make_brain(trigger_s=15.0)
        brain._last_progress_mono = time.monotonic() - 5.0
        self.assertFalse(brain.is_stuck())

        brain._last_progress_mono = time.monotonic() - 16.0
        self.assertTrue(brain.is_stuck())

        brain._tried_buckets[(3, 4)] = 2
        brain.mark_progress()
        self.assertFalse(brain.is_stuck())
        self.assertEqual(brain._tried_buckets, {})

    def test_claim_reward_and_multi_tap_chest_until_back_home(self):
        brain, window, inp, vision, _ = self._make_brain()

        # Frame 1: unknown promo popup with green Claim Reward pill
        f_claim = np.full((720, 1280, 3), 25, dtype=np.uint8)
        _draw_green_pill(f_claim, 540, 520, 200, 60)

        # Frame 2 & 3: chest animation changing appearance on taps
        f_chest_1 = np.full((720, 1280, 3), 30, dtype=np.uint8)
        f_chest_1[250:450, 540:740] = (50, 160, 220)
        f_chest_2 = np.full((720, 1280, 3), 65, dtype=np.uint8)
        f_chest_2[240:470, 520:760] = (80, 200, 240)

        # Frame 4: reward result shows "25 Gems" banner above green "Continue" pill
        f_continue = np.full((720, 1280, 3), 20, dtype=np.uint8)
        _draw_green_pill(f_continue, 540, 560, 200, 60)

        # Frame 5: Home village restored (attack.png present)
        f_home = np.full((720, 1280, 3), 90, dtype=np.uint8)

        window.screenshot.side_effect = [f_claim, f_chest_1, f_chest_1, f_chest_2, f_continue, f_home]

        def fake_tpl(img, name, **kw):
            if img is f_home and name == 'attack.png':
                return (100, 640)
            return (None, None)

        def fake_ocr(img, **kw):
            if img is f_claim:
                return [_FakeWord(560, 535, 70, 28, 'Claim'), _FakeWord(640, 535, 85, 28, 'Reward')]
            if img is f_chest_1:
                return [_FakeWord(580, 480, 50, 24, 'Tap'), _FakeWord(640, 480, 40, 24, 'to'), _FakeWord(690, 480, 60, 24, 'open')]
            if img is f_chest_2:
                return []  # chest animation frame with no OCR words -> taps chest center
            if img is f_continue:
                return [
                    _FakeWord(580, 360, 40, 28, '25'),
                    _FakeWord(630, 360, 75, 28, 'Gems'),
                    _FakeWord(580, 575, 120, 28, 'Continue'),
                ]
            return []

        vision.find_template.side_effect = fake_tpl
        vision.find_words_ocr.side_effect = fake_ocr

        statuses = []
        ok = brain.recover(max_steps=4, status_callback=statuses.append)
        self.assertTrue(ok)
        self.assertFalse(brain.is_stuck())

        # Must have clicked Claim Reward (~640, 550), chest taps, and Continue (~640, 590)
        clicks = [c.args for c in inp.click.call_args_list]
        self.assertGreaterEqual(len(clicks), 3)
        self.assertLess(abs(clicks[0][0] - 640), 40)
        self.assertLess(abs(clicks[0][1] - 550), 30)
        self.assertTrue(any(abs(cx - 640) < 40 and abs(cy - 590) < 30 for cx, cy in clicks))
        self.assertGreaterEqual(inp.click_at.call_count, 1)

    def test_safety_blacklist_rejects_gem_buy_pill_and_prefers_close_x(self):
        brain, window, inp, vision, _ = self._make_brain()

        f_shop = np.full((720, 1280, 3), 20, dtype=np.uint8)
        _draw_green_pill(f_shop, 520, 500, 220, 65)
        _draw_red_close_x(f_shop, 1080, 90, 48, 48)
        f_home = np.full((720, 1280, 3), 85, dtype=np.uint8)

        window.screenshot.side_effect = [f_shop, f_home]
        vision.find_template.side_effect = lambda img, name, **kw: (100, 640) if (img is f_home and name == 'attack.png') else (None, None)
        vision.find_words_ocr.side_effect = lambda img, **kw: (
            [_FakeWord(545, 515, 50, 28, 'Buy'), _FakeWord(605, 515, 50, 28, '500'), _FakeWord(665, 515, 65, 28, 'Gems')]
            if img is f_shop else []
        )

        ok = brain.recover(max_steps=3)
        self.assertTrue(ok)
        inp.click.assert_called_once()
        cx, cy = inp.click.call_args.args
        # Clicked upper-right close [X] around (1104, 114), NOT the Buy Gems green pill at (630, 532)
        self.assertGreater(cx, 1000)
        self.assertLess(cy, 180)

    def test_failed_click_memory_avoids_repeating_dead_spot(self):
        brain, window, inp, vision, _ = self._make_brain()

        # Identical screen after clicking "Okay" at (400, 500), then "Close" at (900, 120) succeeds
        f_modal = np.full((720, 1280, 3), 30, dtype=np.uint8)
        _draw_green_pill(f_modal, 320, 470, 160, 55)
        _draw_red_close_x(f_modal, 880, 95, 45, 45)
        f_home = np.full((720, 1280, 3), 90, dtype=np.uint8)

        window.screenshot.side_effect = [f_modal, f_modal, f_modal, f_home]
        vision.find_template.side_effect = lambda img, name, **kw: (100, 640) if (img is f_home and name == 'attack.png') else (None, None)
        vision.find_words_ocr.side_effect = lambda img, **kw: (
            [_FakeWord(355, 485, 90, 26, 'Okay')] if img is f_modal else []
        )

        ok = brain.recover(max_steps=4)
        self.assertTrue(ok)
        clicks = [c.args for c in inp.click.call_args_list]
        self.assertEqual(len(clicks), 2)
        self.assertLess(abs(clicks[0][0] - 400), 30)   # step 1 tried Okay
        self.assertGreater(clicks[1][0], 850)           # step 2 switched to [X] instead of looping Okay

    def test_reload_dialog_honors_grace_period_before_clicking(self):
        brain, window, inp, vision, _ = self._make_brain()
        f_conn = np.full((720, 1280, 3), 25, dtype=np.uint8)
        f_home = np.full((720, 1280, 3), 90, dtype=np.uint8)

        vision.find_words_ocr.return_value = [
            _FakeWord(480, 300, 150, 30, 'Connection'),
            _FakeWord(640, 300, 70, 30, 'Lost'),
            _FakeWord(580, 480, 120, 34, 'Reload'),
        ]
        vision.find_template.side_effect = lambda img, name, **kw: (100, 640) if (img is f_home and name == 'attack.png') else (None, None)
        window.screenshot.return_value = f_conn

        with patch('time.monotonic', side_effect=[100.0, 100.0, 100.0]):
            self.assertFalse(brain.recover(max_steps=2))
        inp.click.assert_not_called()

        # After grace period elapsed (> 180s) -> clicks Reload cleanly
        window.screenshot.side_effect = [f_conn, f_home]
        with patch('time.monotonic', side_effect=[300.0, 300.0, 300.0, 300.0]):
            self.assertTrue(brain.recover(max_steps=3))
        inp.click.assert_called_once()
        cx, cy = inp.click.call_args.args
        self.assertLess(abs(cx - 640), 30)
        self.assertLess(abs(cy - 497), 25)

    def test_bot_recover_stuck_screen_delegates_to_stuck_brain(self):
        bot = Bot.__new__(Bot)
        bot.stop_event = threading.Event()
        bot.window = MagicMock()
        bot.vision = MagicMock()
        bot.input = MagicMock()
        bot.config = Config()
        bot.vision.find_template.return_value = (None, None)
        bot.window.screenshot.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)

        brain = MagicMock()
        brain.recover.return_value = True
        bot._stuck_brain = brain

        with patch.object(bot, '_find_bb_green_return_home_button', return_value=(None, None)):
            bot._recover_stuck_screen()

        brain.recover.assert_called_once()
        bot.input.scroll.assert_not_called()

    def test_bot_home_screen_recovery_calls_stuck_brain_when_unrecognized(self):
        bot = Bot.__new__(Bot)
        bot.stop_event = threading.Event()
        bot.window = MagicMock()
        bot.vision = MagicMock()
        bot.input = MagicMock()
        bot.config = Config()
        bot._battle_rewards = MagicMock()
        bot._battle_rewards.handle.return_value = False
        bot._reload_first_seen = None
        bot.vision.find_template.return_value = (None, None)
        bot.window.screenshot.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)

        brain = MagicMock()
        brain.recover.return_value = True
        bot._stuck_brain = brain

        with patch.object(bot, '_dismiss_okay_or_exit_on_frame', return_value=False), \
             patch.object(bot, '_home_village_dark_elixir_visible', return_value=False), \
             patch.object(bot, '_find_capital_return_home_button', return_value=(None, None)), \
             patch.object(bot.stop_event, 'wait', return_value=False), \
             patch('time.monotonic', side_effect=[0.0] + [12.0] * 10):
            bot._home_screen_recovery()

        brain.recover.assert_called_once()


if __name__ == '__main__':
    unittest.main()
