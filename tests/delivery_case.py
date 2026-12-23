"""Base class for the review and submit tests: one branch taken through review, commit and delivery."""

import json
import os
import sys

import helpers
from orclib import config

PYTHON = '"%s"' % sys.executable.replace("\\", "/")


class DeliveryTestCase(helpers.RepoTestCase):
    def configure(self, mode="direct", checks=(), **values):
        """Put a config on the base branch, before the branch of the test is created."""
        data = dict({"version": 1, "base_branch": "main", "delivery": {"mode": mode}, "checks": list(checks)}, **values)
        self.push_upstream({config.CONFIG_PATH: json.dumps(data)}, "Config")
        if data["base_branch"] != "main":  # `base_branch` counts on the default branch, everything else on the base
            self.push_upstream({config.CONFIG_PATH: json.dumps(data)}, "Config", branch=data["base_branch"])

    def begin(self, number=12, title="Thêm nút", kind="enhancement"):
        self.github.add_issue(number, title=title, labels=[kind])
        return self.ok("work", "begin", "--issue", number)["branch"]

    def script(self, name, source):
        """A check command that runs `source`; the script lives outside the repository."""
        helpers.write_file(self.folder, name, source)
        return '%s "%s/%s"' % (PYTHON, self.folder.replace("\\", "/"), name)

    def reply(self, kind, content):
        path = os.path.join(self.folder, "reply-%s.md" % kind)
        helpers.write_file(self.folder, "reply-%s.md" % kind, content)
        return path

    def scope_reply(self, bundle, verdict="PASS", **categories):
        """Reply that calls every file in_scope except those named, e.g. out_of_scope=["a.lock"]."""
        other = {path: category for category, paths in categories.items() for path in paths}
        files = bundle["uncommitted"] + bundle["committed"]
        lines = ["FILES:"] + ["%s: %s" % (other.get(path, "in_scope"), path) for path in files]
        return self.reply("scope", "\n".join(lines + ["", "BUNDLE: " + bundle["bundle_id"], "VERDICT: " + verdict, ""]))

    def code_reply(self, bundle, *finding_lines):
        lines = ["FINDINGS:"] + list(finding_lines) if finding_lines else ["FINDINGS: none"]
        return self.reply("code", "\n".join(lines + ["BUNDLE: " + bundle["bundle_id"], ""]))

    def review(self, *finding_lines, **scope):
        """Bundle plus both replies. Returns the bundle."""
        bundle = self.ok("review", "bundle")
        self.ok("review", "scope", "--result-file", self.scope_reply(bundle, **scope))
        if bundle["code_bundle"]:
            self.ok("review", "code", "--result-file", self.code_reply(bundle, *finding_lines))
        return bundle

    def review_and_commit(self, *options):
        bundle = self.review()
        files = ["--files"] + bundle["uncommitted"] if bundle["uncommitted"] else []
        return self.ok("submit", "commit", *(files + list(options)))

    def change(self, files=None, *options):
        """Write files, review and commit them."""
        for path, content in (files or {"app.txt": "new\n"}).items():
            self.write(path, content)
        return self.review_and_commit(*options)

    # --- GitHub ---

    def remote_git(self, *args):
        return self.git(*args, cwd=self.remote)

    def remote_log(self, branch="main"):
        return self.remote_git("log", "--format=%s", branch).split("\n")

    def remote_branches(self):
        return self.remote_git("for-each-ref", "--format=%(refname:short)", "refs/heads").split("\n")

    def pulls(self):
        return self.github.state()["repos"][helpers.REPOSITORY].get("pulls", [])

    def refuse_pushes(self, message, ref="refs/heads/main"):
        """The remote refuses pushes to `ref` with `message`, the way GitHub words it."""
        source = '#!/bin/sh\nwhile read old new ref; do\nif [ "$ref" = "%s" ]; then\ncat >&2 <<END\n%s\nEND\nexit 1\nfi\n' \
                 'done\n' % (ref, message)
        helpers.write_file(self.remote, "hooks/pre-receive", source)
        os.chmod(os.path.join(self.remote, "hooks", "pre-receive"), 0o755)

    def hook(self, name, source):
        helpers.write_file(self.repo, ".git/hooks/" + name, "#!/bin/sh\n" + source)
        os.chmod(os.path.join(self.repo, ".git", "hooks", name), 0o755)
