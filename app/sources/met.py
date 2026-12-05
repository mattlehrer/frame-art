"""The Metropolitan Museum of Art, public domain works.

The API has no bulk records and no pixel sizes, so each work costs two requests: its
record, and the first bytes of its image to read the dimensions. The indexer therefore
crawls this source slowly and remembers what it has already checked.
"""
import logging
import time

import requests
from PIL import ImageFile

log = logging.getLogger("met")
NAME, LABEL = "met", "The Met"
INCREMENTAL = True
API = "https://collectionapi.metmuseum.org/public/collection"
SEARCH_CAP = 10_000  # only this many results of one query can be paged through
MAX_FILE = 80 * 1024 * 1024
MAX_PIXELS = 150_000_000
RETRY_WAITS = (30, 120, 300)  # seconds
TYPES = (("paint", "Painting"), ("print", "Print"), ("drawing", "Drawing"), ("photograph", "Photograph"))


class Unavailable(Exception):
    """The museum refused or failed. Wait and try again later."""


def _get(session, url, **kwargs):
    """Returns None when the thing does not exist."""
    try:
        r = session.get(url, timeout=60, **kwargs)
    except requests.RequestException as e:
        raise Unavailable(str(e)) from e
    if r.status_code == 404:
        r.close()
        return None
    if r.status_code >= 300:
        r.close()
        raise Unavailable(f"HTTP {r.status_code}")
    return r


def _json(response):
    try:
        return response.json()
    except ValueError as e:  # a bot-check page in place of data
        raise Unavailable("the response was not JSON") from e


def _page(session, params):
    """One page of search results. Slow or refused requests are retried after a wait."""
    for wait in (*RETRY_WAITS, None):
        try:
            r = _get(session, f"{API}/v1.1/search", params=params)
            if r is None:
                raise Unavailable("search is missing")
            return _json(r)
        except Unavailable as e:
            if wait is None:
                raise
            log.warning("search unavailable (%s), retrying in %ds", e, wait)
            time.sleep(wait)


def _search(session, params, begin=-8000, end=2100):
    """All object ids for a query, splitting by date while it is too big to page through."""
    query = {**params, "hasImages": "true", "dateBegin": begin, "dateEnd": end, "limit": 500}
    ids, offset = [], 0
    while True:
        data = _page(session, {**query, "offset": offset})
        total = data.get("total", 0)
        if offset == 0 and total > SEARCH_CAP:
            if end > begin:
                middle = (begin + end) // 2
                return _search(session, params, begin, middle) + _search(session, params, middle + 1, end)
            log.warning("only the first %d of %d results are reachable for %s", SEARCH_CAP, total, query)
        page = data.get("objectIDs") or []
        ids += page
        offset += 500
        if not page or offset >= min(total, SEARCH_CAP):
            return ids


def ids(session, scope):
    """Object ids to consider, best first. scope: "highlights" and/or medium names."""
    found = []
    for part in scope:
        params = {"isHighlight": "true"} if part == "highlights" else {"medium": part}
        found += _search(session, {"q": "*", **params})
    return list(dict.fromkeys(found))


def kind(record: dict) -> str | None:
    label = (record.get("classification") or record.get("objectName") or "").lower()
    return next((name for prefix, name in TYPES if label.startswith(prefix)), None)


def image_size(session, url):
    """(width, height) from the start of the file, or None if unusable."""
    r = _get(session, url, headers={"Range": "bytes=0-1048575"}, stream=True)
    if r is None:
        return None
    with r:
        total = r.headers.get("Content-Range", "").rpartition("/")[2] or r.headers.get("Content-Length", "")
        if total.isdigit() and int(total) > MAX_FILE:
            return None
        if not r.headers.get("Content-Type", "").startswith("image/"):
            raise Unavailable("the response was not an image")
        parser = ImageFile.Parser()
        try:
            for chunk in r.iter_content(16384):
                parser.feed(chunk)
                if parser.image:
                    width, height = parser.image.size
                    if parser.image.getexif().get(274) in (5, 6, 7, 8):  # stored sideways
                        width, height = height, width
                    return (width, height) if width * height <= MAX_PIXELS else None
        except requests.RequestException as e:
            raise Unavailable(str(e)) from e
        except Exception as e:
            log.info("unreadable image %s: %s", url, e)
    return None


def parse(a: dict, size) -> dict:
    tags = [t.get("term") for t in a.get("tags") or []]
    tags += [a.get("culture"), a.get("period"), a.get("department"), a.get("classification")]
    return {
        "id": f"{NAME}:{a['objectID']}",
        "source": NAME,
        "title": a.get("title") or "Untitled",
        "artist": a.get("artistDisplayName") or "",
        "date_text": a.get("objectDate") or "",
        "year": a.get("objectEndDate"),
        "type": kind(a),
        "medium": a.get("medium") or "",
        "tags": " ; ".join(filter(None, tags)),
        "page_url": a.get("objectURL"),
        "image_url": a["primaryImage"],
        "thumb_url": a.get("primaryImageSmall") or a["primaryImage"],
        "width": size[0],
        "height": size[1],
        "boost": 2 if a.get("isHighlight") else 0,
    }


def fetch(session, object_id):
    """One work, or None if it is not something we can show."""
    r = _get(session, f"{API}/v1/objects/{object_id}")
    if r is None:
        return None
    a = _json(r)
    if not (a.get("isPublicDomain") and a.get("primaryImage") and kind(a)):
        return None
    size = image_size(session, a["primaryImage"])
    return parse(a, size) if size else None
