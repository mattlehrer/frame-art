"""The Frame's art mode, over the local network."""
import logging

from samsungframetv.art import SamsungTVArt

from . import config

# The library logs the pairing token at INFO.
logging.getLogger("samsungframetv").setLevel(logging.WARNING)
MY_PHOTOS = "MY-C0002"


class FrameTV:
    def __init__(self, host=config.TV_HOST):
        self.host = host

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

    def state(self) -> str:
        """'art', 'tv', 'on', 'standby', 'off' or 'unreachable'."""
        try:
            return self._call(lambda a: a.get_power_state(), timeout=8)
        except Exception:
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
