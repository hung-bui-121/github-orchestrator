import os
import unittest
from unittest import mock

import helpers
from attachment_case import MP4, PNG, AttachmentCase
from orclib import attachments, ghtool, gitrepo, issuebody, media
from orclib.core import OrcError

ASSET = r"https://github\.com/user-attachments/assets/[0-9a-f-]{36}"


def listed(*kinds):
    """Attachments 1, 2, ... of the given kinds; "sheet" is a video with frames."""
    result = []
    for number, kind in enumerate(kinds, 1):
        image = media.Media("a", media.IMAGE, ".png", 1)
        found = image if kind == "image" else media.Media("a", media.VIDEO, ".mp4", 1)
        result.append(attachments.Attachment(number, found, "alt %d" % number, image if kind == "sheet" else None))
    return result


class ComposeTest(unittest.TestCase):
    def compose(self, body, *kinds):
        return issuebody.compose(body, listed(*kinds))

    def test_images_stay_where_they_are_mentioned(self):
        self.assertEqual(self.compose("A ![nút \\] x](file:1), ![]( file:2 ) | b", "image", "image"),
                         "A ![nút \\] x](orc-file-1.png), ![alt 2](orc-file-2.png) | b")

    def test_a_video_gets_a_paragraph_inside_its_list_item(self):
        self.assertEqual(self.compose("1. Bấm ![](file:1) rồi\n   đợi\n2. Xong", "video"),
                         "1. Bấm\n\n   ![alt 1](orc-file-1.mp4)\n\n   rồi\n\n   đợi\n2. Xong")
        self.assertEqual(self.compose("- ![x](file:1)\n- b", "video"), "- Video 1:\n\n  ![x](orc-file-1.mp4)\n\n- b")
        self.assertEqual(self.compose("a\n   ![](file:1) ![](file:2) c\nd", "video", "image"),
                         "a\n\n   ![alt 1](orc-file-1.mp4)\n\n   ![alt 2](orc-file-2.png) c\n\nd")

    def test_the_frames_follow_their_video(self):
        block = "<details>\n<summary>Các khung hình của video</summary>\n\n![Các khung hình: %s](orc-file-1-sheet.png)\n\n" \
                "</details>"
        self.assertEqual(self.compose("a\n![x](file:1)", "sheet"),
                         "a\n\n![x](orc-file-1.mp4)\n\n" + block % "x" + "\n")
        self.assertEqual(self.compose("a\n", "sheet"),
                         "a\n\n## Ảnh và video\n\n![alt 1](orc-file-1.mp4)\n\n" + block % "alt 1" + "\n")

    def test_references_in_code_are_text(self):
        body = "`![](file:9)` ``` ![](file:9) ```\n```\n![](file:1)\n~~~\n````\n![](file:1)\n"
        self.assertEqual(self.compose(body, "image"), body.replace("````\n![](file:1)", "````\n![alt 1](orc-file-1.png)"))

    def test_unknown_reference(self):
        for kinds in ((), ("image",)):
            with self.assertRaises(OrcError) as caught:
                self.compose("![](file:2)", *kinds)
            self.assertEqual(caught.exception.code, "attachment_not_listed")

    def test_every_other_way_to_name_a_file_is_refused(self):
        for body in ("[video](file:1)", "![x](file:1 \"t\")", "![a\nb](file:1)", "a\n![x](\nfile:1)", "![x](<file:1>)",
                     "[![x](file:1)](file:1)", "![x](File:1)"):
            with self.assertRaises(OrcError, msg=body) as caught:
                self.compose(body, "image")
            self.assertEqual((caught.exception.code, caught.exception.details["number"]), ("attachment_reference_invalid", 1))
        self.assertEqual(self.compose("`[x](file:1)` ![](file:1)\n```\n[x](file:1)\n```", "image"),
                         "`[x](file:1)` ![alt 1](orc-file-1.png)\n```\n[x](file:1)\n```")

    def test_a_video_does_not_split_a_table(self):
        frames = "<details>\n<summary>Các khung hình của video</summary>\n\n![Các khung hình: alt 1](orc-file-1-sheet.png)\n\n" \
                 "</details>"
        self.assertEqual(self.compose("a | b\n--|:-:\n![m](file:1) | ![](file:2)\n\n![](file:3)", "sheet", "image", "video"),
                         "a | b\n--|:-:\nm (Video 1) | ![alt 2](orc-file-2.png)\n\n![alt 3](orc-file-3.mp4)\n\n"
                         "## Ảnh và video\n\nVideo 1:\n\n![alt 1](orc-file-1.mp4)\n\n" + frames + "\n")
        self.assertIn("| Video 1 |\n\n## Ảnh", self.compose("| a |\n|---|\n| ![](file:1) |\n", "video"))
        self.assertNotIn("(Video 1)", self.compose("a | ![m](file:1)", "video"))

    def test_alt_text_cannot_break_out(self):
        item = listed("image")[0]._replace(alt="a](http://x) ![b] `<img>")
        self.assertIn("\n![a\\](http://x) \\!\\[b\\] \\`\\<img\\>](orc-file-1.png)\n", issuebody.compose("x", [item]))


class PublishTest(AttachmentCase):
    def test_create_with_any_file_names(self):
        sheet = os.path.join(self.folder, "khung hình.jpg")
        with open(sheet, "wb") as handle:
            handle.write(b"\xff\xd8\xff")
        self.file("ảnh lỗi #1 'nháy' (2) [x].txt")  # the content counts, not the name
        self.file("màn hình#chính.mp4", MP4, sheet=sheet)
        self.file("không nhắc tới.png", alt="Màn hình #2")
        result = self.ok(*self.create_args("Bấm ![nút](file:1)\n![](file:2)\n"))
        self.assertEqual(result["warnings"], [])
        pattern = r"Bấm !\[nút\]\({0}\)\n\n{0}\n\n<details>\n<summary>.*</summary>\n\n!\[Các khung hình: Video 2\]\({0}\)" \
                  r"\n\n</details>\n\n## Ảnh và video\n\n!\[Màn hình #2\]\({0}\)\n".replace("{0}", ASSET)
        self.assertRegex(self.github.issue(1)["body"], "^%s$" % pattern)
        call, = self.github.calls("issue create")
        self.assertEqual([value for value in call["args"] if "nháy" in value or "màn" in value], [])
        self.assertEqual([name for name in os.listdir(gitrepo.tmp_dir(self.repo)) if name.startswith("attach-")], [])
        self.assertTrue(all(os.path.exists(item["path"]) for item in self.files))

    def test_every_video_gets_a_player(self):
        self.file("a.mp4", MP4)
        for content in ("- ![](file:1)", "1. a\n   - ![](file:1)\n2. b", "a ![](file:1) b", "a\n![](file:1)\nb", "không nhắc"):
            number = self.ok(*self.create_args(content))["number"]
            self.assertRegex(self.github.issue(number)["body"], r"(^|\n)\n *%s *(\n\n|\n?$)" % ASSET, content)

    def test_partly_failed_upload(self):
        self.file("a.png")
        self.file("b #2.mp4", MP4, sheet=self.file("sheet.png"))
        self.files.pop(1)
        self.file("c.png", alt="Ba")
        self.uploads_that_work(1)
        result = self.ok(*self.create_args("![một](file:1)\n![hai](file:2)"))
        warning, = result["warnings"]
        self.assertEqual((result["number"], warning["code"], warning["files"], warning["sheets"]),
                         (1, "attachments_failed", [2, 3], [2]))
        self.assertEqual(warning["details"], "could not upload b #2.mp4: size is too large")
        body = self.github.issue(1)["body"]
        self.assertNotIn("](orc-file", body)
        self.assertRegex(body, r"^!\[một\]\(%s\)\n\n\*\(chưa tải lên được: hai\)\*\n" % ASSET)
        self.assertIn("*(chưa tải lên được: Ba)*", body)
        # The rest goes into a comment, which can fail in the same way.
        self.files = self.files[1:]
        result = self.ok("issue", "comment", 1, "--body-file", self.body("Bổ sung"), "--attachments", self.write_list())
        self.assertEqual((result["warnings"][0]["files"], result["warnings"][0]["sheets"]), ([2], [1]))
        comment = self.github.issue(1)["comments"][0]["body"]
        self.assertRegex(comment, "\n\n%s\n\n<details>" % ASSET)
        self.assertNotIn("](orc-file", comment)
        self.assertEqual(len(self.github.calls("issue create")), 1)

    def test_only_the_frames_are_missing(self):
        self.file("sheet.png")
        self.file("a.mp4", MP4, sheet=self.files.pop()["path"])
        self.uploads_that_work(1)
        warning, = self.ok(*self.create_args())["warnings"]
        self.assertEqual((warning["files"], warning["sheets"]), ([], [1]))

    def test_no_file_arrives(self):
        self.file("a.mp4", MP4)
        self.uploads_that_work(0)
        result = self.fails("attachments_not_uploaded", *self.create_args())
        self.assertEqual(result["details"], "could not upload a.mp4: size is too large")
        self.assertEqual(self.github.state()["repos"][helpers.REPOSITORY]["issues"], {})

    def test_an_upload_fails_and_then_the_answer_gets_lost(self):
        self.file("a.png")
        self.file("b.png")
        self.uploads_that_work(1)
        error = "could not upload ./orc-file-2.png: HTTP 413\nread: connection reset by peer"
        self.github.fail("issue create", error)
        self.fails("creation_unclear", *self.create_args())
        self.github.works_again()
        self.github.fail("issue create", error, done=True)
        result = self.ok(*self.create_args())
        self.assertEqual((self.warning_codes(result), result["warnings"][1]["files"]), (["answer_lost", "attachments_failed"], [2]))
        self.assertNotIn("](orc-file", self.github.issue(1)["body"])

    def test_gh_does_not_take_a_file(self):
        self.file("a.png")
        self.file("b.png")
        self.github.fail("issue create", "./orc-file-2.png: images must be at most 10.0 MB")
        self.fails("gh_failed", *self.create_args())

    def test_dead_links_that_cannot_be_removed(self):
        self.file("a.png")
        self.file("b.png")
        self.uploads_that_work(1)
        self.github.fail("api repos/acme/demo/issues/1", "HTTP 502")
        self.assertEqual(self.warning_codes(self.ok(*self.create_args())), ["attachments_failed", "dead_links_left"])

    def test_a_renewed_login_does_not_create_twice(self):
        self.file("a.png")
        self.file("b.png")
        self.uploads_that_work(1)
        run = ghtool.run_gh

        def run_and_renew(args, *rest):
            result = run(args, *rest)
            if args[:2] == ["issue", "create"]:
                result.err += "HTTP 401: Bad credentials"
                with self.github.edit() as state:
                    state["accounts"]["alice"]["token"] = "gho_secret_new"
            return result

        with mock.patch("orclib.account.run_gh", run_and_renew):
            self.assertIn("attachments_failed", self.warning_codes(self.ok(*self.create_args())))
        self.assertEqual(len(self.github.calls("issue create")), 1)

    def test_other_errors_keep_their_meaning(self):
        self.file("a.png")
        with self.github.edit_repo() as repo:
            repo["labels"].remove("bug")
        self.assertEqual(self.fails("label_missing", *self.create_args())["label"], "bug")


class SvgTest(AttachmentCase):
    """The text in an SVG file is published like the text of the issue."""

    def test_secrets_in_a_drawing(self):
        self.file("a.png")
        self.file("sơ đồ.svg", ("<svg>\n<text>m&#x1ead;t khẩu: Abc@123</text>" + " " * 300 + "\n</svg>").encode("utf-8"))
        finding, = self.fails("possible_secrets", *self.create_args())["findings"]
        self.assertEqual((finding["where"], finding["line"], finding["text"]), ("file 2: sơ đồ.svg", 2, "<text>****"))
        self.assertEqual(self.github.calls("issue"), [])
        self.ok(*self.create_args() + ("--confirm-secrets",))
        self.file("b.svg", ("<svg>" + "x" * 500 + " ghp_" + "a1B2" * 9 + "</svg>").encode("utf-8"))
        finding = self.fails("secret_found", *self.create_args() + ("--confirm-secrets",))["findings"][1]
        self.assertIn("****</svg>", finding["text"])

    def test_the_frames_of_a_video(self):
        self.file("sheet.svg", b"<svg>pass: hunter</svg>")
        self.file("a.mp4", MP4, sheet=self.files.pop()["path"])
        self.assertEqual(self.fails("possible_secrets", *self.create_args())["findings"][0]["where"], "file 1: sheet.svg")


class RefusedTest(AttachmentCase):
    def refused(self, error, *args):
        result = self.fails(error, *(args or self.create_args()))
        self.assertEqual(self.github.calls("issue"), [])
        return result

    def test_files_that_github_would_not_show(self):
        self.file("ok.png")
        self.file("chữ.png", b"text")
        self.assertEqual(self.refused("file_type_not_supported")["file"], "chữ.png")
        self.files = [{"path": self.folder + "/nope.png"}]
        self.refused("file_not_readable")
        self.file("rỗng.png", b"")
        self.files.pop(0)
        self.refused("file_empty")

    def test_the_list_itself(self):
        image = self.file("a.png")
        command = self.create_args()
        for data in ([], {}, {"files": {}}, {"files": ["a"]}, {"files": [{"path": " "}]}, {"files": [{"path": image, "alt": 1}]},
                     {"files": [{"path": image, "sheet": image}]}):
            self.write_list(data)
            self.refused("attachments_invalid", *command)
        helpers.write_file(self.folder, "files.json", "{")
        self.refused("attachments_invalid", *command)
        self.file("a.mp4", MP4, sheet=image)
        self.files = self.files[1:] * 26
        self.assertEqual(self.refused("too_many_attachments")["count"], 52)

    def test_a_sheet_must_be_an_image(self):
        self.file("a.mp4", MP4, sheet=self.file("b.mp4", MP4))
        self.files = self.files[1:]
        self.refused("attachments_invalid")

    def test_references_need_a_file(self):
        self.file("a.png")
        self.refused("attachment_not_listed", *self.create_args("![](file:2)"))
        self.refused("attachment_not_listed", "issue", "comment", 1, "--body-file", self.body("![](file:1)"))


if __name__ == "__main__":
    unittest.main()
