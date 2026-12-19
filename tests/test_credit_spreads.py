import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import alpaca_options_report as report


def option_snapshot(strike, delta, bid, ask, last):
    return {
        "option_contract": {
            "strike_price": str(strike),
            "open_interest": "100",
        },
        "greeks": {"delta": -delta},
        "latestQuote": {"bp": bid, "ap": ask},
        "latestTrade": {"p": last},
    }


class CreditSpreadPricingTests(unittest.TestCase):
    def choose(self, snapshots):
        with patch.object(report, "paged_option_chain", return_value=snapshots):
            return report.choose_credit_spread(
                "QQQ",
                735.0,
                "Buy",
                date(2026, 10, 23),
                "key",
                "secret",
            )

    def test_uses_short_bid_and_long_ask_instead_of_stale_last_trades(self):
        row = self.choose(
            [
                option_snapshot(700, 0.20, 2.00, 2.10, 7.50),
                option_snapshot(695, 0.10, 1.00, 1.10, 1.94),
            ]
        )

        self.assertEqual(row.status, "Qualified")
        self.assertAlmostEqual(row.credit, 90.0)
        self.assertAlmostEqual(row.max_loss, 410.0)
        self.assertAlmostEqual(row.max_roi_pct, 21.9512195122)

    def test_rejects_credit_above_twenty_five_percent_of_width(self):
        row = self.choose(
            [
                option_snapshot(703, 0.20, 5.80, 5.90, 7.50),
                option_snapshot(697, 0.10, 0.20, 0.24, 1.94),
            ]
        )

        self.assertEqual(row.status, "No Trade - No Bull Put Meets Credit/Delta")
        self.assertIsNone(row.credit)
        self.assertIsNone(row.max_roi_pct)


class CashSecuredPutRoiTests(unittest.TestCase):
    def test_put_below_four_tenths_percent_roi_waits(self):
        self.assertEqual(report.action_for_option(0.39, 100.0, "put"), "Wait")

    def test_put_at_four_tenths_percent_roi_sells(self):
        self.assertEqual(report.action_for_option(0.40, 100.0, "put"), "Sell")

    def test_covered_call_keeps_one_percent_minimum(self):
        self.assertEqual(report.action_for_option(0.50, 100.0, "call"), "Wait")
        self.assertEqual(report.action_for_option(1.00, 100.0, "call"), "Sell")

    def test_put_without_positive_premium_still_waits(self):
        self.assertEqual(report.action_for_option(None, 100.0, "put"), "Wait")
        self.assertEqual(report.action_for_option(0.0, 100.0, "put"), "Wait")

    def test_empty_cash_put_report_shows_four_tenths_percent_threshold(self):
        rendered = report.render_table("Cash Secured Puts", [], "11/13")

        self.assertIn("0.40% ROI threshold", rendered)

    def test_empty_covered_call_report_keeps_one_percent_threshold(self):
        rendered = report.render_table("Covered Calls", [], "11/13")

        self.assertIn("1.00% ROI threshold", rendered)


class CashSecuredPutLiquidityTests(unittest.TestCase):
    def snapshot(self, strike, bid, ask, bid_size, open_interest, last):
        return {
            "option_contract": {
                "strike_price": str(strike),
                "open_interest": str(open_interest),
            },
            "greeks": {"delta": -0.20},
            "latestQuote": {"bp": bid, "ap": ask, "bs": bid_size},
            "latestTrade": {"p": last},
        }

    def test_skips_stale_last_trade_when_there_is_no_bid(self):
        strike, premium = report.choose_option_contract(
            contracts=[
                self.snapshot(57, None, 0.60, 0, 100, 0.88),
                self.snapshot(55, 0.50, 0.60, 10, 100, 0.70),
            ],
            price=65.98,
            target_strike=57.0,
            option_type="put",
            minimum_position_value=20_000.0,
        )

        self.assertEqual(strike, 55)
        self.assertEqual(premium, 0.50)

    def test_rejects_contract_without_enough_open_interest(self):
        with self.assertRaisesRegex(RuntimeError, "No OTM put contracts available"):
            report.choose_option_contract(
                contracts=[
                    self.snapshot(57, 0.50, 0.60, 10, 20, 0.55),
                ],
                price=65.98,
                target_strike=57.0,
                option_type="put",
                minimum_position_value=20_000.0,
            )


    def test_put_strike_must_be_outside_average_weekly_move(self):
        with self.assertRaisesRegex(RuntimeError, "No OTM put contracts available"):
            report.choose_option_contract(
                contracts=[
                    self.snapshot(44.50, 1.50, 1.67, 10, 100, 1.60),
                ],
                price=45.08,
                target_strike=31.36,
                option_type="put",
                minimum_position_value=10_000.0,
            )


class CashSecuredPutBudgetTests(unittest.TestCase):
    def snapshot(self, strike, bid_size, open_interest):
        return {
            "option_contract": {
                "strike_price": str(strike),
                "open_interest": str(open_interest),
            },
            "greeks": {"delta": -0.20},
            "latestQuote": {"bp": 0.50, "ap": 0.60, "bs": bid_size},
            "latestTrade": {"p": 0.55},
        }

    def test_minimum_position_is_five_thousand_dollars(self):
        self.assertEqual(report.CASH_SECURED_PUT_MIN_POSITION_VALUE, 5_000.0)

    def test_one_contract_meets_minimum_for_ninety_dollar_strike(self):
        contracts = [self.snapshot(90, bid_size=1, open_interest=50)]

        strike, premium = report.choose_option_contract(
            contracts=contracts,
            price=100.0,
            target_strike=90.0,
            option_type="put",
            minimum_position_value=5_000.0,
        )

        self.assertEqual(strike, 90)
        self.assertEqual(premium, 0.50)

    def test_requires_bid_size_for_at_least_five_thousand_of_collateral(self):
        insufficient = [self.snapshot(12, bid_size=4, open_interest=100)]
        with self.assertRaisesRegex(RuntimeError, "No OTM put contracts available"):
            report.choose_option_contract(
                contracts=insufficient,
                price=15.0,
                target_strike=12.0,
                option_type="put",
                minimum_position_value=5_000.0,
            )

        strike, premium = report.choose_option_contract(
            contracts=[self.snapshot(12, bid_size=5, open_interest=100)],
            price=15.0,
            target_strike=12.0,
            option_type="put",
            minimum_position_value=5_000.0,
        )

        self.assertEqual(strike, 12)
        self.assertEqual(premium, 0.50)

    def test_position_has_no_maximum_cap(self):
        strike, premium = report.choose_option_contract(
            contracts=[self.snapshot(120, bid_size=1, open_interest=50)],
            price=130.0,
            target_strike=120.0,
            option_type="put",
            minimum_position_value=5_000.0,
        )

        self.assertEqual(strike, 120)
        self.assertEqual(premium, 0.50)


class CronOptionSelectorCompatibilityTests(unittest.TestCase):
    def test_minimum_position_value_is_forwarded_to_liquidity_aware_selector(self):
        from api.cron import refresh

        contracts = [
            {
                "option_contract": {"strike_price": "55", "open_interest": "100"},
                "greeks": {"delta": -0.20},
                "latestQuote": {"bp": 0.50, "ap": 0.60, "bs": 10},
                "latestTrade": {"p": 0.70},
            }
        ]
        strike, premium = refresh.choose_priced_option_contract(
            contracts,
            price=65.98,
            target_strike=55.0,
            option_type="put",
            minimum_position_value=20_000.0,
        )

        self.assertEqual(strike, 55)
        self.assertEqual(premium, 0.50)


class CronScheduleRetryTests(unittest.TestCase):
    def test_skips_outside_scheduled_chicago_hours(self):
        from api.cron import refresh

        # Daylight time: 14:00/15:00 UTC map to 9:00/10:00 Chicago.
        self.assertTrue(refresh.should_run_refresh(datetime(2026, 10, 28, 14, tzinfo=timezone.utc)))
        self.assertTrue(refresh.should_run_refresh(datetime(2026, 10, 28, 15, tzinfo=timezone.utc)))
        self.assertFalse(refresh.should_run_refresh(datetime(2026, 10, 28, 18, tzinfo=timezone.utc)))

        # Standard time: 15:00/16:00 UTC map to 9:00/10:00 Chicago.
        self.assertFalse(refresh.should_run_refresh(datetime(2026, 11, 2, 14, tzinfo=timezone.utc)))
        self.assertTrue(refresh.should_run_refresh(datetime(2026, 11, 2, 15, tzinfo=timezone.utc)))
        self.assertTrue(refresh.should_run_refresh(datetime(2026, 11, 2, 16, tzinfo=timezone.utc)))

    def test_retry_skips_only_a_valid_current_report(self):
        from api.cron import refresh

        report_date = date(2026, 10, 28)
        self.assertTrue(
            refresh.latest_report_is_current(
                '{"reportDateIso":"2026-10-28","includedCount":150}',
                report_date,
            )
        )
        self.assertFalse(
            refresh.latest_report_is_current(
                '{"reportDateIso":"2026-10-28","includedCount":0}',
                report_date,
            )
        )
        self.assertFalse(
            refresh.latest_report_is_current(
                '{"reportDateIso":"2026-10-27","includedCount":150}',
                report_date,
            )
        )


class CashPutSupplementMergeTests(unittest.TestCase):
    def test_merges_extra_rows_without_replacing_core_report(self):
        from api.cron import refresh

        base = {
            "reportDateIso": "2026-10-28",
            "includedCount": 150,
            "warnings": ["core warning"],
            "cashSecuredPuts": {
                "rows": [
                    {"ticker": "AAPL", "roiPct": 1.0, "premium": 100.0},
                ]
            },
        }
        supplement = {
            "pricingRefreshedAt": "2026-10-28 10:05:00",
            "warnings": ["extra warning"],
            "cashSecuredPuts": {
                "rows": [
                    {"ticker": "MARA", "roiPct": 2.0, "premium": 80.0},
                ]
            },
        }

        merged = refresh.merge_cash_put_supplement(base, supplement)

        self.assertEqual(merged["reportDateIso"], "2026-10-28")
        self.assertEqual(merged["includedCount"], 150)
        self.assertEqual(
            [row["ticker"] for row in merged["cashSecuredPuts"]["rows"]],
            ["MARA", "AAPL"],
        )
        self.assertEqual(merged["cashPutPricingRefreshedAt"], "2026-10-28 10:05:00")
        self.assertEqual(merged["warnings"], ["core warning", "extra warning"])


class CashSecuredPutUniverseTests(unittest.TestCase):
    def test_extra_universe_contains_100_unique_non_primary_symbols(self):
        extras = report.cash_secured_put_extra_symbols(report.OPTIONS_REPORT_STOCKS)

        self.assertEqual(len(extras), 100)
        self.assertEqual(len(extras), len(set(extras)))
        self.assertTrue(set(extras).isdisjoint(report.OPTIONS_REPORT_STOCKS))

    def test_primary_symbol_is_removed_from_extra_scan(self):
        extras = report.cash_secured_put_extra_symbols(["MARA"])

        self.assertNotIn("MARA", extras)
        self.assertIn("NOK", extras)


class OptionChainRootTests(unittest.TestCase):
    def test_requests_and_keeps_only_the_exact_option_root(self):
        payload = {
            "snapshots": {
                "CDE261120P00009000": {"latestQuote": {"bp": 0.0, "ap": 0.13}},
                "CDE2261120P00009000": {"latestQuote": {"bp": 2.41, "ap": 3.08}},
            }
        }

        with patch.object(report, "api_get", return_value=payload) as api_get:
            rows = report.paged_option_chain(
                "CDE",
                date(2026, 11, 20),
                "put",
                "key",
                "secret",
            )

        self.assertEqual([row["contract_symbol"] for row in rows], ["CDE261120P00009000"])
        self.assertEqual(api_get.call_args.args[3]["root_symbol"], "CDE")


if __name__ == "__main__":
    unittest.main()
