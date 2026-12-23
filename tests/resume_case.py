"""Base class for the tests of a delivery that was interrupted."""

from unittest import mock

from delivery_case import DeliveryTestCase


class Crash(BaseException):
    """Not an Exception: nothing in the plugin may catch it, like a killed process."""


class ResumeTestCase(DeliveryTestCase):
    def prepare(self):
        self.configure()
        self.begin()
        self.change()

    def crash_in(self, module, name):
        with mock.patch.object(module, name, side_effect=Crash):
            with self.assertRaises(Crash):
                self.orc("submit", "deliver")

    def assert_landed_once(self, later=()):
        result = self.ok("submit", "deliver")
        self.assertEqual(self.remote_log(), list(later) + ["feat: #12 Thêm nút", "Config", "Initial"])
        self.assertEqual((result["commit"], result["branch_deleted"]),
                         (self.remote_git("rev-parse", "main~%d" % len(later)), True))
        issue = self.github.issue(12)
        self.assertEqual((issue["state"], len(issue["comments"]), self.github.labels_of(12)), ("CLOSED", 1, ["enhancement"]))
        self.assertEqual(self.git("branch", "--show-current"), "main")
        return result
