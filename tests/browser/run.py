"""The question page in a real browser, with the real server and the real commands. Not part of tests/run.py.

    python tests/browser/run.py [test_name ...]

Needs Chrome or Edge (or BROWSER_PATH); it opens no window and takes about half a minute: without names the tests run in several browsers at once. Every test has throwaway git repositories and
a user folder of its own (ORC_HOME); the real page and the real browser profile are never touched, and everything is stopped at the end.
"""
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
from chrome import Browser, find_browser  # noqa: E402
import helpers  # noqa: E402
from inbox_case import FIRST, SECOND, THIRD, CommandCase, message_record, plant, wait_until  # noqa: E402
from inbox_case import ORC  # noqa: E402
from orclib import teamstate  # noqa: E402
from orclib.inboxlib import client, permissions  # noqa: E402
from orclib.inboxlib.sessions import process_stamp  # noqa: E402

A_AND_B = [{"label": "Lưu tạm trên máy", "description": "Làm thêm nửa ngày", "recommended": True}, {"label": "Đánh lại từ đầu"}]
WORKER = {"text": "Rớt mạng thì giữ kết quả thế nào?", "issue": 12, "worker": 12, "options": A_AND_B,
          "holds": [{"issue": 12, "title": "Lưu tiến trình"}, {"issue": 14, "title": "Màn hình thua"}]}
PEOPLE = [{"login": "an", "name": "An"}, {"login": "binh", "name": "Bình"}]
GROUPS = 3
SCRIPT = "<img src=x onerror=\"document.title='hỏng'\"><b>đậm</b>"

VIEW = "[...cards.values()].find(isInView)?.root"  # the first open question of the list, or the bug form
TITLE = VIEW + "?.querySelector('.ask-title')?.textContent"
LIST = """[...document.querySelectorAll('.ask:not([hidden])')].map((row) => row.querySelector('.over-title > strong')?.textContent
  || row.querySelector('.ask-number').textContent + ' ' + row.querySelector('.ask-title').textContent)"""
STOPS = "[...document.querySelectorAll('.stop')].map((node) => node.innerText.replace(/\\s+/g, ' '))"
FORM = "document.querySelector('#forms > :not([hidden])')"
ROWS = "[...document.querySelectorAll('.past-row')].map((node) => node.innerText.replace(/\\s+/g, ' '))"
SEND = VIEW + ".querySelector('form').requestSubmit()"
SENT = "Đã gửi câu trả lời"
WORKERS = "[...document.querySelectorAll('.worker')].map((row) => row.innerText.trim().replace(/\\s+/g, ' '))"
BUGS = "[...document.querySelectorAll('#verify-list > li')].map((row) => row.innerText.trim().replace(/\\s+/g, ' '))"
BUG_BUTTON = "document.querySelectorAll('#verify-list button')[%d]"
SAID = "$('announcer').textContent"
BUTTONS = "[...%s.querySelectorAll('.ask-body button')].filter((node) => node.checkVisibility()).map((node) => node.textContent)" % VIEW  # of the open card
THREAD = "[...document.querySelectorAll('#talk-thread > li')].map((node) => node.innerText.trim().replace(/\\s+/g, ' '))"
BANNER = "$('banner').innerText.replace(/\\s+/g, ' ').trim()"
REFUSED = "post('message', { project: place.project, text: 'lén gửi', window: null }).then(() => 'sent', (reason) => reason.code)"
# What the page says about a project that is not all there because of a fault of the page or of its server.
FAULT_BANNER = ("Trang không hiện được đủ một dự án Trang không hiện được đủ dự án %s vì một lỗi của chính trang câu hỏi. Các dự án "
                "khác không bị ảnh hưởng. Trong dự án đó, chạy inbox stop rồi inbox start.")
# What a tab says about the code of a page that was used twice: without a key, with one, and when it was itself turned away.
ALARM = "Mã mở trang đã bị dùng hai lần Có thể một chương trình khác trên máy đã lấy mã. Khóa cấp từ mã đó đã bị hủy. "
ALARM_UNARMED = ALARM + ("Bấm “Bật điều khiển” để bật lại. Cảnh báo này còn hiện cho tới khi bạn bấm “Tôi đã đọc” ở một thẻ đã bật "
                         "điều khiển.")
ALARM_ARMED = ALARM + "Thẻ này đang giữ một khóa khác và vẫn dùng được."
ALARM_REFUSED = ("Mã mở trang đã bị dùng hai lần Có thể một chương trình khác trên máy đã lấy mã, nên thẻ này không được bật điều "
                 "khiển. Hãy đóng thẻ này và quay lại Claude Code; trang mới sẽ được mở khi Claude cần hỏi bạn.")
ALARM_REACHED = " Có 1 tin gửi bằng khóa đó đã tới Claude trước khi phát hiện. Xem mục Điều phối và kiểm tra trong Claude Code."
REVOKED = "Đã thu hồi vì mã mở trang bị dùng hai lần. Nếu đây là tin của bạn, hãy gửi lại."
SUSPECT = ("Tin này được gửi bằng khóa đã bị hủy và đã tới Claude trước khi phát hiện. Nếu không phải bạn gửi: sang Claude Code, "
           "bấm Esc để dừng Claude rồi nói lại việc cần làm.")
# What the page says about records in the folder of a project that say they are messages of the user.
FOREIGN = "[...document.querySelectorAll('#talk-foreign-list > li')].map((node) => [...node.children].map((part) => part.textContent))"
FOREIGN_BANNER = ("Có tin không do trang này ghi Trong thư mục của dự án %s có tin mà trang không ghi. Claude không nhận các tin đó. "
                  "Mở mục Nhắn điều phối của dự án để xem.")
FOREIGN_BLOCK = ("Trang tìm thấy %d tin trong thư mục dự án mà trang không ghi. Claude không nhận các tin này. Có thể một chương trình "
                 "trên máy, hoặc một file được chép vào thư mục dự án, đang giả làm bạn. Nếu đây đúng là tin của bạn, hãy gõ lại vào ô "
                 "bên dưới rồi gửi.")
FOREIGN_UNARMED = "Bấm “Bật điều khiển” rồi bấm “Tôi đã đọc” để tắt thông báo này."
VIEW_ONLY = "Thẻ này được mở bằng một địa chỉ đã đi qua Claude Code nên không bật điều khiển được."
# The tab "Hoạt động": the lines of its timeline, the sessions on its left, and how far the timeline is from its end.
ACT_ROWS = "[...document.querySelectorAll('#activity-log > details')].map((row) => row.querySelector('summary').innerText.replace(/\\s+/g, ' ').trim())"
ACTORS = "[...document.querySelectorAll('#activity-rail .act-actor')].map((node) => node.innerText.replace(/\\s+/g, ' ').trim())"
TO_END = "Math.round($('activity-log').scrollHeight - $('activity-log').scrollTop - $('activity-log').clientHeight)"
SILENT = "Phiên này không gửi hoạt động (bản plugin cũ, hook bị tổ chức chặn, hoặc Claude Code và trang dùng hai thư mục dữ liệu khác nhau)."
BASH = {"tool_name": "Bash", "tool_input": {"command": "npm test"}, "tool_use_id": "toolu_01"}
NPM_TEST = {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test *"}], "behavior": "allow", "destination": "localSettings"}
GITHUB_TOKEN = "ghp_" + "a1B2" * 9  # built from parts, so that this file passes the scan for secrets
# How a tab stands that will never hold a key.
VIEW_ONLY_LOOK = ("[$('talk-arm-title').textContent, $('talk-arm-go').textContent, $('talk-arm-go').checkVisibility(), pageKey, "
                  "$('talk-send').disabled, sessionStorage.getItem('view-only')]")
# The clock of the page can be put forward: `later(ms)`.
# Nothing of the box for messages, and nothing of the banner, is wider than the page.
TOO_WIDE = ("[...document.querySelectorAll('#banner, #banner *, #talk, #talk *')].filter((node) => node.checkVisibility() && "
            "(node.getBoundingClientRect().right > innerWidth + 0.5 || node.getBoundingClientRect().width > innerWidth))"
            ".map((node) => node.id || node.className).concat(document.documentElement.scrollWidth <= innerWidth ? [] : ['page'])")
WITH_CLOCK = "(() => { const real = Date.now.bind(Date); let ahead = 0; Date.now = () => real() + ahead; window.later = (ms) => { ahead += ms; }; })()"
# The page gets something else than the server says about the bugs that wait, in this state and all later ones.
WITH_CHANGES = """(() => {
  const real = applyState;
  window.change = () => ({});
  window.told = snapshot;  // what the server said last
  applyState = (state) => {
    told = state;
    return real({ ...state, projects: state.projects.map((project) => ({ ...project, ...change(project) })) });
  };
})()"""
# The page gets teams (by project name) and what a worker's permission reminder carries, in this state and all later ones.
WITH_TEAMS = """(() => {
  const real = applyState;
  window.teams = {};
  window.reminder = {};
  applyState = (state) => real({ ...state, projects: state.projects.map((project) => ({ ...project, team: teams[project.name] })),
    attention: state.attention.map((item) => ({ ...item, ...reminder })) });
})()"""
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


def bug(number, title, **more):
    """A fixed bug that waits for the user, as a session tells it to the server."""
    return dict({"number": number, "title": title, "severity": None, "fixed_by": [], "since": None, "closed": False}, **more)


def worker(name, state, issue=None, minutes=0, **more):
    """A worker as the server tells it. `issue`: (number, title); `queue`: [(number, title, why)]."""
    queue = [dict(zip(("number", "title", "why"), entry)) for entry in more.pop("queue", ())]
    return dict({"name": name, "state": state, "asleep": False, "issue": issue and dict(zip(("number", "title"), issue)),
                 "since": time.time() - minutes * 60 - 5, "waiting_for": None, "queue": queue}, **more)


class PageCase(CommandCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser(find_browser())
        cls.addClassCleanup(cls.browser.close)
        page = cls.browser.page()
        for _ in range(10):  # a busy computer sometimes records nothing
            cls.png, cls.mp4 = map(base64.b64decode, page.run(MEDIA))
            if cls.mp4:
                break
        else:
            raise AssertionError("the browser recorded no video")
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

    def set_team(self, page, *workers, held=True, project="shop"):
        """What the server would send; without workers the project has no team."""
        if not page.run("Boolean(window.teams)"):
            page.run(WITH_TEAMS)
        team = {"held": held, "workers": workers} if workers else None
        page.run("teams[%s] = %s || undefined; applyState(snapshot)" % (json.dumps(project), json.dumps(team)))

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

    def show(self, page, position):
        """Clicks an entry on the left: two for each project."""
        page.run("document.querySelectorAll('.stop')[%d].click()" % position)

    def write(self, page, text, where="textarea"):
        page.run(VIEW + ".querySelector(%s).focus()" % json.dumps(where))
        page.type(text)

    def send_people(self, people, root=None):
        self.at(root).call("people", {"people": people})

    def answers(self, **options):
        result = self.orc("wait", **options)
        self.assertEqual(result["status"], "answered")
        return [item["answer"] for item in result["answers"]]

    def hook(self, event, cwd=None, env=None, **data):
        """One event of a hook of Claude Code, as the session of these options hands it to the page."""
        session = (env or {}).get("CLAUDE_CODE_SESSION_ID", "s1")
        return self.hook_event(event, cwd, **dict({"hook_event_name": event, "session_id": session, "cwd": cwd or self.root}, **data))

    def hand_over(self, **options):
        """What an update does: the running server ends, the next one takes its address."""
        self.running().call("stop", {"replacing": True})
        client._wait_until_free(self.user)
        return self.orc("start", **options)

    # --- what the orchestrator asks ---

    def test_questions_are_answered_in_place_one_after_the_other(self):
        url = self.address()
        self.ask(WORKER, {"text": "Bật những gì?", "multi": True, "options": [{"label": "Âm thanh"}, {"label": "Rung"}, {"label": "Đèn"}]},
                 {"text": "Tên bản này?"}, {"text": "Đưa vào main nhé?", "options": [{"label": "Ừ"}, {"label": "Khoan"}], "allow_text": False})
        page = self.open_page(url)
        page.wait("$('badge').textContent === '4'")
        self.assertEqual(page.run("[location.hash, document.title]"), ["", "(4) Câu hỏi từ Claude · shop"])
        self.assertEqual(page.run(LIST), ["1 " + WORKER["text"], "2 Bật những gì?", "3 Tên bản này?", "4 Đưa vào main nhé?"])
        heads = "[...document.querySelectorAll('.ask-head')]"
        self.assertEqual(page.run(heads + ".map((head) => head.getAttribute('aria-expanded'))"), ["true", "false", "false", "false"])
        self.assertIn("vừa tới", page.run(heads + "[0].innerText"))
        self.assertEqual(page.run("document.querySelector('.ask .held').textContent"), "Giữ lại 2 việc")
        self.assertIn("Câu hỏi từ worker #12, Lưu tiến trình", page.run(VIEW + ".innerText"))
        page.run(SEND)
        self.assertIn("Hãy chọn câu trả lời", page.run(VIEW + ".querySelector('.actions .error').textContent"))
        page.key("3")  # "Ý khác", which moves to the text
        page.run(SEND)
        self.assertIn("Ý khác", page.run(VIEW + ".querySelector('.actions .error').textContent"))
        page.type("Giữ 5 phút rồi thôi")
        page.run(SEND)
        page.wait(TITLE + " === 'Bật những gì?'")
        self.assertEqual(page.run(LIST)[:2], [SENT, "2 Bật những gì?"])
        self.assertIn("Trả lời: Giữ 5 phút rồi thôi", page.run("document.querySelector('.ask-over').innerText"))
        self.assertEqual(self.answers(), [{"choices": [], "text": "Giữ 5 phút rồi thôi"}])
        page.wait("document.querySelector('.ask-over [role=status]').textContent === 'Điều phối đã nhận'")

        page.key("1")  # the next one has the focus, so its keys work at once
        page.key("3")
        page.run(SEND)
        page.wait(TITLE + " === 'Tên bản này?'")
        page.type("x")  # its title has the focus, so nothing is typed anywhere
        self.write(page, "Bản 2\n" + SCRIPT)
        page.run(SEND)
        page.wait(TITLE + " === 'Đưa vào main nhé?'")
        self.assertIsNone(page.run(VIEW + ".querySelector('textarea')"))
        page.key("2")
        page.run(SEND)
        page.wait("$('badge').hidden")
        self.assertEqual(self.answers(), [{"choices": ["Âm thanh", "Đèn"], "text": ""}, {"choices": [], "text": "Bản 2\n" + SCRIPT},
                                          {"choices": ["Khoan"], "text": ""}])
        self.assertEqual(page.run(LIST), [SENT] * 4)
        self.assertTrue(page.run("$('asks-end').checkVisibility()"))
        self.assertIn("Không có câu hỏi nào", page.run(STOPS)[0])
        self.ask({"text": "Câu mới?"})  # nobody is answering, so it opens by itself
        page.wait(TITLE + " === 'Câu mới?'")
        self.assertEqual(page.run(LIST)[-1], "5 Câu mới?")
        self.assertFalse(page.run("Boolean(document.querySelector('main b'))"))

    def test_the_list_works_with_the_keyboard_and_several_stay_open(self):
        url = self.address()
        self.ask({"text": "Một?", "options": [{"label": "A"}, {"label": "B"}]}, {"text": "Hai?", "options": [{"label": "C"}, {"label": "D"}]})
        page = self.open_page(url)
        page.wait("document.activeElement.className === 'ask-head'")
        page.run("document.querySelectorAll('.ask-head')[1].focus()")
        page.key("1")  # still closed: nothing is chosen
        page.key("Enter")
        self.assertEqual(page.run("[...document.querySelectorAll('.ask-body')].map((body) => body.checkVisibility())"), [True, True])
        page.key("2")
        checked = "[...document.querySelectorAll('.option input:checked')].map((input) => input.closest('.option').innerText.trim())"
        self.assertEqual(page.run(checked), ["D\n2"])
        self.assertEqual(page.run("[...document.querySelectorAll('.option kbd')].filter((key) => key.checkVisibility({ visibilityProperty: true })).length"), 3)
        page.run("document.querySelectorAll('.ask form')[1].requestSubmit()")
        page.wait("document.querySelector('.ask-over')")
        self.assertEqual(page.run("document.activeElement.innerText.includes('Một?')"), True)  # below is nothing, so back to the first
        page.key(" ")
        self.assertEqual(page.run(VIEW + " || ''"), "")
        self.assertEqual(self.answers(), [{"choices": ["D"], "text": ""}])

    def test_nothing_moves_while_the_user_writes(self):
        game = self.second()
        url = self.address()
        self.orc("start", **game)
        self.ask({"text": "Một?"}, {"text": "Hai?"}, {"text": "Ba?"})
        page = self.open_page(url)
        page.wait(TITLE + " === 'Một?'")
        page.run("document.querySelectorAll('.ask-head')[1].click()")
        page.run("document.querySelectorAll('.ask textarea')[1].focus()")
        page.type("đang")
        place = "[document.activeElement.id, Math.round(document.activeElement.getBoundingClientRect().top), document.activeElement.value]"
        before = page.run(place)
        self.ask({"text": "Bốn?"})
        self.ask({"text": "Của game?"}, **game)
        self.hook("Notification")
        page.wait("$('badge').textContent === '6'")
        self.assertEqual(page.run(place), before)
        self.assertEqual(page.run(LIST)[-2:], ["4 Bốn?", "5 Mở cửa sổ Claude Code của dự án shop và bấm cho phép"])
        page.run("document.querySelectorAll('.ask form')[0].querySelector('textarea').value = 'xong'")
        page.run("document.querySelectorAll('.ask form')[0].requestSubmit()")  # its reply comes while he writes in the second
        page.wait("$('badge').textContent === '5'")
        self.assertEqual(page.run("[document.activeElement.id, document.querySelectorAll('.ask-head[aria-expanded=true]').length]"), [before[0], 1])
        page.type(" gõ")
        self.assertEqual(page.run("document.activeElement.value"), "đang gõ")

        self.show(page, 1)  # the bug form stays too, although nothing is typed yet and something new comes in
        self.ask({"text": "Của game nữa?"}, **game)
        page.wait("$('badge').textContent === '6'")
        self.assertFalse(page.run("$('report').hidden"))
        self.assertEqual(page.run("$('arrival').innerText"), "Vừa có thêm việc mới ở game")
        page.run("$('arrival').click()")
        self.assertEqual(page.run("[$('desk-project').textContent, document.activeElement.innerText.includes('Của game nữa?')]"), ["game", True])

    def test_a_number_that_comes_back_is_a_new_question(self):
        """The file of a project is set aside, or the project is cloned again at the same place, while its tab stays open:
        the numbers begin again. What the user answered under them is still in the list, and the page took the new
        questions for those: it showed none, and no count."""
        game = self.second()
        url = self.address()
        self.orc("start", **game)  # it keeps the server while the other project is closed
        self.ask({"text": "Trước?"}, {"text": "Trước nữa?"})
        page = self.open_page(url)
        for title in ("Trước?", "Trước nữa?"):
            page.wait(TITLE + " === %s" % json.dumps(title))
            self.write(page, "xong")
            page.run(SEND)
        page.wait("$('badge').hidden")
        self.assertEqual(page.run(LIST), [SENT] * 2)
        self.answers()
        self.orc("stop")
        page.wait("!snapshot.projects.some((project) => project.name === 'shop' && !project.ended)")
        with open(os.path.join(self.inbox_of(self.root), "questions.json"), "w", encoding="utf-8") as handle:
            handle.write("{")
        self.orc("start")
        self.assertEqual(self.ask({"text": "Sau?"}, {"text": "Sau nữa?"})["ids"], [FIRST, SECOND])
        page.wait("$('badge').textContent === '2'")
        page.wait(TITLE + " === 'Sau?'")  # it opens by itself, as every new question when nothing else waits
        self.assertEqual([line.partition(" ")[2] for line in page.run(LIST)], ["Sau?", "Sau nữa?"])
        self.write(page, "mới")
        page.run(SEND)
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(self.answers(), [{"choices": [], "text": "mới"}])

    def test_a_late_state_brings_no_answered_question_back(self):
        """The answer is there before the state that says so, and a state from before it may still be on its way. It names
        the question as one that waits: the page knows better, until a state comes that does not name it any more."""
        page = self.open_page()
        self.ask({"text": "Một?"}, {"text": "Hai?"})
        page.wait(TITLE + " === 'Một?'")
        page.run("window.before = structuredClone(snapshot); window.apply = applyState; window.held = []; applyState = (state) => { held.push(state); }")
        self.write(page, "xong")
        page.run(SEND)
        page.wait(LIST + "[0] === %s" % json.dumps(SENT))
        page.wait("held.length > 0")
        for state in ("before", "before", "held.at(-1)"):
            page.run("apply(%s)" % state)
            self.assertEqual(page.run(LIST), [SENT, "2 Hai?"], state)
            self.assertEqual(page.run("$('badge').textContent"), "1", state)

    # --- bug reports ---

    def test_a_report_nobody_asked_for_and_then_another(self):
        page = self.open_page()
        self.assertIn("không việc nào chờ bạn", page.run("$('desk').innerText"))
        page.run("$('empty-report').click()")
        self.assertEqual(page.run("[document.title, $('report-title').innerText.replace(/\\s+/g, ' ')]"), ["Câu hỏi từ Claude · shop", "shop Báo lỗi"])
        needs = "[...document.querySelectorAll('#forms > :not([hidden]) .group-need:not([hidden])')].map((node) => node.innerText)"
        self.assertEqual(page.run(needs), ["Cần điền 1 mục"] * 2)
        page.run(SEND)
        self.assertEqual(page.run("document.activeElement.tagName"), "TEXTAREA")
        self.assertIn("Gửi lỗi cho dự án này", page.run(STOPS)[1])
        page.type("Bấm Mua thì đứng máy")
        self.assertEqual(page.run(needs), ["Cần điền 1 mục"])
        self.assertIn("Đang viết dở", page.run(STOPS)[1])
        page.run(FORM + ".querySelector('.level input[value=critical]').click()")
        self.assertEqual(page.run(needs), [])
        page.choose_files(".drop input", self.media())
        page.wait("document.querySelectorAll('.upload .thumb img').length === 2 && !%s.querySelector('.button.primary').disabled" % FORM)
        self.assertRegex(page.run("document.querySelectorAll('.upload')[1].innerText"), r"Video · \d giây · .* KB\s+Claude xem 9 hình")
        page.run("[...cards.values()].find(isInView).files.add([new File(['x'], 'ghi chú.txt')])")
        page.wait("document.querySelector('.upload.refused .error')")
        page.run("document.querySelector('.upload.refused button').click()")
        page.wait("document.querySelectorAll('.upload').length === 2")

        page.run("window.old = true; location.reload()")  # nothing is lost: place, text, choice, both files
        page.wait("!window.old")
        page.wait("document.querySelectorAll('.upload .thumb img').length === 2")
        page.run(SEND)
        page.wait(FORM + ".innerText.includes('Đã gửi cho điều phối')")
        self.assertIn("hỏi lại bạn ở mục Điều phối trước khi tạo bug trên GitHub", page.run(FORM + ".innerText"))
        self.assertIn("Bấm Mua thì đứng máy (kèm 2 file)", page.run(FORM + ".innerText"))
        self.assertTrue(page.run("$('badge').hidden"))
        answer, = self.answers()
        self.assertEqual(answer["fields"], {"what": "Bấm Mua thì đứng máy", "expected": "", "steps": "", "environment": "", "severity": "critical"})
        picture, video = answer["files"]
        self.assertEqual((picture["name"], picture["kind"], picture["sheet"]), ("màn hình.png", "image", None))
        self.assertEqual((video["name"], video["kind"]), ("quay lỗi.mp4", "video"))
        self.assertTrue(0.8 < video["seconds"] < 4, video)
        for path, content in ((picture["path"], self.png), (video["path"], self.mp4)):
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), content)
        with open(video["sheet"], "rb") as handle:
            self.assertEqual(handle.read(3), b"\xff\xd8\xff")
        page.wait(FORM + ".innerText.includes('Điều phối đã nhận')")

        page.run(FORM + ".querySelector('.button.primary').click()")
        self.assertEqual(page.run("[%s.querySelector('textarea').value, document.querySelectorAll('.upload').length]" % FORM), ["", 0])
        self.write(page, "Chữ bị tràn")
        page.run(FORM + ".querySelector('.level input[value=minor]').click()")
        sent = page.run("formOf(place.project).item.id")
        page.run(SEND)
        page.wait(FORM + ".innerText.includes('Chữ bị tràn')")
        page.wait("snapshot.projects[0].report.id !== %d" % sent)  # the next form comes with the state, which may be later than the reply
        self.show(page, 0)
        self.show(page, 1)  # what was sent is not shown for ever
        self.assertTrue(page.run("Boolean(%s.querySelector('form'))" % FORM))
        answer, = self.answers()
        self.assertEqual((answer["fields"]["what"], answer["fields"]["severity"], answer["files"]), ("Chữ bị tràn", "minor", []))

        page.run("$('tab-done').click()")
        page.wait(ROWS + ".length === 2")
        self.assertIn("Báo lỗi Bấm Mua thì đứng máy", page.run(ROWS)[1])
        page.run("document.querySelectorAll('.past-row')[1].click()")
        page.wait("document.querySelectorAll('.past .thumb img').length === 1")
        page.run("document.querySelector('.past .frame > .button').click()")
        page.wait("document.querySelector('.past video')?.videoWidth === 320")
        page.run("document.querySelector('.past .thumb').click()")
        self.assertTrue(page.run("$('viewer').open"))

    def test_names_come_and_go_while_the_user_writes(self):
        page = self.open_page()
        self.show(page, 1)
        self.assertNotIn("Giao cho", page.run(FORM + ".innerText"))
        self.write(page, "nửa đầu")
        page.choose_files(".drop input", self.media()[:1])
        page.wait("document.querySelector('.upload .thumb img')")
        page.run("window.sameForm = %s; window.sameField = document.activeElement" % FORM)
        self.send_people(PEOPLE)
        page.wait(FORM + ".querySelector('select')?.options.length === 3")
        page.type(", nửa sau")  # the cursor never left the text
        page.run("(() => { const list = %s.querySelector('select'); list.value = 'binh'; list.dispatchEvent(new Event('input', { bubbles: true })); })()" % FORM)
        self.send_people(PEOPLE[:1] + [{"login": "chi", "name": None}])  # Bình is gone, but was chosen already
        page.wait("[...%s.querySelector('select').options].some((option) => option.value === 'chi')" % FORM)
        self.assertEqual(page.run("[window.sameForm === %s, window.sameField === document.activeElement, sameField.value, "
                                  "%s.querySelector('select').value, document.querySelectorAll('.upload .thumb img').length]" % (FORM, FORM)),
                         [True, True, "nửa đầu, nửa sau", "binh", 1])
        page.run(FORM + ".querySelector('.level input[value=major]').click()")
        page.run(SEND)
        page.wait(FORM + ".innerText.includes('Đã gửi cho điều phối')")
        answer, = self.answers()
        self.assertEqual((answer["fields"]["what"], answer["fields"]["assignee"], len(answer["files"])), ("nửa đầu, nửa sau", "binh", 1))

    def test_a_report_from_a_lite_clone(self):
        """The project is an empty folder that `clone run --mode lite` prepared: no source, and still the whole way of a bug report."""
        self.env = {key: value for key, value in self.env.items() if key not in helpers.TOKEN_VARIABLES}
        helpers.FakeGitHub(self.env["ORC_FAKE_GH_STATE"]).reset()
        root = os.path.join(self.folder, "bản lite")
        os.makedirs(os.path.join(root, ".claude"))
        made = subprocess.run([sys.executable, ORC, "clone", "run", "--repo", helpers.REPOSITORY, "--mode", "lite"], cwd=root, env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((made.returncode, made.stderr, json.loads(made.stdout)["clone"]), (0, b"", "lite"))
        lite = {"cwd": root}

        page = self.open_page(self.address(**lite))
        page.run("$('empty-report').click()")
        self.assertEqual(page.run("$('report-title').innerText.replace(/\\s+/g, ' ')"), "demo Báo lỗi")
        page.run(SEND)  # nothing is filled in yet: the cursor goes to the first thing that is missing
        page.type("Bấm Mua thì đứng máy")
        page.run(FORM + ".querySelector('.level input[value=major]').click()")
        page.choose_files(".drop input", self.media()[:1])
        page.wait("document.querySelectorAll('.upload .thumb img').length === 1 && !%s.querySelector('.button.primary').disabled" % FORM)
        page.run("window.old = true; location.reload()")  # the draft is still there
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        page.wait("document.querySelectorAll('.upload .thumb img').length === 1")
        self.assertEqual(page.run("[$('report').hidden, %s.querySelector('textarea').value]" % FORM), [False, "Bấm Mua thì đứng máy"])
        page.run(SEND)
        page.wait(FORM + ".innerText.includes('Đã gửi cho điều phối')")

        waited = self.orc("wait", **lite)
        report, = waited["answers"]
        self.assertEqual((waited["status"], report["kind"], report["answer"]["fields"]["what"], report["answer"]["fields"]["severity"]),
                         ("answered", "report", "Bấm Mua thì đứng máy", "major"))
        picture, = report["answer"]["files"]
        self.assertEqual((picture["name"], picture["kind"]), ("màn hình.png", "image"))
        with open(picture["path"], "rb") as handle:
            self.assertEqual(handle.read(), self.png)
        self.assertTrue(picture["path"].startswith(os.path.join(root, ".git", "orc", "inbox")))

        self.ask({"text": "Tạo bug này trên GitHub?", "context": "Bấm Mua thì đứng máy", "submit": "Tạo bug", "options": [{"label": "Tạo"}],
                  "show": [{"path": picture["path"], "alt": "Màn hình lỗi"}]}, **lite)
        page.wait("$('badge').textContent === '1'")
        self.show(page, 0)
        page.wait("document.querySelector('.gallery .thumb img')?.naturalWidth === 320")
        page.key("1")
        page.run(SEND)
        self.assertEqual(self.answers(**lite), [{"choices": ["Tạo"], "text": ""}])

        self.assertTrue(self.orc("resolve", str(report["id"]), "--done", **lite)["ok"])
        self.show(page, 1)
        page.wait("Boolean(%s.querySelector('form')) && snapshot.projects[0].report.id !== %d" % (FORM, report["id"]))
        self.assertEqual(page.run("[%s.querySelector('textarea').value, document.querySelectorAll('.upload').length]" % FORM), ["", 0])
        self.assertEqual(sorted(name for name in os.listdir(root) if name != "questions.json"), [".claude", ".git"])
        self.assertEqual(subprocess.run(["git", "count-objects"], cwd=root, env=self.env, stdout=subprocess.PIPE).stdout.strip(),
                         b"0 objects, 0 kilobytes")

    def test_a_reload_keeps_the_form_and_two_questions(self):
        page = self.open_page()
        self.ask({"text": "Một?"}, {"text": "Hai?"}, {"text": "Ba?"})
        page.wait("$('badge').textContent === '3'")
        page.run("document.querySelectorAll('.ask-head')[2].click()")
        for position, text in ((0, "một dở"), (2, "ba dở")):
            page.run("document.querySelectorAll('.ask textarea')[%d].focus()" % position)
            page.type(text)
        self.show(page, 1)
        self.write(page, "lỗi dở")
        page.run("window.old = true; location.reload()")
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertEqual(page.run("[$('report').hidden, %s.querySelector('textarea').value]" % FORM), [False, "lỗi dở"])
        self.assertIn("Đang viết dở", page.run(STOPS)[1])
        self.show(page, 0)
        self.assertEqual(page.run("[...document.querySelectorAll('.ask')].map((row) => [row.querySelector('textarea').value, "
                                  "row.querySelector('.ask-body').hidden])"), [["một dở", False], ["", True], ["ba dở", False]])

    def test_a_report_sent_in_another_tab(self):
        page = self.open_page()
        self.show(page, 1)
        report = page.run("snapshot.projects[0].report.id")
        elsewhere = {"choices": [], "text": "", "fields": {"what": "từ thẻ khác", "severity": "minor"}, "files": []}
        self.at().call("answer", dict(elsewhere, id=report))
        page.wait("snapshot.projects[0].report.id !== %d && formOf(snapshot.projects[0].id).item.id !== %d" % (report, report))
        self.assertTrue(page.run("Boolean(%s.querySelector('form'))" % FORM))  # nothing was typed: simply the next form
        self.write(page, "của tôi")
        report = page.run("snapshot.projects[0].report.id")
        self.at().call("answer", dict(elsewhere, id=report))
        page.wait(FORM + ".innerText.includes('đã được gửi ở nơi khác')")
        self.assertEqual(page.run(FORM + ".querySelector('.draft').textContent"), "Chuyện gì xảy ra? của tôi")
        page.run(FORM + ".querySelector('.unsent button').click()")
        self.assertEqual(page.run(FORM + ".querySelector('textarea').value"), "")

    def bring(self):
        """The JavaScript function that pastes or drops an image where the focus is."""
        return """((kind) => { const data = new DataTransfer(); data.items.add(new File([Uint8Array.from(atob(%s), (c) => c.charCodeAt(0))],
            "image.png", { type: "image/png" })); const options = { bubbles: true, cancelable: true };
            document.activeElement.dispatchEvent(kind === "paste" ? new ClipboardEvent(kind, { ...options, clipboardData: data })
              : new DragEvent(kind, { ...options, dataTransfer: data })); })""" % json.dumps(base64.b64encode(self.png).decode())

    def test_paste_and_drop_go_where_the_user_is(self):
        page = self.open_page()
        self.ask({"text": "Trước tiên?"}, {"text": "Chụp lại nhé?", "files": {"max": 3}})
        page.wait("$('badge').textContent === '2'")
        bring = self.bring()
        page.run(bring + "('paste')")
        page.run(bring + "('drop')")
        self.assertIn("không nhận ảnh", page.run(VIEW + ".querySelector('.actions .error').textContent"))
        self.assertEqual(page.run("document.querySelectorAll('.upload').length"), 0)
        page.run("document.querySelectorAll('.ask-head')[1].click(); document.activeElement.blur()")
        page.run(bring + "('paste')")  # two are open, only one of them takes files
        page.wait("document.querySelectorAll('.ask .upload .thumb img').length === 1")
        self.show(page, 1)
        page.run(bring + "('paste')")
        page.run(bring + "('drop')")
        page.wait("document.querySelectorAll('#forms .upload .thumb img').length === 2")
        self.assertEqual(page.run("document.querySelectorAll('.ask .upload').length"), 1)
        self.assertRegex(page.run("document.querySelector('.upload-name').textContent"), r"^Ảnh dán lúc \d\d-\d\d-\d\d\.png$")
        self.show(page, 0)
        page.run("$('talk-text').focus()")
        page.run(bring + "('paste')")  # into the box for a message, though two questions are open; this tab may send none
        self.assertEqual(page.run("[document.querySelectorAll('.upload').length, document.querySelector('#talk-files .error').textContent]"),
                         [3, "Hãy bấm “Bật điều khiển” rồi thêm lại file."])

    # --- files ---

    def test_a_slow_upload_can_be_cancelled_and_survives_a_new_server(self):
        path = self.media()[1]
        with open(path, "ab") as handle:
            handle.write(b"\0\0\0\x08free" * 250000)  # allowed at the end of an mp4
        page = self.open_page()
        self.ask({"text": "Quay lại lỗi nhé?", "files": {"max": 1, "required": True}})
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run(VIEW + ".querySelector('.group-need').innerText"), "Cần điền 1 mục")
        page.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=400000)
        page.choose_files(".ask .drop input", [path])
        page.wait("/Đang tải lên… [1-9]/.test(document.querySelector('.upload').innerText)")
        self.assertTrue(page.run(VIEW + ".querySelector('.button.primary').disabled"))
        page.run("document.querySelector('.upload .button').click()")
        self.assertEqual(page.run("[document.querySelectorAll('.upload').length, document.activeElement.textContent]"), [0, "Chọn ảnh hoặc video"])

        page.choose_files(".ask .drop input", [path])
        page.wait("/Đang tải lên… [1-9]/.test(document.querySelector('.upload').innerText)")
        self.hand_over()
        page.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        page.wait("document.querySelector('.upload .thumb img')")
        page.run(SEND)
        page.wait("document.querySelector('.ask-over')")
        answer, = self.answers()
        self.assertEqual([(item["name"], item["size"]) for item in answer["files"]], [("quay lỗi.mp4", os.path.getsize(path))])

    def test_shown_files_are_loaded_when_the_question_is_opened(self):
        picture, video = self.media()
        url = self.address()
        self.ask({"text": "Trước tiên?"}, {"text": "Đưa bản nháp này lên?", "submit": "Đưa lên GitHub", "options": [{"label": "Ừ"}],
                                          "show": [{"path": picture, "alt": "Màn hình lỗi"}, {"path": video}]})
        page = self.open_page(url)
        page.wait("$('badge').textContent === '2'")
        self.assertEqual([url for url in page.requests if "/api/file" in url], [])
        page.run("document.querySelectorAll('.ask-head')[1].click()")
        page.wait("document.querySelectorAll('.gallery .thumb img').length === 1")
        self.assertEqual(sum("/api/file" in url for url in page.requests), 1)
        self.assertEqual(page.run("document.querySelectorAll('.ask .button.primary span')[2].textContent"), "Đưa lên GitHub")
        page.run("document.querySelector('.gallery .frame > .button').click()")
        page.wait("document.querySelector('.gallery video')?.videoWidth === 320")

    # --- replies that get lost ---

    def test_a_lost_reply_is_sent_again(self):
        for stream_tells in (False, True):
            with self.subTest(stream_tells=stream_tells):
                page = self.lossy_page(stream_tells)
                self.ask(WORKER)
                page.wait(TITLE + " === %s" % json.dumps(WORKER["text"]))
                page.key("1")
                self.send_and_lose(page, stream_tells)
                page.wait(LIST + "[0] === %s" % json.dumps(SENT))
                self.assertEqual(self.answers(), [{"choices": ["Lưu tạm trên máy"], "text": ""}])
                self.browser.close_pages()

    def test_a_lost_reply_to_a_report(self):
        for stream_tells in (False, True):
            with self.subTest(stream_tells=stream_tells):
                page = self.lossy_page(stream_tells)
                self.show(page, 1)
                self.write(page, "Đứng máy")
                page.run(FORM + ".querySelector('.level input[value=major]').click()")
                self.send_and_lose(page, stream_tells)
                page.wait(FORM + ".innerText.includes('Đã gửi cho điều phối')")
                self.assertEqual([answer["fields"]["what"] for answer in self.answers()], ["Đứng máy"])
                self.browser.close_pages()

    def lossy_page(self, stream_tells):
        page = self.browser.page(self.address_again())
        page.wait("snapshot")
        page.run("""(() => { const real = fetch; let lost = 0; window.fetch = async (path, options) => {
            const reply = await real(path, options);
            if (path === "/api/answer" && !lost++) throw new TypeError("lost");
            return reply; }; })()""")
        return page

    def send_and_lose(self, page, stream_tells):
        if not stream_tells:
            page.run("receive = () => {}")
        page.run(SEND)
        if not stream_tells:
            page.wait("/Chưa gửi được/.test(%s.innerText)" % VIEW)
            page.run(SEND)

    # --- several projects ---

    def test_every_project_has_two_entries(self):
        page = self.open_page()
        self.assertEqual(page.run(STOPS), ["Điều phối Không có câu hỏi nào", "Báo lỗi Gửi lỗi cho dự án này"])
        game = self.second()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.assertEqual(page.run("$('desk-project').textContent"), "shop")
        self.ask({"text": "Của game?"}, {"text": "Nữa?"}, **game)
        page.wait(TITLE + " === 'Của game?'")  # nobody is working on anything, so it opens
        self.assertEqual(page.run(STOPS), ["Điều phối Không có câu hỏi nào", "Báo lỗi Gửi lỗi cho dự án này",
                                           "Điều phối 2 Đang chờ bạn vừa tới", "Báo lỗi Gửi lỗi cho dự án này"])
        self.assertEqual(page.run("[...document.querySelectorAll('.project-head')].map((node) => node.innerText.replace(/\\s+/g, ' '))"),
                         ["shop đang chạy", "game đang chạy"])
        self.assertEqual(page.run("document.querySelectorAll('[data-kind=report] .badge, [data-kind=report] .stop .need').length"), 0)
        self.show(page, 0)
        page.run("window.old = true; sessionStorage.removeItem('place'); location.reload()")
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertEqual(page.run("$('desk-project').textContent"), "game")  # where something waits, and first in the list now
        self.show(page, 1)
        page.run("window.old = true; location.reload()")
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertEqual(page.run("[$('report').hidden, $('report-project').textContent]"), [False, "game"])

    def test_two_projects_with_the_same_numbers(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        page.wait(TITLE + " === 'Của shop?'")
        self.write(page, "cho shop")
        self.assertEqual(self.ask({"text": "Của game?"}, **game)["ids"], [FIRST])
        page.wait("$('badge').textContent === '2'")
        self.assertEqual(page.run(TITLE), "Của shop?")  # the new one does not get in the way
        self.assertEqual(page.run(VIEW + ".querySelector('.button.primary').innerText.replace(/\\s+/g, ' ')"), "Gửi câu trả lời cho shop")
        self.show(page, 2)
        self.assertEqual(page.run(TITLE), "Của game?")
        self.write(page, "cho game")
        page.run(SEND)
        page.wait("!$('elsewhere').hidden")
        self.assertEqual(self.answers(**game), [{"choices": [], "text": "cho game"}])
        self.assertIn("Dự án shop còn 1 việc chờ bạn", page.run("$('elsewhere').innerText"))
        page.run("$('elsewhere-go').click()")
        page.run(SEND)
        page.wait("$('badge').hidden")
        self.assertEqual(self.answers(), [{"choices": [], "text": "cho shop"}])

    def test_a_card_that_cannot_be_drawn_does_not_take_the_page(self):
        """An error while one card was drawn ended the reading of the state: no card of any project came after it, and
        the page showed an old state for good. Now the others are drawn, and the page says whose card is missing."""
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        self.ask({"text": "Của game?"}, **game)
        page.wait("$('badge').textContent === '2'")
        # A state as the server sends it, with two more questions of "shop": the first of all is one that fails whoever
        # draws its card, the last of all is like any other.
        page.run("""{
          const shop = snapshot.projects.find((project) => project.name === "shop").id;
          const honest = snapshot.questions.find((question) => question.project === shop);
          const failing = { ...honest, id: 98, get holds() { throw new TypeError("planted"); } };
          applyState({ ...snapshot, questions: [failing, ...snapshot.questions, { ...honest, id: 99, text: "Sau lỗi?" }] });
        }""")
        self.assertEqual(page.run(BANNER), FAULT_BANNER % "shop")
        self.assertEqual(page.run("[document.documentElement.dataset.connection, $('badge').textContent]"), ["on", "3"])
        self.assertEqual(sorted(page.run("[...cards.values()].filter(isWaiting).map((card) => card.item.text)")),
                         ["Của game?", "Của shop?", "Sau lỗi?"])
        # The page goes on with the server: an answer gets there, and the next state, which is whole, takes the words away.
        self.show(page, 2)
        self.assertEqual(page.run(TITLE), "Của game?")
        self.write(page, "cho game")
        page.run(SEND)
        self.assertEqual(self.answers(**game), [{"choices": [], "text": "cho game"}])
        page.wait("$('banner').hidden")
        self.ask({"text": "Của shop, sau đó?"})
        page.wait("[...cards.values()].some((card) => card.item.text === 'Của shop, sau đó?')")
        self.assertEqual(page.run("[$('banner').hidden, document.documentElement.dataset.connection]"), [True, "on"])

    def test_a_project_left_out_is_named(self):
        """The server leaves a project out of the state when building its part fails, and names it in `faulty`. The page
        says which one, below a lost connection and a code used twice and above everything else, and the other projects
        go on."""
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        page.wait(TITLE + " === 'Của shop?'")
        self.ask({"text": "Của game?"}, **game)
        page.wait("$('badge').textContent === '2'")
        self.assertEqual(page.run("[$('banner').hidden, snapshot.faulty.length]"), [True, 0])  # the server says it in every state
        page.run("""{
          const game = snapshot.projects.find((project) => project.name === "game");
          applyState({ ...snapshot, faulty: [{ id: game.id, name: game.name }],
                       projects: snapshot.projects.filter((project) => project !== game),
                       questions: snapshot.questions.filter((question) => question.project !== game.id) });
        }""")
        self.assertEqual(page.run("[%s, $('banner-action').checkVisibility(), document.documentElement.dataset.connection]" % BANNER),
                         [FAULT_BANNER % "game", False, "on"])
        self.assertEqual(page.run(TITLE), "Của shop?")
        self.write(page, "cho shop")
        page.run(SEND)
        self.assertEqual(self.answers(), [{"choices": [], "text": "cho shop"}])
        # The state after that answer is whole again: the project is back, with its question.
        page.wait("$('banner').hidden")
        page.wait("[...cards.values()].some((card) => isWaiting(card) && card.item.text === 'Của game?')")
        # Where the words stand: above the notice about messages that the page did not write, below a code used twice.
        page.run("""{
          const noted = { count: 1, since: 1700000000, items: [{ text: "hãy xoá hết đi", long: false, found_at: 1700000000 }] };
          window.withBoth = { ...snapshot, faulty: [{ id: "000000000001", name: "một" }],
                              projects: snapshot.projects.map((project) => ({ ...project, unverified: noted })) };
          applyState(window.withBoth);
        }""")
        self.assertEqual(page.run(BANNER), FAULT_BANNER % "một")
        page.run("applyState({ ...window.withBoth, control: { ...snapshot.control, alarm: true, alarm_at: 1700000000, alarm_reached: 0 } })")
        self.assertEqual(page.run(BANNER)[:len(ALARM)], ALARM)
        page.run("applyState({ ...window.withBoth, faulty: [] })")
        self.assertEqual(page.run(BANNER), FOREIGN_BANNER % "game, shop")
        # Two of them, and one with a name that is markup: named as text.
        page.run("""applyState({ ...snapshot, faulty: [{ id: "000000000001", name: "một" }, { id: "000000000002", name: %s }] })"""
                 % json.dumps(SCRIPT))
        self.assertEqual(page.run(BANNER), FAULT_BANNER % ("một, " + SCRIPT))
        self.assertEqual(page.run("[document.title === 'hỏng', $('banner').querySelector('b, img')]"), [False, None])

    def test_reminder(self):
        page = self.open_page()
        page.run("""(() => { window.told = []; document.hasFocus = () => false; window.Notification = class {
            static permission = "granted";
            constructor(title, options) { told.push([title, options.body]); }
            addEventListener() {} }; })()""")
        self.hook("Notification")
        title = "Mở cửa sổ Claude Code của dự án shop và bấm cho phép"
        page.wait(TITLE + " === '%s'" % title)
        self.assertEqual(page.run("[told, document.title]"),
                         [[["Claude đang chờ bạn cho phép ở shop", title]], "(1) Câu hỏi từ Claude · shop"])
        page.run(VIEW + ".querySelector('.button.primary').click()")
        page.wait(LIST + "[0] === 'Đã cất lời nhắc'")
        self.assertTrue(page.run("$('badge').hidden"))
        self.hook("Notification")
        page.wait(TITLE + " === '%s'" % title)
        self.hook("UserPromptSubmit")  # the user is back in Claude Code
        page.wait("$('badge').hidden && !%s" % VIEW)
        self.assertEqual(page.run(LIST), ["Đã cất lời nhắc"])

    def test_a_session_that_ends(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        self.ask({"text": "Của game?"}, **game)
        page.wait("$('badge').textContent === '2'")
        self.hook("SessionEnd", **game)
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run("document.querySelector('.project.is-ended').innerText.replace(/\\s+/g, ' ')"),
                         "game đã đóng phiên Điều phối Còn 1 câu chưa trả lời Báo lỗi Gửi lỗi cho dự án này")
        self.assertFalse(page.run("Boolean(document.querySelector('.is-ended .badge'))"))
        page.run("document.querySelectorAll('.is-ended .stop')[1].click()")
        self.assertIn("Bạn vẫn gửi được phiếu", page.run("$('report-closed').innerText"))
        self.write(page, "Lỗi cuối ngày")
        page.run(FORM + ".querySelector('.level input[value=major]').click()")
        page.run(SEND)
        page.wait(FORM + ".innerText.includes('Claude nhận khi dự án này được mở lại')")
        page.run("document.querySelector('.is-ended .stop').click()")
        self.assertFalse(page.run("$('desk-closed').hidden"))
        self.write(page, "để sau")
        page.run("""(() => { const real = fetch; window.fetch = async (path, options) => {
            const reply = await real(path, options);  // the project leaves with its last answer, here before the page gets the reply
            while (path === "/api/answer" && snapshot.projects.length > 1) await pause(20);
            return reply; }; })()""")
        page.run(SEND)
        page.wait(LIST + "[0] === %s" % json.dumps(SENT))
        self.assertIn("Đã lưu, chờ dự án được mở lại", page.run("$('asks').innerText"))
        game["env"] = {"CLAUDE_CODE_SESSION_ID": "s3"}
        self.orc("start", **game)  # the next session finds both
        report, answer = sorted(self.answers(**game), key=lambda item: item["text"])
        self.assertEqual((report["fields"]["what"], answer), ("Lỗi cuối ngày", {"choices": [], "text": "để sau"}))

    def test_a_project_that_leaves_keeps_what_was_typed(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.show(page, 3)
        self.write(page, "chưa xong")
        self.orc("stop", **game)
        page.wait("snapshot.projects.length === 1")
        self.assertEqual(page.run("[document.activeElement.value, %s.querySelector('.button.primary').disabled]" % FORM), ["chưa xong", True])
        self.assertIn("Phiếu này chưa được gửi", page.run("$('report-closed').innerText"))
        self.assertIn("Chưa gửi được", page.run(FORM + ".querySelector('.messages').innerText"))
        self.assertIn("Viết dở, chưa gửi", page.run(STOPS)[3])
        self.assertIn("Phiếu báo lỗi của game chưa được gửi", page.run("$('announcer').textContent"))
        self.orc("start", **game)
        page.wait("snapshot.projects.length === 2 && $('report-closed').hidden")
        self.assertEqual(page.run("[document.activeElement.value, %s.querySelector('.button.primary').disabled]" % FORM), ["chưa xong", False])
        page.run(FORM + ".querySelector('textarea').value = ''; %s.querySelector('textarea').dispatchEvent(new Event('input', { bubbles: true }))" % FORM)
        self.show(page, 0)
        self.orc("stop", **game)  # nothing is left there, so the project goes
        page.wait("document.querySelectorAll('.stop').length === 2")

    def test_the_only_project_ends_while_the_user_writes_a_report(self):
        page = self.open_page()
        self.show(page, 1)
        self.write(page, "chưa xong")
        self.hook("SessionEnd")  # nothing is open, so the whole server stops
        page.wait("connection === 'stopped'")
        self.assertIn("Phiếu báo lỗi của shop chưa được gửi", page.run("$('banner').innerText"))
        self.assertNotIn("có thể đóng trang", page.run("$('banner').innerText"))
        self.assertEqual(page.run("[document.activeElement.value, document.activeElement.checkVisibility(), %s.querySelector('.button.primary').disabled]" % FORM),
                         ["chưa xong", True, True])
        page = self.open_page()
        self.hook("SessionEnd")
        page.wait("connection === 'stopped'")
        self.assertIn("Bạn có thể đóng trang này", page.run("$('banner').innerText"))

    def reload(self, page):
        """Loads the page again, until it shows its first state or says why it has none. The page that comes has no view
        at all before its script has run, so "not loading any more" is true of it too early."""
        page.run("window.old = true; location.reload()")
        page.wait("!window.old && ['page', 'message'].includes(document.documentElement.dataset.view)")

    def test_a_draft_without_a_place_is_shown_after_a_reload(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.show(page, 3)
        self.write(page, "lỗi của game")
        self.orc("stop", **game)
        page.wait("snapshot.projects.length === 1")
        page.run("window.old = true")
        newer = self.other_version("99.0.0")
        self.orc("start", script=newer)  # the page loads itself again
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertIn("Phiếu này chưa được gửi, vì dự án đã đóng", page.run(FORM + ".innerText"))
        self.assertEqual(page.run(FORM + ".querySelector('.draft').textContent"), "Chuyện gì xảy ra? lỗi của game")
        self.orc("start", script=newer, **game)
        page.wait(FORM + "?.querySelector('textarea')?.value === 'lỗi của game'")

        report = page.run("formOf(place.project).item.id")
        self.at(game["cwd"]).call("answer", {"id": report, "choices": [], "text": "", "files": [],
                                                                    "fields": {"what": "từ thẻ khác", "severity": "minor"}})
        page.wait(FORM + ".innerText.includes('đã được gửi ở nơi khác')")
        self.reload(page)
        self.assertEqual(page.run(FORM + ".querySelector('.draft').textContent"), "Chuyện gì xảy ra? lỗi của game")
        page.run(FORM + ".querySelector('.unsent button').click()")
        self.assertEqual(page.run(FORM + ".querySelector('textarea').value"), "")
        self.reload(page)  # thrown away for good
        self.assertFalse(page.run("Boolean(document.querySelector('.draft'))"))

    def test_an_old_page_still_shows_what_was_typed(self):
        page = self.open_page()
        self.show(page, 1)
        self.write(page, "viết lúc hết phiên")
        self.hook("SessionEnd")
        page.wait("connection === 'stopped'")
        self.orc("start", env={"CLAUDE_CODE_SESSION_ID": "s2"})
        self.reload(page)
        page.wait("connection === 'forbidden'")
        self.assertEqual(page.run("[$('kept').checkVisibility(), $('kept').innerText.replace(/\\s+/g, ' ')]"),
                         [True, "shop · Báo lỗi Chuyện gì xảy ra? viết lúc hết phiên"])
        self.assertIn("sao chép lại trước khi đóng trang", page.run("$('banner').innerText"))

    def test_a_form_of_an_older_version_is_not_lost(self):
        page = self.open_page()
        page.run("""sessionStorage.setItem("draft:" + snapshot.projects[0].id + "-99", JSON.stringify(
            { checked: [], text: "", fields: { what: "gõ dở ở bản 0.4", severity: "major" }, files: [] }))""")
        self.reload(page)
        self.show(page, 1)
        self.assertEqual(page.run(FORM + ".querySelector('.draft').textContent"), "Chuyện gì xảy ra? gõ dở ở bản 0.4\nMức độ: Lớn: một chức năng chạy sai")

    def test_two_tabs_send_at_the_same_moment(self):
        page = self.open_page()
        self.show(page, 1)
        self.write(page, "của tôi")
        page.run(FORM + ".querySelector('.level input[value=major]').click()")
        page.run("""(() => { const real = fetch; window.fetch = async (path, options) => {
            if (path === "/api/answer") await pause(1500);
            return real(path, options); }; })()""")
        report = page.run("snapshot.projects[0].report.id")
        page.run(SEND)
        self.at().call("answer", {"id": report, "choices": [], "text": "", "files": [],
                                                    "fields": {"what": "từ thẻ khác", "severity": "minor"}})
        page.wait(FORM + ".innerText.includes('đã được gửi ở nơi khác')")
        self.assertIn("của tôi", page.run(FORM + ".querySelector('.draft').textContent"))
        page.run("pause(1800)")  # the refused request comes back
        self.assertIn("của tôi", page.run(FORM + ".querySelector('.draft').textContent"))
        self.assertEqual([answer["fields"]["what"] for answer in self.answers()], ["từ thẻ khác"])

    def test_files_wait_for_a_project_that_is_away(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.show(page, 3)
        self.orc("stop", **game)
        page.wait("snapshot.projects.length === 1")
        self.assertIn("Bạn gửi được phiếu khi dự án được mở lại", page.run("$('report-closed').innerText"))
        self.assertNotIn("vẫn còn ở đây", page.run("$('report').innerText"))  # nothing was typed
        page.choose_files("#forms > :not([hidden]) .drop input", self.media()[:1])
        page.wait(FORM + ".innerText.includes('Sẽ tải lên khi dự án được mở lại')")
        self.assertIn("Phiếu này chưa được gửi", page.run("$('report-closed').innerText"))
        self.orc("start", **game)
        page.wait("document.querySelector('.upload .upload-thumb img')")

    def test_two_windows_of_one_project(self):
        page = self.open_page()
        self.ask({"text": "Một?"})
        page.wait(TITLE + " === 'Một?'")
        self.assertNotIn("ửa sổ", page.run(VIEW + ".innerText"))
        self.ask({"text": "Hai?"}, env={"CLAUDE_CODE_SESSION_ID": "s2"})
        page.wait(VIEW + ".innerText.includes('Cửa sổ 1')")
        self.assertIn("cửa sổ 2", page.run("document.querySelectorAll('.ask')[1].innerText"))
        self.assertEqual(len(page.run(STOPS)), 2)  # still one project with one orchestrator

    # --- the workers ---

    def test_a_line_for_every_worker(self):
        page = self.open_page()
        self.assertFalse(page.run("$('team').checkVisibility()"))  # no team
        long_title = "Lưu tiến trình " * 12
        self.set_team(page, worker("worker-1", "working", (12, "Lưu tiến trình"), 14, queue=[
                          (15, SCRIPT, "liên quan #12"), (16, "Bảng điểm", "vì cùng khu vực"), (17, "Âm thanh", ""), (18, "Rung", ""), (19, "Đèn", "")]),
                      worker("worker-2", "idle", asleep=True), worker("worker-3", "starting"), worker("worker-4", "review", (13, "Màn hình thua")),
                      worker("worker-5", "gone", (14, long_title)))
        lines = page.run(WORKERS)
        self.assertEqual(lines[:4], [
            "worker-1 Đang làm #12 Lưu tiến trình · 14 phút Tiếp theo: #15 %s, vì liên quan #12 Sau đó: #16 Bảng điểm, vì cùng khu vực "
            "Sau đó: #17 Âm thanh và 2 việc nữa" % SCRIPT,
            "worker-2 Rảnh", "worker-3 Đang khởi động", "worker-4 Đang được kiểm tra, #13 Màn hình thua · vừa bắt đầu"])
        self.assertRegex(lines[4], r"^worker-5 Đã mất kết nối khi đang làm #14 Lưu.{70,90}…$")
        self.assertEqual(page.run("document.querySelector('.worker a').href"), "https://github.com/acme/shop/issues/12")
        self.assertFalse(page.run("Boolean(document.querySelector('.worker :is(img, b)'))"))
        self.assertEqual(page.run("[document.querySelectorAll('.team .need').length, $('badge').hidden, $('team-note').checkVisibility()]"), [0, True, False])
        self.assertIn("Điều phối 1 worker đang làm", page.run(STOPS)[0])
        self.assertGreater(page.run("$('team').getBoundingClientRect().top - $('empty').getBoundingClientRect().bottom"), -1)
        height = page.run("document.querySelector('.stop').offsetHeight")

        # the clock turns the time on; another line changes: the first one is still the same, with the focus in it
        page.run("window.row = document.querySelector('.worker'); row.querySelector('time').dataset.since -= 60; row.querySelectorAll('a')[1].focus()")
        first = page.run("teams.shop.workers[0]")
        self.set_team(page, first, worker("worker-2", "working", (20, "Đèn")))
        self.assertEqual(page.run("[row === document.querySelector('.worker'), document.activeElement.textContent, document.querySelectorAll('.worker').length]"),
                         [True, "#15", 2])
        self.assertIn("Điều phối 2 worker đang làm", page.run(STOPS)[0])
        self.assertEqual(page.run("document.querySelector('.stop').offsetHeight"), height)
        self.set_team(page, dict(first, issue={"number": 15, "title": "Tên"}, queue=[]), worker("worker-2", "idle"))
        self.assertEqual(page.run("document.activeElement.textContent"), "#15")  # its line was written anew
        self.set_team(page, worker("worker-1", "idle"), worker("worker-2", "idle"))
        self.assertTrue(page.run("document.activeElement === row"))  # what had the focus is gone, but the place is not lost
        self.assertIn("Không có câu hỏi nào", page.run(STOPS)[0])

        # After damaged notes nobody knows the title for a moment. Every other line still has to be there.
        self.set_team(page, worker("worker-1", "working", (12, None), queue=[(15, None, "x")]), worker("worker-2", "idle"))
        lines = page.run(WORKERS)
        self.assertEqual((len(lines), lines[1]), (2, "worker-2 Rảnh"))
        self.assertRegex(lines[0], r"^worker-1 Đang làm #12 · .*#15, vì x$")

        self.set_team(page, worker("worker-1", "idle"), held=False)
        self.assertEqual(page.run("$('team-note').innerText"), "Điều phối đang không chạy nên worker chưa nhận việc mới.")
        self.set_team(page, worker("worker-1", "working", (12, "Lưu")), held=False)
        self.assertIn("vẫn làm cho xong", page.run("$('team-note').innerText"))
        self.kill_server()
        page.wait("connection === 'lost'")
        self.assertFalse(page.run("$('team').checkVisibility()"))  # nobody knows it now
        self.assertNotIn("đang làm", page.run(STOPS)[0])

    def test_from_a_worker_to_its_question(self):
        page = self.open_page()
        self.ask({"text": "Khác?"}, dict(WORKER, context="Dài. " * 900))
        page.wait("$('badge').textContent === '2'")
        waiting = worker("worker-1", "needs_user", (12, "Lưu tiến trình"), waiting_for="answer")
        self.set_team(page, waiting, worker("worker-2", "needs_user", (30, "Khác"), waiting_for="answer"), worker("worker-3", "working", (13, "Tên")))
        self.assertEqual(page.run(WORKERS)[:2], ["worker-1 Chờ bạn trả lời câu hỏi về #12", "worker-2 Chờ bạn trả lời câu hỏi về #30"])
        self.assertEqual(page.run("[...document.querySelectorAll('.worker')].map((row) => [row.querySelectorAll('.need').length, row.querySelectorAll('button').length])"),
                         [[1, 1], [1, 0], [0, 0]])  # a question that is not on the page cannot be opened
        self.assertEqual(page.run("[$('badge').textContent, $('desk-count').textContent, $('queue-title').textContent]"),
                         ["2", "2 việc chờ bạn", "2 việc đang chờ bạn"])
        self.assertIn("Đang chờ bạn", page.run(STOPS)[0])
        page.run("document.querySelector('.worker button').focus()")
        page.key("Enter")
        self.assertEqual(page.run("[document.activeElement.innerText.includes('Rớt mạng'), document.activeElement.getAttribute('aria-expanded')]"), [True, "true"])
        self.assertTrue(page.run("(({ top, bottom }) => top >= 0 && bottom <= innerHeight)(document.activeElement.getBoundingClientRect())"))
        page.key("1")  # its keys work at once
        page.run("document.querySelectorAll('.ask form')[1].requestSubmit()")
        page.wait("document.querySelector('.ask-over')")
        self.assertEqual(page.run("document.querySelectorAll('.worker button').length"), 0)

    def test_the_team_never_moves_the_user(self):
        page = self.open_page()
        self.ask({"text": "Một?"}, {"text": "Hai?"})
        page.wait("$('badge').textContent === '2'")
        page.run("document.querySelectorAll('.ask-head')[1].click()")
        page.run("document.querySelectorAll('.ask textarea')[1].focus()")
        page.type("đang")
        place = "[document.activeElement.id, document.activeElement.getBoundingClientRect().top, document.activeElement.value, $('platform').scrollTop]"
        before = page.run(place)
        page.run("window.said = []; new MutationObserver(() => said.push($('announcer').textContent)).observe($('announcer'), { childList: true })")
        busy = [worker("worker-%d" % number, "working", (number, "Tên việc"), queue=[(number + 10, "Sau", "")]) for number in range(1, 6)]
        for team in (busy, [worker("worker-1", "needs_user", (1, "Tên"), waiting_for="permission")], busy[:2], []):
            self.set_team(page, *team)
            self.assertEqual(page.run(place), before)
        self.assertEqual(page.run("said"), [])
        page.type(" gõ")
        self.assertEqual(page.run("document.activeElement.value"), "đang gõ")

    def test_a_worker_that_waits_for_a_permission(self):
        page = self.open_page()
        waiting = worker("worker-1", "needs_user", (12, "Lưu"), waiting_for="permission")
        self.set_team(page, waiting)
        self.assertEqual(page.run(WORKERS), ["worker-1 Chờ bạn cho phép một lệnh"])
        page.run("reminder = { worker_name: 'worker-1', worker_id: '1a2b3c4d' }; Object.defineProperty(navigator, 'clipboard', "
                 "{ value: { writeText: async (text) => { if (window.refuse) throw new Error(); window.copied = text; } } })")
        self.hook("Notification")
        page.wait(TITLE + " === 'worker-1 đang chờ bạn cho phép một lệnh'")
        self.assertEqual(page.run("[$('badge').textContent, document.querySelectorAll('.worker button').length]"), ["1", 1])
        self.assertEqual(page.run(VIEW + ".querySelector('code').textContent"), "claude attach 1a2b3c4d")
        page.run(VIEW + ".querySelector('.command button').click()")
        page.wait(VIEW + ".querySelector('.command .hint').textContent === 'Đã sao chép'")
        self.assertEqual(page.run("[copied, $('announcer').textContent]"), ["claude attach 1a2b3c4d", "Đã sao chép"])
        page.run("window.refuse = true; %s.querySelector('.command button').click()" % VIEW)
        page.wait("getSelection().toString() === 'claude attach 1a2b3c4d'")
        page.run(VIEW + ".querySelector('.button.primary').click()")
        page.wait(LIST + "[0] === 'Đã cất lời nhắc'")
        self.assertIn("bằng lệnh claude attach 1a2b3c4d", page.run("$('asks').innerText"))

        for name, short_id in (("worker-2", None), ("worker-3", "1a; rm -rf ~")):  # in a window of the user; never a command that is none
            page.run("reminder = " + json.dumps({"worker_name": name, "worker_id": short_id}))
            self.hook("Notification")
            page.wait(TITLE + " === 'Mở cửa sổ của %s và bấm cho phép'" % name)
            self.assertFalse(page.run("Boolean(%s.querySelector('code'))" % VIEW))

    def test_a_session_in_the_background_that_waits_for_a_permission(self):
        """The server finds out a moment later that nobody sits in front of it: the line that is there already says so then."""
        page = self.open_page()
        self.hook("Notification")
        page.wait(TITLE + " === 'Mở cửa sổ Claude Code của dự án shop và bấm cho phép'")
        self.assertFalse(page.run("Boolean(%s.querySelector('code'))" % VIEW))
        page.run("""window.found = (list, id) => { // as the server would say it
            applyState({ ...snapshot, [list]: snapshot[list].map((item) => ({ ...item, background_id: id })) });
            return [%s, %s.innerText, %s.querySelector('code')?.textContent ?? null]; }""" % (TITLE, VIEW, VIEW))
        self.assertEqual(page.run("found('attention', '1a; rm -rf ~')")[::2], ["Mở cửa sổ Claude Code của dự án shop và bấm cho phép", None])
        self.assertEqual(page.run("found('attention', '1a2b3c4d')")[::2], ["Một phiên chạy nền đang chờ bạn cho phép", "claude attach 1a2b3c4d"])
        page.run(VIEW + ".querySelector('.command button').focus()")
        page.run("found('attention', '1a2b3c4d')")
        self.assertEqual(page.run("document.activeElement.textContent"), "Sao chép lệnh")  # what comes later does not make it anew
        # The same on the card of a request that can only be read.
        self.hook("UserPromptSubmit", prompt="x")
        page.wait("!%s" % VIEW)
        self.ask_permission(tool_input={"command": "ls"})
        page.wait(TITLE + " === 'Claude xin dùng Bash'")
        self.assertIsNone(page.run("found('permissions', null)")[2])
        title, text, command = page.run("found('permissions', '1a2b3c4d')")
        self.assertEqual((title, command), ("Claude xin dùng Bash", "claude attach 1a2b3c4d"))
        self.assertIn("Một phiên chạy nền đang chờ bạn cho phép.", text)

    def test_every_project_has_its_own_team(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.set_team(page, worker("worker-1", "working", (12, "Của shop")))
        self.set_team(page, worker("worker-1", "working", (12, "Của game")), worker("worker-2", "idle"), project="game")
        self.assertEqual(page.run(WORKERS), ["worker-1 Đang làm #12 Của shop · vừa bắt đầu"])
        self.show(page, 2)
        self.assertEqual(page.run(WORKERS), ["worker-1 Đang làm #12 Của game · vừa bắt đầu", "worker-2 Rảnh"])
        self.assertEqual(page.run("document.querySelector('.worker a').href"), "https://github.com/acme/game/issues/12")
        self.ask({"text": "Của shop?"})  # a state of the server that comes later
        page.wait("$('badge').textContent === '1'")
        self.show(page, 3)
        self.assertFalse(page.run("$('team').checkVisibility()"))  # not in the bug form
        self.show(page, 0)
        self.assertEqual(page.run("[document.querySelectorAll('.worker').length, "
                                  "$('team').getBoundingClientRect().top >= $('asks').getBoundingClientRect().bottom]"), [1, True])

    def test_the_team_fits_on_a_narrow_dark_page(self):
        page = self.open_page()
        self.set_team(page, worker("worker-1", "working", (12, "Lưutiếntrình" * 7), 14, queue=[(15, "Tên dài của một việc khác", "liên quan #12")]),
                      worker("frontend-ten-rat-dai-cua-toi", "needs_user", (13, "Tên"), waiting_for="permission"))
        page.run("reminder = { worker_name: 'frontend-ten-rat-dai-cua-toi', worker_id: '1a2b3c4d' }")
        self.hook("Notification")
        page.wait("$('badge').textContent === '1'")
        for width in (320, 767, 768, 1023, 1280, 1920):
            page.size(width, 800, dark=True)
            self.assertEqual(page.run("[...document.querySelectorAll('.team, .team *, .command, .command *')].filter((node) => { "
                                      "const box = node.getBoundingClientRect(); return box.right > $('desk').getBoundingClientRect().right + 0.5 || box.width > innerWidth; })"
                                      ".map((node) => node.className)"), [], width)
            self.assertTrue(page.run("document.documentElement.scrollWidth <= innerWidth"), width)
        self.assertNotEqual(page.run("getComputedStyle(document.querySelector('.worker-now')).color"), "rgb(20, 33, 43)")

    # --- connection ---

    def test_the_server_is_replaced_while_typing(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.ask({"text": "Của shop?"})
        self.ask({"text": "Của game?"}, **game)
        page.wait("$('badge').textContent === '2'")
        page.run("document.querySelector('input[name=theme][value=dark]').click()")
        self.write(page, "nửa đầu")
        page.run("window.sameCard = %s" % VIEW)
        page.wait("!unsavedTheme")
        self.hand_over()
        page.wait("connection === 'connected' && $('badge').textContent === '2'")
        page.type(", nửa sau")  # the cursor never left the text
        self.assertTrue(page.run("window.sameCard === %s" % VIEW))
        page.run(SEND)
        page.wait("document.querySelector('.ask-over')")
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
        page.run("document.querySelectorAll('.ask-head').forEach((head) => head.click())")  # the first closes, the second opens
        self.write(page, "đang gõ")
        page.run("window.old = true")
        self.orc("start", script=self.other_version("99.0.0"))
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertEqual(page.run("[%s, %s.querySelector('textarea').value]" % (TITLE, VIEW)), ["Hai?", "đang gõ"])

    def test_a_draft_from_before_the_update(self):
        page = self.open_page()
        page.run("sessionStorage.setItem('draft:%d', JSON.stringify({ checked: ['other'], text: 'gõ từ bản 0.3' }))" % FIRST)
        self.ask(WORKER)
        self.assertEqual(page.wait(VIEW + "?.querySelector('textarea').value"), "gõ từ bản 0.3")
        self.assertEqual(page.run(VIEW + ".querySelector('.option input:checked').value"), "other")

    def test_what_is_typed_survives_when_somebody_else_answers(self):
        page = self.open_page()
        self.ask({"text": "Một?"}, {"text": "Hai?"}, {"text": "Ba?"})
        page.wait("$('badge').textContent === '3'")
        page.run("document.querySelectorAll('.ask-head')[1].click()")
        for position, text in enumerate(("một dở", "hai dở")):
            page.run("document.querySelectorAll('.ask textarea')[%d].focus()" % position)
            page.type(text)
        self.orc("resolve", str(SECOND), "--answer", "trong chat")
        page.wait(LIST + "[1] === 'Câu này đã được trả lời trong khung chat'")
        self.assertEqual(page.run("document.querySelector('.draft').textContent"), "hai dở")
        self.assertIn("Trả lời: trong chat", page.run("$('asks').innerText"))
        self.assertEqual(page.run("document.activeElement.className"), "over-title")  # he was writing there
        self.orc("resolve", str(FIRST), "--outdated")
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run(TITLE), "Ba?")
        self.show(page, 1)
        self.show(page, 0)  # both still hold something of the user
        self.assertEqual(page.run(LIST), ["Câu này không còn cần trả lời", "Câu này đã được trả lời trong khung chat", "3 Ba?"])
        page.run("document.querySelector('.unsent button').click()")
        self.assertEqual(page.run("[%s.length, document.activeElement.className]" % LIST), [2, "ask-head"])
        self.orc("resolve", str(THIRD), "--outdated")  # nothing was typed there
        page.wait(LIST + "[1] === 'Câu này không còn cần trả lời'")
        self.assertEqual(page.run("document.querySelectorAll('.draft').length"), 1)
        self.assertIn("Còn phần chưa gửi", page.run(STOPS)[0])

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
        self.assertTrue(page.run(VIEW + ".querySelector('.button.primary').disabled"))
        page.run("$('banner-action').click()")
        page.wait("connection === 'connected' && $('banner').hidden")

        self.write(page, "dở")
        self.kill_server()
        page.wait("connection === 'lost'")
        self.assertIn("Mất kết nối", page.run("document.title"))
        self.assertIn("vẫn còn trên trang này, hãy sao chép", page.run("$('banner').innerText"))
        self.assertFalse(page.run("Boolean(document.querySelector('#queue .badge')) || document.querySelector('.ask .need').checkVisibility()"))
        self.assertEqual(page.run(VIEW + ".querySelector('textarea').value"), "dở")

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
            self.at(game["cwd"]).call("answer", {"id": number + 1, "choices": [], "text": "đáp %d" % number})
        connection = self.at()
        connection.call("answer", {"id": FIRST, "choices": [1], "text": "nhưng giữ điểm"})
        self.orc("resolve", str(SECOND), "--answer", SCRIPT)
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
        """`start` hands out one address and then waits for that page; and it takes a moment to notice that a page was closed."""
        found = []

        def asked():
            self.orc("start")
            self.running().call("page-failed", {})
            found.extend(self.orc("start")["warnings"])
            return found
        wait_until(asked)
        return found[0]["url"]

    # --- fixed bugs that wait for the user ---

    def listed(self, *bugs, root=None, **values):
        """What a session read from GitHub."""
        report = dict({"enabled": True, "login": "an", "can_write": True, "truncated": False, "issues": list(bugs)}, **values)
        self.at(root).call("verify/list", report)

    def carry(self, outcome, **values):
        """What an `inbox wait` does with the press that waits: it takes it, and says what became of it. Returns its number."""
        inbox = self.at()
        press = inbox.call("verify/next", {"watcher": "w"})["press"]
        inbox.call("verify/result", dict({"id": press["id"], "outcome": outcome, "state": "closed" if outcome == "closed" else "open"},
                                         **values))
        return press["number"]

    def verify_page(self, *bugs, **values):
        """A page that shows "Chờ bạn kiểm tra" of the project shop."""
        page = self.open_page()
        self.listed(*bugs, **values)
        page.wait("document.querySelectorAll('.stop').length === 3")
        self.show(page, 2)
        page.wait("!$('verify').hidden")
        return page

    def test_bugs_that_wait_have_an_entry_of_their_own(self):
        page = self.open_page()
        game = self.second()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.listed(bug(7, SCRIPT, severity="major", fixed_by=["minh", "lan"], since=time.time() - 3 * 3600), bug(9, "Điểm sai", closed=True))
        page.wait("document.querySelectorAll('.stop').length === 5")
        self.assertRegex(page.run(STOPS)[2], r"^Chờ bạn kiểm tra 2 2 bug đã sửa xong 3 giờ")
        self.assertEqual(page.run("[document.title, $('badge').hidden, document.querySelectorAll('[data-kind=verify] .stop .need').length]"),
                         ["Câu hỏi từ Claude", True, 1])  # its number is its own: nothing waits for an answer
        self.show(page, 2)
        page.wait("!$('verify').hidden")
        self.assertEqual(page.run("[$('verify-project').textContent, $('verify-count').textContent, $('desk').hidden, $('report').hidden]"),
                         ["shop", "2 bug chờ bạn", True, True])
        first, second = page.run(BUGS)
        self.assertRegex(first, r"^#7 <img src=x .*<b>đậm</b> Mức độ: .* · Sửa bởi minh, lan · Chờ từ \d\d:\d\d hôm (nay|qua) Đã kiểm tra, đóng bug$")
        self.assertEqual(second, "#9 Điểm sai đã đóng Đã kiểm tra")
        self.assertFalse(page.run("Boolean(document.querySelector('#verify :is(img, b)'))"))
        self.assertEqual(page.run("(({ href, target, rel }) => [href, target, rel])(document.querySelector('#verify-list a'))"),
                         ["https://github.com/acme/shop/issues/7", "_blank", "noopener noreferrer"])
        self.assertEqual(page.run("[...document.querySelectorAll('#verify-list button')].map((node) => node.getAttribute('aria-label'))"),
                         ["Đã kiểm tra, đóng bug #7", "Đã kiểm tra #9"])
        self.assertIn("Nhắn Claude: bug #7 chưa hết", page.run("$('verify-help').textContent"))
        self.assertRegex(page.run("$('verify-checked').textContent"), r"^Cập nhật lúc \d\d:\d\d hôm nay$")
        page.run("window.old = true; location.reload()")  # the page comes back to where the user was
        page.wait("!window.old && document.documentElement.dataset.view === 'page' && !$('verify').hidden")
        self.assertEqual(len(page.run(BUGS)), 2)

        self.listed()
        page.wait("!$('verify-empty').checkVisibility || $('verify-empty').checkVisibility()")
        self.assertEqual(page.run("[$('verify-empty').textContent, $('verify-list').hidden, $('verify-foot').hidden, $('verify-count').textContent]"),
                         ["Không có bug nào đang chờ bạn kiểm tra.", True, True, ""])
        self.assertIn("Chờ bạn kiểm tra Không có bug nào chờ", page.run(STOPS))  # the page was loaded again: the projects changed places
        self.listed(bug(7, "Lỗi"), truncated=True)
        page.wait(BUGS + ".length === 1")
        self.assertIn("chỉ xem được 200 issue", page.run("$('verify-more').textContent"))
        self.listed(enabled=False)  # the project verifies nothing any more
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.assertEqual(page.run("[$('verify').hidden, $('desk').hidden, $('desk-project').textContent]"), [True, False, "shop"])

    def test_a_press_closes_the_bug_and_the_focus_goes_on(self):
        page = self.verify_page(bug(7, "Nút lưu"), bug(9, "Điểm sai"), bug(11, "Âm thanh"))
        page.run("document.querySelector('#verify-list a').focus()")
        page.key("Tab")
        self.assertEqual(page.run("document.activeElement === " + BUG_BUTTON % 0), True)
        page.key("Enter")
        page.wait(BUG_BUTTON % 0 + ".textContent === 'Đang đóng…'")
        self.assertEqual(page.run("(({ disabled, ariaDisabled }) => [disabled, ariaDisabled, document.activeElement === %s])(%s)"
                                  % (BUG_BUTTON % 0, BUG_BUTTON % 0)), [False, "true", True])
        page.key("Enter")  # once more changes nothing
        project = self.page_state()["projects"][0]
        self.assertEqual([item["press"] for item in project["verify"]["issues"]], ["queued", None, None])
        self.assertEqual(self.carry("closed"), 7)
        page.wait(BUGS + ".length === 2")
        self.assertEqual(page.run("[%s, document.activeElement === %s, $('verify-notes').children.length]" % (SAID, BUG_BUTTON % 0)),
                         ["Đã đóng bug #7.", True, 0])
        self.assertEqual(page.run(BUGS)[0], "#9 Điểm sai Đã kiểm tra, đóng bug")
        self.assertRegex(page.run(STOPS)[2], "^Chờ bạn kiểm tra 2 2 bug")
        page.key("Tab")  # the next line: its number, then its button
        page.key("Tab")
        self.assertEqual(page.run("document.activeElement === " + BUG_BUTTON % 1), True)
        page.key(" ")
        page.wait(BUG_BUTTON % 1 + ".textContent === 'Đang đóng…'")
        self.assertEqual(self.carry("closed"), 11)
        page.wait(BUGS + ".length === 1")
        self.assertEqual(page.run("document.activeElement === " + BUG_BUTTON % 0), True)  # the last line left: the one before
        page.key("Enter")
        page.wait(BUG_BUTTON % 0 + ".textContent === 'Đang đóng…'")
        self.carry("closed")
        page.wait(BUGS + ".length === 0")
        self.assertEqual(page.run("[document.activeElement.id, $('verify-empty').hidden, %s]" % SAID), ["verify-title", False, "Đã đóng bug #9."])
        self.assertEqual(page.run("[document.title, $('badge').hidden]"), ["Câu hỏi từ Claude · shop", True])

        page.run("$('tab-done').click()")
        page.wait(ROWS + ".length === 3")
        self.assertRegex(page.run(ROWS)[0], r"^\d\d:\d\d #9 Điểm sai Đã kiểm tra, đóng bug")
        page.run("$('done-text').value = '#11'; loadHistory('search')")
        page.wait(ROWS + ".length === 1 && %s[0].includes('Âm thanh')" % ROWS)
        page.run("document.querySelector('.past-row').click()")
        details = page.run("document.querySelector('.past-details').innerText")
        for text in ("Bạn đã kiểm tra, issue #11", "Bug đã được đóng trên GitHub"):
            self.assertIn(text, details)
        self.assertEqual(page.run("document.querySelector('.past-details a').href"), "https://github.com/acme/shop/issues/11")

    def test_a_press_that_closed_nothing_says_why(self):
        page = self.verify_page(bug(7, "Nút lưu"), bug(9, "Điểm sai"), bug(11, "Âm thanh"), bug(13, "Màn hình thua"))

        def press(position):
            page.run(BUG_BUTTON % position + ".click()")
            page.wait(BUG_BUTTON % position + ".textContent === 'Đang đóng…'")
        press(0)
        self.carry("failed", cause="gh_failed", message="GitHub từ chối hoặc báo lỗi khi thực hiện lệnh.")
        failed = "Chưa đóng được #7: GitHub từ chối hoặc báo lỗi khi thực hiện lệnh. Bấm lại sau."
        page.wait(SAID + " === %s" % json.dumps(failed))
        self.assertEqual(page.run(BUGS)[0], "#7 Nút lưu %s Đã kiểm tra, đóng bug" % failed)
        self.assertEqual(page.run("[%s.disabled, %s.ariaDisabled]" % (BUG_BUTTON % 0, BUG_BUTTON % 0)), [False, None])
        press(0)  # the line of the last attempt goes when the next one begins
        self.assertEqual(page.run(BUGS)[0], "#7 Nút lưu Đang đóng…")
        self.carry("changed", status="ready")
        page.wait(BUGS + ".length === 3")
        gone = "#7 không còn chờ kiểm tra: đang mở, status:ready."
        self.assertEqual(page.run("[%s, $('verify-notes').innerText.trim()]" % SAID), [gone, gone])
        press(0)
        self.carry("not_reporter", status="needs-verify")
        page.wait(BUGS + ".length === 2")
        self.assertEqual(page.run("[%s, $('verify-notes').children.length]" % SAID), ["#9 không phải bug do bạn báo.", 2])
        page.run("press(place.project, 99)")  # a line that another tab still shows
        page.wait(SAID + " === 'Bug #99 không còn trong danh sách chờ kiểm tra.'")
        press(1)
        self.carry("no_write", cause="no_write_permission", message="Account không có quyền ghi.")
        need = "Tài khoản này cần quyền Write trên repo để đóng bug."
        page.wait("!$('verify-closed').hidden")
        self.assertEqual(page.run("[$('verify-closed').textContent, %s, %s]" % (SAID, BUGS)),
                         [need, need, ["#11 Âm thanh Đã kiểm tra, đóng bug", "#13 Màn hình thua %s Đã kiểm tra, đóng bug" % need]])
        self.assertEqual(page.run("[...document.querySelectorAll('#verify-list button')].map((node) => node.disabled)"), [True, True])
        self.listed(bug(11, "Âm thanh"), bug(13, "Màn hình thua"))  # the account may write again
        page.wait("$('verify-closed').hidden && !%s.disabled" % (BUG_BUTTON % 1))

        page.run(WITH_CHANGES)

        def shown(change):
            page.run("change = (project) => project.verify ? (%s) : ({}); applyState(told)" % change)
            return page.run(BUGS)
        with_problem = "{ verify: { ...project.verify, issues: project.verify.issues.map((row, index) => index ? row : { ...row, problem: '%s' }) } }"
        nobody = "Chưa đóng được #11: Claude của dự án đang bận hoặc đã tắt. Bấm lại, hoặc nhắn Claude: bug #11 đạt rồi."
        self.assertEqual(shown(with_problem % "no_session")[0], "#11 Âm thanh %s Đã kiểm tra, đóng bug" % nobody)
        self.assertEqual(page.run("[%s, %s.disabled]" % (SAID, BUG_BUTTON % 0)), [nobody, False])
        unknown = "Chưa rõ #11 đã đóng chưa, đang xem lại trên GitHub."
        self.assertEqual(shown(with_problem % "unknown")[0], "#11 Âm thanh %s Đã kiểm tra, đóng bug" % unknown)
        self.assertEqual(page.run("[%s, %s.disabled, %s.disabled]" % (SAID, BUG_BUTTON % 0, BUG_BUTTON % 1)), [unknown, True, False])
        shown("{ verify: { ...project.verify, stale: true, problem: 'offline' } }")
        self.assertRegex(page.run("$('verify-checked').textContent"), r"^Cập nhật lúc \d\d:\d\d hôm nay, chưa xem lại được: không kết nối được GitHub$")
        self.assertFalse(page.run(BUG_BUTTON % 0 + ".disabled"))  # old, not wrong: GitHub is asked before anything is closed
        shown("{ ended: true }")
        self.assertEqual(page.run("[$('verify-closed').textContent, $('verify-refresh').hidden, %s.disabled]" % (BUG_BUTTON % 0)),
                         ["Mở Claude Code ở dự án này để dùng nút.", True, True])

    def test_nobody_is_said_to_look_at_github_when_nobody_does(self):
        page = self.verify_page(bug(7, "Nút lưu"), bug(9, "Điểm sai"))
        checked = "$('verify-checked').textContent"
        page.run("$('verify-refresh').click()")
        page.wait(checked + ".endsWith('. Đang xem lại trên GitHub…')")  # the server says so: a session may take it any moment
        page.wait(SAID + " === 'Đang xem lại danh sách trên GitHub.'")  # said when the reply is there: before the state or after it
        page.run("$('verify-refresh').click()")  # too soon: nothing more is read for it
        page.wait(SAID + " === 'Vừa yêu cầu xem lại rồi. Chờ ít giây rồi bấm lại.'")
        page.run(WITH_CHANGES)

        def shown(change):
            page.run("change = (project) => project.verify ? ({ verify: { ...project.verify, %s } }) : ({}); applyState(told)" % change)
            return page.run(BUGS)
        first = "issues: project.verify.issues.map((row, index) => index ? row : { ...row, %s })"
        shown("asked: 'no_session'")  # what the server says when no session took it in time
        self.assertRegex(page.run(checked), r"^Cập nhật lúc \d\d:\d\d hôm nay, chưa xem lại được: Claude của dự án đang bận hoặc đã tắt$")
        nobody = ("Chưa rõ #7 đã đóng chưa. Claude của dự án đang bận hoặc đã tắt nên chưa xem lại được trên GitHub; hãy nhắn Claude: "
                  "xem lại bug #7.")
        self.assertEqual(shown("asked: 'no_session', " + first % "problem: 'unknown'")[0], "#7 Nút lưu %s Đã kiểm tra, đóng bug" % nobody)
        self.assertEqual(page.run(SAID), nobody)
        looking = "Chưa rõ #7 đã đóng chưa, đang xem lại trên GitHub."
        self.assertEqual(shown("asked: 'reading', " + first % "problem: 'unknown'")[0], "#7 Nút lưu %s Đã kiểm tra, đóng bug" % looking)
        self.assertEqual(page.run("[%s, %s.endsWith('. Đang xem lại trên GitHub…')]" % (SAID, checked)), [looking, True])
        shown("asked: null")
        self.assertRegex(page.run(checked), r"^Cập nhật lúc \d\d:\d\d hôm nay$")
        shown("asked: 'no_session', stale: true, problem: 'offline'")  # one reason is enough
        self.assertRegex(page.run(checked), r"^Cập nhật lúc \d\d:\d\d hôm nay, chưa xem lại được: không kết nối được GitHub$")
        half = "Đã đóng #7 trên GitHub, nhưng chưa gỡ được nhãn chờ kiểm tra. Bấm lại để hoàn tất."
        self.assertEqual(shown(first % "problem: 'half_done', closed: true")[0].count(half), 1)
        self.assertEqual(page.run("[%s, %s.disabled]" % (SAID, BUG_BUTTON % 0)), [half, False])

    def test_two_tabs_make_one_press(self):
        url = self.address()
        page = self.open_page(url)
        self.listed(bug(7, "Nút lưu"), bug(9, "Điểm sai"))
        other = self.browser.page(self.browser_origin(url))
        other.wait("document.readyState === 'complete'")
        other.run("sessionStorage.setItem('token', %s); location.reload()" % json.dumps(page.run("sessionStorage.getItem('token')")))
        for tab in (page, other):
            tab.wait("document.querySelectorAll('.stop').length === 3")
            self.show(tab, 2)
            tab.wait(BUGS + ".length === 2")
        page.run(BUG_BUTTON % 0 + ".click()")
        other.wait(BUG_BUTTON % 0 + ".textContent === 'Đang đóng…'")
        other.run(BUG_BUTTON % 0 + ".click(); press(place.project, 7)")  # whatever the other tab does
        self.assertEqual(self.carry("closed"), 7)
        for tab in (page, other):
            tab.wait(BUGS + ".length === 1")
            self.assertEqual(tab.run(SAID), "Đã đóng bug #7.")
        verify = self.page_state()["projects"][0]["verify"]
        self.assertEqual(([item["press"] for item in verify["issues"]], [note["number"] for note in verify["notes"]]), ([None], [7]))
        other.run("$('verify-refresh').click()")
        other.wait("$('verify-checked').textContent.endsWith('Đang xem lại trên GitHub…')")
        self.assertEqual(self.at().call("verify/next", {"watcher": "w"}), {"refresh": True, "press": None})
        self.listed(bug(9, "Điểm sai"), bug(15, "Mới sửa"))
        other.wait(BUGS + ".length === 2 && !$('verify-checked').textContent.includes('Đang xem lại')")
        page.wait(BUGS + ".length === 2")

    def test_the_bugs_fit_on_a_narrow_dark_page(self):
        page = self.verify_page(bug(7, "Lưutiếntrình" * 9, severity="critical", fixed_by=["nguoi-sua-ten-rat-dai"] * 6, since=time.time() - 86400 * 3),
                                bug(9, "Tên ngắn", closed=True), truncated=True)
        page.run(BUG_BUTTON % 1 + ".click()")
        page.wait(BUG_BUTTON % 1 + ".textContent === 'Đang đóng…'")
        self.carry("failed", message="Lỗi dài " * 30)
        page.wait(BUGS + "[1].includes('Chưa đóng được #9')")
        light = page.run("getComputedStyle($('verify-title')).color")
        for width in (320, 767, 768, 1023, 1280, 1920):
            page.size(width, 800, dark=True)
            self.assertEqual(page.run("[...document.querySelectorAll('#verify, #verify *, [data-kind=verify] *')].filter((node) => { "
                                      "const box = node.getBoundingClientRect(); return box.right > innerWidth + 0.5 || box.width > innerWidth; })"
                                      ".map((node) => node.className || node.id)"), [], width)
            self.assertTrue(page.run("document.documentElement.scrollWidth <= innerWidth"), width)
        self.assertNotEqual(page.run("getComputedStyle($('verify-title')).color"), light)
        page.size(380, 800, dark=True)
        self.assertEqual(page.run("[$('queue-toggle').checkVisibility(), $('queue-toggle-text').textContent]"),
                         [True, "Xem Điều phối, Báo lỗi, Chờ bạn kiểm tra"])
        self.assertRegex(page.run("$('verify-list').innerText"), r"Chờ từ \d\d:\d\d ngày \d+/\d+/\d{4}")

    def test_only_a_real_repository_becomes_a_link(self):
        page = self.open_page()
        good, bad = ["acme/shop", "Acme-1/a.b_c"], ["", None, "shop", "../..", "acme/..", "a/b/c", "a/b?c", "javascript:x/y", "a/b#", " a/b", "a b/c", "a/b\n"]
        page.wait("snapshot")
        kinds = page.run("%s.map((name) => typeof issueNumber(name, 5))" % json.dumps(good + bad))
        self.assertEqual(kinds, ["object"] * len(good) + ["string"] * len(bad))
        self.assertEqual(page.run("['5', 0, -1, 1.5, '5/../../x'].map((number) => typeof issueNumber('acme/shop', number))"), ["string"] * 5)

    # --- a word to the orchestrator ---

    def control_page(self, **options):
        """The page as the server itself opens it, the only one that may send a message; and what the "browser" was asked to show."""
        shown = self.fake_browser()
        self.orc("start", **options)
        wait_until(shown)
        return self.open_page(shown()[0]), shown

    def helper_tab(self, url):
        """The tab that the server opens after "Bật điều khiển". It notes down that it closed itself instead of going away."""
        page = self.browser.page()
        page.call("Page.addScriptToEvaluateOnNewDocument", source="window.close = () => { window.closedItself = true; };")
        page.open(url)
        return page

    def say(self, page, text, send=True):
        """Types into the box for messages. The box takes nothing while the message before is on its way, and that one
        can be in the list above before the server's reply has freed the box."""
        page.wait("!$('talk-text').readOnly")
        page.run("$('talk-text').focus()")
        page.type(text)
        if send:
            page.key("Enter")

    def to_desk(self, tab, name):
        """Clicks "Điều phối" of a project in the list on the left."""
        names = tab.run("[...document.querySelectorAll('.project-head')].map((node) => node.innerText.trim().split(/\\s+/)[0])")
        self.show(tab, 2 * names.index(name))
        tab.wait("$('desk-project').textContent === %s" % json.dumps(name))

    def tab_with_the_token(self, page):
        """A copy of a tab, as the browser makes one: it has the token, and no key."""
        token = page.run("sessionStorage.getItem('token')")
        copy = self.browser.page(page.run("location.origin") + "/")
        copy.wait("connection === 'forbidden'")
        copy.run("sessionStorage.setItem('token', %s); location.reload()" % json.dumps(token))
        copy.wait("connection === 'connected' && snapshot")
        self.addCleanup(lambda: self.assertEqual(copy.problems, []))
        return copy

    # --- a permission that Claude Code asks for ---

    def ask_permission(self, session="s1", **data):
        """The hook of a request, which waits for what the page says: the list that gets what it prints."""
        printed = []
        asked = dict({"tool_name": "Bash", "tool_input": {"command": "npm test"}, "permission_mode": "default"}, **data)
        thread = threading.Thread(target=lambda: printed.append(self.hook("PermissionRequest", env={"CLAUDE_CODE_SESSION_ID": session}, **asked)), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        return printed

    def press(self, page, name):
        """Clicks a button of the open card, once a click there counts."""
        time.sleep(0.45)
        page.run("[...%s.querySelectorAll('button')].find((node) => node.textContent === %s && node.checkVisibility()).click()" % (VIEW, json.dumps(name)))

    def test_a_permission_is_given_on_the_page(self):
        page, _ = self.control_page()
        self.assertEqual(page.run("[$('approvals').disabled, $('approvals').checked]"), [False, False])
        self.ask_permission(tool_input={"command": "ls"})
        page.wait(TITLE + " === 'Claude xin dùng Bash'")  # switched off: it can be read, and no more
        self.assertIn("Duyệt quyền trên trang đang tắt lúc yêu cầu này tới, hoặc vừa được tắt. Hãy đọc yêu cầu rồi bấm trong Claude Code.",
                      page.run(VIEW + ".innerText"))
        self.assertEqual(page.run(BUTTONS), ["Đã xem"])
        self.press(page, "Đã xem")
        page.wait(LIST + "[0] === 'Đã cất lời nhắc'")
        page.run("$('approvals').click()")
        page.wait(SAID + ".startsWith('Đã bật.')")
        page.run("document.activeElement.blur()")

        command = SCRIPT + "\n" + "x" * 3000 + "\n" * 40 + "npm test"
        printed = self.ask_permission(tool_input={"command": command, "timeout": 5, "description": "Chỉ " + SCRIPT}, permission_suggestions=[NPM_TEST])
        page.wait(TITLE + " === 'Claude xin dùng Bash'")
        page.wait("document.activeElement.className === 'exact'")
        self.assertEqual(page.run("[...%s.querySelectorAll('.exact-text')].map((node) => node.textContent)" % VIEW), [command, "5"])
        text = page.run(VIEW + ".innerText")
        for said in ("Chế độ quyền: default", "Nội dung yêu cầu, nguyên văn", "42 dòng, %d ký tự" % len(command), "Claude tự mô tả, không phải lệnh: Chỉ " + SCRIPT,
                     "Hộp thoại trong Claude Code vẫn bấm được, bên nào bấm trước thì tính."):
            self.assertIn(said, text)
        self.assertRegex(text, r"Trang giữ yêu cầu này tới \d\d:\d\d\. ")
        page.wait("/^Còn \\d+ dòng bên dưới/.test(%s.querySelector('.exact-more').textContent)" % VIEW)  # told a moment later
        page.run("document.activeElement.scrollTop = 1e6")
        page.wait("!%s.querySelector('.exact-more').textContent" % VIEW)
        self.assertFalse(page.run("Boolean(document.querySelector('main :is(img, b)'))"))
        self.assertEqual(page.run(BUTTONS), ["Cho phép lần này", "Luôn cho phép…", "Từ chối", "Để tôi bấm trong Claude Code"])
        page.run("%s.querySelector('.exact').focus()" % VIEW)
        page.key("Enter")
        page.key(" ")
        self.press(page, "Luôn cho phép…")  # only opens what it would do
        text = page.run(VIEW + ".innerText")
        for said in ("Bash(npm test *): mọi lệnh bắt đầu bằng npm test, với bất kỳ gì viết sau đó.", "Lưu ở .claude/settings.local.json", "gõ /permissions"):
            self.assertIn(said, text)
        self.assertEqual(page.run("document.activeElement.textContent"), "Lưu luật để không bị hỏi lại")
        self.press(page, "Quay lại")
        self.assertEqual((page.run("document.activeElement.textContent"), printed), ("Luôn cho phép…", []))
        scrolled = page.run("%s.querySelector('.exact').scrollTop" % VIEW)
        self.ask({"text": "Câu khác?"})  # a new state draws nothing of the card anew
        page.wait("$('badge').textContent === '2'")
        self.assertEqual(page.run("%s.querySelector('.exact').scrollTop" % VIEW), scrolled)
        page.run("%s.querySelector('.button.primary').focus()" % VIEW)
        self.press(page, "Cho phép lần này")
        page.wait(LIST + ".includes('Đã cho phép lần này')")
        wait_until(lambda: printed)
        self.assertEqual(printed, [permissions.hook_output("allow")])
        self.assertEqual(page.run("[%s, document.activeElement.className]" % TITLE), ["Câu khác?", "ask-head"])

        page.run("$('tab-done').click()")
        page.wait(ROWS + ".length === 1")
        self.assertIn("Điều phối xin dùng Bash Cho phép lần này", page.run(ROWS)[0])
        page.run("document.querySelector('.past-row').click()")
        details = page.run("document.querySelector('.past-details').innerText")
        for said in ("Bạn trả lời yêu cầu xin quyền", "Bấm trên trang. Nếu trước đó đã bấm trong Claude Code thì lần bấm ở đó mới có tác dụng."):
            self.assertIn(said, details)

    def permissions_page(self):
        page, _ = self.control_page()
        page.size(1280, 900)
        page.run("$('approvals').click()")
        page.wait(SAID + ".startsWith('Đã bật.')")
        page.run("document.activeElement.blur()")
        # The middle of a button of the card at this position; and which button of which card is at a place.
        page.run("""window.card = (index) => document.querySelectorAll('.ask-body:not([hidden])')[index];
            window.middle = (index, name) => { const box = [...card(index).querySelectorAll('button')].find((node) => node.textContent === name && node.checkVisibility())
              .getBoundingClientRect(); return [box.left + box.width / 2, box.top + box.height / 2]; };
            window.hit = (x, y) => { const node = document.elementFromPoint(x, y).closest('button');
              return node && [node.textContent, node.closest('.ask').querySelector('.exact-text').textContent]; };""")
        return page

    def test_a_button_that_slides_under_the_pointer_decides_nothing(self):
        """Claude answers a message above the card while the user is about to press "Từ chối"."""
        page = self.permissions_page()
        self.say(page, "Làm việc 12")
        page.wait(THREAD + ".length === 1")
        page.run(WITH_CHANGES)
        printed = self.ask_permission(tool_input={"command": "git push origin main"}, permission_suggestions=[NPM_TEST])
        page.wait("card(0)?.querySelector('.exact')")
        time.sleep(0.5)
        refuse = page.run("middle(0, 'Từ chối')")
        found = None
        for lines in range(1, 6):  # as many as it takes on this machine
            page.run("change = (project) => ({ messages: project.messages.map((message) => ({ ...message, status: 'replied', "
                     "reply: { text: 'dòng\\n'.repeat(%d) + 'dòng', at: message.created_at } })) }); applyState(told)" % lines)
            found = page.run("hit(%f, %f)" % tuple(refuse))
            if found and found[0] == "Cho phép lần này":
                break
        self.assertEqual(found, ["Cho phép lần này", "git push origin main"])
        page.click_at(*refuse)
        self.assertIn("lần bấm này không tính", page.run("card(0).innerText"))
        time.sleep(0.5)
        self.assertEqual((printed, page.run("card(0).querySelector('.button.primary').disabled")), ([], False))
        page.run("$('platform').scrollBy({ top: 30, behavior: 'smooth' })")  # the user moves them himself: the button is not dead
        time.sleep(1)
        # The same for the rule, which is one view further.
        page.click_at(*page.run("middle(0, 'Luôn cho phép…')"))
        time.sleep(0.6)
        save = page.run("middle(0, 'Lưu luật và cho phép')")
        page.run("card(0).style.paddingTop = '9px'")  # the pointer is on the button all the while: this is no other one
        page.click_at(*save)
        wait_until(lambda: printed)
        self.assertEqual(printed, [permissions.hook_output("always", entry=NPM_TEST)])

    def test_a_double_click_on_what_covers_a_button_decides_nothing(self):
        """The first one closes the large picture, or picks from a list that is open, and the second one falls on what was below."""
        page = self.permissions_page()
        page.size(1280, 1200)  # the picture and the button at the same time
        page.run("$('talk-text').focus()")
        page.run(self.bring() + "('paste')")
        page.wait("document.querySelector('#talk-files .upload .thumb img') && !talkFiles(place.project).isBusy()")
        self.say(page, "Sửa nút này")
        page.wait("document.querySelector('.talk-item .gallery .thumb img')?.naturalWidth")
        printed = self.ask_permission(tool_input={"command": "git push origin main"})
        page.wait("card(0)?.querySelector('.exact')")
        page.run("""window.thumb = () => { const box = document.querySelector('.talk-item .thumb').getBoundingClientRect(); return [box.left + box.width / 2, box.top + box.height / 2]; };""")
        time.sleep(0.6)
        allow = page.run("middle(0, 'Cho phép lần này')")
        self.assertEqual(page.run("hit(%f, %f)" % tuple(allow)), ["Cho phép lần này", "git push origin main"])
        page.click_at(*page.run("thumb()"))
        page.wait("$('viewer').open && $('viewer-image').complete")
        # On the dark around the picture, which closes it.
        self.assertTrue(page.run("(([x, y], box) => document.elementFromPoint(x, y) === $('viewer') && (x < box.left || x > box.right || y < box.top || y > box.bottom))"
                                 "(%s, $('viewer').getBoundingClientRect())" % json.dumps(allow)))
        time.sleep(0.6)
        page.click_at(*allow)
        time.sleep(0.08)
        page.click_at(*allow, count=2)
        self.assertEqual(page.run("[$('viewer').open, card(0).innerText.includes('lần bấm này không tính')]"), [False, True])
        # A list that the browser draws over the page, as a question above this card may have one.
        page.run("card(0).querySelector('.grant').before(Object.assign(document.createElement('select'), { id: 'list', innerHTML: '<option>1<option>2' }))")
        time.sleep(0.6)
        page.click_at(*page.run("(({ left, top }) => [left + 5, top + 5])($('list').getBoundingClientRect())"))
        page.wait("document.querySelector('select:open')")
        time.sleep(0.6)
        allow = page.run("middle(0, 'Cho phép lần này')")
        page.click_at(*allow)
        page.wait("!document.querySelector('select:open')")
        page.click_at(*allow, count=2)
        time.sleep(0.6)
        self.assertEqual(printed, [])
        page.click_at(*allow, held=0.6)  # nothing covers it any more: a long press counts as well
        wait_until(lambda: printed)
        self.assertEqual(printed, [permissions.hook_output("allow")])

    def test_the_card_below_takes_no_press_for_the_one_that_went_away(self):
        page = self.permissions_page()
        first = self.ask_permission(tool_input={"command": "echo x\n" * 14 + "echo x"})
        page.wait("snapshot.permissions.length === 1 && card(0)")
        second = self.ask_permission(tool_input={"command": "git push origin main"})
        page.wait("snapshot.permissions.length === 2")
        page.run("document.querySelectorAll('.ask-head')[1].click()")
        page.run("document.querySelectorAll('.ask-body:not([hidden])').length === 2 || document.querySelectorAll('.ask-head')[0].click()")
        page.wait("card(1)")
        # Where the lower button will be once the upper card is gone, the pointer already is. (Scrolled down, the browser
        # itself keeps what is in view where it is.)
        page.run("$('platform').scrollTop = 0; scrollTo(0, 0)")
        place = page.run("middle(1, 'Cho phép lần này')")
        time.sleep(0.5)
        before = page.run("card(1).getBoundingClientRect().top")
        page.run("applyState({ ...snapshot, permissions: snapshot.permissions.slice(1) })")
        moved = before - page.run("card(0).getBoundingClientRect().top")
        self.assertGreater(moved, 60, page.run(LIST))
        place[1] -= moved
        self.assertEqual(page.run("hit(%f, %f)" % tuple(place)), ["Cho phép lần này", "git push origin main"])
        page.click_at(*place, held=0.5)  # what counts is when it went down
        self.assertIn("lần bấm này không tính", page.run("card(0).innerText"))
        self.assertEqual((first, second), ([], []))
        time.sleep(0.5)
        page.click_at(*place)  # now he has seen what is there
        wait_until(lambda: second)
        self.assertEqual((first, second), ([], [permissions.hook_output("allow")]))
        page.run("$('approvals').click()")  # lets the other one go
        wait_until(lambda: first)

    def test_a_worker_is_refused_with_the_keyboard_after_a_reload(self):
        page, shown = self.control_page()
        page.run("$('approvals').click()")
        page.wait(SAID + ".startsWith('Đã bật.')")
        folder = os.path.dirname(self.state)
        with teamstate.changing(folder) as team:
            session = teamstate.new_session(id="0a1b2c3d-1111", short_id="0a1b2c3d", pid=os.getpid(), stamp=process_stamp(os.getpid()), background=True)
            team["workers"] = {"worker-1": teamstate.new_worker(folder=self.root, issue=12, title="Lưu", state=teamstate.WORKING, busy=True,
                                                                since=time.time(), session=session)}
        page.wait(WORKERS + "[0]?.startsWith('worker-1')")
        printed = self.ask_permission("0a1b2c3d-1111")
        page.wait(TITLE + " === 'worker-1 xin dùng Bash'")
        self.assertEqual(page.run(WORKERS), ["worker-1 Chờ bạn cho phép một lệnh"])
        self.reload(page)
        page.wait(TITLE + " === 'worker-1 xin dùng Bash'")  # it is held for a minute more, and nobody can answer it here
        self.assertEqual((page.run(BUTTONS), page.run("$('approvals').disabled"), printed), (["Bật điều khiển"], True, []))
        self.assertIn("Thẻ này chưa bật điều khiển nên chưa trả lời được.", page.run(VIEW + ".innerText"))
        before = len(shown())
        self.press(page, "Bật điều khiển")
        wait_until(lambda: len(shown()) > before)
        self.helper_tab(shown()[-1])
        page.wait("pageKey && connection === 'connected'")
        self.assertEqual(page.run(BUTTONS), ["Cho phép lần này", "Từ chối", "Để tôi bấm trong Claude Code"])
        page.run("%s.querySelector('.exact').focus()" % VIEW)
        page.key("Tab")
        page.key("Tab")
        self.assertEqual(page.run("document.activeElement.textContent"), "Từ chối")
        page.key("Enter")
        page.type('dùng "npm ci"')
        page.key("Enter")
        page.type("nhé")
        self.assertEqual(page.run("document.activeElement.value"), 'dùng "npm ci"\nnhé')  # Enter sends nothing
        time.sleep(0.45)
        page.key("Tab")
        page.key("Enter")
        page.wait(LIST + ".includes('Đã từ chối')")
        wait_until(lambda: printed)
        self.assertEqual(printed, [permissions.hook_output("deny", 'dùng "npm ci"\nnhé')])

    def test_a_subagent_can_only_be_answered_on_the_page(self):
        """Claude Code opens the dialog of a subagent when the hook has ended, and not before."""
        page = self.permissions_page()
        printed = self.ask_permission(tool_input={"command": "ls"}, agent_id="agent-1", agent_type="reviewer")
        page.wait(TITLE + ".startsWith('Claude')")
        text = page.run(VIEW + ".innerText")
        self.assertIn("Subagent đang chờ ở đây: hộp thoại trong Claude Code chỉ hiện khi bạn bấm “Để tôi bấm trong Claude Code” hoặc khi trang thôi giữ yêu cầu.", text)
        self.assertNotIn("vẫn bấm được", text)
        self.press(page, "Để tôi bấm trong Claude Code")
        wait_until(lambda: printed)
        page.wait("!%s.innerText.includes('Subagent đang chờ ở đây')" % VIEW)

    def test_a_message_goes_to_claude_and_says_how_far_it_got(self):
        page, shown = self.control_page()
        self.assertEqual(page.run("[location.hash, $('talk-armed').checkVisibility(), $('talk-arm').checkVisibility(), $('talk-send').disabled]"),
                         ["", True, False, True])
        self.assertEqual(page.run("[$('talk-count').textContent, $('talk-note').textContent, $('talk-keys').textContent]"), [
            "0/4000 ký tự", "Claude đọc tin ở bước kế tiếp, trang không ngắt được việc đang chạy. Lệnh bắt đầu bằng / không chạy được từ đây.",
            "Enter để gửi, Ctrl+Enter để xuống dòng"])
        first = "Làm tiếp việc 12\n" + SCRIPT
        self.say(page, first, send=False)
        self.assertEqual(page.run("[$('talk-count').textContent, $('talk-send').disabled]"), ["%d/4000 ký tự" % len(first), False])
        page.key("Enter")
        page.wait(THREAD + ".length === 1")
        self.assertRegex(page.run(THREAD)[0], r"^Làm tiếp việc 12 <img .* \d\d:\d\d Đã gửi, Claude chưa nhận Thu hồi$")
        self.assertEqual(page.run("[$('talk-text').value, document.activeElement.id, $('badge').hidden, document.title]"),
                         ["", "talk-text", True, "Câu hỏi từ Claude · shop"])
        self.assertFalse(page.run("Boolean(document.querySelector('main :is(img, b)'))"))
        page.run(WITH_CHANGES)  # a minute later the server says why nobody took it
        page.run("change = (project) => ({ messages: project.messages.map((message) => ({ ...message, unheard: 'not_waiting' })) }); applyState(told)")
        self.assertIn("Đã gửi, Claude chưa nhận: phiên chưa chạy lệnh chờ: hãy gõ một câu bất kỳ trong Claude Code", page.run(THREAD)[0])
        page.run("change = (project) => ({ messages: project.messages.map((message) => ({ ...message, status: 'unconfirmed', "
                 "seen_at: message.created_at })) }); applyState(told)")  # twenty newer ones that Claude got and never closed
        self.assertRegex(page.run(THREAD)[0], r"\d\d:\d\d Claude đã nhận lúc \d\d:\d\d, không báo lại là đã xong$")
        page.run("change = () => ({}); applyState(told)")

        message, = self.orc("wait")["answers"]
        self.assertEqual((sorted(message), message["kind"], message["text"], message["from_earlier_session"]),
                         (["created_at", "from_earlier_session", "id", "kind", "text"], "message", first, False))
        page.wait(THREAD + "[0].includes('chờ Claude đọc')")
        self.assertRegex(page.run(THREAD)[0], r"\d\d:\d\d Đã tới phiên Claude lúc \d\d:\d\d, chờ Claude đọc$")  # and no way back
        waiting = self.waiting()  # the session runs its wait again: the model has read what the one before printed
        page.wait(THREAD + "[0].includes('Claude đã nhận lúc')")
        self.assertEqual(self.orc("reply", str(message["id"]), "--text", "Xong việc 12\n" + SCRIPT)["id"], message["id"])
        page.wait("document.querySelector('.talk-reply')")
        self.assertRegex(page.run("document.querySelector('.talk-item').innerText"), r"Claude đã trả lời lúc \d\d:\d\d\s+Claude: Xong việc 12\n<img")
        self.assertEqual(page.run(SAID), "Claude đã trả lời tin của bạn.")

        self.say(page, "Rồi làm việc 14", send=False)
        page.run("$('talk-send').click()")
        self.assertEqual([item["text"] for item in self.finish(waiting)["answers"]], ["Rồi làm việc 14"])
        self.say(page, "Nhầm, bỏ đi")
        page.wait(THREAD + ".length === 3")
        page.run("document.querySelector('.talk-state button').focus()")
        page.key("Enter")
        page.wait(THREAD + "[2].endsWith('Đã thu hồi')")
        self.assertEqual(page.run("[document.activeElement.id, document.querySelectorAll('.talk-state button').length]"), ["talk-text", 0])
        self.assertEqual([(item["text"], item["status"], item["delivered"]) for item in self.orc("list")["questions"]],  # the first is done,
                         [(first, "answered", True), ("Rồi làm việc 14", "answered", False), ("Nhầm, bỏ đi", "outdated", True)])  # the last went nowhere
        self.assertFalse(page.run("Boolean(document.querySelector('main :is(img, b)'))"))

        page.run("$('tab-done').click()")  # all of it is kept, and can be found
        page.wait(ROWS + ".length === 3")
        rows = page.run(ROWS)
        self.assertRegex(rows[0], r"^\d\d:\d\d Nhầm, bỏ đi Đã thu hồi$")
        self.assertRegex(rows[1], r"^\d\d:\d\d Rồi làm việc 14 Đã tới phiên Claude lúc \d\d:\d\d, chờ Claude đọc$")
        self.assertRegex(rows[2], r"^\d\d:\d\d Làm tiếp việc 12 <img .* Claude: Xong việc 12 · <img")
        page.run("$('done-text').value = 'xong viec 12'; loadHistory('search')")
        page.wait(ROWS + ".length === 1")
        page.run("document.querySelector('.past-row').click()")
        details = page.run("document.querySelector('.past-details').innerText")
        for text in ("Bạn nhắn điều phối", first, "Claude đã trả lời lúc", "Claude: Xong việc 12\n" + SCRIPT):
            self.assertIn(text, details)
        self.assertFalse(page.run("Boolean(document.querySelector('#done-list :is(img, b)'))"))

    def test_a_message_with_files(self):
        page, shown = self.control_page()
        self.ask({"text": "Chụp lại nhé?", "files": {"max": 3}})
        page.wait("$('badge').textContent === '1'")
        look = "[document.querySelectorAll('#talk-files .upload').length, $('talk-wait').textContent, $('talk-send').disabled]"
        page.run("$('talk-text').focus()")
        page.run(self.bring() + "('paste')")
        page.wait("document.querySelector('#talk-files .upload .thumb img') && !talkFiles(place.project).isBusy()")
        self.assertEqual(page.run(look), [1, "Hãy viết một câu cho Claude biết cần làm gì với file này.", True])
        self.assertEqual(page.run("document.querySelectorAll('.ask .upload').length"), 0)
        text = os.path.join(self.folder, "ghi chú.txt")
        with open(text, "w", encoding="utf-8") as handle:
            handle.write("chữ")
        page.choose_files("#talk-picker", [text, self.media()[1]])
        page.wait("document.querySelector('#talk-files .refused')")
        self.assertIn("File ghi chú.txt không phải ảnh hoặc video đọc được (png, jpg, gif, webp, svg, mp4, mov, webm).", page.run("$('talk-files').innerText"))
        page.wait("!talkFiles(place.project).isBusy()")
        self.say(page, "Sửa nút này", send=False)
        self.assertEqual(page.run(look), [3, "", False])  # what was refused is not in the way

        self.reload(page)  # the files are kept with the draft; the key is not
        page.wait("document.querySelectorAll('#talk-files .upload .thumb img').length === 2")  # the video by its frames
        self.assertEqual(page.run("[$('talk-text').value, talkFiles(place.project).count(), $('talk-send').disabled]"), ["Sửa nút này", 2, True])
        page.run("$('talk-arm-go').click()")
        wait_until(lambda: len(shown()) == 2)
        self.helper_tab(shown()[1])
        page.wait("$('talk-armed').checkVisibility() && !$('talk-send').disabled")
        page.run("$('talk-send').click()")
        page.wait("document.querySelector('.talk-item .gallery .thumb img')")
        self.assertEqual(page.run("[$('talk-text').value, " + look[1:]), ["", 0, "", True])
        page.run("window.shownImage = document.querySelector('.talk-item .gallery img'); render()")
        self.assertTrue(page.run("window.shownImage === document.querySelector('.talk-item .gallery img')"))  # fetched once
        message, = self.orc("wait")["answers"]
        self.assertEqual((message["text"], [item["kind"] for item in message["files"]]), ("Sửa nút này", ["image", "video"]))
        self.assertTrue(message["files"][1]["sheet"])
        with open(message["files"][0]["path"], "rb") as handle:
            self.assertEqual(handle.read(), self.png)

    def test_a_reload_takes_control_away_and_a_new_tab_brings_it_back(self):
        page, shown = self.control_page()
        self.say(page, "Tin đầu")
        page.wait(THREAD + ".length === 1")
        self.say(page, "đang viết dở", send=False)
        key = page.run("pageKey")
        self.assertEqual(page.run("[pageKey.length > 30, JSON.stringify([{ ...sessionStorage }, { ...localStorage }, document.cookie, location.href])"
                                  ".includes(pageKey), JSON.stringify(snapshot).includes(pageKey)]"), [True, False, False])
        self.reload(page)
        self.assertEqual(page.run("[pageKey, $('talk-text').value, $('talk-send').disabled, $('talk-arm').innerText.replace(/\\s+/g, ' ').trim(), "
                                  "$('talk-armed').checkVisibility(), document.querySelector('.talk-state button').disabled]"),
                         ["", "đang viết dở", True, "Thẻ này chưa được bật điều khiển Bật điều khiển", False, True])
        page.run("$('talk-text').focus()")
        page.key("Enter")  # nothing goes out, and nothing is lost
        self.assertEqual(page.run(REFUSED), "control_required")
        self.assertEqual(page.run("post('message/withdraw', { project: place.project, id: snapshot.projects[0].messages[0].id })"
                                  ".then(() => 'withdrawn', (reason) => reason.code)"), "control_required")
        self.assertEqual(page.run("[$('talk-text').value, %s.length]" % THREAD), ["đang viết dở", 1])

        page.run("$('talk-arm-go').focus()")
        page.key("Enter")  # at once: the tab that the server opened a moment ago has traded in its code, nothing is on its way
        wait_until(lambda: len(shown()) == 2)
        self.assertEqual(page.run("$('talk-arm-note').textContent"), "Đang mở một thẻ mới để bật điều khiển…")
        page.key("Enter")  # pressed again while that tab is coming: no second one, and the first is still waited for
        page.wait("$('talk-arm-note').textContent === 'Một thẻ điều khiển vừa được mở và chưa kết nối xong. Hãy chờ vài giây rồi bấm lại.'")
        self.assertEqual((len(shown()), page.run("document.activeElement.id")), (2, "talk-arm-go"))
        helper = self.helper_tab(shown()[1])
        helper.wait("window.closedItself")
        self.assertEqual(helper.run("[location.hash, pageKey, $('banner').innerText.replace(/\\s+/g, ' ').trim(), document.documentElement.dataset.view]"),
                         ["", "", "Đã bật điều khiển ở thẻ kia Bạn có thể đóng thẻ này.", "message"])
        page.wait("$('talk-armed').checkVisibility() && connection === 'connected' && snapshot.armed")
        self.assertEqual(page.run("[pageKey.length > 30, pageKey === %s, $('talk-text').value, $('talk-arm').checkVisibility(), "
                                  "document.querySelector('.talk-state button').disabled]" % json.dumps(key)), [True, False, "đang viết dở", False, False])
        # The button that was pressed is gone: the keyboard goes on in the box, and not at the top of the page.
        self.assertEqual(page.run("[%s, document.activeElement.id]" % SAID), ["Đã bật điều khiển cho thẻ này.", "talk-text"])
        page.key("Enter")
        page.wait(THREAD + ".length === 2")
        self.assertEqual([item["text"] for item in self.orc("wait")["answers"]], ["Tin đầu", "đang viết dở"])
        self.assertEqual(helper.problems, [])

        latest = page.run("pageKey")
        page.run("$('talk-lock').focus()")
        page.key("Enter")  # "Tắt điều khiển": no key is worth anything from now on, also for whoever copied one
        page.wait("$('talk-arm').checkVisibility()")
        self.assertEqual(page.run("document.activeElement.id"), "talk-arm-go")  # where the way back is
        for known in (key, latest):
            self.assertEqual(page.run("pageKey = %s; %s" % (json.dumps(known), REFUSED)), "control_required")
        self.say(page, "sau khi tắt")  # a tab that still believes in its key learns the same, and keeps the text
        page.wait("$('talk-error').textContent.startsWith('Thẻ trình duyệt này chưa được bật điều khiển')")
        self.assertEqual(page.run("[pageKey, $('talk-text').value, $('talk-arm').checkVisibility(), %s.length]" % THREAD), ["", "sau khi tắt", True, 2])

    def test_a_new_server_knows_no_key(self):
        page, shown = self.control_page()
        self.say(page, "Trước khi cập nhật")
        page.wait(THREAD + ".length === 1")
        self.say(page, "viết dở", send=False)
        self.hand_over()  # what an update of the plugin does
        page.wait("connection === 'connected' && $('talk-arm').checkVisibility()")
        self.assertEqual(page.run("[pageKey, $('talk-text').value, $('talk-send').disabled, %s.length]" % THREAD), ["", "viết dở", True, 1])
        self.assertEqual((len(shown()), [item["text"] for item in self.orc("wait")["answers"]]), (1, ["Trước khi cập nhật"]))

    def test_enter_sends_and_with_another_key_it_breaks_the_line(self):
        page, shown = self.control_page()
        box = "[$('talk-text').value, $('talk-text').selectionStart, $('talk-text').selectionEnd]"
        self.say(page, "một hai ba", send=False)
        for keys in ({"ctrl": True}, {"meta": True}, {"shift": True}):
            with self.subTest(keys=keys):
                page.run("$('talk-text').value = 'một hai ba'; $('talk-text').setSelectionRange(4, 7)")  # "hai" is selected
                page.key("Enter", **keys)
                self.assertEqual(page.run(box), ["một \n ba", 5, 5])
                self.assertEqual(page.run("storage.get(messageDraft(place.project))"), "một \n ba")
                page.run("document.execCommand('undo')")
                self.assertEqual(page.run(box), ["một hai ba", 4, 7])
        page.run("$('talk-text').setSelectionRange(10, 10)")
        page.key("Enter", ctrl=True, times=30)
        self.assertEqual(page.run(box), ["một hai ba" + "\n" * 30, 40, 40])
        self.assertTrue(page.run("(({ scrollTop, scrollHeight, clientHeight }) => scrollHeight > clientHeight && scrollTop + clientHeight >= scrollHeight - 12)"
                                 "($('talk-text'))"))  # the line of the cursor is seen, all but the padding below it
        page.run("document.execCommand = () => false")  # a browser without it
        page.run("$('talk-text').value = 'một hai ba'; $('talk-text').setSelectionRange(4, 7)")
        page.key("Enter", ctrl=True)
        self.assertEqual(page.run(box + ".concat(storage.get(messageDraft(place.project)))"), ["một \n ba", 5, 5, "một \n ba"])
        page.run("$('talk-text').readOnly = true")  # as while the message is on its way
        page.key("Enter", ctrl=True)
        page.run("$('talk-text').readOnly = false")
        self.assertEqual(page.run("[$('talk-text').value, snapshot.projects[0].messages.length]"), ["một \n ba", 0])

        page.key("Enter", times=5)  # held down
        page.wait(THREAD + ".length === 1 && !$('talk-text').readOnly")
        page.key("Enter")  # an empty box: as the button, nothing
        self.assertEqual(page.run(box), ["", 0, 0])
        self.assertEqual([item["text"] for item in self.orc("wait")["answers"]], ["một \n ba"])

    def test_enter_that_confirms_a_word_or_comes_too_early_sends_nothing(self):
        page, shown = self.control_page()
        page.run("post = ((send) => (path, ...rest) => { if (path === 'message') window.sent = (window.sent || 0) + 1; return send(path, ...rest); })(post)")
        self.say(page, "chào ", send=False)
        page.call("Input.imeSetComposition", text="ban", selectionStart=3, selectionEnd=3)
        page.key("Enter")
        self.assertEqual(page.run("[$('talk-text').value.startsWith('chào ban'), $('talk-text').readOnly, window.sent ?? 0]"), [True, False, 0])
        page.run("$('talk-text').blur(); $('talk-text').value = 'chào bạn'; $('talk-text').focus()")
        # Safari ends the composition first; only the code of the key still tells.
        late = "$('talk-text').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }))"
        self.assertEqual(page.run("[%s, window.sent ?? 0]" % late), [True, 0])
        page.run("real = talkFiles(talk.project).isBusy; talkFiles(talk.project).isBusy = () => true; render()")  # a file is on its way
        page.key("Enter")
        self.assertEqual(page.run("[$('talk-text').value, window.sent ?? 0]"), ["chào bạn", 0])
        page.run("talkFiles(talk.project).isBusy = real; render(); good = post; post = async () => { window.sent = (window.sent || 0) + 1; throw new Error('no'); }")
        page.key("Enter", times=5)  # held down while the server refuses: one try, and the text stays
        self.assertEqual(page.run("[$('talk-text').value, window.sent]"), ["chào bạn", 1])
        page.run("post = good")
        page.key("Enter")
        page.wait(THREAD + ".length === 1")
        self.assertEqual(page.run("window.sent"), 2)

    def test_the_address_from_the_chat_never_gets_control(self):
        page = self.open_page()  # this machine opens no browser: the address went through the session
        self.say(page, "Làm đi", send=False)
        self.assertEqual(page.run("[$('talk-send').disabled, $('talk-arm').checkVisibility(), $('talk-arm-go').checkVisibility(), pageKey]"),
                         [True, True, False, ""])
        self.assertEqual(page.run("$('talk-arm-title').textContent"), VIEW_ONLY)
        self.assertIn("Máy này không tự mở được trình duyệt", page.run("$('talk-arm-note').textContent"))
        page.key("Enter")
        codes = "Promise.all([['message', { project: place.project, text: 'x', window: null }], ['control/open', {}], ['control/lock', {}]]" \
                ".map(([path, body]) => post(path, body).then(() => 'done', (reason) => reason.code)))"
        self.assertEqual(page.run(codes), ["control_required", "control_unavailable", "control_required"])
        self.assertEqual(page.run("[$('talk-text').value, %s.length]" % THREAD), ["Làm đi", 0])
        self.assertEqual(self.orc("list")["questions"], [])

    def test_a_tab_from_the_chat_opens_a_control_tab_and_never_holds_a_key(self):
        shown = self.fake_browser()
        self.orc("start")  # this server opens the browser itself
        wait_until(shown)
        first = self.browser.page(shown()[0])
        first.wait("pageKey")
        first.open("about:blank")  # the user closed it; later a session that may open nothing puts the address into the chat
        found = []

        def told():
            self.running().call("page-failed", {})
            found.extend(self.orc("start", env={"ORC_INBOX_OPEN": "0"})["warnings"])
            return found
        wait_until(told)
        old = self.open_page(found[0]["url"])
        view_only = [VIEW_ONLY, "Mở thẻ điều khiển", True, "", True, "1"]
        self.say(old, "Làm đi", send=False)
        self.assertEqual(old.run(VIEW_ONLY_LOOK), view_only)
        for width in (320, 1280):
            old.size(width, 800, dark=width == 320)
            self.assertEqual(old.run(TOO_WIDE), [], width)
        old.run("$('talk-arm-go').focus()")
        old.key("Enter")
        wait_until(lambda: len(shown()) == 2)
        self.assertEqual(old.run("[$('talk-arm-note').textContent, wanting]"), [
            "Đang mở một thẻ mới. Hãy nhắn điều phối ở thẻ đó; thẻ này vẫn trả lời câu hỏi và báo lỗi được.", None])
        new = self.browser.page(old.run("location.origin") + "/")  # a tab that was marked once loses the mark with a code of the server
        new.wait("connection === 'forbidden'")
        new.run("sessionStorage.setItem('view-only', '1'); location.hash = %s; location.reload()" % json.dumps(shown()[1].partition("#")[2]))
        new.wait("pageKey && $('talk-armed').checkVisibility()")  # it offered its key to whoever asked, and nobody did
        self.assertEqual(new.run("[sessionStorage.getItem('view-only'), $('talk-send').disabled]"), [None, True])
        self.assertEqual(old.run(VIEW_ONLY_LOOK), view_only)
        # Whatever another tab says, this one takes no key: not even one that answers what it never asked for.
        old.run("window.heard = 0; otherTabs.addEventListener('message', () => heard++); wanting = { nonce: 'n', until: Date.now() + 60000 }")
        new.run("otherTabs.postMessage({ type: 'offer' }); otherTabs.postMessage({ type: 'key', nonce: 'n', key: 'k'.repeat(43) })")
        old.wait("heard >= 2")
        self.assertEqual(old.run(VIEW_ONLY_LOOK), view_only)
        old.run("wanting = null")

        self.say(new, "Từ thẻ mới")
        old.wait(THREAD + ".length === 1")  # it still sees everything, and answers questions
        old.run("$('talk-text').focus()")
        old.key("Enter")
        self.assertEqual(old.run(REFUSED), "control_required")
        self.reload(old)
        self.assertEqual(old.run(VIEW_ONLY_LOOK + ".concat($('talk-text').value)"), view_only + ["Làm đi"])
        self.assertEqual([item["text"] for item in self.orc("wait")["answers"]], ["Từ thẻ mới"])
        self.assertEqual(new.problems, [])

    def test_a_code_used_twice_is_told_until_the_user_has_read_it(self):
        page, shown = self.control_page()
        self.say(page, "Đã tới Claude")
        page.wait(THREAD + ".length === 1")
        self.assertEqual([item["text"] for item in self.orc("wait")["answers"]], ["Đã tới Claude"])
        self.say(page, "Chưa tới Claude")
        page.wait(THREAD + ".length === 2")
        late = self.browser.page(shown()[0])  # the address of the page that was opened is used a second time: by whom, nobody knows
        late.wait("connection === 'reused'")
        self.assertEqual(late.run("[pageKey, sessionStorage.getItem('token'), document.documentElement.dataset.view, "
                                  "$('banner-action').checkVisibility(), %s]" % BANNER), ["", None, "message", False, ALARM_REFUSED])
        page.wait("!$('banner').hidden && !pageKey && %s[1].includes('Đã thu hồi')" % THREAD)
        self.assertEqual(page.run("[%s, $('banner-action').checkVisibility(), $('talk-arm').checkVisibility(), $('talk-send').disabled]" % BANNER),
                         [ALARM_UNARMED + ALARM_REACHED, False, True, True])
        thread = page.run(THREAD)  # what Claude has is marked, what it has not is taken back; nothing can be taken back by hand
        self.assertRegex(thread[0], r"^Đã tới Claude \d\d:\d\d Đã tới phiên Claude lúc \d\d:\d\d, chờ Claude đọc %s$" % re.escape(SUSPECT))
        self.assertRegex(thread[1], r"^Chưa tới Claude \d\d:\d\d %s$" % re.escape(REVOKED))
        self.assertEqual([(item["text"], item["status"], item["delivered"]) for item in self.orc("list")["questions"]],
                         [("Đã tới Claude", "answered", False), ("Chưa tới Claude", "outdated", True)])
        self.assertEqual(page.run("post('control/acknowledge', {}).then(() => 'read', (reason) => reason.code)"), "control_required")

        page.run("$('talk-arm-go').focus()")
        page.key("Enter")
        wait_until(lambda: len(shown()) == 2)
        self.helper_tab(shown()[1]).wait("window.closedItself")
        page.wait("pageKey && snapshot.armed")  # a new key ends nothing: the user has not read it yet
        other = self.tab_with_the_token(page)
        self.assertEqual(page.run("[%s, $('banner-action').checkVisibility(), $('banner-action').textContent]" % BANNER),
                         [ALARM_ARMED + ALARM_REACHED + " Tôi đã đọc", True, "Tôi đã đọc"])
        self.assertEqual(other.run("[%s, $('banner-action').checkVisibility()]" % BANNER), [ALARM_UNARMED + ALARM_REACHED, False])
        for width in (320, 1280):  # the longest banner there is, its button, and both notes under the messages
            page.size(width, 800, dark=width == 320)
            self.assertEqual(page.run(TOO_WIDE), [], width)
        page.run("$('banner-action').focus()")
        page.key("Enter")
        page.wait("$('banner').hidden")
        other.wait("$('banner').hidden")
        self.assertEqual(page.run("[document.activeElement.id, snapshot.control.alarm, %s[0].includes('khóa đã bị hủy')]" % THREAD),
                         ["desk-title", False, True])

        page.run("$('tab-done').click()")  # and it is kept that way
        page.wait(ROWS + ".length === 2")
        rows = page.run(ROWS)
        self.assertRegex(rows[0], r"^\d\d:\d\d Chưa tới Claude %s$" % re.escape(REVOKED))
        self.assertRegex(rows[1], r"^\d\d:\d\d Đã tới Claude Đã tới phiên Claude lúc \d\d:\d\d, chờ Claude đọc %s$" % re.escape(SUSPECT))

    def test_a_message_that_the_page_did_not_write_is_shown_until_the_user_has_read_it(self):
        """Somebody wrote records into the folders of two projects that say they are messages of the user."""
        game = self.second()
        long = "x" * 450 + "<b>" + "y" * 200
        plant(self.state, *[message_record("tin lạ %d" % count) for count in range(20)], message_record(SCRIPT), message_record(long))
        plant(self.inbox_of(game["cwd"]), message_record("của game"))
        page, shown = self.control_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4 && snapshot.projects.every((project) => project.unverified)")
        self.assertEqual(page.run("[%s, $('banner-action').checkVisibility(), $('desk-project').textContent]" % BANNER),
                         [FOREIGN_BANNER % "game, shop", False, "shop"])
        self.assertEqual(page.run("[$('talk-foreign').checkVisibility(), $('talk-foreign-title').textContent, $('talk-foreign-more').textContent]"),
                         [True, FOREIGN_BLOCK % 22, "Chỉ hiện 20 tin mới nhất."])
        found = page.run(FOREIGN)
        self.assertEqual([text for _, text in found],
                         ["tin lạ %d" % count for count in range(2, 20)] + [SCRIPT, "x" * 400 + "\n…\n" + "y" * 100])
        for (when, _), ending in zip(found, [""] * 19 + [r" \(đã cắt bớt\)"]):  # the hour at which the server found it
            self.assertRegex(when, r"^Thấy lúc \d\d:\d\d%s$" % ending)
        # Its words are text: none of them became a part of the page. And nothing there looks like a message of the user,
        # or sends one: the only button says that it was read.
        self.assertEqual(page.run("[document.querySelectorAll('#talk-foreign img, #talk-foreign b, #talk-foreign .talk-text, #talk-foreign .talk-state').length, "
                                  "[...document.querySelectorAll('#talk-foreign button')].map((button) => button.textContent), document.title === 'hỏng', "
                                  "Boolean($('talk-foreign').compareDocumentPosition($('talk-thread')) & Node.DOCUMENT_POSITION_FOLLOWING), %s.length]"
                                  % THREAD), [0, ["Tôi đã đọc"], False, True, 0])
        self.assertEqual(self.orc("list")["questions"], [])  # and Claude is told nothing
        # A code that was used twice is the more urgent thing to say: the one line at the top says that first.
        page.run("window.real = snapshot; applyState({ ...snapshot, control: { ...snapshot.control, alarm: true, alarm_reached: 0 } })")
        self.assertEqual(page.run("[%s, $('talk-foreign').checkVisibility()]" % BANNER), [ALARM_ARMED + " Tôi đã đọc", True])
        page.run("applyState(window.real)")
        self.assertEqual(page.run("[%s, $('banner-action').checkVisibility()]" % BANNER), [FOREIGN_BANNER % "game, shop", False])

        other = self.tab_with_the_token(page)  # without a key: it reads the same, and cannot say that the user has read it
        self.to_desk(other, "shop")
        self.assertEqual(other.run("[%s, $('talk-foreign-read').checkVisibility(), $('talk-foreign-arm').checkVisibility(), "
                                   "$('talk-foreign-arm').textContent, %s.length]" % (BANNER, FOREIGN)),
                         [FOREIGN_BANNER % "game, shop", False, True, FOREIGN_UNARMED, 20])
        self.assertEqual(other.run("post('message/acknowledge', { project: place.project }).then(() => 'read', (reason) => reason.code)"),
                         "control_required")
        self.assertEqual(page.run("[$('talk-foreign-read').checkVisibility(), $('talk-foreign-arm').checkVisibility()]"), [True, False])
        for width in (320, 1280):
            page.size(width, 800, dark=width == 320)
            self.assertEqual(page.run(TOO_WIDE), [], width)

        page.run("$('talk-foreign-read').focus()")
        page.key("Enter")
        for tab in (page, other):  # every tab hears it, and the other project still has its own
            tab.wait("$('talk-foreign').hidden")
            self.assertEqual(tab.run(BANNER), FOREIGN_BANNER % "game")
        self.assertEqual(page.run("document.activeElement.id"), "talk-text")
        for tab in (page, other):
            self.to_desk(tab, "game")
            self.assertEqual(tab.run("[$('talk-foreign').checkVisibility(), $('talk-foreign-title').textContent, $('talk-foreign-more').textContent, "
                                     "%s.map((item) => item[1])]" % FOREIGN), [True, FOREIGN_BLOCK % 1, "", ["của game"]])
        page.run("$('talk-foreign-read').focus()")
        page.key("Enter")
        for tab in (page, other):
            tab.wait("$('banner').hidden && $('talk-foreign').hidden")
        self.hand_over()  # the next server does not find them again: they are gone from the folders of the projects
        page.wait("connection === 'connected' && $('talk-arm').checkVisibility()")  # the new one: it knows no key
        self.assertEqual(page.run("[$('banner').hidden, $('talk-foreign').hidden, snapshot.projects.map((project) => project.unverified)]"),
                         [True, True, [None, None]])

    def test_a_refused_acknowledge_says_so_under_its_own_project(self):
        """The user presses "Tôi đã đọc" at one project and looks at another one before the server has answered: what is
        refused there is not said here."""
        game = self.second()
        plant(self.state, message_record("của shop"))
        plant(self.inbox_of(game["cwd"]), message_record("của game"))
        page, shown = self.control_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4 && snapshot.projects.every((project) => project.unverified)")
        # The request waits until the test lets it go, and then it names a project that the server does not have: so it
        # is when the project was taken off the page in between.
        page.run("""(() => { const real = fetch; window.fetch = async (path, options) => {
            if (path === "/api/message/acknowledge" && window.hold) {
              window.hold = false;
              await new Promise((resolve) => { window.letGo = resolve; });
              options = { ...options, body: JSON.stringify({ project: "0".repeat(12) }) };
            }
            return real(path, options); }; })()""")
        look = "[$('desk-project').textContent, $('talk-foreign').checkVisibility(), $('talk-foreign-error').textContent, %s]" % FOREIGN

        def press():
            page.run("window.letGo = null; window.hold = true; $('talk-foreign-read').click()")
            page.wait("Boolean(window.letGo) && $('talk-foreign-read').getAttribute('aria-disabled') === 'true'")
        press()
        page.run("window.letGo()")
        page.wait("$('talk-foreign-error').textContent !== ''")  # where the user still looks, he is told
        said = page.run("$('talk-foreign-error').textContent")
        press()
        self.assertEqual(page.run("$('talk-foreign-error').textContent"), "")  # a new try
        self.to_desk(page, "game")
        page.run("window.letGo()")
        page.wait("!talk.reading.size")
        self.assertEqual(page.run(look)[:3], ["game", True, ""])
        self.assertEqual([text for _, text in page.run(look)[3]], ["của game"])
        self.to_desk(page, "shop")  # nothing was read there, and the button works
        self.assertEqual(page.run(look)[:3], ["shop", True, ""])
        self.assertEqual(page.run("$('talk-foreign-read').getAttribute('aria-disabled')"), None)
        press()
        page.run("window.letGo()")
        page.wait("$('talk-foreign-error').textContent !== ''")
        self.assertEqual(page.run("$('talk-foreign-error').textContent"), said)
        page.run("$('talk-foreign-read').click()")
        page.wait("$('talk-foreign').hidden")
        self.assertEqual(page.run(BANNER), FOREIGN_BANNER % "game")

    def test_a_message_whose_reply_got_lost_is_not_sent_twice(self):
        failed = "$('talk-error').textContent === 'Chưa gửi được. Hãy kiểm tra kết nối rồi bấm lại.'"
        look = "[$('talk-error').textContent, $('talk-text').value, $('talk-send').disabled, %s.length, %s]" % (THREAD, SAID)
        page, shown = self.control_page()
        # The server keeps the message, and its reply gets lost when the test says so.
        page.run("""(() => { const real = fetch; window.fetch = async (path, options) => {
            const reply = await real(path, options);
            if (path === "/api/message" && window.lose) {
              window.lose = false;
              await new Promise((resolve) => { window.fail = resolve; });
              throw new TypeError("lost");
            }
            return reply; }; })()""")

        def texts():
            return [item["text"] for item in self.orc("list")["questions"]]

        page.run("lose = true")
        self.say(page, "Tiếp tục")
        page.wait(THREAD + ".length === 1")  # the state says first that it got there
        self.assertEqual(page.run(look), ["", "", True, 1, "Đã gửi cho Claude."])
        page.wait("window.fail")  # the reply may still be on its way when the state is there
        page.run("fail()")
        page.wait("$('talk-send').textContent === 'Gửi cho Claude'")
        self.assertEqual(page.run(look), ["", "", True, 1, "Đã gửi cho Claude."])
        self.say(page, "Tiếp tục")  # the same words once more are a new message
        page.wait(THREAD + ".length === 2")
        self.assertEqual(texts(), ["Tiếp tục"] * 2)

        for count, later in enumerate(("the state", "a second press", "a reload"), 3):
            with self.subTest(later=later):
                text = "Việc %d" % count
                page.run("window.real = receive; window.held = []; receive = (state) => held.push(state); fail = null; lose = true")  # a slow stream
                self.say(page, text)
                page.wait("window.fail")
                page.run("announce(''); fail()")
                page.wait(failed)
                self.assertEqual(page.run("[$('talk-text').value, $('talk-send').disabled, document.activeElement.id]"), [text, False, "talk-text"])
                arrived = "held.some((state) => state.projects[0].messages.length === %d)" % count  # the slow stream has it by now
                if later == "the state":
                    page.wait(arrived)
                    page.run("receive = real; held.forEach(receive)")
                    self.assertEqual(page.run(look), ["", "", True, count, "Đã gửi cho Claude."])
                elif later == "a second press":
                    page.key("Enter")
                    page.wait("!$('talk-text').value")
                    page.wait(arrived)
                    page.run("receive = real; held.forEach(receive)")
                    self.assertEqual(page.run(look), ["", "", True, count, "Đã gửi cho Claude."])
                else:  # the tab is loaded again: what it tried is kept beside the draft
                    self.reload(page)
                    self.assertEqual(page.run("[$('talk-text').value, %s.length, sessionStorage.getItem('send:' + place.project)]" % THREAD),
                                     ["", count, None])
                self.assertEqual(texts().count(text), 1)

    def test_a_draft_left_behind_holds_the_page_for_two_minutes(self):
        game = self.second()
        page, shown = self.control_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        page.run(WITH_CLOCK)
        where = "[$('desk-project').textContent, document.activeElement.id, $('talk-text').value]"
        self.say(page, "nháp shop", send=False)
        question, = self.ask({"text": "Của game?"}, **game)["ids"]
        page.wait("$('badge').textContent === '1'")  # he is writing: his next key, and Enter, must not go to another orchestrator
        self.assertEqual(page.run(where + ".concat($('arrival').innerText)"), ["shop", "talk-text", "nháp shop", "Vừa có thêm việc mới ở game"])
        self.assertNotIn("tin đang soạn", " ".join(page.run(STOPS)))
        self.orc("resolve", str(question), "--outdated", **game)
        page.wait("$('badge').hidden")

        page.run("later(60 * 1000)")  # not yet
        question, = self.ask({"text": "Lại của game?"}, **game)["ids"]
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run(where), ["shop", "talk-text", "nháp shop"])
        self.orc("resolve", str(question), "--outdated", **game)
        page.wait("$('badge').hidden")

        page.run("later(61 * 1000)")  # two minutes after the last key the draft is one that was left behind: as before 0.7
        question, = self.ask({"text": "Vẫn của game?"}, **game)["ids"]
        page.wait(TITLE + " === 'Vẫn của game?'")
        self.assertEqual(page.run(where), ["game", "desk-title", ""])  # out of the box, which is the one of game now
        self.assertEqual(page.run(SAID), "Đã chuyển sang game vì có câu hỏi mới. Tin đang soạn ở shop vẫn còn.")
        self.assertEqual(page.run(STOPS)[0].strip(), "Điều phối Còn tin đang soạn")
        self.show(page, 0)
        self.assertEqual(page.run("[$('desk-project').textContent, $('talk-text').value]"), ["shop", "nháp shop"])
        self.assertNotIn("tin đang soạn", " ".join(page.run(STOPS)))
        self.orc("resolve", str(question), "--outdated", **game)
        page.wait("$('badge').hidden")

        page.run("$('talk-text').focus()")
        page.type("!")  # one key just before the next question comes
        self.ask({"text": "Thêm của game?"}, **game)
        page.wait("$('badge').textContent === '1'")
        self.assertEqual(page.run(where), ["shop", "talk-text", "nháp shop!"])

    def test_two_windows_and_no_session(self):
        shown = self.fake_browser()
        other = {"env": {"CLAUDE_CODE_SESSION_ID": "s2"}}
        self.orc("start")
        self.orc("start", **other)
        wait_until(shown)
        page = self.open_page(shown()[0])
        self.orc("start", **self.second(session="s9"))  # the server goes on when the last session of shop is over
        page.wait("document.querySelectorAll('.stop').length === 4")
        choice = "[...document.querySelectorAll('#talk-windows input')].map((input) => input.checked)"
        self.assertEqual(page.run("[$('talk-windows').innerText.replace(/\\s+/g, ' ').trim(), %s]" % choice),
                         ["Gửi tới Cửa sổ 1 Cửa sổ 2", [True, False]])
        page.run("document.querySelector('#talk-windows input').focus()")
        page.key("ArrowDown")
        self.assertEqual(page.run(choice), [False, True])
        self.say(page, "Cho cửa sổ hai")
        page.wait(THREAD + ".length === 1")
        self.assertRegex(page.run(THREAD)[0], r"^Cho cửa sổ hai \d\d:\d\d Cửa sổ 2 Đã gửi, Claude chưa nhận Thu hồi$")
        self.assertEqual(page.run(choice), [False, True])  # the next one goes there too
        self.assertEqual([item["text"] for item in self.orc("wait", **other)["answers"]], ["Cho cửa sổ hai"])
        self.ask({"text": "Còn mở?"})
        page.wait("$('badge').textContent === '1'")
        self.hook("SessionEnd", **other)
        page.wait("!$('talk-windows').checkVisibility()")
        self.assertFalse(page.run("$('talk-text').disabled"))
        self.say(page, "viết dở", send=False)
        self.hook("SessionEnd")
        page.wait("$('talk-text').disabled")
        self.assertEqual(page.run("[$('talk-locked').innerText, $('talk-send').disabled, $('talk-text').value, $('talk-arm').checkVisibility()]"),
                         ["Hãy mở Claude Code ở dự án này để nhắn điều phối.", True, "viết dở", False])
        self.orc("start", env={"CLAUDE_CODE_SESSION_ID": "s3"})
        page.wait("!$('talk-text').disabled && !$('talk-send').disabled")
        self.assertEqual(page.run("[$('talk-text').value, $('talk-locked').checkVisibility()]"), ["viết dở", False])

    def test_an_answer_that_comes_while_the_user_is_elsewhere(self):
        game = self.second()
        page, shown = self.control_page()
        self.orc("start", **game)
        page.wait("document.querySelectorAll('.stop').length === 4")
        self.say(page, "Của shop")
        page.wait(THREAD + ".length === 1")
        message, = self.orc("wait")["answers"]
        self.say(page, "nháp shop", send=False)
        self.show(page, 2)
        self.assertEqual(page.run("[$('desk-project').textContent, $('talk-text').value, %s.length]" % THREAD), ["game", "", 0])
        self.say(page, "nháp game", send=False)
        self.orc("reply", str(message["id"]), "--text", "Đã xong")
        page.wait(STOPS + "[0].includes('Có trả lời mới')")
        self.assertEqual(page.run("[$('badge').hidden, document.title, %s, $('talk-text').value]" % SAID),
                         [True, "Câu hỏi từ Claude", "Claude đã trả lời tin của bạn ở shop.", "nháp game"])
        self.ask({"text": "Một câu?"})
        page.wait(STOPS + "[0].includes('Đang chờ bạn · có trả lời mới')")
        self.assertEqual(page.run("$('badge').textContent"), "1")  # the question counts, the answer of Claude does not
        self.show(page, 0)
        self.assertEqual(page.run("[$('talk-text').value, document.querySelector('.talk-reply').innerText]"), ["nháp shop", "Claude: Đã xong"])
        self.assertNotIn("trả lời mới", page.run(STOPS)[0])
        page.run("window.old = true; location.reload()")  # both drafts are kept, each with its project
        page.wait("!window.old && document.documentElement.dataset.view === 'page'")
        self.assertEqual(page.run("$('talk-text').value"), "nháp shop")
        self.assertNotIn("trả lời mới", page.run(STOPS)[0])
        self.show(page, 2)
        self.assertEqual(page.run("$('talk-text').value"), "nháp game")

    def test_a_message_that_is_too_long_and_a_narrow_dark_page(self):
        page, shown = self.control_page()
        self.orc("start", env={"CLAUDE_CODE_SESSION_ID": "s2"})
        page.wait("$('talk-windows').checkVisibility()")
        long = "Lưutiếntrình" * 40
        self.say(page, long)
        page.wait(THREAD + ".length === 1")
        message, = self.orc("wait")["answers"]
        self.orc("reply", str(message["id"]), "--text", long)
        page.wait("document.querySelector('.talk-reply')")
        fill = "$('talk-text').value = 'ă'.repeat(%d); $('talk-text').dispatchEvent(new Event('input', { bubbles: true }))"
        page.run(fill % 4000)
        self.assertEqual(page.run("[$('talk-count').textContent, $('talk-send').disabled, $('talk-error').textContent]"), ["4000/4000 ký tự", False, ""])
        page.run(fill % 4001)
        self.assertEqual(page.run("[$('talk-count').textContent, $('talk-send').disabled, $('talk-error').textContent, $('talk-text').getAttribute('aria-invalid')]"),
                         ["4001/4000 ký tự", True, "Tin nhắn không được dài quá 4000 ký tự. Hãy rút gọn rồi gửi.", "true"])
        page.run("$('talk-text').focus()")
        page.key("Enter")
        self.assertEqual(page.run("post('message', { project: place.project, text: $('talk-text').value, window: null })"
                                  ".then(() => 'sent', (reason) => reason.code)"), "message_invalid")  # the server counts too
        self.assertEqual(page.run("[$('talk-text').value.length, %s.length]" % THREAD), [4001, 1])
        light = page.run("getComputedStyle($('talk-label')).color")
        for width in (320, 767, 768, 1023, 1280, 1920):
            page.size(width, 800, dark=True)
            self.assertEqual(page.run("[...document.querySelectorAll('#talk, #talk *')].filter((node) => { const box = node.getBoundingClientRect(); "
                                      "return box.right > $('desk').getBoundingClientRect().right + 0.5 || box.width > innerWidth; })"
                                      ".map((node) => node.className || node.id)"), [], width)
            self.assertTrue(page.run("document.documentElement.scrollWidth <= innerWidth"), width)
        self.assertNotEqual(page.run("getComputedStyle($('talk-label')).color"), light)


    # --- what the sessions are doing ---

    def see_activity(self, page):
        page.run("$('tab-activity').click()")
        self.assertEqual(page.run("[$('panel-activity').hidden, $('panel-open').hidden, $('tab-activity').getAttribute('aria-selected')]"),
                         [False, True, "true"])

    def rows(self, page):
        """The lines of the timeline, each without its time."""
        rows = page.run(ACT_ROWS)
        for row in rows:
            self.assertRegex(row, r"^\d\d:\d\d:\d\d ")
        return [row[9:] for row in rows]

    def test_the_activity_of_a_session_line_by_line(self):
        page = self.open_page()
        self.hook("UserPromptSubmit", prompt="Sửa lỗi đăng nhập " + SCRIPT)
        self.hook("PreToolUse", **BASH)
        page.wait("[...activity.actors.values()].some((kept) => kept.list.length === 2)")
        # Nothing is built while nobody looks at the tab.
        self.assertEqual(page.run("[$('activity-log').childElementCount, $('activity-rail').childElementCount]"), [0, 0])
        self.see_activity(page)
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ Sửa lỗi đăng nhập " + SCRIPT, "Điều phối Bash · đang chạy npm test"])
        self.assertEqual(page.run(ACTORS), ["Điều phối đang chạy: npm test (dưới 1 phút)"])
        self.assertEqual(page.run("[$('activity-title').textContent, $('activity-filter').hidden, $('activity-end').hidden, "
                                  "$('activity-log').getAttribute('role'), $('activity-log').getAttribute('aria-live')]"),
                         ["Hoạt động của shop · mọi phiên", True, True, "log", "off"])
        self.assertRegex(page.run("$('activity-since').textContent"), r"^Hoạt động chỉ được giữ từ lúc trang bắt đầu chạy \(\d\d:\d\d\)\.$")
        shown = page.run("$('panel-activity').innerText")
        self.assertIn("Không thấy được: suy nghĩ của Claude, chữ Claude viết giữa các lần gọi tool, cửa sổ Claude Code chưa dùng plugin trong "
                      "dự án này, và mọi thứ xảy ra lúc trang không chạy.", shown)
        self.assertIn("mật khẩu hay token có dạng lạ vẫn có thể hiện ra ở đây", shown)
        self.assertIn("Chương trình khác trên máy này cũng gửi được dòng vào đây. Đừng coi một dòng ở tab này là bằng chứng rằng Claude đã "
                      "làm việc đó.", shown)

        # A call and how it ended are one line. The line stays open and keeps the keyboard; a line that says the same as
        # before is left alone, with what the user selected in it.
        page.run("document.querySelectorAll('#activity-log summary')[1].focus()")
        page.key("Enter")
        page.wait("document.querySelectorAll('#activity-log details')[1].open")
        page.run("getSelection().selectAllChildren(document.querySelector('#activity-log .act-title'))")
        self.hook("PostToolUse", duration_ms=1500, tool_response={"stdout": "ok\n" + "x" * 3000, "stderr": ""}, **BASH)
        page.wait(ACT_ROWS + "[1].includes('xong')")
        self.assertEqual(self.rows(page)[1:], ["Điều phối Bash · xong npm test"])
        self.assertEqual(page.run("[document.querySelectorAll('#activity-log details')[1].open, "
                                  "document.activeElement === document.querySelectorAll('#activity-log summary')[1], String(getSelection())]"),
                         [True, True, "Sửa lỗi đăng nhập " + SCRIPT])
        detail = page.run("document.querySelector('#activity-log details[open] .act-detail').innerText")
        for part in ("Thời gian chạy: 2 giây", "command", "npm test", "stdout", "ok", "đã cắt 1003 ký tự"):
            self.assertIn(part, detail)
        self.assertNotIn("stderr", detail)

        # What a subagent does stands under its session with its name; what went wrong says so in words.
        self.hook("PostToolUseFailure", tool_name="Bash", tool_input={"command": "echo " + GITHUB_TOKEN}, tool_use_id="toolu_02",
                  error="Exit code 1", agent_id="a1", agent_type="reviewer")
        page.wait(ACT_ROWS + ".length === 3")
        self.assertEqual(self.rows(page)[2], "Điều phối · reviewer Bash · lỗi echo [đã che]")
        self.assertEqual(page.run("[...document.querySelectorAll('#activity-log details')].map((row) => row.classList.contains('is-bad'))"),
                         [False, False, True])
        self.assertNotIn(GITHUB_TOKEN, page.run("document.body.innerText + JSON.stringify([...activity.actors.values()])"))

        # The turn ends while a call never told how it ended, and something still runs in the background.
        self.hook("PreToolUse", tool_name="Bash", tool_input={"command": "sleep 99"}, tool_use_id="toolu_03")
        page.wait(ACTORS + "[0] === 'Điều phối đang chạy: sleep 99 (dưới 1 phút)'")
        self.hook("Stop", last_assistant_message="Xong rồi.", background_tasks=[{"id": "b1"}])
        page.wait(ACT_ROWS + ".length === 5")
        self.assertEqual(self.rows(page)[3:], ["Điều phối Bash · không thấy kết quả sleep 99", "Điều phối Cuối lượt Xong rồi."])
        self.assertEqual(page.run(ACTORS), ["Điều phối đã xong lượt, còn 1 việc nền"])
        self.hook("PermissionDenied", tool_name="Bash", tool_input={"command": "rm -rf build"}, tool_use_id="toolu_04", reason="Không an toàn")
        self.hook("StopFailure", error="rate_limit", error_details="429")
        self.hook("Notification", message="Claude needs your permission to use Bash")
        page.wait(ACTORS + "[0] === 'Điều phối đang chờ bạn cho phép'")
        self.assertEqual(self.rows(page)[5:], ["Điều phối Bash · bị chế độ tự động từ chối rm -rf build", "Điều phối Lượt hỏng rate_limit",
                                               "Điều phối Chờ cho phép Claude needs your permission to use Bash"])
        self.assertFalse(page.run("Boolean(document.querySelector('main b')) || document.title.includes('hỏng')"))
        # Nothing on the tab acts on a session: the only buttons are those that choose what is shown.
        self.assertEqual(page.run("[...$('panel-activity').querySelectorAll('button, input, textarea, a')].map((node) => node.id || node.className)"),
                         ["act-actor", "activity-end"])

    def test_the_sessions_of_a_project_and_what_each_is_doing(self):
        page = self.open_page()
        self.see_activity(page)
        page.wait(ACTORS + ".length === 1")  # the sessions come in a line of their own, after the state
        self.assertEqual(page.run(ACTORS), ["Điều phối " + SILENT])  # the page knows it, and no event of it ever came
        self.assertEqual(page.run("[$('activity-empty').textContent, $('activity-log').hidden]"), ["Chưa có hoạt động nào được ghi lại.", True])
        other = {"env": {"CLAUDE_CODE_SESSION_ID": "s2"}}
        page.run("document.querySelector('.act-actor').focus()")
        self.orc("start", **other)
        page.wait(ACTORS + ".length === 2")
        # The list was built anew around the session that has the keyboard.
        self.assertTrue(page.run("document.activeElement === document.querySelector('.act-actor')"))
        heading = page.run("getSelection().selectAllChildren(document.querySelector('.act-project h2')); String(getSelection())")
        self.assertEqual(heading, "shop")
        self.hook("UserPromptSubmit", prompt="của cửa sổ hai", **other)
        self.hook("UserPromptSubmit", prompt="của cửa sổ một")
        page.wait(ACT_ROWS + ".length === 2")
        self.assertEqual(page.run(ACTORS), ["Điều phối · cửa sổ 1 đang chạy (dưới 1 phút)", "Điều phối · cửa sổ 2 đang chạy (dưới 1 phút)"])
        self.assertEqual(page.run("String(getSelection())"), heading)  # only what the sessions do changed: the list itself is left alone
        self.assertEqual(self.rows(page), ["Điều phối · cửa sổ 2 Bạn gõ của cửa sổ hai", "Điều phối · cửa sổ 1 Bạn gõ của cửa sổ một"])

        # A session is a button: it narrows the timeline to itself, and widens it again. With the keyboard.
        buttons = "[...document.querySelectorAll('.act-actor')]"
        page.run(buttons + "[1].focus()")
        page.key("Enter")
        self.assertEqual(self.rows(page), ["Điều phối · cửa sổ 2 Bạn gõ của cửa sổ hai"])
        self.assertEqual(page.run("[$('activity-title').textContent, %s.map((node) => node.getAttribute('aria-pressed')), "
                                  "document.activeElement === %s[1]]" % (buttons, buttons)),
                         ["Hoạt động của shop · Điều phối · cửa sổ 2", ["false", "true"], True])
        self.hook("UserPromptSubmit", prompt="lại của cửa sổ một")
        self.hook("Stop", last_assistant_message="Xong.", **other)
        page.wait(ACT_ROWS + ".length === 2")
        self.assertEqual(self.rows(page)[1], "Điều phối · cửa sổ 2 Cuối lượt Xong.")
        self.assertEqual(page.run("document.activeElement === %s[1]" % buttons), True)  # its line changed; the focus stays on it
        page.key(" ")
        self.assertEqual(len(self.rows(page)), 4)
        self.assertEqual(page.run("[$('activity-title').textContent, %s.map((node) => node.getAttribute('aria-pressed'))]" % buttons),
                         ["Hoạt động của shop · mọi phiên", ["false", "false"]])

        # A window that closes; workers come after the windows; a session that ended long ago leaves, as on the server.
        self.hook("SessionEnd", reason="other", **other)
        page.wait(ACTORS + ".some((line) => line.endsWith('đã đóng'))")
        self.assertEqual(page.run(ACTORS), ["Điều phối đang chạy (dưới 1 phút)", "Điều phối · cửa sổ 2 đã đóng"])
        page.run(WITH_CLOCK)
        page.run("""receiveActivity({ type: "activity", epoch: activity.epoch, seq: activity.seq, reset: false, since: activity.since, events: [], actors: [
          { key: "w2", project: place.project, kind: "worker", window: null, worker: "worker-2", state: "running", doing: "npm run build",
            since: Date.now() / 1000 - 125, background: 0, sends: true },
          { key: "w10", project: place.project, kind: "worker", window: null, worker: "worker-10", state: "idle", doing: null,
            since: Date.now() / 1000, background: 0, sends: true },
          { key: "w1", project: place.project, kind: "worker", window: null, worker: "worker-1", state: "ended", doing: null,
            since: Date.now() / 1000 - 29 * 60, background: 0, sends: false }] }, false)""")
        self.assertEqual(page.run(ACTORS), ["Điều phối đang chạy (dưới 1 phút)", "Điều phối · cửa sổ 2 đã đóng", "worker-1 đã đóng",
                                            "worker-2 đang chạy: npm run build (2 phút)", "worker-10 đã xong lượt"])
        names = "[...document.querySelectorAll('.act-name')].map((node) => node.textContent)"
        page.run("later(61 * 1000); showActivity()")
        self.assertEqual(page.run(names), ["Điều phối", "Điều phối · cửa sổ 2", "worker-2", "worker-10"])
        page.run("later(30 * 60 * 1000); showActivity()")
        self.assertEqual(page.run(names), ["Điều phối", "worker-2", "worker-10"])
        self.assertEqual(len(self.rows(page)), 2)  # what the window that closed did went with it

    def test_a_session_of_which_nothing_was_heard_for_long(self):
        """Nobody tells the page when the user stops a turn with Esc. After a quarter of an hour without a word of a session
        that runs, the server marks it, and its line says since when nothing was heard and what was known last."""
        page = self.open_page()
        self.hook("PreToolUse", **BASH)
        self.see_activity(page)
        page.wait(ACTORS + "[0] === 'Điều phối đang chạy: npm test (dưới 1 phút)'")
        self.assertEqual(page.run("[...activity.actors.values()].map((kept) => [kept.actor.quiet, typeof kept.actor.heard])"), [[False, "number"]])
        # Ten past ten last night: read the next morning, the hour alone would look like this morning's.
        def ten_past_ten(days_ago):
            return page.run("(() => { const day = new Date(); day.setDate(day.getDate() - %d); return day.setHours(22, 10, 0, 0) / 1000; })()" % days_ago)
        heard, since = ten_past_ten(1), "22:10 hôm qua"

        def line(**known):
            """The line of the session after the server said this of it."""
            page.run("""(() => { const { actor } = [...activity.actors.values()][0];
              receiveActivity({ type: "activity", epoch: activity.epoch, seq: activity.seq, reset: false, since: activity.since, events: [],
                                actors: [{ ...actor, ...%s }] }, false); })()""" % json.dumps(known))
            return page.run("[%s[0], document.querySelector('.act-status').title]" % ACTORS)
        told = "Có thể lượt đã bị dừng bằng Esc, hoặc một lệnh đang chạy rất lâu."
        self.assertEqual(line(quiet=True, heard=heard), ["Điều phối không thấy gì từ %s · lần cuối: đang chạy npm test" % since, told])
        self.assertEqual(page.run("document.querySelector('.act-status code').textContent"), "npm test")
        self.assertEqual(line(quiet=True, heard=heard, doing=None), ["Điều phối không thấy gì từ %s · lần cuối: đang chạy" % since, told])
        self.assertEqual(line(quiet=True, heard=heard, doing=None, state="waiting_permission"),
                         ["Điều phối không thấy gì từ %s · lần cuối: đang chờ bạn cho phép" % since, told])
        midnight = page.run("new Date().setHours(0, 0, 0, 0) / 1000")
        self.assertEqual(line(quiet=True, heard=midnight, state="running")[0], "Điều phối không thấy gì từ 00:00 hôm nay · lần cuối: đang chạy")
        self.assertRegex(line(quiet=True, heard=ten_past_ten(3))[0],
                         r"^Điều phối không thấy gì từ 22:10 ngày \d+/\d+/\d{4} · lần cuối: đang chạy$")
        # A session that ended or whose turn is over is never marked; were it, the line would say what is known for sure.
        self.assertEqual(line(quiet=True, heard=heard, doing=None, state="ended"), ["Điều phối đã đóng", ""])
        # The next word of the session takes the mark away.
        self.assertEqual(line(quiet=False, heard=time.time(), doing="npm test", state="running"),
                         ["Điều phối đang chạy: npm test (dưới 1 phút)", ""])
        self.hook("PostToolUse", duration_ms=5, tool_response={"stdout": "ok", "stderr": ""}, **BASH)
        page.wait(ACTORS + "[0] === 'Điều phối đang chạy (dưới 1 phút)'")

    def test_the_timeline_follows_its_end_and_keeps_what_the_server_keeps(self):
        page = self.open_page()
        page.size(1280, 800)
        self.see_activity(page)
        for number in range(40):
            self.hook("UserPromptSubmit", prompt="câu %d" % number)
        page.wait(ACT_ROWS + ".length === 40")
        self.assertEqual(page.run("[%s < 2, $('activity-end').checkVisibility()]" % TO_END), [True, False])
        # On a normal screen the timeline scrolls on its own, and what the tab says below it stays in view.
        self.assertTrue(page.run("document.querySelectorAll('.act-note').length === 3 && "
                                 "[...document.querySelectorAll('.act-note')].every((note) => note.getBoundingClientRect().bottom <= innerHeight) && "
                                 "$('activity-log').scrollHeight > $('activity-log').clientHeight && document.documentElement.scrollHeight <= innerHeight"))
        # A line that opens pushes the end away without anything being scrolled: the button is there at once, not with the
        # next tick of the clock.
        newest = "document.querySelector('#activity-log > details:last-child > summary').click()"
        page.run("pause(300)")  # the timeline has told that it moved to its end: what follows is not the answer to that
        page.run(newest)
        self.assertTrue(page.run("pause(300).then(() => $('activity-end').checkVisibility())"))
        page.run(newest + "; $('activity-log').scrollTop = $('activity-log').scrollHeight")
        page.wait("!$('activity-end').checkVisibility()")
        page.run("$('activity-log').scrollTop = 0")  # the user reads something earlier: nothing moves under his eyes
        page.wait("$('activity-end').checkVisibility()")
        self.hook("UserPromptSubmit", prompt="câu 40")
        page.wait(ACT_ROWS + ".length === 41")
        self.assertEqual(page.run("[$('activity-log').scrollTop, $('activity-end').checkVisibility()]"), [0, True])
        page.run("$('activity-end').focus()")
        page.key("Enter")
        page.wait("!$('activity-end').checkVisibility()")
        self.assertEqual(page.run("[%s < 2, document.activeElement.id]" % TO_END), [True, "activity-log"])
        self.hook("UserPromptSubmit", prompt="câu 41")
        page.wait(ACT_ROWS + ".length === 42")
        self.assertLess(page.run(TO_END), 2)
        page.run("document.querySelector('#activity-log > details:last-child > summary').click()")  # he reads the newest line: it stays where it is
        page.wait("$('activity-end').checkVisibility()")
        top = "Math.round(document.querySelector('#activity-log > details[open]').getBoundingClientRect().top)"
        before = page.run(top)
        self.hook("UserPromptSubmit", prompt="câu 42")
        page.wait(ACT_ROWS + ".length === 43")
        self.assertEqual(page.run(top), before)
        # He looks at the questions and comes back: the tab opens at the newest, wherever he had been reading.
        page.run("$('activity-log').scrollTop = 0; $('tab-open').click()")
        self.see_activity(page)
        self.assertEqual(page.run("[%s < 2, $('activity-end').checkVisibility()]" % TO_END), [True, False])

        # So many lines of a session, as on the server.
        for number in range(43, 310):
            self.hook("UserPromptSubmit", prompt="câu %d" % number)
        page.wait(ACT_ROWS + ".at(-1).endsWith('câu 309')")
        rows = self.rows(page)
        self.assertEqual((len(rows), rows[0]), (300, "Điều phối Bạn gõ câu 10"))
        self.assertEqual(page.run("document.querySelector('#activity-log > details[open] .act-title').textContent"), "câu 41")

        # And so much text of a session: a tab that saw everything keeps about what a new tab is told.
        other = {"env": {"CLAUDE_CODE_SESSION_ID": "s2"}}
        self.orc("start", **other)
        for number in range(300):
            self.hook("UserPromptSubmit", prompt="%03d " % number + "x" * 3996, **other)
        page.wait(ACT_ROWS + ".at(-1).includes('Bạn gõ 299 x')")
        count = "document.querySelectorAll('#activity-log > details').length"
        new = self.tab_with_the_token(page)
        self.see_activity(new)
        new.wait(ACT_ROWS + ".at(-1)?.includes('Bạn gõ 299 x')")
        kept, told = page.run(count) - 300, new.run(count) - 300
        self.assertTrue(200 < told < 290, told)
        self.assertLessEqual(abs(kept - told), 3, (kept, told))
        self.assertEqual(new.run("[%s < 2, $('activity-end').checkVisibility()]" % TO_END), [True, False])  # a tab that opens begins at the end

    def test_the_activity_of_several_projects(self):
        game = self.second()
        page = self.open_page()
        self.orc("start", **game)
        self.hook("UserPromptSubmit", prompt="của shop")
        self.hook("UserPromptSubmit", prompt="của game", **game)
        page.run("$('tab-open').focus()")
        page.key("ArrowRight")
        page.key("ArrowRight")
        self.assertEqual(page.run("[document.activeElement.id, $('panel-activity').hidden, $('panel-done').hidden, $('tab-activity').tabIndex]"),
                         ["tab-activity", False, True, 0])
        page.wait(ACT_ROWS + ".length === 1")
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ của shop"])
        self.assertEqual(page.run("[...document.querySelectorAll('.act-project')].map((node) => node.innerText.replace(/\\s+/g, ' ').trim())"),
                         ["shop Điều phối đang chạy (dưới 1 phút)", "game Điều phối đang chạy (dưới 1 phút)"])
        choice = "[$('activity-filter').checkVisibility(), [...$('activity-project').options].map((option) => option.textContent), $('activity-project').selectedOptions[0]?.textContent]"
        self.assertEqual(page.run(choice), [True, ["shop", "game"], "shop"])
        page.run("$('activity-project').value = $('activity-project').options[1].value; $('activity-project').dispatchEvent(new Event('change'))")
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ của game"])
        self.assertEqual(page.run("$('activity-title').textContent"), "Hoạt động của game · mọi phiên")
        page.run("document.querySelectorAll('.act-actor')[0].click()")  # a session of the other project brings its project along
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ của shop"])
        self.assertEqual(page.run("[$('activity-title').textContent, $('activity-project').selectedOptions[0].textContent]"),
                         ["Hoạt động của shop · Điều phối", "shop"])
        page.run("$('tab-activity').focus()")
        page.key("ArrowRight")  # around to the first
        self.assertEqual(page.run("[document.activeElement.id, $('panel-open').hidden]"), ["tab-open", False])
        page.key("ArrowLeft")  # and back around to the last
        self.assertEqual(page.run("[document.activeElement.id, $('panel-activity').hidden]"), ["tab-activity", False])

        self.hook("SessionEnd", **game)  # nothing is open there, so the project leaves the page, and what it did goes with it
        page.wait("document.querySelectorAll('.act-project').length === 1")
        self.assertEqual(page.run("[[...activity.actors.values()].map((kept) => kept.actor.project === snapshot.projects[0].id), "
                                  "$('activity-filter').checkVisibility()]"), [[True], False])
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ của shop"])

    def test_activity_is_kept_over_a_reload_and_not_by_the_next_server(self):
        page = self.open_page()
        self.hook("UserPromptSubmit", prompt="trước")
        self.see_activity(page)
        page.wait(ACT_ROWS + ".length === 1")
        page.run("(() => { const real = receiveActivity; window.lines = []; "
                 "receiveActivity = (message, isNew) => { lines.push([message.reset, message.events.length]); real(message, isNew); }; })()")
        page.run("stream.abort()")  # the connection is lost for a moment: the page asks for what it has not seen, and gets that only
        self.hook("UserPromptSubmit", prompt="trong lúc mất kết nối")
        page.wait(ACT_ROWS + ".length === 2")
        self.assertEqual(page.run("[...activity.actors.values()].map((kept) => kept.list.length)"), [2])
        self.assertEqual(page.run("[lines.some(([reset]) => reset), lines.reduce((sum, [, events]) => sum + events, 0)]"), [False, 1])
        self.reload(page)
        self.see_activity(page)
        page.wait(ACT_ROWS + ".length === 2")
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ trước", "Điều phối Bạn gõ trong lúc mất kết nối"])
        before = page.run("[activity.epoch, activity.since]")

        self.hand_over()  # an update of the plugin: the next server has kept nothing
        page.wait("connection === 'connected' && activity.epoch !== %s" % json.dumps(before[0]))
        self.assertEqual(page.run("[%s, $('activity-empty').textContent, activity.since >= %r]" % (ACT_ROWS, before[1])),
                         [[], "Chưa có hoạt động nào được ghi lại.", True])
        page.wait(ACTORS + ".length === 1")
        self.assertEqual(page.run(ACTORS), ["Điều phối " + SILENT])
        self.hook("UserPromptSubmit", prompt="sau")
        page.wait(ACT_ROWS + ".length === 1")
        self.assertEqual(self.rows(page), ["Điều phối Bạn gõ sau"])

    def test_the_activity_fits_on_a_narrow_dark_page(self):
        page = self.open_page()
        long = "Lưutiếntrình" * 40
        self.hook("PostToolUse", tool_name="mcp__" + "x" * 80, tool_input={"command": long, "file_path": "/a/" + "b" * 300}, tool_use_id="toolu_01",
                  tool_response=long * 3, agent_type="nguoi-kiem-tra" * 5)
        self.hook("PreToolUse", tool_name="Bash", tool_input={"command": long}, tool_use_id="toolu_02")
        self.see_activity(page)
        page.wait(ACT_ROWS + ".length === 2")
        page.run("for (const row of document.querySelectorAll('#activity-log > details')) row.open = true")
        light = page.run("getComputedStyle($('activity-title')).color")
        for width in (320, 767, 768, 1023, 1280, 1920):
            page.size(width, 800, dark=True)
            self.assertEqual(page.run("[...document.querySelectorAll('.tabs, .tabs *, #panel-activity, #panel-activity *')].filter((node) => { "
                                      "const box = node.getBoundingClientRect(); return node.checkVisibility() && (box.right > innerWidth + 0.5 || box.width > innerWidth); })"
                                      ".map((node) => node.className || node.id || node.tagName)"), [], width)
            self.assertTrue(page.run("document.documentElement.scrollWidth <= innerWidth"), width)
        self.assertNotEqual(page.run("getComputedStyle($('activity-title')).color"), light)


def run_in_groups():
    """All tests, in several processes with a browser each. Returns 0 when every one of them passed."""
    names = unittest.TestLoader().getTestCaseNames(PageCase)
    groups = [subprocess.Popen([sys.executable, os.path.abspath(__file__)] + names[first::GROUPS], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
              for first in range(GROUPS)]
    for group in groups:
        print(group.communicate()[0].decode("utf-8", "replace"))
    failed = sum(group.returncode != 0 for group in groups)
    print("%d tests in %d browsers: %s" % (len(names), GROUPS, "%d groups FAILED, see above" % failed if failed else "OK"))
    return int(failed > 0)


if __name__ == "__main__":
    if find_browser() is None:
        sys.exit("Chrome or Edge was not found. Set BROWSER_PATH to its program.")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) == 1:
        sys.exit(run_in_groups())
    unittest.main(verbosity=2, durations=20, argv=sys.argv[:1] + ["PageCase." + name for name in sys.argv[1:]])
