"""
RaidR — In-Built Game Launcher Service.
Launches Clash of Clans via Google Play Games PC (default) or an ADB-connected emulator.
"""
from __future__ import annotations
import os
import subprocess
from typing import Tuple
from app.services.adb import AdbService, adb_server_port_for_preset
from app.utils.logger import setup_logger
from app.utils.window_settings_store import BACKEND_ADB, BACKEND_CUSTOM_WINDOW, load_window_selection

logger = setup_logger('GameLauncher')

_COC_URI = 'googleplaygames://launch/?id=com.supercell.clashofclans&lid=1&pid=1'
_BOOTSTRAPPER_PATHS = [
    r'C:\Program Files\Google\Play Games\Bootstrapper.exe',
    r'C:\Program Files (x86)\Google\Play Games\Bootstrapper.exe',
]
_SHORTCUT_PATHS = [
    os.path.expandvars(r'%APPDATA%\Microsoft\Windows\Start Menu\Programs\Google Play Games\Clash of Clans.lnk'),
    os.path.expandvars(r'%ProgramData%\Microsoft\Windows\Start Menu\Programs\Google Play Games\Clash of Clans.lnk'),
    os.path.expandvars(r'%USERPROFILE%\Desktop\Clash of Clans.lnk'),
    os.path.expandvars(r'%PUBLIC%\Desktop\Clash of Clans.lnk'),
]


def launch_clash_of_clans() -> Tuple[bool, str]:
    """
    Attempts to launch Clash of Clans using the active emulator backend.
    Defaults to Google Play Games PC unless switched in Settings.
    """
    selection = load_window_selection()
    backend = selection.normalized_backend()

    if backend == BACKEND_ADB:
        server_port = selection.adb_server_port or adb_server_port_for_preset(selection.emulator_preset)
        adb = AdbService(server_port=server_port, preset_key=selection.emulator_preset)
        serial = adb.ensure_device_online(
            serial=selection.adb_serial,
            endpoint=selection.adb_endpoint,
            configured_path=selection.adb_path,
        )
        if not serial:
            return False, 'ADB emulator not connected. Start your emulator and verify connection in Settings → Game window.'
        return adb.launch_clash(serial, configured_path=selection.adb_path)

    if backend == BACKEND_CUSTOM_WINDOW:
        return False, 'Custom Window mode is active — launch Clash of Clans inside your emulator window directly.'

    logger.info("Attempting to launch Clash of Clans via Google Play Games PC...")

    # Method 1: Protocol handler via Windows Shell
    try:
        os.startfile(_COC_URI)
        logger.info("Dispatched launch command via Google Play Games protocol URI")
        return True, "Launched Clash of Clans via Google Play Games protocol."
    except Exception as e:
        logger.debug("Protocol launch failed: %s", e)

    # Method 2: Bootstrapper executable
    for bootstrapper in _BOOTSTRAPPER_PATHS:
        if os.path.isfile(bootstrapper):
            try:
                subprocess.Popen([bootstrapper, _COC_URI])
                logger.info("Launched Clash of Clans via Bootstrapper: %s", bootstrapper)
                return True, "Launched Clash of Clans via Google Play Games Bootstrapper."
            except Exception as e:
                logger.debug("Bootstrapper launch failed for %s: %s", bootstrapper, e)

    # Method 3: Windows Shortcuts (.lnk)
    for shortcut in _SHORTCUT_PATHS:
        if os.path.isfile(shortcut):
            try:
                os.startfile(shortcut)
                logger.info("Launched Clash of Clans via shortcut: %s", shortcut)
                return True, f"Launched Clash of Clans via shortcut: {os.path.basename(shortcut)}"
            except Exception as e:
                logger.debug("Shortcut launch failed for %s: %s", shortcut, e)

    # Method 4: CMD fallback
    try:
        subprocess.Popen(['cmd.exe', '/c', 'start', '', _COC_URI], shell=False)
        logger.info("Dispatched launch command via shell start fallback")
        return True, "Launched Clash of Clans via shell command."
    except Exception as e:
        logger.error("All launch pathways failed: %s", e)
        return False, f"Could not launch game automatically: {e}"
