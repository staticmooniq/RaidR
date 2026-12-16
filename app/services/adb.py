'''Android Debug Bridge (ADB) service for connecting RaidR to Android emulators.

Supports BlueStacks, LDPlayer, NoxPlayer, MEmu, MuMu Player, ApkStart,
Android Studio Emulator, and USB/Wi-Fi Android devices when selected in Settings.
'''
from __future__ import annotations
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import cv2
import numpy as np
from app.utils.logger import setup_logger

logger = setup_logger('AdbService')

COC_PACKAGE_NAME = 'com.supercell.clashofclans'
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0

EMULATOR_PRESETS: Dict[str, Dict[str, object]] = {
    'auto': {
        'label': 'Auto / Custom ADB',
        'default_endpoint': '127.0.0.1:5555',
        'adb_server_port': 0,
        'ports': (5555, 5557, 5565, 5575, 62001, 21503, 16384, 7555),
        'window_classes': (),
    },
    'apkstart': {
        'label': 'ApkStart (QEMU / Android 14)',
        'default_endpoint': '',
        'adb_server_port': 5044,
        'ports': (),
        'window_classes': ('Qt653QWindowIcon', 'subWin'),
    },
    'bluestacks': {
        'label': 'BlueStacks',
        'default_endpoint': '127.0.0.1:5555',
        'adb_server_port': 0,
        'ports': (5555, 5565, 5575, 5585),
        'window_classes': ('BlueStacksApp', 'Qt5154QWindowOwnDCIcon', 'Qt5QWindowOwnDCIcon', '_ctl.Window'),
    },
    'ldplayer': {
        'label': 'LDPlayer',
        'default_endpoint': '127.0.0.1:5555',
        'adb_server_port': 0,
        'ports': (5555, 5557, 5559),
        'window_classes': ('RenderWindow', 'subWin'),
    },
    'nox': {
        'label': 'NoxPlayer',
        'default_endpoint': '127.0.0.1:62001',
        'adb_server_port': 0,
        'ports': (62001, 62025, 62026),
        'window_classes': ('ScreenBoardClassWindow', 'QWidgetClassWindow'),
    },
    'memu': {
        'label': 'MEmu',
        'default_endpoint': '127.0.0.1:21503',
        'adb_server_port': 0,
        'ports': (21503, 21513, 21523),
        'window_classes': ('RenderWindow', 'MainWindow'),
    },
    'mumu': {
        'label': 'MuMu Player',
        'default_endpoint': '127.0.0.1:16384',
        'adb_server_port': 0,
        'ports': (16384, 7555, 16416),
        'window_classes': ('nemuwin', 'canvas'),
    },
}

CUSTOM_WINDOW_SURFACE_HINTS: Tuple[str, ...] = (
    'RenderWindow',
    'subWin',
    'ScreenBoardClassWindow',
    'nemuwin',
    'BlueStacksApp',
    'TheRender',
    'SDL_app',
    'Qt5154QWindowOwnDCIcon',
    'Qt5QWindowOwnDCIcon',
    'Qt653QWindowIcon',
)


@dataclass(frozen=True)
class AdbDevice:
    serial: str
    state: str
    model: str = ''
    product: str = ''
    device: str = ''

    @property
    def is_online(self) -> bool:
        return self.state == 'device'

    def display_label(self) -> str:
        extra_parts = []
        if self.model:
            extra_parts.append(self.model.replace('_', ' '))
        elif self.device:
            extra_parts.append(self.device)
        extra = f" ({', '.join(extra_parts)})" if extra_parts else ''
        return f'{self.serial}{extra} [{self.state}]'


@dataclass(frozen=True)
class TouchDeviceInfo:
    device_path: str
    x_min: int
    x_max: int
    y_min: int
    y_max: int
    type_b: bool


def adb_server_port_for_preset(preset_key: str) -> int:
    '''Return the preset's isolated ADB server port (0 means default 5037).'''
    preset = EMULATOR_PRESETS.get(preset_key, {})
    try:
        port = int(preset.get('adb_server_port', 0) or 0)
    except (TypeError, ValueError):
        return 0
    return port if 1 <= port <= 65535 else 0


def _apkstart_adb_paths() -> List[Path]:
    '''Candidate ``adb.exe`` paths inside an ApkStart installation or migrated dataDir.'''
    candidates: List[Path] = []
    roaming = os.environ.get('APPDATA', '')
    local = os.environ.get('LOCALAPPDATA', '')
    user = os.environ.get('USERPROFILE', '')

    data_roots: List[Path] = []
    if roaming:
        app_root = Path(roaming) / 'apkstart'
        settings_file = app_root / 'settings.json'
        try:
            if settings_file.is_file():
                cfg = json.loads(settings_file.read_text(encoding='utf-8'))
                if isinstance(cfg, dict):
                    for key in ('dataDir', 'runtimeDir', 'runtimePath'):
                        val = str(cfg.get(key, '') or '').strip()
                        if val:
                            data_roots.append(Path(val))
        except (OSError, json.JSONDecodeError):
            pass
        data_roots.append(app_root)

    if local:
        data_roots.extend([
            Path(local) / 'apkstart',
            Path(local) / 'Programs' / 'apkstart',
        ])
    if user:
        data_roots.append(Path(user) / 'apkstart')

    seen: set[Path] = set()
    for root in data_roots:
        if root in seen:
            continue
        seen.add(root)
        candidates.extend([
            root / 'runtime' / 'platform-tools' / 'adb.exe',
            root / 'platform-tools' / 'adb.exe',
        ])
    return candidates


def _candidate_adb_paths() -> List[Path]:
    candidates: List[Path] = []
    local = os.environ.get('LOCALAPPDATA', '')
    pf = os.environ.get('ProgramFiles', r'C:\Program Files')
    pf86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
    sys_drive = os.environ.get('SystemDrive', 'C:') + os.sep

    if local:
        candidates.extend([
            Path(local) / 'Android' / 'Sdk' / 'platform-tools' / 'adb.exe',
            Path(local) / 'platform-tools' / 'adb.exe',
        ])

    for root in {pf, pf86, sys_drive}:
        if not root:
            continue
        r = Path(root)
        candidates.extend([
            r / 'platform-tools' / 'adb.exe',
            r / 'BlueStacks_nxt' / 'HD-Adb.exe',
            r / 'BlueStacks' / 'HD-Adb.exe',
            r / 'LDPlayer' / 'LDPlayer9' / 'adb.exe',
            r / 'LDPlayer' / 'LDPlayer4.0' / 'adb.exe',
            r / 'LDPlayer' / 'LDPlayer4' / 'adb.exe',
            r / 'LDPlayer' / 'LDPlayer' / 'adb.exe',
            r / 'Nox' / 'bin' / 'nox_adb.exe',
            r / 'Nox' / 'bin' / 'adb.exe',
            r / 'Microvirt' / 'MEmu' / 'adb.exe',
            r / 'Netease' / 'MuMuPlayerGlobal-12.0' / 'shell' / 'adb.exe',
            r / 'Netease' / 'MuMuPlayer-12.0' / 'shell' / 'adb.exe',
            r / 'MuMu' / 'emulator' / 'nemu' / 'vmonitor' / 'bin' / 'adb_server.exe',
        ])
    candidates.extend(_apkstart_adb_paths())
    return candidates


def find_adb_executable(configured_path: str = '', *, preset_key: str = '') -> Optional[str]:
    '''Resolve an ADB executable path from explicit setting, preset runtime, PATH, or common installs.'''
    cfg = str(configured_path or '').strip()
    if cfg:
        p = Path(cfg)
        if p.is_file():
            return str(p)
        resolved = shutil.which(cfg)
        if resolved:
            return resolved

    if preset_key == 'apkstart':
        for cand in _apkstart_adb_paths():
            if cand.is_file():
                return str(cand)

    on_path = shutil.which('adb')
    if on_path:
        return on_path

    for cand in _candidate_adb_paths():
        if cand.is_file():
            return str(cand)
    return None


def normalize_endpoint(endpoint: str) -> str:
    ep = str(endpoint or '').strip()
    if not ep:
        return ''
    if ':' not in ep:
        return f'{ep}:5555'
    return ep


def parse_adb_devices(output: str) -> List[AdbDevice]:
    devices: List[AdbDevice] = []
    for raw_line in (output or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('List of devices') or line.startswith('*'):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        state = parts[1]
        kv: Dict[str, str] = {}
        for token in parts[2:]:
            if ':' in token:
                k, v = token.split(':', 1)
                kv[k] = v
        devices.append(
            AdbDevice(
                serial=serial,
                state=state,
                model=kv.get('model', ''),
                product=kv.get('product', ''),
                device=kv.get('device', ''),
            )
        )
    return devices


def parse_wm_size(output: str) -> Optional[Tuple[int, int]]:
    '''Parse ``adb shell wm size`` preferring Override size over Physical size.'''
    override_match = re.search(r'Override\s+size:\s*(\d+)\s*x\s*(\d+)', output or '', re.IGNORECASE)
    if override_match:
        w, h = int(override_match.group(1)), int(override_match.group(2))
        if w > 0 and h > 0:
            return (w, h)
    phys_match = re.search(r'Physical\s+size:\s*(\d+)\s*x\s*(\d+)', output or '', re.IGNORECASE)
    if phys_match:
        w, h = int(phys_match.group(1)), int(phys_match.group(2))
        if w > 0 and h > 0:
            return (w, h)
    return None


def decode_screencap_bytes(raw: bytes) -> Optional[np.ndarray]:
    '''Decode raw ``screencap`` framebuffer or PNG bytes into a BGR numpy frame.'''
    if not raw:
        return None

    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        arr = np.frombuffer(raw, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return frame if frame is not None and frame.size > 0 else None

    if len(raw) >= 16:
        w, h, fmt = struct.unpack_from('<III', raw, 0)
        if fmt == 1 and 0 < w <= 16384 and 0 < h <= 16384:
            pixel_bytes = w * h * 4
            offset = None
            if len(raw) == 12 + pixel_bytes:
                offset = 12
            elif len(raw) == 16 + pixel_bytes:
                offset = 16
            if offset is not None:
                rgba = np.frombuffer(raw, dtype=np.uint8, count=pixel_bytes, offset=offset).reshape((h, w, 4))
                return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)

    return None


def parse_getevent_touch_device(output: str) -> Optional[TouchDeviceInfo]:
    '''Find the Android multitouch input device from ``adb shell getevent -pl``.'''
    if not output:
        return None

    current_dev = ''
    x_bounds: Optional[Tuple[int, int]] = None
    y_bounds: Optional[Tuple[int, int]] = None
    type_b = False
    best: Optional[TouchDeviceInfo] = None

    def flush():
        nonlocal best
        if current_dev and x_bounds and y_bounds:
            if x_bounds[1] > x_bounds[0] and y_bounds[1] > y_bounds[0]:
                info = TouchDeviceInfo(
                    device_path=current_dev,
                    x_min=x_bounds[0],
                    x_max=x_bounds[1],
                    y_min=y_bounds[0],
                    y_max=y_bounds[1],
                    type_b=type_b,
                )
                if best is None or (info.type_b and not best.type_b):
                    best = info

    for raw_line in output.splitlines():
        dev_match = re.match(r'^add device \d+:\s*(.+)$', raw_line.strip())
        if dev_match:
            flush()
            current_dev = dev_match.group(1).strip()
            x_bounds = None
            y_bounds = None
            type_b = False
            continue

        if not current_dev:
            continue

        if 'ABS_MT_SLOT' in raw_line or re.search(r'\b002f\b', raw_line):
            type_b = True

        min_m = re.search(r'\bmin\s+(-?\d+)', raw_line)
        max_m = re.search(r'\bmax\s+(-?\d+)', raw_line)
        if not (min_m and max_m):
            continue
        lo, hi = int(min_m.group(1)), int(max_m.group(1))
        if 'ABS_MT_POSITION_X' in raw_line or re.search(r'\b0035\b', raw_line):
            x_bounds = (lo, hi)
        elif 'ABS_MT_POSITION_Y' in raw_line or re.search(r'\b0036\b', raw_line):
            y_bounds = (lo, hi)

    flush()
    return best


def _map_to_axis(val: float, size: int, axis_min: int, axis_max: int) -> int:
    if size <= 1:
        return axis_min
    ratio = max(0.0, min(1.0, float(val) / float(size - 1)))
    return int(round(axis_min + ratio * (axis_max - axis_min)))


def build_pinch_shell_script(
    touch: TouchDeviceInfo,
    cx: int,
    cy: int,
    screen_w: int,
    screen_h: int,
    *,
    upward: bool = False,
    steps: int = 8,
) -> str:
    '''Build an ``adb shell`` ``sendevent`` script performing a two-finger pinch zoom.

    ``upward=True`` spreads two fingers apart (zoom in); ``upward=False`` pinches
    them together (zoom out).
    '''
    EV_SYN, SYN_REPORT, SYN_MT_REPORT = 0, 0, 2
    EV_KEY, BTN_TOUCH = 1, 330
    EV_ABS = 3
    ABS_MT_SLOT = 47
    ABS_MT_TOUCH_MAJOR = 48
    ABS_MT_POSITION_X = 53
    ABS_MT_POSITION_Y = 54
    ABS_MT_TRACKING_ID = 57

    dev = touch.device_path
    span = max(80.0, min(screen_w, screen_h) * 0.22)
    near = max(24.0, min(screen_w, screen_h) * 0.045)
    r_start = near if upward else span
    r_end = span if upward else near

    # Clamp center so fingers stay comfortably inside screen bounds
    margin = int(max(span, near) + 20)
    safe_cx = max(margin, min(max(margin, screen_w - margin), int(cx)))
    safe_cy = max(margin, min(max(margin, screen_h - margin), int(cy)))

    cmds: List[str] = []

    def ev(etype: int, code: int, value: int) -> None:
        cmds.append(f'sendevent {dev} {etype} {code} {value}')

    n = max(3, int(steps))
    for i in range(n + 1):
        t = i / float(n)
        rad = r_start + (r_end - r_start) * t
        dx = rad * 0.85
        dy = rad * 0.45
        p1x = _map_to_axis(safe_cx - dx, screen_w, touch.x_min, touch.x_max)
        p1y = _map_to_axis(safe_cy - dy, screen_h, touch.y_min, touch.y_max)
        p2x = _map_to_axis(safe_cx + dx, screen_w, touch.x_min, touch.x_max)
        p2y = _map_to_axis(safe_cy + dy, screen_h, touch.y_min, touch.y_max)

        if touch.type_b:
            ev(EV_ABS, ABS_MT_SLOT, 0)
            if i == 0:
                ev(EV_ABS, ABS_MT_TRACKING_ID, 1)
                ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 5)
            ev(EV_ABS, ABS_MT_POSITION_X, p1x)
            ev(EV_ABS, ABS_MT_POSITION_Y, p1y)

            ev(EV_ABS, ABS_MT_SLOT, 1)
            if i == 0:
                ev(EV_ABS, ABS_MT_TRACKING_ID, 2)
                ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 5)
            ev(EV_ABS, ABS_MT_POSITION_X, p2x)
            ev(EV_ABS, ABS_MT_POSITION_Y, p2y)

            if i == 0:
                ev(EV_KEY, BTN_TOUCH, 1)
            ev(EV_SYN, SYN_REPORT, 0)
        else:
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1)
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 5)
            ev(EV_ABS, ABS_MT_POSITION_X, p1x)
            ev(EV_ABS, ABS_MT_POSITION_Y, p1y)
            ev(EV_SYN, SYN_MT_REPORT, 0)

            ev(EV_ABS, ABS_MT_TRACKING_ID, 2)
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 5)
            ev(EV_ABS, ABS_MT_POSITION_X, p2x)
            ev(EV_ABS, ABS_MT_POSITION_Y, p2y)
            ev(EV_SYN, SYN_MT_REPORT, 0)

            if i == 0:
                ev(EV_KEY, BTN_TOUCH, 1)
            ev(EV_SYN, SYN_REPORT, 0)

        if i < n:
            cmds.append('sleep 0.015')

    if touch.type_b:
        ev(EV_ABS, ABS_MT_SLOT, 0)
        ev(EV_ABS, ABS_MT_TRACKING_ID, -1)
        ev(EV_ABS, ABS_MT_SLOT, 1)
        ev(EV_ABS, ABS_MT_TRACKING_ID, -1)
    else:
        ev(EV_SYN, SYN_MT_REPORT, 0)
    ev(EV_KEY, BTN_TOUCH, 0)
    ev(EV_SYN, SYN_REPORT, 0)

    return '; '.join(cmds)


class AdbService:
    '''Stateless + lightly cached wrapper around ``adb`` CLI commands.'''

    def __init__(self, server_port: int = 0, preset_key: str = ''):
        self._touch_cache: Dict[str, Optional[TouchDeviceInfo]] = {}
        self._touch_warned: set[str] = set()
        self.server_port: int = int(server_port or 0)
        self.preset_key: str = str(preset_key or '')

    def executable(self, configured_path: str = '', *, preset_key: str = '') -> Optional[str]:
        return find_adb_executable(configured_path, preset_key=preset_key or self.preset_key)

    def _effective_port(self, server_port: int = 0, preset_key: str = '') -> int:
        if server_port and 1 <= int(server_port) <= 65535:
            return int(server_port)
        if self.server_port and 1 <= int(self.server_port) <= 65535:
            return int(self.server_port)
        return adb_server_port_for_preset(preset_key or self.preset_key)

    def _run(
        self,
        args: List[str],
        *,
        configured_path: str = '',
        serial: str = '',
        timeout: float = 8.0,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Tuple[int, bytes, str]:
        exe = self.executable(configured_path, preset_key=preset_key)
        if not exe:
            return (-1, b'', 'ADB executable not found.')

        cmd = [exe]
        if serial:
            cmd.extend(['-s', serial])
        cmd.extend(args)

        eff_port = self._effective_port(server_port, preset_key)
        env = None
        if eff_port > 0:
            env = os.environ.copy()
            env['ANDROID_ADB_SERVER_PORT'] = str(eff_port)

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout,
                env=env,
                creationflags=_SUBPROCESS_FLAGS,
            )
            err = proc.stderr.decode('utf-8', errors='replace').strip()
            return (proc.returncode, proc.stdout, err)
        except subprocess.TimeoutExpired:
            return (-2, b'', f'ADB command timed out after {timeout:.0f}s')
        except OSError as exc:
            return (-1, b'', str(exc))

    def list_devices(
        self,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Tuple[List[AdbDevice], Optional[str]]:
        rc, out, err = self._run(
            ['devices', '-l'],
            configured_path=configured_path,
            timeout=6.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        if rc != 0:
            msg = err or out.decode('utf-8', errors='replace').strip() or 'Could not query ADB devices.'
            return ([], msg)
        text = out.decode('utf-8', errors='replace')
        return (parse_adb_devices(text), None)

    def connect(
        self,
        endpoint: str,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Tuple[bool, str]:
        ep = normalize_endpoint(endpoint)
        if not ep:
            return (False, 'Enter an ADB host:port (e.g. 127.0.0.1:5555).')
        rc, out, err = self._run(
            ['connect', ep],
            configured_path=configured_path,
            timeout=6.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        text = (out.decode('utf-8', errors='replace') + '\n' + err).strip()
        lower = text.lower()
        if rc == 0 and ('connected to' in lower or 'already connected' in lower) and 'cannot connect' not in lower and 'unable to connect' not in lower:
            return (True, text or f'Connected to {ep}')
        return (False, text or f'Could not connect to {ep}')

    def disconnect(
        self,
        endpoint: str,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Tuple[bool, str]:
        ep = normalize_endpoint(endpoint)
        if not ep:
            return (False, 'No endpoint specified.')
        rc, out, err = self._run(
            ['disconnect', ep],
            configured_path=configured_path,
            timeout=5.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        text = (out.decode('utf-8', errors='replace') + '\n' + err).strip()
        return (rc == 0, text)

    @staticmethod
    def _is_port_open(host: str, port: int, timeout: float = 0.12) -> bool:
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                return True
        except OSError:
            return False

    def scan_emulator_ports(
        self,
        preset_key: str = 'auto',
        configured_path: str = '',
        *,
        server_port: int = 0,
    ) -> Tuple[List[AdbDevice], List[str], Optional[str]]:
        '''Probe open local emulator ADB ports, connect to them, and list devices.'''
        eff_preset = preset_key or self.preset_key or 'auto'
        eff_port = self._effective_port(server_port, eff_preset)
        exe = self.executable(configured_path, preset_key=eff_preset)
        if not exe:
            return ([], [], 'ADB executable not found.')

        preset = EMULATOR_PRESETS.get(eff_preset, EMULATOR_PRESETS['auto'])
        ports = preset.get('ports', EMULATOR_PRESETS['auto']['ports'])
        notes: List[str] = []
        for port in ports:  # type: ignore[union-attr]
            if self._is_port_open('127.0.0.1', int(port)):
                ok, msg = self.connect(
                    f'127.0.0.1:{port}',
                    configured_path=exe,
                    server_port=eff_port,
                    preset_key=eff_preset,
                )
                if ok:
                    notes.append(f'127.0.0.1:{port}')
                else:
                    logger.debug('Port %s open but adb connect failed: %s', port, msg)

        devices, err = self.list_devices(configured_path=exe, server_port=eff_port, preset_key=eff_preset)
        return (devices, notes, err)

    def ensure_device_online(
        self,
        serial: str = '',
        endpoint: str = '',
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Optional[str]:
        '''Verify target ADB device is online, trying ``connect(endpoint)`` if needed. Returns resolved serial or None.'''
        devices, err = self.list_devices(
            configured_path=configured_path,
            server_port=server_port,
            preset_key=preset_key,
        )
        if err:
            logger.warning('ADB list_devices failed: %s', err)
            return None

        online = [d for d in devices if d.is_online]
        wanted = str(serial or '').strip()
        ep = normalize_endpoint(endpoint)

        if wanted:
            for d in online:
                if d.serial == wanted:
                    return d.serial

        if ep:
            for d in online:
                if d.serial == ep:
                    return d.serial
            ok, _ = self.connect(
                ep,
                configured_path=configured_path,
                server_port=server_port,
                preset_key=preset_key,
            )
            if ok:
                devices, _ = self.list_devices(
                    configured_path=configured_path,
                    server_port=server_port,
                    preset_key=preset_key,
                )
                online = [d for d in devices if d.is_online]
                for d in online:
                    if d.serial == wanted or d.serial == ep:
                        return d.serial

        if not wanted and len(online) == 1:
            return online[0].serial
        return None

    def screenshot(
        self,
        serial: str,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Optional[np.ndarray]:
        if not serial:
            return None
        rc, out, _err = self._run(
            ['exec-out', 'screencap'],
            configured_path=configured_path,
            serial=serial,
            timeout=8.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        if rc == 0:
            frame = decode_screencap_bytes(out)
            if frame is not None:
                return frame

        rc, out, err = self._run(
            ['exec-out', 'screencap', '-p'],
            configured_path=configured_path,
            serial=serial,
            timeout=8.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        if rc != 0:
            logger.warning('ADB screencap failed on %s: %s', serial, err)
            return None
        frame = decode_screencap_bytes(out)
        if frame is None:
            logger.warning('ADB screencap returned undecodable bytes (%d bytes) on %s', len(out), serial)
        return frame

    def get_screen_size(
        self,
        serial: str,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Optional[Tuple[int, int]]:
        '''Return current ``(width, height)`` in the active orientation.'''
        frame = self.screenshot(
            serial,
            configured_path=configured_path,
            server_port=server_port,
            preset_key=preset_key,
        )
        if frame is not None:
            h, w = frame.shape[:2]
            if w > 0 and h > 0:
                return (int(w), int(h))

        rc, out, _ = self._run(
            ['shell', 'wm', 'size'],
            configured_path=configured_path,
            serial=serial,
            timeout=4.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        if rc == 0:
            return parse_wm_size(out.decode('utf-8', errors='replace'))
        return None

    def tap(
        self,
        serial: str,
        x: int,
        y: int,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> bool:
        if not serial:
            return False
        rc, _, err = self._run(
            ['shell', 'input', 'tap', str(int(x)), str(int(y))],
            configured_path=configured_path,
            serial=serial,
            timeout=5.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        if rc != 0:
            logger.debug('ADB tap failed on %s: %s', serial, err)
            return False
        return True

    def swipe(
        self,
        serial: str,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 300,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> bool:
        if not serial:
            return False
        dur = max(50, int(duration_ms))
        rc, _, err = self._run(
            ['shell', 'input', 'swipe', str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(dur)],
            configured_path=configured_path,
            serial=serial,
            timeout=max(5.0, dur / 1000.0 + 3.0),
            server_port=server_port,
            preset_key=preset_key,
        )
        if rc != 0:
            logger.debug('ADB swipe failed on %s: %s', serial, err)
            return False
        return True

    def scroll_list(
        self,
        serial: str,
        x: int,
        y: int,
        amount: int,
        *,
        upward: bool = False,
        screen_size: Optional[Tuple[int, int]] = None,
        configured_path: str = '',
        server_port: int = 0,
        preset_key: str = '',
    ) -> bool:
        if not serial:
            return False
        w, h = screen_size if screen_size and screen_size[0] > 0 and screen_size[1] > 0 else (1920, 1080)
        cx = max(20, min(w - 20, int(x)))
        cy = max(80, min(h - 80, int(y)))
        swipes = min(3, max(1, (int(amount) + 3) // 4)) if int(amount) > 3 else 1
        delta = max(90, min(int(h * 0.32), int(h * (0.14 if swipes == 1 else 0.28))))
        half = delta // 2
        y_top = max(40, cy - half)
        y_bot = min(h - 40, cy + half)
        # Swipe finger UP (bottom -> top) to scroll down; swipe DOWN (top -> bottom) to scroll up.
        y_start, y_end = (y_top, y_bot) if upward else (y_bot, y_top)
        ok = True
        for _ in range(swipes):
            if not self.swipe(
                serial,
                cx,
                y_start,
                cx,
                y_end,
                duration_ms=260,
                configured_path=configured_path,
                server_port=server_port,
                preset_key=preset_key,
            ):
                ok = False
        return ok

    def _get_touch_device(
        self,
        serial: str,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Optional[TouchDeviceInfo]:
        if serial in self._touch_cache:
            return self._touch_cache[serial]
        rc, out, _ = self._run(
            ['shell', 'getevent', '-pl'],
            configured_path=configured_path,
            serial=serial,
            timeout=5.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        info = parse_getevent_touch_device(out.decode('utf-8', errors='replace')) if rc == 0 else None
        self._touch_cache[serial] = info
        return info

    def pinch_zoom(
        self,
        serial: str,
        x: int,
        y: int,
        amount: int,
        *,
        upward: bool = False,
        screen_size: Optional[Tuple[int, int]] = None,
        configured_path: str = '',
        server_port: int = 0,
        preset_key: str = '',
    ) -> bool:
        if not serial:
            return False
        touch = self._get_touch_device(
            serial,
            configured_path=configured_path,
            server_port=server_port,
            preset_key=preset_key,
        )
        if touch is None:
            if serial not in self._touch_warned:
                self._touch_warned.add(serial)
                logger.warning('ADB pinch zoom unavailable on %s (no ABS_MT touchscreen found in getevent -pl).', serial)
            return False
        w, h = screen_size if screen_size and screen_size[0] > 0 and screen_size[1] > 0 else (1920, 1080)
        pinches = min(3, max(1, (int(amount) + 5) // 6))
        steps = 8 if pinches == 1 else 10
        script = build_pinch_shell_script(touch, x, y, w, h, upward=upward, steps=steps)
        ok = True
        for _ in range(pinches):
            rc, _, err = self._run(
                ['shell', script],
                configured_path=configured_path,
                serial=serial,
                timeout=6.0,
                server_port=server_port,
                preset_key=preset_key,
            )
            if rc != 0:
                logger.debug('ADB pinch zoom failed on %s: %s', serial, err)
                ok = False
                break
        return ok

    def launch_clash(
        self,
        serial: str,
        configured_path: str = '',
        *,
        server_port: int = 0,
        preset_key: str = '',
    ) -> Tuple[bool, str]:
        if not serial:
            return (False, 'No ADB device selected.')
        rc, out, err = self._run(
            ['shell', 'monkey', '-p', COC_PACKAGE_NAME, '-c', 'android.intent.category.LAUNCHER', '1'],
            configured_path=configured_path,
            serial=serial,
            timeout=8.0,
            server_port=server_port,
            preset_key=preset_key,
        )
        text = (out.decode('utf-8', errors='replace') + '\n' + err).strip()
        if rc == 0 and 'no activities found' not in text.lower():
            return (True, f'Launched Clash of Clans on ADB device {serial}.')
        return (False, f'Could not launch Clash of Clans on {serial}: {text or "package not found"}')
