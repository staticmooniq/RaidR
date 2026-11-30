'''Bot orchestration for the Qt UI.'''
from __future__ import annotations
import threading
from PySide6.QtCore import QObject, Signal
from app.core.bot import Bot
from app.utils.action_logger import ActionLogger
from app.utils.logger import setup_logger
from app.utils.profile_settings_store import load_profile_settings

logger = setup_logger('BotController')

class BotController(QObject):
    statusChanged = Signal(str, bool)
    botStarted = Signal()
    botFinished = Signal(object)
    runningChanged = Signal(bool)
    # Real-time action log stream: (formatted_line, is_detailed)
    logEmitted = Signal(str, bool)
    # Live village state from the bot thread: dict with any of
    # state/builders/lab/storages/note (missing keys = unchanged/unknown).
    stateChanged = Signal(dict)
    # Session loot totals: gold, elixir, dark elixir, elapsed seconds.
    lootChanged = Signal(int, int, int, float)
    # Cumulative loot offered across accepted bases in this session: gold, elixir, dark elixir.
    foundLootChanged = Signal(int, int, int)
    # Touch event callback for overlay (x, y)
    touchOccurred = Signal(int, int)
    # Real-time troop/hero tracker update (list of (x, y, vx, vy, kind), (frame_w, frame_h))
    trackersUpdated = Signal(list, tuple)
    # Emitted once a 1-raid attack trace finishes and auto-disarms itself.
    traceFinished = Signal()

    def __init__(self, bot_version):
        super().__init__()
        self._bot_version = bot_version
        self._bot = Bot()
        self._bot_thread = None
        self._is_running = False
        # Connect input & tracker callbacks to Qt signals so overlays update safely on the UI thread
        self._bot.input.on_touch = lambda x, y: self.touchOccurred.emit(x, y)
        self._bot._tracker_callback = lambda pts, sz: None
        # Connect real-time action logger to Qt logEmitted signal
        ActionLogger.get().add_listener(lambda line, det: self.logEmitted.emit(line, det))

    def is_running(self):
        return bool(getattr(self, '_is_running', False)) or (self._bot_thread is not None and self._bot_thread.is_alive())

    def set_show_live_trackers(self, enabled: bool):
        """Troop tracking feature removed."""
        self._bot._show_live_trackers = False

    def start(self, *, method, minutes, star_bonus, ranked_fill, upgrade_walls, multi_run_players, builder_base = False, loot_prioritise = 'both', auto_upgrade = 'off', secondary_troop_template = '', secondary_troop_count = 12, three_star_mode = True, two_star_mode = False, custom_strategy_data = None, bb_walls_check_every = 5, bb_return_home_failsafe = True, hv_walls_check_every = 5):
        '''`minutes <= 0` = unlimited ("run until maxed") - single Home Village runs only.'''
        if self.is_running():
            return None

        def worker():
            error_msg = None

            def on_status(msg):
                self.statusChanged.emit(msg, 'not found' in msg.lower())

            def on_state(payload):
                self.stateChanged.emit(dict(payload))

            def on_loot(gold, elixir, dark, elapsed):
                self.lootChanged.emit(int(gold), int(elixir), int(dark), float(elapsed))

            def on_found_loot(gold, elixir, dark):
                self.foundLootChanged.emit(int(gold), int(elixir), int(dark))

            try:
                profile = load_profile_settings()
                # Keep Home Village extras available; Builder Base run options are passed
                # to Bot.start so its session initialization cannot overwrite them.
                self._bot._three_star_mode = three_star_mode
                self._bot._show_live_trackers = bool(getattr(profile, 'show_live_trackers', False))
                self._bot._bb_troop_template = 'nightwitch.png' if method == 6 else 'babydragon.png'
                self._bot._bb_walls_check_every = bb_walls_check_every
                self._bot._bb_return_home_failsafe = bb_return_home_failsafe
                self._bot._hv_walls_check_every = hv_walls_check_every
                self._bot.start(
                    method,
                    minutes,
                    star_bonus = star_bonus,
                    status_callback = on_status,
                    loot_callback = on_loot,
                    found_loot_callback = on_found_loot,
                    state_callback = on_state,
                    multi_run_players = multi_run_players,
                    ranked_fill = ranked_fill,
                    upgrade_walls = upgrade_walls,
                    earthquake_method = profile.earthquake_method,
                    builder_base = builder_base,
                    loot_prioritise = loot_prioritise,
                    wall_upgrade_threshold = profile.wall_upgrade_threshold_m * 1000000,
                    auto_upgrade = auto_upgrade,
                    reserve_builders = profile.reserve_builders,
                    upgrade_order = profile.upgrade_order,
                    min_gold = profile.min_gold_k * 1000,
                    min_elixir = profile.min_elixir_k * 1000,
                    min_dark_elixir = (profile.min_dark_elixir if getattr(profile, 'filter_dark_elixir', False) else 0),
                    max_next_skips = profile.max_next_skips,
                    battle_end_delay = profile.battle_end_delay_s,
                    loot_match_condition = getattr(profile, 'loot_match_condition', 'any'),
                    secondary_troop_template = secondary_troop_template,
                    secondary_troop_count = secondary_troop_count,
                    two_star_mode = two_star_mode,
                    custom_strategy_data = custom_strategy_data,
                    trace_next_attack = bool(getattr(profile, 'trace_next_attack', False)),
                    trace_finished_callback = lambda: self.traceFinished.emit(),
                    bb_walls_check_every = bb_walls_check_every,
                    bb_return_home_failsafe = bb_return_home_failsafe,
                    hv_walls_check_every = hv_walls_check_every,
                )
            except InterruptedError:
                logger.info('Bot thread stopped by user')
            except Exception as exc:
                error_msg = str(exc)
                logger.exception('Bot thread failed')
            finally:
                self._is_running = False
            self.botFinished.emit(error_msg)

        self._is_running = True
        self._bot_thread = threading.Thread(target = worker, daemon = True, name = 'BotThread')
        self._bot_thread.start()
        self.runningChanged.emit(True)
        self.botStarted.emit()

    def stop(self):
        self._bot.stop()
        self.statusChanged.emit('Stopping...', False)

    def on_bot_finished(self):
        self._is_running = False
        self.runningChanged.emit(False)

    def launch_game(self) -> tuple[bool, str]:
        from app.services.game_launcher import launch_clash_of_clans
        success, msg = launch_clash_of_clans()
        self.statusChanged.emit(msg, not success)
        return success, msg
