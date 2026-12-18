import unittest

import build_site


class BuildSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = build_site.build_data()
        cls.stations = {station["name"]: station for station in cls.data["stations"]}

    def test_meta_and_frames_match_fixture(self):
        meta = self.data["meta"]
        self.assertEqual(meta["snapshots"], 198)
        self.assertEqual(len(self.data["frames"]), 198)
        self.assertEqual(meta["missing_snapshots"], 31)
        self.assertEqual(meta["failed_snapshots"], 31)
        self.assertEqual(meta["interval_minutes"], 15)

    def test_station_events_cover_every_snapshot(self):
        total = len(self.data["frames"])
        text_count = len(self.data["texts"])
        for station in self.data["stations"]:
            events = station["events"]
            self.assertTrue(events, station["name"])
            self.assertEqual(events[0]["from"], 0)
            self.assertEqual(events[-1]["to"], total - 1)
            for before, after in zip(events, events[1:], strict=False):
                self.assertEqual(after["from"], before["to"] + 1)
            for event in events:
                self.assertGreaterEqual(event["samples"], 1)
                for _mode, _label, text_id in event["notices"]:
                    self.assertLess(text_id, text_count)

    def test_liverpool_street_conflict_is_linked_to_replay_state(self):
        station = self.stations["Liverpool Street"]
        self.assertEqual(station["conflict_ids"], [1])
        self.assertEqual(
            station["labels"],
            [
                "Liverpool Street",
                "Liverpool Street Underground Station",
                "London Liverpool Street Rail Station",
            ],
        )
        event = next(row for row in station["events"] if row["from"] <= 94 <= row["to"])
        self.assertTrue(event["notices"])

    def test_episode_windows_have_replay_stations(self):
        self.assertEqual(len(self.data["episodes"]), 2)
        for episode in self.data["episodes"]:
            self.assertIn(episode["replay_station"], self.stations)
            self.assertLessEqual(episode["from_index"], episode["to_index"])
            self.assertEqual(episode["incomplete_samples"], 0)
            self.assertTrue(episode["notices"])


if __name__ == "__main__":
    unittest.main()
