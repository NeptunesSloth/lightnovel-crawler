"""Repros for lncrawl/services/nsfw_pin.py and lncrawl/services/offline.py."""

import threading
import unittest

from lncrawl.services import nsfw_pin, offline


class PinLockout(unittest.TestCase):
    def test_parallel_guesses_get_more_than_five_tries(self) -> None:
        saved = nsfw_pin.hashed("7391")
        guesses = [f"{n:04d}" for n in range(30)] + ["7391"]  # the right one among 31 parallel
        start = threading.Barrier(len(guesses))
        results = {}

        def guess(pin: str) -> None:
            start.wait()
            results[pin] = nsfw_pin.check("kid", saved, pin)

        threads = [threading.Thread(target=guess, args=(g,)) for g in guesses]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        tries = nsfw_pin._wrong.get("kid", (0, 0))[0]
        print("wrong tries counted:", tries, "| right PIN accepted:", results["7391"])
        # five wrong tries lock it: no more than 5 guesses may be checked in a window
        self.assertLessEqual(tries, nsfw_pin.TRIES)


class OfflineMapped(unittest.TestCase):
    def test_ipv4_mapped_public_address_is_not_local(self) -> None:
        self.assertFalse(offline.is_local("::ffff:8.8.8.8"))


if __name__ == "__main__":
    unittest.main()
