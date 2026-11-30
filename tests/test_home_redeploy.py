import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from app.config import Config
from app.core.bot import Bot
from app.core.strategies import AttackStrategy, CustomArmyStrategy, TroopSpamStrategy


def _make_battle_frame(width=1280, height=720, active_centers=(), grey_centers=()):
    """Create a synthetic frame with colorful patches for active cards and neutral gray for depleted cards."""
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    for cx, cy in active_centers:
        y0, y1 = max(0, cy - 24), min(height, cy + 24)
        x0, x1 = max(0, cx - 24), min(width, cx + 24)
        frame[y0:y1, x0:x1] = (20, 210, 80)
    for cx, cy in grey_centers:
        y0, y1 = max(0, cy - 24), min(height, cy + 24)
        x0, x1 = max(0, cx - 24), min(width, cx + 24)
        frame[y0:y1, x0:x1] = (95, 95, 95)
    return frame


class HomeRedeployTests(unittest.TestCase):
    def _make_strategy(self, *, custom_data=None, troop_name='sneaky', delay_s=30.0):
        inp = MagicMock()
        inp.window_service = MagicMock()
        vision = MagicMock()
        vision.bottom_half_region.return_value = (0, 360, 1280, 360)
        vision.find_template.return_value = (None, None)
        vision.find_all_template_centers.return_value = []
        config = Config()
        ev = threading.Event()
        if custom_data is not None:
            strat = CustomArmyStrategy(inp, vision, config, ev, custom_data)
        else:
            strat = TroopSpamStrategy(inp, vision, config, ev, troop_name, 5.0)
        strat._additional_recheck_delay = delay_s
        return strat, inp, vision, ev

    def test_deploy_bar_region_and_skips_greyed_out_slot_for_active_slot(self):
        strat, _, vision, _ = self._make_strategy()
        grey_pt = (320, 640)
        active_pt = (520, 640)
        frame = _make_battle_frame(active_centers=[active_pt], grey_centers=[grey_pt])

        bar_roi = strat._deploy_bar_region(frame)
        self.assertEqual(bar_roi, (0, int(720 * 0.70), 1280, 720 - int(720 * 0.70)))

        vision.find_all_template_centers.return_value = [grey_pt, active_pt]
        found_x, found_y = strat._find_troop_template(frame, 'sneaky.png', is_custom=False)
        self.assertEqual((found_x, found_y), active_pt)

    def test_adaptive_waves_handle_shifted_card_and_stop_immediately_when_depleted(self):
        strat, inp, vision, _ = self._make_strategy()
        first_pos = (360, 640)
        shifted_pos = (280, 640)
        frame1 = _make_battle_frame(active_centers=[first_pos])
        frame2 = _make_battle_frame(active_centers=[shifted_pos])
        frame_done = _make_battle_frame(grey_centers=[shifted_pos])

        # Initial sweep check -> wave 1 post-check (shifted!) -> wave 2 post-check (depleted!) -> pass 2 clean check
        inp.window_service.screenshot.side_effect = [frame1, frame2, frame_done, frame_done]

        def fake_centers(img, tmpl, threshold=0.7, region=None, **kw):
            if tmpl != 'sneaky.png':
                return []
            if img is frame1:
                return [first_pos]
            if img is frame2:
                return [shifted_pos]
            return [shifted_pos]  # greyed out in frame_done

        vision.find_all_template_centers.side_effect = fake_centers

        deployed = strat.recheck_and_deploy_remaining(max_passes=3)
        self.assertTrue(deployed)
        self.assertIsNotNone(strat._initial_deploy_done_at)

        # Card clicks: first_pos once for wave 1, shifted_pos once for wave 2; drops: 14 * 2 = 28
        click_pts = [c.args for c in inp.click.call_args_list]
        self.assertEqual(click_pts.count(first_pos), 1)
        self.assertEqual(click_pts.count(shifted_pos), 1)
        field_drops = [pt for pt in click_pts if pt[1] <= int(720 * 0.74)]
        self.assertEqual(len(field_drops), 28)

    def test_hero_siege_distinct_points_and_respects_custom_toggles(self):
        custom_data = {
            'name': 'Custom Test',
            'deploy_heroes': False,
            'deploy_spells': False,
            'troops': [{'name': 'Valkyrie', 'template': 'valkyrie.png', 'deploy_style': 'four_edge_spam', 'count': 10}],
        }
        strat, inp, vision, _ = self._make_strategy(custom_data=custom_data)
        siege_pt = (640, 640)
        hero_pt = (740, 640)
        spell_pt = (840, 640)
        frame1 = _make_battle_frame(active_centers=[siege_pt, hero_pt, spell_pt])
        frame_done = _make_battle_frame()

        inp.window_service.screenshot.side_effect = [frame1, frame_done, frame_done]

        def fake_centers(img, tmpl, **kw):
            if img is not frame1:
                return []
            return {
                'loglauncher.png': [siege_pt],
                'queen.png': [hero_pt],
                'rage.png': [spell_pt],
            }.get(tmpl, [])

        vision.find_all_template_centers.side_effect = fake_centers

        deployed = strat.recheck_and_deploy_remaining(max_passes=2)
        self.assertTrue(deployed)
        click_pts = [c.args for c in inp.click.call_args_list]
        # Siege deployed strictly as 1 bar click -> 1 spot click; hero & spell toggles False must be skipped
        self.assertEqual(click_pts[0], siege_pt)
        self.assertEqual(len(click_pts), 2)
        self.assertLessEqual(click_pts[1][1], int(720 * 0.72))
        self.assertNotIn(hero_pt, click_pts)
        self.assertNotIn(spell_pt, click_pts)

    def test_deploy_heroes_clicks_bar_then_single_spot_per_unit_in_safe_bounds(self):
        strat, inp, vision, _ = self._make_strategy()
        siege_pt = (600, 640)
        queen_pt = (700, 640)
        king_pt = (800, 640)
        frame = _make_battle_frame(active_centers=[siege_pt, queen_pt, king_pt])
        inp.window_service.screenshot.return_value = frame

        positions = {
            'loglauncher.png': siege_pt,
            'queen.png': queen_pt,
            'king.png': king_pt,
        }
        vision.find_template.side_effect = lambda f, name, **kw: positions.get(name, (None, None))

        # Force config corners with extreme top Y to confirm playable clamp prevents off-screen/bar clicks
        with patch.object(strat.config, 'get_point', side_effect=lambda k: {
            'left': (100, 340), 'top': (640, -50), 'right': (1180, 340), 'bottom': (640, 740)
        }[k]):
            strat.deploy_heroes(frame)

        clicks = [c.args for c in inp.click.call_args_list]
        # Strictly 1 bar click + 1 spot click per unit: Siege (2) + Queen (2) + King (2) = 6 clicks
        self.assertEqual(len(clicks), 6)
        self.assertEqual(clicks[0], siege_pt)
        self.assertIn(clicks[2], (queen_pt, king_pt))
        self.assertIn(clicks[4], (queen_pt, king_pt))
        self.assertNotEqual(clicks[2], clicks[4])
        for spot_x, spot_y in (clicks[1], clicks[3], clicks[5]):
            self.assertGreaterEqual(spot_x, int(round(1280 * 0.06)))
            self.assertLessEqual(spot_x, int(round(1280 * 0.94)) - 1)
            self.assertGreaterEqual(spot_y, int(round(720 * 0.07)))
            self.assertLessEqual(spot_y, int(round(720 * 0.72)))

    def test_troop_spam_safe_drag_bounds_and_gap_before_redeploy(self):
        strat, inp, vision, _ = self._make_strategy()
        strat._initial_redeploy_gap = 2.5
        troop_pt = (260, 640)
        frame = _make_battle_frame(active_centers=[troop_pt])
        inp.window_service.screenshot.return_value = frame
        vision.find_all_template_centers.side_effect = (
            lambda f, tmpl, **kw: [troop_pt] if tmpl == 'sneaky.png' else []
        )

        call_order = []
        with patch('app.core.strategies._load_deploy_zones', return_value=None), \
             patch.object(strat, 'deploy_secondary_troop', side_effect=lambda *a, **kw: call_order.append('secondary')), \
             patch.object(strat, 'deploy_golden_drags_if_present', side_effect=lambda *a, **kw: call_order.append('golden') or False), \
             patch.object(strat, 'deploy_heroes', side_effect=lambda *a, **kw: call_order.append('heroes')), \
             patch.object(strat, 'deploy_spells', side_effect=lambda *a, **kw: call_order.append('spells')), \
             patch.object(strat, '_wait_step', side_effect=lambda ev, s: call_order.append(('gap', s)) or False), \
             patch.object(strat, 'recheck_and_deploy_remaining', side_effect=lambda *a, **kw: call_order.append('recheck') or False), \
             patch.object(strat, 'trigger_pending_abilities', side_effect=lambda *a, **kw: call_order.append('abilities')):
            ok = strat.execute(frame)

        self.assertTrue(ok)
        # All drag points must avoid top HUD and bottom deploy bar
        drag_pts = [c.args for c in inp.mouse_down.call_args_list] + [
            (c.args[2], c.args[3]) for c in inp.human_move.call_args_list
        ]
        self.assertGreaterEqual(len(drag_pts), 5)
        for dx, dy in drag_pts:
            self.assertGreaterEqual(dy, int(round(720 * 0.06)))
            self.assertLessEqual(dy, int(round(720 * 0.73)))

        # Gap of 2.5s must occur strictly after deploying everything and before recheck_and_deploy_remaining
        gap_idx = call_order.index(('gap', 2.5))
        self.assertLess(call_order.index('spells'), gap_idx)
        self.assertLess(gap_idx, call_order.index('recheck'))
        self.assertLess(call_order.index('recheck'), call_order.index('abilities'))

    def test_custom_army_waits_gap_after_deploying_everything_before_recheck(self):
        custom_data = {
            'name': 'Gap Order Test',
            'deploy_heroes': True,
            'deploy_spells': True,
            'troops': [{'name': 'Valkyrie', 'template': 'valkyrie.png', 'deploy_style': 'four_edge_spam', 'count': 4}],
        }
        strat, inp, vision, _ = self._make_strategy(custom_data=custom_data)
        strat._initial_redeploy_gap = 2.5
        troop_pt = (300, 640)
        frame = _make_battle_frame(active_centers=[troop_pt])
        inp.window_service.screenshot.return_value = frame
        vision.find_all_template_centers.side_effect = (
            lambda f, tmpl, **kw: [troop_pt] if tmpl == 'valkyrie.png' else []
        )

        call_order = []
        with patch.object(strat, 'deploy_golden_drags_if_present', side_effect=lambda *a, **kw: call_order.append('golden') or False), \
             patch.object(strat, 'deploy_heroes', side_effect=lambda *a, **kw: call_order.append('heroes')), \
             patch.object(strat, 'deploy_spells', side_effect=lambda *a, **kw: call_order.append('spells')), \
             patch.object(strat, '_wait_step', side_effect=lambda ev, s: call_order.append(('gap', s)) or False), \
             patch.object(strat, 'recheck_and_deploy_remaining', side_effect=lambda *a, **kw: call_order.append('recheck') or False), \
             patch.object(strat, 'trigger_pending_abilities', side_effect=lambda *a, **kw: call_order.append('abilities')):
            ok = strat.execute(frame)

        self.assertTrue(ok)
        self.assertEqual(call_order, ['golden', 'heroes', 'spells', ('gap', 2.5), 'recheck', 'abilities'])

    def test_spells_redeploy_across_core_in_waves_until_depleted(self):
        strat, inp, vision, _ = self._make_strategy()
        spell_pt = (880, 640)
        frame1 = _make_battle_frame(active_centers=[spell_pt])
        frame2 = _make_battle_frame(active_centers=[spell_pt])
        frame_done = _make_battle_frame(grey_centers=[spell_pt])
        inp.window_service.screenshot.side_effect = [frame1, frame2, frame_done, frame_done]

        vision.find_all_template_centers.side_effect = (
            lambda img, tmpl, **kw: [spell_pt] if ((img is frame1 or img is frame2) and tmpl == 'rage.png') else []
        )

        deployed = strat.recheck_and_deploy_remaining(max_passes=2)
        self.assertTrue(deployed)
        click_pts = [c.args for c in inp.click.call_args_list]
        # Each spell drop does strictly 1 bar click + 1 drop click before checking depletion
        self.assertEqual(click_pts[0], spell_pt)
        self.assertEqual(click_pts[2], spell_pt)
        spell_drops = [click_pts[1], click_pts[3]]
        self.assertEqual(len(click_pts), 4)
        self.assertGreater(len(set(spell_drops)), 1)
        dx = spell_drops[1][0] - spell_drops[0][0]
        dy = spell_drops[1][1] - spell_drops[0][1]
        self.assertGreaterEqual((dx * dx + dy * dy) ** 0.5, 115.0)

    def test_delayed_30s_check_skips_before_due_and_runs_once_when_battle_live(self):
        strat, inp, vision, _ = self._make_strategy(delay_s=30.0)
        troop_pt = (400, 640)
        frame_live = _make_battle_frame(active_centers=[troop_pt])
        frame_done = _make_battle_frame(grey_centers=[troop_pt])

        # Not due before 30s
        strat._initial_deploy_done_at = time.time() - 10.0
        self.assertFalse(strat.maybe_run_delayed_recheck())
        self.assertFalse(strat._delayed_recheck_done)

        # Past 30s while battle is live (surrender/endbattle present, no okay/returnhome)
        strat._initial_deploy_done_at = time.time() - 31.0
        inp.window_service.screenshot.side_effect = [frame_live, frame_live, frame_done, frame_done]
        vision.find_template.side_effect = (
            lambda img, tmpl, **kw: (100, 560) if tmpl == 'endbattle.png' else (None, None)
        )
        vision.find_all_template_centers.side_effect = (
            lambda img, tmpl, **kw: [troop_pt] if (img is frame_live and tmpl == 'sneaky.png') else []
        )

        status_msgs = []
        self.assertTrue(strat.maybe_run_delayed_recheck(status_callback=status_msgs.append))
        self.assertTrue(strat._delayed_recheck_done)
        self.assertEqual(status_msgs, ['30s check: verifying leftover troops...', '30s check: leftover units deployed'])

        # Calling a second time must be a no-op
        self.assertFalse(strat.maybe_run_delayed_recheck())

    def test_delayed_30s_check_skips_when_battle_already_finished(self):
        strat, inp, vision, _ = self._make_strategy(delay_s=30.0)
        strat._initial_deploy_done_at = time.time() - 35.0
        frame_ended = _make_battle_frame(active_centers=[(400, 640)])
        inp.window_service.screenshot.return_value = frame_ended
        vision.find_template.side_effect = (
            lambda img, tmpl, **kw: (640, 520) if tmpl == 'okay.png' else (None, None)
        )

        self.assertFalse(strat.maybe_run_delayed_recheck())
        self.assertTrue(strat._delayed_recheck_done)
        inp.click.assert_not_called()

    def test_bot_wait_for_battle_over_triggers_delayed_check(self):
        bot = Bot.__new__(Bot)
        bot.stop_event = threading.Event()
        bot.window = MagicMock()
        bot.vision = MagicMock()
        bot.input = MagicMock()
        bot._three_star_mode = True
        bot.reset_inactivity_timer = MagicMock()
        bot._update_config_size = MagicMock()

        live_frame = _make_battle_frame()
        # Tick 1: battle live (endbattle present) -> triggers 30s check; Ticks 2-4: battle over
        bot.window.screenshot.side_effect = [live_frame, live_frame, live_frame, live_frame]
        bot.vision.find_template.side_effect = [
            (40, 570), (None, None),       # tick 1: live
            (None, None), (None, None),    # tick 2: gone_since started
            (None, None), (None, None),    # tick 3
            (None, None), (None, None),    # tick 4: >= 1.5s gone
        ]

        strat = MagicMock()
        strat._delayed_recheck_done = False
        strat._initial_deploy_done_at = -40.0
        strat._additional_recheck_delay = 30.0
        strat.maybe_run_delayed_recheck.return_value = True

        with patch.object(bot.stop_event, 'wait', return_value=False), \
             patch('time.time', side_effect=[0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 2.0, 2.5]):
            bot._wait_for_battle_over(timeout=10, strategy=strat)

        strat.maybe_run_delayed_recheck.assert_called_once()

    def test_bot_wait_for_battle_end_non_3star_runs_30s_check_before_endbattle(self):
        bot = Bot.__new__(Bot)
        bot.stop_event = threading.Event()
        bot.window = MagicMock()
        bot.vision = MagicMock()
        bot.input = MagicMock()
        bot._three_star_mode = False
        bot._battle_end_delay = 0
        bot.reset_inactivity_timer = MagicMock()

        strat = MagicMock()
        strat._delayed_recheck_done = False
        strat._initial_deploy_done_at = 100.0
        strat._additional_recheck_delay = 30.0
        strat.maybe_run_delayed_recheck.return_value = True

        # Wait slice 1 (until 30s mark) times out without 1-star; then 30s check triggers; slice 2 finds endbattle
        with patch.object(bot, '_wait_for_image', side_effect=[(None, None), (40, 570)]) as mock_wait, \
             patch('time.time', side_effect=[110.0, 110.0, 130.5, 130.5, 131.0]):
            bot._wait_for_battle_end(False, strategy=strat)

        strat.maybe_run_delayed_recheck.assert_called_once()
        self.assertEqual(mock_wait.call_count, 2)
        bot.input.click.assert_called_once_with(40, 570, pause=0.1)

    def test_trigger_pending_abilities_runs_30s_check_during_long_ability_delay(self):
        strat, inp, vision, _ = self._make_strategy(delay_s=0.05)
        strat._initial_deploy_done_at = time.time() - 0.1
        frame_done = _make_battle_frame()
        inp.window_service.screenshot.return_value = frame_done
        vision.find_template.side_effect = (
            lambda img, tmpl, **kw: (100, 560) if tmpl == 'endbattle.png' else (None, None)
        )
        # Hero Queen scheduled 0.08s in the future so trigger_pending_abilities enters wait loop
        strat._pending_hero_abilities = [('queen', 450, 640, None, time.time() + 0.08)]

        strat.trigger_pending_abilities()
        self.assertTrue(strat._delayed_recheck_done)


if __name__ == '__main__':
    unittest.main()
