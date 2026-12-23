import unittest

from delivery_case import DeliveryTestCase

RULESET = """error: GH013: Repository rule violations found for refs/heads/main.
Review all repository rules at https://github.com/acme/demo/rules?ref=refs%2Fheads%2Fmain
- Changes must be made through a pull request."""
CLASSIC = """error: GH006: Protected branch update failed for refs/heads/main.
error: Changes must be made through a pull request."""
PUSH_PROTECTION = """error: GH013: Repository rule violations found for refs/heads/main.
- GITHUB PUSH PROTECTION
    - Push cannot contain secrets"""


class ProtectionTest(DeliveryTestCase):
    def prepare(self):
        self.configure()
        self.begin()
        self.change()

    def test_refused_by_github(self):
        for message, error in ((RULESET, "base_protected"), (CLASSIC, "base_protected"),
                               (PUSH_PROTECTION, "github_found_secret"),
                               ("error: GH001: Large files detected.", "file_too_large")):
            self.refuse_pushes(message)
            self.assertIn(message.split("\n")[0], self.fails(error, "submit", "deliver")["details"])
        self.assertEqual(self.remote_log()[0], "Config")
        self.assertEqual(self.git("branch", "--show-current"), "feature/12-them-nut")
        self.assertEqual(self.ok("submit", "deliver", "--mode", "pr")["action"], "created")

    def test_administrators_are_not_exempt(self):
        """GitHub would accept these pushes and only mention the bypass."""
        self.github.set_permission("ADMIN")
        cases = [{"required_pull_request_reviews": {}, "required_status_checks": {"contexts": []}},
                 {"restrictions": {"users": [{"login": "bob"}]}}, {"lock_branch": {"enabled": True}}]
        for protection in cases:
            with self.github.edit_repo() as repo:
                repo["protection"] = {"main": protection}
            self.fails("base_protected", "submit", "deliver")
        with self.github.edit_repo() as repo:
            repo["protection"] = {"main": {"allow_force_pushes": {"enabled": False}}}
            repo["rules"] = {"main": [{"type": "non_fast_forward"}, {"type": "pull_request"}]}
        self.fails("base_protected", "submit", "deliver")
        with self.github.edit_repo() as repo:
            repo["rules"] = {"main": [{"type": "non_fast_forward"}, {"type": "deletion"}]}
        self.ok("submit", "deliver")

    def test_free_plan_without_rules(self):
        self.github.fail("api repos/acme/demo/rules", "gh: Upgrade to GitHub Pro or make this repository public to enable "
                         "this feature. (HTTP 403)")
        self.github.set_permission("READ")
        self.fails("no_write_permission", "submit", "deliver")
        self.github.set_permission("WRITE")
        self.ok("submit", "deliver")

    def set_failure(self, command, message):
        with self.github.edit() as state:
            state["failures"] = [{"command": command, "stderr": message, "code": 1, "with": []}]

    def test_what_cannot_be_read_counts_as_protected(self):
        self.github.set_permission("ADMIN")
        with self.github.edit_repo() as repo:
            repo["protection"] = {"main": {"required_pull_request_reviews": {}}}
        limit, forbidden = "gh: API rate limit exceeded for user ID 1. (HTTP 403)", \
            "gh: Resource not accessible by personal access token (HTTP 403)"
        details = "api repos/acme/demo/branches/main/protection"
        for command, message, error in (("api repos", limit, "github_rate_limited"), (details, limit, "github_rate_limited"),
                                        ("api repos", forbidden, "github_forbidden"), (details, forbidden, "base_protected"),
                                        (details, "gh: Not Found (HTTP 404)", "base_protected"),
                                        # GitHub calls the branch protected, but nothing says why.
                                        (details, "gh: Branch not protected (HTTP 404)", "base_protected")):
            self.set_failure(command, message)
            result = self.fails(error, "submit", "deliver")
            self.assertEqual(result.get("rules_readable"), False if error == "base_protected" else None)
        self.assertEqual(self.remote_log()[0], "Config")

    def test_protection_that_a_normal_member_cannot_read(self):
        with self.github.edit_repo() as repo:
            repo["protection"] = {"main": {"allow_force_pushes": {"enabled": False}}}
        self.assertFalse(self.fails("base_protected", "submit", "deliver")["rules_readable"])
        with self.github.edit_repo() as repo:  # only a ruleset, and it does not forbid a plain push
            repo.update(protection={}, rules={"main": [{"type": "deletion"}]})
        self.ok("submit", "deliver")


if __name__ == "__main__":
    unittest.main()
