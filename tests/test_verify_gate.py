"""Whether a project has anything verified is answered on this computer, for whatever is read again and again: the list of
the question page, and a look at one issue. A full clone reads the settings it fetched last; a clone that has no such copy (a
lite one, or one that does not know its default branch) asks GitHub only with the mark that `env check` leaves in a project that
verifies. A project that verifies nothing costs no call."""

import json
import unittest

import helpers
from delivery_case import DeliveryTestCase
from inbox_case import Clock
from orclib import account, clonestate, config, verification
from orclib.inboxlib import verifywork
from orclib.inboxlib.validation import validate_verify_list
from orclib.inboxlib.verifylist import REFRESH_SECONDS, RETRY_SECONDS, VerifyList

VERIFY_BUGS = {"issue": {"verify": ["bug"]}}
SETTINGS = "api repos/{owner}/{repo}/contents/" + config.CONFIG_PATH  # how a lite clone reads them
NOTHING = {"enabled": False, "login": None, "can_write": True, "issues": [], "truncated": False}


class GateCase(object):
    def page_list(self):
        account.forget()
        clonestate.forget()
        verification.forget()
        return verification.list_for_page(self.repo)

    def numbers(self):
        found = self.page_list()
        return found["enabled"], [row["number"] for row in found["issues"]]

    def asked(self, look):
        """(what `look` returns, the first words of the gh calls it made). Not the one for the version of gh, which a
        process makes once."""
        before = len(self.github.calls())
        found = look()
        return found, [" ".join(call["args"][:2]) for call in self.github.calls()[before:] if call["args"] != ["--version"]]

    def mark(self):
        return self.git("config", "--local", "--get", "--default", "", verification.RULE_KEY)


class FullCloneTest(GateCase, DeliveryTestCase):
    """As `git clone` leaves it: it knows the default branch, and has the settings of the project as it fetched them."""

    def prepare(self):
        self.github.add_issue(1, title="Một", labels=["bug", "status:needs-verify"])
        self.git("remote", "set-head", "origin", "main")

    def test_a_project_that_verifies_needs_no_mark(self):
        self.configure(**VERIFY_BUGS)
        self.git("fetch", "--quiet")
        self.push_upstream({"later.txt": "x\n"})
        seen = self.git("rev-parse", "origin/main")
        found, calls = self.asked(self.numbers)
        self.assertEqual((found, calls, self.mark()), ((True, [1]), ["auth status", "auth token", "api graphql"], ""))
        self.assertEqual(self.git("rev-parse", "origin/main"), seen)  # nothing is fetched for it

    def test_a_project_that_verifies_nothing_costs_no_call(self):
        self.configure()
        self.git("fetch", "--quiet")
        self.push_upstream({"later.txt": "x\n"})
        seen = self.git("rev-parse", "origin/main")
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))
        self.note_rule()  # it verified once
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))
        self.assertEqual(self.git("rev-parse", "origin/main"), seen)

    def test_settings_that_cannot_be_read_verify_nothing(self):
        self.push_upstream({config.CONFIG_PATH: "{not json"})
        self.git("fetch", "--quiet")
        self.note_rule()
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))

    def test_what_was_fetched_last_counts(self):
        """The project begins to verify: the list is there after the first command of this clone that fetches."""
        self.configure(**VERIFY_BUGS)
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))
        self.ok("env", "check")
        self.assertEqual(self.numbers(), (True, [1]))


class NoDefaultBranchTest(GateCase, DeliveryTestCase):
    """A clone that cannot tell which branch is the default one has nothing to read the settings from."""

    def prepare(self):
        self.configure(**VERIFY_BUGS)
        self.github.add_issue(1, title="Một", labels=["bug", "status:needs-verify"])

    def test_without_the_mark_nothing_is_asked(self):
        self.assertEqual(self.git("for-each-ref", "refs/remotes/origin/HEAD"), "")  # a fetch of a newer git would make it
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))

    def test_with_the_mark_the_settings_are_read_from_github(self):
        self.note_rule()
        found, calls = self.asked(self.numbers)
        self.assertEqual((found, calls[-1], "repo view" in calls), ((True, [1]), "api graphql", True))


class LiteCloneTest(GateCase, helpers.EmptyFolderTestCase):
    def setUp(self):
        super().setUp()
        self.push_upstream({config.CONFIG_PATH: json.dumps(dict({"version": 1}, **VERIFY_BUGS))})
        self.github.add_issue(1, title="Một", labels=["bug", "status:needs-verify"])
        self.github.add_issue(2, labels=["bug", "status:in-review"])
        self.github.add_issue(3, labels=["bug", "status:in-progress"])
        self.make_lite()

    def test_without_the_mark_nothing_is_asked(self):
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))

    def test_with_the_mark_the_settings_are_read_and_then_the_list(self):
        self.note_rule()
        found, calls = self.asked(self.numbers)
        self.assertEqual((found, calls[-2:]), ((True, [1]), [SETTINGS, "api graphql"]))

    def test_a_look_at_one_issue_reads_no_settings_without_the_mark(self):
        for number, status in ((2, "in-review"), (3, "in-progress")):
            self.assertEqual(self.ok("issue", "get", number)["issue"]["status"], status)
        self.assertEqual((self.github.calls(SETTINGS), self.github.calls("api graphql")), ([], []))
        self.note_rule()
        self.ok("issue", "get", 3)
        self.assertEqual((len(self.github.calls(SETTINGS)), len(self.github.calls("api graphql"))), (1, 1))

    def test_the_list_comes_a_minute_after_a_first_session_began(self):
        """`inbox start` runs before `env check`: the first answer is that nothing is verified here, the mark comes after
        it, and the server asks a carrier again soon. What the carrier of an `inbox wait` does is done here by hand."""
        clock = Clock()
        listed = VerifyList(clock, lambda: 5000.0)

        def carry():
            account.forget()
            clonestate.forget()
            verification.forget()
            return listed.save(validate_verify_list(verifywork.read_list(self.repo)))
        self.assertTrue(listed.wants_refresh())  # `inbox start`
        self.assertEqual((self.asked(carry), listed.shown(False)), ((False, []), None))
        self.assertEqual(self.warning_codes(self.ok("env", "check")), ["verify_rule_changed"])
        clock.now += RETRY_SECONDS - 1
        self.assertIsNone(listed.next_job("w"))
        clock.now += 1
        self.assertEqual(listed.next_job("w"), {"refresh": True, "press": None})
        self.assertTrue(carry())
        self.assertEqual([row["number"] for row in listed.shown(False)["issues"]], [1])
        clock.now += REFRESH_SECONDS - 1
        self.assertIsNone(listed.next_job("w"))


class EnvCheckTest(GateCase, DeliveryTestCase):
    """`env check` keeps the mark in step with the project: a clone of a project that stopped verifying stops asking."""

    def news(self):
        result = self.ok("env", "check")
        return [item["code"] for item in result["warnings"] if item["code"] == "verify_rule_changed"], \
            [item["code"] for item in result["problems"]]

    def test_the_mark_follows_the_project(self):
        self.configure(**VERIFY_BUGS)
        self.assertEqual((self.news(), self.mark()), ((["verify_rule_changed"], []), verification.RULE))
        self.assertEqual((self.news(), self.mark()), (([], []), verification.RULE))  # said once
        self.push_upstream({config.CONFIG_PATH: "{not json"})
        self.assertEqual((self.news(), self.mark()), (([], ["config_invalid"]), verification.RULE))  # nobody knows: kept
        self.configure()
        self.assertEqual((self.news(), self.mark()), (([], []), ""))
        self.assertEqual(self.asked(self.page_list), (NOTHING, []))
        self.configure(**VERIFY_BUGS)
        self.assertEqual((self.news(), self.mark()), ((["verify_rule_changed"], []), verification.RULE))  # and once more

    def test_nothing_is_written_in_a_project_that_never_verified(self):
        self.configure()
        config_file = helpers.read_file(self.repo, ".git/config")
        self.assertEqual((self.news(), helpers.read_file(self.repo, ".git/config")), (([], []), config_file))


if __name__ == "__main__":
    unittest.main()
