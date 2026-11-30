'''Main application window — Horizontal Frosted Glass Shell.'''
from __future__ import annotations
import platform
import sys
from PySide6.QtCore import QSettings, QTimer, Qt, QPropertyAnimation, QEasingCurve, QUrl
from PySide6.QtGui import QCloseEvent, QPainter, QLinearGradient, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMainWindow, QStackedWidget,
    QStatusBar, QVBoxLayout, QWidget, QButtonGroup, QPushButton, QFrame,
    QGraphicsOpacityEffect
)
from app import __version__
from app.services.updater import UpdateCheckerThread, UpdateInfo
from app.ui.qt.branding import apply_app_icon, logo_pixmap
from app.ui.qt.bot_controller import BotController
from app.ui.qt.compact_run_window import CompactRunWindow
from app.ui.qt.dialogs import show_error
from app.ui.qt.pages.logs import LogsPage
from app.ui.qt.pages.run import RunPage
from app.ui.qt.pages.settings import SettingsPage
from app.ui.qt.taskbar_thumb_qt import QtTaskbarThumb
from app.ui.qt.theme import TOKENS, WINDOW_DEFAULT, WINDOW_MIN, NAV_HEIGHT
from app.ui.qt.touch_overlay import TouchOverlay
from app.ui.qt.update_dialog import UpdateBannerWidget

PAGE_KEYS = [
    'run',
    'settings',
    'logs'
]
PAGE_LABELS = [
    'Run',
    'Settings',
    'Logs'
]


class _FrostedContainer(QWidget):
    """Background container providing a sleek dark canvas matching the reference theme."""
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        grad = QLinearGradient(0, 0, self.width(), self.height())
        c1 = TOKENS.get('bg_c1', '#11151C')
        c2 = TOKENS.get('bg_c2', '#151A24')
        c3 = TOKENS.get('bg_c3', '#121620')
        grad.setColorAt(0.0, QColor(c1))
        grad.setColorAt(0.5, QColor(c2))
        grad.setColorAt(1.0, QColor(c3))
        painter.fillRect(self.rect(), grad)


class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle('RaidR')
        self.resize(*WINDOW_DEFAULT)
        self.setMinimumSize(*WINDOW_MIN)
        self._settings = QSettings('RaidR', 'UI')
        self._migrate_legacy_ui_settings()
        self._controller = BotController(bot_version=__version__)
        self._overlay = TouchOverlay(self._controller._bot.window)
        self._compact_window = CompactRunWindow(self._controller, settings=self._settings)
        self._controller.touchOccurred.connect(self._overlay.add_touch)
        self._controller.trackersUpdated.connect(self._overlay.set_trackers)
        self._controller.lootChanged.connect(self._compact_window.set_collected_loot)
        self._controller.foundLootChanged.connect(self._compact_window.set_found_loot)
        self._compact_window.closeRequested.connect(self._restore_from_compact)
        self._taskbar = None
        self._taskbar_setup_attempts = 0
        self._taskbar_setup_done = False

        central = _FrostedContainer()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Horizontal Top Navigation Bar
        navbar = QFrame()
        navbar.setObjectName('NavBar')
        navbar.setFixedHeight(NAV_HEIGHT)
        nav_layout = QHBoxLayout(navbar)
        nav_layout.setContentsMargins(20, 0, 20, 0)
        nav_layout.setSpacing(12)

        # Brand (Logo removed)
        self._brand_label = QLabel(f'''<span style="color:{TOKENS['primary']}">Raid</span><span style="color:{TOKENS['text']}">R</span>''')
        self._brand_label.setObjectName('Brand')
        self._brand_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        nav_layout.addWidget(self._brand_label)

        nav_layout.addSpacing(24)

        # Top Horizontal Tabs
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons = []

        for i, label in enumerate(PAGE_LABELS):
            btn = QPushButton(label)
            btn.setProperty('role', 'nav_tab')
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if i == 0:
                btn.setChecked(True)
            self._nav_group.addButton(btn, i)
            self._nav_buttons.append(btn)
            nav_layout.addWidget(btn)

        nav_layout.addStretch()

        # Update Available Button in NavBar (hidden until update detected)
        self._nav_update_btn = QPushButton("Update Available")
        self._nav_update_btn.setProperty("role", "nav_tab")
        self._nav_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._nav_update_btn.setVisible(False)
        self._nav_update_btn.setStyleSheet(f"""
            QPushButton {{
                background: {TOKENS.get('primary', '#E11D48')};
                color: {TOKENS.get('on_primary', '#FFFFFF')};
                border: 1px solid rgba(255, 255, 255, 0.35);
                border-radius: 9px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton:hover {{
                filter: brightness(1.15);
            }}
        """)
        self._nav_update_btn.clicked.connect(lambda: self._update_banner._open_update_dialog())
        nav_layout.addWidget(self._nav_update_btn)

        # Join Discord Button
        self._discord_btn = QPushButton("Join Discord")
        self._discord_btn.setProperty("role", "nav_tab")
        self._discord_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._discord_btn.setToolTip("Join our Discord community: https://discord.gg/TWwc4W6eMq")
        self._discord_btn.setStyleSheet("""
            QPushButton {
                background: rgba(88, 101, 242, 0.15);
                color: #FFFFFF;
                border: 1px solid rgba(88, 101, 242, 0.45);
                border-radius: 9px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: #5865F2;
                color: #FFFFFF;
                border: 1px solid #7983F5;
            }
            QPushButton:pressed {
                background: #4752C4;
            }
        """)
        self._discord_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://discord.gg/TWwc4W6eMq")))
        nav_layout.addWidget(self._discord_btn)
        nav_layout.addSpacing(10)

        # Launch Game Button in Navbar
        self._nav_launch_btn = QPushButton("Launch Game")
        self._nav_launch_btn.setProperty("role", "nav_tab")
        self._nav_launch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._nav_launch_btn.setToolTip("Launch Clash of Clans via Google Play Games PC")
        self._nav_launch_btn.setStyleSheet("""
            QPushButton {
                background: rgba(34, 197, 94, 0.15);
                color: #22C55E;
                border: 1px solid rgba(34, 197, 94, 0.45);
                border-radius: 9px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: rgba(34, 197, 94, 0.28);
                color: #4ADE80;
                border: 1px solid rgba(34, 197, 94, 0.65);
            }
            QPushButton:pressed {
                background: rgba(34, 197, 94, 0.4);
            }
        """)
        self._nav_launch_btn.clicked.connect(self._launch_game_from_nav)
        nav_layout.addWidget(self._nav_launch_btn)
        nav_layout.addSpacing(10)

        root.addWidget(navbar)

        # Update Banner placed right below navbar
        self._update_banner = UpdateBannerWidget(parent=self)
        root.addWidget(self._update_banner)

        # Stacked Pages
        self._stack = QStackedWidget()
        self._run_page = RunPage(self._controller, self.navigate_to)
        self._settings_page = SettingsPage()
        self._logs_page = LogsPage(self._controller)
        for page in (self._run_page, self._settings_page, self._logs_page):
            self._stack.addWidget(page)
        root.addWidget(self._stack, stretch=1)

        # Place the Village Selector on the right side of the top navbar
        self._village_selector = self._run_page.get_village_selector_widget()
        nav_layout.addWidget(self._village_selector)

        self._build_status_bar()
        self._refresh_engine_label()
        self._wire_signals()

        self._nav_group.idClicked.connect(self._on_tab_changed)
        self._restore_geometry()

        # Background update checker (checks GitHub releases 1.5s after launch)
        self._update_checker = UpdateCheckerThread(current_version=__version__, parent=self)
        self._update_checker.updateAvailable.connect(self._on_update_available)
        self._update_checker.upToDate.connect(self._on_up_to_date)
        QTimer.singleShot(1500, self._update_checker.start)

    def _on_update_available(self, info: UpdateInfo):
        self._update_banner.set_update_info(info)
        self._nav_update_btn.setText(f"Update to v{info.version}")
        self._nav_update_btn.setVisible(True)
        if hasattr(self, '_settings_page'):
            self._settings_page.notify_update_available(info)

    def _on_up_to_date(self, current_ver: str):
        if hasattr(self, '_settings_page'):
            self._settings_page.notify_up_to_date(current_ver)

    def _on_tab_changed(self, index: int):
        if hasattr(self, '_village_selector'):
            # Only show village selector on Run tab (index 0)
            self._village_selector.setVisible(index == 0)

        if index == self._stack.currentIndex():
            return
        
        self._stack.setCurrentIndex(index)
        self._sync_overlay_visibility()

    def _migrate_legacy_ui_settings(self):
        '''One-time QSettings migration from the pre-rebrand org name.'''
        if self._settings.contains('geometry'):
            return None
        legacy = QSettings('ClashAutoLoot', 'UI')
        for key in ('geometry', 'windowState', 'run/autoUpgrade', 'run/upgradeWalls', 'run/untilMaxed', 'run/minutes'):
            if legacy.contains(key):
                self._settings.setValue(key, legacy.value(key))

    def _launch_game_from_nav(self):
        success, msg = self._controller.launch_game()
        self._status_label.setText(f"{msg}")

    def _build_status_bar(self):
        bar = QStatusBar()
        self.setStatusBar(bar)
        self._status_label = QLabel('Ready')
        self._status_label.setStyleSheet(f'''color: {TOKENS['text_muted']}; font-weight: 600; padding-left: 8px;''')
        bar.addWidget(self._status_label, stretch=1)
        
        self._engine_lbl = QLabel('Google Play Games (PC)')
        self._engine_lbl.setStyleSheet(f'''color: {TOKENS['text_faint']}; font-size: 10px; padding-right: 8px;''')
        bar.addPermanentWidget(self._engine_lbl)

    def _refresh_engine_label(self):
        from app.utils.window_settings_store import BACKEND_ADB, BACKEND_CUSTOM_WINDOW, load_window_selection
        sel = load_window_selection()
        backend = sel.normalized_backend()
        if backend == BACKEND_ADB:
            target = sel.adb_serial or sel.adb_endpoint or 'Android Emulator'
            self._engine_lbl.setText(f'ADB: {target}')
            self._nav_launch_btn.setToolTip('Launch Clash of Clans on the connected ADB emulator')
        elif backend == BACKEND_CUSTOM_WINDOW:
            title = (sel.title or 'Custom Emulator').strip()
            if len(title) > 28:
                title = title[:25] + '...'
            self._engine_lbl.setText(f'Window: {title}')
            self._nav_launch_btn.setToolTip('Custom Window mode (launch Clash of Clans inside your emulator)')
        else:
            self._engine_lbl.setText('Google Play Games (PC)')
            self._nav_launch_btn.setToolTip('Launch Clash of Clans via Google Play Games PC')

    def _wire_signals(self):
        self._controller.statusChanged.connect(self._on_status)
        self._controller.botStarted.connect(self._on_bot_started_status)
        self._controller.botFinished.connect(self._on_bot_finished)
        self._controller.runningChanged.connect(self._on_running_changed)
        if hasattr(self, '_logs_page') and hasattr(self._logs_page, 'add_log_entry'):
            self._controller.logEmitted.connect(self._logs_page.add_log_entry)
        if hasattr(self, '_settings_page'):
            self._settings_page.windowSettingsChanged.connect(self._on_window_settings_changed)
            self._settings_page.touchOverlayChanged.connect(self._on_overlay_setting_changed)
            self._settings_page.trackerOverlayChanged.connect(self._on_overlay_setting_changed)
            self._settings_page.minimizeOnRunChanged.connect(self._on_minimize_on_run_changed)
            self._controller.traceFinished.connect(lambda: self._settings_page.set_trace_attack_checked(False))

    def navigate_to(self, page_key):
        if page_key in PAGE_KEYS:
            idx = PAGE_KEYS.index(page_key)
            self._nav_buttons[idx].setChecked(True)
            self._on_tab_changed(idx)

    def autostart_run(self, minutes, upgrade_walls, auto_upgrade='off', builder_base=False):
        '''CLI ``--autostart``: configure the Run page and press Start.'''
        self._run_page.apply_autostart(minutes, upgrade_walls, auto_upgrade, builder_base=builder_base)

    def _restore_geometry(self):
        geo = self._settings.value('geometry')
        if geo is not None:
            self.restoreGeometry(geo)
        state = self._settings.value('windowState')
        if state is not None:
            self.restoreState(state)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._taskbar_setup_done:
            QTimer.singleShot(500, self._setup_taskbar_thumb)

    def closeEvent(self, event):
        if hasattr(self, '_compact_window'):
            self._compact_window.hide_cleanly()
            self._compact_window.close()
        if hasattr(self, '_overlay'):
            self._overlay.stop()
        if self._controller.is_running():
            self._controller.stop()
        if self._taskbar is not None:
            self._taskbar.teardown()
        if hasattr(self, '_run_page'):
            self._run_page._save_choices(interpret_spin=True)
        if hasattr(self, '_settings_page'):
            self._settings_page.flush_pending_saves()
        self._settings.setValue('geometry', self.saveGeometry())
        self._settings.setValue('windowState', self.saveState())
        self._settings.sync()
        event.accept()

    def _setup_taskbar_thumb(self):
        if self._taskbar_setup_done or platform.system() != 'Windows':
            return None

        try:
            self._taskbar = QtTaskbarThumb(self._controller, self._run_page, parent=self)
            if self._taskbar.setup(self):
                self._taskbar.set_running(self._controller.is_running())
                self._taskbar_setup_done = True
                return None
            self._taskbar = None
            return None
        except Exception:
            self._taskbar = None
            return None

    def _on_status(self, msg, warning):
        color = TOKENS['danger'] if warning else TOKENS['text_muted']
        self._status_label.setText(msg)
        self._status_label.setStyleSheet(f'''color: {color}; font-weight: 600; padding-left: 8px;''')

    def _on_window_settings_changed(self):
        self._refresh_engine_label()
        if not self._controller.is_running():
            try:
                self._controller._bot.window.find_window()
            except Exception:
                pass
        self._sync_overlay_visibility()

    def _on_overlay_setting_changed(self, _checked: bool = False):
        self._sync_overlay_visibility()

    def _sync_overlay_visibility(self):
        if not hasattr(self, '_overlay'):
            return
        touch_on = bool(self._settings.value('overlay/enabled', True, type=bool))
        is_running = self._controller.is_running()

        self._overlay.set_show_touches(touch_on)
        self._overlay.set_show_trackers(False)
        self._overlay.set_preview_active(False)
        self._controller.set_show_live_trackers(False)

        if is_running and touch_on:
            self._overlay.start()
        else:
            self._overlay.stop()

    def _on_minimize_on_run_changed(self, _enabled: bool = False):
        self._sync_compact_mode(running=self._controller.is_running())

    def _restore_from_compact(self):
        if not self.isVisible():
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _sync_compact_mode(self, *, running: bool | None = None):
        if not hasattr(self, '_compact_window'):
            return
        if running is None:
            running = self._controller.is_running()
        if hasattr(self, '_settings_page') and hasattr(self._settings_page, 'minimize_on_run'):
            minimize_on = self._settings_page.minimize_on_run()
        else:
            from app.utils.profile_settings_store import load_profile_settings
            minimize_on = bool(getattr(load_profile_settings(), 'minimize_on_run', False))

        if running and minimize_on:
            if not self._compact_window.isVisible():
                self._compact_window.show()
                self._compact_window.raise_()
            if self.isVisible():
                self.hide()
        else:
            was_compact = self._compact_window.isVisible()
            if was_compact:
                self._restore_from_compact()
                self._compact_window.hide_cleanly()

    def _on_bot_started_status(self):
        self._sync_overlay_visibility()
        if hasattr(self, '_compact_window'):
            self._compact_window.reset_session()
        self._sync_compact_mode(running=True)
        if self._run_page.is_star_bonus_enabled():
            self._status_label.setText('Star Bonus...')
        else:
            self._status_label.setText('Running...')
        self._status_label.setStyleSheet(f'''color: {TOKENS['primary']}; font-weight: 600; padding-left: 8px;''')

    def _on_bot_finished(self, error_msg):
        self._controller.on_bot_finished()
        self._sync_overlay_visibility()
        self._sync_compact_mode(running=False)
        if self._taskbar is not None:
            self._taskbar.set_running(False)
        if error_msg:
            preview = error_msg[:50] + '...' if len(error_msg) > 50 else error_msg
            self._status_label.setText(f'''Error: {preview}''')
            self._status_label.setStyleSheet(f'''color: {TOKENS['danger']}; font-weight: 600; padding-left: 8px;''')
            show_error(self, 'Error', str(error_msg))
            return None
        self._status_label.setText('Stopped')
        self._status_label.setStyleSheet(f'''color: {TOKENS['text_muted']}; font-weight: 600; padding-left: 8px;''')
        if sys.platform == 'win32':
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_OK)
            except Exception:
                pass

    def _on_running_changed(self, running):
        self._sync_overlay_visibility()
        if self._taskbar is not None:
            self._taskbar.set_running(running)
