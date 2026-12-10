import unittest
from datetime import date
from unittest.mock import patch

import alpaca_options_report as report


class PmccExpirationTests(unittest.TestCase):
    def check_expiration(self, today, listed, expected):
        def snapshots(_path, _key, _secret, params):
            expiration = params["expiration_date"]
            contract = listed.get(expiration)
            return {"snapshots": {contract: {}} if contract else {}}

        with patch.object(report, "api_get", side_effect=snapshots):
            actual = report.nearest_pmcc_short_call_expiration(today, "key", "secret")
        self.assertEqual(actual, expected)

    def test_christmas_closure_uses_thursday_expiration(self):
        self.check_expiration(date(2026, 12, 10), {"2026-12-24": "AAPL261224C00350000"},
                              date(2026, 12, 24))

    def test_keeps_listed_friday_in_a_normal_week(self):
        self.check_expiration(date(2026, 12, 4), {"2026-12-18": "AAPL261218C00350000"},
                              date(2026, 12, 18))

    def test_skips_closed_week_if_earlier_date_would_be_too_close(self):
        self.check_expiration(date(2026, 12, 11), {
            "2026-12-24": "AAPL261224C00350000",
            "2026-12-31": "AAPL261231C00350000",
        }, date(2026, 12, 31))

    def test_no_listings_has_no_target_expiration(self):
        self.check_expiration(date(2026, 12, 10), {}, None)
