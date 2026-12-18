import gzip
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import tfl_replay as replay_tool

ARCHIVE = replay_tool.BUNDLED_ARCHIVE
BASE = datetime(2026, 12, 15, 23, 30, tzinfo=UTC)
ALL_MODES = set(replay_tool.MODES)


def write_frame(root, at, rows_by_mode, errors=None, filename=None):
    feeds = {}
    for mode, rows in rows_by_mode.items():
        feeds[mode] = {"date": "test", "rows": rows}
    frame = {"at": at.isoformat(), "feeds": feeds, "errors": errors or {}}
    path = Path(root) / (filename or f"frame-{at.strftime('%Y%m%dT%H%M%SZ')}.json.gz")
    path.write_bytes(gzip.compress(json.dumps(frame).encode()))
    return path


def notice(description, start, end, common="Test Station"):
    return {
        "commonName": common,
        "description": description,
        "fromDate": start.isoformat(),
        "toDate": end.isoformat(),
    }


class RealArchiveTests(unittest.TestCase):
    def test_known_london_bridge_notice(self):
        result = replay_tool.replay(
            ARCHIVE, "London Bridge", datetime(2026, 12, 15, 23, 31, tzinfo=UTC)
        )
        self.assertTrue(result["requested_slot_observed"])
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertEqual(event["samples"], 1)
        self.assertEqual(event["first_source"], "000.json.gz")
        self.assertEqual(event["state"]["unavailable_feeds"], [])
        self.assertEqual(event["state"]["failed_feeds"], [])
        self.assertTrue(
            any("borough high street" in row[2].lower() for row in event["state"]["notices"])
        )

    def test_cutoff_excludes_later_captures(self):
        before = replay_tool.replay(
            ARCHIVE, "London Bridge", datetime(2026, 12, 15, 23, 30, tzinfo=UTC)
        )
        self.assertEqual(before["events"], [])
        self.assertFalse(before["requested_slot_observed"])

        cutoff = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
        result = replay_tool.replay(ARCHIVE, "Liverpool Street", cutoff)
        self.assertTrue(result["requested_slot_observed"])
        self.assertTrue(result["events"])
        self.assertTrue(
            all(datetime.fromisoformat(e["last_observed"]) <= cutoff for e in result["events"])
        )

    def test_stale_cutoff_is_flagged(self):
        result = replay_tool.replay(
            ARCHIVE, "London Bridge", datetime(2027, 1, 1, tzinfo=UTC)
        )
        self.assertFalse(result["requested_slot_observed"])
        self.assertTrue(result["events"])
        self.assertLess(
            datetime.fromisoformat(result["latest_observation"]),
            datetime(2027, 1, 1, tzinfo=UTC),
        )

    def test_missing_and_failed_feeds_are_disclosed(self):
        cutoff = datetime(2026, 12, 16, 9, 16, tzinfo=UTC)
        result = replay_tool.replay(ARCHIVE, "Liverpool Street", cutoff)
        last = result["events"][-1]
        self.assertEqual(last["first_source"], "039.json.gz")
        self.assertIn("overground", last["state"]["unavailable_feeds"])
        self.assertIn("overground", last["state"]["failed_feeds"])

    def test_liverpool_conflict_episode(self):
        result = replay_tool.find_conflicts(ARCHIVE, "Liverpool Street")
        self.assertEqual(len(result["episodes"]), 1)
        episode = result["episodes"][0]
        self.assertEqual(episode["first_source"], "094.json.gz")
        self.assertEqual(episode["last_source"], "100.json.gz")
        self.assertEqual(episode["samples"], 7)
        self.assertEqual(episode["incomplete_samples"], 0)
        self.assertEqual(episode["places"], ["Broadgate"])
        joined = " ".join(episode["notices"]).lower()
        self.assertIn("alternative lift", joined)
        self.assertIn("faulty lift", joined)
        self.assertIn("moorgate", joined)
        self.assertIn("Liverpool Street", episode["stations"])
        self.assertNotIn("Moorgate Underground Station", episode["stations"])
        self.assertEqual(episode["stations"], [
            "Liverpool Street",
            "Liverpool Street Underground Station",
            "London Liverpool Street Rail Station",
        ])
        self.assertEqual(
            replay_tool.find_conflicts(ARCHIVE, "  Liverpool Street  ")["episodes"],
            [episode],
        )
        self.assertEqual(replay_tool.find_conflicts(ARCHIVE, "Moorgate")["episodes"], [])

    def test_london_bridge_conflict_episode(self):
        result = replay_tool.find_conflicts(ARCHIVE)
        self.assertEqual(len(result["episodes"]), 2)
        episode = next(
            row for row in result["episodes"] if row["places"] == ["Borough High Street"]
        )
        self.assertEqual(episode["first_source"], "000.json.gz")
        self.assertEqual(episode["last_source"], "028.json.gz")
        self.assertEqual(episode["samples"], 29)
        self.assertEqual(episode["incomplete_samples"], 0)

    def test_coverage_real_archive(self):
        result = replay_tool.coverage(ARCHIVE)
        self.assertEqual(result["snapshots"], 198)
        self.assertEqual(result["interval_minutes"], 15)
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["snapshots_with_missing_feeds"], 31)
        self.assertEqual(result["snapshots_with_failed_feeds"], 31)
        self.assertTrue(result["first"].startswith("2026-12-15T23:30:00"))
        self.assertTrue(result["last"].startswith("2026-12-18T00:45:00"))


class SyntheticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_gap_splits_events_and_expiry_removes_notice(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        row = notice("Lift closed at Test Station", start, end)
        write_frame(self.root, BASE, {"tube": [row]})
        write_frame(self.root, BASE + timedelta(minutes=15), {"tube": [row]})
        write_frame(self.root, BASE + timedelta(minutes=46), {"tube": [row]})
        result = replay_tool.replay(
            self.root, "test station", BASE + timedelta(minutes=46)
        )
        self.assertEqual(len(result["events"]), 2)
        self.assertFalse(result["events"][0]["gap_before"])
        self.assertEqual(result["events"][0]["samples"], 2)
        self.assertTrue(result["events"][1]["gap_before"])
        self.assertEqual(result["events"][1]["samples"], 1)
        self.assertEqual(result["events"][1]["state"]["notices"][0][1], "Test Station")

        write_frame(self.root, BASE + timedelta(hours=2), {"tube": [row]})
        later = replay_tool.replay(self.root, "test station", BASE + timedelta(hours=2))
        self.assertEqual(later["events"][-1]["state"]["notices"], [])

    def test_missing_feed_and_error_are_exposed(self):
        row = notice("Lift closed", BASE - timedelta(hours=1), BASE + timedelta(hours=1))
        write_frame(
            self.root,
            BASE,
            {"tube": [row]},
            errors={"overground": "URLError"},
        )
        result = replay_tool.replay(self.root, "test station", BASE)
        state = result["events"][0]["state"]
        self.assertEqual(state["unavailable_feeds"], sorted(ALL_MODES - {"tube"}))
        self.assertEqual(state["failed_feeds"], ["overground"])

    def test_conflict_detected_and_non_conflict_ignored(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        blocked = notice(
            "Test Station: No step free access - Step free access is not available "
            "via the Alpha entrance due to a faulty lift. For step free access use "
            "the Beta station entrance.",
            start,
            end,
        )
        available = notice(
            "Test Station: For step free access to the Elizabeth line, an "
            "alternative lift is available in the Alpha shops.",
            start,
            end,
        )
        unrelated = notice(
            "Test Station: For step free access use the Gamma station entrance.",
            start,
            end,
        )
        write_frame(self.root, BASE, {"tube": [blocked, available, unrelated]})
        result = replay_tool.find_conflicts(self.root)
        self.assertEqual(len(result["episodes"]), 1)
        self.assertEqual(result["episodes"][0]["places"], ["Alpha"])
        self.assertEqual(result["episodes"][0]["samples"], 1)

        other = Path(self.temp.name) / "other"
        other.mkdir()
        write_frame(other, BASE, {"tube": [available, unrelated]})
        self.assertEqual(replay_tool.find_conflicts(other)["episodes"], [])

    def test_label_variants_are_merged_before_pairing(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        body = "No step free access - Step free access is not available via the Alpha entrance."
        first = notice("Alpha: " + body, start, end, common="Alpha")
        second = notice("Alpha Station: " + body, start, end, common="Alpha Station")
        write_frame(self.root, BASE, {"tube": [first, second]})
        result = replay_tool.find_conflicts(self.root)
        self.assertEqual(result["episodes"], [])

    def test_duplicate_incident_across_labels_is_one_conflict(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        works = notice(
            "Alpha Station: For step free access enter via the Alpha entrance.",
            start,
            end,
            common="Alpha Station",
        )
        fault_a = notice(
            "Alpha: No step free access - Step free access is not available via the "
            "Alpha entrance due to a faulty lift. For step free access use the Beta entrance.",
            start,
            end,
            common="Alpha",
        )
        fault_b = notice(
            "Beta: No step free access - Step free access is not available via the "
            "Alpha entrance due to a faulty lift. For step free access use the Beta entrance.",
            start,
            end,
            common="Beta",
        )
        write_frame(self.root, BASE, {"tube": [works, fault_a, fault_b]})
        result = replay_tool.find_conflicts(self.root)
        self.assertEqual(len(result["episodes"]), 1)
        self.assertEqual(result["episodes"][0]["samples"], 1)
        self.assertEqual(result["episodes"][0]["stations"], ["Alpha", "Alpha Station"])

    def test_different_stations_are_not_paired(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        works = notice(
            "Alpha Station: For step free access enter via the Alpha entrance.",
            start,
            end,
            common="Alpha Station",
        )
        fault = notice(
            "Beta Station: Step free access is not available via the Alpha entrance "
            "due to a faulty lift.",
            start,
            end,
            common="Beta Station",
        )
        write_frame(self.root, BASE, {"tube": [works, fault]})
        self.assertEqual(replay_tool.find_conflicts(self.root)["episodes"], [])

    def test_partial_station_name_is_not_same_station(self):
        self.assertTrue(replay_tool._same_station(
            {"London Bridge Rail Station"}, {"London Bridge Underground Station"}
        ))
        self.assertTrue(replay_tool._same_station(
            {"Euston Underground Station"}, {"London Euston Rail Station"}
        ))
        self.assertFalse(replay_tool._same_station(
            {"Bank Underground Station"}, {"Embankment Underground Station"}
        ))
        self.assertFalse(replay_tool._same_station(
            {"Wimbledon Underground Station"}, {"Wimbledon Park Underground Station"}
        ))

    def test_station_label_variants_with_apostrophe_pair(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        works = notice(
            "For step free access enter via the Alpha entrance.",
            start,
            end,
            common="King's Cross Station",
        )
        fault = notice(
            "Step free access is not available via the Alpha entrance due to a faulty lift.",
            start,
            end,
            common="Kings Cross",
        )
        write_frame(self.root, BASE, {"tube": [works, fault]})
        self.assertEqual(len(replay_tool.find_conflicts(self.root)["episodes"]), 1)

    def test_negated_advice_is_not_an_endorsement(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        works = notice(
            "Alpha Station: For step free access, do not use the Alpha entrance.",
            start,
            end,
            common="Alpha Station",
        )
        fault = notice(
            "Alpha Station: Step free access is not available via the Alpha entrance "
            "due to a faulty lift.",
            start,
            end,
            common="Alpha Station",
        )
        write_frame(self.root, BASE, {"tube": [works, fault]})
        self.assertEqual(replay_tool.find_conflicts(self.root)["episodes"], [])

    def test_blocked_place_without_phrase_not_available(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        blocked = notice(
            "Alpha Station: No step-free access at the Alpha entrance due to a faulty lift.",
            start,
            end,
        )
        available = notice(
            "Alpha Station: Alternative lift is available at the Alpha entrance.",
            start,
            end,
        )
        write_frame(self.root, BASE, {"tube": [blocked, available]})
        result = replay_tool.find_conflicts(self.root)
        self.assertEqual(len(result["episodes"]), 1)
        self.assertEqual(result["episodes"][0]["places"], ["Alpha"])

    def test_conflict_station_list_excludes_unpaired_neighbour(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        works = notice(
            "Alpha Station: For step free access enter via the Alpha entrance.",
            start,
            end,
            common="Alpha Station",
        )
        works_elsewhere = notice(
            "Alpha Station: For step free access enter via the Alpha entrance.",
            start,
            end,
            common="Beta Station",
        )
        fault = notice(
            "Alpha Station: Step free access is not available via the Alpha entrance "
            "due to a faulty lift.",
            start,
            end,
            common="Alpha Station",
        )
        write_frame(self.root, BASE, {"tube": [works, works_elsewhere, fault]})
        episodes = replay_tool.find_conflicts(self.root)["episodes"]
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["stations"], ["Alpha Station"])

    def test_blank_station_names_are_ignored(self):
        start = BASE - timedelta(hours=1)
        end = BASE + timedelta(hours=1)
        works = notice("For step free access enter via the Alpha entrance.", start, end)
        works["commonName"] = None
        works["description"] = None
        fault = notice(
            "Step free access is not available via the Alpha entrance due to a faulty lift.",
            start,
            end,
            common="  ",
        )
        write_frame(self.root, BASE, {"tube": [works, fault]})
        self.assertEqual(replay_tool.find_conflicts(self.root)["episodes"], [])
        item = replay_tool.load_archive(self.root)[0]
        self.assertEqual(list(replay_tool._active_rows(item, None)), [])

    def test_station_filter_matches_common_name_only(self):
        row = notice(
            "Other Station: Step-free access is available towards Alpha Street.",
            BASE - timedelta(hours=1),
            BASE + timedelta(hours=1),
            common="Other Station",
        )
        write_frame(self.root, BASE, {"tube": [row]})
        result = replay_tool.replay(self.root, "Alpha", BASE)
        self.assertEqual(result["events"][0]["state"]["notices"], [])
        self.assertEqual(replay_tool.find_conflicts(self.root, "Alpha")["episodes"], [])

    def test_exact_staleness_boundary(self):
        write_frame(self.root, BASE, {"tube": []})
        boundary = replay_tool.replay(
            self.root, "Test", BASE + timedelta(minutes=15)
        )
        self.assertTrue(boundary["requested_slot_observed"])
        stale = replay_tool.replay(
            self.root, "Test", BASE + timedelta(minutes=15, seconds=1)
        )
        self.assertFalse(stale["requested_slot_observed"])

    def test_naive_times_are_rejected(self):
        naive = datetime(2026, 12, 15, 23, 30)
        with self.assertRaisesRegex(ValueError, "timezone"):
            replay_tool.replay(self.root, "Test", naive)
        with self.assertRaisesRegex(ValueError, "timezone"):
            replay_tool.sample(self.root, naive)

    def test_corrupt_archive_reports_filename(self):
        (self.root / "broken.json.gz").write_bytes(b"not a gzip stream")
        with self.assertRaises(ValueError) as caught:
            replay_tool.load_archive(self.root)
        self.assertIn("broken.json.gz", str(caught.exception))

    def test_malformed_frame_reports_filename(self):
        path = self.root / "missing-at.json.gz"
        path.write_bytes(gzip.compress(json.dumps({"feeds": {}}).encode()))
        with self.assertRaises(ValueError) as caught:
            replay_tool.load_archive(self.root)
        self.assertIn("missing-at.json.gz", str(caught.exception))

    def test_bad_feed_shape_reports_filename(self):
        path = self.root / "bad-feed.json.gz"
        frame = {"at": BASE.isoformat(), "feeds": {"tube": []}, "errors": {}}
        path.write_bytes(gzip.compress(json.dumps(frame).encode()))
        with self.assertRaises(ValueError) as caught:
            replay_tool.load_archive(self.root)
        self.assertIn("bad-feed.json.gz", str(caught.exception))

    def test_row_with_missing_dates_is_ignored(self):
        row = {
            "commonName": "Test Station",
            "description": "For step free access enter via the Alpha entrance.",
        }
        write_frame(self.root, BASE, {"tube": [row]})
        result = replay_tool.replay(self.root, "Test", BASE)
        self.assertEqual(result["events"][0]["state"]["notices"], [])
        self.assertEqual(replay_tool.find_conflicts(self.root)["episodes"], [])

    def test_collect_records_failures_and_bad_shape(self):
        class FakeResponse:
            def __init__(self, payload):
                self.data = json.dumps(payload).encode()
                self.headers = {"Date": "test-date"}

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(request, timeout):
            assert timeout == 10
            if request.full_url.endswith("/dlr/Disruption"):
                raise urllib.error.URLError("offline")
            if request.full_url.endswith("/elizabeth-line/Disruption"):
                return FakeResponse({"unexpected": "shape"})
            return FakeResponse([{"description": "ok"}])

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            feeds, errors = replay_tool.collect()
        self.assertEqual(errors, {"dlr": "URLError", "elizabeth-line": "ValueError"})
        self.assertEqual(sorted(feeds), ["national-rail", "overground", "tube"])
        for feed in feeds.values():
            self.assertEqual(feed["date"], "test-date")
            self.assertEqual(feed["rows"], [{"description": "ok"}])

    def test_coverage_reports_missing_slots(self):
        write_frame(self.root, BASE, {"tube": []})
        write_frame(self.root, BASE + timedelta(minutes=45), {"tube": []})
        result = replay_tool.coverage(self.root)
        self.assertEqual(result["snapshots"], 2)
        self.assertEqual(len(result["missing"]), 1)
        self.assertEqual(result["missing"][0]["missing_slots"], 2)

    def test_sample_writes_compressed_frame(self):
        original = replay_tool.collect
        original_lifts = replay_tool.collect_lifts
        replay_tool.collect = lambda: (
            {"tube": {"date": "test", "rows": []}},
            {"dlr": "URLError"},
        )
        replay_tool.collect_lifts = lambda: (None, None)
        try:
            result = replay_tool.sample(self.root, BASE)
        finally:
            replay_tool.collect = original
            replay_tool.collect_lifts = original_lifts
        saved = Path(result["saved"])
        self.assertTrue(saved.exists())
        self.assertEqual(saved.suffix, ".gz")
        self.assertEqual(result["unavailable_feeds"], sorted(ALL_MODES - {"tube"}))
        self.assertEqual(result["errors"], {"dlr": "URLError"})
        loaded = replay_tool.load_archive(self.root)
        self.assertEqual(loaded[0]["captured"], BASE)
        self.assertIn("errors", loaded[0]["frame"])

    def test_sample_normalises_timezone_to_utc(self):
        original = replay_tool.collect
        original_lifts = replay_tool.collect_lifts
        replay_tool.collect = lambda: ({}, {})
        replay_tool.collect_lifts = lambda: (None, None)
        try:
            shifted = BASE.astimezone(timezone(timedelta(hours=2)))
            result = replay_tool.sample(self.root, shifted)
        finally:
            replay_tool.collect = original
            replay_tool.collect_lifts = original_lifts
        saved = Path(result["saved"])
        self.assertEqual(saved.name, "sample-20261215T233000Z.json.gz")
        self.assertEqual(replay_tool.load_archive(self.root)[0]["captured"], BASE)

    def test_empty_archive(self):
        result = replay_tool.coverage(self.root)
        self.assertEqual(result["snapshots"], 0)
        self.assertIsNone(result["first"])
        replay = replay_tool.replay(self.root, "anything", BASE)
        self.assertEqual(replay["events"], [])
        self.assertFalse(replay["requested_slot_observed"])


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "tfl_replay.py"), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_replay_json_cli(self):
        process = self.run_cli(
            "replay", "Liverpool Street", "--at", "2026-12-16T23:10:00Z", "--json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)
        self.assertTrue(result["requested_slot_observed"])
        self.assertEqual(len(result["events"]), 7)
        self.assertEqual(result["events"][0]["first_source"], "000.json.gz")
        self.assertEqual(result["events"][-1]["first_source"], "094.json.gz")
        self.assertTrue(
            any(
                event["state"]["unavailable_feeds"] == sorted(ALL_MODES)
                for event in result["events"]
            )
        )

    def test_conflicts_and_coverage_cli(self):
        conflicts = self.run_cli("conflicts", "--json")
        self.assertEqual(conflicts.returncode, 0, conflicts.stderr)
        self.assertEqual(len(json.loads(conflicts.stdout)["episodes"]), 2)

        coverage = self.run_cli("coverage")
        self.assertEqual(coverage.returncode, 0, coverage.stderr)
        self.assertIn("198 snapshot(s)", coverage.stdout)

    def test_bad_timestamp_rejected(self):
        process = self.run_cli("replay", "London Bridge", "--at", "2026-12-16T23:10:00")
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("timezone", process.stderr)

    def test_ledger_cli_json_on_bundled_archive(self):
        process = self.run_cli("ledger", "--json")
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual(result["snapshots"], 198)
        self.assertEqual(result["snapshots_with_lifts_feed"], 0)
        self.assertEqual(result["conflict_episodes"], 2)
        self.assertTrue(result["stations"])
        by_station = {row["station"]: row for row in result["stations"]}
        self.assertIn("London Bridge", by_station)
        self.assertNotIn("Bridge", by_station)
        self.assertEqual(
            sum(1 for row in result["stations"] if "waterloo" in row["station_key"]),
            1,
        )
        for row in result["stations"]:
            self.assertAlmostEqual(
                row["observed_hours"], row["observed_slots"] * 0.25, places=2
            )


class StepFreeLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_ledger_dedupes_station_across_modes_and_classifies_notices(self):
        end = BASE + timedelta(hours=2)
        # Same station reported in two feeds in the same frame counts as ONE slot
        write_frame(
            self.root,
            BASE,
            {
                "overground": [
                    notice(
                        "Imperial Wharf: No Step Free Access - Step free access is not available due to a faulty lift.",
                        BASE - timedelta(minutes=5),
                        end,
                        common="Imperial Wharf Rail Station",
                    )
                ],
                "national-rail": [
                    notice(
                        "Imperial Wharf: No Step Free Access - Step free access is not available due to a faulty lift.",
                        BASE - timedelta(minutes=5),
                        end,
                        common="Imperial Wharf Station",
                    )
                ],
                "tube": [
                    notice(
                        "Canada Water: Until Spring 2027, no step-free access between street and ticket hall level.",
                        BASE - timedelta(minutes=5),
                        end,
                        common="Canada Water Underground Station",
                    )
                ],
            },
        )
        # Frame 2 carries the structured Disruptions/Lifts feed
        frame2 = {
            "at": (BASE + timedelta(minutes=15)).isoformat(),
            "feeds": {
                "tube": {
                    "date": "test",
                    "rows": [
                        notice(
                            "Canada Water: Until Spring 2027, no step-free access between street and ticket hall level.",
                            BASE - timedelta(minutes=5),
                            end,
                            common="Canada Water Underground Station",
                        )
                    ],
                }
            },
            "lifts": {
                "date": "test",
                "rows": [
                    {
                        "icsCode": "1000038",
                        "naptanCode": "940GZZLUCWR",
                        "stopPointName": "Canada Water Station",
                        "outageStartArea": "Street",
                        "outageEndArea": "TicketHall",
                        "message": "Lift replacement work until Spring 2027.",
                    }
                ],
            },
            "errors": {},
        }
        (self.root / "frame-2.json.gz").write_bytes(
            gzip.compress(json.dumps(frame2).encode())
        )

        result = replay_tool.step_free_ledger(self.root)
        self.assertEqual(result["snapshots"], 2)
        self.assertEqual(result["snapshots_with_lifts_feed"], 1)
        by_key = {row["station_key"]: row for row in result["stations"]}
        self.assertIn("imperial wharf", by_key)
        self.assertEqual(by_key["imperial wharf"]["observed_slots"], 1)
        self.assertEqual(by_key["imperial wharf"]["fault_or_staffing_slots"], 1)
        self.assertEqual(by_key["imperial wharf"]["planned_works_slots"], 0)
        self.assertIn("canada water", by_key)
        self.assertEqual(by_key["canada water"]["observed_slots"], 2)
        self.assertEqual(by_key["canada water"]["planned_works_slots"], 2)
        self.assertEqual(by_key["canada water"]["structured_lift_slots"], 1)

    def test_load_archive_rejects_bad_lifts_shape(self):
        bad = {"at": BASE.isoformat(), "feeds": {}, "lifts": {"rows": "not-a-list"}, "errors": {}}
        (self.root / "bad.json.gz").write_bytes(gzip.compress(json.dumps(bad).encode()))
        with self.assertRaises(ValueError):
            replay_tool.load_archive(self.root)

    def test_sample_records_structured_lifts_feed(self):
        orig_collect = replay_tool.collect
        orig_lifts = replay_tool.collect_lifts
        replay_tool.collect = lambda: ({"tube": {"date": "test", "rows": []}}, {})
        replay_tool.collect_lifts = lambda: (
            {"date": "test", "rows": [{"stopPointName": "Aldgate Station"}]},
            None,
        )
        try:
            result = replay_tool.sample(self.root, BASE)
        finally:
            replay_tool.collect = orig_collect
            replay_tool.collect_lifts = orig_lifts
        self.assertTrue(result["lifts_captured"])
        frame = replay_tool.load_archive(self.root)[0]["frame"]
        self.assertEqual(len(frame["lifts"]["rows"]), 1)

    def test_sample_records_lifts_error_without_dropping_modes(self):
        orig_collect = replay_tool.collect
        orig_lifts = replay_tool.collect_lifts
        replay_tool.collect = lambda: ({"tube": {"date": "test", "rows": []}}, {})
        replay_tool.collect_lifts = lambda: (None, "URLError")
        try:
            result = replay_tool.sample(self.root, BASE)
        finally:
            replay_tool.collect = orig_collect
            replay_tool.collect_lifts = orig_lifts
        self.assertFalse(result["lifts_captured"])
        self.assertEqual(result["errors"]["lifts"], "URLError")
        self.assertIn("tube", result["feeds"])

    def test_collect_lifts_parses_structured_list(self):
        class FakeResponse:
            headers = {"Date": "Fri, 18 Dec 2026 19:00:00 GMT"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps([{"stopPointName": "Liverpool Street Station"}]).encode()

        with mock.patch("urllib.request.urlopen", return_value=FakeResponse()):
            feed, error = replay_tool.collect_lifts()
        self.assertIsNone(error)
        self.assertEqual(len(feed["rows"]), 1)


if __name__ == "__main__":
    unittest.main()
