'''Logs page — Simple and real-time detailed bot logs.'''
from __future__ import annotations

import os
import subprocess
import sys
from typing import Optional

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from app.ui.qt.theme import SPACING, TOKENS
from app.ui.qt.widgets import PageTitle, neutral_button
from app.utils.action_logger import ActionLogger
from app.utils.common import get_autoloot_log_path


class LogsPage(QWidget):
    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self._controller = controller
        settings = QSettings('RaidR', 'UI')
        self._detailed_mode = bool(settings.value('logs/detailed', False, type=bool))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING['lg'], SPACING['lg'], SPACING['lg'], SPACING['lg'])
        layout.setSpacing(SPACING['md'])
        layout.addWidget(PageTitle('Logs'))

        btn_row = QHBoxLayout()
        open_btn = neutral_button('Open in Explorer')
        open_btn.clicked.connect(self._open_in_explorer)
        btn_row.addWidget(open_btn)

        clear_btn = neutral_button('Clear view')
        clear_btn.clicked.connect(self._clear_view)
        btn_row.addWidget(clear_btn)

        btn_row.addStretch()

        self._detailed_cb = QCheckBox('Detailed logs')
        self._detailed_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        self._detailed_cb.setChecked(self._detailed_mode)
        self._detailed_cb.toggled.connect(self._on_detailed_toggled)
        self._detailed_cb.setStyleSheet(f"""
            QCheckBox {{
                color: {TOKENS['text']};
                font-size: 13px;
                font-weight: 600;
                spacing: 8px;
            }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border-radius: 4px;
                border: 1px solid {TOKENS['border_hi']};
                background: {TOKENS['surface']};
            }}
            QCheckBox::indicator:hover {{
                border-color: {TOKENS['primary']};
            }}
            QCheckBox::indicator:checked {{
                background: {TOKENS['primary']};
                border-color: {TOKENS['primary']};
            }}
        """)
        btn_row.addWidget(self._detailed_cb)
        layout.addLayout(btn_row)

        self._log_view = QPlainTextEdit()
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(6000)
        mono = QFont('Consolas', 10)
        self._log_view.setFont(mono)
        self._log_view.setStyleSheet(f"""
            QPlainTextEdit {{
                background-color: {TOKENS['surface']};
                color: {TOKENS['text']};
                border: 1px solid {TOKENS['border']};
                border-radius: 8px;
                padding: 10px;
                line-height: 1.4;
            }}
        """)
        layout.addWidget(self._log_view, stretch=1)

        # Wire real-time log signal from controller if provided
        if self._controller is not None and hasattr(self._controller, 'logEmitted'):
            self._controller.logEmitted.connect(self.add_log_entry)

        self._refresh_view()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_view()

    def _on_detailed_toggled(self, checked: bool):
        self._detailed_mode = bool(checked)
        settings = QSettings('RaidR', 'UI')
        settings.setValue('logs/detailed', self._detailed_mode)
        self._refresh_view()

    def _refresh_view(self):
        lines = ActionLogger.get().get_history(detailed=self._detailed_mode)
        if lines:
            text = '\n'.join(lines) + '\n'
        else:
            if not self._detailed_mode:
                text = '[Ready] Clean milestone logs will appear here.\n'
            else:
                text = '[Ready] Detailed real-time micro-action logs will appear here.\n'
        self._log_view.setPlainText(text)
        self._scroll_to_bottom()

    def add_log_entry(self, line: str, is_detailed: bool = False):
        """Append entry in real time (<1ms) if it matches the current view mode."""
        if not self._detailed_mode and is_detailed:
            return
        # If currently showing placeholder, clear it first
        current_text = self._log_view.toPlainText()
        if current_text.startswith('[Ready]'):
            self._log_view.clear()
        self._log_view.appendPlainText(line)
        self._scroll_to_bottom()

    def _scroll_to_bottom(self):
        sb = self._log_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _clear_view(self):
        ActionLogger.get().clear()
        self._log_view.clear()

    def _open_in_explorer(self):
        path = get_autoloot_log_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.is_file():
                path.touch()
            if sys.platform == 'win32':
                os.startfile(path.parent)
                return
            if sys.platform == 'darwin':
                subprocess.run(['open', str(path.parent)], check=False)
                return
            subprocess.run(['xdg-open', str(path.parent)], check=False)
        except OSError:
            pass
