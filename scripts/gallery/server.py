"""Serves the gallery to this computer only (127.0.0.1). Files are looked up by id, never by path."""
import json, mimetypes, os, re, socket, sys, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "Organized"
PORT = 8717
URL = f"http://localhost:{PORT}/"
ITEMS = {m["id"]: m["p"] for m in json.loads((HERE / "media.json").read_text(encoding="utf-8"))}
GONE, STATE, LOCK = HERE.parent / "Removed", HERE / "state.json", threading.Lock()
mimetypes.add_type("image/webp", ".webp")


def state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"removed": {}, "kept": []}


def save(s):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE)


PEOPLE = HERE / "people" / "people.json"


def people():
    try:
        return json.loads(PEOPLE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"people": [], "loose": []}


def edit_people(d):
    """Name, merge, hide or correct a group of faces. Returns the updated list."""
    with LOCK:
        s = people()
        by = {p["id"]: p for p in s["people"]}
        p, op = by.get(d.get("id")), d.get("op")
        if op == "show":
            for x in s["people"]:
                x.pop("hidden", None)
        elif not p:
            return None
        elif op == "name":
            p["name"] = str(d.get("name", "")).strip()[:60]
        elif op == "hide":
            p["hidden"] = True
        elif op == "merge" and d.get("into") in by and d["into"] != p["id"]:
            q = by[d["into"]]
            q["faces"] += p["faces"]
            q["edited"], q["name"] = True, q.get("name") or p.get("name", "")
            s["people"].remove(p)
        elif op == "not" and isinstance(d.get("photo"), str):
            out = [f for f in p["faces"] if f[:14] == d["photo"]]
            p["faces"] = [f for f in p["faces"] if f not in out]
            p["edited"] = True
            s["loose"] += out
            if not p["faces"]:
                s["people"].remove(p)
        else:
            return None
        tmp = PEOPLE.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, PEOPLE)
        return s


SUBJECTS, MOVED = HERE / "subjects.json", HERE / "subjects-moved.json"


def read(path, other):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return other


def subjects():
    """What each photo shows, with the person's own corrections on top."""
    s = read(SUBJECTS, {"kinds": [], "of": {}})
    s["of"].update(read(MOVED, {}))
    return s


def sort_photo(d):
    with LOCK:
        if d.get("id") not in ITEMS or d.get("to") not in [k for k, _ in subjects()["kinds"]]:
            return None
        m = read(MOVED, {})
        m[d["id"]] = d["to"]
        tmp = MOVED.with_suffix(".tmp")
        tmp.write_text(json.dumps(m), encoding="utf-8")
        os.replace(tmp, MOVED)
        return {"ok": True}


def move(ids, back):
    """Moves photos between Organized and Removed. Nothing is ever deleted here."""
    done = []
    with LOCK:
        s = state()
        for i in ids:
            rel = s["removed"].get(i) if back else ITEMS.get(i)
            if not rel or (i in s["removed"]) != back:
                continue
            src, dst = (GONE / rel, ROOT / rel) if back else (ROOT / rel, GONE / rel)
            try:
                if dst.exists():
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.rename(src, dst)
            except OSError:
                continue
            if back:
                del s["removed"][i]
            else:
                s["removed"][i] = rel
            done.append(i)
        save(s)
    return done


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def local(self):
        return self.headers.get("Host", "") in (f"localhost:{PORT}", f"127.0.0.1:{PORT}")

    def empty(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_path(self, path, cache):
        try:
            size = path.stat().st_size
            fh = open(path, "rb")
        except OSError:
            return self.empty(404)
        with fh:
            start, end, code = 0, size - 1, 200
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m[1] or m[2]):
                if m[1]:
                    start, end = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
                else:
                    start = max(0, size - int(m[2]))
                if start > end:
                    return self.empty(416)
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=604800" if cache else "no-cache")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            fh.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    b = fh.read(min(262144, left))
                    if not b:
                        break
                    self.wfile.write(b)
                    left -= len(b)
            except OSError:
                self.close_connection = True

    def do_GET(self):
        if not self.local():
            return self.empty(403)
        p = self.path.split("?")[0]
        if p == "/":
            return self.send_path(HERE / "index.html", False)
        if p == "/media.json":
            return self.send_path(HERE / "media.json", False)
        if p == "/similar.json" and (HERE / "similar.json").exists():
            return self.send_path(HERE / "similar.json", False)
        if p in ("/state.json", "/similar.json"):
            return self.reply(state() if p == "/state.json" else [])
        if p == "/people.json":
            return self.reply(people())
        if p == "/subjects.json":
            return self.reply(subjects())
        if m := re.fullmatch(r"/f/([0-9a-f]{14}\d{2,3})", p):
            return self.send_path(HERE / "people" / "faces" / f"{m[1]}.webp", True)
        m = re.fullmatch(r"/([tm])/([0-9a-f]{14})", p)
        if not m or m[2] not in ITEMS:
            return self.empty(404)
        converted = HERE / "converted" / f"{m[2]}.jpg"
        path = HERE / "thumbs" / f"{m[2]}.webp" if m[1] == "t" else converted if converted.exists() else ROOT / ITEMS[m[2]]
        self.send_path(path, True)

    do_HEAD = do_GET

    def reply(self, data):
        b = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        # The custom header stops other websites from triggering this.
        size = int(self.headers.get("Content-Length") or 0)
        if not self.local() or self.headers.get("X-Gallery") != "1" or size > 2_000_000:
            self.close_connection = True
            return self.empty(403)
        raw = self.rfile.read(size)
        m = re.fullmatch(r"/open/([0-9a-f]{14})", self.path)
        if m and m[1] in ITEMS:
            os.startfile(ROOT / ITEMS[m[1]])
            return self.empty(204)
        if self.path == "/subject":
            try:
                s = sort_photo(json.loads(raw))
            except (ValueError, AttributeError, TypeError):
                s = None
            return self.reply(s) if s else self.empty(400)
        if self.path == "/people":
            try:
                s = edit_people(json.loads(raw))
            except (ValueError, AttributeError):
                s = None
            return self.reply(s) if s else self.empty(400)
        try:
            ids = [i for i in json.loads(raw)["ids"] if isinstance(i, str)]
        except (ValueError, KeyError, TypeError):
            return self.empty(400)
        if self.path in ("/remove", "/restore"):
            return self.reply({"ids": move(ids, self.path == "/restore")})
        if self.path == "/keep":
            with LOCK:
                s = state()
                s["kept"].append(" ".join(ids))
                save(s)
            return self.reply({"ids": ids})
        self.empty(404)


def running():
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


if __name__ == "__main__":
    show = "--no-browser" not in sys.argv
    if running():
        if show:
            webbrowser.open(URL)
        sys.exit()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    if show:
        threading.Timer(0.3, webbrowser.open, [URL]).start()
    srv.serve_forever()
