"""Drives a headless Chrome or Edge through its debugging port, with nothing but the standard library."""
import base64
import http.client
import itertools
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time

PATIENCE_SECONDS = 15
POLL_SECONDS = 0.03
NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "msedge", "chrome")
PLACES = (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
          r"%LocalAppData%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
          r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
          "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
KEYS = {"Enter": (13, "\r"), "Tab": (9, ""), "ArrowRight": (39, ""), "ArrowLeft": (37, ""), "ArrowDown": (40, ""), " ": (32, " ")}


def find_browser():
    """$BROWSER_PATH, or the first Chrome or Edge that is installed; None without one."""
    places = [os.environ.get("BROWSER_PATH", "")] + [os.path.expandvars(place) for place in PLACES]
    return next((place for place in places if os.path.isfile(place)), None) or next(filter(None, map(shutil.which, NAMES)), None)


class Socket:
    """The little of a WebSocket client that talking to a local browser takes."""

    def __init__(self, port, path):
        self.connection = socket.create_connection(("127.0.0.1", port), timeout=PATIENCE_SECONDS)
        key = base64.b64encode(os.urandom(16)).decode()
        self.connection.sendall(("GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                 "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, port, key)).encode())
        self.incoming = self.connection.makefile("rb")
        if b" 101 " not in self.incoming.readline():
            raise AssertionError("the browser refused the connection")
        while self.incoming.readline().strip():
            pass

    def send(self, text):
        data, mask = text.encode("utf-8"), os.urandom(4)
        size = struct.pack("!B", 128 | len(data)) if len(data) < 126 else struct.pack("!BH", 254, len(data)) \
            if len(data) < 65536 else struct.pack("!BQ", 255, len(data))
        repeated = (mask * (len(data) // 4 + 1))[:len(data)]
        masked = (int.from_bytes(data, "big") ^ int.from_bytes(repeated, "big")).to_bytes(len(data), "big")
        self.connection.sendall(b"\x81" + size + mask + masked)

    def receive(self):
        parts = []
        while True:
            head, size = self.incoming.read(2)
            size &= 127
            if size > 125:
                size = int.from_bytes(self.incoming.read(2 if size == 126 else 8), "big")
            data = self.incoming.read(size)
            if head & 15 in (0, 1):  # not a ping or a goodbye
                parts.append(data)
                if head & 128:
                    return b"".join(parts).decode("utf-8")

    def close(self):
        self.incoming.close()
        self.connection.close()


class Page:
    def __init__(self, port, target):
        self.port, self.target = port, target
        self.socket = Socket(port, "/devtools/page/" + target)
        self.numbers = itertools.count(1)
        self.problems = []  # what the browser wrote to its console, including refusals of the policy
        self.requests = []  # addresses, in the order they were asked for
        for domain in ("Page", "Runtime", "Log", "Network"):
            self.call(domain + ".enable")

    def call(self, method, **params):
        number = next(self.numbers)
        self.socket.send(json.dumps({"id": number, "method": method, "params": params}))
        while True:
            message = json.loads(self.socket.receive())
            if message.get("id") == number:
                if "error" in message:
                    raise AssertionError("%s: %s" % (method, message["error"]))
                return message["result"]
            self._note(message.get("method"), message.get("params"))

    def _note(self, method, params):
        if method == "Network.requestWillBeSent":
            self.requests.append(params["request"]["url"])
        elif method == "Runtime.exceptionThrown":
            details = params["exceptionDetails"]
            self.problems.append(details.get("exception", {}).get("description") or details["text"])
        elif method == "Log.entryAdded" and params["entry"]["source"] != "network":  # a server that is away is part of the test
            self.problems.append(params["entry"]["text"])

    def size(self, width, height, dark=False, reduced=True):
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        self.call("Emulation.setEmulatedMedia", features=[
            {"name": "prefers-color-scheme", "value": "dark" if dark else "light"},
            {"name": "prefers-reduced-motion", "value": "reduce" if reduced else "no-preference"}])

    def open(self, url):
        self.call("Page.navigate", url=url)

    def run(self, code):
        """The value of a JavaScript expression; promises are waited for."""
        result = self.call("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise AssertionError("%s\n%s" % (code, result["exceptionDetails"].get("exception", {}).get("description")))
        return result["result"].get("value")

    def wait(self, code, seconds=PATIENCE_SECONDS):
        """The first value of the expression that counts as true."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                value = self.run(code)
            except AssertionError as error:  # the page is just being loaded
                value, problem = None, error
            else:
                problem = "it stayed %r" % (value,)
            if value or value == {}:  # an element comes as {}
                return value
            if time.monotonic() > deadline:
                raise AssertionError("never true: %s (%s)\npage: %s" % (code, problem, self.run("document.body.innerText")))
            time.sleep(POLL_SECONDS)

    def type(self, text):
        self.call("Input.insertText", text=text)

    def key(self, key, ctrl=False, meta=False, shift=False, times=1):
        """`times`: more than once is a key that is held down."""
        code, text = KEYS.get(key) or (ord(key.upper()), key)
        event = {"key": key, "windowsVirtualKeyCode": code, "modifiers": 2 * ctrl + 4 * meta + 8 * shift}
        for turn in range(times):
            self.call("Input.dispatchKeyEvent", type="keyDown", text="" if ctrl or meta else text, autoRepeat=turn > 0, **event)
        self.call("Input.dispatchKeyEvent", type="keyUp", **event)

    def click_at(self, x, y, held=0, count=1):
        """A press of the mouse at this place, whatever is there by now; `held`: seconds until it is let go; `count`: 2 for the second one of a double
        click."""
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            time.sleep(held if kind == "mouseReleased" else 0)
            self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="none" if kind == "mouseMoved" else "left", clickCount=count)

    def choose_files(self, selector, paths):
        found = self.call("Runtime.evaluate", expression="document.querySelector(%s)" % json.dumps(selector))["result"]
        self.call("DOM.setFileInputFiles", files=paths, objectId=found["objectId"])

    def picture(self, path):
        with open(path, "wb") as handle:
            handle.write(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))

    def close(self):
        self.socket.close()


class Browser:
    """One process with a profile of its own, no window and no trace after `close`."""

    def __init__(self, path):
        self.profile = tempfile.mkdtemp(prefix="orc-browser-")
        self.process = subprocess.Popen(
            [path, "--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + self.profile, "--no-first-run",
             "--no-default-browser-check", "--disable-extensions", "--disable-background-networking", "--hide-scrollbars",
             "--mute-audio", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.port = self._wait_for_port()
        self.pages = []

    def _wait_for_port(self):
        deadline = time.monotonic() + PATIENCE_SECONDS
        while time.monotonic() < deadline:
            try:
                with open(os.path.join(self.profile, "DevToolsActivePort"), encoding="ascii") as handle:
                    port, path = handle.read().split("\n")[:2]
                    self.address = path
                    return int(port)
            except (OSError, ValueError):
                time.sleep(POLL_SECONDS)
        self.process.kill()
        raise AssertionError("the browser did not start")

    def _get(self, path, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=PATIENCE_SECONDS)
        try:
            connection.request(method, path)
            return connection.getresponse().read()
        finally:
            connection.close()

    def page(self, url="about:blank"):
        """A new tab, with session storage of its own."""
        page = Page(self.port, json.loads(self._get("/json/new?about:blank", "PUT"))["id"])
        page.size(1280, 800)
        self.pages.append(page)
        if url != "about:blank":
            page.open(url)
        return page

    def close_pages(self):
        for page in self.pages:
            page.close()
            self._get("/json/close/" + page.target)
        self.pages = []

    def close(self):
        goodbye = Socket(self.port, self.address)
        goodbye.send(json.dumps({"id": 1, "method": "Browser.close"}))
        self.process.wait(PATIENCE_SECONDS)
        goodbye.close()
        for _ in range(50):  # its helpers end a moment later
            shutil.rmtree(self.profile, ignore_errors=True)
            if not os.path.exists(self.profile):
                return
            time.sleep(0.1)
