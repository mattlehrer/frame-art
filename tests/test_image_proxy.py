"""Museum images come through the image cache (wsrv.nl), with the museum itself as the fallback."""
import http.server
import io
import threading
import urllib.parse

import pytest
from PIL import Image

from app import config, images

DIRECT = images.jpeg(Image.new("RGB", (340, 190)))
PROXIED = images.jpeg(Image.new("RGB", (170, 95)))


@pytest.fixture
def servers(monkeypatch):
    """One local server plays both parts: /proxy/?url=... is the image cache, the rest is the museum."""
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path.startswith("/proxy/"):
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                target = query["url"][0]
                if "refuses" in target:   # what wsrv.nl says when the museum turns it away
                    return self._send(404, "application/json",
                                      b'{"status":"error","code":404,"message":"The requested URL returned error: 403"}')
                if "broken" in target:
                    return self._send(502, "text/plain", b"bad gateway")
                return self._send(200, "image/jpeg", PROXIED)
            self._send(200, "image/jpeg", DIRECT)

        def _send(self, status, kind, body):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(config, "IMAGE_PROXY", f"{base}/proxy/")
    monkeypatch.setattr(images, "_direct_hosts", set())
    yield base, hits
    server.shutdown()


def size(data):
    return Image.open(io.BytesIO(data)).size


def test_images_come_through_the_cache(servers):
    base, hits = servers
    assert size(images.cached(f"{base}/a.jpg?x=1&y=2", "originals")) == (170, 95)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(hits[0]).query, keep_blank_values=True)
    assert query["url"] == [f"{base}/a.jpg?x=1&y=2"] and query["q"] == ["95"]
    assert len(hits) == 1   # the museum was never asked


def test_thumbnails_are_shrunk_by_the_cache(servers):
    base, hits = servers
    images.cached(f"{base}/t.jpg", "thumbs")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(hits[0]).query, keep_blank_values=True)
    assert query["w"] == ["1280"] and query["fit"] == ["inside"] and "we" in query


def test_a_failing_cache_falls_back_to_the_museum(servers):
    base, hits = servers
    assert size(images.cached(f"{base}/broken.jpg", "originals")) == (340, 190)
    assert hits[1] == "/broken.jpg"
    images.cached(f"{base}/other.jpg", "originals")
    assert hits[2].startswith("/proxy/")   # a passing failure doesn't stop using the cache


def test_a_museum_that_refuses_the_cache_is_fetched_directly_from_then_on(servers):
    base, hits = servers
    assert size(images.cached(f"{base}/refuses.jpg", "originals")) == (340, 190)
    images.cached(f"{base}/next.jpg", "originals")
    assert [h.split("?")[0] for h in hits] == ["/proxy/", "/refuses.jpg", "/next.jpg"]


def test_no_cache_when_turned_off(servers, monkeypatch):
    base, hits = servers
    monkeypatch.setattr(config, "IMAGE_PROXY", "")
    images.cached(f"{base}/a.jpg", "originals")
    assert hits == ["/a.jpg"]
