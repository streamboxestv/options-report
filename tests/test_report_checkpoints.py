import unittest
from datetime import date

from alpaca_options_report import OptionRow
from report_checkpoints import BatchCheckpoints


class BatchCheckpointTests(unittest.TestCase):
    def test_changed_pmcc_expiration_recomputes_batch(self):
        stored = {}
        args = (date(2026, 12, 10), "core", date(2026, 12, 11), stored.get,
                stored.__setitem__, {})
        BatchCheckpoints(*args).run("pmcc", 0, ["AAPL"], lambda: [None], context="2026-12-25")
        resumed = BatchCheckpoints(*args).run(
            "pmcc", 0, ["AAPL"], lambda: ["new chain"], context="2026-12-24",
        )
        self.assertEqual(resumed, ["new chain"])

    def test_retry_reuses_completed_batches_and_runs_missing_batches(self):
        stored = {}
        today = date(2026, 12, 7)
        def checkpoint(day):
            return BatchCheckpoints(day, "core", date(2026, 12, 11), stored.get,
                                    stored.__setitem__, {})

        first = checkpoint(today)
        self.assertEqual(first.run("scan", 0, ["AAPL"], lambda: [date(2026, 12, 11)]),
                         [date(2026, 12, 11)])
        with self.assertRaises(RuntimeError):
            first.run("scan", 1, ["SPY"], lambda: self.interrupt())
        retry = checkpoint(today)
        self.assertEqual(retry.run("scan", 0, ["AAPL"], lambda: self.fail("rescanned batch")),
                         [date(2026, 12, 11)])
        self.assertEqual(retry.run("scan", 1, ["SPY"], lambda: ["completed"]), ["completed"])
        self.assertEqual(retry.run("scan", 0, ["QQQ"], lambda: ["changed"]), ["changed"])
        self.assertEqual(checkpoint(date(2026, 12, 14)).run("scan", 1, ["SPY"], lambda: ["new day"]),
                         ["new day"])

    def test_round_trip_preserves_option_rows_and_expirations(self):
        stored = {}
        expiration = date(2026, 12, 11)
        args = (date(2026, 12, 7), "core", expiration, stored.get,
                stored.__setitem__, {"OptionRow": OptionRow})
        option = OptionRow("AAPL", 300, "Buy", 0.02, 290, 1.0, "Sell")
        expected = [{"row": option, "expiration": expiration}]
        BatchCheckpoints(*args).run("chains", 0, ["AAPL"], lambda: expected)
        self.assertEqual(
            BatchCheckpoints(*args).run("chains", 0, ["AAPL"], lambda: self.fail("rescanned")),
            expected,
        )

    def test_storage_outage_allows_report_scan_to_continue(self):
        def unavailable(_key):
            raise ConnectionError("unavailable")

        checkpoints = BatchCheckpoints(date(2026, 12, 7), "core", date(2026, 12, 11),
                                       unavailable, lambda *_: self.fail("write attempted"), {})
        self.assertEqual(checkpoints.run("scan", 0, ["AAPL"], lambda: ["fresh"]), ["fresh"])

    @staticmethod
    def interrupt():
        raise RuntimeError("interrupted before completing batch")
