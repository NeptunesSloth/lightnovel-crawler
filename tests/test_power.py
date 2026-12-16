import unittest
from unittest import mock

from lncrawl.services import power


class PowerTests(unittest.TestCase):
    def test_low_only_on_battery(self) -> None:
        self.assertTrue(power.is_low((True, 5)))
        self.assertFalse(power.is_low((False, 5)))  # plugged in
        self.assertFalse(power.is_low((True, 50)))
        self.assertFalse(power.is_low(None))  # a desktop: no battery

    def test_on_battery(self) -> None:
        with mock.patch.object(power, "battery", return_value=(True, 80)):
            self.assertTrue(power.on_battery())
        with mock.patch.object(power, "battery", return_value=None):
            self.assertFalse(power.on_battery())

    def test_reading_the_battery_never_fails(self) -> None:
        found = power.battery()
        self.assertTrue(found is None or isinstance(found[1], int))


if __name__ == "__main__":
    unittest.main()
