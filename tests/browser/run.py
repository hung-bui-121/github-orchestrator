"""The question page in a real browser, with the real server and the real commands. Not part of tests/run.py.

    python tests/browser/run.py [test_name ...]

Needs Chrome or Edge (or BROWSER_PATH); it opens no window and takes about a minute. Every test has throwaway git repositories and
a user folder of its own (ORC_HOME); the real page and the real browser profile are never touched, and everything is stopped at the end.
"""
import base64
import json
import os
import subprocess
import sys
import unittest

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
from chrome import Browser, find_browser  # noqa: E402
from inbox_case import CommandCase, wait_until  # noqa: E402
from orclib.inboxlib import client  # noqa: E402

A_AND_B = [{"label": "Lưu tạm trên máy", "description": "Làm thêm nửa ngày", "recommended": True}, {"label": "Đánh lại từ đầu"}]
WORKER = {"text": "Rớt mạng thì giữ kết quả thế nào?", "issue": 12, "worker": 12, "options": A_AND_B,
          "holds": [{"issue": 12, "title": "Lưu tiến trình"}, {"issue": 14, "title": "Màn hình thua"}]}
FORM = {"kind": "report", "text": "Báo lỗi", "submit": "Gửi cho Claude soạn", "files": {"max": 3}, "fields": [
    {"name": "what", "label": "Chuyện gì xảy ra?", "type": "lines", "required": True},
    {"name": "environment", "label": "Thiết bị", "type": "text", "value": "Pixel 7", "hint": "Ví dụ: Samsung A52"},
    {"name": "severity", "label": "Mức độ", "type": "select", "required": True, "options": [
        {"value": "critical", "label": "Nghiêm trọng: mất dữ liệu"}, {"value": "minor", "label": "Nhỏ: câu chữ"}]},
    {"name": "assignee", "label": "Giao cho", "type": "select", "options": [{"value": "an", "label": "An (an)"}]}]}
SCRIPT = "<img src=x onerror=\"document.title='hỏng'\"><b>đậm</b>"

CARD = "document.querySelector('.card:not([hidden])')"
TITLE = CARD + "?.querySelector('h2').textContent"
STOPS = "[...document.querySelectorAll('.stop-title')].map((node) => node.lastChild.textContent)"
ROWS = "[...document.querySelectorAll('.past-row')].map((node) => node.innerText.replace(/\\s+/g, ' '))"
SEND = CARD + ".querySelector('form').requestSubmit()"
MEDIA = """(async () => {
  const canvas = Object.assign(document.createElement("canvas"), { width: 320, height: 240 });
  const context = canvas.getContext("2d");
  const paint = (hue) => { context.fillStyle = `hsl(${hue}, 80%, 50%)`; context.fillRect(0, 0, 320, 240); };
  const text = async (blob) => btoa(String.fromCharCode(...new Uint8Array(await blob.arrayBuffer())));
  paint(200);
  const png = await text(await new Promise((resolve) => canvas.toBlob(resolve)));
  const recorder = new MediaRecorder(canvas.captureStream(20), { mimeType: "video/mp4" });
  const parts = [];
  recorder.ondataavailable = (event) => parts.push(event.data);
  recorder.start();
  for (let step = 0; step < 24; step++) { paint(step * 15); await new Promise((resolve) => setTimeout(resolve, 50)); }
  await new Promise((resolve) => { recorder.onstop = resolve; recorder.stop(); });
  return [png, await text(new Blob(parts))];
})()"""


class PageCase(CommandCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser(find_browser())
        cls.addClassCleanup(cls.browser.close)
        page = cls.browser.page()
        cls.png, cls.mp4 = map(base64.b64decode, page.run(MEDIA))
        cls.browser.close_pages()

    def setUp(self):
        super().setUp()
        self.addCleanup(self.browser.close_pages)
        self.name_repository(self.root, "acme/shop")

    def name_repository(self, root, name):
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/%s.git" % name], cwd=root, check=True, env=self.env)

    def second(self, name="game", session="s2"):
        """Another project with its own session; returns the options for `orc` and `ask`."""
        root = self.project(name)
        self.name_repository(root, "acme/" + name)
        return {"cwd": root, "env": {"CLAUDE_CODE_SESSION_ID": session}}

    def media(self):
        paths = [os.path.join(self.folder, name) for name in ("màn hình.png", "quay lỗi.mp4")]
        for path, content in zip(paths, (self.png, self.mp4)):
            with open(path, "wb") as handle:
                handle.write(content)
        return paths

    def address(self, **options):
        """What `inbox start` would open in the browser."""
        return self.orc("start", **options)["warnings"][0]["url"]

    def open_page(self, url=None):
        page = self.browser.page(url or self.address())
        page.wait("document.documentElement.dataset.view === 'page'")
        self.addCleanup(lambda: self.assertEqual(page.problems, []))
        return page

    def answers(self, **options):
        result = self.orc("wait", **options)
        self.assertEqual(result["status"], "answered")
        return [item["answer"] for item in result["answers"]]

    def hook(self, command, event, **options):
        data = {"hook_event_name": event, "session_id": options.get("env", {}).get("CLAUDE_CODE_SESSION_ID", "s1"),
                "cwd": options.get("cwd", self.root)}
        return self.orc(command, stdin=json.dumps(data).encode("utf-8"), **options)

    def hand_over(self, **options):
        """What an update does: the running server ends, the next one takes its address."""
        client.connect(self.user).call("stop", {"replacing": True})
        client._wait_until_free(self.user)
        return self.orc("start", **options)

    # --- answers ---

    def test_single_multiple_and_free_text(self):
        url = self.address()
        self.ask(WORKER, {"text": "Bật những gì?", "multi": True, "options": [{"label": "Âm thanh"}, {"label": "Rung"}, {"label": "Đèn"}]},
                 {"text": "Tên bản này?"}, {"text": "Đưa vào main nhé?", "options": [{"label": "Ừ"}, {"label": "Khoan"}], "allow_text": False})
        page = self.open_page(url)
        page.wait("$('badge').textContent === '4'")
        self.assertEqual(page.run("[location.hash, document.title, document.activeElement.textContent]"),
                         ["", "(4) Câu hỏi từ Claude · shop", WORKER["text"]])
        self.assertIn("câu hỏi từ worker #12, Lưu tiến trình", page.run(CARD + ".querySelector('.band').innerText"))
        page.run(SEND)
        self.assertIn("Hãy chọn câu trả lời", page.run(CARD + ".querySelector('.actions .error').textContent"))
        page.key("3")  # "Ý khác", which moves to the text
        page.run(SEND)
        self.assertIn("Ý khác", page.run(CARD + ".querySelector('.actions .error').textContent"))
        page.type("Giữ 5 phút rồi thôi")
        page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        self.assertEqual(self.answers(), [{"choices": [], "text": "Giữ 5 phút rồi thôi"}])
        page.wait(CARD + ".querySelector('[role=status]').textContent === 'Điều phối đã nhận'")

        page.run(CARD + ".querySelector('.next').click()")
        page.wait(TITLE + " === 'Bật những gì?'")
        page.key("1")
        page.key("3")
        page.run(SEND)
        page.wait("$('badge').textContent === '2'")
        page.run(CARD + ".querySelector('.next').click()")
        page.type("x")  # the title has the focus, so nothing is typed anywhere
        page.run(CARD + ".querySelector('textarea').focus()")
        page.type("Bản 2\n" + SCRIPT)
        page.run(SEND)
        page.wait("$('badge').textContent === '1'")
        page.run(CARD + ".querySelector('.next').click()")
        self.assertIsNone(page.run(CARD + ".querySelector('textarea')"))
        page.key("2")
        page.run(SEND)
        page.wait("$('badge').hidden")
        self.assertEqual(self.answers(), [{"choices": ["Âm thanh", "Đèn"], "text": ""}, {"choices": [], "text": "Bản 2\n" + SCRIPT},
                                          {"choices": ["Khoan"], "text": ""}])
        self.assertIn("Không còn việc nào", page.run(CARD + ".innerText"))
        self.ask({"text": "Câu mới?"})  # nobody is answering, so it opens by itself
        page.wait(TITLE + " === 'Câu mới?'")
        self.assertFalse(page.run("Boolean(document.querySelector('main b'))"))

    def test_bug_form_with_picture_and_video(self):
        page = self.open_page()
        self.ask(FORM)
        page.wait(TITLE + " === 'Báo lỗi'")
        needs = "[...document.querySelectorAll('.group-need:not([hidden])')].map((node) => node.innerText)"
        self.assertEqual(page.run(needs), ["Cần điền 1 mục"] * 2)
        page.run(SEND)
        self.assertEqual(page.run("document.activeElement.tagName"), "TEXTAREA")
        page.type("Bấm Mua thì đứng máy")
        self.assertEqual(page.run(needs), ["Cần điền 1 mục"])
        page.run("document.querySelector('.level input[value=critical]').click()")
        self.assertEqual(page.run(needs), [])
        page.choose_files(".drop input", self.media())
        page.wait("document.querySelectorAll('.upload .thumb img').length === 2 && !document.querySelector('.button.primary').disabled")
        self.assertRegex(page.run("document.querySelectorAll('.upload')[1].innerText"), r"Video · \d giây · .* KB\s+Claude xem 9 hình")
        refused = "new File(['x'], 'ghi chú.txt')"
        page.run("cards.get(selected).files.add([%s])" % refused)
        page.wait("document.querySelector('.upload.refused .error')")
        page.run("document.querySelector('.upload.refused button').click()")
        page.wait("document.querySelectorAll('.upload').length === 2")

        page.run("window.old = true; location.reload()")  # nothing is lost: text, choice, both files
        page.wait("!window.old")
        page.wait("document.querySelectorAll('.upload .thumb img').length === 2")
        page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        answer, = self.answers()
        self.assertEqual(answer["fields"], {"what": "Bấm Mua thì đứng máy", "environment": "Pixel 7", "severity": "critical", "assignee": ""})
        picture, video = answer["files"]
        self.assertEqual((picture["name"], picture["kind"], picture["sheet"]), ("màn hình.png", "image", None))
        self.assertEqual((video["name"], video["kind"]), ("quay lỗi.mp4", "video"))
        self.assertTrue(0.8 < video["seconds"] < 4, video)
        for path, content in ((picture["path"], self.png), (video["path"], self.mp4)):
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), content)
        with open(video["sheet"], "rb") as handle:
            self.assertEqual(handle.read(3), b"\xff\xd8\xff")

        page.run("$('tab-done').click()")
        page.wait(ROWS + ".length === 1")
        self.assertIn("Báo lỗi Bấm Mua thì đứng máy", page.run(ROWS)[0])
        page.run("document.querySelector('.past-row').click()")
        page.wait("document.querySelectorAll('.past .thumb img').length === 1")
        page.run("document.querySelector('.past .frame > .button').click()")
        page.wait("document.querySelector('.past video')?.videoWidth === 320")
        page.run("document.querySelector('.past .thumb').click()")
        self.assertTrue(page.run("$('viewer').open"))

    def test_paste_and_drop_go_into_the_open_form_only(self):
        page = self.open_page()
        self.ask({"text": "Trước tiên?"}, FORM)
        page.wait("cards.size === 2")
        bring = """((kind) => { const data = new DataTransfer(); data.items.add(new File([Uint8Array.from(atob(%s), (c) => c.charCodeAt(0))],
            "image.png", { type: "image/png" })); const options = { bubbles: true, cancelable: true };
            document.activeElement.dispatchEvent(kind === "paste" ? new ClipboardEvent(kind, { ...options, clipboardData: data })
              : new DragEvent(kind, { ...options, dataTransfer: data })); })""" % json.dumps(base64.b64encode(self.png).decode())
        page.run(bring + "('paste')")
        page.run(bring + "('drop')")
        self.assertIn("không nhận ảnh", page.run(CARD + ".querySelector('.actions .error').textContent"))
        self.assertEqual(page.run("document.querySelectorAll('.upload').length"), 0)
        page.run("document.querySelectorAll('.stop')[1].click()")
        page.run(bring + "('paste')")
        page.run(bring + "('drop')")
        page.wait("document.querySelectorAll('.upload .thumb img').length === 2")
        self.assertRegex(page.run("document.querySelector('.upload-name').textContent"), r"^Ảnh dán lúc \d\d-\d\d-\d\d\.png$")

    def test_a_slow_upload_can_be_cancelled_and_survives_a_new_server(self):
        path = self.media()[1]
        with open(path, "ab") as handle:
            handle.write(b"\0\0\0\x08free" * 250000)  # allowed at the end of an mp4
        page = self.open_page()
        self.ask({"text": "Quay lại lỗi nhé?", "files": {"max": 1, "required": True}})
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run(CARD + ".querySelector('.group-need').innerText"), "Cần điền 1 mục")
        page.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=400000)
        page.choose_files(".drop input", [path])
        page.wait("/Đang tải lên… [1-9]/.test(document.querySelector('.upload').innerText)")
        self.assertTrue(page.run(CARD + ".querySelector('.button.primary').disabled"))
        page.run("document.querySelector('.upload .button').click()")
        self.assertEqual(page.run("[document.querySelectorAll('.upload').length, document.activeElement.textContent]"), [0, "Chọn ảnh hoặc video"])

        page.choose_files(".drop input", [path])
        page.wait("/Đang tải lên… [1-9]/.test(document.querySelector('.upload').innerText)")
        self.hand_over()
        page.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        page.wait("document.querySelector('.upload .thumb img')")
        page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        answer, = self.answers()
        self.assertEqual([(item["name"], item["size"]) for item in answer["files"]], [("quay lỗi.mp4", os.path.getsize(path))])

    def test_shown_files_are_loaded_when_the_question_is_opened(self):
        picture, video = self.media()
        url = self.address()
        self.ask({"text": "Trước tiên?"}, {"text": "Đưa bản nháp này lên?", "submit": "Đưa lên GitHub", "options": [{"label": "Ừ"}],
                                          "show": [{"path": picture, "alt": "Màn hình lỗi"}, {"path": video}]})
        page = self.open_page(url)
        page.wait("cards.size === 2")
        self.assertEqual([url for url in page.requests if "/api/file" in url], [])
        page.run("document.querySelectorAll('.stop')[1].click()")
        page.wait("document.querySelectorAll('.gallery .thumb img').length === 1")
        self.assertEqual(sum("/api/file" in url for url in page.requests), 1)
        self.assertEqual(page.run(CARD + ".querySelector('.button.primary span').textContent"), "Đưa lên GitHub")
        page.run("document.querySelector('.gallery .frame > .button').click()")
        page.wait("document.querySelector('.gallery video')?.videoWidth === 320")

    def test_a_lost_reply_is_sent_again(self):
        for stream_tells in (False, True):
            with self.subTest(stream_tells=stream_tells):
                self.lose_a_reply(stream_tells)

    def lose_a_reply(self, stream_tells):
        page = self.browser.page(self.address_again())
        self.ask(WORKER)
        page.wait(TITLE + " === %s" % json.dumps(WORKER["text"]))
        page.run("""(() => { const real = fetch; let lost = 0; window.fetch = async (path, options) => {
            const reply = await real(path, options);
            if (path === "/api/answer" && !lost++) throw new TypeError("lost");
            return reply; }; })()""")
        page.key("1")
        if not stream_tells:
            page.run("receive = () => {}")
        page.run(SEND)
        if not stream_tells:
            page.wait("/Chưa gửi được/.test(%s.innerText)" % CARD)
            page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        self.assertEqual(self.answers(), [{"choices": ["Lưu tạm trên máy"], "text": ""}])
        self.browser.close_pages()

    # --- several projects ---

    def test_two_projects_with_the_same_numbers(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        page.wait(TITLE + " === 'Của shop?'")
        page.run(CARD + ".querySelector('textarea').focus()")
        page.type("cho shop")
        self.assertEqual(self.ask({"text": "Của game?"}, **game)["ids"], [1])
        page.wait("$('badge').textContent === '2'")
        self.assertEqual(page.run(TITLE), "Của shop?")  # the new one does not get in the way
        self.assertEqual(page.run("$('arrival').innerText"), "Vừa có thêm việc mới ở game")
        self.assertEqual(page.run("[...document.querySelectorAll('.project-head')].map((node) => node.innerText.replace(/\\s+/g, ' '))"),
                         ["shop 1 việc chờ bạn", "game 1 việc chờ bạn"])
        self.assertEqual(page.run(CARD + ".querySelector('.button.primary').innerText.replace(/\\s+/g, ' ')"), "Gửi câu trả lời cho shop")
        page.run("(() => { const list = $('queue-project'); list.value = [...list.options].find((item) => item.text.startsWith('game')).value; "
                 "list.dispatchEvent(new Event('change')); })()")
        self.assertEqual(page.run(TITLE), "Của game?")
        page.run(CARD + ".querySelector('textarea').focus()")
        page.type("cho game")
        page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        self.assertEqual(self.answers(**game), [{"choices": [], "text": "cho game"}])
        self.assertIn("Chuyển sang dự án shop", page.run(CARD + ".innerText"))
        page.run(CARD + ".querySelector('.next').click()")
        page.run(SEND)
        page.wait("$('badge').hidden")
        self.assertEqual(self.answers(), [{"choices": [], "text": "cho shop"}])

    def test_reminder(self):
        page = self.open_page()
        page.run("""(() => { window.told = []; document.hasFocus = () => false; window.Notification = class {
            static permission = "granted";
            constructor(title, options) { told.push([title, options.body]); }
            addEventListener() {} }; })()""")
        self.hook("notify", "Notification")
        title = "Mở cửa sổ Claude Code của dự án shop và bấm cho phép"
        page.wait(TITLE + " === '%s'" % title)
        self.assertEqual(page.run("[told, document.title]"),
                         [[["Claude đang chờ bạn cho phép ở shop", title]], "(1) Câu hỏi từ Claude · shop"])
        page.run(CARD + ".querySelector('.button.primary').click()")
        page.wait(TITLE + " === 'Đã cất lời nhắc'")
        self.assertTrue(page.run("$('badge').hidden"))
        self.hook("notify", "Notification")
        page.wait(TITLE + " === '%s'" % title)
        self.hook("notify", "UserPromptSubmit")  # the user is back in Claude Code
        page.wait("!$('empty').hidden")

    def test_a_session_that_ends(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        self.ask({"text": "Của game?"}, **game)
        page.wait("$('badge').textContent === '2'")
        self.hook("session-end", "SessionEnd", **game)
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run("document.querySelector('.project.is-ended').innerText.replace(/\\s+/g, ' ').startsWith('game đã đóng phiên')"), True)
        self.assertFalse(page.run("Boolean(document.querySelector('.is-ended .need'))"))
        page.run("document.querySelector('.is-ended .stop').click()")
        self.assertFalse(page.run(CARD + ".querySelector('.closed-note').hidden"))
        page.run(CARD + ".querySelector('textarea').value = 'để sau'")
        page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        game["env"] = {"CLAUDE_CODE_SESSION_ID": "s3"}
        self.orc("start", **game)  # the next session finds it
        self.assertEqual(self.answers(**game), [{"choices": [], "text": "để sau"}])

    def test_two_windows_of_one_project(self):
        page = self.open_page()
        self.ask({"text": "Một?"})
        page.wait(CARD + ".querySelector('.band').innerText.includes('Điều phối')")
        self.ask({"text": "Hai?"}, env={"CLAUDE_CODE_SESSION_ID": "s2"})
        page.wait(CARD + ".querySelector('.band').innerText.includes('cửa sổ 1')")
        self.assertIn("Điều phối (cửa sổ 2)", page.run("document.querySelectorAll('.stop')[1].innerText"))
        self.assertTrue(page.run("$('queue-filter').hidden"))  # still one project: no groups, no filter

    # --- connection ---

    def test_the_server_is_replaced_while_typing(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        self.ask({"text": "Của game?"}, **game)
        page.wait("$('badge').textContent === '2'")
        page.run("document.querySelector('input[name=theme][value=dark]').click()")
        page.run(CARD + ".querySelector('textarea').focus()")
        page.type("nửa đầu")
        page.run("window.sameCard = %s" % CARD)
        page.wait("!unsavedTheme")
        self.hand_over()
        page.wait("connection === 'connected' && $('badge').textContent === '2'")
        page.type(", nửa sau")  # the cursor never left the text
        self.assertTrue(page.run("window.sameCard === %s" % CARD))
        page.run(SEND)
        page.wait(TITLE + " === 'Đã gửi câu trả lời'")
        self.assertEqual(self.answers(), [{"choices": [], "text": "nửa đầu, nửa sau"}])

        self.orc("stop")  # and the theme is there with the first byte after a normal end too
        self.orc("stop", **game)
        page.wait("connection === 'stopped'")
        self.assertIn("đã kết thúc", page.run("$('banner').innerText"))
        page = self.open_page()
        self.assertEqual(page.run("[document.documentElement.dataset.theme, document.querySelector('[name=theme]:checked').value]"),
                         ["dark", "dark"])

    def test_a_plugin_update_reloads_the_page_and_keeps_the_text(self):
        page = self.open_page()
        self.ask({"text": "Một?"}, {"text": "Hai?"})
        page.wait("$('badge').textContent === '2'")
        page.run("document.querySelectorAll('.stop')[1].click()")
        page.run(CARD + ".querySelector('textarea').focus()")
        page.type("đang gõ")
        page.run("window.old = true")
        self.orc("start", script=self.other_version("99.0.0"))
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertEqual(page.wait("[%s, %s.querySelector('textarea').value]" % (TITLE, CARD)), ["Hai?", "đang gõ"])

    def test_a_draft_from_before_the_update(self):
        page = self.open_page()
        page.run("sessionStorage.setItem('draft:1', JSON.stringify({ checked: ['other'], text: 'gõ từ bản 0.3' }))")
        self.ask(WORKER)
        self.assertEqual(page.wait(CARD + "?.querySelector('textarea').value"), "gõ từ bản 0.3")
        self.assertEqual(page.run(CARD + ".querySelector('.option input:checked').value"), "other")

    def test_what_is_typed_survives_when_somebody_else_answers(self):
        page = self.open_page()
        self.ask({"text": "Một?"}, {"text": "Hai?"}, {"text": "Ba?"})
        page.wait("$('badge').textContent === '3'")
        for position, text in enumerate(("một dở", "hai dở")):
            page.run("document.querySelectorAll('.stop')[%d].click()" % position)
            page.run(CARD + ".querySelector('textarea').focus()")
            page.type(text)
        self.orc("resolve", "2", "--answer", "trong chat")
        page.wait(TITLE + " === 'Câu này đã được trả lời trong khung chat'")
        self.assertEqual(page.run(CARD + ".querySelector('.draft').textContent"), "hai dở")
        self.assertIn("Câu trả lời: trong chat", page.run(CARD + ".innerText"))
        self.orc("resolve", "1", "--outdated")
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run(STOPS), ["Một?", "Hai?", "Ba?"])  # both still hold something of the user
        page.run(CARD + ".querySelector('.unsent button').click()")
        page.wait(TITLE + " === 'Ba?'")
        self.assertEqual(page.run(STOPS), ["Một?", "Ba?"])
        self.orc("resolve", "3", "--outdated")  # nothing was typed there
        page.wait(TITLE + " === 'Câu này không còn cần trả lời'")
        self.assertFalse(page.run("Boolean(%s.querySelector('.draft'))" % CARD))

    def test_lost_old_and_paused(self):
        url = self.address()
        page = self.open_page(url)
        self.ask({"text": "Một?"})
        page.wait(TITLE + " === 'Một?'")
        old = self.browser.page(url)  # its code was used
        old.wait("connection === 'forbidden'")
        self.assertIn("đã cũ hoặc đã được dùng", old.run("document.querySelector('main').innerText"))
        self.assertFalse(old.run("$('tab-open').checkVisibility()"))

        token = page.run("sessionStorage.getItem('token')")
        for _ in range(4):  # one more than the server serves at a time
            other = self.browser.page(self.browser_origin(url))
            other.wait("document.readyState === 'complete'")
            other.run("sessionStorage.setItem('token', %s); location.reload()" % json.dumps(token))
            other.wait("connection === 'connected' && Boolean(snapshot)")
        page.wait("connection === 'paused' && !$('banner-action').hidden")
        self.assertTrue(page.run(CARD + ".querySelector('.button.primary').disabled"))
        page.run("$('banner-action').click()")
        page.wait("connection === 'connected' && $('banner').hidden")

        page.run(CARD + ".querySelector('textarea').value = 'dở'")
        self.kill_server()
        page.wait("connection === 'lost'")
        self.assertIn("Mất kết nối", page.run("document.title"))
        self.assertIn("vẫn còn trên trang", page.run("$('banner').innerText"))
        self.assertFalse(page.run("Boolean(document.querySelector('#queue .need'))"))
        self.assertEqual(page.run(CARD + ".querySelector('textarea').value"), "dở")

    @staticmethod
    def browser_origin(url):
        return url.split("#")[0]

    # --- history ---

    def test_history(self):
        game = self.second()
        self.orc("start", **game)
        self.ask(dict(WORKER, context="Cách bạn chọn ảnh hưởng tới phần thưởng."), {"text": "Bật Kỷ lục mới?"})
        self.ask(*[{"text": "Câu số %d?" % number} for number in range(1, 21)], **game)
        self.ask(*[{"text": "Câu số %d?" % number} for number in range(21, 41)], **game)
        for number in range(1, 41):
            client.connect(self.inbox_of(game["cwd"])).call("answer", {"id": number, "choices": [], "text": "đáp %d" % number})
        connection = client.connect(self.state)
        connection.call("answer", {"id": 1, "choices": [1], "text": "nhưng giữ điểm"})
        self.orc("resolve", "2", "--answer", SCRIPT)
        page = self.open_page(self.address_again())
        page.run("$('tab-open').focus()")
        page.key("ArrowRight")
        page.wait(ROWS + ".length === 30")
        self.assertEqual(page.run("[document.activeElement.id, $('panel-open').hidden]"), ["tab-done", True])
        page.run("$('done-more').click()")
        page.wait(ROWS + ".length === 42 && $('done-more').hidden")
        self.assertRegex(page.run(ROWS)[0], r"^\d\d:\d\d shop Bật Kỷ lục mới\? <img")
        self.assertFalse(page.run("Boolean(document.querySelector('#done-list :is(img, b)'))"))

        def search(text, project=""):
            page.run("$('done-text').value = %s; $('done-project').value = %s; loadHistory('search')" % (json.dumps(text), json.dumps(project)))
        search("ky luc")
        page.wait(ROWS + ".length === 1")
        search("#12")
        page.wait(ROWS + ".length === 1 && %s[0].includes('Rớt mạng')" % ROWS)
        page.run("document.querySelector('.past-row').click()")
        details = page.run("document.querySelector('.past-details').innerText")
        for text in ("câu hỏi từ worker #12", "ảnh hưởng tới phần thưởng", "Đánh lại từ đầu\nnhưng giữ điểm", "Đang chờ điều phối nhận"):
            self.assertIn(text, details)
        self.assertEqual(page.run("(({ href, target, rel }) => [href, target, rel])(document.querySelector('.past-details a'))"),
                         ["https://github.com/acme/shop/issues/12", "_blank", "noopener noreferrer"])
        self.answers()  # an open row stays open when the list changes
        page.wait("document.querySelector('.past-details:not([hidden])')?.innerText.includes('Điều phối đã nhận')")
        search("không có đâu")
        page.wait("$('done-status').innerText.startsWith('Không tìm thấy')")
        search("", page.run("snapshot.projects.find((project) => project.name === 'game').id"))
        page.wait(ROWS + ".length === 30 && %s.every((row) => row.includes('game'))" % ROWS)

    def address_again(self):
        """`start` hands out one address and then waits for that page."""
        self.orc("start")
        client.connect(self.user).call("page-failed", {})
        return self.address()

    def test_only_a_real_repository_becomes_a_link(self):
        page = self.open_page()
        good, bad = ["acme/shop", "Acme-1/a.b_c"], ["", None, "shop", "../..", "acme/..", "a/b/c", "a/b?c", "javascript:x/y", "a/b#", " a/b", "a b/c", "a/b\n"]
        page.wait("snapshot")
        kinds = page.run("%s.map((name) => typeof issueNumber(name, 5))" % json.dumps(good + bad))
        self.assertEqual(kinds, ["object"] * len(good) + ["string"] * len(bad))
        self.assertEqual(page.run("['5', 0, -1, 1.5, '5/../../x'].map((number) => typeof issueNumber('acme/shop', number))"), ["string"] * 5)


if __name__ == "__main__":
    if find_browser() is None:
        sys.exit("Chrome or Edge was not found. Set BROWSER_PATH to its program.")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    unittest.main(verbosity=2, durations=20, argv=sys.argv[:1] + ["PageCase." + name for name in sys.argv[1:]])
