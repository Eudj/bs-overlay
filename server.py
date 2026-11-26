import json
import os
import queue
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

STATE_FILE = "state.json"
state_lock = threading.Lock()
clients = []
current_state = None

if os.path.exists(STATE_FILE):
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            current_state = f.read()
    except OSError:
        current_state = None


class OverlayHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]

        if path == "/api/state":
            with state_lock:
                body = (current_state or "{}").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            q = queue.Queue()
            with state_lock:
                clients.append(q)
                initial = current_state

            try:
                if initial:
                    self.wfile.write(f"data: {initial}\n\n".encode("utf-8"))
                    self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with state_lock:
                    if q in clients:
                        clients.remove(q)
            return

        super().do_GET()

    def do_POST(self):
        global current_state
        path = self.path.split("?", 1)[0]

        if path == "/api/state":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                self.send_response(400)
                self.end_headers()
                return

            compact = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
            with state_lock:
                current_state = compact
                try:
                    with open(STATE_FILE, "w", encoding="utf-8") as f:
                        f.write(compact)
                except OSError:
                    pass
                for q in list(clients):
                    q.put(compact)

            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.end_headers()


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    server = ReusableThreadingHTTPServer(("0.0.0.0", 8000), OverlayHandler)
    print("Régie   : http://127.0.0.1:8000/bs_control.html")
    print("Overlay : http://127.0.0.1:8000/bs_overlay.html")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass