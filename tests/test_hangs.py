"""Nothing the TV or a museum does may leave the TV worker stuck.

A fake Frame speaks the art channel's websocket protocol on localhost. It can answer properly,
say nothing, or keep chatting about other things without ever answering (which the library
waits on forever). Its upload socket can accept a connection and then never read."""
import json
import socket
import threading
import time

import pytest
from websockets.sync.server import serve

from app import display, images, tv
from tests.test_app import FakeTV, add, configure, favorite

PHOTOS = [{"content_id": "MY_F0001", "category_id": tv.MY_PHOTOS, "image_date": "2020:01:01 00:00:00"}]


class FakeFrame:
    """mode: "answers", "silent" (never replies) or "chatty" (sends other events, never replies).
    upload: "reads" (takes the file) or "stalls" (accepts the connection, never reads)."""

    def __init__(self, mode="answers", upload="reads"):
        self.mode, self.upload = mode, upload
        self.done = threading.Event()
        self.received = 0
        self.server = serve(self.handle, "127.0.0.1", 0)
        self.port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.d2d = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self.accept_uploads, daemon=True).start()

    def close(self):
        self.done.set()
        self.server.shutdown()
        self.d2d.close()

    def frame(self, timeout=0.3, deadline=1.0, **kw):
        f = tv.FrameTV("127.0.0.1", **kw)
        f.port = self.port  # not 8002, so plain ws:// and no token
        f.limits = (timeout, deadline)
        return f

    @staticmethod
    def reply(ws, **data):
        ws.send(json.dumps({"event": "d2d_service_message", "data": json.dumps(data)}))

    def handle(self, ws):
        ws.send(json.dumps({"event": "ms.channel.connect", "data": {}}))
        ws.send(json.dumps({"event": "ms.channel.ready", "data": {}}))
        try:
            for message in ws:
                req = json.loads(json.loads(message)["params"]["data"])
                rid = req["request_id"]
                if self.mode == "silent":
                    continue
                if self.mode == "chatty":
                    # Every read returns quickly, so the library's per-read timeout never fires.
                    end = time.monotonic() + 5  # long past the deadline; without it the test would hang
                    while not self.done.is_set() and time.monotonic() < end:
                        self.reply(ws, id="someone-else", event="motion_detected")
                        time.sleep(0.05)
                    return
                if req["request"] == "api_version":
                    self.reply(ws, id=rid, event="api_version", version="4.3.4.0")
                elif req["request"] == "get_content_list":
                    self.reply(ws, id=rid, event="get_content_list", content_list=json.dumps(PHOTOS))
                elif req["request"] == "send_image":
                    self.uploaded = threading.Event()
                    conn = {"ip": "127.0.0.1", "port": self.d2d.getsockname()[1], "key": "k", "secured": False}
                    self.reply(ws, id=rid, request_id=rid, event="ready_to_use", conn_info=json.dumps(conn))
                    if self.uploaded.wait(5):
                        self.reply(ws, event="image_added", content_id="MY_F0099")
        except Exception:
            pass

    def accept_uploads(self):
        while not self.done.is_set():
            try:
                conn, _ = self.d2d.accept()
            except OSError:
                return
            if self.upload == "stalls":
                self.done.wait(10)  # holds the connection open and reads nothing
                conn.close()
                continue
            header_len = int.from_bytes(conn.recv(4), "big")
            header = b""
            while len(header) < header_len:
                header += conn.recv(header_len - len(header))
            size = json.loads(header)["fileLength"]
            while self.received < size and (chunk := conn.recv(65536)):
                self.received += len(chunk)
            conn.close()
            self.uploaded.set()


@pytest.fixture
def fake_frame():
    made = []

    def make(**kw):
        made.append(FakeFrame(**kw))
        return made[-1]

    yield make
    for f in made:
        f.close()


@pytest.fixture(autouse=True)
def short_limits(monkeypatch):
    """The real limits are tens of seconds; FakeFrame.frame() sets small ones for each call."""
    real = tv.FrameTV._call

    def call(self, fn, timeout=30, deadline=None):
        limits = getattr(self, "limits", None)
        return real(self, fn, *limits) if limits else real(self, fn, timeout, deadline)

    monkeypatch.setattr(tv.FrameTV, "_call", call)


def timed(fn):
    start = time.monotonic()
    try:
        return fn(), time.monotonic() - start
    except Exception as e:
        return e, time.monotonic() - start


def test_a_tv_that_answers_still_works(fake_frame):
    fake = fake_frame()
    f = fake.frame()
    assert f.my_photos() == {"MY_F0001": "2020:01:01 00:00:00"}
    assert f.upload(b"x" * 3_000_000, "A caption") == "MY_F0099"
    assert fake.received == 3_000_000  # every byte, though the socket now has a timeout


def test_a_silent_tv_times_out(fake_frame):
    result, took = timed(fake_frame(mode="silent").frame().my_photos)
    assert isinstance(result, Exception) and took < 2


def test_a_chatty_tv_that_never_answers_is_cut_off(fake_frame, caplog):
    """Without the deadline this call never returns: each message resets the library's wait."""
    with caplog.at_level("WARNING", logger="tv"):
        result, took = timed(fake_frame(mode="chatty").frame().my_photos)
    assert isinstance(result, tv.TVTimeout) and 0.9 < took < 2.5
    assert any("cut off" in r.getMessage() for r in caplog.records)


def test_an_upload_the_tv_stops_reading_is_cut_off(fake_frame):
    """The library's upload socket had no timeout: a full send buffer blocked it for good."""
    frame = fake_frame(upload="stalls").frame(timeout=5, deadline=1.0)  # the deadline, not the read timeout
    result, took = timed(lambda: frame.upload(b"x" * 50_000_000, "A caption"))
    assert isinstance(result, tv.TVTimeout) and took < 3


def test_upload_socket_has_its_own_timeout(fake_frame):
    frame = fake_frame(upload="stalls").frame(timeout=0.5, deadline=30)
    result, took = timed(lambda: frame.upload(b"x" * 50_000_000, "A caption"))
    assert isinstance(result, (TimeoutError, OSError)) and took < 3


class HangingTV(FakeTV):
    """Uploads hang until released, as a TV call could before it had a deadline."""

    def __init__(self):
        super().__init__()
        self.release, self.hang = threading.Event(), True

    def upload(self, jpg, image_date):
        if self.hang:
            self.release.wait(20)
        return super().upload(jpg, image_date)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(images, "cached", lambda url, bucket, **kw: images.jpeg(images.Image.new("RGB", (340, 190))))
    monkeypatch.setattr(display, "STUCK_SECONDS", 0.5)
    monkeypatch.setattr(display, "WATCH_SECONDS", 0.1)


def wait_for(cond, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_watchdog_replaces_a_stuck_worker(quick, caplog):
    add(id="cma:1")
    add(id="cma:2")
    screen = display.Display(HangingTV())
    try:
        with caplog.at_level("INFO"):
            screen.start()
            first = screen.worker
            screen.request("cma:1", "mat", "ivory", 0.5)
            assert wait_for(lambda: screen.job["state"] == "error")
        assert screen.job["work_id"] == "cma:1" and screen.job["stage"] == "uploading"
        assert "stuck uploading" in screen.job["message"]
        assert screen.worker is not first and screen.worker.is_alive() and screen.restarts == 1
        stuck = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert stuck and "release.wait" in stuck[0]  # the log shows where it was stuck
        assert "cma:1" not in screen.failed  # the TV hung, not the image: rotation may try it again

        screen.tv.hang = False  # the new worker gets on with the next push
        screen.request("cma:2", "mat", "ivory", 0.5)
        assert wait_for(lambda: screen.job["state"] == "done")
        assert screen.tv.shown == "MY_1" and screen.job["work_id"] == "cma:2"

        screen.tv.release.set()  # the old worker wakes up long after it was given up on
        first.join(5)
        assert not first.is_alive()
        assert screen.tv.shown == "MY_1"  # and did not put its picture over the newer one
    finally:
        screen.tv.release.set()
        screen.stop()


def test_watchdog_leaves_a_slow_but_moving_worker_alone(quick):
    screen = display.Display(FakeTV())
    screen.worker = threading.current_thread()
    with screen._stage("downloading", {"work_id": "cma:1"}):
        assert not screen.check_stuck()
        assert screen.check_stuck(now=time.monotonic() + 0.4) is False
    assert screen._busy is None and not screen.check_stuck(now=time.monotonic() + 99)


def test_rotation_steps_past_a_work_whose_image_fails(monkeypatch, caplog):
    favorite("a", "b")
    configure(every=1)

    def cached(url, bucket, **kw):
        if "cma:a" in url:
            raise TimeoutError("x is not responding")
        return images.jpeg(images.Image.new("RGB", (340, 190)))

    monkeypatch.setattr(images, "cached", cached)
    screen = display.Display(FakeTV())
    with caplog.at_level("INFO", logger="display"):
        screen.rotate()
        assert screen.pending["work_id"] == "cma:a"
        screen.step()
        assert screen.job["state"] == "error" and screen.job["stage"] == "downloading"
        assert "cma:a" in screen.failed
        screen.rotate()  # still due, since nothing was shown
        assert screen.pending["work_id"] == "cma:b"
        screen.step()
    assert screen.job["state"] == "done" and screen.tv.shown == "MY_1"
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "rotation skips cma:a" in log
    for stage in ("downloading failed", "rendering took", "uploading took", "showing took"):
        assert stage in log


def test_a_tv_failure_does_not_mark_the_work(monkeypatch):
    favorite("a")
    screen = display.Display(FakeTV())
    monkeypatch.setattr(images, "cached", lambda url, bucket, **kw: images.jpeg(images.Image.new("RGB", (340, 190))))

    def upload(jpg, image_date):
        raise tv.TVTimeout("the TV did not finish within 180 s")

    screen.tv.upload = upload
    screen.request("cma:a", "mat", "ivory", 0.5)
    screen.step()
    assert screen.job["state"] == "error" and "180 s" in screen.job["message"] and not screen.failed


def test_health_and_debug_say_what_is_running(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app, screen

    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["ok"] and len(health["code"]) == 12 and "up_seconds" in health
        debug = client.get("/api/debug").json()
        assert debug["code"] == health["code"] and debug["job"]["state"] == screen.job["state"]
        assert debug["worker"]["restarts"] == 0
        threads = client.get("/api/debug/threads").text
        assert "MainThread" in threads


def test_stage_is_logged_with_its_duration(caplog):
    screen = display.Display(FakeTV())
    req = {"work_id": "cma:1"}
    screen.pending = req
    with caplog.at_level("INFO", logger="display"):
        with screen._stage("downloading", req, "Fetching the image…"):
            assert screen.job["stage"] == "downloading" and screen.job["message"] == "Fetching the image…"
        with screen._stage("checking", req, quiet=True):
            pass
    messages = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("cma:1: downloading took") for m in messages)
    assert not any("checking" in m for m in messages)
