import ctypes
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
import numpy as np
import cv2
from PIL import Image
from typing import List, Optional, Tuple
from app.services.adb import (
    AdbService,
    CUSTOM_WINDOW_SURFACE_HINTS,
    EMULATOR_PRESETS,
    adb_server_port_for_preset,
)
from app.services.attack_tracer import get_attack_tracer
from app.utils.logger import setup_logger
from app.utils.window_settings_store import (
    BACKEND_ADB,
    BACKEND_CUSTOM_WINDOW,
    BACKEND_GPG,
    WindowSelection,
    load_window_selection,
)
logger = setup_logger('WindowService')
WM_LBUTTONDOWN = 513
WM_LBUTTONUP = 514
WM_MOUSEMOVE = 512
MK_LBUTTON = 1
WM_MOUSEWHEEL = 522
WHEEL_DELTA = 120
_CHILD_CLASS_PREFIX = 'CROSVM'
TOP_LEVEL_SURFACE_TOKEN = '__TOP_LEVEL__'


@dataclass
class WindowCandidate:
    '''A visible top-level window plus its resolved game/emulator surface (if any).'''
    top_hwnd: int = 0
    title: str = ''
    top_class: str = ''
    child_hwnd: int = 0
    child_class: str = ''
    custom_surface_hwnd: int = 0
    custom_surface_class: str = ''

    @property
    def is_game(self):
        '''True when this window exposes a CROSVM game surface (Google Play Games).'''
        return self.child_hwnd != 0

    @property
    def has_emulator_surface(self):
        '''True when this window exposes either a CROSVM or recognized emulator child surface.'''
        return bool(self.child_hwnd or self.custom_surface_hwnd)

    def to_selection(self, backend: str = BACKEND_GPG, *, child_class_override: Optional[str] = None):
        if child_class_override is not None:
            chosen_child = child_class_override
        elif backend == BACKEND_CUSTOM_WINDOW:
            chosen_child = self.child_class or self.custom_surface_class or TOP_LEVEL_SURFACE_TOKEN
        else:
            chosen_child = self.child_class
        return WindowSelection(
            title=self.title,
            top_class=self.top_class,
            child_class=chosen_child,
            backend=backend,
        )

    def display_label(self, backend: str = BACKEND_GPG):
        title = self.title or '(no title)'
        if backend == BACKEND_CUSTOM_WINDOW:
            if self.child_hwnd:
                return f'{title}  —  CROSVM ({self.child_class})'
            if self.custom_surface_hwnd:
                return f'{title}  —  surface: {self.custom_surface_class}'
            return f'{title}  —  window ({self.top_class})'
        if self.is_game:
            return f'''{title}  —  surface: {self.child_class}'''
        return f'''{title}  —  no game surface ({self.top_class})'''


@dataclass
class DescendantInfo:
    '''A single descendant window under a top-level window (for the Info diagnostics view).'''
    hwnd: int
    cls: str
    title: str
    width: int
    height: int
    depth: int
    is_surface: bool
    is_emulator_surface: bool = False

    def display_label(self):
        indent = '    ' * self.depth
        if self.is_surface:
            marker = '[surface] '
        elif self.is_emulator_surface:
            marker = '[emulator] '
        else:
            marker = ''
        size = f'''{self.width}x{self.height}''' if self.width and self.height else '—'
        title = f'''  "{self.title}"''' if self.title else ''
        return f'''{indent}{marker}{self.cls}  ({size})  hwnd={self.hwnd}{title}'''


def _is_emulator_surface_class(cls: str, extra_classes: Tuple[str, ...] = ()) -> bool:
    if not cls:
        return False
    upper = cls.upper()
    if upper.startswith(_CHILD_CLASS_PREFIX):
        return True
    for hint in tuple(extra_classes) + CUSTOM_WINDOW_SURFACE_HINTS:
        if hint and (cls == hint or upper.startswith(hint.upper())):
            return True
    return False


class WindowService:
    '''Handles game-window finding, ADB emulator attachment, and screenshot capture.'''
    _TOP_LEVEL_CLASS_PREFIX = 'HwndWrapper'

    def __init__(self, window_name='Clash of Clans', child_class='CROSVM_1'):
        self.window_name = window_name
        self.child_class = child_class
        self.hwnd = 0
        self.backend = BACKEND_GPG
        self.adb_path = ''
        self.adb_serial = ''
        self.adb_server_port = 0
        self.emulator_preset = ''
        self._adb_size: Optional[Tuple[int, int]] = None
        self._capture_client_only = False
        self._capture_lock = threading.RLock()
        self._adb = AdbService()
        self.user32 = ctypes.windll.user32
        self.gdi32 = ctypes.windll.gdi32

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            self.user32.SetProcessDPIAware()

        selection = load_window_selection()
        self.backend = selection.normalized_backend()
        self.adb_path = selection.adb_path
        self.emulator_preset = selection.emulator_preset
        self.adb_server_port = selection.adb_server_port or adb_server_port_for_preset(selection.emulator_preset)
        self._adb.server_port = self.adb_server_port
        self._adb.preset_key = self.emulator_preset
        if self.backend != BACKEND_ADB:
            self.find_window()

    @property
    def is_adb(self) -> bool:
        return self.backend == BACKEND_ADB

    def is_connected(self) -> bool:
        if self.is_adb:
            return bool(self.adb_serial)
        return bool(self.hwnd)

    @staticmethod
    def is_blank_frame(frame) -> bool:
        if frame is None or getattr(frame, 'size', 0) == 0:
            return True
        return int(np.max(frame)) <= 3

    def find_window(self):
        '''Resolve the active game target based on saved settings.

        - ``google_play_games`` (default): pinned GPG selection or auto-detect ``CROSVM*``.
        - ``custom_window``: any Win32 emulator window / chosen child render surface.
        - ``adb``: connected Android emulator via ADB.
        '''
        selection = load_window_selection()
        self.backend = selection.normalized_backend()
        self.adb_path = selection.adb_path
        self.emulator_preset = selection.emulator_preset
        self.adb_server_port = selection.adb_server_port or adb_server_port_for_preset(selection.emulator_preset)
        self._adb.server_port = self.adb_server_port
        self._adb.preset_key = self.emulator_preset

        if self.backend == BACKEND_ADB:
            self.hwnd = 0
            self._capture_client_only = False
            serial = self._adb.ensure_device_online(
                serial=selection.adb_serial,
                endpoint=selection.adb_endpoint,
                configured_path=selection.adb_path,
            )
            if not serial:
                self.adb_serial = ''
                self._adb_size = None
                logger.warning(
                    'ADB emulator not reachable (serial=%r, endpoint=%r, server_port=%s). Open Settings -> Game window to check connection.',
                    selection.adb_serial,
                    selection.adb_endpoint,
                    self.adb_server_port or 5037,
                )
                return False
            self.adb_serial = serial
            self._adb_size = self._adb.get_screen_size(serial, configured_path=self.adb_path)
            logger.info('Connected to ADB emulator (serial=%s, server_port=%s, size=%s)', serial, self.adb_server_port or 5037, self._adb_size)
            return True

        self.adb_serial = ''
        self.adb_server_port = 0
        self._adb_size = None
        self._capture_client_only = False

        try:
            DESKTOP_ALL = 0x01FF
            hdesk = self.user32.OpenDesktopW('default', 0, False, DESKTOP_ALL)
            if hdesk:
                self.user32.SetThreadDesktop(hdesk)
        except Exception:
            pass

        if self.backend == BACKEND_CUSTOM_WINDOW:
            (hwnd, client_only) = self._resolve_custom_hwnd(selection)
            self.hwnd = hwnd
            self._capture_client_only = client_only
            if self.hwnd:
                logger.info(
                    'Custom emulator window resolved (HWND: %s, client_only=%s, title=%r, child=%r)',
                    self.hwnd,
                    self._capture_client_only,
                    selection.title,
                    selection.child_class,
                )
                return True
            logger.warning(
                'Custom emulator window not found (title=%r, top_class=%r, child=%r). Open Settings -> Game window to re-select it.',
                selection.title,
                selection.top_class,
                selection.child_class,
            )
            return False

        self.hwnd = self._resolve_hwnd(selection)
        if self.hwnd:
            how = 'pinned selection' if selection.is_set() else 'auto-detect'
            logger.info(f'''Window found via {how} (HWND: {self.hwnd})''')
            return True
        if selection.is_set():
            logger.warning(f'''Pinned game window not found (title={selection.title!r}, child={selection.child_class!r}); falling back to auto-detect.''')
            self.hwnd = self._auto_detect_child()
            if self.hwnd:
                logger.info(f'''Window found via auto-detect fallback (HWND: {self.hwnd})''')
                return True
        logger.warning(f'''Window not found: {self.window_name} (expect a titled window with a {_CHILD_CLASS_PREFIX!r}* surface, either as the top-level window itself or a descendant - Google Play Games). Open Settings -> Game window to pick it manually.''')
        return False

    def _get_class(self, hwnd):
        buf = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _get_title(self, hwnd):
        length = self.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ''
        buff = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(hwnd, buff, length + 1)
        return buff.value

    def _find_descendant(self, root_hwnd, predicate):
        '''Depth-first search for the first descendant whose class satisfies ``predicate``.'''
        EnumChildWindows = self.user32.EnumChildWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        found = {
            'hwnd': 0,
            'class': '',
        }

        def enum_child_cb(child_hwnd, lParam):
            cls = self._get_class(child_hwnd)
            if predicate(cls):
                found['hwnd'] = child_hwnd
                found['class'] = cls
                return False
            EnumChildWindows(child_hwnd, EnumWindowsProc(enum_child_cb), 0)
            return True

        EnumChildWindows(root_hwnd, EnumWindowsProc(enum_child_cb), 0)
        return (found['hwnd'], found['class'])

    def _find_crosvm_descendant(self, root_hwnd, preferred_class=''):
        '''Resolve a game-surface child: exact ``preferred_class`` first, then any ``CROSVM*``.'''
        if preferred_class:
            (hwnd, cls) = self._find_descendant(root_hwnd, (lambda c: c == preferred_class))
            if hwnd:
                return (hwnd, cls)
        return self._find_descendant(root_hwnd, (lambda c: c.upper().startswith(_CHILD_CLASS_PREFIX)))

    def _find_custom_surface_descendant(self, root_hwnd, preset_key: str = ''):
        '''Find a non-GPG emulator render child window if one exists.'''
        preset = EMULATOR_PRESETS.get(preset_key, {})
        preset_classes = tuple(preset.get('window_classes', ()))  # type: ignore[arg-type]
        for hint in preset_classes + CUSTOM_WINDOW_SURFACE_HINTS:
            (hwnd, cls) = self._find_descendant(
                root_hwnd,
                lambda c, h=hint: c == h or c.upper().startswith(h.upper()),
            )
            if hwnd:
                sz = self.window_pixel_size(hwnd)
                if sz and sz[0] >= 200 and sz[1] >= 150:
                    return (hwnd, cls)
        return (0, '')

    def _resolve_surface(self, top_hwnd, top_class, preferred_class=''):
        '''Resolve the game surface for a top-level window (Google Play Games mode).'''
        (hwnd, cls) = self._find_crosvm_descendant(top_hwnd, preferred_class)
        if hwnd:
            return (hwnd, cls)
        if top_class.upper().startswith(_CHILD_CLASS_PREFIX):
            return (top_hwnd, top_class)
        return (0, '')

    def _client_differs_from_window(self, hwnd) -> bool:
        try:
            wrect = wintypes.RECT()
            crect = wintypes.RECT()
            if not self.user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
                return False
            if not self.user32.GetClientRect(hwnd, ctypes.byref(crect)):
                return False
            ww = wrect.right - wrect.left
            wh = wrect.bottom - wrect.top
            cw = crect.right - crect.left
            ch = crect.bottom - crect.top
            return cw > 0 and ch > 0 and (cw != ww or ch != wh)
        except Exception:
            return False

    def _resolve_custom_hwnd(self, selection: WindowSelection) -> Tuple[int, bool]:
        '''Resolve a Win32 target window for ``custom_window`` mode.'''
        if not selection.is_set():
            return (0, False)

        wanted_title = selection.title.strip().lower()
        wanted_top_class = selection.top_class.strip()
        wanted_child = selection.child_class.strip()
        candidates = self.enumerate_windows(preset_key=selection.emulator_preset)

        def match_passes():
            # Pass 1: exact title + top_class
            for c in candidates:
                if wanted_title and c.title.strip().lower() != wanted_title:
                    continue
                if wanted_top_class and c.top_class != wanted_top_class:
                    continue
                yield c
            # Pass 2: substring title match with same top_class (handles dynamic FPS/instance titles)
            if wanted_title:
                for c in candidates:
                    if wanted_top_class and c.top_class != wanted_top_class:
                        continue
                    if wanted_title in c.title.strip().lower():
                        yield c

        seen = set()
        for cand in match_passes():
            if cand.top_hwnd in seen:
                continue
            seen.add(cand.top_hwnd)

            if wanted_child == TOP_LEVEL_SURFACE_TOKEN:
                return (cand.top_hwnd, self._client_differs_from_window(cand.top_hwnd))

            if wanted_child:
                (ch_hwnd, _) = self._find_descendant(cand.top_hwnd, lambda c: c == wanted_child)
                if ch_hwnd:
                    return (ch_hwnd, False)
                if cand.top_class == wanted_child:
                    return (cand.top_hwnd, self._client_differs_from_window(cand.top_hwnd))
                continue

            # Auto surface for custom window: prefer CROSVM or known emulator render surface, else top-level
            if cand.child_hwnd:
                return (cand.child_hwnd, False)
            if cand.custom_surface_hwnd:
                return (cand.custom_surface_hwnd, False)
            return (cand.top_hwnd, self._client_differs_from_window(cand.top_hwnd))

        return (0, False)

    def enumerate_windows(self, *, preset_key: str = '', backend: str = BACKEND_GPG):
        '''List visible, titled top-level windows with their resolved game/emulator surfaces.'''
        EnumWindows = self.user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        IsWindowVisible = self.user32.IsWindowVisible
        candidates: List[WindowCandidate] = []

        def enum_top_cb(hwnd, lParam):
            if IsWindowVisible(hwnd):
                title = self._get_title(hwnd)
                if title:
                    top_class = self._get_class(hwnd)
                    (child_hwnd, child_class) = self._resolve_surface(hwnd, top_class)
                    (custom_hwnd, custom_cls) = self._find_custom_surface_descendant(hwnd, preset_key=preset_key)
                    candidates.append(
                        WindowCandidate(
                            top_hwnd=hwnd,
                            title=title,
                            top_class=top_class,
                            child_hwnd=child_hwnd,
                            child_class=child_class,
                            custom_surface_hwnd=custom_hwnd,
                            custom_surface_class=custom_cls,
                        )
                    )
            return True

        EnumWindows(EnumWindowsProc(enum_top_cb), 0)
        if backend == BACKEND_CUSTOM_WINDOW:
            candidates.sort(key=lambda c: (not c.has_emulator_surface, c.title.lower()))
        else:
            candidates.sort(key=lambda c: (not c.is_game, c.title.lower()))
        return candidates

    def enumerate_descendants(self, root_hwnd, preset_key: str = ''):
        '''All descendant windows of ``root_hwnd`` (class, title, size, depth) for diagnostics.'''
        EnumChildWindows = self.user32.EnumChildWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        preset = EMULATOR_PRESETS.get(preset_key, {})
        extra_classes = tuple(preset.get('window_classes', ()))  # type: ignore[arg-type]
        results = []
        seen = set()

        def walk(parent_hwnd, depth):
            def cb(child_hwnd, lParam):
                if child_hwnd not in seen:
                    seen.add(child_hwnd)
                    cls = self._get_class(child_hwnd)
                    size = self.window_pixel_size(child_hwnd)
                    is_crosvm = cls.upper().startswith(_CHILD_CLASS_PREFIX)
                    is_emu = (not is_crosvm) and _is_emulator_surface_class(cls, extra_classes)
                    results.append(
                        DescendantInfo(
                            hwnd=child_hwnd,
                            cls=cls,
                            title=self._get_title(child_hwnd),
                            width=size[0] if size else 0,
                            height=size[1] if size else 0,
                            depth=depth,
                            is_surface=is_crosvm,
                            is_emulator_surface=is_emu,
                        )
                    )
                    walk(child_hwnd, depth + 1)
                return True

            EnumChildWindows(parent_hwnd, EnumWindowsProc(cb), 0)

        walk(root_hwnd, 0)
        return results

    def window_pixel_size(self, hwnd, *, client_only: bool = False):
        '''Pixel size of any HWND via ``GetClientRect`` (when ``client_only``) or ``GetWindowRect``.'''
        if not hwnd:
            return None

        try:
            rect = wintypes.RECT()
            if client_only:
                if not self.user32.GetClientRect(hwnd, ctypes.byref(rect)):
                    return None
            else:
                self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w <= 0 or h <= 0:
                return None
            return (int(w), int(h))
        except Exception:
            return None

    def _resolve_hwnd(self, selection):
        '''Resolve the game-surface HWND from a pinned GPG selection, or auto-detect when unset.'''
        if not selection.is_set():
            return self._auto_detect_child()
        wanted_title = selection.title.strip().lower()
        for cand in self.enumerate_windows():
            if wanted_title and cand.title.strip().lower() != wanted_title:
                continue
            if selection.top_class and cand.top_class != selection.top_class:
                continue
            (surface_hwnd, _) = self._resolve_surface(cand.top_hwnd, cand.top_class, selection.child_class)
            if not surface_hwnd:
                continue
            return surface_hwnd
        return 0

    def _auto_detect_child(self):
        """Default Google Play Games detection: a 'Clash of Clans' window with a CROSVM surface."""
        name = self.window_name.lower()
        for cand in self.enumerate_windows():
            if not cand.is_game:
                continue
            if name and name not in cand.title.lower():
                continue
            return cand.child_hwnd
        return 0

    def get_outer_pixel_size(self):
        '''Capture size in pixels (``(width, height)``) for the active backend.'''
        if self.is_adb:
            if not self.adb_serial and not self.find_window():
                return None
            if self._adb_size is None:
                self._adb_size = self._adb.get_screen_size(self.adb_serial, configured_path=self.adb_path)
            return self._adb_size

        if not self.hwnd and not self.find_window():
            return None

        return self.window_pixel_size(self.hwnd, client_only=self._capture_client_only)

    def _ensure_not_minimized(self):
        '''Restore the game root window when minimized.'''
        try:
            GA_ROOT = 2
            root = self.user32.GetAncestor(self.hwnd, GA_ROOT) or self.hwnd
            rect = wintypes.RECT()
            if not self.user32.GetWindowRect(root, ctypes.byref(rect)):
                return None
            if rect.left > -31999 and rect.top > -31999:
                return None
            logger.info('Game window minimized — restoring without activating to resume capture')
            self.user32.ShowWindow(root, 4)
            time.sleep(1.0)
        except Exception:
            logger.debug('Minimize check failed', exc_info=True)
        return None

    def capture_hwnd(self, target_hwnd: int, *, client_only: bool = False):
        '''Capture a screenshot of a specific Win32 HWND (used by Settings test and :meth:`screenshot`).'''
        if not target_hwnd:
            return None

        try:
            rect = wintypes.RECT()
            if client_only:
                if not self.user32.GetClientRect(target_hwnd, ctypes.byref(rect)):
                    return None
            else:
                self.user32.GetWindowRect(target_hwnd, ctypes.byref(rect))
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width <= 0 or height <= 0:
                return None
            hwndDC = self.user32.GetWindowDC(target_hwnd)
            mfcDC = self.gdi32.CreateCompatibleDC(hwndDC)
            hbitmap = self.gdi32.CreateCompatibleBitmap(hwndDC, width, height)
            self.gdi32.SelectObject(mfcDC, hbitmap)
            PW_CLIENTONLY = 1
            PW_RENDERFULLCONTENT = 2
            flags = (PW_RENDERFULLCONTENT | PW_CLIENTONLY) if client_only else PW_RENDERFULLCONTENT
            self.user32.PrintWindow(target_hwnd, mfcDC, flags)

            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ('biSize', wintypes.DWORD),
                    ('biWidth', ctypes.c_long),
                    ('biHeight', ctypes.c_long),
                    ('biPlanes', wintypes.WORD),
                    ('biBitCount', wintypes.WORD),
                    ('biCompression', wintypes.DWORD),
                    ('biSizeImage', wintypes.DWORD),
                    ('biXPelsPerMeter', ctypes.c_long),
                    ('biYPelsPerMeter', ctypes.c_long),
                    ('biClrUsed', wintypes.DWORD),
                    ('biClrImportant', wintypes.DWORD),
                ]

            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = width
            bmi.biHeight = -height
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0
            buf_size = width * height * 4
            buffer = (ctypes.c_byte * buf_size)()
            self.gdi32.GetDIBits(hwndDC, hbitmap, 0, height, ctypes.byref(buffer), ctypes.byref(bmi), 0)
            img = Image.frombuffer('RGBA', (width, height), bytes(buffer), 'raw', 'BGRA', 0, 1)
            frame = np.array(img)
            if frame.shape[2] == 4:
                frame = cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)
            else:
                frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            self.gdi32.DeleteObject(hbitmap)
            self.gdi32.DeleteDC(mfcDC)
            self.user32.ReleaseDC(target_hwnd, hwndDC)
            return frame
        except Exception as e:
            logger.error(f'''Screenshot failed: {e}''')
            return None

    def screenshot(self):
        '''Captures a screenshot from the active backend (Google Play Games, Custom Window, or ADB).'''
        lock = getattr(self, '_capture_lock', None)
        if lock is None:
            lock = threading.RLock()
            self._capture_lock = lock
        with lock:
            frame = None
            if self.is_adb:
                if not self.adb_serial and not self.find_window():
                    return None
                frame = self._adb.screenshot(self.adb_serial, configured_path=self.adb_path)
                if frame is not None:
                    h, w = frame.shape[:2]
                    self._adb_size = (int(w), int(h))
            else:
                if not self.hwnd and not self.find_window():
                    return None
                self._ensure_not_minimized()
                frame = self.capture_hwnd(self.hwnd, client_only=self._capture_client_only)
            if frame is not None:
                tracer = get_attack_tracer()
                if tracer.active:
                    tracer.record_frame(frame, source='screenshot')
            return frame
