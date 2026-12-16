"""The Frame's art mode, over the local network."""
import logging
import socket
import threading
import time
import urllib.request

from samsungframetv import helper
from samsungframetv.art import SamsungTVArt

from . import config

# The library logs the pairing token at INFO.
logging.getLogger("samsungframetv").setLevel(logging.WARNING)
MY_PHOTOS = "MY-C0002"
log = logging.getLogger("tv")


class TVTimeout(TimeoutError):
    """The TV took longer than a call is allowed."""


class _Art(SamsungTVArt):
    """The library, with its sockets where a deadline can reach them.

    The library waits for a reply in a loop that only ends when the reply arrives: each read has
    a timeout, but any other message from the TV starts the wait again. Its upload socket has no
    timeout at all. So a call can hang for good; closing its sockets is the only way to end it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.d2d_sockets = []

    def _open_d2d_socket(self, conn_info, secured=None):
        # Same as the library's, with a timeout: a TV that stops reading can't block send() forever.
        if secured is None:
            secured = conn_info.get("secured", False)
        sock = socket.create_connection((conn_info["ip"], int(conn_info["port"])), timeout=self.timeout)
        self.d2d_sockets.append(sock)
        if secured:
            time.sleep(helper.D2D_SECURED_CONNECT_DELAY)
            sock = helper.get_ssl_context().wrap_socket(sock)
        return _SendAll(sock)

    def cut(self):
        """End whatever this connection is blocked on, from another thread."""
        ws = self.connection
        socks = list(self.d2d_sockets) + ([ws.sock] if ws is not None and ws.sock is not None else [])
        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # unlike close(), wakes a thread blocked in recv
            except OSError:
                pass


class _SendAll:
    """The library sends the file with send() and ignores how much went. With a timeout set,
    send() often takes only part of a chunk, which would quietly cut the picture short."""

    def __init__(self, sock):
        self._sock = sock

    def send(self, data):
        self._sock.sendall(data)
        return len(data)

    def __getattr__(self, name):
        return getattr(self._sock, name)


class FrameTV:
    port = 8002

    def __init__(self, host=config.TV_HOST):
        self.host = host
        self._last_error = None

    @property
    def token_file(self):
        return config.DATA_DIR / "tv.token"

    def paired(self) -> bool:
        return self.token_file.exists() and self.token_file.stat().st_size > 0

    def _art(self, timeout=30):
        return _Art(self.host, port=self.port, token_file=str(self.token_file),
                    name=config.TV_NAME, timeout=timeout)

    def _call(self, fn, timeout=30, deadline=None):
        """One request on a new connection (the TV drops idle ones). timeout bounds each read;
        deadline (default twice that) bounds the whole call, however chatty the TV is."""
        deadline = deadline or 2 * timeout
        art = self._art(timeout)
        expired = threading.Event()

        def expire():
            expired.set()
            art.cut()

        timer = threading.Timer(deadline, expire)
        timer.daemon = True
        timer.start()
        name = getattr(fn, "__name__", "call")
        started = time.monotonic()
        try:
            return fn(art)
        except Exception as e:
            if expired.is_set():
                raise TVTimeout(f"the TV did not finish within {deadline:g} s") from e
            raise
        finally:
            timer.cancel()
            try:
                art.close()
            except Exception:
                pass
            took = time.monotonic() - started
            if expired.is_set():
                log.warning("TV %s cut off after %.1f s", name, took)
            elif took > 5:
                log.info("TV %s took %.1f s", name, took)

    def pair(self):
        """Shows the Allow prompt on the TV."""
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._call(lambda a: a.pair(timeout=60), deadline=90)

    def reachable(self) -> bool:
        """Does anything answer at the TV's address? The library reports a silent TV as "off", which
        hides a changed IP address or a dropped network, so ask first and log why it failed."""
        try:
            urllib.request.urlopen(f"http://{self.host}:8001/api/v2/", timeout=5).close()
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            if error != self._last_error:  # once per problem, not every poll
                log.warning("can't reach the TV at %s: %s", self.host, error)
            self._last_error = error
            return False
        if self._last_error:
            log.info("the TV at %s answers again", self.host)
        self._last_error = None
        return True

    def state(self) -> str:
        """'art', 'tv', 'on', 'standby', 'off' or 'unreachable'."""
        if not self.reachable():
            return "unreachable"
        try:
            return self._call(power_state, timeout=8, deadline=15)
        except Exception:
            log.exception("could not read the TV's power state")
            return "unreachable"

    def upload(self, jpg: bytes, image_date: str) -> str:
        def upload(a):
            return a.upload(jpg, file_type="jpg", matte="none", portrait_matte="none", date=image_date)
        cid = self._call(upload, timeout=60, deadline=180)
        if not cid:
            raise RuntimeError("the TV did not accept the image")
        return cid

    def show(self, content_id: str):
        def select_image(a):
            return a.select_image(content_id, show=True)
        self._call(select_image)

    def current(self) -> str:
        return self._call(get_current)["content_id"]

    def my_photos(self) -> dict:
        """content_id -> image_date"""
        items = self._call(my_photos)
        return {i["content_id"]: i.get("image_date") for i in items}

    def delete(self, content_ids: list[str]):
        def delete_list(a):
            return a.delete_list(content_ids)
        self._call(delete_list)


def power_state(a): return a.get_power_state()
def get_current(a): return a.get_current()
def my_photos(a): return a.available(MY_PHOTOS)
