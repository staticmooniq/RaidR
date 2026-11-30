"""Custom strategy data store, shareable codes, and community presets."""
from __future__ import annotations
import base64
import binascii
import copy
import json
import math
import random
import uuid
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import cv2
import numpy as np
from app.utils.common import atomic_write_text, get_resource_path, get_user_app_data_dir, ensure_dir
from app.utils.logger import setup_logger

logger = setup_logger('CustomStrategiesStore')

STRATEGY_SHARE_PREFIX = 'RAIDR1:'
_MAX_SHARE_CODE_CHARS = 512 * 1024
_MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024
_MAX_CUSTOM_ICON_DIM = 128

STRATEGY_DEPLOY_PRESETS = [
    ('Custom Deployment (User Drawn)', 'custom_deployment'),
    ('Diamond Perimeter (Edrag style)', 'diamond_perimeter'),
    ('Full Four-Edge Spam (Valkyrie style)', 'four_edge_spam'),
    ('Custom Deploy Zones (Fast 5-Point)', 'custom_zones'),
    ('Single Corner / Side Focus', 'corner_focus'),
]

SPELL_DEPLOY_PRESETS = [
    ('Lead Troops Inward (Walk-In Path)', 'lead_inward'),
    ('Base Core Spread (Deep Center)', 'core_curve'),
    ('Inner Flank Line (Ahead of Flank)', 'inner_flank_wave'),
    ('Town Hall / Dead Center (Bullseye)', 'deep_core'),
    ('Diamond Ring Spread (Multi-Angle)', 'diamond_perimeter'),
    ('Custom Deployment (User Drawn)', 'custom_deployment'),
]

_VALID_DEPLOY_STYLES = {style_id for _, style_id in STRATEGY_DEPLOY_PRESETS}
_VALID_SPELL_STYLES = {style_id for _, style_id in SPELL_DEPLOY_PRESETS}
_VALID_ABILITY_MODES = {'random', 'custom', 'never'}
_VALID_DELAY_MODES = {'random', 'custom'}
_VALID_ORDER_MODES = {'randomized', 'sequential', 'reverse'}

def sample_line_points(
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    count: int = 8,
    min_spacing: float = 40.0,
    existing_points: Optional[List[Tuple[float, float]]] = None,
    max_attempts_per_point: int = 15
) -> List[Tuple[float, float]]:
    """
    Samples points along segment p1->p2.
    Strictly enforces:
    1. Points are distributed along the segment.
    2. No two sampled points are closer than min_spacing.
    3. No sampled point is closer than min_spacing to any point in existing_points.
    """
    x1, y1 = p1
    x2, y2 = p2
    dx = x2 - x1
    dy = y2 - y1
    line_len = math.hypot(dx, dy)
    if line_len < 10:
        return []

    # Maximum points that can physically fit along line_len with min_spacing
    max_possible = max(1, int(line_len / max(10.0, min_spacing)) + 1)
    target_k = max(2, min(int(count), max_possible))

    sampled: List[Tuple[float, float]] = []
    all_reference = list(existing_points or [])
    step_frac = 1.0 / (target_k - 1) if target_k > 1 else 0.0

    for i in range(target_k):
        base_t = i / float(target_k - 1) if target_k > 1 else 0.5
        for attempt in range(max_attempts_per_point):
            if attempt == 0:
                max_jitter = 0.20 * step_frac
                jitter = random.uniform(-max_jitter, max_jitter)
                t = max(0.0, min(1.0, base_t + jitter))
            else:
                max_jitter = (0.20 + 0.15 * attempt) * step_frac
                jitter = random.uniform(-max_jitter, max_jitter)
                t = max(0.0, min(1.0, base_t + jitter))

            px = int(round(x1 + t * dx))
            py = int(round(y1 + t * dy))

            too_close = False
            for ex_x, ex_y in all_reference + sampled:
                if math.hypot(px - ex_x, py - ex_y) < min_spacing:
                    too_close = True
                    break

            if not too_close:
                sampled.append((px, py))
                break

    return sampled


def get_default_hero_abilities() -> Dict[str, Dict[str, Any]]:
    return {
        'king': {'mode': 'random', 'seconds': 10},
        'queen': {'mode': 'random', 'seconds': 10},
        'warden': {'mode': 'random', 'seconds': 10},
        'RC': {'mode': 'random', 'seconds': 10},
        'prince': {'mode': 'random', 'seconds': 10},
    }

DEFAULT_STRATEGIES = [
    {
        'id': 'valkyries',
        'name': 'Valkyries',
        'builtin': True,
        'builtin_id': 3,
        'description': 'Four-edge drag deploy surrounding base with Valkyries.',
        'troops': [
            {
                'name': 'Valkyrie',
                'template': 'valkyrie.png',
                'is_custom_image': False,
                'deploy_style': 'four_edge_spam',
                'count': 0, # 0 means spam entire bar
                'delay': 0.15,
            }
        ],
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': get_default_hero_abilities(),
    },
    {
        'id': 'sneaky_goblins',
        'name': 'Sneaky Goblins',
        'builtin': True,
        'builtin_id': 1,
        'description': 'Long drag deploy for Sneaky Goblins farming resource collectors.',
        'troops': [
            {
                'name': 'Sneaky Goblin',
                'template': 'sneaky.png',
                'is_custom_image': False,
                'deploy_style': 'four_edge_spam',
                'count': 0,
                'delay': 0.15,
            }
        ],
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': get_default_hero_abilities(),
    },
    {
        'id': 'super_minions',
        'name': 'Super Minions',
        'builtin': True,
        'builtin_id': 2,
        'description': 'Rapid four-edge deployment of Super Minions.',
        'troops': [
            {
                'name': 'Super Minion',
                'template': 'superminion.png',
                'is_custom_image': False,
                'deploy_style': 'four_edge_spam',
                'count': 0,
                'delay': 0.15,
            }
        ],
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': get_default_hero_abilities(),
    },
    {
        'id': 'edrags',
        'name': 'Edrags',
        'builtin': True,
        'builtin_id': 4,
        'description': 'Even perimeter spacing along top edges for Electro Dragons.',
        'troops': [
            {
                'name': 'Electro Dragon',
                'template': 'edrag.png',
                'is_custom_image': False,
                'deploy_style': 'diamond_perimeter',
                'count': 12,
                'delay': 0.2,
            }
        ],
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': get_default_hero_abilities(),
    },
]

def _store_path() -> Path:
    return get_user_app_data_dir() / 'custom_strategies.json'

def get_custom_troops_dir() -> Path:
    d = get_user_app_data_dir() / 'custom_troops'
    ensure_dir(d)
    return d

def load_strategies() -> List[Dict[str, Any]]:
    path = _store_path()
    if not path.is_file():
        save_strategies(DEFAULT_STRATEGIES)
        return list(DEFAULT_STRATEGIES)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, list) and data:
            # Ensure built-ins exist
            existing_ids = {s.get('id') for s in data}
            for b in DEFAULT_STRATEGIES:
                if b['id'] not in existing_ids:
                    data.insert(0, b)
            # Ensure hero abilities exist on all strategies
            for s in data:
                if 'hero_abilities' not in s or not isinstance(s['hero_abilities'], dict):
                    s['hero_abilities'] = get_default_hero_abilities()
            return data
    except Exception as e:
        logger.warning('Failed to load custom strategies from %s: %s', path, e)
    return list(DEFAULT_STRATEGIES)

def save_strategies(strategies: List[Dict[str, Any]]) -> None:
    try:
        path = _store_path()
        atomic_write_text(path, json.dumps(strategies, indent=2), encoding='utf-8')
    except Exception as e:
        logger.error('Failed to save custom strategies to %s: %s', path, e)

def get_strategy_by_id(strategy_id: str) -> Optional[Dict[str, Any]]:
    for s in load_strategies():
        if s.get('id') == strategy_id:
            return s
    return None


COMMUNITY_PRESET_STRATEGIES: List[Dict[str, Any]] = [
    {
        'name': 'Edrag + BabyD Funnel',
        'description': 'Corner Baby Dragons clear outside trash before Electro Dragons spread across the diamond perimeter.',
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': get_default_hero_abilities(),
        'troops': [
            {
                'name': 'Baby Dragon (Funnel)',
                'template': 'babydragon.png',
                'is_custom_image': False,
                'deploy_style': 'corner_focus',
                'count': 2,
                'delay': 0.25,
            },
            {
                'name': 'Electro Dragon',
                'template': 'edrag.png',
                'is_custom_image': False,
                'deploy_style': 'diamond_perimeter',
                'count': 10,
                'delay': 0.20,
            },
        ],
        'custom_deployments': [],
    },
    {
        'name': 'Valkyrie + Log Launcher Smash',
        'description': 'Heavy 4-edge Valkyrie swarm backed by a Log Launcher funnel and full hero support.',
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': get_default_hero_abilities(),
        'troops': [
            {
                'name': 'Log Launcher',
                'template': 'loglauncher.png',
                'is_custom_image': False,
                'deploy_style': 'corner_focus',
                'count': 1,
                'delay': 0.25,
            },
            {
                'name': 'Valkyrie',
                'template': 'valkyrie.png',
                'is_custom_image': False,
                'deploy_style': 'four_edge_spam',
                'count': 0,
                'delay': 0.14,
            },
        ],
        'custom_deployments': [],
    },
    {
        'name': 'Super Minion + Sneaky Blitz',
        'description': 'Super Minions tank exterior defenses while Sneaky Goblins sweep outer collectors cleanly.',
        'deploy_heroes': True,
        'deploy_spells': True,
        'hero_abilities': {
            hero: {'mode': 'custom', 'seconds': 12}
            for hero in ('king', 'queen', 'warden', 'RC', 'prince')
        },
        'troops': [
            {
                'name': 'Super Minion',
                'template': 'superminion.png',
                'is_custom_image': False,
                'deploy_style': 'diamond_perimeter',
                'count': 14,
                'delay': 0.15,
            },
            {
                'name': 'Sneaky Goblin',
                'template': 'sneaky.png',
                'is_custom_image': False,
                'deploy_style': 'four_edge_spam',
                'count': 0,
                'delay': 0.14,
            },
        ],
        'custom_deployments': [],
    },
    {
        'name': 'Hero-Free Sneaky Collector Snipe',
        'description': 'Zero-downtime Sneaky Goblin perimeter sweep while all your Heroes upgrade in parallel.',
        'deploy_heroes': False,
        'deploy_spells': True,
        'hero_abilities': {
            hero: {'mode': 'never', 'seconds': 15}
            for hero in ('king', 'queen', 'warden', 'RC', 'prince')
        },
        'troops': [
            {
                'name': 'Sneaky Goblin',
                'template': 'sneaky.png',
                'is_custom_image': False,
                'deploy_style': 'four_edge_spam',
                'count': 0,
                'delay': 0.15,
            },
        ],
        'custom_deployments': [],
    },
]


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _clamp_float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        val = float(value)
        if not math.isfinite(val):
            return default
        return max(lo, min(hi, val))
    except (TypeError, ValueError):
        return default


def _encode_custom_icon(path_str: str) -> Optional[str]:
    if not path_str:
        return None
    try:
        p = Path(path_str)
        if not p.is_file():
            return None
        img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
        if img is None or img.size == 0:
            return None
        h, w = img.shape[:2]
        max_dim = max(h, w)
        if max_dim > _MAX_CUSTOM_ICON_DIM:
            scale = _MAX_CUSTOM_ICON_DIM / float(max_dim)
            new_w = max(1, int(round(w * scale)))
            new_h = max(1, int(round(h * scale)))
            img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode('.png', img)
        if not ok:
            return None
        return base64.b64encode(buf.tobytes()).decode('ascii')
    except Exception as exc:
        logger.debug('Could not embed custom icon %s: %s', path_str, exc)
        return None


def _decode_and_validate_icon(b64_data: str) -> Optional[bytes]:
    if not isinstance(b64_data, str) or not b64_data.strip():
        return None
    if len(b64_data) > 256 * 1024:
        return None
    try:
        raw = base64.b64decode(b64_data.strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) > 192 * 1024:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8)
    decoded = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if decoded is None or decoded.size == 0:
        return None
    ok, clean_png = cv2.imencode('.png', decoded)
    return clean_png.tobytes() if ok else None


def _safe_builtin_template(template_name: str) -> Optional[str]:
    if not template_name:
        return None
    safe_name = Path(str(template_name).strip()).name
    if not safe_name:
        return None
    if not safe_name.lower().endswith('.png'):
        safe_name = f'{safe_name}.png'
    for aspect in ('16_9', '16_10'):
        cand = get_resource_path(f'templates/{aspect}/{safe_name}')
        if cand.is_file():
            return safe_name
    return safe_name


def _sanitize_custom_deployments(raw_sets: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_sets, list):
        return []
    clean_sets: List[Dict[str, Any]] = []
    for idx, raw_set in enumerate(raw_sets[:7]):
        if not isinstance(raw_set, dict):
            continue
        ref_w = _clamp_int(raw_set.get('ref_width', 1288), 1288, 320, 7680)
        ref_h = _clamp_int(raw_set.get('ref_height', 725), 725, 240, 4320)

        clean_points: List[Dict[str, Any]] = []
        for p in raw_set.get('points', [])[:250]:
            if not isinstance(p, dict):
                continue
            nx = _clamp_float(p.get('nx', float(p.get('x', 0)) / ref_w), 0.5, 0.0, 1.0)
            ny = _clamp_float(p.get('ny', float(p.get('y', 0)) / ref_h), 0.5, 0.0, 1.0)
            clean_pt: Dict[str, Any] = {
                'x': _clamp_int(p.get('x', round(nx * ref_w)), round(nx * ref_w), 0, ref_w),
                'y': _clamp_int(p.get('y', round(ny * ref_h)), round(ny * ref_h), 0, ref_h),
                'nx': round(nx, 5),
                'ny': round(ny, 5),
                'source': 'line' if p.get('source') == 'line' else 'click',
            }
            if 'line_idx' in p:
                clean_pt['line_idx'] = _clamp_int(p.get('line_idx'), 0, 0, 64)
            clean_points.append(clean_pt)

        clean_lines: List[Dict[str, Any]] = []
        for l in raw_set.get('lines', [])[:64]:
            if not isinstance(l, dict):
                continue
            st = l.get('start', {}) if isinstance(l.get('start'), dict) else {}
            en = l.get('end', {}) if isinstance(l.get('end'), dict) else {}
            st_nx = _clamp_float(st.get('nx', float(st.get('x', 0)) / ref_w), 0.25, 0.0, 1.0)
            st_ny = _clamp_float(st.get('ny', float(st.get('y', 0)) / ref_h), 0.25, 0.0, 1.0)
            en_nx = _clamp_float(en.get('nx', float(en.get('x', 0)) / ref_w), 0.75, 0.0, 1.0)
            en_ny = _clamp_float(en.get('ny', float(en.get('y', 0)) / ref_h), 0.75, 0.0, 1.0)
            clean_lines.append({
                'start': {
                    'x': _clamp_int(st.get('x', round(st_nx * ref_w)), round(st_nx * ref_w), 0, ref_w),
                    'y': _clamp_int(st.get('y', round(st_ny * ref_h)), round(st_ny * ref_h), 0, ref_h),
                    'nx': round(st_nx, 5),
                    'ny': round(st_ny, 5),
                },
                'end': {
                    'x': _clamp_int(en.get('x', round(en_nx * ref_w)), round(en_nx * ref_w), 0, ref_w),
                    'y': _clamp_int(en.get('y', round(en_ny * ref_h)), round(en_ny * ref_h), 0, ref_h),
                    'nx': round(en_nx, 5),
                    'ny': round(en_ny, 5),
                },
                'count': _clamp_int(l.get('count', 8), 8, 2, 40),
                'min_spacing': _clamp_float(l.get('min_spacing', 40.0), 40.0, 10.0, 300.0),
                'sampled_points': l.get('sampled_points', []) if isinstance(l.get('sampled_points'), list) else [],
            })

        delay_mode = raw_set.get('delay_mode', 'random')
        order_mode = raw_set.get('order_mode', 'randomized')
        clean_sets.append({
            'name': str(raw_set.get('name') or f'Set {idx + 1}')[:48],
            'points': clean_points,
            'lines': clean_lines,
            'points_per_line': _clamp_int(raw_set.get('points_per_line', 8), 8, 2, 40),
            'min_spacing': _clamp_float(raw_set.get('min_spacing', 40.0), 40.0, 10.0, 300.0),
            'delay_mode': delay_mode if delay_mode in _VALID_DELAY_MODES else 'random',
            'min_delay': _clamp_float(raw_set.get('min_delay', 0.08), 0.08, 0.03, 5.0),
            'max_delay': _clamp_float(raw_set.get('max_delay', 0.22), 0.22, 0.03, 5.0),
            'custom_delay': _clamp_float(raw_set.get('custom_delay', 0.15), 0.15, 0.04, 5.0),
            'order_mode': order_mode if order_mode in _VALID_ORDER_MODES else 'randomized',
            'ref_width': ref_w,
            'ref_height': ref_h,
        })
    return clean_sets


def _resolve_sanitized_icon(
    raw_item: Dict[str, Any],
    item_label: str,
    *,
    kind_word: str,
    materialize_icons: bool,
    warnings: List[str],
) -> Tuple[str, bool, Optional[str]]:
    """Resolve and validate a troop or spell icon from embedded b64, built-in template, or local path."""
    is_custom = bool(raw_item.get('is_custom_image', False))
    template = ''
    embedded_b64 = raw_item.get('embedded_icon_b64')
    preview_b64: Optional[str] = None

    if embedded_b64:
        png_bytes = _decode_and_validate_icon(embedded_b64)
        if png_bytes is None:
            warnings.append(f"Embedded custom icon for '{item_label}' was invalid and skipped.")
        elif materialize_icons:
            dest_path = get_custom_troops_dir() / f'crop_{uuid.uuid4().hex[:8]}.png'
            dest_path.write_bytes(png_bytes)
            template = str(dest_path)
            is_custom = True
        else:
            template = ''
            is_custom = True
            preview_b64 = embedded_b64
    elif not is_custom:
        template = _safe_builtin_template(raw_item.get('template', '')) or ''
    else:
        raw_tpl = str(raw_item.get('template') or '').strip()
        if raw_tpl and Path(raw_tpl).is_file():
            template = raw_tpl
        else:
            warnings.append(f"{kind_word} '{item_label}' uses a local custom crop that was not embedded; re-snip if needed.")
            template = ''
    return template, is_custom, preview_b64


def _pack_portable_unit(unit: Dict[str, Any], fields: Dict[str, Any]) -> Dict[str, Any]:
    """Build portable export dict for a troop or spell, embedding any custom PNG crop."""
    entry = dict(fields)
    entry['is_custom_image'] = bool(unit.get('is_custom_image', False))
    entry['template'] = '' if entry['is_custom_image'] else unit.get('template', '')
    if entry['is_custom_image'] and unit.get('template'):
        embedded = _encode_custom_icon(unit['template'])
        if embedded:
            entry['embedded_icon_b64'] = embedded
    return entry


def _sanitize_strategy_dict(
    raw: Dict[str, Any],
    *,
    assign_new_id: bool = True,
    materialize_icons: bool = False,
) -> Tuple[Dict[str, Any], List[str]]:
    if not isinstance(raw, dict):
        raise ValueError('Strategy data must be a JSON object.')

    warnings: List[str] = []
    name = str(raw.get('name') or '').strip()
    if not name:
        raise ValueError('Strategy is missing a valid name.')
    name = name[:64]

    raw_troops = raw.get('troops')
    if not isinstance(raw_troops, list) or not raw_troops:
        raise ValueError('Strategy must contain at least one troop.')

    clean_troops: List[Dict[str, Any]] = []
    for t_idx, raw_t in enumerate(raw_troops[:20]):
        if not isinstance(raw_t, dict):
            continue
        t_name = str(raw_t.get('name') or f'Troop {t_idx + 1}').strip()[:48] or f'Troop {t_idx + 1}'
        deploy_style = raw_t.get('deploy_style', 'four_edge_spam')
        if deploy_style not in _VALID_DEPLOY_STYLES:
            warnings.append(f"Unknown deploy style '{deploy_style}' on '{t_name}' reset to Four-Edge Spam.")
            deploy_style = 'four_edge_spam'

        template, is_custom, preview_b64 = _resolve_sanitized_icon(
            raw_t, t_name, kind_word='Troop', materialize_icons=materialize_icons, warnings=warnings,
        )
        troop_entry: Dict[str, Any] = {
            'name': t_name,
            'template': template,
            'is_custom_image': is_custom,
            'deploy_style': deploy_style,
            'count': _clamp_int(raw_t.get('count', 0), 0, 0, 150),
            'delay': _clamp_float(raw_t.get('delay', 0.15), 0.15, 0.03, 5.0),
        }
        if preview_b64:
            troop_entry['_preview_icon_b64'] = preview_b64
        clean_troops.append(troop_entry)

    if not clean_troops:
        raise ValueError('No valid troops found inside strategy.')

    clean_spells: List[Dict[str, Any]] = []
    raw_spells = raw.get('spells')
    if isinstance(raw_spells, list):
        for s_idx, raw_s in enumerate(raw_spells[:12]):
            if not isinstance(raw_s, dict):
                continue
            s_name = str(raw_s.get('name') or f'Spell {s_idx + 1}').strip()[:48] or f'Spell {s_idx + 1}'
            s_style = raw_s.get('deploy_style', 'lead_inward')
            if s_style == 'deploy_on_trackers':
                warnings.append(f"Spell deploy style on '{s_name}' migrated from trackers to Lead Troops Inward.")
                s_style = 'lead_inward'
            elif s_style not in _VALID_SPELL_STYLES:
                warnings.append(f"Unknown spell deploy style '{s_style}' on '{s_name}' reset to Lead Troops Inward.")
                s_style = 'lead_inward'

            template, is_custom, preview_b64 = _resolve_sanitized_icon(
                raw_s, s_name, kind_word='Spell', materialize_icons=materialize_icons, warnings=warnings,
            )
            spell_entry: Dict[str, Any] = {
                'name': s_name,
                'template': template,
                'is_custom_image': is_custom,
                'deploy_style': s_style,
                'count': _clamp_int(raw_s.get('count', 0), 0, 0, 15),
                'initial_delay': _clamp_float(raw_s.get('initial_delay', 2.0), 2.0, 0.0, 45.0),
                'delay': _clamp_float(raw_s.get('delay', 1.2), 1.2, 0.1, 20.0),
            }
            if preview_b64:
                spell_entry['_preview_icon_b64'] = preview_b64
            clean_spells.append(spell_entry)

    raw_abilities = raw.get('hero_abilities')
    abilities = get_default_hero_abilities()
    if isinstance(raw_abilities, dict):
        for hero_key in abilities:
            cfg = raw_abilities.get(hero_key)
            if isinstance(cfg, dict):
                mode = cfg.get('mode', 'random')
                if mode not in _VALID_ABILITY_MODES:
                    mode = 'random'
                abilities[hero_key] = {
                    'mode': mode,
                    'seconds': _clamp_int(cfg.get('seconds', 10), 10, 1, 180),
                }

    clean_strategy: Dict[str, Any] = {
        'id': f'strat_{uuid.uuid4().hex[:8]}' if assign_new_id else str(raw.get('id') or f'strat_{uuid.uuid4().hex[:8]}'),
        'name': name,
        'builtin': False,
        'description': str(raw.get('description') or '')[:240],
        'deploy_heroes': bool(raw.get('deploy_heroes', True)),
        'deploy_spells': bool(raw.get('deploy_spells', True)),
        'hero_abilities': abilities,
        'troops': clean_troops,
        'spells': clean_spells,
        'custom_deployments': _sanitize_custom_deployments(raw.get('custom_deployments', [])),
    }
    return clean_strategy, warnings


def encode_strategy_code(strategy: Dict[str, Any]) -> str:
    """Serialize a strategy (including custom icons and drawn paths) into a compact RAIDR1 share code."""
    sanitized, _ = _sanitize_strategy_dict(copy.deepcopy(strategy), assign_new_id=False, materialize_icons=False)
    portable_troops = [
        _pack_portable_unit(troop, {
            'name': troop.get('name', 'Troop'),
            'deploy_style': troop.get('deploy_style', 'four_edge_spam'),
            'count': int(troop.get('count', 0)),
            'delay': float(troop.get('delay', 0.15)),
        })
        for troop in sanitized.get('troops', [])
    ]
    portable_spells = [
        _pack_portable_unit(spell, {
            'name': spell.get('name', 'Spell'),
            'deploy_style': spell.get('deploy_style', 'lead_inward'),
            'count': int(spell.get('count', 0)),
            'initial_delay': float(spell.get('initial_delay', 2.0)),
            'delay': float(spell.get('delay', 1.2)),
        })
        for spell in sanitized.get('spells', [])
    ]

    payload = {
        'v': 1,
        'name': sanitized['name'],
        'description': sanitized.get('description', ''),
        'deploy_heroes': sanitized['deploy_heroes'],
        'deploy_spells': sanitized['deploy_spells'],
        'hero_abilities': sanitized['hero_abilities'],
        'troops': portable_troops,
        'spells': portable_spells,
        'custom_deployments': sanitized.get('custom_deployments', []),
    }
    raw_json = json.dumps(payload, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    compressed = zlib.compress(raw_json, level=9)
    b64 = base64.urlsafe_b64encode(compressed).decode('ascii').rstrip('=')
    return f'{STRATEGY_SHARE_PREFIX}{b64}'


def _extract_payload_from_share_text(text: str) -> Dict[str, Any]:
    cleaned = (text or '').strip()
    if cleaned.startswith('```'):
        lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith('```')]
        cleaned = '\n'.join(lines).strip()
    cleaned = cleaned.strip('`"\' ')
    if not cleaned:
        raise ValueError('Paste a RAIDR1 strategy code or JSON payload first.')
    if len(cleaned) > _MAX_SHARE_CODE_CHARS:
        raise ValueError('Strategy code exceeds the maximum supported size.')

    if cleaned.startswith(STRATEGY_SHARE_PREFIX):
        encoded = ''.join(cleaned[len(STRATEGY_SHARE_PREFIX):].split())
        if not encoded:
            raise ValueError('Strategy code payload is empty.')
        pad = (-len(encoded)) % 4
        if pad:
            encoded += '=' * pad
        try:
            compressed = base64.urlsafe_b64decode(encoded.encode('ascii'))
        except (binascii.Error, ValueError) as exc:
            raise ValueError('Invalid base64 encoding in RAIDR1 share code.') from exc
        try:
            decomp = zlib.decompressobj()
            raw_bytes = decomp.decompress(compressed, _MAX_DECOMPRESSED_BYTES + 1)
        except zlib.error as exc:
            raise ValueError('Invalid or corrupted compressed RAIDR1 share code.') from exc
        if len(raw_bytes) > _MAX_DECOMPRESSED_BYTES or not decomp.eof:
            raise ValueError('Strategy code exceeds safety decompression limit.')
        try:
            parsed = json.loads(raw_bytes.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError('Decoded RAIDR1 payload is not valid UTF-8 JSON.') from exc
    elif cleaned.startswith('{'):
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ValueError(f'Invalid JSON strategy format: {exc.msg}') from exc
    else:
        raise ValueError(f"Unrecognized strategy code format. Codes must start with '{STRATEGY_SHARE_PREFIX}'.")

    if not isinstance(parsed, dict):
        raise ValueError('Decoded strategy payload must be a JSON object.')
    version = parsed.get('v', 1)
    if isinstance(version, int) and version > 1:
        raise ValueError(f'Strategy code version v{version} requires a newer version of RaidR.')
    return parsed


def decode_strategy_code(
    code_or_json: str,
    *,
    materialize_icons: bool = True,
) -> Tuple[Dict[str, Any], List[str]]:
    """Decode and validate a RAIDR1 share code (or JSON string) into a clean strategy dict + warnings."""
    payload = _extract_payload_from_share_text(code_or_json)
    return _sanitize_strategy_dict(payload, assign_new_id=True, materialize_icons=materialize_icons)


def import_strategy_from_code(
    code_or_json: str,
    *,
    name_override: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """Decode a RAIDR1 share code, materialize any embedded icons, and persist it into custom_strategies.json."""
    strategy, warnings = decode_strategy_code(code_or_json, materialize_icons=True)
    if name_override is not None and name_override.strip():
        strategy['name'] = name_override.strip()[:64]

    existing = load_strategies()
    existing_names = {str(s.get('name', '')).strip().lower() for s in existing}
    base_name = strategy['name']
    if base_name.lower() in existing_names:
        suffix = 2
        while f'{base_name} ({suffix})'.lower() in existing_names:
            suffix += 1
        strategy['name'] = f'{base_name} ({suffix})'[:64]

    existing.append(strategy)
    save_strategies(existing)
    return strategy, warnings


def add_preset_strategy(preset_template: Dict[str, Any]) -> Dict[str, Any]:
    """Instantiate a community preset as a saved editable custom strategy."""
    strategy, _ = _sanitize_strategy_dict(copy.deepcopy(preset_template), assign_new_id=True, materialize_icons=False)
    existing = load_strategies()
    existing_names = {str(s.get('name', '')).strip().lower() for s in existing}
    base_name = strategy['name']
    if base_name.lower() in existing_names:
        suffix = 2
        while f'{base_name} ({suffix})'.lower() in existing_names:
            suffix += 1
        strategy['name'] = f'{base_name} ({suffix})'[:64]
    existing.append(strategy)
    save_strategies(existing)
    return strategy
