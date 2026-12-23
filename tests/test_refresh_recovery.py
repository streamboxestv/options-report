import json
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from api.cron import refresh
from report_checkpoints import BatchCheckpoints


class RefreshRecoveryTests(unittest.TestCase):
    def test_budget_stops_before_missing_batch_and_followup_resumes(self):
        storage = {}
        day = date(2026, 12, 18)
        first = BatchCheckpoints(day, "core", day, storage.get, storage.__setitem__, {})
        first.run("scan", 0, ["AAPL"], lambda: ["finished"])
        with patch.object(refresh.time, "monotonic", return_value=225):
            first.before_compute = lambda: refresh.require_refresh_time(210, first)
            with self.assertRaises(refresh.RefreshDeferred):
                first.run("scan", 1, ["SPY"], lambda: self.fail("started overdue batch"))
        retry = BatchCheckpoints(day, "core", day, storage.get, storage.__setitem__, {})
        self.assertEqual(retry.run("scan", 0, ["AAPL"], lambda: self.fail("repeated batch")), ["finished"])
        self.assertEqual(retry.run("scan", 1, ["SPY"], lambda: ["resumed"]), ["resumed"])

    def test_followup_publishes_prepared_report_without_scanning_again(self):
        request = SimpleNamespace(headers={}, path="/api/cron/refresh")
        storage = {}
        day = date(2026, 12, 18)
        clock = [0]

        def checkpoint(*_args):
            return BatchCheckpoints(day, "core", day, storage.get, storage.__setitem__, {})

        def scan(**_kwargs):
            clock[0] = 250
            return "report", "", {"reportDate": "12/18", "reportDateIso": day.isoformat(),
                                  "includedCount": 150}

        with patch.dict(refresh.os.environ, {"APCA_API_KEY_ID": "key", "APCA_API_SECRET_KEY": "secret",
                                             "GITHUB_TOKEN": "token", "CRON_SECRET": ""}), \
             patch.object(refresh, "datetime") as now, \
             patch.object(refresh.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(refresh, "private_blob_checkpoints", side_effect=checkpoint), \
             patch.object(refresh, "fetch_repo_file", return_value=(None, None)), \
             patch.object(refresh, "add_my_portfolio_puts"), \
             patch.object(refresh, "include_all_earnings_skips"), \
             patch.object(refresh, "github_publish_base", return_value=("head", "tree")), \
             patch.object(refresh, "publish_report") as publish, \
             patch.object(refresh, "json_response") as respond, \
             patch.object(refresh, "build_report", side_effect=scan) as build:
            now.now.return_value = datetime(2026, 12, 18, 16, tzinfo=timezone.utc)
            refresh.handler.do_GET(request)
            self.assertEqual(respond.call_args.args[1], 202)
            publish.assert_not_called()

            clock[0] = 0
            now.now.return_value = datetime(2026, 12, 18, 17, tzinfo=timezone.utc)
            refresh.handler.do_GET(request)
            self.assertEqual(respond.call_args.args[1], 200)
            build.assert_called_once()
            self.assertIn(refresh.LATEST_REPORT_PATH, publish.call_args.args[5])

    def test_publish_updates_branch_only_after_complete_commit(self):
        with patch.object(refresh, "github_request", side_effect=[
            {"sha": "updated-tree"}, {"sha": "commit"}, {},
        ]) as request:
            refresh.publish_report(
                "owner/repo", "main", "token", "head", "tree",
                {"latest_report.json": "latest", "report_history.json": "history"},
                "Publish report", lambda: None,
            )
        tree, commit, ref = request.call_args_list
        self.assertEqual({item["path"] for item in tree.kwargs["payload"]["tree"]},
                         {"latest_report.json", "report_history.json"})
        self.assertEqual(commit.kwargs["payload"]["parents"], ["head"])
        self.assertEqual(ref.kwargs["payload"], {"sha": "commit", "force": False})

    def test_later_invocation_only_runs_unfinished_work(self):
        today = date(2026, 12, 18)
        current = {"reportDateIso": today.isoformat(), "includedCount": 150}
        self.assertEqual(refresh.scheduled_refresh_phase(None, today, 11), "core")
        self.assertEqual(refresh.scheduled_refresh_phase(json.dumps(current), today, 11), "cash_put_supplement")
        current["cashPutPricingRefreshedAt"] = "2026-12-18 16:30:00"
        self.assertIsNone(refresh.scheduled_refresh_phase(json.dumps(current), today, 12))

    def test_scheduled_slots_cover_recovery_in_both_seasons(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "vercel.json").read_text())
        hours_utc = {int(job["schedule"].split()[1]) for job in config["crons"]}
        for month, day, expected in [(10, 28, {14, 15, 16, 17}), (12, 18, {15, 16, 17, 18})]:
            self.assertEqual(
                {h for h in hours_utc if refresh.should_run_refresh(datetime(2026, month, day, h, tzinfo=timezone.utc))},
                expected,
            )
