import ctypes
from ctypes import wintypes
import time
import random
import math
from typing import Callable, Optional, Tuple
from app.services.adb import AdbService
from app.services.attack_tracer import get_attack_tracer
from app.services.window import WindowService, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, MK_LBUTTON, WM_MOUSEWHEEL, WHEEL_DELTA
from app.utils.action_logger import ActionLogger
from app.utils.logger import setup_logger
logger = setup_logger('InputService')


class InputService:
    '''Handles mouse, drag, and zoom/scroll injection across Win32 windows and ADB emulators.'''

    def __init__(self, window_service, stop_event=None):
        self.window_service = window_service
        self.stop_event = stop_event
        self.user32 = ctypes.windll.user32
        self.on_touch: Optional[Callable[[int, int], None]] = None
        self._adb_drag_start: Optional[Tuple[int, int]] = None
        self._adb_drag_moved: bool = False
        self._fallback_adb: Optional[AdbService] = None

    def _is_adb_mode(self) -> bool:
        return getattr(self.window_service, 'is_adb', False) is True

    def _adb_service(self) -> AdbService:
        svc = getattr(self.window_service, '_adb', None)
        if isinstance(svc, AdbService):
            return svc
        if self._fallback_adb is None:
            self._fallback_adb = AdbService()
        return self._fallback_adb

    def _adb_serial_and_path(self) -> Tuple[str, str]:
        serial = str(getattr(self.window_service, 'adb_serial', '') or '')
        adb_path = str(getattr(self.window_service, 'adb_path', '') or '')
        return (serial, adb_path)

    def _adb_server_port(self) -> int:
        raw = getattr(self.window_service, 'adb_server_port', 0)
        return int(raw) if isinstance(raw, int) and raw > 0 else 0

    def _clamp_to_capture(self, x, y):
        '''Clamp coordinates into the current captured target rectangle.'''
        sz = self.window_service.get_outer_pixel_size()
        if not sz:
            return (int(x), int(y))
        (w, h) = sz
        if w <= 1 or h <= 1:
            return (int(x), int(y))
        cx = max(0, min(w - 1, int(x)))
        cy = max(0, min(h - 1, int(y)))
        return (cx, cy)

    def _make_lparam(self, x, y):
        (xc, yc) = self._clamp_to_capture(x, y)
        return yc << 16 | xc & 65535

    def _client_to_screen(self, x, y):
        '''Map capture/client coords to screen coords for ``WM_MOUSEWHEEL``.'''
        hwnd = self.window_service.hwnd
        if not hwnd:
            return self._clamp_to_capture(x, y)
        (xc, yc) = self._clamp_to_capture(x, y)

        class POINT(ctypes.Structure):
            _fields_ = [
                ('x', ctypes.c_long),
                ('y', ctypes.c_long),
            ]

        pt = POINT(xc, yc)
        if not self.user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            return (xc, yc)
        return (int(pt.x), int(pt.y))

    def _make_wheel_lparam(self, screen_x, screen_y):
        '''``WM_MOUSEWHEEL`` lParam uses signed screen coordinates.'''
        sx = int(screen_x) & 65535
        sy = int(screen_y) & 65535
        return sy << 16 | sx

    def click(self, x, y, pause=1, rand=True):
        '''Performs a click with optional randomization and delay.'''
        if rand:
            x += random.randint(-15, 15)
            y += random.randint(-15, 15)
        self._inject_click(x, y)
        sleep_time = random.uniform(pause - pause * 0.2, pause + pause * 0.2)
        time.sleep(max(0.1, sleep_time))

    def _emit_touch_feedback(self, xc: int, yc: int) -> None:
        if self.on_touch:
            try:
                self.on_touch(xc, yc)
            except Exception:
                pass

    def _inject_click(self, x, y):
        if not self._is_valid_target():
            return None
        (xc, yc) = self._clamp_to_capture(x, y)
        self._emit_touch_feedback(xc, yc)
        ActionLogger.get().emit_clicked(xc, yc)
        tracer = get_attack_tracer()
        if tracer.active:
            tracer.record_action('click', xc, yc)
        if self._is_adb_mode():
            serial, adb_path = self._adb_serial_and_path()
            sp = self._adb_server_port()
            kwargs = {'configured_path': adb_path}
            if sp > 0:
                kwargs['server_port'] = sp
            self._adb_service().tap(serial, xc, yc, **kwargs)
            return None
        hwnd = self.window_service.hwnd
        lparam = self._make_lparam(xc, yc)
        self.user32.SendMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
        self.user32.SendMessageW(hwnd, WM_LBUTTONUP, 0, lparam)

    def click_at(self, x, y, rand=False):
        '''Single mouse down/up at (x, y) with no delay (for chained clicks with custom timing).'''
        if rand:
            x += random.randint(-15, 15)
            y += random.randint(-15, 15)
        self._inject_click(int(x), int(y))

    def mouse_down(self, x, y):
        if not self._is_valid_target():
            return None
        (xc, yc) = self._clamp_to_capture(x, y)
        self._emit_touch_feedback(xc, yc)
        tracer = get_attack_tracer()
        if tracer.active:
            tracer.record_action('mouse_down', xc, yc)
        if self._is_adb_mode():
            self._adb_drag_start = (xc, yc)
            self._adb_drag_moved = False
            return None
        hwnd = self.window_service.hwnd
        self.user32.SendMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, self._make_lparam(xc, yc))

    def mouse_up(self, x, y):
        if not self._is_valid_target():
            self._adb_drag_start = None
            self._adb_drag_moved = False
            return None
        if self._is_adb_mode():
            if self._adb_drag_start is not None and not self._adb_drag_moved:
                (xc, yc) = self._clamp_to_capture(x, y)
                serial, adb_path = self._adb_serial_and_path()
                sp = self._adb_server_port()
                kwargs = {'configured_path': adb_path}
                if sp > 0:
                    kwargs['server_port'] = sp
                self._adb_service().tap(serial, xc, yc, **kwargs)
            self._adb_drag_start = None
            self._adb_drag_moved = False
            return None
        hwnd = self.window_service.hwnd
        self.user32.SendMessageW(hwnd, WM_LBUTTONUP, 0, self._make_lparam(x, y))

    def move(self, x, y, wparam=0):
        '''WM_MOUSEMOVE. Use ``wparam=MK_LBUTTON`` only while simulating a held drag (see ``human_move``).'''
        if not self._is_valid_target():
            return None
        if self._is_adb_mode():
            return None
        hwnd = self.window_service.hwnd
        self.user32.SendMessageW(hwnd, WM_MOUSEMOVE, wparam, self._make_lparam(x, y))

    def human_move(self, x1, y1, x2, y2, duration=0.5):
        '''Simulates human-like mouse movement/drag.'''
        if not self._is_valid_target():
            return None
        ActionLogger.get().emit(f"Dragged from ({int(x1)}, {int(y1)}) to ({int(x2)}, {int(y2)})", detailed=True)
        tracer = get_attack_tracer()
        if tracer.active:
            tracer.record_action('drag', int(x1), int(y1), x2=int(x2), y2=int(y2), duration=round(float(duration), 3))

        if self._is_adb_mode():
            (sx, sy) = self._clamp_to_capture(x1, y1)
            (ex, ey) = self._clamp_to_capture(x2, y2)
            self._emit_touch_feedback(sx, sy)
            self._emit_touch_feedback(ex, ey)
            serial, adb_path = self._adb_serial_and_path()
            dur_ms = max(80, int(round(float(duration) * 1000)))
            sp = self._adb_server_port()
            kwargs = {'duration_ms': dur_ms, 'configured_path': adb_path}
            if sp > 0:
                kwargs['server_port'] = sp
            self._adb_service().swipe(serial, sx, sy, ex, ey, **kwargs)
            self._adb_drag_start = (ex, ey)
            self._adb_drag_moved = True
            return None

        hwnd = self.window_service.hwnd
        if not hwnd:
            return None
        mx = (x1 + x2) / 2
        my = (y1 + y2) / 2
        dist = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
        offset = dist * random.uniform(0.02, 0.15)
        cx = mx + random.uniform(-offset, offset)
        cy = my + random.uniform(-offset, offset)
        start_time = time.perf_counter()
        while True:
            if self.stop_event and self.stop_event.is_set():
                break
            current_time = time.perf_counter()
            elapsed = current_time - start_time
            if elapsed >= duration:
                break
            t = elapsed / duration
            ease = -(math.cos(math.pi * t) - 1) / 2
            u = 1 - ease
            x = u ** 2 * x1 + 2 * u * ease * cx + ease ** 2 * x2
            y = u ** 2 * y1 + 2 * u * ease * cy + ease ** 2 * y2
            self.move(int(x), int(y), MK_LBUTTON)
            if random.random() < 0.25:
                (xc, yc) = self._clamp_to_capture(x, y)
                self._emit_touch_feedback(xc, yc)
            if self.stop_event:
                self.stop_event.wait(0.005)
            else:
                time.sleep(0.005)
        self.move(x2, y2, MK_LBUTTON)

    def scroll(self, x, y, amount, *, upward=False, kind='zoom'):
        '''Scroll/zoom at ``(x, y)``.

        ``kind='zoom'`` zooms the village camera (``WM_MOUSEWHEEL`` on Win32,
        two-finger pinch on ADB). ``kind='list'`` scrolls UI lists such as the
        builder upgrade popup (``WM_MOUSEWHEEL`` on Win32, vertical swipe on ADB).
        '''
        if not self._is_valid_target():
            return None
        tracer = get_attack_tracer()
        if tracer.active:
            tracer.record_action('scroll', int(x), int(y), amount=int(amount), upward=bool(upward), scroll_kind=str(kind))

        if self._is_adb_mode():
            (xc, yc) = self._clamp_to_capture(x, y)
            serial, adb_path = self._adb_serial_and_path()
            sz = self.window_service.get_outer_pixel_size()
            sp = self._adb_server_port()
            kwargs = {'upward': upward, 'screen_size': sz, 'configured_path': adb_path}
            if sp > 0:
                kwargs['server_port'] = sp
            if kind == 'list':
                self._adb_service().scroll_list(serial, xc, yc, amount, **kwargs)
            else:
                self._adb_service().pinch_zoom(serial, xc, yc, amount, **kwargs)
            return None

        hwnd = self.window_service.hwnd
        (xc, yc) = self._clamp_to_capture(x, y)
        self.move(xc, yc, 0)
        delta = int(WHEEL_DELTA if upward else -WHEEL_DELTA)
        wparam = wintypes.WPARAM((delta & 0xFFFF) << 16)
        (sx, sy) = self._client_to_screen(xc, yc)
        lparam = wintypes.LPARAM(self._make_wheel_lparam(sx, sy))
        for _ in range(max(0, int(amount))):
            if self.stop_event and self.stop_event.is_set():
                return None
            self.user32.SendMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)
            wait_s = random.uniform(0.05, 0.14)
            if self.stop_event:
                if self.stop_event.wait(wait_s):
                    return None
            else:
                time.sleep(wait_s)

    def _is_valid_target(self) -> bool:
        """Strict safety check: ensure target window or ADB device exists and is ready."""
        if self._is_adb_mode():
            return bool(getattr(self.window_service, 'adb_serial', ''))
        hwnd = self.window_service.hwnd
        if not hwnd or not self.user32.IsWindow(hwnd):
            return False
        return True

    def anti_inactivity_zoom(self):
        """Simulate random zoom-in and zoom-out cycles strictly targeting the game target."""
        if not self._is_valid_target():
            return

        sz = self.window_service.get_outer_pixel_size()
        if not sz or sz[0] <= 1 or sz[1] <= 1:
            return
        w, h = sz
        cx = int(w * random.uniform(0.44, 0.56))
        cy = int(h * random.uniform(0.42, 0.54))

        first_zoom_in = random.choice([True, False])
        steps = random.randint(3, 5)

        self.scroll(cx, cy, steps, upward=first_zoom_in)

        if self.stop_event and self.stop_event.wait(random.uniform(0.5, 0.8)):
            return

        self.scroll(cx, cy, steps, upward=not first_zoom_in)

        logger.info('Anti-inactivity zoom completed on game target (%s first, %d steps)',
                    'in' if first_zoom_in else 'out', steps)
