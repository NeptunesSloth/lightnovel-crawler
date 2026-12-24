import unittest

from lncrawl.services import reader_state
from lncrawl.services.reader_state import merge
from lncrawl.utils.time_utils import current_timestamp


class ReaderStateMergeTests(unittest.TestCase):
    def test_positions_merge_novel_by_novel_latest_read_wins(self) -> None:
        stored = {"pos": {"a": {"id": "c1", "ts": 100}, "b": {"id": "c9", "ts": 500}}}
        incoming = {"pos": {"a": {"id": "c2", "ts": 200}, "b": {"id": "c3", "ts": 300}}}
        out = merge(stored, incoming)
        self.assertEqual(out["pos"]["a"]["id"], "c2")  # read later on this device
        self.assertEqual(out["pos"]["b"]["id"], "c9")  # read later on the other one

    def test_positions_from_both_devices_are_kept(self) -> None:
        out = merge({"pos": {"phone": {"ts": 1}}}, {"pos": {"pc": {"ts": 2}}})
        self.assertEqual(set(out["pos"]), {"phone", "pc"})

    def test_whole_sections_go_to_the_last_change(self) -> None:
        stored = {"favs": {"data": ["a", "b"], "ts": 100}, "views": {"data": {"x": {}}, "ts": 900}}
        incoming = {"favs": {"data": ["a"], "ts": 200}, "views": {"data": {}, "ts": 50}}
        out = merge(stored, incoming)
        self.assertEqual(out["favs"]["data"], ["a"])  # the removal made later wins
        self.assertEqual(out["views"]["data"], {"x": {}})  # an older copy does not

    def test_favorites_merge_item_by_item(self) -> None:
        # the phone removed "a" at 300; the PC added "b" at 200 while offline
        phone = {"favitems": {"a": {"on": False, "ts": 300}, "c": {"on": True, "ts": 50}}}
        pc = {"favitems": {"a": {"on": True, "ts": 100}, "b": {"on": True, "ts": 200}}}
        out = merge(phone, pc)["favitems"]
        self.assertFalse(out["a"]["on"])  # the later removal holds
        self.assertTrue(out["b"]["on"])  # the PC's addition is not lost
        self.assertTrue(out["c"]["on"])

    def test_stats_from_two_devices_both_kept(self) -> None:
        out = merge(
            {"stats": {"phone|2026-11-01": {"chapters": 3, "ts": 1}}},
            {"stats": {"pc|2026-11-01": {"chapters": 5, "ts": 2}}},
        )
        self.assertEqual(sorted(out["stats"]), ["pc|2026-11-01", "phone|2026-11-01"])

    def test_a_device_with_its_clock_ahead_blocks_nobody(self) -> None:
        now, year = current_timestamp(), 365 * 24 * 3600 * 1000
        ahead = {"pos": {"a": {"id": "old", "ts": now + year - 600_000}}}  # read 10 minutes ago
        sent = reader_state.shifted(ahead, -reader_state.skew(now + year))
        stored = merge({"pos": {"a": {"id": "new", "ts": now - 60_000}}}, sent)
        self.assertEqual(stored["pos"]["a"]["id"], "new")
        # and by its own clock it is told of the newer place
        told = reader_state.shifted(stored, reader_state.skew(now + year))
        self.assertGreater(told["pos"]["a"]["ts"], ahead["pos"]["a"]["ts"])
        # one that says nothing of its clock is not believed past now
        capped = merge({}, ahead)["pos"]["a"]["ts"]
        self.assertLessEqual(capped, current_timestamp())
        self.assertEqual(reader_state.skew(now + 5_000), 0)  # the time a message takes

    def test_ignores_malformed_input(self) -> None:
        out = merge({"pos": {"a": "legacy-string"}}, {"pos": None, "favs": "nope", "favitems": []})
        self.assertEqual(out, {"pos": {}})


if __name__ == "__main__":
    unittest.main()
