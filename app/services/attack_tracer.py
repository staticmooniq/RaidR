"""Lightweight one-shot Home Village attack frame & action tracer for offline post-run inspection."""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import queue
import shutil
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import cv2
import numpy as np

from app.utils.common import ensure_dir, get_user_app_data_dir
from app.utils.logger import setup_logger

logger = setup_logger('AttackTracer')

_TRACE_DIR_NAME = 'trace_run'
_TRACE_MAX_WIDTH = 960
_TRACE_JPEG_QUALITY = 76
_TRACE_MAX_FRAMES = 320
_TRACE_MIN_FRAME_INTERVAL_S = 0.22
_TRACE_OVERLAY_TTL_S = 2.0


def get_trace_output_dir() -> Path:
    return get_user_app_data_dir() / _TRACE_DIR_NAME


class AttackTracer:
    """Async background tracer writing timestamped frames + action events for 1 attack without slowing gameplay."""

    def __init__(self):
        self._lock = threading.Lock()
        self._active = False
        self._queue: Optional[queue.Queue] = None
        self._writer_thread: Optional[threading.Thread] = None
        self._out_dir: Optional[Path] = None
        self._frames_dir: Optional[Path] = None
        self._events_path: Optional[Path] = None
        self._start_mono = 0.0
        self._last_frame_mono = 0.0
        self._frame_seq = 0
        self._event_seq = 0
        self._phase = 'init'
        self._recent_actions: Deque[dict] = deque(maxlen=12)
        self._recent_matches: Deque[dict] = deque(maxlen=16)
        self._latest_trackers: List[tuple] = []
        self._tracker_frame_size: Tuple[int, int] = (0, 0)

    @property
    def active(self) -> bool:
        return self._active

    def start(self, *, label: str = 'home_village_attack') -> Path:
        """Reset trace_run directory and start non-blocking background trace writer."""
        self.stop(wait=True)
        out_dir = get_trace_output_dir()
        ensure_dir(out_dir)
        frames_dir = out_dir / 'frames'
        if frames_dir.exists():
            shutil.rmtree(frames_dir, ignore_errors=True)
        ensure_dir(frames_dir)
        events_path = out_dir / 'events.jsonl'
        events_path.write_text('', encoding='utf-8')

        with self._lock:
            self._out_dir = out_dir
            self._frames_dir = frames_dir
            self._events_path = events_path
            self._start_mono = time.monotonic()
            self._last_frame_mono = 0.0
            self._frame_seq = 0
            self._event_seq = 0
            self._phase = 'start'
            self._recent_actions.clear()
            self._recent_matches.clear()
            self._latest_trackers = []
            self._tracker_frame_size = (0, 0)
            self._queue = queue.Queue(maxsize=64)
            self._active = True
            t = threading.Thread(
                target=self._writer_loop,
                args=(self._queue, frames_dir, events_path),
                daemon=True,
                name='AttackTraceWriter',
            )
            self._writer_thread = t
            t.start()

        self.record_event('trace_started', label=label, out_dir=str(out_dir))
        logger.info('AttackTracer started -> %s', out_dir)
        return out_dir

    def stop(self, *, wait: bool = True) -> Optional[Path]:
        """Stop tracing, flush queued frames/events, and return trace directory."""
        with self._lock:
            was_active = self._active
            self._active = False
            q = self._queue
            t = self._writer_thread
            out_dir = self._out_dir
            self._queue = None
            self._writer_thread = None

        if q is not None:
            if was_active:
                self._enqueue_event(q, {
                    'seq': self._next_event_seq(),
                    't_ms': self._elapsed_ms(),
                    'kind': 'trace_stopped',
                    'phase': self._phase,
                    'frames_saved': self._frame_seq,
                })
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
        if wait and t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=3.0)
        if was_active:
            logger.info('AttackTracer finished (%d frames) -> %s', self._frame_seq, out_dir)
        return out_dir

    def _elapsed_ms(self) -> int:
        if self._start_mono <= 0.0:
            return 0
        return max(0, int(round((time.monotonic() - self._start_mono) * 1000.0)))

    def _next_event_seq(self) -> int:
        self._event_seq += 1
        return self._event_seq

    @staticmethod
    def _enqueue_event(q: Optional[queue.Queue], payload: dict) -> None:
        if q is None:
            return
        try:
            q.put_nowait(('event', payload))
        except queue.Full:
            pass

    def set_phase(self, phase: str, note: str = '') -> None:
        if not self._active:
            return
        with self._lock:
            self._phase = str(phase or 'unknown')
            q = self._queue
            payload = {
                'seq': self._next_event_seq(),
                't_ms': self._elapsed_ms(),
                'kind': 'phase',
                'phase': self._phase,
                'note': str(note or ''),
            }
        self._enqueue_event(q, payload)

    def record_event(self, kind: str, **data: Any) -> None:
        if not self._active:
            return
        with self._lock:
            q = self._queue
            payload: Dict[str, Any] = {
                'seq': self._next_event_seq(),
                't_ms': self._elapsed_ms(),
                'kind': str(kind),
                'phase': self._phase,
            }
            payload.update(data)
        self._enqueue_event(q, payload)

    def record_action(self, action: str, x: int, y: int, **extra: Any) -> None:
        if not self._active:
            return
        now = time.monotonic()
        with self._lock:
            self._recent_actions.append({
                'action': str(action),
                'x': int(x),
                'y': int(y),
                'ts': now,
                'extra': dict(extra) if extra else {},
            })
            q = self._queue
            payload: Dict[str, Any] = {
                'seq': self._next_event_seq(),
                't_ms': self._elapsed_ms(),
                'kind': str(action),
                'phase': self._phase,
                'x': int(x),
                'y': int(y),
            }
            payload.update(extra)
        self._enqueue_event(q, payload)

    def record_match(
        self,
        label: str,
        left: int,
        top: int,
        width: int,
        height: int,
        score: float,
        frame_shape: Tuple[int, int],
        *,
        kind: str = 'match',
    ) -> None:
        if not self._active:
            return
        now = time.monotonic()
        fw = int(frame_shape[1]) if len(frame_shape) >= 2 else 0
        fh = int(frame_shape[0]) if len(frame_shape) >= 2 else 0
        with self._lock:
            self._recent_matches.append({
                'label': str(label),
                'left': int(left),
                'top': int(top),
                'w': max(1, int(width)),
                'h': max(1, int(height)),
                'score': round(float(score), 3),
                'fw': fw,
                'fh': fh,
                'kind': str(kind),
                'ts': now,
            })
            q = self._queue
            payload = {
                'seq': self._next_event_seq(),
                't_ms': self._elapsed_ms(),
                'kind': str(kind),
                'phase': self._phase,
                'label': str(label),
                'box': [int(left), int(top), max(1, int(width)), max(1, int(height))],
                'score': round(float(score), 3),
            }
        self._enqueue_event(q, payload)

    def record_trackers(self, trackers: List[tuple], frame_size: Tuple[int, int]) -> None:
        if not self._active:
            return
        with self._lock:
            self._latest_trackers = list(trackers or [])
            if frame_size and len(frame_size) >= 2:
                self._tracker_frame_size = (int(frame_size[0]), int(frame_size[1]))

    def record_frame(self, frame_bgr: np.ndarray, *, source: str = 'screenshot', force: bool = False) -> None:
        if not self._active or frame_bgr is None or getattr(frame_bgr, 'size', 0) == 0:
            return
        now = time.monotonic()
        with self._lock:
            if not self._active or self._queue is None:
                return
            if self._frame_seq >= _TRACE_MAX_FRAMES:
                return
            if not force and (now - self._last_frame_mono) < _TRACE_MIN_FRAME_INTERVAL_S:
                return
            self._last_frame_mono = now
            self._frame_seq += 1
            seq = self._frame_seq
            t_ms = self._elapsed_ms()
            phase = self._phase
            q = self._queue
            actions = [a for a in self._recent_actions if (now - a['ts']) <= _TRACE_OVERLAY_TTL_S]
            matches = [m for m in self._recent_matches if (now - m['ts']) <= _TRACE_OVERLAY_TTL_S]
            trackers = list(self._latest_trackers)
            tr_size = self._tracker_frame_size

        try:
            q.put_nowait((
                'frame',
                {
                    'seq': seq,
                    't_ms': t_ms,
                    'phase': phase,
                    'source': source,
                    'frame': frame_bgr.copy(),
                    'actions': actions,
                    'matches': matches,
                    'trackers': trackers,
                    'tr_size': tr_size,
                },
            ))
        except queue.Full:
            pass

    @staticmethod
    def _annotate_and_resize(item: dict) -> np.ndarray:
        frame = item['frame']
        orig_h, orig_w = frame.shape[:2]
        if orig_w > _TRACE_MAX_WIDTH:
            scale = _TRACE_MAX_WIDTH / float(orig_w)
            out_w = _TRACE_MAX_WIDTH
            out_h = max(1, int(round(orig_h * scale)))
            img = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_AREA)
        else:
            scale = 1.0
            out_w, out_h = orig_w, orig_h
            img = frame

        # Draw recent template/OCR boxes
        for m in item.get('matches') or ():
            col = (248, 189, 56) if m.get('kind') == 'ocr' else (129, 185, 16)
            x1 = max(0, min(out_w - 1, int(round(m['left'] * scale))))
            y1 = max(0, min(out_h - 1, int(round(m['top'] * scale))))
            x2 = max(x1 + 1, min(out_w - 1, int(round((m['left'] + m['w']) * scale))))
            y2 = max(y1 + 1, min(out_h - 1, int(round((m['top'] + m['h']) * scale))))
            cv2.rectangle(img, (x1, y1), (x2, y2), col, 2)
            lbl = f"{m['label']} {int(round(m['score'] * 100))}%"
            cv2.putText(img, lbl, (x1, max(12, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, col, 1, cv2.LINE_AA)

        # Draw active tracker dots + labels
        tw, th = item.get('tr_size') or (0, 0)
        sx = (out_w / float(tw)) if tw > 0 else scale
        sy = (out_h / float(th)) if th > 0 else scale
        for trk in item.get('trackers') or ():
            tx = int(round(trk[0] * sx))
            ty = int(round(trk[1] * sy))
            lbl = str(trk[5]) if len(trk) >= 6 else 'Troop'
            cv2.circle(img, (tx, ty), 10, (68, 68, 239), 1, cv2.LINE_AA)
            cv2.circle(img, (tx, ty), 3, (68, 68, 239), -1, cv2.LINE_AA)
            cv2.putText(img, lbl, (max(2, tx - 16), max(12, ty - 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1, cv2.LINE_AA)

        # Draw recent click/drag markers
        for a in item.get('actions') or ():
            ax = max(0, min(out_w - 1, int(round(a['x'] * scale))))
            ay = max(0, min(out_h - 1, int(round(a['y'] * scale))))
            cv2.circle(img, (ax, ay), 8, (255, 195, 56), 2, cv2.LINE_AA)
            cv2.circle(img, (ax, ay), 2, (255, 255, 255), -1, cv2.LINE_AA)
            extra = a.get('extra') or {}
            if 'x2' in extra and 'y2' in extra:
                bx = max(0, min(out_w - 1, int(round(extra['x2'] * scale))))
                by = max(0, min(out_h - 1, int(round(extra['y2'] * scale))))
                cv2.line(img, (ax, ay), (bx, by), (255, 195, 56), 1, cv2.LINE_AA)

        # Top HUD timestamp pill
        hud = f"F{item['seq']:04d} | {item['t_ms']}ms | {item['phase']} | {orig_w}x{orig_h}"
        cv2.rectangle(img, (6, 6), (min(out_w - 6, 14 + len(hud) * 7), 26), (10, 14, 20), -1)
        cv2.putText(img, hud, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (240, 245, 255), 1, cv2.LINE_AA)
        return img

    def _writer_loop(self, q: queue.Queue, frames_dir: Path, events_path: Path) -> None:
        with events_path.open('a', encoding='utf-8') as ef:
            while True:
                item = q.get()
                if item is None:
                    break
                msg_kind, payload = item
                if msg_kind == 'event':
                    ef.write(json.dumps(payload, ensure_ascii=True) + '\n')
                    ef.flush()
                elif msg_kind == 'frame':
                    fname = f"f_{payload['seq']:04d}_{payload['t_ms']:07d}ms_{payload['phase']}.jpg"
                    fpath = frames_dir / fname
                    annotated = self._annotate_and_resize(payload)
                    cv2.imwrite(str(fpath), annotated, [cv2.IMWRITE_JPEG_QUALITY, _TRACE_JPEG_QUALITY])
                    ef.write(json.dumps({
                        'seq': payload['seq'],
                        't_ms': payload['t_ms'],
                        'kind': 'frame',
                        'phase': payload['phase'],
                        'source': payload['source'],
                        'file': fname,
                    }, ensure_ascii=True) + '\n')
                    ef.flush()


_TRACER_SINGLETON = AttackTracer()


def get_attack_tracer() -> AttackTracer:
    return _TRACER_SINGLETON
