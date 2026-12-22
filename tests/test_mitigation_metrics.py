import unittest

from app.ui.pages.mitigation import _mitigation_packet_totals


class MitigationMetricsTest(unittest.TestCase):
    def test_packet_totals_include_active_and_completed_rules(self) -> None:
        rules = [
            {"action": "block_ip", "status": "active", "packet_count": 12},
            {"action": "block_flow", "status": "expired", "packet_count": 8},
            {"action": "rate_limit", "status": "active", "packet_count": 30},
            {"action": "alert", "status": "alerted", "packet_count": 99},
        ]

        self.assertEqual(_mitigation_packet_totals(rules), (20, 30))


if __name__ == "__main__":
    unittest.main()
