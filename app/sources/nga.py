"""National Gallery of Art, Washington: open access works (CC0 data, free images).

The museum publishes its whole catalog as CSV files on GitHub, so this is one download
and a join rather than a crawl. The files are large (about 190 MB), so the catalog is
refreshed weekly rather than daily.
"""
import csv
import tempfile
from collections import defaultdict

import requests

from .common import Unavailable
from .. import config

NAME, LABEL = "nga", "National Gallery of Art"
SYNC_HOURS = 24 * 7
DATA = "https://raw.githubusercontent.com/NationalGalleryOfArt/opendata/main/data"
MAX_SIDE = 3840  # we ask for images no larger than this on either side; the server never enlarges
TYPES = {"Painting": "Painting", "Drawing": "Drawing", "Print": "Print", "Photograph": "Photograph"}
TAGS = ("Keyword", "Theme", "Style", "School", "Technique")
PAGE = 500
csv.field_size_limit(10**8)


def _download(session, name, folder):
    path = f"{folder}/{name}.csv"
    try:
        with session.get(f"{DATA}/{name}.csv", timeout=120, stream=True) as r:
            if r.status_code != 200:
                raise Unavailable(f"HTTP {r.status_code}")
            with open(path, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
    except requests.RequestException as e:
        raise Unavailable(str(e)) from e
    return path


def _rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def _int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def parse(obj: dict, image: dict, tags: list[str]) -> dict | None:
    """obj is a row of objects.csv, image the matching open access row of published_images.csv."""
    kind = TYPES.get(obj["classification"])
    width, height = _int(image["width"]), _int(image["height"])
    if not kind or not width or not height or not image["iiifurl"].startswith("https://"):
        return None
    scale = min(1, MAX_SIDE / width, MAX_SIDE / height)
    base = image["iiifurl"]
    return {
        "id": f"{NAME}:{obj['objectid']}",
        "source": NAME,
        "title": obj["title"] or "Untitled",
        "artist": obj["attribution"],
        "date_text": obj["displaydate"],
        "year": _int(obj["endyear"]),
        "type": kind,
        "medium": obj["medium"],
        "tags": " ; ".join(dict.fromkeys(tags)),
        "page_url": f"https://www.nga.gov/artworks/{obj['objectid']}",
        "image_url": f"{base}/full/!{MAX_SIDE},{MAX_SIDE}/0/default.jpg",
        "thumb_url": f"{base}/full/!843,843/0/default.jpg",
        "width": round(width * scale),
        "height": round(height * scale),
        "boost": 1 if obj["locationid"] else 0,  # on view in the galleries
    }


def pages(session):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=config.DATA_DIR) as folder:
        images = {}
        for row in _rows(_download(session, "published_images", folder)):
            if row["openaccess"] == "1" and row["viewtype"] == "primary":
                images.setdefault(row["depictstmsobjectid"], row)
        objects = {r["objectid"]: r for r in _rows(_download(session, "objects", folder))
                   if r["objectid"] in images and r["classification"] in TYPES}
        tags = defaultdict(list)
        for row in _rows(_download(session, "objects_terms", folder)):
            if row["termtype"] in TAGS and row["objectid"] in objects:
                tags[row["objectid"]].append(row["term"])
        batch = []
        for key, obj in objects.items():
            work = parse(obj, images[key], tags[key])
            if work:
                batch.append(work)
            if len(batch) >= PAGE:
                yield batch
                batch = []
        if batch:
            yield batch
