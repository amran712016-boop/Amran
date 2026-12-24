"""The test computer: a small site that knows its visitors by cookie and writes down every request."""
import http.server, itertools, threading, time

HITS = []
_ids = itertools.count(1)


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        jar = dict(x.strip().split("=", 1) for x in (self.headers.get("Cookie") or "").split(";") if "=" in x)
        who = jar.get("who") or "guest%d" % next(_ids)
        times = int(jar.get("times", "0")) + 1
        if self.path != "/favicon.ico":
            HITS.append((time.time(), self.path, who, times, self.headers.get("User-Agent", ""), self.client_address[0]))
        if self.path.startswith("/big"):
            body, kind = b"x" * 3_000_000, "text/plain"
        elif self.path == "/favicon.ico":
            body, kind = b"", "image/x-icon"
        else:
            body = ("<!doctype html><meta name=viewport content='width=device-width'><title>Test site</title>"
                    "<body style='font:22px sans-serif;padding:30px'><h1>Hello %s</h1><p>Visit number %d</p><p>Path %s</p>" % (who, times, self.path)).encode()
            kind = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if self.path != "/favicon.ico":
            self.send_header("Set-Cookie", "who=%s; Max-Age=999999; Path=/" % who)
            self.send_header("Set-Cookie", "times=%d; Max-Age=999999; Path=/" % times)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *a):
        pass


def start(port=8099):
    s = http.server.ThreadingHTTPServer(("0.0.0.0", port), Site)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def hits(path, since=0.0):
    return [h for h in HITS if h[1].startswith(path) and h[0] >= since]
