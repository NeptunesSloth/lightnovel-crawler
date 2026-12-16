"""The adult-titles PIN: kept hashed, and locked after five wrong tries."""

import unittest
from unittest.mock import patch

from lncrawl.services import nsfw_pin


class PinTests(unittest.TestCase):
    def setUp(self) -> None:
        nsfw_pin._wrong.clear()

    def test_only_the_right_pin_matches_and_it_is_not_kept_as_it_is(self) -> None:
        saved = nsfw_pin.hashed("1234")
        self.assertNotIn("1234", str(saved))
        self.assertTrue(nsfw_pin.check("u", saved, "1234"))
        self.assertFalse(nsfw_pin.check("u", saved, "4321"))
        self.assertFalse(nsfw_pin.check("u", None, "1234"))

    def test_five_wrong_tries_lock_it_even_against_the_right_pin(self) -> None:
        saved = nsfw_pin.hashed("1234")
        for _ in range(nsfw_pin.TRIES):
            self.assertFalse(nsfw_pin.check("u", saved, "0000"))
        self.assertGreater(nsfw_pin.locked_for("u"), 0)
        self.assertFalse(nsfw_pin.check("u", saved, "1234"))
        self.assertEqual(nsfw_pin.locked_for("other"), 0)
        later = nsfw_pin.time.monotonic() + nsfw_pin.LOCKED_FOR + 1
        with patch.object(nsfw_pin.time, "monotonic", return_value=later):
            self.assertTrue(nsfw_pin.check("u", saved, "1234"))


if __name__ == "__main__":
    unittest.main()
