"""Group Chat in the browser, in Arabic or English. Listens on this computer only.

    python3 web.py [--no-browser]
"""
import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import chat
from office import Stop

MAX_UPLOAD = 25_000_000
MAX_FILES = 10
MAX_JSON = 200_000


class Room:
    """One conversation. Slow work runs in a single background thread."""

    def __init__(self):
        self.lock = threading.RLock()
        self.folder = None
        self.reset()

    def reset(self):
        chat.cancel()
        self.close()
        self.folder = tempfile.TemporaryDirectory(prefix="group-chat-")
        root = Path(self.folder.name)
        (root / "files").mkdir()
        (root / "pictures").mkdir()
        self.generation = getattr(self, "generation", 0) + 1
        self.paths, self.documents, self.images, self.notes = [], [], [], []
        self.history, self.changes, self.outputs, self.money = [], [], [], []
        self.busy, self.error, self.status, self.result = False, "", "", ""
        self.next_id = getattr(self, "next_id", 0)
        self.ready = self.approved = False
        self.protect, self.output = [], None

    def close(self):
        if self.folder:
            self.folder.cleanup()
            self.folder = None

    def state(self):
        with self.lock:
            return {
                "busy": self.busy, "error": self.error, "status": self.status, "result": self.result,
                "ready": self.ready, "approved": self.approved, "money": self.money, "notes": self.notes,
                "files": [path.name for path in self.paths],
                "documents": [{"name": n, "chars": len(t)} for n, t in self.documents],
                "images": [path.name for path in self.images],
                "history": [{"who": who, "text": text} for who, text in self.history],
                "changes": self.changes, "outputs": [path.name for path in self.outputs],
            }

    def upload(self, name, data):
        name = Path(name.replace("\\", "/")).name
        with self.lock:
            self._idle()
            if self.ready:
                raise Stop("Start a new conversation to change the files.")
            if not name or name.startswith(".") or not name.isprintable() or len(name) > 150:
                raise Stop("That file name is not supported.")
            if len(self.paths) >= MAX_FILES:
                raise Stop(f"Attach at most {MAX_FILES} files.")
            path = Path(self.folder.name) / "files" / name
            if name.casefold() in (p.name.casefold() for p in self.paths):
                raise Stop("A file with that name is already attached.")
            path.write_bytes(data)
            self.paths.append(path)

    def prepare(self, task, protect, pictures, allow_paid):
        """Read the files and check billing. Nothing of the user's is sent."""
        with self.lock:
            self._idle()
            if not task.strip():
                raise Stop("Write the task first.")
            chat.ALLOW_PAID, chat.UNVERIFIED_OK = bool(allow_paid), False
            self.ready = self.approved = False
            self.protect = [w.strip() for w in protect.split(",") if w.strip()]
            folder = Path(self.folder.name) / "pictures"
            shutil.rmtree(folder)
            folder.mkdir()
            self.documents, self.images, self.notes = chat.load(self.paths, folder if pictures else None)
            self.history = [("Human", task.strip())]
            generation = self.generation

        def work():
            chat.check_sign_in()
            money = chat.money_check()
            with self.lock:
                if generation != self.generation:
                    return
                self.money = [{"state": s, "detail": d} for s, d in money]
                if any(s == "paid" for s, _ in money) and not chat.ALLOW_PAID:
                    raise Stop(" ".join(d for s, d in money if s == "paid"))
                # The page shows the warning next to the send button, so pressing it accepts.
                chat.UNVERIFIED_OK = any(s == "unknown" for s, _ in money)
                self.ready = True

        self._start("checking", work)

    def edit(self):
        """The user changed something after the check: what was reviewed no longer counts."""
        with self.lock:
            self._idle()
            if not self.approved:
                self.ready = False

    def round(self, message):
        """The click that calls this is the approval to send."""
        with self.lock:
            self._idle()
            if not self.ready:
                raise Stop("Check the files and billing first.")
            if message.strip():
                self.history.append(("Human", message.strip()))
            self.approved = True
            history = list(self.history)
            generation = self.generation
            documents, images = self.documents, self.images

        def say(text):
            with self.lock:
                if generation == self.generation:
                    self.status = text.strip().lstrip("… ") if text.startswith("\n…") else self.status
                    self.history = list(history)

        def work():
            try:
                chat.turn(history, documents, images, {}, say)
            finally:
                with self.lock:
                    if generation == self.generation:
                        self.history = list(history)
                        self._save()

        self._start("sending", work)

    def propose(self):
        with self.lock:
            self._idle()
            if not self.approved:
                raise Stop("Have at least one round first.")
            self.changes, self.outputs, self.result = [], [], ""
            generation = self.generation
            history, documents, images = list(self.history), self.documents, self.images

        def work():
            found = chat.propose(history, documents, images, {}, self._say)
            with self.lock:
                if generation != self.generation:
                    return
                # Ids never repeat, so a selection made on an older list (another tab) matches nothing.
                self.changes = [dict(change, id=self.next_id + i) for i, change in enumerate(found)]
                self.next_id += len(found)
                self.result = "proposed" if found else "none"

        self._start("proposing", work)

    def apply(self, ids):
        with self.lock:
            self._idle()
            chosen = [c for c in self.changes if c["id"] in ids]
            if not chosen:
                raise Stop("Choose at least one change.")
            written, applied, refused = chat.improve(self.paths, chosen, self._output(), self.protect)
            self.outputs = written
            verdict = {c["id"]: "applied" for c in applied}
            verdict.update({c["id"]: c["refused"] for c in refused})
            self.changes = [dict(c, verdict=verdict.get(c["id"], "")) for c in self.changes]
            self.result = "applied"

    def file(self, name):
        with self.lock:
            path = next((p for p in self.outputs if p.name == name), None)
            if not path:
                raise Stop("No such file.")
            return path.read_bytes()

    def stop(self):
        chat.cancel()

    def _say(self, text):
        with self.lock:
            self.status = text.strip().lstrip("… ")

    def _idle(self):
        if self.busy:
            raise Stop("Wait for the current step, or press Stop.")
        self.error = ""

    def _output(self):
        if not self.output:
            self.output = chat.new_folder()
        return self.output

    def _save(self):
        chat.save(self._output() / "conversation.md", self.history)

    def _start(self, status, work):
        with self.lock:
            self.busy, self.status, self.error = True, status, ""
            generation = self.generation
            since = chat.epoch()

        def run():
            chat.begin(since)
            error = ""
            try:
                work()
            except Stop as reason:
                error = str(reason)
            except Exception as reason:  # the page must always learn that the step ended
                error = f"Unexpected problem ({type(reason).__name__})."
            with self.lock:
                if generation == self.generation:
                    self.busy, self.status, self.error = False, "", error

        threading.Thread(target=run, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server_version = "GroupChat"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _reply(self, status, body, kind="application/json", extra=()):
        self.send_response(status)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                            ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"), *extra):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=HTTPStatus.OK):
        self._reply(status, json.dumps(value).encode("utf-8"), "application/json; charset=utf-8")

    def _allowed(self, token):
        """Only this computer's own page: right host name, same origin and the secret token."""
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        return (self.headers.get("Host") == host and origin in (None, f"http://{host}")
                and hmac.compare_digest((token or "").encode(), self.server.token.encode()))

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        token = self.headers.get("X-Token") or query.get("t")
        if not self._allowed(token):
            return self._json({"error": "Not allowed."}, HTTPStatus.FORBIDDEN)
        room = self.server.room
        if url.path == "/":
            nonce = secrets.token_urlsafe(16)
            page = (HERE / "web.html").read_text(encoding="utf-8").replace("{{NONCE}}", nonce)
            policy = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                      "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            return self._reply(200, page.encode("utf-8"), "text/html; charset=utf-8",
                               (("Content-Security-Policy", policy),))
        if url.path == "/api/state":
            return self._json(room.state())
        if url.path == "/api/file":
            try:
                body = room.file(query.get("name", ""))
            except (Stop, OSError):
                return self._json({"error": "No such file."}, HTTPStatus.NOT_FOUND)
            disposition = "attachment; filename*=UTF-8''" + quote(query["name"])
            return self._reply(200, body, "application/octet-stream", (("Content-Disposition", disposition),))
        return self._json({"error": "Not found."}, HTTPStatus.NOT_FOUND)

    def do_POST(self):
        url = urlsplit(self.path)
        if not self._allowed(self.headers.get("X-Token")):
            return self._json({"error": "Not allowed."}, HTTPStatus.FORBIDDEN)
        room = self.server.room
        try:
            length = int(self.headers.get("Content-Length") or 0)
            limit = MAX_UPLOAD if url.path == "/api/upload" else MAX_JSON
            if not 0 <= length <= limit:
                return self._json({"error": "That is too large."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            raw = self.rfile.read(length)
            if url.path == "/api/upload":
                room.upload(parse_qs(url.query).get("name", [""])[0], raw)
            else:
                data = json.loads(raw or b"{}")
                if url.path == "/api/prepare":
                    room.prepare(str(data.get("task", "")), str(data.get("protect", "")),
                                 data.get("pictures") is True, data.get("allow_paid") is True)
                elif url.path == "/api/edit":
                    room.edit()
                elif url.path == "/api/round":
                    room.round(str(data.get("message", "")))
                elif url.path == "/api/propose":
                    room.propose()
                elif url.path == "/api/apply":
                    room.apply([i for i in data.get("ids", []) if isinstance(i, int)])
                elif url.path == "/api/stop":
                    room.stop()
                elif url.path == "/api/reset":
                    with room.lock:
                        room.reset()
                        room.output = None
                else:
                    return self._json({"error": "Not found."}, HTTPStatus.NOT_FOUND)
        except Stop as reason:
            return self._json({"error": str(reason)}, HTTPStatus.BAD_REQUEST)
        except (ValueError, AttributeError, TypeError):
            return self._json({"error": "Bad request."}, HTTPStatus.BAD_REQUEST)
        except Exception as reason:
            return self._json({"error": f"Unexpected problem ({type(reason).__name__})."},
                              HTTPStatus.INTERNAL_SERVER_ERROR)
        return self._json(room.state())


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.token = secrets.token_urlsafe(24)
    server.room = Room()
    server.url = f"http://127.0.0.1:{server.server_port}/?t={server.token}"
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Group Chat in your browser.")
    parser.add_argument("--no-browser", action="store_true", help="print the address instead of opening it")
    args = parser.parse_args(argv)
    server = serve()
    print("Group Chat is running on this computer. Close this window or press Ctrl+C to stop it.", flush=True)
    if args.no_browser or not webbrowser.open(server.url):
        print("Open this address:", server.url, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.room.stop()
        server.room.close()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
