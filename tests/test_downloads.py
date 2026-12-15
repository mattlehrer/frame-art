"""Museum servers that hang must not wedge the TV worker."""
import http.server
import io
import threading
import time

import pytest
from PIL import Image

from app import display, images
from tests.test_app import FakeTV, add

JPEG = images.jpeg(Image.new("RGB", (340, 190)))


@pytest.fixture
def museum(monkeypatch):
    """A local server: /stall never answers, /midstall goes quiet partway, /trickle sends a byte a second, /ok answers."""
    monkeypatch.setattr(images, "READ_SECONDS", 0.5)
    monkeypatch.setattr(images, "DOWNLOAD_SECONDS", 1.5)
    release = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/stall"):
                release.wait(10)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            if self.path.startswith("/midstall"):
                self.wfile.write(b"x" * 100)
                self.wfile.flush()
                release.wait(10)
            elif self.path.startswith("/trickle"):
                while not release.is_set():
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.2)
            else:
                self.wfile.write(JPEG)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    release.set()
    server.shutdown()


def timed(fn):
    start = time.monotonic()
    try:
        fn()
    except Exception as e:
        return e, time.monotonic() - start
    return None, time.monotonic() - start


def test_silent_server_times_out(museum):
    error, took = timed(lambda: images.cached(f"{museum}/stall.jpg", "originals"))
    assert isinstance(error, TimeoutError) and "not responding" in str(error) and took < 3


def test_server_that_goes_quiet_partway_times_out(museum):
    error, took = timed(lambda: images.cached(f"{museum}/midstall.jpg", "originals"))
    assert isinstance(error, TimeoutError) and "not responding" in str(error) and took < 3


def test_trickling_server_hits_the_overall_limit(museum):
    error, took = timed(lambda: images.cached(f"{museum}/trickle.jpg", "originals"))
    assert isinstance(error, TimeoutError) and "took over" in str(error) and took < 3


def test_tv_download_does_not_wait_for_thumbnails(museum, monkeypatch):
    monkeypatch.setattr(images, "_slots", threading.Semaphore(0))   # every shared slot is taken
    data = images.cached(f"{museum}/ok.jpg", "originals", for_tv=True)
    assert Image.open(io.BytesIO(data)).size == (340, 190)


def test_newer_request_replaces_a_stuck_one(museum):
    add(id="cma:1", image_url=f"{museum}/trickle.jpg")
    add(id="cma:2", image_url=f"{museum}/ok.jpg")
    screen = display.Display(FakeTV())
    screen.request("cma:1", "mat", "ivory", 0.5)
    worker = threading.Thread(target=screen.step)
    worker.start()
    time.sleep(0.3)
    screen.request("cma:2", "mat", "ivory", 0.5)
    worker.join(3)
    assert not worker.is_alive()
    assert screen.tv.n == 0 and screen.job["work_id"] == "cma:2"   # cma:1 gave way, quietly
    screen.step()
    assert screen.job["state"] == "done" and screen.tv.shown == "MY_1"
