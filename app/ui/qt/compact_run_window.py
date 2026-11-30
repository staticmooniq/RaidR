"""Compact mini HUD window shown while running when 'Minimize on running' is enabled."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSettings, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.ui.qt.theme import SPACING, TOKENS
from app.ui.qt.widgets import danger_button, format_loot_triplet


class CompactRunWindow(QWidget):
    """Tiny always-on-top frosted card displaying only Found Loot, Collected Loot, and Stop bot."""

    closeRequested = Signal()

    def __init__(self, controller, *, settings: QSettings | None = None, parent=None):
        super().__init__(parent)
        self._controller = controller
        self._settings = settings or QSettings('RaidR', 'UI')
        self._drag_offset: QPoint | None = None
        self._restoring_programmatically = False
        self._found_totals = (0, 0, 0)
        self._collected_totals = (0, 0, 0)

        self.setWindowTitle('RaidR — Mini')
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Window
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(252)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        found_row = QHBoxLayout()
        found_row.setContentsMargins(0, 0, 0, 0)
        found_row.setSpacing(SPACING['sm'])
        self._found_title = QLabel('FOUND LOOT', self)
        self._found_val = QLabel('0 / 0 / 0', self)
        self._found_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        found_row.addWidget(self._found_title)
        found_row.addWidget(self._found_val, stretch=1)
        root.addLayout(found_row)

        collected_row = QHBoxLayout()
        collected_row.setContentsMargins(0, 0, 0, 0)
        collected_row.setSpacing(SPACING['sm'])
        self._collected_title = QLabel('COLLECTED LOOT', self)
        self._collected_val = QLabel('0 / 0 / 0', self)
        self._collected_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        collected_row.addWidget(self._collected_title)
        collected_row.addWidget(self._collected_val, stretch=1)
        root.addLayout(collected_row)

        self._btn_stop = danger_button('Stop bot', parent=self)
        self._btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_stop.setFixedHeight(32)
        self._btn_stop.clicked.connect(self._on_stop_clicked)
        root.addWidget(self._btn_stop)

        self.refresh_theme()
        self.adjustSize()
        self._restore_position()

    def refresh_theme(self) -> None:
        title_css = (
            f"color: {TOKENS['text_muted']}; font-size: 10px; font-weight: 700; "
            "letter-spacing: 0.8px; background: transparent;"
        )
        val_css = (
            f"color: {TOKENS['text']}; font-size: 12px; font-weight: 700; "
            "font-family: Consolas, 'Cascadia Mono', monospace; background: transparent;"
        )
        self._found_title.setStyleSheet(title_css)
        self._collected_title.setStyleSheet(title_css)
        self._found_val.setStyleSheet(val_css)
        self._collected_val.setStyleSheet(
            f"color: {TOKENS['primary']}; font-size: 12px; font-weight: 700; "
            "font-family: Consolas, 'Cascadia Mono', monospace; background: transparent;"
        )
        self.update()

    def reset_session(self) -> None:
        self._found_totals = (0, 0, 0)
        self._collected_totals = (0, 0, 0)
        self._found_val.setText('0 / 0 / 0')
        self._collected_val.setText('0 / 0 / 0')
        self._btn_stop.setEnabled(True)
        self._btn_stop.setText('Stop bot')

    def set_found_loot(self, gold: int, elixir: int, dark: int) -> None:
        self._found_totals = (int(gold), int(elixir), int(dark))
        self._found_val.setText(format_loot_triplet(*self._found_totals))

    def set_collected_loot(self, gold: int, elixir: int, dark: int, _elapsed: float = 0.0) -> None:
        self._collected_totals = (int(gold), int(elixir), int(dark))
        self._collected_val.setText(format_loot_triplet(*self._collected_totals))

    def _on_stop_clicked(self) -> None:
        self._btn_stop.setEnabled(False)
        self._btn_stop.setText('Stopping...')
        self._controller.stop()

    def hide_cleanly(self) -> None:
        self._restoring_programmatically = True
        try:
            self._save_position()
            self.hide()
        finally:
            self._restoring_programmatically = False

    def _restore_position(self) -> None:
        saved = self._settings.value('compact/pos')
        if isinstance(saved, QPoint):
            for scr in QGuiApplication.screens():
                if scr.availableGeometry().contains(saved):
                    self.move(saved)
                    return
        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            avail = primary.availableGeometry()
            self.move(avail.x() + 24, avail.y() + 24)

    def _save_position(self) -> None:
        self._settings.setValue('compact/pos', self.pos())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self._save_position()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:
        self._save_position()
        if not self._restoring_programmatically:
            if self._controller.is_running():
                self._controller.stop()
            self.closeRequested.emit()
        super().closeEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)

        grad = QLinearGradient(0, 0, self.width(), self.height())
        grad.setColorAt(0.0, QColor(TOKENS.get('bg_c1', '#11151C')))
        grad.setColorAt(0.6, QColor(TOKENS.get('bg_c2', '#151A24')))
        grad.setColorAt(1.0, QColor(TOKENS.get('bg_c3', '#121620')))
        p.fillPath(path, QBrush(grad))

        border_col = QColor(TOKENS.get('border_hi', '#3E4D66'))
        border_col.setAlpha(210)
        p.setPen(QPen(border_col, 1.0))
        p.drawPath(path)
        p.end()
