import os
import sys
import unittest

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))

from orclib import rules  # noqa: E402


def rule_file(*sections, **frontmatter):
    head = ["---", "version: 1"] + ["%s: %s" % item for item in frontmatter.items()] + ["---", ""]
    return "\n".join(head + ["## %s\n%s\n" % section for section in sections])


def problem_lines(parsed):
    return [problem["line"] for problem in parsed["problems"]]


def ids(items):
    return [rule["id"] for rule in items]


class ParseRuleFileTests(unittest.TestCase):
    def test_frontmatter_and_rules(self):
        parsed = rules.parse_rule_file("\n".join([
            "---", "version: 1", "# a comment", "extends: [unity-csharp, 'python']", "ignore: gen/**, `*.bak`  # note",
            "disable: [X]", "---", "Preamble, ignored.", "", "## APP-NO-SYNC-IO [Blocker] Không đọc file đồng bộ", "",
            "paths: [src/**/*.ts, \"tools/*.ts\"]", "Body line.", "", "### a sub heading is body text", "```python",
            "## a comment inside a fence", "```", "##not-a-heading", "", "## APP-2 [minor] Khác", "No paths here.", ""]),
            "project")
        self.assertEqual(parsed["problems"], [])
        self.assertEqual((parsed["extends"], parsed["ignore"], parsed["unknown_keys"]),
                         (["unity-csharp", "python"], ["gen/**", "*.bak"], ["disable"]))
        first, second = parsed["rules"]
        self.assertEqual((first["id"], first["severity"], first["title"], first["paths"], first["line"]),
                         ("APP-NO-SYNC-IO", "blocker", "Không đọc file đồng bộ", ["src/**/*.ts", "tools/*.ts"], 10))
        self.assertTrue(first["body"].startswith("Body line."))
        self.assertIn("## a comment inside a fence", first["body"])
        self.assertIn("##not-a-heading", first["body"])
        self.assertEqual((second["paths"], second["explicit_paths"], second["body"]), (["**"], False, "No paths here."))

    def test_bom_and_line_endings(self):
        for newline in ("\n", "\r\n", "\r"):
            text = chr(0xFEFF) + newline.join(["# T", "", "## A-B [major] X", "body", ""])
            parsed = rules.parse_rule_file(text, "project")
            self.assertEqual((parsed["problems"], ids(parsed["rules"]), parsed["rules"][0]["line"]), ([], ["A-B"], 3))

    def test_problems_with_line_numbers(self):
        parsed = rules.parse_rule_file("\n".join([
            "---", "version: 2", "ignore: a//b", "ignore: x", "just text", "extends: Unity", "---", "## Overview",
            "## app-a [major] lower case", "## A_B [minor] underscore", "## GOOD [critical] bad severity",
            "## DUP [major] first", "## DUP [minor] second", "## GLOB [minor] bad glob", "paths: ../x", "```", "open"]),
            "project")
        self.assertEqual(problem_lines(parsed), [2, 3, 4, 5, 6, 8, 9, 10, 11, 13, 15, 16])
        self.assertIn("đã có ở dòng 12", parsed["problems"][9]["message"])

    def test_broken_or_oversized_files(self):
        parsed = rules.parse_rule_file("---\nversion: 1\n## A [major] x\n", "project")
        self.assertEqual((problem_lines(parsed), parsed["rules"]), ([1], []))
        self.assertEqual(problem_lines(rules.parse_rule_file("x" * (rules.PROJECT_RULES_MAX_CHARS + 1), "project")), [1])

    def test_only_projects_may_declare_blockers(self):
        text = "## A [blocker] x\nbody\n"
        self.assertEqual(problem_lines(rules.parse_rule_file(text, "base")), [1])
        self.assertEqual(problem_lines(rules.parse_rule_file(text, "project")), [])


class ShippedFileTests(unittest.TestCase):
    def test_shipped_rules_are_valid(self):
        shipped = rules.load_shipped()
        self.assertEqual(sorted(shipped["profiles"]), sorted(rules.SHIPPED_PROFILES))
        layers = [("base", shipped["base"])] + [("profile:" + n, t) for n, t in shipped["profiles"].items()]
        seen = []
        for layer, text in layers:
            parsed = rules.parse_rule_file(text, layer)
            self.assertEqual((parsed["problems"], parsed["unknown_keys"]), ([], []), layer)
            self.assertGreaterEqual(len(parsed["rules"]), 4, layer)
            seen.extend(ids(parsed["rules"]))
        self.assertEqual(len(seen), len(set(seen)))
        everything = rules.build_effective_rules(dict(shipped, project=None), {n: [""] for n in shipped["profiles"]})
        self.assertEqual(rules.select_rules(everything["rules"], ["a.py", "a.cs", "a.js"], 40 * 1000)[1], [])

    def test_template_is_valid_and_its_example_works(self):
        with open(os.path.join(PLUGIN, "templates", "review-rules.md"), encoding="utf-8") as handle:
            text = handle.read()
        parsed = rules.parse_rule_file(text, "project")
        self.assertEqual((parsed["problems"], parsed["rules"], parsed["unknown_keys"]), ([], [], []))
        example = rules.parse_rule_file(text.split("````text\n")[1].split("````")[0], "project")
        self.assertEqual((example["problems"], ids(example["rules"])), ([], ["APP-NO-SYNC-IO"]))

    def test_a_broken_shipped_file_is_a_bug(self):
        with self.assertRaisesRegex(ValueError, "web.md, line 1"):
            rules.build_effective_rules({"base": "", "profiles": {"web": "## W [oops] x\n"}, "project": None},
                                        {"web": [""]})


class LayerTests(unittest.TestCase):
    TEXTS = {"base": rule_file(("BASE-A [major] a", "a"), ("BASE-B [minor] b", "b")),
             "profiles": {"unity-csharp": rule_file(("UNITY-A [major] u", "paths: **/*.cs\n\nx"), ignore="[**/*.prefab]"),
                          "web": rule_file(("WEB-A [minor] w", "paths: *.js\n\nx"))}}

    def build(self, project, detected):
        effective = rules.build_effective_rules(dict(self.TEXTS, project=project), detected)
        return effective, [(rule["id"], rule["severity"], rule["layer"]) for rule in effective["rules"]]

    def test_detected_profile_without_project_file(self):
        effective, found = self.build(None, {"unity-csharp": ["Game"]})
        self.assertEqual(found, [("BASE-A", "major", "base"), ("UNITY-A", "major", "profile:unity-csharp"),
                                 ("BASE-B", "minor", "base")])
        self.assertEqual(effective["project_rules"], {"status": "absent", "problems": [], "unknown_keys": []})
        self.assertEqual(effective["ignore"], [{"glob": "**/*.prefab", "roots": ["Game"],
                                                "source": "profile:unity-csharp"}])

    def test_project_overrides_extends_and_ignores(self):
        project = rule_file(("BASE-B [blocker] stricter", "x"), ("APP-NEW [minor] new", "x"),
                            extends="[web, unity-csharp, nope]", ignore="docs/**")
        effective, found = self.build(project, {"unity-csharp": ["Game"]})
        self.assertEqual(found, [("BASE-B", "blocker", "project"), ("BASE-A", "major", "base"),
                                 ("UNITY-A", "major", "profile:unity-csharp"), ("WEB-A", "minor", "profile:web"),
                                 ("APP-NEW", "minor", "project")])
        self.assertEqual(effective["profiles"], [{"name": "unity-csharp", "roots": ["", "Game"], "source": "both"},
                                                 {"name": "web", "roots": [""], "source": "extends"}])
        self.assertEqual((effective["unknown_profiles"], effective["project_rules"]["status"]), (["nope"], "applied"))

    def test_an_invalid_project_file_is_skipped_entirely(self):
        project = rule_file(("APP-STOP [blocker] x", "x"), ("APP-BAD [fatal] x", "x"), extends="web", ignore="docs/**")
        effective, found = self.build(project, {})
        self.assertEqual([rule_id for rule_id, _, _ in found], ["BASE-A", "BASE-B"])
        self.assertEqual((effective["project_rules"]["status"], effective["ignore"], effective["profiles"]),
                         ("invalid", [], []))
        warnings = rules.rule_warnings(effective, "main", [], [], False)
        self.assertEqual([warning["code"] for warning in warnings], ["project_rules_invalid"])

    def test_detect_profiles(self):
        repo = ["package.json", "web/package.json", "api/requirements-dev.txt", "other/setup.py",
                "client/game/ProjectSettings/ProjectVersion.txt", "MyProjectSettings/ProjectVersion.txt"]
        self.assertEqual(rules.detect_profiles(repo, ["api/src/a.py", "client/game/Assets/A.cs"]),
                         {"python": ["api"], "unity-csharp": ["client/game"], "web": [""]})
        self.assertEqual(rules.detect_profiles([], ["new/pyproject.toml"]), {"python": ["new"]})


class GlobTests(unittest.TestCase):
    def test_semantics(self):
        for glob, matching, other in (
                ("**/*.cs", ["A.cs", "a/b/C.cs"], ["A.csx", "a/b.cs/x"]),
                ("*.cs", ["A.cs", "a/b/C.cs"], ["A.txt"]),
                ("src/**", ["src/x", "src/a/b"], ["src", "x/src/y"]),
                ("src/**/test/*.ts", ["src/test/a.ts", "src/a/b/test/c.ts"], ["test/a.ts"]),
                ("**", ["a", "a/b/c"], []), ("./docs/", ["docs/x.md"], ["docs"]),
                ("a?c/[x]**.txt", ["abc/[x].txt", "abc/[x]yz.txt"], ["abc/x.txt", "a/c/[x].txt"])):
            for path in matching:
                self.assertTrue(rules.glob_regex(glob).match(path), (glob, path))
            for path in other:
                self.assertFalse(rules.glob_regex(glob).match(path), (glob, path))

    def test_invalid_globs(self):
        for glob in ("", "   ", "a//b", "../x", "a/./b", "a\0b"):
            with self.assertRaises(ValueError, msg=glob):
                rules.normalize_glob(glob)

    def test_roots(self):
        rule = {"paths": ["src/**"], "roots": ["game"]}
        self.assertTrue(rules.rule_applies(rule, "game/src/a.ts"))
        self.assertFalse(rules.rule_applies(rule, "src/a.ts"))
        self.assertFalse(rules.rule_applies(rule, "game2/src/a.ts"))


class SelectionTests(unittest.TestCase):
    def rule(self, rule_id, severity, paths=None, body="x", layer="project"):
        return {"id": rule_id, "severity": severity, "title": "t", "paths": paths or ["**"],
                "explicit_paths": paths is not None, "roots": [""], "layer": layer, "body": body}

    def test_split_ignored(self):
        ignore = [{"glob": "**/*.prefab", "roots": ["Game"], "source": "profile:unity-csharp"},
                  {"glob": "Game/Old/**", "roots": [""], "source": "project"}]
        paths = ["Game/A.prefab", "Game/Old/B.prefab", "Game/C.cs", "D.prefab"]
        naming = [self.rule("APP-PREFAB", "blocker", ["**/*.prefab"])]
        self.assertEqual(rules.split_ignored(paths, ignore, naming),
                         (["Game/A.prefab", "Game/C.cs", "D.prefab"], ["Game/Old/B.prefab"]))
        for not_naming in ([self.rule("APP-ALL", "blocker")], [self.rule("B", "major", ["**/*.prefab"], layer="base")]):
            self.assertEqual(rules.split_ignored(paths, ignore, not_naming)[1], ["Game/A.prefab", "Game/Old/B.prefab"])

    def test_unmatched_project_rules(self):
        candidates = [self.rule("WRONG", "blocker", ["src/**/*.ts"]), self.rule("RIGHT", "blocker", ["**/src/**/*.ts"]),
                      self.rule("B", "major", ["nothing/**"], layer="base")]
        files = ["client/src/a.ts", "README.md"]
        self.assertEqual(ids(rules.unmatched_project_rules(candidates, [], files)), ["WRONG"])
        own_ignore = [{"glob": "**/src/**", "roots": [""], "source": "project"}]
        self.assertEqual(ids(rules.unmatched_project_rules(candidates, own_ignore, files)), ["WRONG", "RIGHT"])

    def test_the_cap_keeps_blockers_and_drops_minor_first(self):
        candidates = [self.rule("STOP", "blocker", body="x" * 300), self.rule("MAJ", "major", body="y" * 100),
                      self.rule("MIN", "minor", body="z" * 100), self.rule("MIN-B", "minor", body="z")]
        kept, dropped = rules.select_rules(candidates, ["a"], 200)
        self.assertEqual((ids(kept), dropped), (["STOP"], ["MAJ", "MIN", "MIN-B"]))
        cap = sum(len(rules.render_rule(rule)) + 1 for rule in candidates[:2])
        kept, dropped = rules.select_rules(candidates, ["a"], cap)
        self.assertEqual((ids(kept), dropped), (["STOP", "MAJ"], ["MIN", "MIN-B"]))
        self.assertEqual(rules.select_rules([self.rule("TS", "major", ["*.ts"])], ["a.py"], 9999), ([], []))


if __name__ == "__main__":
    unittest.main()
