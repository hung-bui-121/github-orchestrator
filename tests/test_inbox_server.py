"""The rules of one project and of the server's life (with a fake clock), and the HTTP surface, in one process."""
import http.client
import json
import os
import re
import tempfile
import threading
import time
import unittest
from unittest import mock

from inbox_case import QUESTION, BoardCase, HttpCase, wait_until
from orclib import media
from orclib.core import OrcError
from orclib.inboxlib import server as server_module
from orclib.inboxlib.dashboard import MAX_PAGES
from orclib.inboxlib.server import MAX_BODY, load_page
from orclib.inboxlib.uploads import MAX_SHEET_BYTES
from orclib.inboxlib.validation import MAX_MESSAGE, MAX_VALUE


class HubCase(BoardCase):
    def setUp(self):
        super().setUp()
        self.open()

    def poll(self, session, waiter=None, first=True):
        """What one `wait` request returns when it does not have to block."""
        return self.hub.wait(session, waiter or "w-" + session, first, seconds=0)

    def end(self, session):
        self.board.session_end(self.shop, session)

    def ticket(self):
        return self.register("shop", "a", open_page=True)["page_ticket"]


class WaitTest(HubCase):
    def test_waiting_then_answered(self):
        self.assertEqual(self.poll("a")["status"], "waiting")  # a bug report can come at any time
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
        self.assertEqual(self.poll("a")["status"], "waiting")

    def test_without_a_session_it_ends_when_nothing_is_open(self):
        self.assertEqual(self.poll("")["status"], "nothing_pending")
        self.hub.ask("", [QUESTION])
        self.assertEqual(self.poll("")["status"], "waiting")

    def test_sessions_do_not_take_each_others_answers(self):
        self.hub.register("b")
        question, = self.hub.ask("a", [QUESTION])["ids"]
        self.hub.answer(question, [0], "")
        self.assertEqual(self.poll("b")["status"], "waiting")
        self.end("a")  # nobody else will come for it
        self.assertEqual(self.poll("b")["status"], "answered")

    def test_a_new_wait_replaces_the_old_one(self):
        self.hub.ask("a", [QUESTION])
        self.poll("a", "old")
        self.poll("a", "new")
        self.assertEqual(self.poll("a", "old", first=False)["status"], "replaced")
        self.assertEqual(self.poll("a", "new", first=False)["status"], "waiting")

    def test_stopping_ends_a_wait(self):
        self.hub.ask("a", [QUESTION])
        self.board.stop()
        with self.assertRaises(OrcError) as caught:
            self.poll("a")
        self.assertEqual(caught.exception.code, "inbox_stopped")


class LifetimeTest(HubCase):
    def test_stops_with_the_last_session(self):
        self.hub.register("a")
        self.hub.register("b")
        self.end("a")
        self.end("unknown")
        self.assertFalse(self.board.stopping)
        self.end("b")
        self.assertTrue(self.board.stopping)

    def test_a_foreign_session_does_not_stop_it(self):
        self.end("someone")
        self.assertFalse(self.board.stopping)

    def test_stops_after_twelve_quiet_hours(self):
        self.hub.register("a")
        self.clock.now += 12 * 3600 - 1
        self.assertLessEqual(self.board.tick(), 1)
        self.assertFalse(self.board.stopping)
        self.clock.now += 2
        self.board.tick()
        self.assertTrue(self.board.stopping)

    def test_browser_is_opened_once_and_again_after_a_failure(self):
        def asked():
            return self.board.ask(self.shop, "a", [QUESTION])["page_ticket"]
        self.assertTrue(self.ticket())
        self.assertIsNone(asked())
        self.board.page_failed()
        self.assertTrue(asked())
        self.clock.now += 60  # opened, but it never connected or was closed
        self.assertTrue(asked())

    def test_no_second_browser_page_right_after_a_replacement(self):
        self.board.expect_pages()
        self.assertIsNone(self.ticket())

    def test_tickets_work_once_and_not_forever(self):
        ticket = self.ticket()
        self.assertFalse(self.board.redeem("guess"))
        self.assertTrue(self.board.redeem(ticket))
        self.assertFalse(self.board.redeem(ticket))
        self.clock.now += 60
        ticket = self.ticket()
        self.clock.now += 601
        self.assertFalse(self.board.redeem(ticket))

    def test_nothing_is_changed_after_the_store_was_handed_over(self):
        question, = self.hub.ask("a", [QUESTION])["ids"]
        self.board.stop(replacing=True)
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
        self.assertLessEqual(self.board.tick(), 1)
        self.assertEqual(self.attention(), ["a"])
        self.clock.now += 1
        self.board.tick()
        self.assertEqual(self.attention(), [])


class AccessTest(HttpCase):
    def test_every_api_call_needs_token_host_and_origin(self):
        for method, path, body in (("GET", "/api/ping", None), ("GET", "/api/stream", None),
                                   ("POST", "/api/questions", {}), ("POST", "/api/answer", {}),
                                   ("POST", "/api/stop", {})):
            for headers in ({"X_Orc_Token": None}, {"X_Orc_Token": "x"}, {"X_Orc_Token": "." + self.shop}, {"X_Orc_Token": "\xe9"},
                            {"Host": "evil.example"}, {"Host": "localhost:%d" % self.server.server_port},
                            {"Origin": "https://evil.example"}, {"Origin": "null"}):
                with self.subTest(path=path, headers=headers):
                    status, data = self.request(method, path, body, **headers)
                    self.assertEqual((status, data["error"]), (403, "forbidden"))
        self.assertFalse(self.board.stopping)
        self.assertEqual(self.request("GET", "/api/ping", Origin=self.origin)[0], 200)

    def test_commands_cannot_be_reached_from_a_web_page(self):
        """Not even from our own page, which has the token."""
        for path, body in (("/api/register", self.details("other")), ("/api/ask", {"questions": [QUESTION]}),
                           ("/api/close", {}), ("/api/stop", {}), ("/api/questions", {}), ("/api/people", {}), ("/api/done", {"id": 1})):
            with self.subTest(path=path):
                self.assertEqual(self.request("POST", path, body, Origin=self.origin)[1]["error"], "forbidden")
        self.assertEqual((len(self.board.hubs), self.board.stopping, self.hub.store.open()), (1, False, []))
        self.assertEqual(self.request("POST", "/api/register", self.details("other"))[0], 200)

    def test_the_page_itself_is_public_but_guarded(self):
        self.assertEqual(self.request("GET", "/", Host="evil.example")[0], 403)
        _, response = self.open_url("GET", "/", X_Orc_Token=None)
        html = response.read().decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertNotIn(self.server.token, html)
        self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy"))
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertIsNone(response.getheader("Set-Cookie"))

    def test_a_ticket_buys_the_token_once(self):
        ticket = self.register("shop", "a", open_page=True)["page_ticket"]

        def attempt(**headers):
            return self.request("POST", "/api/sign-in", {"ticket": ticket}, X_Orc_Token=None, **headers)
        self.assertEqual(attempt(Origin="https://evil.example")[0], 403)
        self.assertEqual(attempt(Origin=self.origin), (200, {"token": self.server.token, "view_only": True}))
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
            self.assertEqual(page()["questions"], [])
        closed, = self.history()["items"]
        self.assertEqual((closed["answer"], closed["delivered"]), ({"choices": ["B"], "text": ""}, False))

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

    def test_half_a_character_is_refused(self):
        """A browser that cuts an emoji in two sends it as \\ud83d."""
        question = self.ask()
        for path, body in (("answer", {"id": question, "choices": [], "text": "x\ud83d"}),
                           ("ask", {"questions": [dict(QUESTION, text="\ud83d")]}), ("history", {"project": None, "text": "\ud83d"})):
            for raw in (json.dumps(dict(body)), json.dumps(body, ensure_ascii=False)):
                status, data = self.request("POST", "/api/" + path, raw.encode("utf-8", "surrogatepass"))
                self.assertEqual((status, data["error"]), (400, "bad_request"))
                self.assertIn("ký tự", data["message"])
        self.assertEqual(len(self.hub.store.open()), 1)

    def test_a_wait_that_hung_up_takes_nothing(self):
        """Its process was killed; the request lives on in the server."""
        question, results, wait = self.ask(), [], self.hub.wait
        with mock.patch.object(self.hub, "wait", lambda *args, **more: results.append(wait(*args, **more)) or results[-1]):
            body = json.dumps({"project": self.shop, "session": "a", "waiter": "w", "first": True}).encode("utf-8")
            connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
            connection.request("POST", "/api/wait", body, {"X-Orc-Token": self.server.token})
            wait_until(lambda: "a" in self.hub.waiters)
            connection.close()
            self.hub.answer(question, [0], "")
            wait_until(lambda: results)
        self.assertEqual(results, [{"status": "replaced", "answers": []}])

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
        self.assertIsNone(self.register("shop", "a", open_page=True)["page_ticket"])
        response.close()
        # noticed without waiting for a heartbeat
        wait_until(lambda: self.register("shop", "a", open_page=True)["page_ticket"], seconds=5)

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
        # The only address: an issue on GitHub. tests/browser checks what may become a part of it.
        self.assertEqual(re.findall(r"\w+://[^\s,`\"']*", html), ["https://github.com/${repository}/issues/${number}"])
        for forbidden in (r"innerHTML", r"outerHTML", r"insertAdjacent", r"document\.write", r"\beval\(",
                          r"@import", r"\ssrc=", r"\sstyle=", r"\son\w+=\"", r"setInterval"):
            self.assertIsNone(re.search(forbidden, html), forbidden)
        self.assertEqual(html.count("<script>"), 1)
        self.assertEqual(html.count("<style>"), 1)

    def test_no_function_of_the_page_takes_the_place_of_another(self):
        """Of two functions with one name the later one is called everywhere, and nothing says so."""
        with open(server_module.PAGE_PATH, encoding="utf-8") as handle:
            names = re.findall(r"^(?:async )?function\*? (\w+)", handle.read(), re.MULTILINE)
        self.assertGreater(len(names), 100)
        self.assertEqual(sorted(name for name in set(names) if names.count(name) > 1), [])

    def test_limits_on_the_page_are_those_of_the_server(self):
        with open(server_module.PAGE_PATH, encoding="utf-8") as handle:
            page = handle.read()
        megabyte = 1024 * 1024
        for constant in ("MAX_ANSWER = %d;" % MAX_VALUE["lines"],
                         "MAX_VALUE = { text: %d, lines: MAX_ANSWER };" % MAX_VALUE["text"],
                         "MAX_FILE_BYTES = %d * MEGABYTE;" % (media.MAX_BYTES[media.VIDEO] / megabyte),
                         "MAX_SHEET_BYTES = %d * MEGABYTE;" % (MAX_SHEET_BYTES / megabyte)):
            self.assertIn("const " + constant, page)

    def test_a_message_is_as_long_on_the_page_as_the_server_takes_it(self):
        with open(server_module.PAGE_PATH, encoding="utf-8") as handle:
            self.assertIn("const MAX_MESSAGE = %d;" % MAX_MESSAGE, handle.read())

    def test_the_page_key_stays_in_the_memory_of_the_tab(self):
        """No line of the page that names it writes it anywhere. tests/browser looks at what a real tab keeps."""
        with open(server_module.PAGE_PATH, encoding="utf-8") as handle:
            script = handle.read().partition("<script>")[2]
        uses = [line.strip() for line in script.splitlines() if re.search(r"\bpageKey\b|page_key", line)]
        self.assertTrue(uses)
        for line in uses:
            self.assertIsNone(re.search(r"storage|Storage|cookie|location|history\.|console|indexedDB|\bopen\(|href", line), line)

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


if __name__ == "__main__":
    unittest.main()
