'''Transparent, click-through overlay window to visualize bot touches & drags in game.'''
from __future__ import annotations
import ctypes
from ctypes import wintypes
import time
from typing import List, Tuple
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QWidget
from app.services.window import WindowService
from app.ui.qt.theme import TOKENS
from app.utils.logger import setup_logger

logger = setup_logger('TouchOverlay')

# Win32 Constants for click-through layered topmost transparent window
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
GWL_EXSTYLE = -20
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
HWND_TOP = 0
GA_ROOT = 2
GW_HWNDPREV = 3
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010


class Ripple:
    __slots__ = ('x', 'y', 'start_time', 'duration', 'max_radius', 'color_rgb')

    def __init__(self, x: float, y: float, duration: float = 0.45, max_radius: float = 34.0, color_rgb: Tuple[int, int, int] = (92, 181, 255)):
        self.x = x
        self.y = y
        self.start_time = time.perf_counter()
        self.duration = duration
        self.max_radius = max_radius
        self.color_rgb = color_rgb

    @property
    def progress(self) -> float:
        return (time.perf_counter() - self.start_time) / self.duration

    @property
    def is_alive(self) -> bool:
        return self.progress < 1.0


class TouchOverlay(QWidget):
    """
    Transparent, click-through window positioned exactly over the target game client.
    Renders sleek, glowing ripples whenever the bot clicks, drags, or moves.
    """

    def __init__(self, window_service: WindowService, parent=None):
        super().__init__(parent)
        self.window_service = window_service
        self._ripples: List[Ripple] = []
        self._trackers: List[tuple] = []
        self._tracker_frame_size: Tuple[int, int] = (0, 0)
        self._tracker_updated_at = 0.0
        self._show_touches = True
        self._show_trackers = False
        self._preview_active = False
        self._tracker_style = 'both'
        self._tracker_color = QColor('#EF4444')
        self._last_phys_size: Tuple[int, int] = (0, 0)
        self._active = False

        # Configure transparent, non-activating click-through window (z-order synced above target game root)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.Tool |
            Qt.WindowType.WindowTransparentForInput |
            Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        # Repaint timer (~60 FPS when ripples are active)
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._on_anim_frame)

        # Sync geometry timer with the game window (100ms)
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(100)
        self._sync_timer.timeout.connect(self._sync_geometry)

    def start(self):
        self._active = True
        self._sync_geometry()
        self.show()
        self._make_click_through()
        self._sync_timer.start()

    def stop(self):
        self._active = False
        self._preview_active = False
        self._sync_timer.stop()
        self._anim_timer.stop()
        self._ripples.clear()
        self._trackers.clear()
        self.hide()

    def set_show_touches(self, enabled: bool) -> None:
        self._show_touches = bool(enabled)
        if not self._show_touches:
            self._ripples.clear()
        self.update()

    def set_show_trackers(self, enabled: bool) -> None:
        self._show_trackers = False
        self._trackers.clear()

    def set_preview_active(self, enabled: bool) -> None:
        self._preview_active = False

    def set_tracker_appearance(self, style: str = 'both', color_hex: str = '#EF4444') -> None:
        pass

    def set_trackers(self, trackers: list, frame_size: tuple = (0, 0)) -> None:
        self._trackers.clear()

    def add_touch(self, client_x: int, client_y: int, duration: float = 0.45, max_radius: float = 34.0):
        """Called when a bot click or drag event occurs at game client coordinates."""
        if not self._active or not self._show_touches:
            return

        # Hex primary token to RGB
        hex_col = TOKENS.get('primary', '#5CB5FF').lstrip('#')
        if len(hex_col) == 6:
            r = int(hex_col[0:2], 16)
            g = int(hex_col[2:4], 16)
            b = int(hex_col[4:6], 16)
        else:
            r, g, b = (92, 181, 255)

        self._ripples.append(Ripple(client_x, client_y, duration=duration, max_radius=max_radius, color_rgb=(r, g, b)))
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.update()

    def _make_click_through(self, game_hwnd: int = 0):
        """Ensure OS level pass-through and position overlay directly above the target game window."""
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            desired = style | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
            if desired != style:
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, desired)
            self._sync_z_order(game_hwnd)
        except Exception as e:
            logger.debug(f"Could not apply win32 click-through flags: {e}")

    def _sync_z_order(self, game_hwnd: int = 0):
        """Keep overlay directly above the game window without stealing focus or covering unrelated apps."""
        try:
            overlay_hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            target_hwnd = int(game_hwnd or getattr(self.window_service, 'hwnd', 0) or 0)
            if not target_hwnd or not user32.IsWindow(target_hwnd):
                return
            game_root = user32.GetAncestor(target_hwnd, GA_ROOT) or target_hwnd
            if user32.IsIconic(game_root) or not user32.IsWindowVisible(game_root):
                return
            user32.SetWindowPos(
                overlay_hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        except Exception:
            pass

    @staticmethod
    def _to_logical_geometry(phys_left: int, phys_top: int, phys_w: int, phys_h: int) -> Tuple[int, int, int, int]:
        """Convert Win32 physical screen pixels into Qt logical DIP geometry for crisp HiDPI alignment."""
        primary = QGuiApplication.primaryScreen()
        if primary is None:
            return (phys_left, phys_top, phys_w, phys_h)
        cx = phys_left + phys_w // 2
        cy = phys_top + phys_h // 2
        p_dpr = max(1.0, float(primary.devicePixelRatio()))
        target = QGuiApplication.screenAt(QPoint(int(round(cx / p_dpr)), int(round(cy / p_dpr)))) or primary
        dpr = max(1.0, float(target.devicePixelRatio()))
        return (
            int(round(phys_left / dpr)),
            int(round(phys_top / dpr)),
            max(10, int(round(phys_w / dpr))),
            max(10, int(round(phys_h / dpr))),
        )

    def _sync_geometry(self):
        if not self._active:
            return

        if getattr(self.window_service, 'is_adb', False) is True:
            if self.isVisible():
                self.hide()
            return

        user32 = ctypes.windll.user32
        hwnd = self.window_service.hwnd
        if hwnd and not user32.IsWindow(hwnd):
            self.window_service.hwnd = 0
            hwnd = 0
        if not hwnd:
            if not self.window_service.find_window():
                if self.isVisible():
                    self.hide()
                return
            hwnd = self.window_service.hwnd

        wrect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            return

        # Check if window or root ancestor is minimized or hidden
        game_root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        if (wrect.left <= -31999 or wrect.top <= -31999 or
                user32.IsIconic(game_root) or not user32.IsWindowVisible(game_root)):
            if self.isVisible():
                self.hide()
            return

        client_only = bool(getattr(self.window_service, '_capture_client_only', False))
        if client_only:
            crect = wintypes.RECT()
            pt = wintypes.POINT(0, 0)
            if not user32.GetClientRect(hwnd, ctypes.byref(crect)) or not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
                return
            phys_left, phys_top = int(pt.x), int(pt.y)
            w, h = int(crect.right - crect.left), int(crect.bottom - crect.top)
        else:
            phys_left, phys_top = int(wrect.left), int(wrect.top)
            w, h = int(wrect.right - wrect.left), int(wrect.bottom - wrect.top)

        if w <= 10 or h <= 10:
            if self.isVisible():
                self.hide()
            return

        self._last_phys_size = (w, h)
        gx, gy, gw, gh = self._to_logical_geometry(phys_left, phys_top, w, h)
        curr_geom = self.geometry()
        if (curr_geom.x() != gx or curr_geom.y() != gy or
                curr_geom.width() != gw or curr_geom.height() != gh):
            self.setGeometry(gx, gy, gw, gh)
            self._make_click_through()

        if not self.isVisible():
            self.show()
            self._make_click_through(hwnd)
        else:
            self._sync_z_order(hwnd)

    def _on_anim_frame(self):
        if not self._ripples:
            self._anim_timer.stop()
            self.update()
            return

        # Retain only alive ripples
        self._ripples = [r for r in self._ripples if r.is_alive]
        self.update()

    def paintEvent(self, event):
        if not self._show_touches or not self._ripples:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        phys_w, phys_h = self._last_phys_size
        rsx = (self.width() / float(phys_w)) if phys_w > 0 else 1.0
        rsy = (self.height() / float(phys_h)) if phys_h > 0 else 1.0
        for rip in self._ripples:
            p = rip.progress
            if p >= 1.0:
                continue

            rx = rip.x * rsx
            ry = rip.y * rsy
            r, g, b = rip.color_rgb
            radius = rip.max_radius * (1.0 - (1.0 - p) ** 2)
            alpha = int(220 * (1.0 - p))
            ring_alpha = int(255 * (1.0 - p))

            pen = QPen(QColor(r, g, b, ring_alpha))
            pen.setWidthF(max(1.5, 3.0 * (1.0 - p)))
            painter.setPen(pen)

            grad = QRadialGradient(rx, ry, max(1.0, radius))
            grad.setColorAt(0.0, QColor(r, g, b, int(alpha * 0.7)))
            grad.setColorAt(0.4, QColor(r, g, b, int(alpha * 0.4)))
            grad.setColorAt(0.8, QColor(r, g, b, int(alpha * 0.1)))
            grad.setColorAt(1.0, QColor(r, g, b, 0))
            painter.setBrush(QBrush(grad))

            painter.drawEllipse(QPoint(int(round(rx)), int(round(ry))), int(radius), int(radius))

            core_alpha = int(255 * (1.0 - p * 0.7))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, core_alpha))
            core_radius = max(2.0, 5.0 * (1.0 - p))
            painter.drawEllipse(QPoint(int(round(rx)), int(round(ry))), int(core_radius), int(core_radius))

        painter.end()
