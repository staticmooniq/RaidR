"""Offline, zero-API-key stuck-screen recovery engine using OpenCV UI detection + bundled Tesseract OCR."""
from dataclasses import dataclass
import random
import re
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple
import cv2
import numpy as np

from app.utils.common import get_template_path
from app.utils.logger import setup_logger

logger = setup_logger('StuckBrain')

_DEFAULT_STUCK_TRIGGER_SECONDS = 15.0
_DEFAULT_CHEST_MAX_TAPS = 28
_CHEST_TIMEOUT_SECONDS = 25.0
_RELOAD_GRACE_SECONDS = 180.0
_HASH_SAME_MAD_THRESHOLD = 4.5  # max mean pixel delta on 16x16 gray hash to treat screen as unchanged

_HOME_INDICATORS = ('attack.png', 'buildbtn.png')
_KNOWN_SAFE_TEMPLATES = (
    'claim_btn.png',
    'chestclaim.png',
    'chestcontinue.png',
    'returnhome.png',
    'returnhome2.png',
    'breturnhome.png',
    'breturnhome1920.png',
    'okay.png',
    'wallokay.png',
    'dailyreward_x.png',
    'needgold_x.png',
    'bbdialogclose.png',
    'bbpanelclose.png',
    'exit.png',
    'surrender.png',
    'endbattle.png',
)

_REWARD_PHRASES = (
    'claim reward',
    'open chest',
    'tap to open',
    'claim',
    'collect',
    'continue',
    'open',
)
_RETURN_PHRASES = ('return home', 'end battle')
_DISMISS_PHRASES = ('okay', 'ok', 'got it', 'close', 'back', 'skip', 'later', 'no thanks', 'dismiss')
_CHEST_CONTEXT_WORDS = ('chest', 'reward', 'tap', 'open', 'common', 'rare', 'epic', 'legendary', 'bonus')

_FORBIDDEN_WORDS = (
    'gem',
    'gems',
    'buy',
    'purchase',
    'shop',
    'offer',
    'finish',
    'boost',
    'bundle',
    'store',
    'supercell',
    'switch',
    'delete',
    'logout',
    'log out',
    'link',
    'upgrade',
    'confirm',
    'surrender',
    'quit',
)
_CURRENCY_RE = re.compile(r'[$€£₹]|(?<!\w)rs\.?(?!\w)|(?<!\d)\d+[.,]\d{2}(?!\d)', re.I)

# HSV bounds for CoC high-chroma UI pill buttons: (kind, [(lo_hsv, hi_hsv), ...])
_PILL_COLOR_SPECS = (
    ('green', ((np.array([34, 115, 115]), np.array([86, 255, 255])),)),
    ('gold', ((np.array([12, 120, 125]), np.array([33, 255, 255])),)),
    ('blue', ((np.array([92, 110, 105]), np.array([128, 255, 255])),)),
)


@dataclass
class ScreenCandidate:
    """One actionable UI target discovered visually and/or via OCR."""
    center: Tuple[int, int]
    bbox: Tuple[int, int, int, int]
    kind: str       # 'return_text', 'reward_text', 'dismiss_text', 'close_x', 'pill_green', 'pill_gold', 'pill_blue'
    label: str
    score: float
    source: str     # 'template', 'ocr', 'vision'


class StuckScreenBrain:
    """Zero-overhead recovery brain that only wakes up after prolonged stalls to see, reason, and act."""

    def __init__(
        self,
        window_service,
        input_service,
        vision_service,
        config,
        stop_event,
        *,
        stuck_trigger_seconds: float = _DEFAULT_STUCK_TRIGGER_SECONDS,
    ):
        self.window = window_service
        self.input = input_service
        self.vision = vision_service
        self.config = config
        self.stop_event = stop_event
        self.stuck_trigger_seconds = float(stuck_trigger_seconds)
        self._last_progress_mono = time.monotonic()
        self._reload_first_seen: Optional[float] = None
        self._tried_buckets: Dict[Tuple[int, int], int] = {}

    def mark_progress(self) -> None:
        """Reset stall tracking and short-term failed-click memory after healthy progress."""
        self._last_progress_mono = time.monotonic()
        self._reload_first_seen = None
        self._tried_buckets.clear()

    def elapsed_without_progress(self) -> float:
        return max(0.0, time.monotonic() - self._last_progress_mono)

    def is_stuck(self, threshold_seconds: Optional[float] = None) -> bool:
        limit = self.stuck_trigger_seconds if threshold_seconds is None else float(threshold_seconds)
        return self.elapsed_without_progress() >= limit

    @staticmethod
    def _frame_signature(frame) -> Optional[np.ndarray]:
        """Return a tiny 16x16 uint8 grayscale hash (256 bytes) for screen-change checks."""
        if frame is None or getattr(frame, 'size', 0) == 0:
            return None
        if len(frame.shape) >= 3:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        else:
            gray = frame
        return cv2.resize(gray, (16, 16), interpolation=cv2.INTER_AREA)

    @staticmethod
    def _frames_similar(sig_a: Optional[np.ndarray], sig_b: Optional[np.ndarray]) -> bool:
        if sig_a is None or sig_b is None:
            return False
        delta = float(np.mean(np.abs(sig_a.astype(np.int16) - sig_b.astype(np.int16))))
        return delta <= _HASH_SAME_MAD_THRESHOLD

    @staticmethod
    def _coord_valid(pt) -> bool:
        return bool(
            pt is not None
            and isinstance(pt, (tuple, list))
            and len(pt) >= 2
            and isinstance(pt[0], (int, float))
            and not isinstance(pt[0], bool)
            and isinstance(pt[1], (int, float))
            and not isinstance(pt[1], bool)
        )

    def _find_tpl(self, frame, template_name: str, *, threshold: Optional[float] = None) -> Optional[Tuple[int, int]]:
        try:
            path = get_template_path(template_name)
            if not path.is_file():
                return None
        except Exception:
            return None
        try:
            kwargs = {'threshold': threshold} if threshold is not None else {}
            pt = self.vision.find_template(frame, template_name, **kwargs)
        except TypeError:
            pt = self.vision.find_template(frame, template_name)
        except Exception:
            return None
        if self._coord_valid(pt):
            return (int(pt[0]), int(pt[1]))
        return None

    def _is_at_home_village_or_builder(self, frame) -> bool:
        if frame is None:
            return False
        for tpl in _HOME_INDICATORS:
            if self._find_tpl(frame, tpl) is not None:
                return True
        return False

    @staticmethod
    def _bucket_key(pt: Tuple[int, int], fw: int, fh: int) -> Tuple[int, int]:
        step_x = max(20, int(fw * 0.025))
        step_y = max(20, int(fh * 0.035))
        return (int(pt[0]) // step_x, int(pt[1]) // step_y)

    @staticmethod
    def _normalize_text(text: str) -> str:
        cleaned = re.sub(r'[^a-z0-9$€£₹.\s]+', ' ', (text or '').lower())
        return re.sub(r'\s+', ' ', cleaned).strip()

    def _is_text_forbidden(self, text: str) -> bool:
        norm = self._normalize_text(text)
        if not norm:
            return False
        if _CURRENCY_RE.search(text or ''):
            return True
        for bad in _FORBIDDEN_WORDS:
            if bad == 'gem' or bad == 'gems':
                if re.search(r'\bgems?\b', norm):
                    return True
            elif bad in norm:
                return True
        return False

    @staticmethod
    def _group_ocr_lines(words: Sequence) -> List[Tuple[str, Tuple[int, int, int, int]]]:
        """Group OCR word boxes along the same row and horizontal proximity into readable button phrases."""
        valid = [w for w in (words or []) if getattr(w, 'text', '').strip()]
        if not valid:
            return []
        ordered = sorted(valid, key=lambda w: (int(w.top), int(w.left)))
        lines: List[List] = []
        for word in ordered:
            cy = int(word.top) + int(word.height) // 2
            placed = False
            for line in lines:
                ref = line[-1]
                ref_cy = int(ref.top) + int(ref.height) // 2
                y_tol = max(12, int(max(word.height, ref.height) * 0.65))
                if abs(cy - ref_cy) <= y_tol:
                    line.append(word)
                    placed = True
                    break
            if not placed:
                lines.append([word])

        phrases: List[Tuple[str, Tuple[int, int, int, int]]] = []
        for line in lines:
            line.sort(key=lambda w: int(w.left))
            cur_group = [line[0]]
            for w in line[1:]:
                prev = cur_group[-1]
                gap_x = int(w.left) - (int(prev.left) + int(prev.width))
                max_gap = max(24, int(max(prev.height, w.height) * 1.9))
                if gap_x <= max_gap:
                    cur_group.append(w)
                else:
                    phrases.append(StuckScreenBrain._merge_group(cur_group))
                    cur_group = [w]
            phrases.append(StuckScreenBrain._merge_group(cur_group))
        return phrases

    @staticmethod
    def _merge_group(group: Sequence) -> Tuple[str, Tuple[int, int, int, int]]:
        text = ' '.join(w.text.strip() for w in group).strip()
        x1 = min(int(w.left) for w in group)
        y1 = min(int(w.top) for w in group)
        x2 = max(int(w.left) + int(w.width) for w in group)
        y2 = max(int(w.top) + int(w.height) for w in group)
        return text, (x1, y1, max(1, x2 - x1), max(1, y2 - y1))

    @staticmethod
    def _boxes_overlap_or_near(
        box_a: Tuple[int, int, int, int],
        box_b: Tuple[int, int, int, int],
        *,
        pad_x: int = 16,
        pad_y: int = 12,
    ) -> bool:
        ax, ay, aw, ah = box_a
        bx, by, bw, bh = box_b
        return not (
            ax + aw + pad_x < bx
            or bx + bw + pad_x < ax
            or ay + ah + pad_y < by
            or by + bh + pad_y < ay
        )

    def _detect_color_pills_and_close_x(
        self, frame
    ) -> Tuple[List[Tuple[str, Tuple[int, int, int, int]]], List[Tuple[int, int, int, int]]]:
        """Locate CoC pill buttons (green/gold/blue) and compact red modal [X] corners cleanly via HSV contours."""
        fh, fw = frame.shape[:2]
        if fh < 60 or fw < 80:
            return [], []

        scale = min(1.0, 640.0 / float(fw))
        sw = max(1, int(round(fw * scale)))
        sh = max(1, int(round(fh * scale)))
        small = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1.0 else frame
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        inv = 1.0 / scale

        pills: List[Tuple[str, Tuple[int, int, int, int]]] = []
        min_pill_w = max(22, int(sw * 0.05))
        min_pill_h = max(12, int(sh * 0.032))
        max_pill_w = int(sw * 0.45)
        max_pill_h = int(sh * 0.22)
        kernel = np.ones((3, 3), np.uint8)

        for kind, ranges in _PILL_COLOR_SPECS:
            mask = np.zeros((sh, sw), dtype=np.uint8)
            for lo, hi in ranges:
                mask = cv2.bitwise_or(mask, cv2.inRange(hsv, lo, hi))
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                x, y, w, h = cv2.boundingRect(cnt)
                if w < min_pill_w or h < min_pill_h or w > max_pill_w or h > max_pill_h:
                    continue
                if w < int(h * 1.15):
                    continue
                area = cv2.contourArea(cnt)
                if area / float(w * h) < 0.65:
                    continue
                pills.append((
                    kind,
                    (int(round(x * inv)), int(round(y * inv)), int(round(w * inv)), int(round(h * inv))),
                ))

        close_xs: List[Tuple[int, int, int, int]] = []
        red_lo = cv2.bitwise_or(
            cv2.inRange(hsv, np.array([0, 105, 95]), np.array([10, 255, 255])),
            cv2.inRange(hsv, np.array([168, 105, 95]), np.array([180, 255, 255])),
        )
        red_mask = cv2.morphologyEx(red_lo, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(red_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_x_sz = max(10, int(sh * 0.024))
        max_x_sz = int(sh * 0.13)
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            if w < min_x_sz or h < min_x_sz or w > max_x_sz or h > max_x_sz:
                continue
            aspect = w / float(h)
            if aspect < 0.55 or aspect > 1.75:
                continue
            # Modal close buttons live in upper or right half, away from bottom unit bar
            if y > int(sh * 0.65):
                continue
            area = cv2.contourArea(cnt)
            if area / float(w * h) < 0.45:
                continue
            close_xs.append((
                int(round(x * inv)),
                int(round(y * inv)),
                int(round(w * inv)),
                int(round(h * inv)),
            ))

        return pills, close_xs

    def _read_screen_phrases(self, frame) -> List[Tuple[str, Tuple[int, int, int, int]]]:
        """Run fast OCR across white UI labels (plus dark labels if needed) only when stuck."""
        if not callable(getattr(self.vision, 'find_words_ocr', None)):
            return []
        try:
            words_white = self.vision.find_words_ocr(
                frame,
                min_confidence=25,
                preprocess=True,
                white_text=True,
                brightness_floor=185,
                tesseract_config='--psm 11',
            )
            phrases = self._group_ocr_lines(words_white)
            if not phrases:
                words_dark = self.vision.find_words_ocr(
                    frame,
                    min_confidence=30,
                    preprocess=True,
                    white_text=False,
                    tesseract_config='--psm 11',
                )
                phrases = self._group_ocr_lines(words_dark)
            return phrases
        except Exception:
            logger.debug('StuckBrain OCR read failed', exc_info=True)
            return []

    def _score_phrase_intent(self, text: str) -> Tuple[Optional[str], float]:
        norm = self._normalize_text(text)
        if not norm or self._is_text_forbidden(norm):
            return None, -1.0
        for p in _RETURN_PHRASES:
            if p in norm:
                return 'return_text', 100.0
        for p in _REWARD_PHRASES:
            if p == 'open' or p == 'claim':
                if re.search(rf'\b{re.escape(p)}\b', norm):
                    return 'reward_text', 95.0
            elif p in norm:
                return 'reward_text', 96.0
        for p in _DISMISS_PHRASES:
            if len(p) <= 4:
                if re.search(rf'\b{re.escape(p)}\b', norm):
                    return 'dismiss_text', 82.0
            elif p in norm:
                return 'dismiss_text', 82.0
        return None, 0.0

    def _screen_looks_like_reload_dialog(self, frame, phrases: Sequence[Tuple[str, Tuple[int, int, int, int]]]) -> Optional[Tuple[int, int]]:
        """Detect connection-lost/another-device modal so we honor reload grace timeout safely."""
        tpl_pt = self._find_tpl(frame, 'reload.png')
        joined = ' '.join(self._normalize_text(t) for t, _ in phrases)
        has_conn_words = (
            'connection lost' in joined
            or 'another device' in joined
            or 'try again' in joined
            or 'reconnect' in joined
        )
        if tpl_pt is not None:
            return tpl_pt
        if has_conn_words:
            for t, box in phrases:
                nt = self._normalize_text(t)
                if 'reload' in nt or 'try again' in nt:
                    return (box[0] + box[2] // 2, box[1] + box[3] // 2)
        return None

    def _screen_is_chest_context(self, phrases: Sequence[Tuple[str, Tuple[int, int, int, int]]]) -> bool:
        joined = ' '.join(self._normalize_text(t) for t, _ in phrases)
        return any(re.search(rf'\b{w}\b', joined) for w in _CHEST_CONTEXT_WORDS)

    def _build_candidates(
        self,
        frame,
        phrases: Sequence[Tuple[str, Tuple[int, int, int, int]]],
    ) -> List[ScreenCandidate]:
        """Combine template hits, OCR intents, HSV pill buttons, and red [X] corners with safety filtering."""
        fh, fw = frame.shape[:2]
        candidates: List[ScreenCandidate] = []

        # 1. Exact known safe templates first (except reload.png which uses grace window)
        for tpl in _KNOWN_SAFE_TEMPLATES:
            pt = self._find_tpl(frame, tpl)
            if pt is not None:
                kind = 'reward_text' if tpl in ('claim_btn.png', 'chestclaim.png', 'chestcontinue.png') else 'dismiss_text'
                if tpl in ('returnhome.png', 'returnhome2.png', 'breturnhome.png', 'breturnhome1920.png'):
                    kind = 'return_text'
                candidates.append(ScreenCandidate(
                    center=pt,
                    bbox=(pt[0] - 25, pt[1] - 18, 50, 36),
                    kind=kind,
                    label=tpl,
                    score=105.0 if kind in ('return_text', 'reward_text') else 92.0,
                    source='template',
                ))

        # 2. Visual OpenCV button pills + red [X] close icons
        pills, close_xs = self._detect_color_pills_and_close_x(frame)

        forbidden_boxes = [box for txt, box in phrases if self._is_text_forbidden(txt)]

        def _near_forbidden(box: Tuple[int, int, int, int], *, pad_x: int = 20, pad_y: int = 8) -> bool:
            return any(self._boxes_overlap_or_near(box, fbox, pad_x=pad_x, pad_y=pad_y) for fbox in forbidden_boxes)

        for cx, cy, cw, ch in close_xs:
            center = (cx + cw // 2, cy + ch // 2)
            # Upper-right close icons score higher than arbitrary lower-left red shapes
            score = 68.0 if cx >= int(fw * 0.48) else 56.0
            candidates.append(ScreenCandidate(
                center=center,
                bbox=(cx, cy, cw, ch),
                kind='close_x',
                label='close_x',
                score=score,
                source='vision',
            ))

        matched_phrase_idxs = set()
        for kind, pbox in pills:
            if _near_forbidden(pbox, pad_x=18, pad_y=6):
                continue
            overlapping_texts: List[str] = []
            for idx, (txt, tbox) in enumerate(phrases):
                if self._boxes_overlap_or_near(pbox, tbox, pad_x=18, pad_y=12):
                    overlapping_texts.append(txt)
                    matched_phrase_idxs.add(idx)
            combined_label = ' '.join(overlapping_texts).strip()
            center = (pbox[0] + pbox[2] // 2, pbox[1] + pbox[3] // 2)
            if combined_label:
                intent_kind, intent_score = self._score_phrase_intent(combined_label)
                if intent_kind is None and intent_score < 0:
                    continue
                if intent_kind is not None:
                    candidates.append(ScreenCandidate(
                        center=center,
                        bbox=pbox,
                        kind=intent_kind,
                        label=combined_label,
                        score=intent_score + (4.0 if kind == 'green' else 2.0),
                        source='ocr+vision',
                    ))
                    continue
            # Unlabeled fallback pill requires wider clearance from gem/buy labels so shop offers aren't clicked
            if _near_forbidden(pbox, pad_x=55, pad_y=32):
                continue
            base_score = {'green': 52.0, 'gold': 48.0, 'blue': 44.0}.get(kind, 40.0)
            # Avoid accidentally clicking home village corners/shop icon at bottom corners
            if center[1] > int(fh * 0.88) and (center[0] < int(fw * 0.16) or center[0] > int(fw * 0.84)):
                continue
            candidates.append(ScreenCandidate(
                center=center,
                bbox=pbox,
                kind=f'pill_{kind}',
                label=combined_label or f'pill_{kind}',
                score=base_score,
                source='vision',
            ))

        # 3. Standalone OCR actionable phrases not wrapped by a detected HSV pill
        for idx, (txt, tbox) in enumerate(phrases):
            if idx in matched_phrase_idxs:
                continue
            if _near_forbidden(tbox, pad_x=22, pad_y=8):
                continue
            intent_kind, intent_score = self._score_phrase_intent(txt)
            if intent_kind is not None:
                center = (tbox[0] + tbox[2] // 2, tbox[1] + tbox[3] // 2)
                candidates.append(ScreenCandidate(
                    center=center,
                    bbox=tbox,
                    kind=intent_kind,
                    label=txt,
                    score=intent_score,
                    source='ocr',
                ))

        # Apply short-term episode penalty so failed taps are skipped cleanly
        for cand in candidates:
            bkey = self._bucket_key(cand.center, fw, fh)
            fails = self._tried_buckets.get(bkey, 0)
            if fails > 0:
                cand.score -= fails * 45.0

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates

    def _random_chest_tap_point(self, frame) -> Tuple[int, int]:
        fh, fw = frame.shape[:2]
        cx = int(round(fw * 0.52)) + random.randint(-int(fw * 0.06), int(fw * 0.06))
        cy = int(round(fh * 0.50)) + random.randint(-int(fh * 0.06), int(fh * 0.06))
        return (max(20, min(fw - 20, cx)), max(40, min(int(fh * 0.78), cy)))

    def _tap_through_chest_until_resolved(
        self,
        initial_frame,
        *,
        status_callback: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """Click through multi-tap chest opening & reward claim screens until Home or a clean exit appears."""
        logger.info('StuckBrain: reward/chest sequence active — tapping until opened and claimed')
        if status_callback:
            status_callback('StuckBrain: opening chest / claiming reward...')

        deadline = time.monotonic() + _CHEST_TIMEOUT_SECONDS
        stale_taps = 0
        frame = initial_frame

        for tap_idx in range(1, _DEFAULT_CHEST_MAX_TAPS + 1):
            if self.stop_event and self.stop_event.is_set():
                raise InterruptedError('Bot stopped by user')
            if time.monotonic() >= deadline:
                break
            if frame is None:
                frame = self.window.screenshot()
                if frame is None:
                    if self.stop_event.wait(0.35):
                        raise InterruptedError('Bot stopped by user')
                    continue

            sig_before = self._frame_signature(frame)
            fh, fw = frame.shape[:2]
            phrases = self._read_screen_phrases(frame)
            candidates = self._build_candidates(frame, phrases)

            has_reward_overlay = self._screen_is_chest_context(phrases) or any(
                c.kind == 'reward_text' and c.score > 15.0 for c in candidates
            )
            if not has_reward_overlay and self._is_at_home_village_or_builder(frame):
                logger.info('StuckBrain: reward sequence finished — back on home screen')
                self.mark_progress()
                return True

            clicked_reward_btn = False
            for cand in candidates:
                if cand.score <= 15.0:
                    continue
                if cand.kind in ('reward_text', 'return_text', 'dismiss_text', 'pill_green', 'pill_gold'):
                    logger.info(
                        'StuckBrain (chest step %d): clicking %r [%s] at (%d, %d)',
                        tap_idx, cand.label, cand.source, cand.center[0], cand.center[1],
                    )
                    self.input.click(cand.center[0], cand.center[1], pause=0.2, rand=False)
                    clicked_reward_btn = True
                    break

            if not clicked_reward_btn:
                if stale_taps >= 4:
                    close_cand = next((c for c in candidates if c.kind == 'close_x' and c.score > 10.0), None)
                    if close_cand is not None:
                        logger.info('StuckBrain (chest step %d): chest stalled — trying close [X]', tap_idx)
                        self.input.click(close_cand.center[0], close_cand.center[1], pause=0.25, rand=False)
                    else:
                        break
                else:
                    tx, ty = self._random_chest_tap_point(frame)
                    self.input.click_at(tx, ty, rand=False)

            if self.stop_event.wait(0.45):
                raise InterruptedError('Bot stopped by user')

            fresh = self.window.screenshot()
            if fresh is not None:
                sig_after = self._frame_signature(fresh)
                if self._frames_similar(sig_before, sig_after):
                    stale_taps += 1
                    if clicked_reward_btn and candidates:
                        top = candidates[0]
                        bkey = self._bucket_key(top.center, fw, fh)
                        self._tried_buckets[bkey] = self._tried_buckets.get(bkey, 0) + 1
                else:
                    stale_taps = 0
                frame = fresh
            else:
                frame = None

        return self._is_at_home_village_or_builder(self.window.screenshot())

    def _safe_neutral_escape_tap(self, frame, step: int) -> None:
        fh, fw = frame.shape[:2]
        if step % 2 == 1 and self.config is not None:
            try:
                ex, ey = self.config.get_point('empty')
                self.input.click(ex, ey, pause=0.2, rand=False)
                return
            except Exception:
                pass
        # Upper-left neutral grass / dim backdrop spot outside HUD and center modal buttons
        nx, ny = int(round(fw * 0.08)), int(round(fh * 0.20))
        self.input.click(nx, ny, pause=0.2, rand=False)

    def recover(
        self,
        *,
        max_steps: int = 8,
        status_callback: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """See the current stuck screen, reason about safe actions, act, and verify recovery."""
        logger.info('StuckBrain: activated (stalled %.1fs) — inspecting screen...', self.elapsed_without_progress())
        if status_callback:
            status_callback('StuckBrain: analyzing stuck screen...')

        for step in range(1, max_steps + 1):
            if self.stop_event and self.stop_event.is_set():
                raise InterruptedError('Bot stopped by user')

            frame = self.window.screenshot()
            if frame is None:
                if self.stop_event.wait(0.5):
                    raise InterruptedError('Bot stopped by user')
                continue

            if self.config is not None:
                try:
                    self.config.set_target_size_from_frame(frame)
                except Exception:
                    pass

            if self._is_at_home_village_or_builder(frame):
                logger.info('StuckBrain: home screen confirmed at step %d', step)
                self.mark_progress()
                return True

            sig_before = self._frame_signature(frame)
            fh, fw = frame.shape[:2]
            phrases = self._read_screen_phrases(frame)

            # Honor Reload grace window if connection lost / another device dialog is up
            reload_pt = self._screen_looks_like_reload_dialog(frame, phrases)
            if reload_pt is not None:
                now = time.monotonic()
                if self._reload_first_seen is None:
                    self._reload_first_seen = now
                    logger.warning(
                        'StuckBrain: connection-lost dialog detected — waiting %ds grace before Reload',
                        int(_RELOAD_GRACE_SECONDS),
                    )
                    return False
                if now - self._reload_first_seen < _RELOAD_GRACE_SECONDS:
                    return False
                logger.warning('StuckBrain: connection-lost persisted — clicking Reload at (%d, %d)', reload_pt[0], reload_pt[1])
                self.input.click(reload_pt[0], reload_pt[1], pause=1.0, rand=False)
                self._reload_first_seen = None
                self.mark_progress()
                if self.stop_event.wait(5.0):
                    raise InterruptedError('Bot stopped by user')
                continue

            candidates = self._build_candidates(frame, phrases)
            chosen = next((c for c in candidates if c.score > 10.0), None)

            if chosen is not None:
                logger.info(
                    'StuckBrain (step %d/%d): selected %s=%r at (%d, %d) [score=%.1f, source=%s]',
                    step, max_steps, chosen.kind, chosen.label, chosen.center[0], chosen.center[1], chosen.score, chosen.source,
                )
                if status_callback:
                    status_callback(f'StuckBrain: clicking {chosen.label}...')

                if chosen.kind == 'reward_text' or self._screen_is_chest_context(phrases):
                    self.input.click(chosen.center[0], chosen.center[1], pause=0.25, rand=False)
                    if self.stop_event.wait(0.45):
                        raise InterruptedError('Bot stopped by user')
                    fresh = self.window.screenshot()
                    if self._tap_through_chest_until_resolved(fresh, status_callback=status_callback):
                        return True
                    continue

                self.input.click(chosen.center[0], chosen.center[1], pause=0.25, rand=False)
                chosen_bucket = self._bucket_key(chosen.center, fw, fh)
            elif self._screen_is_chest_context(phrases):
                if self._tap_through_chest_until_resolved(frame, status_callback=status_callback):
                    return True
                continue
            else:
                logger.info('StuckBrain (step %d/%d): no clear button candidate — neutral dismiss tap', step, max_steps)
                self._safe_neutral_escape_tap(frame, step)
                chosen_bucket = None

            if self.stop_event.wait(0.65):
                raise InterruptedError('Bot stopped by user')

            after = self.window.screenshot()
            if after is not None:
                if self._is_at_home_village_or_builder(after):
                    logger.info('StuckBrain: recovered back to home screen on step %d', step)
                    self.mark_progress()
                    return True
                sig_after = self._frame_signature(after)
                if chosen_bucket is not None and self._frames_similar(sig_before, sig_after):
                    self._tried_buckets[chosen_bucket] = self._tried_buckets.get(chosen_bucket, 0) + 1
                    logger.debug('StuckBrain: click at %s left screen unchanged (penalty incremented)', chosen_bucket)
                else:
                    # Screen transitioned to a new modal layer; clear stale failure buckets
                    self._tried_buckets.clear()

        logger.warning('StuckBrain: could not confirm home screen within %d steps', max_steps)
        return False
