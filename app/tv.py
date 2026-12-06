"""The Frame's art mode, over the local network."""
import logging
import urllib.request

from samsungframetv.art import SamsungTVArt

from . import config

# The library logs the pairing token at INFO.
logging.getLogger("samsungframetv").setLevel(logging.WARNING)
MY_PHOTOS = "MY-C0002"
log = logging.getLogger("tv")


class FrameTV:
    def __init__(self, host=config.TV_HOST):
        self.host = host
        self._last_error = None

    @property
    def token_file(self):
        return config.DATA_DIR / "tv.token"

    def paired(self) -> bool:
        return self.token_file.exists() and self.token_file.stat().st_size > 0

    def _art(self, timeout=30):
        return SamsungTVArt(self.host, port=8002, token_file=str(self.token_file),
                            name=config.TV_NAME, timeout=timeout)

    def _call(self, fn, timeout=30):
        # The TV drops idle connections, so every request gets a new one.
        art = self._art(timeout)
        try:
            return fn(art)
        finally:
            art.close()

    def pair(self):
        """Shows the Allow prompt on the TV."""
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._call(lambda a: a.pair(timeout=60))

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
            return self._call(lambda a: a.get_power_state(), timeout=8)
        except Exception:
            log.exception("could not read the TV's power state")
            return "unreachable"

    def upload(self, jpg: bytes, image_date: str) -> str:
        cid = self._call(lambda a: a.upload(jpg, file_type="jpg", matte="none",
                                            portrait_matte="none", date=image_date), timeout=90)
        if not cid:
            raise RuntimeError("the TV did not accept the image")
        return cid

    def show(self, content_id: str):
        self._call(lambda a: a.select_image(content_id, show=True))

    def current(self) -> str:
        return self._call(lambda a: a.get_current())["content_id"]

    def my_photos(self) -> dict:
        """content_id -> image_date"""
        items = self._call(lambda a: a.available(MY_PHOTOS))
        return {i["content_id"]: i.get("image_date") for i in items}

    def delete(self, content_ids: list[str]):
        self._call(lambda a: a.delete_list(content_ids))
