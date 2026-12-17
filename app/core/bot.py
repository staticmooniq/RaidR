import collections
import time
from app.core.battle_rewards import BattleRewards
import cv2
import numpy as np
import random
import threading
from typing import Callable, List, Optional, Tuple
from app.config import ASPECT_16_10, ASPECT_16_9, Config
from app.core.strategies import AttackStrategy, EdragStrategy, TroopSpamStrategy, _EDRAG_DELAY
from app.core.stuck_brain import StuckScreenBrain
from app.core.unit_tracker import UnitTracker
from app.core.upgrader import AUTO_UPGRADE_MODES, LIVE_UPGRADE_MODES, MODE_OFF, UpgradeAdvisor
from app.core.upgrade_menu import parse_builder_chip
from app.core.village_state import read_hud_triplet_stable, read_village_state, read_village_state_stable
from app.services.attack_tracer import get_attack_tracer
from app.services.input import InputService
from app.services.loot_ocr import LootOCR
from app.services.vision import BOTTOM_HALF_BOT_TEMPLATES, TOP_HALF_BOT_TEMPLATES, VisionService
from app.services.window import WindowService
from app.utils.action_logger import ActionLogger
from app.utils.common import get_template_path
from app.utils.logger import setup_logger
from app.utils.player_list_store import PlayerEntry
from app.utils.profile_settings_store import (
    EARTHQUAKE_METHOD_CURVE,
    load_profile_settings,
    save_profile_settings,
)
logger = setup_logger('BotCore')
_HOME_VILLAGE_BUILDER_TEMPLATES = ('builder.png', 'gbuilder.png')
_WALL_OCR_RETRY_DRAG_BASELINE: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {
    ASPECT_16_9: ((1300, 280), (1300, 830)),
    ASPECT_16_10: ((1300, 280), (1300, 980)) }
_BB_BABY_DRAGON_RECLICK_WAIT = 10
_BB_TROOP_DEPLOY_DELAY_MIN = 0.20
_BB_TROOP_DEPLOY_DELAY_MAX = 0.90
_BB_TROOP_ABILITY_WAIT_MIN = 8.0
_BB_TROOP_ABILITY_WAIT_MAX = 12.5
_BB_RETURN_HOME_TEMPLATE = 'breturnhome.png'
_BB_RETURN_HOME_TEMPLATE_1080P = 'breturnhome1920.png'
_BB_1080P_CAPTURE_SIZE = (1920, 1080)
_BB_1080P_SIZE_TOLERANCE = 40
_BB_TEMPLATE_SUPPRESS_PAD = 0.1
_BB_COPTER_ABILITY_INTERVAL = 20
_BB_HUMAN_CAMERA = True          # random zoom-in / look around / zoom-out before deploying in Builder Base
_BB_CAMERA_LOOKS = (1, 2, 2, 3)  # how many off-centre "looks" to do (picked at random)
_BB_CAMERA_ZOOM_IN = (2, 5)      # wheel notches per look
_BB_CAMERA_OUT_MARGIN = 3        # extra zoom-out notches so the view always ends fully zoomed out
_BB_ELIXIR_CART_COLLECT_EVERY = 8
_BB_WALLS_CHECK_EVERY_BATTLES = 5
_BB_FULL_ELIXIR_CART_TEMPLATES = ('fullecart.png', 'fullecart2.png', 'fullecart3.png')
_BB_COLLECT_TEMPLATE = 'collect.png'
_BB_STAR_BONUS_TEMPLATE = 'bstar.png'
_BB_BATTLE_STAR_TEMPLATE = 'bbstar.png'
_BB_BATTLE_MACHINE_TEMPLATE = 'battlemachine.png'
_BB_FLYING_MACHINE_TEMPLATE = 'flyingmachine.png'
_BB_UNITS_PER_SLOT = {
    'babydragon.png': 1,
    'nightwitch.png': 2,
}
_BB_GOLD_PRIORITISE_MIN_STARS = 3
_BB_TWO_STAR_THRESHOLD = 2        # Extras -> "2 Star": end the battle at this many stars
_BB_SEARCH_CLOUD_TEMPLATES = ('clouds.png', 'bbsearching.png')
_BB_CLOUD_CLEAR_SECONDS = 2.0     # "searching for opponents" clouds must be gone this long before deploying
_ANTI_INACTIVITY_ZOOM_INTERVAL_SECONDS = 120.0  # strictly zoom in/out every 2 minutes
_BB_WALL_SCAN_INTERVAL_SECONDS = 45
_BB_WALL_FAILED_RETRY_SECONDS = 15
_BB_WALL_ADD_TEMPLATE = 'bbwalladd.png'          # enabled "Add Wall" (+1) button in the wall bar
_BB_WALL_REMOVE_TEMPLATE = 'bbwallremove.png'    # "Remove Wall" button in the wall bar
_BB_WALL_GOLD_TEMPLATE = 'bbwallgold.png'        # Builder Gold coin inside the gold Upgrade button
_BB_WALL_ELIXIR_TEMPLATE = 'bbwallelixir.png'    # Builder Elixir drop inside the elixir Upgrade button
_BB_WALL_ADD_CLICK_SECONDS = 0.7                 # settle after each Add Wall tap (cost text redraws)
_BB_WALL_REMOVE_CLICK_SECONDS = 0.60             # settle after Remove Wall tap (cost text redraws)
_BB_WALL_UPGRADE_CLICK_SECONDS = 0.35            # settle before the Upgrade Walls dialog appears
_BB_WALL_PRICE_READ_SETTLE_SECONDS = 0.35        # between two price reads of the same bar
_BB_WALL_OKAY_TIMEOUT_SECONDS = 6.0              # Upgrade Walls dialog -> Okay
_WALL_PRICE_RED_SHARE = 0.2                       # red share of a price box that means "cannot pay"
_BB_WALL_PANEL_SCROLL_STEPS = 24
_BB_WALL_PANEL_WHEEL_CLICKS = 1
_HV_WALL_PANEL_SCROLL_STEPS = 80
_HV_WALL_PANEL_WHEEL_CLICKS = 2
_BB_WALL_BATCH_MAX_ADDS = 24  # Add Wall taps per pass before giving up on both-red (a long stretch of cheap walls)
_BB_WALL_ANCHOR_THRESHOLD = 0.62  # live window renders the bar icons at 0.72-0.78; 0.75 missed them
_BB_WALL_REMOVE_OFFSET_FRAC = 0.162  # Add Wall (lime +1) x minus this = Remove Wall x (same bar row)
_BB_RETURN_HOME_END_BATTLE_RETRIES = 5
# False = hands-off in the HOME VILLAGE ONLY: the bot never taps End Battle / Surrender there.
# It deploys, then waits for that battle to finish (timer, 100%, or you ending it by hand) before
# returning home. Builder Base is untouched. This also fully skips the 1-star post-battle delay
# below, since there's nothing left for it to time -- the bot isn't the one ending the battle.
_AUTO_END_BATTLE = False
_MANUAL_BATTLE_WAIT_SECONDS = 420
_STAR_BONUS_THRESHOLD = 0.75
_TROOP_FAILURE_LIMIT = 4
_TROOP_RETRY_WAIT_SECONDS = 15  # training is instant since the Mar 2025 "Clash Anytime" update — this only lets the UI settle
_RELOAD_GRACE_SECONDS = 180  # let a quick phone check finish before reconnecting over it
_STUCK_BRAIN_TRIGGER_SECONDS = 15.0  # wake offline StuckScreenBrain after 10-20s stall without progress
_WALL_BATCH_MAX_ADDS = 15
_WALL_MENU_SCROLL_STEPS = 8  # OCR positions polled: as-opened + 7 wheel nudges down the list
_WALL_MENU_WHEEL_CLICKS = 2  # ~3-4 rows per nudge; the OCR band spans the whole popup so a nudge cannot jump the Wall row past it
_WALL_ROW_STABLE_TOL = 30  # ref px: max y drift between consecutive frames before the row is trusted for a click
_AUTO_UPGRADE_SCAN_INTERVAL_SECONDS = 600  # full popup scan is OCR-heavy (~15-25s); keep it rare vs the ~35s attack cycle
_IDLE_RECHECK_SECONDS = 300  # while idling (storages full, nothing startable): wake, recover the screen, re-read state
# Loot-tracker plausibility caps per snapshot interval (one battle): a raid tops out
# well under these even with boosts — anything larger is an OCR misread that slipped
# past the ≥0 filter (live repro: "+15.5M elixir" in one battle).
_LOOT_DELTA_MAX_MAIN = 4500000
_LOOT_DELTA_MAX_DARK = 60000
_WALL_MENU_SCROLL_BASELINE: dict[str, tuple[int, int]] = {
    ASPECT_16_9: (1305, 605),
    ASPECT_16_10: (1305, 672) }

class Bot:
    '''Main Bot Logic.'''
    
    def __init__(self):
        self.config = Config()
        self.window = WindowService()
        self.stop_event = threading.Event()
        self.input = InputService(self.window, self.stop_event)
        self.vision = VisionService()
        self._battle_rewards = BattleRewards(self.window, self.input, self.stop_event)
        self.loot_ocr = LootOCR()
        self.running = False
        self._earthquake_method = EARTHQUAKE_METHOD_CURVE
        self._loot_totals = (0, 0, 0)
        self._found_loot_totals = (0, 0, 0)
        self._loot_prev_resources = None
        self._advisor = None
        self._auto_upgrade_last_scan = 0
        self._loot_session_start_mono = 0
        self._loot_callback = None
        self._found_loot_callback = None
        self._trace_next_attack = False
        self._trace_finished_callback = None
        self._trace_started_for_session = False
        self._tracker_callback = None
        self._active_tracker = None
        self._show_live_trackers = False
        self._suppress_loot_negative_error_once = False
        self._stuck_brain = StuckScreenBrain(
            self.window,
            self.input,
            self.vision,
            self.config,
            self.stop_event,
            stuck_trigger_seconds = _STUCK_BRAIN_TRIGGER_SECONDS,
        )

    def _get_stuck_brain(self) -> StuckScreenBrain:
        '''Return the lazy-safe StuckScreenBrain instance (even when Bot.__new__ is used in tests).'''
        brain = getattr(self, '_stuck_brain', None)
        if brain is None:
            brain = StuckScreenBrain(
                self.window,
                self.input,
                self.vision,
                getattr(self, 'config', None),
                self.stop_event,
                stuck_trigger_seconds = _STUCK_BRAIN_TRIGGER_SECONDS,
            )
            self._stuck_brain = brain
        return brain

    def _mark_bot_progress(self) -> None:
        self._get_stuck_brain().mark_progress()

    
    def start(self, method, run_time_minutes, star_bonus = False, status_callback = None, loot_callback = None, multi_run_players = None, ranked_fill = False, upgrade_walls = False, earthquake_method = EARTHQUAKE_METHOD_CURVE, builder_base = False, loot_prioritise = 'both', wall_upgrade_threshold = 0, auto_upgrade = MODE_OFF, reserve_builders = 1, state_callback = None, upgrade_order = None, min_gold = 0, min_elixir = 0, min_dark_elixir = 0, max_next_skips = 50, battle_end_delay = 20, loot_match_condition = 'any', secondary_troop_template = '', secondary_troop_count = 12, two_star_mode = False, custom_strategy_data = None, found_loot_callback = None, trace_next_attack = False, trace_finished_callback = None, **kwargs):
        '''Starts the bot loop. With ``multi_run_players``, runs a full session per enabled player.
        ``run_time_minutes <= 0`` (single Home Village runs only) means UNLIMITED — farm,
        upgrade and idle until the user stops the bot ("run until maxed").'''
        self._status_callback = status_callback
        self._loot_callback = loot_callback
        self._found_loot_callback = found_loot_callback
        self._trace_next_attack = bool(trace_next_attack)
        self._trace_finished_callback = trace_finished_callback
        self._trace_started_for_session = False
        self._state_callback = state_callback
        self._earthquake_method = earthquake_method
        self._custom_strategy_data = custom_strategy_data
        if 'bb_walls_check_every' in kwargs:
            self._bb_walls_check_every = kwargs['bb_walls_check_every']
        if 'bb_return_home_failsafe' in kwargs:
            self._bb_return_home_failsafe = kwargs['bb_return_home_failsafe']
        if 'hv_walls_check_every' in kwargs:
            self._hv_walls_check_every = kwargs['hv_walls_check_every']
        else:
            self._hv_walls_check_every = kwargs.get('wall_check_every', 5)
        if not self.window.find_window():
            raise RuntimeError('Clash of Clans window not found. Please ensure the game is open.')
        self._reset_loot_session()
        self._emit_loot_update()
        self._emit_found_loot_update()
        self.running = True
        self.stop_event.clear()
        self.reset_inactivity_timer()
        self._mark_bot_progress()
        unlimited = not star_bonus and multi_run_players is None and not builder_base and int(run_time_minutes or 0) <= 0
        duration = 900 if star_bonus else (0 if unlimited else max(1, int(run_time_minutes)) * 60)
        mr = multi_run_players is not None
        self._builder_base = builder_base
        self._loot_prioritise = loot_prioritise
        self._bb_two_star_mode = bool(two_star_mode)
        self._wall_upgrade_threshold = max(0, int(wall_upgrade_threshold or 0))
        self._auto_upgrade_mode = auto_upgrade if auto_upgrade in AUTO_UPGRADE_MODES else MODE_OFF
        self._auto_upgrade_last_scan = 0
        # Pretend the last wall pass ran an interval ago so the very first pass always fires
        # (monotonic() is seconds-since-boot on Windows, so a fresh boot used to skip it).
        self._bb_wall_last_scan = time.monotonic() - _BB_WALL_SCAN_INTERVAL_SECONDS
        self._hv_wall_last_scan = time.monotonic() - _BB_WALL_SCAN_INTERVAL_SECONDS
        self._reserve_builders = max(0, int(reserve_builders or 0))
        self._upgrade_order = upgrade_order
        self._advisor = None  # one UpgradeAdvisor per session (it holds execution cooldowns)
        self._min_gold = max(0, int(min_gold or 0))
        self._min_elixir = max(0, int(min_elixir or 0))
        self._min_dark_elixir = max(0, int(min_dark_elixir or 0))
        self._max_next_skips = max(1, int(max_next_skips or 50))
        self._battle_end_delay = max(0, int(battle_end_delay if battle_end_delay is not None else 20))
        self._loot_match_condition = str(loot_match_condition or 'any').strip().lower()
        self._secondary_troop_template = str(secondary_troop_template or '').strip()
        self._secondary_troop_count = max(1, min(100, int(secondary_troop_count or 12)))
        logger.info(f'''Bot started. Method: {method}, Time: {'unlimited' if unlimited else f'{run_time_minutes}m'}, StarBonus: {star_bonus}, MultiRun: {mr}, RankedFill: {ranked_fill}, UpgradeWalls: {upgrade_walls}, WallThreshold: {self._wall_upgrade_threshold}, AutoUpgrade: {self._auto_upgrade_mode}, ReserveBuilders: {self._reserve_builders}, MinGold: {self._min_gold:,}, MinElixir: {self._min_elixir:,}, MinDE: {self._min_dark_elixir:,}, MaxSkips: {self._max_next_skips}, MatchMode: {self._loot_match_condition}, Delay: {self._battle_end_delay}s, Earthquake: {earthquake_method}, BuilderBase: {builder_base}, LootPrioritise: {loot_prioritise}, BBTwoStarMode: {self._bb_two_star_mode}''')
        ActionLogger.get().emit("Bot started. Ready to farm.", detailed=False)

        try:

            if not multi_run_players is None:
                self._ensure_correct_village(builder_base = False)
                queue = [ p for p in multi_run_players if p.enabled ]
                if not queue:
                    raise RuntimeError('Multi-run: no players marked Run')
                for player in queue:
                    self._check_stop()
                    self._switch_account_and_load_home(player.name)
                    self._check_stop()
                    self._run_loop(method, duration, star_bonus, ranked_fill, upgrade_walls)
                    self._check_stop()
                    self._multi_run_builder_base_after_session()
                    self._check_stop()
            elif self._builder_base:  # [recovered: decompiler nested this single-run block inside the multi-run `if`]
                self._ensure_correct_village(builder_base = True)
                self._run_builder_base_loop(duration, star_bonus = star_bonus, upgrade_walls = upgrade_walls)

            else:
                self._ensure_correct_village(builder_base = False)
                self._run_loop(method, duration, star_bonus, ranked_fill, upgrade_walls)
        except InterruptedError:
            logger.info('Bot stopped by user.')
        except Exception as e:
            logger.error(f'''Bot crashed: {e}''', exc_info = True)
            raise
        finally:
            if getattr(self, '_trace_started_for_session', False) and get_attack_tracer().active:
                self._finish_one_shot_trace(reason='session_stopped')
            self.running = False
            self._earthquake_method = EARTHQUAKE_METHOD_CURVE
            logger.info('Bot stopped.')
            ActionLogger.get().emit("Bot stopped.", detailed=False)

    def _finish_one_shot_trace(self, reason: str = 'attack_completed'):
        '''Stop active 1-attack tracer, flush frames/events, and disarm one-shot setting.'''
        tracer = get_attack_tracer()
        out_dir = None
        if tracer.active:
            tracer.record_event('trace_finished', reason=reason)
            out_dir = tracer.stop(wait=True)
            if out_dir is not None:
                logger.info('Attack trace saved to %s (%s)', out_dir, reason)
        was_armed = bool(getattr(self, '_trace_next_attack', False) or getattr(self, '_trace_started_for_session', False))
        self._trace_next_attack = False
        try:
            profile = load_profile_settings()
            if getattr(profile, 'trace_next_attack', False):
                profile.trace_next_attack = False
                save_profile_settings(profile)
        except Exception:
            logger.warning('Failed to disarm trace_next_attack setting', exc_info=True)
        cb_trace = getattr(self, '_trace_finished_callback', None)
        if was_armed and cb_trace:
            try:
                cb_trace()
            except Exception:
                logger.warning('trace_finished_callback failed', exc_info=True)
        return out_dir

    
    def stop(self):
        '''Signals the bot to stop.'''
        self.running = False
        self.stop_event.set()

    
    def _reset_loot_session(self):
        '''Reset counters for a new :meth:`start` — no disk persistence.'''
        self._loot_totals = (0, 0, 0)
        self._found_loot_totals = (0, 0, 0)
        self._loot_prev_resources = None
        self._advisor = None
        self._auto_upgrade_last_scan = 0
        self._loot_session_start_mono = time.monotonic()
        self._suppress_loot_negative_error_once = False
        self._last_hud_triplet = None
        self._gold_pinned = False
        self._elixir_pinned = False

    
    def _emit_loot_update(self):
        cb = self._loot_callback
        if not cb:
            return None
        (g, el, de) = self._loot_totals
        elapsed = max(0, time.monotonic() - float(self._loot_session_start_mono))
        cb(g, el, de, elapsed)

    def _emit_found_loot_update(self):
        cb = getattr(self, '_found_loot_callback', None)
        if not cb:
            return None
        (g, el, de) = getattr(self, '_found_loot_totals', (0, 0, 0))
        cb(int(g), int(el), int(de))

    def _record_found_loot(self, gold: int, elixir: int, de: int):
        '''Accumulate plausibly-bounded loot offered on an accepted base and notify UI.'''
        g = max(0, int(gold or 0))
        e = max(0, int(elixir or 0))
        d = max(0, int(de or 0))
        if g > _LOOT_DELTA_MAX_MAIN:
            g = 0
        if e > _LOOT_DELTA_MAX_MAIN:
            e = 0
        if d > _LOOT_DELTA_MAX_DARK:
            d = 0
        (fg, fe, fd) = getattr(self, '_found_loot_totals', (0, 0, 0))
        self._found_loot_totals = (fg + g, fe + e, fd + d)
        self._emit_found_loot_update()
        tracer = get_attack_tracer()
        if tracer.active:
            tracer.record_event('raid_loot_accepted', gold=g, elixir=e, de=d)

    
    def _loot_snapshot_before_attack(self):
        '''
On home: OCR top‑right HUD, diff vs previous snapshot, accumulate non‑negative deltas,
refresh the baseline.

Called before wall upgrades (when storages full) **and** immediately before tapping
Attack so post‑raid gains are recorded **before** wall spend can make the next snapshot
look like a decrease on every resource vs that baseline (which would skip the add).

When deltas vs the previous snapshot are not all non-negative, session totals are not
incremented unless ``_suppress_loot_negative_error_once`` suppresses one skip (set after
wall upgrades for the first pre-Attack snapshot that would otherwise count as an error).
'''
        # Consecutive-frame agreement: single HUD reads get corrupted by animations
        # (live repro: elixir "115M" — an upward misread passes the ≥0 filter and
        # poisons the session totals). No stable read this cycle → just skip.
        triplet = self._read_hud_triplet_stable()
        if triplet is None:
            logger.debug('Loot tracker: no stable HUD read this cycle')
            self._emit_loot_update()
            return None
        self._last_hud_triplet = triplet
        (cur_g, cur_el, cur_de) = triplet
        prev = self._loot_prev_resources
        # Cap detection without TH-specific numbers: at a TRUE cap, consecutive
        # stable pre-attack reads pin to the identical value (raids refill the
        # entry fee back to cap); below cap every battle moves the number. The
        # full-storage icons fire from ~85% up, so they alone must not idle the
        # bot away from real remaining headroom.
        if prev is not None:
            self._gold_pinned = cur_g == prev[0]
            self._elixir_pinned = cur_el == prev[1]
        skipped_due_to_negative_delta = False
        if not prev is None:
            (lg, le, ld) = prev
            dg = cur_g - lg
            d_el = cur_el - le
            d_de = cur_de - ld
            if dg >= 0 and d_el >= 0 and d_de >= 0:
                if dg <= _LOOT_DELTA_MAX_MAIN and d_el <= _LOOT_DELTA_MAX_MAIN and d_de <= _LOOT_DELTA_MAX_DARK:
                    (tg, te, td) = self._loot_totals
                    self._loot_totals = (tg + dg, te + d_el, td + d_de)
                    logger.info('Loot tracker: +%s / +%s / +%s (G/E/DE) → session %s / %s / %s', dg, d_el, d_de, self._loot_totals[0], self._loot_totals[1], self._loot_totals[2])
                else:
                    # One battle cannot earn this much — an OCR misread slipped through.
                    logger.warning('Loot tracker: implausible gain +%s/+%s/+%s discarded (OCR misread); baseline refreshed', dg, d_el, d_de)
            else:
                skipped_due_to_negative_delta = True
                logger.warning('Loot tracker: negative delta — previous gold/elixir/dark=%s/%s/%s current read=%s/%s/%s', lg, le, ld, cur_g, cur_el, cur_de)
        self._loot_prev_resources = triplet
        self._emit_loot_update()
        if skipped_due_to_negative_delta:
            if self._suppress_loot_negative_error_once:
                self._suppress_loot_negative_error_once = False
                return None
            return None
        self._suppress_loot_negative_error_once = False

    
    def reset_inactivity_timer(self):
        """Reset the inactivity keep-alive timer so the 2-minute countdown starts fresh."""
        self._last_anti_inactivity_zoom = time.monotonic()

    def maybe_anti_inactivity_zoom(self, force = False):
        """Strictly zoom in randomly and out every 2 minutes to prevent inactivity timeout.
        
        Paused during battles and troop deployment to prevent camera movements from interfering
        with troop placement or timing.
        """
        if not force:
            if getattr(self, '_in_battle', False) or getattr(self, '_is_deploying', False):
                return
        now = time.monotonic()
        if force or (now - getattr(self, '_last_anti_inactivity_zoom', 0) >= _ANTI_INACTIVITY_ZOOM_INTERVAL_SECONDS):
            try:
                self.input.anti_inactivity_zoom()
            except Exception:
                logger.warning('Anti-inactivity zoom failed', exc_info = True)
            self._last_anti_inactivity_zoom = time.monotonic()


    def _check_stop(self):
        self.maybe_anti_inactivity_zoom()
        if self.stop_event.is_set():
            raise InterruptedError('Bot stopped by user')

    
    def _update_config_size(self, frame):
        '''Reload aspect profile if screenshot size implies a different template folder.'''
        self.config.set_target_size_from_frame(frame)

    
    def _scroll_point(self):
        '''Scroll anchor in authoring space [1000,1000]; scaled to current capture.'''
        (x, y) = self.config.scale_point([
            1000,
            1000])
        return (x, y)

    
    def _nudge_view_to_reveal_attack(self):
        '''Click ``empty`` (``data.json``) and scroll at anchor to nudge village until Attack is findable.'''
        self.input.click(pause = 0.15, *self.config.get_point('empty'))
        self.input.scroll(*self._scroll_point(), 5)

    
    def _find_home_village_builder(self, frame, region):
        for name in _HOME_VILLAGE_BUILDER_TEMPLATES:
            (x, y) = self.vision.find_template(frame, name, region = region)
            if not x:
                continue
            return (x, y)
        return (None, None)

    
    def _wall_menu_drag_to_bottom(self):
        '''Drag the builder upgrade list to its bottom so ``Wall`` (list end) is revealed.

Touch-style swipe up: click low in the list, drag to the top, release — the reverse of
the old wheel scroll. Baseline coords are scaled via :meth:`Config.scale_point`. Dragging
past the bottom is a harmless no-op, so this can be called repeatedly.
'''
        pair = _WALL_OCR_RETRY_DRAG_BASELINE.get(self.config.aspect_key)
        if pair is None:
            logger.warning('wall menu drag: unknown aspect %r; skipping drag', self.config.aspect_key)
            return None
        (top_ref, bottom_ref) = pair
        top = self.config.scale_point([
            top_ref[0],
            top_ref[1]])
        bottom = self.config.scale_point([
            bottom_ref[0],
            bottom_ref[1]])
        (x_top, y_top) = (int(top[0]), int(top[1]))  # [recovered: pycdc reversed STORE_FAST_STORE_FAST pairs]
        (x_bot, y_bot) = (int(bottom[0]), int(bottom[1]))
        self.input.move(x_bot, y_bot)
        self.input.mouse_down(x_bot, y_bot)
        
        try:
            self.input.human_move(x_bot, y_bot, x_top, y_top, duration = 0.5)
            self.input.mouse_up(x_top, y_top)
            return None
        except:
            self.input.mouse_up(x_top, y_top)


    
    def _wall_menu_drag_retry_nudge(self):
        '''Vertical drag in the builder list when ``wall`` OCR misses (~0.5s eased move + hold pause).'''
        pair = _WALL_OCR_RETRY_DRAG_BASELINE.get(self.config.aspect_key)
        if pair is None:
            logger.warning('wall OCR retry drag: unknown aspect %r; skipping drag', self.config.aspect_key)
            return None
        (p1_ref, p2_ref) = pair
        p1 = self.config.scale_point([
            p1_ref[0],
            p1_ref[1]])
        p2 = self.config.scale_point([
            p2_ref[0],
            p2_ref[1]])
        (x1, y1) = (int(p1[0]), int(p1[1]))  # [recovered: pycdc reversed STORE_FAST_STORE_FAST pairs]
        (x2, y2) = (int(p2[0]), int(p2[1]))
        self.input.move(x1, y1)
        self.input.mouse_down(x1, y1)
        
        try:
            self.input.human_move(x1, y1, x2, y2, duration = 0.5)
            if self.stop_event.wait(0.3):
                self.input.mouse_up(x2, y2)
                return None
            self.input.mouse_up(x2, y2)
            return None
        except:
            self.input.mouse_up(x2, y2)


    
    def _find_wall_row_once(self):
        '''One fresh screenshot → Wall label OCR, both polarities (dark popup text first).'''
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        # Blob filter kills the small label glyphs at this capture size (live A/B:
        # 0/83 hits with filter, 14/83 without), keep it off.
        for white in (False, True):
            pt = VisionService.find_wall_labels_top_center_ocr(frame, white_text = white, cc_filter_blobs = False)
            if pt:
                return pt
        return None


    def _wall_menu_scroll_point(self):
        '''Wheel target inside the builder popup body (authoring space, per aspect).'''
        ref = _WALL_MENU_SCROLL_BASELINE.get(self.config.aspect_key)
        if ref is None:
            ref = _WALL_MENU_SCROLL_BASELINE[ASPECT_16_10]
        (x, y) = self.config.scale_point([
            ref[0],
            ref[1]])
        return (int(x), int(y))


    def _should_upgrade_walls(self):
        '''True when a full-storage hero-bar icon shows, or HUD gold/elixir is at/above the configured threshold.'''
        frame = self.window.screenshot()
        if frame is None:
            return False
        self._update_config_size(frame)
        (gx, gy) = VisionService.find_active_hgoldfull(frame)
        (ex, ey) = VisionService.find_active_helixirfull(frame)
        if gx is not None or ex is not None:
            logger.info('Wall upgrades: full-storage icon detected')
            return True
        threshold = int(getattr(self, '_wall_upgrade_threshold', 0) or 0)
        if threshold <= 0:
            return False
        groups = VisionService.extract_top_right_hud_numbers(frame, panel_open = self._panel_docked(frame))
        triplet = VisionService.parse_hud_resources_triplet(groups)
        if triplet is None:
            return False
        (gold, elixir, _) = triplet
        if gold >= threshold or elixir >= threshold:
            logger.info('Wall upgrades: loot gold=%s elixir=%s reached threshold %s', gold, elixir, threshold)
            return True
        return False


    def _deselect_wall_ui(self):
        '''Tap empty ground to close the wall selection bar / gem dialog remnants. The wall
bar has no X button — while it is open, the next tap anywhere is swallowed by the
deselect, which would eat the upcoming Attack click.'''
        self._dismiss_open_popup()
        self.input.click(pause = 0.3, *self.config.get_point('empty'))


    def _maybe_upgrade_walls(self, upgrade_walls, force = False):
        '''Home Village wall upgrades between battles (Modes -> Upgrade walls). Rate-limited unless forced.'''
        if not upgrade_walls:
            return None
        now = time.monotonic()
        if not force and now - getattr(self, '_hv_wall_last_scan', 0) < _BB_WALL_SCAN_INTERVAL_SECONDS:
            return None

        # Look for 4 brief seconds for the build button before attempting wall upgrades
        bx, by = self._bb_wait_for_build_button(timeout = 4.0)
        if not bx:
            logger.info('Home Village walls: Build button not visible within 4s — village not settled, skipping this pass')
            return None

        cb = getattr(self, '_status_callback', None)
        if cb:
            cb('Upgrading Home Village walls...')

        # Primary: Elixir (to save Gold for attack search fee); Secondary: Gold
        primary_res = 'elixir'
        secondary_res = 'gold'

        upgraded_any = False
        try:
            # Pass 1: Try primary resource (Elixir, or fallback to Gold if Elixir not affordable)
            self._bb_wall_other_resource_affordable = False
            upgraded_1 = self._upgrade_walls_from_build_panel(village = 'home', preferred_resource = primary_res) is True
            if upgraded_1:
                upgraded_any = True
                logger.info('Home Village walls: Pass 1 completed (%s)', primary_res)

            # Pass 2: If both resources were affordable on initial read, upgrade secondary resource too!
            if getattr(self, '_bb_wall_other_resource_affordable', False):
                self._check_stop()
                if self.stop_event.wait(1.5):
                    return None
                try:
                    self._bb_deselect_wall_ui()
                    self._bb_close_build_panel()
                except Exception:
                    pass
                logger.info('Home Village walls: Pass 2 starting for %s (both resources available)', secondary_res)
                upgraded_2 = self._upgrade_walls_from_build_panel(village = 'home', preferred_resource = secondary_res) is True
                if upgraded_2:
                    upgraded_any = True
                    logger.info('Home Village walls: Pass 2 completed (%s)', secondary_res)
        except InterruptedError:
            raise
        except Exception:
            logger.warning('Home Village walls: pass failed; continuing the farm loop', exc_info = True)
        finally:
            try:
                self._bb_deselect_wall_ui()
                self._bb_close_build_panel()
            except InterruptedError:
                raise
            except Exception:
                logger.warning('Home Village walls: cleanup failed; continuing the farm loop', exc_info = True)

        now = time.monotonic()
        self._hv_wall_last_scan = now if upgraded_any else now - _BB_WALL_SCAN_INTERVAL_SECONDS + _BB_WALL_FAILED_RETRY_SECONDS
        if upgraded_any:
            logger.info('Home Village walls: batch completed')
        return upgraded_any


    def _maybe_auto_upgrade(self, force = False):
        '''Interval-gated builder-popup scan + upgrade decision/execution (see
        UpgradeAdvisor). ``force=True`` bypasses the interval (used at session start,
        after wall checks, or when storages fill up). Linked to the build button to ensure
        the village is settled and free of dialogs before opening the builder menu.'''
        mode = getattr(self, '_auto_upgrade_mode', MODE_OFF)
        if mode == MODE_OFF:
            return None
        now = time.monotonic()
        # Responsive interval: 120s (2m) instead of 600s
        interval = 120.0
        if not force and now - getattr(self, '_auto_upgrade_last_scan', 0) < interval:
            return None

        # 1. Settlement Check: Ensure home village is settled and free of popups via build button
        bx, by = self._bb_wait_for_build_button(timeout = 3.5)
        if not bx:
            logger.info('Auto-upgrade (%s): build button not visible — screen not settled, skipping', mode)
            return None

        # 2. Fast Builder Pre-Check: Do not open 20s popup if all builders are busy/reserved
        frame = self.window.screenshot()
        if frame is not None and frame.size:
            self._update_config_size(frame)
            chip = parse_builder_chip(frame)
            reserve = getattr(self, '_reserve_builders', 1)
            if chip is not None and chip[0] <= reserve and mode in LIVE_UPGRADE_MODES:
                logger.info('Auto-upgrade (%s): all builders busy or reserved (%d/%d free, reserve=%d) — skipping popup scan',
                            mode, chip[0], chip[1], reserve)
                self._emit_state(note = f'builders busy ({chip[0]}/{chip[1]} free, reserve {reserve})', builders = chip)
                self._auto_upgrade_last_scan = now
                return None

        self._auto_upgrade_last_scan = now
        try:
            if getattr(self, '_advisor', None) is None:
                self._advisor = UpgradeAdvisor(self.window, self.input, self.vision, self.config, self.stop_event)
            result = self._advisor.run_pass(mode, reserve_builders = getattr(self, '_reserve_builders', 1),
                                            order = getattr(self, '_upgrade_order', None))
            cb = getattr(self, '_status_callback', None)
            if cb and result is not None and result.pick is not None:
                cb(f'''Upgrades: {result.note}''')
            self._emit_state(note = result.note if result else None,
                             builders = result.scan.chip if result and result.scan else None)
            return result
        except InterruptedError:
            raise
        except Exception:
            logger.warning('Auto-upgrade pass failed; continuing farm loop', exc_info = True)
            return None

    def _emit_state(self, state = None, builders = None, lab = None, storages = None, note = None):
        '''Push a live-state update to the UI panel (best-effort, never raises).'''
        cb = getattr(self, '_state_callback', None)
        if not cb:
            return None
        try:
            cb({ 'state': state, 'builders': builders, 'lab': lab, 'storages': storages, 'note': note })
        except Exception:
            logger.debug('State callback failed', exc_info = True)

    def _read_state_stable(self, attempts = 3):
        def _capture():
            frame = self.window.screenshot()
            if frame is not None and frame.size:
                self._update_config_size(frame)
            return frame
        return read_village_state_stable(_capture, self.stop_event.wait, attempts)

    def _read_hud_triplet_stable(self):
        def _capture():
            frame = self.window.screenshot()
            if frame is not None and frame.size:
                self._update_config_size(frame)
                # Panel state belongs to the frame itself — the loot tracker's stable-read
                # loop reuses whatever the last captured frame decided.
                self._last_panel_docked = self._panel_docked(frame)
            return frame
        return read_hud_triplet_stable(_capture, self.stop_event.wait, panel_getter = (lambda: getattr(self, '_last_panel_docked', False)))

    @staticmethod
    def _fmt_resource(value):
        value = int(value)
        if value >= 1000000:
            return f'''{value / 1000000:.1f}M'''
        if value >= 10000:
            return f'''{value / 1000:.0f}k'''
        return str(value)

    def _emit_village_state(self, state, mode_label):
        if state is None:
            return None
        # Storages field: real OCR'd amounts (from the last stable loot snapshot) plus
        # the game's bar-fill flags. The flat-swatch "full" templates fire from ~90%
        # up, so they are labeled "~full", never "full".
        flags = []
        if state.gold_full:
            flags.append('gold ~full')
        if state.elixir_full:
            flags.append('elixir ~full')
        triplet = getattr(self, '_last_hud_triplet', None)
        if triplet is not None:
            storages = f'''{self._fmt_resource(triplet[0])} / {self._fmt_resource(triplet[1])} / {self._fmt_resource(triplet[2])}'''
            if flags:
                storages += f''' ({', '.join(flags)})'''
        else:
            storages = ', '.join(flags) if flags else 'filling'
        self._emit_state(state = mode_label, builders = state.builders, lab = state.lab, storages = storages)

    _STATE_CACHE_TTL_SECONDS = 30.0

    def _village_state_for_cycle(self, frame):
        '''Village-state read for the farm cycle (idle gate). ``read_village_state`` is an
        OCR pass over the home HUD chips, and it used to run in full on EVERY cycle right
        after Return Home — a large chunk of the post-battle pause when auto-upgrade is
        enabled. Between two cycles nothing changes in this state unless the upgrader ran,
        so a 30s cache (invalidated whenever ``_auto_upgrade_last_scan`` moves) serves it.'''
        now = time.monotonic()
        key = (now, getattr(self, '_auto_upgrade_last_scan', 0))
        cached = getattr(self, '_village_state_for_cycle_cache', None)
        if cached is not None and (now - cached[0]) < self._STATE_CACHE_TTL_SECONDS and cached[1] == key[1]:
            return cached[2]
        state = read_village_state(frame)
        self._village_state_for_cycle_cache = (now, key[1], state)
        return state

    def _maybe_idle(self, deadline):
        '''The "run until maxed" idle gate. When both main storages are full and a
        forced upgrade pass could not spend anything, attacking earns nothing — wait
        in place (game session kept alive via recovery on each wake) until a builder
        frees up or loot is spent, instead of stopping or attacking pointlessly.

        Dark elixir has no full-storage indicator; while gold/elixir still have room
        the normal farm loop is what fills DE. Pet House state is invisible on the
        home screen (no HUD chip, no builder-popup row — verified live), so pets are
        the user's manual job and never block idling; the status line calls out an
        idle LAB so research (also manual for now) is never silently forgotten.'''
        if getattr(self, '_auto_upgrade_mode', MODE_OFF) not in LIVE_UPGRADE_MODES:
            return None
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        state = self._village_state_for_cycle(frame)
        self._emit_village_state(state, 'farming')
        if state is None:
            return None
        reserve = getattr(self, '_reserve_builders', 1)
        free = state.free_builders
        # Spend eagerly: ANY full storage with a spare builder is money leaking (live
        # pain: Grand Warden started with elixir, then the free builder sat next to a
        # full gold storage for 10 minutes waiting on the interval pass).
        eager = free is not None and free > reserve and (state.gold_full or state.elixir_full)
        if not state.storages_full and not eager:
            return None
        if not state.storages_full:
            # Eager-only trigger: rate-limit so a full-gold stretch with nothing
            # startable does not burn a ~20s scan every battle cycle.
            now = time.monotonic()
            if now - getattr(self, '_eager_spend_last', 0) < 180:
                return None
            self._eager_spend_last = now
        logger.info('Idle gate: spend burst (%s) — forcing upgrade passes', state.summary())
        # Burn through candidates NOW instead of one per 5-minute wake: every failed
        # pick lands on cooldown so each retry reaches the next candidate, and every
        # SUCCESS frees loot but may leave another builder idle — keep going until
        # nothing is pickable or the attempts are spent.
        for _attempt in range(5):
            result = self._maybe_auto_upgrade(force = True)
            if result is None:
                break  # scan preconditions failed
            if result.pick is None and not result.collecting:
                break  # genuinely nothing pickable remains (a collect pass is not a verdict)
        self._village_state_for_cycle_cache = None  # burst may have freed loot — post-burst re-read must be fresh
        state = self._read_state_stable()
        if state is None or not state.storages_full:
            return None
        if not (getattr(self, '_gold_pinned', False) and getattr(self, '_elixir_pinned', False)):
            # Icons say ~full but the values are still moving — real headroom remains
            # (live: idled at 18M/21M gold, wasting ~3M of farmable gold). Keep
            # farming until both numbers pin at their caps.
            logger.info('Idle gate: storages ~full but still filling (gold pinned=%s, elixir pinned=%s) — farming on', getattr(self, '_gold_pinned', False), getattr(self, '_elixir_pinned', False))
            return None
        reserve = getattr(self, '_reserve_builders', 1)
        cb = getattr(self, '_status_callback', None)
        logger.info('Idle gate: nothing startable with storages full (%s) — pausing attacks, rechecking every %ds', state.summary(), _IDLE_RECHECK_SECONDS)
        while True:
            self._check_stop()
            if deadline and time.time() >= deadline:
                return None
            msg = f'''Idling — {state.summary() if state else 'state unreadable'}; recheck in {_IDLE_RECHECK_SECONDS // 60}m'''
            if state is not None and state.lab_idle:
                msg += ' — LAB IS IDLE: start a research!'
            if cb:
                cb(msg)
            self._emit_village_state(state, 'idling')
            if self.stop_event.wait(_IDLE_RECHECK_SECONDS):
                return None
            # The game disconnects after a few idle minutes — recovery clicks Reload
            # (after its own grace period) and walks back to the home screen.
            self._home_screen_recovery()
            self._mark_bot_progress()
            state = self._read_state_stable()
            if state is None:
                continue
            if not state.storages_full:
                if state.builders is None:
                    # Unreadable builder chip = probably not a clean home frame (mid-
                    # recovery, reload dialog) — the missing full-icons prove nothing.
                    # Stay idle; the next wake re-reads (live repro: one wake exited on
                    # "builders ? free, storages filling" right after a disconnect).
                    logger.info('Idle: degraded read (%s) — staying idle', state.summary())
                    continue
                logger.info('Idle over: storages have room again (%s)', state.summary())
                break
            free = state.free_builders
            if free is not None and free > reserve:
                logger.info('Idle over: %d builder(s) free (%s)', free, state.summary())
                break
        self._auto_upgrade_last_scan = 0  # resume with an immediate scan so the freed builder is used
        self._mark_bot_progress()
        if cb:
            cb('Resuming — ' + state.summary())
        self._emit_village_state(state, 'farming')


    def _upgrade_walls_pick_resource_and_okay(self):
        '''Fresh frame → click an affordable resource slot → Okay. If neither resource can pay, close the popup instead (never confirm a red cost).'''
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        pair = VisionService.upgrade_cost_redness_by_resource_icons(frame)
        for _ in range(2):
            if pair.gold.cost_roi_xywh or pair.elixir.cost_roi_xywh:
                break
            # The popup re-renders for a beat after the last add click and the cost buttons
            # can miss the template match — settle and re-read before giving up.
            if self.stop_event.wait(0.4):
                return None
            frame = self.window.screenshot()
            if frame is None:
                return None
            self._update_config_size(frame)
            pair = VisionService.upgrade_cost_redness_by_resource_icons(frame)
        picked = False
        # cost_roi_xywh None means the cost text could not be measured — never click a slot
        # on a blind reading (an unaffordable click opens the buy-with-gems dialog).
        # Elixir first: attacking costs GOLD (Find a Match entry fee), so spend elixir on
        # walls whenever it can pay and keep gold for matchmaking.
        if pair.elixir.redness < 0.2 and pair.elixir.cost_roi_xywh and pair.elixir.center:
            logger.info('Wall upgrade: paying with elixir (redness %.2f)', pair.elixir.redness)
            self.input.click(pause = 0.3, *pair.elixir.center)
            picked = True
        elif pair.gold.redness < 0.2 and pair.gold.cost_roi_xywh and pair.gold.center:
            logger.info('Wall upgrade: paying with gold (redness %.2f)', pair.gold.redness)
            self.input.click(pause = 0.3, *pair.gold.center)
            picked = True
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        if not picked:
            logger.info('Wall upgrade: no affordable resource slot (gold %.2f, elixir %.2f) — dismissing without confirming', pair.gold.redness, pair.elixir.redness)
            if not pair.gold.cost_roi_xywh and not pair.elixir.cost_roi_xywh:
                try:
                    import time as _time
                    import cv2 as _cv2
                    from app.utils.common import get_user_app_data_dir
                    dbg = get_user_app_data_dir() / 'debug'
                    dbg.mkdir(parents = True, exist_ok = True)
                    path = dbg / f'''wallfail_{int(_time.time())}.jpg'''
                    _cv2.imwrite(str(path), frame, [_cv2.IMWRITE_JPEG_QUALITY, 88])
                    logger.info('Wall upgrade: confirm-time frame saved to %s', path)
                except Exception:
                    logger.debug('Wall upgrade: debug frame dump failed', exc_info = True)
            self._deselect_wall_ui()
            return None
        (ox, oy) = self.vision.find_template(frame, 'okay.png')
        if not ox:
            # New-UI "Upgrade Walls" dialog (same one Builder Base shows): green Okay.
            (ox, oy) = self.vision.find_template(frame, 'wallokay.png')
        if ox:
            self.input.click(ox, oy, pause = 0.3)
            logger.info('Wall upgrade batch confirmed')

    
    def _upgrade_walls(self):
        '''Home Village wall upgrade: delegates directly to modern build-panel engine.'''
        return self._upgrade_walls_from_build_panel(village = 'home')

    
    def _handle_chest_claim_on_frame(self, frame):
        '''If a Star Bonus / chest Claim or Continue button is visible, click it and tap through.'''
        if frame is None:
            return False
        for tmpl in ('starbonus_claim.png', 'chestclaim.png', 'claim_btn.png', 'chestcontinue.png'):
            if not get_template_path(tmpl).is_file():
                continue
            (x, y) = self.vision.find_template(frame, tmpl)
            if not x:
                continue
            if tmpl in ('starbonus_claim.png', 'chestclaim.png'):
                logger.info('Home Village: %s detected — clicking Claim and opening chest', tmpl)
                self.input.click(x, y, pause = 0.4)
                self._tap_empty_until_chest_continue()
            elif tmpl == 'claim_btn.png':
                logger.info('Home Village: claim_btn.png detected — clicking Claim')
                self.input.click(x, y, pause = 0.6)
                after = self.window.screenshot()
                if after is not None and not self.vision.find_template(after, 'attack.png')[0]:
                    self._tap_empty_until_chest_continue()
            else:
                logger.info('Home Village: chestcontinue.png detected — clicking Continue')
                self.input.click(x, y, pause = 0.25)
            return True
        return False

    def _dismiss_okay_or_exit_on_frame(self, frame):
        '''If ``okay.png``, ``exit.png``, or a known dialog-specific control is visible,
        click it. Returns True if dismissed. The Daily Reward popup (blocked the bot a
        whole night) must be CLAIMED before its X works ("Claim reward first!"), so the
        green Claim button outranks its grey X; both have their own art (exit.png does
        not match).'''
        if self._handle_chest_claim_on_frame(frame):
            return True
        names = ['okay.png', 'exit.png']
        for extra in ('claim_btn.png', 'dailyreward_x.png', 'needgold_x.png'):
            if get_template_path(extra).exists():
                names.append(extra)
        for name in names:
            (x, y) = self.vision.find_template(frame, name)
            if not x:
                continue
            self.input.click(x, y, pause = 0.15)
            return True
        return False

    
    def _wait_for_attack_with_nudge(self, timeout = 10, error = True):
        '''Poll bottom-half ``attack.png``; dismiss ``okay`` / ``exit`` popups first; else empty + scroll.'''
        start = time.time()
        next_capital_scan = 0.0
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return (None, None)
                continue
            self._update_config_size(frame)
            if self._dismiss_okay_or_exit_on_frame(frame):
                if self.stop_event.wait(0.25):
                    return (None, None)
                continue
            now = time.monotonic()
            if now >= next_capital_scan:
                next_capital_scan = now + 1.5
                (chx, chy) = self._find_capital_return_home_button(frame)
                if chx:
                    logger.info('Attack wait: Capital screen detected â€” clicking Return Home')
                    self.input.click(chx, chy, pause = 0.3)
                    if self.stop_event.wait(0.5):
                        return (None, None)
                    continue
            (sx, sy) = self.vision.find_template(frame, 'surrender.png')
            if sx:
                # We are inside a live battle — nudge clicks would deploy troops. Bail out and
                # let _home_screen_recovery surrender/return-home.
                logger.warning('Attack wait: live battle detected (surrender visible) — leaving it to recovery')
                return (None, None)
            search_region = self._search_region_for_template(frame, 'attack.png', None, None, 200)
            (ax, ay) = self.vision.find_template(frame, 'attack.png', region = search_region)
            if ax:
                self._mark_bot_progress()
                return (ax, ay)
            self._nudge_view_to_reveal_attack()
            if self.stop_event.wait(0.35):
                return (None, None)
        if error:
            logger.warning('Timeout waiting for attack.png')  # [recovered: decompiler misnested this inside the loop — it spammed once per poll]
        return (None, None)

    
    def _run_loop(self, method_id, duration_seconds, star_bonus = False, ranked_fill = False, upgrade_walls = False):
        start_time = time.time()
        if self.stop_event.wait(0.25):
            return None
        frame = self.window.screenshot()
        self._update_config_size(frame)
        empty_pt = self.config.get_point('empty')
        self.input.click(pause = 0.12, *empty_pt)
        self.input.scroll(*self._scroll_point(), 20)
        delay = random.uniform(0.08, 0.2)
        if self.stop_event.wait(delay):
            return None
        if star_bonus and self._is_star_bonus_claimed():
            logger.info('Star bonus mode: no star bonus template matched on home — nothing to collect. Finishing without attacks.')
            return None
        # duration_seconds == 0 → unlimited ("run until maxed"): only the user's Stop
        # ends the session; full storages park the loop in _maybe_idle instead.
        deadline = start_time + duration_seconds if duration_seconds else None
        battle_count = 0
        # Initial settlement check only if Attack button is not already visible
        already_home = False
        cur_home = self.window.screenshot()
        if cur_home is not None:
            self._update_config_size(cur_home)
            ax, _ = self.vision.find_template(cur_home, 'attack.png', region=VisionService.bottom_half_region(cur_home))
            already_home = bool(ax)
        if not already_home:
            self._bb_wait_for_build_button(timeout = 2.0)
        if upgrade_walls:
            logger.info('Home Village: initial check for wall upgrades before battle loop')
            self._maybe_upgrade_walls(upgrade_walls, force = True)
        self._maybe_auto_upgrade(force = True)
        self._maybe_idle(deadline)
        self._mark_bot_progress()
        cb = getattr(self, '_status_callback', None)
        troop_failures = 0
        while deadline is None or time.time() < deadline:
            self._check_stop()
            if self._get_stuck_brain().is_stuck():
                logger.info('Home Village: %.0fs without progress — checking stuck-screen brain', self._get_stuck_brain().elapsed_without_progress())
                self._recover_stuck_screen()
            tracer = get_attack_tracer()
            trace_this_raid = (
                bool(getattr(self, '_trace_next_attack', False))
                and not bool(getattr(self, '_trace_started_for_session', False))
            )
            if trace_this_raid:
                self._trace_started_for_session = True
                tracer.start(label='home_village_attack')
                tracer.set_phase('home_matchmaking')
            self._in_battle = True
            try:
                outcome = self._find_match_and_attack(method_id, ranked_fill)
            finally:
                self._in_battle = False
                self.reset_inactivity_timer()
            if tracer.active:
                tracer.set_phase('home_return_home')
            self._return_home()
            if tracer.active:
                tracer.set_phase('home_recovery')
            self._home_screen_recovery()
            if outcome != 'troop':
                # Snapshot post-battle HUD immediately upon returning home (before walls/upgrades spend loot)
                if tracer.active:
                    tracer.set_phase('post_battle_loot')
                self._loot_snapshot_before_attack()
            if trace_this_raid:
                self._finish_one_shot_trace(
                    reason='attack_completed' if outcome != 'troop' else 'troop_incomplete'
                )
            if outcome == 'ranked_limit':
                return None
            if outcome is None:
                self._mark_bot_progress()
            if outcome == 'troop':
                troop_failures += 1
                if troop_failures >= _TROOP_FAILURE_LIMIT:
                    if deadline is None:
                        # Run-until-maxed must never stop on its own: long back-off
                        # instead (a stuck popup / event screen usually clears, and
                        # recovery runs again on the next attempt).
                        msg = f'''Troops not found {troop_failures} times in a row — backing off {_IDLE_RECHECK_SECONDS // 60}m, then retrying (run until maxed).'''
                        logger.warning(msg)
                        if cb:
                            cb(msg)
                        troop_failures = 0
                        if self.stop_event.wait(_IDLE_RECHECK_SECONDS):
                            return None
                        self._home_screen_recovery()
                        continue
                    msg = f'''Troops not found {troop_failures} times in a row — stopping. Check the army / saved recipe.'''
                    logger.warning(msg)
                    if cb:
                        cb(msg)
                    return None
                msg = f'''Troops not found ({troop_failures}/{_TROOP_FAILURE_LIMIT}) — retrying in {_TROOP_RETRY_WAIT_SECONDS}s.'''
                logger.warning(msg)
                if cb:
                    cb(msg)
                # Tap any collect bubbles while we are home — if the failure was really the
                # need-more-gold dialog (entry fee unaffordable), mine gold un-wedges it.
                self._multi_run_collect_home_village_resources()
                if self.stop_event.wait(_TROOP_RETRY_WAIT_SECONDS):
                    return None
            else:
                troop_failures = 0
            battle_count += 1
            post_frame = self.window.screenshot()
            if post_frame is not None:
                self._update_config_size(post_frame)
                self._handle_chest_claim_on_frame(post_frame)
            _check_every = max(1, getattr(self, '_hv_walls_check_every', 5))
            if battle_count % _check_every == 0:
                logger.info('Home Village: battle %d ended — looking for build button (4s) for wall upgrades & auto-upgrade (every %d battles)', battle_count, _check_every)
                bx, by = self._bb_wait_for_build_button(timeout = 4.0)
                if not bx:
                    logger.info('Home Village: build button not ready after 4s — waiting additional 4s for village to settle')
                    bx, by = self._bb_wait_for_build_button(timeout = 4.0)
                self._maybe_upgrade_walls(upgrade_walls, force = True)
                self._maybe_auto_upgrade(force = True)
            else:
                self._maybe_auto_upgrade()
            self._maybe_idle(deadline)
            self.input.scroll(*self._scroll_point(), 5)
            if self.stop_event.wait(random.uniform(0.15, 0.25)):
                return None
            if star_bonus and self._is_star_bonus_claimed():
                logger.info('Star bonus claimed (star icons no longer visible). Stopping.')
                return None
        return None

    
    _BB_NIGHT_WITCH_METHOD = 6

    def _recover_stuck_screen(self):
        '''Called when attack.png can't be found (Home Village or Builder Base). Looks for every
button that could be blocking the home screen and clicks whatever is on screen, repeating
until nothing recognizable is left, then taps empty space and resets the view.'''
        from app.utils.common import get_template_path
        recovery_buttons = [
            'breturnhome.png', 'breturnhome1920.png',
            'returnhome.png', 'returnhome2.png',
            'okay.png', 'wallokay.png', 'bbpanelclose.png', 'chestclaim.png', 'chestcontinue.png', 'claim_btn.png',
            'dailyreward_x.png', 'needgold_x.png', 'exit.png',
            'endbattle.png', 'surrender.png',
            'reload.png',
        ]
        for _ in range(6):
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return None
                continue
            self._update_config_size(frame)
            if self._handle_chest_claim_on_frame(frame):
                if self.stop_event.wait(0.5):
                    return None
                continue
            (ax, ay) = self.vision.find_template(frame, 'attack.png')
            if ax:
                return None
            (bx, by) = self.vision.find_template(frame, 'buildbtn.png')
            if bx:
                return None
            # Check for green Return Home button on battle summary screen
            if getattr(self, '_bb_return_home_failsafe', True):
                gx, gy = self._find_bb_green_return_home_button(frame)
                if gx:
                    logger.info('Recovery: detected green Return Home button at (%d, %d) — clicking', gx, gy)
                    self.input.click(gx, gy, pause = 0.5)
                    clicked = True
                    continue
            clicked = False
            for tmpl in recovery_buttons:
                # Skip templates that don't exist for this aspect (e.g. returnhome2.png is 16:10 only).
                if not get_template_path(tmpl).is_file():
                    continue
                (x, y) = self.vision.find_template(frame, tmpl)
                if not x:
                    continue
                logger.info('Recovery: attack.png missing — found %s, clicking', tmpl)
                self.input.click(x, y, pause = 0.4)
                if tmpl == 'chestclaim.png':
                    self._tap_empty_until_chest_continue()
                clicked = True
                break
            if not clicked:
                break
            if self.stop_event.wait(1.5):
                return None
        frame = self.window.screenshot()
        if frame is not None:
            self._update_config_size(frame)
            if self.vision.find_template(frame, 'attack.png')[0] or self.vision.find_template(frame, 'buildbtn.png')[0]:
                self._mark_bot_progress()
                return None
        cb = getattr(self, '_status_callback', None)
        if self._get_stuck_brain().recover(max_steps = 8, status_callback = cb):
            return None
        empty_pt = self.config.get_point('empty')
        self.input.click(pause = 0.2, *empty_pt)
        self.input.scroll(*self._scroll_point(), 20)
        self.stop_event.wait(1)

    def _run_builder_base_loop(self, duration_seconds, star_bonus = False, upgrade_walls = False):
        '''Builder Base farming: Attack → Find Now → wait out the search clouds → Baby Dragon deploy →
end battle (2-star / gold / elixir / natural) → Return Home.'''
        start_time = time.time()
        cb = getattr(self, '_status_callback', None)
        if self.stop_event.wait(1):
            return None
        frame = self.window.screenshot()
        if not frame is None:
            self._update_config_size(frame)
        empty_pt = self.config.get_point('empty')
        self.input.click(pause = 0.2, *empty_pt)
        self.input.scroll(*self._scroll_point(), 20)
        if self.stop_event.wait(random.uniform(0.1, 0.3)):
            return None
        if star_bonus and self._is_bb_star_bonus_finished():
            msg = 'Builder Base star bonus: bstar.png not visible — nothing to collect. Finishing without attacks.'
            logger.info(msg)
            if cb:
                cb(msg)
            return None
        battle_count = 0
        # If starting with full storages, check walls once right at the beginning before entering battles
        if upgrade_walls:
            logger.info('Builder Base: initial check for wall upgrades before battle loop')
            self._bb_wait_for_build_button(timeout = 4.0)
            self._maybe_upgrade_bb_walls(upgrade_walls, force = True)

        while time.time() - start_time < duration_seconds:
            self._check_stop()
            if self._get_stuck_brain().is_stuck():
                logger.info('Builder Base: %.0fs without progress — checking stuck-screen brain', self._get_stuck_brain().elapsed_without_progress())
                self._recover_stuck_screen()
            self.input.scroll(*self._scroll_point(), 20)
            if self.stop_event.wait(random.uniform(0.1, 0.25)):
                return None
            (ax, ay) = self._wait_for_image('attack.png', timeout = 10)
            if not ax:
                logger.warning('Builder Base: attack.png not found — running recovery')
                self._recover_stuck_screen()
                continue
            self._mark_bot_progress()
            self.input.click(ax, ay, pause = 0.15)
            (fx, fy) = self._wait_for_image('findnow.png', timeout = 10)
            if not fx:
                logger.warning('Builder Base: findnow.png not found — running recovery')
                self._recover_stuck_screen()
                continue
            self.input.click(fx, fy, pause = 0.15)
            self._in_battle = True
            # Find Now kicks off matchmaking: the cloud screen can sit there for ~20s before the
            # enemy base appears. Never deploy into it — hold until the clouds clear (a base that
            # loads without any clouds only needs the absence to hold for _BB_CLOUD_CLEAR_SECONDS).
            self._bb_wait_for_search_clouds()
            _tmpl = getattr(self, '_bb_troop_template', 'babydragon.png')
            (bx, by) = self._wait_for_image(_tmpl, timeout = 30, error = False)
            if not bx:
                msg = f'Builder Base: {_tmpl} not found after Find Now — attempting to exit battle'
                logger.warning(msg)
                if cb:
                    cb(msg)
                if self._loot_prioritise == 'elixir':
                    self._bb_surrender_and_return_home()
                else:
                    self._bb_end_battle_and_return_home()
                self._in_battle = False
                self.reset_inactivity_timer()
                continue
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            (h, w) = frame.shape[:2]
            cy = h // 2
            cx = w // 2
            if _BB_HUMAN_CAMERA:
                if not self._bb_human_camera_nudge(frame):
                    return None
            else:
                self.input.move(cx, cy)
                if self.stop_event.wait(0.05):
                    return None
                self.input.scroll(cx, cy, 4)
                if self.stop_event.wait(0.15):
                    return None
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            # The battle screen can still be fading in right after the zoom nudge (no deploy bar yet),
            # so retry with fresh screenshots for a few seconds before giving up.
            deployed = False
            deploy_deadline = time.time() + 14
            bb_tracker = None
            if getattr(self, '_show_live_trackers', False):
                bb_tracker = self._start_unit_tracker(frame)
            try:
                while True:
                    if self._deploy_bb_troops(frame):
                        deployed = True
                        break
                    if time.time() >= deploy_deadline:
                        break
                    if self.stop_event.wait(0.5):
                        return None
                    frame = self.window.screenshot()
                    if frame is None:
                        continue
                    self._update_config_size(frame)
                if not deployed:
                    _t = getattr(self, '_bb_troop_template', 'babydragon.png')
                    logger.warning('Builder Base: %s still not visible after 14s — deploy failed; ending battle', _t)
                    if frame is not None:
                        self._save_template_miss_snapshot(frame, _t, VisionService.bottom_half_region(frame))
                    if self._loot_prioritise == 'elixir':
                        self._bb_surrender_and_return_home()
                    else:
                        self._bb_end_battle_and_return_home()
                    self._in_battle = False
                    self.reset_inactivity_timer()
                    continue
                if getattr(self, '_bb_two_star_mode', False):
                    self._bb_two_star_end_battle_and_return_home()
                elif self._loot_prioritise == 'elixir':
                    self._bb_surrender_and_return_home()
                elif self._loot_prioritise == 'gold':
                    self._bb_gold_prioritise_end_battle_and_return_home()
                else:
                    self._bb_end_battle_and_return_home()
            finally:
                self._stop_unit_tracker(bb_tracker)
            self._in_battle = False
            self.reset_inactivity_timer()
            battle_count += 1
            _check_every = max(1, getattr(self, '_bb_walls_check_every', _BB_WALLS_CHECK_EVERY_BATTLES))
            if battle_count % _check_every == 0:
                logger.info('Builder Base: battle %d ended — looking for build button (4s) for wall upgrades (every %d battles)', battle_count, _check_every)
                # Look for 4 brief seconds for the build button only after the Nth battle end
                bx, by = self._bb_wait_for_build_button(timeout = 4.0)
                if not bx:
                    logger.info('Builder Base: build button not ready after 4s — waiting additional 4s for village to settle')
                    bx, by = self._bb_wait_for_build_button(timeout = 4.0)
                self._maybe_upgrade_bb_walls(upgrade_walls, force = True)
            if battle_count % _BB_ELIXIR_CART_COLLECT_EVERY == 0:
                logger.info('Builder Base: battle %d — collecting elixir cart', battle_count)
                self._bb_collect_elixir_cart_after_attack()
            if star_bonus and self._is_bb_star_bonus_finished():
                logger.info('Builder Base star bonus finished (bstar.png no longer visible). Stopping.')
                return None
            if self.stop_event.wait(random.uniform(0.35, 0.6)):
                return None
        return None

    
    def _bb_pan_down_left_from_center(self):
        '''Pan BB view down-left from screen center (~500px) to reveal the boat / elixir cart.'''
        self._check_stop()
        frame = self.window.screenshot()
        if frame is None or frame.size == 0:
            return None
        self._update_config_size(frame)
        (h, w) = frame.shape[:2]
        cx = w // 2 + random.randint(-25, 25)
        cy = h // 2 + random.randint(-25, 25)
        cx = max(8, min(w - 8, cx))
        cy = max(8, min(h - 8, cy))
        self.input.move(cx, cy, 0)
        self.input.mouse_up(cx, cy)
        if self.stop_event.wait(0.06):
            self._check_stop()
        step = 500
        x2 = max(8, min(w - 8, cx - step))
        y2 = max(8, min(h - 8, cy + step))
        self.input.mouse_down(cx, cy)
        self.input.human_move(cx, cy, x2, y2, duration = random.uniform(0.35, 0.55))
        self.input.mouse_up(x2, y2)
        if self.stop_event.wait(0.6):
            self._check_stop()
            return None

    
    def _find_bb_full_elixir_cart(self, attempts = 3):
        '''Up to ``attempts`` screenshots; try fullecart templates across upper screen area.'''
        empty_pt = self.config.get_point('empty')
        for attempt in range(attempts):
            self._check_stop()
            frame = self.window.screenshot()
            if frame is not None and frame.size > 0:
                self._update_config_size(frame)
                (h, w) = frame.shape[:2]
                # Broad upper-right region (upper 72% of screen, center to right)
                roi = (int(w * 0.25), 0, int(w * 0.75), int(h * 0.72))
                for template in _BB_FULL_ELIXIR_CART_TEMPLATES:
                    for thresh in (0.80, 0.72, 0.65):
                        (x, y) = self.vision.find_template(frame, template, threshold = thresh, region = roi)
                        if x:
                            logger.info('Found elixir cart with %s (threshold=%.2f) at (%d, %d)', template, thresh, x, y)
                            return (x, y)
                # Full-screen fallback at threshold 0.70
                for template in _BB_FULL_ELIXIR_CART_TEMPLATES:
                    (x, y) = self.vision.find_template(frame, template, threshold = 0.70)
                    if x:
                        logger.info('Found elixir cart (full-screen fallback) with %s at (%d, %d)', template, x, y)
                        return (x, y)
            if attempt < attempts - 1:
                self.input.click(pause = 0.2, *empty_pt)
                if attempt == 0:
                    self._bb_pan_down_left_from_center()
        return (None, None)

    
    def _bb_collect_elixir_cart_after_attack(self):
        '''After a BB raid: dismiss popups, pan to cart, collect full elixir cart if visible.'''
        if self.stop_event.wait(0.35):
            return None
        self.input.click(pause = 0.15, *self.config.get_point('empty'))
        if self.stop_event.wait(0.2):
            return None
        self._bb_pan_down_left_from_center()
        if self.stop_event.wait(0.3):
            return None
        (cx, cy) = self._find_bb_full_elixir_cart(attempts = 3)
        if cx:
            logger.info('Builder Base: clicking elixir cart at (%d, %d)', cx, cy)
            self.input.click(cx, cy, pause = 0.3)
            (coll_x, coll_y) = self._wait_for_image(_BB_COLLECT_TEMPLATE, timeout = 6, error = False, threshold = 0.72)
            if coll_x:
                self.input.click(coll_x, coll_y, pause = 0.25)
                logger.info('Builder Base: Loot cart elixir collected successfully at (%d, %d)!', coll_x, coll_y)
                cb = getattr(self, '_status_callback', None)
                if cb:
                    cb('Collected Builder Base elixir cart!')
            else:
                logger.warning('Builder Base: collect.png button not found after clicking elixir cart')
        else:
            logger.debug('Builder Base: fullecart not visible — skipping cart collect')
        self.input.click(pause = 0.15, *self.config.get_point('empty'))
        # Reset camera zoom to standard full view for next battle
        self.input.scroll(*self._scroll_point(), 20)

    
    def _human_cursor_move(self, x0, y0, x1, y1):
        '''Move the (button-up) cursor along a slightly curved, eased path. Returns False if stopped.'''
        import math
        steps = random.randint(10, 18)
        bow = random.uniform(-0.12, 0.12) * math.hypot(x1 - x0, y1 - y0)
        for i in range(1, steps + 1):
            self._check_stop()
            t = i / steps
            e = t * t * (3 - 2 * t)  # smoothstep ease in/out
            px = x0 + (x1 - x0) * e - (y1 - y0) / max(1.0, math.hypot(x1 - x0, y1 - y0)) * bow * math.sin(math.pi * e)
            py = y0 + (y1 - y0) * e + (x1 - x0) / max(1.0, math.hypot(x1 - x0, y1 - y0)) * bow * math.sin(math.pi * e)
            self.input.move(int(px), int(py))
            if self.stop_event.wait(random.uniform(0.012, 0.032)):
                return False
        return True

    def _bb_human_camera_nudge(self, frame):
        '''Before deploying: settle after clouds clear, zoom in at 1-3 random off-center spots
to look around, then zoom back out to the full deploy view. Returns False if stopped.'''
        (h, w) = frame.shape[:2]
        cx, cy = w // 2, h // 2
        if self.stop_event.wait(random.uniform(0.5, 1.3)):
            return False
        cur = getattr(self, '_cursor_xy', (cx, cy))
        total_in = 0
        for _ in range(random.choice(_BB_CAMERA_LOOKS)):
            px, py = cx, cy
            for _try in range(10):
                px = random.randint(int(w * 0.15), int(w * 0.85))
                py = random.randint(int(h * 0.20), int(h * 0.66))
                if abs(px - cx) > w * 0.12 or abs(py - cy) > h * 0.10:
                    break
            if not self._human_cursor_move(cur[0], cur[1], px, py):
                return False
            cur = (px, py)
            if self.stop_event.wait(random.uniform(0.10, 0.30)):
                return False
            n = random.randint(*_BB_CAMERA_ZOOM_IN)
            self.input.scroll(px, py, n, upward = True)
            total_in += n
            if self.stop_event.wait(random.uniform(0.45, 1.25)):
                return False
        # Drift back near center, then zoom all the way out with margin so deploy points align.
        rx = cx + random.randint(-int(w * 0.04), int(w * 0.04))
        ry = cy + random.randint(-int(h * 0.04), int(h * 0.04))
        if not self._human_cursor_move(cur[0], cur[1], rx, ry):
            return False
        self._cursor_xy = (rx, ry)
        if self.stop_event.wait(random.uniform(0.15, 0.35)):
            return False
        out_total = total_in + 4 + _BB_CAMERA_OUT_MARGIN
        first = random.randint(1, max(1, out_total - 1))
        self.input.scroll(rx, ry, first, upward = False)
        if self.stop_event.wait(random.uniform(0.15, 0.35)):
            return False
        self.input.scroll(rx, ry, out_total - first, upward = False)
        return not self.stop_event.wait(random.uniform(0.40, 0.85))

    def _save_template_miss_snapshot(self, frame, template_name, region = None):
        '''Diagnostics: when a template the bot expected is missing, log its best score and save the
exact frame the bot saw, so you can compare it to what the template was cut from.'''
        try:
            import cv2
            from app.utils.common import get_user_app_data_dir
            (score, cx, cy) = VisionService._template_best_match(frame, template_name, region)
            out = get_user_app_data_dir() / f'miss_{template_name.replace(".png", "")}_{int(time.time())}.png'
            cv2.imwrite(str(out), frame)
            logger.warning('Template miss: %s best score %.3f at (%s, %s); frame saved to %s', template_name, float(score or 0), cx, cy, out)
        except Exception as e:
            logger.warning('Template miss snapshot failed: %s', e)

    @staticmethod
    def _filter_active_bb_slot_centers(frame, raw_centers, strategy):
        '''Sort, deduplicate, and exclude greyed-out/off-bar matches left-to-right.'''
        if not raw_centers or frame is None or frame.size == 0:
            return []
        (fh, fw) = frame.shape[:2]
        bar_y_floor = int(fh * 0.78)
        bar_candidates = [pt for pt in raw_centers if pt[1] >= bar_y_floor]
        pool = bar_candidates if bar_candidates else list(raw_centers)

        active = [
            (int(cx), int(cy))
            for (cx, cy) in pool
            if not strategy._is_card_greyed_out(frame, cx, cy)
        ]
        if not active:
            return []

        active.sort(key = lambda pt: (pt[0], pt[1]))
        min_dx = max(18, int(fw * 0.018))
        deduped = []
        for cx, cy in active:
            if deduped and abs(cx - deduped[-1][0]) < min_dx and abs(cy - deduped[-1][1]) < min_dx:
                continue
            deduped.append((cx, cy))
        return deduped

    @staticmethod
    def _build_bb_random_deploy_points(strategy, frame, drop_count):
        '''Generate randomized, well-spread battlefield perimeter drop coordinates safely above the troop bar.'''
        if drop_count <= 0:
            return []
        (fh, fw) = frame.shape[:2]
        min_x = 30
        max_x = max(min_x + 1, fw - 30)
        min_y = max(45, int(fh * 0.08))
        max_y = max(min_y + 1, int(fh * 0.75))

        pts = list(strategy._even_diamond_top_perimeter_points(
            frame,
            drop_count,
            deviation_frac = 0.25,
            reserve_top_corner_slot = True,
        ))
        while len(pts) < drop_count:
            pts.append(strategy._random_diamond_perimeter_point(frame))

        jitter_px = max(6, int(round(12 * (fw / max(1, strategy.config.ref_width)))))
        randomized = []
        for px, py in pts[:drop_count]:
            rx = max(min_x, min(max_x, int(px) + random.randint(-jitter_px, jitter_px)))
            ry = max(min_y, min(max_y, int(py) + random.randint(-jitter_px, jitter_px)))
            randomized.append((rx, ry))

        random.shuffle(randomized)
        return randomized

    def _deploy_bb_troops(self, frame):
        '''Select ONE Builder Base troop card once, deploy all matching slots with human-like randomized delays,
        deploy the Battle/Flying Machine, and trigger troop abilities after charge wait.'''
        self._is_deploying = True
        self._bb_hero_slot_xy = None
        self._bb_hero_template = ''
        self._bb_copter_next_interval = float(_BB_COPTER_ABILITY_INTERVAL)
        try:
            self._update_config_size(frame)
            strategy = AttackStrategy(self.input, self.vision, self.config, self.stop_event)
            roi = VisionService.bottom_half_region(frame)
            _tmpl = getattr(self, '_bb_troop_template', 'babydragon.png')
            centers = VisionService.find_all_template_centers(frame, _tmpl, threshold = 0.70, region = roi, max_matches = 12, suppress_pad_frac = _BB_TEMPLATE_SUPPRESS_PAD)
            if not centers:
                centers = VisionService.find_all_template_centers(frame, _tmpl, threshold = 0.63, region = roi, max_matches = 12, suppress_pad_frac = _BB_TEMPLATE_SUPPRESS_PAD)
            active_centers = self._filter_active_bb_slot_centers(frame, centers, strategy)
            if not active_centers:
                return False

            # Click ONLY the first matching troop slot once; CoC auto-selects each subsequent camp of that troop.
            first_x, first_y = active_centers[0]
            (fh, fw) = frame.shape[:2]
            tap_x = max(10, min(fw - 10, first_x + random.randint(-3, 3)))
            tap_y = max(10, min(fh - 10, first_y + random.randint(-3, 3)))
            self.input.click_at(tap_x, tap_y, rand = False)
            if self.stop_event.wait(random.uniform(0.20, 0.45)):
                return True

            units_per_slot = _BB_UNITS_PER_SLOT.get(_tmpl, 1)
            drop_count = len(active_centers) * units_per_slot
            deploy_points = self._build_bb_random_deploy_points(strategy, frame, drop_count)

            bb_tracker = getattr(self, '_active_tracker', None)
            for px, py in deploy_points:
                self._check_stop()
                self.input.click_at(px, py, rand = False)
                if bb_tracker is not None:
                    try:
                        bb_tracker.register_drop(px, py, kind='troop', label=_tmpl)
                    except Exception:
                        pass
                if self.stop_event.wait(random.uniform(_BB_TROOP_DEPLOY_DELAY_MIN, _BB_TROOP_DEPLOY_DELAY_MAX)):
                    return True

            self._deploy_bb_battle_or_flying_machine(strategy)

            if getattr(self, '_loot_prioritise', 'both') != 'elixir':
                wait_min, wait_max = getattr(
                    self,
                    '_bb_ability_wait_range',
                    (_BB_TROOP_ABILITY_WAIT_MIN, _BB_TROOP_ABILITY_WAIT_MAX),
                )
                ability_wait = random.uniform(float(wait_min), float(wait_max))
                if ability_wait > 0 and self.stop_event.wait(ability_wait):
                    return True
                self._trigger_bb_troop_abilities(active_centers, fw, fh)

            return True
        finally:
            self._is_deploying = False
            self.reset_inactivity_timer()

    def _trigger_bb_troop_abilities(self, active_centers, fw: int, fh: int):
        '''Re-click deployed Builder Base troop slots with slight position/timing randomness to trigger abilities.'''
        if not active_centers:
            return
        cur = self.window.screenshot()
        if cur is not None:
            if self.vision.find_template(cur, 'okay.png')[0] or self._find_bb_green_return_home_button(cur)[0]:
                logger.info('Builder Base: battle already ended before troop ability re-click')
                return
        ability_slots = list(active_centers)
        random.shuffle(ability_slots)
        for idx, (cx, cy) in enumerate(ability_slots):
            self._check_stop()
            ax = max(10, min(fw - 10, int(cx) + random.randint(-4, 4)))
            ay = max(10, min(fh - 10, int(cy) + random.randint(-4, 4)))
            pause = random.uniform(0.18, 0.45) if idx < len(ability_slots) - 1 else random.uniform(0.12, 0.25)
            self.input.click(ax, ay, pause = pause, rand = False)
        logger.info('Builder Base: triggered troop abilities for %d slot(s)', len(ability_slots))

    _deploy_bb_baby_dragons = _deploy_bb_troops

    def _deploy_bb_battle_or_flying_machine(self, strategy):
        """One bar lookup: Battle Machine, else Flying Machine; deploy on a random diamond edge."""
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        roi = VisionService.bottom_half_region(frame)
        tx, ty, matched_tmpl = None, None, ''
        for tmpl in (_BB_BATTLE_MACHINE_TEMPLATE, _BB_FLYING_MACHINE_TEMPLATE):
            tx, ty = self.vision.find_template(frame, tmpl, threshold = 0.70, region = roi)
            if not tx:
                tx, ty = self.vision.find_template(frame, tmpl, threshold = 0.63, region = roi)
            if tx:
                matched_tmpl = tmpl
                break
        if not tx:
            logger.debug('Builder Base: %s / %s not found on troop bar', _BB_BATTLE_MACHINE_TEMPLATE, _BB_FLYING_MACHINE_TEMPLATE)
            return None
        if strategy._is_card_greyed_out(frame, tx, ty):
            logger.debug('Builder Base: machine icon at (%d, %d) is greyed out — skipping', tx, ty)
            return None
        self._bb_hero_slot_xy = (int(tx), int(ty))
        self._bb_hero_template = matched_tmpl
        (fh, fw) = frame.shape[:2]
        (px, py) = strategy._random_diamond_perimeter_point(frame)
        py = min(py, max(60, int(fh * 0.76)))
        self.input.click_at(max(10, min(fw - 10, tx + random.randint(-3, 3))), max(10, min(fh - 10, ty + random.randint(-3, 3))), rand = False)
        if self.stop_event.wait(random.uniform(0.20, 0.45)):
            return None
        self.input.click_at(px, py, rand = False)
        bb_tracker = getattr(self, '_active_tracker', None)
        if bb_tracker is not None:
            try:
                bb_tracker.register_drop(px, py, kind='hero', label='Machine')
            except Exception:
                pass
        self.stop_event.wait(random.uniform(_BB_TROOP_DEPLOY_DELAY_MIN, _BB_TROOP_DEPLOY_DELAY_MAX))

    
    def _bb_end_battle_and_return_home(self):
        '''Wait for natural battle end, dismiss Okay, then tap BB Return Home.
Polls (rather than a single blocking wait) so the Flying/Battle Machine ability
can be re-triggered every _BB_COPTER_ABILITY_INTERVAL seconds while waiting.'''
        start = time.time()
        timeout = 90
        copter_last_click = 0
        end_battle_clicked = False
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return None
                continue
            self._update_config_size(frame)
            copter_last_click = self._bb_maybe_use_copter_ability(frame, copter_last_click)

            # If the battle has already finished (Return Home visible), click it immediately!
            if getattr(self, '_bb_return_home_failsafe', True):
                gx, gy = self._find_bb_green_return_home_button(frame)
                if gx:
                    logger.info('Builder Base: battle already ended — Return Home visible at (%d, %d)', gx, gy)
                    self.input.click(gx, gy, pause = 0.2)
                    self._bb_wait_for_village_after_return_home()
                    return None

            bot_roi = VisionService.bottom_half_region(frame)
            (ex, ey) = self.vision.find_template(frame, 'endbattle.png', region = bot_roi)
            if ex:
                self.input.click(ex, ey, pause = 0.15)
                end_battle_clicked = True
                break
            if self.stop_event.wait(0.5):
                return None
        if not end_battle_clicked:
            logger.warning('Builder Base: endbattle.png not found — checking for Return Home or Okay')
        self._bb_dismiss_okay_and_return_home()

    
    def _bb_maybe_use_copter_ability(self, frame, last_click_ts):
        '''Click the deployed Flying Machine / Battle Machine's icon repeatedly throughout the battle.'''
        if frame is None or getattr(frame, 'size', 0) == 0:
            return last_click_ts
        now = time.time()
        interval = float(getattr(self, '_bb_copter_next_interval', _BB_COPTER_ABILITY_INTERVAL))
        if now - last_click_ts < interval:
            return last_click_ts
        (fh, fw) = frame.shape[:2]
        bar_y0 = int(fh * 0.70) if fh >= 40 else fh // 2
        roi = (0, bar_y0, fw, fh - bar_y0)

        saved_tmpl = str(getattr(self, '_bb_hero_template', '') or '')
        templates = []
        for t in (saved_tmpl, _BB_FLYING_MACHINE_TEMPLATE, _BB_BATTLE_MACHINE_TEMPLATE):
            if t and t not in templates:
                templates.append(t)

        cx, cy = None, None
        for tmpl in templates:
            for thresh in (0.72, 0.63):
                (cx, cy) = self.vision.find_template(frame, tmpl, threshold = thresh, region = roi)
                if cx:
                    break
            if cx:
                break

        if not cx:
            saved_xy = getattr(self, '_bb_hero_slot_xy', None)
            if saved_xy and not self.vision.find_template(frame, 'okay.png')[0] and not self._find_bb_green_return_home_button(frame)[0]:
                cx, cy = saved_xy

        if cx and not AttackStrategy._is_card_greyed_out(frame, cx, cy):
            ax = max(10, min(fw - 10, int(cx) + random.randint(-4, 4)))
            ay = max(10, min(fh - 10, int(cy) + random.randint(-4, 4)))
            self.input.click(ax, ay, pause = random.uniform(0.12, 0.22), rand = False)
            self._bb_copter_next_interval = random.uniform(
                max(12.0, _BB_COPTER_ABILITY_INTERVAL - 4.0),
                _BB_COPTER_ABILITY_INTERVAL + 2.0,
            )
            logger.info('Builder Base: Flying/Battle Machine ability clicked at (%d, %d) (next in ~%.1fs)', ax, ay, self._bb_copter_next_interval)
            return now
        return last_click_ts

    def _bb_wait_for_natural_end_and_return_home(self):
        '''Let the battle end on its own (timer runs out) instead of tapping End Battle.
Some setups show an Okay/loot-summary screen first, others go straight to breturnhome.png
— watch for whichever one actually shows up, one screenshot per pass. Also keeps the
Flying/Battle Machine ability firing every _BB_COPTER_ABILITY_INTERVAL seconds while it waits.'''
        start = time.time()
        copter_last_click = 0
        while time.time() - start < _MANUAL_BATTLE_WAIT_SECONDS:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return None
                continue
            self._update_config_size(frame)
            copter_last_click = self._bb_maybe_use_copter_ability(frame, copter_last_click)
            if getattr(self, '_bb_return_home_failsafe', True):
                gx, gy = self._find_bb_green_return_home_button(frame)
                if gx:
                    logger.info('Builder Base: detected green Return Home button at (%d, %d)', gx, gy)
                    self.input.click(gx, gy, pause = 0.2)
                    self._bb_wait_for_village_after_return_home()
                    return None
            (ox, oy) = self.vision.find_template(frame, 'okay.png')
            if ox:
                self.input.click(ox, oy, pause = 0.15)
                break
            (h, w) = frame.shape[:2]
            (rh_template, scale_template) = self._bb_return_home_template_for_screen(w, h)
            search_region = self._search_region_for_template(frame, rh_template, None, None, 200)
            (rx, ry) = self.vision.find_template(frame, rh_template, threshold = 0.8, region = search_region, scale_template = scale_template)
            if rx:
                self.input.click(rx, ry, pause = 0.2)
                self._bb_wait_for_village_after_return_home()
                return None
            (cx, cy) = self.vision.find_template(frame, 'chestclaim.png')
            if cx:
                logger.info('Builder Base: chestclaim.png (replacing return home); running chest flow')
                self.input.click(cx, cy, pause = 0.2)
                if self.stop_event.wait(0.35):
                    return None
                self._tap_empty_until_chest_continue()
                self._bb_wait_for_village_after_return_home()
                return None
            if self.stop_event.wait(0.5):
                return None
        else:
            logger.warning('Builder Base: neither okay.png nor breturnhome.png appeared after %ds', _MANUAL_BATTLE_WAIT_SECONDS)
            self._bb_dismiss_okay_and_return_home(max_retries = 1)
            return None
        # Okay got clicked above — now wait for breturnhome.png (or a chest popup in its place).
        (rx, ry, return_home_template) = self._wait_for_bb_return_home(timeout = 15)
        if rx and return_home_template == 'chestclaim.png':
            logger.info('Builder Base: chestclaim.png (replacing return home); running chest flow')
            self.input.click(rx, ry, pause = 0.2)
            if self.stop_event.wait(0.35):
                return None
            self._tap_empty_until_chest_continue()
            self._bb_wait_for_village_after_return_home()
            return None
        if rx:
            self.input.click(rx, ry, pause = 0.2)
            self._bb_wait_for_village_after_return_home()
            return None
        logger.warning('Builder Base: breturnhome.png not found — retrying via normal dismiss flow')
        self._bb_dismiss_okay_and_return_home(max_retries = 1)

    def _bb_gold_prioritise_end_battle_and_return_home(self):
        '''Gold prioritise: wait for _BB_GOLD_PRIORITISE_MIN_STARS battle stars, then wait 12-15s,
redeploy everything once more, and let the battle end naturally. If the star threshold is never
reached, skip straight to the same natural-end wait instead of hunting for endbattle.png, which
may already be gone if the battle timer ran out while we were still polling for stars.'''
        start = time.time()
        timeout = 90
        stars_hit = False
        copter_last_click = 0
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return None
                continue
            self._update_config_size(frame)
            copter_last_click = self._bb_maybe_use_copter_ability(frame, copter_last_click)
            stars = self._bb_battle_star_count(frame)
            if stars >= _BB_GOLD_PRIORITISE_MIN_STARS:
                logger.info('Builder Base (gold): %d battle star(s) — waiting 12-15s then redeploying', stars)
                stars_hit = True
                break
            if self.stop_event.wait(0.5):
                return None
        if not stars_hit:
            logger.warning('Builder Base (gold): timed out waiting for %d+ %s — waiting for breturnhome.png instead', _BB_GOLD_PRIORITISE_MIN_STARS, _BB_BATTLE_STAR_TEMPLATE)
            return self._bb_wait_for_natural_end_and_return_home()
        if self.stop_event.wait(random.uniform(12, 15)):
            return None
        frame = self.window.screenshot()
        if frame is not None:
            self._update_config_size(frame)
            if not self._deploy_bb_troops(frame):
                logger.info('Builder Base (gold): nothing left to redeploy after 3-star')
        self._bb_wait_for_natural_end_and_return_home()

    
    @staticmethod
    def _find_bb_green_return_home_button(frame):
        """Find the green 'Return Home' button on the battle summary screen.
        Tries multi-scale matching with breturnhome.png first, then falls back
        to emerald-green button contour detection in the bottom-center region."""
        if frame is None or frame.size == 0:
            return (None, None)
        (h, w) = frame.shape[:2]
        y0 = int(h * 0.60)
        x0 = int(w * 0.20)
        x1 = int(w * 0.80)
        crop = frame[y0:h, x0:x1]
        if crop.size == 0:
            return (None, None)

        tmpl_path = get_template_path('breturnhome.png')
        if tmpl_path.is_file():
            tmpl = cv2.imread(str(tmpl_path))
            if tmpl is not None:
                th, tw = tmpl.shape[:2]
                base_scale = w / 992.0
                scales = [base_scale * f for f in (0.75, 1.0, 1.25)]
                for s in (0.7, 1.0, 1.5, 1.93):
                    if s not in scales:
                        scales.append(s)
                best_score = 0.0
                best_pt = None
                for s in scales:
                    sw = int(tw * s)
                    sh = int(th * s)
                    if sw >= crop.shape[1] or sh >= crop.shape[0] or sw < 20 or sh < 10:
                        continue
                    scaled_tmpl = cv2.resize(tmpl, (sw, sh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
                    res = cv2.matchTemplate(crop, scaled_tmpl, cv2.TM_CCOEFF_NORMED)
                    _, max_val, _, max_loc = cv2.minMaxLoc(res)
                    if max_val > best_score:
                        best_score = max_val
                        best_pt = (x0 + max_loc[0] + sw // 2, y0 + max_loc[1] + sh // 2)
                if best_score >= 0.65 and best_pt is not None:
                    return best_pt

        # HSV color contour fallback for emerald green button
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (35, 60, 60), (85, 255, 255))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_w, min_h = int(w * 0.07), int(h * 0.03)
        best, max_area = None, 0
        for c in contours:
            bx, by, bw, bh = cv2.boundingRect(c)
            ratio = bw / float(bh) if bh > 0 else 0
            if bw >= min_w and bh >= min_h and 1.5 <= ratio <= 4.5:
                center_x = x0 + bx + bw // 2
                if abs(center_x - w // 2) < int(w * 0.25):
                    if bw * bh > max_area:
                        max_area = bw * bh
                        best = (center_x, y0 + by + bh // 2)
        if best:
            return best
        return (None, None)

    
    def _bb_return_home_template_for_screen(self, width, height):
        '''Return (template name, scale_template) for Builder Base Return Home.'''
        (tw, th) = _BB_1080P_CAPTURE_SIZE
        tol = _BB_1080P_SIZE_TOLERANCE
        if abs(width - tw) <= tol and abs(height - th) <= tol:
            return (_BB_RETURN_HOME_TEMPLATE_1080P, False)
        return (_BB_RETURN_HOME_TEMPLATE, True)

    
    def _wait_for_bb_return_home(self, timeout = 15):
        '''Wait for BB Return Home, or a chest-reward popup (season reward / trophy milestone)
covering it. Picks 1080p-native template when capture is ~1920x1080.'''
        start = time.time()
        template_name = _BB_RETURN_HOME_TEMPLATE
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            (h, w) = frame.shape[:2]
            (template_name, scale_template) = self._bb_return_home_template_for_screen(w, h)
            search_region = self._search_region_for_template(frame, template_name, None, None, 200)

            # 1. Standard find_template with scale_template
            (x, y) = self.vision.find_template(frame, template_name, threshold = 0.8, region = search_region, scale_template = scale_template)
            if x:
                return (x, y, template_name)

            # 2. Unscaled find_template (essential for arbitrary window sizes like 992x599)
            (x, y) = self.vision.find_template(frame, template_name, threshold = 0.72, region = search_region, scale_template = False)
            if x:
                return (x, y, template_name)

            # 3. Green Return Home button finder (multi-scale + HSV contour fallback)
            if getattr(self, '_bb_return_home_failsafe', True):
                (gx, gy) = self._find_bb_green_return_home_button(frame)
                if gx:
                    return (gx, gy, template_name)

            # 4. Chest claim popup
            (cx, cy) = self.vision.find_template(frame, 'chestclaim.png')
            if cx:
                return (cx, cy, 'chestclaim.png')
            if self.stop_event.wait(0.5):
                return (None, None, template_name)
        return (None, None, template_name)

    
    def _bb_wait_for_village_after_return_home(self, timeout = 10):
        '''Wait until the village is restored after clicking Return Home, ensuring we don't proceed while stuck on summary.'''
        start = time.time()
        last_reclick = 0.0
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.3):
                    return None
                continue
            self._update_config_size(frame)
            # Village check 1: attack button
            (ax, ay) = self.vision.find_template(frame, 'attack.png', threshold = 0.75)
            if ax:
                return None
            # Village check 2: shop / build button
            (bx, by) = self.vision.find_template(frame, 'buildbtn.png', threshold = 0.75)
            if bx:
                return None
            # Popups: chest or okay
            (ox, oy) = self.vision.find_template(frame, 'okay.png', threshold = 0.75)
            if ox:
                logger.info('Builder Base post-battle: dismissing okay.png popup')
                self.input.click(ox, oy, pause = 0.2)
                continue
            (cx, cy) = self.vision.find_template(frame, 'chestclaim.png', threshold = 0.75)
            if cx:
                logger.info('Builder Base post-battle: claiming chest')
                self.input.click(cx, cy, pause = 0.2)
                self._tap_empty_until_chest_continue()
                continue
            # If Return Home button is still visible after clicking, re-click it after 2 seconds
            now = time.time()
            if now - start >= 2.0 and now - last_reclick >= 2.0:
                if getattr(self, '_bb_return_home_failsafe', True):
                    gx, gy = self._find_bb_green_return_home_button(frame)
                    if gx:
                        logger.info('Builder Base post-battle: Return Home still present at (%d, %d) — re-clicking', gx, gy)
                        self.input.click(gx, gy, pause = 0.3)
                        last_reclick = now
            if self.stop_event.wait(0.4):
                return None
        logger.warning('Builder Base: village not detected after Return Home — running recovery')
        self._recover_stuck_screen()

    
    def _bb_dismiss_okay_and_return_home(self, *, retry_battle_template = 'endbattle.png', max_retries = _BB_RETURN_HOME_END_BATTLE_RETRIES):
        '''Dismiss Okay, tap Return Home; retry battle-end + Okay if Return Home stays hidden.'''
        return_home_template = _BB_RETURN_HOME_TEMPLATE
        for attempt in range(max_retries + 1):
            self._check_stop()
            # Fast check: If Return Home is ALREADY visible (e.g. 0% damage summary screen), click it!
            if getattr(self, '_bb_return_home_failsafe', True):
                frame = self.window.screenshot()
                if frame is not None:
                    gx, gy = self._find_bb_green_return_home_button(frame)
                    if gx:
                        logger.info('Builder Base: Return Home already visible at (%d, %d) — clicking immediately', gx, gy)
                        self.input.click(gx, gy, pause = 0.2)
                        self._bb_wait_for_village_after_return_home()
                        return None
            if attempt > 0:
                (bx, by) = self._wait_for_image(retry_battle_template, timeout = 3, error = False)
                if bx:
                    self.input.click(bx, by, pause = 0.15)
                else:
                    logger.debug('Builder Base: %s retry %d/%d — control not visible', retry_battle_template, attempt, max_retries)
            okay_timeout = 10 if attempt == 0 else 5
            (ox, oy) = self._wait_for_image('okay.png', timeout = okay_timeout, error = False)
            if ox:
                self.input.click(ox, oy, pause = 0.15)
            (rx, ry, return_home_template) = self._wait_for_bb_return_home(timeout = 15)
            if rx and return_home_template == 'chestclaim.png':
                logger.info('Builder Base: chestclaim.png (replacing return home); running chest flow')
                self.input.click(rx, ry, pause = 0.2)
                if self.stop_event.wait(0.35):
                    return None
                self._tap_empty_until_chest_continue()
                self._bb_wait_for_village_after_return_home()
                return None
            if rx:
                self.input.click(rx, ry, pause = 0.2)
                if attempt > 0:
                    logger.info('Builder Base: return home after %d %s retry(ies)', attempt, retry_battle_template)
                self._bb_wait_for_village_after_return_home()
                return None
            if not attempt < max_retries:
                continue
            logger.info('Builder Base: %s not found — retrying %s + okay (%d/%d)', return_home_template, retry_battle_template, attempt + 1, max_retries)
        logger.warning('Builder Base: %s not found after %d %s retries — running recovery', return_home_template, max_retries, retry_battle_template)
        self._recover_stuck_screen()

    
    def _bb_surrender_and_return_home(self):
        '''Elixir prioritise: surrender right after deploy, then Okay + Return Home.'''
        if getattr(self, '_bb_return_home_failsafe', True):
            frame = self.window.screenshot()
            if frame is not None:
                gx, gy = self._find_bb_green_return_home_button(frame)
                if gx:
                    logger.info('Builder Base (elixir): Return Home already visible at (%d, %d) — clicking', gx, gy)
                    self.input.click(gx, gy, pause = 0.2)
                    self._bb_wait_for_village_after_return_home()
                    return None
        (sx, sy) = self._wait_for_image('surrender.png', timeout = 6, error = False)
        if sx:
            self.input.click(sx, sy, pause = 0.15)
        else:
            logger.warning('Builder Base (elixir): surrender.png not found — checking for Return Home or Okay')
        self._bb_dismiss_okay_and_return_home(retry_battle_template = 'surrender.png')

    
    def _bb_search_clouds_visible(self, frame = None):
        '''True while the matchmaking cloud screen is up. Two independent markers:
``clouds.png`` (the cloud texture itself) and ``bbsearching.png`` (the magnifier badge),
so a shimmering/animating cloud layer alone can never hide the screen from us.'''
        if frame is None:
            frame = self.window.screenshot()
        if frame is None or frame.size == 0:
            return False
        self._update_config_size(frame)
        for template in _BB_SEARCH_CLOUD_TEMPLATES:
            (x, y) = self.vision.find_template(frame, template, threshold = 0.8)
            if x:
                return True
        return False

    
    def _bb_wait_for_search_clouds(self, village_name: str = 'Builder Base'):
        '''Hold the deploy sequence until the matchmaking search clouds are gone.

The clouds can linger ~20s (or never show at all), so this polls instead of sleeping a
fixed time and only releases once the screen has been cloud-free for
``_BB_CLOUD_CLEAR_SECONDS`` — a single faded frame cannot start a deploy or OCR reading.'''
        start = time.monotonic()
        clear_since = None
        announced = False
        while True:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                clear_since = None
                if self.stop_event.wait(0.5):
                    return None
                continue
            if self._bb_search_clouds_visible(frame):
                clear_since = None
                if not announced:
                    logger.info('%s: search clouds on screen — waiting for the opponent base', village_name)
                    announced = True
            else:
                now = time.monotonic()
                if clear_since is None:
                    clear_since = now
                elif now - clear_since >= _BB_CLOUD_CLEAR_SECONDS:
                    if announced:
                        logger.info('%s: search clouds cleared after %.1fs — continuing', village_name, now - start)
                    return None
            if self.stop_event.wait(0.4):
                return None

    
    def _bb_two_star_end_battle_and_return_home(self):
        '''Extras -> "2 Star": end the battle as soon as two stars show instead of playing
on to 6 stars / 200%. Clicks End Battle, then Okay + Return Home. A battle that already
finished (no End Battle button left) falls through to the natural-end flow.'''
        start = time.time()
        timeout = _MANUAL_BATTLE_WAIT_SECONDS
        stars_hit = False
        copter_last_click = 0
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return None
                continue
            self._update_config_size(frame)
            copter_last_click = self._bb_maybe_use_copter_ability(frame, copter_last_click)
            stars = self._bb_battle_star_count(frame)
            if stars >= _BB_TWO_STAR_THRESHOLD:
                logger.info('Builder Base (2 star mode): %d battle star(s) — ending the battle', stars)
                stars_hit = True
                break
            if self.stop_event.wait(0.5):
                return None
        if not stars_hit:
            logger.info('Builder Base (2 star mode): no %d-star read within %ds — letting the battle finish', _BB_TWO_STAR_THRESHOLD, timeout)
            return self._bb_wait_for_natural_end_and_return_home()
        frame = self.window.screenshot()
        end_region = VisionService.bottom_half_region(frame) if frame is not None else None
        (ex, ey) = self._wait_for_image('endbattle.png', timeout = 5, error = False, region = end_region)
        if not ex:
            logger.info('Builder Base (2 star mode): endbattle.png already gone — battle finished on its own')
            return self._bb_wait_for_natural_end_and_return_home()
        self.input.click(ex, ey, pause = 0.15)

        self._bb_dismiss_okay_and_return_home()

    
    def _bb_battle_star_count(self, frame):
        '''Count awarded Builder Base battle stars across the battle HUD.

The stars are not guaranteed to sit in the lower half at every resolution/UI layout, so
search the full battle frame and let non-overlapping template matches count the indicators.'''
        return len(VisionService.find_all_template_centers(
            frame, _BB_BATTLE_STAR_TEMPLATE, threshold = 0.8,
            region = VisionService.bottom_half_region(frame),
            max_matches = 3, suppress_pad_frac = 0.35))

    
    def _bb_build_panel_region(self, frame):
        '''ROI of the right-hand "Buildings & Heroes" panel (where the upgrade list lives).'''
        (h, w) = frame.shape[:2]
        x0 = int(w * 0.70)
        return (x0, 0, max(1, w - x0), h)

    
    @staticmethod
    def _bb_wall_action_region(frame, village = 'builder'):
        '''Centered bottom action bar, excluding Build-list prices, side HUD, and base clutter.'''
        (h, w) = frame.shape[:2]
        if village == 'home':
            return (int(w * 0.12), int(h * 0.50), int(w * 0.76), int(h * 0.44))
        return (0, int(h * 0.55), int(w * 0.70), int(h * 0.40))

    
    def _bb_find_wall_rows(self, frame):
        '''Every "Wall" row in the Build panel, top to bottom. White text first (brown rows),

then dark.'''
        region = self._bb_build_panel_region(frame)
        for white in (True, False):
            rows = VisionService.find_wall_row_centers_in_region_ocr(frame, region, white_text = white)
            if rows:
                return rows
        return []

    
    def _bb_find_wall_row(self, frame):
        '''Topmost "Wall" row in the Build panel, or ``None``.'''
        rows = self._bb_find_wall_rows(frame)
        return rows[0] if rows else None

    
    def _bb_wall_click_point(self, candidate):
        '''Click point for a Wall row that is already on screen, or ``None`` when the row is gone.

Returns the **freshest** read rather than insisting the list stands still: while the row was
re-read it could drift, the old confirmation returned False and the caller scrolled again —
which walked the list *past* the walls and left the batch clicking rows further down (or
nothing at all). As long as a Wall row is still in the panel, that row is the answer.'''
        tol = self.config.scale_scalar(_WALL_ROW_STABLE_TOL)
        best = candidate
        for _ in range(3):
            if self.stop_event.wait(0.2):
                return None
            frame = self.window.screenshot()
            if frame is None:
                return None
            self._update_config_size(frame)
            fresh = self._bb_find_wall_rows(frame)
            if not fresh:
                continue
            # Follow the row that is closest to where we last saw it, so a second wall group
            # sliding into view is never mistaken for the one we meant to click.
            best = min(fresh, key = (lambda r: abs(r[1] - candidate[1])))
            if abs(best[1] - candidate[1]) <= tol:
                return best
            candidate = best
        return best

    
    def _bb_panel_signature(self, frame):
        '''Cheap fingerprint of the Build-panel list, used to notice it stopped scrolling.'''
        (x, y, w, h) = self._bb_build_panel_region(frame)
        crop = frame[y:y + h, x:x + w]
        if crop.size == 0:
            return None
        return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (48, 96), interpolation = cv2.INTER_AREA)

    
    def _bb_scroll_build_panel(self, frame, village = 'builder'):
        '''Wheel down inside the Build panel (the list scrolls on the right).'''
        (h, w) = frame.shape[:2]
        clicks = _HV_WALL_PANEL_WHEEL_CLICKS if village == 'home' else _BB_WALL_PANEL_WHEEL_CLICKS
        self.input.scroll(int(w * 0.86), int(h * 0.55), clicks, kind = 'list')

    
    def _bb_wait_for_build_button(self, timeout = 4.0):
        '''Look for buildbtn.png on the Builder Base screen for up to ``timeout`` seconds (default 4s).
        Dismisses any leftover popups, dialogs, or panels if they block the build button.'''
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None or frame.size == 0:
                if self.stop_event.wait(0.25):
                    return None, None
                continue
            self._update_config_size(frame)
            bot_roi = VisionService.bottom_half_region(frame)
            (bx, by) = self.vision.find_template(frame, 'buildbtn.png', threshold = 0.76, region = bot_roi)
            if bx:
                logger.info('Builder Base: build button located at (%d, %d)', bx, by)
                return bx, by

            # Check if a dialog, chest claim, or return-home popup is still lingering
            (cx, cy) = self.vision.find_template(frame, 'bbpanelclose.png', threshold = 0.8)
            if cx:
                self.input.click(cx, cy, pause = 0.3, rand = False)
                continue
            (dx, dy) = self.vision.find_template(frame, 'bbdialogclose.png', threshold = 0.85)
            if dx:
                self.input.click(dx, dy, pause = 0.3, rand = False)
                continue
            (ox, oy) = self.vision.find_template(frame, 'okay.png', threshold = 0.78)
            if ox:
                self.input.click(ox, oy, pause = 0.3, rand = False)
                continue

            if self.stop_event.wait(0.3):
                return None, None
        return None, None

    def _should_upgrade_bb_walls(self):
        '''Whether a Builder Base wall pass is worth attempting. The Settings wall threshold
is a soft target here: Builder Gold / Builder Elixir is a different economy from Home
Village loot, and the Settings card documents that number for the Home Village flow. The
pass is attempted while the toggle is on because the batch proves its own affordability —
a red cost button stops the add loop, and a batch nothing can pay for is never confirmed.'''
        threshold = int(getattr(self, '_wall_upgrade_threshold', 0) or 0)
        if threshold <= 0:
            return True
        frame = self.window.screenshot()
        if frame is None:
            return False
        self._update_config_size(frame)
        triplet = VisionService.parse_hud_resources_triplet(VisionService.extract_top_right_hud_numbers(frame, panel_open = self._panel_docked(frame)))
        if triplet is None:
            # An unreadable HUD used to fail the pass silently — the most common reason the
            # toggle did nothing while the storages themselves were full.
            logger.info('Builder Base walls: HUD loot unreadable — attempting the pass anyway')
            return True
        (gold, elixir, _dark) = triplet
        if gold >= threshold or elixir >= threshold:
            logger.info('Builder Base walls: gold=%s elixir=%s reached threshold %s', gold, elixir, threshold)
            return True
        logger.info('Builder Base walls: gold=%s elixir=%s below the %s threshold — trying anyway (it only buys what it can pay for)', gold, elixir, threshold)
        return True

    
    def _maybe_upgrade_bb_walls(self, upgrade_walls, force = False):
        '''Builder Base wall upgrades between battles (Modes -> Upgrade walls). Rate-limited:
a pass costs a panel open/close plus OCR, and nothing here should ever add a pass while a
builder is mid-upgrade on the other side of the screen.'''
        if not upgrade_walls:
            return None
        now = time.monotonic()
        if not force and now - getattr(self, '_bb_wall_last_scan', 0) < _BB_WALL_SCAN_INTERVAL_SECONDS:
            return None

        # Look for 4 brief seconds for the build button before attempting wall upgrades
        bx, by = self._bb_wait_for_build_button(timeout = 4.0)
        if not bx:
            logger.info('Builder Base walls: Build button not visible within 4s — village not settled, skipping this pass')
            return None

        if not self._should_upgrade_bb_walls():
            self._bb_wall_last_scan = time.monotonic() - _BB_WALL_SCAN_INTERVAL_SECONDS + _BB_WALL_FAILED_RETRY_SECONDS
            return None
        cb = getattr(self, '_status_callback', None)
        if cb:
            cb('Upgrading Builder Base walls...')

        # Primary and secondary resource order based on loot priority
        primary_res = 'elixir' if getattr(self, '_loot_prioritise', None) == 'elixir' else 'gold'
        secondary_res = 'gold' if primary_res == 'elixir' else 'elixir'

        upgraded_any = False
        try:
            # Pass 1: Try primary resource (or fallback to whichever is affordable)
            self._bb_wall_other_resource_affordable = False
            upgraded_1 = self._upgrade_walls_from_build_panel(village = 'builder', preferred_resource = primary_res) is True
            if upgraded_1:
                upgraded_any = True
                logger.info('Builder Base walls: Pass 1 completed (%s)', primary_res)

            # Pass 2: If both resources were affordable on initial read, upgrade secondary resource too!
            if getattr(self, '_bb_wall_other_resource_affordable', False):
                self._check_stop()
                if self.stop_event.wait(1.5):
                    return None
                try:
                    self._bb_deselect_wall_ui()
                    self._bb_close_build_panel()
                except Exception:
                    pass
                logger.info('Builder Base walls: Pass 2 starting for %s (both resources available)', secondary_res)
                upgraded_2 = self._upgrade_walls_from_build_panel(village = 'builder', preferred_resource = secondary_res) is True
                if upgraded_2:
                    upgraded_any = True
                    logger.info('Builder Base walls: Pass 2 completed (%s)', secondary_res)
        except InterruptedError:
            raise
        except Exception:
            logger.warning('Builder Base walls: pass failed; continuing the farm loop', exc_info = True)
        finally:
            try:
                self._bb_deselect_wall_ui()
                self._bb_close_build_panel()
            except InterruptedError:
                raise
            except Exception:
                logger.warning('Builder Base walls: cleanup failed; continuing the farm loop', exc_info = True)

        now = time.monotonic()
        # Successful batches are rate-limited; failed attempts retry sooner so a transient
        # OCR/template miss does not leave walls untouched for the full interval.
        self._bb_wall_last_scan = now if upgraded_any else now - _BB_WALL_SCAN_INTERVAL_SECONDS + _BB_WALL_FAILED_RETRY_SECONDS
        if upgraded_any:
            logger.info('Builder Base walls: batch completed')
        return upgraded_any

    
    def _upgrade_walls_from_build_panel(self, village = 'builder', preferred_resource = None):
        '''New-UI wall upgrade, one algorithm for both villages: Build → scroll the
right-hand panel to Wall → Upgrade More → add walls while a currency can still pay →
confirm the batch → Okay.'''

        def _cost_pair(frame):
            '''Cost buttons + cost redness for this village's wall bar (bottom bar only, so the
panel rows' own cost icons can never be mistaken for the Upgrade buttons).'''
            # Builder Base reads the same bar through _bb_wall_prices_from_frame, which tries
            # the currency-icon anchors first and falls back to this reader.
            return VisionService.upgrade_cost_redness_by_resource_icons(frame, match_threshold = 0.55, region = self._bb_wall_action_region(frame, village = village))

        bx, by = self._bb_wait_for_build_button(timeout = 4.0)
        if not bx:
            logger.info('Wall upgrade: Build button not found within 4s — skipping this pass')
            return False
        self.input.click(bx, by, pause = 0.5, rand = False)
        if self.stop_event.wait(0.5):
            return None
        # A Wall row that is already visible ends the search *before* any scrolling: the panel
        # lists several wall groups and the loop used to keep wheeling past the first one,
        # hunting for a "better" row that was never needed (and often ending at the list
        # bottom, on building rows, where the click selected the wrong thing).
        row = None
        scrolls = 0
        last_sig = None
        no_move_count = 0
        max_scroll_steps = _HV_WALL_PANEL_SCROLL_STEPS if village == 'home' else _BB_WALL_PANEL_SCROLL_STEPS
        while True:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                return None
            self._update_config_size(frame)
            rows = self._bb_find_wall_rows(frame)
            if rows:
                row = self._bb_wall_click_point(rows[0])
                if row:
                    if scrolls:
                        logger.info('Wall upgrade: Wall row found after %d panel scroll(s) in %s', scrolls, village)
                    break
            if scrolls >= max_scroll_steps:
                logger.info('Wall upgrade: reached maximum scroll steps (%d) in %s — stopping search', max_scroll_steps, village)
                break
            sig = self._bb_panel_signature(frame)
            if sig is not None and last_sig is not None:
                # Nothing moved after the previous nudge: the list is at its end, so more
                # wheeling cannot reveal anything and only delays the skip.
                diff = float(np.mean(cv2.absdiff(sig, last_sig)))
                if diff < 0.5:
                    no_move_count += 1
                    if no_move_count >= 2:
                        logger.info('Wall upgrade: Build panel reached its end with no Wall row (after %d scroll(s))', scrolls)
                        break
                else:
                    no_move_count = 0
            last_sig = sig
            self._bb_scroll_build_panel(frame, village = village)
            scrolls += 1
            if self.stop_event.wait(0.35):
                return None
        if not row:
            logger.info('Wall upgrade: no Wall row in the Build panel — skipping this pass')
            return False
        self.input.click(pause = 0.6, rand = False, *row)
        (umx, umy) = (None, None)
        frame = None
        for _ in range(12):
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                return None
            self._update_config_size(frame)
            roi = self._bb_wall_action_region(frame, village = village)
            (umx, umy) = self.vision.find_template(frame, 'bbupgrademore.png', threshold = 0.8, region = roi)
            if not umx:
                (umx, umy) = self.vision.find_template(frame, 'upgrademore.png', threshold = 0.8, region = roi)
            if umx:
                break
            if self.stop_event.wait(0.5):
                return None
        if not umx:
            logger.info('Wall upgrade: Upgrade More never showed after the Wall row click — skipping this pass')
            return False
        self.input.click(umx, umy, pause = 0.5, rand = False)
        # Ensure the Upgrade More action bar actually replaced the single-wall bar before
        # reading Upgrade button anchors (the two-button bar shares the same X band).
        for settle_try in range(4):
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                break
            self._update_config_size(frame)
            roi = self._bb_wall_action_region(frame, village = village)
            (still_x, still_y) = self.vision.find_template(frame, 'bbupgrademore.png', threshold = 0.8, region = roi)
            if not still_x:
                (still_x, still_y) = self.vision.find_template(frame, 'upgrademore.png', threshold = 0.8, region = roi)
            if not still_x:
                break
            if settle_try == 1:
                self.input.click(still_x, still_y, pause = 0.45, rand = False)
            elif self.stop_event.wait(0.25):
                return None
        if village == 'builder':
            return self._bb_wall_batch_sequence(target_walls = 5, preferred_resource = preferred_resource, village = 'builder')
        else:
            return self._bb_wall_batch_sequence(target_walls = 5, preferred_resource = preferred_resource, village = 'home')

    
    _WallPrices = collections.namedtuple('_WallPrices', 'found_both both_red gold_center gold_red elixir_center elixir_red')

    
    def _bb_wall_prices_from_frame(self, frame, village = 'builder'):
        '''Both Upgrade prices of the wall bar, read exactly the way the Home Village batch
        does, with a second reader behind the first.

        Primary: the two currency icons in the top-right corner of each ``Upgrade`` button — a
        fixed anchor whose pixels never change, with the price digits counted for red just left of
        it. Fallback: the shipped ``multiupgrade.png`` anchors with the red counted in the box above
        each one (the reader the Home Village flow uses). Either way no digits enter a template, so
        a price change can never turn a match into a miss.'''
        region = self._bb_wall_action_region(frame, village = village)
        if village == 'home':
            multi = VisionService.upgrade_cost_redness_by_resource_icons(frame, match_threshold = 0.65, region = region)
            if not ((multi.gold.found and multi.gold.center) or (multi.elixir.found and multi.elixir.center)):
                multi = VisionService.upgrade_cost_redness_by_resource_icons(frame, match_threshold = 0.55, region = region)
            (gold, elixir) = (multi.gold, multi.elixir)
            found = bool((gold.found and gold.center) or (elixir.found and elixir.center))
            both_red = bool((gold.found and gold.redness >= _WALL_PRICE_RED_SHARE) and (elixir.found and elixir.redness >= _WALL_PRICE_RED_SHARE))
            gold_red = bool(not gold.found or gold.redness >= _WALL_PRICE_RED_SHARE)
            elixir_red = bool(not elixir.found or elixir.redness >= _WALL_PRICE_RED_SHARE)
            return self._WallPrices(found, both_red, gold.center, gold_red, elixir.center, elixir_red)

        pair = VisionService.bb_wall_payment_buttons(frame, gold_template = _BB_WALL_GOLD_TEMPLATE, elixir_template = _BB_WALL_ELIXIR_TEMPLATE, match_threshold = _BB_WALL_ANCHOR_THRESHOLD, region = region)
        if pair.found_both:
            return self._WallPrices(True, pair.both_red, pair.gold.center, pair.gold.price_red, pair.elixir.center, pair.elixir.price_red)
        multi = VisionService.upgrade_cost_redness_by_resource_icons(frame, match_threshold = 0.55, region = region)
        (gold, elixir) = (multi.gold, multi.elixir)
        found = bool((gold.found and gold.center) or (elixir.found and elixir.center))
        both_red = bool((gold.found and gold.redness >= _WALL_PRICE_RED_SHARE) and (elixir.found and elixir.redness >= _WALL_PRICE_RED_SHARE))
        gold_red = bool(not gold.found or gold.redness >= _WALL_PRICE_RED_SHARE)
        elixir_red = bool(not elixir.found or elixir.redness >= _WALL_PRICE_RED_SHARE)
        return self._WallPrices(found, both_red, gold.center, gold_red, elixir.center, elixir_red)

    
    def _bb_wall_read_prices(self, attempts = 3, village = 'builder'):
        '''Fresh frame plus both wall-bar prices, retried while the bar redraws.'''
        best_frame = None
        best_prices = None
        tries = max(1, int(attempts))
        for attempt in range(tries):
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(_BB_WALL_PRICE_READ_SETTLE_SECONDS):
                    return (None, None)
                continue
            self._update_config_size(frame)
            prices = self._bb_wall_prices_from_frame(frame, village = village)
            if prices.gold_center and prices.elixir_center:
                return (frame, prices)
            if best_frame is None or (prices.found_both and not (best_prices and best_prices.found_both)):
                best_frame = frame
                best_prices = prices
            elif prices.found_both:
                best_frame = frame
                best_prices = prices
            if attempt < tries - 1 and self.stop_event.wait(_BB_WALL_PRICE_READ_SETTLE_SECONDS):
                return (None, None)
        return (best_frame, best_prices)

    
    def _bb_wall_batch_sequence(self, target_walls = 5, preferred_resource = None, village = 'builder'):
        """Wall batch sequence: up to target_walls (or unlimited when target_walls is None), supporting dual resource passes."""
        added = 0
        village_name = 'Home Village' if village == 'home' else 'Builder Base'
        (frame, prices) = self._bb_wall_read_prices(attempts = 6, village = village)
        if frame is None or prices is None or not prices.found_both:
            logger.warning('%s walls: the Upgrade prices were not found in the wall bar - stopping without purchase', village_name)
            return False

        # Decide which resource this pass is targeting
        target_res = preferred_resource
        if target_res == 'gold':
            if prices.gold_red:
                if not prices.elixir_red and prices.elixir_center:
                    logger.info('%s walls: Gold is red but Elixir is affordable — switching to Elixir', village_name)
                    target_res = 'elixir'
                else:
                    logger.info('%s walls: Gold is red (not affordable for 1 wall)', village_name)
                    return False
        elif target_res == 'elixir':
            if prices.elixir_red:
                if not prices.gold_red and prices.gold_center:
                    logger.info('%s walls: Elixir is red but Gold is affordable — switching to Gold', village_name)
                    target_res = 'gold'
                else:
                    logger.info('%s walls: Elixir is red (not affordable for 1 wall)', village_name)
                    return False
        else:
            if village == 'home':
                target_res = 'elixir' if (prices.elixir_center and not prices.elixir_red) else ('gold' if (prices.gold_center and not prices.gold_red) else None)
            elif getattr(self, '_loot_prioritise', None) == 'elixir':
                target_res = 'elixir' if (prices.elixir_center and not prices.elixir_red) else ('gold' if (prices.gold_center and not prices.gold_red) else None)
            else:
                target_res = 'gold' if (prices.gold_center and not prices.gold_red) else ('elixir' if (prices.elixir_center and not prices.elixir_red) else None)

        if not target_res:
            logger.warning('%s walls: neither resource is affordable for 1 wall - stopping', village_name)
            return False

        # Check if the OTHER resource was ALSO affordable on this initial 1-wall read
        other_res = 'elixir' if target_res == 'gold' else 'gold'
        other_affordable = not (prices.elixir_red if other_res == 'elixir' else prices.gold_red)
        self._bb_wall_other_resource_affordable = other_affordable

        # 1 wall is already selected upon entering Upgrade More; add up to target_walls total
        # When target_walls is None (Home Village), no 5-wall limit! Adds as many affordable walls as possible.
        max_adds = 100 if village == 'home' else _BB_WALL_BATCH_MAX_ADDS
        adds_needed = max(0, target_walls - 1) if target_walls is not None else max_adds
        for i in range(adds_needed):
            self._check_stop()
            if not prices or not prices.found_both:
                break
            target_red = prices.gold_red if target_res == 'gold' else prices.elixir_red
            if target_red:
                break
            add = self._bb_wall_add_center(frame, village = village, prices = prices)
            if not add:
                logger.info('%s walls: Add Wall button not found or reached maximum wall limit for row', village_name)
                break
            self.input.click(*add, pause = _BB_WALL_ADD_CLICK_SECONDS, rand = False)
            added += 1
            (frame, prices) = self._bb_wall_read_prices(village = village)

        # If target price is red, remove walls until affordable
        while prices and prices.found_both and added > 0:
            self._check_stop()
            target_red = prices.gold_red if target_res == 'gold' else prices.elixir_red
            if not target_red:
                break
            logger.info('%s walls: %s price red; removing one wall', village_name, target_res)
            remove = self._bb_wall_remove_center(frame, village = village, prices = prices)
            if not remove:
                logger.warning('%s walls: Remove Wall button not found — cannot decrement', village_name)
                break
            logger.info('%s walls: clicking Remove Wall at (%d, %d)', village_name, remove[0], remove[1])
            self.input.click(*remove, pause = _BB_WALL_REMOVE_CLICK_SECONDS, rand = False)
            added -= 1
            (frame, prices) = self._bb_wall_read_prices(village = village)

        if frame is None or prices is None or not prices.found_both:
            logger.warning('%s walls: prices unreadable - stopping without purchase', village_name)
            return False

        target_red = prices.gold_red if target_res == 'gold' else prices.elixir_red
        if target_red:
            logger.warning('%s walls: cannot afford wall upgrade with %s - stopping without purchase', village_name, target_res)
            return False

        total_walls = 1 + added
        logger.info('%s walls: upgrading batch of %d wall(s) with %s', village_name, total_walls, target_res)
        return self._bb_wall_pay_and_okay(prices, resource = target_res, village = village)

    @staticmethod
    def _bb_wall_button_step(w, h, prices = None):
        '''Validated horizontal center-to-center spacing between adjacent wall bar buttons.'''
        expected = int(round(w * 0.08125))
        if prices and prices.gold_center and prices.elixir_center:
            (gx, gy) = prices.gold_center
            (ex, ey) = prices.elixir_center
            dx = abs(int(ex) - int(gx))
            dy = abs(int(ey) - int(gy))
            max_dy = max(14, int(round(h * 0.035)))
            min_dx = max(12, int(round(w * 0.055)))
            max_dx = max(min_dx + 1, int(round(w * 0.12)))
            if dy <= max_dy and min_dx <= dx <= max_dx:
                return dx
        return expected

    @staticmethod
    def _hv_wall_crop_is_red(frame, cx, cy, step):
        '''True when the label region of the wall button at ``(cx, cy)`` reads red (disabled).'''
        (h, w) = frame.shape[:2]
        btn_w = max(10, int(step * 0.9))
        btn_h = max(10, int(step * 0.9))
        x0 = max(0, int(cx - btn_w // 2))
        x1 = min(w, int(cx + btn_w // 2))
        y0 = max(0, int(cy - btn_h // 2))
        y1 = min(h, int(cy + btn_h // 2))
        crop = frame[y0:y1, x0:x1]
        if crop.size <= 0:
            return False
        text_area = crop[int(crop.shape[0] * 0.65):]
        if text_area.size <= 0:
            return False
        return VisionService.red_hue_fraction(text_area) >= 0.12

    @staticmethod
    def _bb_wall_two_row_anchor(w, prices):
        '''True when the Home Village wall bar wrapped into 2 rows (Build panel docked on right).'''
        if not prices:
            return False
        if prices.gold_center and prices.gold_center[0] < int(w * 0.46):
            return True
        if prices.elixir_center and prices.elixir_center[0] < int(w * 0.56):
            return True
        return False

    
    def _bb_wall_add_center(self, frame, village = 'builder', prices = None):
        '''Click point of the enabled "Add Wall" (+1) button, or ``None``.

NEVER clicks "+10 Add Wall":
In Home Village (1-row undocked bar):
    [-1 Remove Wall]  [+10 Add Wall]  [+1 Add Wall]  [Upgrade (Gold)]  [Upgrade (Elixir)]
    [+1 Add Wall] sits 1 step left of Gold (gx - step), or 2 steps left of Elixir (ex - 2 * step).
In Home Village (2-row docked-panel grid):
    Top row:    [-1 Remove Wall]  [+10 Add Wall]  [+1 Add Wall]
    Bottom row: [Upgrade (Gold)]  [Upgrade (Elixir)]  [Upgrade (Wall Ring)]
    [+1 Add Wall] sits in the top row above Upgrade (match ``addwall.png`` rightmost top-row hit,
    or 1 step right of Elixir column above the bottom row).
In Builder Base:
    [-1 Remove Wall]  [+1 Add Wall]  [Upgrade (Gold)]  [Upgrade (Elixir)]
    [+1 Add Wall] sits 1 step left of Gold (gx - step), or 2 steps left of Elixir (ex - 2 * step).'''
        if frame is None or frame.size == 0:
            return None

        if prices is None:
            prices = self._bb_wall_prices_from_frame(frame, village = village)

        (h, w) = frame.shape[:2]

        # 1. Primary: Geometric derivation from Gold / Elixir Upgrade buttons (immune to wall art changes)
        if prices and (prices.gold_center or prices.elixir_center):
            step = self._bb_wall_button_step(w, h, prices = prices)
            gy = int(prices.gold_center[1] if prices.gold_center else prices.elixir_center[1])
            two_row = (village == 'home') and self._bb_wall_two_row_anchor(w, prices)

            if two_row:
                region = self._bb_wall_action_region(frame, village = village)
                top_cut = gy - max(10, int(round(step * 0.25)))
                row_dy = max(12, int(round(step * 0.88)))
                top_matches = VisionService._find_template_matches(
                    frame, 'addwall.png', 0.58, region = region, max_matches = 8) or []
                top_bar = [
                    m for m in top_matches
                    if (int(m[1]) + int(m[3]) // 2) < top_cut
                    and int(w * 0.14) <= (int(m[0]) + int(m[2]) // 2) <= int(w * 0.68)
                ]
                if top_bar:
                    rightmost = max(top_bar, key = lambda m: m[0])
                    (left, top, tw, th, _conf) = rightmost
                    ax = int(left) + int(tw) // 2
                    ay = max(0, int(top) + int(th) // 2 - int(round(th * 0.85)))
                elif prices.elixir_center:
                    ax = int(prices.elixir_center[0] + step)
                    ay = int(gy - row_dy)
                else:
                    ax = int(prices.gold_center[0] + 2 * step)
                    ay = int(gy - row_dy)

                if 0 <= ax < w and 0 <= ay < h:
                    if self._hv_wall_crop_is_red(frame, ax, ay, step):
                        logger.info('%s walls: +1 Add Wall text is red (disabled/unaffordable)', village)
                        return None
                    return (ax, ay)
            else:
                if prices.gold_center:
                    (gx, gy_btn) = prices.gold_center
                    ax = int(gx - step)
                    ay = int(gy_btn)
                else:
                    (ex, ey_btn) = prices.elixir_center
                    ax = int(ex - 2 * step)
                    ay = int(ey_btn)

                if 0 <= ax < w and 0 <= ay < h:
                    if self._hv_wall_crop_is_red(frame, ax, ay, step):
                        logger.info('%s walls: +1 Add Wall text is red (disabled/unaffordable)', village)
                        return None
                    return (ax, ay)

        # 2. Template matching fallback:
        # Match "Add Wall" text. If multiple matches exist, pick the RIGHTMOST match (+1 Add Wall),
        # NEVER the leftmost match (+10 Add Wall)!
        region = self._bb_wall_action_region(frame, village = village)
        matches = VisionService._find_template_matches(frame, 'addwall.png', _BB_WALL_ANCHOR_THRESHOLD, region = region, max_matches = 8)
        if not matches:
            matches = VisionService._find_template_matches(frame, _BB_WALL_ADD_TEMPLATE, _BB_WALL_ANCHOR_THRESHOLD, region = region, max_matches = 8)

        if matches:
            bar_matches = [m for m in matches if int(w * 0.18) <= int(m[0]) + int(m[2]) // 2 <= int(w * 0.85)]
            if bar_matches:
                # The rightmost match in the action bar is [+1 Add Wall]!
                rightmost = max(bar_matches, key = lambda m: m[0])
                (left, top, tw, th, conf) = rightmost
                cx = int(left) + int(tw) // 2
                cy = max(0, int(top) + int(th) // 2 - int(round(th * 0.85)))
                return (cx, cy)

        # 3. Active lime addwall fallback
        (ax, ay) = VisionService.find_active_addwall(frame, region = region)
        if ax:
            return (ax, ay)

        return None

    
    def _bb_wall_remove_center(self, frame, village = 'builder', prices = None):
        '''Click point of the "Remove Wall" (-1) button, or ``None``.

Derives the button coordinate geometrically from the detected Upgrade button prices:
In Home Village (1-row undocked bar):
    [-1 Remove Wall]  [+10 Add Wall]  [+1 Add Wall]  [Upgrade (Gold)]  [Upgrade (Elixir)]
    Remove Wall is 3 steps to the left of Gold (or 4 steps left of Elixir).
In Home Village (2-row docked-panel grid):
    Top row:    [-1 Remove Wall]  [+10 Add Wall]  [+1 Add Wall]
    Bottom row: [Upgrade (Gold)]  [Upgrade (Elixir)]  [Upgrade (Wall Ring)]
    Remove Wall sits directly above Upgrade (Gold).
In Builder Base:
    [-1 Remove Wall]  [+1 Add Wall]  [Upgrade (Gold)]  [Upgrade (Elixir)]
    Remove Wall is 2 steps to the left of Gold (or 3 steps left of Elixir).'''
        if frame is None or frame.size == 0:
            return None

        if prices is None:
            prices = self._bb_wall_prices_from_frame(frame, village = village)

        (h, w) = frame.shape[:2]

        # 1. Primary: Geometric derivation from detected Upgrade price buttons (highest accuracy)
        if prices and (prices.gold_center or prices.elixir_center):
            step = self._bb_wall_button_step(w, h, prices = prices)
            gx = prices.gold_center[0] if prices.gold_center else None
            gy = prices.gold_center[1] if prices.gold_center else None
            ex = prices.elixir_center[0] if prices.elixir_center else None
            ey = prices.elixir_center[1] if prices.elixir_center else None
            two_row = (village == 'home') and self._bb_wall_two_row_anchor(w, prices)

            if two_row:
                base_y = int(gy if gy is not None else ey)
                row_dy = max(12, int(round(step * 0.88)))
                top_cut = base_y - max(10, int(round(step * 0.25)))
                region = self._bb_wall_action_region(frame, village = village)
                rem_matches = VisionService._find_template_matches(
                    frame, 'removewall.png', 0.65, region = region, max_matches = 4) or []
                top_rem = [
                    m for m in rem_matches
                    if (int(m[1]) + int(m[3]) // 2) < top_cut
                    and int(w * 0.14) <= (int(m[0]) + int(m[2]) // 2) <= int(w * 0.55)
                ]
                if top_rem:
                    leftmost = min(top_rem, key = lambda m: m[0])
                    (left, top, tw, th, _conf) = leftmost
                    return (int(left) + int(tw) // 2, max(0, int(top) + int(th) // 2 - int(round(th * 0.85))))
                rx = int(gx) if gx is not None else int(ex - step)
                ry = int(base_y - row_dy)
                if 0 <= rx < w and 0 <= ry < h:
                    return (rx, ry)

            if gx is not None and ex is not None:
                cy = int((gy + ey) / 2.0) if abs(int(ey) - int(gy)) <= max(14, int(round(h * 0.035))) else int(gy)
                rx = int(gx - 3.0 * step) if village == 'home' else int(gx - 2.0 * step)
                if 0 <= rx < w and 0 <= cy < h:
                    return (rx, cy)

            if gx is not None and gy is not None:
                rx = int(gx - 3.0 * step) if village == 'home' else int(gx - 2.0 * step)
                if 0 <= rx < w and 0 <= gy < h:
                    return (rx, gy)

            if ex is not None and ey is not None:
                rx = int(ex - 4.0 * step) if village == 'home' else int(ex - 3.0 * step)
                if 0 <= rx < w and 0 <= ey < h:
                    return (rx, ey)

        # 2. Secondary: Fallback relative to Add Wall button if detected
        add = self._bb_wall_add_center(frame, village = village, prices = prices)
        if add:
            step = self._bb_wall_button_step(w, h, prices = prices)
            rx = int(add[0] - 2.0 * step) if village == 'home' else int(add[0] - 1.0 * step)
            if 0 <= rx < w:
                return (rx, int(add[1]))

        # 3. Fallback: Template matching strictly inside wall action bar region
        region = self._bb_wall_action_region(frame, village = village)
        for template in (_BB_WALL_REMOVE_TEMPLATE, 'removewall.png'):
            (rx, ry) = VisionService.find_template(frame, template, threshold = 0.70, region = region)
            if rx is not None:
                return (rx, ry)

        return None

    
    def _bb_wall_pay_and_okay(self, prices, resource = None, village = 'builder'):
        '''Click the Upgrade button for the chosen resource, then Okay the "Upgrade Walls" dialog.'''
        picked = None
        if resource == 'gold':
            picked = prices.gold_center if (prices.gold_center and not prices.gold_red) else None
        elif resource == 'elixir':
            picked = prices.elixir_center if (prices.elixir_center and not prices.elixir_red) else None
        else:
            for (center, red) in ((prices.gold_center, prices.gold_red), (prices.elixir_center, prices.elixir_red)):
                if center and not red:
                    picked = center
                    break
        village_name = 'Home Village' if village == 'home' else 'Builder Base'
        if picked is None:
            logger.info('%s walls: chosen price is not payable — not opening a purchase', village_name)
            return False
        res_name = ('Gold' if picked == prices.gold_center else 'Elixir') if village == 'home' else ('Builder Gold' if picked == prices.gold_center else 'Builder Elixir')
        logger.info('%s walls: paying with %s', village_name, res_name)
        self.input.click(*picked, pause = _BB_WALL_UPGRADE_CLICK_SECONDS, rand = False)
        (okx, oky) = self._wait_for_image('wallokay.png', timeout = _BB_WALL_OKAY_TIMEOUT_SECONDS, error = False)
        if not okx:
            (okx, oky) = self._wait_for_image('okay.png', timeout = 1.0, error = False)
        if not okx:
            logger.warning('%s walls: Okay not found after Upgrade — leaving the dialog for recovery', village_name)
            return False
        self.input.click(okx, oky, pause = 0.4, rand = False)
        if self.stop_event.wait(0.5):
            return None
        # A red total keeps Okay disabled and the dialog open; do not let that window
        # outlive the pass — close it via its red X and report the batch as not paid.
        frame = self.window.screenshot()
        residue = False
        if frame is not None:
            self._update_config_size(frame)
            (rx, _) = self.vision.find_template(frame, 'wallokay.png', threshold = 0.68)
            residue = bool(rx)
        if residue:
            logger.info('%s walls: Okay left the dialog open — closing via red X', village_name)
            (cx, cy) = self.vision.find_template(frame, 'bbdialogclose.png', threshold = 0.85)
            if not cx:
                (cx, cy) = self.vision.find_template(frame, 'exit.png', threshold = 0.68)
            if cx:
                self.input.click(cx, cy, pause = 0.4, rand = False)
        else:
            logger.info('%s walls: batch confirmed', village_name)
        return not residue

    
    def _bb_deselect_wall_ui(self):
        '''Dismiss any open dialog first, then tap ground to close the wall selection.

The red ``bbdialogclose.png`` X is checked first: a dialog's Okay can be disabled (a red
total a batch cannot pay for) while its X always works, and the level-9 confirm window the
old hammer clicks used to leave behind has no Okay at all.'''
        for template in ('bbdialogclose.png', 'wallokay.png', 'okay.png', 'exit.png'):
            frame = self.window.screenshot()
            if frame is None:
                break
            self._update_config_size(frame)
            threshold = 0.85 if template == 'bbdialogclose.png' else 0.68
            (x, y) = self.vision.find_template(frame, template, threshold = threshold)
            if not x:
                continue
            self.input.click(x, y, pause = 0.4, rand = False)
            if self.stop_event.wait(0.5):
                return None
        if frame is not None:
            (h, w) = frame.shape[:2]
            # Top-center forest margin sits outside all buildable tiles and HUD controls.
            self.input.click(int(w * 0.50), int(h * 0.03), pause = 0.25, rand = False)
        else:
            empty_pt = None
            try:
                empty_pt = self.config.get_point('empty')
            except Exception:
                empty_pt = None
            if empty_pt:
                self.input.click(empty_pt[0], empty_pt[1], pause = 0.25, rand = False)

    
    def _bb_close_build_panel(self):
        '''Close the Build panel by its red X and make sure the home bar is usable again.'''
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        (cx, cy) = self.vision.find_template(frame, 'bbpanelclose.png', threshold = 0.75)
        if not cx:
            (cx, cy) = self.vision.find_template(frame, 'bbdialogclose.png', threshold = 0.75)
        if not cx:
            bot_roi = VisionService.bottom_half_region(frame)
            (bx, _) = self.vision.find_template(frame, 'buildbtn.png', threshold = 0.76, region = bot_roi)
            if bx:
                return None
            (ax, _) = self.vision.find_template(frame, 'attack.png', region = bot_roi)
            if ax:
                return None
            # The Build/Battle bar may still be sliding in after wall deselection — re-check briefly before fallback click.
            if not self.stop_event.wait(0.45):
                retry_frame = self.window.screenshot()
                if retry_frame is not None:
                    self._update_config_size(retry_frame)
                    retry_bot = VisionService.bottom_half_region(retry_frame)
                    (rbx, _) = self.vision.find_template(retry_frame, 'buildbtn.png', threshold = 0.76, region = retry_bot)
                    (rax, _) = self.vision.find_template(retry_frame, 'attack.png', region = retry_bot)
                    if rbx or rax:
                        return None
                    (rcx, rcy) = self.vision.find_template(retry_frame, 'bbpanelclose.png', threshold = 0.75)
                    if rcx:
                        cx, cy = rcx, rcy
            if not cx:
                (h, w) = frame.shape[:2]
                cx, cy = int(w * 0.95), int(h * 0.09)
                logger.info('Wall upgrade: Build panel close template not found, clicking fallback close point (%d, %d)', cx, cy)
        self.input.click(cx, cy, pause = 0.4)
        if self.stop_event.wait(0.45):
            return None
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        (ax, ay) = self.vision.find_template(frame, 'attack.png', region = VisionService.bottom_half_region(frame))
        if not ax:
            logger.info('Wall upgrade: home bar missing after closing the panel — running recovery')
            self._recover_stuck_screen()

    
    def _start_unit_tracker(self, frame, diamond_corners=None):
        """No-op tracker starter (troop tracking feature removed)."""
        return None

    def _stop_unit_tracker(self, tracker=None, strategy=None):
        """No-op tracker stopper (troop tracking feature removed)."""
        if strategy is not None:
            strategy.unit_tracker = None
        self._active_tracker = None

    def _find_match_and_attack(self, method_id, ranked_fill = False):
        """One attack cycle. Returns ``'ranked_limit'`` (stop now), ``'troop'`` (troops missing — retry later), or None."""
        ActionLogger.get().emit("Searching for enemy village...", detailed=False)
        battle_template = 'rankedbattle.png' if ranked_fill else 'farmbattle.png'
        (fx, fy) = self._find_template_once(battle_template)
        if fx:
            # A previous cycle left the battle-selection screen open (stolen tap / derail) —
            # use it directly instead of hunting for the home Attack button it covers.
            logger.info('Attack: battle-selection screen already open — continuing from Find a Match')
        else:
            (ax, ay) = self._wait_for_attack_with_nudge()
            if not ax:
                logger.warning('Attack: attack.png not found — running recovery')
                self._recover_stuck_screen()
                return None
            # Home screen confirmed (Attack visible) → the HUD is readable: record the
            # pre-attack loot baseline / accumulate the previous battle's gains.
            # [recovered: this call existed only in the wall path — with walls off the
            # loot tracker never ran (live repro: 3 battles, session totals stuck at 0)]
            self._loot_snapshot_before_attack()
            self.input.click(ax, ay, pause = 0.1)
            (fx, fy) = self._wait_for_image(battle_template)
        if not fx:
            if ranked_fill:
                msg = 'Ranked battle button not found — daily limit may be reached. Stopping.'
                logger.info(msg)
                cb = getattr(self, '_status_callback', None)
                if cb:
                    cb(msg)
                return 'ranked_limit'
            logger.warning('Attack: %s not found — running recovery', battle_template)
            self._recover_stuck_screen()
            return None
        self.input.click(fx, fy, pause = 0.1)
        # A single tap here is unreliable: event popups (Card Hunt etc.) or a still-animating
        # screen can eat it. Verify the army screen (attack2) actually appeared; while the
        # Find a Match button is still on screen, the tap was stolen — tap again (the first
        # stolen tap also closes whatever popup ate it).
        (a2x, a2y) = self._wait_for_image('attack2.png', timeout = 5, error = False)
        for _ in range(3):
            if a2x:
                break
            (rfx, rfy) = self._find_template_once(battle_template)
            if not rfx:
                break
            logger.info('%s still on screen — click was eaten (popup?); re-clicking', battle_template)
            self.input.click(rfx, rfy, pause = 0.1)
            (a2x, a2y) = self._wait_for_image('attack2.png', timeout = 5, error = False)
        if not a2x:
            (a2x, a2y) = self._wait_for_image('attack2.png')
        if not a2x:
            logger.warning('Attack: attack2.png not found — running recovery')
            self._recover_stuck_screen()
            return None
        if method_id == 3 and not self._ensure_valkyrie_army_from_recipes():
            # Attack anyway with whatever is trained — a partial Valkyrie army still loots, and
            # bailing out here would leave the Find a Match screen open with nothing to recover it.
            msg = 'Valkyrie army not confirmed (slow screen or missing saved recipe) — attacking with current army'
            logger.warning(msg)
            cb = getattr(self, '_status_callback', None)
            if cb:
                cb(msg)
        if a2x:
            self.input.click(a2x, a2y, pause = 0.1)
            if ranked_fill:
                (rx, ry) = self._wait_for_image('rankedattackconfirm.png', timeout = 10)
                if not rx:
                    logger.warning('rankedattackconfirm.png not found after attack2.png')
                else:
                    self.input.click(rx, ry, pause = 0.1)
        skips = 0
        max_skips = getattr(self, '_max_next_skips', 50)
        cb = getattr(self, '_status_callback', None)
        has_loot_filter = not ranked_fill and (getattr(self, '_min_gold', 0) > 0 or getattr(self, '_min_elixir', 0) > 0 or getattr(self, '_min_dark_elixir', 0) > 0)
        tracer = get_attack_tracer()
        if tracer.active:
            tracer.set_phase('home_loot_scan')

        # Wait for matchmaking clouds after confirming attack
        self._bb_wait_for_search_clouds(village_name = 'Home Village')

        accepted_loot = (0, 0, 0)
        while True:
            self._wait_for_any_image(('surrender.png', 'endbattle.png'), timeout = 30)
            # Ensure any lingering or transition clouds are completely gone before OCR reads the HUD
            self._bb_wait_for_search_clouds(village_name = 'Home Village')
            frame = self.window.screenshot()
            if frame is None:
                return None
            self._update_config_size(frame)
            if self.stop_event.wait(0.3):
                return None
            frame = self.window.screenshot()
            if frame is None:
                return None
            
            gold, elixir, de = self.loot_ocr.read_battle_loot(frame)
            accepted_loot = (gold, elixir, de)
            ActionLogger.get().emit(f"Base loot: {gold:,} Gold, {elixir:,} Elixir, {de:,} DE", detailed=True)
            logger.info(f"Raid loot found: Gold={gold:,}, Elixir={elixir:,}, DE={de:,} (Target: G>={getattr(self, '_min_gold', 0):,}, E>={getattr(self, '_min_elixir', 0):,}, DE>={getattr(self, '_min_dark_elixir', 0):,})")
            if cb:
                cb(f"Loot: G {gold:,} | E {elixir:,} | DE {de:,}")
            
            if not has_loot_filter:
                ActionLogger.get().emit(f"Target accepted! Gold: {gold:,} | Elixir: {elixir:,} | DE: {de:,}", detailed=False)
                break
            
            meets_gold = (gold >= self._min_gold) if self._min_gold > 0 else False
            meets_elixir = (elixir >= self._min_elixir) if self._min_elixir > 0 else False
            meets_de = (de >= self._min_dark_elixir) if self._min_dark_elixir > 0 else False
            huge_loot = (gold >= 1500000 or elixir >= 1500000)

            if getattr(self, '_loot_match_condition', 'any') == 'all':
                meets_loot = (self._min_gold <= 0 or meets_gold) and (self._min_elixir <= 0 or meets_elixir) and (self._min_dark_elixir <= 0 or meets_de)
            else:
                meets_loot = meets_gold or meets_elixir or meets_de
            
            if meets_loot or huge_loot:
                logger.info(f"Target accepted! Gold={gold:,}, Elixir={elixir:,}, DE={de:,}")
                ActionLogger.get().emit(f"Target accepted! Gold: {gold:,} | Elixir: {elixir:,} | DE: {de:,}", detailed=False)
                if cb:
                    cb(f"Target found: G {gold:,} | E {elixir:,}")
                break
            
            skips += 1
            ActionLogger.get().emit(f"Skipping base #{skips} (Loot below target). Searching next...", detailed=True)
            if skips >= max_skips:
                logger.warning(f"Reached max Next skips limit ({max_skips}). Attacking current base.")
                if cb:
                    cb(f"Max skips ({skips}) reached -> attacking")
                break
            
            logger.info(f"Loot below threshold. Clicking Next... (Skip #{skips}/{max_skips})")
            if cb:
                cb(f"Skipping base ({skips}/{max_skips})...")
            
            (h_f, w_f) = frame.shape[:2]
            next_x = int(0.9135 * w_f)
            next_y = int(0.7185 * h_f)
            self.input.click(next_x, next_y, pause = 0.2)
            if tracer.active:
                tracer.record_event('next_skip', skip_index=skips, gold=gold, elixir=elixir, de=de)
            
            if self.stop_event.wait(0.8):
                return None
            # Wait for search clouds generated by Next skip to clear before looping
            self._bb_wait_for_search_clouds(village_name = 'Home Village')

        self._record_found_loot(*accepted_loot)
        if tracer.active:
            tracer.set_phase('home_deploy', note=f'method={method_id}')

        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        (h, w) = frame.shape[:2]
        cy = h // 2
        cx = w // 2
        if _BB_HUMAN_CAMERA:
            if not self._bb_human_camera_nudge(frame):
                return None
        else:
            self.input.move(cx, cy)
            if self.stop_event.wait(0.05):
                return None
            self.input.scroll(cx, cy, 4)
        frame = self.window.screenshot()
        if frame is None:
            return None
        self._update_config_size(frame)
        strategy = self._get_strategy(method_id)
        strategy.event_handler = self._battle_rewards

        diamond_corners = [self.config.get_point(k) for k in ('left', 'top', 'right', 'bottom')]
        tracker = self._start_unit_tracker(frame, diamond_corners=diamond_corners)
        strategy.unit_tracker = tracker

        try:
            self._is_deploying = True
            ActionLogger.get().emit("Starting attack deployment", detailed=False)
            try:
                result = strategy.execute(frame, self.stop_event)
            finally:
                self._is_deploying = False
                self.reset_inactivity_timer()
            ActionLogger.get().emit("All troops deployed. Waiting for battle to conclude...", detailed=False)
            ActionLogger.get().emit_completed("troop deployment")
            if tracer.active:
                tracer.set_phase('home_battle_wait')
            self._wait_for_battle_end(
                is_sneaky = method_id == 1,
                strategy = None if result is False else strategy,
            )
            return 'troop' if result is False else None
        finally:
            self._stop_unit_tracker(tracker, strategy)

    
    def _get_strategy(self, method_id):
        cb = getattr(self, '_status_callback', None)
        eq = getattr(self, '_earthquake_method', EARTHQUAKE_METHOD_CURVE)
        secondary = getattr(self, '_secondary_troop_template', '')
        secondary_count = getattr(self, '_secondary_troop_count', 12)
        custom_data = getattr(self, '_custom_strategy_data', None)

        if custom_data:
            from app.core.strategies import CustomArmyStrategy
            return CustomArmyStrategy(self.input, self.vision, self.config, self.stop_event, custom_data, status_callback = cb, earthquake_method = eq)

        if method_id == 1:
            return TroopSpamStrategy(self.input, self.vision, self.config, self.stop_event, 'sneaky', 15, status_callback = cb, earthquake_method = eq, secondary_template = secondary, secondary_count = secondary_count)
        if method_id == 2:
            return TroopSpamStrategy(self.input, self.vision, self.config, self.stop_event, 'superminion', 3.1, status_callback = cb, earthquake_method = eq, secondary_template = secondary, secondary_count = secondary_count)
        if method_id == 3:
            return TroopSpamStrategy(self.input, self.vision, self.config, self.stop_event, 'valkyrie', 5.5, status_callback = cb, earthquake_method = eq, secondary_template = secondary, secondary_count = secondary_count)
        if method_id == 4:
            return EdragStrategy(self.input, self.vision, self.config, self.stop_event, status_callback = cb, earthquake_method = eq, secondary_template = secondary, secondary_count = secondary_count)
        return TroopSpamStrategy(self.input, self.vision, self.config, self.stop_event, 'sneaky', 15, status_callback = cb, earthquake_method = eq, secondary_template = secondary, secondary_count = secondary_count)

    
    def _run_delayed_recheck_if_due(self, strategy):
        '''Invoke the strategy's 30-second additional troop check once due while battle is active.'''
        if strategy is None:
            return False
        if getattr(strategy, '_delayed_recheck_done', False):
            return False
        done_at = getattr(strategy, '_initial_deploy_done_at', None)
        delay = float(getattr(strategy, '_additional_recheck_delay', 30.0))
        if done_at is None or (time.time() - done_at) < delay:
            return False
        cb = getattr(self, '_status_callback', None)
        self._is_deploying = True
        try:
            return bool(strategy.maybe_run_delayed_recheck(self.stop_event, status_callback = cb))
        finally:
            self._is_deploying = False
            self.reset_inactivity_timer()

    def _wait_for_battle_over(self, timeout = _MANUAL_BATTLE_WAIT_SECONDS, strategy = None):
        '''Hands-off wait: no End Battle / Surrender taps. Returns once neither button has been on screen for ~1.5s.'''
        start = time.time()
        gone_since = None
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return None
                continue
            self._update_config_size(frame)
            (ex, ey) = self.vision.find_template(frame, 'endbattle.png')
            (sx, sy) = self.vision.find_template(frame, 'surrender.png')
            if ex or sx:
                gone_since = None
                self._run_delayed_recheck_if_due(strategy)
            elif gone_since is None:
                gone_since = time.time()
            elif time.time() - gone_since >= 1.5:
                return None
            if self.stop_event.wait(1):
                return None
        logger.warning('Battle still live after %ds — giving up the wait (auto-end is off)', timeout)

    def _wait_for_endbattle_with_recheck(self, strategy, timeout = 60):
        '''Wait up to ``timeout``s for endbattle.png while triggering the 30s troop check on schedule.'''
        if strategy is None:
            return self._wait_for_image('endbattle.png', timeout = timeout, error = False)
        deadline = time.time() + timeout
        done_at = getattr(strategy, '_initial_deploy_done_at', None)
        delay = float(getattr(strategy, '_additional_recheck_delay', 30.0))
        if done_at is not None and not getattr(strategy, '_delayed_recheck_done', False):
            due_in = (done_at + delay) - time.time()
            if 0 < due_in < timeout:
                (bx, by) = self._wait_for_image('endbattle.png', timeout = due_in, error = False)
                if bx:
                    return (bx, by)
        self._run_delayed_recheck_if_due(strategy)
        remaining = deadline - time.time()
        if remaining <= 0:
            return (None, None)
        return self._wait_for_image('endbattle.png', timeout = remaining, error = False)

    def _wait_for_battle_end(self, is_sneaky, strategy = None):
        # Extras -> "3 Star" toggle: ON = hands-off, let the battle finish (3 stars / timer);
        # OFF = the original flow below (ends the battle itself after the loot delay).
        if getattr(self, '_three_star_mode', True):
            self._wait_for_battle_over(strategy = strategy)
            return None
        if is_sneaky:
            if self.stop_event.wait(3):
                return None
            (sx, sy) = self._wait_for_image('surrender.png', timeout = 2, error = False)
            if sx:
                self.input.click(sx, sy, pause = 0.1)
                return None
            (bx, by) = self._wait_for_image('endbattle.png', timeout = 2, error = False)
            if bx:
                self.input.click(bx, by, pause = 0.1)
                return None
            return None

        delay = getattr(self, '_battle_end_delay', 20)
        (bx, by) = self._wait_for_endbattle_with_recheck(strategy, timeout = 60)
        if bx:
            if delay > 0:
                logger.info(f"1 Star / End Battle active. Waiting {delay}s for troops to clean up additional loot...")
                cb = getattr(self, '_status_callback', None)
                if cb:
                    cb(f"1 Star reached - looting for {delay}s...")
                
                start_delay = time.time()
                while time.time() - start_delay < delay:
                    if self.stop_event.wait(1.0):
                        return None
                    frame = self.window.screenshot()
                    if frame is not None:
                        (ox, oy) = self.vision.find_template(frame, 'okay.png')
                        if ox:
                            logger.info("Battle naturally finished during post-1-star delay.")
                            return None
                    self._run_delayed_recheck_if_due(strategy)

                frame = self.window.screenshot()
                if frame is not None:
                    (nbx, nby) = self.vision.find_template(frame, 'endbattle.png')
                    if nbx:
                        bx, by = nbx, nby

            self.input.click(bx, by, pause = 0.1)
            return None

        (sx, sy) = self._wait_for_image('surrender.png', timeout = 2, error = False)
        if sx:
            self.input.click(sx, sy, pause = 0.1)
            return None

    
    def _return_home(self):
        '''Poll simultaneously for Okay / Return Home / Chest Claim, then wait briefly until back on Home Village.'''
        ActionLogger.get().emit("Battle finished. Returning home...", detailed=False)
        deadline = time.monotonic() + 14.0
        saw_okay = False
        while time.monotonic() < deadline:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.35):
                    return saw_okay
                continue
            self._update_config_size(frame)
            if self._battle_rewards.handle(frame):
                continue

            (ox, oy) = self.vision.find_template(frame, 'okay.png')
            if ox:
                saw_okay = True
                self.input.click(ox, oy, pause = 0.12)
                if self.stop_event.wait(0.2):
                    return saw_okay
                continue

            returnhome_tpls = ('returnhome.png', 'returnhome2.png') if self.config.aspect_key == ASPECT_16_10 else ('returnhome.png',)
            rx, ry = None, None
            for tpl in returnhome_tpls:
                (rx, ry) = self.vision.find_template(frame, tpl)
                if rx:
                    break
            if rx:
                self.input.click(rx, ry, pause = 0.1)
                self._wait_for_home_transition_after_return(returnhome_tpls)
                return saw_okay

            (cx, cy) = self.vision.find_template(frame, 'chestclaim.png')
            if cx:
                logger.info('Post-battle UI: chestclaim.png (replacing return home); running chest flow')
                self.input.click(cx, cy, pause = 0.2)
                if self.stop_event.wait(0.35):
                    return saw_okay
                self._tap_empty_until_chest_continue()
                return saw_okay

            if self.stop_event.wait(0.2):
                return saw_okay
        logger.warning('Timeout waiting for okay.png / returnhome.png / chestclaim.png')
        return saw_okay

    def _wait_for_home_transition_after_return(self, returnhome_tpls, timeout: float = 2.4) -> None:
        '''Wait briefly after clicking Return Home so fading Victory UI does not get double-clicked in recovery.'''
        if self.stop_event.wait(0.45):
            return
        deadline = time.monotonic() + max(0.2, float(timeout) - 0.45)
        while time.monotonic() < deadline:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                return
            self._update_config_size(frame)
            (ax, _) = self.vision.find_template(frame, 'attack.png', region=VisionService.bottom_half_region(frame))
            if ax:
                ActionLogger.get().emit("Returned home safely.", detailed=False)
                ActionLogger.get().emit_completed("return home sequence")
                return
            still_return = any(self.vision.find_template(frame, tpl)[0] for tpl in returnhome_tpls)
            if not still_return:
                if self.stop_event.wait(0.25):
                    return
                return
            if self.stop_event.wait(0.18):
                return

    
    def _wait_for_return_home_or_chest_claim(self, timeout = 10):
        '''
Poll one frame for ``returnhome.png`` (+ ``returnhome2.png`` on 16:10 only) then ``chestclaim.png`` (only one should match).
Returns (``"return"`` | ``"chest"``, x, y) or (None, None, None) on timeout.
'''
        start = time.time()
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return (None, None, None)
                continue
            self._update_config_size(frame)
            if self._battle_rewards.handle(frame):
                continue
            (rx, ry) = (None, None)
            returnhome_tpls = ('returnhome.png', 'returnhome2.png') if self.config.aspect_key == ASPECT_16_10 else ('returnhome.png',)
            for tpl in returnhome_tpls:
                (rx, ry) = self.vision.find_template(frame, tpl)
                if rx:
                    break  # [recovered: decompiler dropped this break, letting the last template overwrite a match]
            if rx:
                return ('return', rx, ry)
            (cx, cy) = self.vision.find_template(frame, 'chestclaim.png')
            if cx:
                return ('chest', cx, cy)
            if self.stop_event.wait(0.25):
                return (None, None, None)
            if time.time() - start < timeout:
                continue
        logger.warning('Timeout waiting for returnhome.png / returnhome2.png (16:10) or chestclaim.png')
        return (None, None, None)

    
    def _random_point_chest_tap_through(self):
        '''Random point near center-right of the capture for chest tap-through (±85 px from anchor).'''
        (w, h) = (self.config.width, self.config.height)  # [recovered: pycdc reversed STORE_FAST_STORE_FAST pairs]
        if w <= 1 or h <= 1:
            (w, h) = (self.config.ref_width, self.config.ref_height)
        cx = int(w * 0.75)
        cy = h // 2
        j = 85
        return (max(0, min(w - 1, cx + random.randint(-j, j))), max(0, min(h - 1, cy + random.randint(-j, j))))

    
    def _tap_empty_until_chest_continue(self):
        '''After ``chestclaim`` was clicked: tap center-right (±85px) until ``chestcontinue.png``, then click it (home).'''
        CHEST_TAP_TIMEOUT = 120
        deadline = time.time() + CHEST_TAP_TIMEOUT
        while time.time() < deadline:
            self._check_stop()
            (nx, ny) = self._random_point_chest_tap_through()
            self.input.click_at(nx, ny, rand = False)
            t0 = time.time()
            if self.stop_event.wait(0.15):
                return None
            frame2 = self.window.screenshot()
            if not frame2 is None:
                self._update_config_size(frame2)
                (tx, ty) = self.vision.find_template(frame2, 'chestcontinue.png')
                if tx:
                    logger.info('Chest reward: chestcontinue.png found; clicking (expect home village)')
                    self.input.click(tx, ty, pause = 0.25)
                    return None
            elapsed = time.time() - t0
            to_wait = max(0.05, 0.5 - elapsed)
            if self.stop_event.wait(to_wait):
                return None
        logger.warning(f'''chestcontinue.png not seen within {int(CHEST_TAP_TIMEOUT)}s after chest claim; continuing bot loop''')  # [recovered: decompiler misnested this inside the loop, ending the tap-through after one tap]
        return None

    
    def _is_star_bonus_claimed(self):
        '''True if neither emptystar nor glowstar matches strongly (bonus claimed / not shown).'''
        frame = self.window.screenshot()
        if frame is None:
            return False
        self._update_config_size(frame)
        for template in ('emptystar.png', 'glowstar.png'):
            (_, _, confidence) = self.vision.find_template_with_confidence(frame, template, threshold = 0)  # [recovered + verified against original bytecode]
            if confidence >= _STAR_BONUS_THRESHOLD:
                return False
        return True

    
    def _is_bb_star_bonus_finished(self):
        '''True when ``bstar.png`` is not visible in the bottom half (BB star bonus attacks done).'''
        frame = self.window.screenshot()
        if frame is None:
            return False
        self._update_config_size(frame)
        bot_roi = VisionService.bottom_half_region(frame)
        (_, _, confidence) = self.vision.find_template_with_confidence(frame, _BB_STAR_BONUS_TEMPLATE, threshold = 0.0, region = bot_roi)  # [recovered + verified against original bytecode]
        return confidence < _STAR_BONUS_THRESHOLD

    
    def _home_screen_recovery(self):
        '''Ensures we are back at home screen. Escapes popups, stray screens, live battles, and end screens.'''
        recovery_start = time.monotonic()
        next_capital_scan = 0.0
        for _ in range(20):
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(1):
                    return None
                continue
            self._update_config_size(frame)
            if self._battle_rewards.handle(frame):
                continue
            if self._dismiss_okay_or_exit_on_frame(frame):
                if self.stop_event.wait(0.3):
                    return None
                continue
            # Home check FIRST and before any OCR: this is the common case after
            # Return Home was just clicked, and every template/OCR scan below only
            # wasted time until the screen finished fading in.
            (hx, hy) = self.vision.find_template(frame, 'attack.png', region = VisionService.bottom_half_region(frame))
            if hx or self._home_village_dark_elixir_visible(frame):
                self._reload_first_seen = None
                self._mark_bot_progress()
                return None
            now = time.monotonic()
            if now >= next_capital_scan:
                next_capital_scan = now + 1.5
                (chx, chy) = self._find_capital_return_home_button(frame)
                if chx:
                    logger.info('Recovery: Capital screen detected — clicking Return Home')
                    self.input.click(chx, chy, pause = 0.3)
                    if self.stop_event.wait(0.5):
                        return None
                    continue
            (sx, sy) = self.vision.find_template(frame, 'surrender.png')
            if sx:
                logger.info('Recovery: live battle — surrendering to get home')
                self.input.click(sx, sy, pause = 0.3)
                if self.stop_event.wait(0.5):
                    return None
                continue
            (rx, ry) = self.vision.find_template(frame, 'returnhome.png')
            if rx:
                logger.info('Recovery: clicking Return Home')
                self.input.click(rx, ry, pause = 0.3)
                if self.stop_event.wait(0.5):
                    return None
                continue
            if get_template_path('reload.png').exists():
                (lx, ly) = self.vision.find_template(frame, 'reload.png')
                if lx:
                    now = time.monotonic()
                    first = getattr(self, '_reload_first_seen', None)
                    if first is None:
                        self._reload_first_seen = now
                        logger.warning('Recovery: connection-lost dialog detected — waiting %ds before reloading (another device may be using the account)', _RELOAD_GRACE_SECONDS)
                    elif now - first >= _RELOAD_GRACE_SECONDS:
                        logger.warning('Recovery: connection-lost dialog persisted — clicking RELOAD')
                        self.input.click(lx, ly, pause = 1.0)
                        self._reload_first_seen = None
                        if self.stop_event.wait(10):
                            return None
                    if self.stop_event.wait(2):
                        return None
                    continue
            if (
                getattr(self, '_reload_first_seen', None) is None
                and (time.monotonic() - recovery_start) >= 10.0
            ):
                cb = getattr(self, '_status_callback', None)
                if self._get_stuck_brain().recover(max_steps = 6, status_callback = cb):
                    self._reload_first_seen = None
                    return None
            if not self.stop_event.wait(0.4):
                continue
        if getattr(self, '_reload_first_seen', None) is None:
            cb = getattr(self, '_status_callback', None)
            if self._get_stuck_brain().recover(max_steps = 6, status_callback = cb):
                self._reload_first_seen = None
        return None

    def _find_capital_return_home_button(self, frame):
        """Locate Capital's distinct lower-left Return Home button from its text."""
        if frame is None or frame.size == 0:
            return (None, None)
        h, w = frame.shape[:2]
        region = (0, int(h * 0.72), max(1, int(w * 0.19)), max(1, int(h * 0.28)))
        words = self.vision.find_words_ocr(
            frame,
            region=region,
            min_confidence=20,
            preprocess=True,
            white_text=False,
            tesseract_config='--psm 11'
        )
        return_words = [word for word in words if 'return' in word.text.lower()]
        home_words = [word for word in words if 'home' in word.text.lower()]
        best = None
        best_distance = float('inf')
        max_line_gap = max(20, int(h * 0.11))
        max_word_gap = max(30, int(w * 0.12))
        for return_word in return_words:
            for home_word in home_words:
                dx = abs(return_word.center[0] - home_word.center[0])
                dy = abs(return_word.center[1] - home_word.center[1])
                if dx > max_word_gap or dy > max_line_gap:
                    continue
                distance = dx + dy
                if distance < best_distance:
                    best = (return_word, home_word)
                    best_distance = distance
        if best is None:
            return (None, None)
        first, second = best
        x = (first.center[0] + second.center[0]) // 2
        y = (first.center[1] + second.center[1]) // 2
        return (x, y)

    
    def _switch_account_and_load_home(self, username):
        '''Open Settings → Change user, OCR-click username, wait for home. Raises on failure.'''
        cb = getattr(self, '_status_callback', None)
        msg = f'''Multi-run: switching to {username!r}'''
        logger.info(msg)
        if cb:
            cb(msg)
        (stx, sty) = self._wait_for_image('settings.png')
        if not stx:
            raise RuntimeError('Multi-run: settings button not found')
        self.input.click(stx, sty, pause = 0.25)
        (cux, cuy) = self._wait_for_image('changeuser.png')
        if not cux:
            raise RuntimeError('Multi-run: change user button not found')
        self.input.click(cux, cuy, pause = 1)
        (ucx, ucy) = self._wait_for_player_name(username, timeout = 25, min_confidence = 70, tesseract_config = '--psm 11', match_alnum_only = True, fuzzy_min_ratio = 0.8, white_text = True)
        if not ucx:
            err = f'''Multi-run: could not find username "{username}" on screen (OCR)'''
            logger.error(err)
            if cb:
                cb(err)
            raise RuntimeError(err)
        self.input.click(ucx, ucy, pause = 0.2)
        if self.stop_event.wait(1):
            self._check_stop()
        (ax, ay) = self._wake_home_and_wait_for_attack(timeout = 30)
        if not ax:
            err = f'''Multi-run: Home Village not ready after loading {username!r} (builder.png|gbuilder.png / attack.png timeout after login / leaving Builder Base)'''
            logger.error(err)
            if cb:
                cb(err)
            raise RuntimeError(err)
        self._loot_prev_resources = None
        self._advisor = None
        self._auto_upgrade_last_scan = 0

    
    def _wake_home_and_wait_for_attack(self, timeout = 30):
        '''
After switching accounts: dismiss idle UI, then poll the **top half** for village type
(``mbuilder.png`` = Builder Base; ``builder.png`` or ``gbuilder.png`` = Home Village). If Builder Base,
leave via :meth:`_leave_builder_base_with_nboat`. When Home Village is detected, return
``attack.png`` coordinates from the **bottom half** (battle bar) once visible — same
template as :meth:`_find_match_and_attack` uses to start battles.
Each iteration dismisses ``okay.png`` / ``exit.png`` if present, then village / attack logic; else nudge.
'''
        frame = self.window.screenshot()
        self._update_config_size(frame)
        empty_pt = self.config.get_point('empty')
        self.input.click(pause = 0.2, *empty_pt)
        self.input.scroll(*self._scroll_point(), 20)
        delay = random.uniform(0.1, 0.3)
        if self.stop_event.wait(delay):
            return (None, None)
        start = time.time()
        next_capital_scan = 0.0
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if not frame is None:
                self._update_config_size(frame)
                if self._dismiss_okay_or_exit_on_frame(frame):
                    if self.stop_event.wait(0.25):
                        return (None, None)
                    continue
                now = time.monotonic()
                if now >= next_capital_scan:
                    next_capital_scan = now + 1.5
                    (chx, chy) = self._find_capital_return_home_button(frame)
                    if chx:
                        logger.info('Account load: Capital screen detected â€” clicking Return Home')
                        self.input.click(chx, chy, pause = 0.3)
                        if self.stop_event.wait(0.5):
                            return (None, None)
                        continue
                top_roi = None  # builder portrait moved to the bottom-right in the new UI — search the whole frame
                (mx, my) = self.vision.find_template(frame, 'mbuilder.png', region = top_roi)
                if mx:
                    logger.info('Account loaded in Builder Base (mbuilder.png); leaving to Home Village')
                    cb = getattr(self, '_status_callback', None)
                    if cb:
                        cb('Multi-run: Builder Base on login — leaving (nboat)')
                    self._leave_builder_base_with_nboat(settle_before_drag = False)
                    if self.stop_event.wait(1):
                        return (None, None)
                    continue
                if self._home_village_dark_elixir_visible(frame):
                    bot_roi = VisionService.bottom_half_region(frame)
                    (ax, ay) = self.vision.find_template(frame, 'attack.png', region = bot_roi)
                    if ax:
                        return (ax, ay)
            self._nudge_view_to_reveal_attack()
            if self.stop_event.wait(0.35):
                return (None, None)
        return (None, None)  # [recovered: decompiler put an unconditional return inside the loop, so only one poll ever ran]

    
    def _panel_docked(self, frame):
        '''True when the new-UI "Buildings & Heroes" panel is docked at the right edge.

The panel pushes the resource HUD off its home position at the window edge, so every HUD
read must pick its band from this. ``bbpanelclose.png`` (the X in the panel's top corner)
is the cheap tell; a missing template just means "closed".'''
        if frame is None or frame.size == 0 or not get_template_path('bbpanelclose.png').is_file():
            return False
        (px, _py) = self.vision.find_template(frame, 'bbpanelclose.png', threshold = 0.7)
        return bool(px)

    def _hud_band(self, frame):
        '''HUD numbers/icon band, adapted to whether the Build panel is docked.'''
        (h, w) = frame.shape[:2]
        self._update_config_size(frame)
        return VisionService.numbers_hud_roi_top_right(w, h, panel_open = self._panel_docked(frame))

    def _home_village_dark_elixir_visible(self, frame = None):
        '''True when the Home-Village-only dark elixir HUD icon is on screen.

The new UI dropped the builder portraits the old detection matched, but the HUD still tells
the two villages apart: only the Home Village has a dark elixir row (dark bar + black
droplet); the Builder Base HUD is gold + builder elixir + gems. This reads the *icon*, never
the amount or the bar fill, so an empty storage reads exactly like a full one.'''
        if frame is None:
            frame = self.window.screenshot()
        if frame is None or frame.size == 0:
            return False
        self._update_config_size(frame)
        hud = self._hud_band(frame)
        (dx, _dy) = self.vision.find_template(frame, 'hvdarkelixir.png', threshold = 0.8, region = hud)
        return bool(dx)

    
    def _hud_readable(self, frame):
        '''True when the top-right HUD shows readable gold / elixir / gem numbers.

This is the difference between "no dark elixir, so Builder Base" and "I cannot see the
HUD at all" — a covered or transitioning screen must never be read as Builder Base.'''
        groups = VisionService.extract_top_right_hud_numbers(frame, panel_open = self._panel_docked(frame))
        return bool(groups) and len(groups) >= 2

    
    def _village_signals(self, frame):
        '''Individual village markers for one frame: ``(dark_elixir, boat, builder_portrait, hud_readable)``.'''
        self._update_config_size(frame)
        dark = self._home_village_dark_elixir_visible(frame)
        (bx, _by) = self.vision.find_template(frame, 'boat.png', threshold = 0.8)
        (hx, _hy) = self._find_home_village_builder(frame, None)
        hud = self._hud_readable(frame)
        return (bool(dark), bool(bx), bool(hx), bool(hud))

    
    def _detect_village_type(self, frame = None):
        '''Return ``"home"``, ``"builder"``, or ``None`` when the screen is not readable.

Dark elixir in the top-right HUD is the Home Village marker — it exists nowhere else — and
the docked boat is a second one. Builder Base now needs *positive* evidence: the HUD has to
be readable before a missing dark elixir icon is trusted. Falling back to "builder" on a
missing icon alone was the bug that made the bot farm the Home Village as if it were the
Builder Base (a popup, the Build panel or a fade hides the HUD), so it never took the boat.'''
        if frame is None:
            frame = self.window.screenshot()
        if frame is None or frame.size == 0:
            return None
        (dark, boat, builder_portrait, hud) = self._village_signals(frame)
        if dark:
            return 'home'
        if boat:
            return 'home'
        if builder_portrait:
            return 'home'
        if not hud:
            # Nothing proves Home Village *and* nothing proves Builder Base. Say which marker
            # was missing instead of guessing a village — a wrong guess farms the wrong base.
            logger.info('Village detect: no dark elixir, no boat, HUD unreadable — undecided for this frame')
            return None
        return 'builder'

    
    def _go_to_builder_base_with_boat(self):
        '''Home Village → Builder Base via ``boat.png``, confirming the trip actually landed.

The boat opens a travel confirmation, which is cleared here. Arrival is then confirmed by
the Home Village markers disappearing (no dark elixir row, no docked boat) — the builder
portrait this used to wait for (``mbuilder.png``) is not drawn by the new UI any more, so
that check burned its whole timeout on every single trip.'''
        self._check_stop()
        (bx, by) = self._wait_for_image('boat.png', timeout = 15, error = False)
        if not bx:
            logger.warning('boat.png not found — cannot switch to Builder Base')
            return False
        self.input.click(bx, by, pause = 0.25)
        start = time.time()
        while time.time() - start < 8:
            if self.stop_event.wait(0.5):
                return False
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            if self._detect_village_type(frame) == 'builder':
                logger.info('Builder Base reached')
                return True
            if self._dismiss_okay_or_exit_on_frame(frame):
                logger.info('Boat: dismissed the travel confirmation')
        start = time.time()
        while time.time() - start < 20:
            if self.stop_event.wait(0.5):
                return False
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            if self._detect_village_type(frame) == 'builder':
                logger.info('Builder Base reached')
                return True
        logger.warning('Still in the Home Village 20s after taking the boat — the trip may not have completed')
        return False

    
    def _ensure_correct_village(self, builder_base):
        '''Before farming: switch villages if the wrong builder portrait is showing.'''
        self._check_stop()
        frame = self.window.screenshot()
        if frame is not None:
            self._update_config_size(frame)
            if self._dismiss_okay_or_exit_on_frame(frame):
                self._home_screen_recovery()
                frame = self.window.screenshot()
                if frame is not None:
                    self._update_config_size(frame)
            (chx, chy) = self._find_capital_return_home_button(frame)
            if chx:
                logger.info('Startup: Capital screen detected â€” returning to Home Village')
                self.input.click(chx, chy, pause = 0.3)
                self._home_screen_recovery()
        self.input.click(pause = 0.15, *self.config.get_point('empty'))
        if self.stop_event.wait(0.2):
            return None
        village = self._detect_village_type()
        for attempt in range(3):
            if village is not None:
                break
            # Unknown usually means a popup or a transition frame is covering the HUD —
            # clear it and look again rather than guessing a village. The first retry is a
            # plain settle (a warp/fade needs ~1s); later ones clear the screen first.
            logger.info('Startup: cannot read which village we are in yet — recovering the screen and retrying (%d/3)', attempt + 1)
            if attempt:
                self._home_screen_recovery()
                self.input.click(pause = 0.15, *self.config.get_point('empty'))
            if self.stop_event.wait(0.6):
                return None
            village = self._detect_village_type()
        if village is None:
            msg = 'Could not tell which village the game is in (a popup or transition is covering the HUD) — clear the screen and start again'
            logger.error(msg)
            raise RuntimeError(msg)
        if builder_base:
            if village == 'builder':
                return None
            logger.info('Startup: in Home Village but Builder Base was selected — taking boat')
            if not self._go_to_builder_base_with_boat():
                msg = 'Could not reach the Builder Base — the boat trip did not complete'
                logger.error(msg)
                raise RuntimeError(msg)
            return None
        if village == 'home':
            return None
        logger.info('Startup: in Builder Base but Home Village was selected — leaving (nboat)')
        self._leave_builder_base_with_nboat()

    
    def _leave_builder_base_with_nboat(self, settle_before_drag = True):
        '''
Pan down-left from screen center (~500px), then click ``nboat.png`` to return to Home Village.
Does not check ``mbuilder.png`` first — call only when a BB→HV trip is intended.

``settle_before_drag``: small delay after prior UI (e.g. collect clicks) before capturing
dimensions and dragging.
'''
        self._check_stop()
        if settle_before_drag and self.stop_event.wait(0.75):
            self._check_stop()
        logger.info('Leaving Builder Base (drag + nboat)')
        cb = getattr(self, '_status_callback', None)
        if cb:
            cb('Multi-run: leaving Builder Base (nboat)')
        self._bb_pan_down_left_from_center()
        (nx, ny) = self._wait_for_image('nboat.png', timeout = 12, error = False)
        if nx:
            self.input.click(nx, ny, pause = 0.25)
            return None
        logger.warning('nboat.png not found after Builder Base drag — may still be in Builder Base')

    
    def _multi_run_collect_home_village_resources(self):
        '''Multi-run: tap Home Village collect bubbles if visible, before taking the boat to Builder Base.'''
        cb = getattr(self, '_status_callback', None)
        logger.info('Multi-run: Home Village collect (hgold, helixir, hdelixir)')
        if cb:
            cb('Multi-run: Home Village collect')
        for tpl in ('hgold.png', 'helixir.png', 'hdelixir.png'):
            self._check_stop()
            (rx, ry) = self._find_template_once(tpl, threshold = 0.7)
            if not rx:
                continue
            self.input.click(rx, ry, pause = 0.15)

    
    def _multi_run_builder_base_after_session(self):
        """
Multi-run only: after an account's farming session, collect Home Village resources if icons
appear, open the secondary base via boat, collect builder resources if icons appear,
optionally run the clock boost chain, then leave Builder Base.
"""
        self._multi_run_collect_home_village_resources()
        cb = getattr(self, '_status_callback', None)
        msg = 'Multi-run: Builder Base (boat → collect)'
        logger.info(msg)
        if cb:
            cb(msg)
        (bx, by) = self._wait_for_image('boat.png', timeout = 15, error = False)
        if not bx:
            logger.warning('Multi-run: boat.png not found — skipping Builder Base step')
            return None
        self.input.click(bx, by, pause = 0.2)
        if self.stop_event.wait(1):
            self._check_stop()
        for tpl in ('bgold.png', 'belixir.png', 'bgem.png'):
            self._check_stop()
            (rx, ry) = self._find_template_once(tpl, threshold = 0.7)
            if not rx:
                continue
            self.input.click(rx, ry, pause = 0.15)
        self._check_stop()
        (cx, cy) = self._wait_for_image('bclock.png', timeout = 2, error = False)
        if cx:
            self.input.click(cx, cy, pause = 0.2)
            if self.stop_event.wait(1):
                self._check_stop()
            (cbx, cby) = self._wait_for_image('clockboost.png', timeout = 10, error = False)
            if cbx:
                self.input.click(cbx, cby, pause = 0.2)
            if self.stop_event.wait(1):
                self._check_stop()
            (bux, buy) = self._wait_for_image('boost.png', timeout = 10, error = False)
            if bux:
                self.input.click(bux, buy, pause = 0.15)
        self._leave_builder_base_with_nboat(settle_before_drag = True)

    
    def _frame_shows_supercell_login_prompt(self, frame):
        """True if OCR sees the Supercell ID login line (list scroll won't help)."""
        if frame is None or frame.size == 0:
            return False
        words = self.vision.find_words_ocr(frame, query = None, min_confidence = 20, preprocess = True, tesseract_config = '--psm 11', white_text = True)
        blob = ' '.join([ w.text for w in words ]).lower()
        if 'supercell id' in blob:
            return True
        if 'log in' in blob and 'supercell' in blob:
            return True
        return False

    
    def _scroll_player_list_with_drag(self, frame):
        '''Drag ~200px upward from lower-right (client coords) to scroll the change-user list.'''
        if frame is None or frame.size == 0:
            return None
        (h, w) = frame.shape[:2]
        x1 = int(w * 0.86) + random.randint(-15, 15)
        x1 = max(int(w * 0.72), min(w - 8, x1))
        y1 = int(h * 0.86) + random.randint(-12, 12)
        y1 = max(int(h * 0.55), min(h - 12, y1))
        y2 = max(int(h * 0.12), y1 - 200)
        x2 = x1
        self.input.mouse_down(x1, y1)
        self.input.human_move(x1, y1, x2, y2, duration = random.uniform(0.28, 0.42))
        self.input.mouse_up(x2, y2)

    
    def _wait_for_player_name(self, text, timeout = 25, error = True, region = None, **ocr_kwargs):
        '''
Like :meth:`_wait_for_text`, but after each failed OCR pass drags upward in the lower-right
to scroll the account list before trying again.

OCR is limited to the right half of the window unless ``region`` is passed explicitly.
'''
        start = time.time()
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return (None, None)
                continue
            self._update_config_size(frame)
            roi = region if not region is None else VisionService.right_half_region(frame)
            (x, y) = self.vision.find_word_on_screen(frame, text, region = roi, **ocr_kwargs)
            if x:
                return (x, y)
            if self._frame_shows_supercell_login_prompt(frame):
                msg = f'''Multi-run: "Log in to Supercell ID" is showing and {text!r} was not found — log in or dismiss that screen, then retry.'''
                logger.warning(msg)
                cb = getattr(self, '_status_callback', None)
                if cb:
                    cb(msg)
                raise RuntimeError(msg)
            self._scroll_player_list_with_drag(frame)
            if self.stop_event.wait(0.45):
                return (None, None)
            if error:
                logger.warning(f'''Timeout waiting for player name OCR match: {text!r}''')
        return (None, None)

    
    def _wait_for_text(self, text, timeout = 10, error = True, region = None, **ocr_kwargs):
        '''Poll screenshots until OCR finds ``text`` (substring match). Returns click center.'''
        start = time.time()
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    return (None, None)
                continue
            self._update_config_size(frame)
            (x, y) = self.vision.find_word_on_screen(frame, text, region = region, **ocr_kwargs)
            if x:
                return (x, y)
            if self.stop_event.wait(0.5):
                return (None, None)
        if error:
            logger.warning(f'''Timeout waiting for OCR text containing {text!r}''')
        return (None, None)

    
    def _dismiss_open_popup(self):
        '''Best-effort close of whatever popup is on screen (okay/exit) so the flow underneath is usable again.'''
        frame = self.window.screenshot()
        if frame is None:
            return False
        self._update_config_size(frame)
        return self._dismiss_okay_or_exit_on_frame(frame)


    def _ensure_valkyrie_army_from_recipes(self):
        '''If Valkyrie army template is missing, load it from Saved Recipes. Returns False on failure.'''
        (vx, vy) = self._wait_for_image('valkarmy.png', timeout = 3, error = False)
        if vx:
            return True
        (sx, sy) = self._wait_for_image('savedrecipes.png')
        if not sx:
            logger.warning('Saved Recipes button not found while ensuring Valkyrie army')
            return False
        self.input.click(sx, sy, pause = 0.2)
        (rx, ry) = self._wait_for_image('valkrecipe.png')
        if not rx:
            logger.warning('Valkyrie recipe template not found')
            self._dismiss_open_popup()  # close the recipes popup we opened
            return False
        (ux, uy) = self._wait_for_image('use.png', y_anchor = ry, y_slop = 200)
        if not ux:
            logger.warning('Use button not found near Valkyrie recipe row')
            self._dismiss_open_popup()  # close the recipes popup we opened
            return False
        self.input.click(ux, uy, pause = 0.2)
        if self.stop_event.wait(0.35):
            return False
        (vx2, _) = self._wait_for_image('valkarmy.png', timeout = 5, error = False)
        if not vx2:
            logger.warning('valkarmy.png still not visible after applying saved recipe')
            return False
        return True

    
    def _search_region_for_template(self, frame, template, region = None, y_anchor = None, y_slop = 200):
        if not region is None:
            return region
        if not y_anchor is None:
            (h, w) = frame.shape[:2]
            y0 = max(0, y_anchor - y_slop)
            y1 = min(h, y_anchor + y_slop)
            return (0, y0, w, y1 - y0)
        if template in TOP_HALF_BOT_TEMPLATES:
            return VisionService.top_half_region(frame)
        if template in BOTTOM_HALF_BOT_TEMPLATES:
            return VisionService.bottom_half_region(frame)

    
    def _find_template_once(self, template, region = None, y_anchor = None, y_slop = 200, threshold = 0.8):
        '''One screenshot; match template or return (None, None). No polling.'''
        self._check_stop()
        ActionLogger.get().emit_looking(template)
        frame = self.window.screenshot()
        if frame is None:
            return (None, None)
        self._update_config_size(frame)
        search_region = self._search_region_for_template(frame, template, region, y_anchor, y_slop)
        (x, y) = self.vision.find_template(frame, template, threshold = threshold, region = search_region)
        if x:
            ActionLogger.get().emit_found(template, x, y)
        return (x, y)

    
    def _wait_for_any_image(self, templates, timeout = 10, error = True, threshold = 0.8, region = None, region_from_frame = None):
        '''First ordered template match wins (checked left-to-right each frame).'''
        start = time.time()
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            if self._battle_rewards.handle(frame):
                continue
            search_region = region
            if search_region is None and region_from_frame is not None:  # [recovered: both conditions were inverted]
                search_region = region_from_frame(frame)
            for template in templates:
                tpl_region = search_region
                if tpl_region is None:
                    tpl_region = self._search_region_for_template(frame, template, None, None, 200)
                ActionLogger.get().emit_looking(template)
                (x, y) = self.vision.find_template(frame, template, threshold = threshold, region = tpl_region)
                if x:  # [recovered: was an unconditional `return`, so only the first template was ever checked]
                    ActionLogger.get().emit_found(template, x, y)
                    return (x, y)
            if self.stop_event.wait(0.5):
                return (None, None)
            if time.time() - start < timeout:
                continue
        if error:
            logger.warning(f'''Timeout waiting for any of {templates}''')
        return (None, None)

    
    def _wait_for_image(self, template, timeout = 10, error = True, region = None, y_anchor = None, y_slop = 200, threshold = 0.8):
        start = time.time()
        while time.time() - start < timeout:
            self._check_stop()
            frame = self.window.screenshot()
            if frame is None:
                continue
            self._update_config_size(frame)
            if self._battle_rewards.handle(frame):
                continue
            search_region = self._search_region_for_template(frame, template, region, y_anchor, y_slop)
            ActionLogger.get().emit_looking(template)
            (x, y) = self.vision.find_template(frame, template, threshold = threshold, region = search_region)
            if x:
                ActionLogger.get().emit_found(template, x, y)
                return (x, y)
            if self.stop_event.wait(0.5):
                return (None, None)
        if error:
            logger.warning(f'''Timeout waiting for {template}''')
        return (None, None)


