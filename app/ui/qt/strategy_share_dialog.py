"""Dialogs for exporting/sharing RAIDR1 strategy codes, importing codes, and adding presets."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui.qt.theme import SPACING, TOKENS
from app.ui.qt.widgets import (
    Card,
    SectionTitle,
    chip_button,
    neutral_button,
    primary_button,
)
from app.utils.common import get_resource_path
from app.utils.custom_strategy_store import (
    COMMUNITY_PRESET_STRATEGIES,
    SPELL_DEPLOY_PRESETS,
    STRATEGY_DEPLOY_PRESETS,
    STRATEGY_SHARE_PREFIX,
    add_preset_strategy,
    decode_strategy_code,
    encode_strategy_code,
    import_strategy_from_code,
)


_STYLE_LABELS = {val: label for label, val in (*STRATEGY_DEPLOY_PRESETS, *SPELL_DEPLOY_PRESETS)}


def _resolve_troop_pixmap(troop: Dict[str, Any], size_px: int = 36) -> Optional[QPixmap]:
    img = QImage()
    preview_b64 = troop.get('_preview_icon_b64')
    if preview_b64:
        try:
            raw = base64.b64decode(preview_b64)
            img.loadFromData(raw, 'PNG')
        except Exception:
            img = QImage()
    elif troop.get('is_custom_image') and troop.get('template'):
        p = Path(troop['template'])
        if p.is_file():
            img = QImage(str(p))
    elif troop.get('template'):
        name = str(troop['template'])
        if not name.lower().endswith('.png'):
            name = f'{name}.png'
        for aspect in ('16_9', '16_10'):
            cand = get_resource_path(f'templates/{aspect}/{name}')
            if cand.is_file():
                img = QImage(str(cand))
                break

    if img.isNull():
        ph = get_resource_path('assets/sword_placeholder.png')
        if ph.is_file():
            img = QImage(str(ph))
    if img.isNull():
        return None
    return QPixmap.fromImage(img).scaled(
        size_px,
        size_px,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def _format_strategy_summary_text(strat: Dict[str, Any]) -> str:
    troops = strat.get('troops', [])
    spells = strat.get('spells', []) or []
    parts = []
    for t in troops[:6]:
        cnt = int(t.get('count', 0))
        cnt_lbl = f'x{cnt}' if cnt > 0 else 'All'
        style = _STYLE_LABELS.get(t.get('deploy_style', ''), t.get('deploy_style', '4-Edge'))
        parts.append(f"{t.get('name', 'Troop')} ({cnt_lbl} • {style})")
    if len(troops) > 6:
        parts.append(f'+{len(troops) - 6} more')
    for s in spells[:4]:
        cnt = int(s.get('count', 0))
        cnt_lbl = f'x{cnt}' if cnt > 0 else 'Auto'
        style = _STYLE_LABELS.get(s.get('deploy_style', ''), s.get('deploy_style', 'Trackers'))
        parts.append(f"{s.get('name', 'Spell')} ({cnt_lbl} • {style})")
    if len(spells) > 4:
        parts.append(f'+{len(spells) - 4} spells')
    custom_sets = len(strat.get('custom_deployments', []) or [])
    spells_lbl = f"On ({len(spells)} custom)" if (strat.get('deploy_spells', True) and spells) else ('On' if strat.get('deploy_spells', True) else 'Off')
    extras = [
        f"Heroes: {'On' if strat.get('deploy_heroes', True) else 'Off'}",
        f"Spells: {spells_lbl}",
    ]
    if custom_sets:
        extras.append(f'Custom Paths: {custom_sets} set(s)')
    return ' | '.join(extras) + '\n' + ' → '.join(parts)


def _append_unit_icons(
    row_layout: QHBoxLayout,
    strat: Dict[str, Any],
    box_px: int,
    icon_px: int,
) -> None:
    """Populate a horizontal preview strip with troop and spell thumbnails."""
    units = [('T', t) for t in (strat.get('troops', []) or [])[:8]]
    units.extend(('S', s) for s in (strat.get('spells', []) or [])[:4])
    for fallback_ch, item in units:
        lbl = QLabel()
        lbl.setFixedSize(box_px, box_px)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(f"background: {TOKENS['sidebar']}; border: 1px solid {TOKENS['border']}; border-radius: 6px;")
        pix = _resolve_troop_pixmap(item, icon_px)
        if pix is not None:
            lbl.setPixmap(pix)
        else:
            lbl.setText(fallback_ch)
        lbl.setToolTip(str(item.get('name', 'Unit')))
        row_layout.addWidget(lbl)
    row_layout.addStretch()


class ShareStrategyDialog(QDialog):
    """Display and copy/save a portable RAIDR1 strategy share code."""

    def __init__(self, strategy_data: Dict[str, Any], parent=None):
        super().__init__(parent)
        self._strategy = dict(strategy_data)
        self._code = encode_strategy_code(self._strategy)
        self.setWindowTitle('Share Strategy Code — RaidR')
        self.resize(620, 440)
        self.setMinimumSize(500, 360)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {TOKENS.get('bg_c1', '#11151C')};
                color: {TOKENS.get('text', '#F1F5F9')};
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING['lg'], SPACING['lg'], SPACING['lg'], SPACING['lg'])
        layout.setSpacing(SPACING['md'])

        card = Card(parent=self)
        card.card_layout.addWidget(SectionTitle('Shareable Strategy Code', parent=card))

        title_lbl = QLabel(f"<b>{self._strategy.get('name', 'Strategy')}</b>")
        title_lbl.setStyleSheet(f"font-size: 15px; color: {TOKENS['text']};")
        card.card_layout.addWidget(title_lbl)

        summary_lbl = QLabel(_format_strategy_summary_text(self._strategy))
        summary_lbl.setWordWrap(True)
        summary_lbl.setStyleSheet(f"font-size: 11px; color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(summary_lbl)

        troop_strip = QHBoxLayout()
        troop_strip.setSpacing(8)
        _append_unit_icons(troop_strip, self._strategy, 36, 30)
        card.card_layout.addLayout(troop_strip)

        self._code_box = QPlainTextEdit(self._code)
        self._code_box.setReadOnly(True)
        self._code_box.setMinimumHeight(130)
        self._code_box.setStyleSheet(f"""
            QPlainTextEdit {{
                background: {TOKENS.get('sidebar', '#0B0F17')};
                color: {TOKENS['primary']};
                border: 1px solid {TOKENS['border_hi']};
                border-radius: 8px;
                padding: 10px;
                font-family: Consolas, 'JetBrains Mono', monospace;
                font-size: 11px;
            }}
        """)
        card.card_layout.addWidget(self._code_box)

        meta_lbl = QLabel(
            f"Portable code length: {len(self._code):,} chars (includes troop order, hero timings, drawn paths, and custom icon crops)."
        )
        meta_lbl.setWordWrap(True)
        meta_lbl.setStyleSheet(f"font-size: 11px; color: {TOKENS['text_muted']};")
        card.card_layout.addWidget(meta_lbl)

        layout.addWidget(card, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(SPACING['sm'])

        btn_save_file = neutral_button('Save .raidr File...', parent=self)
        btn_save_file.clicked.connect(self._save_to_file)
        btn_row.addWidget(btn_save_file)

        btn_row.addStretch()

        self._btn_copy = primary_button('Copy Share Code', parent=self)
        self._btn_copy.setMinimumHeight(36)
        self._btn_copy.clicked.connect(self._copy_code)
        btn_row.addWidget(self._btn_copy)

        btn_close = neutral_button('Close', parent=self)
        btn_close.setMinimumHeight(36)
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)

        layout.addLayout(btn_row)

    def _copy_code(self):
        QApplication.clipboard().setText(self._code)
        self._btn_copy.setText('Copied')
        QTimer.singleShot(1800, lambda: self._btn_copy.setText('Copy Share Code'))

    def _save_to_file(self):
        safe_stem = ''.join(ch if ch.isalnum() or ch in (' ', '-', '_') else '_' for ch in self._strategy.get('name', 'strategy')).strip() or 'strategy'
        path, _ = QFileDialog.getSaveFileName(
            self,
            'Export RaidR Strategy File',
            f'{safe_stem}.raidr',
            'RaidR Strategy Files (*.raidr *.txt);;All Files (*)',
        )
        if path:
            Path(path).write_text(self._code, encoding='utf-8')


class ImportStrategyDialog(QDialog):
    """Import a RAIDR1 strategy code, load a .raidr file, or pick a built-in community preset."""

    def __init__(self, *, save_to_store: bool = True, parent=None):
        super().__init__(parent)
        self._save_to_store = save_to_store
        self._imported_strategy: Optional[Dict[str, Any]] = None
        self._preview_valid = False
        self.setWindowTitle('Import Strategy or Pick Preset — RaidR')
        self.resize(680, 520)
        self.setMinimumSize(560, 440)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {TOKENS.get('bg_c1', '#11151C')};
                color: {TOKENS.get('text', '#F1F5F9')};
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING['lg'], SPACING['lg'], SPACING['lg'], SPACING['lg'])
        layout.setSpacing(SPACING['md'])

        self._tabs = QTabWidget(self)
        self._tabs.addTab(self._build_code_tab(), 'Paste Share Code')
        if save_to_store:
            self._tabs.addTab(self._build_presets_tab(), 'Community Presets')
        layout.addWidget(self._tabs, stretch=1)

        footer = QHBoxLayout()
        btn_cancel = neutral_button('Cancel', parent=self)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)
        footer.addStretch()

        self._btn_import = primary_button('Import Strategy', parent=self)
        self._btn_import.setMinimumHeight(36)
        self._btn_import.setEnabled(False)
        self._btn_import.clicked.connect(self._on_import_clicked)
        footer.addWidget(self._btn_import)
        layout.addLayout(footer)

        self._tabs.currentChanged.connect(lambda idx: self._btn_import.setVisible(idx == 0))
        self._prefill_from_clipboard()

    def _build_code_tab(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(6, 10, 6, 6)
        v.setSpacing(SPACING['sm'])

        top_row = QHBoxLayout()
        lbl = QLabel('Paste a <b>RAIDR1:</b> share code (from Discord or a friend), or load a <code>.raidr</code> file:')
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 12px;")
        top_row.addWidget(lbl, stretch=1)

        btn_load_file = chip_button('Load File...', parent=page)
        btn_load_file.clicked.connect(self._load_from_file)
        top_row.addWidget(btn_load_file)
        v.addLayout(top_row)

        self._paste_box = QPlainTextEdit()
        self._paste_box.setPlaceholderText(f'{STRATEGY_SHARE_PREFIX}eJx...  (paste share code here)')
        self._paste_box.setMinimumHeight(110)
        self._paste_box.setStyleSheet(f"""
            QPlainTextEdit {{
                background: {TOKENS.get('sidebar', '#0B0F17')};
                color: {TOKENS['text']};
                border: 1px solid {TOKENS['border_hi']};
                border-radius: 8px;
                padding: 8px;
                font-family: Consolas, 'JetBrains Mono', monospace;
                font-size: 11px;
            }}
        """)
        self._paste_box.textChanged.connect(self._on_code_changed)
        v.addWidget(self._paste_box)

        name_row = QHBoxLayout()
        lbl_rename = QLabel('Name Override (optional):')
        lbl_rename.setStyleSheet(f"font-size: 12px; color: {TOKENS['text_muted']};")
        self._name_override = QLineEdit()
        self._name_override.setPlaceholderText('Leave blank to keep original strategy name')
        self._name_override.setFixedHeight(32)
        name_row.addWidget(lbl_rename)
        name_row.addWidget(self._name_override, stretch=1)
        v.addLayout(name_row)

        self._preview_card = Card(parent=page)
        self._preview_card.card_layout.addWidget(SectionTitle('Decoded Preview', parent=self._preview_card))
        self._preview_title = QLabel('Waiting for share code...')
        self._preview_title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {TOKENS['text_muted']};")
        self._preview_card.card_layout.addWidget(self._preview_title)

        self._preview_details = QLabel('')
        self._preview_details.setWordWrap(True)
        self._preview_details.setStyleSheet(f"font-size: 11px; color: {TOKENS['text_muted']};")
        self._preview_card.card_layout.addWidget(self._preview_details)

        self._preview_icons_row = QHBoxLayout()
        self._preview_icons_row.setSpacing(6)
        self._preview_card.card_layout.addLayout(self._preview_icons_row)
        v.addWidget(self._preview_card)
        v.addStretch()
        return page

    def _build_presets_tab(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(6, 10, 6, 6)
        outer.setSpacing(SPACING['sm'])

        hint = QLabel('Ready-to-farm multi-stage presets using built-in troops & heroes. Adding creates an editable copy in your Strategy dropdown:')
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {TOKENS['text_muted']}; font-size: 12px;")
        outer.addWidget(hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host = QWidget()
        list_layout = QVBoxLayout(host)
        list_layout.setSpacing(10)

        for preset in COMMUNITY_PRESET_STRATEGIES:
            card = Card(parent=host)
            top = QHBoxLayout()
            info_col = QVBoxLayout()
            info_col.setSpacing(4)

            lbl_name = QLabel(f"<b>{preset['name']}</b>")
            lbl_name.setStyleSheet(f"font-size: 14px; color: {TOKENS['text']};")
            lbl_desc = QLabel(preset.get('description', ''))
            lbl_desc.setWordWrap(True)
            lbl_desc.setStyleSheet(f"font-size: 11px; color: {TOKENS['text_muted']};")
            lbl_summary = QLabel(_format_strategy_summary_text(preset))
            lbl_summary.setWordWrap(True)
            lbl_summary.setStyleSheet(f"font-size: 11px; color: {TOKENS['primary']};")

            info_col.addWidget(lbl_name)
            info_col.addWidget(lbl_desc)
            info_col.addWidget(lbl_summary)
            top.addLayout(info_col, stretch=1)

            btn_add = primary_button('Add Preset', parent=card)
            btn_add.setMinimumHeight(34)
            btn_add.clicked.connect(lambda _chk=False, p=preset: self._add_preset_clicked(p))
            top.addWidget(btn_add, alignment=Qt.AlignmentFlag.AlignVCenter)

            card.card_layout.addLayout(top)
            list_layout.addWidget(card)

        list_layout.addStretch()
        scroll.setWidget(host)
        outer.addWidget(scroll, stretch=1)
        return page

    def _prefill_from_clipboard(self):
        clip = (QApplication.clipboard().text() or '').strip()
        if clip.startswith(STRATEGY_SHARE_PREFIX):
            self._paste_box.setPlainText(clip)

    def _clear_preview_icons(self):
        while self._preview_icons_row.count() > 0:
            item = self._preview_icons_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _on_code_changed(self):
        self._clear_preview_icons()
        raw = self._paste_box.toPlainText().strip()
        if not raw:
            self._preview_valid = False
            self._btn_import.setEnabled(False)
            self._preview_title.setText('Waiting for share code...')
            self._preview_title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {TOKENS['text_muted']};")
            self._preview_details.setText('')
            return

        try:
            decoded, warnings = decode_strategy_code(raw, materialize_icons=False)
        except ValueError as exc:
            self._preview_valid = False
            self._btn_import.setEnabled(False)
            self._preview_title.setText('Invalid strategy code')
            self._preview_title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {TOKENS['danger']};")
            self._preview_details.setText(str(exc))
            return

        self._preview_valid = True
        self._btn_import.setEnabled(True)
        self._preview_title.setText(f"Ready to import: {decoded['name']}")
        self._preview_title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {TOKENS['primary']};")

        summary = _format_strategy_summary_text(decoded)
        if warnings:
            summary += '\nNote: ' + ' '.join(warnings)
        self._preview_details.setText(summary)

        _append_unit_icons(self._preview_icons_row, decoded, 34, 28)

    def _load_from_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            'Load RaidR Strategy File',
            '',
            'RaidR Strategy Files (*.raidr *.json *.txt);;All Files (*)',
        )
        if path:
            content = Path(path).read_text(encoding='utf-8', errors='replace')
            self._paste_box.setPlainText(content)

    def _on_import_clicked(self):
        raw = self._paste_box.toPlainText().strip()
        override = self._name_override.text().strip() or None
        try:
            if self._save_to_store:
                strat, warnings = import_strategy_from_code(raw, name_override=override)
            else:
                strat, warnings = decode_strategy_code(raw, materialize_icons=True)
                if override:
                    strat['name'] = override[:64]
            self._imported_strategy = strat
            if warnings:
                QMessageBox.information(self, 'Imported with Notes', '\n'.join(warnings))
            self.accept()
        except ValueError as exc:
            QMessageBox.warning(self, 'Import Failed', str(exc))

    def _add_preset_clicked(self, preset: Dict[str, Any]):
        self._imported_strategy = add_preset_strategy(preset)
        self.accept()

    def get_imported_strategy(self) -> Optional[Dict[str, Any]]:
        return self._imported_strategy
