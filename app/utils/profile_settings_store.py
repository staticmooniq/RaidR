'''Profile preferences (JSON) under LOCALAPPDATA\\RaidR, next to player_list.json.'''
from __future__ import annotations
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from app.utils.common import atomic_write_text, ensure_dir, get_user_app_data_dir

EARTHQUAKE_METHOD_CURVE = 'Curve Placement'
EARTHQUAKE_METHOD_RANDOM = 'Random Placement'
EARTHQUAKE_METHOD_OPTIONS = (EARTHQUAKE_METHOD_CURVE, EARTHQUAKE_METHOD_RANDOM)
SETTINGS_FILENAME = 'settings.json'
WALL_UPGRADE_THRESHOLD_M_DEFAULT = 3
WALL_UPGRADE_THRESHOLD_M_MAX = 20
RESERVE_BUILDERS_DEFAULT = 1
RESERVE_BUILDERS_MAX = 5
UPGRADE_ORDER_PRICIEST = 'priciest'
UPGRADE_ORDER_CHEAPEST = 'cheapest'
UPGRADE_ORDER_OPTIONS = (UPGRADE_ORDER_PRICIEST, UPGRADE_ORDER_CHEAPEST)

LOOT_MATCH_ANY = 'any'
LOOT_MATCH_ALL = 'all'
LOOT_MATCH_OPTIONS = (LOOT_MATCH_ANY, LOOT_MATCH_ALL)

MIN_GOLD_K_DEFAULT = 0
MIN_GOLD_K_MAX = 2500
MIN_ELIXIR_K_DEFAULT = 0
MIN_ELIXIR_K_MAX = 2500
MIN_DARK_ELIXIR_DEFAULT = 0
MIN_DARK_ELIXIR_MAX = 25000
MAX_NEXT_SKIPS_DEFAULT = 50
MAX_NEXT_SKIPS_MAX = 200

BATTLE_END_DELAY_DEFAULT = 20
BATTLE_END_DELAY_MAX = 180

TRACKER_STYLE_DOT = 'dot'
TRACKER_STYLE_CIRCLE = 'circle'
TRACKER_STYLE_BOTH = 'both'
TRACKER_STYLE_OPTIONS = (TRACKER_STYLE_DOT, TRACKER_STYLE_CIRCLE, TRACKER_STYLE_BOTH)
TRACKER_COLOR_DEFAULT = '#EF4444'
TRACKER_COLOR_PRESETS = (
    ('Red', '#EF4444'),
    ('Cyan', '#38BDF8'),
    ('Emerald', '#22C55E'),
    ('Amber', '#F59E0B'),
    ('Violet', '#A855F7'),
)
_HEX_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')

@dataclass
class ProfileSettings:
    earthquake_method: str = EARTHQUAKE_METHOD_CURVE
    wall_upgrade_threshold_m: int = WALL_UPGRADE_THRESHOLD_M_DEFAULT
    reserve_builders: int = RESERVE_BUILDERS_DEFAULT
    upgrade_order: str = UPGRADE_ORDER_PRICIEST
    min_gold_k: int = MIN_GOLD_K_DEFAULT
    min_elixir_k: int = MIN_ELIXIR_K_DEFAULT
    min_dark_elixir: int = MIN_DARK_ELIXIR_DEFAULT
    max_next_skips: int = MAX_NEXT_SKIPS_DEFAULT
    battle_end_delay_s: int = BATTLE_END_DELAY_DEFAULT
    loot_match_condition: str = LOOT_MATCH_ANY
    filter_dark_elixir: bool = False
    show_live_trackers: bool = False
    tracker_style: str = TRACKER_STYLE_BOTH
    tracker_color: str = TRACKER_COLOR_DEFAULT
    minimize_on_run: bool = False
    trace_next_attack: bool = False
    auto_pick_event_reward: bool = True


def get_settings_path():
    dest = get_user_app_data_dir() / SETTINGS_FILENAME
    ensure_dir(dest.parent)
    return dest


def _normalize_earthquake_method(raw):
    if raw == EARTHQUAKE_METHOD_RANDOM or raw == EARTHQUAKE_METHOD_CURVE:
        return str(raw)
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s == 'random placement':
            return EARTHQUAKE_METHOD_RANDOM
        if s == 'curve placement':
            return EARTHQUAKE_METHOD_CURVE
    return EARTHQUAKE_METHOD_CURVE


def _normalize_wall_threshold_m(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return WALL_UPGRADE_THRESHOLD_M_DEFAULT
    return max(0, min(WALL_UPGRADE_THRESHOLD_M_MAX, value))


def _normalize_upgrade_order(raw):
    if isinstance(raw, str) and raw.strip().lower() in UPGRADE_ORDER_OPTIONS:
        return raw.strip().lower()
    return UPGRADE_ORDER_PRICIEST


def _normalize_reserve_builders(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return RESERVE_BUILDERS_DEFAULT
    return max(0, min(RESERVE_BUILDERS_MAX, value))


def _normalize_min_gold_k(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return MIN_GOLD_K_DEFAULT
    return max(0, min(MIN_GOLD_K_MAX, value))


def _normalize_min_elixir_k(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return MIN_ELIXIR_K_DEFAULT
    return max(0, min(MIN_ELIXIR_K_MAX, value))


def _normalize_min_dark_elixir(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return MIN_DARK_ELIXIR_DEFAULT
    return max(0, min(MIN_DARK_ELIXIR_MAX, value))


def _normalize_max_next_skips(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return MAX_NEXT_SKIPS_DEFAULT
    return max(1, min(MAX_NEXT_SKIPS_MAX, value))


def _normalize_battle_end_delay_s(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return BATTLE_END_DELAY_DEFAULT
    return max(0, min(BATTLE_END_DELAY_MAX, value))


def _normalize_loot_match_condition(raw):
    if isinstance(raw, str) and raw.strip().lower() in LOOT_MATCH_OPTIONS:
        return raw.strip().lower()
    return LOOT_MATCH_ANY


def _normalize_tracker_style(raw):
    if isinstance(raw, str) and raw.strip().lower() in TRACKER_STYLE_OPTIONS:
        return raw.strip().lower()
    return TRACKER_STYLE_BOTH


def _normalize_tracker_color(raw):
    if isinstance(raw, str):
        s = raw.strip()
        if _HEX_COLOR_RE.match(s):
            return s.upper()
    return TRACKER_COLOR_DEFAULT


def load_profile_settings():
    path = get_settings_path()
    if not path.is_file():
        return ProfileSettings()

    try:
        raw = json.loads(path.read_text(encoding = 'utf-8'))
        if not isinstance(raw, dict):
            return ProfileSettings()
        min_de = _normalize_min_dark_elixir(raw.get('min_dark_elixir', MIN_DARK_ELIXIR_DEFAULT))
        has_de_flag = 'filter_dark_elixir' in raw
        return ProfileSettings(
            earthquake_method = _normalize_earthquake_method(raw.get('earthquake_method')),
            wall_upgrade_threshold_m = _normalize_wall_threshold_m(raw.get('wall_upgrade_threshold_m', WALL_UPGRADE_THRESHOLD_M_DEFAULT)),
            reserve_builders = _normalize_reserve_builders(raw.get('reserve_builders', RESERVE_BUILDERS_DEFAULT)),
            upgrade_order = _normalize_upgrade_order(raw.get('upgrade_order', UPGRADE_ORDER_PRICIEST)),
            min_gold_k = _normalize_min_gold_k(raw.get('min_gold_k', MIN_GOLD_K_DEFAULT)),
            min_elixir_k = _normalize_min_elixir_k(raw.get('min_elixir_k', MIN_ELIXIR_K_DEFAULT)),
            min_dark_elixir = min_de,
            max_next_skips = _normalize_max_next_skips(raw.get('max_next_skips', MAX_NEXT_SKIPS_DEFAULT)),
            battle_end_delay_s = _normalize_battle_end_delay_s(raw.get('battle_end_delay_s', BATTLE_END_DELAY_DEFAULT)),
            loot_match_condition = _normalize_loot_match_condition(raw.get('loot_match_condition', LOOT_MATCH_ANY)),
            filter_dark_elixir = bool(raw.get('filter_dark_elixir')) if has_de_flag else (min_de > 0),
            show_live_trackers = bool(raw.get('show_live_trackers', False)),
            tracker_style = _normalize_tracker_style(raw.get('tracker_style', TRACKER_STYLE_BOTH)),
            tracker_color = _normalize_tracker_color(raw.get('tracker_color', TRACKER_COLOR_DEFAULT)),
            minimize_on_run = bool(raw.get('minimize_on_run', False)),
            trace_next_attack = bool(raw.get('trace_next_attack', False)),
            auto_pick_event_reward = bool(raw.get('auto_pick_event_reward', True)))
    except (json.JSONDecodeError, OSError):
        return ProfileSettings()


def save_profile_settings(settings):
    path = get_settings_path()
    normalized = ProfileSettings(
        earthquake_method = _normalize_earthquake_method(settings.earthquake_method),
        wall_upgrade_threshold_m = _normalize_wall_threshold_m(getattr(settings, 'wall_upgrade_threshold_m', WALL_UPGRADE_THRESHOLD_M_DEFAULT)),
        reserve_builders = _normalize_reserve_builders(getattr(settings, 'reserve_builders', RESERVE_BUILDERS_DEFAULT)),
        upgrade_order = _normalize_upgrade_order(getattr(settings, 'upgrade_order', UPGRADE_ORDER_PRICIEST)),
        min_gold_k = _normalize_min_gold_k(getattr(settings, 'min_gold_k', MIN_GOLD_K_DEFAULT)),
        min_elixir_k = _normalize_min_elixir_k(getattr(settings, 'min_elixir_k', MIN_ELIXIR_K_DEFAULT)),
        min_dark_elixir = _normalize_min_dark_elixir(getattr(settings, 'min_dark_elixir', MIN_DARK_ELIXIR_DEFAULT)),
        max_next_skips = _normalize_max_next_skips(getattr(settings, 'max_next_skips', MAX_NEXT_SKIPS_DEFAULT)),
        battle_end_delay_s = _normalize_battle_end_delay_s(getattr(settings, 'battle_end_delay_s', BATTLE_END_DELAY_DEFAULT)),
        loot_match_condition = _normalize_loot_match_condition(getattr(settings, 'loot_match_condition', LOOT_MATCH_ANY)),
        filter_dark_elixir = bool(getattr(settings, 'filter_dark_elixir', False)),
        show_live_trackers = bool(getattr(settings, 'show_live_trackers', False)),
        tracker_style = _normalize_tracker_style(getattr(settings, 'tracker_style', TRACKER_STYLE_BOTH)),
        tracker_color = _normalize_tracker_color(getattr(settings, 'tracker_color', TRACKER_COLOR_DEFAULT)),
        minimize_on_run = bool(getattr(settings, 'minimize_on_run', False)),
        trace_next_attack = bool(getattr(settings, 'trace_next_attack', False)),
        auto_pick_event_reward = bool(getattr(settings, 'auto_pick_event_reward', True)))
    payload = asdict(normalized)
    atomic_write_text(path, json.dumps(payload, indent = 2), encoding = 'utf-8')
