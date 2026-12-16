'''Manual game-window and emulator connection selection (JSON) under LOCALAPPDATA\\RaidR.

Defaults to Google Play Games (PC) auto-detection. When configured in Settings, also
supports Android emulators via ADB (BlueStacks, LDPlayer, Nox, MEmu, MuMu, etc.) or
arbitrary Win32 emulator windows.
'''
from __future__ import annotations
import json
from dataclasses import asdict, dataclass
from typing import Any
from app.utils.common import atomic_write_text, ensure_dir, get_user_app_data_dir

WINDOW_SELECTION_FILENAME = 'window.json'

BACKEND_GPG = 'google_play_games'
BACKEND_ADB = 'adb'
BACKEND_CUSTOM_WINDOW = 'custom_window'
BACKEND_OPTIONS = (BACKEND_GPG, BACKEND_ADB, BACKEND_CUSTOM_WINDOW)


def normalize_backend(raw: Any) -> str:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in BACKEND_OPTIONS:
            return val
    return BACKEND_GPG


def _normalize_adb_server_port(raw: Any) -> int:
    try:
        port = int(str(raw).strip()) if raw not in (None, '') else 0
    except (TypeError, ValueError):
        return 0
    return port if 1 <= port <= 65535 else 0


@dataclass
class WindowSelection:
    '''User-configured emulator / game-window connection.

    By default ``backend == BACKEND_GPG`` with empty fields, which triggers the
    standard Google Play Games (PC) ``CROSVM`` auto-detection.
    '''
    title: str = ''
    top_class: str = ''
    child_class: str = ''
    backend: str = BACKEND_GPG
    adb_path: str = ''
    adb_serial: str = ''
    adb_endpoint: str = ''
    emulator_preset: str = ''
    adb_server_port: int = 0

    def normalized_backend(self) -> str:
        return normalize_backend(self.backend)

    def is_set(self) -> bool:
        b = self.normalized_backend()
        if b == BACKEND_ADB:
            return bool(
                self.adb_serial.strip()
                or self.adb_endpoint.strip()
                or _normalize_adb_server_port(self.adb_server_port) > 0
            )
        if b == BACKEND_CUSTOM_WINDOW:
            return bool(self.title.strip() or self.top_class.strip() or self.child_class.strip())
        return bool(self.title.strip() or self.child_class.strip())


def get_window_selection_path():
    dest = get_user_app_data_dir() / WINDOW_SELECTION_FILENAME
    ensure_dir(dest.parent)
    return dest


def load_window_selection() -> WindowSelection:
    path = get_window_selection_path()
    if not path.is_file():
        return WindowSelection()

    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return WindowSelection()
        return WindowSelection(
            title=str(raw.get('title', '') or ''),
            top_class=str(raw.get('top_class', '') or ''),
            child_class=str(raw.get('child_class', '') or ''),
            backend=normalize_backend(raw.get('backend', BACKEND_GPG)),
            adb_path=str(raw.get('adb_path', '') or ''),
            adb_serial=str(raw.get('adb_serial', '') or ''),
            adb_endpoint=str(raw.get('adb_endpoint', '') or ''),
            emulator_preset=str(raw.get('emulator_preset', '') or ''),
            adb_server_port=_normalize_adb_server_port(raw.get('adb_server_port', 0)),
        )
    except (json.JSONDecodeError, OSError):
        return WindowSelection()


def save_window_selection(selection: WindowSelection) -> None:
    path = get_window_selection_path()
    normalized = WindowSelection(
        title=str(getattr(selection, 'title', '') or ''),
        top_class=str(getattr(selection, 'top_class', '') or ''),
        child_class=str(getattr(selection, 'child_class', '') or ''),
        backend=normalize_backend(getattr(selection, 'backend', BACKEND_GPG)),
        adb_path=str(getattr(selection, 'adb_path', '') or ''),
        adb_serial=str(getattr(selection, 'adb_serial', '') or ''),
        adb_endpoint=str(getattr(selection, 'adb_endpoint', '') or ''),
        emulator_preset=str(getattr(selection, 'emulator_preset', '') or ''),
        adb_server_port=_normalize_adb_server_port(getattr(selection, 'adb_server_port', 0)),
    )
    payload = asdict(normalized)
    atomic_write_text(path, json.dumps(payload, indent=2), encoding='utf-8')


def clear_window_selection() -> None:
    '''Remove any saved selection so default Google Play Games auto-detection is used again.'''
    path = get_window_selection_path()

    try:
        path.unlink()
        return None
    except FileNotFoundError:
        return None
    except OSError:
        save_window_selection(WindowSelection())
        return None
