import hashlib
import json
import os
import queue
import threading
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

STATE_FILE = "state.json"
BRAWLERS_API_URL = "https://api.brawlapi.com/v1/brawlers"
BRAWLERS_CACHE_FILE = "brawlers_cache.json"
IMG_CACHE_DIR = "img_cache"
os.makedirs(IMG_CACHE_DIR, exist_ok=True)

state_lock = threading.Lock()
clients = []
current_state = None

if os.path.exists(STATE_FILE):
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            current_state = f.read()
    except OSError:
        current_state = None


def get_brawlers_json():
    if os.path.exists(BRAWLERS_CACHE_FILE):
        with open(BRAWLERS_CACHE_FILE, "rb") as f:
            raw = f.read()
    else:
        req = urllib.request.Request(BRAWLERS_API_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
        tmp = f"{BRAWLERS_CACHE_FILE}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, BRAWLERS_CACHE_FILE)

    data = json.loads(raw.decode("utf-8"))
    for b in data.get("list", []):
        for key in ("imageUrl", "imageUrl2", "imageUrl3"):
            if b.get(key) and b[key].startswith("http"):
                b[key] = "/api/img?url=" + urllib.parse.quote(b[key], safe="")
    return json.dumps(data).encode("utf-8")


def get_cached_image(url):
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not (
        host.endswith(".brawlify.com") or host.endswith(".brawlapi.com")
    ):
        return None
    name = hashlib.sha256(url.encode("utf-8")).hexdigest() + ".png"
    path = os.path.join(IMG_CACHE_DIR, name)
    if not os.path.exists(path):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            content = resp.read()
        tmp = f"{path}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(content)
        os.replace(tmp, path)
    with open(path, "rb") as f:
        return f.read()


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
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/brawlers":
            try:
                body = get_brawlers_json()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self.send_error(502, f"Brawler API error: {e}")
            return

        if path == "/api/img":
            qs = urllib.parse.parse_qs(parsed.query)
            img_url = qs.get("url", [""])[0]
            try:
                img_bytes = get_cached_image(img_url)
                if not img_bytes:
                    self.send_error(400, "Invalid image URL")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", str(len(img_bytes)))
                self.end_headers()
                self.wfile.write(img_bytes)
            except Exception as e:
                self.send_error(502, f"Image proxy error: {e}")
            return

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
    print("Régie   : http://127.0.0.1:8000/control.html")
    print("Overlay : http://127.0.0.1:8000/overlay.html")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass