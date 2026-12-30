"""The rules of one project and of the server's life (with a fake clock), and the HTTP surface, in one process."""
import http.client
import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from inbox_case import QUESTION, BoardCase, HttpCase, wait_until
from orclib import VERSION, media
from orclib.core import OrcError
from orclib.inboxlib import client, proof
from orclib.inboxlib import dashboard as dashboard_module
from orclib.inboxlib import server as server_module
from orclib.inboxlib.dashboard import FAULT_MARK, MAX_PAGES, OPEN_SECONDS
from orclib.inboxlib.runfiles import acquire_lock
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
        # The number of a process is saved with the project: only one that the file may hold is taken.
        for pid in (2 ** 31, 2 ** 60, 10 ** 30, -5, "7", 5.0, True):
            status, data = self.request("POST", "/api/register", dict(self.details(), session="a", pid=pid))
            self.assertEqual((status, data["error"]), (400, "bad_request"), pid)
        self.assertEqual(self.request("POST", "/api/register", dict(self.details(), session="a", pid=2 ** 31 - 1))[0], 200)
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


NONCE = "0a1b2c3d4e5f6071" * 2


class ProofCase(HttpCase):
    """The server shows that it holds the key of the user's folder: to whoever greets it, and with every answer to a
    request that came with a number. See orclib/inboxlib/proof.py; the three sums themselves are in test_proof."""

    def talk(self, *requests):
        """What the server answers to requests that are sent one after the other on ONE connection, each when the answer
        to the one before it is there: [(status, headers, body)], and None for each that the server did not take any more."""
        connection = socket.create_connection(("127.0.0.1", self.server.server_port), 10)
        self.addCleanup(connection.close)
        connection.settimeout(10)
        answers = []
        for request in requests:
            try:
                connection.sendall(request)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(65536)
                    if not chunk:
                        raise ConnectionError()
                    data += chunk
                head, _, body = data.partition(b"\r\n\r\n")
                status, *lines = head.decode("latin-1").split("\r\n")
                headers = dict(line.split(": ", 1) for line in lines)
                while len(body) < int(headers["Content-Length"]):
                    body += connection.recv(65536)
                answers.append((int(status.split(" ")[1]), headers, body))
            except OSError:
                answers.append(None)
        self.left_open = True
        try:  # whether the server keeps the connection for more
            connection.settimeout(0.5)
            self.left_open = connection.recv(1) != b""
        except socket.timeout:
            pass
        except OSError:
            self.left_open = False
        return answers

    def greeting(self, nonce=NONCE, body=b"", **headers):
        """The bytes of a greeting as hooks/orc-send.py and the commands send it."""
        sent = {"Host": "127.0.0.1:%d" % self.server.server_port, "X-Orc-Nonce": nonce, "Content-Length": len(body)}
        sent.update({name.replace("_", "-"): value for name, value in headers.items()})
        lines = ["%s: %s" % (name, value) for name, value in sent.items() if value is not None]
        return ("POST /api/hello HTTP/1.1\r\n" + "\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    def proved(self, method, path, body=None, nonce=NONCE, **headers):
        """(status, the header with the proof, the proof this server owes for exactly this request and this answer)."""
        payload = body if body is None or isinstance(body, bytes) else json.dumps(dict({"project": self.shop}, **body)).encode("utf-8")
        _, response = self.open_url(method, path, payload, X_Orc_Nonce=nonce, **headers)
        answer = response.read()
        owed = proof.reply_proof(self.server.hook_key, nonce or "", method, path, headers.get("X_Orc_Event", ""), payload or b"",
                                 response.status, answer)
        return response.status, response.getheader("X-Orc-Proof"), owed


class HelloTest(ProofCase):
    def test_anybody_is_greeted_and_gets_the_proof_for_the_number_sent(self):
        (status, headers, body), = self.talk(self.greeting())
        self.assertEqual((status, json.loads(body)), (200, {"app": server_module.APP, "version": VERSION, "protocol": 2}))
        self.assertEqual(headers["X-Orc-Proof"], proof.hello_proof(self.server.hook_key, NONCE, body))
        self.assertTrue(proof.is_key(self.server.hook_key))
        # Another number, another proof; and no proof is one for an answer of another kind.
        other = "f" * 32
        (_, again, same_body), = self.talk(self.greeting(other))
        self.assertEqual((same_body, again["X-Orc-Proof"]), (body, proof.hello_proof(self.server.hook_key, other, body)))
        self.assertNotEqual(again["X-Orc-Proof"], headers["X-Orc-Proof"])
        self.assertNotEqual(headers["X-Orc-Proof"], proof.reply_proof(self.server.hook_key, NONCE, "POST", "/api/hello", "", b"", 200, body))
        # Nothing of the server's own gets out with it.
        told = json.dumps(headers).encode() + body
        for name, secret in (("token", self.server.token), ("key", self.server.hook_key)):
            self.assertFalse(secret.encode() in told, name)  # said so that a failure does not print it
        # A token changes nothing, right or wrong: none is asked for.
        for token in (self.server.token, "wrong", self.server.token + "." + self.shop):
            (status, headers, _), = self.talk(self.greeting(X_Orc_Token=token))
            self.assertEqual((status, headers["X-Orc-Proof"]), (200, proof.hello_proof(self.server.hook_key, NONCE, body)))

    def test_no_web_page_is_greeted(self):
        for origin in (self.origin, "https://evil.example", "null"):
            (status, headers, body), = self.talk(self.greeting(Origin=origin))
            self.assertEqual((status, json.loads(body)["error"], "X-Orc-Proof" in headers), (403, "forbidden", False), origin)
        (status, headers, _), = self.talk(self.greeting(Host="evil.example"))
        self.assertEqual((status, "X-Orc-Proof" in headers), (403, False))

    def test_what_is_no_number_gets_no_proof(self):
        for nonce in (NONCE[:-1], NONCE + "0", NONCE.upper(), "g" + NONCE[1:], NONCE[:-1] + " ", "", None, "0" * 31 + "\xe9"):
            (status, headers, body), = self.talk(self.greeting(nonce))
            self.assertEqual((status, "X-Orc-Proof" in headers), (403, False), nonce)
            self.assertNotIn(b"version", body)
        # A greeting that does not say how long it is, or that is too long, is none.
        (status, headers, _), = self.talk(self.greeting(Content_Length=None))
        self.assertEqual((status, "X-Orc-Proof" in headers), (400, False))
        (status, headers, _), = self.talk(self.greeting(body=b" " * (MAX_BODY + 1)))
        self.assertEqual((status, "X-Orc-Proof" in headers), (413, False))
        _, response = self.open_url("GET", "/api/hello", X_Orc_Nonce=NONCE)  # and only a POST is one
        self.assertEqual((response.status, response.getheader("X-Orc-Proof") is None), (404, False))

    def test_the_connection_stays_for_the_one_request_that_follows(self):
        ping = ("GET /api/ping HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Orc-Token: %s\r\n\r\n" % (self.server.server_port, self.server.token)).encode()
        kept = self.greeting(Connection="keep-alive")
        hello, second, third = self.talk(kept, ping, ping)
        self.assertEqual((hello[0], hello[1]["Connection"], second[0], json.loads(second[2])["app"], third),
                         (200, "keep-alive", 200, server_module.APP, None))
        # However it is written, and with a body, which is read and not looked at.
        hello, second = self.talk(self.greeting(Connection="Keep-Alive", body=b'{"x": 1}'), ping)
        self.assertEqual((hello[0], hello[1].get("X-Orc-Proof"), second[0]),
                         (200, proof.hello_proof(self.server.hook_key, NONCE, hello[2]), 200))
        # Not for a greeting after a greeting: one request, and the server lets go.
        first, again, third = self.talk(kept, kept, ping)
        self.assertEqual((first[0], again[0], "Connection" in again[1], third), (200, 200, False, None))
        # Without the word, or with another one, the connection ends with the answer.
        for headers in ({}, {"Connection": "close"}, {"Connection": "upgrade"}):
            hello, second = self.talk(self.greeting(**headers), ping)
            self.assertEqual((hello[0], "Connection" in hello[1], second, self.left_open), (200, False, None, False), headers)
        # A greeting that was refused keeps nothing open.
        refused, second = self.talk(self.greeting(NONCE[:-1], Connection="keep-alive"), ping)
        self.assertEqual((refused[0], second), (403, None))
        # No other request keeps a connection, whatever it asks for.
        first, second = self.talk(ping.replace(b"\r\n\r\n", b"\r\nConnection: keep-alive\r\n\r\n"), ping)
        self.assertEqual((first[0], second), (200, None))


class FindTest(ProofCase):
    def find(self, directory, **headers):
        return self.request("POST", "/api/find", {"directory": directory}, **headers)

    def test_a_command_learns_the_id_of_its_project_from_the_server(self):
        place = self.place()
        self.assertEqual(self.find(place), (200, {"project": self.shop}))
        spellings = [place + os.sep, place.replace(os.sep, "/"), os.path.join(place, "..", "inbox"),
                     os.path.join(os.path.dirname(place), ".", "inbox")]
        for other in (place.upper(), place.swapcase()):
            if os.path.exists(other):  # a drive that takes both for one folder
                spellings.append(other)
        for spelling in spellings:
            self.assertEqual(self.find(spelling), (200, {"project": self.shop}), spelling)
        bank = self.open("bank")
        self.assertEqual(self.find(self.place("bank")), (200, {"project": bank}))
        self.assertNotEqual(bank, self.shop)

    def test_a_folder_that_is_not_on_the_page(self):
        os.makedirs(self.place("other"))
        for directory in (self.place("other"), self.place("nowhere"), os.path.dirname(self.place()), self.folder):
            status, data = self.find(directory)
            self.assertEqual((status, data["error"]), (404, "project_not_open"), directory)
        for directory in ("", "inbox", os.path.join("shop", ".git", "orc", "inbox")):
            self.assertEqual(self.find(directory)[1]["error"], "bad_request", directory)
        self.assertEqual(self.request("POST", "/api/find", {"directory": 7})[1]["error"], "bad_request")
        self.assertEqual(self.request("POST", "/api/find", {})[1]["error"], "bad_request")
        self.assertEqual(list(self.board.hubs), [self.shop])  # asking opens nothing

    def test_it_is_for_commands(self):
        for headers in ({"X_Orc_Token": None}, {"X_Orc_Token": "x"}, {"Origin": self.origin}, {"Origin": "https://evil.example"},
                        {"Host": "evil.example"}):
            status, data = self.find(self.place(), **headers)
            self.assertEqual((status, data["error"]), (403, "forbidden"), headers)
        _, response = self.open_url("GET", "/api/find")
        self.assertEqual(response.status, 404)

    def test_a_project_whose_pointer_is_gone_is_not_the_one_that_is_open(self):
        """It was deleted, and what is at its place now is another project: as `register` sees it."""
        os.remove(os.path.join(self.place(), "server.json"))
        status, data = self.find(self.place())
        self.assertEqual((status, data["error"]), (404, "project_not_open"))
        self.assertEqual(self.board.hubs, {})

    def test_once_the_server_stops(self):
        self.board.stop()
        status, data = self.find(self.place())
        self.assertEqual((status, data["error"]), (503, "inbox_stopped"))


class ReplyProofTest(ProofCase):
    def test_an_answer_to_a_request_with_a_number_is_tied_to_it(self):
        for method, path, body in (("POST", "/api/questions", {"session": "a"}), ("POST", "/api/find", {"directory": self.place()}),
                                   ("GET", "/api/ping", None),
                                   ("POST", "/api/ask", {"session": "a", "questions": [QUESTION]}), ("POST", "/api/history", {"project": None, "text": "ữ"})):
            status, given, owed = self.proved(method, path, body)
            self.assertEqual((status, given), (200, owed), path)

    def test_also_when_it_is_an_error(self):
        """What an error says changes what a command does, so it has to be the server's own word too."""
        for method, path, body, headers, status, error in (
                ("POST", "/api/questions", {"project": "unknown"}, {}, 404, "project_not_open"),
                ("POST", "/api/find", {"directory": self.place("nowhere")}, {}, 404, "project_not_open"),
                ("POST", "/api/answer", b"{", {}, 400, "bad_request"), ("POST", "/api/nothing", {}, {}, 404, "not_found"),
                ("GET", "/api/nothing", None, {}, 404, "not_found"), ("POST", "/api/done", {"id": 99}, {}, 404, "question_not_found"),
                ("GET", "/api/ping?x=1&y=%C3%A9", None, {}, 404, "not_found"),  # the address as it was sent, with what follows the "?"
                ("POST", "/api/questions", {}, {"X_Orc_Token": "wrong"}, 403, "forbidden"),
                ("POST", "/api/questions", {}, {"Origin": self.origin}, 403, "forbidden"),
                ("POST", "/api/message", {"text": "x"}, {"Origin": self.origin}, 403, "control_required"),
                ("POST", "/api/register", {}, {"X_Orc_Token": self.server.token + "." + self.shop}, 409, "plugin_outdated")):
            found, given, owed = self.proved(method, path, body, **headers)
            self.assertEqual((found, given), (status, owed), (path, error))
            self.assertEqual(self.request(method, path, body, **headers)[1]["error"], error)
        self.board.stop()
        found, given, owed = self.proved("POST", "/api/questions", {"session": "a"})
        self.assertEqual((found, given), (503, owed))

    def test_the_proof_is_of_this_request_and_this_answer_only(self):
        body = {"session": "a"}
        _, given, _ = self.proved("POST", "/api/questions", body)
        payload = json.dumps(dict({"project": self.shop}, **body)).encode("utf-8")
        answer = json.dumps({"questions": []}).encode("utf-8")
        parts = {"key": self.server.hook_key, "nonce": NONCE, "method": "POST", "path": "/api/questions", "event": "", "request": payload,
                 "status": 200, "reply": answer}
        self.assertEqual(given, proof.reply_proof(**parts))
        for part, other in (("nonce", "f" * 32), ("method", "GET"), ("path", "/api/questions?"), ("event", "Stop"),
                            ("request", payload + b" "), ("status", 201), ("reply", answer + b" "), ("key", proof.new_key())):
            self.assertNotEqual(given, proof.reply_proof(**dict(parts, **{part: other})), part)
        # The name of an event, when the request has one, is a part of it.
        status, given, owed = self.proved("POST", "/api/questions", body, X_Orc_Event="Stop")
        self.assertEqual((status, given), (200, owed))
        self.assertNotEqual(given, proof.reply_proof(**parts))

    def test_without_a_number_there_is_no_proof(self):
        for nonce in (None, "", NONCE[:-1], NONCE.upper(), NONCE + "0", "x" * 32):
            for method, path, body in (("POST", "/api/questions", {"session": "a"}), ("GET", "/api/ping", None), ("POST", "/api/nothing", {})):
                _, given, _ = self.proved(method, path, body, nonce=nonce)
                self.assertIsNone(given, (nonce, path))

    def test_a_request_that_was_not_read_to_its_end_gets_none(self):
        status, given, _ = self.proved("POST", "/api/ask", b" " * (MAX_BODY + 1))
        self.assertEqual((status, given), (413, None))
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/api/questions")  # it does not say how long it is
        for name, value in (("X-Orc-Token", self.server.token), ("X-Orc-Nonce", NONCE)):
            connection.putheader(name, value)
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual((response.status, response.getheader("X-Orc-Proof")), (400, None))

    def test_neither_the_page_nor_a_stream_nor_a_file_carries_one(self):
        for path, status in (("/", 200), ("/api/stream", 200), ("/api/stream?activity=", 200)):
            _, response = self.open_url("GET", path, X_Orc_Nonce=NONCE)
            self.assertEqual((response.status, response.getheader("X-Orc-Proof")), (status, None), path)
        image, png = os.path.join(self.folder, "a.png"), b"\x89PNG\r\n\x1a\n" + b"p" * 300
        with open(image, "wb") as handle:
            handle.write(png)
        question, = self.hub.ask("a", [dict(QUESTION, show=[{"path": image, "alt": "x"}], files={"max": 3})], folder=self.folder)["ids"]
        _, response = self.open_url("GET", "/api/file?project=%s&id=show-%d-0" % (self.shop, question), X_Orc_Nonce=NONCE)
        self.assertEqual((response.status, response.getheader("X-Orc-Proof")), (200, None))
        # An upload: its body is a file, which the server writes down as it comes and does not keep to sum it up.
        for body, status in ((png, 200), (b"no picture at all", 400)):
            _, response = self.open_url("POST", "/api/upload?project=%s&question=%d&name=b.png" % (self.shop, question), body, X_Orc_Nonce=NONCE)
            self.assertEqual((response.status, response.getheader("X-Orc-Proof")), (status, None), body[:4])

    def test_what_commands_of_before_ask_is_answered_as_before(self):
        status, ping = self.request("GET", "/api/ping")
        self.assertEqual((status, ping), (200, {"app": server_module.APP, "pid": os.getpid(), "version": VERSION, "protocol": 2}))
        self.assertEqual(server_module.PROTOCOL, 2)
        status, ping = self.request("GET", "/api/ping", X_Orc_Token=self.server.token + "." + self.shop)  # as a plugin before 0.4 asks
        self.assertEqual((status, ping["protocol"]), (200, 1))

    def test_the_key_is_kept_apart_from_what_every_pointer_gets(self):
        """`Dashboard.address` is copied into the pointer of every project: the key must be no part of it."""
        key = self.server.hook_key
        self.assertEqual(sorted(self.board.address), ["pid", "port", "python", "token"])
        self.assertFalse(key in json.dumps(self.board.address))  # said so that a failure does not print the key
        self.assertEqual(self.board.hook_key, key)
        self.open("bank")
        for name in ("shop", "bank"):
            with open(os.path.join(self.place(name), "server.json"), encoding="utf-8") as handle:
                pointer = json.load(handle)
            self.assertEqual(sorted(pointer), ["directory", "pid", "port", "python", "token"], name)  # as 0.6 wrote it
            self.assertFalse(key in json.dumps(pointer), name)
        for folder, _, names in os.walk(self.folder):
            for name in names:
                if name != "server.lock":
                    with open(os.path.join(folder, name), "rb") as handle:
                        self.assertFalse(key.encode() in handle.read(), name)
        # A second server has a key of its own, also on the port and with the token of the first.
        other = server_module.Server(self.board, self.server.page, 0, self.server.token)
        self.addCleanup(other.server_close)
        self.assertFalse(other.hook_key == key)
        self.assertEqual(other.token, self.server.token)


class FaultTest(ProofCase):
    """An error that nobody thought of while the server answers a request. It stays with that request, and is answered in
    words; before, the connection ended without an answer, and the command said that the page was not running."""

    def test_a_fault_of_ours_is_answered_in_words(self):
        words = "lời của người dùng 4711"
        inbox = client.Client(self.server.server_port, self.server.token, self.server.hook_key, self.shop)
        with self.fault_log() as log:
            with mock.patch.object(self.hub, "questions", side_effect=TypeError(words)):
                # The connection is not cut: the request gets an answer, and one with the proof that it is the server's.
                status, given, owed = self.proved("POST", "/api/questions", {"session": "a"})
                told = self.assertCode("server_fault", inbox.call, "questions", {"session": "a"})  # what a command gets
        self.assertEqual((status, given), (500, owed))
        self.assertNotIsInstance(told, client.ServerGone)  # which a command reads as "the page is not running"
        self.assertEqual(told.message, server_module.SERVER_FAULT % "TypeError")
        self.assertIn("server.log", told.message)
        self.assertEqual(self.faults(), {(self.shop, "POST /api/questions", "TypeError"): 2})
        # The log: where and what kind, once. Never the words of the error, which may quote what a project holds.
        self.assertEqual((log[0].count(FAULT_MARK), log[0].count("TypeError"), "4711" in log[0], "in _serve" in log[0]), (1, 1, False, True))
        # A request may say anything about its project: nothing of that is kept or written.
        with self.fault_log() as log:
            with mock.patch.object(self.board, "find", side_effect=KeyError(words)):
                status, data = self.request("POST", "/api/find", {"project": "../" + words, "directory": self.place()})
        self.assertEqual((status, data["error"], self.faults()), (500, "server_fault", {("", "POST /api/find", "KeyError"): 1}))
        self.assertNotIn("4711", log[0])
        # An error in words is none of this, and neither is a client that went away.
        with mock.patch.object(self.hub, "questions", side_effect=OrcError("store_failed", "Không ghi được.")):
            status, data = self.request("POST", "/api/questions", {"session": "a"})
        self.assertEqual((status, data["error"], data["message"]), (500, "store_failed", "Không ghi được."))
        self.assertEqual(self.faults(), {})
        status, data = self.request("POST", "/api/questions", {"session": "a"})
        self.assertEqual((status, data["questions"]), (200, []))

    def test_a_fault_outside_a_route_leaves_no_word_of_it_in_the_log(self):
        """A file that comes in and a file that is asked for are not answered where a fault of ours becomes an answer in
        words. There the library wrote the error into the log with its words, which may quote the request, and no test
        saw it happen. Now it is noted as every other fault: where, and what kind. The connection still ends without an
        answer."""
        words = "lời của yêu cầu 4711"
        places = (("a file that comes in", self.hub, "upload", "in _upload", "POST", "/api/upload?project=%s&question=1&name=a.png", b"x"),
                  ("a file that is asked for", self.board, "file_path", "in _file", "GET", "/api/file?project=%s&id=u1", None))
        for name, holder, method, frame, verb, path, body in places:
            with self.subTest(name):
                with self.fault_log() as log:
                    with mock.patch.object(holder, method, side_effect=TypeError(words)):
                        with self.assertRaises((http.client.HTTPException, OSError)):
                            self.open_url(verb, path % self.shop, body)
                self.assertEqual(self.faults(), {("", "request", "TypeError"): 1})
                self.assertEqual((log[0].count(FAULT_MARK), log[0].count("TypeError"), "4711" in log[0], frame in log[0]), (1, 1, False, True))
                self.assertIn(FAULT_MARK + " (request, project -):\n", log[0])
                # The server goes on, for this project too.
                status, data = self.request("POST", "/api/questions", {"session": "a"})
                self.assertEqual((status, data["questions"]), (200, []))
        # A client that went away is still nothing to write down.
        with self.fault_log() as log:
            with mock.patch.object(self.board, "file_path", side_effect=ConnectionResetError(words)):
                with self.assertRaises((http.client.HTTPException, OSError)):
                    self.open_url("GET", "/api/file?project=%s&id=u1" % self.shop)
        self.assertEqual((self.faults(), log[0]), ({}, ""))

    def test_a_fault_in_a_thread_leaves_no_word_of_it_in_the_log(self):
        """What the server does in the background nobody waits for, so an error there reaches nobody. Python wrote it into
        the log with its words, and no test saw it happen. Now it is noted as every other fault, whatever the thread."""
        words = "lời của dự án %d" % (4000 + 711)  # put together here: the log shows the line of the code that failed
        ended = []

        def work(error):
            ended.append(threading.current_thread())
            raise error
        with mock.patch.object(threading, "excepthook", server_module._thread_faults(self.board)):
            for error, noted in ((KeyError(words), {("", "thread", "KeyError"): 1}), (OSError(words), {("", "thread", "OSError"): 1}),
                                 (SystemExit(words), {})):  # the last is a thread that was told to end
                with self.subTest(type(error).__name__), self.fault_log() as log:
                    dashboard_module._in_background(work, error)
                    wait_until(lambda: ended)
                    ended.pop().join()  # it ends only after it has noted what happened
                    self.assertEqual(self.faults(), noted)
                self.assertEqual((log[0].count(FAULT_MARK + " (thread, project -):\n"), log[0].count(type(error).__name__), "in work" in log[0]),
                                 (1, 1, True) if noted else (0, 0, False))
                self.assertNotIn("4711", log[0])

    def test_the_server_notes_a_fault_in_any_of_its_threads(self):
        """The same with the server as it is started: a look at the workers that fails ends the thread that looks."""
        folder, words, boards, looked = tempfile.TemporaryDirectory(), "lời của dự án %d" % (4000 + 711), [], []
        self.addCleanup(folder.cleanup)

        def made(*args, **options):
            boards.append(dashboard_module.Dashboard(*args, **options))
            return boards[-1]

        def look(board):
            looked.append(threading.current_thread())
            raise KeyError(words)
        with self.fault_log() as log, mock.patch.dict(os.environ, ORC_INBOX_OPEN="0"), \
                mock.patch.object(threading, "excepthook", threading.excepthook), \
                mock.patch.object(server_module, "Dashboard", made), \
                mock.patch.object(dashboard_module.Dashboard, "look_at_teams", look):
            server = threading.Thread(target=server_module.main, args=(folder.name,))
            server.start()
            try:
                wait_until(lambda: looked)
                looked[0].join()  # it ends only after it has noted what happened
            finally:
                wait_until(lambda: boards)
                boards[0].stop()
                server.join()
        self.assertEqual(boards[0].faults, {("", "thread", "KeyError"): 1})
        self.assertEqual((log[0].count(FAULT_MARK), "4711" in log[0], "in _keep_looking_at_teams" in log[0]), (1, False, True))

    def test_a_fault_while_opening_leaves_the_project_closed(self):
        """The project is not half open afterwards: nothing holds its files, and the next `inbox start` opens it at once
        and does not wait for somebody who is no longer opening it."""
        bank = dict(self.details("bank"), session="b", open_page=True, project=None)
        with self.fault_log() as log:
            with mock.patch.object(dashboard_module, "Store", side_effect=RecursionError("lời 4711")):
                status, data = self.request("POST", "/api/register", bank)
        self.assertEqual((status, data["error"], data["message"]), (500, "server_fault", server_module.SERVER_FAULT % "RecursionError"))
        self.assertEqual(self.faults(), {("", "POST /api/register", "RecursionError"): 1})
        self.assertEqual((log[0].count(FAULT_MARK), "4711" in log[0]), (1, False))
        self.assertEqual((list(self.board.hubs), self.board.opening, self.board.leaving), ([self.shop], set(), {}))
        self.assertEqual([name for name in os.listdir(self.place("bank")) if name != "server.lock"] if os.path.isdir(self.place("bank")) else [],
                         [])
        started = time.monotonic()
        status, data = self.request("POST", "/api/register", bank)
        self.assertEqual((status, data["recovered_from"], len(self.board.hubs)), (200, None, 2), data)
        self.assertLess(time.monotonic() - started, OPEN_SECONDS / 2)
        self.assertEqual(self.request("POST", "/api/ask", {"project": data["project"], "session": "b", "questions": [QUESTION]})[0], 200)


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


class WayOutTest(unittest.TestCase):
    def test_a_removal_that_could_not_be_started_does_not_keep_the_server_from_tidying_up(self):
        """The thread that removes what was handed over a few seconds later cannot be started (no thread is left): the
        server ends with that error, and leaves no file that names it and no lock behind."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        free = socket.create_server(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        with open(os.path.join(folder.name, "handover.json"), "w", encoding="utf-8") as handle:
            json.dump({"port": port, "token": "handed-over"}, handle)

        class Unstartable(threading.Timer):
            def start(self):
                raise RuntimeError("no thread is left")
        with mock.patch.dict(os.environ, ORC_INBOX_OPEN="0"), mock.patch.object(threading, "Timer", Unstartable), \
                mock.patch.object(threading, "excepthook", threading.excepthook):  # the server sets its own, for its whole process
            with self.assertRaises(RuntimeError) as caught:
                server_module.main(folder.name)
        self.assertEqual(str(caught.exception), "no thread is left")
        self.assertEqual([name for name in os.listdir(folder.name) if name in ("server.json", "handover.json")], [])
        lock = acquire_lock(folder.name, 0)
        self.assertIsNotNone(lock)
        lock.close()
        with self.assertRaises(OSError):  # and the port is free again
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()


if __name__ == "__main__":
    unittest.main()
