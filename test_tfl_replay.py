import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import tfl_replay as replay_tool

ARCHIVE = replay_tool.BUNDLED_ARCHIVE
BASE = datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc)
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
            ARCHIVE, "London Bridge", datetime(2026, 12, 15, 23, 31, tzinfo=timezone.utc)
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
            ARCHIVE, "London Bridge", datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc)
        )
        self.assertEqual(before["events"], [])
        self.assertFalse(before["requested_slot_observed"])

        cutoff = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        result = replay_tool.replay(ARCHIVE, "Liverpool Street", cutoff)
        self.assertTrue(result["requested_slot_observed"])
        self.assertTrue(result["events"])
        self.assertTrue(
            all(datetime.fromisoformat(e["last_observed"]) <= cutoff for e in result["events"])
        )

    def test_stale_cutoff_is_flagged(self):
        result = replay_tool.replay(
            ARCHIVE, "London Bridge", datetime(2027, 1, 1, tzinfo=timezone.utc)
        )
        self.assertFalse(result["requested_slot_observed"])
        self.assertTrue(result["events"])
        self.assertLess(
            datetime.fromisoformat(result["latest_observation"]),
            datetime(2027, 1, 1, tzinfo=timezone.utc),
        )

    def test_missing_and_failed_feeds_are_disclosed(self):
        cutoff = datetime(2026, 12, 16, 9, 16, tzinfo=timezone.utc)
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
        self.assertIn("Beta", result["episodes"][0]["stations"])

    def test_coverage_reports_missing_slots(self):
        write_frame(self.root, BASE, {"tube": []})
        write_frame(self.root, BASE + timedelta(minutes=45), {"tube": []})
        result = replay_tool.coverage(self.root)
        self.assertEqual(result["snapshots"], 2)
        self.assertEqual(len(result["missing"]), 1)
        self.assertEqual(result["missing"][0]["missing_slots"], 2)

    def test_sample_writes_compressed_frame(self):
        original = replay_tool.collect
        replay_tool.collect = lambda: (
            {"tube": {"date": "test", "rows": []}},
            {"dlr": "URLError"},
        )
        try:
            result = replay_tool.sample(self.root, BASE)
        finally:
            replay_tool.collect = original
        saved = Path(result["saved"])
        self.assertTrue(saved.exists())
        self.assertEqual(saved.suffix, ".gz")
        self.assertEqual(result["unavailable_feeds"], sorted(ALL_MODES - {"tube"}))
        self.assertEqual(result["errors"], {"dlr": "URLError"})
        loaded = replay_tool.load_archive(self.root)
        self.assertEqual(loaded[0]["captured"], BASE)
        self.assertIn("errors", loaded[0]["frame"])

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


if __name__ == "__main__":
    unittest.main()
