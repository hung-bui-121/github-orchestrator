"""inboxlib.server: the hub's rules (with a fake clock) and the HTTP surface, in one process."""
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator", "scripts")
sys.path.insert(0, os.path.abspath(SCRIPTS))

from orclib import media  # noqa: E402
from orclib.core import OrcError  # noqa: E402
from orclib.inboxlib import server as server_module  # noqa: E402
from orclib.inboxlib.hub import MAX_PAGES, Hub  # noqa: E402
from orclib.inboxlib.server import MAX_BODY, Server, load_page, project_name  # noqa: E402
from orclib.inboxlib.store import Store  # noqa: E402
from orclib.inboxlib.uploads import MAX_SHEET_BYTES  # noqa: E402
from orclib.inboxlib.validation import MAX_VALUE  # noqa: E402

QUESTION = {"text": "Chọn gì?", "issue": 12, "options": [{"label": "A"}, {"label": "B"}]}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class HubCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = Clock()
        self.hub = Hub(Store(folder.name), "shop", clock=self.clock)

    def poll(self, session, waiter=None, first=True):
        """What one `wait` request returns when it does not have to block."""
        return self.hub.wait(session, waiter or "w-" + session, first, seconds=0)


class WaitTest(HubCase):
    def test_nothing_pending_then_waiting_then_answered(self):
        self.assertEqual(self.poll("a")["status"], "nothing_pending")
        question, = self.hub.ask("a", [QUESTION])["ids"]
        self.assertEqual(self.poll("a")["status"], "waiting")
        self.hub.answer(question, [1], "")
        for _ in range(2):  # not delivered until confirmed
            result = self.poll("a")
            self.assertEqual(result["status"], "answered")
            answer, = result["answers"]
            self.assertEqual((answer["id"], answer["text"], answer["issue"], answer["answer"]),
                             (question, "Chọn gì?", 12, {"choices": ["B"], "text": ""}))
        self.hub.delivered([question])
        self.assertEqual(self.poll("a")["status"], "nothing_pending")

    def test_sessions_do_not_take_each_others_answers(self):
        self.hub.register("b")
        question, = self.hub.ask("a", [QUESTION])["ids"]
        self.hub.answer(question, [0], "")
        self.assertEqual(self.poll("b")["status"], "nothing_pending")
        self.hub.session_end("a")  # nobody else will come for it
        self.assertEqual(self.poll("b")["status"], "answered")

    def test_a_new_wait_replaces_the_old_one(self):
        self.hub.ask("a", [QUESTION])
        self.poll("a", "old")
        self.poll("a", "new")
        self.assertEqual(self.poll("a", "old", first=False)["status"], "replaced")
        self.assertEqual(self.poll("a", "new", first=False)["status"], "waiting")

    def test_stopping_ends_a_wait(self):
        self.hub.ask("a", [QUESTION])
        self.hub.stop()
        with self.assertRaises(OrcError) as caught:
            self.poll("a")
        self.assertEqual(caught.exception.code, "inbox_stopped")


class LifetimeTest(HubCase):
    def test_stops_with_the_last_session(self):
        self.hub.register("a")
        self.hub.register("b")
        self.hub.session_end("a")
        self.hub.session_end("unknown")
        self.assertFalse(self.hub.stopping)
        self.hub.session_end("b")
        self.assertTrue(self.hub.stopping)

    def test_a_foreign_session_does_not_stop_it(self):
        self.hub.session_end("someone")
        self.assertFalse(self.hub.stopping)

    def test_stops_after_twelve_quiet_hours(self):
        self.hub.register("a")
        self.clock.now += 12 * 3600 - 1
        self.assertLessEqual(self.hub.tick(), 1)
        self.assertFalse(self.hub.stopping)
        self.clock.now += 2
        self.hub.tick()
        self.assertTrue(self.hub.stopping)

    def test_browser_is_opened_once_and_again_after_a_failure(self):
        self.assertTrue(self.hub.register("a", True)["page_ticket"])
        self.assertIsNone(self.hub.ask("a", [QUESTION])["page_ticket"])
        self.hub.page_failed()
        self.assertTrue(self.hub.ask("a", [QUESTION])["page_ticket"])
        self.clock.now += 60  # opened, but it never connected or was closed
        self.assertTrue(self.hub.ask("a", [QUESTION])["page_ticket"])

    def test_no_second_browser_page_right_after_a_replacement(self):
        self.hub.expect_pages()
        self.assertIsNone(self.hub.register("a", True)["page_ticket"])

    def test_tickets_work_once_and_not_forever(self):
        ticket = self.hub.register("a", True)["page_ticket"]
        self.assertFalse(self.hub.redeem("guess"))
        self.assertTrue(self.hub.redeem(ticket))
        self.assertFalse(self.hub.redeem(ticket))
        self.clock.now += 60
        ticket = self.hub.register("a", True)["page_ticket"]
        self.clock.now += 601
        self.assertFalse(self.hub.redeem(ticket))

    def test_nothing_is_changed_after_the_store_was_handed_over(self):
        question, = self.hub.ask("a", [QUESTION])["ids"]
        self.hub.stop(replacing=True)
        for change in (lambda: self.hub.answer(question, [0], ""), lambda: self.hub.ask("a", [QUESTION])):
            with self.assertRaises(OrcError) as caught:
                change()
            self.assertEqual((caught.exception.code, caught.exception.details["replacing"]), ("inbox_stopped", True))
        self.assertEqual(len(self.hub.store.open()), 1)


class AttentionTest(HubCase):
    def attention(self):
        return [item["session"] for item in self.hub.attention]

    def test_one_reminder_per_session_until_it_is_cleared(self):
        self.hub.notify("a", "shop")
        self.hub.notify("a", "shop")
        self.hub.notify("b", "shop")
        self.assertEqual(self.attention(), ["a", "b"])
        self.hub.clear("a")
        self.assertEqual(self.attention(), ["b"])
        self.hub.dismiss(self.hub.attention[0]["id"])
        self.assertEqual(self.attention(), [])

    def test_reminders_expire(self):
        self.hub.notify("a", "shop")
        self.clock.now += 299
        self.assertLessEqual(self.hub.tick(), 1)
        self.assertEqual(self.attention(), ["a"])
        self.clock.now += 1
        self.hub.tick()
        self.assertEqual(self.attention(), [])


class HttpCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.hub = Hub(Store(folder.name), "shop")
        self.server = Server(self.hub)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.hub.drain)
        self.addCleanup(self.hub.stop)
        self.origin = "http://127.0.0.1:%d" % self.server.server_port

    def open(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        sent = {"X-Orc-Token": self.server.token}
        sent.update({name.replace("_", "-"): value for name, value in headers.items()})
        payload = body if body is None or isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        connection.request(method, path, payload, {k: v for k, v in sent.items() if v is not None})
        return connection, connection.getresponse()

    def request(self, method, path, body=None, **headers):
        _, response = self.open(method, path, body, **headers)
        return response.status, json.loads(response.read().decode("utf-8"))

    def stream(self):
        """(connection, next_message) of a page."""
        connection, response = self.open("GET", "/api/stream")
        self.assertEqual(response.status, 200)

        def next_message():
            while True:
                line = response.readline()
                if not line:
                    return None
                if line.strip():
                    return json.loads(line.decode("utf-8"))
        return response, next_message


class AccessTest(HttpCase):
    def test_every_api_call_needs_token_host_and_origin(self):
        for method, path, body in (("GET", "/api/ping", None), ("GET", "/api/stream", None),
                                   ("POST", "/api/questions", {}), ("POST", "/api/answer", {}),
                                   ("POST", "/api/stop", {})):
            for headers in ({"X_Orc_Token": None}, {"X_Orc_Token": "x"}, {"X_Orc_Token": "\xe9"},
                            {"Host": "evil.example"}, {"Host": "localhost:%d" % self.server.server_port},
                            {"Origin": "https://evil.example"}, {"Origin": "null"}):
                with self.subTest(path=path, headers=headers):
                    status, data = self.request(method, path, body, **headers)
                    self.assertEqual((status, data["error"]), (403, "forbidden"))
        self.assertFalse(self.hub.stopping)
        self.assertEqual(self.request("GET", "/api/ping", Origin=self.origin)[0], 200)

    def test_the_page_itself_is_public_but_guarded(self):
        self.assertEqual(self.request("GET", "/", Host="evil.example")[0], 403)
        _, response = self.open("GET", "/", X_Orc_Token=None)
        html = response.read().decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertNotIn(self.server.token, html)
        self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy"))
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertIsNone(response.getheader("Set-Cookie"))

    def test_a_ticket_buys_the_token_once(self):
        ticket = self.hub.register("a", True)["page_ticket"]

        def attempt(**headers):
            return self.request("POST", "/api/sign-in", {"ticket": ticket}, X_Orc_Token=None, **headers)
        self.assertEqual(attempt(Origin="https://evil.example")[0], 403)
        self.assertEqual(attempt(Origin=self.origin), (200, {"token": self.server.token}))
        self.assertEqual(attempt()[1]["error"], "forbidden")

    def test_bad_requests(self):
        self.assertEqual(self.request("GET", "/api/nothing")[0], 404)
        self.assertEqual(self.request("POST", "/api/answer", b"{")[1]["error"], "bad_request")
        self.assertEqual(self.request("POST", "/api/answer", b"[]")[1]["error"], "bad_request")
        self.assertEqual(self.request("POST", "/api/answer", {"id": "1"})[1]["error"], "bad_request")
        status, data = self.request("POST", "/api/ask", b" " * (MAX_BODY + 1))
        self.assertEqual((status, data["error"]), (413, "body_too_large"))


class PageTest(HttpCase):
    def ask(self):
        status, data = self.request("POST", "/api/ask", {"session": "a", "questions": [QUESTION]})
        self.assertEqual(status, 200)
        return data["ids"][0]

    def test_pages_follow_every_change(self):
        pages = [self.stream()[1] for _ in range(2)]
        for page in pages:
            self.assertEqual(page()["questions"], [])
        question = self.ask()
        for page in pages:
            shown, = page()["questions"]
            self.assertEqual((shown["id"], shown["text"], shown["issue"]), (question, "Chọn gì?", 12))
            self.assertNotIn("session", shown)
        self.assertEqual(self.request("POST", "/api/answer", {"id": question, "choices": [1], "text": ""})[0], 200)
        for page in pages:
            state = page()
            self.assertEqual(state["questions"], [])
            self.assertEqual(state["history"][0]["answer"], {"choices": ["B"], "text": ""})
            self.assertFalse(state["history"][0]["delivered"])

    def test_wrong_answers_are_explained(self):
        question = self.ask()
        for body, status, code in (({"id": question, "choices": [7], "text": ""}, 400, "answer_invalid"),
                                   ({"id": 99, "choices": [0], "text": ""}, 404, "question_not_found")):
            got, data = self.request("POST", "/api/answer", body)
            self.assertEqual((got, data["error"]), (status, code))
            self.assertTrue(data["message"])
        self.hub.resolve(question, "trong chat")
        got, data = self.request("POST", "/api/answer", {"id": question, "choices": [0], "text": ""})
        self.assertEqual((got, data["error"]), (409, "already_answered"))
        self.assertIn("khung chat", data["message"])

    def test_an_answer_ends_a_blocked_wait(self):
        question = self.ask()
        result = []
        thread = threading.Thread(target=lambda: result.append(
            self.request("POST", "/api/wait", {"session": "a", "waiter": "w", "first": True})))
        thread.start()
        while not self.hub.waiters:
            time.sleep(0.005)
        self.request("POST", "/api/answer", {"id": question, "choices": [], "text": "tự viết"})
        thread.join(5)
        self.assertEqual(result[0][1]["answers"][0]["answer"]["text"], "tự viết")

    def test_connected_and_closed_pages_are_told_apart(self):
        response, page = self.stream()
        page()
        self.assertIsNone(self.hub.register("a", True)["page_ticket"])
        response.close()
        deadline = time.monotonic() + 5
        while not self.hub.register("a", True)["page_ticket"]:  # noticed without waiting for a heartbeat
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_too_many_pages_pause_the_oldest(self):
        pages = [self.stream()[1] for _ in range(MAX_PAGES)]
        for page in pages:
            page()
        self.assertEqual(self.stream()[1]()["type"], "state")
        self.assertEqual(pages[0](), {"type": "paused"})
        self.assertIsNone(pages[0]())
        self.ask()
        self.assertEqual(len(pages[1]()["questions"]), 1)

    def test_a_replacement_only_hangs_up(self):
        page = self.stream()[1]
        page()
        self.request("POST", "/api/stop", {"replacing": True})
        self.assertIsNone(page())  # no "stopped": the page connects again

    def test_stop_says_goodbye(self):
        page = self.stream()[1]
        page()
        self.assertEqual(self.request("POST", "/api/stop", {})[0], 200)
        self.assertEqual(page(), {"type": "stopped"})
        self.assertIsNone(page())


class PageFileTest(unittest.TestCase):
    def test_self_contained_and_plain_text_only(self):
        with open(server_module.PAGE_PATH, encoding="utf-8") as handle:
            html = handle.read()
        for forbidden in (r"https?://", r"innerHTML", r"outerHTML", r"insertAdjacent", r"document\.write", r"\beval\(",
                          r"@import", r"\ssrc=", r"\sstyle=", r"\son\w+=\"", r"setInterval"):
            self.assertIsNone(re.search(forbidden, html), forbidden)
        self.assertEqual(html.count("<script>"), 1)
        self.assertEqual(html.count("<style>"), 1)

    def test_limits_on_the_page_are_those_of_the_server(self):
        with open(server_module.PAGE_PATH, encoding="utf-8") as handle:
            page = handle.read()
        megabyte = 1024 * 1024
        for constant in ("MAX_ANSWER = %d;" % MAX_VALUE["lines"],
                         "MAX_VALUE = { text: %d, lines: MAX_ANSWER };" % MAX_VALUE["text"],
                         "MAX_FILE_BYTES = %d * MEGABYTE;" % (media.MAX_BYTES[media.VIDEO] / megabyte),
                         "MAX_SHEET_BYTES = %d * MEGABYTE;" % (MAX_SHEET_BYTES / megabyte)):
            self.assertIn("const " + constant, page)

    def test_policy_allows_own_media_and_nothing_else_new(self):
        directives = dict(part.strip().split(" ", 1) for part in load_page()[1].split(";"))
        self.assertEqual((directives["img-src"], directives["media-src"]), ("data: blob:", "blob:"))
        self.assertEqual((directives["default-src"], directives["connect-src"]), ("'none'", "'self'"))

    def test_windows_line_ends_do_not_change_the_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            results = []
            for name, end in (("lf", b"\n"), ("crlf", b"\r\n")):
                path = os.path.join(folder, name)
                with open(path, "wb") as handle:
                    handle.write(end.join([b"<style>", b"a{}", b"</style>", b"<script>", b"1", b"</script>"]))
                results.append(load_page(path))
        self.assertEqual(results[0], results[1])

    def test_project_name(self):
        self.assertEqual(project_name(os.path.join("x", "shop", ".git", "orc", "inbox")), "shop")
        self.assertEqual(project_name(os.path.join("x", "shop.git", "orc", "inbox")), "shop.git")


if __name__ == "__main__":
    unittest.main()
