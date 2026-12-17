'''Settings page - profile preferences and manual game-window selection.'''
from __future__ import annotations
from typing import List, Optional
from PySide6.QtCore import Qt, QSettings, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QColorDialog, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget
)
from app import __version__
from app.config import resolve_aspect_key
from app.services.adb import (
    AdbService,
    EMULATOR_PRESETS,
    adb_server_port_for_preset,
    find_adb_executable,
    normalize_endpoint,
)
from app.services.display import DisplayService
from app.services.updater import UpdateCheckerThread, UpdateInfo
from app.services.window import DescendantInfo, TOP_LEVEL_SURFACE_TOKEN, WindowCandidate, WindowService
from app.ui.qt.theme import SPACING, TOKENS, THEME_TEMPLATES, apply_theme
from app.ui.qt.update_dialog import ChangelogDialog, UpdateDialog
from app.ui.qt.widgets import (
    Card, PageTitle, SectionTitle, ThemedComboBox as QComboBox, ToggleSwitch,
    chip_button, danger_button, neutral_button, primary_button
)
from app.utils.logger import setup_logger
from app.utils.player_list_store import PlayerEntry, load_players, save_players
from app.utils.profile_settings_store import (
    EARTHQUAKE_METHOD_OPTIONS, RESERVE_BUILDERS_MAX, WALL_UPGRADE_THRESHOLD_M_MAX,
    MIN_GOLD_K_MAX, MIN_ELIXIR_K_MAX, MIN_DARK_ELIXIR_MAX, MAX_NEXT_SKIPS_MAX,
    BATTLE_END_DELAY_MAX, TRACKER_COLOR_DEFAULT, TRACKER_COLOR_PRESETS,
    TRACKER_STYLE_BOTH, TRACKER_STYLE_CIRCLE, TRACKER_STYLE_DOT,
    ProfileSettings, load_profile_settings, save_profile_settings
)
from app.utils.window_settings_store import (
    BACKEND_ADB, BACKEND_CUSTOM_WINDOW, BACKEND_GPG,
    WindowSelection, clear_window_selection, load_window_selection, save_window_selection
)

logger = setup_logger('SettingsPage')

class WindowInfoDialog(QDialog):
    '''Read-only view of every child window/surface under a selected top-level window.'''
    
    def __init__(self, parent, candidate, descendants):
        super().__init__(parent)
        self.setWindowTitle('Window info')
        self.setModal(True)
        self.resize(640, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING['lg'], SPACING['lg'], SPACING['lg'], SPACING['lg'])
        layout.setSpacing(SPACING['sm'])
        header = QLabel(f'Top-level: {candidate.title or "(no title)"}\nClass: {candidate.top_class}    hwnd={candidate.top_hwnd}')
        header.setWordWrap(True)
        header.setStyleSheet(f"color: {TOKENS['text']};")
        layout.addWidget(header)
        count = len(descendants)
        surfaces = sum([1 for d in descendants if d.is_surface or getattr(d, 'is_emulator_surface', False)])
        summary = QLabel(f'{count} child window(s), {surfaces} detected surface(s). Surfaces are marked [surface] or [emulator].')
        summary.setStyleSheet(f"color: {TOKENS['text_muted']};")
        layout.addWidget(summary)
        listing = QListWidget()
        listing.setObjectName('WindowInfoList')
        mono = QFont('Consolas')
        mono.setStyleHint(QFont.StyleHint.Monospace)
        listing.setFont(mono)
        if descendants:
            for d in descendants:
                item = QListWidgetItem(d.display_label())
                if d.is_surface or getattr(d, 'is_emulator_surface', False):
                    item.setForeground(QColor(TOKENS['primary']))
                listing.addItem(item)
        else:
            listing.addItem(QListWidgetItem('No child windows found under this window.'))
        layout.addWidget(listing, stretch = 1)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = neutral_button('Close', parent = self)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)


class SettingsPage(QWidget):
    windowSettingsChanged = Signal()
    touchOverlayChanged = Signal(bool)
    trackerOverlayChanged = Signal(bool)
    minimizeOnRunChanged = Signal(bool)

    def __init__(self, parent = None):
        super().__init__(parent)
        self._candidates = []
        self._loading_profile = False
        self._loading_window_ui = False
        self._adb = AdbService()
        self._display = DisplayService()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SPACING['lg'], SPACING['lg'], SPACING['lg'], SPACING['lg'])
        outer.setSpacing(SPACING['md'])
        outer.addWidget(PageTitle('Settings'))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING['md'])
        layout.addWidget(self._build_theme_card())
        layout.addWidget(self._build_overlay_card())
        layout.addWidget(self._build_players_card())
        layout.addWidget(self._build_earthquake_card())
        layout.addWidget(self._build_loot_filter_card())
        layout.addWidget(self._build_window_card())
        layout.addWidget(self._build_advanced_card())
        layout.addWidget(self._build_updates_card())
        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        self._reload_earthquake()
        self._load_window_ui_from_saved()
        self._connect_profile_autosave()

    def _build_theme_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Theme & Color Presets'))
        hint = QLabel('Customize the accent glow and button styling across the entire bot controller UI.')
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(hint)

        row = QHBoxLayout()
        row.setSpacing(SPACING['md'])
        self._theme_combo = QComboBox()
        self._theme_combo.addItems(list(THEME_TEMPLATES.keys()))
        self._theme_combo.setMinimumWidth(180)

        # Restore saved theme
        settings = QSettings('RaidR', 'UI')
        saved_theme = settings.value('theme/template', 'Electric Blue')
        idx = self._theme_combo.findText(saved_theme)
        if idx >= 0:
            self._theme_combo.setCurrentIndex(idx)

        self._theme_combo.currentTextChanged.connect(self._on_theme_changed)
        row.addWidget(self._theme_combo)

        self._theme_preview = QLabel('Preset active')
        self._theme_preview.setStyleSheet(f"color: {TOKENS['primary']}; font-weight: 700;")
        row.addWidget(self._theme_preview)
        row.addStretch()

        card.card_layout.addLayout(row)
        return card

    def _build_overlay_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Game Window Overlays'))

        settings = QSettings('RaidR', 'UI')

        row = QHBoxLayout()
        row.setSpacing(SPACING['md'])

        label_col = QVBoxLayout()
        label_col.setSpacing(2)
        title = QLabel('Show touch ripples in game')
        title.setStyleSheet(f"color: {TOKENS['text']}; font-weight: 600; font-size: 13px;")
        desc = QLabel('Displays transparent click-through glow animations on top of Clash of Clans to visualize where the bot clicks and drags.')
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 11px;")
        label_col.addWidget(title)
        label_col.addWidget(desc)
        row.addLayout(label_col, stretch=1)

        self._overlay_toggle = ToggleSwitch()
        # Enabled by default
        enabled = settings.value('overlay/enabled', True, type=bool)
        self._overlay_toggle.setChecked(enabled)
        self._overlay_toggle.toggled.connect(self._on_overlay_toggled)
        row.addWidget(self._overlay_toggle)

        card.card_layout.addLayout(row)
        return card

    def _on_overlay_toggled(self, checked: bool):
        settings = QSettings('RaidR', 'UI')
        settings.setValue('overlay/enabled', checked)
        settings.sync()
        self.touchOverlayChanged.emit(bool(checked))
        self._flash_status_bar(f"Touch overlay {'enabled' if checked else 'disabled'}")

    def _build_advanced_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Advanced'))

        self._minimize_on_run_toggle = self._add_advanced_toggle_row(
            card,
            'Minimize on running',
            'Collapses the bot into a tiny floating window showing Found Loot, Collected Loot, and Stop bot when running.',
            self._on_minimize_on_run_toggled,
            is_first=True,
        )
        self._trace_attack_toggle = self._add_advanced_toggle_row(
            card,
            'Trace next attack (1 raid)',
            'Saves annotated frames and click logs for 1 Home Village raid, then turns off automatically.',
            self._on_trace_attack_toggled,
        )
        self._auto_pick_reward_toggle = self._add_advanced_toggle_row(
            card,
            'Auto-pick event reward',
            'Randomly clicks one of the 3 "Pick a Reward!" cards if it appears during an attack.',
            self._on_auto_pick_reward_toggled,
        )
        return card

    def _add_advanced_toggle_row(self, card: Card, title_text: str, desc_text: str, on_toggled, is_first: bool = False) -> ToggleSwitch:
        """Append a clean divider + labelled ToggleSwitch row to the Advanced card."""
        divider = QFrame(parent=card)
        if not is_first:
            divider.setStyleSheet(
                "QFrame { border-top: 1px solid rgba(255, 255, 255, 0.06); background: transparent; }"
            )
        else:
            divider.setStyleSheet("QFrame { background: transparent; }")
        row = QHBoxLayout(divider)
        row.setContentsMargins(0, 4 if is_first else 10, 0, 0)
        row.setSpacing(SPACING['md'])

        col = QVBoxLayout()
        col.setSpacing(2)
        title_lbl = QLabel(title_text, parent=divider)
        title_lbl.setStyleSheet(f"color: {TOKENS['text']}; font-weight: 600; font-size: 13px; border: none;")
        desc_lbl = QLabel(desc_text, parent=divider)
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 11px; border: none;")
        col.addWidget(title_lbl)
        col.addWidget(desc_lbl)
        row.addLayout(col, stretch=1)

        toggle = ToggleSwitch(parent=divider)
        toggle.toggled.connect(on_toggled)
        row.addWidget(toggle)
        card.card_layout.addWidget(divider)
        return toggle

    def tracker_style(self) -> str:
        return TRACKER_STYLE_BOTH

    def tracker_color(self) -> str:
        return TRACKER_COLOR_DEFAULT

    def _on_minimize_on_run_toggled(self, checked: bool):
        if not getattr(self, '_loading_profile', False):
            self._on_save(show_flash=False, interpret_inputs=False)
            self._flash_status_bar(f"Minimize on running {'enabled' if checked else 'disabled'}")
        self.minimizeOnRunChanged.emit(bool(checked))

    def minimize_on_run(self) -> bool:
        return bool(hasattr(self, '_minimize_on_run_toggle') and self._minimize_on_run_toggle.isChecked())

    def _on_trace_attack_toggled(self, checked: bool):
        if not getattr(self, '_loading_profile', False):
            self._on_save(show_flash=False, interpret_inputs=False)
            self._flash_status_bar(
                '1-attack frame trace armed for next Home Village raid'
                if checked
                else '1-attack frame trace disabled'
            )

    def trace_next_attack(self) -> bool:
        return bool(hasattr(self, '_trace_attack_toggle') and self._trace_attack_toggle.isChecked())

    def _on_auto_pick_reward_toggled(self, checked: bool):
        if not getattr(self, '_loading_profile', False):
            self._on_save(show_flash=False, interpret_inputs=False)
            self._flash_status_bar('Auto-pick event reward enabled' if checked else 'Auto-pick event reward disabled')

    def auto_pick_event_reward(self) -> bool:
        return bool(getattr(self._auto_pick_reward_toggle, 'isChecked', lambda: True)()) if hasattr(self, '_auto_pick_reward_toggle') else True

    def set_trace_attack_checked(self, checked: bool):
        if not hasattr(self, '_trace_attack_toggle'):
            return
        prev = getattr(self, '_loading_profile', False)
        self._loading_profile = True
        try:
            self._trace_attack_toggle.setChecked(bool(checked))
        finally:
            self._loading_profile = prev

    def _on_theme_changed(self, theme_name: str):
        settings = QSettings('RaidR', 'UI')
        settings.setValue('theme/template', theme_name)
        settings.sync()
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, theme_name)
        # Trigger background redraw on main window
        top_win = self.window()
        if top_win is not None:
            central = top_win.centralWidget()
            if central is not None:
                central.update()
            if hasattr(top_win, '_brand_label'):
                top_win._brand_label.setText(f'''<span style="color:{TOKENS['primary']}">Raid</span><span style="color:{TOKENS['text']}">R</span>''')
            if hasattr(top_win, '_compact_window'):
                top_win._compact_window.refresh_theme()
        if hasattr(self, '_theme_preview'):
            self._theme_preview.setStyleSheet(f"color: {TOKENS['primary']}; font-weight: 700;")
        self._flash_status_bar(f'Theme updated: {theme_name}')

    def _build_earthquake_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Earthquake placement'))
        self._earthquake = QComboBox()
        self._earthquake.addItems(list(EARTHQUAKE_METHOD_OPTIONS))
        card.card_layout.addWidget(self._earthquake)
        
        card.card_layout.addWidget(SectionTitle('Wall upgrade threshold'))
        wall_hint = QLabel('With "Upgrade walls" on, upgrade as soon as gold or elixir reaches this amount - before storages fill up and raids stop earning. 0 = only upgrade when storages are full.')
        wall_hint.setWordWrap(True)
        wall_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(wall_hint)
        wall_row = QHBoxLayout()
        self._wall_threshold = QSpinBox()
        self._wall_threshold.setRange(0, WALL_UPGRADE_THRESHOLD_M_MAX)
        self._wall_threshold.setSuffix('M')
        self._wall_threshold.setFixedWidth(88)
        wall_row.addWidget(self._wall_threshold)
        wall_unit = QLabel('gold or elixir')
        wall_unit.setStyleSheet(f"color: {TOKENS['text_muted']};")
        wall_row.addWidget(wall_unit)
        wall_row.addStretch()
        card.card_layout.addLayout(wall_row)

        card.card_layout.addWidget(SectionTitle('Upgrade order'))
        order_hint = QLabel('Priciest first soaks full storages into the biggest jobs (best when the bot farms loot faster than builders free up). Dark elixir upgrades (heroes) always get first claim either way.')
        order_hint.setWordWrap(True)
        order_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(order_hint)
        self._upgrade_order = QComboBox()
        self._upgrade_order.addItems(['Priciest first', 'Cheapest first'])
        card.card_layout.addWidget(self._upgrade_order)

        card.card_layout.addWidget(SectionTitle('Reserve builders'))
        reserve_hint = QLabel('With Auto upgrade on, keep this many builders free (the wall flow spends through them). Set 0 when your walls are maxed so every builder is used for upgrades.')
        reserve_hint.setWordWrap(True)
        reserve_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(reserve_hint)
        reserve_row = QHBoxLayout()
        self._reserve_builders = QSpinBox()
        self._reserve_builders.setRange(0, RESERVE_BUILDERS_MAX)
        self._reserve_builders.setFixedWidth(88)
        reserve_row.addWidget(self._reserve_builders)
        reserve_unit = QLabel('builders')
        reserve_unit.setStyleSheet(f"color: {TOKENS['text_muted']};")
        reserve_row.addWidget(reserve_unit)
        reserve_row.addStretch()
        card.card_layout.addLayout(reserve_row)

        save_row = QHBoxLayout()
        save_row.addStretch()
        save_btn = primary_button('Save settings', parent = self)
        save_btn.clicked.connect(lambda _checked=False: self._on_save(show_flash=True, interpret_inputs=True))
        save_row.addWidget(save_btn)
        card.card_layout.addLayout(save_row)
        return card

    def _build_loot_filter_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Matchmaking & Attack Settings'))
        filter_hint = QLabel('Automatically reads available raid loot during Home Village matchmaking and clicks "Next" until a target meeting your criteria is found. Set amounts to 0 to attack without skipping.')
        filter_hint.setWordWrap(True)
        filter_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(filter_hint)

        grid = QGridLayout()
        grid.setSpacing(SPACING['sm'])

        # Loot Match Condition
        grid.addWidget(QLabel('Match Priority:'), 0, 0)
        self._loot_match_combo = QComboBox()
        self._loot_match_combo.addItem('Match Any (Gold OR Elixir OR DE)', 'any')
        self._loot_match_combo.addItem('Match All (Gold AND Elixir AND DE)', 'all')
        grid.addWidget(self._loot_match_combo, 0, 1)

        # Min Gold
        grid.addWidget(QLabel('Minimum Gold:'), 1, 0)
        self._min_gold_spin = QSpinBox()
        self._min_gold_spin.setRange(0, MIN_GOLD_K_MAX)
        self._min_gold_spin.setSingleStep(50)
        self._min_gold_spin.setSuffix('k')
        self._min_gold_spin.setFixedWidth(100)
        grid.addWidget(self._min_gold_spin, 1, 1)

        # Min Elixir
        grid.addWidget(QLabel('Minimum Elixir:'), 2, 0)
        self._min_elixir_spin = QSpinBox()
        self._min_elixir_spin.setRange(0, MIN_ELIXIR_K_MAX)
        self._min_elixir_spin.setSingleStep(50)
        self._min_elixir_spin.setSuffix('k')
        self._min_elixir_spin.setFixedWidth(100)
        grid.addWidget(self._min_elixir_spin, 2, 1)

        # Min Dark Elixir with Toggle
        grid.addWidget(QLabel('Minimum Dark Elixir:'), 3, 0)
        de_layout = QHBoxLayout()
        self._de_toggle = ToggleSwitch('')
        self._min_dark_elixir_spin = QSpinBox()
        self._min_dark_elixir_spin.setRange(0, MIN_DARK_ELIXIR_MAX)
        self._min_dark_elixir_spin.setSingleStep(500)
        self._min_dark_elixir_spin.setFixedWidth(100)
        self._de_toggle.toggled.connect(lambda checked: self._min_dark_elixir_spin.setEnabled(checked))
        de_layout.addWidget(self._de_toggle)
        de_layout.addWidget(self._min_dark_elixir_spin)
        de_layout.addStretch()
        grid.addLayout(de_layout, 3, 1)

        # Max Next Skips
        grid.addWidget(QLabel('Max Next Skips:'), 4, 0)
        self._max_skips_spin = QSpinBox()
        self._max_skips_spin.setRange(1, MAX_NEXT_SKIPS_MAX)
        self._max_skips_spin.setSingleStep(5)
        self._max_skips_spin.setFixedWidth(100)
        grid.addWidget(self._max_skips_spin, 4, 1)

        # Battle End Delay (Post-1-Star Delay)
        grid.addWidget(QLabel('Post-1-Star Loot Delay:'), 5, 0)
        self._battle_delay_spin = QSpinBox()
        self._battle_delay_spin.setRange(0, BATTLE_END_DELAY_MAX)
        self._battle_delay_spin.setSingleStep(5)
        self._battle_delay_spin.setSuffix('s')
        self._battle_delay_spin.setFixedWidth(100)
        grid.addWidget(self._battle_delay_spin, 5, 1)

        card.card_layout.addLayout(grid)

        delay_hint = QLabel('Post-1-Star Loot Delay: Once 1 Star is scored (End Battle appears), wait this many extra seconds for troops to clean up additional loot before clicking End Battle. Set to 0 to exit instantly upon 1 Star.')
        delay_hint.setWordWrap(True)
        delay_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(delay_hint)

        loot_save_row = QHBoxLayout()
        loot_save_row.addStretch()
        loot_save_btn = primary_button('Save settings', parent = self)
        loot_save_btn.clicked.connect(lambda _checked=False: self._on_save(show_flash=True, interpret_inputs=True))
        loot_save_row.addWidget(loot_save_btn)
        card.card_layout.addLayout(loot_save_row)

        return card

    def _build_window_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Game window & Emulator'))

        mode_row = QHBoxLayout()
        mode_row.setSpacing(SPACING['sm'])
        mode_lbl = QLabel('Emulator / Backend:')
        mode_lbl.setStyleSheet(f"color: {TOKENS['text']}; font-weight: 600;")
        mode_row.addWidget(mode_lbl)
        self._backend_combo = QComboBox()
        self._backend_combo.addItem('Google Play Games (PC) — Default', BACKEND_GPG)
        self._backend_combo.addItem('Android Emulator (ADB) — BlueStacks / LDPlayer / Nox / MEmu / MuMu / ApkStart', BACKEND_ADB)
        self._backend_combo.addItem('Other Emulator Window (Win32)', BACKEND_CUSTOM_WINDOW)
        self._backend_combo.currentIndexChanged.connect(self._on_backend_changed)
        mode_row.addWidget(self._backend_combo, stretch=1)
        card.card_layout.addLayout(mode_row)

        self._window_status = QLabel('Using Google Play Games auto-detect.')
        self._window_status.setWordWrap(True)
        self._window_status.setStyleSheet(f"color: {TOKENS['primary']};")
        card.card_layout.addWidget(self._window_status)

        # --- Win32 Window Panel (Google Play Games default OR Custom Window) ---
        self._win32_panel = QWidget()
        win32_layout = QVBoxLayout(self._win32_panel)
        win32_layout.setContentsMargins(0, 0, 0, 0)
        win32_layout.setSpacing(SPACING['sm'])

        self._win32_hint = QLabel('RaidR auto-detects the Google Play Games Clash of Clans window by default. If it attaches to the wrong window, select the game window below and click "Use selected".')
        self._win32_hint.setWordWrap(True)
        self._win32_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        win32_layout.addWidget(self._win32_hint)

        self._window_list = QListWidget()
        self._window_list.setObjectName('WindowList')
        self._window_list.itemSelectionChanged.connect(self._on_window_selection_changed)
        win32_layout.addWidget(self._window_list)

        self._custom_surface_row = QWidget()
        surf_layout = QHBoxLayout(self._custom_surface_row)
        surf_layout.setContentsMargins(0, 0, 0, 0)
        surf_layout.setSpacing(SPACING['sm'])
        surf_lbl = QLabel('Target surface:')
        surf_lbl.setStyleSheet(f"color: {TOKENS['text_muted']};")
        surf_layout.addWidget(surf_lbl)
        self._custom_surface_combo = QComboBox()
        self._custom_surface_combo.addItem('Auto (best render child or window)', '')
        self._custom_surface_combo.addItem('Top-level client area', TOP_LEVEL_SURFACE_TOKEN)
        surf_layout.addWidget(self._custom_surface_combo, stretch=1)
        win32_layout.addWidget(self._custom_surface_row)

        btn_row = QHBoxLayout()
        self._btn_refresh = neutral_button('Refresh', parent = card)
        self._btn_refresh.clicked.connect(self._refresh_windows)
        btn_row.addWidget(self._btn_refresh)
        self._btn_test = neutral_button('Test', parent = card)
        self._btn_test.clicked.connect(self._on_test_window)
        btn_row.addWidget(self._btn_test)
        self._btn_info = neutral_button('Info', parent = card)
        self._btn_info.clicked.connect(self._on_window_info)
        btn_row.addWidget(self._btn_info)
        self._btn_use = primary_button('Use selected', parent = card)
        self._btn_use.clicked.connect(self._on_use_window)
        btn_row.addWidget(self._btn_use)
        self._btn_auto = neutral_button('Auto-detect', parent = card)
        self._btn_auto.clicked.connect(self._on_auto_detect)
        btn_row.addWidget(self._btn_auto)
        btn_row.addStretch()
        win32_layout.addLayout(btn_row)

        self._display_aspect_panel = QWidget()
        disp_layout = QVBoxLayout(self._display_aspect_panel)
        disp_layout.setContentsMargins(0, SPACING['xs'], 0, 0)
        disp_layout.setSpacing(SPACING['sm'])
        disp_title = SectionTitle('Display aspect')
        disp_layout.addWidget(disp_title)
        disp_hint = QLabel('Ultrawide/21:9 monitors: switch your display to 16:9 so Google Play Games renders in 16:9, fully close and reopen Clash, then restore your display.')
        disp_hint.setWordWrap(True)
        disp_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        disp_layout.addWidget(disp_hint)
        disp_row = QHBoxLayout()
        self._btn_switch_169 = neutral_button('Switch display to 16:9', parent = card)
        self._btn_switch_169.clicked.connect(self._on_switch_display_169)
        disp_row.addWidget(self._btn_switch_169)
        self._btn_restore_disp = neutral_button('Restore my display', parent = card)
        self._btn_restore_disp.clicked.connect(self._on_restore_display)
        disp_row.addWidget(self._btn_restore_disp)
        disp_row.addStretch()
        disp_layout.addLayout(disp_row)
        win32_layout.addWidget(self._display_aspect_panel)
        card.card_layout.addWidget(self._win32_panel)

        # --- ADB Panel (Android Emulators via ADB) ---
        self._adb_panel = QWidget()
        adb_layout = QVBoxLayout(self._adb_panel)
        adb_layout.setContentsMargins(0, 0, 0, 0)
        adb_layout.setSpacing(SPACING['sm'])

        adb_hint = QLabel(
            'Connect to BlueStacks, LDPlayer, NoxPlayer, MEmu, MuMu, ApkStart, or any Android device with ADB enabled. '
            'Set emulator resolution to 16:9 (e.g. 1280×720, 1920×1080, 2560×1440) or 16:10.'
        )
        adb_hint.setWordWrap(True)
        adb_hint.setStyleSheet(f"color: {TOKENS['text_muted']};")
        adb_layout.addWidget(adb_hint)

        adb_grid = QGridLayout()
        adb_grid.setSpacing(SPACING['sm'])

        adb_grid.addWidget(QLabel('Emulator preset:'), 0, 0)
        self._adb_preset_combo = QComboBox()
        for key, meta in EMULATOR_PRESETS.items():
            self._adb_preset_combo.addItem(str(meta['label']), key)
        self._adb_preset_combo.currentIndexChanged.connect(self._on_adb_preset_changed)
        adb_grid.addWidget(self._adb_preset_combo, 0, 1)

        adb_grid.addWidget(QLabel('ADB executable:'), 1, 0)
        adb_path_row = QHBoxLayout()
        adb_path_row.setSpacing(SPACING['xs'])
        self._adb_path_edit = QLineEdit()
        self._adb_path_edit.setPlaceholderText('Leave blank to auto-detect adb.exe')
        adb_path_row.addWidget(self._adb_path_edit, stretch=1)
        self._btn_adb_browse = neutral_button('Browse…', parent=card)
        self._btn_adb_browse.clicked.connect(self._on_adb_browse)
        adb_path_row.addWidget(self._btn_adb_browse)
        self._btn_adb_autofind = neutral_button('Auto-find', parent=card)
        self._btn_adb_autofind.clicked.connect(self._on_adb_autofind)
        adb_path_row.addWidget(self._btn_adb_autofind)
        adb_grid.addLayout(adb_path_row, 1, 1)

        adb_grid.addWidget(QLabel('ADB server port:'), 2, 0)
        self._adb_port_edit = QLineEdit()
        self._adb_port_edit.setPlaceholderText('5037 (default) — 5044 for ApkStart')
        adb_grid.addWidget(self._adb_port_edit, 2, 1)

        adb_grid.addWidget(QLabel('Address (host:port):'), 3, 0)
        adb_ep_row = QHBoxLayout()
        adb_ep_row.setSpacing(SPACING['xs'])
        self._adb_endpoint_edit = QLineEdit()
        self._adb_endpoint_edit.setPlaceholderText('127.0.0.1:5555')
        adb_ep_row.addWidget(self._adb_endpoint_edit, stretch=1)
        self._btn_adb_connect = neutral_button('Connect', parent=card)
        self._btn_adb_connect.clicked.connect(self._on_adb_connect)
        adb_ep_row.addWidget(self._btn_adb_connect)
        self._btn_adb_scan = neutral_button('Scan Ports', parent=card)
        self._btn_adb_scan.clicked.connect(self._on_adb_scan)
        adb_ep_row.addWidget(self._btn_adb_scan)
        adb_grid.addLayout(adb_ep_row, 3, 1)

        adb_grid.addWidget(QLabel('Device:'), 4, 0)
        adb_dev_row = QHBoxLayout()
        adb_dev_row.setSpacing(SPACING['xs'])
        self._adb_device_combo = QComboBox()
        adb_dev_row.addWidget(self._adb_device_combo, stretch=1)
        self._btn_adb_refresh = neutral_button('Refresh', parent=card)
        self._btn_adb_refresh.clicked.connect(lambda _c=False: self._refresh_adb_devices(quiet=False))
        adb_dev_row.addWidget(self._btn_adb_refresh)
        adb_grid.addLayout(adb_dev_row, 4, 1)

        adb_layout.addLayout(adb_grid)

        adb_btn_row = QHBoxLayout()
        self._btn_adb_test = neutral_button('Test', parent=card)
        self._btn_adb_test.clicked.connect(self._on_adb_test)
        adb_btn_row.addWidget(self._btn_adb_test)
        self._btn_adb_use = primary_button('Use ADB Emulator', parent=card)
        self._btn_adb_use.clicked.connect(self._on_adb_use)
        adb_btn_row.addWidget(self._btn_adb_use)
        self._btn_adb_reset = neutral_button('Reset to Google Play Games', parent=card)
        self._btn_adb_reset.clicked.connect(self._on_auto_detect)
        adb_btn_row.addWidget(self._btn_adb_reset)
        adb_btn_row.addStretch()
        adb_layout.addLayout(adb_btn_row)

        card.card_layout.addWidget(self._adb_panel)
        return card

    def _build_players_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Multi-Run Player Rotation'))
        hint = QLabel('Add account usernames to automatically rotate through during Multi-Run farming. Order is rotation order (▲▼). Run = farm this account; Skip = ignore.')
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 11px;")
        card.card_layout.addWidget(hint)

        self._player_rows = []
        self._player_list_host = QWidget()
        self._player_list_layout = QVBoxLayout(self._player_list_host)
        self._player_list_layout.setContentsMargins(0, 0, 0, 0)
        self._player_list_layout.setSpacing(SPACING['sm'])
        self._player_list_layout.addStretch()
        card.card_layout.addWidget(self._player_list_host)

        btn_row = QHBoxLayout()
        add_btn = neutral_button('+ Add Player', parent=card)
        add_btn.clicked.connect(lambda: self._add_player_row(PlayerEntry(name='', enabled=True)))
        btn_row.addWidget(add_btn)
        btn_row.addStretch()
        card.card_layout.addLayout(btn_row)

        self._reload_players()
        return card

    def _reload_players(self):
        while self._player_rows:
            row = self._player_rows.pop()
            self._player_list_layout.removeWidget(row)
            row.deleteLater()
        stretch_idx = self._player_list_layout.count() - 1
        for entry in load_players():
            self._insert_player_row(entry, stretch_idx)
            stretch_idx += 1

    def _insert_player_row(self, entry, before_stretch):
        row_holder = [None]
        def move_up():
            if row_holder[0] is not None:
                self._move_player_row(row_holder[0], -1)
        def move_down():
            if row_holder[0] is not None:
                self._move_player_row(row_holder[0], 1)
        def remove():
            if row_holder[0] is not None:
                self._remove_player_row(row_holder[0])

        from app.ui.qt.pages.players import _PlayerRow
        row = _PlayerRow(entry, on_change=self._save_players, on_move_up=move_up, on_move_down=move_down, on_remove=remove)
        row_holder[0] = row
        self._player_rows.append(row)
        self._player_list_layout.insertWidget(before_stretch, row)

    def _add_player_row(self, entry):
        stretch_idx = max(0, self._player_list_layout.count() - 1)
        self._insert_player_row(entry, stretch_idx)
        self._save_players()

    def _move_player_row(self, row, delta):
        if row not in self._player_rows:
            return
        idx = self._player_rows.index(row)
        new_idx = idx + delta
        if new_idx < 0 or new_idx >= len(self._player_rows):
            return
        self._player_rows[idx], self._player_rows[new_idx] = self._player_rows[new_idx], self._player_rows[idx]
        self._player_list_layout.removeWidget(row)
        self._player_list_layout.insertWidget(new_idx, row)
        self._save_players()

    def _remove_player_row(self, row):
        if row in self._player_rows:
            self._player_rows.remove(row)
        self._player_list_layout.removeWidget(row)
        row.deleteLater()
        self._save_players()

    def _save_players(self):
        players = []
        for row in self._player_rows:
            entry = row.to_entry()
            if entry is not None:
                players.append(entry)
        save_players(players)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, '_player_rows'):
            self._reload_players()
        self._reload_earthquake()
        self._load_window_ui_from_saved()
        if self._current_backend() == BACKEND_ADB:
            self._refresh_adb_devices(quiet=True)
        else:
            self._refresh_windows()

    def hideEvent(self, event):
        self.flush_pending_saves()
        super().hideEvent(event)

    def flush_pending_saves(self):
        if hasattr(self, '_player_rows'):
            self._save_players()
        if hasattr(self, '_earthquake'):
            self._on_save(show_flash=False, interpret_inputs=True)

    def _connect_profile_autosave(self):
        auto_save = lambda *_args: self._on_save(show_flash=False, interpret_inputs=False)
        edit_done = lambda: self._on_save(show_flash=False, interpret_inputs=True)
        for combo in (self._earthquake, self._upgrade_order, self._loot_match_combo):
            combo.currentIndexChanged.connect(auto_save)
        for spin in (
            self._wall_threshold,
            self._reserve_builders,
            self._min_gold_spin,
            self._min_elixir_spin,
            self._min_dark_elixir_spin,
            self._max_skips_spin,
            self._battle_delay_spin,
        ):
            spin.valueChanged.connect(auto_save)
            spin.editingFinished.connect(edit_done)
        self._de_toggle.toggled.connect(auto_save)
        self._minimize_on_run_toggle.toggled.connect(auto_save)
        self._trace_attack_toggle.toggled.connect(auto_save)
        self._auto_pick_reward_toggle.toggled.connect(auto_save)

    def _reload_earthquake(self):
        self._loading_profile = True
        try:
            settings = load_profile_settings()
            idx = self._earthquake.findText(settings.earthquake_method)
            if idx >= 0:
                self._earthquake.setCurrentIndex(idx)
            self._wall_threshold.setValue(settings.wall_upgrade_threshold_m)
            self._reserve_builders.setValue(settings.reserve_builders)
            self._upgrade_order.setCurrentIndex(1 if settings.upgrade_order == 'cheapest' else 0)
            self._min_gold_spin.setValue(settings.min_gold_k)
            self._min_elixir_spin.setValue(settings.min_elixir_k)
            self._min_dark_elixir_spin.setValue(settings.min_dark_elixir)
            de_active = bool(getattr(settings, 'filter_dark_elixir', False))
            self._de_toggle.setChecked(de_active)
            self._min_dark_elixir_spin.setEnabled(de_active)
            self._max_skips_spin.setValue(settings.max_next_skips)
            self._battle_delay_spin.setValue(settings.battle_end_delay_s)
            self._loot_match_combo.setCurrentIndex(1 if getattr(settings, 'loot_match_condition', 'any') == 'all' else 0)
            if hasattr(self, '_minimize_on_run_toggle'):
                self._minimize_on_run_toggle.setChecked(bool(getattr(settings, 'minimize_on_run', False)))
            if hasattr(self, '_trace_attack_toggle'):
                self._trace_attack_toggle.setChecked(bool(getattr(settings, 'trace_next_attack', False)))
            if hasattr(self, '_auto_pick_reward_toggle'):
                self._auto_pick_reward_toggle.setChecked(bool(getattr(settings, 'auto_pick_event_reward', True)))
        finally:
            self._loading_profile = False

    def _on_save(self, show_flash: bool = True, interpret_inputs: bool = True):
        if getattr(self, '_loading_profile', False):
            return
        if interpret_inputs:
            for spin in (
                self._wall_threshold,
                self._reserve_builders,
                self._min_gold_spin,
                self._min_elixir_spin,
                self._min_dark_elixir_spin,
                self._max_skips_spin,
                self._battle_delay_spin,
            ):
                spin.interpretText()
        save_profile_settings(ProfileSettings(
            earthquake_method = self._earthquake.currentText(),
            wall_upgrade_threshold_m = self._wall_threshold.value(),
            reserve_builders = self._reserve_builders.value(),
            upgrade_order = 'cheapest' if self._upgrade_order.currentIndex() == 1 else 'priciest',
            min_gold_k = self._min_gold_spin.value(),
            min_elixir_k = self._min_elixir_spin.value(),
            min_dark_elixir = self._min_dark_elixir_spin.value(),
            filter_dark_elixir = self._de_toggle.isChecked(),
            max_next_skips = self._max_skips_spin.value(),
            battle_end_delay_s = self._battle_delay_spin.value(),
            loot_match_condition = 'all' if self._loot_match_combo.currentIndex() == 1 else 'any',
            show_live_trackers = False,
            tracker_style = TRACKER_STYLE_BOTH,
            tracker_color = TRACKER_COLOR_DEFAULT,
            minimize_on_run = self.minimize_on_run(),
            trace_next_attack = self.trace_next_attack(),
            auto_pick_event_reward = self.auto_pick_event_reward(),
        ))
        if hasattr(self, '_player_rows'):
            self._save_players()
        if show_flash:
            self._flash_status_bar('Saved')

    def _current_backend(self) -> str:
        val = self._backend_combo.currentData() if hasattr(self, '_backend_combo') else BACKEND_GPG
        return str(val or BACKEND_GPG)

    def _apply_backend_visibility(self):
        backend = self._current_backend()
        is_adb = (backend == BACKEND_ADB)
        is_custom = (backend == BACKEND_CUSTOM_WINDOW)
        self._win32_panel.setVisible(not is_adb)
        self._adb_panel.setVisible(is_adb)
        self._custom_surface_row.setVisible(is_custom)
        self._display_aspect_panel.setVisible(backend == BACKEND_GPG)
        if is_custom:
            self._win32_hint.setText(
                'Pick any open emulator window (BlueStacks, LDPlayer, Nox, MEmu, MuMu, scrcpy, etc.) and choose its render surface below. '
                'If Test reports a black frame or clicks do not register, switch to Android Emulator (ADB) above.'
            )
            self._btn_auto.setText('Reset to GPG Default')
        else:
            self._win32_hint.setText(
                'RaidR auto-detects the Google Play Games Clash of Clans window by default. '
                'If it attaches to the wrong window, select the game window below and click "Use selected".'
            )
            self._btn_auto.setText('Auto-detect')

    def _load_window_ui_from_saved(self):
        self._loading_window_ui = True
        try:
            saved = load_window_selection()
            backend = saved.normalized_backend()
            idx = self._backend_combo.findData(backend)
            if idx >= 0:
                self._backend_combo.setCurrentIndex(idx)

            preset_key = saved.emulator_preset or 'auto'
            p_idx = self._adb_preset_combo.findData(preset_key)
            if p_idx >= 0:
                self._adb_preset_combo.setCurrentIndex(p_idx)

            self._adb_path_edit.setText(saved.adb_path)
            eff_port = saved.adb_server_port or adb_server_port_for_preset(preset_key)
            self._adb_port_edit.setText(str(eff_port) if eff_port > 0 else '')
            self._apply_adb_preset_hints(preset_key)

            default_ep = str(EMULATOR_PRESETS.get(preset_key, EMULATOR_PRESETS['auto']).get('default_endpoint', '127.0.0.1:5555'))
            self._adb_endpoint_edit.setText(saved.adb_endpoint or default_ep)

            if saved.adb_serial:
                if self._adb_device_combo.findData(saved.adb_serial) < 0:
                    self._adb_device_combo.addItem(f'{saved.adb_serial} (saved)', saved.adb_serial)
                d_idx = self._adb_device_combo.findData(saved.adb_serial)
                if d_idx >= 0:
                    self._adb_device_combo.setCurrentIndex(d_idx)

            self._apply_backend_visibility()
            if backend == BACKEND_ADB:
                target = saved.adb_serial or saved.adb_endpoint or 'not set'
                self._window_status.setText(f'ADB emulator mode active (target: {target}).')
            elif backend == BACKEND_CUSTOM_WINDOW:
                if saved.is_set():
                    surf = saved.child_class or 'auto surface'
                    self._window_status.setText(f"Custom emulator window: {saved.title or '(saved)'} [{surf}]")
                else:
                    self._window_status.setText('Select an emulator window below and click "Use selected".')
            else:
                if saved.is_set():
                    self._window_status.setText(f"Pinned Google Play Games window: {saved.title or '(saved)'}")
                else:
                    self._window_status.setText('Using Google Play Games auto-detect.')
        finally:
            self._loading_window_ui = False

    def _on_backend_changed(self):
        if getattr(self, '_loading_window_ui', False):
            return
        backend = self._current_backend()
        self._apply_backend_visibility()

        if backend == BACKEND_GPG:
            saved = load_window_selection()
            if saved.normalized_backend() != BACKEND_GPG:
                clear_window_selection()
                self.windowSettingsChanged.emit()
                self._flash_status_bar('Switched to Google Play Games (Default)')
            self._refresh_windows()
        elif backend == BACKEND_CUSTOM_WINDOW:
            self._refresh_windows()
            self._window_status.setText('Select your emulator window below, pick a target surface, and click "Use selected".')
        elif backend == BACKEND_ADB:
            self._apply_adb_preset_hints(self._current_adb_preset())
            self._refresh_adb_devices(quiet=True)

    def _selected_candidate(self):
        row = self._window_list.currentRow()
        if 0 <= row < len(self._candidates):
            return self._candidates[row]
        return None

    def _update_window_buttons(self):
        cand = self._selected_candidate()
        has_sel = cand is not None
        self._btn_test.setEnabled(has_sel)
        self._btn_use.setEnabled(has_sel)
        self._btn_info.setEnabled(has_sel)

    def _on_window_selection_changed(self):
        self._update_window_buttons()
        if self._current_backend() == BACKEND_CUSTOM_WINDOW:
            self._populate_custom_surfaces()

    def _populate_custom_surfaces(self):
        cand = self._selected_candidate()
        saved = load_window_selection()
        saved_child = saved.child_class if saved.normalized_backend() == BACKEND_CUSTOM_WINDOW else ''

        self._custom_surface_combo.blockSignals(True)
        try:
            self._custom_surface_combo.clear()
            auto_label = 'Auto (best render child or window)'
            if cand is not None:
                detected = cand.child_class or cand.custom_surface_class
                if detected:
                    auto_label = f'Auto (detected: {detected})'
                else:
                    auto_label = 'Auto (top-level client area)'
            self._custom_surface_combo.addItem(auto_label, '')
            self._custom_surface_combo.addItem('Top-level client area', TOP_LEVEL_SURFACE_TOKEN)
            if cand is not None:
                try:
                    descendants = WindowService().enumerate_descendants(cand.top_hwnd)
                    seen_cls = set()
                    for d in descendants:
                        if not d.cls or d.cls in seen_cls:
                            continue
                        if d.width <= 0 or d.height <= 0:
                            continue
                        seen_cls.add(d.cls)
                        tag = ' [surface]' if (d.is_surface or d.is_emulator_surface) else ''
                        self._custom_surface_combo.addItem(f'{d.cls} ({d.width}x{d.height}){tag}', d.cls)
                except Exception as exc:
                    logger.debug('Could not inspect child surfaces: %s', exc)
            if saved_child:
                idx = self._custom_surface_combo.findData(saved_child)
                if idx >= 0:
                    self._custom_surface_combo.setCurrentIndex(idx)
        finally:
            self._custom_surface_combo.blockSignals(False)

    def _refresh_windows(self):
        try:
            backend = self._current_backend()
            if backend == BACKEND_ADB:
                return
            self._candidates = WindowService().enumerate_windows(backend=backend)
            saved = load_window_selection()
            self._window_list.clear()
            selected_row = -1
            for i, cand in enumerate(self._candidates):
                item = QListWidgetItem(cand.display_label(backend=backend))
                if backend == BACKEND_CUSTOM_WINDOW:
                    if not cand.has_emulator_surface:
                        item.setForeground(self._muted_brush())
                elif not cand.is_game:
                    item.setForeground(self._muted_brush())
                self._window_list.addItem(item)
                if not saved or not saved.is_set():
                    continue
                if saved.normalized_backend() != backend:
                    continue
                if cand.title.strip().lower() != saved.title.strip().lower():
                    continue
                if saved.top_class and cand.top_class != saved.top_class:
                    continue
                selected_row = i
            if selected_row >= 0:
                self._window_list.setCurrentRow(selected_row)
            if not self._candidates:
                self._window_status.setText('No visible windows found. Open the game, then Refresh.')
            elif saved and saved.is_set() and saved.normalized_backend() == backend:
                self._window_status.setText(f"Pinned window: {saved.title or '(saved)'}")
            elif backend == BACKEND_CUSTOM_WINDOW:
                self._window_status.setText('Select your emulator window below, verify with Test, and click "Use selected".')
            else:
                self._window_status.setText('Using Google Play Games auto-detect.')
            self._update_window_buttons()
            if backend == BACKEND_CUSTOM_WINDOW:
                self._populate_custom_surfaces()
        except Exception as exc:
            logger.warning(f'Could not enumerate windows: {exc}')
            self._candidates = []

    def _muted_brush(self):
        return QColor(TOKENS['text_muted'])

    @staticmethod
    def _aspect_label(w, h):
        if not w or not h:
            return 'size unavailable'
        aspect = resolve_aspect_key(w, h)
        if aspect is None:
            return f'{w}x{h} (not ~16:9/16:10)'
        pretty = '16:9' if aspect == '16_9' else '16:10'
        return f'{w}x{h} ({pretty})'

    def _on_test_window(self):
        cand = self._selected_candidate()
        if cand is None:
            return None
        backend = self._current_backend()
        ws = WindowService()

        if backend == BACKEND_CUSTOM_WINDOW:
            surf_choice = str(self._custom_surface_combo.currentData() or '')
            target_hwnd = 0
            client_only = False
            label = cand.top_class

            if surf_choice == TOP_LEVEL_SURFACE_TOKEN:
                target_hwnd = cand.top_hwnd
                client_only = ws._client_differs_from_window(cand.top_hwnd)
                label = f'{cand.top_class} (client)'
            elif surf_choice:
                (ch_hwnd, ch_cls) = ws._find_descendant(cand.top_hwnd, lambda c: c == surf_choice)
                if ch_hwnd:
                    target_hwnd = ch_hwnd
                    label = ch_cls
            else:
                if cand.child_hwnd:
                    target_hwnd = cand.child_hwnd
                    label = cand.child_class
                elif cand.custom_surface_hwnd:
                    target_hwnd = cand.custom_surface_hwnd
                    label = cand.custom_surface_class
                else:
                    target_hwnd = cand.top_hwnd
                    client_only = ws._client_differs_from_window(cand.top_hwnd)
                    label = f'{cand.top_class} (client)' if client_only else cand.top_class

            surface_size = ws.window_pixel_size(target_hwnd, client_only=client_only)
            if surface_size is None:
                self._window_status.setText('Could not read the target window size. Is the emulator minimized?')
                return None
            (sw, sh) = surface_size
            lines = [f'Capture target {label}: {self._aspect_label(sw, sh)}']
            frame = ws.capture_hwnd(target_hwnd, client_only=client_only)
            if ws.is_blank_frame(frame):
                lines.append('Warning: captured frame is black/blank (GPU rendering may block PrintWindow) — try another child surface or switch to Android Emulator (ADB).')
            elif resolve_aspect_key(sw, sh) is None:
                lines.append('Surface aspect unsupported — resize emulator to 16:9 or 16:10.')
            else:
                lines.append('Capture OK! Click "Use selected" to save this emulator window.')
            self._window_status.setText('\n'.join(lines))
            return None

        if not cand.is_game:
            self._window_status.setText('No Google Play Games surface (CROSVM) under this window — pick the Google Play Games window or switch Emulator / Backend above.')
            return None
        surface_size = ws.window_pixel_size(cand.child_hwnd)
        if surface_size is None:
            self._window_status.setText('Could not read the window size. Is the game minimized?')
            return None
        sub_size = None
        try:
            for d in ws.enumerate_descendants(cand.top_hwnd):
                if not d.cls.lower() == 'subwin':
                    continue
                sub_size = (d.width, d.height)
            (sw, sh) = surface_size
            lines = [f'Capture target {cand.child_class}: {self._aspect_label(sw, sh)}']
            if not sub_size is None:
                lines.append(f'Inner subWin: {self._aspect_label(*sub_size)}')
            if resolve_aspect_key(sw, sh) is None:
                lines.append('Surface aspect unsupported - try resizing the game window.')
            else:
                lines.append('Surface OK to use.')
            self._window_status.setText('\n'.join(lines))
        except Exception as exc:
            logger.warning(f'Could not inspect subWin: {exc}')

    def _on_switch_display_169(self):
        (ok, size, reason) = self._display.switch_to_16_9()
        if ok and reason == 'already_16_9':
            self._window_status.setText('Your display is already 16:9 - just (re)launch Clash in Google Play Games and it will render 16:9.')
        elif ok:
            self._window_status.setText(f'Display set to {size[0]}x{size[1]} (16:9). Now FULLY close and reopen Clash in Google Play Games, then click "Restore my display".')
        elif reason == 'no_16_9_mode':
            self._window_status.setText('Your display driver offers no 16:9 mode - use a 16:9 monitor for the game instead.')
        else:
            self._window_status.setText('Could not switch the display resolution.')
        self._flash_status_bar('Display set to 16:9' if ok else 'Display switch failed')

    def _on_restore_display(self):
        (ok, size, reason) = self._display.restore()
        if ok:
            self._window_status.setText(f'Display restored to {size[0]}x{size[1]}. If you relaunched Clash while in 16:9 it stays 16:9 - press Test to confirm, then Start.')
        elif reason == 'nothing_to_restore':
            self._window_status.setText('Nothing to restore - you have not switched your display (or it was already restored).')
        else:
            self._window_status.setText('Could not restore the display. Use Windows Settings -> Display to set it back.')
        self._flash_status_bar('Display restored' if ok else 'Restore failed')

    def _on_window_info(self):
        cand = self._selected_candidate()
        if cand is None:
            return None
        try:
            descendants = WindowService().enumerate_descendants(cand.top_hwnd)
            WindowInfoDialog(self.window(), cand, descendants).exec()
        except Exception as exc:
            logger.warning(f'Could not enumerate descendants: {exc}')

    def _on_use_window(self):
        cand = self._selected_candidate()
        if cand is None:
            return None
        backend = self._current_backend()
        if backend == BACKEND_CUSTOM_WINDOW:
            surf = str(self._custom_surface_combo.currentData() or '')
            sel = cand.to_selection(BACKEND_CUSTOM_WINDOW, child_class_override=surf)
            save_window_selection(sel)
            self._window_status.setText(f"Saved custom emulator window: {cand.title or '(no title)'}. Press Test to verify.")
            self._flash_status_bar('Emulator window saved')
            self.windowSettingsChanged.emit()
            return None
        save_window_selection(cand.to_selection(BACKEND_GPG))
        self._window_status.setText(f"Pinned: {cand.title or '(no title)'}. Press Test to verify.")
        self._flash_status_bar('Window saved')
        self.windowSettingsChanged.emit()

    def _on_auto_detect(self):
        clear_window_selection()
        self._loading_window_ui = True
        try:
            idx = self._backend_combo.findData(BACKEND_GPG)
            if idx >= 0:
                self._backend_combo.setCurrentIndex(idx)
            self._apply_backend_visibility()
        finally:
            self._loading_window_ui = False
        self._window_status.setText('Cleared — using Google Play Games auto-detect (Default).')
        self._flash_status_bar('Google Play Games (Default)')
        self.windowSettingsChanged.emit()
        self._refresh_windows()

    # --- ADB handlers ---

    def _current_adb_preset(self) -> str:
        return str(self._adb_preset_combo.currentData() or 'auto')

    def _current_adb_server_port(self) -> int:
        raw = self._adb_port_edit.text().strip() if hasattr(self, '_adb_port_edit') else ''
        if raw:
            try:
                val = int(raw)
                if 1 <= val <= 65535:
                    return val
            except ValueError:
                pass
        return adb_server_port_for_preset(self._current_adb_preset())

    def _apply_adb_preset_hints(self, preset_key: str):
        detected_adb = find_adb_executable('', preset_key=preset_key)
        self._adb_path_edit.setPlaceholderText(
            f'Auto-detected: {detected_adb}' if detected_adb else 'Leave blank to auto-detect adb.exe'
        )
        if preset_key == 'apkstart':
            self._adb_endpoint_edit.setPlaceholderText('Not needed for ApkStart (uses emulator-5554 on port 5044)')
        else:
            self._adb_endpoint_edit.setPlaceholderText('127.0.0.1:5555')

    def _adb_configured_path(self) -> str:
        return self._adb_path_edit.text().strip()

    def _on_adb_preset_changed(self):
        if getattr(self, '_loading_window_ui', False):
            return
        key = self._current_adb_preset()
        preset = EMULATOR_PRESETS.get(key, EMULATOR_PRESETS['auto'])
        new_ep = str(preset.get('default_endpoint', '') or '')
        cur_ep = self._adb_endpoint_edit.text().strip()
        known_defaults = {str(v.get('default_endpoint', '') or '') for v in EMULATOR_PRESETS.values()}
        if not cur_ep or cur_ep in known_defaults:
            self._adb_endpoint_edit.setText(new_ep)
        preset_port = adb_server_port_for_preset(key)
        self._adb_port_edit.setText(str(preset_port) if preset_port > 0 else '')
        self._apply_adb_preset_hints(key)
        self._refresh_adb_devices(quiet=True)

    def _on_adb_browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            'Select ADB Executable',
            '',
            'ADB Executable (adb.exe HD-Adb.exe nox_adb.exe adb_server.exe);;Executables (*.exe);;All Files (*)',
        )
        if path:
            self._adb_path_edit.setText(path)
            self._refresh_adb_devices(quiet=False)

    def _on_adb_autofind(self):
        found = find_adb_executable('', preset_key=self._current_adb_preset())
        if found:
            self._adb_path_edit.setText(found)
            self._window_status.setText(f'Found ADB: {found}')
            self._refresh_adb_devices(quiet=True)
        else:
            self._window_status.setText('Could not auto-find adb.exe. Install Android platform-tools or Browse to your emulator\'s adb.exe.')

    def _populate_adb_devices(self, devices, select_serial: str = ''):
        prev = select_serial or str(self._adb_device_combo.currentData() or '')
        self._adb_device_combo.blockSignals(True)
        try:
            self._adb_device_combo.clear()
            for dev in devices:
                self._adb_device_combo.addItem(dev.display_label(), dev.serial)
            if prev:
                idx = self._adb_device_combo.findData(prev)
                if idx >= 0:
                    self._adb_device_combo.setCurrentIndex(idx)
        finally:
            self._adb_device_combo.blockSignals(False)

    def _refresh_adb_devices(self, *, quiet: bool = False):
        preset_key = self._current_adb_preset()
        server_port = self._current_adb_server_port()
        exe = find_adb_executable(self._adb_configured_path(), preset_key=preset_key)
        if not exe:
            self._adb_device_combo.clear()
            if not quiet:
                self._window_status.setText('ADB executable not found. Use Browse… or install Android platform-tools / an emulator with ADB.')
            return
        devices, err = self._adb.list_devices(configured_path=exe, server_port=server_port, preset_key=preset_key)
        if err:
            if not quiet:
                self._window_status.setText(f'ADB error: {err}')
            return
        saved = load_window_selection()
        self._populate_adb_devices(devices, select_serial=saved.adb_serial)
        online = [d for d in devices if d.is_online]
        if not quiet:
            if online:
                self._window_status.setText(f'Found {len(online)} online ADB device(s). Click "Test" or "Use ADB Emulator".')
            elif devices:
                self._window_status.setText(f'Found {len(devices)} ADB device(s), none online yet (check authorization/ADB toggle in emulator).')
            elif preset_key == 'apkstart':
                self._window_status.setText('No ApkStart device detected on ADB server port 5044. Launch Clash of Clans in ApkStart first, then click Refresh.')
            else:
                self._window_status.setText('No ADB devices detected. Enter host:port and click "Connect", or click "Scan Ports".')

    def _on_adb_connect(self):
        preset_key = self._current_adb_preset()
        server_port = self._current_adb_server_port()
        ep = normalize_endpoint(self._adb_endpoint_edit.text())
        if not ep:
            if preset_key == 'apkstart':
                self._window_status.setText('ApkStart uses emulator-5554 on ADB server port 5044 directly (no host:port connect needed) — click Refresh or Scan Ports.')
            else:
                self._window_status.setText('Enter an ADB address like 127.0.0.1:5555.')
            return
        self._adb_endpoint_edit.setText(ep)
        exe = find_adb_executable(self._adb_configured_path(), preset_key=preset_key)
        if not exe:
            self._window_status.setText('ADB executable not found. Browse to adb.exe first.')
            return
        ok, msg = self._adb.connect(ep, configured_path=exe, server_port=server_port, preset_key=preset_key)
        devices, _ = self._adb.list_devices(configured_path=exe, server_port=server_port, preset_key=preset_key)
        self._populate_adb_devices(devices, select_serial=ep if ok else '')
        self._window_status.setText(msg)
        if ok:
            self._save_adb_selection(serial_override=ep)

    def _on_adb_scan(self):
        preset_key = self._current_adb_preset()
        server_port = self._current_adb_server_port()
        exe = find_adb_executable(self._adb_configured_path(), preset_key=preset_key)
        if not exe:
            self._window_status.setText('ADB executable not found. Browse to adb.exe first.')
            return
        devices, connected_eps, err = self._adb.scan_emulator_ports(
            preset_key=preset_key,
            configured_path=exe,
            server_port=server_port,
        )
        if err:
            self._window_status.setText(f'ADB scan failed: {err}')
            return
        online = [d for d in devices if d.is_online]
        preferred = connected_eps[0] if connected_eps else (online[0].serial if online else '')
        self._populate_adb_devices(devices, select_serial=preferred)
        if online:
            self._window_status.setText(f'Connected/found {len(online)} ADB device(s): {", ".join(d.serial for d in online)}. Click "Test" then "Use ADB Emulator".')
        elif preset_key == 'apkstart':
            self._window_status.setText('No ApkStart device found on ADB server port 5044. Launch Clash of Clans in ApkStart first, then click Scan Ports.')
        else:
            self._window_status.setText('No listening emulator ADB ports found. Make sure ADB debugging is enabled inside your emulator settings.')

    def _on_adb_test(self):
        preset_key = self._current_adb_preset()
        server_port = self._current_adb_server_port()
        exe = find_adb_executable(self._adb_configured_path(), preset_key=preset_key)
        if not exe:
            self._window_status.setText('ADB executable not found.')
            return
        serial = str(self._adb_device_combo.currentData() or '').strip()
        ep = normalize_endpoint(self._adb_endpoint_edit.text())
        resolved = self._adb.ensure_device_online(
            serial=serial,
            endpoint=ep,
            configured_path=exe,
            server_port=server_port,
            preset_key=preset_key,
        )
        if not resolved:
            self._window_status.setText('ADB device is offline or unreachable. Start the emulator and click Connect / Scan Ports.')
            return
        frame = self._adb.screenshot(resolved, configured_path=exe, server_port=server_port, preset_key=preset_key)
        if WindowService.is_blank_frame(frame):
            self._window_status.setText(f'Connected to {resolved}, but screencap returned a blank/failed frame.')
            return
        h, w = frame.shape[:2]
        lines = [f'ADB capture {resolved}: {self._aspect_label(w, h)}']
        touch = self._adb._get_touch_device(resolved, configured_path=exe, server_port=server_port, preset_key=preset_key)
        lines.append('Multi-touch zoom: OK' if touch else 'Multi-touch zoom: not detected (tap/swipe still work)')
        if resolve_aspect_key(w, h) is None:
            lines.append('Aspect ratio unsupported — set emulator resolution to 16:9 (e.g. 1280x720 or 1920x1080) or 16:10.')
        else:
            lines.append('ADB emulator ready! Click "Use ADB Emulator" to save.')
        self._window_status.setText('\n'.join(lines))

    def _save_adb_selection(self, *, serial_override: str = ''):
        serial = (serial_override or str(self._adb_device_combo.currentData() or '')).strip()
        ep = normalize_endpoint(self._adb_endpoint_edit.text())
        preset_key = self._current_adb_preset()
        server_port = self._current_adb_server_port()
        if not serial and not ep and not (preset_key == 'apkstart' and server_port > 0):
            self._window_status.setText('Connect or select an ADB device first.')
            return False
        sel = WindowSelection(
            backend=BACKEND_ADB,
            adb_path=self._adb_configured_path(),
            adb_serial=serial or ep or ('emulator-5554' if preset_key == 'apkstart' else ''),
            adb_endpoint=ep,
            emulator_preset=preset_key,
            adb_server_port=server_port,
        )
        save_window_selection(sel)
        self._window_status.setText(f'Saved ADB emulator: {sel.adb_serial}. Press Test to verify.')
        self._flash_status_bar('ADB emulator saved')
        self.windowSettingsChanged.emit()
        return True

    def _on_adb_use(self):
        self._save_adb_selection()

    def _flash_status_bar(self, msg):
        win = self.window()
        if isinstance(win, QMainWindow) and win.statusBar() is not None:
            win.statusBar().showMessage(msg, 1500)

    def _build_updates_card(self):
        card = Card()
        card.card_layout.addWidget(SectionTitle('Software Updates'))
        
        row = QHBoxLayout()
        row.setSpacing(SPACING['md'])

        vbox = QVBoxLayout()
        vbox.setSpacing(2)
        lbl_cur = QLabel(f"Installed Version: v{__version__}")
        lbl_cur.setStyleSheet(f"color: {TOKENS['text']}; font-weight: 700; font-size: 13px;")
        self._update_status_lbl = QLabel("Up to date")
        self._update_status_lbl.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 12px;")
        vbox.addWidget(lbl_cur)
        vbox.addWidget(self._update_status_lbl)
        row.addLayout(vbox, stretch=1)

        self._pending_update_info: Optional[UpdateInfo] = None

        self._btn_changelog = chip_button('Changelog', parent=self)
        self._btn_changelog.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_changelog.clicked.connect(self._open_changelog_dialog)
        row.addWidget(self._btn_changelog)

        self._btn_check_updates = chip_button('Check for Updates', parent=self)
        self._btn_check_updates.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_check_updates.clicked.connect(self._manual_check_updates)
        row.addWidget(self._btn_check_updates)

        self._btn_install_update = primary_button('Install Update', parent=self)
        self._btn_install_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_install_update.setVisible(False)
        self._btn_install_update.clicked.connect(self._open_update_dialog)
        row.addWidget(self._btn_install_update)

        card.card_layout.addLayout(row)
        return card

    def _manual_check_updates(self):
        self._btn_check_updates.setEnabled(False)
        self._update_status_lbl.setText('Checking GitHub releases...')
        self._update_status_lbl.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 12px;")

        self._manual_checker = UpdateCheckerThread(current_version=__version__, parent=self)
        self._manual_checker.updateAvailable.connect(self._on_manual_update_found)
        self._manual_checker.upToDate.connect(self._on_manual_up_to_date)
        self._manual_checker.checkFailed.connect(self._on_manual_check_failed)
        self._manual_checker.start()

    def _on_manual_update_found(self, info: UpdateInfo):
        self._btn_check_updates.setEnabled(True)
        self.notify_update_available(info)
        self._open_update_dialog()

    def _on_manual_up_to_date(self, current_ver: str):
        self._btn_check_updates.setEnabled(True)
        self.notify_up_to_date(current_ver)
        self._flash_status_bar('RaidR is already up to date')

    def _on_manual_check_failed(self, err_msg: str):
        self._btn_check_updates.setEnabled(True)
        self._update_status_lbl.setText(f'Check failed: {err_msg[:30]}')
        self._update_status_lbl.setStyleSheet(f"color: {TOKENS['danger']}; font-size: 12px;")

    def notify_update_available(self, info: UpdateInfo):
        self._pending_update_info = info
        self._update_status_lbl.setText(f"Update available: RaidR v{info.version}")
        self._update_status_lbl.setStyleSheet(f"color: {TOKENS['primary']}; font-size: 12px; font-weight: bold;")
        self._btn_install_update.setVisible(True)

    def notify_up_to_date(self, current_ver: str):
        self._update_status_lbl.setText("You are running the latest version.")
        self._update_status_lbl.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 12px;")
        self._btn_install_update.setVisible(False)

    def _open_changelog_dialog(self):
        dlg = ChangelogDialog(parent=self.window())
        dlg.exec()

    def _open_update_dialog(self):
        if not self._pending_update_info:
            return
        dlg = UpdateDialog(self._pending_update_info, parent=self.window())
        dlg.exec()
