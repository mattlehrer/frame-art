"""Cleveland Museum of Art open access (CC0)."""
import time

NAME, LABEL = "cma", "Cleveland Museum of Art"
API = "https://openaccess-api.clevelandart.org/api/artworks/"
TYPES = ("Painting", "Print", "Drawing", "Photograph")
PAGE = 500


def parse(a: dict) -> dict | None:
    # The "print" JPEG (long side up to 3400px) is what we download; "full" is a huge TIFF.
    images = a.get("images") or {}
    image = images.get("print") or {}
    try:
        width, height = int(image["width"]), int(image["height"])
        url = image["url"]
    except (KeyError, TypeError, ValueError):
        return None
    creators = a.get("creators") or []
    artist = creators[0].get("description", "").split(" (")[0] if creators else ""
    culture = a.get("culture") or []
    return {
        "id": f"{NAME}:{a['id']}",
        "source": NAME,
        "title": a.get("title") or "Untitled",
        "artist": artist,
        "date_text": a.get("creation_date") or "",
        "year": a.get("creation_date_latest"),
        "type": a.get("type"),
        "medium": a.get("technique") or "",
        "tags": " ; ".join(filter(None, culture + [a.get("department"), a.get("collection")])),
        "page_url": a.get("url"),
        "image_url": url,
        "thumb_url": (images.get("web") or {}).get("url") or url,
        "width": width,
        "height": height,
        "boost": 1 if a.get("current_location") else 0,  # on view in the galleries
    }


def pages(session):
    for kind in TYPES:
        skip = 0
        while True:
            r = session.get(
                API,
                params={"cc0": 1, "has_image": 1, "type": kind, "limit": PAGE, "skip": skip},
                timeout=90,
            )
            r.raise_for_status()
            data = r.json()["data"]
            if not data:
                break
            yield [w for w in map(parse, data) if w]
            skip += PAGE
            time.sleep(0.5)
