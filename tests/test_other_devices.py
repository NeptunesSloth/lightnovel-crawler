import importlib
from types import SimpleNamespace
import unittest
from unittest import mock

from lncrawl.exceptions import ServerError

admin = importlib.import_module("lncrawl.server.api.admin")


class OtherDevicesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.users = mock.Mock()
        self.fake = SimpleNamespace(
            config=SimpleNamespace(
                app=SimpleNamespace(admin_password="admin"),
                server=SimpleNamespace(other_devices=False),
            ),
            users=self.users,
        )
        patcher = mock.patch.object(admin, "ctx", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_built_in_password_must_change_first(self) -> None:
        with self.assertRaises(ServerError):
            admin.other_devices_turn(on=True, password="", user=SimpleNamespace())
        with self.assertRaises(ServerError):
            admin.other_devices_turn(on=True, password="short", user=SimpleNamespace())
        self.assertFalse(self.fake.config.server.other_devices)
        got = admin.other_devices_turn(on=True, password="a-real-one", user=SimpleNamespace())
        self.assertTrue(got["on"])
        self.assertFalse(got["weak_password"])
        self.assertEqual(self.fake.config.app.admin_password, "a-real-one")
        self.users.setup_admin.assert_called_once()

    def test_turning_off_needs_nothing(self) -> None:
        self.fake.config.server.other_devices = True
        got = admin.other_devices_turn(on=False, password="", user=SimpleNamespace())
        self.assertFalse(got["on"])


if __name__ == "__main__":
    unittest.main()
