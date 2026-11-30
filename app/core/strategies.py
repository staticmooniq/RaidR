import math
import time
import random
import json
import cv2
import numpy as np
from pathlib import Path
from typing import Any, List, Optional, Tuple
from app.services.input import InputService
from app.services.vision import VisionService
from app.config import ASPECT_16_9, Config
from app.utils.common import get_template_path
from app.utils.custom_strategy_store import sample_line_points
from app.utils.logger import setup_logger
from app.utils.profile_settings_store import EARTHQUAKE_METHOD_CURVE, EARTHQUAKE_METHOD_RANDOM
logger = setup_logger('Strategies')
_EARTHQUAKE_REGION_ARC_SAMPLES = 49
_EARTHQUAKE_RANDOM_LINE_FROM_BOTTOM = (4, 10)
_EDRAG_COUNT = 12
_EDRAG_DELAY = 0.2
_EDRAG_CORNER_MARGIN = 100
_DIAMOND_EDGES = (('left', 'top'), ('top', 'right'))
# Per-hero random wait between deploy and its first ability click, so abilities
# don't fire back-to-back with the deploy taps.
_HERO_ABILITY_DELAY_MIN = 5
_HERO_ABILITY_DELAY_MAX = 8
_INITIAL_REDEPLOY_GAP_SECONDS = 2.5
_ADDITIONAL_REDEPLOY_DELAY_SECONDS = 30.0
_REDEPLOY_MAX_WAVES = 4
_REDEPLOY_WAVE_TAPS = 14
_REDEPLOY_SPELL_MAX_WAVES = 5
_REDEPLOY_SPELL_WAVE_TAPS = 1
_DEPLOY_ZONES_FILE = Path(__file__).parent.parent.parent / 'deploy_zones.json'
_DEPLOY_ZONES_CACHE = None

def _load_deploy_zones():
    '''Load custom deployment zone sets from deploy_zones.json if present.
Returns a list of sets (each set is a list of [ref_x, ref_y] pairs), or None
if the file doesn't exist — in which case the original drag deploy runs instead.'''
    global _DEPLOY_ZONES_CACHE
    if _DEPLOY_ZONES_CACHE is not None:
        return _DEPLOY_ZONES_CACHE
    if not _DEPLOY_ZONES_FILE.exists():
        return None
    try:
        data = json.loads(_DEPLOY_ZONES_FILE.read_text())
        _DEPLOY_ZONES_CACHE = data.get('sets')
        logger.info('Loaded %d custom deploy zone sets from %s', len(_DEPLOY_ZONES_CACHE), _DEPLOY_ZONES_FILE.name)
        return _DEPLOY_ZONES_CACHE
    except Exception as e:
        logger.warning('Failed to load deploy_zones.json: %s — falling back to default deploy', e)
        return None

class AttackStrategy:
    '''Base class for attack strategies.'''
    
    def __init__(self, input_service, vision_service, config, stop_event = None, earthquake_method = EARTHQUAKE_METHOD_CURVE):
        self.input = input_service
        self.vision = vision_service
        self.config = config
        self.stop_event = stop_event
        self.earthquake_method = earthquake_method
        self.event_handler = None
        self.CORNER_ORDER = [
            'left',
            'top',
            'right',
            'bottom']
        self._deployed_heroes = set()
        self._siege_deployed = False
        self._pending_hero_abilities = []
        self._initial_deploy_done_at = None
        self._delayed_recheck_done = False
        self._initial_redeploy_gap = _INITIAL_REDEPLOY_GAP_SECONDS
        self._additional_recheck_delay = _ADDITIONAL_REDEPLOY_DELAY_SECONDS
        self._in_ability_wait = False
        self.unit_tracker = None
        self._used_spell_tracker_ids = set()
        self._dropped_spell_points = []

    def _ensure_spell_tracking_state(self):
        if not hasattr(self, '_used_spell_tracker_ids') or self._used_spell_tracker_ids is None:
            self._used_spell_tracker_ids = set()
        if not hasattr(self, '_dropped_spell_points') or self._dropped_spell_points is None:
            self._dropped_spell_points = []
        if not hasattr(self, '_deployed_troop_points') or self._deployed_troop_points is None:
            self._deployed_troop_points = []

    def _notify_tracker_drop(self, x: int, y: int, kind: str = 'troop', label: str = '') -> None:
        self._ensure_spell_tracking_state()
        if kind in ('troop', 'hero', 'siege'):
            self._deployed_troop_points.append((int(x), int(y)))

    def _unit_label_for_template(self, template_name: str, fallback: str = '') -> str:
        """Resolve human-readable unit name from strategy config or template filename."""
        if template_name and hasattr(self, 'strategy_data') and isinstance(self.strategy_data, dict):
            for t_conf in self.strategy_data.get('troops', []):
                if str(t_conf.get('template', '')) == str(template_name):
                    nm = str(t_conf.get('name', '') or '').strip()
                    if nm and nm.lower() not in ('custom troop', 'troop'):
                        return nm
        return str(fallback or template_name or '')

    @staticmethod
    def _min_spell_separation_px(frame) -> int:
        fw = int(frame.shape[1]) if (frame is not None and getattr(frame, 'ndim', 0) >= 2) else 1280
        return max(115, int(round(fw * 0.14)))

    def _record_spell_drop(self, pt: Tuple[int, int], tracker_id: Optional[int] = None) -> None:
        self._ensure_spell_tracking_state()
        self._dropped_spell_points.append((int(pt[0]), int(pt[1])))

    def _pick_separated_core_point(self, frame, min_sep: float) -> Optional[Tuple[int, int]]:
        self._ensure_spell_tracking_state()
        (fh, fw) = frame.shape[:2]
        min_x = max(20, int(fw * 0.04))
        max_x = max(min_x, int(fw * 0.96) - 1)
        min_y = max(40, int(fh * 0.08))
        max_y = max(min_y, int(fh * 0.72))
        for _ in range(32):
            cx = max(min_x, min(max_x, int(round(fw * random.uniform(0.28, 0.72)))))
            cy = max(min_y, min(max_y, int(round(fh * random.uniform(0.22, 0.52)))))
            if all(math.hypot(cx - ex, cy - ey) >= min_sep for ex, ey in self._dropped_spell_points):
                return (cx, cy)
        return None

    def _build_spell_points_for_style(self, frame, style: str) -> List[Tuple[int, int]]:
        """
        Build candidate spell deployment points for the chosen deployment style:
          - 'lead_inward': parallel to recent troop deployment line, shifted inward towards center so troops walk onto spells.
          - 'core_curve': wide arc/curve across base core.
          - 'deep_core': bullseye Town Hall / dead center.
          - 'inner_flank_wave': wide frontline arc ahead of the primary attack flank.
          - 'diamond_perimeter': 4 inner perimeter quadrants for split/multi-angle push.
          - 'custom_deployment': user drawn paths/points.
        """
        (fh, fw) = frame.shape[:2]
        center_x = int(fw * 0.50)
        center_y = int(fh * 0.40)
        min_sep = float(self._min_spell_separation_px(frame))

        if style == 'custom_deployment' and hasattr(self, 'strategy_data') and isinstance(self.strategy_data, dict):
            custom_sets = self.strategy_data.get('custom_deployments', [])
            valid_sets = [s for s in custom_sets if (s.get('points') or s.get('lines'))]
            if valid_sets:
                return self._resolve_custom_deployment_points(frame, random.choice(valid_sets))

        if style == 'lead_inward':
            recent_troops = list(getattr(self, '_deployed_troop_points', []))
            if recent_troops:
                sample_pool = recent_troops[-35:]
                candidates = []
                for tx, ty in sample_pool:
                    dx = center_x - tx
                    dy = center_y - ty
                    dist = math.hypot(dx, dy)
                    if dist > 30:
                        alpha = random.uniform(0.30, 0.40)
                        sx = int(round(tx + alpha * dx))
                        sy = int(round(ty + alpha * dy))
                        candidates.append((sx, sy))

                if candidates:
                    valid = [
                        self._clamp_playable_point(cx, cy, fw, fh, x_pad=0.06, y_min=0.10, y_max=0.70)
                        for cx, cy in candidates
                    ]
                    chosen_line = []
                    for pt in valid:
                        if all(math.hypot(pt[0] - ex, pt[1] - ey) >= (min_sep * 0.70) for ex, ey in chosen_line):
                            chosen_line.append(pt)
                    if chosen_line:
                        return chosen_line

        if style == 'inner_flank_wave':
            recent_troops = list(getattr(self, '_deployed_troop_points', []))
            if recent_troops:
                avg_x = sum(p[0] for p in recent_troops) / len(recent_troops)
                avg_y = sum(p[1] for p in recent_troops) / len(recent_troops)
                flank_angle = math.atan2(avg_y - center_y, avg_x - center_x)
            else:
                flank_angle = random.choice([0.785, 2.356, -0.785, -2.356])

            radius = fw * 0.26
            flank_pts = []
            for t in (-0.45, -0.22, 0.0, 0.22, 0.45):
                ang = flank_angle + t
                ax = int(round(center_x + radius * math.cos(ang)))
                ay = int(round(center_y + radius * 0.70 * math.sin(ang)))
                flank_pts.append(self._clamp_playable_point(ax, ay, fw, fh, x_pad=0.06, y_min=0.10, y_max=0.70))
            return flank_pts

        if style == 'deep_core':
            core_pts = []
            for _ in range(12):
                rx = center_x + random.randint(-int(fw * 0.06), int(fw * 0.06))
                ry = center_y + random.randint(-int(fh * 0.05), int(fh * 0.05))
                core_pts.append(self._clamp_playable_point(rx, ry, fw, fh, x_pad=0.06, y_min=0.12, y_max=0.68))
            return core_pts

        if style == 'diamond_perimeter':
            quads = [
                (center_x, int(fh * 0.24)),
                (int(fw * 0.32), center_y),
                (int(fw * 0.68), center_y),
                (center_x, int(fh * 0.56)),
            ]
            ring_pts = []
            for qx, qy in quads:
                for _ in range(3):
                    rx = qx + random.randint(-25, 25)
                    ry = qy + random.randint(-20, 20)
                    ring_pts.append(self._clamp_playable_point(rx, ry, fw, fh, x_pad=0.06, y_min=0.10, y_max=0.70))
            random.shuffle(ring_pts)
            return ring_pts

        # Default 'core_curve': standard base core spread
        offset = int(self.config.get_scaled('earthquake', 400))
        ltr = self._earthquake_anchor_triplet(self._scaled_deployment_data(), offset)
        raw_curve = self._earthquake_curve_points_with_jitter(ltr)
        fixed_points = [
            self._clamp_playable_point(cx, cy, fw, fh, x_pad=0.04, y_min=0.08, y_max=0.73)
            for cx, cy in raw_curve
        ]
        random.shuffle(fixed_points)
        return fixed_points

    
    def execute(self, frame, stop_event = None):
        raise NotImplementedError

    
    def _expand_loc(self, x, y):
        return (x + random.randint(-10, 10), y + random.randint(-10, 10))

    
    def _sync_frame_size(self, frame):
        self.config.set_target_size_from_frame(frame)

    def _reward_checkpoint(self, frame=None, selected=None, selected_scale_template=True):
        """Clear event overlays before input; reselect a displaced troop/spell.

        Return a current frame and whether a choice interrupted deployment.
        A missing capture or a stuck overlay must stop further battle clicks.
        """
        if self.stop_event and self.stop_event.is_set():
            raise InterruptedError('Bot stopped by user')
        if self.event_handler is None:
            return frame, False
        # Callers may retain a frame from before a previous deployment/choice.
        frame = self.input.window_service.screenshot()
        if frame is None:
            raise RuntimeError('Game capture unavailable during deployment')
        handled = self.event_handler.handle(frame)
        if handled:
            frame = self.input.window_service.screenshot()
            if frame is None:
                raise RuntimeError('Game capture unavailable after event choice')
            self._sync_frame_size(frame)
            if selected:
                roi = self.vision.bottom_half_region(frame)
                x, y = self.vision.find_template(frame, selected, region=roi, scale_template=selected_scale_template)
                if x is None or self._is_card_greyed_out(frame, x, y):
                    return None, True  # The previously selected troop is exhausted.
                self.input.click(x, y, pause=0.2, rand=False)
        return frame, handled

    
    def _point(self, key):
        return self.config.get_point(key)

    
    def _scaled_deployment_data(self):
        return { key: self._point(key) for key in self.CORNER_ORDER }
        key = None

    
    def _get_hero_ability_delay(self, hero_name: str) -> Optional[float]:
        """
        Calculate ability trigger delay in seconds for a specific hero based on strategy settings.
        Returns:
            - float: seconds after deployment to trigger ability
            - None: never trigger ability
        """
        abilities_cfg = {}
        if hasattr(self, 'strategy_data') and isinstance(self.strategy_data, dict):
            abilities_cfg = self.strategy_data.get('hero_abilities', {})

        cfg = abilities_cfg.get(hero_name, {})
        mode = cfg.get('mode', 'random')

        if mode == 'never':
            logger.info("Hero '%s' ability is set to 'never' — skipping trigger", hero_name)
            return None
        elif mode == 'custom':
            sec = float(cfg.get('seconds', 15))
            logger.info("Hero '%s' ability scheduled after custom %gs", hero_name, sec)
            return max(0.5, sec)
        else: # 'random'
            delay = random.uniform(_HERO_ABILITY_DELAY_MIN, _HERO_ABILITY_DELAY_MAX)
            logger.info("Hero '%s' ability scheduled after random %.1fs", hero_name, delay)
            return delay

    def deploy_heroes(self, frame):
        frame, _ = self._reward_checkpoint(frame)
        self._sync_frame_size(frame)
        heroes = [
            'queen',
            'warden',
            'RC',
            'king',
            'prince',
            'dragonduke']
        random.shuffle(heroes)
        if not hasattr(self, '_pending_hero_abilities') or self._pending_hero_abilities is None:
            self._pending_hero_abilities = []
        if not hasattr(self, '_deployed_heroes') or self._deployed_heroes is None:
            self._deployed_heroes = set()
        self._siege_deployed = False
        self._pending_hero_abilities = []
        roi = self._deploy_bar_region(frame)
        siege_name = 'loglauncher.png'
        (ix, iy) = self.vision.find_template(frame, 'loglauncher.png', threshold = 0.7, region = roi)
        if not ix:
            siege_name = 'siegebarracks.png'
            (ix, iy) = self.vision.find_template(frame, 'siegebarracks.png', threshold = 0.7, region = roi)
        if ix and not self._is_card_greyed_out(frame, ix, iy):
            deploy_point = self._get_hero_deploy_point(frame)
            self.input.click(ix, iy, pause = 0.16, rand = False)
            self.input.click(deploy_point[0], deploy_point[1], pause = 0.16, rand = False)
            self._notify_tracker_drop(deploy_point[0], deploy_point[1], kind='troop', label=siege_name)
            self._siege_deployed = True
            fresh_scr = self.input.window_service.screenshot()
            if fresh_scr is not None:
                frame = fresh_scr
                roi = self._deploy_bar_region(frame)
        for hero in heroes:
            fresh, interrupted = self._reward_checkpoint()
            if fresh is not None:
                frame = fresh
                roi = self._deploy_bar_region(frame)
            if interrupted:
                self._pending_hero_abilities = self._relocate_abilities(self._pending_hero_abilities, frame)
            (bx, by) = self.vision.find_template(frame, f'''{hero}.png''', threshold = 0.7, region = roi)
            if not bx:
                (bx, by) = self.vision.find_template(frame, f'''{hero}.png''', threshold = 0.63, region = roi)
            if not bx:
                continue
            if self._is_card_greyed_out(frame, bx, by):
                continue
            deploy_point = self._get_hero_deploy_point(frame)
            self.input.click(bx, by, pause = 0.16, rand = False)
            self.input.click(deploy_point[0], deploy_point[1], pause = 0.16, rand = False)
            self._notify_tracker_drop(deploy_point[0], deploy_point[1], kind='hero', label=hero)
            self._deployed_heroes.add(hero)

            # Determine ability trigger timing based on hero strategy configuration
            delay = self._get_hero_ability_delay(hero)
            if delay is not None:
                live = self.input.window_service.screenshot() if self.event_handler else frame
                radius = max(8, round(frame.shape[0]*.025))
                tile = None
                if live is not None and isinstance(getattr(live, 'shape', None), tuple) and bx >= radius and by >= radius:
                    tile = live[by-radius:by+radius, bx-radius:bx+radius].copy()
                ability_ready_at = time.time() + delay
                self._pending_hero_abilities.append((hero, bx, by, tile, ability_ready_at))

            # Refresh frame for next hero scan to prevent using displaced coordinates
            fresh_scr = self.input.window_service.screenshot()
            if fresh_scr is not None and isinstance(getattr(fresh_scr, 'shape', None), tuple):
                frame = fresh_scr
                roi = self._deploy_bar_region(frame)

    def trigger_pending_abilities(self, stop_event=None):
        """Wait for and click scheduled hero abilities as their countdown expires."""
        ev = stop_event or self.stop_event
        if not getattr(self, '_pending_hero_abilities', None):
            return

        # Sort so the earliest scheduled ability triggers first
        self._pending_hero_abilities.sort(key=lambda item: item[4])
        self._in_ability_wait = True
        try:
            while self._pending_hero_abilities:
                if ev and ev.is_set():
                    return
                fresh, interrupted = self._reward_checkpoint()
                if interrupted:
                    self._pending_hero_abilities = self._relocate_abilities(self._pending_hero_abilities, fresh)
                if not self._pending_hero_abilities:
                    break

                hero_name, hx, hy, _, ability_ready_at = self._pending_hero_abilities.pop(0)
                wait_s = ability_ready_at - time.time()
                next_live_check = time.monotonic() + 1.5
                check_elapsed = 0.0
                already_used_or_ko = False
                while wait_s > 0:
                    chunk = min(wait_s, 0.5)
                    if self._wait_step(ev, chunk):
                        return
                    wait_s -= chunk
                    check_elapsed += chunk

                    if self.maybe_run_delayed_recheck(ev):
                        if self._pending_hero_abilities:
                            self._pending_hero_abilities.sort(key=lambda item: item[4])

                    # Early check if battle ended or this hero was already knocked out/activated while waiting
                    if wait_s > 1.5 and (check_elapsed >= 1.5 or time.monotonic() >= next_live_check):
                        check_elapsed = 0.0
                        next_live_check = time.monotonic() + 1.5
                        cur_f = self.input.window_service.screenshot()
                        if cur_f is not None:
                            roi = self._deploy_bar_region(cur_f)
                            (ox, oy) = self.vision.find_template(cur_f, 'okay.png', region=roi)
                            (rx, ry) = self.vision.find_template(cur_f, 'returnhome.png', region=roi)
                            if self._is_valid_coord_pair((ox, oy)) or self._is_valid_coord_pair((rx, ry)):
                                logger.info("Battle completed before hero '%s' ability countdown — exiting", hero_name)
                                self._pending_hero_abilities.clear()
                                return
                            if self._is_card_greyed_out(cur_f, hx, hy):
                                logger.info("Hero '%s' at (%d, %d) is already greyed out during countdown — skipping", hero_name, hx, hy)
                                already_used_or_ko = True
                                break

                if already_used_or_ko:
                    continue

                # If hero is already greyed out (ability auto-activated or hero knocked out), do not spam click
                chk_frame = self.input.window_service.screenshot()
                if chk_frame is not None and self._is_card_greyed_out(chk_frame, hx, hy):
                    logger.info("Hero '%s' at (%d, %d) is already greyed out (ability triggered or knocked out) — skipping", hero_name, hx, hy)
                    continue

                self.input.click(hx, hy, pause = 0.2, rand = False)
                logger.info("Hero '%s' ability clicked at (%d, %d)", hero_name, hx, hy)
                self._wait_step(ev, random.uniform(0.1, 0.2))
        finally:
            self._in_ability_wait = False

    def _relocate_abilities(self, heroes, frame):
        """Match cached live portraits only when an event actually moved slots."""
        if frame is None:
            return []
        top = frame.shape[0]//2
        roi = cv2.cvtColor(frame[top:], cv2.COLOR_BGR2GRAY)
        relocated = []
        for hero_name, x, y, tile, ability_ready_at in heroes:
            if tile is None or not tile.size:
                continue
            gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
            _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(roi, gray, cv2.TM_CCOEFF_NORMED))
            if score >= .65:
                relocated.append((hero_name, loc[0]+tile.shape[1]//2, top+loc[1]+tile.shape[0]//2, tile, ability_ready_at))
            else:
                logger.info("Hero '%s' no longer recognizable after reward; skipping stale slot", hero_name)
        return relocated

    
    def _hero_corner_xy(self, corner):
        '''Corner used when building hero deploy lines; on ``16_9``, ``top`` is nudge-scaled.'''
        (px, py) = self.config.get_point(corner)
        if self.config.aspect_key == ASPECT_16_9 and corner == 'top':
            py -= self.config.scale_scalar(70)
        return (int(px), int(py))

    
    @staticmethod
    def _quantize_deploy_to_frame(px, py, fw, fh):
        '''Clamp to ``[0, fw-1]`` x ``[0, fh-1]``, round to nearest pixels.'''
        if fw <= 0 or fh <= 0:
            return (int(round(px)), int(round(py)))
        cx = max(0, min(float(fw - 1), float(px)))
        cy = max(0, min(float(fh - 1), float(py)))
        return (int(round(cx)), int(round(cy)))

    @staticmethod
    def _clamp_playable_point(px, py, fw, fh, *, x_pad=0.05, y_min=0.06, y_max=0.73):
        '''Clamp deploy coordinates strictly onto green playable area above the HUD deploy bar.'''
        if fw <= 0 or fh <= 0:
            return (int(round(px)), int(round(py)))
        min_x = max(0, int(round(fw * x_pad)))
        max_x = max(min_x, int(round(fw * (1.0 - x_pad))) - 1)
        min_y = max(0, int(round(fh * y_min)))
        max_y = max(min_y, int(round(fh * y_max)))
        cx = max(min_x, min(max_x, int(round(px))))
        cy = max(min_y, min(max_y, int(round(py))))
        return (cx, cy)

    def _get_hero_deploy_point(self, frame = None):
        c_name = random.choice([
            'top',
            'right',
            'left'])
        (c1x, c1y) = self._hero_corner_xy(c_name)
        if c_name in ('left', 'right'):
            (c2x, c2y) = self._hero_corner_xy('top')
        else:
            corner = random.choice([
                'left',
                'right'])
            (c2x, c2y) = self._hero_corner_xy(corner)
        t = random.uniform(0.18, 0.85)
        xf = c1x + (c2x - c1x) * t
        yf = c1y + (c2y - c1y) * t
        if frame is not None and getattr(frame, 'size', 0):
            (fh, fw) = frame.shape[:2]
            return self._clamp_playable_point(xf, yf, fw, fh, x_pad=0.06, y_min=0.07, y_max=0.72)
        return (int(round(xf)), int(round(yf)))

    
    @staticmethod
    def _earthquake_anchor_triplet(data, offset):
        '''Left / top / right drop anchors (same nudge as legacy earthquake logic).'''
        (lx, ly) = data['left']
        lx += int(offset * 1.3)
        (tx, ty) = data['top']
        ty += int(offset)
        (rx, ry) = data['right']
        rx -= int(offset * 1.3)
        return ((float(lx), float(ly)), (float(tx), float(ty)), (float(rx), float(ry)))

    
    @staticmethod
    def _sample_arc_through_three(ltr, n):
        '''
``n`` points along a circular arc from L to R that passes through T.
If L,T,R are collinear, uses a quadratic Bezier with control point chosen so t=0.5 hits T.
'''
        (L, T, R) = ltr
        (ax, ay) = L
        (bx, by) = T
        (cx, cy) = R
        d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
        if n < 2:
            return [
                (int(round(L[0])), int(round(L[1])))]
        if abs(d) < 1e-06:
            p1x = 2 * bx - 0.5 * ax - 0.5 * cx
            p1y = 2 * by - 0.5 * ay - 0.5 * cy
            out = []
            for i in range(n):
                t = i / (n - 1)
                u = 1 - t
                x = u * u * ax + 2 * u * t * p1x + t * t * cx
                y = u * u * ay + 2 * u * t * p1y + t * t * cy
                out.append((int(round(x)), int(round(y))))
            return out
        a2 = ax * ax + ay * ay
        b2 = bx * bx + by * by
        c2 = cx * cx + cy * cy
        ox = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
        oy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
        r = math.hypot(ax - ox, ay - oy)
        
        def ang(p):
            return math.atan2(p[1] - oy, p[0] - ox)

        phi_r = ang(R)
        phi_t = ang(T)
        phi_l = ang(L)
        two_pi = 2 * math.pi
        ccw_span = (phi_r - phi_l) % two_pi
        t_ccw = (phi_t - phi_l) % two_pi
        if t_ccw <= ccw_span:
            sweep = ccw_span
        else:
            sweep = ccw_span - two_pi
        out = []
        for i in range(n):
            t = i / (n - 1)
            phi = phi_l + t * sweep
            x = ox + r * math.cos(phi)
            y = oy + r * math.sin(phi)
            out.append((int(round(x)), int(round(y))))
        return out

    
    @staticmethod
    def _earthquake_horizontal_y(frame_h, from_bottom_num, from_bottom_den):
        '''Row ``y`` for a line ``from_bottom_num/from_bottom_den`` of the way from bottom to top.'''
        if frame_h <= 0:
            return 0
        h = frame_h
        f = from_bottom_num / float(from_bottom_den)
        return int(round((h - 1) * (1 - f)))

    
    @staticmethod
    def _earthquake_fill_polygon(arc_pts, y_line):
        '''Closed polygon: arc polyline (left→right) then segment along ``y=y_line`` back to start.'''
        if len(arc_pts) < 2:
            return list(arc_pts)
        (x0, y0) = arc_pts[0]
        (x1, y1) = arc_pts[-1]
        return list(arc_pts) + [
            (x1, y_line),
            (x0, y_line)]

    
    @staticmethod
    def _polygon_double_area(poly):
        if len(poly) < 3:
            return 0
        a = 0
        n = len(poly)
        for i in range(n):
            (x1, y1) = poly[i]
            (x2, y2) = poly[(i + 1) % n]
            a += x1 * y2 - x2 * y1
        return a

    
    @staticmethod
    def _point_in_polygon(px, py, poly):
        '''Even-odd ray test; ``poly`` closed implicitly (last vertex → first not repeated).'''
        n = len(poly)
        if n < 3:
            return False
        inside = False
        j = n - 1
        for i in range(n):
            (ix, iy) = poly[i]
            (jx, jy) = poly[j]
            if (iy > py) != (jy > py):
                x_at = (jx - ix) * (py - iy) / (jy - iy) + ix
                if px < x_at:
                    inside = not inside
            j = i
        return inside

    
    @staticmethod
    def _random_points_in_polygon(poly, frame_w, frame_h, n_points):
        xs = [ p[0] for p in poly ]
        ys = [ p[1] for p in poly ]
        min_x = max(0, min(xs))
        max_x = min(frame_w - 1, max(xs))
        min_y = max(0, min(ys))
        max_y = min(frame_h - 1, max(ys))
        out = []
        if max_x < min_x or max_y < min_y:
            return out
        for _ in range(n_points):
            for _try in range(1000):
                rx = random.randint(min_x, max_x)
                ry = random.randint(min_y, max_y)
                if not AttackStrategy._point_in_polygon(rx, ry, poly):
                    continue
                out.append((rx, ry))
                break  # [recovered: decompiler dropped this break — every in-polygon sample was appended]
            else:
                (ax, ay) = poly[max(1, len(poly) // 4)]
                out.append((max(0, min(frame_w - 1, ax)), max(0, min(frame_h - 1, ay))))
        return out

    
    def _earthquake_curve_points_with_jitter(self, ltr):
        points = self._sample_arc_through_three(ltr, 11)
        if random.choice((True, False)):
            points.reverse()
        jitter_px = 100
        return [ (cx + random.randint(-jitter_px, jitter_px), cy + random.randint(-jitter_px, jitter_px)) for cx, cy in points ]
        cy = None
        cx = None

    
    def _random_diamond_perimeter_point(self, frame):
        (c1, c2) = random.choice(_DIAMOND_EDGES)
        (x1, y1) = self._point(c1)
        (x2, y2) = self._point(c2)
        edge_len = math.hypot(x2 - x1, y2 - y1)
        margin = float(self.config.scale_scalar(_EDRAG_CORNER_MARGIN))
        if edge_len <= 2 * margin:
            t = 0.5
        else:
            t_min = margin / edge_len
            t_max = 1 - t_min
            t = random.uniform(t_min, t_max)
        xf = x1 + (x2 - x1) * t
        yf = y1 + (y2 - y1) * t
        (fh, fw) = frame.shape[:2]
        px, py = self._clamp_playable_point(xf, yf, fw, fh, x_pad=0.05, y_min=0.095, y_max=0.72)
        if int(fw * 0.37) <= px <= int(fw * 0.63) and py < int(fh * 0.115):
            py = int(fh * 0.115)
        return (px, py)

    def _random_four_edge_point(self, frame):
        """Random point distributed evenly across all four edges of the base perimeter."""
        (fh, fw) = frame.shape[:2]
        edges = [
            ('left', 'top'),
            ('top', 'right'),
            ('right', 'bottom'),
            ('bottom', 'left')
        ]
        c1, c2 = random.choice(edges)
        p1 = self._point(c1)
        p2 = self._point(c2)

        # For bottom corner, clamp y so line doesn't dip into the deploy bar
        y1 = p1[1] if c1 != 'bottom' else int(fh * 0.76)
        y2 = p2[1] if c2 != 'bottom' else int(fh * 0.76)
        # For top corner, clamp y so line doesn't go offscreen
        y1 = max(int(fh * 0.05), y1)
        y2 = max(int(fh * 0.05), y2)

        t = random.uniform(0.15, 0.85)
        px = p1[0] + (p2[0] - p1[0]) * t + random.randint(-15, 15)
        py = y1 + (y2 - y1) * t + random.randint(-15, 15)

        # Final safety clamps: stay away from window edges and deploy bar
        cx = max(int(fw * 0.04), min(int(fw * 0.96), int(round(px))))
        cy = max(int(fh * 0.05), min(int(fh * 0.77), int(round(py))))
        return cx, cy

    
    @staticmethod
    def _point_on_polyline_at_distance(vertices, distance):
        '''Point ``distance`` pixels along a polyline from the first vertex.'''
        if not vertices:
            return (0, 0)
        if len(vertices) == 1:
            return (float(vertices[0][0]), float(vertices[0][1]))
        remaining = max(0, float(distance))
        # [recovered: pycdc reversed every dual-store here, transposing x/y mid-walk — verified against bytecode]
        (x0, y0) = (float(vertices[0][0]), float(vertices[0][1]))
        for i in range(len(vertices) - 1):
            (x1, y1) = (float(vertices[i + 1][0]), float(vertices[i + 1][1]))
            seg_len = math.hypot(x1 - x0, y1 - y0)
            if seg_len <= 0:
                (x0, y0) = (x1, y1)
                continue
            if remaining <= seg_len:
                t = remaining / seg_len
                return (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
            remaining -= seg_len
            (x0, y0) = (x1, y1)
        return (x0, y0)

    
    def _even_diamond_top_perimeter_points(self, frame, count, *, deviation_frac = 0.1, reserve_top_corner_slot = False):
        '''
Evenly spaced deploy clicks along left→top→right diamond edges (Edrag front),
with ±``deviation_frac`` jitter per slot and corner margin clamping.

When ``reserve_top_corner_slot`` is set, spacing uses ``count + 1`` slots and the
slot nearest the top vertex is left empty (virtual troop at the apex).
'''
        if count <= 0:
            return []
        vertices = [ tuple(self._point(corner)) for corner in ('left', 'top', 'right') ]
        seg_lens = [ math.hypot(vertices[i + 1][0] - vertices[i][0], vertices[i + 1][1] - vertices[i][1]) for i in range(len(vertices) - 1) ]
        total_len = sum(seg_lens)
        margin = float(self.config.scale_scalar(_EDRAG_CORNER_MARGIN))
        start_d = margin
        end_d = total_len - margin
        span = end_d - start_d
        (fh, fw) = frame.shape[:2]
        if span <= 0:
            mid = self._point_on_polyline_at_distance(vertices, total_len / 2)
            return [
                self._quantize_deploy_to_frame(mid[0], mid[1], fw, fh)]
        slot_count = count + 1 if reserve_top_corner_slot else count
        spacing = span / slot_count
        slot_distances = []
        for i in range(slot_count):
            d = start_d + (i + 0.5) * spacing
            d += random.uniform(-deviation_frac, deviation_frac) * spacing
            d = max(start_d, min(end_d, d))
            slot_distances.append(d)
        skip_idx = None
        if reserve_top_corner_slot and slot_count > 1:
            top_d = seg_lens[0]
            skip_idx = min(range(slot_count), key = (lambda i: abs(slot_distances[i] - top_d)))
        out = []
        for i, d in enumerate(slot_distances):
            if i == skip_idx:
                continue
            (xf, yf) = self._point_on_polyline_at_distance(vertices, d)
            out.append(self._quantize_deploy_to_frame(xf, yf, fw, fh))
        return out
        corner = None
        i = None

    
    def _deploy_diamond_perimeter_troop(self, frame, template_name, stop_event = None, *, count = _EDRAG_COUNT, delay = _EDRAG_DELAY, threshold = 0.72):
        '''Select troop in the bottom bar and click ``count`` points on the diamond perimeter.'''
        ev = stop_event or self.stop_event
        frame, _ = self._reward_checkpoint(frame)
        roi = self._deploy_bar_region(frame)
        (tx, ty) = self.vision.find_template(frame, template_name, threshold = threshold, region = roi)
        if tx is None or self._is_card_greyed_out(frame, tx, ty):
            return False
        self.input.click(tx, ty, pause = 0.25, rand = False)
        if ev and ev.wait(0.15):
            return True
        for _ in range(count):
            if ev and ev.is_set():
                return True
            fresh, handled = self._reward_checkpoint(selected=template_name)
            if handled and fresh is None:
                break
            if fresh is not None:
                frame = fresh
            (px, py) = self._random_diamond_perimeter_point(frame)
            self.input.click(px, py, pause = delay, rand = False)
            self._notify_tracker_drop(px, py, kind='troop', label=template_name)
        return True

    
    def deploy_golden_drags_if_present(self, frame, stop_event = None):
        '''Optional Super Dragon deploy after main troops, before heroes.'''
        ev = stop_event or self.stop_event
        if self._deploy_diamond_perimeter_troop(frame, 'goldendrag.png', ev, threshold = 0.78):
            logger.info('Deployed golden dragons')
        return bool(ev and ev.is_set())

    def deploy_secondary_troop(self, frame, stop_event = None):
        """Deploy the configured second troop in a count of perimeter taps."""
        template_path = getattr(self, 'secondary_template', '')
        count = getattr(self, 'secondary_count', 0)
        if not template_path or count <= 0:
            return False
        ev = stop_event or self.stop_event
        frame, _ = self._reward_checkpoint(frame)
        if frame is None:
            return False
        self._sync_frame_size(frame)
        roi = self._deploy_bar_region(frame)
        tx, ty = self.vision.find_template(frame, template_path, region=roi, scale_template=False)
        if tx is None or self._is_card_greyed_out(frame, tx, ty):
            logger.warning('Secondary troop image did not match an active icon on the troop bar; skipping')
            return False
        self.input.click(tx, ty, pause=0.2, rand=False)
        for _ in range(count):
            if ev and ev.is_set():
                return True
            fresh, handled = self._reward_checkpoint(selected=template_path, selected_scale_template=False)
            if handled and fresh is None:
                return False
            if fresh is not None:
                frame = fresh
            px, py = self._random_diamond_perimeter_point(frame)
            self.input.click(px, py, pause=0.16, rand=False)
            self._notify_tracker_drop(px, py, kind='troop', label=template_path)
        logger.info('Deployed %d secondary troops using the custom troop image', count)
        return True

    
    def deploy_spells(self, frame):
        frame, _ = self._reward_checkpoint(frame)
        self._sync_frame_size(frame)
        roi = self._deploy_bar_region(frame)
        (bx, by) = self.vision.find_template(frame, 'earthquake.png', region = roi)
        if bx and not self._is_card_greyed_out(frame, bx, by):  # [recovered: decompiler turned `if` into `while`, causing endless earthquake spam after spells ran out]
            self.input.click(bx, by, pause = 0.2, rand = False)
            offset = int(self.config.get_scaled('earthquake', 400))
            ltr = self._earthquake_anchor_triplet(self._scaled_deployment_data(), offset)
            (fh, fw) = frame.shape[:2]
            (num, den) = _EARTHQUAKE_RANDOM_LINE_FROM_BOTTOM
            y_line = self._earthquake_horizontal_y(fh, num, den)
            if self.earthquake_method == EARTHQUAKE_METHOD_RANDOM:
                arc_dense = self._sample_arc_through_three(ltr, _EARTHQUAKE_REGION_ARC_SAMPLES)
                if random.choice((True, False)):
                    arc_dense = arc_dense[::-1]
                poly = self._earthquake_fill_polygon(arc_dense, y_line)
                if abs(self._polygon_double_area(poly)) < 2:
                    logger.warning('Earthquake random region degenerate; using curve placement with jitter.')
                    points = self._earthquake_curve_points_with_jitter(ltr)
                else:
                    points = self._random_points_in_polygon(poly, fw, fh, 11)
            else:
                points = self._earthquake_curve_points_with_jitter(ltr)
            for cx, cy in points:
                fresh, handled = self._reward_checkpoint(selected='earthquake.png')
                if handled and fresh is None:
                    break
                jx, jy = self._clamp_playable_point(cx, cy, fw, fh, x_pad=0.04, y_min=0.08, y_max=0.73)
                self.input.click_at(jx, jy, rand = False)
                delay = random.uniform(0.1, 0.3)
                if self.stop_event:
                    self.stop_event.wait(delay)
                else:  # [recovered: decompiler dropped the else — both waits ran, doubling every spell delay]
                    time.sleep(delay)
        return None

    @staticmethod
    def _is_card_greyed_out(frame, cx, cy, radius = None):
        '''Check if the card on the deploy bar centered at (cx, cy) is greyed out / depleted (x0).
        
        In Clash of Clans, active troops, spells, and heroes have rich, saturated colors
        (e.g. electric blue edrags, bright purple rage, yellow/orange valkyries/earthquake),
        whereas depleted/used cards are heavily desaturated by the game engine's grayscale
        shader (B ~= G ~= R) with an 'x0' indicator.
        '''
        if frame is None or frame.size == 0 or cx is None or cy is None:
            return False
        (fh, fw) = frame.shape[:2]
        r = radius if radius is not None else max(16, int(fh * 0.025))
        x1 = max(0, int(cx - r))
        x2 = min(fw, int(cx + r))
        y1 = max(0, int(cy - r))
        y2 = min(fh, int(cy + r))
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0 or crop.shape[0] < 10 or crop.shape[1] < 10:
            return False

        b, g, r_ch = cv2.split(crop)
        diff = (np.abs(b.astype(float) - g.astype(float)) + 
                np.abs(g.astype(float) - r_ch.astype(float)) + 
                np.abs(r_ch.astype(float) - b.astype(float))) / 3.0
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        sat = hsv[:, :, 1]

        colored_pixels = np.count_nonzero((sat > 45) & (diff > 18))
        total_pixels = crop.shape[0] * crop.shape[1]
        colored_frac = colored_pixels / float(total_pixels)
        mean_diff = float(diff.mean())

        # If less than 20% of pixels have color and mean channel difference is low (< 14),
        # this card is greyed out / depleted.
        return bool(colored_frac < 0.20 and mean_diff < 14.0)

    @staticmethod
    def _wait_step(ev, seconds: float) -> bool:
        """Sleep for ``seconds`` honoring ``ev``; return True if stopped."""
        delay = max(0.0, float(seconds))
        if ev is not None:
            return bool(ev.wait(delay))
        time.sleep(delay)
        return False

    @staticmethod
    def _is_valid_coord_pair(pt) -> bool:
        """Return True when ``pt`` is a numeric (x, y) coordinate pair (safe against Mock objects)."""
        return bool(
            pt is not None
            and isinstance(pt, (tuple, list))
            and len(pt) >= 2
            and isinstance(pt[0], (int, float))
            and not isinstance(pt[0], bool)
            and isinstance(pt[1], (int, float))
            and not isinstance(pt[1], bool)
        )

    def _deploy_bar_region(self, frame):
        """Return ROI restricted to the bottom deploy bar so mid-field units cannot cause false matches."""
        shape = getattr(frame, 'shape', None)
        if isinstance(shape, (tuple, list)) and len(shape) >= 2:
            fh, fw = int(shape[0]), int(shape[1])
            if fh >= 40 and fw >= 40:
                y0 = int(fh * 0.70)
                return (0, y0, fw, fh - y0)
        return self.vision.bottom_half_region(frame)

    def _is_hero_deploy_enabled(self) -> bool:
        sdata = getattr(self, 'strategy_data', None)
        return bool(sdata.get('deploy_heroes', True)) if isinstance(sdata, dict) else True

    def _is_spell_deploy_enabled(self) -> bool:
        sdata = getattr(self, 'strategy_data', None)
        return bool(sdata.get('deploy_spells', True)) if isinstance(sdata, dict) else True

    def _is_battle_still_live(self, frame, *, verify_battle_live: bool = False) -> bool:
        """Verify battle is ongoing (not ended/returned home) before clicking deploy targets."""
        if frame is None:
            return False
        for end_tpl in ('okay.png', 'returnhome.png', 'returnhome2.png', 'chestclaim.png'):
            try:
                hit = self.vision.find_template(frame, end_tpl)
            except Exception:
                hit = None
            if self._is_valid_coord_pair(hit):
                return False
        if not verify_battle_live:
            return True
        for live_tpl in ('endbattle.png', 'surrender.png'):
            try:
                hit = self.vision.find_template(frame, live_tpl)
            except Exception:
                hit = None
            if self._is_valid_coord_pair(hit):
                return True
        return False

    def _find_troop_template(self, frame, template_name, is_custom=False, region=None, check_active=True):
        """Find active troop/spell/hero card on the deploy bar using multi-match & grey-out filtering."""
        search_region = region if region is not None else self._deploy_bar_region(frame)
        name_str = str(template_name)
        custom_lookup = bool(is_custom or Path(name_str).is_absolute())

        def _is_usable(cx, cy):
            if not self._is_valid_coord_pair((cx, cy)):
                return False
            if check_active and self._is_card_greyed_out(frame, cx, cy):
                logger.debug("Card '%s' at (%d, %d) is greyed out (x0) — ignoring", name_str, int(cx), int(cy))
                return False
            return True

        if custom_lookup:
            for thresh in (0.78, 0.70, 0.62):
                tx, ty = self.vision.find_template(frame, name_str, threshold=thresh, region=search_region, scale_template=False)
                if _is_usable(tx, ty):
                    return int(tx), int(ty)
            for thresh in (0.75, 0.65):
                tx, ty = self.vision.find_template(frame, name_str, threshold=thresh, region=search_region, scale_template=True)
                if _is_usable(tx, ty):
                    return int(tx), int(ty)
            return None, None

        tmpl_file = name_str if name_str.endswith('.png') else f"{name_str}.png"
        try:
            candidate = Path(tmpl_file)
            if not (candidate.is_absolute() and candidate.is_file()):
                path = get_template_path(tmpl_file)
                if not path.is_file():
                    return None, None
        except Exception:
            return None, None

        centers_fn = getattr(self.vision, 'find_all_template_centers', None)
        for thresh in (0.70, 0.63):
            if callable(centers_fn):
                centers = centers_fn(frame, tmpl_file, threshold=thresh, region=search_region, max_matches=6, suppress_pad_frac=0.4)
                if isinstance(centers, (list, tuple)):
                    active = [
                        (int(pt[0]), int(pt[1]))
                        for pt in centers
                        if self._is_valid_coord_pair(pt) and _is_usable(pt[0], pt[1])
                    ]
                    if active:
                        active.sort(key=lambda pt: (pt[0], pt[1]))
                        return active[0]
                    continue
            tx, ty = self.vision.find_template(frame, tmpl_file, threshold=thresh, region=search_region)
            if _is_usable(tx, ty):
                return int(tx), int(ty)
        return None, None

    def _get_candidate_troop_templates(self):
        """Collect all troop template filenames or custom images that this strategy could deploy."""
        candidates = []
        if hasattr(self, 'strategy_data') and isinstance(self.strategy_data, dict):
            for t_conf in self.strategy_data.get('troops', []):
                t_tmpl = t_conf.get('template', '')
                if t_tmpl:
                    candidates.append((t_tmpl, bool(t_conf.get('is_custom_image', False))))
        if hasattr(self, 'troop_name') and self.troop_name:
            candidates.append((f"{self.troop_name}.png", False))
        if self.__class__.__name__ == 'EdragStrategy':
            candidates.append(('edrag.png', False))
        sec = getattr(self, 'secondary_template', '')
        if sec:
            sec_str = str(sec)
            sec_is_custom = bool(Path(sec_str).is_absolute() or '/' in sec_str or '\\' in sec_str)
            candidates.append((sec_str, sec_is_custom))
        candidates.append(('goldendrag.png', False))

        # General troop templates fallback
        for common in ('edrag.png', 'valkyrie.png', 'sneaky.png', 'superminion.png', 'babydragon.png', 'nightwitch.png'):
            candidates.append((common, False))

        seen = set()
        deduped = []
        for tmpl, is_cust in candidates:
            if tmpl not in seen:
                seen.add(tmpl)
                deduped.append((tmpl, is_cust))
        return deduped

    def _build_redeploy_points(self, frame, count: int) -> List[Tuple[int, int]]:
        """Build diversified safe perimeter coordinates combining all four edges and diamond flanks."""
        (fh, fw) = frame.shape[:2]
        min_x = max(20, int(fw * 0.04))
        max_x = max(min_x + 1, int(fw * 0.96))
        min_y = max(35, int(fh * 0.05))
        max_y = max(min_y + 1, int(fh * 0.74))
        pts: List[Tuple[int, int]] = []
        for i in range(max(1, int(count))):
            if i % 3 == 2:
                px, py = self._random_diamond_perimeter_point(frame)
            else:
                px, py = self._random_four_edge_point(frame)
            cx = max(min_x, min(max_x, int(px) + random.randint(-8, 8)))
            cy = max(min_y, min(max_y, int(py) + random.randint(-8, 8)))
            pts.append((cx, cy))
        random.shuffle(pts)
        return pts

    def _get_candidate_spell_templates(self):
        """Return spell templates eligible for leftover recheck (uncapped custom spells or fallback spells)."""
        if hasattr(self, 'strategy_data') and isinstance(self.strategy_data, dict):
            custom_spells = self.strategy_data.get('spells')
            if isinstance(custom_spells, list) and custom_spells:
                uncapped = []
                seen = set()
                for s_conf in custom_spells:
                    if int(s_conf.get('count', 0)) != 0:
                        continue
                    tmpl = s_conf.get('template', '')
                    if tmpl and tmpl not in seen:
                        seen.add(tmpl)
                        uncapped.append((tmpl, bool(s_conf.get('is_custom_image', False))))
                return uncapped
        return [('rage.png', False), ('earthquake.png', False)]

    def _build_redeploy_spell_points(self, frame, count: int) -> List[Tuple[int, int]]:
        """Pick up to ``count`` separated spell coordinates."""
        self._ensure_spell_tracking_state()
        min_sep = float(self._min_spell_separation_px(frame))
        pts: List[Tuple[int, int]] = []
        target_n = max(1, int(count))

        while len(pts) < target_n:
            pt = self._pick_separated_core_point(frame, min_sep)
            if pt is None:
                break
            self._record_spell_drop(pt)
            pts.append(pt)
        return pts

    def _deploy_single_unit_from_bar(self, frame, card_x: int, card_y: int, *, kind: str = 'troop', label: str = '') -> None:
        """Select a single-use unit card (hero or siege) on the deploy bar and click one safe spot."""
        self.input.click(card_x, card_y, pause=0.16, rand=False)
        dp = self._get_hero_deploy_point(frame)
        self.input.click(dp[0], dp[1], pause=0.16, rand=False)
        self._notify_tracker_drop(dp[0], dp[1], kind=kind, label=label)

    def _redeploy_card_in_waves(
        self,
        frame,
        tmpl: str,
        is_cust: bool,
        tx: int,
        ty: int,
        ev,
        *,
        kind: str,
        pass_idx: int,
        max_waves: int,
        wave_taps: int,
        tap_pause: float,
        points_builder,
        check_rewards: bool,
        verify_battle_live: bool,
        unit_label: str = '',
    ):
        """Deploy a remaining troop or spell stack in adaptive waves, stopping once depleted or battle ends."""
        resolved_label = unit_label or self._unit_label_for_template(tmpl, tmpl)
        cur_x, cur_y = tx, ty
        for wave in range(1, max_waves + 1):
            if ev and ev.is_set():
                return frame, True
            pts = list(points_builder(frame, wave_taps))
            if not pts:
                return frame, False
            logger.info(
                "Deploy bar recheck (pass %d, wave %d): remaining %s '%s' at (%d, %d) — deploying!",
                pass_idx, wave, kind, tmpl, cur_x, cur_y,
            )
            self.input.click(cur_x, cur_y, pause=0.14, rand=False)
            if self._wait_step(ev, 0.08):
                return frame, True

            for px, py in pts:
                if ev and ev.is_set():
                    return frame, True
                if check_rewards and self.event_handler is not None:
                    try:
                        fresh_ev, handled = self._reward_checkpoint(selected=tmpl, selected_scale_template=not is_cust)
                    except (InterruptedError, RuntimeError):
                        return frame, True
                    if handled and fresh_ev is None:
                        return frame, True
                    if fresh_ev is not None:
                        frame = fresh_ev
                self.input.click(px, py, pause=tap_pause, rand=False)
                if kind == 'troop':
                    self._notify_tracker_drop(px, py, kind='troop', label=resolved_label)

            if self._wait_step(ev, 0.14):
                return frame, True
            fresh = self.input.window_service.screenshot()
            if fresh is None:
                return frame, False
            self._sync_frame_size(fresh)
            frame = fresh
            if not self._is_battle_still_live(frame, verify_battle_live=verify_battle_live):
                return frame, True
            roi = self._deploy_bar_region(frame)
            nx, ny = self._find_troop_template(frame, tmpl, is_custom=is_cust, region=roi)
            if nx is None:
                logger.debug("%s '%s' depleted after pass %d wave %d", kind.capitalize(), tmpl, pass_idx, wave)
                return frame, False
            cur_x, cur_y = nx, ny
        return frame, False

    def recheck_and_deploy_remaining(self, stop_event=None, max_passes=3, verify_battle_live=False) -> bool:
        """
        Post-deployment verification sweep:
        Re-scans the bottom deployment bar to ensure no troops, heroes, siege machines,
        or spells were missed or left behind. Returns True if any unit was redeployed.
        """
        ev = stop_event or self.stop_event
        logger.info("Starting deploy bar verification sweep for leftover units...")
        deployed_any_overall = False

        try:
            for pass_idx in range(1, max_passes + 1):
                if ev and ev.is_set():
                    break
                frame = self.input.window_service.screenshot()
                if frame is None:
                    break
                if self.event_handler is not None:
                    try:
                        frame, _ = self._reward_checkpoint(frame)
                    except (InterruptedError, RuntimeError):
                        break
                self._sync_frame_size(frame)
                if not self._is_battle_still_live(frame, verify_battle_live=verify_battle_live):
                    logger.info("Deploy bar recheck (pass %d): battle already ended — stopping sweep.", pass_idx)
                    break

                roi = self._deploy_bar_region(frame)
                found_any = False

                # 1. Recheck Siege Machines
                if not getattr(self, '_siege_deployed', False):
                    for siege in ('loglauncher.png', 'siegebarracks.png'):
                        if ev and ev.is_set():
                            return deployed_any_overall
                        sx, sy = self._find_troop_template(frame, siege, is_custom=False, region=roi)
                        if sx is not None:
                            found_any = True
                            deployed_any_overall = True
                            self._siege_deployed = True
                            logger.info("Deploy bar recheck (pass %d): un-deployed siege '%s' found at (%d, %d)", pass_idx, siege, sx, sy)
                            self._deploy_single_unit_from_bar(frame, sx, sy, kind='troop', label=siege)
                            fresh = self.input.window_service.screenshot()
                            if fresh is not None:
                                self._sync_frame_size(fresh)
                                frame = fresh
                                roi = self._deploy_bar_region(frame)

                # 2. Recheck Heroes (never re-deploy heroes that were already deployed!)
                if self._is_hero_deploy_enabled():
                    deployed_heroes = getattr(self, '_deployed_heroes', set())
                    for hero in ('queen', 'warden', 'RC', 'king', 'prince', 'dragonduke'):
                        if hero in deployed_heroes:
                            continue
                        if ev and ev.is_set():
                            return deployed_any_overall
                        hx, hy = self._find_troop_template(frame, f'{hero}.png', is_custom=False, region=roi)
                        if hx is not None:
                            found_any = True
                            deployed_any_overall = True
                            deployed_heroes.add(hero)
                            self._deployed_heroes = deployed_heroes
                            logger.info("Deploy bar recheck (pass %d): un-deployed hero '%s' found at (%d, %d) — deploying!", pass_idx, hero, hx, hy)
                            self._deploy_single_unit_from_bar(frame, hx, hy, kind='hero', label=hero)
                            delay = self._get_hero_ability_delay(hero)
                            if delay is not None:
                                ability_ready_at = time.time() + delay
                                if not hasattr(self, '_pending_hero_abilities') or self._pending_hero_abilities is None:
                                    self._pending_hero_abilities = []
                                self._pending_hero_abilities.append((hero, hx, hy, None, ability_ready_at))
                            fresh = self.input.window_service.screenshot()
                            if fresh is not None:
                                self._sync_frame_size(fresh)
                                frame = fresh
                                roi = self._deploy_bar_region(frame)

                # 3. Recheck Strategy & Fallback Troops (adaptive wave deploy)
                for tmpl, is_cust in self._get_candidate_troop_templates():
                    if ev and ev.is_set():
                        return deployed_any_overall
                    tx, ty = self._find_troop_template(frame, tmpl, is_custom=is_cust, region=roi)
                    if tx is not None:
                        found_any = True
                        deployed_any_overall = True
                        frame, stop_now = self._redeploy_card_in_waves(
                            frame, tmpl, is_cust, tx, ty, ev,
                            kind='troop', pass_idx=pass_idx,
                            max_waves=_REDEPLOY_MAX_WAVES, wave_taps=_REDEPLOY_WAVE_TAPS,
                            tap_pause=0.055, points_builder=self._build_redeploy_points,
                            check_rewards=True, verify_battle_live=verify_battle_live,
                        )
                        if stop_now or frame is None:
                            return deployed_any_overall
                        roi = self._deploy_bar_region(frame)

                # 4. Recheck Spells (respecting custom strategy toggle and uncapped custom spells)
                if self._is_spell_deploy_enabled():
                    for sp, sp_cust in self._get_candidate_spell_templates():
                        if ev and ev.is_set():
                            return deployed_any_overall
                        sx, sy = self._find_troop_template(frame, sp, is_custom=sp_cust, region=roi)
                        if sx is not None:
                            found_any = True
                            deployed_any_overall = True
                            frame, stop_now = self._redeploy_card_in_waves(
                                frame, sp, sp_cust, sx, sy, ev,
                                kind='spell', pass_idx=pass_idx,
                                max_waves=_REDEPLOY_SPELL_MAX_WAVES, wave_taps=_REDEPLOY_SPELL_WAVE_TAPS,
                                tap_pause=0.14, points_builder=self._build_redeploy_spell_points,
                                check_rewards=False, verify_battle_live=verify_battle_live,
                            )
                            if stop_now or frame is None:
                                return deployed_any_overall
                            roi = self._deploy_bar_region(frame)

                if not found_any:
                    logger.info("Deploy bar recheck: all units verified deployed on pass %d.", pass_idx)
                    break
                if pass_idx < max_passes and self._wait_step(ev, 0.25):
                    break
        finally:
            if getattr(self, '_initial_deploy_done_at', None) is None and not (ev and ev.is_set()):
                self._initial_deploy_done_at = time.time()

        return deployed_any_overall

    def maybe_run_delayed_recheck(self, stop_event=None, status_callback=None) -> bool:
        """Run the one-time 30-second additional check for leftover troops while the battle is live."""
        ev = stop_event or self.stop_event
        if getattr(self, '_delayed_recheck_done', False):
            return False
        done_at = getattr(self, '_initial_deploy_done_at', None)
        if done_at is None:
            return False
        delay = float(getattr(self, '_additional_recheck_delay', _ADDITIONAL_REDEPLOY_DELAY_SECONDS))
        if (time.time() - done_at) < delay:
            return False
        if ev and ev.is_set():
            return False

        self._delayed_recheck_done = True
        frame = self.input.window_service.screenshot()
        if frame is None:
            return False
        if self.event_handler is not None:
            try:
                frame, _ = self._reward_checkpoint(frame)
            except (InterruptedError, RuntimeError):
                return False
        if not self._is_battle_still_live(frame, verify_battle_live=True):
            logger.info("30s additional troop check skipped — battle already finished.")
            return False

        logger.info("Running 30s additional troop check for leftover units...")
        if status_callback:
            status_callback("30s check: verifying leftover troops...")
        deployed = self.recheck_and_deploy_remaining(ev, max_passes=2, verify_battle_live=True)
        if deployed:
            logger.info("30s additional troop check: deployed leftover units.")
            if status_callback:
                status_callback("30s check: leftover units deployed")
        else:
            logger.info("30s additional troop check: no remaining units found.")

        if (
            not getattr(self, '_in_ability_wait', False)
            and getattr(self, '_pending_hero_abilities', None)
            and not (ev and ev.is_set())
        ):
            self.trigger_pending_abilities(ev)
        return bool(deployed)

    def _safe_drag_corner_point(self, corner: str, frame) -> Tuple[int, int]:
        """Expand a corner drag anchor while clamping strictly inside playable grass bounds."""
        rx, ry = self._expand_loc(*self._point(corner))
        if frame is not None and getattr(frame, 'size', 0):
            (fh, fw) = frame.shape[:2]
            return self._clamp_playable_point(rx, ry, fw, fh, x_pad=0.04, y_min=0.06, y_max=0.73)
        return (rx, ry)

    def _finish_deploy_sequence(
        self,
        frame,
        ev,
        *,
        deploy_secondary: bool = True,
        deploy_golden: bool = True,
        deploy_heroes_flag: bool = True,
        deploy_spells_flag: bool = True,
    ) -> None:
        """Run secondary/hero/spell stages, pause for a clean gap, then verify leftover units and trigger abilities."""
        if ev and ev.is_set():
            return
        if deploy_secondary or deploy_golden or deploy_heroes_flag or deploy_spells_flag:
            cur = self.input.window_service.screenshot()
            if cur is not None:
                self._sync_frame_size(cur)
                if deploy_secondary:
                    self.deploy_secondary_troop(cur, ev)
                    if ev and ev.is_set():
                        return
                    cur = self.input.window_service.screenshot()
                    if cur is not None:
                        self._sync_frame_size(cur)
                if cur is not None:
                    if deploy_golden and self.deploy_golden_drags_if_present(cur, ev):
                        return
                    if deploy_heroes_flag:
                        self.deploy_heroes(cur)
                        if ev and ev.is_set():
                            return
                if deploy_spells_flag:
                    cur = self.input.window_service.screenshot()
                    if cur is not None:
                        self._sync_frame_size(cur)
                        self.deploy_spells(cur)

        if ev and ev.is_set():
            return
        gap = float(getattr(self, '_initial_redeploy_gap', _INITIAL_REDEPLOY_GAP_SECONDS))
        if gap > 0:
            logger.info("Initial deployment finished — waiting %.1fs before leftover troop sweep...", gap)
            if self._wait_step(ev, gap):
                return
        self.recheck_and_deploy_remaining(ev)
        self.trigger_pending_abilities(ev)



class TroopSpamStrategy(AttackStrategy):
    
    def __init__(self, input_service, vision_service, config, stop_event, troop_name, duration, status_callback = None, earthquake_method = EARTHQUAKE_METHOD_CURVE, secondary_template = '', secondary_count = 12):
        super().__init__(input_service, vision_service, config, stop_event, earthquake_method = earthquake_method)
        self.troop_name = troop_name
        self.duration = duration
        self.status_callback = status_callback
        self.secondary_template = secondary_template
        self.secondary_count = secondary_count

    
    def execute(self, frame, stop_event = None):
        ev = stop_event or self.stop_event
        frame, _ = self._reward_checkpoint(frame)
        self._sync_frame_size(frame)
        logger.info(f'''Executing {self.troop_name} strategy''')
        roi = self._deploy_bar_region(frame)
        (tx, ty) = self._find_troop_template(frame, f'''{self.troop_name}.png''', region = roi)
        if tx is None:
            msg = f'''Troop {self.troop_name} not found or already deployed!'''
            logger.warning(msg)
            if self.status_callback:
                self.status_callback(msg)
            return False
        self.input.click(tx, ty, pause = 0.25, rand = False)
        if self._wait_step(ev, 0.15):
            return True

        zone_sets = _load_deploy_zones()
        if zone_sets:
            # Custom zone deploy: pick one set at random, click each of its 5 zones.
            chosen = random.choice(zone_sets)
            (fw, fh) = (frame.shape[1], frame.shape[0])
            ref_w = self.config.ref_width
            ref_h = self.config.ref_height
            sx = fw / ref_w
            sy = fh / ref_h
            logger.info('Custom deploy: using zone set %d', zone_sets.index(chosen) + 1)
            try:
                for (rx, ry) in chosen:
                    if ev and ev.is_set():
                        return True
                    px = int(round(rx * sx)) + random.randint(-8, 8)
                    py = int(round(ry * sy)) + random.randint(-8, 8)
                    px, py = self._clamp_playable_point(px, py, fw, fh, x_pad=0.03, y_min=0.05, y_max=0.74)
                    fresh, handled = self._reward_checkpoint(selected=f'{self.troop_name}.png')
                    if handled and fresh is None:
                        break
                    self.input.click_at(px, py, rand=False)
                    self._notify_tracker_drop(px, py, kind='troop', label=self.troop_name)
                    if self._wait_step(ev, random.uniform(0.15, 0.35)):
                        return True
            except (InterruptedError, RuntimeError):
                return True
            if ev and ev.is_set():
                return True
            self._finish_deploy_sequence(frame, ev)
            return True

        # Original drag deploy (runs when deploy_zones.json doesn't exist).
        corners = [
            'top',
            'right',
            'bottom',
            'left']
        if self.config.aspect_key == ASPECT_16_9:
            start_idx = random.choice([
                1,
                3])
        else:
            start_idx = random.choice([
                0,
                1,
                3])
        direction = random.choice([
            1,
            -1])
        ordered_corners = []
        for i in range(5):
            idx = (start_idx + i * direction) % 4
            ordered_corners.append(corners[idx])
        start_corner = ordered_corners[0]
        (curr_x, curr_y) = self._safe_drag_corner_point(start_corner, frame)
        self.input.mouse_down(curr_x, curr_y)
        self._notify_tracker_drop(curr_x, curr_y, kind='troop', label=self.troop_name)
        if ev and ev.wait(0.65):
            self.input.mouse_up(curr_x, curr_y)
            return True
        try:
            total_duration = self.duration
            segment_duration = total_duration / 4
            for i in range(len(ordered_corners) - 1):
                if ev and ev.is_set():
                    break  # [recovered: decompiler dropped this break]
                fresh, handled = self._reward_checkpoint(selected=f'{self.troop_name}.png')
                if handled:
                    if fresh is None:
                        break
                    self.input.mouse_down(curr_x, curr_y)
                next_c = ordered_corners[i + 1]
                (target_x, target_y) = self._safe_drag_corner_point(next_c, frame)
                duration = random.uniform(segment_duration * 0.9, segment_duration * 1.1)
                self.input.human_move(curr_x, curr_y, target_x, target_y, duration = duration)
                self._notify_tracker_drop((curr_x + target_x) // 2, (curr_y + target_y) // 2, kind='troop', label=self.troop_name)
                self._notify_tracker_drop(target_x, target_y, kind='troop', label=self.troop_name)
                curr_y = target_y
                curr_x = target_x
            self.input.mouse_up(curr_x, curr_y)
            if ev and ev.is_set():
                return True
            self._finish_deploy_sequence(frame, ev)
            return True
        finally:
            self.input.mouse_up(curr_x, curr_y)




class EdragStrategy(AttackStrategy):
    
    def __init__(self, input_service, vision_service, config, stop_event, status_callback = None, earthquake_method = EARTHQUAKE_METHOD_CURVE, secondary_template = '', secondary_count = 12):
        super().__init__(input_service, vision_service, config, stop_event, earthquake_method = earthquake_method)
        self.status_callback = status_callback
        self.secondary_template = secondary_template
        self.secondary_count = secondary_count
        self.troop_name = 'edrag'

    
    def execute(self, frame, stop_event = None):
        ev = stop_event or self.stop_event
        self._sync_frame_size(frame)
        logger.info('Executing edrag strategy')
        if not self._deploy_diamond_perimeter_troop(frame, 'edrag.png', ev):
            msg = 'Troop edrag not found!'
            logger.warning(msg)
            if self.status_callback:
                self.status_callback(msg)
            return False
        if ev and ev.is_set():
            return True
        self._finish_deploy_sequence(frame, ev)
        return True


class CustomArmyStrategy(AttackStrategy):
    '''Dynamic multi-troop attack strategy driven by custom user strategy configuration.'''

    def __init__(self, input_service, vision_service, config, stop_event, strategy_data, status_callback = None, earthquake_method = EARTHQUAKE_METHOD_CURVE):
        super().__init__(input_service, vision_service, config, stop_event, earthquake_method = earthquake_method)
        self.strategy_data = strategy_data
        self.status_callback = status_callback

    def _find_troop_icon(self, frame, troop_conf):
        """Find active troop icon on the deployment bar with multi-threshold fallback, ignoring depleted cards."""
        roi = self._deploy_bar_region(frame)
        template = troop_conf.get('template', '')
        is_custom = troop_conf.get('is_custom_image', False)
        return self._find_troop_template(frame, template, is_custom=is_custom, region=roi, check_active=True)

    def _resolve_custom_deployment_points(self, frame, chosen: dict) -> List[Tuple[int, int]]:
        """Scale and order user-drawn custom deployment lines & click points for the active capture size."""
        (fh, fw) = frame.shape[:2]
        battle_points: List[Tuple[int, int]] = []
        ref_w = float(chosen.get('ref_width', 1288) or 1288)
        ref_h = float(chosen.get('ref_height', 725) or 725)

        lines_cfg = chosen.get('lines', [])
        if lines_cfg:
            for line_data in lines_cfg:
                st = line_data.get('start', {})
                en = line_data.get('end', {})
                p1_x = st.get('nx', st.get('x', 0) / ref_w) * fw
                p1_y = st.get('ny', st.get('y', 0) / ref_h) * fh
                p2_x = en.get('nx', en.get('x', 0) / ref_w) * fw
                p2_y = en.get('ny', en.get('y', 0) / ref_h) * fh

                line_k = int(line_data.get('count', chosen.get('points_per_line', 8)))
                scale_factor = fw / ref_w if ref_w > 0 else 1.0
                spc = float(line_data.get('min_spacing', chosen.get('min_spacing', 40))) * scale_factor
                battle_points.extend(
                    sample_line_points(
                        (p1_x, p1_y),
                        (p2_x, p2_y),
                        count=line_k,
                        min_spacing=spc,
                        existing_points=battle_points,
                    )
                )

            for p in chosen.get('points', []):
                if p.get('source') == 'click':
                    px = int(round(p.get('nx', p.get('x', 0) / ref_w) * fw))
                    py = int(round(p.get('ny', p.get('y', 0) / ref_h) * fh))
                    battle_points.append((px, py))
        else:
            for p in chosen.get('points', []):
                px = int(round(p.get('nx', p.get('x', 0) / ref_w) * fw))
                py = int(round(p.get('ny', p.get('y', 0) / ref_h) * fh))
                battle_points.append((px, py))

        if not battle_points:
            logger.warning("Custom set '%s' has 0 points, using four-edge fallbacks", chosen.get('name'))
            battle_points = [self._random_four_edge_point(frame) for _ in range(10)]

        clamped_pts = [
            (
                max(25, min(fw - 25, int(bx))),
                max(45, min(int(fh * 0.76), int(by))),
            )
            for bx, by in battle_points
        ]

        order_mode = chosen.get('order_mode', 'randomized')
        if order_mode == 'randomized':
            random.shuffle(clamped_pts)
        elif order_mode == 'reverse':
            clamped_pts.reverse()
        return clamped_pts

    def _deploy_single_troop(self, frame, troop_conf, ev):
        troop_name = troop_conf.get('name', 'Custom Troop')
        deploy_style = troop_conf.get('deploy_style', 'four_edge_spam')
        count = int(troop_conf.get('count', 0))
        delay = float(troop_conf.get('delay', 0.15))
        tpl_raw = str(troop_conf.get('template', '') or '')
        troop_label = troop_name if str(troop_name or '').strip().lower() not in ('', 'custom troop', 'troop') else tpl_raw

        logger.info('Deploying troop %s using style %s (count=%d)', troop_name, deploy_style, count)

        tx, ty = self._find_troop_icon(frame, troop_conf)
        if tx is None:
            msg = f"Troop '{troop_name}' not found on deploy bar!"
            logger.warning(msg)
            if self.status_callback:
                self.status_callback(msg)
            return False

        # Select troop
        self.input.click(tx, ty, pause = 0.10, rand = False)
        if ev and ev.wait(0.06):
            return True

        def _check_step_and_card(step_idx: int, cur_frame):
            if step_idx == 0 or (step_idx % 4 == 0):
                fresh_f, handled = self._reward_checkpoint()
                if handled and fresh_f is None:
                    return cur_frame, True
                if fresh_f is not None:
                    cur_frame = fresh_f
                    if step_idx >= 2 and self._is_card_greyed_out(cur_frame, tx, ty):
                        logger.debug("Troop '%s' card depleted after %d tap(s)", troop_name, step_idx)
                        return cur_frame, True
            return cur_frame, False

        if deploy_style == 'diamond_perimeter':
            tap_count = count if count > 0 else 18
            for step_i in range(tap_count):
                if ev and ev.is_set():
                    return True
                frame, stop_loop = _check_step_and_card(step_i, frame)
                if stop_loop:
                    break
                px, py = self._random_diamond_perimeter_point(frame)
                self.input.click(px, py, pause = max(0.05, delay), rand = False)
                self._notify_tracker_drop(px, py, kind='troop', label=troop_label)

        elif deploy_style == 'custom_zones':
            zone_sets = _load_deploy_zones()
            tap_count = count if count > 0 else 25
            if zone_sets:
                chosen = random.choice(zone_sets)
                (fw, fh) = (frame.shape[1], frame.shape[0])
                sx = fw / self.config.ref_width
                sy = fh / self.config.ref_height
                for i in range(tap_count):
                    if ev and ev.is_set():
                        return True
                    frame, stop_loop = _check_step_and_card(i, frame)
                    if stop_loop:
                        break
                    rx, ry = chosen[i % len(chosen)]
                    px = max(40, min(fw - 40, int(round(rx * sx)) + random.randint(-12, 12)))
                    py = max(60, min(int(fh * 0.78), int(round(ry * sy)) + random.randint(-12, 12)))
                    self.input.click_at(px, py, rand=False)
                    self._notify_tracker_drop(px, py, kind='troop', label=troop_label)
                    if ev:
                        ev.wait(max(0.05, delay))
                    else:
                        time.sleep(max(0.05, delay))
            else:
                for step_i in range(tap_count):
                    if ev and ev.is_set():
                        return True
                    frame, stop_loop = _check_step_and_card(step_i, frame)
                    if stop_loop:
                        break
                    px, py = self._random_four_edge_point(frame)
                    self.input.click(px, py, pause = max(0.05, delay), rand = False)
                    self._notify_tracker_drop(px, py, kind='troop', label=troop_label)

        elif deploy_style == 'corner_focus':
            tap_count = count if count > 0 else 20
            (fh, fw) = frame.shape[:2]
            corner_spots = [
                (int(fw * 0.16), int(fh * 0.46)), # Left side
                (int(fw * 0.84), int(fh * 0.46)), # Right side
                (int(fw * 0.35), int(fh * 0.22)), # Top-Left
                (int(fw * 0.65), int(fh * 0.22)), # Top-Right
            ]
            base_x, base_y = random.choice(corner_spots)
            for step_i in range(tap_count):
                if ev and ev.is_set():
                    return True
                frame, stop_loop = _check_step_and_card(step_i, frame)
                if stop_loop:
                    break
                cx = max(40, min(fw - 40, base_x + random.randint(-40, 40)))
                cy = max(60, min(int(fh * 0.78), base_y + random.randint(-40, 40)))
                self.input.click(cx, cy, pause = max(0.05, delay), rand = False)
                self._notify_tracker_drop(cx, cy, kind='troop', label=troop_label)

        elif deploy_style == 'custom_deployment':
            custom_sets = self.strategy_data.get('custom_deployments', [])
            valid_sets = [s for s in custom_sets if (s.get('points') or s.get('lines'))]
            if not valid_sets:
                logger.warning("No custom deployment sets configured; falling back to four-edge spam")
                tap_count = count if count > 0 else 30
                for step_i in range(tap_count):
                    if ev and ev.is_set():
                        return True
                    frame, stop_loop = _check_step_and_card(step_i, frame)
                    if stop_loop:
                        break
                    px, py = self._random_four_edge_point(frame)
                    self.input.click(px, py, pause = max(0.05, delay), rand = False)
                    self._notify_tracker_drop(px, py, kind='troop', label=troop_label)
            else:
                chosen = random.choice(valid_sets)
                (fh, fw) = frame.shape[:2]
                logger.info(
                    "Custom Deployment: executing '%s' (out of %d sets) on resolution %dx%d",
                    chosen.get('name', 'Custom Set'), len(valid_sets), fw, fh
                )
                clamped_pts = self._resolve_custom_deployment_points(frame, chosen)

                delay_mode = chosen.get('delay_mode', 'random')
                min_d = float(chosen.get('min_delay', 0.08))
                max_d = float(chosen.get('max_delay', 0.22))
                if min_d > max_d:
                    min_d, max_d = max_d, min_d
                custom_d = float(chosen.get('custom_delay', delay))

                tap_count = count if count > 0 else len(clamped_pts)

                for i in range(tap_count):
                    if ev and ev.is_set():
                        return True
                    frame, stop_loop = _check_step_and_card(i, frame)
                    if stop_loop:
                        break

                    pt_x, pt_y = clamped_pts[i % len(clamped_pts)]
                    tap_x = max(20, min(fw - 20, pt_x + random.randint(-4, 4)))
                    tap_y = max(40, min(int(fh * 0.76), pt_y + random.randint(-4, 4)))

                    self.input.click_at(tap_x, tap_y, rand=False)
                    self._notify_tracker_drop(tap_x, tap_y, kind='troop', label=troop_label)

                    if delay_mode == 'random':
                        step_delay = random.uniform(min_d, max_d)
                    else:
                        step_delay = max(0.04, custom_d)

                    if ev:
                        if ev.wait(step_delay):
                            return True
                    else:
                        time.sleep(step_delay)

        else:
            # Default 'four_edge_spam' (rapid taps distributed evenly across all 4 edges)
            tap_count = count if count > 0 else 30
            for step_i in range(tap_count):
                if ev and ev.is_set():
                    return True
                frame, stop_loop = _check_step_and_card(step_i, frame)
                if stop_loop:
                    break
                px, py = self._random_four_edge_point(frame)
                self.input.click(px, py, pause = max(0.05, delay), rand = False)
                self._notify_tracker_drop(px, py, kind='troop', label=troop_label)

        return True

    def deploy_spells(self, frame):
        """Deploy custom spells (linked to random distinct UnitTrackers, custom paths, or core spread)."""
        custom_spells = self.strategy_data.get('spells') if isinstance(self.strategy_data, dict) else None
        if not isinstance(custom_spells, list) or not custom_spells:
            return super().deploy_spells(frame)

        ev = self.stop_event
        frame, _ = self._reward_checkpoint(frame)
        self._sync_frame_size(frame)
        self._ensure_spell_tracking_state()

        for spell_conf in custom_spells:
            if ev and ev.is_set():
                return None
            tmpl = spell_conf.get('template', '')
            if not tmpl:
                continue
            is_custom = bool(spell_conf.get('is_custom_image', False))
            style = spell_conf.get('deploy_style', 'lead_inward')
            if style == 'deploy_on_trackers':
                style = 'lead_inward'
            count = int(spell_conf.get('count', 0))
            initial_delay = max(0.0, float(spell_conf.get('initial_delay', 2.0)))
            between_delay = max(0.1, float(spell_conf.get('delay', 1.2)))
            spell_name = spell_conf.get('name', 'Spell')

            roi = self._deploy_bar_region(frame)
            sx, sy = self._find_troop_template(frame, tmpl, is_custom=is_custom, region=roi, check_active=True)
            if sx is None:
                logger.debug("Custom spell '%s' not found or depleted on deploy bar — skipping", spell_name)
                continue

            if initial_delay > 0:
                if self._wait_step(ev, initial_delay):
                    return None
                live = self.input.window_service.screenshot()
                if live is not None:
                    frame = live
                    self._sync_frame_size(frame)
                    roi = self._deploy_bar_region(frame)
                    nx, ny = self._find_troop_template(frame, tmpl, is_custom=is_custom, region=roi, check_active=True)
                    if nx is None:
                        continue
                    sx, sy = nx, ny

            # Click the spell card ONCE to select it
            self.input.click(sx, sy, pause=0.14, rand=False)
            max_drops = count if count > 0 else 11
            (fh, fw) = frame.shape[:2]
            min_sep = float(self._min_spell_separation_px(frame))

            fixed_points = self._build_spell_points_for_style(frame, style)

            dropped_here = 0
            for drop_idx in range(max_drops):
                if ev and ev.is_set():
                    return None

                if drop_idx > 0:
                    fresh, handled = self._reward_checkpoint(selected=tmpl, selected_scale_template=not is_custom)
                    if handled and fresh is None:
                        break
                    if fresh is None:
                        fresh = self.input.window_service.screenshot()
                    if fresh is not None:
                        frame = fresh
                        self._sync_frame_size(frame)
                        (fh, fw) = frame.shape[:2]
                        min_sep = float(self._min_spell_separation_px(frame))
                        if handled or count == 0:
                            nx, ny = self._find_troop_template(
                                frame, tmpl, is_custom=is_custom, region=self._deploy_bar_region(frame), check_active=True
                            )
                            if nx is not None:
                                sx, sy = nx, ny
                            elif self._is_card_greyed_out(frame, sx, sy):
                                logger.debug("Custom spell '%s' depleted after %d drop(s)", spell_name, dropped_here)
                                break
                            elif count == 0:
                                logger.debug("Custom spell '%s' slot disappeared after %d drop(s)", spell_name, dropped_here)
                                break
                        elif self._is_card_greyed_out(frame, sx, sy):
                            logger.debug("Custom spell '%s' depleted after %d drop(s)", spell_name, dropped_here)
                            break

                target_pt: Optional[Tuple[int, int]] = None

                if fixed_points:
                    for cand in fixed_points:
                        if all(math.hypot(cand[0] - ex, cand[1] - ey) >= min_sep for ex, ey in self._dropped_spell_points):
                            target_pt = cand
                            break
                    if target_pt is None and style != 'core_curve':
                        cand = fixed_points[drop_idx % len(fixed_points)]
                        if all(math.hypot(cand[0] - ex, cand[1] - ey) >= (min_sep * 0.70) for ex, ey in self._dropped_spell_points):
                            target_pt = cand

                if target_pt is None:
                    target_pt = self._pick_separated_core_point(frame, min_sep)

                if target_pt is None:
                    logger.info(
                        "Spell '%s': no distinct non-overlapping target left (%d dropped) — avoiding stack",
                        spell_name, dropped_here,
                    )
                    break

                # Strictly click ONCE per spell deployment
                self.input.click_at(target_pt[0], target_pt[1], rand=False)
                self._record_spell_drop(target_pt)
                dropped_here += 1

                if drop_idx + 1 < max_drops and between_delay > 0:
                    if self._wait_step(ev, between_delay):
                        return None
        return None

    def execute(self, frame, stop_event = None):
        ev = stop_event or self.stop_event
        self._sync_frame_size(frame)
        name = self.strategy_data.get('name', 'Custom Army')
        logger.info('Executing custom strategy: %s', name)
        if self.status_callback:
            self.status_callback(f"Deploying: {name}")

        troops = self.strategy_data.get('troops', [])
        deployed_any = False

        for idx, troop in enumerate(troops):
            if ev and ev.is_set():
                return True
            if idx > 0:
                fresh = self.input.window_service.screenshot()
                if fresh is not None:
                    frame = fresh
                    self._sync_frame_size(frame)

            ok = self._deploy_single_troop(frame, troop, ev)
            if ok:
                deployed_any = True
            if ev and ev.wait(0.10):
                return True

        if not deployed_any and troops:
            msg = f"No troops from custom strategy '{name}' could be found!"
            logger.warning(msg)
            if self.status_callback:
                self.status_callback(msg)
            return False

        heroes_on = bool(self.strategy_data.get('deploy_heroes', True))
        spells_on = bool(self.strategy_data.get('deploy_spells', True))
        self._finish_deploy_sequence(
            frame,
            ev,
            deploy_secondary=False,
            deploy_golden=heroes_on,
            deploy_heroes_flag=heroes_on,
            deploy_spells_flag=spells_on,
        )
        return True
