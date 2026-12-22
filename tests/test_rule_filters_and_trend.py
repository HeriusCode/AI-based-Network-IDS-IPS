import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from app.ui.pages.mitigation import MitigationPage
from app.ui.pages.prediction import _trend_direction


class RuleFilterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_expired_rules_stay_visible_and_filter_by_status(self) -> None:
        page = MitigationPage()
        rules = [
            {"id": "A1", "action": "block_ip", "status": "active", "source_ip": "10.0.0.1", "remaining_seconds": 30},
            {"id": "B2", "action": "rate_limit", "status": "expired", "source_ip": "10.0.0.2", "remaining_seconds": 0},
        ]
        page._render_rules(rules)
        self.assertEqual(page.rule_table.rowCount(), 2)
        page.status_filter.setCurrentIndex(page.status_filter.findData("active"))
        self.assertEqual(page.rule_table.rowCount(), 1)
        page.status_filter.setCurrentIndex(page.status_filter.findData("inactive"))
        self.assertEqual(page.rule_table.rowCount(), 1)
        page.status_filter.setCurrentIndex(0)
        page.action_filter.setCurrentIndex(page.action_filter.findData("rate_limit"))
        self.assertEqual(page.rule_table.rowCount(), 1)

    def test_safe_donut_when_idle(self) -> None:
        page = MitigationPage()
        page._update_traffic_visuals({"topology": None})
        self.assertEqual(page.efficiency_donut.segments, [(100.0, "#10B981")])

    def test_transient_ovs_loss_keeps_last_rules_as_unverified(self) -> None:
        page = MitigationPage()
        rule = {"id": "A1", "action": "block_ip", "status": "active",
                "source_ip": "10.0.0.1", "remaining_seconds": 30}
        page._snapshot_changed({"health": {"status": "ok", "ovs_connected": True,
                                           "enabled": True}, "rules": [rule], "audit": []})
        self.assertEqual(page.rule_table.rowCount(), 1)
        page._snapshot_changed({"health": {"status": "ok", "ovs_connected": False,
                                           "enabled": True}, "rules": [], "audit": [],
                                "_connection_stable": True})
        self.assertEqual(page.rule_table.rowCount(), 1)
        self.assertIn("ĐANG XÁC MINH", page.ips_toggle.text())
        self.assertTrue(any("Chưa xác minh" in label.text()
                            for label in page.rule_table.cellWidget(0, 8).findChildren(QLabel)))
        page._snapshot_changed({"health": {"status": "ok", "ovs_connected": True,
                                           "enabled": True}, "rules": [], "audit": []})
        self.assertEqual(page.rule_table.rowCount(), 0)


class TrendDirectionTest(unittest.TestCase):
    def test_directions(self) -> None:
        self.assertEqual(_trend_direction(1.0, 2.0)[0], "arrow_up")
        self.assertEqual(_trend_direction(2.0, 1.0)[0], "arrow_down")
        self.assertEqual(_trend_direction(1.0, 1.01)[0], "arrow_right")
        self.assertEqual(_trend_direction(0.0, 0.0)[0], "arrow_right")


if __name__ == "__main__":
    unittest.main()
