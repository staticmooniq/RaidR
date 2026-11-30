import unittest
from unittest.mock import MagicMock
from app.utils.action_logger import ActionLogger
from app.ui.qt.pages.logs import LogsPage
from app.ui.qt.touch_overlay import TouchOverlay, WS_EX_TOPMOST
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

app = QApplication.instance() or QApplication([])

class ActionLoggerAndLogsPageTests(unittest.TestCase):
    def setUp(self):
        ActionLogger.get().clear()

    def test_action_logger_simple_vs_detailed_separation(self):
        logger = ActionLogger.get()
        logger.emit("Bot started", detailed=False)
        logger.emit_looking("attack.png")
        logger.emit_found("attack.png", 62, 650)
        logger.emit_clicked(62, 650)
        logger.emit_waiting(1.5, "clouds to clear")
        logger.emit("Target accepted: 1,000,000 Gold", detailed=False)
        logger.emit_completed("troop deployment")

        simple = logger.get_history(detailed=False)
        detailed = logger.get_history(detailed=True)

        # Simple contains only high-level milestones
        self.assertEqual(len(simple), 2)
        self.assertTrue(any("Bot started" in s for s in simple))
        self.assertTrue(any("Target accepted" in s for s in simple))
        self.assertFalse(any("Looking for" in s for s in simple))
        self.assertFalse(any("Clicked at" in s for s in simple))

        # Detailed contains both milestones and granular micro-actions
        self.assertGreaterEqual(len(detailed), 6)
        self.assertTrue(any("Looking for attack.png" in d for d in detailed))
        self.assertTrue(any("Found attack.png" in d for d in detailed))
        self.assertTrue(any("Clicked at (62, 650)" in d for d in detailed))
        self.assertTrue(any("Waiting 1.5s for clouds to clear" in d for d in detailed))
        self.assertTrue(any("Completed troop deployment" in d for d in detailed))

    def test_logs_page_toggle_detailed_mode(self):
        logger = ActionLogger.get()
        logger.emit("Searching for enemy village...", detailed=False)
        logger.emit_looking("next.png")
        logger.emit_clicked(1120, 560)

        page = LogsPage()
        # By default detailed mode is false
        page._detailed_cb.setChecked(False)
        simple_text = page._log_view.toPlainText()
        self.assertIn("Searching for enemy village...", simple_text)
        self.assertNotIn("Looking for next.png", simple_text)
        self.assertNotIn("Clicked at (1120, 560)", simple_text)

        # Toggle Detailed logs checkbox to True
        page._detailed_cb.setChecked(True)
        detailed_text = page._log_view.toPlainText()
        self.assertIn("Searching for enemy village...", detailed_text)
        self.assertIn("Looking for next.png", detailed_text)
        self.assertIn("Clicked at (1120, 560)", detailed_text)

        # Real-time add_log_entry
        page.add_log_entry("[08:00:00] Completed attack phase.", is_detailed=True)
        self.assertIn("Completed attack phase.", page._log_view.toPlainText())

        page.close()

    def test_touch_overlay_has_topmost_and_autostart(self):
        ws = MagicMock()
        ws.is_adb = False
        ws.hwnd = 0
        overlay = TouchOverlay(ws)
        # Verify WindowStaysOnTopHint is present in window flags
        self.assertTrue(bool(overlay.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))

        # Verify touch overlay starts cleanly and tracks touch ripples
        self.assertFalse(overlay._active)
        overlay.start()
        self.assertTrue(overlay._active)
        overlay.add_touch(300, 200)
        self.assertEqual(len(overlay._ripples), 1)

        overlay.stop()
        self.assertFalse(overlay._active)
        overlay.close()

if __name__ == '__main__':
    unittest.main()
