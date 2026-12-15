"""Downloading, caching and rendering artwork."""
import hashlib
import io
import logging
import os
import re
import threading
import time
import urllib.parse

import pillow_heif
import requests
import urllib3
from PIL import Image, ImageCms, ImageDraw, ImageOps

from . import config, fit, net

pillow_heif.register_heif_opener()  # iPhone photos

MATS = {
    "ivory": (236, 231, 220),
    "white": (246, 246, 244),
    "stone": (176, 170, 160),
    "sage": (128, 139, 120),
    "navy": (34, 45, 66),
    "charcoal": (48, 47, 46),
    "black": (14, 14, 14),
}
MAX_BYTES = 80 * 1024 * 1024
_slots = threading.Semaphore(4)  # be gentle with the museums
# The TV worker gets its own slot, so a page full of hanging thumbnails can't hold up a picture.
_tv_slot = threading.Semaphore(1)
# A museum server can accept the connection and then never finish, so cap the whole download,
# not only each read.
DOWNLOAD_SECONDS = 60
READ_SECONDS = 20
_session = net.session()
log = logging.getLogger(__name__)

# What to ask the image cache for. Thumbnails stay big enough for the 1280px preview;
# originals keep their size and are only re-encoded, at high quality, as JPEG.
PROXY_PARAMS = {
    "thumbs": "w=1280&h=1280&fit=inside&we&output=jpg&q=88",
    "originals": "output=jpg&q=95",
}
# Hosts the image cache can't fetch from (the Art Institute wants its own header), learned as
# we go, so they are not tried through it again.
_direct_hosts: set[str] = set()


class Cancelled(Exception):
    """The caller no longer wants this image."""


def uploaded(url: str) -> bytes:
    """Uploads live outside the cache, so trimming it never loses them."""
    m = re.fullmatch(r"upload:([0-9a-f]{16}(?:\.thumb)?)", url)
    if not m:
        raise ValueError("not an uploaded image")
    return (config.DATA_DIR / "uploads" / m[1]).read_bytes()


def cached(url: str, bucket: str, *, for_tv=False, stop=None) -> bytes:
    """The image at url, from the cache or downloaded. for_tv uses the TV worker's own slot;
    stop() returning True abandons the download with Cancelled."""
    if url.startswith("upload:"):
        return uploaded(url)
    directory = config.DATA_DIR / "cache" / bucket
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / hashlib.sha256(url.encode()).hexdigest()
    try:
        data = path.read_bytes()
        os.utime(path)
        return data
    except FileNotFoundError:
        pass
    buf = _download(url, bucket, _tv_slot if for_tv else _slots, stop or (lambda: False))
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_bytes(buf)
    tmp.replace(path)
    _trim()
    return bytes(buf)


def proxied(url: str, bucket: str) -> str | None:
    """The image cache's address for url, or None to fetch it directly."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if not config.IMAGE_PROXY or host in _direct_hosts or not url.startswith(("http://", "https://")):
        return None
    return f"{config.IMAGE_PROXY}?url={urllib.parse.quote(url, safe='')}&{PROXY_PARAMS[bucket]}"


def _download(url, bucket, slots, stop) -> bytearray:
    host = re.sub(r"^https?://([^/]+).*", r"\1", url)
    with slots:  # the time limits below start once there is a slot
        if via := proxied(url, bucket):
            try:
                # Half the time, so a museum the cache can't reach still gets its own try.
                return _get(via, "the image cache", time.monotonic() + DOWNLOAD_SECONDS / 2, stop)
            except Cancelled:
                raise
            except Exception as e:
                if isinstance(e, requests.HTTPError) and re.search(r"error: 40[13]", e.response.text):
                    _direct_hosts.add(urllib.parse.urlsplit(url).hostname)
                log.info("image cache failed for %s, fetching directly: %s", url, e)
        return _get(url, host, time.monotonic() + DOWNLOAD_SECONDS, stop)


def _get(url, host, deadline, stop) -> bytearray:
    try:
        return _fetch(url, host, deadline, stop)
    # read1 bypasses requests, so its timeouts arrive as urllib3's own errors.
    except (requests.Timeout, requests.ConnectionError,
            urllib3.exceptions.TimeoutError, urllib3.exceptions.ProtocolError) as e:
        raise TimeoutError(f"{host} is not responding") from e


def _fetch(url, host, deadline, stop) -> bytearray:
    with _session.get(url, timeout=(10, READ_SECONDS), stream=True) as r:
        if r.status_code >= 400:
            r.content  # noqa: B018 - the image cache explains its errors in the body
            r.raise_for_status()
        if not r.headers.get("Content-Type", "").startswith("image/"):
            raise ValueError(f"{host} did not return an image")
        buf = bytearray()
        # read1 returns whatever has arrived, so a server that trickles bytes can't keep
        # one read going past the limits below (iter_content waits for a full chunk).
        while chunk := r.raw.read1(65536, decode_content=True):
            if stop():
                raise Cancelled()
            if time.monotonic() > deadline:
                raise TimeoutError(f"{host} took over {DOWNLOAD_SECONDS} s to send the image")
            buf += chunk
            if len(buf) > MAX_BYTES:
                raise ValueError("image is too large")
    if stop():
        raise Cancelled()
    return buf


def _trim():
    """Drop the least recently used files once the cache is over its limit."""
    files = [(p, p.stat()) for p in (config.DATA_DIR / "cache").rglob("*") if p.is_file()]
    excess = sum(s.st_size for _, s in files) - config.CACHE_MB * 1024 * 1024
    for path, stat in sorted(files, key=lambda f: f[1].st_mtime):
        if excess <= 0:
            break
        path.unlink(missing_ok=True)
        excess -= stat.st_size


def load(data: bytes) -> Image.Image:
    opened = Image.open(io.BytesIO(data))
    # Decode very large JPEGs at reduced size, still at least 4000px each way, to save memory.
    opened.draft(opened.mode, (4000, 4000))
    img = ImageOps.exif_transpose(opened)
    profile = img.info.get("icc_profile")
    if profile and img.mode in ("RGB", "CMYK"):
        try:
            img = ImageCms.profileToProfile(
                img, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                ImageCms.createProfile("sRGB"), outputMode="RGB")
        except ImageCms.PyCMSError:
            pass
    if img.mode.startswith("I") or img.mode == "F":
        img = _to_8bit(img)
    return img.convert("RGB")


def _to_8bit(img: Image.Image) -> Image.Image:
    """Grayscale deeper than 8 bits, scaled to 0-255: converting it directly clips most of it to white."""
    mode = img.mode
    img = img.convert("F")
    low, high = img.getextrema()
    if mode == "I" and 0 <= low and high <= 255:
        low, top = 0, 255        # 32-bit integers holding 8-bit values
    elif mode != "F" and 0 <= low and high <= 65535:
        low, top = 0, 65535      # 16-bit, the usual depth of scans and museum masters
    elif mode == "F" and 0 <= low and high <= 1:
        low, top = 0, 1.0        # float images usually run 0-1
    else:
        top = high if high > low else low + 1   # unknown range: stretch what is there
    return img.point(lambda v: (v - low) * 255 / (top - low)).convert("L")


def thumbnail(url: str) -> bytes:
    img = load(cached(url, "thumbs"))
    img.thumbnail((600, 600), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=82)
    return out.getvalue()


def render(src: Image.Image, layout: str, mat: str = "ivory", pos: float = 0.5,
           width: int = fit.CANVAS_W) -> Image.Image:
    """The exact picture the TV shows. Smaller widths give a proportional preview.

    layout "fill" crops to 16:9, with pos (0..1) sliding the crop along the longer side.
    layout "mat" shows the whole work. Nothing is ever stretched.
    """
    height = round(width * fit.CANVAS_H / fit.CANVAS_W)
    pos = min(1.0, max(0.0, pos))
    if layout == "fill":
        return ImageOps.fit(src, (width, height), Image.LANCZOS, centering=(pos, pos))
    k = width / fit.CANVAS_W
    box_w, box_h = fit.MAT_BOX_W * k, fit.MAT_BOX_H * k
    scale = min(box_w / src.width, box_h / src.height)
    art = src.resize((round(src.width * scale), round(src.height * scale)), Image.LANCZOS)
    color = MATS.get(mat, MATS["ivory"])
    canvas = Image.new("RGB", (width, height), color)
    x, y = (width - art.width) // 2, (height - art.height) // 2
    # A thin bevel, like the cut edge of a real mat.
    edge = max(1, round(7 * k))
    light = sum(color) > 200
    bevel = tuple(min(255, c + 14) for c in color) if light else tuple(c + 70 for c in color)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([x - edge, y - edge, x + art.width + edge - 1, y + art.height + edge - 1], fill=bevel)
    draw.rectangle([x - edge - 1, y - edge - 1, x + art.width + edge, y + art.height + edge],
                   outline=tuple(max(0, c - 28) for c in color))
    canvas.paste(art, (x, y))
    return canvas


def jpeg(img: Image.Image, quality=93) -> bytes:
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, subsampling=0)
    return out.getvalue()
