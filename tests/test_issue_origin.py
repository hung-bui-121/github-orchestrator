"""Who reported a bug: a person, or an agent that noticed it by itself (label `origin:agent`). Unmarked means a person."""

import unittest

import helpers
from orclib import text

AGENT = text.ORIGIN_AGENT_LABEL


class OriginTest(helpers.RepoTestCase):
    def body(self):
        helpers.write_file(self.folder, "body.md", "Nội dung\n")
        return self.folder + "/body.md"

    def create(self, *options, kind="bug"):
        return ["issue", "create", "--kind", kind, "--title", "A", "--body-file", self.body()] + list(options)

    def test_a_bug_is_a_persons_unless_it_says_so(self):
        for options in ((), ("--origin", "person")):
            before = len(self.github.calls())
            result = self.ok(*self.create(*options))
            self.assertEqual((result["origin"], self.github.labels_of(result["number"])), ("person", ["bug"]))
            # Not a call more than 0.6 made, and not a word more in it.
            self.assertEqual([" ".join(call["args"]) for call in self.github.calls()[before:] if call["args"][0] == "issue"],
                             ["issue create --title A --label bug --body-file -"])
        self.assertEqual(self.github.calls("label create"), [])

    def test_the_label_of_an_agent_is_created_when_it_is_first_needed(self):
        result = self.ok(*self.create("--origin", "agent", "--severity", "minor"))
        self.assertEqual((result["origin"], self.github.labels_of(1)), ("agent", ["bug", AGENT, "severity:minor"]))
        created, = self.github.calls("label create")
        self.assertEqual(created["args"][:3], ["label", "create", AGENT])
        self.assertEqual(len(self.github.calls("issue create")), 2)  # refused for the label, then created
        self.ok(*self.create("--origin", "agent"))
        self.assertEqual((len(self.github.calls("label create")), len(self.github.calls("issue create"))), (1, 3))
        self.assertEqual(len(self.github.state()["repos"][helpers.REPOSITORY]["issues"]), 2)

    def test_the_label_cannot_be_created(self):
        self.github.fail("label create", "HTTP 403: Must have admin rights")
        self.fails("origin_label_failed", *self.create("--origin", "agent"))
        self.assertEqual(self.github.state()["repos"][helpers.REPOSITORY]["issues"], {})

    def test_somebody_else_created_the_label_meanwhile(self):
        self.github.fail("label create", "label with name \"origin:agent\" already exists; use `--force` to update")
        self.fails("origin_label_failed", *self.create("--origin", "agent"))  # the fake still lacks it: tried once more, no further
        self.assertEqual(len(self.github.calls("issue create")), 2)
        with self.github.edit_repo() as repo:
            repo["labels"].append(AGENT)
        self.ok(*self.create("--origin", "agent"))
        self.assertEqual(len(self.github.calls("label create")), 1)

    def test_only_a_bug_has_an_origin(self):
        self.fails("usage_error", *self.create("--origin", "agent", kind="feature"))
        self.assertEqual(self.ok(*self.create("--origin", "person", kind="feature"))["origin"], "person")
        self.assertEqual(self.github.calls("label create"), [])

    def test_edit_to_a_person(self):
        with self.github.edit_repo() as repo:
            repo["labels"].append(AGENT)
        self.github.add_issue(1, labels=["bug", AGENT, "status:ready"])
        self.fails("usage_error", "issue", "edit", 1, "--origin", "agent")
        self.assertTrue(self.ok("issue", "edit", 1, "--origin", "person")["changed"])
        self.assertEqual(self.github.labels_of(1), ["bug", "status:ready"])
        self.assertFalse(self.ok("issue", "edit", 1, "--origin", "person")["changed"])

    def test_get_tells_origin_and_reporter(self):
        self.github.add_issue(1, labels=["bug", "Origin:Agent"])
        self.github.add_issue(2, labels=["bug"], author="lan")
        self.github.add_issue(3, labels=["enhancement"])
        issues = [self.ok("issue", "get", number)["issue"] for number in (1, 2, 3)]
        self.assertEqual([(issue["origin"], issue["reporter"]) for issue in issues],
                         [("agent", "alice"), ("person", "lan"), ("person", "alice")])

    def test_only_the_list_of_waiting_bugs_can_be_narrowed_to_mine(self):
        self.fails("usage_error", "issue", "list", "--reported-by-me")
        self.fails("usage_error", "issue", "list", "--status", "ready", "--reported-by-me")


class LiteOriginTest(helpers.EmptyFolderTestCase):
    def test_a_lite_clone_reports_for_people_only(self):
        self.make_lite()
        helpers.write_file(self.folder, "body.md", "Nội dung\n")
        create = ["issue", "create", "--kind", "bug", "--title", "A", "--body-file", self.folder + "/body.md"]
        self.fails("origin_agent_in_lite", *create + ["--origin", "agent"])
        self.assertEqual(self.github.calls("issue create") + self.github.calls("label create"), [])
        self.assertEqual(self.ok(*create)["origin"], "person")


if __name__ == "__main__":
    unittest.main()
