"""Art people add themselves: from a file, or from a link to an image or a page showing one.

Adding is two steps. Staging stores the image and says how it will fit, so the person can look
before deciding; adding turns a staged image into a work like any museum's.
"""
import hashlib
import html.parser
import ipaddress
import json
import re
import socket
import time
from urllib.parse import unquote, urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from . import config, db, fit, images, net

SOURCE = "upload"
LABEL = "Uploaded"
STAGE_HOURS = 24
THUMB = 2000  # longest side of the copy used for previews
SMALL = 1920  # a link giving less than this is probably a thumbnail


class Refused(ValueError):
    """Something the person should be told, in words they can act on."""


LOCAL = "Links to this network's own devices aren't allowed."


# IPv6 addresses that carry an IPv4 one. A NAT64 gateway or tunnel turns them into that IPv4
# address, so it is the one to check, and Python counts the NAT64 prefix as global.
_EMBEDS_V4 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96"))
_LOCAL_NAT64 = ipaddress.ip_network("64:ff9b:1::/48")  # embeds it in a network-chosen way


def _global(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        embedded = ip.ipv4_mapped or ip.sixtofour
        if embedded is None and any(ip in net for net in _EMBEDS_V4):
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return embedded.is_global
        if ip in _LOCAL_NAT64:
            return False
    return ip.is_global


# A name can point somewhere else by the time it is used, so check the address actually
# connected to, before anything is sent: for HTTPS that means before the TLS handshake.
class _CheckedSocket:
    def _new_conn(self):
        sock = super()._new_conn()
        if not _global(sock.getpeername()[0]):
            sock.close()
            raise Refused(LOCAL)
        return sock


class _CheckedHTTP(_CheckedSocket, HTTPConnection):
    pass


class _CheckedHTTPS(_CheckedSocket, HTTPSConnection):
    pass


class _CheckedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": type("Pool", (HTTPConnectionPool,), {"ConnectionCls": _CheckedHTTP}),
            "https": type("Pool", (HTTPSConnectionPool,), {"ConnectionCls": _CheckedHTTPS})}


_session = net.session()
_session.trust_env = False  # no proxy may stand between us and the check
for _scheme in ("http://", "https://"):
    _session.mount(_scheme, _CheckedAdapter())


def _dir(name):
    path = config.DATA_DIR / name
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---- fetching links, without letting them reach the home network ----

def _public(host):
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise Refused("That address can't be found.") from e
    return all(_global(info[4][0]) for info in infos)


def _get(url, limit):
    """GET a public http(s) URL, checking every redirect. Returns (final url, content type, bytes)."""
    for _ in range(6):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Refused("Use a link starting with http:// or https://.")
        if not _public(parts.hostname):
            raise Refused(LOCAL)
        try:
            r = _session.get(url, timeout=60, stream=True, allow_redirects=False)
        except requests.RequestException as e:
            raise Refused("That site didn't answer.") from e
        with r:
            if r.is_redirect:
                url = urljoin(url, r.headers.get("Location", ""))
                continue
            if r.status_code >= 400:
                raise Refused(f"That site refused (HTTP {r.status_code}).")
            buf = bytearray()
            try:  # the body arrives here, after the request, so it can fail here too
                for chunk in r.iter_content(65536):
                    buf += chunk
                    if len(buf) > limit:
                        raise Refused("That file is too large (over 80 MB).")
            except requests.RequestException as e:
                raise Refused("That site didn't answer.") from e
            return url, r.headers.get("Content-Type", "").split(";")[0].strip().lower(), bytes(buf)
    raise Refused("That link redirects too many times.")


class _Meta(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self.title, self._in_title = {}, "", False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): v or "" for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "og:title"):
                self.found.setdefault(key, a.get("content", ""))
        elif tag == "link" and "image_src" in a.get("rel", "").lower().split():
            self.found.setdefault("image_src", a.get("href", ""))
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def page_image(page_url, text):
    """The picture a web page says represents it, and the page's title."""
    meta = _Meta()
    meta.feed(text)
    for key in ("og:image:secure_url", "og:image:url", "og:image", "twitter:image", "image_src"):
        if meta.found.get(key):
            return urljoin(page_url, meta.found[key].strip()), (meta.found.get("og:title") or meta.title).strip()
    return None, ""


COMMONS_THUMB = re.compile(r"^https?://(?:upload|thumb)\.wikimedia\.org/(wikipedia/[^/]+)/thumb/(\w/\w\w/([^/]+))/[^/?]+(?:\?.*)?$")
IIIF = re.compile(r"^(.+)/(full|square|\d+,\d+,\d+,\d+|pct:[\d.]+,[\d.]+,[\d.]+,[\d.]+)/"
                  r"(full|max|\^?!?\d*,\d*|\^?pct:[\d.]+|\^?\d+)/(!?\d+(?:\.\d+)?)/"
                  r"(default|color|gray|bitonal|native)\.(jpg|jpeg|png|webp|tif|tiff)$")


def larger(url):
    """Versions of an image link that may be bigger than the one given, best first."""
    m = COMMONS_THUMB.match(url)
    if m:  # .../thumb/a/ab/Name.jpg/800px-Name.jpg
        base = f"https://upload.wikimedia.org/{m[1]}"
        return [f"{base}/thumb/{m[2]}/3840px-{m[3]}", f"{base}/{m[2]}"]
    m = IIIF.match(url)
    if m and m[3] not in ("full", "max"):
        # Some servers refuse their largest size but allow a fixed width (the Art Institute: 3000).
        return [f"{m[1]}/{m[2]}/{size}/0/default.jpg" for size in ("max", "full", "3840,", "3000,", "2000,")]
    return []


def title_from(url):
    name = urlsplit(url).path.rsplit("/", 1)[-1]
    name = re.sub(r"^(\d+px-)", "", unquote(name))
    name = re.sub(r"\.\w{2,5}$", "", name)
    name = re.sub(r"^File:", "", name)
    return re.sub(r"[_\s]+", " ", name).strip()[:200]


def _image_at(url):
    """The largest version of an image link that downloads: (final url, bytes, whether it was upgraded)."""
    best = None
    for candidate in larger(url):
        try:
            got_url, kind, got = _get(candidate, images.MAX_BYTES)
        except Refused:
            continue
        if kind.startswith("image/") and _size(got) != (0, 0):
            best = got_url, got
            break
    try:
        final, kind, data = _get(url, images.MAX_BYTES)  # some sites refuse odd sizes, such as 800px on Commons
        if not kind.startswith("image/"):
            raise Refused("That link isn't an image.")
    except Refused:
        if best:
            return (*best, True)
        raise
    if best and _size(best[1]) > _size(data):
        return (*best, True)
    return final, data, False


def fetch_link(url):
    """Follow a link to the largest image it leads to. Returns (bytes, page url, title, note)."""
    url, page, title = url.strip(), None, ""
    if larger(url):
        final, data, upgraded = _image_at(url)
    else:
        final, kind, data = _get(url, images.MAX_BYTES)
        upgraded = False
        if not kind.startswith("image/"):
            if "html" not in kind:
                raise Refused("That link isn't an image or a web page.")
            page = final
            image_url, title = page_image(final, data[:2_000_000].decode("utf-8", "replace"))
            if not image_url:
                raise Refused("No picture found on that page. Open the image itself and copy its address.")
            final, data, upgraded = _image_at(image_url)
    note = "Found a larger version than the one linked." if upgraded else ""
    w, h = _size(data)
    if max(w, h) < SMALL:
        note = (f"This is only {w} × {h}. If the site has a “download” or “full size” link, "
                "use that instead.")
    return data, page or url, _clean_title(title) or title_from(final), note


def _clean_title(title):
    """Drop the site's name that page titles often end with."""
    title = re.sub(r"^File:", "", title.strip())
    title = re.sub(r"\.(jpe?g|png|tiff?|webp)\b", "", title, flags=re.I)
    return re.split(r"\s+[|–—-]\s+(?=[^|–—-]*$)", title)[0].strip() if re.search(r"\s[|–—-]\s", title) else title


def _size(data):
    try:
        return images.load(data).size
    except Exception:
        return (0, 0)


# ---- staging and adding ----

def _clean():
    cutoff = time.time() - STAGE_HOURS * 3600
    for p in _dir("staged").iterdir():
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
        except FileNotFoundError:
            continue     # another request removed it first


def stage(data, title="", page_url="", note=""):
    """Keep an image for a day while the person decides. Returns what they need to decide."""
    _clean()
    try:
        img = images.load(data)
    except Exception as e:
        raise Refused("That isn't an image this app can read (try JPEG, PNG, WebP or HEIC).") from e
    w, h = img.size
    token = hashlib.sha256(data).hexdigest()[:16]
    folder = _dir("staged")
    (folder / token).write_bytes(data)
    img.thumbnail((1200, 1200), images.Image.LANCZOS)
    (folder / f"{token}.jpg").write_bytes(images.jpeg(img, 85))
    info = {"width": w, "height": h, "title": title.strip()[:300], "page_url": page_url}
    (folder / f"{token}.json").write_text(json.dumps(info))
    verdict = fit.advise(w, h)
    existing = db.get_work(f"{SOURCE}:{token}")
    known = {k: existing[k] for k in ("title", "artist", "date_text")} if existing else {"artist": "", "date_text": ""}
    return {"token": token, **info, **known, "note": note, "level": verdict["level"], "message": verdict["message"],
            "ok": verdict["fit"] is not None,
            "crop_loss": verdict["fit"].crop_loss if verdict["fit"] else None,
            "can_fill": bool(verdict["fit"] and verdict["fit"].can_fill),
            "existing": existing["id"] if existing else None}


def staged_thumb(token):
    if not re.fullmatch(r"[0-9a-f]{16}", token):
        raise FileNotFoundError(token)
    return (config.DATA_DIR / "staged" / f"{token}.jpg").read_bytes()


def add(token, title, artist="", date_text=""):
    """Make a staged image a work. Adding the same image again just updates its details."""
    if not re.fullmatch(r"[0-9a-f]{16}", token):
        raise Refused("Unknown upload.")
    folder = config.DATA_DIR / "staged"
    try:
        data = (folder / token).read_bytes()
        info = json.loads((folder / f"{token}.json").read_text())
    except FileNotFoundError as e:
        raise Refused("That upload has expired. Choose the image again.") from e
    verdict = fit.advise(info["width"], info["height"])
    result = verdict["fit"]
    if result is None:
        raise Refused(verdict["message"])
    img = images.load(data)
    img.thumbnail((THUMB, THUMB), images.Image.LANCZOS)
    store = _dir("uploads")
    (store / f"{token}.thumb").write_bytes(images.jpeg(img, 88))
    (store / token).write_bytes(data)
    year = re.search(r"\b(1\d{3}|20\d\d)\b", date_text or "")
    work = {"id": f"{SOURCE}:{token}", "source": SOURCE, "title": title.strip()[:300] or "Untitled",
            "artist": artist.strip()[:200], "date_text": date_text.strip()[:60], "year": int(year[1]) if year else None,
            "type": "Upload", "medium": "", "tags": "", "page_url": info.get("page_url") or "",
            "image_url": f"upload:{token}", "thumb_url": f"upload:{token}.thumb",
            "width": info["width"], "height": info["height"], "fit": result.kind,
            "can_fill": int(result.can_fill), "crop_loss": result.crop_loss, "boost": 0}
    db.upsert_works([work])
    for p in (folder / token, folder / f"{token}.json", folder / f"{token}.jpg"):
        p.unlink(missing_ok=True)
    return work["id"]


def delete(work_id):
    """Remove an upload everywhere in the app. A copy already on the TV is pruned like any other."""
    work = db.get_work(work_id)
    if not work or work["source"] != SOURCE:
        raise Refused("Only uploaded works can be deleted.")
    with db.connect() as con:
        con.execute("DELETE FROM works WHERE id=?", (work_id,))
        for table in ("favorites", "playlist_items", "left_out", "queue", "rotation_prefs", "history"):
            con.execute(f"DELETE FROM {table} WHERE work_id=?", (work_id,))
    token = work_id.split(":", 1)[1]
    for name in (token, f"{token}.thumb"):
        (config.DATA_DIR / "uploads" / name).unlink(missing_ok=True)
