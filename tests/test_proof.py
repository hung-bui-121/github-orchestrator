"""The three sums by which the question page's server and its hooks know each other: orclib/inboxlib/proof.py."""
import hashlib
import hmac
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "github-orchestrator", "scripts"))

from orclib.inboxlib import proof  # noqa: E402

KEY = "0f" * 32  # no key of any server: the tests make their own
NONCE = "a1" * 16
HELLO = {"key": KEY, "nonce": NONCE, "reply": b'{"app": "x"}'}
REPLY = {"key": KEY, "nonce": NONCE, "method": "POST", "path": "/api/wait", "event": "", "request": b'{"session": "s1"}',
         "status": 200, "reply": b'{"status": "waiting"}'}
EVENT = {"key": KEY, "nonce": NONCE, "event": "Stop", "project": "0a1b2c3d4e5f", "session": "s1", "pid": "4711", "dropped": "",
         "request": b'{"session_id": "s1"}'}
# Another value for every part, the key and the number included.
OTHER = {"key": "1f" * 32, "nonce": "b2" * 16, "reply": b'{"app": "y"}', "method": "GET", "path": "/api/wait?x=1", "event": "Stop2",
         "request": b'{"session": "s2"}', "status": 409, "project": "0a1b2c3d4e5e", "session": "s2", "pid": "4712", "dropped": "1"}


def by_hand(key, text):
    return hmac.new(key.encode("ascii"), text.encode("ascii"), hashlib.sha256).hexdigest()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class SumTest(unittest.TestCase):
    def test_each_is_what_the_contract_says_line_by_line(self):
        self.assertEqual(proof.hello_proof(**HELLO), by_hand(KEY, "orc-hello\n%s\n%s" % (NONCE, sha(HELLO["reply"]))))
        self.assertEqual(proof.reply_proof(**REPLY), by_hand(KEY, "orc-reply\n%s\nPOST /api/wait\n\n%s\n200\n%s"
                                                             % (NONCE, sha(REPLY["request"]), sha(REPLY["reply"]))))
        self.assertEqual(proof.event_sign(**EVENT), by_hand(KEY, "orc-event\n%s\nStop\n0a1b2c3d4e5f\ns1\n4711\n\n%s"
                                                            % (NONCE, sha(EVENT["request"]))))
        for made in (proof.hello_proof(**HELLO), proof.reply_proof(**REPLY), proof.event_sign(**EVENT)):
            self.assertRegex(made, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(proof.reply_proof(**dict(REPLY, status="200")), proof.reply_proof(**REPLY))  # the code in digits

    def test_no_value_made_for_one_passes_for_another(self):
        """With one key and one number, and with bodies that say the same."""
        body = b""
        made = [proof.hello_proof(KEY, NONCE, body),
                proof.reply_proof(KEY, NONCE, "", "", "", body, "", body),
                proof.event_sign(KEY, NONCE, "", "", "", "", "", body)]
        self.assertEqual(len(set(made)), 3)
        # Also when one tries to make the lines of one out of the values of another.
        as_reply = proof.reply_proof(KEY, NONCE, "POST", "/api/hook", "Stop", body, 200, body)
        self.assertNotIn(as_reply, [proof.event_sign(KEY, NONCE, "POST /api/hook", "Stop", sha(body), "200", sha(body), body),
                                    proof.hello_proof(KEY, NONCE, body)])

    def test_a_change_of_any_part_changes_the_sum(self):
        for name, make, parts in (("hello", proof.hello_proof, HELLO), ("reply", proof.reply_proof, REPLY), ("event", proof.event_sign, EVENT)):
            made = make(**parts)
            self.assertEqual(make(**dict(parts)), made)
            for part in parts:
                self.assertNotEqual(make(**dict(parts, **{part: OTHER[part]})), made, (name, part))
        # One byte of a body, at its beginning and at its end.
        for part in ("request", "reply"):
            for changed in (b"[" + REPLY[part][1:], REPLY[part][:-1] + b"]", REPLY[part] + b" ", b""):
                self.assertNotEqual(proof.reply_proof(**dict(REPLY, **{part: changed})), proof.reply_proof(**REPLY), (part, changed))
        self.assertNotEqual(proof.event_sign(**dict(EVENT, request=EVENT["request"][:-1] + b"]")), proof.event_sign(**EVENT))
        self.assertNotEqual(proof.hello_proof(**dict(HELLO, reply=HELLO["reply"][:-1] + b"]")), proof.hello_proof(**HELLO))
        # A value cannot move from one line into the next one.
        self.assertNotEqual(proof.event_sign(**dict(EVENT, session="s", pid="14711")), proof.event_sign(**EVENT))
        self.assertNotEqual(proof.event_sign(**dict(EVENT, project="", session=EVENT["project"], pid=EVENT["session"], dropped=EVENT["pid"])),
                            proof.event_sign(**EVENT))

    def test_any_text_has_a_sum(self):
        """What a stranger puts into a request must not make the server fail."""
        for odd in ("/api/x?\u00e9", "\udcff", "đ", "a\nb"):
            self.assertRegex(proof.reply_proof(**dict(REPLY, path=odd, event=odd)), r"\A[0-9a-f]{64}\Z")
            self.assertRegex(proof.event_sign(**dict(EVENT, event=odd, project=odd, session=odd, pid=odd, dropped=odd)), r"\A[0-9a-f]{64}\Z")


class CompareTest(unittest.TestCase):
    def test_only_the_very_same_sum_is_the_same(self):
        made = proof.hello_proof(**HELLO)
        self.assertTrue(proof.same(made, made))
        self.assertTrue(proof.same(str(made), proof.hello_proof(**HELLO)))
        last = "0" if made[-1] != "0" else "1"
        for given in (made[:-1] + last, last + made[1:], made[:-1], made + "0", made.upper(), " " + made, made + "\n", "", None, 7,
                      made.encode(), "g" * 64, "é" * 64, "\udcff" * 64, proof.hello_proof(**dict(HELLO, nonce=OTHER["nonce"]))):
            self.assertFalse(proof.same(given, made), given)
        # What does not look like a sum is none, also when both sides say it.
        for both in ("", "x", made[:-1], made.upper(), "é" * 64):
            self.assertFalse(proof.same(both, both), both)


class KeyTest(unittest.TestCase):
    def test_a_key_and_a_number_are_new_every_time(self):
        keys, numbers = {proof.new_key() for _ in range(50)}, {proof.new_nonce() for _ in range(50)}
        self.assertEqual((len(keys), len(numbers)), (50, 50))
        for key in keys:
            self.assertRegex(key, r"\A[0-9a-f]{64}\Z")
            self.assertTrue(proof.is_key(key))
        for number in numbers:
            self.assertRegex(number, r"\A[0-9a-f]{32}\Z")
            self.assertTrue(proof.is_nonce(number))

    def test_what_is_no_key_and_no_number(self):
        for text in ("", "a" * 31, "a" * 33, "A" * 32, "g" * 32, "a" * 31 + "\n", " " + "a" * 31, "é" * 32, "١" * 32, None, 32, b"a" * 32,
                     ["a"] * 32):
            self.assertFalse(proof.is_nonce(text), text)
        for text in ("", "a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 32, None, b"a" * 64):
            self.assertFalse(proof.is_key(text), text)

    def test_the_names_of_the_headers(self):
        self.assertEqual((proof.NONCE_HEADER, proof.PROOF_HEADER, proof.SIGN_HEADER), ("X-Orc-Nonce", "X-Orc-Proof", "X-Orc-Sign"))


if __name__ == "__main__":
    unittest.main()
