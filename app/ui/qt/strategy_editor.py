"""Custom Strategy Editor Dialog — full visual strategy designer."""
from __future__ import annotations
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QImage, QPixmap, QColor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget
)

from app.ui.qt.theme import SPACING, TOKENS
from app.ui.qt.widgets import (
    Card, SectionTitle, ThemedComboBox as QComboBox, ToggleSwitch, chip_button, danger_button,
    neutral_button, primary_button
)
from app.utils.common import ensure_dir, get_resource_path
from app.utils.custom_strategy_store import (
    SPELL_DEPLOY_PRESETS, STRATEGY_DEPLOY_PRESETS, get_custom_troops_dir, get_default_hero_abilities
)
from app.ui.qt.game_cropper import GameCropWindow
from app.ui.qt.custom_deployment_editor import CustomDeploymentDialog
from app.ui.qt.strategy_share_dialog import ImportStrategyDialog, ShareStrategyDialog


class _UnitRowBase(QWidget):
    """Shared icon snipping, upload, paste, style, count, and delete controls for troop/spell rows."""

    def __init__(self, unit_data: Dict[str, Any], on_delete: Optional[callable] = None, fallback_text: str = 'Unit', parent=None):
        super().__init__(parent)
        self._unit_data = dict(unit_data)
        self._on_delete = on_delete
        self._fallback_text = fallback_text

    def _build_base_controls(
        self,
        layout: QHBoxLayout,
        *,
        name_label: str,
        icon_label: str,
        style_label: str,
        count_label: str,
        presets: List[tuple],
        default_style: str,
        default_name: str,
        count_max: int,
        delete_tooltip: str,
        name_width: int = 130,
        snip_width: int = 138,
        count_width: int = 85,
        preview_size: int = 50,
    ):
        self._preview = QLabel()
        self._preview.setFixedSize(preview_size, preview_size)
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setStyleSheet(f"""
            background: {TOKENS.get('surface_hi', 'rgba(26, 32, 45, 0.82)')};
            border: 1px solid {TOKENS.get('border_hi', '#3E4D66')};
            border-radius: 8px;
        """)
        layout.addWidget(self._preview)

        vbox_name = QVBoxLayout()
        vbox_name.setSpacing(4)
        lbl_name = QLabel(name_label)
        lbl_name.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        self._name_input = QLineEdit(self._unit_data.get('name', default_name))
        self._name_input.setFixedWidth(name_width)
        self._name_input.setFixedHeight(34)
        vbox_name.addWidget(lbl_name)
        vbox_name.addWidget(self._name_input)
        layout.addLayout(vbox_name)

        vbox_btns = QVBoxLayout()
        vbox_btns.setSpacing(4)
        lbl_icon = QLabel(icon_label)
        lbl_icon.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        vbox_btns.addWidget(lbl_icon)

        btn_snip = primary_button('Snip from Game', parent=self)
        btn_snip.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_snip.setFixedWidth(snip_width)
        btn_snip.setFixedHeight(30)
        btn_snip.clicked.connect(self._snip_from_game)
        btn_snip.setToolTip('Grabs real-time Clash of Clans screen so you can crop with perfect pixel accuracy.')

        half_w = max(56, (snip_width - 6) // 2)
        btn_row_extra = QHBoxLayout()
        btn_row_extra.setSpacing(6)
        btn_upload = chip_button('Upload', parent=self)
        btn_upload.setFixedWidth(half_w)
        btn_upload.setFixedHeight(22)
        btn_upload.setStyleSheet("padding: 2px 4px; font-size: 11px;")
        btn_upload.clicked.connect(self._select_image)

        btn_paste = chip_button('Paste', parent=self)
        btn_paste.setFixedWidth(half_w)
        btn_paste.setFixedHeight(22)
        btn_paste.setStyleSheet("padding: 2px 4px; font-size: 11px;")
        btn_paste.clicked.connect(self._paste_image)

        btn_row_extra.addWidget(btn_upload)
        btn_row_extra.addWidget(btn_paste)
        vbox_btns.addWidget(btn_snip)
        vbox_btns.addLayout(btn_row_extra)
        layout.addLayout(vbox_btns)

        vbox_style = QVBoxLayout()
        vbox_style.setSpacing(4)
        lbl_style = QLabel(style_label)
        lbl_style.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        self._style_combo = QComboBox()
        self._style_combo.setFixedHeight(34)
        for label, val in presets:
            self._style_combo.addItem(label, val)
        curr_style = self._unit_data.get('deploy_style', default_style)
        idx = self._style_combo.findData(curr_style)
        if idx >= 0:
            self._style_combo.setCurrentIndex(idx)
        vbox_style.addWidget(lbl_style)
        vbox_style.addWidget(self._style_combo)
        layout.addLayout(vbox_style, stretch=1)

        vbox_count = QVBoxLayout()
        vbox_count.setSpacing(4)
        lbl_count = QLabel(count_label)
        lbl_count.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        self._count_spin = QSpinBox()
        self._count_spin.setRange(0, count_max)
        self._count_spin.setValue(int(self._unit_data.get('count', 0)))
        self._count_spin.setFixedWidth(count_width)
        self._count_spin.setFixedHeight(34)
        vbox_count.addWidget(lbl_count)
        vbox_count.addWidget(self._count_spin)
        layout.addLayout(vbox_count)

        self._del_btn = danger_button('', parent=self)
        self._del_btn.setFixedSize(32, 32)
        self._del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._del_btn.setToolTip(delete_tooltip)
        del_icon_path = get_resource_path('assets/icon_delete_x.png')
        if del_icon_path.is_file():
            self._del_btn.setIcon(QPixmap(str(del_icon_path)))
            self._del_btn.setIconSize(QSize(16, 16))
        else:
            self._del_btn.setText('X')
        self._del_btn.clicked.connect(self._delete_clicked)

    def _delete_clicked(self):
        if self._on_delete:
            self._on_delete(self)

    def _refresh_preview(self):
        tmpl = self._unit_data.get('template', '')
        is_custom = self._unit_data.get('is_custom_image', False)

        img = QImage()
        if is_custom and tmpl and Path(tmpl).is_file():
            img = QImage(tmpl)
        elif tmpl:
            cand = get_resource_path(f"templates/16_9/{tmpl if tmpl.endswith('.png') else tmpl + '.png'}")
            if cand.is_file():
                img = QImage(str(cand))

        if not img.isNull():
            self._preview.setPixmap(
                QPixmap.fromImage(img).scaled(
                    40, 40,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                )
            )
        else:
            sword_icon = get_resource_path('assets/sword_placeholder.png')
            if sword_icon.is_file():
                self._preview.setPixmap(
                    QPixmap.fromImage(QImage(str(sword_icon))).scaled(
                        36, 36,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation
                    )
                )
            else:
                self._preview.setText(self._fallback_text)
                self._preview.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {TOKENS['primary']}; border: 1px solid {TOKENS['border_hi']}; border-radius: 6px;")

    def _save_image_data(self, image: QImage):
        if image.isNull():
            return
        dest_dir = get_custom_troops_dir()
        filename = f"crop_{uuid.uuid4().hex[:8]}.png"
        path = dest_dir / filename
        image.convertToFormat(QImage.Format.Format_RGB32).save(str(path), 'PNG')

        self._unit_data['template'] = str(path)
        self._unit_data['is_custom_image'] = True
        self._refresh_preview()

    def _snip_from_game(self):
        cropper = GameCropWindow(parent=self.window())
        if cropper.exec() == QDialog.DialogCode.Accepted and cropper.cropped_image:
            self._save_image_data(cropper.cropped_image)

    def _select_image(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, f'Select {self._fallback_text} Deploy Bar Icon Crop', '',
            'Images (*.png *.jpg *.jpeg *.bmp *.webp)'
        )
        if filename:
            self._save_image_data(QImage(filename))

    def _paste_image(self):
        img = QApplication.clipboard().image()
        if img.isNull():
            QMessageBox.warning(self, 'Clipboard Empty', f'Please copy a crop of the {self._fallback_text.lower()} icon first.')
            return
        self._save_image_data(img)


class TroopRowWidget(_UnitRowBase):
    """Row representing one troop inside a custom strategy."""

    def __init__(self, troop_data: Dict[str, Any], on_delete: Optional[callable] = None, parent=None):
        super().__init__(troop_data, on_delete=on_delete, fallback_text='Troop', parent=parent)
        self.troop_data = self._unit_data

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 6)
        layout.setSpacing(12)
        self._build_base_controls(
            layout,
            name_label='TROOP NAME',
            icon_label='TROOP ICON',
            style_label='DEPLOY STYLE',
            count_label='COUNT (0=ALL)',
            presets=STRATEGY_DEPLOY_PRESETS,
            default_style='four_edge_spam',
            default_name='Troop',
            count_max=150,
            delete_tooltip='Remove this troop',
        )
        layout.addWidget(self._del_btn)
        self._refresh_preview()

    def get_data(self) -> Dict[str, Any]:
        self._unit_data['name'] = self._name_input.text().strip() or 'Troop'
        self._unit_data['deploy_style'] = self._style_combo.currentData()
        self._unit_data['count'] = self._count_spin.value()
        return dict(self._unit_data)


class SpellRowWidget(_UnitRowBase):
    """Row representing one spell inside a custom strategy."""

    def __init__(self, spell_data: Dict[str, Any], on_delete: Optional[callable] = None, parent=None):
        super().__init__(spell_data, on_delete=on_delete, fallback_text='Spell', parent=parent)
        self.spell_data = self._unit_data

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 6)
        layout.setSpacing(8)
        self._build_base_controls(
            layout,
            name_label='SPELL NAME',
            icon_label='SPELL ICON',
            style_label='WHERE TO DEPLOY',
            count_label='COUNT (0=ALL)',
            presets=SPELL_DEPLOY_PRESETS,
            default_style='lead_inward',
            default_name='Spell',
            count_max=15,
            delete_tooltip='Remove this spell',
            name_width=108,
            snip_width=128,
            count_width=68,
            preview_size=46,
        )

        vbox_start = QVBoxLayout()
        vbox_start.setSpacing(4)
        lbl_start = QLabel('START DELAY')
        lbl_start.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        self._initial_delay_spin = QDoubleSpinBox()
        self._initial_delay_spin.setRange(0.0, 45.0)
        self._initial_delay_spin.setSingleStep(0.5)
        self._initial_delay_spin.setDecimals(1)
        self._initial_delay_spin.setSuffix(' s')
        self._initial_delay_spin.setValue(float(self._unit_data.get('initial_delay', 2.0)))
        self._initial_delay_spin.setFixedWidth(70)
        self._initial_delay_spin.setFixedHeight(34)
        self._initial_delay_spin.setToolTip('Seconds to wait after troop deploy before starting this spell (0 = immediate).')
        vbox_start.addWidget(lbl_start)
        vbox_start.addWidget(self._initial_delay_spin)
        layout.addLayout(vbox_start)

        vbox_between = QVBoxLayout()
        vbox_between.setSpacing(4)
        lbl_between = QLabel('BETWEEN')
        lbl_between.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        self._delay_spin = QDoubleSpinBox()
        self._delay_spin.setRange(0.1, 20.0)
        self._delay_spin.setSingleStep(0.2)
        self._delay_spin.setDecimals(1)
        self._delay_spin.setSuffix(' s')
        self._delay_spin.setValue(float(self._unit_data.get('delay', 1.2)))
        self._delay_spin.setFixedWidth(70)
        self._delay_spin.setFixedHeight(34)
        self._delay_spin.setToolTip('Seconds to wait between individual drops of this spell.')
        vbox_between.addWidget(lbl_between)
        vbox_between.addWidget(self._delay_spin)
        layout.addLayout(vbox_between)

        layout.addWidget(self._del_btn)
        self._refresh_preview()

    def get_data(self) -> Dict[str, Any]:
        self._unit_data['name'] = self._name_input.text().strip() or 'Spell'
        self._unit_data['deploy_style'] = self._style_combo.currentData()
        self._unit_data['count'] = self._count_spin.value()
        self._unit_data['initial_delay'] = round(float(self._initial_delay_spin.value()), 2)
        self._unit_data['delay'] = round(float(self._delay_spin.value()), 2)
        return dict(self._unit_data)



HERO_DEFINITIONS = [
    ('king', 'Barbarian King', ''),
    ('queen', 'Archer Queen', ''),
    ('warden', 'Grand Warden', ''),
    ('RC', 'Royal Champion', ''),
    ('prince', 'Minion Prince', ''),
]


class HeroAbilityRowWidget(QWidget):
    """Row representing hero ability trigger configuration."""

    def __init__(self, hero_key: str, hero_name: str, hero_icon: str, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.hero_key = hero_key

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(12)

        # Hero Label
        lbl_hero = QLabel(f"{hero_icon}  {hero_name}" if hero_icon else hero_name)
        lbl_hero.setFixedWidth(160)
        lbl_hero.setStyleSheet(f"""
            font-size: 13px;
            font-weight: 700;
            color: {TOKENS.get('text', '#FFFFFF')};
        """)
        layout.addWidget(lbl_hero)

        # Trigger Mode Combo
        self._mode_combo = QComboBox()
        self._mode_combo.setFixedHeight(32)
        self._mode_combo.setFixedWidth(155)
        self._mode_combo.addItem("Random (5–12s)", "random")
        self._mode_combo.addItem("Custom delay", "custom")
        self._mode_combo.addItem("Never", "never")

        curr_mode = config.get('mode', 'random')
        idx = self._mode_combo.findData(curr_mode)
        if idx >= 0:
            self._mode_combo.setCurrentIndex(idx)
        layout.addWidget(self._mode_combo)

        # Custom Delay SpinBox
        self._delay_spin = QSpinBox()
        self._delay_spin.setRange(1, 180)
        self._delay_spin.setValue(int(config.get('seconds', 15)))
        self._delay_spin.setFixedHeight(32)
        self._delay_spin.setFixedWidth(85)
        self._delay_spin.setSuffix(" sec")
        self._delay_spin.setToolTip("Seconds after deploying this hero before triggering ability")
        layout.addWidget(self._delay_spin)

        # Description text
        self._desc_label = QLabel()
        self._desc_label.setStyleSheet(f"font-size: 11px; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        layout.addWidget(self._desc_label, stretch=1)

        self._mode_combo.currentIndexChanged.connect(self._update_visibility)
        self._update_visibility()

    def _update_visibility(self):
        mode = self._mode_combo.currentData()
        if mode == 'custom':
            self._delay_spin.setVisible(True)
            self._desc_label.setText("after hero lands on battlefield")
        elif mode == 'random':
            self._delay_spin.setVisible(False)
            self._desc_label.setText("natural randomized delay (5–12 sec)")
        else: # never
            self._delay_spin.setVisible(False)
            self._desc_label.setText("do not trigger (leaves for auto / player)")

    def set_mode(self, mode: str, seconds: int = 15):
        idx = self._mode_combo.findData(mode)
        if idx >= 0:
            self._mode_combo.setCurrentIndex(idx)
        self._delay_spin.setValue(seconds)

    def get_data(self) -> Dict[str, Any]:
        return {
            'mode': self._mode_combo.currentData(),
            'seconds': self._delay_spin.value()
        }


class StrategyEditorDialog(QDialog):
    """Full-featured visual editor to create and edit custom multi-troop strategies."""

    def __init__(self, strategy_data: Optional[Dict[str, Any]] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Strategy Designer — RaidR')
        self.resize(840, 680)
        self.setMinimumSize(760, 540)

        # Apply dark background container styling to the dialog itself
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {TOKENS.get('bg_c1', '#11151C')};
                color: {TOKENS.get('text', '#FFFFFF')};
            }}
        """)

        # Clone or create initial structure
        if strategy_data:
            self._data = dict(strategy_data)
            self._data['troops'] = [dict(t) for t in strategy_data.get('troops', [])]
            self._data['spells'] = [dict(s) for s in (strategy_data.get('spells') or [])]
        else:
            self._data = {
                'id': f"strat_{uuid.uuid4().hex[:8]}",
                'name': 'New Strategy',
                'deploy_heroes': True,
                'deploy_spells': True,
                'hero_abilities': get_default_hero_abilities(),
                'troops': [
                    {
                        'name': 'Troop 1',
                        'template': '',
                        'is_custom_image': True,
                        'deploy_style': 'four_edge_spam',
                        'count': 0,
                        'delay': 0.15,
                    }
                ],
                'spells': [],
            }

        if 'hero_abilities' not in self._data or not isinstance(self._data.get('hero_abilities'), dict):
            self._data['hero_abilities'] = get_default_hero_abilities()

        self._custom_deployments: List[Dict[str, Any]] = list(self._data.get('custom_deployments', []))

        dialog_layout = QVBoxLayout(self)
        dialog_layout.setContentsMargins(SPACING['lg'], SPACING['lg'], SPACING['lg'], SPACING['lg'])
        dialog_layout.setSpacing(SPACING['md'])

        # Unified Main Scroll Area
        main_scroll = QScrollArea(self)
        main_scroll.setWidgetResizable(True)
        main_scroll.setFrameShape(QFrame.Shape.NoFrame)
        main_scroll.viewport().setAutoFillBackground(False)

        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 8, 0)
        content_layout.setSpacing(SPACING['md'])

        # Top Card: Strategy Details
        card_info = Card()
        info_layout = card_info.card_layout
        info_layout.setSpacing(12)

        lbl_section = SectionTitle('STRATEGY CONFIGURATION', parent=card_info)
        info_layout.addWidget(lbl_section)

        row_meta = QHBoxLayout()
        row_meta.setSpacing(SPACING['md'])

        lbl_name = QLabel('Strategy Name:', parent=card_info)
        lbl_name.setStyleSheet(f"font-weight: 700; color: {TOKENS['text']}; font-size: 13px;")
        self._name_field = QLineEdit(self._data.get('name', 'My Strategy'), parent=card_info)
        self._name_field.setFixedHeight(34)
        row_meta.addWidget(lbl_name)
        row_meta.addWidget(self._name_field, stretch=1)

        # Toggles
        self._toggle_heroes = ToggleSwitch(parent=card_info)
        self._toggle_heroes.setChecked(self._data.get('deploy_heroes', True))
        lbl_h = QLabel('Deploy Heroes', parent=card_info)
        lbl_h.setStyleSheet(f"color: {TOKENS['text']}; font-size: 12px; font-weight: 600;")
        row_meta.addWidget(self._toggle_heroes)
        row_meta.addWidget(lbl_h)

        row_meta.addSpacing(10)

        self._toggle_spells = ToggleSwitch(parent=card_info)
        self._toggle_spells.setChecked(self._data.get('deploy_spells', True))
        lbl_s = QLabel('Deploy Spells', parent=card_info)
        lbl_s.setStyleSheet(f"color: {TOKENS['text']}; font-size: 12px; font-weight: 600;")
        row_meta.addWidget(self._toggle_spells)
        row_meta.addWidget(lbl_s)

        info_layout.addLayout(row_meta)
        content_layout.addWidget(card_info)

        # Hero Ability Timing Card
        self._card_heroes = Card()
        heroes_layout = self._card_heroes.card_layout
        heroes_layout.setSpacing(8)

        row_h_title = QHBoxLayout()
        lbl_h_section = SectionTitle('HERO ABILITY TIMING', parent=self._card_heroes)
        row_h_title.addWidget(lbl_h_section)
        row_h_title.addStretch()

        # Quick preset chips
        btn_preset_rand = chip_button('All Random', parent=self._card_heroes)
        btn_preset_rand.setToolTip('Set all hero abilities to Random (5–12s)')
        btn_preset_rand.clicked.connect(lambda: self._apply_hero_preset('random'))

        btn_preset_15s = chip_button('All 15s', parent=self._card_heroes)
        btn_preset_15s.setToolTip('Set all hero abilities to Custom 15s delay')
        btn_preset_15s.clicked.connect(lambda: self._apply_hero_preset('custom', 15))

        btn_preset_never = chip_button('All Never', parent=self._card_heroes)
        btn_preset_never.setToolTip('Never trigger any hero abilities (leaves for auto / player)')
        btn_preset_never.clicked.connect(lambda: self._apply_hero_preset('never'))

        row_h_title.addWidget(btn_preset_rand)
        row_h_title.addWidget(btn_preset_15s)
        row_h_title.addWidget(btn_preset_never)
        heroes_layout.addLayout(row_h_title)

        lbl_h_hint = QLabel('Configure when each hero triggers their ability after deployment (Random, Custom Delay, or Never):', parent=self._card_heroes)
        lbl_h_hint.setStyleSheet(f"font-size: 11px; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        heroes_layout.addWidget(lbl_h_hint)

        abilities_data = self._data.get('hero_abilities', {})
        self._hero_rows: Dict[str, HeroAbilityRowWidget] = {}
        for key, name, icon in HERO_DEFINITIONS:
            h_cfg = abilities_data.get(key, {'mode': 'random', 'seconds': 10})
            row = HeroAbilityRowWidget(key, name, icon, h_cfg, parent=self._card_heroes)
            self._hero_rows[key] = row
            heroes_layout.addWidget(row)

        self._card_heroes.setVisible(self._toggle_heroes.isChecked())
        self._toggle_heroes.toggled.connect(self._card_heroes.setVisible)
        content_layout.addWidget(self._card_heroes)

        # Custom Deployment Designer Card
        self._card_custom_deploy = Card()
        cd_layout = self._card_custom_deploy.card_layout
        cd_layout.setSpacing(10)

        row_cd_title = QHBoxLayout()
        lbl_cd_title = SectionTitle('CUSTOM DEPLOYMENT PATHS (USER-DRAWN)', parent=self._card_custom_deploy)
        row_cd_title.addWidget(lbl_cd_title)
        row_cd_title.addStretch()

        self._btn_open_designer = primary_button('Open Custom Deployment Designer', parent=self._card_custom_deploy)
        self._btn_open_designer.setFixedHeight(34)
        self._btn_open_designer.setToolTip('Draw custom lines & points on live zoomed-out game view, configure delays and randomness')
        self._btn_open_designer.clicked.connect(self._open_custom_deployment_designer)
        row_cd_title.addWidget(self._btn_open_designer)
        cd_layout.addLayout(row_cd_title)

        lbl_cd_desc = QLabel(
            "Draw lines or tap spots directly on the base. Supports up to 7 distinct deployment sets per strategy, "
            "with randomized or custom delays, and point separation constraints. "
            "During attack, the bot randomly chooses 1 saved set for troops using the 'Custom Deployment' style.",
            parent=self._card_custom_deploy
        )
        lbl_cd_desc.setWordWrap(True)
        lbl_cd_desc.setStyleSheet(f"font-size: 11px; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        cd_layout.addWidget(lbl_cd_desc)

        # Summary chip area for configured sets
        self._deploy_summary_container = QHBoxLayout()
        self._deploy_summary_container.setSpacing(8)
        cd_layout.addLayout(self._deploy_summary_container)
        self._update_custom_deploy_summary()

        content_layout.addWidget(self._card_custom_deploy)

        # Troop List Section
        lbl_troops_sec = SectionTitle('TROOP DEPLOYMENT SEQUENCE (EXECUTED TOP TO BOTTOM)', parent=self)
        content_layout.addWidget(lbl_troops_sec)

        self._troops_container = QWidget()
        self._troops_layout = QVBoxLayout(self._troops_container)
        self._troops_layout.setContentsMargins(0, 0, 0, 0)
        self._troops_layout.setSpacing(8)

        self._troop_rows: List[TroopRowWidget] = []
        for t_conf in self._data.get('troops', []):
            self._add_troop_row(t_conf)

        content_layout.addWidget(self._troops_container)

        # Add Troop Button Row
        btn_add_troop = neutral_button('+ Add Another Troop to Strategy', parent=self)
        btn_add_troop.setMinimumHeight(34)
        btn_add_troop.clicked.connect(self._on_add_troop)
        content_layout.addWidget(btn_add_troop)

        # Custom Spells Card (linked to UnitTracker or custom path / core)
        self._card_spells = Card()
        spells_card_layout = self._card_spells.card_layout
        spells_card_layout.setSpacing(8)

        lbl_spells_sec = SectionTitle('SPELLS (TIMED CORE / LEAD INWARD / FLANK / CUSTOM)', parent=self._card_spells)
        spells_card_layout.addWidget(lbl_spells_sec)

        lbl_spells_hint = QLabel(
            'Crop spell icons from the deploy bar, choose deployment style (Lead Troops Inward to cast parallel in front of advancing troops, Base Core Spread, Inner Flank Line, Bullseye Center, etc.), and tune Start / Between delays. '
            'Leave empty to use built-in fallback spells while Deploy Spells is ON.',
            parent=self._card_spells,
        )
        lbl_spells_hint.setWordWrap(True)
        lbl_spells_hint.setStyleSheet(f"font-size: 11px; color: {TOKENS.get('text_muted', '#8FA0B8')};")
        spells_card_layout.addWidget(lbl_spells_hint)

        self._spells_empty_lbl = QLabel(
            'No custom spells added — click "+ Add Spell to Strategy" or leave empty for automatic fallback.',
            parent=self._card_spells,
        )
        self._spells_empty_lbl.setStyleSheet(f"font-size: 11px; color: {TOKENS.get('text_dim', '#556987')}; font-style: italic;")
        spells_card_layout.addWidget(self._spells_empty_lbl)

        self._spells_container = QWidget(parent=self._card_spells)
        self._spells_layout = QVBoxLayout(self._spells_container)
        self._spells_layout.setContentsMargins(0, 0, 0, 0)
        self._spells_layout.setSpacing(8)
        spells_card_layout.addWidget(self._spells_container)

        self._spell_rows: List[SpellRowWidget] = []
        for s_conf in self._data.get('spells', []):
            self._add_spell_row(s_conf)
        self._sync_spells_empty_state()

        btn_add_spell = neutral_button('+ Add Spell to Strategy', parent=self._card_spells)
        btn_add_spell.setMinimumHeight(34)
        btn_add_spell.clicked.connect(self._on_add_spell)
        spells_card_layout.addWidget(btn_add_spell)

        self._card_spells.setVisible(self._toggle_spells.isChecked())
        self._toggle_spells.toggled.connect(self._card_spells.setVisible)
        content_layout.addWidget(self._card_spells)

        content_layout.addStretch()
        main_scroll.setWidget(content_widget)
        dialog_layout.addWidget(main_scroll, stretch=1)

        # Bottom Action Buttons
        bot_row = QHBoxLayout()
        bot_row.setSpacing(SPACING['sm'])

        btn_cancel = neutral_button('Cancel', parent=self)
        btn_cancel.clicked.connect(self.reject)
        bot_row.addWidget(btn_cancel)

        btn_import_code = neutral_button('Import Code...', parent=self)
        btn_import_code.setToolTip('Paste a RAIDR1 strategy share code into this editor')
        btn_import_code.clicked.connect(self._on_import_code)
        bot_row.addWidget(btn_import_code)

        btn_share_code = neutral_button('Share Code...', parent=self)
        btn_share_code.setToolTip('Generate a portable RAIDR1 code for this strategy (including crops & paths)')
        btn_share_code.clicked.connect(self._on_share_code)
        bot_row.addWidget(btn_share_code)

        bot_row.addStretch()

        btn_save = primary_button('Save Strategy', parent=self)
        btn_save.setMinimumHeight(38)
        btn_save.setMinimumWidth(140)
        btn_save.clicked.connect(self._on_save)
        bot_row.addWidget(btn_save)

        dialog_layout.addLayout(bot_row)

    def _apply_hero_preset(self, mode: str, seconds: int = 15):
        for row in self._hero_rows.values():
            row.set_mode(mode, seconds)

    def _add_troop_row(self, troop_data: Dict[str, Any]):
        row = TroopRowWidget(troop_data, on_delete=self._remove_troop_row, parent=self._troops_container)
        self._troop_rows.append(row)
        self._troops_layout.addWidget(row)

    def _remove_troop_row(self, row: TroopRowWidget):
        if len(self._troop_rows) <= 1:
            QMessageBox.warning(self, 'Required Troop', 'Strategy must have at least one troop!')
            return
        if row in self._troop_rows:
            self._troop_rows.remove(row)
            self._troops_layout.removeWidget(row)
            row.deleteLater()

    def _on_add_troop(self):
        new_troop = {
            'name': f'Troop {len(self._troop_rows) + 1}',
            'template': '',
            'is_custom_image': True,
            'deploy_style': 'diamond_perimeter',
            'count': 10,
            'delay': 0.15,
        }
        self._add_troop_row(new_troop)

    def _sync_spells_empty_state(self):
        has_spells = bool(self._spell_rows)
        self._spells_empty_lbl.setVisible(not has_spells)
        self._spells_container.setVisible(has_spells)

    def _add_spell_row(self, spell_data: Dict[str, Any]):
        row = SpellRowWidget(spell_data, on_delete=self._remove_spell_row, parent=self._spells_container)
        self._spell_rows.append(row)
        self._spells_layout.addWidget(row)
        self._sync_spells_empty_state()

    def _remove_spell_row(self, row: SpellRowWidget):
        if row in self._spell_rows:
            self._spell_rows.remove(row)
            self._spells_layout.removeWidget(row)
            row.deleteLater()
            self._sync_spells_empty_state()

    def _on_add_spell(self):
        new_spell = {
            'name': f'Spell {len(self._spell_rows) + 1}',
            'template': '',
            'is_custom_image': True,
            'deploy_style': 'lead_inward',
            'count': 0,
            'initial_delay': 2.0,
            'delay': 1.2,
        }
        self._add_spell_row(new_spell)

    def _clear_spell_rows(self):
        while self._spell_rows:
            row = self._spell_rows.pop()
            self._spells_layout.removeWidget(row)
            row.deleteLater()
        self._sync_spells_empty_state()

    def _update_custom_deploy_summary(self):
        while self._deploy_summary_container.count():
            item = self._deploy_summary_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self._custom_deployments:
            lbl_empty = QLabel("No custom deployment sets configured yet. Click 'Open Custom Deployment Designer' to draw paths.")
            lbl_empty.setStyleSheet(f"font-size: 11px; color: {TOKENS.get('text_dim', '#556987')}; font-style: italic;")
            self._deploy_summary_container.addWidget(lbl_empty)
            self._deploy_summary_container.addStretch()
            return

        for idx, s in enumerate(self._custom_deployments):
            pts_cnt = len(s.get('points', []))
            lines_cnt = len(s.get('lines', []))
            timing = "Rand" if s.get('delay_mode') == 'random' else f"{s.get('custom_delay', 0.15)}s"
            order = "Shuffled" if s.get('order_mode') == 'randomized' else "Sequential"
            badge_text = f"Set {idx + 1}: {pts_cnt} pts ({timing}, {order})"
            btn_badge = chip_button(badge_text, parent=self._card_custom_deploy)
            btn_badge.setToolTip(f"{s.get('name', f'Set {idx+1}')}: {lines_cnt} lines, {pts_cnt} points")
            btn_badge.clicked.connect(self._open_custom_deployment_designer)
            self._deploy_summary_container.addWidget(btn_badge)
        self._deploy_summary_container.addStretch()

    def _open_custom_deployment_designer(self):
        strategy_name = self._name_field.text().strip() or "Custom Strategy"
        dialog = CustomDeploymentDialog(
            custom_deployments=self._custom_deployments,
            strategy_name=strategy_name,
            parent=self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._custom_deployments = dialog.get_custom_deployments()
            self._update_custom_deploy_summary()

    def _clear_troop_rows(self):
        while self._troop_rows:
            row = self._troop_rows.pop()
            self._troops_layout.removeWidget(row)
            row.deleteLater()

    def _collect_form_data(self) -> Optional[Dict[str, Any]]:
        name = self._name_field.text().strip()
        if not name:
            QMessageBox.warning(self, 'Invalid Name', 'Please provide a name for this strategy.')
            return None

        payload = dict(self._data)
        payload['name'] = name
        payload['deploy_heroes'] = self._toggle_heroes.isChecked()
        payload['deploy_spells'] = self._toggle_spells.isChecked()
        payload['hero_abilities'] = {
            key: row.get_data()
            for key, row in self._hero_rows.items()
        }
        payload['custom_deployments'] = list(self._custom_deployments)
        payload['troops'] = [row.get_data() for row in self._troop_rows]
        payload['spells'] = [row.get_data() for row in self._spell_rows]
        return payload

    def _apply_imported_strategy(self, imported: Dict[str, Any]):
        self._name_field.setText(imported.get('name', 'Imported Strategy'))
        self._toggle_heroes.setChecked(bool(imported.get('deploy_heroes', True)))
        self._toggle_spells.setChecked(bool(imported.get('deploy_spells', True)))
        abilities = imported.get('hero_abilities', {})
        for key, row in self._hero_rows.items():
            cfg = abilities.get(key, {'mode': 'random', 'seconds': 10})
            row.set_mode(cfg.get('mode', 'random'), int(cfg.get('seconds', 10)))
        self._custom_deployments = list(imported.get('custom_deployments', []))
        self._update_custom_deploy_summary()
        self._clear_troop_rows()
        for t_conf in imported.get('troops', []):
            self._add_troop_row(t_conf)
        if not self._troop_rows:
            self._on_add_troop()
        self._clear_spell_rows()
        for s_conf in (imported.get('spells') or []):
            self._add_spell_row(s_conf)

    def _on_import_code(self):
        dlg = ImportStrategyDialog(save_to_store=False, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            imported = dlg.get_imported_strategy()
            if imported:
                self._apply_imported_strategy(imported)

    def _on_share_code(self):
        collected = self._collect_form_data()
        if collected is None:
            return
        dlg = ShareStrategyDialog(collected, parent=self)
        dlg.exec()

    def _on_save(self):
        collected = self._collect_form_data()
        if collected is None:
            return
        self._data = collected
        self.accept()

    def get_strategy(self) -> Dict[str, Any]:
        return self._data
