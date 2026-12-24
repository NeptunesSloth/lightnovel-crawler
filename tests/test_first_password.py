"""The password every install starts with opens nothing from another machine."""

from types import SimpleNamespace
import unittest
from unittest import mock

from lncrawl.exceptions import ServerError
from lncrawl.server import first_password, security


class FirstPasswordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.users = mock.Mock()
        self.fake = SimpleNamespace(
            config=SimpleNamespace(
                app=SimpleNamespace(admin_password="admin", admin_email="admin")
            ),
            users=self.users,
        )
        for module in (first_password, security):
            patcher = mock.patch.object(module, "ctx", self.fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def request(self, host: str) -> SimpleNamespace:
        return SimpleNamespace(client=SimpleNamespace(host=host))

    def test_only_this_computer_may_use_the_built_in_password(self) -> None:
        admin = SimpleNamespace(email="admin")
        for host in ("127.0.0.1", "::1"):
            security.refuse_default_admin(admin, self.request(host))
        for host in ("192.168.1.20", "172.17.0.1", "8.8.8.8", "testclient"):
            with self.assertRaises(ServerError):
                security.refuse_default_admin(admin, self.request(host))
        # someone else's account is not the built-in one
        security.refuse_default_admin(SimpleNamespace(email="ann"), self.request("192.168.1.20"))

    def test_a_chosen_password_works_from_anywhere(self) -> None:
        self.fake.config.app.admin_password = "a-real-one"
        security.refuse_default_admin(SimpleNamespace(email="admin"), self.request("192.168.1.20"))

    def test_choosing_once(self) -> None:
        for bad in ("short", "admin", "", "x" * 5000):
            with self.assertRaises(ServerError):
                first_password.choose(self.request("192.168.1.20"), password=bad)
        self.users.setup_admin.assert_not_called()
        self.users.setup_admin.side_effect = ValueError("cannot be hashed")
        with self.assertRaises(ValueError):
            first_password.choose(self.request("192.168.1.20"), password="a-real-one")
        self.assertEqual(self.fake.config.app.admin_password, "admin")  # not kept
        self.users.setup_admin.reset_mock(side_effect=True)
        first_password.choose(self.request("192.168.1.20"), password="a-real-one")
        self.assertEqual(self.fake.config.app.admin_password, "a-real-one")
        self.users.setup_admin.assert_called_once()
        with self.assertRaises(ServerError):  # chosen: the page is closed
            first_password.choose(self.request("192.168.1.20"), password="another-one")
        self.assertEqual(self.fake.config.app.admin_password, "a-real-one")


if __name__ == "__main__":
    unittest.main()
